from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class MachineEvent(Base):
    __tablename__ = "machine_events"

    event_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    machine_id: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    incident_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    abnormality_type: Mapped[str] = mapped_column(String(160), nullable=False)
    severity: Mapped[str] = mapped_column(String(24), nullable=False)
    sensor_name: Mapped[str] = mapped_column(String(100), nullable=False)
    actual_value: Mapped[float] = mapped_column(Float, nullable=False)
    expected_min: Mapped[float] = mapped_column(Float, nullable=False)
    expected_max: Mapped[float] = mapped_column(Float, nullable=False)
    expected_range: Mapped[str] = mapped_column(String(100), nullable=False)
    prediction: Mapped[str] = mapped_column(String(80), nullable=False)
    machine_type: Mapped[str | None] = mapped_column(String(100))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    source: Mapped[str] = mapped_column(String(80), default="external", nullable=False)

    sessions: Mapped[list["AgentSession"]] = relationship(back_populates="event")


class MachineContext(Base):
    __tablename__ = "machine_context"

    machine_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    machine_type: Mapped[str | None] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    operating_conditions: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class AgentSession(Base):
    __tablename__ = "agent_sessions"

    session_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    event_id: Mapped[str] = mapped_column(ForeignKey("machine_events.event_id"), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="waiting_for_approval", nullable=False)
    created_by: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    event: Mapped[MachineEvent] = relationship(back_populates="sessions")
    steps: Mapped[list["AgentStep"]] = relationship(back_populates="session", cascade="all, delete-orphan")
    diagnosis: Mapped["DiagnosisRecord | None"] = relationship(back_populates="session", uselist=False, cascade="all, delete-orphan")
    recommendations: Mapped[list["SOPRecommendation"]] = relationship(back_populates="session", cascade="all, delete-orphan")
    approval: Mapped["ApprovalRequest | None"] = relationship(back_populates="session", uselist=False, cascade="all, delete-orphan")
    messages: Mapped[list["ConversationMessage"]] = relationship(back_populates="session", cascade="all, delete-orphan")


class AgentStep(Base):
    __tablename__ = "agent_steps"
    __table_args__ = (UniqueConstraint("session_id", "sequence", name="uq_agent_step_sequence"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("agent_sessions.session_id"), index=True, nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    step: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    session: Mapped[AgentSession] = relationship(back_populates="steps")


class DiagnosisRecord(Base):
    __tablename__ = "diagnosis_records"

    session_id: Mapped[str] = mapped_column(ForeignKey("agent_sessions.session_id"), primary_key=True)
    what_happened: Mapped[str] = mapped_column(Text, nullable=False)
    why_concerning: Mapped[str] = mapped_column(Text, nullable=False)
    possible_causes: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list, nullable=False)
    potential_impact: Mapped[str] = mapped_column(Text, nullable=False)
    inspection_steps: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    reasoning_engine: Mapped[str] = mapped_column(String(60), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    session: Mapped[AgentSession] = relationship(back_populates="diagnosis")


class SOPDocument(Base):
    __tablename__ = "sop_documents"

    sop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    machine_type: Mapped[str] = mapped_column(String(100), default="ANY", nullable=False)
    abnormality_category: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    problem_description: Mapped[str] = mapped_column(Text, nullable=False)
    safety_precautions: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    inspection_procedure: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    corrective_actions: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    escalation_conditions: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    verification_procedure: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    source_reference: Mapped[str] = mapped_column(String(500), nullable=False)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    verified_by: Mapped[str | None] = mapped_column(String(120))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    recommendations: Mapped[list["SOPRecommendation"]] = relationship(back_populates="sop")


class SOPRecommendation(Base):
    __tablename__ = "sop_recommendations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("agent_sessions.session_id"), index=True, nullable=False)
    sop_id: Mapped[str | None] = mapped_column(ForeignKey("sop_documents.sop_id"))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    session: Mapped[AgentSession] = relationship(back_populates="recommendations")
    sop: Mapped[SOPDocument | None] = relationship(back_populates="recommendations")


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"

    approval_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(ForeignKey("agent_sessions.session_id"), unique=True, nullable=False)
    action_type: Mapped[str] = mapped_column(String(80), nullable=False)
    proposed_action: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False, index=True)
    requested_by: Mapped[str] = mapped_column(String(24), nullable=False)
    decided_by: Mapped[str | None] = mapped_column(String(24))
    decision_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    session: Mapped[AgentSession] = relationship(back_populates="approval")
    execution: Mapped["ActionExecution | None"] = relationship(back_populates="approval", uselist=False)


class ActionExecution(Base):
    __tablename__ = "action_executions"

    execution_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    approval_id: Mapped[str] = mapped_column(ForeignKey("approval_requests.approval_id"), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    approval: Mapped[ApprovalRequest] = relationship(back_populates="execution")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_resource", "resource_type", "resource_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_role: Mapped[str] = mapped_column(String(24), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(60), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(100), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class ConversationMessage(Base):
    __tablename__ = "conversation_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("agent_sessions.session_id"), index=True, nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    session: Mapped[AgentSession] = relationship(back_populates="messages")
