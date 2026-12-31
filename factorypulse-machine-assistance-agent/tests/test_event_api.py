from datetime import datetime, timezone
from uuid import uuid4


def event_payload(**overrides):
    payload = {
        "event_id": f"EVT-{uuid4().hex[:12]}",
        "machine_id": "MCH-012",
        "incident_id": f"INC-{uuid4().hex[:12]}",
        "abnormality_type": "High Vibration",
        "severity": "Critical",
        "sensor_name": "vibration_rms_mms",
        "actual_value": 8.5,
        "expected_range": "0.0-5.0",
        "prediction": "Abnormal",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    return {**payload, **overrides}


def test_health_and_authentication(client):
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["reasoning_provider"] == "rules_only"

    rejected = client.get("/api/v1/events")
    assert rejected.status_code == 401
    assert "bearer token is required" in rejected.json()["detail"].lower()


def test_event_validation_idempotency_and_conflict(client, operator_headers):
    payload = event_payload()
    first = client.post("/api/v1/events", json=payload, headers={
        **operator_headers, "Idempotency-Key": payload["event_id"],
    })
    assert first.status_code == 201
    assert first.json()["duplicate"] is False
    assert first.json()["event"]["actual_value"] == 8.5

    duplicate = client.post("/api/v1/events", json=payload, headers=operator_headers)
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    assert duplicate.json()["event"]["event_id"] == payload["event_id"]

    mismatch = client.post("/api/v1/events", json=event_payload(
        event_id=payload["event_id"], actual_value=9.0,
    ), headers=operator_headers)
    assert mismatch.status_code == 409

    wrong_key = client.post("/api/v1/events", json=event_payload(), headers={
        **operator_headers, "Idempotency-Key": "not-the-event-id",
    })
    assert wrong_key.status_code == 422


def test_rejects_bad_range_timestamp_severity_and_extra_fields(client, operator_headers):
    bad_range = client.post("/api/v1/events", json=event_payload(expected_range="high"), headers=operator_headers)
    assert bad_range.status_code == 422

    bad_order = client.post("/api/v1/events", json=event_payload(expected_range="9-2"), headers=operator_headers)
    assert bad_order.status_code == 422

    no_timezone = client.post("/api/v1/events", json=event_payload(timestamp="2026-12-15T10:30:00"), headers=operator_headers)
    assert no_timezone.status_code == 422

    bad_severity = client.post("/api/v1/events", json=event_payload(severity="Emergency"), headers=operator_headers)
    assert bad_severity.status_code == 422

    extra = client.post("/api/v1/events", json=event_payload(untrusted_field=True), headers=operator_headers)
    assert extra.status_code == 422


def test_role_permissions_protect_sop_and_context(client, operator_headers, admin_headers, supervisor_headers):
    unauthorized_sop = client.post("/api/v1/sop", json={
        "sop_id": "TEST-UNVERIFIED",
        "name": "Unverified test procedure",
        "abnormality_category": "vibration",
        "problem_description": "Test-only SOP content.",
        "safety_precautions": ["Follow local rules."],
        "inspection_procedure": ["Review event data."],
        "escalation_conditions": ["Escalate if uncertain."],
        "verification_procedure": ["Verify through approved channels."],
        "source_reference": "test fixture only",
    }, headers=operator_headers)
    assert unauthorized_sop.status_code == 403

    unauthorized_context = client.put("/api/v1/machines/MCH-012/context", json={
        "machine_type": "CNC",
        "description": "Test context",
    }, headers=operator_headers)
    assert unauthorized_context.status_code == 403

    saved = client.put("/api/v1/machines/MCH-012/context", json={
        "machine_type": "CNC",
        "description": "Test fixture context; not operational evidence.",
        "operating_conditions": {"shift": "test"},
    }, headers=supervisor_headers)
    assert saved.status_code == 200
    assert saved.json()["machine_type"] == "CNC"

    unverified = client.post("/api/v1/sop", json={
        "sop_id": f"TEST-{uuid4().hex[:8]}",
        "name": "Unverified test procedure",
        "abnormality_category": "vibration",
        "problem_description": "Test-only SOP content.",
        "safety_precautions": ["Follow local rules."],
        "inspection_procedure": ["Review event data."],
        "escalation_conditions": ["Escalate if uncertain."],
        "verification_procedure": ["Verify through approved channels."],
        "source_reference": "test fixture only",
    }, headers=admin_headers)
    assert unverified.status_code == 201
    assert unverified.json()["is_verified"] is False
    listed_sops = client.get("/api/v1/sop", headers=operator_headers).json()["items"]
    assert all(item["is_verified"] for item in listed_sops)
    assert unverified.json()["sop_id"] not in [item["sop_id"] for item in listed_sops]

    attempted_publish = client.post("/api/v1/sop", json={
        "sop_id": "TEST-CLAIMED-VERIFIED",
        "name": "Must remain unverified on creation",
        "abnormality_category": "vibration",
        "problem_description": "Test content.",
        "safety_precautions": ["Follow local rules."],
        "inspection_procedure": ["Review event data."],
        "escalation_conditions": ["Escalate if uncertain."],
        "verification_procedure": ["Verify through approved channels."],
        "source_reference": "test only",
        "is_verified": True,
    }, headers=admin_headers)
    assert attempted_publish.status_code == 422
