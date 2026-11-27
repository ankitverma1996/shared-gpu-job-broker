"""Simulation engine coordinating jobs, provider nodes, scheduling and costs."""

import json
import random
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import SimClock
from app.db.models import Assignment, BillingInterval, Job, LifecycleEvent, Node, SimulationState
from app.services.provider import NODE_TYPES, CapacityUnavailable, FakeProvider

PRIORITY_RANK = {"high": 0, "normal": 1, "low": 2}


def aware(value: datetime) -> datetime:
    """SQLite may return naive datetimes; interpret those stored values as UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Broker:
    """Transactional job broker over a deterministic simulated provider."""

    def __init__(
        self,
        session: Session,
        seed: int = 17,
        idle_timeout_seconds: int = 600,
        interruptible: bool = False,
        policy: str = "fair",
    ):
        self.db = session
        self.idle_timeout_seconds = idle_timeout_seconds
        self.interruptible = interruptible
        self.policy = policy
        state = self.db.get(SimulationState, 1)
        if state:
            self.clock = SimClock(aware(state.current_time))
            self.rng = random.Random(seed)
            try:
                self.rng.setstate(_tuple_tree(json.loads(state.random_state)))
            except (ValueError, TypeError, json.JSONDecodeError):
                self.rng.seed(state.random_seed)
        else:
            self.clock = SimClock()
            self.rng = random.Random(seed)
            state = SimulationState(
                id=1,
                current_time=self.clock.current,
                random_seed=seed,
                random_state=json.dumps(self.rng.getstate()),
            )
            self.db.add(state)
            self.db.flush()
        self.state = state
        self.provider = FakeProvider(
            self.db, self.rng, lambda: self.clock.current, interruptible, self.state
        )

    def _persist_clock(self) -> None:
        self.state.current_time = self.clock.current
        self.state.random_state = json.dumps(self.rng.getstate())
        self.db.flush()

    def _event(
        self, kind: str, entity_id: str, old: str | None, new: str, detail: str | None = None
    ) -> None:
        self.db.add(
            LifecycleEvent(
                entity_type=kind,
                entity_id=entity_id,
                old_state=old,
                new_state=new,
                at=self.clock.current,
                detail=detail,
            )
        )

    def _transition(self, job: Job, state: str, detail: str | None = None) -> None:
        old = job.status
        job.status = state
        self._event("job", job.id, old, state, detail)

    def submit(
        self,
        *,
        team: str,
        gpus: int,
        estimated_minutes: int,
        priority: str,
        idempotency_key: str | None = None,
        submitted_at: datetime | None = None,
        actual_minutes: float | None = None,
        outcome: str | None = None,
    ) -> Job:
        """Create a queued job, returning an existing row for a repeated key."""
        if idempotency_key:
            found = self.db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
            if found:
                return found
        if gpus not in {1, 2, 4, 8}:
            raise ValueError("gpus must be one of 1, 2, 4, or 8")
        if estimated_minutes <= 0 or not team.strip() or priority not in PRIORITY_RANK:
            raise ValueError("team, estimated_minutes, or priority is invalid")
        if submitted_at is not None:
            submitted_at = aware(submitted_at)
            if submitted_at < self.clock.current:
                raise ValueError("submitted_at cannot precede the simulation clock")
            self.advance_to(submitted_at)
        job = Job(
            id=str(uuid.UUID(int=self.rng.getrandbits(128))),
            team=team.strip(),
            gpus=gpus,
            estimated_minutes=estimated_minutes,
            actual_minutes=actual_minutes,
            priority=priority,
            status="QUEUED",
            submitted_at=self.clock.current,
            idempotency_key=idempotency_key,
            outcome=outcome,
        )
        self.db.add(job)
        self.db.flush()
        self._event("job", job.id, None, "QUEUED")
        self.schedule()
        self._persist_clock()
        return job

    def cancel(self, job_id: str) -> Job:
        """Cancel queued or running work without preempting unrelated jobs."""
        job = self.db.get(Job, job_id)
        if not job:
            raise KeyError(job_id)
        if job.status not in {"QUEUED", "RUNNING"}:
            raise ValueError("only queued or running jobs can be cancelled")
        if job.status == "RUNNING" and job.started_at:
            job.actual_minutes = max(
                0, (self.clock.current - aware(job.started_at)).total_seconds() / 60
            )
        job.completed_at = self.clock.current
        assignment = self._assignment(job)
        if assignment:
            assignment.released_at = self.clock.current
        job.assigned_node_id = None
        self._transition(job, "CANCELLED")
        self._mark_idle_nodes()
        self.schedule()
        self._persist_clock()
        return job

    def _assignment(self, job: Job) -> Assignment | None:
        return self.db.scalar(
            select(Assignment).where(Assignment.job_id == job.id, Assignment.released_at.is_(None))
        )

    def _active_jobs(self, node: Node) -> list[Job]:
        return list(
            self.db.scalars(
                select(Job).where(
                    Job.assigned_node_id == node.id, Job.status.in_(["QUEUED", "RUNNING"])
                )
            ).all()
        )

    def _reserved_gpus(self, node: Node) -> int:
        return sum(job.gpus for job in self._active_jobs(node))

    def _transition_node(
        self, node: Node, state: str, detail: str | None = None, old_state: str | None = None
    ) -> None:
        old = old_state if old_state is not None else node.state
        node.state = state
        self._event("node", node.id, old, state, detail)

    def _choose_node_type(self, gpus: int) -> str:
        return min(
            (kind for kind, (capacity, _) in NODE_TYPES.items() if capacity >= gpus),
            key=lambda kind: (NODE_TYPES[kind][1], NODE_TYPES[kind][0]),
        )

    def _priority_key(self, job: Job) -> tuple[int, datetime, str]:
        """Age queued work by one priority level for each 15 simulated minutes."""
        wait_minutes = max(0, (self.clock.current - aware(job.submitted_at)).total_seconds() // 60)
        age_levels = int(wait_minutes // 15)
        rank = max(0, PRIORITY_RANK[job.priority] - age_levels)
        return rank, aware(job.submitted_at), job.id

    def _fair_queue(self, jobs: list[Job]) -> list[Job]:
        """Interleave per-team priority queues, starting after the persisted team cursor."""
        grouped: dict[str, list[Job]] = {}
        for job in jobs:
            grouped.setdefault(job.team, []).append(job)
        teams = sorted(grouped)
        cursor = self.state.team_cursor
        first = next(
            (index for index, team in enumerate(teams) if cursor is None or team > cursor), 0
        )
        teams = teams[first:] + teams[:first]
        for team in teams:
            grouped[team].sort(key=self._priority_key)
        ordered = []
        for offset in range(max((len(grouped[team]) for team in teams), default=0)):
            ordered.extend(grouped[team][offset] for team in teams if offset < len(grouped[team]))
        return ordered

    def schedule(self) -> None:
        """Schedule with feasible-job skipping; retain the original algorithm as baseline."""
        if self.policy == "baseline":
            self._schedule_baseline()
        else:
            self._schedule_fair_or_fifo()

    def _schedule_baseline(self) -> None:
        """Original single-head dispatch loop, retained for apples-to-apples replay."""
        self._start_ready_assignments()
        while True:
            queued = list(
                self.db.scalars(
                    select(Job).where(Job.status == "QUEUED").order_by(Job.submitted_at, Job.id)
                ).all()
            )
            unassigned = [job for job in queued if not job.assigned_node_id]
            if not unassigned:
                break
            job = self._next_job(unassigned)
            nodes = self.provider.list_nodes()
            compatible = [
                n
                for n in nodes
                if n.state in {"STARTING", "READY"}
                and n.team == job.team
                and n.gpus - self._reserved_gpus(n) >= job.gpus
            ]
            if compatible:
                node = min(compatible, key=lambda n: (n.gpus, n.hourly_price, n.id))
                self._assign(job, node)
                if node.state == "READY":
                    self._start_ready_assignments(node)
                continue
            if (
                self.state.pending_retry_at
                and aware(self.state.pending_retry_at) > self.clock.current
            ):
                break
            alive = [n for n in nodes if n.state in {"STARTING", "READY", "TERMINATING"}]
            reserved_same_team = [
                n
                for n in alive
                if n.team == job.team and n.state in {"STARTING", "READY"} and n.gpus >= job.gpus
            ]
            # Don't launch duplicates when an existing node is still starting or the
            # workload is assigned but waiting for a compatible capacity slot.
            if reserved_same_team:
                break
            kind = self._choose_node_type(job.gpus)
            try:
                node = self.provider.launch_node(kind, job.team)
                self.db.flush()
                self._event("node", node.id, None, "STARTING", f"launch requested for {job.team}")
                self.state.pending_retry_at = None
                self._assign(job, node)
                break
            except CapacityUnavailable:
                self.state.pending_retry_at = self.clock.current + timedelta(seconds=60)
                break
        self._start_ready_assignments()
        self._persist_clock()

    def _schedule_fair_or_fifo(self) -> None:
        """Dispatch round-robin teams or FIFO jobs without blocking feasible work."""
        self._start_ready_assignments()
        queued = list(self.db.scalars(select(Job).where(Job.status == "QUEUED")).all())
        unassigned = [job for job in queued if not job.assigned_node_id]
        if not unassigned:
            self._persist_clock()
            return
        if self.policy == "fifo":
            ordered = sorted(unassigned, key=lambda job: (aware(job.submitted_at), job.id))
        else:
            ordered = self._fair_queue(unassigned)

        nodes = self.provider.list_nodes()
        active_gpus: dict[str, int] = {}
        reservations = self.db.execute(
            select(Job.assigned_node_id, Job.gpus).where(
                Job.status.in_(["QUEUED", "RUNNING"]), Job.assigned_node_id.is_not(None)
            )
        )
        for node_id, gpus in reservations:
            active_gpus[node_id] = active_gpus.get(node_id, 0) + gpus
        alive_count = sum(node.state in {"STARTING", "READY", "TERMINATING"} for node in nodes)
        retry_blocked = bool(
            self.state.pending_retry_at and aware(self.state.pending_retry_at) > self.clock.current
        )

        for job in ordered:
            compatible = [
                node
                for node in nodes
                if node.state in {"STARTING", "READY"}
                and node.team == job.team
                and node.gpus - active_gpus.get(node.id, 0) >= job.gpus
            ]
            if compatible:
                node = min(compatible, key=lambda item: (item.gpus, item.hourly_price, item.id))
                self._assign(job, node)
                active_gpus[node.id] = active_gpus.get(node.id, 0) + job.gpus
                self.state.team_cursor = job.team
                continue
            if retry_blocked or alive_count >= 10:
                continue
            try:
                node = self.provider.launch_node(self._choose_node_type(job.gpus), job.team)
            except CapacityUnavailable:
                # Back off once for the pending demand; still scan existing capacity.
                self.state.pending_retry_at = self.clock.current + timedelta(seconds=60)
                retry_blocked = True
                continue
            self.db.flush()
            self._event("node", node.id, None, "STARTING", f"launch requested for {job.team}")
            self.state.pending_retry_at = None
            self._assign(job, node)
            nodes.append(node)
            active_gpus[node.id] = job.gpus
            alive_count += 1
            self.state.team_cursor = job.team

        self._start_ready_assignments()
        self._persist_clock()

    def _next_job(self, jobs: list[Job]) -> Job:
        if self.policy == "fifo":
            return min(jobs, key=lambda j: (aware(j.submitted_at), j.id))
        teams = sorted({j.team for j in jobs})
        cursor = self.state.team_cursor
        team = next((name for name in teams if cursor is None or name > cursor), teams[0])
        self.state.team_cursor = team
        return min(
            (j for j in jobs if j.team == team),
            key=lambda j: (PRIORITY_RANK[j.priority], aware(j.submitted_at), j.id),
        )

    def _assign(self, job: Job, node: Node) -> None:
        job.assigned_node_id = node.id
        if node.last_idle_at is None:
            node.last_idle_at = self.clock.current
        self.db.add(
            Assignment(
                job_id=job.id, node_id=node.id, team=job.team, assigned_at=self.clock.current
            )
        )

    def _start_ready_assignments(self, only: Node | None = None) -> None:
        nodes = [only] if only else self.provider.list_nodes()
        for node in nodes:
            if node is None or node.state != "READY":
                continue
            running_gpus = sum(j.gpus for j in self._active_jobs(node) if j.status == "RUNNING")
            waiting = [j for j in self._active_jobs(node) if j.status == "QUEUED"]
            if self.policy == "fair":
                waiting.sort(key=self._priority_key)
            elif self.policy == "fifo":
                waiting.sort(key=lambda job: (aware(job.submitted_at), job.id))
            else:
                waiting.sort(
                    key=lambda job: (PRIORITY_RANK[job.priority], aware(job.submitted_at), job.id)
                )
            for job in waiting:
                if running_gpus + job.gpus > node.gpus:
                    continue
                job.started_at = self.clock.current
                self._transition(job, "RUNNING")
                running_gpus += job.gpus
            if self._active_jobs(node):
                node.last_idle_at = None

    def _mark_idle_nodes(self) -> None:
        for node in self.provider.list_nodes():
            if (
                node.state in {"READY", "STARTING"}
                and not self._active_jobs(node)
                and node.last_idle_at is None
            ):
                node.last_idle_at = self.clock.current

    def _finish_job(self, job: Job) -> None:
        if job.status != "RUNNING" or not job.started_at:
            return
        elapsed = (self.clock.current - aware(job.started_at)).total_seconds() / 60
        runtime_minutes = (
            job.actual_minutes if job.actual_minutes is not None else job.estimated_minutes
        )
        if elapsed + 1e-6 < runtime_minutes:
            return
        job.actual_minutes = elapsed
        job.completed_at = self.clock.current
        assignment = self._assignment(job)
        if assignment:
            assignment.released_at = self.clock.current
        job.assigned_node_id = None
        final = job.outcome.upper() if job.outcome in {"failed", "cancelled"} else "SUCCEEDED"
        self._transition(job, final)
        self._mark_idle_nodes()

    def _next_event_time(self, target: datetime) -> datetime:
        events = [target]
        for node in self.provider.list_nodes():
            if node.state == "STARTING":
                if node.ready_at:
                    events.append(aware(node.ready_at))
                if node.failed_at:
                    events.append(aware(node.failed_at))
            if node.reclaim_at and node.interruptible and node.state == "READY":
                events.append(aware(node.reclaim_at))
            if node.state == "TERMINATING" and node.failed_at:
                events.append(aware(node.failed_at))
            if node.last_idle_at and node.state == "READY" and not self._active_jobs(node):
                events.append(
                    aware(node.last_idle_at) + timedelta(seconds=self.idle_timeout_seconds + 1)
                )
        for job in self.db.scalars(select(Job).where(Job.status == "RUNNING")).all():
            if job.started_at:
                runtime_minutes = (
                    job.actual_minutes if job.actual_minutes is not None else job.estimated_minutes
                )
                events.append(aware(job.started_at) + timedelta(minutes=runtime_minutes))
        if self.state.pending_retry_at:
            events.append(aware(self.state.pending_retry_at))
        future = [event for event in events if event > self.clock.current]
        return min(future) if future else target

    def _process_provider_events(self) -> None:
        old_states = {n.id: n.state for n in self.provider.list_nodes()}
        changed = self.provider.process_time_events(self.clock.current)
        for node in changed:
            if node.state == "READY":
                self._transition_node(node, "READY", old_state=old_states[node.id])
            elif node.state == "FAILED":
                self._transition_node(
                    node,
                    "FAILED",
                    "readiness failed after 15 simulated minutes",
                    old_state=old_states[node.id],
                )
                for job in self._active_jobs(node):
                    assignment = self._assignment(job)
                    if assignment:
                        assignment.released_at = self.clock.current
                    job.assigned_node_id = None
                self._record_billing(node)
            elif node.state == "TERMINATING":
                self._transition_node(
                    node,
                    "TERMINATING",
                    "reclamation notice; termination in 2 minutes",
                    old_state=old_states[node.id],
                )
                node.failed_at = self.clock.current + timedelta(minutes=2)
        for node in self.provider.list_nodes():
            if (
                node.state == "TERMINATING"
                and node.failed_at
                and aware(node.failed_at) <= self.clock.current
            ):
                for job in self._active_jobs(node):
                    if job.status == "RUNNING":
                        job.completed_at = self.clock.current
                        job.failure_reason = "interrupted by provider reclamation"
                        job.actual_minutes = (
                            self.clock.current - aware(job.started_at)
                        ).total_seconds() / 60
                        job.assigned_node_id = None
                        self._transition(job, "FAILED", job.failure_reason)
                    else:
                        job.assigned_node_id = None
                    assignment = self._assignment(job)
                    if assignment:
                        assignment.released_at = self.clock.current
                node.terminated_at = self.clock.current
                self._transition_node(node, "TERMINATED", "provider reclaimed node")
                self._record_billing(node)

    def advance_to(self, target: datetime) -> None:
        """Advance to a UTC instant while processing only simulated event boundaries."""
        target = aware(target)
        if target < self.clock.current:
            raise ValueError("cannot move simulation clock backwards")
        self.schedule()
        self._finish_zero_duration_jobs()
        while self.clock.current < target:
            next_time = self._next_event_time(target)
            if next_time <= self.clock.current:
                break
            self.clock.current = next_time
            self._process_provider_events()
            for job in self.db.scalars(select(Job).where(Job.status == "RUNNING")).all():
                self._finish_job(job)
            self._reap_idle_nodes()
            if (
                self.state.pending_retry_at
                and aware(self.state.pending_retry_at) <= self.clock.current
            ):
                self.state.pending_retry_at = None
            self.schedule()
            self._finish_zero_duration_jobs()
        self.clock.current = target
        self._persist_clock()

    def _finish_zero_duration_jobs(self) -> None:
        """Complete trace jobs with actual duration zero as soon as they start."""
        while True:
            zero_duration = [
                job
                for job in self.db.scalars(select(Job).where(Job.status == "RUNNING")).all()
                if job.actual_minutes == 0
            ]
            if not zero_duration:
                return
            for job in zero_duration:
                self._finish_job(job)
            self.schedule()

    def advance(self, seconds: float) -> None:
        """Advance simulation by seconds (API convenience)."""
        self.advance_to(self.clock.current + timedelta(seconds=seconds))

    def _reap_idle_nodes(self) -> None:
        for node in self.provider.list_nodes():
            if node.state != "READY" or self._active_jobs(node) or not node.last_idle_at:
                continue
            if self.clock.current - aware(node.last_idle_at) > timedelta(
                seconds=self.idle_timeout_seconds
            ):
                old_state = node.state
                self.provider.terminate_node(node, self.clock.current)
                self._transition_node(
                    node, "TERMINATED", "idle timeout exceeded", old_state=old_state
                )
                self._record_billing(node)

    def _record_billing(self, node: Node) -> None:
        """Persist one final node billing interval with minimum duration applied."""
        if not node.terminated_at:
            return
        exists = self.db.scalar(
            select(BillingInterval.id).where(BillingInterval.node_id == node.id)
        )
        if exists:
            return
        started, ended = aware(node.requested_at), aware(node.terminated_at)
        duration = max(600.0, (ended - started).total_seconds())
        idle_seconds = max(
            0.0,
            duration
            - self._running_seconds(node.id, started, started + timedelta(seconds=duration)),
        )
        amount = node.hourly_price * duration / 3600
        self.db.add(
            BillingInterval(
                node_id=node.id,
                period_start=started,
                period_end=started + timedelta(seconds=duration),
                billed_seconds=duration,
                amount=amount,
                idle_seconds=min(duration, idle_seconds),
                team=node.team,
            )
        )

    def _running_seconds(self, node_id: str, start: datetime, end: datetime) -> float:
        """Return actual job execution time, counting overlapping jobs only once."""
        intervals = []
        executions = self.db.execute(
            select(Job.started_at, Job.completed_at)
            .join(Assignment, Assignment.job_id == Job.id)
            .where(Assignment.node_id == node_id, Job.started_at.is_not(None))
        ).all()
        for execution in executions:
            started_at = max(start, aware(execution.started_at))
            completed_at = min(
                end,
                aware(execution.completed_at) if execution.completed_at else self.clock.current,
            )
            if completed_at > started_at:
                intervals.append((started_at, completed_at))
        intervals.sort(key=lambda interval: interval[0])
        seconds = 0.0
        merged_start = merged_end = None
        for started_at, completed_at in intervals:
            if merged_end is None or started_at > merged_end:
                if merged_start is not None:
                    seconds += (merged_end - merged_start).total_seconds()
                merged_start, merged_end = started_at, completed_at
            else:
                merged_end = max(merged_end, completed_at)
        if merged_start is not None:
            seconds += (merged_end - merged_start).total_seconds()
        return seconds

    def costs(self, start: datetime | None = None, end: datetime | None = None) -> dict:
        """Return cost and GPU-hours by team; idle cost belongs to the reserved team."""
        start = aware(start) if start else datetime.min.replace(tzinfo=UTC)
        end = aware(end) if end else self.clock.current
        team_cost: dict[str, float] = {}
        idle_cost: dict[str, float] = {}
        for node in self.provider.list_nodes():
            stop = aware(node.terminated_at) if node.terminated_at else self.clock.current
            raw = max(0.0, (stop - aware(node.requested_at)).total_seconds())
            billed = max(600.0, raw) if node.terminated_at else raw
            bill_end = aware(node.requested_at) + timedelta(seconds=billed)
            overlap = max(
                0.0, (min(end, bill_end) - max(start, aware(node.requested_at))).total_seconds()
            )
            if overlap <= 0:
                continue
            team = node.team or "unattributed"
            cost = node.hourly_price * overlap / 3600
            team_cost[team] = team_cost.get(team, 0) + cost
            used = self._running_seconds(node.id, start, end)
            idle = max(0.0, overlap - min(overlap, used))
            idle_cost[team] = idle_cost.get(team, 0) + node.hourly_price * idle / 3600
        gpu_hours: dict[str, float] = {}
        for job in self.db.scalars(select(Job).where(Job.started_at.is_not(None))).all():
            started = max(start, aware(job.started_at))
            ended_at = aware(job.completed_at) if job.completed_at else self.clock.current
            ended = min(end, ended_at)
            if ended > started:
                gpu_hours[job.team] = (
                    gpu_hours.get(job.team, 0) + job.gpus * (ended - started).total_seconds() / 3600
                )
        return {
            "by_team": {
                team: {
                    "cost": round(team_cost.get(team, 0), 6),
                    "idle_cost": round(idle_cost.get(team, 0), 6),
                    "gpu_hours": round(gpu_hours.get(team, 0), 6),
                }
                for team in sorted(set(team_cost) | set(gpu_hours))
            },
            "total_cost": round(sum(team_cost.values()), 6),
            "total_idle_cost": round(sum(idle_cost.values()), 6),
            "total_gpu_hours": round(sum(gpu_hours.values()), 6),
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
        }


def _tuple_tree(value):
    """Convert JSON list trees back into tuples for ``random.Random.setstate``."""
    return tuple(_tuple_tree(item) if isinstance(item, list) else item for item in value)
