from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

class TelemetryRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reading_id: str
    timestamp: datetime
    machine_id: str
    machine_type: str
    department: str
    production_line: str
    sensor_name: str
    sensor_unit: str
    sensor_value: float | str | None
    expected_min: float
    expected_max: float
    machine_status: Literal["NORMAL", "IDLE", "WARNING", "CRITICAL", "MAINTENANCE", "STOPPED"]
    data_quality: Literal["GOOD", "NOISY"]
    fault_mode: str | None = None

    @field_validator("timestamp")
    @classmethod
    def timestamp_must_include_timezone(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        return value

class ControlRequest(BaseModel):
    machine_id: str

class StartRequest(ControlRequest):
    seed: int | None = Field(default=None, ge=0, le=4294967295)

class FaultRequest(ControlRequest):
    fault_type: str

class NoiseRequest(ControlRequest):
    level: Literal["OFF", "LOW", "MEDIUM", "HIGH"]

class SpeedRequest(ControlRequest):
    speed: Literal["real_time", "2x", "5x", "10x"]


class ProductionModeRequest(ControlRequest):
    mode: Literal["nominal", "reduced_performance", "production_defects"]


class MaintenanceRequest(ControlRequest):
    enabled: bool


class MachineSelectionRequest(BaseModel):
    machine_ids: list[str] = Field(min_length=1, max_length=40)

    @field_validator("machine_ids")
    @classmethod
    def unique_machine_ids(cls, values):
        if len(values) != len(set(values)):
            raise ValueError("machine_ids must not contain duplicates")
        return values


class SamplingIntervalRequest(BaseModel):
    seconds: float = Field(ge=1, le=60)
