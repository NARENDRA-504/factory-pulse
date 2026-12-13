"""Phase 6 comprehensive test suite for intelligent 7-channel sensor abnormality detection."""
import datetime as dt
import json
import sqlite3
import unittest

from api_server.answer_grounding import check_answer
from api_server.assistant_tools import (
    classify_incident_origin,
    detect_assistant_intents,
    gather_assistant_evidence,
)
from api_server.sensor_abnormality import (
    SUPPORTED_CHANNELS,
    AnomalyAlertTracker,
    evaluate_machine_abnormalities,
    extract_machine_limits_map,
    query_fleet_abnormality_overview,
    query_machine_abnormality_context,
)


NOW = dt.datetime(2026, 12, 12, 15, 0, 0, tzinfo=dt.timezone.utc)
MACHINE = {
    "machineId": "MCH-001",
    "machineCode": "CNC-5AX-001",
    "displayName": "Hermle C400 5-Axis",
}
NOMINAL_RANGES = {
    "Temperature": (30.0, 65.0),
    "Vibration": (0.2, 3.5),
    "RPM": (1500.0, 6000.0),
    "Current": (6.0, 22.0),
    "Motor Load": (20.0, 80.0),
    "Pressure": (3.5, 6.5),
    "Coolant Flow": (10.0, 22.0),
}
NOMINAL_VALUES = {
    "Temperature": 45.0,
    "Vibration": 1.4,
    "RPM": 4200.0,
    "Current": 12.0,
    "Motor Load": 50.0,
    "Pressure": 5.0,
    "Coolant Flow": 16.0,
}


class SqliteResult:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar(self):
        if not self._rows:
            return None
        row = self._rows[0]
        return row[0] if not isinstance(row, sqlite3.Row) else row[row.keys()[0]]


class SqliteConn:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.commit()

    def execute(self, statement, params=None):
        sql = str(statement)
        args = {}
        if params:
            import re

            for k, v in params.items():
                if isinstance(v, dt.datetime):
                    args[k] = v.isoformat(sep=" ")
                else:
                    args[k] = v
            # Convert SQLAlchemy :name parameters safely only if needed
        cur = self.db.execute(sql, args)
        return SqliteResult(cur.fetchall())


class SqliteEngine:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row

    def connect(self):
        return SqliteConn(self.db)

    def begin(self):
        return SqliteConn(self.db)


def make_reading(
    sensor_name,
    value,
    ts,
    *,
    machine_id="MCH-001",
    machine_code="CNC-5AX-001",
    unit=None,
    quality="GOOD",
    status="NORMAL",
    expected_min=None,
    expected_max=None,
):
    lo, hi = NOMINAL_RANGES[sensor_name]
    if expected_min is None and expected_max is None:
        expected_min, expected_max = lo, hi
    return {
        "machine_id": machine_id,
        "machine_code": machine_code,
        "sensor_name": sensor_name,
        "sensor_unit": unit if unit is not None else SUPPORTED_CHANNELS[sensor_name],
        "sensor_value": value,
        "sensor_value_json": json.dumps(value),
        "data_quality": quality,
        "expected_min": expected_min,
        "expected_max": expected_max,
        "machine_status": status,
        "timestamp": ts.isoformat(),
        "reading_timestamp": ts.isoformat(sep=" "),
        "reading_id": f"{machine_id}-{sensor_name}-{ts.isoformat()}",
    }


def make_nominal_snapshot(ts, overrides=None, status="NORMAL"):
    overrides = overrides or {}
    rows = []
    for sensor_name, val in NOMINAL_VALUES.items():
        rows.append(
            make_reading(
                sensor_name,
                overrides.get(sensor_name, val),
                ts,
                status=status,
            )
        )
    return rows


class Phase6AbnormalityTests(unittest.TestCase):
    def test_normal_7_channel_readings_raise_no_abnormalities(self):
        history = []
        for step in (240, 180, 120, 60, 0):
            ts = NOW - dt.timedelta(seconds=step)
            history.extend(make_nominal_snapshot(ts))
        latest = make_nominal_snapshot(NOW)

        res = evaluate_machine_abnormalities(
            machine=MACHINE,
            latest_rows=latest,
            history_rows=history,
            ml_prediction={"predicted_class": "Normal", "probability_normal": 0.91, "inference_status": "shadow_only"},
            now=NOW,
        )
        self.assertEqual(res["threshold_violations"], [])
        self.assertEqual(res["sensor_anomaly_analytics"], [])
        self.assertEqual(res["unified_findings"], [])
        self.assertEqual(res["counts"]["quality_issues"], 0)
        self.assertEqual(res["ml_prediction"]["predicted_class"], "Normal")
        self.assertEqual(len(res["channel_states"]), 7)

    def test_individual_threshold_violations_across_all_7_channels_and_sql_limits(self):
        # Verify SQL operating_limits / sensor_configuration overrides work and preserve operational keys
        limits_map = extract_machine_limits_map(
            operating_limits={
                "factorypulse_operations": {"scrap_inr_per_part": 150},
                "factorypulse_usage": {"hours": 12.5},
                "sensor_limits": {"Temperature": {"min": 32.0, "max": 58.0, "unit": "°C"}},
            },
            sensor_configuration={
                "channels": {"Motor Load": {"expected_min": 25.0, "expected_max": 75.0}}
            },
        )
        self.assertIn("Temperature", limits_map)
        self.assertIn("Motor Load", limits_map)
        self.assertEqual(limits_map["Temperature"]["max"], 58.0)

        # Trigger violation on every one of the 7 channels
        breached = {
            "Temperature": 61.0,    # breaches SQL limit max 58.0 (even though row expected_max is 65.0)
            "Vibration": 4.4,
            "RPM": 900.0,
            "Current": 25.5,
            "Motor Load": 78.0,     # breaches SQL sensor_configuration max 75.0
            "Pressure": 2.9,
            "Coolant Flow": 7.5,
        }
        latest = make_nominal_snapshot(NOW, overrides=breached, status="WARNING")
        res = evaluate_machine_abnormalities(
            machine=MACHINE,
            latest_rows=latest,
            history_rows=latest,
            operating_limits={"sensor_limits": {"Temperature": {"min": 32.0, "max": 58.0}}},
            sensor_configuration={"channels": {"Motor Load": {"expected_min": 25.0, "expected_max": 75.0}}},
            ml_prediction={"predicted_class": "Suspect", "probability_suspect": 0.62, "probability_critical": 0.12},
            now=NOW,
        )
        violated_sensors = {v["sensor_name"] for v in res["threshold_violations"]}
        self.assertEqual(violated_sensors, set(SUPPORTED_CHANNELS.keys()))
        for v in res["threshold_violations"]:
            self.assertEqual(v["detection_source"], "Threshold Rule")
            self.assertTrue(v["recommended_inspection"])
        # Strictly separated ML Prediction finding as well
        sources = {f["detection_source"] for f in res["unified_findings"]}
        self.assertEqual(sources, {"Threshold Rule", "ML Prediction"})

    def test_never_fabricates_missing_operating_limits(self):
        row = make_reading("Temperature", 99.0, NOW, expected_min=None, expected_max=None)
        row["expected_min"] = None
        row["expected_max"] = None
        res = evaluate_machine_abnormalities(
            machine=MACHINE,
            latest_rows=[row],
            history_rows=[row],
            now=NOW,
        )
        self.assertEqual(res["threshold_violations"], [])
        self.assertEqual(res["channel_states"]["Temperature"]["validated_range"], "Not configured")
        self.assertEqual(res["channel_states"]["Temperature"]["status"], "no_validated_range")

    def test_multi_sensor_pattern_temp_and_vibration_escalation(self):
        history = []
        temps = [44.0, 46.5, 49.0, 52.0]
        vibs = [1.4, 1.8, 2.2, 2.6]
        for idx, (t_val, v_val) in enumerate(zip(temps, vibs)):
            ts = NOW - dt.timedelta(seconds=(len(temps) - 1 - idx) * 20)
            history.extend(make_nominal_snapshot(ts, overrides={"Temperature": t_val, "Vibration": v_val}))
        latest = make_nominal_snapshot(NOW, overrides={"Temperature": temps[-1], "Vibration": vibs[-1]})

        res = evaluate_machine_abnormalities(machine=MACHINE, latest_rows=latest, history_rows=history, now=NOW)
        codes = {p["pattern_code"] for p in res["sensor_anomaly_analytics"]}
        self.assertIn("TEMP_VIBRATION_ESCALATION", codes)
        pat = next(p for p in res["sensor_anomaly_analytics"] if p["pattern_code"] == "TEMP_VIBRATION_ESCALATION")
        self.assertEqual(pat["detection_source"], "Sensor Anomaly Analytics")
        self.assertIn("Potential abnormality requiring inspection", pat["abnormality_description"])
        self.assertIn("does not prove component failure", pat["abnormality_description"])

    def test_multi_sensor_pattern_current_load_mismatch_and_proxy_caveat(self):
        # Current near upper bound while Motor Load remains unusually low
        history = []
        for idx, curr in enumerate([16.5, 18.0, 19.5, 20.5]):
            ts = NOW - dt.timedelta(seconds=(3 - idx) * 20)
            history.extend(make_nominal_snapshot(ts, overrides={"Current": curr, "Motor Load": 22.0}))
        latest = make_nominal_snapshot(NOW, overrides={"Current": 20.5, "Motor Load": 22.0})

        res = evaluate_machine_abnormalities(machine=MACHINE, latest_rows=latest, history_rows=history, now=NOW)
        codes = {p["pattern_code"] for p in res["sensor_anomaly_analytics"]}
        self.assertIn("CURRENT_LOAD_ABNORMAL_PAIR", codes)
        pat = next(p for p in res["sensor_anomaly_analytics"] if p["pattern_code"] == "CURRENT_LOAD_ABNORMAL_PAIR")
        self.assertIn("torque range", pat["abnormality_description"].lower())

    def test_multi_sensor_pattern_rpm_and_temperature_fluctuation(self):
        history = []
        rpm_vals = [4200.0, 3950.0, 4420.0, 3850.0]
        temp_vals = [45.0, 48.2, 46.1, 49.6]
        for idx, (r_val, t_val) in enumerate(zip(rpm_vals, temp_vals)):
            ts = NOW - dt.timedelta(seconds=(3 - idx) * 20)
            history.extend(make_nominal_snapshot(ts, overrides={"RPM": r_val, "Temperature": t_val}))
        latest = make_nominal_snapshot(NOW, overrides={"RPM": rpm_vals[-1], "Temperature": temp_vals[-1]})

        res = evaluate_machine_abnormalities(machine=MACHINE, latest_rows=latest, history_rows=history, now=NOW)
        codes = {p["pattern_code"] for p in res["sensor_anomaly_analytics"]}
        self.assertIn("RPM_TEMPERATURE_INSTABILITY", codes)

    def test_multi_sensor_pattern_pressure_and_coolant_flow_reduction(self):
        history = []
        press_vals = [5.0, 5.4, 5.9, 6.2]
        flow_vals = [16.0, 14.5, 13.0, 11.4]
        for idx, (p_val, f_val) in enumerate(zip(press_vals, flow_vals)):
            ts = NOW - dt.timedelta(seconds=(3 - idx) * 20)
            history.extend(make_nominal_snapshot(ts, overrides={"Pressure": p_val, "Coolant Flow": f_val}))
        latest = make_nominal_snapshot(NOW, overrides={"Pressure": press_vals[-1], "Coolant Flow": flow_vals[-1]})

        res = evaluate_machine_abnormalities(machine=MACHINE, latest_rows=latest, history_rows=history, now=NOW)
        codes = {p["pattern_code"] for p in res["sensor_anomaly_analytics"]}
        self.assertIn("PRESSURE_COOLANT_IMBALANCE", codes)

    def test_missing_stale_noisy_unit_mismatch_and_stopped_guards(self):
        stale_row = make_reading("Temperature", 95.0, NOW - dt.timedelta(seconds=45))
        noisy_row = make_reading("Vibration", 9.9, NOW, quality="NOISY")
        bad_unit = make_reading("Pressure", 10.0, NOW, unit="psi")
        future_row = make_reading("Current", 40.0, NOW + dt.timedelta(seconds=15))
        res = evaluate_machine_abnormalities(
            machine=MACHINE,
            latest_rows=[stale_row, noisy_row, bad_unit, future_row],
            history_rows=[stale_row, noisy_row, bad_unit, future_row],
            now=NOW,
            stale_seconds=30,
        )
        # Invalid/stale/noisy sensors must NOT emit threshold violations or fabricated multi-sensor claims
        self.assertEqual(res["threshold_violations"], [])
        self.assertEqual(res["sensor_anomaly_analytics"], [])
        self.assertEqual(res["counts"]["quality_issues"], 7)

        # STOPPED machines must suppress dynamic cross-sensor analytics
        stopped_hist = []
        for idx, flow in enumerate([16.0, 12.0, 8.0, 0.0]):
            stopped_hist.extend(
                make_nominal_snapshot(NOW - dt.timedelta(seconds=(3 - idx) * 20), overrides={"Coolant Flow": flow}, status="STOPPED")
            )
        stopped_res = evaluate_machine_abnormalities(
            machine=MACHINE,
            latest_rows=make_nominal_snapshot(NOW, overrides={"Coolant Flow": 0.0}, status="STOPPED"),
            history_rows=stopped_hist,
            now=NOW,
        )
        self.assertEqual(stopped_res["sensor_anomaly_analytics"], [])
        self.assertEqual(stopped_res["threshold_violations"], [])

    def test_sustained_tracker_recovery_cooldown_and_dedup(self):
        tracker = AnomalyAlertTracker()
        pat = {
            "pattern_code": "PRESSURE_COOLANT_IMBALANCE",
            "machine_id": "MCH-001",
            "machine_code": "CNC-5AX-001",
            "sensor_name": "Pressure + Coolant Flow",
            "severity": "High",
            "timestamp": NOW.isoformat(),
        }
        # Sample 1 and duplicate same timestamp -> must not trigger yet
        self.assertEqual(tracker.evaluate(machine_id="MCH-001", patterns=[pat], now=NOW), [])
        self.assertEqual(tracker.evaluate(machine_id="MCH-001", patterns=[pat], now=NOW + dt.timedelta(seconds=5)), [])

        # Sample 2 at +15s -> still under 3 samples & 30s
        pat2 = {**pat, "timestamp": (NOW + dt.timedelta(seconds=15)).isoformat()}
        self.assertEqual(tracker.evaluate(machine_id="MCH-001", patterns=[pat2], now=NOW + dt.timedelta(seconds=15)), [])

        # Sample 3 at +35s -> sustained confirmed! Fires once
        pat3 = {**pat, "timestamp": (NOW + dt.timedelta(seconds=35)).isoformat()}
        due = tracker.evaluate(machine_id="MCH-001", patterns=[pat3], now=NOW + dt.timedelta(seconds=35))
        self.assertEqual(len(due), 1)

        # Sample 4 while still active -> deduplicated
        pat4 = {**pat, "timestamp": (NOW + dt.timedelta(seconds=50)).isoformat()}
        self.assertEqual(tracker.evaluate(machine_id="MCH-001", patterns=[pat4], now=NOW + dt.timedelta(seconds=50)), [])

        # Clear pattern for 3 cycles -> recovers active_alert, but cooldown (900s) still suppresses immediate re-alert
        for i in range(3):
            self.assertEqual(
                tracker.evaluate(machine_id="MCH-001", patterns=[], now=NOW + dt.timedelta(seconds=60 + i * 10)),
                [],
            )
        for sec in (100, 115, 135):
            p = {**pat, "timestamp": (NOW + dt.timedelta(seconds=sec)).isoformat()}
            self.assertEqual(
                tracker.evaluate(machine_id="MCH-001", patterns=[p], now=NOW + dt.timedelta(seconds=sec)),
                [],
            )

        # After cooldown (900s) and recovery + 3 sustained samples -> allowed again
        later = NOW + dt.timedelta(seconds=1000)
        for i in range(3):
            tracker.evaluate(machine_id="MCH-001", patterns=[], now=later + dt.timedelta(seconds=i * 5))
        fired_after = []
        for sec in (1020, 1035, 1055):
            t_cur = NOW + dt.timedelta(seconds=sec)
            fired_after.extend(
                tracker.evaluate(
                    machine_id="MCH-001",
                    patterns=[{**pat, "timestamp": t_cur.isoformat()}],
                    now=t_cur,
                )
            )
        self.assertEqual(len(fired_after), 1)

    def test_sql_pipeline_assistant_integration_and_answer_grounding(self):
        self.assertEqual(classify_incident_origin("Automatic sensor alert: Temperature"), "THRESHOLD_RULE_ALERT")
        self.assertEqual(classify_incident_origin("ML early warning: Critical failure horizon"), "ML_PREDICTIVE_ALERT")
        self.assertEqual(classify_incident_origin("Sensor anomaly analytics: PRESSURE_COOLANT_IMBALANCE"), "SENSOR_ANOMALY_ANALYTICS")
        self.assertEqual(classify_incident_origin("Spindle Motor"), "MANUAL_OR_OPERATOR_INCIDENT")
        self.assertEqual(detect_assistant_intents("Explain shift production target", None), {"production"})

        engine = SqliteEngine()
        with engine.begin() as conn:
            conn.execute(
                "CREATE TABLE machines (machine_id TEXT, machine_code TEXT, operating_limits TEXT, sensor_configuration TEXT)"
            )
            conn.execute(
                "CREATE TABLE simulator_sensor_readings (id INTEGER PRIMARY KEY AUTOINCREMENT, machine_id TEXT, machine_code TEXT, sensor_name TEXT, sensor_unit TEXT, sensor_value_json TEXT, data_quality TEXT, expected_min REAL, expected_max REAL, machine_status TEXT, reading_timestamp TEXT, reading_id TEXT)"
            )
            conn.execute(
                "CREATE TABLE simulator_sensor_latest (reading_row_id INTEGER)"
            )
            conn.execute(
                "CREATE TABLE machine_health_predictions (id INTEGER PRIMARY KEY AUTOINCREMENT, prediction_id TEXT, machine_id TEXT, machine_code TEXT, predicted_class TEXT, probability_normal REAL, probability_suspect REAL, probability_critical REAL, model_version INTEGER, model_name TEXT, model_sha256 TEXT, telemetry_timestamp TEXT, data_quality TEXT, inference_status TEXT, advisory_only INTEGER, alert_triggered INTEGER, alert_suppressed_reason TEXT, incident_id INTEGER, sensor_snapshot TEXT, created_at TEXT)"
            )
            conn.execute(
                "INSERT INTO machines VALUES (:mid, :code, :op, :cfg)",
                {
                    "mid": "MCH-001",
                    "code": "CNC-5AX-001",
                    "op": json.dumps({"sensor_limits": {"Temperature": {"min": 30.0, "max": 60.0}}}),
                    "cfg": "{}",
                },
            )
            # Insert escalating Temp + Vibration plus coolant drop + pressure rise into SQLite history
            seq = [
                (60, {"Temperature": 48.0, "Vibration": 1.6, "Pressure": 5.0, "Coolant Flow": 16.0}),
                (40, {"Temperature": 53.0, "Vibration": 2.2, "Pressure": 5.6, "Coolant Flow": 13.5}),
                (20, {"Temperature": 58.0, "Vibration": 2.8, "Pressure": 6.1, "Coolant Flow": 11.2}),
                (0, {"Temperature": 63.0, "Vibration": 3.4, "Pressure": 6.7, "Coolant Flow": 9.2}),
            ]
            latest_ids = []
            for age_s, ov in seq:
                ts = NOW - dt.timedelta(seconds=age_s)
                snap = make_nominal_snapshot(ts, overrides=ov, status="WARNING")
                for item in snap:
                    conn.db.execute(
                        "INSERT INTO simulator_sensor_readings(machine_id, machine_code, sensor_name, sensor_unit, sensor_value_json, data_quality, expected_min, expected_max, machine_status, reading_timestamp, reading_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            item["machine_id"],
                            item["machine_code"],
                            item["sensor_name"],
                            item["sensor_unit"],
                            item["sensor_value_json"],
                            item["data_quality"],
                            item["expected_min"],
                            item["expected_max"],
                            item["machine_status"],
                            item["reading_timestamp"],
                            item["reading_id"],
                        ),
                    )
                    if age_s == 0:
                        latest_ids.append(conn.db.execute("SELECT last_insert_rowid()").fetchone()[0])
            for lid in latest_ids:
                conn.db.execute("INSERT INTO simulator_sensor_latest VALUES (?)", (lid,))
            conn.db.execute(
                "INSERT INTO machine_health_predictions(prediction_id, machine_id, machine_code, predicted_class, probability_normal, probability_suspect, probability_critical, model_version, model_name, telemetry_timestamp, data_quality, inference_status, advisory_only, alert_triggered, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("PRED-1", "MCH-001", "CNC-5AX-001", "Suspect", 0.25, 0.58, 0.17, 2, "Balanced Random Forest", NOW.isoformat(), "GOOD", "shadow_only", 1, 0, NOW.isoformat()),
            )

        catalog = {"MCH-001": MACHINE}
        single_ctx = query_machine_abnormality_context(engine, machine=MACHINE, now=NOW)
        self.assertGreaterEqual(len(single_ctx["threshold_violations"]), 1)  # Temp 63 > 60, Pressure 6.7 > 6.5, Flow 9.2 < 10
        self.assertGreaterEqual(len(single_ctx["sensor_anomaly_analytics"]), 2)
        self.assertEqual(single_ctx["ml_prediction"]["predicted_class"], "Suspect")

        fleet_ctx = query_fleet_abnormality_overview(engine, catalog=catalog, now=NOW)
        self.assertEqual(fleet_ctx["total_machines"], 1)
        self.assertEqual(fleet_ctx["machines_with_findings"], 1)

        evidence = gather_assistant_evidence(
            question="Which sensors are abnormal on MCH-001 and what multi-sensor patterns need inspection?",
            engine=engine,
            user={"id": 1, "role": "Supervisor"},
            catalog=catalog,
            allowed_codes={"CNC-5AX-001"},
            fleet_rows=[],
            machine_id="MCH-001",
            now=NOW,
        )
        self.assertIn("sensor_abnormalities", evidence["tools_invoked"])
        self.assertTrue(any(s["id"].startswith("ABN") for s in evidence["sources"]))
        answer_text = "\n\n".join(evidence["sections"])
        self.assertIn("Threshold Rule", answer_text)
        self.assertIn("Sensor Anomaly Analytics", answer_text)
        self.assertIn("[ABN1]", answer_text)
        self.assertEqual(check_answer(evidence["sections"][0], evidence["sources"])["status"], "passed")
        self.assertEqual(check_answer(evidence["sections"][1], evidence["sources"])["status"], "passed")

    def test_powerbi_alert_summary_view_parity_and_machine_code_normalization(self):
        from pathlib import Path
        import re

        sql_file = Path("scripts/migrations/20261211_ml_predictive_maintenance.sql").read_text(encoding="utf-8")
        self.assertIn("WHEN i.component_area LIKE 'Sensor anomaly analytics%' THEN 'SENSOR_ANOMALY_ANALYTICS'", sql_file)

        engine = SqliteEngine()
        with engine.begin() as conn:
            conn.execute(
                "CREATE TABLE incidents (id INTEGER PRIMARY KEY AUTOINCREMENT, machine_code TEXT, status TEXT, component_area TEXT, created_at TEXT)"
            )
            conn.execute(
                """
                CREATE VIEW v_factorypulse_ml_alert_summary AS
                SELECT
                  i.machine_code,
                  CASE
                    WHEN i.component_area LIKE 'ML early warning%' THEN 'ML_PREDICTIVE_ALERT'
                    WHEN i.component_area LIKE 'Automatic sensor alert%' THEN 'THRESHOLD_RULE_ALERT'
                    WHEN i.component_area LIKE 'Sensor anomaly analytics%' THEN 'SENSOR_ANOMALY_ANALYTICS'
                    ELSE 'MANUAL_OR_OPERATOR_INCIDENT'
                  END AS alert_origin,
                  COUNT(*) AS total_incidents,
                  SUM(CASE WHEN i.status <> 'Closed' THEN 1 ELSE 0 END) AS open_incidents,
                  SUM(CASE WHEN i.status = 'Closed' THEN 1 ELSE 0 END) AS closed_incidents,
                  MAX(i.created_at) AS latest_incident_at
                FROM incidents i
                GROUP BY i.machine_code, alert_origin
                """
            )
            samples = [
                ("CNC-5AX-001", "Open", "ML early warning: Critical failure horizon", "2026-12-12T10:00:00Z"),
                ("CNC-5AX-001", "Open", "Automatic sensor alert: Temperature", "2026-12-12T10:01:00Z"),
                ("CNC-5AX-001", "Open", "Sensor anomaly analytics: TEMP_VIBRATION_ESCALATION", "2026-12-12T10:02:00Z"),
                ("CNC-5AX-001", "Closed", "Spindle Motor", "2026-12-12T10:03:00Z"),
            ]
            for row in samples:
                conn.db.execute(
                    "INSERT INTO incidents (machine_code, status, component_area, created_at) VALUES (?,?,?,?)",
                    row,
                )
            view_rows = conn.execute("SELECT machine_code, alert_origin, total_incidents FROM v_factorypulse_ml_alert_summary").mappings().all()

        origins = {r["alert_origin"] for r in view_rows}
        expected = {classify_incident_origin(s[2]) for s in samples}
        self.assertEqual(origins, expected)
        self.assertEqual(
            origins,
            {"ML_PREDICTIVE_ALERT", "THRESHOLD_RULE_ALERT", "SENSOR_ANOMALY_ANALYTICS", "MANUAL_OR_OPERATOR_INCIDENT"},
        )

        # Verify operational_insights.py, ml_monitoring.py, and operational_readiness.py normalize canonical_id
        oi_src = Path("api_server/operational_insights.py").read_text(encoding="utf-8")
        self.assertIn("canonical_id = machine.get('machineId') or machine_id", oi_src)
        self.assertIn("machine_id=machine.get('machineId') or machine_id", oi_src)
        self.assertIsNone(re.search(r"if\s+r\.machine_id\s*==\s*machine_id\b", oi_src))

        ml_src = Path("api_server/ml_monitoring.py").read_text(encoding="utf-8")
        self.assertIn('canonical_id = machine.get("machineId") or machine_id', ml_src)
        self.assertIn("query_machine_prediction_history(engine, canonical_id", ml_src)

        or_src = Path("api_server/operational_readiness.py").read_text(encoding="utf-8")
        self.assertIn("canonical_id=m.get('machineId') or machine_id", or_src)
        self.assertIn("if r.machine_id==canonical_id", or_src)


if __name__ == "__main__":
    unittest.main()
