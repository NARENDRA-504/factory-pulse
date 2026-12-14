"""Modular read-only backend tools for FactoryPulse AI Machine Health Assistant.

Strictly enforces caller-provided machine/role scopes, reads only real persisted SQL
records and verified ML predictions, never writes or modifies operational data,
and never fabricates telemetry, downtime, predictions, or incident details.
"""
import datetime as dt
import re
from typing import Any, Callable, Dict, List, Optional, Set

from .live_analytics import summarize_downtime
from .ml_monitoring import (
    _iso_utc_safe,
    query_latest_predictions,
    query_machine_prediction_history,
)


from .sensor_abnormality import (
    query_fleet_abnormality_overview,
    query_machine_abnormality_context,
)


def _utc(value: Any) -> dt.datetime:
    parsed = value if isinstance(value, dt.datetime) else dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed.astimezone(dt.timezone.utc)


def _sql_in_clause(column: str, values: Optional[Set[str]], params: Dict[str, Any], prefix: str) -> str:
    if values is None:
        return "1=1"
    if not values:
        return "1=0"
    placeholders = []
    for idx, val in enumerate(sorted(values)):
        key = f"{prefix}_{idx}"
        params[key] = val
        placeholders.append(f":{key}")
    return f"{column} IN ({', '.join(placeholders)})"


def classify_incident_origin(component_area: Optional[str]) -> str:
    area = str(component_area or "")
    if area.startswith("ML early warning"):
        return "ML_PREDICTIVE_ALERT"
    if area.startswith("Automatic sensor alert"):
        return "THRESHOLD_RULE_ALERT"
    if area.startswith("Sensor anomaly analytics"):
        return "SENSOR_ANOMALY_ANALYTICS"
    return "MANUAL_OR_OPERATOR_INCIDENT"


def tool_get_ml_predictions(
    engine,
    catalog: Dict[str, Dict[str, Any]],
    *,
    machine_id: Optional[str] = None,
    history_limit: int = 5,
    sql_fn: Callable[[str], Any] = lambda s: s,
) -> Dict[str, Any]:
    """Retrieve latest ML predictions across authorized machines plus history when a machine is specified."""
    allowed_ids = [machine_id] if (machine_id and machine_id in catalog) else sorted(catalog.keys())
    latest_map = query_latest_predictions(engine, allowed_ids, sql_fn=sql_fn) if allowed_ids else {}
    latest_rows = list(latest_map.values())
    latest_rows.sort(
        key=lambda r: (
            0 if r.get("predicted_class") == "Critical" else 1 if r.get("predicted_class") == "Suspect" else 2,
            -(float(r.get("probability_critical") or 0.0)),
            str(r.get("machine_id") or ""),
        )
    )
    history = (
        query_machine_prediction_history(engine, machine_id, limit=history_limit, sql_fn=sql_fn)
        if machine_id and machine_id in catalog
        else []
    )
    return {
        "latest": latest_rows,
        "history": history,
        "critical_machines": [r for r in latest_rows if r.get("predicted_class") == "Critical"],
        "suspect_machines": [r for r in latest_rows if r.get("predicted_class") == "Suspect"],
    }


def tool_get_incidents(
    engine,
    allowed_codes: Optional[Set[str]],
    *,
    machine_code: Optional[str] = None,
    limit: int = 5,
    only_open: bool = False,
    sql_fn: Callable[[str], Any] = lambda s: s,
) -> List[Dict[str, Any]]:
    """Retrieve authorized historical/open incidents from SQL."""
    params: Dict[str, Any] = {"limit": max(1, min(25, int(limit)))}
    scope_clause = _sql_in_clause("machine_code", allowed_codes, params, "inc_scope")
    extra = ""
    if machine_code:
        params["target_code"] = machine_code
        extra += " AND machine_code = :target_code"
    if only_open:
        extra += " AND status <> 'Closed'"
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                sql_fn(
                    f"""
                    SELECT id, incident_code, machine_code, severity, status, component_area,
                           symptom_description, assigned_to_id, data_provenance, created_at, closed_at
                    FROM incidents
                    WHERE {scope_clause}{extra}
                    ORDER BY id DESC
                    LIMIT :limit
                    """
                ),
                params,
            ).mappings().all()
        out = []
        for row in rows:
            item = dict(row)
            item["alert_origin"] = classify_incident_origin(item.get("component_area"))
            item["created_at"] = _iso_utc_safe(item.get("created_at"))
            item["closed_at"] = _iso_utc_safe(item.get("closed_at"))
            out.append(item)
        return out
    except Exception:
        return []


def tool_get_maintenance_records(
    engine,
    user: Dict[str, Any],
    allowed_codes: Optional[Set[str]],
    *,
    machine_code: Optional[str] = None,
    limit: int = 15,
    sql_fn: Callable[[str], Any] = lambda s: s,
) -> List[Dict[str, Any]]:
    """Retrieve open/active maintenance work orders honoring role & technician scope."""
    params: Dict[str, Any] = {"limit": max(1, min(30, int(limit)))}
    scope_clause = _sql_in_clause("machine_code", allowed_codes, params, "wo_scope")
    extra = " AND status <> 'Completed'"
    if machine_code:
        params["target_code"] = machine_code
        extra += " AND machine_code = :target_code"
    if user.get("role") == "Maintenance":
        params["uid"] = user.get("id")
        extra += " AND (technician_id IS NULL OR technician_id = :uid)"
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                sql_fn(
                    f"""
                    SELECT id, order_code, incident_id, machine_code, technician_id,
                           priority, status, action_taken, created_at
                    FROM maintenance_work_orders
                    WHERE {scope_clause}{extra}
                    ORDER BY CASE priority WHEN 'Urgent' THEN 0 WHEN 'Medium' THEN 1 ELSE 2 END, id DESC
                    LIMIT :limit
                    """
                ),
                params,
            ).mappings().all()
        out = []
        for row in rows:
            item = dict(row)
            item["created_at"] = _iso_utc_safe(item.get("created_at"))
            out.append(item)
        return out
    except Exception:
        return []


def tool_get_fleet_downtime(
    engine,
    catalog: Dict[str, Dict[str, Any]],
    *,
    machine_id: Optional[str] = None,
    minutes: int = 60,
    now: Optional[dt.datetime] = None,
    sql_fn: Callable[[str], Any] = lambda s: s,
) -> List[Dict[str, Any]]:
    """Rank authorized machines by actual recorded STOPPED downtime within window."""
    until = now or dt.datetime.now(dt.timezone.utc)
    since = until - dt.timedelta(minutes=minutes)
    target_ids = [machine_id] if (machine_id and machine_id in catalog) else sorted(catalog.keys())
    if not target_ids:
        return []

    params: Dict[str, Any] = {
        "since": since.replace(tzinfo=None),
        "until": until.replace(tzinfo=None),
    }
    scope_clause = _sql_in_clause("machine_id", set(target_ids), params, "dt_mid")
    ranked: List[Dict[str, Any]] = []
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                sql_fn(
                    f"""
                    SELECT machine_id, reading_timestamp,
                           MAX(CASE WHEN machine_status = 'STOPPED' THEN 1 ELSE 0 END) AS stopped
                    FROM simulator_sensor_readings
                    WHERE {scope_clause}
                      AND reading_timestamp >= :since
                      AND reading_timestamp <= :until
                    GROUP BY machine_id, reading_timestamp
                    ORDER BY machine_id, reading_timestamp
                    """
                ),
                params,
            ).mappings().all()
        grouped: Dict[str, List[tuple]] = {}
        for r in rows:
            grouped.setdefault(r["machine_id"], []).append((_utc(r["reading_timestamp"]), bool(r["stopped"])))

        for mid, obs in grouped.items():
            summary = summarize_downtime(obs, since, until)
            total_sec = float(summary.get("total_seconds") or 0.0)
            current_sec = float(summary.get("current_downtime_seconds") or 0.0)
            meta = catalog.get(mid, {})
            ranked.append({
                "machine_id": mid,
                "machine_code": meta.get("machineCode", mid),
                "stopped_seconds": round(total_sec, 1),
                "current_downtime_seconds": round(current_sec, 1),
                "interval_count": len(summary.get("intervals", [])),
                "window_minutes": minutes,
            })
        ranked.sort(key=lambda item: (-item["stopped_seconds"], item["machine_id"]))
        return ranked
    except Exception:
        return []


def tool_get_production_summary(
    fleet_rows: List[Dict[str, Any]],
    catalog: Dict[str, Dict[str, Any]],
    *,
    machine_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Extract observed simulator production counters strictly preserving practice-model provenance."""
    target_sensors = {"Good Parts", "Scrap Parts", "Shift Target", "Cycle Time", "Target Cycle Time"}
    by_machine: Dict[str, Dict[str, Any]] = {}
    for row in fleet_rows:
        mid = row.get("machine_id")
        if not mid or mid not in catalog:
            continue
        if machine_id and mid != machine_id:
            continue
        name = row.get("sensor_name")
        if name not in target_sensors:
            continue
        entry = by_machine.setdefault(mid, {
            "machine_id": mid,
            "machine_code": catalog[mid].get("machineCode", mid),
            "counters": {},
            "timestamp": row.get("timestamp"),
        })
        entry["counters"][name] = {"value": row.get("sensor_value"), "unit": row.get("sensor_unit")}
    return sorted(by_machine.values(), key=lambda x: x["machine_id"])


def tool_get_sensor_abnormalities(
    engine,
    catalog: Dict[str, Dict[str, Any]],
    fleet_rows: List[Dict[str, Any]],
    *,
    machine_id: Optional[str] = None,
    now: Optional[dt.datetime] = None,
    stale_seconds: int = 30,
    sql_fn: Callable[[str], Any] = lambda s: s,
) -> Dict[str, Any]:
    """Run read-only 3-mechanism abnormality inspection across SQL readings, machine limits, and ML predictions."""
    if machine_id and machine_id in catalog:
        machine_rows = [r for r in fleet_rows if r.get("machine_id") == machine_id]
        single = query_machine_abnormality_context(
            engine,
            machine=catalog[machine_id],
            latest_rows=machine_rows,
            now=now,
            stale_seconds=stale_seconds,
            sql_fn=sql_fn,
        )
        return {
            "scope": "single_machine",
            "machine_id": machine_id,
            "total_machines": 1,
            "machines_with_findings": 1 if single["unified_findings"] else 0,
            "counts": single["counts"],
            "unified_findings": single["unified_findings"],
            "single_machine": single,
        }
    return {
        "scope": "fleet",
        **query_fleet_abnormality_overview(
            engine,
            catalog=catalog,
            fleet_rows=fleet_rows,
            now=now,
            stale_seconds=stale_seconds,
            sql_fn=sql_fn,
        ),
    }


def detect_assistant_intents(question: str, machine_id: Optional[str]) -> Set[str]:
    """Identify which authorized backend tools should run for this question."""
    q = str(question or "").lower()
    intents: Set[str] = set()
    if any(w in q for w in ("critical", "condition", "health", "predict", "predicted", "forecast", "suspect", "ml", "model", "status")):
        intents.add("ml_predictions")
    if "critical" in q:
        intents.add("incidents")
    if any(w in q for w in ("incident", "incidents", "alarm", "alarms", "fault", "alert", "last five", "last 5", "history", "recent")):
        intents.add("incidents")
    if any(w in q for w in ("downtime", "stoppage", "stopped", "highest downtime", "longest stop", "offline")):
        intents.add("downtime")
    if any(w in q for w in ("maintenance", "work order", "repair", "attention", "technician", "service", "backlog", "inspect", "inspection")):
        intents.add("maintenance")
    if any(w in q for w in ("production", "good parts", "scrap", "shift target", "cycle time", "output")):
        intents.add("production")
    if any(w in q for w in (
        "abnormal", "abnormality", "abnormalities", "anomal", "threshold", "operating limit",
        "validated range", "correlation", "combined", "fluctuat", "drift", "mismatch",
        "coolant flow", "motor load", "current and load", "pressure and coolant", "rpm and temp",
        "why", "root cause", "diagnos", "inspect", "inspection",
    )):
        intents.add("sensor_abnormalities")
        if machine_id:
            intents.update({"ml_predictions", "incidents"})
    if any(w in q for w in ("why", "root cause", "cause", "diagnos", "vibration", "temperature", "overheat")) and machine_id:
        intents.update({"ml_predictions", "incidents", "maintenance", "sensor_abnormalities"})
    if not intents and machine_id:
        intents.update({"ml_predictions", "incidents"})
    return intents


def gather_assistant_evidence(
    *,
    question: str,
    engine=None,
    engine_fn: Optional[Callable[[], Any]] = None,
    user: Dict[str, Any],
    catalog: Dict[str, Dict[str, Any]],
    allowed_codes: Optional[Set[str]],
    fleet_rows: List[Dict[str, Any]],
    machine_id: Optional[str] = None,
    now: Optional[dt.datetime] = None,
    sql_fn: Callable[[str], Any] = lambda s: s,
) -> Dict[str, Any]:
    """Run targeted authorized read-only backend tools and return structured data, cited sources, and a direct grounded answer."""
    intents = detect_assistant_intents(question, machine_id)
    target_code = catalog[machine_id]["machineCode"] if (machine_id and machine_id in catalog) else None
    tools_invoked: List[str] = []
    sources: List[Dict[str, Any]] = []
    sections: List[str] = []
    payload: Dict[str, Any] = {}

    needs_sql = bool(intents & {"ml_predictions", "incidents", "downtime", "maintenance", "sensor_abnormalities"})
    resolved_engine = engine if engine is not None else (engine_fn() if (needs_sql and engine_fn is not None) else None)

    if "sensor_abnormalities" in intents and (resolved_engine is not None or fleet_rows):
        tools_invoked.append("sensor_abnormalities")
        abn_data = tool_get_sensor_abnormalities(
            resolved_engine,
            catalog,
            fleet_rows,
            machine_id=machine_id,
            now=now,
            sql_fn=sql_fn,
        )
        payload["sensor_abnormalities"] = abn_data
        findings = abn_data.get("unified_findings") or []
        if findings:
            abn_lines = []
            for idx, item in enumerate(findings[:8], 1):
                src_id = f"ABN{idx}"
                sources.append({
                    "id": src_id,
                    "kind": "sensor_abnormality",
                    "title": f"{item['machine_id']} ({item['machine_code']}) · {item['sensor_name']} · {item['detection_source']}",
                    "source": f"FactoryPulse {item['detection_source']}",
                    "timestamp": item.get("timestamp"),
                    "excerpt": (
                        f"Detection: {item['detection_source']}; Reading: {item['actual_reading']}; "
                        f"Range: {item['validated_range']}; ML prediction: {item.get('ml_prediction', 'unavailable')}; "
                        f"Finding: {item['abnormality_description']} Inspection: {item['recommended_inspection']}"
                    ),
                })
                desc_one_sentence = str(item['abnormality_description']).replace('. ', '; ').rstrip('.')
                insp_one_sentence = str(item['recommended_inspection']).replace('. ', '; ').rstrip('.')
                abn_lines.append(
                    f"[{src_id}] [{item['detection_source']}] {item['machine_id']} ({item['machine_code']}) · "
                    f"{item['sensor_name']} ({item['actual_reading']}, range {item['validated_range']}, "
                    f"ML: {item.get('ml_prediction', 'unavailable')}): {desc_one_sentence}; "
                    f"Recommended inspection: {insp_one_sentence}."
                )
            sections.append("Sensor Abnormality & Multi-Sensor Pattern Findings:\n" + "\n".join(abn_lines))
        else:
            counts = abn_data.get("counts") or {}
            sections.append(
                f"No active threshold violations or multi-sensor abnormal patterns detected across "
                f"{abn_data.get('total_machines', 0)} authorized machine(s) "
                f"(quality/missing/stale channel flags: {counts.get('quality_issues', 0)})."
            )

    if "ml_predictions" in intents and resolved_engine is not None:
        tools_invoked.append("ml_predictions_history")
        ml_data = tool_get_ml_predictions(resolved_engine, catalog, machine_id=machine_id, history_limit=5, sql_fn=sql_fn)
        payload["ml_predictions"] = ml_data
        latest = ml_data["latest"]
        if machine_id:
            if latest:
                row = latest[0]
                src_id = "ML1"
                p_crit = row.get("probability_critical")
                p_susp = row.get("probability_suspect")
                p_norm = row.get("probability_normal")
                crit_pct = f"{p_crit * 100:.1f}%" if isinstance(p_crit, (int, float)) else "unavailable"
                susp_pct = f"{p_susp * 100:.1f}%" if isinstance(p_susp, (int, float)) else "unavailable"
                norm_pct = f"{p_norm * 100:.1f}%" if isinstance(p_norm, (int, float)) else "unavailable"
                sources.append({
                    "id": src_id,
                    "kind": "ml_prediction",
                    "title": f"{row['machine_id']} ({row['machine_code']}) ML Health Prediction",
                    "source": "FactoryPulse MySQL machine_health_predictions",
                    "timestamp": row.get("telemetry_timestamp") or row.get("created_at"),
                    "excerpt": (
                        f"Class: {row['predicted_class']}; probabilities Normal {norm_pct}, Suspect {susp_pct}, "
                        f"Critical {crit_pct}; data_quality: {row.get('data_quality')}; status: {row.get('inference_status')}; "
                        f"advisory_only: {row.get('advisory_only')}; history_points: {len(ml_data['history'])}."
                    ),
                })
                sections.append(
                    f"[{src_id}] {row['machine_id']} ML predicted health: {row['predicted_class']} "
                    f"(Critical score {crit_pct}, Suspect {susp_pct}, Normal {norm_pct}; "
                    f"{len(ml_data['history'])} saved prediction snapshot(s))."
                )
            else:
                sections.append(f"No saved ML prediction history found yet for {machine_id}.")
        else:
            crit_or_susp = ml_data["critical_machines"] + ml_data["suspect_machines"]
            highlighted = crit_or_susp[:6] if crit_or_susp else latest[:6]
            if highlighted:
                for idx, row in enumerate(highlighted, 1):
                    src_id = f"ML{idx}"
                    p_crit = row.get("probability_critical")
                    crit_pct = f"{p_crit * 100:.1f}%" if isinstance(p_crit, (int, float)) else "unavailable"
                    sources.append({
                        "id": src_id,
                        "kind": "ml_prediction",
                        "title": f"{row['machine_id']} ({row['machine_code']}) ML Health",
                        "source": "FactoryPulse MySQL machine_health_predictions",
                        "timestamp": row.get("telemetry_timestamp") or row.get("created_at"),
                        "excerpt": (
                            f"Class: {row['predicted_class']}; Critical probability: {crit_pct}; "
                            f"status: {row.get('inference_status')}; data_quality: {row.get('data_quality')}."
                        ),
                    })
                if crit_or_susp:
                    sections.append(
                        "ML Health Summary — "
                        + "; ".join(
                            f"[ML{i}] {r['machine_id']} ({r['machine_code']}): {r['predicted_class']}"
                            + (f" ({r['probability_critical']*100:.1f}% critical)" if isinstance(r.get("probability_critical"), (int, float)) else "")
                            for i, r in enumerate(highlighted, 1)
                        )
                    )
                else:
                    sections.append(
                        f"No machines currently have Critical or Suspect ML predictions across {len(latest)} monitored machine(s) "
                        + ", ".join(f"[ML{i}] {r['machine_id']}: {r['predicted_class']}" for i, r in enumerate(highlighted, 1))
                        + "."
                    )
            else:
                sections.append("No ML prediction records have been persisted yet for your authorized scope.")

    if "incidents" in intents and resolved_engine is not None:
        tools_invoked.append("incident_history")
        want_five = bool(re.search(r'\b(five|5|last|recent|latest)\b', question.lower()))
        limit = 5 if (want_five or not machine_id) else 5
        inc_rows = tool_get_incidents(
            resolved_engine,
            allowed_codes,
            machine_code=target_code,
            limit=limit,
            only_open=("critical condition" in question.lower()),
            sql_fn=sql_fn,
        )
        payload["incidents"] = inc_rows
        if inc_rows:
            lines = []
            for idx, inc in enumerate(inc_rows, 1):
                src_id = f"INC{idx}"
                sources.append({
                    "id": src_id,
                    "kind": "incident",
                    "title": f"{inc['incident_code']} · {inc['machine_code']} ({inc['severity']})",
                    "source": "FactoryPulse MySQL incidents",
                    "timestamp": inc.get("created_at"),
                    "excerpt": (
                        f"Status: {inc['status']}; Severity: {inc['severity']}; Origin: {inc['alert_origin']}; "
                        f"Area: {inc['component_area']}; Symptom: {inc['symptom_description']}; Created: {inc.get('created_at')}."
                    ),
                })
                lines.append(
                    f"[{src_id}] {inc['incident_code']} ({inc['machine_code']}, {inc['severity']}, {inc['status']}, {inc['alert_origin']}): "
                    f"{inc['symptom_description']}"
                )
            sections.append("Authorized Incidents:\n" + "\n".join(lines))
        else:
            sections.append(
                f"No recorded incidents found for {target_code or 'your authorized machines'}."
            )

    if "downtime" in intents and resolved_engine is not None:
        tools_invoked.append("downtime_analytics")
        dt_rows = tool_get_fleet_downtime(resolved_engine, catalog, machine_id=machine_id, minutes=60, now=now, sql_fn=sql_fn)
        payload["downtime_ranking"] = dt_rows[:10]
        nonzero = [d for d in dt_rows if d["stopped_seconds"] > 0]
        target_list = nonzero[:5] if nonzero else dt_rows[:5]
        if target_list:
            for idx, d in enumerate(target_list, 1):
                src_id = f"DT{idx}"
                sources.append({
                    "id": src_id,
                    "kind": "downtime",
                    "title": f"{d['machine_id']} ({d['machine_code']}) Downtime",
                    "source": "FactoryPulse MySQL simulator_sensor_readings STOPPED intervals",
                    "excerpt": (
                        f"Observed STOPPED time in last {d['window_minutes']} min: {d['stopped_seconds']} seconds "
                        f"across {d['interval_count']} stopped interval(s); current stop: {d['current_downtime_seconds']} seconds."
                    ),
                })
            if nonzero:
                top = nonzero[0]
                sections.append(
                    f"Highest observed downtime (last 60m): [DT1] {top['machine_id']} ({top['machine_code']}) "
                    f"with {top['stopped_seconds']:.1f}s explicit STOPPED time ({top['interval_count']} interval(s))."
                )
            else:
                sections.append("Observed downtime in the last 60 minutes is 0.0 seconds across authorized reporting machines.")
        else:
            sections.append("No saved downtime observations found in the last 60 minutes for your scope.")

    if "maintenance" in intents and resolved_engine is not None:
        tools_invoked.append("maintenance_work_orders")
        wo_rows = tool_get_maintenance_records(resolved_engine, user, allowed_codes, machine_code=target_code, limit=10, sql_fn=sql_fn)
        payload["maintenance_work_orders"] = wo_rows
        if wo_rows:
            lines = []
            for idx, wo in enumerate(wo_rows[:6], 1):
                src_id = f"WO{idx}"
                sources.append({
                    "id": src_id,
                    "kind": "maintenance",
                    "title": f"{wo['order_code']} · {wo['machine_code']} ({wo['priority']})",
                    "source": "FactoryPulse MySQL maintenance_work_orders",
                    "timestamp": wo.get("created_at"),
                    "excerpt": (
                        f"Work order {wo['order_code']} for incident #{wo['incident_id']} on {wo['machine_code']}; "
                        f"Priority: {wo['priority']}; Status: {wo['status']}; Created: {wo.get('created_at')}."
                    ),
                })
                lines.append(
                    f"[{src_id}] {wo['order_code']} ({wo['machine_code']} · {wo['priority']} · {wo['status']})"
                )
            sections.append("Open Maintenance Work Orders:\n" + "\n".join(lines))
        else:
            sections.append(f"No unfinished maintenance work orders in scope for {target_code or 'authorized machines'}.")

    if "production" in intents:
        tools_invoked.append("production_counters")
        prod_rows = tool_get_production_summary(fleet_rows, catalog, machine_id=machine_id)
        payload["production_summary"] = prod_rows
        if prod_rows:
            for idx, pr in enumerate(prod_rows[:5], 1):
                src_id = f"PROD{idx}"
                counters = pr["counters"]
                parts_desc = ", ".join(f"{k}: {v['value']} {v['unit']}" for k, v in sorted(counters.items()))
                sources.append({
                    "id": src_id,
                    "kind": "production",
                    "title": f"{pr['machine_id']} ({pr['machine_code']}) Simulator Counters",
                    "source": "FactoryPulse MySQL simulator_sensor_readings (estimated simulator counters)",
                    "timestamp": pr.get("timestamp"),
                    "excerpt": parts_desc + ". Estimated simulator values; not verified plant ERP production.",
                })
            sections.append(
                "Observed Production Counters (estimated simulator data): "
                + "; ".join(f"[PROD{i}] {p['machine_id']}: " + ", ".join(f"{k}={v['value']}" for k, v in p["counters"].items()) for i, p in enumerate(prod_rows[:3], 1))
            )

    return {
        "intents": sorted(intents),
        "tools_invoked": tools_invoked,
        "sources": sources,
        "sections": sections,
        "data": payload,
    }
