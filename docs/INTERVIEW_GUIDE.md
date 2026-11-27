# Interview guide

This guide follows the implementation in the repository. The broker is a deterministic simulation: it never launches a real cloud instance and never executes a GPU workload.

## Architecture and request path

- `app/api/routes.py`: FastAPI application, lifespan/schema startup, request-scoped SQLAlchemy sessions, JSON logging, and HTTP routes. `create_job`, `get_job`, `cancel_job`, `list_jobs`, `queue`, `nodes`, `costs`, and `advance_simulation` implement the API.
- `app/api/schemas.py`: Pydantic request/response validation. `JobCreate` restricts GPU count and priority; `AdvanceRequest` bounds time advances.
- `app/services/broker.py`: `Broker` coordinates job state, scheduling, simulated time, assignment, cancellation, billing, and provider interaction. The API constructs one broker for a request from persisted simulation state.
- `app/db/models.py`: `Job`, `Node`, `Assignment`, `LifecycleEvent`, `BillingInterval`, and `SimulationState` represent current state and audit history.
- `app/db/database.py`: SQLAlchemy engine/session helpers and the declarative base.

Submission is validated at the API and broker boundaries. The optional idempotency key is uniquely constrained and checked before creating a job. API routes commit successful state changes and close request sessions through the dependency lifecycle.

## Scheduler

`Broker.schedule` dispatches to the preserved `baseline` implementation or `_schedule_fair_or_fifo` for the fair and FIFO policies.

- `_fair_queue` builds a logical queue per team and interleaves each team's priority-sorted queue. The persisted `team_cursor` chooses the next team after the most recently served team.
- `_priority_key` raises effective priority one level per 15 simulated minutes. Submission time and job ID break ties. This ages even a low-priority job toward the front without preempting running work.
- `_schedule_fair_or_fifo` scans all queued work against a snapshot of team-owned nodes and reserved GPUs. It skips jobs that cannot currently fit, dispatches feasible work, and may launch a suitable team-owned node while fewer than ten are alive.
- `pending_retry_at` persists a shared retry deadline after capacity errors to suppress a burst of duplicate launch attempts.
- `_assign` reserves the job's requested GPU count. `_start_ready_assignments` checks node capacity before moving assigned jobs from `QUEUED` to `RUNNING`.
- Team isolation is stricter than the source assignment requires: the assignment labels the security stakeholder statement as an opinion. This implementation keeps the policy as an explicit security choice; it can strand capacity and raise idle cost.

Scheduling code uses team, requested GPUs, priority, submission time, and available node capacity. Trace `actual_minutes` and outcome metadata are attached after the initial submission/scheduling call and are used by the simulation only for completion and terminal state.

## Simulated clock and lifecycle

`app/core/clock.py:SimClock` stores UTC time and advances by simulated seconds; it never sleeps. `Broker.advance_to` jumps to the next readiness, completion, retry, reaper, or reclamation event, processes it, then schedules again.

Jobs move through `QUEUED`, `RUNNING`, and a terminal `SUCCEEDED`, `FAILED`, or `CANCELLED` state. `Broker.cancel` releases a job's active assignment and records elapsed runtime for running cancellation. `_finish_job` uses trace actual duration when provided, otherwise estimated duration for ordinary API requests. Zero actual duration is handled at the start instant.

## Fake provider

`app/services/provider.py:FakeProvider` models `gpu-s`, `gpu-m`, and `gpu-l`, capacity errors and short bursts, four-to-eight-minute readiness, readiness failure after 15 minutes, the ten-node alive cap, and optional interruptible reclamation. It receives the broker's seeded RNG and clock callback, so provider behavior resumes deterministically from `SimulationState.random_state`.

## Persistence and recovery

`SimulationState` persists clock, seed/RNG state, queue cursor, and capacity retry time. Job/node rows store current state; `Assignment` and `LifecycleEvent` preserve placement and transition history; `BillingInterval` stores closed node charges with a uniqueness constraint. The API creates missing tables during lifespan startup. Compose stores the SQLite file in its named `/data` volume.

There is no schema migration framework or distributed scheduler lock. This is a local single-process assessment service; concurrent workers/API replicas require serialization or a server database before production deployment.

## Cost accounting

`Broker.costs` returns per-team infrastructure cost, idle cost, and GPU-hours for a window. Nodes are billed from launch request to termination with a ten-minute minimum and per-second price afterward. A node's reserved team owns its full bill, including startup and idle time. `_running_seconds` unions overlapping execution intervals so idle time is not counted twice. GPU-hours are requested GPUs multiplied by actual running duration, including failed and cancelled trace jobs that started.

## Trace replay and reports

`app/trace_replay.py` provides:

- `parse_trace`: parse/validate rows, sort by normalized UTC timestamp and original line, preserve duplicates, and return invalid records separately.
- `nearest_rank`: use one percentile definition consistently for p50/p95/p99.
- `run_policy`: use a fresh in-memory database and the same seed and provider configuration for baseline, improved round robin, and FIFO.
- `summarize`: calculate overall and per-team outcomes, wait, cost, GPU-hours, and utilization.
- `csv_report_rows` and `render_markdown_summary`: produce aggregate, per-team, per-job, and invalid rows from the same results; the CLI writes JSON, CSV, and Markdown.

Invalid trace rows (including unsupported GPU requests) remain visible with errors and are counted separately, but are not submitted jobs and do not accrue simulated cost or wait. The trace SHA-256 and provider settings are reported. Average node utilization is aggregate job GPU-hours divided by provisioned GPU capacity-hours from launch request until termination/replay end; startup is included and post-termination minimum-billing tails are excluded.

## Docker and CI/CD

`Dockerfile` installs the package in a slim Python image and runs as UID 10001. `docker-compose.yml` maps the API port, supplies environment defaults, mounts persistent data, and checks `/health`. Build and run with `docker compose up --build -d`; check `docker compose ps` for `(healthy)`.

`.github/workflows/ci.yml` triggers on push and pull request, sets read-only repository contents permission, installs `.[dev]`, runs Ruff and pytest, and builds a Docker image. A remote CI result is not claimed unless a push or pull request is actually run.

## Trade-offs to explain

- Round robin gives teams recurring placement turns; priority aging limits starvation. Neither preempts running work.
- Feasible-job skipping prevents a blocked large request from stopping smaller schedulable work. Scale-out lowers queue delays but reaches the ten-node limit and raises idle/minimum billing cost.
- Strict team-dedicated nodes protect isolation but reduce utilization relative to cross-team packing.
- FIFO is simpler and can have slightly lower mean/tail wait on this particular trace, while the improved round-robin benchmark trades a small wait increase for lower total spend. Inspect generated per-team percentiles; p95/p99 remain substantial.
- The provider model is seeded and useful for repeatable comparison, but its failure distributions are synthetic rather than cloud-calibrated.

## A reasonable live-change walkthrough

For a priority change, start in `_priority_key`, add a focused test for queue order/aging, run the relevant tests and full suite, then rerun the deterministic trace and regenerate the reports. For a provider change, inspect `FakeProvider`, its transition tests, billing, and restart behavior together. Avoid changing several of those behaviors in one live edit.
