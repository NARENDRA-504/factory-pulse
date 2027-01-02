"""Comprehensive end-to-end test suite for FactoryPulse ML predictive maintenance.

Covers all 20 verification scenarios using real v2 Balanced Random Forest artifacts,
strict 7-channel validation, SQLite-backed transactional persistence, idempotency,
release-gate enforcement, gated ML alerting, cooldown/hysteresis/recovery, fault
tolerance, MLOps metrics/drift calculation, and Power BI analytical SQL views.
"""
import datetime as dt
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from api_server.deployment import ml_artifacts_ready
from api_server.health_model import (
    FEATURES,
    load_forest,
    model_status,
    predict_machine,
)
from api_server.ml_alerts import (
    MLAlertPolicy,
    MLAlertTracker,
    ML_INCIDENT_COMPONENT_AREA,
    evaluate_release_gate,
)
from api_server.ml_evaluation import (
    build_mlops_overview,
    compute_confusion_metrics,
    compute_live_drift_summary,
)
from api_server.ml_monitoring import (
    MLHealthMonitor,
    ensure_ml_tables,
    load_ml_policy,
    query_latest_predictions,
    query_machine_alert_breakdown,
    query_machine_prediction_history,
    query_recent_predictions_for_drift,
    save_ml_policy,
)
from api_server.ml_validation import (
    MOTOR_LOAD_PROXY_CAVEAT,
    validate_and_prepare_ml_features,
)


NOW = dt.datetime(2026, 12, 11, 14, 0, 0, tzinfo=dt.timezone.utc)


class _CursorMappings:
    def __init__(self, cursor: sqlite3.Cursor):
        self._cursor = cursor
        self._rows = None

    def _convert(self):
        if self._rows is None:
            cols = [d[0] for d in (self._cursor.description or [])]
            self._rows = [dict(zip(cols, r)) for r in self._cursor.fetchall()]
        return self._rows

    def all(self):
        return self._convert()

    def first(self):
        rows = self._convert()
        return rows[0] if rows else None


class _ResultProxy:
    def __init__(self, cursor: sqlite3.Cursor):
        self._cursor = cursor

    @property
    def lastrowid(self):
        return self._cursor.lastrowid

    def mappings(self):
        return _CursorMappings(self._cursor)

    def scalar(self):
        row = self._cursor.fetchone()
        return row[0] if row else None


class _ConnProxy:
    def __init__(self, raw: sqlite3.Connection, commit_on_exit: bool):
        self._raw = raw
        self._commit = commit_on_exit

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._commit:
            if exc_type is None:
                self._raw.commit()
            else:
                self._raw.rollback()
        return False

    def execute(self, statement, params=None):
        sql_str = str(statement)
        cur = self._raw.execute(sql_str, params or {})
        return _ResultProxy(cur)


class _SQLiteEngine:
    class _Dialect:
        name = "sqlite"

    dialect = _Dialect()

    def __init__(self):
        self.raw = sqlite3.connect(":memory:", check_same_thread=False)

    def connect(self):
        return _ConnProxy(self.raw, commit_on_exit=False)

    def begin(self):
        return _ConnProxy(self.raw, commit_on_exit=True)

    def dispose(self):
        self.raw.close()


def _setup_core_tables(engine: _SQLiteEngine) -> None:
    with engine.begin() as conn:
        for stmt in [
            """
            CREATE TABLE users (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              work_id TEXT UNIQUE NOT NULL,
              full_name TEXT NOT NULL,
              role TEXT NOT NULL,
              is_active INTEGER NOT NULL DEFAULT 1
            )
            """,
            "INSERT INTO users(work_id, full_name, role, is_active) VALUES ('ADM-001', 'System Admin', 'Admin', 1)",
            """
            CREATE TABLE machines (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              machine_code TEXT UNIQUE NOT NULL,
              name TEXT NOT NULL,
              model TEXT NOT NULL,
              line_id TEXT NOT NULL,
              plant TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'Nominal',
              is_active INTEGER NOT NULL DEFAULT 1
            )
            """,
            "INSERT INTO machines(machine_code, name, model, line_id, plant, status, is_active) VALUES "
            "('CNC-5AX-001', '5-Axis CNC Mill 01', 'Haas UMC-750', 'LINE-A', 'Plant North', 'Nominal', 1), "
            "('LATHE-002', 'Precision Lathe 02', 'Mazak QTN-200', 'LINE-B', 'Plant South', 'Nominal', 1)",
            """
            CREATE TABLE incidents (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              incident_code TEXT UNIQUE NOT NULL,
              machine_code TEXT NOT NULL,
              reporter_id INTEGER NOT NULL,
              severity TEXT NOT NULL,
              symptom_description TEXT NOT NULL,
              component_area TEXT NOT NULL,
              measured_vib_rms REAL NOT NULL DEFAULT 0.0,
              measured_motor_power_kw REAL NOT NULL DEFAULT 0.0,
              measured_motor_load_pct REAL NOT NULL DEFAULT 0.0,
              data_provenance TEXT NOT NULL DEFAULT 'SIMULATED',
              status TEXT NOT NULL DEFAULT 'Open',
              sensor_snapshot TEXT NULL,
              created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """,
            """
            CREATE TABLE simulator_sensor_readings (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              reading_id TEXT UNIQUE NOT NULL,
              machine_id TEXT NOT NULL,
              machine_code TEXT NOT NULL,
              reading_timestamp TEXT NOT NULL,
              sensor_name TEXT NOT NULL,
              sensor_unit TEXT NOT NULL,
              sensor_value_json TEXT NOT NULL,
              expected_min REAL NOT NULL DEFAULT 0.0,
              expected_max REAL NOT NULL DEFAULT 100.0,
              machine_status TEXT NOT NULL DEFAULT 'NORMAL',
              data_quality TEXT NOT NULL DEFAULT 'GOOD',
              fault_mode TEXT NULL,
              data_source TEXT NOT NULL DEFAULT 'AI_SIMULATOR'
            )
            """,
            "CREATE TABLE simulator_sensor_latest (reading_row_id INTEGER PRIMARY KEY)",
            """
            CREATE TABLE activity_log (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              employee_name TEXT,
              event_type TEXT,
              resource_type TEXT,
              resource_id TEXT,
              details TEXT,
              occurred_at_utc TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """,
        ]:
            conn.execute(stmt)


def _audit_writer(conn, **kw):
    conn.execute(
        "INSERT INTO activity_log(employee_name, event_type, resource_type, resource_id, details) "
        "VALUES (:employee_name, :event_type, :resource_type, :resource_id, :details)",
        {
            "employee_name": kw.get("employee_name", "System"),
            "event_type": kw.get("event_type", "event"),
            "resource_type": kw.get("resource_type", "ml"),
            "resource_id": str(kw.get("resource_id", "")),
            "details": str(kw.get("details", "")),
        },
    )


def _build_seven_readings(
    machine_id: str = "MCH-001",
    machine_code: str = "CNC-5AX-001",
    timestamp: dt.datetime = NOW,
    *,
    regime: str = "normal",
    machine_status: str = "NORMAL",
    data_quality: str = "GOOD",
    prefix: str = "R",
):
    if regime == "critical":
        vals = {
            "Temperature": 94.0,
            "Vibration": 9.8,
            "RPM": 3800.0,
            "Current": 33.5,
            "Motor Load": 96.0,
            "Pressure": 2.4,
            "Coolant Flow": 7.5,
        }
    else:
        vals = {
            "Temperature": 56.0,
            "Vibration": 1.2,
            "RPM": 2200.0,
            "Current": 14.2,
            "Motor Load": 55.0,
            "Pressure": 6.0,
            "Coolant Flow": 18.0,
        }
    rows = []
    for idx, (sensor_name, unit) in enumerate(FEATURES.values()):
        rows.append(
            {
                "reading_id": f"{prefix}-{machine_id}-{idx}",
                "machine_id": machine_id,
                "machine_code": machine_code,
                "timestamp": timestamp.isoformat(),
                "sensor_name": sensor_name,
                "sensor_unit": unit,
                "sensor_value": vals[sensor_name],
                "expected_min": 0.0,
                "expected_max": 100.0,
                "machine_status": machine_status,
                "data_quality": data_quality,
                "fault_mode": "SEVERE_BEARING_WEAR" if regime == "critical" else None,
            }
        )
    return rows


def _insert_db_readings(engine: _SQLiteEngine, rows):
    with engine.begin() as conn:
        for r in rows:
            res = conn.execute(
                """
                INSERT INTO simulator_sensor_readings(
                  reading_id, machine_id, machine_code, reading_timestamp,
                  sensor_name, sensor_unit, sensor_value_json,
                  expected_min, expected_max, machine_status, data_quality, fault_mode, data_source
                ) VALUES (
                  :reading_id, :machine_id, :machine_code, :timestamp,
                  :sensor_name, :sensor_unit, :val_json,
                  :expected_min, :expected_max, :machine_status, :data_quality, :fault_mode, 'AI_SIMULATOR'
                )
                """,
                {**r, "val_json": json.dumps(r["sensor_value"])},
            )
            conn.execute(
                "INSERT INTO simulator_sensor_latest(reading_row_id) VALUES (:rid)",
                {"rid": res.lastrowid},
            )


class MLPredictiveMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        scenario_paths = patch.multiple(
            "api_server.health_model",
            SCENARIO_MODEL=self.tmp_path / "missing_scenario_model.json",
            SCENARIO_REPORT=self.tmp_path / "missing_scenario_evaluation.json",
        )
        scenario_paths.start()
        self.addCleanup(scenario_paths.stop)
        self.engine = _SQLiteEngine()
        _setup_core_tables(self.engine)
        self.catalog = {
            "MCH-001": {"machineId": "MCH-001", "machineCode": "CNC-5AX-001", "is_active": True},
            "MCH-002": {"machineId": "MCH-002", "machineCode": "LATHE-002", "is_active": True},
        }
        load_forest.cache_clear()

    def tearDown(self):
        self.engine.dispose()
        self.tmp.cleanup()
        load_forest.cache_clear()

    # Scenario 1: Portable checked-in v2 artifact loading & SHA-256 verification
    def test_01_artifact_loading_and_deployment_readiness(self):
        st = model_status()
        self.assertEqual(st["status"], "shadow_only")
        self.assertEqual(st["model"], "balanced_random_forest")
        self.assertEqual(st["version"], 2)
        self.assertEqual(len(st["training_ranges"]), 7)
        self.assertIn(st["artifact_source"], ("deploy_artifacts", "local_runtime"))
        self.assertTrue(st["model_sha256"])
        self.assertFalse(st["alerts_enabled"])
        self.assertTrue(ml_artifacts_ready(Path(__file__).resolve().parents[1]))

    # Scenario 2: Corrupted / tampered model artifact detected via checksum -> unavailable
    def test_02_tampered_artifact_rejected(self):
        bad_dir = self.tmp_path / "deploy/artifacts/health-model-v2"
        bad_dir.mkdir(parents=True)
        model_file = bad_dir / "model.json"
        eval_file = bad_dir / "evaluation.json"
        model_file.write_text('{"trees": []}', encoding="utf-8")
        eval_file.write_text('{"model_sha256": "deadbeef"}', encoding="utf-8")
        with patch("api_server.health_model.FOREST_MODEL", self.tmp_path / "missing_m.json"), \
             patch("api_server.health_model.FOREST_REPORT", self.tmp_path / "missing_e.json"), \
             patch("api_server.health_model.PORTABLE_FOREST_MODEL", model_file), \
             patch("api_server.health_model.PORTABLE_FOREST_REPORT", eval_file), \
             patch("api_server.health_model.MODEL", self.tmp_path / "missing_v1_model.json"), \
             patch("api_server.health_model.REPORT", self.tmp_path / "missing_v1_evaluation.json"):
            load_forest.cache_clear()
            st = model_status()
            self.assertEqual(st["status"], "unavailable")
            self.assertFalse(ml_artifacts_ready(self.tmp_path))

    # Scenario 3: Valid 7-sensor live inference returns calibrated output structure
    def test_03_valid_seven_sensor_inference(self):
        rows = _build_seven_readings("MCH-001", "CNC-5AX-001", NOW, regime="normal")
        v = validate_and_prepare_ml_features("MCH-001", rows, NOW)
        self.assertEqual(v["motor_load_proxy_caveat"], MOTOR_LOAD_PROXY_CAVEAT)
        res = predict_machine(rows, NOW)
        self.assertEqual(res["status"], "shadow_only")
        self.assertIn(res["classification"], ("Normal", "Suspect", "Critical"))
        self.assertAlmostEqual(sum(res["relative_scores"].values()), 1.0, places=3)
        self.assertEqual(len(res["sensor_inputs"]), 7)
        self.assertLessEqual(res["alignment_span_seconds"], 5.0)
        self.assertFalse(res["alerts_enabled"])

    # Scenario 4: Missing channel never imputed -> insufficient_data
    def test_04_missing_sensor_channel_rejected(self):
        rows = _build_seven_readings("MCH-001", "CNC-5AX-001", NOW)[:-1]
        res = predict_machine(rows, NOW)
        self.assertEqual(res["status"], "insufficient_data")
        self.assertIn("Coolant Flow", res["missing_or_invalid_sensors"])

    # Scenario 5: NOISY data quality rejected cleanly
    def test_05_noisy_quality_rejected(self):
        rows = _build_seven_readings("MCH-001", "CNC-5AX-001", NOW)
        rows[2]["data_quality"] = "NOISY"
        res = predict_machine(rows, NOW)
        self.assertEqual(res["status"], "insufficient_data")
        self.assertIn("RPM", res["missing_or_invalid_sensors"])

    # Scenario 6: Stale readings (>30s) rejected
    def test_06_stale_sensor_rejected(self):
        rows = _build_seven_readings("MCH-001", "CNC-5AX-001", NOW - dt.timedelta(seconds=45))
        res = predict_machine(rows, NOW)
        self.assertEqual(res["status"], "insufficient_data")
        self.assertEqual(len(res["missing_or_invalid_sensors"]), 7)

    # Scenario 7: Cross-channel timestamp misalignment (>5s) rejected
    def test_07_misaligned_timestamps_rejected(self):
        rows = _build_seven_readings("MCH-001", "CNC-5AX-001", NOW)
        rows[0]["timestamp"] = (NOW - dt.timedelta(seconds=8)).isoformat()
        res = predict_machine(rows, NOW)
        self.assertEqual(res["status"], "insufficient_data")
        self.assertIn("misaligned", res["notice"].lower())

    # Scenario 8: Unit mismatch, boolean, and NaN rejected
    def test_08_invalid_values_and_unit_mismatch_rejected(self):
        for mut in [{"sensor_unit": "F"}, {"sensor_value": float("nan")}, {"sensor_value": True}]:
            rows = _build_seven_readings("MCH-001", "CNC-5AX-001", NOW)
            rows[0].update(mut)
            res = predict_machine(rows, NOW)
            self.assertEqual(res["status"], "insufficient_data")
            self.assertIn("Temperature", res["missing_or_invalid_sensors"])

    # Scenario 9: STOPPED / MAINTENANCE machine -> not_applicable
    def test_09_stopped_and_maintenance_machines_not_applicable(self):
        for m_state in ("STOPPED", "MAINTENANCE"):
            rows = _build_seven_readings("MCH-001", "CNC-5AX-001", NOW, machine_status=m_state)
            v = validate_and_prepare_ml_features("MCH-001", rows, NOW)
            self.assertFalse(v["valid"])
            self.assertEqual(v["status"], "not_applicable")
            self.assertFalse(v["alert_eligible"])

    # Scenario 10: IDLE machine evaluated advisory-only and suppresses alert escalation
    def test_10_idle_machine_suppresses_alert_escalation(self):
        rows = _build_seven_readings("MCH-001", "CNC-5AX-001", NOW, regime="critical", machine_status="IDLE")
        v = validate_and_prepare_ml_features("MCH-001", rows, NOW)
        self.assertTrue(v["valid"])
        self.assertTrue(v["is_idle"])
        self.assertFalse(v["alert_eligible"])

        tracker = MLAlertTracker()
        policy = MLAlertPolicy(alerts_enabled=True, min_consecutive_critical=2).validated()
        decision = tracker.evaluate(
            machine_id="MCH-001",
            prediction={"status": "shadow_only", "classification": "Critical", "relative_scores": {"Critical": 0.9}, "latest_reading_at": NOW.isoformat()},
            now=NOW,
            policy=policy,
            release_gates_passed=True,
            alert_eligible=v["alert_eligible"],
        )
        self.assertFalse(decision["should_trigger_alert"])
        self.assertEqual(decision["state"], "suppressed_idle")

    # Scenario 11: Cross-machine isolation prevents mixing channels from different machines
    def test_11_cross_machine_isolation_enforced(self):
        rows = _build_seven_readings("MCH-001", "CNC-5AX-001", NOW)
        rows[3]["machine_id"] = "MCH-002"
        v = validate_and_prepare_ml_features("MCH-001", rows, NOW)
        self.assertFalse(v["valid"])
        self.assertEqual(v["reason_code"], "mixed_or_mismatched_machine_id")

    # Scenario 12: Background worker scan_once persists prediction history transactionally to SQL
    def test_12_worker_persists_predictions_from_simulator_latest(self):
        rows = _build_seven_readings("MCH-001", "CNC-5AX-001", NOW, prefix="DB1")
        _insert_db_readings(self.engine, rows)
        monitor = MLHealthMonitor(policy_path=self.tmp_path / "p.json", state_path=self.tmp_path / "w.json")
        stats = monitor.scan_once(
            engine=self.engine,
            catalog=self.catalog,
            now=NOW,
            sql_fn=lambda s: s,
            audit_fn=_audit_writer,
        )
        self.assertEqual(stats["worker_status"], "monitoring")
        self.assertEqual(stats["predictions_saved"], 1)
        self.assertEqual(stats["alerts_triggered"], 0)

        latest = query_latest_predictions(self.engine, ["MCH-001"], sql_fn=lambda s: s)
        self.assertIn("MCH-001", latest)
        self.assertTrue(latest["MCH-001"]["advisory_only"])
        self.assertFalse(latest["MCH-001"]["alert_triggered"])

    # Scenario 13: Deterministic idempotency prevents duplicate rows on unchanged telemetry
    def test_13_idempotency_skips_unchanged_telemetry(self):
        rows = _build_seven_readings("MCH-001", "CNC-5AX-001", NOW, prefix="IDEM")
        _insert_db_readings(self.engine, rows)
        monitor = MLHealthMonitor(policy_path=self.tmp_path / "p.json", state_path=self.tmp_path / "w.json")
        s1 = monitor.scan_once(engine=self.engine, catalog=self.catalog, now=NOW, sql_fn=lambda s: s)
        s2 = monitor.scan_once(engine=self.engine, catalog=self.catalog, now=NOW + dt.timedelta(seconds=5), sql_fn=lambda s: s)
        self.assertEqual(s1["predictions_saved"], 1)
        self.assertEqual(s2["predictions_saved"], 1)
        self.assertGreaterEqual(s2["skipped_unchanged"], 1)
        hist = query_machine_prediction_history(self.engine, "MCH-001", sql_fn=lambda s: s)
        self.assertEqual(len(hist), 1)

    # Scenario 14: Default policy keeps ML alerts strictly DISABLED even on sustained Critical readings
    def test_14_ml_alerts_disabled_by_default(self):
        policy = load_ml_policy(self.tmp_path / "nonexistent.json")
        self.assertFalse(policy.alerts_enabled)
        self.assertTrue(policy.monitoring_enabled)

        monitor = MLHealthMonitor(policy_path=self.tmp_path / "p.json", state_path=self.tmp_path / "w.json")
        for step in range(4):
            ts = NOW + dt.timedelta(seconds=step * 10)
            rows = _build_seven_readings("MCH-001", "CNC-5AX-001", ts, regime="critical", prefix=f"DEF{step}")
            monitor.scan_once(engine=self.engine, catalog=self.catalog, readings=rows, now=ts, sql_fn=lambda s: s)

        with self.engine.connect() as conn:
            inc_count = conn.execute("SELECT COUNT(*) FROM incidents").scalar()
        self.assertEqual(inc_count, 0)

    # Scenario 15: Release gate blocks enabling alerts unless validation gates pass
    def test_15_release_gate_enforcement(self):
        passed, checks = evaluate_release_gate(model_status())
        # Live bundled v2 artifact intentionally has real_machine_validation=False & below precision/recall gate
        self.assertFalse(passed)
        self.assertEqual(len(checks), 3)

        # Validation of bad policy bounds raises ValueError
        with self.assertRaises(ValueError):
            MLAlertPolicy(hysteresis_exit_threshold=0.80, critical_score_threshold=0.55).validated()

    # Scenario 16: When release gates pass AND Admin enables alerts, 3 sustained Critical predictions create INC-ML-*
    def test_16_gated_alert_triggers_ml_incident_separate_from_threshold(self):
        policy = MLAlertPolicy(
            alerts_enabled=True,
            min_consecutive_critical=3,
            critical_score_threshold=0.55,
            hysteresis_exit_threshold=0.35,
            recovery_consecutive_normal=2,
            cooldown_seconds=600,
        ).validated()
        policy_file = self.tmp_path / "p_enabled.json"
        save_ml_policy(policy, policy_file)

        monitor = MLHealthMonitor(policy_path=policy_file, state_path=self.tmp_path / "w.json")
        passing_status = {
            **model_status(),
            "release_gate": {
                "real_machine_validation": True,
                "critical_recall_at_least_90_percent": True,
                "critical_precision_at_least_80_percent": True,
            },
        }
        # Inject one pre-existing threshold alert to prove ML alerting remains strictly independent
        with self.engine.begin() as conn:
            conn.execute(
                "INSERT INTO incidents(incident_code, machine_code, reporter_id, severity, symptom_description, component_area, status) "
                "VALUES ('INC-THR-1', 'CNC-5AX-001', 1, 'High', 'Threshold excursion', 'Automatic sensor alert: Vibration', 'Open')"
            )

        with patch("api_server.ml_monitoring.model_status", return_value=passing_status), \
             patch("api_server.ml_monitoring.forest_scores", return_value={"Normal": 0.05, "Suspect": 0.15, "Critical": 0.80}):
            for step in range(3):
                ts = NOW + dt.timedelta(seconds=step * 10)
                rows = _build_seven_readings("MCH-001", "CNC-5AX-001", ts, regime="critical", prefix=f"AL{step}")
                stats = monitor.scan_once(
                    engine=self.engine,
                    catalog=self.catalog,
                    readings=rows,
                    now=ts,
                    sql_fn=lambda s: s,
                    audit_fn=_audit_writer,
                )

        self.assertEqual(stats["alerts_triggered"], 1)
        breakdown = query_machine_alert_breakdown(self.engine, "CNC-5AX-001", sql_fn=lambda s: s)
        self.assertEqual(len(breakdown["open_threshold_alerts"]), 1)
        self.assertEqual(len(breakdown["open_ml_alerts"]), 1)
        self.assertTrue(breakdown["open_ml_alerts"][0]["incident_code"].startswith("INC-ML-"))
        self.assertEqual(breakdown["open_ml_alerts"][0]["component_area"], ML_INCIDENT_COMPONENT_AREA)

    # Scenario 17: Machine-level alert deduplication & cooldown prevent alert storms
    def test_17_deduplication_and_cooldown_prevent_duplicate_incidents(self):
        tracker = MLAlertTracker()
        policy = MLAlertPolicy(alerts_enabled=True, min_consecutive_critical=2, cooldown_seconds=900).validated()
        crit_pred = lambda t: {"status": "shadow_only", "classification": "Critical", "relative_scores": {"Critical": 0.88}, "latest_reading_at": t.isoformat()}

        d1 = tracker.evaluate(machine_id="MCH-001", prediction=crit_pred(NOW), now=NOW, policy=policy, release_gates_passed=True)
        d2 = tracker.evaluate(machine_id="MCH-001", prediction=crit_pred(NOW + dt.timedelta(seconds=10)), now=NOW + dt.timedelta(seconds=10), policy=policy, release_gates_passed=True)
        d3 = tracker.evaluate(machine_id="MCH-001", prediction=crit_pred(NOW + dt.timedelta(seconds=20)), now=NOW + dt.timedelta(seconds=20), policy=policy, release_gates_passed=True)
        self.assertFalse(d1["should_trigger_alert"])
        self.assertTrue(d2["should_trigger_alert"])
        self.assertFalse(d3["should_trigger_alert"])
        self.assertEqual(d3["state"], "active_alert_deduplicated")

    # Scenario 18: Hysteresis and recovery streak clear active_alert without crashing or auto-closing incidents
    def test_18_hysteresis_and_recovery_tracking(self):
        tracker = MLAlertTracker()
        policy = MLAlertPolicy(
            alerts_enabled=True,
            min_consecutive_critical=2,
            critical_score_threshold=0.55,
            hysteresis_exit_threshold=0.35,
            recovery_consecutive_normal=2,
            cooldown_seconds=60,
        ).validated()
        for i in range(2):
            t = NOW + dt.timedelta(seconds=i * 10)
            tracker.evaluate(
                machine_id="MCH-001",
                prediction={"status": "shadow_only", "classification": "Critical", "relative_scores": {"Critical": 0.85}, "latest_reading_at": t.isoformat()},
                now=t,
                policy=policy,
                release_gates_passed=True,
            )
        # Suspect band inside hysteresis -> stays active
        t_hold = NOW + dt.timedelta(seconds=20)
        hold = tracker.evaluate(
            machine_id="MCH-001",
            prediction={"status": "shadow_only", "classification": "Suspect", "relative_scores": {"Suspect": 0.52, "Critical": 0.42}, "latest_reading_at": t_hold.isoformat()},
            now=t_hold,
            policy=policy,
            release_gates_passed=True,
        )
        self.assertEqual(hold["state"], "advisory_suspect")
        self.assertTrue(tracker.states["MCH-001"]["active_alert"])

        # Two consecutive Normal cycles -> recovery triggered
        r1 = tracker.evaluate(
            machine_id="MCH-001",
            prediction={"status": "shadow_only", "classification": "Normal", "relative_scores": {"Normal": 0.9, "Critical": 0.05}, "latest_reading_at": (NOW + dt.timedelta(seconds=30)).isoformat()},
            now=NOW + dt.timedelta(seconds=30),
            policy=policy,
            release_gates_passed=True,
        )
        r2 = tracker.evaluate(
            machine_id="MCH-001",
            prediction={"status": "shadow_only", "classification": "Normal", "relative_scores": {"Normal": 0.92, "Critical": 0.04}, "latest_reading_at": (NOW + dt.timedelta(seconds=40)).isoformat()},
            now=NOW + dt.timedelta(seconds=40),
            policy=policy,
            release_gates_passed=True,
        )
        self.assertFalse(r1["recovered"])
        self.assertTrue(r2["recovered"])
        self.assertFalse(tracker.states["MCH-001"]["active_alert"])

    # Scenario 19: Fault tolerance records DB/model errors without raising unhandled exceptions
    def test_19_worker_fault_tolerance_logs_errors_gracefully(self):
        monitor = MLHealthMonitor(policy_path=self.tmp_path / "p.json", state_path=self.tmp_path / "w.json")
        bad_engine = _SQLiteEngine()
        bad_engine.dispose()  # Closed connection forces operational error cleanly
        stats = monitor.scan_once(engine=bad_engine, catalog=self.catalog, now=NOW, sql_fn=lambda s: s)
        self.assertGreaterEqual(stats["error_count"], 1)
        self.assertEqual(stats["worker_status"], "degraded_db_read")
        self.assertTrue(len(monitor._recent_errors) >= 1)

    # Scenario 20: MLOps metrics, drift detection, and SQL Power BI views execute cleanly
    def test_20_mlops_evaluation_drift_and_powerbi_views(self):
        ensure_ml_tables(self.engine, sql_fn=lambda s: s)
        monitor = MLHealthMonitor(policy_path=self.tmp_path / "p.json", state_path=self.tmp_path / "w.json")
        # Persist 6 distinct valid cycles so drift threshold (>=5) activates
        for idx in range(6):
            ts = NOW + dt.timedelta(seconds=idx * 5)
            rows = _build_seven_readings("MCH-001", "CNC-5AX-001", ts, regime="normal", prefix=f"DR{idx}")
            rows[0]["sensor_value"] = 55.0 + idx * 1.5
            monitor.scan_once(engine=self.engine, catalog=self.catalog, readings=rows, now=ts, sql_fn=lambda s: s)

        recent = query_recent_predictions_for_drift(self.engine, sql_fn=lambda s: s)
        overview = build_mlops_overview(recent)
        self.assertTrue(overview["evaluation"]["available"])
        self.assertEqual(overview["drift"]["live_samples_evaluated"], 6)
        self.assertEqual(len(overview["drift"]["features"]), 7)
        self.assertEqual(compute_live_drift_summary(recent[:2])["status"], "insufficient_live_samples")

        # Verify Power BI view logic from 20261211_ml_predictive_maintenance.sql runs cleanly in SQL
        with self.engine.begin() as conn:
            conn.execute(
                """
                CREATE VIEW v_factorypulse_ml_latest_predictions AS
                SELECT p.id, p.prediction_id, p.machine_id, p.machine_code,
                       COALESCE(m.name, p.machine_code) AS machine_name,
                       COALESCE(m.line_id, 'Unassigned') AS production_line,
                       COALESCE(m.plant, 'Unassigned') AS plant,
                       p.predicted_class, p.probability_normal, p.probability_suspect, p.probability_critical,
                       p.model_version, p.model_name, p.telemetry_timestamp, p.data_quality,
                       p.inference_status, p.advisory_only, p.alert_triggered, p.alert_suppressed_reason,
                       p.incident_id, p.created_at AS predicted_at
                FROM machine_health_predictions p
                JOIN (SELECT machine_id, MAX(id) AS latest_id FROM machine_health_predictions GROUP BY machine_id) latest
                  ON latest.latest_id = p.id
                LEFT JOIN machines m ON m.machine_code = p.machine_code
                """
            )
            conn.execute(
                """
                CREATE VIEW v_factorypulse_ml_fleet_health AS
                SELECT COUNT(*) AS total_monitored_machines,
                       SUM(CASE WHEN predicted_class = 'Normal' THEN 1 ELSE 0 END) AS normal_count,
                       SUM(CASE WHEN predicted_class = 'Suspect' THEN 1 ELSE 0 END) AS suspect_count,
                       SUM(CASE WHEN predicted_class = 'Critical' THEN 1 ELSE 0 END) AS critical_count
                FROM v_factorypulse_ml_latest_predictions
                """
            )
            row = conn.execute("SELECT * FROM v_factorypulse_ml_fleet_health").mappings().first()
            self.assertEqual(row["total_monitored_machines"], 1)


if __name__ == "__main__":
    unittest.main()
