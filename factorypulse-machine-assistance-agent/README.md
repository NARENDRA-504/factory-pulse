# FactoryPulse Machine Assistance Agent

A standalone, API-first assistant for reviewing machine-abnormality events. It produces an evidence-linked explanation, retrieves only administrator-verified SOPs, records an auditable workflow, and pauses for human approval before recording a proposed maintenance escalation.

> **Separate service, locally embeddable:** The agent keeps its own API, credentials, database, and UI. The local FactoryPulse assistant can embed the agent UI and prefill only the selected machine ID. It does not share FactoryPulse credentials, incidents, telemetry, database, or ML model. Example values are synthetic test data, not production detections. The agent cannot control machinery.

## What is implemented

- React + TypeScript operator console for event intake, diagnosis, SOP review, conversation, timeline, and approval.
- FastAPI v1 endpoints with request validation, bearer-token authentication, role checks, OpenAPI documentation, and duplicate-event protection.
- A configurable OpenAI-compatible language-model adapter for plain-language diagnosis and possible-cause hypotheses. With no provider configured, the service uses a deterministic evidence-based diagnosis and labels that mode in the response.
- A separate SQLAlchemy database with Alembic migrations; SQLite is the local default, and PostgreSQL is included in the Docker Compose setup.
- SOP retrieval that excludes unverified material. The database starts empty; no factory procedure is invented or preloaded.
- Explicit approval and cancellation. Confirm records an escalation in this agent database only. Cancel creates no action-execution record. Neither path calls FactoryPulse or controls equipment.
- Persistent audit records and a workflow timeline. The UI refreshes pending timeline status every 2.5 seconds.
- A local FactoryPulse assistant-panel handoff that prefills the selected machine ID without transferring telemetry or credentials.

## Architecture

```mermaid
flowchart TD
  UI[React + TypeScript console] -->|Bearer-authenticated REST| API[FastAPI v1]
  API --> EVENT[Event validation and deduplication]
  EVENT --> DB[(Independent SQL database)]
  API --> CONTEXT[Machine context lookup]
  API --> DIAG[Evidence-based diagnosis]
  DIAG --> LLM{Optional configured LLM}
  DIAG --> SOP[Verified SOP retrieval]
  CONTEXT --> DIAG
  SOP --> FLOW[Persisted agent workflow and audit trail]
  LLM --> FLOW
  FLOW --> APPROVAL[Human approval pause]
  APPROVAL -->|Confirm| EXEC[Record standalone escalation]
  APPROVAL -->|Cancel| AUDIT[Audit cancellation; no execution]
  EXEC --> DB
  AUDIT --> DB
```

The workflow is a small, fixed, persisted sequence rather than a free-running autonomous planner. Its steps and approval pause live in relational records, making the current flow inspectable and resumable across requests without introducing a second orchestration state store. LangGraph can be added later if the workflow becomes branching or needs durable multi-agent orchestration.

## Technology

- Frontend: React 18, TypeScript, Vite, Vitest, Testing Library.
- Backend: Python 3.11+, FastAPI, Pydantic, SQLAlchemy, Alembic, HTTPX.
- Database: SQLite for a quick local start; PostgreSQL 16 for the Compose deployment. `DATABASE_URL` can also target a separately provisioned PostgreSQL database.
- AI: deterministic evidence-first assessment by default; optional OpenAI-compatible chat-completions provider for rephrasing the supplied diagnosis. Machine identifiers and incident IDs are not sent to that provider.

## Local setup (Windows PowerShell)

From the repository root:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python scripts\create_local_config.py
```

The configuration helper writes a local `.env` and `.local\local-dev-tokens.json` with fresh development credentials. Both paths are ignored by Git. Select a role in the UI and paste the corresponding token from the local token file; do not use these development credentials in a deployed environment.

Start the backend in one PowerShell terminal:

```powershell
$env:PYTHONPATH = (Resolve-Path .\backend).Path
.\.venv\Scripts\python.exe -m uvicorn agent_app.main:app --host 127.0.0.1 --port 8000
```

Start the frontend in another:

```powershell
Set-Location .\frontend
npm ci
npm run dev
```

Open [http://127.0.0.1:5175](http://127.0.0.1:5175). The backend health endpoint is [http://127.0.0.1:8000/api/v1/health](http://127.0.0.1:8000/api/v1/health), interactive API docs are [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs), and the OpenAPI schema is [http://127.0.0.1:8000/openapi.json](http://127.0.0.1:8000/openapi.json).

To open the embedded agent from FactoryPulse, run this UI on port 5175 and set FactoryPulse's `VITE_MACHINE_AGENT_URL` to `http://127.0.0.1:5175`. The agent keeps its separate sign-in. Only a selected machine ID is prefilled; users enter and verify event data themselves.

Alembic migrations are applied on backend startup. SQLite creates its local database under `data\machine_assistance.db`. Historical event, session, approval, and audit records are not cleared during startup.

## PostgreSQL with Docker Compose

Install Docker Desktop, generate local credentials as above, and then run:

```powershell
docker compose up --build
```

The Compose stack uses its own PostgreSQL container and database. The agent UI remains at [http://127.0.0.1:5173](http://127.0.0.1:5173); the API remains at [http://127.0.0.1:8000](http://127.0.0.1:8000). To use PostgreSQL outside Compose, set `DATABASE_URL` to a SQLAlchemy URL such as `postgresql+psycopg://agent_user:password@db-host:5432/machine_assistance`. Keep the credentials in an ignored environment file or a secrets manager.

## Environment

| Variable | Required | Purpose |
|---|---:|---|
| `DATABASE_URL` | No | Independent SQLAlchemy connection string. Local default is SQLite; PostgreSQL is supported. |
| `AGENT_API_KEYS_JSON` | Yes for protected endpoints | JSON object mapping opaque bearer tokens to `operator`, `maintenance`, `supervisor`, or `admin`. The helper creates local-only keys. |
| `CORS_ORIGINS` | No | Comma-separated UI origins; defaults to local Vite origins. |
| `LLM_BASE_URL` | No | OpenAI-compatible API base URL, such as a provider's `/v1` endpoint. |
| `LLM_API_KEY` | No | Provider secret. Never put it in frontend variables. |
| `LLM_MODEL` | No | Provider model identifier. Configure all three LLM variables or none. |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` | Compose only | Local database credentials written by the development configuration helper. |

When an LLM is enabled, the adapter sends only the abnormality, severity, sensor reading, expected range, source prediction, and a draft explanation. It omits machine and incident identifiers. Provider use is explicit; when not configured, the response states `reasoning_engine: evidence_rules`. LLM causes remain labeled unconfirmed hypotheses; verified procedures still come only from the SOP database. Provider errors are surfaced rather than silently replaced with a success-shaped answer.

## Agent workflow

1. Receive and validate a versioned event.
2. Store the event in the independent database; reuse an identical `event_id`, and reject a conflicting payload with HTTP 409.
3. Retrieve context previously entered into this agent's own machine-context table. Missing context is reported, not invented.
4. Compare the submitted value with its supplied expected range and produce possible causes marked as unconfirmed, evidence, and cautious impact language.
5. Retrieve a matching SOP only when it is marked verified by an administrator. No SOP content is seeded.
6. Persist the diagnosis, timeline, and proposed maintenance-escalation approval.
7. Wait. An authorized maintenance, supervisor, or admin user may confirm or cancel.
8. Confirm records an execution result only in this agent's database. Cancel records the decision and audit entry without creating an execution row.

The UI shows reasoning summaries and evidence, not private internal chain-of-thought. It never issues machine-control commands. Standalone sample values are illustrative; when opened from FactoryPulse, event details are blank until a user enters observed values. It does not generate or claim real FactoryPulse events.

## SOP knowledge base

SOP documents include ID, title, machine type, abnormality category, problem description, precautions, inspection steps, corrective actions, escalation conditions, verification steps, and a source reference. New SOPs remain unverified. An administrator must review the source and explicitly verify a document before retrieval can recommend it. This application cannot attest that an uploaded procedure is officially approved; responsibility for that review remains with the authorized site administrator. Until then, the response clearly says **no verified SOP is available** and advises escalation to maintenance.

## Authentication and roles

Protected API calls require `Authorization: Bearer <token>`. Tokens are mapped to roles in `AGENT_API_KEYS_JSON`; they are not JWTs and should be rotated through the deployment's secret-management process.

| Role | Read and analyze events | Edit machine context | Manage/verify SOPs | Confirm/cancel approval |
|---|---:|---:|---:|---:|
| Operator | Yes | No | No | No |
| Maintenance | Yes | No | No | Yes |
| Supervisor | Yes | Yes | No | Yes |
| Admin | Yes | Yes | Yes | Yes |

Authentication is enforced by the API; UI role selection is only a usability aid and does not grant authorization.

## API

All application endpoints use `/api/v1`; `/health` is public. FastAPI exposes the complete OpenAPI contract at `/openapi.json` and Swagger UI at `/docs`.

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/v1/health` | Database and reasoning-provider readiness |
| `POST` | `/api/v1/events` | Validate and ingest an event; idempotent on event ID and payload |
| `GET` | `/api/v1/events/{event_id}` | Retrieve one event |
| `GET` | `/api/v1/events?incident_id=...` | Bounded event/incident history |
| `GET`, `PUT` | `/api/v1/machines/{machine_id}/context` | Read or supervisor/admin-update separately stored context |
| `POST` | `/api/v1/agent/analyze` | Create/reuse analysis session and pause at approval |
| `GET` | `/api/v1/agent/sessions/{session_id}` | Read analysis, SOP result, and approval state |
| `GET` | `/api/v1/agent/sessions/{session_id}/timeline` | Read persisted execution timeline |
| `GET` | `/api/v1/sop/recommendations/{incident_id}` | Read SOP recommendation or missing-SOP result |
| `GET`, `POST` | `/api/v1/sop` | List or administrator-create an unverified SOP |
| `POST` | `/api/v1/sop/{sop_id}/verify` | Administrator verify with a source reference |
| `POST` | `/api/v1/agent/sessions/{session_id}/questions` | Ask a context-bound maintenance question |
| `GET` | `/api/v1/agent/sessions/{session_id}/messages` | Read conversation history |
| `POST` | `/api/v1/approvals/{approval_id}/confirm` | Authorized confirmation and local-only execution record |
| `POST` | `/api/v1/approvals/{approval_id}/cancel` | Authorized cancellation; does not execute |
| `GET` | `/api/v1/agent/sessions/{session_id}/executions` | Read action-execution status/history |

Request samples and event/retry semantics are in [docs/API.md](docs/API.md). For a button-by-button presentation, see the [mentor demo guide](docs/mentor-demo-guide.md). The future FactoryPulse contract is documented separately in [docs/factorypulse-integration.md](docs/factorypulse-integration.md); it describes an architecture only and does not connect to either existing application.

## Database and migrations

The independent schema contains:

- `machine_events`, `machine_context`
- `agent_sessions`, `agent_steps`, `diagnosis_records`
- `sop_documents`, `sop_recommendations`
- `approval_requests`, `action_executions`
- `conversation_messages`, `audit_logs`

Alembic migration scripts are in `backend/migrations`. Startup applies pending forward migrations. The initial downgrade is deliberately disabled to protect historical records. Future schema changes should be additive or otherwise include an explicit data-preservation plan.

## Tests

Run backend tests from the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Run frontend tests and type-check/build:

```powershell
Set-Location .\frontend
npm test
npm run build
```

The test suite uses isolated temporary SQLite data and synthetic fixture events only. It covers validation, auth/roles, duplicate and conflicting events, context retrieval, verified and missing SOP behavior, timeline persistence, questions, approval/cancel database effects, audit records, and the optional LLM adapter.

Latest local verification: backend `10 passed` (one upstream Starlette/httpx deprecation warning); frontend TypeScript check and production build passed; frontend `1 test passed`; `npm audit --audit-level=moderate` reported `0 vulnerabilities`. These tests use synthetic data and are not production evidence.

## Phase 2 end-to-end verification

Verified against the running React UI, FastAPI service, and local SQLite database on 2026-12-15. Both events used the clearly labeled `SYNTHETIC-RIG-PHASE2` fixture; they are test inputs, not FactoryPulse detections. Machine context and `P2-SYNTHETIC-VIBRATION` were created only for this test. The SOP is a synthetic fixture marked as verified inside the local application solely to exercise matching; it is not a real manufacturer or facility procedure.

The UI submitted each event and rendered its diagnosis, matched SOP, and persisted timeline. Both analyses retrieved machine context and reached human approval. The configured reasoning engine was `evidence_rules`; no external LLM was configured. The authorized Maintenance role confirmed A and cancelled B in the UI.

| Result | A — confirm | B — cancel |
|---|---|---|
| Incident / event | `P2-INC-A-20261215` / `EVT-5035868` | `P2-INC-B-20261215` / `EVT-5300888` |
| Agent session | `8018d4a0-c93b-434f-be44-873fdf62771d` | `f41ffdca-0655-4e08-8f8b-9deeaa6cf176` |
| Approval | `10d9f5f1-3b5e-4254-b456-fba49d3b8860` — confirmed | `a3fa12ad-cc14-4f12-b9d3-9757e8088ea9` — cancelled |
| Timeline | 8 steps, including `action_confirmed` | 8 steps, including `action_cancelled` |
| Action execution | `301a2ea1-7595-486a-a654-a375b5e99f9a` — `recorded` | None — no execution row is created on cancellation |
| Related audit entries | `event.ingested`, `agent.analysis_completed`, `approval.confirmed` | `event.ingested`, `agent.analysis_completed`, `approval.cancelled` |

SQLite verification found exactly one execution row for A and zero for B. Cancellation still persists the approval decision, timeline step, and audit record; it does not create an action-execution record or invoke an external system. Since B has no execution row by design, it has no execution ID; its session and approval IDs above identify that run.

Validation was also checked with a separate malformed-range probe: `POST /api/v1/events` returned HTTP `422` (`expected_range must contain exactly two numeric bounds`), and SQLite confirmed that probe event was not persisted.

### Phase 2 browser captures

These are screenshots captured from the running React frontend using the synthetic runs above, not mockups:

- Dashboard: [phase2-dashboard.png](docs/screenshots/phase2-dashboard.png)
- Filled event form before submission: [phase2-event-submission.png](docs/screenshots/phase2-event-submission.png)
- Diagnosis: [phase2-diagnosis.png](docs/screenshots/phase2-diagnosis.png)
- Test-only SOP recommendation: [phase2-sop.png](docs/screenshots/phase2-sop.png)
- Pending approval timeline: [phase2-timeline.png](docs/screenshots/phase2-timeline.png)
- Inline confirm/cancel controls: [phase2-approval-review.png](docs/screenshots/phase2-approval-review.png)
- Confirmed execution: [phase2-successful-execution.png](docs/screenshots/phase2-successful-execution.png)
- Cancelled execution: [phase2-cancelled-execution.png](docs/screenshots/phase2-cancelled-execution.png)
- Cancel run's event, diagnosis, SOP, and timeline: [event](docs/screenshots/phase2-cancel-event-submission.png), [diagnosis](docs/screenshots/phase2-cancel-diagnosis.png), [SOP](docs/screenshots/phase2-cancel-sop.png), [pending timeline](docs/screenshots/phase2-cancel-timeline-pending.png), [cancelled timeline](docs/screenshots/phase2-cancelled-timeline.png)

The current UI uses inline Confirm and Cancel buttons and does **not** show a separate confirmation dialog. The approval-review screenshot documents the actual controls; no dialog behavior is claimed.

### Phase 2 checks and limitations

- Backend: `10 passed, 1 warning` (upstream Starlette/httpx `TestClient` deprecation).
- Frontend: TypeScript check and production build passed; `1 test passed`.
- Data and IDs above were also read back from SQLite and the authenticated API.
- Docker Compose/PostgreSQL was not verified: Docker Desktop's Linux engine was unavailable (`docker info` could not connect).
- This demonstrates the local standalone app only. It does not verify FactoryPulse integration, real sensor events, a production LLM, site-approved SOP content, or any equipment/work-order action.
- Git: no commit or push was made and no remote is configured. The project files and screenshots remain untracked in this new repository. `.env`, `.local`, the SQLite database, dependencies, build output, and TypeScript build metadata are ignored. The existing FactoryPulse worktree remained unchanged.

## Screenshots

Screenshots are included only after capturing the running application. They are illustrative UI views driven by synthetic test values, not evidence of live FactoryPulse events.

- [Console](docs/screenshots/console.png)
- [Analysis and approval review](docs/screenshots/analysis-review.png)

## Future integration boundary

FactoryPulse is expected to send an authenticated abnormality event to `POST /api/v1/events`, then request analysis and poll session/timeline/approval endpoints. Confirmed results remain in this standalone agent database until a future, explicitly approved integration contract is implemented. No existing FactoryPulse repository, database, model, credentials, or running service is modified or accessed by this project.
