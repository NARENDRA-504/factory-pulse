# Machine Assistance API

Version 1 uses JSON REST endpoints under `/api/v1`. The FastAPI-generated contract is available from the running backend at `/openapi.json` and `/docs`.

## Authentication

Except `GET /api/v1/health`, use:

```http
Authorization: Bearer <role-token>
Content-Type: application/json
```

The local config helper writes role tokens to the ignored `.local/local-dev-tokens.json`. Roles are verified server-side.

## Ingest an event

`POST /api/v1/events`

The event ID is the idempotency key. A repeat with the same normalized payload returns the existing event with `duplicate: true`; reusing the ID with a different payload returns HTTP 409. `Idempotency-Key` is optional, but if sent it must equal `event_id`.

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

This payload is synthetic documentation data only. It is not a real FactoryPulse event. The API validates required fields, severity, finite numeric values, timezone-aware timestamps, and exactly two ordered numeric expected-range bounds. Extra fields are rejected.

First acceptance:

```json
{
  "event": {
    "event_id": "EVT-TEST-001",
    "machine_id": "MCH-012",
    "incident_id": "INC-TEST-001",
    "abnormality_type": "High Vibration",
    "severity": "Critical",
    "sensor_name": "vibration_rms_mms",
    "actual_value": 8.5,
    "expected_range": "0.0-5.0",
    "prediction": "Abnormal",
    "timestamp": "2026-12-15T10:30:00+00:00",
    "machine_type": null,
    "received_at": "<server timestamp>"
  },
  "duplicate": false
}
```

Successful first ingestion returns HTTP 201; an identical repeat returns HTTP 200.

## Request an analysis

`POST /api/v1/agent/analyze`

```json
{"event_id": "EVT-TEST-001"}
```

The response contains a stable `session_id`, event, diagnosis/evidence summary, possible unconfirmed causes, SOP result, and pending approval. Repeated analysis for the event returns the existing session rather than duplicating recommendations or approvals.

```json
{
  "session_id": "<session UUID>",
  "status": "waiting_for_approval",
  "event": {"event_id": "EVT-TEST-001", "machine_id": "MCH-012"},
  "diagnosis": {
    "what_happened": "<evidence-linked summary>",
    "why_concerning": "<cautious explanation>",
    "possible_causes": [{"hypothesis": "<possibility>", "basis": "<evidence basis; not confirmed>"}],
    "potential_impact": "<qualified possibility, not observed fact>",
    "inspection_steps": ["<review data and follow approved site procedures>"],
    "evidence": [{"field": "actual_value", "value": 8.5}],
    "reasoning_engine": "evidence_rules"
  },
  "sop_recommendation": {
    "status": "no_verified_sop",
    "rationale": "No verified SOP is available for this event. Escalate to maintenance; do not use unverified procedures.",
    "sop": null
  },
  "approval": {
    "approval_id": "<approval UUID>",
    "action_type": "record_maintenance_escalation",
    "status": "pending"
  }
}
```

The sample response is a shape illustration, not a persisted case. Actual cause hypotheses and impact are explicitly uncertain. No internal chain-of-thought is returned.

## Timeline, history, and recommendations

- `GET /api/v1/agent/sessions/{session_id}`
- `GET /api/v1/agent/sessions/{session_id}/timeline`
- `GET /api/v1/events/{event_id}`
- `GET /api/v1/events?incident_id=INC-TEST-001&limit=30`
- `GET /api/v1/sop/recommendations/INC-TEST-001`

The event list limit is 1–100. The timeline includes event receipt, validation, context lookup, abnormality analysis, SOP lookup, recommendation, and the approval pause.

## Approve or cancel

Only maintenance, supervisor, and admin roles may decide an approval.

`POST /api/v1/approvals/{approval_id}/confirm`

```json
{"note": "Reviewed by maintenance"}
```

This creates one idempotent `action_executions` record describing a local maintenance-escalation record. The result states that no external work order was created and no physical machine was controlled.

`POST /api/v1/approvals/{approval_id}/cancel`

```json
{"note": "Not proceeding"}
```

Cancellation updates the approval/timeline/audit state only. It creates no action-execution row. A conflicting decision after confirmation/cancellation returns HTTP 409.

## Common errors

| HTTP | Meaning | Client action |
|---:|---|---|
| 401 | Missing or invalid bearer token | Supply a configured role token; do not retry an unchanged invalid credential |
| 403 | Role is not allowed | Request an authorized reviewer/admin |
| 404 | Event/session/approval not found | Verify the identifier; do not retry without correcting it |
| 409 | Duplicate identifier with different payload or conflicting approval decision | Reconcile existing record; never silently replace it |
| 422 | Invalid shape/range/time/field | Correct the payload before retry |
| 502 | Configured LLM failed or returned an invalid response | Retry with the same event ID after provider health is restored; check agent logs |
| 503 | Authentication configuration is absent or DB is unavailable | Fix server configuration/readiness before retry |

An ingestion retry is safe with the same `event_id` and identical payload. Reusing an event ID for changed content is not a correction workflow; submit a new event ID and preserve the original.
