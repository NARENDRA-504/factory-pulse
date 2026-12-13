"""Strict seven-sensor validation, alignment, unit checking, and telemetry fingerprinting for FactoryPulse ML."""
import datetime as dt
import hashlib
import json
import math
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .health_model import FEATURES


MOTOR_LOAD_PROXY_CAVEAT = (
    "Motor Load (%) in the simulator is derived from the configured torque range rather than "
    "direct electrical VFD load; domain shift must be reviewed by an engineer."
)


def parse_utc_timestamp(value: Any) -> dt.datetime:
    if isinstance(value, dt.datetime):
        parsed = value
    else:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def coerce_sensor_numeric(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            num = float(raw)
            return num if math.isfinite(num) else None
        except ValueError:
            return None
    return None


def compute_telemetry_signature(
    machine_id: str,
    sensor_inputs: Dict[str, Dict[str, Any]],
    model_version: Any = None,
    model_sha256: Optional[str] = None,
) -> str:
    canonical_items = []
    for key in sorted(sensor_inputs):
        entry = sensor_inputs[key]
        canonical_items.append([
            key,
            entry.get("reading_id"),
            entry.get("timestamp"),
            round(float(entry["value"]), 6),
        ])
    payload = json.dumps(
        {
            "machine_id": machine_id,
            "model_version": model_version,
            "model_sha256": model_sha256 or "",
            "sensors": canonical_items,
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_and_prepare_ml_features(
    machine_id: str,
    rows: Iterable[Dict[str, Any]],
    now: dt.datetime,
    *,
    stale_seconds: int = 30,
    alignment_seconds: int = 5,
    expected_features: Dict[str, Tuple[str, str]] = FEATURES,
) -> Dict[str, Any]:
    """Validate single-machine telemetry rows against the strict 7-feature ML contract.

    Preserves all raw telemetry fields without modification or synthetic imputation.
    """
    row_list = [dict(r) for r in rows]
    distinct_machines = {r.get("machine_id") for r in row_list if r.get("machine_id")}
    if len(distinct_machines) > 1 or (distinct_machines and machine_id not in distinct_machines):
        return {
            "valid": False,
            "status": "insufficient_data",
            "reason_code": "mixed_or_mismatched_machine_id",
            "missing_or_invalid_sensors": [s for s, _u in expected_features.values()],
            "validation_reasons": {"batch": "mixed_or_mismatched_machine_id"},
            "data_quality": "INVALID_BATCH",
            "alert_eligible": False,
            "notice": "A prediction must evaluate readings for one matching machine only.",
        }

    by_sensor: Dict[str, Dict[str, Any]] = {}
    for row in row_list:
        name = row.get("sensor_name")
        if not name:
            continue
        prev = by_sensor.get(name)
        if prev is None or str(row.get("timestamp", "")) > str(prev.get("timestamp", "")):
            by_sensor[name] = row

    observed_statuses = {r.get("machine_status") for r in by_sensor.values() if r.get("machine_status")}
    if observed_statuses.intersection({"STOPPED", "MAINTENANCE"}):
        return {
            "valid": False,
            "status": "not_applicable",
            "reason_code": "machine_stopped_or_maintenance",
            "observed_statuses": sorted(observed_statuses),
            "missing_or_invalid_sensors": [],
            "validation_reasons": {"machine_status": ",".join(sorted(observed_statuses))},
            "data_quality": "GOOD" if all(r.get("data_quality") == "GOOD" for r in by_sensor.values()) else "MIXED",
            "alert_eligible": False,
            "notice": "Machine is stopped or in maintenance. ML predictions are not evaluated for stopped equipment.",
        }

    missing: List[str] = []
    validation_reasons: Dict[str, str] = {}
    values: Dict[str, float] = {}
    stamps: List[dt.datetime] = []
    sensor_inputs: Dict[str, Dict[str, Any]] = {}
    reading_ids: List[Any] = []
    qualities: List[str] = []

    for feature_key, (sensor_name, expected_unit) in expected_features.items():
        row = by_sensor.get(sensor_name)
        if not row:
            missing.append(sensor_name)
            validation_reasons[sensor_name] = "missing_channel"
            continue

        qualities.append(str(row.get("data_quality") or "UNKNOWN"))
        try:
            stamp = parse_utc_timestamp(row["timestamp"])
        except (KeyError, ValueError, TypeError):
            missing.append(sensor_name)
            validation_reasons[sensor_name] = "invalid_timestamp"
            continue

        age_s = (now - stamp).total_seconds()
        if age_s < 0:
            missing.append(sensor_name)
            validation_reasons[sensor_name] = "future_timestamp"
            continue
        if age_s > stale_seconds:
            missing.append(sensor_name)
            validation_reasons[sensor_name] = f"stale_reading_{round(age_s, 1)}s"
            continue
        if row.get("data_quality") != "GOOD":
            missing.append(sensor_name)
            validation_reasons[sensor_name] = f"quality_{row.get('data_quality') or 'unknown'}"
            continue
        if row.get("sensor_unit") != expected_unit:
            missing.append(sensor_name)
            validation_reasons[sensor_name] = f"unit_mismatch_{row.get('sensor_unit')}_expected_{expected_unit}"
            continue

        numeric = coerce_sensor_numeric(row.get("sensor_value"))
        if numeric is None:
            missing.append(sensor_name)
            validation_reasons[sensor_name] = "non_numeric_or_nan"
            continue

        values[feature_key] = numeric
        stamps.append(stamp)
        reading_ids.append(row.get("reading_id"))
        sensor_inputs[feature_key] = {
            "sensor_name": sensor_name,
            "sensor_unit": expected_unit,
            "value": numeric,
            "timestamp": stamp.isoformat(),
            "reading_id": row.get("reading_id"),
            "machine_status": row.get("machine_status"),
            "fault_mode": row.get("fault_mode"),
            "expected_min": row.get("expected_min"),
            "expected_max": row.get("expected_max"),
        }

    alignment_span_s = round((max(stamps) - min(stamps)).total_seconds(), 3) if len(stamps) >= 2 else 0.0
    if missing:
        overall_quality = "GOOD" if qualities and all(q == "GOOD" for q in qualities) else ("NOISY" if "NOISY" in qualities else "INCOMPLETE")
        return {
            "valid": False,
            "status": "insufficient_data",
            "reason_code": "missing_or_invalid_sensors",
            "missing_or_invalid_sensors": missing,
            "validation_reasons": validation_reasons,
            "alignment_span_seconds": alignment_span_s,
            "data_quality": overall_quality,
            "alert_eligible": False,
            "latest_reading_at": max(stamps).isoformat() if stamps else None,
            "notice": f"Requires all seven GOOD, correctly unit-labeled readings within {stale_seconds}s, aligned within {alignment_seconds}s.",
        }

    if stamps and alignment_span_s > alignment_seconds:
        validation_reasons["_alignment"] = f"window_exceeded_{alignment_span_s}s_max_{alignment_seconds}s"
        return {
            "valid": False,
            "status": "insufficient_data",
            "reason_code": "misaligned_channels",
            "missing_or_invalid_sensors": [],
            "validation_reasons": validation_reasons,
            "alignment_span_seconds": alignment_span_s,
            "data_quality": "GOOD",
            "alert_eligible": False,
            "latest_reading_at": max(stamps).isoformat(),
            "notice": f"Sensor channels misaligned by {alignment_span_s}s (max {alignment_seconds}s).",
        }

    is_idle = observed_statuses == {"IDLE"}
    return {
        "valid": True,
        "status": "eligible",
        "feature_values": values,
        "sensor_inputs": sensor_inputs,
        "reading_ids": reading_ids,
        "telemetry_timestamp": max(stamps),
        "latest_reading_at": max(stamps).isoformat(),
        "alignment_span_seconds": alignment_span_s,
        "data_quality": "GOOD",
        "observed_statuses": sorted(observed_statuses),
        "is_idle": is_idle,
        "alert_eligible": not is_idle,
        "motor_load_proxy_caveat": MOTOR_LOAD_PROXY_CAVEAT,
        "validation_reasons": {"idle": "Machine in IDLE state; alert auto-escalation suppressed"} if is_idle else {},
    }
