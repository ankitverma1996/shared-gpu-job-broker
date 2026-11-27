"""Replay the supplied CSV under baseline, fair, and FIFO scheduling policies."""

import argparse
import csv
import hashlib
import json
import math
import statistics
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.database import Base, make_engine, make_session_factory
from app.db.models import Job, LifecycleEvent, Node
from app.services.broker import Broker, aware
from app.services.provider import NODE_TYPES

VALID_GPUS = {1, 2, 4, 8}
VALID_PRIORITIES = {"low", "normal", "high"}
VALID_OUTCOMES = {"succeeded", "failed", "cancelled"}


def nearest_rank(values: list[float], percentile: float) -> float:
    """Return one nearest-rank percentile rounded to milliseconds of a minute."""
    if not values:
        return 0.0
    index = max(0, min(len(values) - 1, math.ceil(len(values) * percentile) - 1))
    return round(values[index], 3)


def parse_trace(path: Path) -> tuple[list[dict], list[dict]]:
    """Parse, validate, and chronologically sort records without deduplication."""
    valid, invalid = [], []
    with path.open(newline="", encoding="utf-8") as stream:
        for line, row in enumerate(csv.DictReader(stream), start=2):
            try:
                submitted = datetime.fromisoformat(row["submitted_at"])
                if submitted.tzinfo is None:
                    submitted = submitted.replace(tzinfo=UTC)
                submitted = submitted.astimezone(UTC)
                gpus = int(row["gpus"])
                estimated = int(row["estimated_minutes"])
                actual = float(row["actual_minutes"])
                team, priority, outcome = (
                    row["team"].strip(),
                    row["priority"].lower(),
                    row["outcome"].lower(),
                )
                issues = []
                if not team:
                    issues.append("team is empty")
                if gpus not in VALID_GPUS:
                    issues.append(f"unsupported GPU requirement: {gpus}")
                if estimated <= 0 or actual < 0:
                    issues.append("duration must be positive/nonnegative")
                if priority not in VALID_PRIORITIES:
                    issues.append(f"unsupported priority: {priority}")
                if outcome not in VALID_OUTCOMES:
                    issues.append(f"unsupported outcome: {outcome}")
                record = {
                    "line": line,
                    "submitted_at": submitted,
                    "team": team,
                    "gpus": gpus,
                    "estimated_minutes": estimated,
                    "actual_minutes": actual,
                    "priority": priority,
                    "outcome": outcome,
                    "source": row,
                }
                if issues:
                    invalid.append({"line": line, "record": row, "errors": issues})
                else:
                    valid.append(record)
            except (ValueError, KeyError, TypeError) as exc:
                invalid.append({"line": line, "record": row, "errors": [str(exc)]})
    valid.sort(key=lambda item: (item["submitted_at"], item["line"]))
    return valid, invalid


def summarize(
    jobs: list[Job],
    costs: dict,
    nodes: list[Node],
    invalid_count: int,
    simulation_end: datetime,
    session,
) -> dict:
    """Build one consistent set of aggregate and per-team replay metrics."""
    started_jobs = [job for job in jobs if job.started_at]

    def wait_minutes(job: Job) -> float:
        return (aware(job.started_at) - aware(job.submitted_at)).total_seconds() / 60

    waits = sorted(wait_minutes(job) for job in started_jobs)
    capacity_gpu_hours = sum(
        node.gpus
        * max(
            0.0,
            (
                (aware(node.terminated_at) if node.terminated_at else simulation_end)
                - aware(node.requested_at)
            ).total_seconds(),
        )
        / 3600
        for node in nodes
    )
    utilization = costs["total_gpu_hours"] / capacity_gpu_hours if capacity_gpu_hours else 0.0
    per_team = {}
    for team in sorted({job.team for job in jobs}):
        team_jobs = [job for job in jobs if job.team == team]
        team_waits = sorted(wait_minutes(job) for job in team_jobs if job.started_at)
        team_costs = costs["by_team"].get(team, {"cost": 0, "idle_cost": 0, "gpu_hours": 0})
        per_team[team] = {
            "submitted_jobs": len(team_jobs),
            "succeeded_jobs": sum(job.status == "SUCCEEDED" for job in team_jobs),
            "failed_jobs": sum(job.status == "FAILED" for job in team_jobs),
            "cancelled_jobs": sum(job.status == "CANCELLED" for job in team_jobs),
            "jobs_without_start": sum(job.started_at is None for job in team_jobs),
            "average_wait_minutes": round(statistics.mean(team_waits), 3) if team_waits else 0,
            "p50_wait_minutes": nearest_rank(team_waits, 0.50),
            "p95_wait_minutes": nearest_rank(team_waits, 0.95),
            "p99_wait_minutes": nearest_rank(team_waits, 0.99),
            "gpu_hours": team_costs["gpu_hours"],
            "infrastructure_cost": team_costs["cost"],
            "idle_cost": team_costs["idle_cost"],
        }

    overall = {
        "total_jobs": len(jobs),
        "total_invalid_records": invalid_count,
        "succeeded_jobs": sum(job.status == "SUCCEEDED" for job in jobs),
        "failed_jobs": sum(job.status == "FAILED" for job in jobs),
        "cancelled_jobs": sum(job.status == "CANCELLED" for job in jobs),
        "jobs_without_start": sum(job.started_at is None for job in jobs),
        "total_cost": costs["total_cost"],
        "total_idle_cost": costs["total_idle_cost"],
        "total_gpu_hours": costs["total_gpu_hours"],
        "average_wait_minutes": round(statistics.mean(waits), 3) if waits else 0,
        "p50_wait_minutes": nearest_rank(waits, 0.50),
        "p95_wait_minutes": nearest_rank(waits, 0.95),
        "p99_wait_minutes": nearest_rank(waits, 0.99),
        "average_node_utilization": round(utilization, 6),
        "maximum_concurrent_nodes": maximum_concurrent_nodes(session),
    }
    return {"overall": overall, "teams": per_team}


def maximum_concurrent_nodes(session) -> int:
    """Return the highest alive-node count observed in persisted node transitions."""
    alive_states = {"STARTING", "READY", "TERMINATING"}
    state_by_node: dict[str, str] = {}
    maximum = 0
    events = session.scalars(
        select(LifecycleEvent)
        .where(LifecycleEvent.entity_type == "node")
        .order_by(LifecycleEvent.at, LifecycleEvent.id)
    ).all()
    for event in events:
        state_by_node[event.entity_id] = event.new_state
        maximum = max(maximum, sum(state in alive_states for state in state_by_node.values()))
    return maximum


def run_policy(
    records: list[dict], policy: str, seed: int, invalid_count: int
) -> tuple[dict, list[dict]]:
    """Run an isolated in-memory simulation so comparison state cannot leak."""
    engine = make_engine("sqlite:///:memory:")
    session = None
    try:
        Base.metadata.create_all(engine)
        session = make_session_factory(engine)()
        return _run_policy_in_session(session, records, policy, seed, invalid_count)
    finally:
        if session is not None:
            session.close()
        engine.dispose()


def _run_policy_in_session(
    session: Session,
    records: list[dict],
    policy: str,
    seed: int,
    invalid_count: int,
) -> tuple[dict, list[dict]]:
    """Simulate one policy using resources owned and cleaned up by ``run_policy``."""
    broker = Broker(
        session,
        seed=seed,
        idle_timeout_seconds=settings.idle_timeout_seconds,
        interruptible=settings.interruptible_enabled,
        policy=policy,
    )
    for record in records:
        broker.advance_to(record["submitted_at"])
        job = broker.submit(
            team=record["team"],
            gpus=record["gpus"],
            estimated_minutes=record["estimated_minutes"],
            priority=record["priority"],
        )
        # The first scheduling decision runs before trace execution metadata is attached.
        # Scheduler placement reads only the request fields, including estimated_minutes.
        job.actual_minutes = record["actual_minutes"]
        job.outcome = record["outcome"]
    # Drain all accepted work, preserving event-driven simulated time.
    while session.scalar(select(Job.id).where(Job.status.in_(["QUEUED", "RUNNING"])).limit(1)):
        broker.advance(24 * 60 * 60)
    jobs = list(session.scalars(select(Job).order_by(Job.submitted_at, Job.id)).all())
    nodes = list(session.scalars(select(Node)).all())
    result = summarize(jobs, broker.costs(), nodes, invalid_count, broker.clock.current, session)
    rows = [
        {
            "row_type": "job",
            "job_id": j.id,
            "team": j.team,
            "gpus": j.gpus,
            "priority": j.priority,
            "status": j.status,
            "trace_outcome": j.outcome or "",
            "submitted_at": aware(j.submitted_at).isoformat(),
            "estimated_minutes": j.estimated_minutes,
            "started_at": aware(j.started_at).isoformat() if j.started_at else "",
            "completed_at": aware(j.completed_at).isoformat() if j.completed_at else "",
            "waiting_minutes": round(
                (aware(j.started_at) - aware(j.submitted_at)).total_seconds() / 60, 3
            )
            if j.started_at
            else "",
            "actual_minutes": j.actual_minutes if j.actual_minutes is not None else "",
            "failure_reason": j.failure_reason or "",
        }
        for j in jobs
    ]
    return result, rows


def replay(path: Path, seed: int = 17) -> dict:
    """Return consistent metrics for every policy and explicit invalid records."""
    valid, invalid = parse_trace(path)
    if not valid:
        raise ValueError("trace contains no valid submissions")
    invalid_count = len(invalid)
    baseline, baseline_rows = run_policy(valid, "baseline", seed, invalid_count)
    improved, improved_rows = run_policy(valid, "fair", seed, invalid_count)
    fifo, fifo_rows = run_policy(valid, "fifo", seed, invalid_count)
    config = {
        "idle_timeout_seconds": settings.idle_timeout_seconds,
        "interruptible_enabled": settings.interruptible_enabled,
        "node_types": {
            name: {"gpus": capacity, "hourly_price": price}
            for name, (capacity, price) in NODE_TYPES.items()
        },
        "initial_state": "fresh in-memory database and default simulation clock per policy",
    }
    return {
        "source": str(path),
        "seed": seed,
        "trace_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "provider_configuration": config,
        "total_input_records": len(valid) + invalid_count,
        "total_valid_jobs": len(valid),
        "total_invalid_records": invalid_count,
        "invalid_records_treatment": (
            "Invalid records are retained with source row and validation errors, excluded from "
            "all policy queues and submitted-job metrics, and counted in total_invalid_records."
        ),
        "invalid_records": invalid,
        "policies": {
            "baseline": baseline,
            "improved_priority_round_robin": improved,
            "fifo": fifo,
        },
        "job_results": {
            "baseline": baseline_rows,
            "improved_priority_round_robin": improved_rows,
            "fifo": fifo_rows,
        },
    }


CSV_FIELDS = [
    "row_type",
    "policy",
    "team",
    "input_line",
    "job_id",
    "status",
    "trace_outcome",
    "submitted_at",
    "started_at",
    "completed_at",
    "estimated_minutes",
    "actual_minutes",
    "gpus",
    "priority",
    "waiting_minutes",
    "failure_reason",
    "submitted_jobs",
    "succeeded_jobs",
    "failed_jobs",
    "cancelled_jobs",
    "jobs_without_start",
    "average_wait_minutes",
    "p50_wait_minutes",
    "p95_wait_minutes",
    "p99_wait_minutes",
    "gpu_hours",
    "infrastructure_cost",
    "idle_cost",
    "total_jobs",
    "total_invalid_records",
    "total_cost",
    "total_idle_cost",
    "total_gpu_hours",
    "average_node_utilization",
    "maximum_concurrent_nodes",
    "errors",
    "raw_record_json",
]


def csv_report_rows(result: dict):
    """Flatten aggregate, team, job, and invalid data into a single CSV schema."""
    for policy_name, policy in result["policies"].items():
        yield {"row_type": "overall", "policy": policy_name, **policy["overall"]}
        for team, metrics in policy["teams"].items():
            yield {"row_type": "team", "policy": policy_name, "team": team, **metrics}
        yield from result["job_results"][policy_name]
    for item in result["invalid_records"]:
        yield {
            "row_type": "invalid",
            "policy": "all",
            "input_line": item["line"],
            "errors": "; ".join(item["errors"]),
            "raw_record_json": json.dumps(item["record"], sort_keys=True),
        }


def render_markdown_summary(result: dict) -> str:
    """Render the Markdown benchmark directly from replay results."""
    config = result["provider_configuration"]
    policies = result["policies"]
    lines = [
        "# Trace replay benchmark",
        "",
        "## Method",
        "",
        f"- Trace: `{result['source']}` ({result['trace_sha256']})",
        f"- Seed: {result['seed']}",
        f"- Valid jobs: {result['total_valid_jobs']}; invalid records: {result['total_invalid_records']}; input records: {result['total_input_records']}.",
        f"- Provider: idle timeout {config['idle_timeout_seconds']} seconds; interruptible enabled: {config['interruptible_enabled']}; node types: `{json.dumps(config['node_types'], sort_keys=True)}`.",
        f"- Initial state: {config['initial_state']}.",
        "- All policies receive the same valid, chronologically sorted records and provider configuration. Each policy uses the same seed and a fresh database.",
        "- Wait percentiles use nearest rank: sorted value at `ceil(p * n)` (one-indexed). Wait metrics include every submitted job that started, including jobs that later failed or were cancelled. `jobs_without_start` is reported separately.",
        "- GPU-hours are requested GPUs multiplied by elapsed time from start to completion. Average node utilization is total GPU-hours divided by GPU capacity-hours from node launch request through termination or replay end; startup time is in the denominator, while minimum-billing tails after termination are excluded.",
        "- Invalid records are preserved below with source line and validation errors. They count toward total invalid records, but are excluded from submitted jobs, scheduling, wait, cost, GPU-hours, and utilization because no job was run for them.",
        "",
        "## Overall results",
        "",
        "| Policy | Jobs | Invalid | Succeeded | Failed | Cancelled | Mean wait (min) | p50 | p95 | p99 | Cost | Idle cost | GPU-hours | Node utilization | Max nodes |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, policy in policies.items():
        metric = policy["overall"]
        lines.append(
            f"| {name} | {metric['total_jobs']} | {metric['total_invalid_records']} | {metric['succeeded_jobs']} | {metric['failed_jobs']} | {metric['cancelled_jobs']} | {metric['average_wait_minutes']:.3f} | {metric['p50_wait_minutes']:.3f} | {metric['p95_wait_minutes']:.3f} | {metric['p99_wait_minutes']:.3f} | ${metric['total_cost']:.2f} | ${metric['total_idle_cost']:.2f} | {metric['total_gpu_hours']:.3f} | {metric['average_node_utilization']:.3%} | {metric['maximum_concurrent_nodes']} |"
        )
    lines.extend(["", "## Per-team results", ""])
    for name, policy in policies.items():
        lines.extend(
            [
                f"### {name}",
                "",
                "| Team | Submitted | Succeeded | Failed | Cancelled | Mean wait (min) | p50 | p95 | p99 | GPU-hours | Infrastructure cost | Idle cost |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for team, metric in policy["teams"].items():
            lines.append(
                f"| {team} | {metric['submitted_jobs']} | {metric['succeeded_jobs']} | {metric['failed_jobs']} | {metric['cancelled_jobs']} | {metric['average_wait_minutes']:.3f} | {metric['p50_wait_minutes']:.3f} | {metric['p95_wait_minutes']:.3f} | {metric['p99_wait_minutes']:.3f} | {metric['gpu_hours']:.3f} | ${metric['infrastructure_cost']:.2f} | ${metric['idle_cost']:.2f} |"
            )
        lines.append("")
    lines.extend(["## Invalid records", ""])
    if result["invalid_records"]:
        lines.extend(["| Input line | Errors |", "|---:|---|"])
        for item in result["invalid_records"]:
            lines.append(f"| {item['line']} | {'; '.join(item['errors'])} |")
    else:
        lines.append("No invalid records.")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, default=Path("data/01a_trace.csv"))
    parser.add_argument("--out-dir", type=Path, default=Path("output"))
    parser.add_argument("--seed", type=int, default=settings.random_seed)
    parser.add_argument("--markdown", type=Path, default=Path("docs/BENCHMARK.md"))
    args = parser.parse_args()
    result = replay(args.trace, args.seed)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "replay.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    with (args.out_dir / "replay.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(csv_report_rows(result))
    args.markdown.parent.mkdir(parents=True, exist_ok=True)
    args.markdown.write_text(render_markdown_summary(result), encoding="utf-8")
    print(
        f"Trace: {args.trace} ({result['total_input_records']} rows; "
        f"{result['total_valid_jobs']} submitted; {result['total_invalid_records']} invalid and reported)"
    )
    for name, metrics in result["policies"].items():
        overall = metrics["overall"]
        print(
            f"{name}: wait avg/p50/p95/p99="
            f"{overall['average_wait_minutes']}/{overall['p50_wait_minutes']}/"
            f"{overall['p95_wait_minutes']}/{overall['p99_wait_minutes']} min; "
            f"cost=${overall['total_cost']:.2f}; GPU-hours={overall['total_gpu_hours']:.2f}; "
            f"idle cost=${overall['total_idle_cost']:.2f}; "
            f"utilization={overall['average_node_utilization']:.1%}; "
            f"succeeded/failed/cancelled={overall['succeeded_jobs']}/"
            f"{overall['failed_jobs']}/{overall['cancelled_jobs']}; "
            f"max nodes={overall['maximum_concurrent_nodes']}"
        )
    print(
        f"JSON and CSV results written to {args.out_dir.resolve()}; Markdown summary: {args.markdown}"
    )


if __name__ == "__main__":
    main()
