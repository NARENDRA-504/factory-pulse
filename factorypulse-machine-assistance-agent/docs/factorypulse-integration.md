# FactoryPulse Integration Guide

The local FactoryPulse app embeds the standalone agent in its assistant panel. When available, it passes only the selected machine ID as a form prefill. The agent keeps its own sign-in, API, and database; FactoryPulse credentials, incidents, and telemetry are not shared automatically. Users must verify the machine and enter event details before submitting an analysis.

The API event flow below remains the contract for a future authenticated backend-to-backend integration. The current UI handoff does not implement that event transport.

## Proposed event flow

```mermaid
sequenceDiagram
  participant FP as FactoryPulse (future client)
  participant MA as Standalone Machine Assistance API
  participant DB as Agent-owned database
  participant H as Human reviewer
  FP->>MA: POST /api/v1/events (Bearer token, stable event_id)
  MA->>DB: Validate, hash, and persist event
  MA-->>FP: 201 created or 200 identical duplicate
  FP->>MA: POST /api/v1/agent/analyze
  MA->>DB: Context lookup, diagnosis, verified SOP, timeline, pending approval
  MA-->>FP: session_id + evidence summary + SOP state + approval_id
  FP->>MA: GET session/timeline/SOP recommendation
  H->>MA: Confirm or cancel approval (authorized role)
  MA->>DB: Record decision; confirm creates local result, cancel creates none
  FP->>MA: GET session/execution status
  MA-->>FP: confirmed/cancelled and local execution status
```

The backend-to-backend integration must be separately reviewed and authorized. The UI handoff does not grant the agent access to FactoryPulse records or credentials.

## Event contract and validation

The minimum `POST /api/v1/events` body is:

```json
{
  "event_id": "EVT-TEST-001",
  "machine_id": "MCH-012",
  "incident_id": "INC-TEST-001",
  "abnormality_type": "High Vibration",
  "severity": "Critical",
  "sensor_name": "vibration_rms_mms",
  "actual_value": 8.5,
  "expected_range": "0.0-5.0",
  "prediction": "Abnormal",
  "timestamp": "2026-12-15T10:30:00Z"
}
```

This is an example test payload only; it is not evidence that FactoryPulse produced such an event. `machine_type` is optional. Unknown keys are rejected. Timestamps must include an offset/UTC designator; the actual reading must be finite; severity must be `Info`, `Warning`, or `Critical`; the expected range must parse into two finite, ascending bounds. Keep one stable `event_id` for retries.

An event can also carry `Idempotency-Key: EVT-TEST-001`. If supplied, it must equal `event_id`. The database stores a canonical payload hash:

- Same event ID and same payload: return the already stored event; do not create a second copy.
- Same event ID but changed payload: return HTTP 409. Do not overwrite or delete history.
- Timeout or 5xx: retry the exact request with the same event ID and payload.
- 401/403/409/422: do not blindly retry; fix credentials, permissions, identifier conflict, or schema.

## Authentication

Use TLS and a dedicated machine-to-machine bearer token stored in FactoryPulse's secret manager and the agent's secret manager. The local development role map (`AGENT_API_KEYS_JSON`) is a simple static-token implementation for the isolated first phase, not a production identity provider. Before deployment, rotate credentials and agree on token rotation, scopes, audit identity, network restrictions, and rate limits. Never place tokens in browser code or URLs.

FactoryPulse should use a least-privilege integration role. The current role scheme supports `operator`, `maintenance`, `supervisor`, and `admin`; a production integration-specific role/scope should be designed before connection.

## Suggested endpoint sequence

1. `POST /api/v1/events` — persist and deduplicate one event.
2. `POST /api/v1/agent/analyze` with `{"event_id":"..."}` — request/reuse an analysis session.
3. `GET /api/v1/agent/sessions/{session_id}` — retrieve diagnosis, evidence, SOP result, and approval state.
4. `GET /api/v1/agent/sessions/{session_id}/timeline` — poll visible workflow progress.
5. `GET /api/v1/sop/recommendations/{incident_id}` — retrieve the latest SOP result for the incident.
6. `GET /api/v1/approvals/{approval_id}` and `GET /api/v1/agent/sessions/{session_id}/executions` — inspect approval/execution state.

The event endpoint responds synchronously. Analysis is a separate idempotent call and returns a persisted session. A future callback/webhook can be considered only after authentication, delivery retries, replay protection, and receiver behavior are designed.

## Response shape and recommendations

The event response is `{ "event": { ... }, "duplicate": false }`; duplicate success returns the same event with `duplicate: true`. Analysis includes:

- Event identity and values received from the sender.
- `diagnosis.what_happened`, `why_concerning`, `possible_causes`, `potential_impact`, `inspection_steps`, `evidence`, and `reasoning_engine`.
- `sop_recommendation.status`: either `matched` with a verified document, or `no_verified_sop` with a maintenance escalation message.
- A pending approval object and stable `session_id`.

Do not treat hypotheses as confirmed root cause, impact as measured loss, or a recommendation as an authorized work order. The API returns no chain-of-thought.

## Human approval and status

The current approval action means “record a maintenance escalation in the standalone agent database.” Confirmation is available to maintenance/supervisor/admin. It writes one `action_executions` row and reports `external_work_order_created: false` and `physical_machine_controlled: false`. Cancellation writes the approval decision/timeline/audit entry and no action execution. Repeated identical decisions are idempotent; an opposite decision after completion is rejected with HTTP 409.

The agent does not call FactoryPulse to create an incident or work order. If a later project authorizes such an integration, the exact outbound command, destination, idempotency, permission, human-review boundary, and error recovery must be separately defined and tested before any code is enabled.

## Errors and retry policy

| Response | Integration behavior |
|---|---|
| 201/200 | Event stored or already exists; continue/reuse analysis |
| 401/403 | Stop and repair authentication/role configuration |
| 409 | Inspect existing record/approval; do not mutate history |
| 422 | Correct the payload; do not retry unchanged |
| 502 | Configured language provider failed. Retry analysis after provider recovery; analysis failure is audited and no approval/action is created |
| 503 | Check agent authentication configuration or database readiness, then retry with the same event ID |
| Network timeout/5xx | Bounded exponential retry with the same event ID and identical payload; cap retries and preserve sender-side status |

Use a sender outbox, bounded retries, and observability at the future integration boundary. This standalone service does not yet include a webhook dispatcher or a FactoryPulse receiver.

## Sample request

From a shell with `AGENT_TOKEN` configured outside source control:

```sh
curl -X POST http://127.0.0.1:8000/api/v1/events \
  -H "Authorization: Bearer $AGENT_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: EVT-TEST-001" \
  --data @docs/samples/abnormality-event.json
```

Then request the agent analysis:

```sh
curl -X POST http://127.0.0.1:8000/api/v1/agent/analyze \
  -H "Authorization: Bearer $AGENT_TOKEN" \
  -H "Content-Type: application/json" \
  --data '{"event_id":"EVT-TEST-001"}'
```
