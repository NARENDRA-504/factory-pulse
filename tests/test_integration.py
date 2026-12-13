import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx

from app.database import db
from app import integration


class FakeResponse:
    def __init__(self, status_code=200):
        self.status_code = status_code
        self.request = httpx.Request("POST", "https://receiver.invalid/ingest")
        self._response = httpx.Response(status_code, request=self.request)

    def raise_for_status(self):
        self._response.raise_for_status()


class FakeClient:
    def __init__(self, response=None, failure=None):
        self.response, self.failure, self.calls = response, failure, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.failure:
            raise self.failure
        return self.response or FakeResponse()


class OutboundDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_PATH", Path(self.temp.name) / "delivery-test.db")
        self.db_patch.start()
        self.integration_path_patch=patch.object(integration,"DB_PATH", Path(self.temp.name) / "delivery-test.db")
        self.integration_path_patch.start()
        self.addCleanup(self.integration_path_patch.stop)
        db.initialize()
        self.env_patch = patch.dict("os.environ", {}, clear=True)
        self.env_patch.start()
        self.active_env_patch = self.env_patch
        self.record = {"reading_id": "READ-OUT-1", "timestamp": "2026-10-26T10:00:00+00:00",
                       "machine_id": "MCH-001", "sensor_name": "RPM", "sensor_value": 3000.0,
                       "sensor_unit": "RPM", "machine_status": "NORMAL", "data_quality": "GOOD",
                       "fault_mode": None}

    def tearDown(self):
        self.active_env_patch.stop()
        self.db_patch.stop()
        self.temp.cleanup()

    def enabled_config(self, **extra):
        self.active_env_patch.stop()
        values = {"TELEMETRY_PUSH_ENABLED": "true", "TELEMETRY_RECEIVER_URL": "https://receiver.invalid/ingest",
                  "TELEMETRY_AUTH_HEADER": "X-Simulator-API-Key", "TELEMETRY_API_KEY": "mock-test-key",
                  "TELEMETRY_MAX_RETRIES": "2", **extra}
        self.active_env_patch = patch.dict("os.environ", values, clear=True)
        self.active_env_patch.start()

    async def deliver_with(self, fake):
        with patch("app.integration.httpx.AsyncClient", return_value=fake):
            return await integration.deliver_due_once()

    def get_row(self):
        with db.connect() as conn:
            return dict(conn.execute("SELECT * FROM telemetry_delivery WHERE reading_id=?",
                                     (self.record["reading_id"],)).fetchone())

    async def test_disabled_and_missing_receiver_do_not_send(self):
        self.assertEqual(integration.enqueue_records([self.record]), 0)
        self.enabled_config(TELEMETRY_RECEIVER_URL="")
        self.assertEqual(integration.enqueue_records([self.record]), 1)
        status = integration.delivery_status()
        self.assertTrue(status["enabled"])
        self.assertFalse(status["ready"])
        self.assertEqual(status["pending"], 1)
        self.assertEqual(await integration.deliver_due_once(), 0)

    async def test_success_uses_adapter_payload_auth_and_marks_delivered(self):
        self.enabled_config(TELEMETRY_API_KEY="secret-token")
        integration.enqueue_records([self.record])
        fake = FakeClient(response=FakeResponse(201))
        self.assertEqual(await self.deliver_with(fake), 1)
        url, kwargs = fake.calls[0]
        self.assertEqual(url, "https://receiver.invalid/ingest")
        self.assertEqual(kwargs["json"], self.record)
        self.assertEqual(kwargs["json"]["reading_id"], self.record["reading_id"])
        self.assertEqual(kwargs["headers"], {"X-Simulator-API-Key": "secret-token"})
        status = integration.delivery_status()
        self.assertEqual(status["delivered"], 1)
        self.assertEqual(status["pending"], 0)
        self.assertNotIn("secret-token", json.dumps(status))

    async def test_missing_key_or_endpoint_never_attempts_delivery(self):
        self.active_env_patch.stop()
        self.active_env_patch = patch.dict("os.environ", {
            "TELEMETRY_PUSH_ENABLED": "true",
            "TELEMETRY_RECEIVER_URL": "https://receiver.invalid/api/v1/telemetry",
        }, clear=True)
        self.active_env_patch.start()
        status = integration.delivery_status()
        self.assertTrue(status["enabled"])
        self.assertFalse(status["configured"])
        self.assertFalse(status["ready"])
        integration.enqueue_records([self.record])
        fake = FakeClient()
        self.assertEqual(await self.deliver_with(fake), 0)
        self.assertEqual(fake.calls, [])

    async def test_receiver_and_key_placeholders_are_never_used(self):
        self.enabled_config(
            TELEMETRY_RECEIVER_URL="https://<MY-FACTORYPULSE-API-DOMAIN>/api/v1/telemetry",
            TELEMETRY_API_KEY="<I WILL SET THIS SECRET>",
        )
        status = integration.delivery_status()
        self.assertFalse(status["configured"])
        self.assertFalse(status["ready"])
        integration.enqueue_records([self.record])
        fake = FakeClient()
        self.assertEqual(await self.deliver_with(fake), 0)
        self.assertEqual(fake.calls, [])

    async def test_timeout_keeps_reading_and_schedules_bounded_retry(self):
        self.enabled_config()
        integration.enqueue_records([self.record])
        for expected_attempts in (1, 2, 3):
            fake = FakeClient(failure=httpx.ConnectTimeout("private-url-and-token"))
            self.assertEqual(await self.deliver_with(fake), 1)
            row = self.get_row()
            self.assertEqual(row["attempts"], expected_attempts)
            if expected_attempts < 3:
                self.assertEqual(row["status"], "PENDING")
                if expected_attempts == 1:
                    self.assertEqual(integration.delivery_status()["retrying"], 1)
                with db.connect() as conn:
                    conn.execute("UPDATE telemetry_delivery SET next_attempt_at=?", (datetime.now(timezone.utc).isoformat(),))
            else:
                self.assertEqual(row["status"], "FAILED")
                self.assertEqual(row["last_error"], "Receiver request timed out")
        self.assertEqual(integration.delivery_status()["failed"], 1)

    async def test_permanent_http_error_fails_without_retry(self):
        self.enabled_config()
        integration.enqueue_records([self.record])
        await self.deliver_with(FakeClient(response=FakeResponse(400)))
        row = self.get_row()
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(row["last_error"], "Receiver returned HTTP 400")

    async def test_stable_reading_id_prevents_duplicate_queue_and_delivery(self):
        self.enabled_config()
        self.assertEqual(integration.enqueue_records([self.record]), 1)
        self.assertEqual(integration.enqueue_records([self.record]), 0)
        self.assertEqual(integration.delivery_status()["duplicates"], 1)
        fake = FakeClient()
        await self.deliver_with(fake)
        self.assertEqual(await self.deliver_with(fake), 0)
        self.assertEqual(len(fake.calls), 1)

    def test_invalid_configuration_and_database_errors_are_safe(self):
        self.enabled_config(TELEMETRY_AUTH_HEADER="Bad:Header", TELEMETRY_API_KEY="do-not-leak")
        status = integration.delivery_status()
        self.assertFalse(status["ready"])
        self.assertNotIn("do-not-leak", json.dumps(status))
        with patch("app.integration.connect", side_effect=sqlite3.OperationalError("secret path")):
            unavailable = integration.delivery_status()
        self.assertEqual(unavailable["latest_error"], "Delivery status is unavailable")

    async def test_large_queue_serves_fresh_and_old_rows_without_losing_pending_history(self):
        self.enabled_config()
        with db.connect() as conn:
            for i in range(200):
                record = dict(self.record, reading_id=f"QUEUE-{i:03}")
                conn.execute("""INSERT INTO telemetry_delivery
                  (reading_id,payload_json,status,attempts,next_attempt_at,created_at)
                  VALUES (?,?,'PENDING',0,?,?)""",
                  (record["reading_id"], json.dumps(record), "2020-01-01", f"2020-01-01T00:{i:03}"))
            record = dict(self.record, reading_id="FUTURE-RETRY")
            conn.execute("""INSERT INTO telemetry_delivery
              (reading_id,payload_json,status,attempts,next_attempt_at,created_at)
              VALUES (?,?,'PENDING',1,'2999-01-01','2021-01-01')""",
              (record["reading_id"], json.dumps(record)))
        fake = FakeClient()
        self.assertEqual(await self.deliver_with(fake), 120)
        sent = {kwargs["json"]["reading_id"] for _, kwargs in fake.calls}
        self.assertIn("QUEUE-000", sent)
        self.assertIn("QUEUE-199", sent)
        self.assertNotIn("FUTURE-RETRY", sent)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM telemetry_delivery").fetchone()[0], 201)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM telemetry_delivery WHERE status='DELIVERED'").fetchone()[0], 120)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM telemetry_delivery WHERE status='PENDING'").fetchone()[0], 81)

    async def test_selected_snapshot_delivery_bypasses_backlog_and_keeps_it_pending(self):
        self.enabled_config()
        selected = dict(self.record, reading_id="SELECTED-NOW")
        backlog = dict(self.record, reading_id="OLDER-BACKLOG")
        integration.enqueue_records([selected])
        with db.connect() as conn:
            conn.execute("""INSERT INTO telemetry_delivery
              (reading_id,payload_json,status,attempts,next_attempt_at,created_at)
              VALUES (?,?,'PENDING',0,?,?)""",
              (backlog["reading_id"], json.dumps(backlog), "2020-01-01", "2020-01-01"))
        fake = FakeClient()
        attempted = await integration.deliver_due_once(
            client_factory=lambda **kwargs: fake,
            reading_ids=[selected["reading_id"]], newest_limit=0, oldest_limit=0,
        )
        self.assertEqual(attempted, 1)
        self.assertEqual([call[1]["json"]["reading_id"] for call in fake.calls], ["SELECTED-NOW"])
        self.assertEqual(integration.delivery_states(["SELECTED-NOW", "OLDER-BACKLOG"]),
                         {"SELECTED-NOW": "DELIVERED", "OLDER-BACKLOG": "PENDING"})

    def test_database_initialization_adds_outbox_without_clearing_history(self):
        with db.connect() as conn:
            conn.execute("DROP TABLE telemetry_delivery")
            conn.execute("""INSERT INTO machine_telemetry
              (reading_id,timestamp,machine_id,machine_type,department,production_line,sensor_name,sensor_unit,
               sensor_value,expected_min,expected_max,machine_status,data_quality,fault_mode)
              VALUES ('HISTORY-KEEP','2026-01-01T00:00:00+00:00','MCH-001','type','shop','line','RPM','RPM',1,0,2,'NORMAL','GOOD',NULL)""")
        db.initialize()
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM machine_telemetry WHERE reading_id='HISTORY-KEEP'").fetchone()[0], 1)
            self.assertIsNotNone(conn.execute("SELECT name FROM sqlite_master WHERE name='telemetry_delivery'").fetchone())


if __name__ == "__main__":
    unittest.main()
