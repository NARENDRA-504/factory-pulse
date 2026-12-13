import random
import hashlib
import math
import uuid
from datetime import datetime, timezone, timedelta
from .catalog import MACHINES, SENSORS
from .operations import advance, assumptions
from ..database.db import save_records, event

NOISE_RATE = {"OFF": 0, "LOW": .05, "MEDIUM": .10, "HIGH": .20}
FAULTS = ["Battery Overheating", "Motor Vibration", "Excessive Torque", "Voltage Abnormality", "Cooling Flow Low", "Hydraulic Pressure Low", "Motor Temperature High", "Machine Shutdown", "Sensor Failure"]
VIRTUAL_SHIFT_TARGET = 120
VIRTUAL_SHIFT_HOURS = 12
VIRTUAL_TARGET_CYCLE_SECONDS = VIRTUAL_SHIFT_HOURS * 3600 / VIRTUAL_SHIFT_TARGET
VIRTUAL_CYCLE_MIN_SECONDS = VIRTUAL_TARGET_CYCLE_SECONDS
VIRTUAL_CYCLE_MAX_SECONDS = VIRTUAL_TARGET_CYCLE_SECONDS
VIRTUAL_SCRAP_PROBABILITY = .02
PRODUCTION_UNITS = {
    "Good Parts": ("parts", 0, VIRTUAL_SHIFT_TARGET),
    "Scrap Parts": ("parts", 0, VIRTUAL_SHIFT_TARGET),
    "Shift Target": ("parts", VIRTUAL_SHIFT_TARGET, VIRTUAL_SHIFT_TARGET),
    "Cycle Time": ("s/cycle", VIRTUAL_CYCLE_MIN_SECONDS, VIRTUAL_CYCLE_MAX_SECONDS),
    "Target Cycle Time": ("s/cycle", VIRTUAL_TARGET_CYCLE_SECONDS, VIRTUAL_TARGET_CYCLE_SECONDS),
    "Simulated Quality": ("%", 0, 100),
    "Simulated Performance": ("%", 0, 150),
}

class Simulator:
    def __init__(self):
        self.states = {mid: {
            "running": False, "paused": False, "noise": "OFF", "fault": None,
            "speed": "real_time", "elapsed": 0.0, "sample_elapsed": 0.0, "tick": 0,
            "values": {s: v["min"] + (v["max"] - v["min"]) * (0.35 + int.from_bytes(hashlib.sha256(f"{mid}:{s}".encode()).digest()[:4], "big") / 4294967295 * 0.30) for s, v in SENSORS[m["kind"]].items()},
            "good_parts": 0, "scrap_parts": 0, "production_elapsed": 0.0,
            "cycle_remaining": VIRTUAL_TARGET_CYCLE_SECONDS, "last_cycle_time": None,
            "production_published": False, "scenario_seed": None,
            "production_mode": "nominal", "maintenance": False,
        } for mid, m in MACHINES.items()}
        self._randomizers = {}
        self.operations_assumptions = assumptions()

    def set_seed(self, machine_id, seed):
        """Use a session-local random stream for repeatable training runs."""
        self._randomizers[machine_id] = random.Random(seed)
        self.states[machine_id]["scenario_seed"] = seed

    def clear_seed(self, machine_id):
        self._randomizers.pop(machine_id, None)
        self.states[machine_id]["scenario_seed"] = None

    def _production_readings(self, machine_id, machine, state, status, include_cycle=False):
        readings = [
            ("Good Parts", state["good_parts"]),
            ("Scrap Parts", state["scrap_parts"]),
            ("Shift Target", VIRTUAL_SHIFT_TARGET),
            ("Target Cycle Time", VIRTUAL_TARGET_CYCLE_SECONDS),
            # Explicit nulls clear previous-run measurements at the receiver.
            ("Cycle Time", state["last_cycle_time"]),
        ]
        completed_parts = state["good_parts"] + state["scrap_parts"]
        readings.append(("Simulated Quality", round(state["good_parts"] / completed_parts * 100, 2) if completed_parts > 0 else None))
        readings.append(("Simulated Performance", round(VIRTUAL_TARGET_CYCLE_SECONDS / state["last_cycle_time"] * 100, 2) if state["last_cycle_time"] else None))
        records = []
        for name, value in readings:
            unit, minimum, maximum = PRODUCTION_UNITS[name]
            records.append({
                "reading_id": f"READ-{uuid.uuid4().hex.upper()}",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "machine_id": machine_id, "machine_type": machine["machine_type"],
                "department": machine["department"], "production_line": machine["production_line"],
                "sensor_name": name, "sensor_unit": unit, "sensor_value": value,
                "expected_min": minimum, "expected_max": maximum,
                "machine_status": status, "data_quality": "GOOD", "fault_mode": state["fault"],
            })
        return records

    def generate(self, machine_id, force_status=None, elapsed_seconds=0.5, *, persist=True, overrides=None):
        machine = MACHINES[machine_id]
        state = self.states[machine_id]
        rng = self._randomizers.get(machine_id, random)
        if force_status is None and (not state["running"] or state["paused"] or state["maintenance"]):
            return []
        state["tick"] += 1
        tick = state["tick"]
        status = "MAINTENANCE" if state["maintenance"] else "WARNING" if state["fault"] else "NORMAL"
        fault = state["fault"]
        records = []
        for name, spec in SENSORS[machine["kind"]].items():
            prev = state["values"][name]
            midpoint = (spec["min"] + spec["max"]) / 2
            value = prev + rng.uniform(-spec["step"], spec["step"]) * .22 + (midpoint - prev) * .035
            key = (fault or "").lower()
            if "overheat" in key and name == "Temperature": value += min(7, tick * .9)
            if "motor vibration" in key and name == "Vibration": value += min(6, tick * .65)
            if "torque" in key and name == "Torque": value += min(100, tick * 5)
            if "voltage" in key and name == "Voltage": value += min(45, tick * 3.8)
            if "cooling" in key and name == "Coolant Flow": value -= min(22, tick * .45)
            if "hydraulic pressure" in key and name == "Pressure": value -= min(5.5, tick * .22)
            if "motor temperature" in key and name == "Motor Temperature": value += min(50, tick * 2.5)
            elif "motor temperature" in key and name == "Temperature": value += min(35, tick * 1.5)
            if overrides and name in overrides and isinstance(overrides[name],(int,float)):
                value=float(overrides[name])
            value = round(value, 2)
            state["values"][name] = value
            if value < spec["min"] or value > spec["max"]: status = "CRITICAL"
            elif status == "NORMAL" and value > spec["min"] + .88 * (spec["max"] - spec["min"]): status = "WARNING"
            quality = "GOOD"
            if rng.random() < NOISE_RATE[state["noise"]]:
                quality = "NOISY"
                kind = rng.choice(["missing", "invalid", "extreme", "spike", "small", "error", "late"])
                if kind == "missing": value = None
                elif kind == "invalid": value = -999
                elif kind == "extreme": value = 999999
                elif kind == "spike": value = round(spec["max"] * 2.2, 2)
                elif kind == "error": value = "ERROR"
                elif kind == "small": value = round(value + rng.uniform(-spec["step"], spec["step"]), 2)
            if fault == "Sensor Failure" and name == next(iter(SENSORS[machine["kind"]])):
                value = None
            if overrides and name in overrides and overrides[name] is None:
                value=None;quality="NOISY"
            stamp = datetime.now(timezone.utc)
            if quality == "NOISY" and rng.random() < .12:
                stamp -= timedelta(seconds=rng.randint(2, 30))
            record = {
                "reading_id": f"READ-{uuid.uuid4().hex.upper()}", "timestamp": stamp.isoformat(),
                "machine_id": machine_id, "machine_type": machine["machine_type"],
                "department": machine["department"], "production_line": machine["production_line"],
                "sensor_name": name, "sensor_unit": spec["unit"], "sensor_value": value,
                "expected_min": spec["min"], "expected_max": spec["max"],
                "machine_status": status, "data_quality": quality, "fault_mode": fault,
            }
            records.append(record)
            if quality == "NOISY" and rng.random() < NOISE_RATE[state["noise"]] * .5:
                records.append(dict(record))

        if machine["kind"] == "motor":
            # Simulator-derived mechanical shaft power from the emitted Torque
            # and RPM rows. This is not an electrical meter or energy reading.
            source_rows = {
                name: [row for row in records if row["sensor_name"] == name]
                for name in ("Torque", "RPM")
            }
            inputs = [rows[-1] for rows in source_rows.values() if rows]
            input_ok = (
                len(inputs) == 2
                and all(row.get("data_quality") == "GOOD" for row in inputs)
                and all(
                    isinstance(row.get("sensor_value"), (int, float))
                    and not isinstance(row.get("sensor_value"), bool)
                    and math.isfinite(row["sensor_value"])
                    for row in inputs
                )
            )
            torque_spec = SENSORS[machine["kind"]]["Torque"]
            rpm_spec = SENSORS[machine["kind"]]["RPM"]
            power_min = torque_spec["min"] * rpm_spec["min"] / 9549
            power_max = torque_spec["max"] * rpm_spec["max"] / 9549
            power = round(inputs[0]["sensor_value"] * inputs[1]["sensor_value"] / 9549, 2) if input_ok else None
            records.append({
                "reading_id": f"READ-{uuid.uuid4().hex.upper()}",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "machine_id": machine_id, "machine_type": machine["machine_type"],
                "department": machine["department"], "production_line": machine["production_line"],
                "sensor_name": "Motor Power", "sensor_unit": "kW", "sensor_value": power,
                "expected_min": round(power_min, 2), "expected_max": round(power_max, 2),
                "machine_status": status,
                "data_quality": "GOOD" if input_ok else "NOISY", "fault_mode": fault,
            })

            # A transparent training proxy for the dashboard: percentage of the
            # Simulator's configured torque range. This is not a measured VFD
            # or electrical motor-load value. Preserve noisy source quality.
            torque_rows = [row for row in records if row["sensor_name"] == "Torque"]
            torque_row = torque_rows[-1] if torque_rows else None
            torque_value = torque_row.get("sensor_value") if torque_row else None
            torque_ok = (
                torque_row is not None
                and torque_row.get("data_quality") == "GOOD"
                and isinstance(torque_value, (int, float))
                and not isinstance(torque_value, bool)
                and math.isfinite(torque_value)
            )
            torque_span = torque_spec["max"] - torque_spec["min"]
            load = round((torque_value - torque_spec["min"]) / torque_span * 100, 2) if torque_ok else None
            records.append({
                "reading_id": f"READ-{uuid.uuid4().hex.upper()}",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "machine_id": machine_id, "machine_type": machine["machine_type"],
                "department": machine["department"], "production_line": machine["production_line"],
                "sensor_name": "Motor Load", "sensor_unit": "%", "sensor_value": load,
                "expected_min": 0, "expected_max": 100,
                "machine_status": status,
                "data_quality": "GOOD" if torque_ok else "NOISY", "fault_mode": fault,
            })

        # Shift progress is explicitly modelled training data, not a sensor
        # measurement or a verified factory production record.
        # Establish the window baseline before this round can complete a part.
        advance(state, [], 0, status, machine, self.operations_assumptions)
        cycle_completed = False
        if force_status is None and fault != "Machine Shutdown" and not state["maintenance"]:
            state["production_elapsed"] += elapsed_seconds
            state["cycle_remaining"] -= elapsed_seconds
            cycle_min, cycle_max = (VIRTUAL_TARGET_CYCLE_SECONDS * 1.2, VIRTUAL_TARGET_CYCLE_SECONDS * 1.4) if state["production_mode"] == "reduced_performance" else (VIRTUAL_CYCLE_MIN_SECONDS, VIRTUAL_CYCLE_MAX_SECONDS)
            scrap_probability = .30 if state["production_mode"] == "production_defects" else VIRTUAL_SCRAP_PROBABILITY
            while state["cycle_remaining"] <= 0:
                cycle_time = round(rng.uniform(cycle_min, cycle_max), 2)
                state["last_cycle_time"] = cycle_time
                state["cycle_remaining"] += cycle_time
                if rng.random() < scrap_probability:
                    state["scrap_parts"] += 1
                else:
                    state["good_parts"] += 1
                cycle_completed = True

        stopped_by_fault = fault == "Machine Shutdown" and force_status in (None, "IDLE")
        if force_status == "IDLE":
            # Pausing publishes a snapshot without hiding an active fault.
            terminal_status = "STOPPED" if stopped_by_fault else status if status != "NORMAL" else "IDLE"
        else:
            terminal_status = force_status or ("STOPPED" if stopped_by_fault else None)
        if terminal_status:
            for record in records:
                record["machine_status"] = terminal_status
            status = terminal_status
        else:
            # One generated sensor round represents one consistent machine state.
            for record in records:
                record["machine_status"] = status

        # Always write a final production snapshot for explicit stop/reset, and
        # publish counters every sensor round. An unchanged counter is a fresh
        # snapshot, never an extra part. This also keeps status/quality current.
        if records or terminal_status or not state["production_published"] or cycle_completed:
            records.extend(self._production_readings(
                machine_id, machine, state, status,
                include_cycle=terminal_status is not None or cycle_completed,
            ))
            state["production_published"] = True

        records.extend(advance(state, records, elapsed_seconds, status, machine, self.operations_assumptions))

        if stopped_by_fault:
            state["running"] = False
            event(machine_id, "SHUTDOWN", "Machine stopped by simulated shutdown fault")

        if persist:
            save_records(records)
        for row in records if persist else []:
            print(f"{row['timestamp']} {machine_id} {row['reading_id']} {row['sensor_name']} {row['sensor_value']} {row['data_quality']} {row['machine_status']} {fault or '-'} STORED")
        return records

    def set_production_mode(self, machine_id, mode):
        if mode not in {"nominal", "reduced_performance", "production_defects"}:
            raise ValueError("Unknown production training mode")
        state = self.states[machine_id]
        state["production_mode"] = mode
        state["cycle_remaining"] = VIRTUAL_TARGET_CYCLE_SECONDS * 1.3 if mode == "reduced_performance" else VIRTUAL_TARGET_CYCLE_SECONDS
        event(machine_id, "PRODUCTION_MODE", mode, True)

    def set_maintenance(self, machine_id, enabled):
        state = self.states[machine_id]
        state["maintenance"] = bool(enabled)
        state["running"] = False
        state["paused"] = False
        event(machine_id, "MAINTENANCE" if enabled else "MAINTENANCE_COMPLETE",
              "Simulator training maintenance state; this does not create or close a FactoryPulse work order", True)

    def set_fault(self, machine_id, fault):
        if fault not in FAULTS: raise ValueError("Unknown fault type")
        self.states[machine_id]["fault"] = fault
        self.states[machine_id]["tick"] = 0
        event(machine_id, fault, "Fault scenario started", True)
        event(machine_id, "FAULT", fault)
