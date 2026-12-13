from contextlib import nullcontext
import os
import sqlite3
import json
from pathlib import Path
from contextlib import contextmanager

DB_PATH = Path(os.getenv("DATABASE_PATH", Path(__file__).resolve().parents[3] / "data" / "simulator.db"))

@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def initialize():
    with connect() as db:
        db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS simulator_runtime_checkpoint (
          machine_id TEXT PRIMARY KEY, state_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS machines (
          machine_id TEXT PRIMARY KEY, machine_type TEXT NOT NULL, department TEXT NOT NULL,
          production_line TEXT NOT NULL, location TEXT NOT NULL, status TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS machine_telemetry (
          id INTEGER PRIMARY KEY AUTOINCREMENT, reading_id TEXT NOT NULL, timestamp TEXT NOT NULL,
          machine_id TEXT NOT NULL, machine_type TEXT NOT NULL, department TEXT NOT NULL,
          production_line TEXT NOT NULL, sensor_name TEXT NOT NULL, sensor_unit TEXT NOT NULL,
          sensor_value, expected_min REAL NOT NULL, expected_max REAL NOT NULL,
          machine_status TEXT NOT NULL, data_quality TEXT NOT NULL, fault_mode TEXT,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS ix_telemetry_machine_time ON machine_telemetry(machine_id, timestamp DESC);
        CREATE TABLE IF NOT EXISTS simulation_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT, machine_id TEXT NOT NULL, event_type TEXT NOT NULL,
          details TEXT NOT NULL, timestamp TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fault_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT, machine_id TEXT NOT NULL, fault_mode TEXT NOT NULL,
          details TEXT NOT NULL, timestamp TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS telemetry_delivery (
          reading_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
          status TEXT NOT NULL CHECK(status IN ('PENDING','DELIVERED','FAILED')),
          attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT NOT NULL,
          created_at TEXT NOT NULL, last_attempt_at TEXT, last_success_at TEXT,
          last_error TEXT, duplicate_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS ix_delivery_due ON telemetry_delivery(status, next_attempt_at, created_at);
        CREATE INDEX IF NOT EXISTS ix_delivery_last_attempt ON telemetry_delivery(last_attempt_at DESC);
        CREATE INDEX IF NOT EXISTS ix_delivery_last_success ON telemetry_delivery(last_success_at DESC);
        CREATE INDEX IF NOT EXISTS ix_delivery_error_time ON telemetry_delivery(last_attempt_at DESC) WHERE last_error IS NOT NULL;
        CREATE INDEX IF NOT EXISTS ix_delivery_pending_created ON telemetry_delivery(created_at) WHERE status='PENDING';
        """)
        # Existing databases get this additive column without resetting data.
        columns = {row["name"] for row in db.execute("PRAGMA table_info(telemetry_delivery)")}
        if "duplicate_count" not in columns:
            db.execute("ALTER TABLE telemetry_delivery ADD COLUMN duplicate_count INTEGER NOT NULL DEFAULT 0")
        # Cover health counters without reading large JSON payload pages.
        db.execute("CREATE INDEX IF NOT EXISTS ix_delivery_status_counts ON telemetry_delivery(status, attempts, duplicate_count)")

def save_records(records, connection=None):
    with (nullcontext(connection) if connection is not None else connect()) as db:
        db.executemany("""INSERT INTO machine_telemetry
          (reading_id,timestamp,machine_id,machine_type,department,production_line,sensor_name,sensor_unit,
           sensor_value,expected_min,expected_max,machine_status,data_quality,fault_mode)
          VALUES (:reading_id,:timestamp,:machine_id,:machine_type,:department,:production_line,:sensor_name,
           :sensor_unit,:sensor_value,:expected_min,:expected_max,:machine_status,:data_quality,:fault_mode)""", records)

def event(machine_id, event_type, details, fault=False):
    from datetime import datetime, timezone
    table = "fault_events" if fault else "simulation_events"
    key = "fault_mode" if fault else "event_type"
    with connect() as db:
        db.execute(f"INSERT INTO {table}(machine_id, {key}, details, timestamp) VALUES(?,?,?,?)",
                   (machine_id, event_type, details, datetime.now(timezone.utc).isoformat()))

# Preserve production progress across process restarts. Credentials and control
# running/paused flags are deliberately excluded; starting remains explicit.
CHECKPOINT_FIELDS = ("good_parts", "scrap_parts", "production_elapsed", "cycle_remaining", "last_cycle_time", "production_mode", "values", "scenario_seed", "operations_model")
def save_runtime_checkpoint(states, connection):
    connection.executemany("INSERT INTO simulator_runtime_checkpoint(machine_id,state_json) VALUES (?,?) ON CONFLICT(machine_id) DO UPDATE SET state_json=excluded.state_json", [(mid, json.dumps({k: state[k] for k in CHECKPOINT_FIELDS if k in state})) for mid, state in states.items()])

def restore_runtime_checkpoint(states):
    with connect() as db:
        saved = db.execute("SELECT machine_id,state_json FROM simulator_runtime_checkpoint").fetchall()
    for record in saved:
        if record["machine_id"] not in states:
            continue
        values = json.loads(record["state_json"])
        state = states[record["machine_id"]]
        for key in CHECKPOINT_FIELDS:
            if key not in values:
                continue
            if key == "values":
                # Retain defaults for newly introduced sensors.
                state["values"].update({k: v for k, v in values[key].items() if k in state["values"]})
            else:
                state[key] = values[key]
