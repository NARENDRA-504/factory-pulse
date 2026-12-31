from uuid import uuid4

from sqlalchemy import func, select

from agent_app.models import ActionExecution, AgentSession, AuditLog, SOPRecommendation
from test_event_api import event_payload


def create_event(client, headers, **values):
    payload = event_payload(**values)
    response = client.post("/api/v1/events", json=payload, headers=headers)
    assert response.status_code == 201
    return payload


def analyze(client, headers, payload):
    response = client.post("/api/v1/agent/analyze", json={"event_id": payload["event_id"]}, headers=headers)
    assert response.status_code == 201
    return response.json()


def test_analysis_timeline_context_and_missing_verified_sop(client, operator_headers, supervisor_headers, db_session):
    event = create_event(client, operator_headers, machine_id="MCH-CONTEXT-TEST")
    saved = client.put(f"/api/v1/machines/{event['machine_id']}/context", json={
        "machine_type": "CNC",
        "description": "Fixture-only context, not production evidence.",
        "operating_conditions": {"fixture": True},
    }, headers=supervisor_headers)
    assert saved.status_code == 200

    session = analyze(client, operator_headers, event)
    assert session["event"]["event_id"] == event["event_id"]
    assert session["diagnosis"]["reasoning_engine"] == "evidence_rules"
    assert session["diagnosis"]["what_happened"].find("8.5") >= 0
    assert session["diagnosis"]["possible_causes"]
    assert any(item["field"] == "machine_context" for item in session["diagnosis"]["evidence"])
    assert session["sop_recommendation"]["status"] == "no_verified_sop"
    assert session["sop_recommendation"]["sop"] is None
    assert "No verified SOP" in session["sop_recommendation"]["rationale"]
    assert session["approval"]["status"] == "pending"

    timeline = client.get(f"/api/v1/agent/sessions/{session['session_id']}/timeline", headers=operator_headers)
    assert timeline.status_code == 200
    steps = timeline.json()["timeline"]
    assert [step["step"] for step in steps] == [
        "event_received", "event_validated", "machine_context_retrieved",
        "abnormality_analyzed", "sop_retrieved", "recommendation_generated", "human_approval",
    ]
    assert steps[-1]["status"] == "waiting_for_approval"

    repeated = analyze(client, operator_headers, event)
    assert repeated["session_id"] == session["session_id"]
    assert db_session.scalar(select(func.count()).select_from(AgentSession).where(
        AgentSession.event_id == event["event_id"]
    )) == 1


def test_sop_is_recommended_only_after_admin_verification(client, operator_headers, admin_headers):
    sop_id = f"SOP-TEST-{uuid4().hex[:8]}"
    payload = {
        "sop_id": sop_id,
        "name": "Test-only verified vibration procedure",
        "machine_type": "ANY",
        "abnormality_category": "vibration",
        "problem_description": "Synthetic fixture procedure for automated testing only.",
        "safety_precautions": ["Follow the site's approved safety controls."],
        "inspection_procedure": ["Review the sensor trend."],
        "corrective_actions": ["Refer to the site-approved maintenance process."],
        "escalation_conditions": ["Escalate if the condition persists."],
        "verification_procedure": ["Confirm the issue is resolved using approved checks."],
        "source_reference": "test fixture; not a factory-approved SOP",
    }
    created = client.post("/api/v1/sop", json=payload, headers=admin_headers)
    assert created.status_code == 201
    assert created.json()["is_verified"] is False

    event_before_verify = create_event(client, operator_headers)
    unverified_session = analyze(client, operator_headers, event_before_verify)
    assert unverified_session["sop_recommendation"]["sop"] is None

    verified = client.post(f"/api/v1/sop/{sop_id}/verify", json={
        "source_reference": "approved document reference in isolated test fixture",
    }, headers=admin_headers)
    assert verified.status_code == 200
    assert verified.json()["is_verified"] is True
    assert verified.json()["verified_by"] == "admin"

    next_event = create_event(client, operator_headers)
    matched_session = analyze(client, operator_headers, next_event)
    recommendation = matched_session["sop_recommendation"]
    assert recommendation["status"] == "matched"
    assert recommendation["sop"]["sop_id"] == sop_id
    assert recommendation["sop"]["is_verified"] is True


def test_confirm_and_cancel_have_distinct_database_effects(
    client, operator_headers, maintenance_headers, db_session,
):
    approved_event = create_event(client, operator_headers)
    approved_session = analyze(client, operator_headers, approved_event)
    approval_id = approved_session["approval"]["approval_id"]

    assert db_session.scalar(select(func.count()).select_from(ActionExecution).where(
        ActionExecution.approval_id == approval_id
    )) == 0
    forbidden = client.post(f"/api/v1/approvals/{approval_id}/confirm", json={},
                            headers=operator_headers)
    assert forbidden.status_code == 403

    confirmed = client.post(f"/api/v1/approvals/{approval_id}/confirm", json={
        "note": "Reviewed by maintenance in test.",
    }, headers=maintenance_headers)
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "confirmed"
    assert confirmed.json()["execution"]["status"] == "recorded"
    assert confirmed.json()["execution"]["result"]["physical_machine_controlled"] is False
    assert db_session.scalar(select(func.count()).select_from(ActionExecution).where(
        ActionExecution.approval_id == approval_id
    )) == 1

    repeated_confirm = client.post(f"/api/v1/approvals/{approval_id}/confirm", json={},
                                   headers=maintenance_headers)
    assert repeated_confirm.status_code == 200
    assert repeated_confirm.json()["execution"]["execution_id"] == confirmed.json()["execution"]["execution_id"]

    cancelled_event = create_event(client, operator_headers)
    cancelled_session = analyze(client, operator_headers, cancelled_event)
    cancelled_approval_id = cancelled_session["approval"]["approval_id"]
    before_cancel_count = db_session.scalar(select(func.count()).select_from(ActionExecution))
    cancelled = client.post(f"/api/v1/approvals/{cancelled_approval_id}/cancel", json={
        "note": "Cancelled in test.",
    }, headers=maintenance_headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["execution"] is None
    assert db_session.scalar(select(func.count()).select_from(ActionExecution)) == before_cancel_count
    assert db_session.scalar(select(func.count()).select_from(ActionExecution).where(
        ActionExecution.approval_id == cancelled_approval_id
    )) == 0

    timeline = client.get(f"/api/v1/agent/sessions/{cancelled_session['session_id']}/timeline",
                          headers=operator_headers).json()["timeline"]
    assert timeline[-1]["step"] == "action_cancelled"
    assert "No action execution record" in timeline[-1]["summary"]
    assert db_session.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.resource_id == cancelled_approval_id, AuditLog.action == "approval.cancelled"
    )) == 1


def test_recommendation_history_and_context_api(client, operator_headers):
    event = create_event(client, operator_headers, machine_id="MCH-HISTORY-TEST")
    session = analyze(client, operator_headers, event)
    recommendation = client.get(
        f"/api/v1/sop/recommendations/{event['incident_id']}", headers=operator_headers,
    )
    assert recommendation.status_code == 200
    assert recommendation.json()["session_id"] == session["session_id"]

    history = client.get(
        f"/api/v1/events?incident_id={event['incident_id']}", headers=operator_headers,
    )
    assert history.status_code == 200
    assert [item["event_id"] for item in history.json()["items"]] == [event["event_id"]]

    context = client.get(f"/api/v1/machines/{event['machine_id']}/context", headers=operator_headers)
    assert context.status_code == 200
    assert context.json()["available"] is False

    question = client.post(f"/api/v1/agent/sessions/{session['session_id']}/questions", json={
        "question": "Why is this sensor reading concerning?",
    }, headers=operator_headers)
    assert question.status_code == 200
    assert "Evidence:" in question.json()["answer"]
    messages = client.get(
        f"/api/v1/agent/sessions/{session['session_id']}/messages", headers=operator_headers,
    )
    assert [message["role"] for message in messages.json()["messages"]] == ["user", "assistant"]


def test_configured_llm_failure_is_visible_and_audited(client, operator_headers, db_session, monkeypatch):
    import agent_app.llm as llm

    monkeypatch.setattr(llm, "LLM_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setattr(llm, "LLM_API_KEY", "test-only")
    monkeypatch.setattr(llm, "LLM_MODEL", "test-only")
    event = create_event(client, operator_headers)
    response = client.post("/api/v1/agent/analyze", json={"event_id": event["event_id"]},
                           headers=operator_headers)
    assert response.status_code == 502
    assert "configured diagnosis provider failed" in response.json()["detail"].lower()
    assert db_session.scalar(select(func.count()).select_from(AgentSession).where(
        AgentSession.event_id == event["event_id"]
    )) == 0
    assert db_session.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.resource_id == event["event_id"], AuditLog.action == "agent.analysis_failed"
    )) == 1


def test_configured_llm_hypotheses_are_labeled_unconfirmed(client, operator_headers, monkeypatch):
    import json
    import agent_app.llm as llm

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            result = {
                "what_happened": "The vibration reading is above the supplied range.",
                "why_concerning": "The supplied value exceeds the expected maximum.",
                "potential_impact": "Persistent vibration may affect availability; impact is not established.",
                "possible_causes": ["A bearing or alignment condition may contribute."],
            }
            return {"choices": [{"message": {"content": json.dumps(result)}}]}

    class FakeAsyncClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, headers, json):
            assert url.endswith("/chat/completions")
            assert headers["Authorization"].startswith("Bearer ")
            assert "machine_id" not in json["messages"][1]["content"]
            return FakeResponse()

    monkeypatch.setattr(llm, "LLM_BASE_URL", "https://llm.example/v1")
    monkeypatch.setattr(llm, "LLM_API_KEY", "test-only")
    monkeypatch.setattr(llm, "LLM_MODEL", "test-model")
    monkeypatch.setattr(llm.httpx, "AsyncClient", FakeAsyncClient)

    event = create_event(client, operator_headers)
    session = analyze(client, operator_headers, event)
    diagnosis = session["diagnosis"]
    assert diagnosis["reasoning_engine"] == "configured_llm_with_evidence_rules"
    assert diagnosis["possible_causes"] == [{
        "hypothesis": "A bearing or alignment condition may contribute.",
        "basis": "Unconfirmed hypothesis generated from submitted event evidence; verify before relying on it.",
    }]
