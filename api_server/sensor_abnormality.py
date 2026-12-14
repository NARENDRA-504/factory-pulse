"""Phase 6: Intelligent Sensor Abnormality & Multi-Sensor Pattern Analytics.

Strictly separates three independent detection mechanisms:
  A. Threshold Rule      - Validated machine-specific or reading-level expected_min..expected_max violations.
  B. ML Prediction       - Balanced Random Forest v2 early-warning predictions (preserved & release-gated).
  C. Sensor Anomaly Analytics - Multi-sample trends and cross-sensor combinations across the 7 physical channels.

Design guarantees:
- Pure Python stdlib module (no mandatory web framework dependency) so it runs identically inside FastAPI
  workers, read-only Assistant SQL tools, and isolated stdlib unit test suites.
- Never fabricates missing operating limits, never invents missing readings, and never claims a physical failure
  proof; cross-sensor patterns are surfaced strictly as potential abnormalities requiring engineering inspection.
- Never alters raw telemetry or enables automatic ML alerts.
"""
import datetime as dt
import json
import math
import statistics
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

SUPPORTED_CHANNELS: Dict[str, str] = {
    "Temperature": "°C",
    "Vibration": "mm/s",
    "RPM": "RPM",
    "Current": "A",
    "Motor Load": "%",
    "Pressure": "bar",
    "Coolant Flow": "L/min",
}

DETECTION_SOURCES = {
    "THRESHOLD": "Threshold Rule",
    "ML": "ML Prediction",
    "ANALYTICS": "Sensor Anomaly Analytics",
}

CHANNEL_INSPECTIONS: Dict[str, Dict[str, str]] = {
    "Temperature": {
        "above_max": "Inspect spindle cooling circuit, coolant temperature, bearing lubrication flow, and cutting duty cycle.",
        "below_min": "Verify temperature sensor probe seating, ambient warmup state, and transmitter scaling.",
    },
    "Vibration": {
        "above_max": "Inspect cutting tool wear/chipping, toolholder runout, spindle bearings, and fixture clamping rigidity.",
        "below_min": "Verify accelerometer mounting tightness and signal cable continuity while spindle is under load.",
    },
    "RPM": {
        "above_max": "Inspect spindle drive frequency setpoint, encoder feedback, and CNC program speed override.",
        "below_min": "Inspect spindle drive belt tension, VFD slip/fault log, and excessive mechanical cutting drag.",
    },
    "Current": {
        "above_max": "Inspect motor phase balance, cutting depth/feed load, spindle bearing drag, and drive overcurrent logs.",
        "below_min": "Verify CT/current transducer scaling and confirm whether spindle is idling or uncoupled.",
    },
    "Motor Load": {
        "above_max": "Inspect cutting tool sharpness, material feed rate, and mechanical axis binding (note: Motor Load is a torque-range proxy).",
        "below_min": "Check torque-proxy scaling and verify expected cutting engagement for active operation.",
    },
    "Pressure": {
        "above_max": "Inspect downstream coolant/hydraulic filters, relief valve cracking pressure, and return line obstructions.",
        "below_min": "Inspect supply pump output, reservoir fluid level, pressure regulator, and hose fittings for leaks.",
    },
    "Coolant Flow": {
        "above_max": "Inspect bypass/relief valve setting and flowmeter calibration.",
        "below_min": "Inspect coolant pump priming, strainer/filter blockage, nozzle clogging, and supply valve position.",
    },
}

MOTOR_LOAD_CAVEAT = (
    "Simulator Motor Load (%) is derived from configured torque range rather than direct electrical VFD load; "
    "corroborate alongside Current (A) and physical machine checks."
)

ACTIVE_OPERATING_STATUSES = {"NORMAL", "WARNING", "CRITICAL"}
NON_OPERATING_STATUSES = {"STOPPED", "MAINTENANCE"}
RESERVED_OPERATING_LIMIT_KEYS = {"factorypulse_operations", "factorypulse_usage"}


def _utc(value: Any) -> dt.datetime:
    if isinstance(value, dt.datetime):
        parsed = value
    else:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        return _utc(value).isoformat()
    except (ValueError, TypeError):
        return str(value)


def _finite_number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            num = float(text)
            return num if math.isfinite(num) else None
        except ValueError:
            return None
    return None


def _decode_json_dict(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _extract_min_max(entry: Any) -> Optional[Tuple[float, float]]:
    if not isinstance(entry, dict):
        return None
    lo = _finite_number(entry.get("min", entry.get("expected_min", entry.get("low"))))
    hi = _finite_number(entry.get("max", entry.get("expected_max", entry.get("high"))))
    if lo is None or hi is None or lo > hi:
        return None
    return lo, hi


def extract_machine_limits_map(
    operating_limits: Any = None,
    sensor_configuration: Any = None,
) -> Dict[str, Dict[str, Any]]:
    """Extract validated per-sensor operating limits from SQL machine JSON metadata.

    Preserves `factorypulse_operations` and `factorypulse_usage` untouched and ignores
    partial or malformed bounds instead of guessing defaults.
    """
    resolved: Dict[str, Dict[str, Any]] = {}
    sources: List[Tuple[str, Dict[str, Any]]] = [
        ("machine_operating_limits", _decode_json_dict(operating_limits)),
        ("machine_sensor_configuration", _decode_json_dict(sensor_configuration)),
    ]
    for source_name, container in sources:
        candidates: List[Dict[str, Any]] = []
        for nested_key in ("sensor_limits", "operating_limits", "validated_limits", "thresholds", "channels"):
            nested = container.get(nested_key)
            if isinstance(nested, dict):
                candidates.append(nested)
        # Also inspect top-level channel keys excluding reserved FactoryPulse JSON namespaces
        top_level = {k: v for k, v in container.items() if k not in RESERVED_OPERATING_LIMIT_KEYS}
        if top_level:
            candidates.append(top_level)

        for candidate in candidates:
            for sensor_name in SUPPORTED_CHANNELS:
                if sensor_name in resolved:
                    continue
                entry = candidate.get(sensor_name)
                if entry is None:
                    # Also allow lowercase/snake_case keys if explicitly matching
                    alt_key = sensor_name.lower().replace(" ", "_")
                    entry = candidate.get(alt_key)
                bounds = _extract_min_max(entry)
                if bounds is not None:
                    lo, hi = bounds
                    expected_unit = SUPPORTED_CHANNELS[sensor_name]
                    entry_unit = entry.get("unit") if isinstance(entry, dict) else None
                    if entry_unit and entry_unit != expected_unit:
                        continue
                    resolved[sensor_name] = {
                        "min": lo,
                        "max": hi,
                        "unit": expected_unit,
                        "source": source_name,
                        "display": f"{lo:g}–{hi:g} {expected_unit}",
                    }
    return resolved


def resolve_validated_range(
    sensor_name: str,
    machine_limits: Dict[str, Dict[str, Any]],
    row: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return validated machine-specific range or reading-level expected_min/max; never fabricate."""
    if sensor_name in machine_limits:
        return dict(machine_limits[sensor_name])
    if row is not None:
        lo = _finite_number(row.get("expected_min"))
        hi = _finite_number(row.get("expected_max"))
        unit = SUPPORTED_CHANNELS.get(sensor_name)
        if lo is not None and hi is not None and lo <= hi and row.get("sensor_unit") == unit:
            return {
                "min": lo,
                "max": hi,
                "unit": unit,
                "source": "telemetry_expected_range",
                "display": f"{lo:g}–{hi:g} {unit}",
            }
    return None


def _linear_slope(points: List[Tuple[dt.datetime, float]]) -> float:
    if len(points) < 2:
        return 0.0
    t0 = points[0][0]
    xs = [(ts - t0).total_seconds() for ts, _ in points]
    ys = [val for _, val in points]
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom <= 1e-9:
        return 0.0
    return sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denom


def _filter_channel_history(
    rows: Iterable[Dict[str, Any]],
    sensor_name: str,
    now: dt.datetime,
    *,
    max_history_seconds: int = 900,
) -> List[Tuple[dt.datetime, float, Dict[str, Any]]]:
    unit = SUPPORTED_CHANNELS[sensor_name]
    out: List[Tuple[dt.datetime, float, Dict[str, Any]]] = []
    seen_ts: set = set()
    for row in rows:
        if row.get("sensor_name") != sensor_name:
            continue
        if row.get("data_quality") != "GOOD" or row.get("sensor_unit") != unit:
            continue
        raw_val = row.get("sensor_value")
        if raw_val is None and "sensor_value_json" in row:
            try:
                raw_val = json.loads(row["sensor_value_json"]) if isinstance(row["sensor_value_json"], str) else row["sensor_value_json"]
            except (ValueError, TypeError):
                raw_val = None
        val = _finite_number(raw_val)
        if val is None:
            continue
        raw_ts = row.get("timestamp") or row.get("reading_timestamp")
        try:
            ts = _utc(raw_ts)
        except (ValueError, TypeError):
            continue
        age_s = (now - ts).total_seconds()
        if age_s < 0 or age_s > max_history_seconds:
            continue
        iso_key = ts.isoformat()
        if iso_key in seen_ts:
            continue
        seen_ts.add(iso_key)
        out.append((ts, val, row))
    out.sort(key=lambda item: item[0])
    return out


def _range_ratio(val: float, limit: Optional[Dict[str, Any]]) -> Optional[float]:
    if not limit:
        return None
    span = limit["max"] - limit["min"]
    if span <= 1e-9:
        return None
    return (val - limit["min"]) / span


def detect_threshold_abnormalities(
    *,
    machine_id: str,
    machine_code: str,
    latest_by_sensor: Dict[str, Dict[str, Any]],
    machine_limits: Dict[str, Dict[str, Any]],
    now: dt.datetime,
    stale_seconds: int = 30,
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """Mechanism A: Validate all 7 channels & detect individual operating-limit violations."""
    violations: List[Dict[str, Any]] = []
    channel_states: Dict[str, Dict[str, Any]] = {}
    quality_issues: List[Dict[str, Any]] = []

    for sensor_name, expected_unit in SUPPORTED_CHANNELS.items():
        row = latest_by_sensor.get(sensor_name)
        validated_range = resolve_validated_range(sensor_name, machine_limits, row)
        if row is None:
            channel_states[sensor_name] = {
                "sensor_name": sensor_name,
                "expected_unit": expected_unit,
                "actual_value": None,
                "sensor_unit": expected_unit,
                "validated_range": validated_range["display"] if validated_range else "Not configured",
                "validated_range_detail": validated_range,
                "status": "missing",
                "timestamp": None,
            }
            quality_issues.append({"sensor_name": sensor_name, "issue": "missing"})
            continue

        raw_val = row.get("sensor_value")
        if raw_val is None and "sensor_value_json" in row:
            try:
                raw_val = json.loads(row["sensor_value_json"]) if isinstance(row["sensor_value_json"], str) else row["sensor_value_json"]
            except (ValueError, TypeError):
                raw_val = None
        val = _finite_number(raw_val)
        raw_ts = row.get("timestamp") or row.get("reading_timestamp")
        ts_iso = _iso(raw_ts)
        age_s: Optional[float] = None
        issues: List[str] = []
        try:
            ts = _utc(raw_ts)
            age_s = (now - ts).total_seconds()
            if age_s < 0:
                issues.append("future_timestamp")
            elif age_s > stale_seconds:
                issues.append("stale")
        except (ValueError, TypeError):
            issues.append("invalid_timestamp")

        quality = str(row.get("data_quality") or "UNKNOWN")
        if quality != "GOOD":
            issues.append(f"quality_{quality.lower()}")
        if row.get("sensor_unit") != expected_unit:
            issues.append("unit_mismatch")
        if val is None:
            issues.append("invalid_value")

        if issues:
            quality_issues.append({"sensor_name": sensor_name, "issues": issues, "age_seconds": round(age_s, 1) if age_s is not None else None})
            channel_states[sensor_name] = {
                "sensor_name": sensor_name,
                "expected_unit": expected_unit,
                "actual_value": val,
                "sensor_unit": row.get("sensor_unit") or expected_unit,
                "validated_range": validated_range["display"] if validated_range else "Not configured",
                "validated_range_detail": validated_range,
                "status": "unreliable",
                "issues": issues,
                "timestamp": ts_iso,
                "age_seconds": round(age_s, 1) if age_s is not None else None,
            }
            continue

        machine_status = str(row.get("machine_status") or "UNKNOWN")
        state_status = "normal"
        if machine_status in NON_OPERATING_STATUSES:
            state_status = machine_status.lower()
        elif validated_range is None:
            state_status = "no_validated_range"
        else:
            lo = validated_range["min"]
            hi = validated_range["max"]
            if val < lo or val > hi:
                direction = "below_min" if val < lo else "above_max"
                deviation = round(lo - val, 3) if val < lo else round(val - hi, 3)
                severity = "Critical" if machine_status == "CRITICAL" else "High"
                state_status = "threshold_violation"
                relation = "below validated minimum" if direction == "below_min" else "above validated maximum"
                inspection = CHANNEL_INSPECTIONS.get(sensor_name, {}).get(
                    direction,
                    f"Inspect {sensor_name} sensor calibration and connected mechanical subsystem.",
                )
                violations.append({
                    "machine_id": machine_id,
                    "machine_code": machine_code,
                    "sensor_name": sensor_name,
                    "actual_value": round(val, 4),
                    "sensor_unit": expected_unit,
                    "actual_reading": f"{val:g} {expected_unit}",
                    "validated_range": validated_range["display"],
                    "validated_min": lo,
                    "validated_max": hi,
                    "range_source": validated_range["source"],
                    "deviation_direction": direction,
                    "deviation_amount": deviation,
                    "severity": severity,
                    "detection_source": DETECTION_SOURCES["THRESHOLD"],
                    "detection_mechanism": "threshold_rule",
                    "abnormality_description": (
                        f"{sensor_name} reading {val:g} {expected_unit} is {deviation:g} {expected_unit} "
                        f"{relation} ({validated_range['display']})."
                    ),
                    "timestamp": ts_iso,
                    "recommended_inspection": inspection,
                    "machine_status": machine_status,
                })

        channel_states[sensor_name] = {
            "sensor_name": sensor_name,
            "expected_unit": expected_unit,
            "actual_value": round(val, 4),
            "sensor_unit": expected_unit,
            "validated_range": validated_range["display"] if validated_range else "Not configured",
            "validated_range_detail": validated_range,
            "status": state_status,
            "issues": [],
            "timestamp": ts_iso,
            "age_seconds": round(age_s, 1) if age_s is not None else None,
            "machine_status": machine_status,
        }

    return violations, channel_states, quality_issues


def detect_sensor_anomaly_patterns(
    *,
    machine_id: str,
    machine_code: str,
    latest_by_sensor: Dict[str, Dict[str, Any]],
    history_rows: Iterable[Dict[str, Any]],
    machine_limits: Dict[str, Dict[str, Any]],
    now: dt.datetime,
    stale_seconds: int = 30,
    max_history_seconds: int = 900,
) -> List[Dict[str, Any]]:
    """Mechanism C: Identify multi-sample trends and cross-sensor abnormal combinations.

    All findings explicitly indicate potential abnormalities requiring human inspection
    and never assert physical failure proof.
    """
    operating_statuses = {
        str(r.get("machine_status") or "")
        for s, r in latest_by_sensor.items()
        if s in SUPPORTED_CHANNELS and r.get("machine_status")
    }
    if operating_statuses.intersection(NON_OPERATING_STATUSES):
        return []

    history_list = list(history_rows)
    series: Dict[str, List[Tuple[dt.datetime, float, Dict[str, Any]]]] = {}
    ranges: Dict[str, Optional[Dict[str, Any]]] = {}

    for sensor_name in SUPPORTED_CHANNELS:
        pts = _filter_channel_history(history_list, sensor_name, now, max_history_seconds=max_history_seconds)
        # Ensure latest reading from latest_by_sensor is included if valid & fresh
        latest_row = latest_by_sensor.get(sensor_name)
        ranges[sensor_name] = resolve_validated_range(sensor_name, machine_limits, latest_row)
        if latest_row and latest_row.get("data_quality") == "GOOD" and latest_row.get("sensor_unit") == SUPPORTED_CHANNELS[sensor_name]:
            raw_val = latest_row.get("sensor_value")
            if raw_val is None and "sensor_value_json" in latest_row:
                try:
                    raw_val = json.loads(latest_row["sensor_value_json"]) if isinstance(latest_row["sensor_value_json"], str) else latest_row["sensor_value_json"]
                except (ValueError, TypeError):
                    raw_val = None
            lval = _finite_number(raw_val)
            try:
                lts = _utc(latest_row.get("timestamp") or latest_row.get("reading_timestamp"))
                if lval is not None and 0 <= (now - lts).total_seconds() <= stale_seconds:
                    if not any(p[0] == lts for p in pts):
                        pts.append((lts, lval, latest_row))
                        pts.sort(key=lambda item: item[0])
            except (ValueError, TypeError):
                pass
        # Keep fresh endpoint check: analytics only emit live patterns when newest GOOD sample is within stale_seconds
        if pts and (now - pts[-1][0]).total_seconds() <= stale_seconds:
            series[sensor_name] = pts[-12:]
        else:
            series[sensor_name] = []

    patterns: List[Dict[str, Any]] = []

    def _stats(sensor: str) -> Optional[Dict[str, Any]]:
        pts = series.get(sensor) or []
        if len(pts) < 3:
            return None
        span_s = (pts[-1][0] - pts[0][0]).total_seconds()
        if span_s < 10:
            return None
        vals = [p[1] for p in pts]
        latest_val = vals[-1]
        baseline_val = vals[0]
        delta = latest_val - baseline_val
        slope_per_min = _linear_slope([(p[0], p[1]) for p in pts]) * 60.0
        val_range = max(vals) - min(vals)
        mean_val = statistics.mean(vals)
        std_val = statistics.pstdev(vals) if len(vals) >= 2 else 0.0
        rng = ranges.get(sensor)
        return {
            "count": len(pts),
            "span_seconds": round(span_s, 1),
            "latest": latest_val,
            "baseline": baseline_val,
            "delta": delta,
            "slope_per_min": slope_per_min,
            "range": val_range,
            "mean": mean_val,
            "std": std_val,
            "timestamp": pts[-1][0].isoformat(),
            "validated_range": rng,
            "range_ratio": _range_ratio(latest_val, rng),
        }

    temp = _stats("Temperature")
    vib = _stats("Vibration")
    rpm = _stats("RPM")
    curr = _stats("Current")
    load = _stats("Motor Load")
    press = _stats("Pressure")
    coolant = _stats("Coolant Flow")

    # 1. Increasing Temperature combined with Increasing Vibration
    if temp and vib:
        temp_rising = temp["delta"] >= 3.0 and temp["slope_per_min"] > 0.5
        vib_rising = vib["delta"] >= 0.6 and vib["slope_per_min"] > 0.1
        both_elevated = (
            (temp["range_ratio"] is not None and temp["range_ratio"] >= 0.85 and temp["delta"] > 1.0)
            and (vib["range_ratio"] is not None and vib["range_ratio"] >= 0.80 and vib["delta"] > 0.25)
        )
        if (temp_rising and vib_rising) or both_elevated:
            latest_ts = max(temp["timestamp"], vib["timestamp"])
            patterns.append({
                "pattern_code": "TEMP_VIBRATION_ESCALATION",
                "machine_id": machine_id,
                "machine_code": machine_code,
                "sensor_name": "Temperature + Vibration",
                "sensors_involved": ["Temperature", "Vibration"],
                "actual_reading": (
                    f"Temperature {temp['latest']:g} °C ({temp['delta']:+.2g} °C) · "
                    f"Vibration {vib['latest']:g} mm/s ({vib['delta']:+.2g} mm/s)"
                ),
                "validated_range": (
                    f"Temp: {temp['validated_range']['display'] if temp['validated_range'] else 'Not configured'} | "
                    f"Vib: {vib['validated_range']['display'] if vib['validated_range'] else 'Not configured'}"
                ),
                "severity": "High" if (temp_rising and vib_rising) else "Medium",
                "detection_source": DETECTION_SOURCES["ANALYTICS"],
                "detection_mechanism": "sensor_anomaly_analytics",
                "abnormality_description": (
                    f"Potential abnormality requiring inspection: Temperature increased by {temp['delta']:+.2g} °C "
                    f"to {temp['latest']:g} °C alongside Vibration increase of {vib['delta']:+.2g} mm/s "
                    f"to {vib['latest']:g} mm/s over {int(max(temp['span_seconds'], vib['span_seconds']))}s "
                    f"({temp['count']}/{vib['count']} samples). Correlated thermal-vibration rise does not prove "
                    f"component failure without physical verification."
                ),
                "timestamp": latest_ts,
                "recommended_inspection": (
                    "Inspect spindle bearing housing temperature, toolholder balance/runout, cutting edge wear, and lubrication delivery."
                ),
                "evidence": {
                    "temperature_delta_c": round(temp["delta"], 3),
                    "vibration_delta_mms": round(vib["delta"], 3),
                    "samples_evaluated": min(temp["count"], vib["count"]),
                },
            })

    # 2. Abnormal Current combined with Unusual Motor Load
    if curr and load:
        curr_ratio = curr["range_ratio"]
        load_ratio = load["range_ratio"]
        mismatch = (
            curr_ratio is not None
            and load_ratio is not None
            and abs(curr_ratio - load_ratio) >= 0.35
            and (max(curr_ratio, load_ratio) >= 0.75 or min(curr_ratio, load_ratio) <= 0.15)
        )
        joint_surge = (curr["delta"] >= 2.5 and load["delta"] >= 10.0) or (
            curr_ratio is not None and load_ratio is not None and curr_ratio >= 0.90 and load_ratio >= 0.90
        )
        if mismatch or joint_surge:
            latest_ts = max(curr["timestamp"], load["timestamp"])
            kind = "divergence/mismatch" if mismatch and not joint_surge else "joint escalation"
            patterns.append({
                "pattern_code": "CURRENT_LOAD_ABNORMAL_PAIR",
                "machine_id": machine_id,
                "machine_code": machine_code,
                "sensor_name": "Current + Motor Load",
                "sensors_involved": ["Current", "Motor Load"],
                "actual_reading": (
                    f"Current {curr['latest']:g} A ({curr['delta']:+.2g} A) · "
                    f"Motor Load {load['latest']:g} % ({load['delta']:+.2g} %)"
                ),
                "validated_range": (
                    f"Current: {curr['validated_range']['display'] if curr['validated_range'] else 'Not configured'} | "
                    f"Load: {load['validated_range']['display'] if load['validated_range'] else 'Not configured'}"
                ),
                "severity": "High" if joint_surge else "Medium",
                "detection_source": DETECTION_SOURCES["ANALYTICS"],
                "detection_mechanism": "sensor_anomaly_analytics",
                "abnormality_description": (
                    f"Potential abnormality requiring inspection: Current ({curr['latest']:g} A) and Motor Load "
                    f"({load['latest']:g} %) show {kind}. {MOTOR_LOAD_CAVEAT}"
                ),
                "timestamp": latest_ts,
                "recommended_inspection": (
                    "Inspect motor phase currents, VFD drive diagnostics, mechanical axis friction/binding, and actual cutting feed load."
                ),
                "evidence": {
                    "current_delta_a": round(curr["delta"], 3),
                    "motor_load_delta_pct": round(load["delta"], 3),
                    "current_range_ratio": round(curr_ratio, 3) if curr_ratio is not None else None,
                    "load_range_ratio": round(load_ratio, 3) if load_ratio is not None else None,
                },
            })

    # 3. Unusual RPM combined with Temperature Fluctuations
    if rpm and temp:
        rpm_cv = (rpm["std"] / abs(rpm["mean"])) if abs(rpm["mean"]) > 1e-6 else 0.0
        rpm_unusual = (
            rpm["range"] >= 200.0
            or rpm_cv >= 0.05
            or (rpm["range_ratio"] is not None and (rpm["range_ratio"] < 0.0 or rpm["range_ratio"] > 1.0))
        )
        temp_fluctuating = temp["range"] >= 3.0 or abs(temp["delta"]) >= 3.0 or temp["std"] >= 1.2
        if rpm_unusual and temp_fluctuating:
            latest_ts = max(rpm["timestamp"], temp["timestamp"])
            patterns.append({
                "pattern_code": "RPM_TEMPERATURE_INSTABILITY",
                "machine_id": machine_id,
                "machine_code": machine_code,
                "sensor_name": "RPM + Temperature",
                "sensors_involved": ["RPM", "Temperature"],
                "actual_reading": (
                    f"RPM {rpm['latest']:g} RPM (spread {rpm['range']:g} RPM) · "
                    f"Temperature {temp['latest']:g} °C (spread {temp['range']:g} °C)"
                ),
                "validated_range": (
                    f"RPM: {rpm['validated_range']['display'] if rpm['validated_range'] else 'Not configured'} | "
                    f"Temp: {temp['validated_range']['display'] if temp['validated_range'] else 'Not configured'}"
                ),
                "severity": "Medium",
                "detection_source": DETECTION_SOURCES["ANALYTICS"],
                "detection_mechanism": "sensor_anomaly_analytics",
                "abnormality_description": (
                    f"Potential abnormality requiring inspection: Unusual spindle speed variation (spread {rpm['range']:g} RPM) "
                    f"accompanied by Temperature fluctuations (spread {temp['range']:g} °C, delta {temp['delta']:+.2g} °C). "
                    f"Verify drive regulation and cooling before concluding mechanical fault."
                ),
                "timestamp": latest_ts,
                "recommended_inspection": (
                    "Inspect spindle speed encoder feedback, belt/coupling slip, VFD command stability, and thermal loop cooling."
                ),
                "evidence": {
                    "rpm_spread": round(rpm["range"], 2),
                    "rpm_cv": round(rpm_cv, 4),
                    "temp_spread_c": round(temp["range"], 3),
                    "temp_delta_c": round(temp["delta"], 3),
                },
            })

    # 4. Abnormal Pressure combined with Coolant Flow Reduction
    if press and coolant:
        flow_pct_drop = ((coolant["baseline"] - coolant["latest"]) / coolant["baseline"]) if coolant["baseline"] > 1e-6 else 0.0
        coolant_reduced = (
            coolant["delta"] <= -1.8
            or flow_pct_drop >= 0.15
            or (coolant["range_ratio"] is not None and coolant["range_ratio"] < 0.0)
        )
        pressure_abnormal = (
            abs(press["delta"]) >= 0.6
            or (press["range_ratio"] is not None and (press["range_ratio"] < 0.0 or press["range_ratio"] > 0.90))
        )
        if coolant_reduced and pressure_abnormal:
            latest_ts = max(press["timestamp"], coolant["timestamp"])
            patterns.append({
                "pattern_code": "PRESSURE_COOLANT_IMBALANCE",
                "machine_id": machine_id,
                "machine_code": machine_code,
                "sensor_name": "Pressure + Coolant Flow",
                "sensors_involved": ["Pressure", "Coolant Flow"],
                "actual_reading": (
                    f"Pressure {press['latest']:g} bar ({press['delta']:+.2g} bar) · "
                    f"Coolant Flow {coolant['latest']:g} L/min ({coolant['delta']:+.2g} L/min)"
                ),
                "validated_range": (
                    f"Pressure: {press['validated_range']['display'] if press['validated_range'] else 'Not configured'} | "
                    f"Coolant Flow: {coolant['validated_range']['display'] if coolant['validated_range'] else 'Not configured'}"
                ),
                "severity": "High",
                "detection_source": DETECTION_SOURCES["ANALYTICS"],
                "detection_mechanism": "sensor_anomaly_analytics",
                "abnormality_description": (
                    f"Potential abnormality requiring inspection: Coolant Flow dropped by {coolant['delta']:+.2g} L/min "
                    f"to {coolant['latest']:g} L/min while Pressure shifted ({press['latest']:g} bar, "
                    f"{press['delta']:+.2g} bar). Indicates possible line restriction, clogging, or pump supply disturbance "
                    f"requiring physical check."
                ),
                "timestamp": latest_ts,
                "recommended_inspection": (
                    "Inspect coolant filter differential, clogged nozzles/lines (if high pressure), or pump suction/reservoir level (if low pressure)."
                ),
                "evidence": {
                    "coolant_flow_delta_lmin": round(coolant["delta"], 3),
                    "coolant_flow_pct_drop": round(flow_pct_drop, 4),
                    "pressure_delta_bar": round(press["delta"], 3),
                },
            })

    # 5. Individual Sustained Multi-Sample Trend Escalation (where not already emitted or as standalone trend alert)
    for sensor_name, stat, min_delta, unit_note in (
        ("Temperature", temp, 5.0, "sustained upward temperature drift"),
        ("Vibration", vib, 1.0, "sustained upward vibration drift"),
        ("Coolant Flow", coolant, -2.5, "sustained coolant flow reduction"),
    ):
        if not stat:
            continue
        is_drop = min_delta < 0
        triggered = (
            (stat["delta"] <= min_delta and stat["slope_per_min"] < 0)
            if is_drop
            else (stat["delta"] >= min_delta and stat["slope_per_min"] > 0)
        )
        if not triggered:
            continue
        direction_key = "below_min" if is_drop else "above_max"
        patterns.append({
            "pattern_code": f"SUSTAINED_TREND_{sensor_name.upper().replace(' ', '_')}",
            "machine_id": machine_id,
            "machine_code": machine_code,
            "sensor_name": sensor_name,
            "sensors_involved": [sensor_name],
            "actual_reading": f"{stat['latest']:g} {SUPPORTED_CHANNELS[sensor_name]} ({stat['delta']:+.2g} over {int(stat['span_seconds'])}s)",
            "validated_range": stat["validated_range"]["display"] if stat["validated_range"] else "Not configured",
            "severity": "Medium",
            "detection_source": DETECTION_SOURCES["ANALYTICS"],
            "detection_mechanism": "sensor_anomaly_analytics",
            "abnormality_description": (
                f"Potential abnormality requiring inspection: {sensor_name} exhibited {unit_note} "
                f"({stat['baseline']:g} -> {stat['latest']:g} {SUPPORTED_CHANNELS[sensor_name]} across {stat['count']} samples)."
            ),
            "timestamp": stat["timestamp"],
            "recommended_inspection": CHANNEL_INSPECTIONS.get(sensor_name, {}).get(
                direction_key, f"Inspect {sensor_name} subsystem and verify operating load."
            ),
            "evidence": {
                "delta": round(stat["delta"], 3),
                "slope_per_min": round(stat["slope_per_min"], 3),
                "samples_evaluated": stat["count"],
            },
        })

    return patterns


class AnomalyAlertTracker:
    """Stateful confirmation, deduplication, cooldown, and recovery tracker for Mechanism C patterns."""

    def __init__(self):
        self.states: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def reset(self):
        self.states.clear()

    def evaluate(
        self,
        *,
        machine_id: str,
        patterns: List[Dict[str, Any]],
        now: dt.datetime,
        sustained_seconds: int = 30,
        minimum_samples: int = 3,
        recovery_samples: int = 3,
        cooldown_seconds: int = 900,
    ) -> List[Dict[str, Any]]:
        """Evaluate detected patterns for one machine; return patterns that pass sustained + cooldown gates."""
        due: List[Dict[str, Any]] = []
        active_codes = set()
        for pat in patterns:
            code = pat["pattern_code"]
            active_codes.add(code)
            key = (machine_id, code)
            try:
                stamp = _utc(pat.get("timestamp") or now)
            except (ValueError, TypeError):
                stamp = now
            st = self.states.setdefault(
                key,
                {
                    "first": stamp,
                    "last": stamp,
                    "samples": 0,
                    "normal_streak": 0,
                    "active_alert": False,
                    "last_alert_at": None,
                },
            )
            st["normal_streak"] = 0
            if st["samples"] == 0:
                st["first"] = stamp
                st["last"] = stamp
                st["samples"] = 1
            elif stamp > st["last"]:
                if (stamp - st["last"]).total_seconds() > max(60, sustained_seconds * 2):
                    st["first"] = stamp
                    st["samples"] = 1
                else:
                    st["samples"] += 1
                st["last"] = stamp

            sustained_ok = (
                st["samples"] >= minimum_samples
                and (st["last"] - st["first"]).total_seconds() >= sustained_seconds
            )
            if not sustained_ok:
                continue
            if st["active_alert"]:
                continue
            if st["last_alert_at"] is not None and (now - st["last_alert_at"]).total_seconds() < cooldown_seconds:
                continue
            st["active_alert"] = True
            st["last_alert_at"] = now
            due.append(pat)

        # Hysteresis recovery for patterns previously seen on this machine that are now absent
        for (mid, code), st in list(self.states.items()):
            if mid != machine_id or code in active_codes:
                continue
            st["samples"] = 0
            if st["active_alert"]:
                st["normal_streak"] += 1
                if st["normal_streak"] >= recovery_samples:
                    st["active_alert"] = False
                    st["normal_streak"] = 0
            else:
                if st["last_alert_at"] is None or (now - st["last_alert_at"]).total_seconds() >= cooldown_seconds:
                    self.states.pop((mid, code), None)
        return due


def evaluate_machine_abnormalities(
    *,
    machine: Dict[str, Any],
    latest_rows: Iterable[Dict[str, Any]],
    history_rows: Iterable[Dict[str, Any]],
    operating_limits: Any = None,
    sensor_configuration: Any = None,
    ml_prediction: Optional[Dict[str, Any]] = None,
    now: Optional[dt.datetime] = None,
    stale_seconds: int = 30,
) -> Dict[str, Any]:
    """Produce full 3-mechanism abnormality breakdown for one machine."""
    checked_at = now or dt.datetime.now(dt.timezone.utc)
    mid = machine.get("machineId") or machine.get("machine_id") or ""
    mcode = machine.get("machineCode") or machine.get("machine_code") or mid

    latest_by_sensor: Dict[str, Dict[str, Any]] = {}
    for row in latest_rows:
        if row.get("machine_id") and row.get("machine_id") != mid:
            continue
        name = row.get("sensor_name")
        if not name:
            continue
        ts_new = str(row.get("timestamp") or row.get("reading_timestamp") or "")
        prev = latest_by_sensor.get(name)
        ts_old = str((prev or {}).get("timestamp") or (prev or {}).get("reading_timestamp") or "")
        if prev is None or ts_new >= ts_old:
            latest_by_sensor[name] = dict(row)

    machine_limits = extract_machine_limits_map(operating_limits, sensor_configuration)
    threshold_violations, channel_states, quality_issues = detect_threshold_abnormalities(
        machine_id=mid,
        machine_code=mcode,
        latest_by_sensor=latest_by_sensor,
        machine_limits=machine_limits,
        now=checked_at,
        stale_seconds=stale_seconds,
    )
    anomaly_patterns = detect_sensor_anomaly_patterns(
        machine_id=mid,
        machine_code=mcode,
        latest_by_sensor=latest_by_sensor,
        history_rows=history_rows,
        machine_limits=machine_limits,
        now=checked_at,
        stale_seconds=stale_seconds,
    )

    ml_summary: Dict[str, Any] = {
        "detection_source": DETECTION_SOURCES["ML"],
        "detection_mechanism": "ml_prediction",
        "predicted_class": (ml_prediction or {}).get("predicted_class") or (ml_prediction or {}).get("classification") or "unavailable",
        "probability_normal": (ml_prediction or {}).get("probability_normal")
        if (ml_prediction or {}).get("probability_normal") is not None
        else ((ml_prediction or {}).get("relative_scores") or {}).get("Normal"),
        "probability_suspect": (ml_prediction or {}).get("probability_suspect")
        if (ml_prediction or {}).get("probability_suspect") is not None
        else ((ml_prediction or {}).get("relative_scores") or {}).get("Suspect"),
        "probability_critical": (ml_prediction or {}).get("probability_critical")
        if (ml_prediction or {}).get("probability_critical") is not None
        else ((ml_prediction or {}).get("relative_scores") or {}).get("Critical"),
        "inference_status": (ml_prediction or {}).get("inference_status") or (ml_prediction or {}).get("status") or "unavailable",
        "advisory_only": bool((ml_prediction or {}).get("advisory_only", True)),
        "alerts_enabled": bool((ml_prediction or {}).get("alerts_enabled", False)),
        "model_version": (ml_prediction or {}).get("model_version") or (ml_prediction or {}).get("version"),
        "timestamp": (ml_prediction or {}).get("telemetry_timestamp") or (ml_prediction or {}).get("latest_reading_at") or (ml_prediction or {}).get("created_at"),
    }

    unified_rows: List[Dict[str, Any]] = []
    for item in threshold_violations:
        unified_rows.append({
            **item,
            "ml_prediction": ml_summary["predicted_class"],
        })
    for pat in anomaly_patterns:
        unified_rows.append({
            **pat,
            "ml_prediction": ml_summary["predicted_class"],
        })
    if ml_summary["predicted_class"] in {"Suspect", "Critical"}:
        crit_pct = (
            f"{float(ml_summary['probability_critical']) * 100:.1f}%"
            if isinstance(ml_summary.get("probability_critical"), (int, float))
            else "unavailable"
        )
        susp_pct = (
            f"{float(ml_summary['probability_suspect']) * 100:.1f}%"
            if isinstance(ml_summary.get("probability_suspect"), (int, float))
            else "unavailable"
        )
        unified_rows.append({
            "machine_id": mid,
            "machine_code": mcode,
            "sensor_name": "All 7 ML Features",
            "actual_reading": f"Critical score {crit_pct} · Suspect score {susp_pct}",
            "validated_range": "Model feature distribution (advisory)",
            "severity": "Critical" if ml_summary["predicted_class"] == "Critical" else "Medium",
            "detection_source": DETECTION_SOURCES["ML"],
            "detection_mechanism": "ml_prediction",
            "ml_prediction": ml_summary["predicted_class"],
            "abnormality_description": (
                f"Balanced Random Forest v{ml_summary.get('model_version') or 2} classified {mcode} as "
                f"{ml_summary['predicted_class']} (uncalibrated failure-horizon score; alerts_enabled={ml_summary['alerts_enabled']})."
            ),
            "timestamp": ml_summary.get("timestamp") or checked_at.isoformat(),
            "recommended_inspection": (
                "Review physical sensor trends, tool wear state, and maintenance schedule; ML predictions are advisory only."
            ),
        })

    return {
        "machine_id": mid,
        "machine_code": mcode,
        "display_name": machine.get("displayName") or mcode,
        "checked_at": checked_at.isoformat(),
        "supported_channels": SUPPORTED_CHANNELS,
        "threshold_violations": threshold_violations,
        "sensor_anomaly_analytics": anomaly_patterns,
        "ml_prediction": ml_summary,
        "unified_findings": unified_rows,
        "channel_states": channel_states,
        "quality_issues": quality_issues,
        "counts": {
            "threshold_violations": len(threshold_violations),
            "sensor_anomaly_patterns": len(anomaly_patterns),
            "ml_elevated": 1 if ml_summary["predicted_class"] in {"Suspect", "Critical"} else 0,
            "quality_issues": len(quality_issues),
        },
        "notice": (
            "Three detection layers remain strictly separated: Threshold Rule (validated operating limits), "
            "ML Prediction (Balanced Random Forest v2 advisory classifier), and Sensor Anomaly Analytics "
            "(multi-sensor pattern/trend indicators requiring human inspection, not proof of failure)."
        ),
    }


def query_machine_abnormality_context(
    engine,
    *,
    machine: Dict[str, Any],
    latest_rows: Optional[List[Dict[str, Any]]] = None,
    ml_prediction: Optional[Dict[str, Any]] = None,
    now: Optional[dt.datetime] = None,
    history_minutes: int = 15,
    stale_seconds: int = 30,
    sql_fn: Callable[[str], Any] = lambda s: s,
) -> Dict[str, Any]:
    """Query SQL `machines` limits and recent `simulator_sensor_readings` safely for one machine."""
    checked_at = now or dt.datetime.now(dt.timezone.utc)
    mid = machine.get("machineId") or machine.get("machine_id") or ""
    mcode = machine.get("machineCode") or machine.get("machine_code") or mid
    since = (checked_at - dt.timedelta(minutes=history_minutes)).replace(tzinfo=None)
    until = checked_at.replace(tzinfo=None)

    op_limits = None
    sensor_cfg = None
    history_rows: List[Dict[str, Any]] = []
    fetched_latest: List[Dict[str, Any]] = list(latest_rows or [])
    fetched_ml = ml_prediction

    if engine is not None:
        try:
            with engine.connect() as conn:
                mrow = conn.execute(
                    sql_fn(
                        "SELECT operating_limits, sensor_configuration "
                        "FROM machines WHERE machine_code = :code OR machine_id = :mid LIMIT 1"
                    ),
                    {"code": mcode, "mid": mid},
                ).mappings().first()
                if mrow:
                    mrow_dict = dict(mrow)
                    op_limits = mrow_dict.get("operating_limits")
                    sensor_cfg = mrow_dict.get("sensor_configuration")

                channel_list = sorted(SUPPORTED_CHANNELS.keys())
                ch_params: Dict[str, Any] = {"mid": mid, "since": since, "until": until}
                placeholders = []
                for idx, ch in enumerate(channel_list):
                    k = f"ch_{idx}"
                    ch_params[k] = ch
                    placeholders.append(f":{k}")
                hrows = conn.execute(
                    sql_fn(
                        f"""
                        SELECT machine_id, machine_code, sensor_name, sensor_unit, sensor_value_json,
                               data_quality, expected_min, expected_max, machine_status, reading_timestamp, reading_id
                        FROM simulator_sensor_readings
                        WHERE machine_id = :mid
                          AND sensor_name IN ({', '.join(placeholders)})
                          AND reading_timestamp >= :since
                          AND reading_timestamp <= :until
                        ORDER BY reading_timestamp ASC, id ASC
                        LIMIT 600
                        """
                    ),
                    ch_params,
                ).mappings().all()
                history_rows = [dict(r) for r in hrows]

                if not fetched_latest:
                    lrows = conn.execute(
                        sql_fn(
                            f"""
                            SELECT r.machine_id, r.machine_code, r.sensor_name, r.sensor_unit, r.sensor_value_json,
                                   r.data_quality, r.expected_min, r.expected_max, r.machine_status,
                                   r.reading_timestamp, r.reading_id
                            FROM simulator_sensor_latest l
                            JOIN simulator_sensor_readings r ON r.id = l.reading_row_id
                            WHERE r.machine_id = :mid
                              AND r.sensor_name IN ({', '.join(placeholders)})
                            """
                        ),
                        {"mid": mid, **{f"ch_{i}": ch for i, ch in enumerate(channel_list)}},
                    ).mappings().all()
                    fetched_latest = [dict(r) for r in lrows]
        except Exception:
            pass

    if fetched_ml is None and engine is not None:
        try:
            from .ml_monitoring import query_latest_predictions

            pred_map = query_latest_predictions(engine, [mid], sql_fn=sql_fn)
            fetched_ml = pred_map.get(mid)
        except Exception:
            fetched_ml = None

    if fetched_ml is None and fetched_latest:
        try:
            from .health_model import predict_machine

            normalized_for_ml = []
            for r in fetched_latest:
                item = dict(r)
                if item.get("sensor_value") is None and "sensor_value_json" in item:
                    try:
                        item["sensor_value"] = json.loads(item["sensor_value_json"]) if isinstance(item["sensor_value_json"], str) else item["sensor_value_json"]
                    except (ValueError, TypeError):
                        pass
                if not item.get("timestamp") and item.get("reading_timestamp") is not None:
                    item["timestamp"] = _iso(item["reading_timestamp"])
                normalized_for_ml.append(item)
            fetched_ml = predict_machine(normalized_for_ml, checked_at, stale_seconds=stale_seconds)
        except Exception:
            fetched_ml = None

    return evaluate_machine_abnormalities(
        machine=machine,
        latest_rows=fetched_latest,
        history_rows=history_rows,
        operating_limits=op_limits,
        sensor_configuration=sensor_cfg,
        ml_prediction=fetched_ml,
        now=checked_at,
        stale_seconds=stale_seconds,
    )


def query_fleet_abnormality_overview(
    engine,
    *,
    catalog: Dict[str, Dict[str, Any]],
    fleet_rows: Optional[List[Dict[str, Any]]] = None,
    ml_predictions: Optional[Dict[str, Dict[str, Any]]] = None,
    now: Optional[dt.datetime] = None,
    history_minutes: int = 15,
    stale_seconds: int = 30,
    sql_fn: Callable[[str], Any] = lambda s: s,
) -> Dict[str, Any]:
    """Evaluate all authorized catalog machines in bulk SQL queries while preserving 3-mechanism separation."""
    checked_at = now or dt.datetime.now(dt.timezone.utc)
    if not catalog:
        return {
            "checked_at": checked_at.isoformat(),
            "total_machines": 0,
            "machines_with_findings": 0,
            "counts": {
                "threshold_violations": 0,
                "sensor_anomaly_patterns": 0,
                "ml_elevated": 0,
                "quality_issues": 0,
            },
            "unified_findings": [],
            "machines": [],
            "notice": "No authorized machines in scope.",
        }

    machine_ids = sorted(catalog.keys())
    machine_codes = sorted({m.get("machineCode") or mid for mid, m in catalog.items()})
    since = (checked_at - dt.timedelta(minutes=history_minutes)).replace(tzinfo=None)
    until = checked_at.replace(tzinfo=None)

    limits_by_mid: Dict[str, Tuple[Any, Any]] = {}
    limits_by_code: Dict[str, Tuple[Any, Any]] = {}
    history_by_mid: Dict[str, List[Dict[str, Any]]] = {}
    latest_by_mid: Dict[str, List[Dict[str, Any]]] = {}

    for row in (fleet_rows or []):
        mid = row.get("machine_id")
        if mid in catalog:
            latest_by_mid.setdefault(mid, []).append(dict(row))

    if engine is not None:
        try:
            with engine.connect() as conn:
                m_params: Dict[str, Any] = {}
                code_ph = []
                for idx, mc in enumerate(machine_codes):
                    k = f"mc_{idx}"
                    m_params[k] = mc
                    code_ph.append(f":{k}")
                mrows = conn.execute(
                    sql_fn(
                        f"SELECT machine_id, machine_code, operating_limits, sensor_configuration "
                        f"FROM machines WHERE machine_code IN ({', '.join(code_ph)})"
                    ),
                    m_params,
                ).mappings().all()
                for mr in mrows:
                    mr_dict = dict(mr)
                    pair = (mr_dict.get("operating_limits"), mr_dict.get("sensor_configuration"))
                    if mr_dict.get("machine_id"):
                        limits_by_mid[mr_dict["machine_id"]] = pair
                    if mr_dict.get("machine_code"):
                        limits_by_code[mr_dict["machine_code"]] = pair

                ch_list = sorted(SUPPORTED_CHANNELS.keys())
                h_params: Dict[str, Any] = {"since": since, "until": until}
                mid_ph = []
                for idx, mid in enumerate(machine_ids):
                    k = f"mid_{idx}"
                    h_params[k] = mid
                    mid_ph.append(f":{k}")
                ch_ph = []
                for idx, ch in enumerate(ch_list):
                    k = f"ch_{idx}"
                    h_params[k] = ch
                    ch_ph.append(f":{k}")

                hrows = conn.execute(
                    sql_fn(
                        f"""
                        SELECT machine_id, machine_code, sensor_name, sensor_unit, sensor_value_json,
                               data_quality, expected_min, expected_max, machine_status, reading_timestamp, reading_id
                        FROM simulator_sensor_readings
                        WHERE machine_id IN ({', '.join(mid_ph)})
                          AND sensor_name IN ({', '.join(ch_ph)})
                          AND reading_timestamp >= :since
                          AND reading_timestamp <= :until
                        ORDER BY machine_id ASC, reading_timestamp ASC, id ASC
                        LIMIT 15000
                        """
                    ),
                    h_params,
                ).mappings().all()
                for hr in hrows:
                    history_by_mid.setdefault(hr["machine_id"], []).append(dict(hr))

                if not fleet_rows:
                    l_params = {k: v for k, v in h_params.items() if k.startswith(("mid_", "ch_"))}
                    lrows = conn.execute(
                        sql_fn(
                            f"""
                            SELECT r.machine_id, r.machine_code, r.sensor_name, r.sensor_unit, r.sensor_value_json,
                                   r.data_quality, r.expected_min, r.expected_max, r.machine_status,
                                   r.reading_timestamp, r.reading_id
                            FROM simulator_sensor_latest l
                            JOIN simulator_sensor_readings r ON r.id = l.reading_row_id
                            WHERE r.machine_id IN ({', '.join(mid_ph)})
                              AND r.sensor_name IN ({', '.join(ch_ph)})
                            """
                        ),
                        l_params,
                    ).mappings().all()
                    for lr in lrows:
                        latest_by_mid.setdefault(lr["machine_id"], []).append(dict(lr))
        except Exception:
            pass

    preds_map = ml_predictions
    if preds_map is None and engine is not None:
        try:
            from .ml_monitoring import query_latest_predictions

            preds_map = query_latest_predictions(engine, machine_ids, sql_fn=sql_fn)
        except Exception:
            preds_map = {}
    preds_map = preds_map or {}

    machine_reports: List[Dict[str, Any]] = []
    unified: List[Dict[str, Any]] = []
    totals = {
        "threshold_violations": 0,
        "sensor_anomaly_patterns": 0,
        "ml_elevated": 0,
        "quality_issues": 0,
    }
    with_findings = 0

    for mid in machine_ids:
        machine = catalog[mid]
        mcode = machine.get("machineCode") or mid
        op_lim, sc_cfg = limits_by_mid.get(mid) or limits_by_code.get(mcode) or (None, None)
        rep = evaluate_machine_abnormalities(
            machine=machine,
            latest_rows=latest_by_mid.get(mid, []),
            history_rows=history_by_mid.get(mid, []),
            operating_limits=op_lim,
            sensor_configuration=sc_cfg,
            ml_prediction=preds_map.get(mid),
            now=checked_at,
            stale_seconds=stale_seconds,
        )
        totals["threshold_violations"] += rep["counts"]["threshold_violations"]
        totals["sensor_anomaly_patterns"] += rep["counts"]["sensor_anomaly_patterns"]
        totals["ml_elevated"] += rep["counts"]["ml_elevated"]
        totals["quality_issues"] += rep["counts"]["quality_issues"]
        if rep["unified_findings"]:
            with_findings += 1
            unified.extend(rep["unified_findings"])
        machine_reports.append({
            "machine_id": rep["machine_id"],
            "machine_code": rep["machine_code"],
            "display_name": rep["display_name"],
            "ml_prediction": rep["ml_prediction"],
            "counts": rep["counts"],
            "threshold_violations": rep["threshold_violations"],
            "sensor_anomaly_analytics": rep["sensor_anomaly_analytics"],
        })

    sev_rank = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
    unified.sort(
        key=lambda item: (
            sev_rank.get(str(item.get("severity") or ""), 4),
            str(item.get("machine_id") or ""),
            str(item.get("detection_source") or ""),
        )
    )
    machine_reports.sort(
        key=lambda m: (
            -(m["counts"]["threshold_violations"] + m["counts"]["sensor_anomaly_patterns"] + m["counts"]["ml_elevated"]),
            m["machine_id"],
        )
    )

    return {
        "checked_at": checked_at.isoformat(),
        "total_machines": len(machine_ids),
        "machines_with_findings": with_findings,
        "counts": totals,
        "unified_findings": unified,
        "machines": machine_reports,
        "notice": (
            "Authorized fleet evaluation keeping Threshold Rule, ML Prediction, and Sensor Anomaly Analytics strictly separate. "
            "Sensor anomaly patterns are potential abnormalities requiring human inspection, never physical failure proof."
        ),
    }
