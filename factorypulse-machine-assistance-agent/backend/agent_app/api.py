import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Annotated, Any

import httpx

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from sqlalchemy import text

from .db import get_session
from .diagnosis import diagnose
from .llm import rewrite_explanation
from .models import (
    ActionExecution, AgentSession, AgentStep, ApprovalRequest, AuditLog,
    ConversationMessage, DiagnosisRecord, MachineContext, MachineEvent,
    SOPDocument, SOPRecommendation, new_id, utc_now,
)
from .schemas import (
    ApprovalDecisionIn, AnalyzeRequest, EventIn, MachineContextIn, QuestionRequest,
    SOPIn, SOPVerifyIn,
)
from .security import AdminOnly, AnyAuthenticated, CanAnalyze, CanApprove, CanManage, Principal
from .llm import provider_state

router = APIRouter(prefix="/api/v1")
Db = Annotated[Session, Depends(get_session)]


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _event_dict(event: MachineEvent) -> dict[str, Any]:
    return {
        "event_id": event.event_id,
        "machine_id": event.machine_id,
        "incident_id": event.incident_id,
        "abnormality_type": event.abnormality_type,
        "severity": event.severity,
        "sensor_name": event.sensor_name,
        "actual_value": event.actual_value,
        "expected_range": event.expected_range,
        "prediction": event.prediction,
        "timestamp": _iso(event.timestamp),
        "machine_type": event.machine_type,
        "received_at": _iso(event.received_at),
    }


def _sop_dict(sop: SOPDocument) -> dict[str, Any]:
    return {
        "sop_id": sop.sop_id,
        "name": sop.name,
        "machine_type": sop.machine_type,
        "abnormality_category": sop.abnormality_category,
        "problem_description": sop.problem_description,
        "safety_precautions": sop.safety_precautions,
        "inspection_procedure": sop.inspection_procedure,
        "corrective_actions": sop.corrective_actions,
        "escalation_conditions": sop.escalation_conditions,
        "verification_procedure": sop.verification_procedure,
        "source_reference": sop.source_reference,
        "is_verified": sop.is_verified,
        "verified_by": sop.verified_by,
        "verified_at": _iso(sop.verified_at),
    }


def _audit(db: Session, actor: Principal, action: str, resource_type: str, resource_id: str, details: dict | None = None) -> None:
    db.add(AuditLog(
        actor_role=actor.role, action=action, resource_type=resource_type,
        resource_id=resource_id, details=details or {},
    ))


def _session_detail(db: Session, session_id: str) -> dict[str, Any]:
    record = db.scalar(
        select(AgentSession)
        .options(
            selectinload(AgentSession.event), selectinload(AgentSession.diagnosis),
            selectinload(AgentSession.recommendations).selectinload(SOPRecommendation.sop),
            selectinload(AgentSession.approval), selectinload(AgentSession.steps),
        )
        .where(AgentSession.session_id == session_id)
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Agent session not found.")
    rec = record.recommendations[0] if record.recommendations else None
    diagnosis = record.diagnosis
    approval = record.approval
    return {
        "session_id": record.session_id,
        "status": record.status,
        "created_at": _iso(record.created_at),
        "event": _event_dict(record.event),
        "diagnosis": None if diagnosis is None else {
            "what_happened": diagnosis.what_happened,
            "why_concerning": diagnosis.why_concerning,
            "possible_causes": diagnosis.possible_causes,
            "potential_impact": diagnosis.potential_impact,
            "inspection_steps": diagnosis.inspection_steps,
            "evidence": diagnosis.evidence,
            "reasoning_engine": diagnosis.reasoning_engine,
        },
        "sop_recommendation": None if rec is None else {
            "status": rec.status,
            "rationale": rec.rationale,
            "sop": _sop_dict(rec.sop) if rec.sop else None,
        },
        "approval": None if approval is None else {
            "approval_id": approval.approval_id,
            "action_type": approval.action_type,
            "proposed_action": approval.proposed_action,
            "status": approval.status,
            "decision_note": approval.decision_note,
            "created_at": _iso(approval.created_at),
            "decided_at": _iso(approval.decided_at),
        },
    }


@router.get("/health", tags=["Operations"])
def health(db: Db) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    return {"status": "ok", "service": "machine-assistance-agent", "reasoning_provider": provider_state()}


@router.post("/events", status_code=status.HTTP_201_CREATED, tags=["Events"])
def ingest_event(
    payload: EventIn,
    db: Db,
    actor: CanAnalyze,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, Any]:
    if idempotency_key and idempotency_key != payload.event_id:
        raise HTTPException(status_code=422, detail="Idempotency-Key, when supplied, must equal event_id.")
    if idempotency_key and (len(idempotency_key) > 160 or not re.fullmatch(r"[\w.:-]+", idempotency_key)):
        raise HTTPException(status_code=422, detail="Idempotency-Key must be 1–160 safe characters.")
    canonical = json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    existing = db.get(MachineEvent, payload.event_id)
    if existing is not None:
        if existing.payload_sha256 != digest:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="event_id already exists with a different payload.",
            )
        response.status_code = status.HTTP_200_OK
        return {"event": _event_dict(existing), "duplicate": True}
    timestamp = payload.timestamp.astimezone(timezone.utc)
    record = MachineEvent(
        event_id=payload.event_id, payload_sha256=digest, machine_id=payload.machine_id,
        incident_id=payload.incident_id, abnormality_type=payload.abnormality_type,
        severity=payload.severity, sensor_name=payload.sensor_name,
        actual_value=payload.actual_value, expected_min=payload.expected_min,
        expected_max=payload.expected_max, expected_range=payload.expected_range,
        prediction=payload.prediction, timestamp=timestamp, machine_type=payload.machine_type,
    )
    db.add(record)
    _audit(db, actor, "event.ingested", "machine_event", payload.event_id, {"duplicate": False})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.get(MachineEvent, payload.event_id)
        if existing and existing.payload_sha256 == digest:
            response.status_code = status.HTTP_200_OK
            return {"event": _event_dict(existing), "duplicate": True}
        raise HTTPException(status_code=409, detail="event_id already exists with a different payload.")
    db.refresh(record)
    return {"event": _event_dict(record), "duplicate": False}


@router.get("/events/{event_id}", tags=["Events"])
def get_event(event_id: str, db: Db, actor: AnyAuthenticated) -> dict[str, Any]:
    record = db.get(MachineEvent, event_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Machine event not found.")
    return {"event": _event_dict(record)}


@router.get("/events", tags=["Events"])
def list_events(
    db: Db, actor: AnyAuthenticated, incident_id: str | None = None, limit: int = 50,
) -> dict[str, Any]:
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 100.")
    statement = select(MachineEvent).order_by(MachineEvent.received_at.desc()).limit(limit)
    if incident_id:
        statement = statement.where(MachineEvent.incident_id == incident_id)
    return {"items": [_event_dict(item) for item in db.scalars(statement).all()]}


@router.put("/machines/{machine_id}/context", tags=["Machine context"])
def update_machine_context(
    machine_id: str, payload: MachineContextIn, db: Db, actor: CanManage,
) -> dict[str, Any]:
    context = db.get(MachineContext, machine_id)
    if context is None:
        context = MachineContext(machine_id=machine_id)
        db.add(context)
    context.machine_type = payload.machine_type
    context.description = payload.description
    context.operating_conditions = payload.operating_conditions
    _audit(db, actor, "machine_context.updated", "machine_context", machine_id)
    db.commit()
    return {"machine_id": machine_id, "machine_type": context.machine_type, "description": context.description,
            "operating_conditions": context.operating_conditions, "updated_at": _iso(context.updated_at)}


@router.get("/machines/{machine_id}/context", tags=["Machine context"])
def get_machine_context(machine_id: str, db: Db, actor: AnyAuthenticated) -> dict[str, Any]:
    context = db.get(MachineContext, machine_id)
    if context is None:
        return {"machine_id": machine_id, "available": False, "message": "No machine context is on file."}
    return {"machine_id": machine_id, "available": True, "machine_type": context.machine_type,
            "description": context.description, "operating_conditions": context.operating_conditions,
            "updated_at": _iso(context.updated_at)}


@router.post("/agent/analyze", status_code=status.HTTP_201_CREATED, tags=["Agent"])
async def analyze_event(
    payload: AnalyzeRequest, db: Db, actor: CanAnalyze,
) -> dict[str, Any]:
    event = db.get(MachineEvent, payload.event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Ingest the event before requesting analysis.")
    prior = db.scalar(select(AgentSession).where(AgentSession.event_id == event.event_id).order_by(AgentSession.created_at.desc()))
    if prior is not None:
        return _session_detail(db, prior.session_id)
    context = db.get(MachineContext, event.machine_id)
    context_data = None
    if context is not None:
        context_data = {
            "machine_type": context.machine_type or event.machine_type,
            "description": context.description,
            "operating_conditions": context.operating_conditions,
        }
    else:
        context_data = {"machine_type": event.machine_type, "description": "", "operating_conditions": {}}
    diagnosis = diagnose(event, context_data if context and (context.description or context.machine_type or context.operating_conditions) else None)
    try:
        diagnosis = await rewrite_explanation(event, diagnosis)
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, RuntimeError) as exc:
        _audit(db, actor, "agent.analysis_failed", "machine_event", event.event_id,
               {"reason": "configured_reasoning_provider_error", "error_type": type(exc).__name__})
        db.commit()
        raise HTTPException(status_code=502, detail="The configured diagnosis provider failed or returned invalid output.") from exc
    session = AgentSession(session_id=new_id(), event_id=event.event_id, created_by=actor.role)
    db.add(session)
    db.flush()
    steps = [
        ("event_received", "completed", "Event record loaded for analysis.", [{"field": "event_id", "value": event.event_id}]),
        ("event_validated", "completed", "Payload passed schema and range validation.", [{"field": "timestamp", "value": _iso(event.timestamp)}]),
        ("machine_context_retrieved", "completed", "Machine context retrieved." if diagnosis["context_available"] else "No additional machine context is on file; only event payload evidence is used.", [{"field": "machine_id", "value": event.machine_id}, {"field": "context_available", "value": diagnosis["context_available"]}]),
        ("abnormality_analyzed", "completed", "Generated an evidence-linked summary and possible causes; no cause is confirmed.", diagnosis["evidence"]),
    ]
    category = diagnosis["category"]
    machine_type = (context.machine_type if context and context.machine_type else event.machine_type or "ANY").casefold()
    sop = db.scalar(
        select(SOPDocument).where(
            SOPDocument.is_verified.is_(True),
            func.lower(SOPDocument.abnormality_category).in_([category, "any"]),
            func.lower(SOPDocument.machine_type).in_([machine_type, "any"]),
        ).order_by(SOPDocument.name)
    )
    steps.append((
        "sop_retrieved", "completed",
        "A verified matching SOP was retrieved." if sop else "No verified SOP matches this machine type and abnormality.",
        [{"field": "category", "value": category}, {"field": "verified_sop_found", "value": bool(sop)}],
    ))
    rationale = (
        "Matched verified, approved knowledge-base content to the machine type and abnormality category."
        if sop else "No verified SOP is available for this event. Escalate to maintenance; do not use unverified procedures."
    )
    db.add(SOPRecommendation(
        session_id=session.session_id, sop_id=sop.sop_id if sop else None,
        status="matched" if sop else "no_verified_sop", rationale=rationale,
    ))
    db.add(DiagnosisRecord(
        session_id=session.session_id, what_happened=diagnosis["what_happened"],
        why_concerning=diagnosis["why_concerning"], possible_causes=diagnosis["possible_causes"],
        potential_impact=diagnosis["potential_impact"], inspection_steps=diagnosis["inspection_steps"],
        evidence=diagnosis["evidence"], reasoning_engine=diagnosis["reasoning_engine"],
    ))
    steps.extend([
        ("recommendation_generated", "completed", "Diagnosis and SOP availability are ready for operator review.", []),
        ("human_approval", "waiting_for_approval", "A maintenance escalation record is proposed; it will not be recorded until explicitly confirmed.", []),
    ])
    for sequence, (name, state, summary, evidence) in enumerate(steps, start=1):
        db.add(AgentStep(session_id=session.session_id, sequence=sequence, step=name, status=state, summary=summary, evidence=evidence))
    approval = ApprovalRequest(
        approval_id=new_id(), session_id=session.session_id,
        action_type="record_maintenance_escalation",
        proposed_action="Record a maintenance escalation request in this standalone agent database. This does not create an external work order or control machinery.",
        requested_by=actor.role,
    )
    db.add(approval)
    _audit(db, actor, "agent.analysis_completed", "agent_session", session.session_id,
           {"event_id": event.event_id, "verified_sop_found": bool(sop), "approval_required": True})
    db.commit()
    return _session_detail(db, session.session_id)


@router.get("/agent/sessions/{session_id}", tags=["Agent"])
def get_agent_session(session_id: str, db: Db, actor: AnyAuthenticated) -> dict[str, Any]:
    return _session_detail(db, session_id)


@router.get("/agent/sessions/{session_id}/timeline", tags=["Agent"])
def get_timeline(session_id: str, db: Db, actor: AnyAuthenticated) -> dict[str, Any]:
    if db.get(AgentSession, session_id) is None:
        raise HTTPException(status_code=404, detail="Agent session not found.")
    steps = db.scalars(select(AgentStep).where(AgentStep.session_id == session_id).order_by(AgentStep.sequence)).all()
    return {"session_id": session_id, "timeline": [
        {"sequence": step.sequence, "step": step.step, "status": step.status,
         "summary": step.summary, "evidence": step.evidence, "created_at": _iso(step.created_at)}
        for step in steps
    ]}


@router.get("/sop/recommendations/{incident_id}", tags=["SOP"])
def get_sop_recommendation(incident_id: str, db: Db, actor: AnyAuthenticated) -> dict[str, Any]:
    session = db.scalar(
        select(AgentSession).join(MachineEvent).where(MachineEvent.incident_id == incident_id)
        .order_by(AgentSession.created_at.desc())
    )
    if session is None:
        raise HTTPException(status_code=404, detail="No analyzed event exists for this incident.")
    details = _session_detail(db, session.session_id)
    return {"incident_id": incident_id, "session_id": session.session_id,
            "recommendation": details["sop_recommendation"]}


@router.get("/sop", tags=["SOP"])
def list_sops(db: Db, actor: AnyAuthenticated, verified_only: bool = True) -> dict[str, Any]:
    statement = select(SOPDocument).order_by(SOPDocument.name)
    if verified_only:
        statement = statement.where(SOPDocument.is_verified.is_(True))
    return {"items": [_sop_dict(item) for item in db.scalars(statement).all()]}


@router.post("/sop", status_code=status.HTTP_201_CREATED, tags=["SOP"])
def create_sop(payload: SOPIn, db: Db, actor: AdminOnly) -> dict[str, Any]:
    if payload.is_verified:
        raise HTTPException(status_code=422, detail="New SOP documents must remain unverified until separately reviewed.")
    record = SOPDocument(**payload.model_dump(exclude={"is_verified"}), is_verified=False)
    db.add(record)
    _audit(db, actor, "sop.created_unverified", "sop_document", record.sop_id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="sop_id already exists.")
    return _sop_dict(record)


@router.post("/sop/{sop_id}/verify", tags=["SOP"])
def verify_sop(sop_id: str, payload: SOPVerifyIn, db: Db, actor: AdminOnly) -> dict[str, Any]:
    record = db.get(SOPDocument, sop_id)
    if record is None:
        raise HTTPException(status_code=404, detail="SOP document not found.")
    record.source_reference = payload.source_reference
    record.is_verified = True
    record.verified_by = "admin"
    record.verified_at = utc_now()
    _audit(db, actor, "sop.verified", "sop_document", sop_id, {"source_reference": payload.source_reference})
    db.commit()
    return _sop_dict(record)


@router.post("/agent/sessions/{session_id}/questions", tags=["Conversation"])
def ask_question(
    session_id: str, payload: QuestionRequest, db: Db, actor: AnyAuthenticated,
) -> dict[str, Any]:
    session = db.scalar(
        select(AgentSession).options(selectinload(AgentSession.event), selectinload(AgentSession.diagnosis),
                                     selectinload(AgentSession.recommendations).selectinload(SOPRecommendation.sop))
        .where(AgentSession.session_id == session_id)
    )
    if session is None:
        raise HTTPException(status_code=404, detail="Agent session not found.")
    question = payload.question
    if session.diagnosis is None:
        answer = "Diagnosis is not available for this session. Request analysis first."
    elif re.search(r"\b(sop|procedure|steps)\b", question, re.I):
        recommendation = session.recommendations[0] if session.recommendations else None
        answer = (
            f"Verified SOP: {recommendation.sop.name}. Follow its displayed safety precautions and steps."
            if recommendation and recommendation.sop and recommendation.sop.is_verified
            else "No verified SOP is available for this event. Escalate to maintenance and use only site-approved procedures."
        )
    elif re.search(r"\b(sensor|reading|value|range|evidence)\b", question, re.I):
        answer = session.diagnosis.why_concerning + " Evidence: " + json.dumps(session.diagnosis.evidence, ensure_ascii=False)
    else:
        answer = (
            session.diagnosis.what_happened + " " + session.diagnosis.why_concerning + " "
            "Possible causes are unconfirmed hypotheses. " + session.diagnosis.potential_impact
        )
    db.add(ConversationMessage(session_id=session_id, role="user", content=question))
    reply = ConversationMessage(session_id=session_id, role="assistant", content=answer)
    db.add(reply)
    _audit(db, actor, "conversation.question_answered", "agent_session", session_id, {"message_count": 2})
    db.commit()
    return {"session_id": session_id, "answer": answer, "created_at": _iso(reply.created_at)}


@router.get("/agent/sessions/{session_id}/messages", tags=["Conversation"])
def get_messages(session_id: str, db: Db, actor: AnyAuthenticated) -> dict[str, Any]:
    if db.get(AgentSession, session_id) is None:
        raise HTTPException(status_code=404, detail="Agent session not found.")
    messages = db.scalars(select(ConversationMessage).where(
        ConversationMessage.session_id == session_id
    ).order_by(ConversationMessage.id)).all()
    return {"session_id": session_id, "messages": [
        {"role": item.role, "content": item.content, "created_at": _iso(item.created_at)} for item in messages
    ]}


@router.get("/approvals/{approval_id}", tags=["Approvals"])
def get_approval(approval_id: str, db: Db, actor: AnyAuthenticated) -> dict[str, Any]:
    approval = db.get(ApprovalRequest, approval_id)
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval request not found.")
    return {
        "approval_id": approval.approval_id, "session_id": approval.session_id,
        "action_type": approval.action_type, "proposed_action": approval.proposed_action,
        "status": approval.status, "decision_note": approval.decision_note,
        "decided_at": _iso(approval.decided_at),
    }


def _decide_approval(approval_id: str, payload: ApprovalDecisionIn, db: Session, actor: Principal, confirm: bool) -> dict[str, Any]:
    approval = db.scalar(select(ApprovalRequest).where(ApprovalRequest.approval_id == approval_id))
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval request not found.")
    target_status = "confirmed" if confirm else "cancelled"
    if approval.status == target_status:
        return {
            "approval_id": approval.approval_id, "status": approval.status,
            "execution": None if approval.execution is None else {
                "execution_id": approval.execution.execution_id, "status": approval.execution.status,
                "result": approval.execution.result,
            },
        }
    if approval.status != "pending":
        raise HTTPException(status_code=409, detail=f"Approval is already {approval.status}.")
    decided_at = utc_now()
    changed = db.execute(
        update(ApprovalRequest)
        .where(ApprovalRequest.approval_id == approval_id, ApprovalRequest.status == "pending")
        .values(status=target_status, decided_by=actor.role, decision_note=payload.note, decided_at=decided_at)
        .execution_options(synchronize_session="fetch")
    )
    if changed.rowcount != 1:
        db.rollback()
        current = db.get(ApprovalRequest, approval_id)
        if current is not None and current.status == target_status:
            return _decide_approval(approval_id, payload, db, actor, confirm)
        raise HTTPException(status_code=409, detail="Approval was decided by another reviewer.")
    execution_data = None
    if confirm:
        execution = ActionExecution(
            execution_id=new_id(), approval_id=approval.approval_id, status="recorded",
            result={
                "recorded_in_standalone_agent_database": True,
                "external_work_order_created": False,
                "physical_machine_controlled": False,
                "note": "Confirmation records the approved maintenance escalation in this agent only.",
            },
        )
        db.add(execution)
        execution_data = {"execution_id": execution.execution_id, "status": execution.status, "result": execution.result}
    session = db.get(AgentSession, approval.session_id)
    if session is not None:
        session.status = target_status
        step_name = "action_confirmed" if confirm else "action_cancelled"
        last_sequence = db.scalar(select(AgentStep.sequence).where(
            AgentStep.session_id == session.session_id
        ).order_by(AgentStep.sequence.desc())) or 0
        db.add(AgentStep(
            session_id=session.session_id, sequence=last_sequence + 1, step=step_name,
            status="completed", summary=(
                "Human approval recorded; the maintenance escalation was written only to this standalone agent database."
                if confirm else "Human cancelled the proposed action. No action execution record was created."
            ), evidence=[],
        ))
    _audit(db, actor, "approval.confirmed" if confirm else "approval.cancelled",
           "approval_request", approval.approval_id, {"note_supplied": bool(payload.note)})
    db.commit()
    return {"approval_id": approval.approval_id, "status": approval.status, "execution": execution_data}


@router.post("/approvals/{approval_id}/confirm", tags=["Approvals"])
def confirm_approval(approval_id: str, payload: ApprovalDecisionIn, db: Db, actor: CanApprove) -> dict[str, Any]:
    return _decide_approval(approval_id, payload, db, actor, True)


@router.post("/approvals/{approval_id}/cancel", tags=["Approvals"])
def cancel_approval(approval_id: str, payload: ApprovalDecisionIn, db: Db, actor: CanApprove) -> dict[str, Any]:
    return _decide_approval(approval_id, payload, db, actor, False)


@router.get("/agent/sessions/{session_id}/executions", tags=["Approvals"])
def list_executions(session_id: str, db: Db, actor: AnyAuthenticated) -> dict[str, Any]:
    if db.get(AgentSession, session_id) is None:
        raise HTTPException(status_code=404, detail="Agent session not found.")
    items = db.scalars(
        select(ActionExecution).join(ApprovalRequest).where(ApprovalRequest.session_id == session_id)
    ).all()
    return {"session_id": session_id, "executions": [
        {"execution_id": item.execution_id, "approval_id": item.approval_id,
         "status": item.status, "result": item.result, "executed_at": _iso(item.executed_at)}
        for item in items
    ]}
