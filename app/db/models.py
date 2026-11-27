"""Relational records for jobs, nodes, lifecycle events and billing."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class Job(Base):
    """A submitted GPU workload and its current lifecycle state."""

    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    team: Mapped[str] = mapped_column(String, index=True)
    gpus: Mapped[int] = mapped_column(Integer)
    estimated_minutes: Mapped[int] = mapped_column(Integer)
    actual_minutes: Mapped[float | None] = mapped_column(Float, nullable=True)
    priority: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, index=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    assigned_node_id: Mapped[str | None] = mapped_column(ForeignKey("nodes.id"), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String, unique=True, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class Node(Base):
    """Simulated machine and its team reservation."""

    __tablename__ = "nodes"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    node_type: Mapped[str] = mapped_column(String)
    gpus: Mapped[int] = mapped_column(Integer)
    hourly_price: Mapped[float] = mapped_column(Float)
    interruptible: Mapped[bool] = mapped_column(Boolean, default=False)
    state: Mapped[str] = mapped_column(String, index=True)
    team: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    terminated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reclaim_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_idle_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    launch_failed: Mapped[bool] = mapped_column(Boolean, default=False)


class Assignment(Base):
    """Historical job-to-node placement."""

    __tablename__ = "assignments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), index=True)
    node_id: Mapped[str] = mapped_column(ForeignKey("nodes.id"), index=True)
    team: Mapped[str] = mapped_column(String)
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LifecycleEvent(Base):
    """Append-only job or node transition history."""

    __tablename__ = "lifecycle_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String, index=True)
    entity_id: Mapped[str] = mapped_column(String, index=True)
    old_state: Mapped[str | None] = mapped_column(String, nullable=True)
    new_state: Mapped[str] = mapped_column(String)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)


class BillingInterval(Base):
    """A unique node billing interval, preventing duplicate ledger entries."""

    __tablename__ = "billing_intervals"
    __table_args__ = (UniqueConstraint("node_id", "period_start", "period_end"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    node_id: Mapped[str] = mapped_column(ForeignKey("nodes.id"), index=True)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    billed_seconds: Mapped[float] = mapped_column(Float)
    amount: Mapped[float] = mapped_column(Float)
    idle_seconds: Mapped[float] = mapped_column(Float, default=0)
    team: Mapped[str | None] = mapped_column(String, nullable=True)


class SimulationState(Base):
    """Singleton persistence for the clock and deterministic provider state."""

    __tablename__ = "simulation_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    current_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    random_seed: Mapped[int] = mapped_column(Integer)
    random_state: Mapped[str] = mapped_column(Text)
    next_capacity_failure: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    team_cursor: Mapped[str | None] = mapped_column(String, nullable=True)
    pending_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
