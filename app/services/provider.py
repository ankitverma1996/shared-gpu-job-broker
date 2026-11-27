"""Deterministic fake cloud provider used by the simulation."""

import random
from datetime import UTC, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Node

NODE_TYPES = {"gpu-s": (1, 1.00), "gpu-m": (4, 4.50), "gpu-l": (8, 8.50)}


def _utc(value):
    """Normalize SQLite's naive UTC datetimes for provider comparisons."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


class CapacityUnavailable(RuntimeError):
    """Raised when the simulated provider cannot currently place a launch."""


class FakeProvider:
    """Provider facade with seeded readiness, capacity, and reclaim behavior."""

    def __init__(
        self,
        session: Session,
        rng: random.Random,
        now,
        interruptible: bool = False,
        failure_state=None,
    ):
        self.session = session
        self.rng = rng
        self.now = now
        self.interruptible = interruptible
        self.failure_state = failure_state

    def launch_node(self, node_type: str, team: str) -> Node:
        """Request a node; billing begins immediately at ``requested_at``."""
        if node_type not in NODE_TYPES:
            raise ValueError(f"unsupported node type: {node_type}")
        alive = self.session.scalars(
            select(Node).where(Node.state.in_(["STARTING", "READY", "TERMINATING"]))
        ).all()
        if len(alive) >= 10:
            raise CapacityUnavailable("maximum of 10 simultaneously alive nodes reached")
        # Seeded bursts: each request may fail, and a second failure can follow the first.
        burst = (
            self.failure_state
            and self.failure_state.next_capacity_failure
            and _utc(self.failure_state.next_capacity_failure) > _utc(self.now())
        )
        if self.rng.random() < 0.04 or (burst and self.rng.random() < 0.45):
            if self.failure_state is not None:
                self.failure_state.next_capacity_failure = self.now() + timedelta(minutes=2)
            raise CapacityUnavailable("provider capacity is temporarily unavailable")
        gpus, price = NODE_TYPES[node_type]
        now = self.now()
        failed = self.rng.random() < 0.03
        interruptible = self.interruptible
        node = Node(
            id=f"node-{self.rng.getrandbits(48):012x}",
            node_type=node_type,
            gpus=gpus,
            hourly_price=price * (0.35 if interruptible else 1),
            interruptible=interruptible,
            state="STARTING",
            team=team,
            requested_at=now,
            ready_at=now + timedelta(minutes=self.rng.randint(4, 8)),
            failed_at=now + timedelta(minutes=15) if failed else None,
            launch_failed=failed,
        )
        if interruptible:
            # Approximately 5% chance per simulated node-hour; an exponential interval
            # gives the specified mean reclamation rate without fixed-period artifacts.
            hours = self.rng.expovariate(1 / 20)
            node.reclaim_at = now + timedelta(hours=hours)
        self.session.add(node)
        return node

    def terminate_node(self, node: Node, now) -> None:
        """Begin immediate termination and close the node's billable interval."""
        if node.state not in {"TERMINATED", "FAILED"}:
            node.state = "TERMINATED"
            node.terminated_at = now

    def list_nodes(self) -> list[Node]:
        """List all provider nodes in creation order."""
        return list(self.session.scalars(select(Node).order_by(Node.requested_at, Node.id)).all())

    def process_time_events(self, now) -> list[Node]:
        """Apply readiness, readiness failure, and reclaim notice transitions."""
        changed = []
        for node in self.list_nodes():
            if node.state == "STARTING" and node.failed_at and _utc(node.failed_at) <= _utc(now):
                node.state = "FAILED"
                node.terminated_at = now
                changed.append(node)
            elif (
                node.state == "STARTING"
                and not node.launch_failed
                and node.ready_at
                and _utc(node.ready_at) <= _utc(now)
            ):
                node.state = "READY"
                changed.append(node)
            if (
                node.interruptible
                and node.state == "READY"
                and node.reclaim_at
                and _utc(node.reclaim_at) <= _utc(now)
            ):
                node.state = "TERMINATING"
                changed.append(node)
        return changed
