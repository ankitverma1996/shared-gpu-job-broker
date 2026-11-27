"""Validated request and response shapes for the HTTP API."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class JobCreate(BaseModel):
    team: str = Field(min_length=1, max_length=100)
    gpus: Literal[1, 2, 4, 8]
    estimated_minutes: int = Field(gt=0, le=100_000)
    priority: Literal["low", "normal", "high"] = "normal"
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=255)


class JobResponse(BaseModel):
    id: str
    team: str
    gpus: int
    estimated_minutes: int
    actual_minutes: float | None
    priority: str
    status: str
    submitted_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    assigned_node_id: str | None
    idempotency_key: str | None
    failure_reason: str | None = None

    model_config = {"from_attributes": True}


class AdvanceRequest(BaseModel):
    seconds: float = Field(gt=0, le=31_536_000)
