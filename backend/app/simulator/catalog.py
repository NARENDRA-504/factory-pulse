"""Canonical FactoryPulse machine catalog and simulator sensor profiles."""

import json
from pathlib import Path


MASTER_PATH = Path(__file__).resolve().parents[3] / "machine-name.json"
REQUIRED_FIELDS = ("machineId", "machineCode", "displayName", "machineType", "plant",
                   "shopFloor", "productionLine", "telemetryKey")


def load_machine_master(path: Path = MASTER_PATH) -> list[dict]:
    """Load and validate the verbatim FactoryPulse machine master."""
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot load canonical machine master at {path}: {exc}") from exc
    if not isinstance(records, list) or not records:
        raise RuntimeError("Canonical machine master must be a non-empty JSON array")

    indexes = {field: set() for field in ("machineId", "machineCode", "telemetryKey")}
    machines = []
    for position, record in enumerate(records, 1):
        if not isinstance(record, dict):
            raise RuntimeError(f"Machine record {position} must be an object")
        missing = [field for field in REQUIRED_FIELDS if not isinstance(record.get(field), str) or not record[field].strip()]
        if missing:
            raise RuntimeError(f"Machine record {position} is missing valid fields: {', '.join(missing)}")
        for field in indexes:
            value = record[field]
            if value in indexes[field]:
                raise RuntimeError(f"Duplicate {field} {value!r} in canonical machine master")
            indexes[field].add(value)

        # The existing sensor simulation is retained. All canonical assets are
        # CNC equipment, so its existing motor-oriented sensor profile applies.
        machines.append({
            "machine_id": record["machineId"],
            "machine_code": record["machineCode"],
            "display_name": record["displayName"],
            "telemetry_key": record["telemetryKey"],
            "machine_type": record["machineType"],
            "department": record["shopFloor"],
            "production_line": record["productionLine"],
            "location": record["shopFloor"],
            "plant": record["plant"],
            "shop_floor": record["shopFloor"],
            "canonical_status": record.get("status"),
            "status": "STOPPED",
            "kind": "motor",
        })
    return machines


# Preserve the complete catalog and historical database rows. Only the explicit
# available roster can be selected or generate new telemetry.
ALL_MACHINE_RECORDS = load_machine_master()
ROSTER_PATH = Path(__file__).resolve().parents[3] / 'available-machine-ids.json'
_available_ids = json.loads(ROSTER_PATH.read_text(encoding='utf-8'))['machine_ids']
if not _available_ids or len(_available_ids) != len(set(_available_ids)):
    raise RuntimeError('Available machine roster is invalid')
_known_ids = {machine['machine_id'] for machine in ALL_MACHINE_RECORDS}
if not set(_available_ids).issubset(_known_ids):
    raise RuntimeError('Available roster contains unknown machine IDs')
MACHINE_RECORDS = [machine for machine in ALL_MACHINE_RECORDS if machine['machine_id'] in _available_ids]
MACHINES = {machine["machine_id"]: machine for machine in MACHINE_RECORDS}
MACHINES_BY_CODE = {machine["machine_code"]: machine for machine in MACHINE_RECORDS}
MACHINES_BY_TELEMETRY_KEY = {machine["telemetry_key"]: machine for machine in MACHINE_RECORDS}


def get_machine(machine_id: str) -> dict | None:
    return MACHINES.get(machine_id)


def get_machine_by_code(machine_code: str) -> dict | None:
    return MACHINES_BY_CODE.get(machine_code)


def get_machine_by_telemetry_key(telemetry_key: str) -> dict | None:
    return MACHINES_BY_TELEMETRY_KEY.get(telemetry_key)


SENSORS = {
"battery": {"Temperature":{"min":25,"max":70,"unit":"°C","step":.7},"Voltage":{"min":350,"max":420,"unit":"V","step":2},"Current":{"min":20,"max":120,"unit":"A","step":4},"Battery SOC":{"min":0,"max":100,"unit":"%","step":1},"Battery SOH":{"min":70,"max":100,"unit":"%","step":.15},"Coolant Flow":{"min":10,"max":40,"unit":"L/min","step":.8},"Pressure":{"min":2,"max":5,"unit":"bar","step":.08}},
"motor": {"Motor Temperature":{"min":25,"max":90,"unit":"°C","step":.8},"Temperature":{"min":25,"max":70,"unit":"°C","step":.7},"Vibration":{"min":.5,"max":5,"unit":"mm/s","step":.15},"RPM":{"min":1000,"max":5000,"unit":"RPM","step":45},"Torque":{"min":20,"max":150,"unit":"Nm","step":2},"Current":{"min":20,"max":120,"unit":"A","step":3},"Voltage":{"min":350,"max":420,"unit":"V","step":2},"Pressure":{"min":2,"max":8,"unit":"bar","step":.08},"Coolant Flow":{"min":10,"max":40,"unit":"L/min","step":.8}},
"weld": {"Temperature":{"min":25,"max":70,"unit":"°C","step":.7},"Current":{"min":20,"max":120,"unit":"A","step":3},"Voltage":{"min":350,"max":420,"unit":"V","step":2},"Pressure":{"min":2,"max":5,"unit":"bar","step":.08}},
"conveyor": {"Temperature":{"min":25,"max":70,"unit":"°C","step":.5},"Vibration":{"min":.5,"max":5,"unit":"mm/s","step":.12},"RPM":{"min":1000,"max":5000,"unit":"RPM","step":35},"Current":{"min":20,"max":120,"unit":"A","step":2}},
"utility": {"Temperature":{"min":25,"max":70,"unit":"°C","step":.6},"Pressure":{"min":2,"max":5,"unit":"bar","step":.06},"Coolant Flow":{"min":10,"max":40,"unit":"L/min","step":.5},"Current":{"min":20,"max":120,"unit":"A","step":2}},
"quality": {"Temperature":{"min":25,"max":70,"unit":"°C","step":.5},"Voltage":{"min":350,"max":420,"unit":"V","step":2},"Pressure":{"min":2,"max":5,"unit":"bar","step":.06},"Vibration":{"min":.5,"max":5,"unit":"mm/s","step":.12}}
}

# Dedicated modeled coolant sensor; never reuse machine temperature as coolant.
for _sensor_group in SENSORS.values():
    if "Coolant Flow" in _sensor_group:
        _sensor_group.setdefault("Coolant Temperature", {"min": 18, "max": 35, "unit": "°C", "step": .15})

# Explicit additional registrations do not change the canonical 40-machine roster.
from .dynamic_registry import load_custom
load_custom(MACHINES)
