import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.main import ControlRequest, pause, sim
from app.schemas.telemetry import TelemetryRecord


class IdleTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.state = sim.states["MCH-001"]
        self.original = {key: value.copy() if isinstance(value, dict) else value for key, value in self.state.items()}
        self.state.update(running=True, paused=False, fault=None, tick=0, production_published=False,
                          good_parts=3, scrap_parts=1, production_elapsed=0.0,
                          cycle_remaining=5.0, last_cycle_time=None, maintenance=False, noise="OFF")
        self.patches = [
            patch("app.simulator.engine.save_records"),
            patch("app.simulator.engine.event"),
            patch("app.main.enqueue_records"),
            patch("app.main.event"),
        ]
        self.mocks = [item.start() for item in self.patches]

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.state.clear()
        self.state.update(self.original)

    def test_pause_persists_idle_snapshot_and_resume_publishes_running_snapshot(self):
        paused = pause(ControlRequest(machine_id="MCH-001"))
        self.assertEqual(paused["status"], "PAUSED")
        self.assertGreater(paused["stored"], 0)
        idle_rows = self.mocks[2].call_args.args[0]
        self.assertTrue(idle_rows)
        self.assertTrue(all(row["machine_status"] == "IDLE" for row in idle_rows))
        self.assertTrue(any(row["sensor_name"] == "RPM" for row in idle_rows))
        self.assertTrue(any(row["sensor_name"] == "Good Parts" for row in idle_rows))
        self.assertEqual(self.state["good_parts"], 3)
        self.assertEqual(self.state["scrap_parts"], 1)

        resumed = pause(ControlRequest(machine_id="MCH-001"))
        self.assertEqual(resumed["status"], "RUNNING")
        self.assertTrue(all(row["machine_status"] == "NORMAL" for row in self.mocks[2].call_args.args[0]))
        self.assertEqual([call.args[1] for call in self.mocks[3].call_args_list], ["PAUSE", "RESUME"])

    def test_pause_does_not_mask_active_warning_or_shutdown(self):
        self.state["fault"] = "Motor Vibration"
        paused = pause(ControlRequest(machine_id="MCH-001"))
        self.assertEqual(paused["status"], "PAUSED")
        self.assertTrue(all(row["machine_status"] in {"WARNING", "CRITICAL"} for row in self.mocks[2].call_args.args[0]))

        self.state.update(running=True, paused=False, fault="Machine Shutdown", tick=0)
        stopped = pause(ControlRequest(machine_id="MCH-001"))
        self.assertEqual(stopped["status"], "STOPPED")
        self.assertFalse(self.state["running"])
        self.assertTrue(all(row["machine_status"] == "STOPPED" for row in self.mocks[2].call_args.args[0]))

    def test_stopped_machine_cannot_be_paused_without_start(self):
        from fastapi import HTTPException
        self.state.update(running=False, paused=False)
        with self.assertRaises(HTTPException) as caught:
            pause(ControlRequest(machine_id="MCH-001"))
        self.assertEqual(caught.exception.status_code, 409)

    def test_telemetry_contract_accepts_idle(self):
        row = {
            "reading_id": "IDLE-CONTRACT", "timestamp": "2026-10-29T00:00:00Z",
            "machine_id": "MCH-001", "machine_type": "CNC", "department": "Machining",
            "production_line": "Line A", "sensor_name": "RPM", "sensor_unit": "RPM",
            "sensor_value": 0, "expected_min": 0, "expected_max": 6000,
            "machine_status": "IDLE", "data_quality": "GOOD", "fault_mode": None,
        }
        self.assertEqual(TelemetryRecord(**row).machine_status, "IDLE")
        row["timestamp"] = "2026-10-29T00:00:00"
        with self.assertRaisesRegex(ValueError, "timestamp must include a timezone"):
            TelemetryRecord(**row)


if __name__ == "__main__":
    unittest.main()
