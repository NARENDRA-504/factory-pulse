import asyncio
import time
import os
import logging
import sqlite3
from dotenv import load_dotenv
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
load_dotenv()

from .simulator.catalog import MACHINES
from .simulator.engine import Simulator, FAULTS
from .schemas.telemetry import TelemetryRecord, ControlRequest, StartRequest, FaultRequest, NoiseRequest, SpeedRequest, ProductionModeRequest, MaintenanceRequest, MachineSelectionRequest, SamplingIntervalRequest
from .database.db import initialize, connect, event, save_records, save_runtime_checkpoint, restore_runtime_checkpoint
from .integration import delivery_status, delivery_states, deliver_due_once, delivery_worker, enqueue_records, transmission_paused, set_transmission_paused, wait_for_delivery_idle

sim = Simulator()
dashboard_sample_owned = {}
fleet_machine_ids = set()
sampling_interval_seconds = 5.0
api_key = os.getenv("SIMULATOR_API_KEY", "")
external_connected = False
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app):
    initialize()
    restore_runtime_checkpoint(sim.states)
    # Restoring counters never restores consent to generate or send readings.
    set_transmission_paused(True)
    for state in sim.states.values():state.update(running=False,paused=False,sample_elapsed=0)
    fleet_machine_ids.clear()
    with connect() as db:
        db.executemany("""INSERT INTO machines VALUES (?,?,?,?,?,?)
          ON CONFLICT(machine_id) DO UPDATE SET machine_type=excluded.machine_type,
          department=excluded.department, production_line=excluded.production_line,
          location=excluded.location, status=excluded.status""",
          [(m["machine_id"],m["machine_type"],m["department"],m["production_line"],m["location"],m["status"]) for m in MACHINES.values()])
    task = asyncio.create_task(simulation_loop())
    delivery_task = asyncio.create_task(delivery_worker())
    try:
        yield
    finally:
        for running_task in (task, delivery_task):
            running_task.cancel()
        await asyncio.gather(task, delivery_task, return_exceptions=True)

def persist_fleet_round(records):
    # Raw readings and their delivery work commit together, once per fleet round.
    with connect() as db:
        save_records(records, connection=db)
        enqueue_records(records, connection=db)
        affected = {row["machine_id"] for row in records}
        save_runtime_checkpoint({mid: sim.states[mid] for mid in affected}, db)


async def simulation_loop():
    previous = time.monotonic()
    while True:
        current = time.monotonic()
        # Use wall-clock elapsed time, not the requested sleep duration. Cap
        # catch-up after a stall so recovery cannot create a generation storm.
        elapsed = min(current - previous, .5)
        previous = current
        outbound = []
        for mid, state in sim.states.items():
            if (state["running"] or mid in fleet_machine_ids) and not transmission_paused():
                speed_factor = 1 if mid in fleet_machine_ids else {"real_time":1,"2x":2,"5x":5,"10x":10}[state["speed"]]
                state["sample_elapsed"] += elapsed * speed_factor
                if state["sample_elapsed"] >= sampling_interval_seconds:
                    # Drop missed intervals after a stall instead of generating
                    # a burst of catch-up rounds against the receiver.
                    sampled_elapsed = state["sample_elapsed"]
                    state["sample_elapsed"] %= sampling_interval_seconds
                    try:
                        forced = "MAINTENANCE" if state["maintenance"] else "IDLE" if state["paused"] else "STOPPED" if not state["running"] else None
                        records = sim.generate(mid, force_status=forced, elapsed_seconds=sampled_elapsed, persist=False)
                        if records:
                            outbound.extend(records)
                    except Exception:
                        logger.exception("Local telemetry generation/storage failed for %s", mid)
        if outbound:
            # SQLite work must not block health/control requests on the event loop.
            while True:
                try:
                    await asyncio.to_thread(persist_fleet_round, outbound)
                    break
                except Exception:
                    logger.exception("Fleet storage unavailable; retaining round for retry")
                    await asyncio.sleep(1)
        await asyncio.sleep(.02)

app = FastAPI(title="AI Simulator", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:5174", "http://127.0.0.1:5174"],
    allow_methods=["*"], allow_headers=["*"])

@app.middleware("http")
async def check_key(request, call_next):
    if request.method != "OPTIONS" and api_key and request.url.path.startswith("/api/") and request.headers.get("x-api-key") != api_key:
        return JSONResponse(status_code=401, content={"detail":"Invalid or missing API key"})
    if request.method == "POST" and manual_scenarios.active and request.url.path not in {
        "/api/v1/simulation/emergency-stop", "/api/v1/simulation/stop-all", "/api/v1/simulation/fleet/stop",
        "/api/v1/simulation/scenarios/stop", "/api/v1/telemetry/latest-selected"}:
        return JSONResponse(status_code=409, content={"detail":"A finite incident test is running. Stop it before changing continuous controls."})
    if request.method == "POST" and transmission_paused() and request.url.path not in {
        "/api/v1/simulation/emergency-stop", "/api/v1/simulation/resume-delivery",
        "/api/v1/simulation/stop-all", "/api/v1/simulation/fleet/stop",
        "/api/v1/simulation/scenarios/send", "/api/v1/simulation/scenarios/stop",
        "/api/v1/telemetry/latest-selected"}:
        return JSONResponse(status_code=409, content={"detail": "All streams and delivery are stopped. Resume delivery first."})
    return await call_next(request)

def require_machine(mid):
    if mid not in MACHINES: raise HTTPException(404, "Machine not found")
    return MACHINES[mid]

def with_display_name(row):
    """Add a canonical display label to database/API rows without changing storage."""
    result = dict(row)
    machine = MACHINES.get(result.get("machine_id"))
    result["display_name"] = machine["display_name"] if machine else None
    return result

@app.get("/api/v1/health")
def health():
    try:
        with connect() as db: db.execute("SELECT 1")
        push = delivery_status()
        return {"status":"ok","database":"CONNECTED",
          "external_smart_factory":"CONNECTED" if push["ready"] and push["last_success_at"] and push["last_success_at"] >= (push["last_attempt_at"] or "") else "NOT CONNECTED",
          "telemetry_push":push}
    except Exception:
        logger.error("Local database health check failed")
        raise HTTPException(503, "Local database unavailable")

@app.exception_handler(sqlite3.Error)
async def sqlite_error_handler(request, exc):
    logger.error("Local SQLite operation failed")
    return JSONResponse(status_code=503,
        content={"detail":"Local database unavailable; the operation could not be completed."})

@app.get("/api/v1/integration/status")
def integration_health():
    return delivery_status()

@app.get("/api/v1/simulation/fleet")
def fleet_status():
    selected = sorted(fleet_machine_ids)
    return {"machine_ids": selected, "selected": len(selected),
        "running": sum(bool(sim.states[mid]["running"] and not sim.states[mid]["paused"]) for mid in selected),
        "paused": sum(bool(sim.states[mid]["paused"]) for mid in selected),
        "sampling_interval_seconds": sampling_interval_seconds}

@app.post("/api/v1/simulation/sampling-interval")
def set_sampling_interval(req: SamplingIntervalRequest):
    global sampling_interval_seconds
    sampling_interval_seconds = float(req.seconds)
    return {"sampling_interval_seconds": sampling_interval_seconds,
        "note": "Intervals below 5 seconds require load testing; a 1-second full-fleet round is not load-tested."}

@app.post("/api/v1/simulation/fleet/start")
def start_fleet(req: MachineSelectionRequest):
    for machine_id in req.machine_ids:
        require_machine(machine_id)
        if sim.states[machine_id]["maintenance"]:
            raise HTTPException(409, f"Complete simulator maintenance for {machine_id} before starting")
    outbound = []
    for previous_id in fleet_machine_ids - set(req.machine_ids):
        previous = sim.states[previous_id]
        if previous["running"] or previous["paused"]:
            outbound.extend(sim.generate(previous_id, force_status="STOPPED", elapsed_seconds=0))
            previous["running"], previous["paused"] = False, False
            event(previous_id, "STOP", "Removed from active fleet selection")
    fleet_machine_ids.clear()
    fleet_machine_ids.update(req.machine_ids)
    for machine_id in req.machine_ids:
        state = sim.states[machine_id]
        state["running"], state["paused"] = True, False
        state["sample_elapsed"] = 0.0
        state["production_published"] = False
        outbound.extend(sim.generate(machine_id, elapsed_seconds=0))
        event(machine_id, "START", "Fleet simulation started")
    if outbound:
        enqueue_records(outbound)
    return {"machine_ids": sorted(fleet_machine_ids), "selected": len(fleet_machine_ids),
            "running": len(fleet_machine_ids), "stored": len(outbound),
            "sampling_interval_seconds": sampling_interval_seconds,
            "data_note": "Simulated training telemetry; not measured production."}

@app.post("/api/v1/simulation/fleet/pause")
def pause_fleet():
    outbound = []
    paused = 0
    for machine_id in list(fleet_machine_ids):
        state = sim.states[machine_id]
        if state["running"] and not state["paused"]:
            state["paused"] = True
            outbound.extend(sim.generate(machine_id, force_status="IDLE", elapsed_seconds=0))
            event(machine_id, "PAUSE", "Fleet simulation paused")
            paused += 1
    if outbound:
        enqueue_records(outbound)
    return {"paused": paused, "stored": len(outbound), "machine_ids": sorted(fleet_machine_ids)}

@app.post("/api/v1/simulation/fleet/resume")
def resume_fleet():
    resumed = 0
    outbound = []
    for machine_id in list(fleet_machine_ids):
        state = sim.states[machine_id]
        if state["paused"] and not state["maintenance"]:
            state["paused"] = False
            state["sample_elapsed"] = 0.0
            outbound.extend(sim.generate(machine_id, elapsed_seconds=0))
            event(machine_id, "RESUME", "Fleet simulation resumed")
            resumed += 1
    if outbound:
        enqueue_records(outbound)
    return {"resumed": resumed, "stored": len(outbound), "machine_ids": sorted(fleet_machine_ids)}

@app.post("/api/v1/simulation/stop-all")
@app.post("/api/v1/simulation/fleet/stop")
async def stop_fleet():
    manual_scenarios.stop()
    # Stop every engine, including manually started and sample machines.
    active = [mid for mid, state in sim.states.items()
              if state["running"] or state["paused"]]
    for state in sim.states.values():
        state["running"] = False
        state["paused"] = False
        state["sample_elapsed"] = 0
    fleet_machine_ids.clear()
    dashboard_sample_owned.clear()
    outbound = []
    for mid in active:
        outbound.extend(sim.generate(mid, force_status="STOPPED", elapsed_seconds=0, persist=False))
    def store_stop():
        if outbound:
            persist_fleet_round(outbound)
        for mid in active:
            event(mid, "STOP", "All machine streams stopped by Stop all")
    await asyncio.to_thread(store_stop)
    return {"status": "STOPPED", "stopped": len(active), "stored": len(outbound),
            "machine_ids": [], "running": 0,
            "note": "All generation stopped. Already queued readings and final STOPPED snapshots still deliver."}

@app.post("/api/v1/simulation/emergency-stop")
async def emergency_stop():
    manual_scenarios.stop()
    set_transmission_paused(True)
    result = await stop_fleet()
    # A request already accepted by MySQL may finish. Confirm stopped only
    # after the current delivery iteration has settled.
    await wait_for_delivery_idle()
    return {**result, "delivery_paused": True,
            "note": "All streams stopped and MySQL delivery paused. Queued readings retained."}

@app.post("/api/v1/simulation/resume-delivery")
async def resume_delivery():
    set_transmission_paused(False)
    return {"delivery_paused": False, "note": "Delivery resumed. Use Start to run machines."}

@app.get("/api/v1/machines")
def machines():
    def control_status(machine_id):
        state = sim.states[machine_id]
        return "MAINTENANCE" if state["maintenance"] else "IDLE" if state["paused"] else "RUNNING" if state["running"] else "STOPPED"
    return [{k:v for k,v in m.items() if k != "kind"} | {"status":control_status(mid), "simulation":sim.states[mid]} for mid,m in MACHINES.items()]

@app.get("/api/v1/machines/{machine_id}")
def machine(machine_id: str):
    require_machine(machine_id)
    state = sim.states[machine_id]
    status = "MAINTENANCE" if state["maintenance"] else "IDLE" if state["paused"] else "RUNNING" if state["running"] else "STOPPED"
    return {k:v for k,v in MACHINES[machine_id].items() if k != "kind"} | {"status":status, "simulation":state}
@app.post("/api/v1/telemetry")
def ingest(record: TelemetryRecord):
    if record.machine_id not in MACHINES: raise HTTPException(422,"Unknown machine_id")
    row = record.model_dump(mode="json")
    row["timestamp"] = _utc_iso(record.timestamp)
    machine = MACHINES[record.machine_id]
    # Keep the stable telemetry contract, but take machine metadata from the
    # master so callers cannot associate an ID with another machine's labels.
    row.update(machine_type=machine["machine_type"], department=machine["department"],
               production_line=machine["production_line"])
    from .database.db import save_records
    save_records([row]); enqueue_records([row])
    return {"stored":1,"reading_id":record.reading_id}

def _utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()

def _telemetry_history(machine_id: str, limit: int, from_timestamp: datetime | None,
                       to_timestamp: datetime | None):
    require_machine(machine_id)
    if from_timestamp and to_timestamp and _utc_iso(from_timestamp) > _utc_iso(to_timestamp):
        raise HTTPException(422, "from_timestamp must be earlier than or equal to to_timestamp")
    clauses = ["machine_id = ?"]
    params = [machine_id]
    if from_timestamp:
        clauses.append("timestamp >= ?")
        params.append(_utc_iso(from_timestamp))
    if to_timestamp:
        clauses.append("timestamp <= ?")
        params.append(_utc_iso(to_timestamp))
    params.append(limit)
    with connect() as db:
        rows = db.execute("SELECT * FROM machine_telemetry WHERE " + " AND ".join(clauses) +
            " ORDER BY timestamp DESC, id DESC LIMIT ?", params)
        return [with_display_name(r) for r in rows]

@app.get("/api/v1/telemetry/latest/{machine_id}")
def latest(machine_id: str, limit: int = Query(100, ge=1, le=1000),
           from_timestamp: datetime | None = None, to_timestamp: datetime | None = None):
    return _telemetry_history(machine_id, limit, from_timestamp, to_timestamp)

@app.post("/api/v1/telemetry/latest-selected")
def latest_selected(req: MachineSelectionRequest):
    """Return the latest persisted row per sensor for a bounded machine selection."""
    for machine_id in req.machine_ids:
        require_machine(machine_id)
    result = []
    for machine_id in req.machine_ids:
        rows = _telemetry_history(machine_id, 500, None, None)
        latest_by_sensor = {}
        for row in rows:
            latest_by_sensor.setdefault(row["sensor_name"], row)
        machine = MACHINES[machine_id]
        state = sim.states[machine_id]
        status = "MAINTENANCE" if state["maintenance"] else "IDLE" if state["paused"] else "RUNNING" if state["running"] else "STOPPED"
        result.append({
            "machine_id": machine_id, "machine_code": machine["machine_code"],
            "display_name": machine["display_name"], "machine_type": machine["machine_type"],
            "plant": machine["plant"], "production_line": machine["production_line"],
            "status": status, "readings": list(latest_by_sensor.values()),
        })
    return {"machines": result}


@app.post("/api/v1/simulation/send-selected-snapshots")
async def send_selected_snapshots(req: MachineSelectionRequest):
    """Generate one snapshot per selected machine without changing its run state."""
    for machine_id in req.machine_ids:
        require_machine(machine_id)
    machine_results = []
    outbound = []
    for machine_id in req.machine_ids:
        state = sim.states[machine_id]
        if state["maintenance"]:
            machine_results.append({"machine_id": machine_id, "stored": 0, "skipped": "Simulator maintenance mode"})
            continue
        was_running, was_paused = state["running"], state["paused"]
        state["running"], state["paused"] = True, False
        try:
            records = sim.generate(machine_id, persist=False)
        finally:
            # Preserve a simulated shutdown fault; otherwise restore the exact
            # running/paused state the machine had before this one-shot snapshot.
            shutdown = not state["running"]
            state["running"], state["paused"] = (False, False) if shutdown else (was_running, was_paused)
        outbound.extend(records)
        machine_results.append({"machine_id": machine_id, "stored": len(records), "skipped": None})
    if outbound:
        await asyncio.to_thread(persist_fleet_round, outbound)
    queued = len(outbound)
    reading_ids = [str(row["reading_id"]) for row in outbound]
    attempted = await deliver_due_once(reading_ids=reading_ids, newest_limit=0, oldest_limit=0) if reading_ids else 0
    states = delivery_states(reading_ids)
    counts = {state: sum(value == state for value in states.values()) for state in ("DELIVERED", "PENDING", "FAILED")}
    if reading_ids and counts["DELIVERED"] == len(reading_ids):
        delivery_state = "DELIVERED"
    elif counts["FAILED"] and not counts["DELIVERED"]:
        delivery_state = "FAILED"
    elif counts["PENDING"] and not counts["DELIVERED"]:
        delivery_state = "QUEUED"
    elif counts["DELIVERED"]:
        delivery_state = "PARTIAL"
    else:
        delivery_state = "LOCAL_ONLY"
    return {"machine_count": len(req.machine_ids), "stored": len(outbound),
            "queued": queued, "delivery": {"state": delivery_state, "attempted": attempted,
            "delivered": counts["DELIVERED"], "pending": counts["PENDING"], "failed": counts["FAILED"]},
            "machines": machine_results}


@app.get("/api/v1/telemetry/history/{machine_id}")
def history(machine_id: str, limit: int = Query(1000, ge=1, le=10000),
            from_timestamp: datetime | None = None, to_timestamp: datetime | None = None):
    return _telemetry_history(machine_id, limit, from_timestamp, to_timestamp)

@app.post("/api/v1/simulation/start")
def start(req: StartRequest):
    require_machine(req.machine_id)
    state = sim.states[req.machine_id]
    if state["maintenance"]:
        raise HTTPException(409, "Complete simulator maintenance before starting production")
    if req.seed is not None:
        if state["running"]:
            raise HTTPException(409, "Stop and reset this machine before starting a seeded training run")
        sim.set_seed(req.machine_id, req.seed)
    state["running"] = True
    state["paused"] = False
    state["production_published"] = False
    # Save the first sample synchronously so the Simulator and FactoryPulse
    # show this machine as soon as Start returns, rather than waiting for the
    # background loop's first interval.
    records = sim.generate(req.machine_id, elapsed_seconds=0)
    if records:
        enqueue_records(records)
    event(req.machine_id, "START", "Simulation started")
    return {"status": "RUNNING", "stored": len(records), "seed": req.seed}

def dashboard_sample_machine_ids():
    """Choose one stable, roster-approved representative machine per plant."""
    selected = {}
    for machine_id, machine in MACHINES.items():
        selected.setdefault(machine["plant"], machine_id)
    return list(selected.values())

@app.post("/api/v1/simulation/start-dashboard-sample")
def start_dashboard_sample():
    machine_ids = dashboard_sample_machine_ids()
    started = []
    skipped = []
    outbound = []
    for machine_id in machine_ids:
        state = sim.states[machine_id]
        prior_state = (state["running"], state["paused"])
        if state["maintenance"]:
            skipped.append(machine_id)
            continue
        if not state["running"] or state["paused"]:
            state["running"] = True
            state["paused"] = False
            dashboard_sample_owned[machine_id] = prior_state
            started.append(machine_id)
            event(machine_id, "START", "Dashboard sample started for plant comparison")
        # Persist one initial snapshot per plant immediately. Subsequent
        # updates continue through the existing background loop and outbox.
        state["production_published"] = False
        outbound.extend(sim.generate(machine_id, elapsed_seconds=0))
    if outbound:
        enqueue_records(outbound)
    return {"status": "RUNNING", "machine_ids": machine_ids, "started_machine_ids": started,
            "skipped_maintenance_machine_ids": skipped,
            "started": len(started), "active": sum(bool(sim.states[mid]["running"] and not sim.states[mid]["paused"]) for mid in machine_ids),
            "plants": [MACHINES[machine_id]["plant"] for machine_id in machine_ids],
            "stored": len(outbound),
            "data_note": "Simulator training data; not measured factory production."}

@app.post("/api/v1/simulation/stop-dashboard-sample")
def stop_dashboard_sample():
    machine_ids = dashboard_sample_machine_ids()
    outbound = []
    stopped = 0
    for machine_id in machine_ids:
        state = sim.states[machine_id]
        prior_state = dashboard_sample_owned.get(machine_id)
        if prior_state and state["running"]:
            was_running, was_paused = prior_state
            if was_running:
                state["running"], state["paused"] = was_running, was_paused
            else:
                records = sim.generate(machine_id, force_status="STOPPED")
                outbound.extend(records)
                state["running"] = False
                state["paused"] = False
                event(machine_id, "STOP", "Dashboard sample stopped; final STOPPED snapshot stored")
            stopped += 1
        dashboard_sample_owned.pop(machine_id, None)
    if outbound:
        enqueue_records(outbound)
    return {"status": "STOPPED", "machine_ids": machine_ids, "stopped": stopped,
            "stored": len(outbound)}

@app.post("/api/v1/simulation/send")
async def send_now(req: ControlRequest):
    require_machine(req.machine_id)
    state=sim.states[req.machine_id]
    if state["maintenance"]:
        raise HTTPException(409, "Cannot send production telemetry while simulator maintenance is active")
    was_running,was_paused=state["running"],state["paused"]
    state["running"],state["paused"]=True,False
    try:
        records=sim.generate(req.machine_id, elapsed_seconds=0)
    finally:
        # A simulated machine-shutdown fault intentionally stops the engine;
        # do not accidentally restart it when the one-shot send returns.
        shutdown=not state["running"]
        state["running"],state["paused"]=(False,False) if shutdown else (was_running,was_paused)
    enqueue_records(records)
    return {"stored":len(records),"records":records}

@app.post("/api/v1/simulation/stop")
def stop(req: ControlRequest):
    require_machine(req.machine_id)
    dashboard_sample_owned.pop(req.machine_id, None)
    state=sim.states[req.machine_id]
    state["maintenance"] = False
    records=sim.generate(req.machine_id, force_status="STOPPED", elapsed_seconds=0)
    state["running"]=False; state["paused"]=False
    enqueue_records(records)
    event(req.machine_id,"STOP","Simulation stopped; final STOPPED snapshot stored")
    return {"status":"STOPPED","stored":len(records)}

@app.post("/api/v1/simulation/pause")
def pause(req: ControlRequest):
    require_machine(req.machine_id)
    state = sim.states[req.machine_id]
    if not state["running"] and not state["paused"]:
        raise HTTPException(409, "Start this machine before pausing or resuming it")

    if state["paused"]:
        state["paused"] = False
        records = sim.generate(req.machine_id, elapsed_seconds=0)
        action = "RESUME"
        detail = "Simulation resumed; current machine condition snapshot stored"
    else:
        state["paused"] = True
        records = sim.generate(req.machine_id, force_status="IDLE", elapsed_seconds=0)
        action = "PAUSE"
        detail = "Simulation paused; IDLE snapshot stored"

    enqueue_records(records)
    event(req.machine_id, action, detail)
    status = "STOPPED" if not state["running"] else "PAUSED" if state["paused"] else "RUNNING"
    return {"status":status, "stored":len(records)}
@app.post("/api/v1/simulation/production-mode")
def production_mode(req: ProductionModeRequest):
    require_machine(req.machine_id)
    state = sim.states[req.machine_id]
    if state["maintenance"]:
        raise HTTPException(409, "Complete simulator maintenance before changing production mode")
    sim.set_production_mode(req.machine_id, req.mode)
    records = sim.generate(req.machine_id, elapsed_seconds=0) if state["running"] and not state["paused"] else []
    if records:
        enqueue_records(records)
    return {"status": req.mode, "stored": len(records),
            "data_note": "Modeled Simulator training data; not measured factory production."}

@app.post("/api/v1/simulation/maintenance")
def maintenance(req: MaintenanceRequest):
    require_machine(req.machine_id)
    sim.set_maintenance(req.machine_id, req.enabled)
    status = "MAINTENANCE" if req.enabled else "IDLE"
    records = sim.generate(req.machine_id, force_status=status, elapsed_seconds=0)
    enqueue_records(records)
    return {"status": status, "stored": len(records),
            "data_note": "Simulator training state only; no FactoryPulse work order is changed."}

@app.post("/api/v1/simulation/fault")
def fault(req: FaultRequest):
    require_machine(req.machine_id)
    if sim.states[req.machine_id]["maintenance"]:
        raise HTTPException(409, "Complete simulator maintenance before starting a fault scenario")
    try: sim.set_fault(req.machine_id,req.fault_type)
    except ValueError as exc: raise HTTPException(422,str(exc))
    return {"fault":req.fault_type,"status":"started"}

@app.post("/api/v1/simulation/noise")
def noise(req: NoiseRequest):
    require_machine(req.machine_id); sim.states[req.machine_id]["noise"]=req.level
    event(req.machine_id,"NOISE",req.level); return {"noise":req.level}

@app.post("/api/v1/simulation/speed")
def speed(req: SpeedRequest):
    require_machine(req.machine_id); sim.states[req.machine_id]["speed"] = req.speed
    event(req.machine_id, "SPEED", req.speed); return {"speed":req.speed}

@app.post("/api/v1/simulation/reset")
def reset(req: ControlRequest):
    require_machine(req.machine_id); sim.states[req.machine_id]["running"]=False; sim.states[req.machine_id]["paused"]=False
    dashboard_sample_owned.pop(req.machine_id, None)
    sim.clear_seed(req.machine_id)
    sim.states[req.machine_id]["fault"]=None; sim.states[req.machine_id]["tick"]=0; sim.states[req.machine_id]["noise"]="OFF"
    sim.states[req.machine_id]["maintenance"] = False
    sim.states[req.machine_id]["production_mode"] = "nominal"
    sim.states[req.machine_id]["speed"]="real_time"; sim.states[req.machine_id]["elapsed"]=0.0
    sim.states[req.machine_id]["good_parts"]=0; sim.states[req.machine_id]["scrap_parts"]=0
    sim.states[req.machine_id]["production_elapsed"]=0.0
    sim.states[req.machine_id]["cycle_remaining"]=5.0; sim.states[req.machine_id]["last_cycle_time"]=None
    sim.states[req.machine_id]["production_published"]=False
    from .simulator.catalog import SENSORS
    sim.states[req.machine_id]["values"]={s:(v["min"]+v["max"])/2 for s,v in SENSORS[MACHINES[req.machine_id]["kind"]].items()}
    records=sim.generate(req.machine_id, force_status="STOPPED", elapsed_seconds=0)
    enqueue_records(records)
    event(req.machine_id,"RESET","Machine reset; zeroed production snapshot stored as STOPPED")
    return {"status":"RESET","stored":len(records)}

@app.get("/api/v1/simulation/events")
def simulation_events(machine_id: str | None = None, limit: int = Query(100, ge=1, le=1000)):
    if machine_id:
        require_machine(machine_id)
    with connect() as db:
        if machine_id:
            rows=db.execute("""SELECT event_type AS event, details, timestamp, machine_id FROM simulation_events WHERE machine_id=?
              UNION ALL SELECT 'FAULT: ' || fault_mode AS event, details, timestamp, machine_id FROM fault_events WHERE machine_id=?
              ORDER BY timestamp DESC LIMIT ?""",(machine_id,machine_id,limit))
        else:
            rows=db.execute("""SELECT event_type AS event, details, timestamp, machine_id FROM simulation_events
              UNION ALL SELECT 'FAULT: ' || fault_mode AS event, details, timestamp, machine_id FROM fault_events
              ORDER BY timestamp DESC LIMIT ?""",(limit,))
        return [with_display_name(r) for r in rows]


# Protected by the same backend API-key middleware as fleet controls.
from pydantic import BaseModel, Field, ConfigDict
from .simulator.operations import CONFIG as OPERATIONS_CONFIG
class OperationsAssumptions(BaseModel):
    model_config=ConfigDict(extra="forbid")
    motor_efficiency: float=Field(default=.9, ge=.1, le=1, allow_inf_nan=False)
    standby_kw: float=Field(default=1.2, ge=0, le=1000, allow_inf_nan=False)
    scrap_inr_per_part: float=Field(default=0, ge=0, le=1000000, allow_inf_nan=False)
    downtime_inr_per_hour: float=Field(default=0, ge=0, le=100000000, allow_inf_nan=False)
@app.get("/api/v1/simulation/operations-assumptions")
def get_operations_assumptions(): return sim.operations_assumptions
@app.post("/api/v1/simulation/operations-assumptions")
def set_operations_assumptions(body: OperationsAssumptions):
    import json
    from .simulator.operations import advance
    # Apply rates prospectively; cumulative time, output and costs remain intact.
    OPERATIONS_CONFIG.parent.mkdir(parents=True,exist_ok=True)
    temporary=OPERATIONS_CONFIG.with_suffix(".tmp")
    temporary.write_text(json.dumps(body.model_dump()),encoding="utf-8")
    temporary.replace(OPERATIONS_CONFIG)
    sim.operations_assumptions=body.model_dump()
    return sim.operations_assumptions

@app.post("/api/v1/simulation/operations-window/reset")
def reset_operations_window():
    # Only the model observation window is reset. Physical history, shift
    # counters, identities, delivery queue and machine control are preserved.
    for state in sim.states.values(): state.pop("operations_model", None)
    with connect() as db: save_runtime_checkpoint(sim.states,db)
    return {"reset_machines":len(sim.states),"production_counters_preserved":True}

@app.get("/api/v1/machines/{machine_id}/live")
def machine_live_details(machine_id: str, limit: int = Query(640, ge=32, le=960)):
    """Read-only bounded history plus per-ID receiver acknowledgement state."""
    require_machine(machine_id)
    history=_telemetry_history(machine_id,limit,None,None)
    states=delivery_states([row["reading_id"] for row in history])
    latest={}; summary={}
    for row in history:
        row["delivery_status"]=states.get(row["reading_id"],"NOT_QUEUED")
        summary[row["delivery_status"]]=summary.get(row["delivery_status"],0)+1
        latest.setdefault(row["sensor_name"],row)
    return {"machine":machine(machine_id),"latest":list(latest.values()),"history":history,
            "delivery_summary":summary,"delivery_paused":transmission_paused(),"sampling_interval_seconds":sampling_interval_seconds,
            "checked_at":datetime.now(timezone.utc).isoformat()}


@app.post('/api/v1/onboarding/register')
def onboard_machine(payload: dict):
    # Existing API-key middleware protects this operation. Never allow it unconfigured.
    if not api_key:raise HTTPException(503,'Configure Simulator API authentication before onboarding')
    import re,copy,json
    from .simulator.dynamic_registry import profiles,PROFILE_PATH
    identity=payload.get('identity') or {};mid=identity.get('machineId','')
    if not re.fullmatch(r'MCH-[0-9A-Za-z_-]{3,16}',mid):raise HTTPException(422,'Invalid machine identity')
    template=MACHINES.get(payload.get('template_machine_id'))
    if not template:raise HTTPException(422,'Choose an existing machine as sensor template')
    required=('machineCode','displayName','machineType','shopFloor','productionLine','plant')
    if any(not isinstance(identity.get(k),str) or not identity[k].strip() or len(identity[k])>255 for k in required):raise HTTPException(422,'Incomplete machine metadata')
    if mid in MACHINES:
        if MACHINES[mid].get('machine_code')!=identity['machineCode']:raise HTTPException(409,'Machine ID already has another code')
        return {'registered':True,'machine_id':mid,'already_registered':True,'started':bool(sim.states[mid]['running'])}
    saved=profiles()
    if len(saved)>=100:raise HTTPException(409,'Additional machine limit reached')
    machine=copy.deepcopy(template)
    machine.update(machine_id=mid,machine_code=identity['machineCode'],display_name=identity['displayName'],telemetry_key=identity['machineCode'],machine_type=identity['machineType'],department=identity['shopFloor'],production_line=identity['productionLine'],location=identity['shopFloor'],shop_floor=identity['shopFloor'],plant=identity['plant'],status='STOPPED')
    saved[mid]=machine;PROFILE_PATH.parent.mkdir(parents=True,exist_ok=True)
    temporary=PROFILE_PATH.with_suffix('.tmp');temporary.write_text(json.dumps(saved,indent=2),encoding='utf-8');temporary.replace(PROFILE_PATH)
    MACHINES[mid]=machine
    # Create only the new state; existing counters and running flags are preserved.
    sim.states[mid]=Simulator().states[mid]
    try:
        with connect() as db:
            db.execute('INSERT INTO machines VALUES (?,?,?,?,?,?) ON CONFLICT(machine_id) DO NOTHING',(mid,machine['machine_type'],machine['department'],machine['production_line'],machine['location'],'STOPPED'))
    except Exception:
        MACHINES.pop(mid,None);sim.states.pop(mid,None);saved.pop(mid,None)
        temporary.write_text(json.dumps(saved,indent=2),encoding='utf-8');temporary.replace(PROFILE_PATH)
        raise HTTPException(503,'Sender registration was not completed')
    return {'registered':True,'machine_id':mid,'already_registered':False,'started':False}


from .manual_scenarios import register as register_manual_scenarios
manual_scenarios = register_manual_scenarios(app, sim, persist_fleet_round, require_machine)
