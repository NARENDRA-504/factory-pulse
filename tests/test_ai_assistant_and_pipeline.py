"""End-to-end verification for FactoryPulse AI Machine Health Assistant & Pipeline.

Verifies:
1. Simulator-to-PowerBI data & ML pipeline in isolated SQLite (strictly additive).
2. All 6 required Phase 4 AI Machine Health Assistant questions against persisted SQL data.
3. Strict RBAC (Operator isolation, Maintenance technician isolation) and zero fabrication.
4. Gemini 4 default configuration, fallback/safety rules, and citation grounding checks.
"""
import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
import types as pytypes
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from api_server.answer_grounding import check_answer
from api_server.assistant_tools import (
    classify_incident_origin,
    gather_assistant_evidence,
    tool_get_fleet_downtime,
    tool_get_incidents,
    tool_get_maintenance_records,
    tool_get_ml_predictions,
    tool_get_production_summary,
)
from api_server.chat_scope import in_scope
from api_server.gemini_insights import generate_selected_analysis, provider_configuration
from api_server.health_model import model_status
from api_server.ml_alerts import MLAlertPolicy
from api_server.ml_monitoring import MLHealthMonitor, ensure_ml_tables, save_ml_policy


NOW = dt.datetime(2026, 12, 12, 18, 0, 0, tzinfo=dt.timezone.utc)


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
        cur = self._raw.execute(str(statement), params or {})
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


def _setup_schema_and_seed(engine: _SQLiteEngine) -> None:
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
            "INSERT INTO users(work_id, full_name, role, is_active) VALUES ('ADM-001', 'Admin', 'Admin', 1), ('MNT-001', 'Tech One', 'Maintenance', 1), ('MNT-002', 'Tech Two', 'Maintenance', 1)",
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
            "('CNC-MILL-012', 'Vertical Mill 12', 'DMG Mori CMX', 'LINE-B', 'Plant North', 'Warning', 1), "
            "('PRESS-HYD-025', 'Hydraulic Press 25', 'Schuler 400T', 'LINE-C', 'Plant South', 'Warning', 1)",
            """
            CREATE TABLE incidents (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              incident_code TEXT UNIQUE NOT NULL,
              machine_code TEXT NOT NULL,
              severity TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'Open',
              component_area TEXT NOT NULL,
              symptom_description TEXT NOT NULL,
              reported_by_id INTEGER NULL,
              assigned_to_id INTEGER NULL,
              data_provenance TEXT NOT NULL DEFAULT 'SIMULATOR_LIVE',
              created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
              closed_at TIMESTAMP NULL
            )
            """,
            """
            CREATE TABLE maintenance_work_orders (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              order_code TEXT UNIQUE NOT NULL,
              incident_id INTEGER NOT NULL,
              machine_code TEXT NOT NULL,
              technician_id INTEGER NULL,
              priority TEXT NOT NULL DEFAULT 'Medium',
              status TEXT NOT NULL DEFAULT 'Pending',
              action_taken TEXT NULL,
              parts_replaced TEXT NULL,
              created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
              completed_at TIMESTAMP NULL
            )
            """,
            """
            CREATE TABLE simulator_sensor_readings (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              reading_id TEXT NOT NULL UNIQUE,
              machine_id TEXT NOT NULL,
              machine_name TEXT NOT NULL,
              machine_type TEXT NOT NULL,
              reading_timestamp TIMESTAMP NOT NULL,
              sensor_name TEXT NOT NULL,
              sensor_value DOUBLE NULL,
              sensor_unit TEXT NOT NULL,
              expected_min DOUBLE NOT NULL,
              expected_max DOUBLE NOT NULL,
              machine_status TEXT NOT NULL,
              data_quality TEXT NOT NULL,
              fault_mode TEXT NULL,
              received_at TIMESTAMP NOT NULL,
              created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """,
            """
            CREATE TABLE simulator_sensor_latest (
              machine_id TEXT NOT NULL,
              sensor_name TEXT NOT NULL,
              reading_id TEXT NOT NULL,
              machine_name TEXT NOT NULL,
              machine_type TEXT NOT NULL,
              reading_timestamp TIMESTAMP NOT NULL,
              sensor_value DOUBLE NULL,
              sensor_unit TEXT NOT NULL,
              expected_min DOUBLE NOT NULL,
              expected_max DOUBLE NOT NULL,
              machine_status TEXT NOT NULL,
              data_quality TEXT NOT NULL,
              fault_mode TEXT NULL,
              received_at TIMESTAMP NOT NULL,
              PRIMARY KEY (machine_id, sensor_name)
            )
            """,
        ]:
            conn.execute(stmt)
    ensure_ml_tables(engine, sql_fn=lambda s: s)

    with engine.begin() as conn:
        # Power BI additive views (mirroring 20261211_ml_predictive_maintenance.sql)
        conn.execute("""
            CREATE VIEW v_factorypulse_ml_latest_predictions AS
            SELECT
              p.id, p.prediction_id, p.machine_id, p.machine_code,
              COALESCE(m.name, p.machine_code) AS machine_name,
              COALESCE(m.line_id, 'Unassigned') AS production_line,
              COALESCE(m.plant, 'Unassigned') AS plant,
              p.predicted_class, p.probability_normal, p.probability_suspect,
              p.probability_critical, p.model_version, p.model_name,
              p.telemetry_timestamp, p.data_quality, p.inference_status,
              p.advisory_only, p.alert_triggered, p.alert_suppressed_reason,
              p.incident_id, p.created_at AS predicted_at
            FROM machine_health_predictions p
            JOIN (SELECT machine_id, MAX(id) AS latest_id FROM machine_health_predictions GROUP BY machine_id) latest
              ON latest.latest_id = p.id
            LEFT JOIN machines m ON m.machine_code = p.machine_code
        """)
        conn.execute("""
            CREATE VIEW v_factorypulse_ml_fleet_health AS
            SELECT
              COUNT(*) AS total_monitored_machines,
              SUM(CASE WHEN predicted_class = 'Normal' THEN 1 ELSE 0 END) AS normal_count,
              SUM(CASE WHEN predicted_class = 'Suspect' THEN 1 ELSE 0 END) AS suspect_count,
              SUM(CASE WHEN predicted_class = 'Critical' THEN 1 ELSE 0 END) AS critical_count,
              ROUND(AVG(probability_critical), 4) AS avg_critical_score
            FROM v_factorypulse_ml_latest_predictions
        """)
        conn.execute("""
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
              SUM(CASE WHEN i.status <> 'Closed' THEN 1 ELSE 0 END) AS open_incidents
            FROM incidents i
            GROUP BY i.machine_code, alert_origin
        """)

        # Seed 6 incidents so "last five incidents" specifically returns INC-0002..INC-0006 in DESC order
        incidents_seed = [
            ("INC-0001", "CNC-5AX-001", "Low", "Closed", "Manual check", "Routine lubrication verification", "2026-12-12 12:00:00"),
            ("INC-0002", "PRESS-HYD-025", "Medium", "Open", "Automatic sensor alert — Pressure", "Hydraulic pressure dropped to 145 bar", "2026-12-12 14:00:00"),
            ("INC-0003", "CNC-MILL-012", "Medium", "Investigating", "ML early warning — Vibration", "ML elevated suspect trend before threshold breach", "2026-12-12 15:10:00"),
            ("INC-0004", "PRESS-HYD-025", "High", "Open", "Seal assembly", "Manifold valve seal weeping under load", "2026-12-12 16:20:00"),
            ("INC-0005", "CNC-MILL-012", "Critical", "Open", "Automatic sensor alert — Vibration", "Spindle chatter spike at 6.4 mm/s triggered fault", "2026-12-12 17:15:00"),
            ("INC-0006", "CNC-MILL-012", "Critical", "Open", "ML early warning — Critical", "v2 Balanced Random Forest flagged Critical spindle risk", "2026-12-12 17:50:00"),
        ]
        for code, mcode, sev, st, area, sym, ts in incidents_seed:
            conn.execute(
                """
                INSERT INTO incidents(incident_code, machine_code, severity, status, component_area, symptom_description, created_at)
                VALUES (:code, :mcode, :sev, :st, :area, :sym, :ts)
                """,
                {"code": code, "mcode": mcode, "sev": sev, "st": st, "area": area, "sym": sym, "ts": ts},
            )

        # Seed maintenance work orders with tech scoping
        for ocode, inc_id, mcode, tech_id, prio, st in [
            ("WO-101", 5, "CNC-MILL-012", 2, "Urgent", "Pending"),       # tech_id=2 (MNT-001)
            ("WO-102", 4, "PRESS-HYD-025", None, "Medium", "Pending"),   # unassigned
            ("WO-103", 2, "PRESS-HYD-025", 3, "Low", "In Progress"),     # tech_id=3 (MNT-002)
            ("WO-104", 1, "CNC-5AX-001", 2, "Low", "Completed"),         # completed
        ]:
            conn.execute(
                """
                INSERT INTO maintenance_work_orders(order_code, incident_id, machine_code, technician_id, priority, status, created_at)
                VALUES (:oc, :iid, :mc, :tid, :pr, :st, '2026-12-12 17:55:00')
                """,
                {"oc": ocode, "iid": inc_id, "mc": mcode, "tid": tech_id, "pr": prio, "st": st},
            )


def _insert_telemetry(engine: _SQLiteEngine, machine_id: str, machine_name: str, machine_type: str,
                      ts: dt.datetime, sensors: dict, machine_status: str, fault_mode: str = None):
    units = {
        "Temperature": ("°C", 18.0, 55.0),
        "Vibration": ("mm/s", 0.1, 2.5),
        "RPM": ("RPM", 500.0, 6000.0),
        "Pressure": ("bar", 150.0, 220.0),
        "Motor Load": ("%", 10.0, 85.0),
        "Current": ("A", 5.0, 45.0),
        "Coolant Flow": ("L/min", 8.0, 30.0),
        "Good Parts": ("parts", 0.0, 500.0),
        "Scrap Parts": ("parts", 0.0, 50.0),
    }
    ts_str = ts.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
    with engine.begin() as conn:
        for s_name, val in sensors.items():
            unit, emin, emax = units.get(s_name, ("", 0.0, 100.0))
            rid = f"{machine_id}-{s_name.replace(' ', '')}-{ts_str}"
            conn.execute(
                """
                INSERT INTO simulator_sensor_readings(
                  reading_id, machine_id, machine_name, machine_type, reading_timestamp,
                  sensor_name, sensor_value, sensor_unit, expected_min, expected_max,
                  machine_status, data_quality, fault_mode, received_at
                ) VALUES (
                  :rid, :mid, :mname, :mtype, :ts, :sname, :val, :unit, :emin, :emax,
                  :st, 'GOOD', :fm, :ts
                )
                """,
                {
                    "rid": rid, "mid": machine_id, "mname": machine_name, "mtype": machine_type,
                    "ts": ts_str, "sname": s_name, "val": val, "unit": unit,
                    "emin": emin, "emax": emax, "st": machine_status, "fm": fault_mode,
                },
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO simulator_sensor_latest(
                  machine_id, sensor_name, reading_id, machine_name, machine_type, reading_timestamp,
                  sensor_value, sensor_unit, expected_min, expected_max,
                  machine_status, data_quality, fault_mode, received_at
                ) VALUES (
                  :mid, :sname, :rid, :mname, :mtype, :ts, :val, :unit, :emin, :emax,
                  :st, 'GOOD', :fm, :ts
                )
                """,
                {
                    "rid": rid, "mid": machine_id, "mname": machine_name, "mtype": machine_type,
                    "ts": ts_str, "sname": s_name, "val": val, "unit": unit,
                    "emin": emin, "emax": emax, "st": machine_status, "fm": fault_mode,
                },
            )


class AssistantAndPipelineTests(unittest.TestCase):
    def setUp(self):
        self.engine = _SQLiteEngine()
        _setup_schema_and_seed(self.engine)
        self.catalog = {
            "MCH-001": {"machineId": "MCH-001", "machineCode": "CNC-5AX-001", "machineName": "5-Axis CNC Mill 01"},
            "MCH-012": {"machineId": "MCH-012", "machineCode": "CNC-MILL-012", "machineName": "Vertical Mill 12"},
            "MCH-025": {"machineId": "MCH-025", "machineCode": "PRESS-HYD-025", "machineName": "Hydraulic Press 25"},
        }
        # Downtime history + fresh 7-channel telemetry for real v2 Balanced Random Forest ML scoring
        _insert_telemetry(
            self.engine, "MCH-001", "5-Axis CNC Mill 01", "CNC", NOW - dt.timedelta(seconds=10),
            {"Temperature": 24.5, "Vibration": 0.42, "RPM": 1800.0, "Pressure": 195.0, "Motor Load": 42.0, "Current": 12.0, "Coolant Flow": 16.0, "Good Parts": 115, "Scrap Parts": 1},
            "RUNNING",
        )
        for offset in (120, 95, 70, 45):
            _insert_telemetry(
                self.engine, "MCH-012", "Vertical Mill 12", "CNC", NOW - dt.timedelta(seconds=offset),
                {"Temperature": 75.5, "Vibration": 6.6, "RPM": 0.0, "Pressure": 175.0, "Motor Load": 15.0, "Current": 10.0, "Coolant Flow": 9.0, "Good Parts": 48, "Scrap Parts": 6},
                "STOPPED", fault_mode="SPINDLE_CHATTER",
            )
        _insert_telemetry(
            self.engine, "MCH-012", "Vertical Mill 12", "CNC", NOW - dt.timedelta(seconds=10),
            {"Temperature": 71.0, "Vibration": 5.9, "RPM": 3900.0, "Pressure": 178.0, "Motor Load": 86.0, "Current": 33.0, "Coolant Flow": 9.5, "Good Parts": 49, "Scrap Parts": 6},
            "CRITICAL", fault_mode="SPINDLE_CHATTER",
        )
        for offset in (60, 40):
            _insert_telemetry(
                self.engine, "MCH-025", "Hydraulic Press 25", "Press", NOW - dt.timedelta(seconds=offset),
                {"Temperature": 58.0, "Vibration": 2.9, "RPM": 1400.0, "Pressure": 145.0, "Motor Load": 78.0, "Current": 29.0, "Coolant Flow": 11.0},
                "STOPPED", fault_mode="LOW_PRESSURE",
            )
        _insert_telemetry(
            self.engine, "MCH-025", "Hydraulic Press 25", "Press", NOW - dt.timedelta(seconds=15),
            {"Temperature": 56.0, "Vibration": 2.7, "RPM": 1450.0, "Pressure": 152.0, "Motor Load": 74.0, "Current": 27.0, "Coolant Flow": 11.5, "Good Parts": 88, "Scrap Parts": 3},
            "WARNING", fault_mode="LOW_PRESSURE",
        )

        # Build latest fleet_rows list matching API model dumps
        with self.engine.connect() as conn:
            rows = conn.execute("SELECT * FROM simulator_sensor_latest").mappings().all()
        self.fleet_rows = [
            {**dict(r), "timestamp": r["reading_timestamp"]} for r in rows
        ]

        # Run real v2 Balanced Random Forest MLHealthMonitor scan across telemetry -> SQL -> Power BI views
        self._tmp = tempfile.TemporaryDirectory()
        self.policy_path = Path(self._tmp.name) / "ml_policy.json"
        self.state_path = Path(self._tmp.name) / "ml_state.json"
        save_ml_policy(MLAlertPolicy(), self.policy_path)
        self.monitor = MLHealthMonitor(policy_path=self.policy_path, state_path=self.state_path)
        self.scan_summary = self.monitor.scan_once(
            engine=self.engine,
            catalog=self.catalog,
            readings=self.fleet_rows,
            now=NOW,
            sql_fn=lambda s: s,
        )

    def tearDown(self):
        self.engine.dispose()
        self._tmp.cleanup()

    def test_end_to_end_pipeline_populates_ml_tables_and_powerbi_views(self):
        self.assertNotEqual(model_status()["status"], "unavailable")
        self.assertGreaterEqual(self.scan_summary["machines_evaluated"], 3)
        self.assertGreaterEqual(self.scan_summary["predictions_saved"], 3)
        self.assertFalse(self.scan_summary["alerts_enabled"])
        with self.engine.connect() as conn:
            latest_preds = conn.execute("SELECT * FROM v_factorypulse_ml_latest_predictions").mappings().all()
            fleet_health = conn.execute("SELECT * FROM v_factorypulse_ml_fleet_health").mappings().first()
            alert_summary = conn.execute("SELECT * FROM v_factorypulse_ml_alert_summary").mappings().all()
        self.assertEqual(len(latest_preds), 3)
        self.assertEqual(int(fleet_health["total_monitored_machines"]), 3)
        origins = {row["alert_origin"] for row in alert_summary}
        self.assertEqual(origins, {"ML_PREDICTIVE_ALERT", "THRESHOLD_RULE_ALERT", "MANUAL_OR_OPERATOR_INCIDENT"})

    def test_six_phase4_assistant_questions_with_supervisor_scope(self):
        supervisor = {"id": 1, "role": "Supervisor"}
        allowed_codes = None

        # 1. Critical condition
        q1 = "Which machine is in critical condition?"
        self.assertTrue(in_scope(q1))
        e1 = gather_assistant_evidence(
            question=q1, engine=self.engine, user=supervisor, catalog=self.catalog,
            allowed_codes=allowed_codes, fleet_rows=self.fleet_rows, now=NOW,
        )
        self.assertIn("ml_predictions_history", e1["tools_invoked"])
        self.assertIn("incident_history", e1["tools_invoked"])
        self.assertTrue(any("INC-0006" in s or "INC-0005" in s for s in e1["sections"]))

        # 2. Abnormal vibration on MCH-012 + citation grounding verification
        q2 = "Why is MCH-012 showing abnormal vibration?"
        self.assertTrue(in_scope(q2))
        e2 = gather_assistant_evidence(
            question=q2, engine=self.engine, user=supervisor, catalog=self.catalog,
            allowed_codes=allowed_codes, fleet_rows=self.fleet_rows, machine_id="MCH-012", now=NOW,
        )
        self.assertIn("MCH-012", e2["data"]["ml_predictions"]["latest"][0]["machine_id"])
        self.assertTrue(any(inc["incident_code"] == "INC-0006" for inc in e2["data"]["incidents"]))
        self.assertTrue(any(wo["order_code"] == "WO-101" for wo in e2["data"]["maintenance_work_orders"]))
        ml_pred_class = e2["data"]["ml_predictions"]["latest"][0]["predicted_class"]
        ml_crit_pct = f"{e2['data']['ml_predictions']['latest'][0]['probability_critical']*100:.1f}%"
        cited_response = (
            f"MCH-012 latest ML predicted class is {ml_pred_class} ({ml_crit_pct} critical) [ML1]. "
            f"Recent incident INC-0006 reports v2 Balanced Random Forest flagged Critical spindle risk [INC1]."
        )
        self.assertEqual(check_answer(cited_response, e2["sources"])["status"], "passed")

        # 3. Highest downtime ranking
        q3 = "Which machine has the highest downtime?"
        self.assertTrue(in_scope(q3))
        e3 = gather_assistant_evidence(
            question=q3, engine=self.engine, user=supervisor, catalog=self.catalog,
            allowed_codes=allowed_codes, fleet_rows=self.fleet_rows, now=NOW,
        )
        ranking = e3["data"]["downtime_ranking"]
        self.assertEqual(ranking[0]["machine_id"], "MCH-012")
        self.assertGreater(ranking[0]["stopped_seconds"], ranking[1]["stopped_seconds"])
        self.assertIn("MCH-012", "\n".join(e3["sections"]))

        # 4. Predicted health of MCH-025
        q4 = "What is the predicted health of MCH-025?"
        self.assertTrue(in_scope(q4))
        e4 = gather_assistant_evidence(
            question=q4, engine=self.engine, user=supervisor, catalog=self.catalog,
            allowed_codes=allowed_codes, fleet_rows=self.fleet_rows, machine_id="MCH-025", now=NOW,
        )
        self.assertEqual(e4["data"]["ml_predictions"]["latest"][0]["machine_id"], "MCH-025")
        self.assertGreaterEqual(len(e4["data"]["ml_predictions"]["history"]), 1)

        # 5. Maintenance attention
        q5 = "Which machines need maintenance attention?"
        self.assertTrue(in_scope(q5))
        e5 = gather_assistant_evidence(
            question=q5, engine=self.engine, user=supervisor, catalog=self.catalog,
            allowed_codes=allowed_codes, fleet_rows=self.fleet_rows, now=NOW,
        )
        self.assertIn("maintenance_work_orders", e5["tools_invoked"])
        order_codes = [wo["order_code"] for wo in e5["data"]["maintenance_work_orders"]]
        self.assertEqual(order_codes[0], "WO-101")
        self.assertNotIn("WO-104", order_codes)  # Completed work order excluded

        # 6. Last five incidents
        q6 = "Explain the last five incidents"
        self.assertTrue(in_scope(q6))
        e6 = gather_assistant_evidence(
            question=q6, engine=self.engine, user=supervisor, catalog=self.catalog,
            allowed_codes=allowed_codes, fleet_rows=self.fleet_rows, now=NOW,
        )
        returned_codes = [inc["incident_code"] for inc in e6["data"]["incidents"]]
        self.assertEqual(returned_codes, ["INC-0006", "INC-0005", "INC-0004", "INC-0003", "INC-0002"])
        self.assertEqual(classify_incident_origin("ML early warning — Critical"), "ML_PREDICTIVE_ALERT")
        self.assertEqual(classify_incident_origin("Automatic sensor alert — Vibration"), "THRESHOLD_RULE_ALERT")

    def test_strict_rbac_isolation_and_zero_fabrication(self):
        # Operator assigned solely to CNC-5AX-001 (MCH-001)
        operator = {"id": 99, "role": "Operator", "assigned_machine": "CNC-5AX-001"}
        op_catalog = {"MCH-001": self.catalog["MCH-001"]}
        op_codes = {"CNC-5AX-001"}
        op_evidence = gather_assistant_evidence(
            question="Which machine is in critical condition and explain last five incidents and maintenance backlog?",
            engine=self.engine, user=operator, catalog=op_catalog, allowed_codes=op_codes,
            fleet_rows=self.fleet_rows, now=NOW,
        )
        blob = json.dumps(op_evidence, default=str)
        self.assertNotIn("MCH-012", blob)
        self.assertNotIn("MCH-025", blob)
        self.assertNotIn("WO-101", blob)
        self.assertNotIn("INC-0006", blob)

        # Maintenance tech MNT-001 (id=2) only sees assigned (WO-101) or unassigned (WO-102), NOT tech 3's WO-103
        tech = {"id": 2, "role": "Maintenance"}
        wos = tool_get_maintenance_records(self.engine, tech, None)
        self.assertEqual({w["order_code"] for w in wos}, {"WO-101", "WO-102"})

        # Non-existent / empty machine never fabricates readings or predictions
        empty_evidence = gather_assistant_evidence(
            question="What is the predicted health of MCH-099?",
            engine=self.engine, user={"id": 1, "role": "Supervisor"},
            catalog={}, allowed_codes=set(), fleet_rows=[], machine_id="MCH-099", now=NOW,
        )
        self.assertIn("No saved ML prediction history found yet for MCH-099", "\n".join(empty_evidence["sections"]))

    def test_production_summary_and_lazy_engine_avoidance(self):
        prod = tool_get_production_summary(self.fleet_rows, self.catalog, machine_id="MCH-001")
        self.assertEqual(len(prod), 1)
        self.assertEqual(prod[0]["counters"]["Good Parts"]["value"], 115)

        engine_fn = MagicMock()
        gather_assistant_evidence(
            question="Explain Good Parts production count",
            engine_fn=engine_fn, user={"id": 1, "role": "Supervisor"},
            catalog=self.catalog, allowed_codes=None, fleet_rows=self.fleet_rows, now=NOW,
        )
        engine_fn.assert_not_called()

    def test_gemini_4_hydrogen_configuration_and_temperature_omission(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "GEMINI_MODEL": ""}, clear=False):
            _, model, missing = provider_configuration()
            self.assertEqual(model, "gemini-4-hydrogen")
            self.assertEqual(missing, [])

        class _Cfg:
            def __init__(self, **kwargs):
                for k, v in kwargs.items():
                    setattr(self, k, v)

        fake_types = pytypes.SimpleNamespace(
            HttpOptions=lambda **kw: _Cfg(**kw),
            HttpRetryOptions=lambda **kw: _Cfg(**kw),
            ThinkingConfig=lambda **kw: _Cfg(**kw),
            GenerateContentConfig=lambda **kw: _Cfg(**kw),
        )
        fake_genai = pytypes.SimpleNamespace(Client=MagicMock())
        fake_google = pytypes.ModuleType("google")
        fake_google.genai = fake_genai
        fake_genai_mod = pytypes.ModuleType("google.genai")
        fake_genai_mod.types = fake_types
        fake_genai_mod.Client = fake_genai.Client

        client = MagicMock()
        client.__enter__.return_value = client
        client.models.generate_content.return_value.text = "MCH-001 temperature is 24.5 °C [T1]."
        sources = [{
            "id": "T1", "kind": "telemetry", "title": "MCH-001 Temperature",
            "excerpt": "Value: 24.5 °C; expected range: 18.0 to 55.0; quality: GOOD.",
            "usable_current_measurement": True,
        }]
        with patch.dict(sys.modules, {"google": fake_google, "google.genai": fake_genai_mod, "google.genai.types": fake_types}):
            with patch.dict(os.environ, {"GEMINI_API_KEY": "secret-gemini-key", "GEMINI_MODEL": ""}, clear=False):
                res = generate_selected_analysis(
                    "Temperature?", "MCH-001",
                    [{"machine_id": "MCH-001", "sensor_name": "Temperature", "sensor_value": 24.5}],
                    client_factory=MagicMock(return_value=client),
                    retrieved_sources=sources,
                )
        self.assertEqual(res["provider_status"], "responded")
        self.assertEqual(res["provider_model"], "gemini-4-hydrogen")
        cfg = client.models.generate_content.call_args.kwargs["config"]
        self.assertIsNone(getattr(cfg, "temperature", None))
        self.assertEqual(cfg.thinking_config.thinking_level, "LOW")


if __name__ == "__main__":
    unittest.main()
