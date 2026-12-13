# AI Simulator

An independent machine simulator that generates **SIMULATED DATA** for FactoryPulse. React/Vite provides the operator console; FastAPI generates telemetry and controls the simulations; SQLite retains local telemetry, events, and outbound delivery status. The complete canonical machine master is retained, while `available-machine-ids.json` limits the selectable and generating roster to 40 machines. Values and thresholds are demonstration data, not measurements or validated limits for real equipment.

## Machine master

The root `machine-name.json` is the canonical source for machine identity, display names, type, plant, shop floor, line, and telemetry key. The backend validates required fields and uniqueness at startup and indexes machines by ID, code, and telemetry key. For example, `MCH-001` maps to `CNC-5AX-001`. Only IDs listed in `available-machine-ids.json` can be selected for new simulation runs; the full catalog remains available for identity reference.

## Telemetry and local storage

Each reading uses the receiver-compatible shape: `reading_id`, timezone-aware UTC `timestamp`, canonical `machine_id`, `machine_type`, `department`, `production_line`, `sensor_name`, `sensor_unit`, `sensor_value`, `expected_min`, `expected_max`, `machine_status`, `data_quality`, and nullable `fault_mode`. Machine labels come from the canonical master. Status values are `NORMAL`, `IDLE`, `WARNING`, `CRITICAL`, `MAINTENANCE`, or `STOPPED`; each machine snapshot shares one status. CNC training telemetry includes temperature, motor temperature, vibration, RPM, torque, current, voltage, pressure, and coolant flow. `Motor Load` is a clearly labeled Simulator proxy derived from torque as a percentage of the configured torque range; it is not a measured drive load. `Motor Power` is derived mechanical shaft power from torque and RPM, not electrical power or energy. Simulated production training signals include cumulative good/scrap counts, target count, and cycle times; these are dashboard practice values, not measured factory output. Sensor values can be numeric, null, or strings when noise is enabled; this intentionally preserves raw simulated errors.

Generated readings are written to `data/simulator.db` before any outbound attempt. Existing SQLite files are initialized with additive `CREATE TABLE IF NOT EXISTS` statements; history is not cleared. The delivery outbox is a separate additive table. No production telemetry or incident is created by this application.

Latest readings are bounded to 1–1,000 rows. History is bounded to 1–10,000 rows and supports optional UTC-normalized `from_timestamp` and `to_timestamp` filters. Events are also bounded. Keep the database path on durable local storage; do not point tests at the user's live database.

## Install and run

Requirements: Python 3.10+ and Node.js 20+.

Backend, in one PowerShell terminal from the project root:

```powershell
cd backend
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

If the virtual environment already exists, activate it and run only the final `uvicorn` command. Stop the backend with Ctrl+C.

Frontend, in another terminal from the project root:

```powershell
cd frontend
npm install
npm run dev
```

Open the Vite URL it prints (normally `http://localhost:5173`). Stop it with Ctrl+C. API documentation is at `http://127.0.0.1:8000/docs`.

Copy `.env.example` to `.env` for backend settings. Set `DATABASE_PATH` before startup only when using a separate database location. `SIMULATOR_API_KEY` is optional authentication for clients calling the simulator API via `X-API-Key`; it is unrelated to FactoryPulse receiver authentication. Frontend API settings belong in `frontend/.env.local`; never put receiver secrets there.

## Operating the simulator

Select one or multiple machines from the explicit 40-ID active roster. Fleet Start/Pause/Resume/Stop controls apply to the selected machines. The default fleet sampling interval is one complete sensor round per machine every 5 seconds; the interval is adjustable from 1 to 60 seconds. Faster than 5 seconds is an explicit choice; a 1-second round across all 40 machines has not been load-tested. Sending remains bounded by the existing worker's 12 concurrent requests and batches at most 28 outbox rows per pass. FactoryPulse's inventory endpoint may show a default count of 50 when no count is configured; this Simulator deliberately keeps its 40-ID roster and does not activate ten more machines. **Start 4-plant sample** remains available for comparisons. Fault and noise controls generate simulated training readings. Noise may produce nulls, invalid extremes, strings such as `ERROR`, and out-of-order timestamps to demonstrate data-cleaning cases. Charts and raw feed read SQLite-backed API results. Start/stop state is in memory and resets when the backend restarts; telemetry history persists.

## REST API

All routes use `/api/v1`. Optional simulator API-key protection applies to API routes when `SIMULATOR_API_KEY` is set.

| Method | Route | Purpose |
|---|---|---|
| GET | `/health` | Database and outbound delivery summary |
| GET | `/integration/status` | Enabled/configured state, delivery timestamps, pending/failed/delivered counts, safe error |
| GET | `/machines` | Canonical catalog with simulation states |
| GET | `/machines/{machine_id}` | One canonical machine |
| POST | `/telemetry` | Validate and store one reading; unknown machine IDs are rejected |
| GET | `/telemetry/latest/{machine_id}?limit=100` | Bounded latest readings; optional `from_timestamp` and `to_timestamp` |
| GET | `/telemetry/history/{machine_id}?limit=1000` | Bounded history; optional `from_timestamp` and `to_timestamp` |
| POST | `/simulation/start` | Start `{ "machine_id": "MCH-001" }` |
| GET | `/simulation/fleet` | Current fleet selection state and sampling interval |
| POST | `/simulation/fleet/start` | Start a selected list from the active 40-machine roster |
| POST | `/simulation/fleet/pause`, `/simulation/fleet/resume`, `/simulation/fleet/stop` | Pause, resume, or stop that fleet |
| POST | `/simulation/sampling-interval` | Set sampling interval from 1 to 60 seconds |
| POST | `/simulation/start-dashboard-sample` | Start one representative machine per plant for a comparison sample |
| POST | `/simulation/stop-dashboard-sample` | Stop only machines started by the comparison sample |
| POST | `/simulation/send` | Generate and store one batch immediately |
| POST | `/simulation/stop` | Stop generation |
| POST | `/simulation/pause` | Toggle pause/resume |
| POST | `/simulation/fault` | Set `machine_id` and `fault_type` |
| POST | `/simulation/noise` | Set `machine_id` and noise `level` |
| POST | `/simulation/speed` | Set `machine_id` and speed (`real_time`, `2x`, `5x`, `10x`) |
| POST | `/simulation/reset` | Reset simulator state |
| GET | `/simulation/events?machine_id=MCH-001` | Recent bounded events |

## Optional outbound delivery

Outbound delivery is **disabled by default**. When configured, the Simulator stores readings in its SQLite database/outbox first, then sends the existing telemetry payload to FactoryPulse's `POST /api/v1/telemetry` endpoint with the configured receiver-auth header and key. FactoryPulse is responsible for MySQL persistence; the Simulator's SQLite database is a separate sender/outbox, not a replacement source of truth. A local SQLite write is not proof that FactoryPulse saved the reading; verify the delivery response and FactoryPulse's saved telemetry API or dashboard.

The isolated `backend/app/integration.py` adapter passes through the simulator's documented reading schema and sends queued records from a background worker, so generation does not wait on network requests. Local readings remain stored if delivery fails. The outbox is deduplicated by stable `reading_id`; keep sender and receiver secrets in the backend `.env` only.

Configuration (backend `.env`):

| Setting | Required when enabled | Meaning |
|---|---:|---|
| `TELEMETRY_PUSH_ENABLED` | Yes | `true` enables queuing and attempts; default `false` |
| `TELEMETRY_RECEIVER_URL` | Yes | Confirmed HTTP(S) receiver URL |
| `TELEMETRY_AUTH_HEADER` | No | Receiver-specified header name, such as the one in its API contract |
| `TELEMETRY_API_KEY` | No | Secret value for that header; set both auth variables or neither |
| `TELEMETRY_CONNECT_TIMEOUT` | No | Positive timeout in seconds; default `3` |
| `TELEMETRY_MAX_RETRIES` | No | Bounded transient retries, 0–10; default `3` plus the initial attempt |

The outbox deduplicates on stable `reading_id`. Network errors, timeouts, HTTP 408/425/429 and 5xx responses receive exponential retries capped at 60 seconds. Other HTTP errors become failed deliveries. After retries are exhausted, the item remains recorded as failed; no response is reported as delivered until the receiver returns a 2xx response. Exactly-once delivery across a process crash requires receiver-side idempotency using `reading_id`.

The UI and `/api/v1/integration/status` expose whether delivery is disabled/configured, last attempt and success, pending/failed/delivered counts, and a sanitized latest error. Secrets and full exception text are never returned. Delivery attempts are logged without credentials. An enabled but incomplete configuration stays visible and leaves queued records pending; it does not silently claim success.

The Simulator does not write FactoryPulse incidents or work orders, and generated faults are not automatically operational incident records. It does not provide real staffing/check-ins, plant financial loss, energy-per-unit, or validated OEE. Do not present its modeled shift output, thresholds, or fault activity as measured factory evidence.

## Tests and known limitations

Run backend tests from the repository root:

```powershell
backend\.venv\Scripts\python.exe -m unittest discover -s tests
```

Tests should use a temporary `DATABASE_PATH`; never reset the real simulator database for a test. Frontend build: `cd frontend; npm run build`.

The simulator does not clean data, calculate plant-level production analytics, create incidents, or control real equipment. Both apps must be running and outbound delivery must be configured for live transfer. Verify saved readings in FactoryPulse before claiming its dashboards receive them.

Dashboard training scenarios include nominal production, reduced cycle performance, a higher simulated scrap rate, and a maintenance-state snapshot. These are simulator-only practice signals using the existing telemetry fields; they do not create FactoryPulse work orders, measured production, OEE, cost, staffing, or energy records.
