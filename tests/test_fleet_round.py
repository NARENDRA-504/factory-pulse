import unittest
from unittest.mock import patch
from app.simulator.engine import Simulator
from app.simulator.catalog import MACHINES

class FleetRoundTests(unittest.TestCase):
    @patch("app.simulator.engine.save_records")
    def test_independent_forty_machine_round(self, save):
        sim = Simulator()
        records = []
        temperatures = set()
        for mid in MACHINES:
            sim.states[mid]["running"] = True
            rows = sim.generate(mid, elapsed_seconds=0, persist=False)
            self.assertTrue(rows)
            self.assertTrue(all(row["machine_id"] == mid for row in rows))
            temperatures.update(row["sensor_value"] for row in rows if row["sensor_name"] == "Temperature")
            records.extend(rows)
        self.assertEqual(len(MACHINES), 40)
        self.assertEqual(len({r["machine_id"] for r in records}), 40)
        self.assertEqual(len({r["reading_id"] for r in records}), len(records))
        self.assertGreater(len(temperatures), 30)
        save.assert_not_called()
        first = next(iter(MACHINES))
        other = next(mid for mid in MACHINES if mid != first)
        sim.states[first]["paused"] = True
        self.assertEqual(sim.generate(first, persist=False), [])
        self.assertTrue(sim.generate(other, persist=False))

    def test_atomic_raw_and_outbox_rollback(self):
        import tempfile
        import sqlite3
        from contextlib import contextmanager
        from app.main import persist_fleet_round
        with tempfile.TemporaryDirectory() as tmp:
            @contextmanager
            def connection():
                db = sqlite3.connect(str(__import__("pathlib").Path(tmp) / "test.db"))
                try:
                    with db:
                        yield db
                finally:
                    db.close()
            with connection() as db:
                db.execute("CREATE TABLE test_round (id INTEGER)")
            def raw(rows, connection):
                connection.execute("INSERT INTO test_round VALUES (1)")
            with patch("app.main.connect", connection), patch("app.main.save_records", raw), patch("app.main.enqueue_records", side_effect=RuntimeError("storage failure")):
                with self.assertRaises(RuntimeError):
                    persist_fleet_round([{}])
            with connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM test_round").fetchone()[0], 0)
