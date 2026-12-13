import sys
import os
import httpx
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from fastapi.testclient import TestClient
from app.main import app, sim
from app.database import db

class ApiTests(unittest.TestCase):
    def setUp(self):
        from app.simulator.engine import Simulator
        sim.states = Simulator().states
        sim._randomizers.clear()
        self.delivery_patch = patch.dict(os.environ, {"TELEMETRY_PUSH_ENABLED": "false"})
        self.delivery_patch.start()
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/"test.db"
        self.db_patch=patch.object(db,"DB_PATH",self.path);self.db_patch.start()
        from app import integration
        self.integration_path_patch=patch.object(integration,"DB_PATH",self.path);self.integration_path_patch.start();self.addCleanup(self.integration_path_patch.stop)
        self.key_patch=patch("app.main.api_key","");self.key_patch.start()
        self.client=TestClient(app);self.client.__enter__()
        integration.set_transmission_paused(False)
    def tearDown(self):
        for state in sim.states.values():
            state["running"]=False
        from app.main import dashboard_sample_owned
        dashboard_sample_owned.clear()
        from app.main import fleet_machine_ids
        fleet_machine_ids.clear()
        import app.main as main_module
        main_module.sampling_interval_seconds = 5.0
        self.client.__exit__(None,None,None);self.key_patch.stop();self.db_patch.stop();self.temp.cleanup();self.delivery_patch.stop()
    def test_machine_retrieval(self):
        response=self.client.get("/api/v1/machines/MCH-001")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()["display_name"],"5-Axis-01 – Mazak VARIAXIS C-600")
        self.assertEqual(self.client.get("/api/v1/machines").json().__len__(),40)
    def test_telemetry_is_validated_and_stored(self):
        row={"reading_id":"READ-TEST","timestamp":"2026-10-02T10:30:00Z","machine_id":"MCH-001","machine_type":"Wrong label","department":"Wrong area","production_line":"Wrong line","sensor_name":"Temperature","sensor_unit":"°C","sensor_value":42.5,"expected_min":25,"expected_max":70,"machine_status":"NORMAL","data_quality":"GOOD","fault_mode":None}
        response=self.client.post("/api/v1/telemetry",json=row)
        self.assertEqual(response.status_code,200)
        latest=self.client.get("/api/v1/telemetry/latest/MCH-001").json()[0]
        self.assertEqual(latest["reading_id"],"READ-TEST")
        self.assertEqual(latest["display_name"],"5-Axis-01 – Mazak VARIAXIS C-600")
        self.assertEqual(latest["machine_type"],"5-Axis CNC Machining Center")
        self.assertEqual(latest["production_line"],"Line 5AX-01")
    def test_invalid_machine_id_is_rejected(self):
        self.assertEqual(self.client.get("/api/v1/machines/UNKNOWN").status_code,404)
    def test_invalid_telemetry_status_is_rejected(self):
        row={"reading_id":"READ-BAD","timestamp":"2026-10-02T10:30:00Z","machine_id":"MCH-001","machine_type":"5-Axis CNC Machining Center","department":"Floor A1: Aerospace Micro-Milling","production_line":"Line 5AX-01","sensor_name":"Temperature","sensor_unit":"°C","sensor_value":42.5,"expected_min":25,"expected_max":70,"machine_status":"BROKEN","data_quality":"GOOD","fault_mode":None}
        self.assertEqual(self.client.post("/api/v1/telemetry",json=row).status_code,422)

    def test_history_filters_and_limits(self):
        rows=[]
        for i,stamp in enumerate(["2026-10-01T10:00:00+00:00","2026-10-02T10:00:00+00:00"]):
            rows.append({"reading_id":f"RANGE-{i}","timestamp":stamp,"machine_id":"MCH-001","machine_type":"x","department":"x","production_line":"x","sensor_name":"RPM","sensor_unit":"RPM","sensor_value":3000+i,"expected_min":1000,"expected_max":5000,"machine_status":"NORMAL","data_quality":"GOOD","fault_mode":None})
            self.assertEqual(self.client.post("/api/v1/telemetry",json=rows[-1]).status_code,200)
        response=self.client.get("/api/v1/telemetry/history/MCH-001",params={"from_timestamp":"2026-10-02T00:00:00Z","limit":5})
        self.assertEqual([row["reading_id"] for row in response.json()], ["RANGE-1"])
        self.assertEqual(self.client.get("/api/v1/telemetry/history/MCH-001",params={"limit":10001}).status_code,422)
        self.assertEqual(self.client.get("/api/v1/telemetry/history/MCH-001",params={"from_timestamp":"2026-10-03T00:00:00Z","to_timestamp":"2026-10-02T00:00:00Z"}).status_code,422)

    def test_latest_selected_returns_saved_rows_for_multiple_machines(self):
        for index, machine_id in enumerate(("MCH-001", "MCH-002")):
            row={"reading_id":f"BATCH-{index}","timestamp":f"2026-10-02T10:30:0{index}Z","machine_id":machine_id,"machine_type":"x","department":"x","production_line":"x","sensor_name":"RPM","sensor_unit":"RPM","sensor_value":3000+index,"expected_min":1000,"expected_max":5000,"machine_status":"NORMAL","data_quality":"GOOD","fault_mode":None}
            self.assertEqual(self.client.post("/api/v1/telemetry",json=row).status_code,200)
        response=self.client.post("/api/v1/telemetry/latest-selected",json={"machine_ids":["MCH-001","MCH-002"]})
        self.assertEqual(response.status_code,200)
        self.assertEqual([m["machine_id"] for m in response.json()["machines"]],["MCH-001","MCH-002"])
        self.assertEqual([m["readings"][0]["reading_id"] for m in response.json()["machines"]],["BATCH-0","BATCH-1"])

    def test_multi_machine_snapshot_is_bounded_persists_and_restores_state(self):
        from unittest.mock import AsyncMock, patch
        sim.states["MCH-001"]["running"] = True
        sim.states["MCH-001"]["paused"] = True
        sim.states["MCH-002"]["running"] = False
        sim.states["MCH-002"]["paused"] = False
        delivery = AsyncMock(side_effect=lambda *, reading_ids, **kwargs: len(reading_ids))
        with patch("app.main.enqueue_records",side_effect=lambda rows, **kwargs: len(rows)) as enqueue, \
             patch("app.main.deliver_due_once",new=delivery), \
             patch("app.main.delivery_states",side_effect=lambda ids: {reading_id:"DELIVERED" for reading_id in ids}):
            response=self.client.post("/api/v1/simulation/send-selected-snapshots",json={"machine_ids":["MCH-001","MCH-002"]})
        self.assertEqual(response.status_code,200)
        body=response.json()
        self.assertEqual(body["machine_count"],2)
        self.assertGreater(body["stored"],0)
        self.assertEqual(len(enqueue.call_args.args[0]),body["stored"])
        self.assertEqual(body["delivery"]["state"],"DELIVERED")
        self.assertEqual(body["delivery"]["delivered"],body["stored"])
        delivery.assert_awaited_once()
        self.assertEqual(len(delivery.await_args.kwargs["reading_ids"]),body["stored"])
        self.assertTrue(sim.states["MCH-001"]["running"])
        self.assertTrue(sim.states["MCH-001"]["paused"])
        self.assertFalse(sim.states["MCH-002"]["running"])
        for machine_id in ("MCH-001","MCH-002"):
            saved=self.client.get(f"/api/v1/telemetry/latest/{machine_id}").json()
            self.assertTrue(saved)
            self.assertEqual(saved[0]["machine_id"],machine_id)

    def test_multi_machine_snapshot_rejects_duplicate_unknown_and_oversized_selections(self):
        cases = (
            (["MCH-001", "MCH-001"], 422),
            (["UNKNOWN"], 404),
            ([f"MCH-{n:03d}" for n in range(1, 52)], 422),
            ([record["machine_id"] for record in __import__("app.simulator.catalog", fromlist=["MACHINE_RECORDS"]).MACHINE_RECORDS] + ["MCH-001"], 422),
        )
        for ids, expected_status in cases:
            with self.subTest(selection_size=len(ids)):
                response = self.client.post(
                    "/api/v1/simulation/send-selected-snapshots",
                    json={"machine_ids": ids},
                )
                self.assertEqual(response.status_code, expected_status)

    def test_fleet_controls_run_selected_roster_and_pace_full_rounds(self):
        selected = ["MCH-001", "MCH-002"]
        for machine_id in selected:
            sim.states[machine_id].update(maintenance=False, fault=None, production_published=False,
                                          running=False, paused=False, sample_elapsed=0.0)
        self.assertEqual(self.client.get("/api/v1/simulation/fleet").json()["sampling_interval_seconds"], 5.0)
        self.assertEqual(self.client.post("/api/v1/simulation/sampling-interval", json={"seconds": 1}).status_code, 200)
        self.assertEqual(self.client.post("/api/v1/simulation/sampling-interval", json={"seconds": .5}).status_code, 422)
        started = self.client.post("/api/v1/simulation/fleet/start", json={"machine_ids": selected})
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.json()["selected"], 2)
        for machine_id in selected:
            rows = self.client.get(f"/api/v1/telemetry/latest/{machine_id}").json()
            self.assertIn("Voltage", {row["sensor_name"] for row in rows})
            self.assertEqual(len({row["machine_status"] for row in rows}), 1)
        self.assertEqual(self.client.post("/api/v1/simulation/fleet/pause").json()["paused"], 2)
        self.assertEqual(self.client.get("/api/v1/simulation/fleet").json()["paused"], 2)
        self.assertEqual(self.client.post("/api/v1/simulation/fleet/resume").json()["resumed"], 2)
        self.assertEqual(self.client.post("/api/v1/simulation/fleet/stop").json()["stopped"], 2)
        for machine_id in selected:
            rows = self.client.get(f"/api/v1/telemetry/latest/{machine_id}").json()
            newest_timestamp = rows[0]["timestamp"]
            newest_round = [row for row in rows if row["timestamp"] == newest_timestamp]
            self.assertTrue(newest_round)
            self.assertTrue(all(row["machine_status"] == "STOPPED" for row in newest_round))

    def test_integration_status_is_disabled_by_default(self):
        response=self.client.get("/api/v1/integration/status")
        self.assertEqual(response.status_code,200)
        self.assertFalse(response.json()["enabled"])

    def test_fault_and_noise_controls_generate_marked_readings(self):
        self.assertEqual(self.client.post("/api/v1/simulation/fault",json={"machine_id":"MCH-001","fault_type":"Motor Vibration"}).status_code,200)
        self.assertEqual(self.client.post("/api/v1/simulation/noise",json={"machine_id":"MCH-001","level":"HIGH"}).status_code,200)
        with patch("app.simulator.engine.random.random",return_value=0.0):
            response=self.client.post("/api/v1/simulation/send",json={"machine_id":"MCH-001"})
        self.assertGreater(response.json()["stored"],0)
        self.assertTrue(all(row["machine_id"]=="MCH-001" for row in response.json()["records"]))
        self.assertTrue(all(row["machine_status"] in {"WARNING","CRITICAL"} for row in response.json()["records"]))
        from app.simulator.engine import PRODUCTION_UNITS
        physical = [row for row in response.json()["records"] if row["sensor_name"] not in PRODUCTION_UNITS and not row["sensor_name"].startswith("Model ")]
        counters = [row for row in response.json()["records"] if row["sensor_name"] in PRODUCTION_UNITS]
        self.assertTrue(physical)
        self.assertTrue(all(row["data_quality"] == "NOISY" for row in physical))
        self.assertTrue(all(row["data_quality"] == "GOOD" for row in counters))
        self.assertTrue(all(row["fault_mode"]=="Motor Vibration" for row in response.json()["records"]))

    def test_cnc_pressure_and_coolant_flow_are_available_dashboard_signals(self):
        self.assertEqual(self.client.post("/api/v1/simulation/fault",json={"machine_id":"MCH-001","fault_type":"Hydraulic Pressure Low"}).status_code,200)
        response=self.client.post("/api/v1/simulation/send",json={"machine_id":"MCH-001"})
        records=response.json()["records"]
        pressure=next(row for row in records if row["sensor_name"]=="Pressure")
        coolant=next(row for row in records if row["sensor_name"]=="Coolant Flow")
        self.assertEqual(pressure["sensor_unit"],"bar")
        self.assertEqual((pressure["expected_min"],pressure["expected_max"]),(2,8))
        self.assertEqual(coolant["sensor_unit"],"L/min")
        self.assertEqual(pressure["fault_mode"],"Hydraulic Pressure Low")

    def test_local_storage_survives_unconfigured_outbound_receiver(self):
        import os
        with patch.dict(os.environ,{"TELEMETRY_PUSH_ENABLED":"true","TELEMETRY_RECEIVER_URL":""}):
            row={"reading_id":"LOCAL-ONLY","timestamp":"2026-10-26T10:30:00Z","machine_id":"MCH-001","machine_type":"x","department":"x","production_line":"x","sensor_name":"RPM","sensor_unit":"RPM","sensor_value":3000,"expected_min":1000,"expected_max":5000,"machine_status":"NORMAL","data_quality":"GOOD","fault_mode":None}
            self.assertEqual(self.client.post("/api/v1/telemetry",json=row).status_code,200)
            self.assertEqual(self.client.get("/api/v1/telemetry/latest/MCH-001").json()[0]["reading_id"],"LOCAL-ONLY")
            self.assertEqual(self.client.get("/api/v1/integration/status").json()["pending"],1)

    def test_database_failure_returns_service_unavailable(self):
        from unittest.mock import patch
        import sqlite3
        with patch("app.main.connect",side_effect=sqlite3.OperationalError("database offline")):
            self.assertEqual(self.client.get("/api/v1/health").status_code,503)

    def test_start_send_stop_uses_canonical_machine(self):
        started=self.client.post("/api/v1/simulation/start",json={"machine_id":"MCH-001"})
        self.assertEqual(started.json()["status"],"RUNNING")
        sent=self.client.post("/api/v1/simulation/send",json={"machine_id":"MCH-001"})
        self.assertEqual(sent.status_code,200)
        self.assertGreater(sent.json()["stored"],0)
        self.assertTrue(all(row["machine_id"]=="MCH-001" for row in sent.json()["records"]))
        self.assertTrue(all(row["machine_type"]=="5-Axis CNC Machining Center" for row in sent.json()["records"]))
        stopped=self.client.post("/api/v1/simulation/stop",json={"machine_id":"MCH-001"})
        self.assertEqual(stopped.json()["status"],"STOPPED")

    def test_dashboard_sample_starts_one_machine_per_plant_and_stores_stop_snapshots(self):
        started = self.client.post("/api/v1/simulation/start-dashboard-sample")
        self.assertEqual(started.status_code, 200)
        payload = started.json()
        self.assertEqual(payload["started"], 4)
        self.assertEqual(len(set(payload["plants"])), 4)
        self.assertEqual(len(payload["machine_ids"]), 4)
        self.assertGreater(payload["stored"], 0)
        self.assertIn("not measured factory production", payload["data_note"])
        for machine_id in payload["machine_ids"]:
            self.assertTrue(sim.states[machine_id]["running"])
            latest = self.client.get(f"/api/v1/telemetry/latest/{machine_id}").json()
            self.assertTrue(any(row["sensor_name"] == "Good Parts" for row in latest))
            self.assertTrue(any(row["sensor_name"] == "Shift Target" for row in latest))
        stopped = self.client.post("/api/v1/simulation/stop-dashboard-sample")
        self.assertEqual(stopped.status_code, 200)
        self.assertEqual(stopped.json()["stopped"], 4)
        for machine_id in payload["machine_ids"]:
            self.assertFalse(sim.states[machine_id]["running"])
            latest = self.client.get(f"/api/v1/telemetry/latest/{machine_id}").json()
            self.assertTrue(any(row["sensor_name"] == "Good Parts" and row["machine_status"] == "STOPPED" for row in latest))

    def test_dashboard_sample_stop_preserves_machine_that_was_already_running(self):
        from app.main import dashboard_sample_machine_ids
        manual_machine = dashboard_sample_machine_ids()[0]
        sim.states[manual_machine]["running"] = True
        started = self.client.post("/api/v1/simulation/start-dashboard-sample").json()
        self.assertEqual(started["started"], 3)
        self.assertEqual(started["active"], 4)
        stopped = self.client.post("/api/v1/simulation/stop-dashboard-sample").json()
        self.assertEqual(stopped["stopped"], 3)
        self.assertTrue(sim.states[manual_machine]["running"])

    def test_legacy_machine_id_is_not_accepted_for_new_data(self):
        self.assertEqual(self.client.get("/api/v1/machines/BAT-ASM-01").status_code,404)

    def test_machine_live_view_is_scoped_read_only_and_reports_acknowledgement(self):
        response=self.client.post("/api/v1/simulation/start",json={"machine_id":"MCH-001"})
        self.assertEqual(response.status_code,200)
        before=(sim.states["MCH-001"]["good_parts"],sim.states["MCH-001"]["scrap_parts"],sim.states["MCH-001"]["running"])
        with db.connect() as connection:
            count=connection.execute("SELECT COUNT(*) FROM machine_telemetry").fetchone()[0]
        result=self.client.get("/api/v1/machines/MCH-001/live");self.assertEqual(result.status_code,200)
        body=result.json();self.assertTrue(body["history"])
        self.assertTrue(all(r["machine_id"]=="MCH-001" for r in body["history"]))
        self.assertEqual(len(body["latest"]),len(set(r["sensor_name"] for r in body["history"])))
        reading_id=body["history"][0]["reading_id"]
        with patch("app.main.delivery_states",return_value={reading_id:"DELIVERED"}):
            acknowledged=self.client.get("/api/v1/machines/MCH-001/live").json()
        self.assertEqual(acknowledged["delivery_summary"]["DELIVERED"],1)
        self.assertEqual(acknowledged["history"][0]["reading_id"],reading_id)
        self.assertEqual(acknowledged["history"][0]["delivery_status"],"DELIVERED")
        self.assertEqual(before,(sim.states["MCH-001"]["good_parts"],sim.states["MCH-001"]["scrap_parts"],sim.states["MCH-001"]["running"]))
        with db.connect() as connection:self.assertEqual(count,connection.execute("SELECT COUNT(*) FROM machine_telemetry").fetchone()[0])
        empty=self.client.get("/api/v1/machines/MCH-002/live").json()
        self.assertEqual(empty["latest"],[]);self.assertEqual(empty["delivery_summary"],{})

    def test_machine_live_view_keeps_api_key_and_bounds(self):
        self.assertEqual(self.client.get("/api/v1/machines/UNKNOWN/live").status_code,404)
        self.assertEqual(self.client.get("/api/v1/machines/MCH-001/live?limit=961").status_code,422)
        with patch("app.main.api_key","temporary-test-key"):
            self.assertEqual(self.client.get("/api/v1/machines/MCH-001/live").status_code,401)
            self.assertEqual(self.client.get("/api/v1/machines/MCH-001/live",headers={"X-API-Key":"temporary-test-key"}).status_code,200)

if __name__=="__main__": unittest.main()
