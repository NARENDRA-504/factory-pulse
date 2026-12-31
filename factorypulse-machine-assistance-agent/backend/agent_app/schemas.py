import math
import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

Severity = Literal["Info", "Warning", "Critical"]


class EventIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    _expected_bounds: tuple[float, float] = PrivateAttr(default=(0.0, 0.0))

    event_id: str = Field(min_length=1, max_length=100)
    machine_id: str = Field(min_length=1, max_length=80)
    incident_id: str = Field(min_length=1, max_length=100)
    abnormality_type: str = Field(min_length=1, max_length=160)
    severity: Severity
    sensor_name: str = Field(min_length=1, max_length=100)
    actual_value: float
    expected_range: str = Field(min_length=3, max_length=100)
    prediction: str = Field(min_length=1, max_length=80)
    timestamp: datetime
    machine_type: str | None = Field(default=None, max_length=100)

    @field_validator("actual_value")
    @classmethod
    def finite_value(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("actual_value must be finite")
        return value

    @field_validator("timestamp")
    @classmethod
    def timezone_required(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        return value

    @model_validator(mode="after")
    def parse_expected_range(self) -> "EventIn":
        number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
        match = re.fullmatch(
            rf"\s*({number})\s*(?:\.\.|to|–|—|,|-(?=\s*[+-]?\d))\s*({number})\s*",
            self.expected_range,
            flags=re.IGNORECASE,
        )
        if match is None:
            raise ValueError("expected_range must contain exactly two numeric bounds")
        lower, upper = (float(bound) for bound in match.groups())
        if not math.isfinite(lower) or not math.isfinite(upper) or lower > upper:
            raise ValueError("expected_range must have finite bounds in ascending order")
        self._expected_bounds = (lower, upper)
        return self

    @property
    def expected_min(self) -> float:
        return self._expected_bounds[0]

    @property
    def expected_max(self) -> float:
        return self._expected_bounds[1]


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(min_length=1, max_length=100)


class QuestionRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    question: str = Field(min_length=1, max_length=2000)


class MachineContextIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    machine_type: str | None = Field(default=None, max_length=100)
    description: str = Field(default="", max_length=4000)
    operating_conditions: dict[str, str | float | int | bool | None] = Field(default_factory=dict)


class SOPIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    sop_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    machine_type: str = Field(default="ANY", min_length=1, max_length=100)
    abnormality_category: str = Field(min_length=1, max_length=60)
    problem_description: str = Field(min_length=1, max_length=4000)
    safety_precautions: list[str] = Field(min_length=1, max_length=20)
    inspection_procedure: list[str] = Field(min_length=1, max_length=40)
    corrective_actions: list[str] = Field(default_factory=list, max_length=40)
    escalation_conditions: list[str] = Field(min_length=1, max_length=30)
    verification_procedure: list[str] = Field(min_length=1, max_length=30)
    source_reference: str = Field(min_length=1, max_length=500)
    is_verified: bool = False


class SOPVerifyIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    source_reference: str = Field(min_length=1, max_length=500)


class ApprovalDecisionIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    note: str | None = Field(default=None, max_length=1000)
