"""Observed-window training inputs; never certified electrical or financial data."""
import json, math, uuid
from pathlib import Path
from datetime import datetime, timezone
CONFIG = Path(__file__).resolve().parents[3] / "data" / "operations-assumptions.json"
DEFAULTS = {"motor_efficiency": .9, "standby_kw": 1.2, "scrap_inr_per_part": 0., "downtime_inr_per_hour": 0.}
UNITS = {"Model Planned Time":"s", "Model Run Time":"s", "Model Down Time":"s", "Model Ideal Time":"s", "Model Window Good":"parts", "Model Window Scrap":"parts", "Model Electrical Power":"kW", "Model Electrical Energy":"kWh", "Model Scrap Cost":"INR", "Model Downtime Loss":"INR", "Model Motor Efficiency":"%", "Model Scrap Unit Cost":"INR/part", "Model Downtime Hour Cost":"INR/h"}
def assumptions():
    try:
        data=json.loads(CONFIG.read_text())
        values={k:float(data.get(k,v)) for k,v in DEFAULTS.items()}
        if not all(math.isfinite(v) for v in values.values()) or not .1<=values["motor_efficiency"]<=1 or not 0<=values["standby_kw"]<=1000 or not 0<=values["scrap_inr_per_part"]<=1000000 or not 0<=values["downtime_inr_per_hour"]<=100000000: return dict(DEFAULTS)
        return values
    except (OSError, ValueError, TypeError): return dict(DEFAULTS)
def advance(state, records, elapsed, status, machine, config):
    # Baseline old counters at the start of this observation window.
    m=state.setdefault("operations_model", {"planned":0., "run":0., "ideal":0., "energy":0., "energy_seconds":0., "scrap_cost":0., "loss":0., "last_good":state["good_parts"], "last_scrap":state["scrap_parts"], "good":0, "scrap":0})
    dt=max(0.,float(elapsed))
    running=status in ("NORMAL","WARNING","CRITICAL") and state["running"] and not state["paused"] and not state["maintenance"]
    m["planned"]+=dt
    if running:
        m["run"]+=dt
        cycle=state["last_cycle_time"] or 360
        if state["production_mode"]=="reduced_performance" and cycle<=360: cycle=468
        m["ideal"]+=dt*min(1.,360/cycle)
    dg=max(0,state["good_parts"]-m["last_good"]); ds=max(0,state["scrap_parts"]-m["last_scrap"])
    m["good"]+=dg; m["scrap"]+=ds
    m["last_good"]=state["good_parts"]; m["last_scrap"]=state["scrap_parts"]
    m["scrap_cost"]+=ds*config["scrap_inr_per_part"]
    m["loss"]+=(0 if running else dt)*config["downtime_inr_per_hour"]/3600
    shaft=next((r for r in records if r["sensor_name"]=="Motor Power"),None)
    power=config["standby_kw"] if not running else (shaft["sensor_value"]/config["motor_efficiency"] if shaft and shaft["data_quality"]=="GOOD" and isinstance(shaft["sensor_value"],(int,float)) and shaft["sensor_value"]>=0 else None)
    if power is not None:
        m["energy"]+=power*dt/3600; m["energy_seconds"]+=dt
    complete=abs(m["planned"]-m["energy_seconds"])<.001
    values=[m["planned"],m["run"],m["planned"]-m["run"],m["ideal"],m["good"],m["scrap"],power,m["energy"] if complete else None,m["scrap_cost"] if config["scrap_inr_per_part"] else None,m["loss"] if config["downtime_inr_per_hour"] else None,config["motor_efficiency"]*100,config["scrap_inr_per_part"] or None,config["downtime_inr_per_hour"] or None]
    stamp=datetime.now(timezone.utc).isoformat()
    return [{"reading_id":"READ-"+uuid.uuid4().hex.upper(), "timestamp":stamp,"machine_id":machine["machine_id"],"machine_type":machine["machine_type"],"department":machine["department"],"production_line":machine["production_line"],"sensor_name":name,"sensor_unit":unit,"sensor_value":round(value,6) if value is not None else None,"expected_min":0,"expected_max":1000000000,"machine_status":status,"data_quality":"GOOD","fault_mode":state["fault"]} for (name,unit),value in zip(UNITS.items(),values)]
