"""Core deterministic simulation behavior tests."""

import random
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db.database import Base, make_engine, make_session_factory
from app.db.models import Assignment, BillingInterval, Job, LifecycleEvent, Node, SimulationState
from app.services.broker import Broker, aware
from app.services.provider import CapacityUnavailable


def make_broker(session, seed=17, idle=600, interruptible=False):
    return Broker(session, seed=seed, idle_timeout_seconds=idle, interruptible=interruptible)


def queue_without_dispatch(broker, team, gpus, priority="normal", submitted_at=None):
    """Add a queued row so one scheduling pass can be tested with mixed demand."""
    job = Job(
        id=str(uuid.uuid4()),
        team=team,
        gpus=gpus,
        estimated_minutes=60,
        priority=priority,
        status="QUEUED",
        submitted_at=submitted_at or broker.clock.current,
    )
    broker.db.add(job)
    broker.db.flush()
    broker._event("job", job.id, None, "QUEUED")
    return job


def test_submission_idempotency_and_validation(session):
    broker = make_broker(session)
    first = broker.submit(
        team="vision", gpus=1, estimated_minutes=20, priority="normal", idempotency_key="request-1"
    )
    second = broker.submit(
        team="vision", gpus=1, estimated_minutes=20, priority="normal", idempotency_key="request-1"
    )
    assert first.id == second.id
    assert len(session.scalars(select(Job)).all()) == 1
    with pytest.raises(ValueError):
        broker.submit(team="vision", gpus=3, estimated_minutes=20, priority="normal")


def test_team_isolation_and_gpu_capacity(session):
    broker = make_broker(session)
    one = broker.submit(team="alpha", gpus=2, estimated_minutes=15, priority="normal")
    two = broker.submit(team="alpha", gpus=1, estimated_minutes=15, priority="high")
    other = broker.submit(team="beta", gpus=1, estimated_minutes=15, priority="high")
    assert one.assigned_node_id == two.assigned_node_id
    assert other.assigned_node_id != one.assigned_node_id
    nodes = session.scalars(select(Node)).all()
    assert all(
        len(
            {
                j.team
                for j in session.scalars(
                    select(Job).where(
                        Job.assigned_node_id == node.id, Job.status.in_(["QUEUED", "RUNNING"])
                    )
                ).all()
            }
        )
        <= 1
        for node in nodes
    )


def test_startup_and_completion_lifecycle(session):
    broker = make_broker(session)
    job = broker.submit(team="vision", gpus=1, estimated_minutes=5, priority="normal")
    node = session.scalar(select(Node))
    startup_seconds = (aware(node.ready_at) - aware(node.requested_at)).total_seconds()
    assert 4 * 60 <= startup_seconds <= 8 * 60
    broker.advance(9 * 60)
    assert job.status == "RUNNING"
    broker.advance(5 * 60)
    assert job.status == "SUCCEEDED"
    states = [
        e.new_state
        for e in session.scalars(
            select(LifecycleEvent)
            .where(LifecycleEvent.entity_id == job.id)
            .order_by(LifecycleEvent.id)
        ).all()
    ]
    assert states == ["QUEUED", "RUNNING", "SUCCEEDED"]


def test_zero_actual_runtime_completes_at_start(session):
    broker = make_broker(session)
    job = broker.submit(
        team="zero-runtime",
        gpus=1,
        estimated_minutes=60,
        priority="normal",
        actual_minutes=0,
    )
    broker.advance(20 * 60)
    assert job.status == "SUCCEEDED"
    assert job.completed_at == job.started_at
    assert job.actual_minutes == 0
    assert broker.costs()["total_gpu_hours"] == 0
    states = [
        e.new_state
        for e in session.scalars(
            select(LifecycleEvent)
            .where(LifecycleEvent.entity_id == job.id)
            .order_by(LifecycleEvent.id)
        ).all()
    ]
    assert states == ["QUEUED", "RUNNING", "SUCCEEDED"]


def test_queued_and_running_cancel(session):
    broker = make_broker(session)
    queued = broker.submit(team="vision", gpus=1, estimated_minutes=30, priority="normal")
    broker.cancel(queued.id)
    assert queued.status == "CANCELLED"
    running = broker.submit(team="speech", gpus=1, estimated_minutes=30, priority="normal")
    broker.advance(9 * 60)
    assert running.status == "RUNNING"
    broker.advance(90)
    expected_runtime = (
        broker.clock.current - running.started_at.replace(tzinfo=broker.clock.current.tzinfo)
    ).total_seconds() / 60
    broker.cancel(running.id)
    assert running.status == "CANCELLED"
    assert running.actual_minutes == pytest.approx(expected_runtime)


def test_priority_and_fifo_policy(session):
    broker = make_broker(session)
    low = broker.submit(team="a", gpus=1, estimated_minutes=20, priority="low")
    normal = broker.submit(team="a", gpus=1, estimated_minutes=20, priority="normal")
    high = broker.submit(team="a", gpus=1, estimated_minutes=20, priority="high")
    broker.advance(9 * 60)
    assert low.status == "RUNNING"  # already assigned first during startup
    assert normal.status == "RUNNING"
    assert high.status == "RUNNING"  # priority never preempts already assigned work


def test_priority_orders_jobs_waiting_for_one_team_node(session):
    broker = make_broker(session)
    node = Node(
        id="priority-node",
        node_type="gpu-s",
        gpus=1,
        hourly_price=1,
        state="READY",
        team="alpha",
        requested_at=broker.clock.current,
    )
    session.add(node)
    for index in range(9):
        session.add(
            Node(
                id=f"priority-alive-{index}",
                node_type="gpu-s",
                gpus=1,
                hourly_price=1,
                state="READY",
                team=f"priority-other-{index}",
                requested_at=broker.clock.current,
            )
        )
    low = queue_without_dispatch(broker, "alpha", 1, "low")
    high = queue_without_dispatch(broker, "alpha", 1, "high")
    broker.schedule()
    assert high.assigned_node_id == node.id
    assert low.assigned_node_id is None


def test_fair_scheduler_rotates_teams_before_prioritizing_within_team(session):
    broker = make_broker(session)
    now = broker.clock.current
    jobs = [
        Job(id="a-low", team="alpha", priority="low", submitted_at=now),
        Job(id="a-high", team="alpha", priority="high", submitted_at=now),
        Job(id="b-high", team="beta", priority="high", submitted_at=now),
    ]
    broker.state.team_cursor = "alpha"
    assert [job.id for job in broker._fair_queue(jobs)] == ["b-high", "a-high", "a-low"]
    broker.state.team_cursor = "beta"
    assert [job.id for job in broker._fair_queue(jobs)] == ["a-high", "b-high", "a-low"]


def test_one_team_backlog_does_not_monopolize_dispatch(session):
    def seed_without_capacity_failures():
        for seed in range(1000):
            rng = random.Random(seed)
            success = True
            for _ in range(7):
                if rng.random() < 0.04:
                    success = False
                    break
                rng.random()  # readiness outcome
                rng.getrandbits(48)  # node id
                rng.randint(4, 8)  # startup delay
            if success:
                return seed
        raise AssertionError("could not find deterministic seven-launch seed")

    broker = make_broker(session, seed=seed_without_capacity_failures())
    jobs = [queue_without_dispatch(broker, "alpha", 1) for _ in range(5)]
    beta = queue_without_dispatch(broker, "beta", 1)
    gamma = queue_without_dispatch(broker, "gamma", 1)
    broker.schedule()
    starts = session.scalars(
        select(LifecycleEvent)
        .where(LifecycleEvent.entity_type == "node", LifecycleEvent.new_state == "STARTING")
        .order_by(LifecycleEvent.id)
    ).all()
    first_teams = [session.get(Node, event.entity_id).team for event in starts[:3]]
    assert first_teams == ["alpha", "beta", "gamma"]
    assert beta.assigned_node_id is not None
    assert gamma.assigned_node_id is not None
    assert all(job.assigned_node_id is not None for job in jobs)


def test_large_unschedulable_job_does_not_block_feasible_small_job(session):
    broker = make_broker(session)
    shared = Node(
        id="team-alpha-large-node",
        node_type="gpu-l",
        gpus=8,
        hourly_price=8.5,
        state="READY",
        team="alpha",
        requested_at=broker.clock.current,
    )
    session.add(shared)
    for index, gpus in enumerate((4, 2)):
        running = Job(
            id=f"running-{index}",
            team="alpha",
            gpus=gpus,
            estimated_minutes=120,
            priority="normal",
            status="RUNNING",
            submitted_at=broker.clock.current,
            started_at=broker.clock.current,
            assigned_node_id=shared.id,
        )
        session.add(running)
        session.flush()
        session.add(
            Assignment(
                job_id=running.id,
                node_id=shared.id,
                team="alpha",
                assigned_at=broker.clock.current,
            )
        )
    for index in range(9):
        session.add(
            Node(
                id=f"other-alive-{index}",
                node_type="gpu-s",
                gpus=1,
                hourly_price=1,
                state="READY",
                team=f"other-{index}",
                requested_at=broker.clock.current,
            )
        )
    large = queue_without_dispatch(broker, "alpha", 4, "high")
    small = queue_without_dispatch(broker, "alpha", 2, "normal")
    session.flush()

    broker.schedule()

    assert large.assigned_node_id is None
    assert small.assigned_node_id == shared.id
    assert small.status == "RUNNING"
    assert len(broker.provider.list_nodes()) == 10


def test_priority_and_aging_prefer_old_large_job_when_capacity_frees(session):
    broker = make_broker(session)
    node = Node(
        id="aging-node",
        node_type="gpu-m",
        gpus=4,
        hourly_price=4.5,
        state="READY",
        team="alpha",
        requested_at=broker.clock.current,
    )
    session.add(node)
    for index in range(9):
        session.add(
            Node(
                id=f"aging-alive-{index}",
                node_type="gpu-s",
                gpus=1,
                hourly_price=1,
                state="READY",
                team=f"aging-other-{index}",
                requested_at=broker.clock.current,
            )
        )
    old_large = queue_without_dispatch(
        broker, "alpha", 4, "low", broker.clock.current - timedelta(minutes=31)
    )
    newer_high = queue_without_dispatch(broker, "alpha", 1, "high")

    broker.schedule()

    assert old_large.assigned_node_id == node.id
    assert newer_high.assigned_node_id is None


def test_idle_reaper_and_minimum_billing(session):
    broker = make_broker(session, idle=60)
    job = broker.submit(team="team-a", gpus=1, estimated_minutes=1, priority="normal")
    broker.advance(11 * 60)
    node = (
        session.get(Node, job.assigned_node_id)
        if job.assigned_node_id
        else session.scalar(select(Node))
    )
    assert job.status == "SUCCEEDED"
    broker.advance(2 * 60)
    assert node.state == "TERMINATED"
    assert session.scalar(select(SimulationState)) is not None
    assert broker.costs()["total_cost"] >= 1 / 6


def test_idle_reaper_waits_until_timeout_is_strictly_exceeded(session):
    broker = make_broker(session, idle=60)
    node = Node(
        id="idle-boundary-node",
        node_type="gpu-s",
        gpus=1,
        hourly_price=1,
        state="READY",
        team="boundary",
        requested_at=broker.clock.current,
        last_idle_at=broker.clock.current,
    )
    session.add(node)
    session.flush()

    broker.advance(60)
    assert node.state == "READY"
    broker.advance(1)
    assert node.state == "TERMINATED"


def test_provider_seeded_capacity_retry_and_readiness_failure(session):
    def starts_with_capacity_burst(seed):
        seeded_rng = random.Random(seed)
        seeded_rng.getrandbits(128)  # deterministic job ID draw
        first_capacity_draw = seeded_rng.random()
        second_attempt_draw = seeded_rng.random()
        burst_draw = seeded_rng.random()
        return first_capacity_draw < 0.04 and second_attempt_draw >= 0.04 and burst_draw < 0.45

    capacity_seed = next(seed for seed in range(10000) if starts_with_capacity_burst(seed))
    broker = make_broker(session, seed=capacity_seed)
    job = broker.submit(team="team-a", gpus=1, estimated_minutes=4, priority="normal")
    assert job.status == "QUEUED"
    assert broker.state.pending_retry_at is not None
    assert session.scalars(select(Node)).all() == []
    broker.advance(60)
    assert session.scalars(select(Node)).all() == []
    assert broker.state.pending_retry_at == broker.clock.current + timedelta(seconds=60)
    assert broker.state.next_capacity_failure > broker.clock.current
    for _ in range(20):
        if session.scalars(select(Node)).all():
            break
        broker.advance(60)
    nodes = session.scalars(select(Node)).all()
    assert len(nodes) == 1
    assert job.assigned_node_id == nodes[0].id
    assert len(session.scalars(select(Assignment).where(Assignment.job_id == job.id)).all()) == 1


def test_provider_enforces_ten_alive_node_limit(session):
    broker = make_broker(session)
    for index in range(10):
        session.add(
            Node(
                id=f"alive-{index}",
                node_type="gpu-s",
                gpus=1,
                hourly_price=1,
                state="READY",
                team=f"team-{index}",
                requested_at=broker.clock.current,
            )
        )
    session.flush()
    with pytest.raises(CapacityUnavailable, match="maximum of 10"):
        broker.provider.launch_node("gpu-s", "overflow")


def test_readiness_failure_occurs_at_fifteen_minutes():
    engine = make_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    isolated_session = make_session_factory(engine)()
    try:

        def starts_with_readiness_failure(seed):
            seeded_rng = random.Random(seed)
            seeded_rng.getrandbits(128)
            return seeded_rng.random() >= 0.04 and seeded_rng.random() < 0.03

        seed = next(seed for seed in range(10000) if starts_with_readiness_failure(seed))
        broker = make_broker(isolated_session, seed=seed)
        job = broker.submit(team="team-a", gpus=1, estimated_minutes=4, priority="normal")
        failed_node = isolated_session.scalar(select(Node))
        assert failed_node.launch_failed is True
        broker.advance(15 * 60 - 1)
        assert failed_node.state == "STARTING"
        broker.advance(1)
        assert failed_node.state == "FAILED"
        assert (
            aware(failed_node.terminated_at) - aware(failed_node.requested_at)
        ).total_seconds() == 900
        assert job.status == "QUEUED"
    finally:
        isolated_session.close()
        engine.dispose()


def test_running_job_restart_recovers_assignment_and_continued_billing(session):
    broker = make_broker(session)
    job = broker.submit(team="restart", gpus=1, estimated_minutes=100, priority="normal")
    broker.advance(10 * 60)
    assert job.status == "RUNNING"
    node_id = job.assigned_node_id
    original_request_time = session.get(Node, node_id).requested_at
    cost_before_restart = broker.costs()["total_cost"]
    session.commit()

    restored = make_broker(session, seed=17)
    recovered = session.get(Job, job.id)
    assert recovered.status == "RUNNING"
    assert recovered.assigned_node_id == node_id
    restored.advance(60)
    assert restored.costs()["total_cost"] > cost_before_restart
    assert session.get(Node, node_id).requested_at == original_request_time
    assert (
        session.scalars(select(BillingInterval).where(BillingInterval.node_id == node_id)).all()
        == []
    )


def test_interruptible_pricing_and_reclamation_notice(session):
    broker = make_broker(session, interruptible=True)
    job = broker.submit(team="reclaim", gpus=1, estimated_minutes=4000, priority="normal")
    node = session.scalar(select(Node))
    assert node.hourly_price == pytest.approx(0.35)
    node.reclaim_at = broker.clock.current + timedelta(minutes=10)
    broker.advance(10 * 60)
    assert node.state == "TERMINATING"
    broker.advance(119)
    assert node.state == "TERMINATING"
    broker.advance(1)
    assert node.state == "TERMINATED"
    assert job.status == "FAILED"


def test_restart_restores_clock_and_random_stream(session):
    broker = make_broker(session)
    job = broker.submit(team="persisted", gpus=1, estimated_minutes=10, priority="normal")
    broker.advance(123)
    session.commit()
    restored = make_broker(session, seed=17)
    assert restored.clock.current == broker.clock.current
    recovered = session.get(Job, job.id)
    assert recovered.status == "QUEUED"
    assert recovered.assigned_node_id == job.assigned_node_id


def test_cost_reporting_attributes_team_and_gpu_hours(session):
    broker = make_broker(session)
    broker.submit(team="platform", gpus=2, estimated_minutes=20, priority="normal")
    broker.advance(40 * 60)
    report = broker.costs()
    assert report["by_team"]["platform"]["cost"] > 0
    assert report["by_team"]["platform"]["idle_cost"] > 0
    assert report["by_team"]["platform"]["gpu_hours"] == pytest.approx(2 / 3)


def test_per_second_billing_and_idempotent_billing_interval(session):
    broker = make_broker(session)
    short_node = Node(
        id="minimum-billing-node",
        node_type="gpu-s",
        gpus=1,
        hourly_price=1,
        state="TERMINATED",
        team="billing-team",
        requested_at=broker.clock.current,
        terminated_at=broker.clock.current + timedelta(seconds=300),
    )
    node = Node(
        id="per-second-billing-node",
        node_type="gpu-s",
        gpus=1,
        hourly_price=1,
        state="TERMINATED",
        team="billing-team",
        requested_at=broker.clock.current,
        terminated_at=broker.clock.current + timedelta(seconds=900),
    )
    session.add_all([short_node, node])
    session.flush()
    broker._record_billing(short_node)
    broker._record_billing(node)
    broker._record_billing(node)
    intervals = {
        interval.node_id: interval for interval in session.scalars(select(BillingInterval)).all()
    }
    assert len(intervals) == 2
    assert intervals[short_node.id].billed_seconds == 600
    assert intervals[short_node.id].amount == pytest.approx(1 / 6)
    assert intervals[node.id].billed_seconds == 900
    assert intervals[node.id].amount == pytest.approx(0.25)
