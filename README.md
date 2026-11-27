# Northwind Labs Shared GPU Job Broker

A locally runnable simulation of a shared GPU service. It accepts jobs over HTTP, schedules them on simulated GPU nodes, persists all state in SQLite, and replays the supplied workload trace against the preserved baseline, improved scheduler, and FIFO. It never contacts a cloud provider or requires a real GPU.

## Problem statement

Machine-learning teams submit GPU jobs to a shared service. The broker must place jobs on finite rented nodes, keep teams fair, recover from provider failures, preserve state across restarts, and attribute infrastructure and idle costs to teams. The supplied trace is synthetic and includes invalid GPU requests; the replay reports those rather than scheduling them.

## Technology stack

Python 3.11+, FastAPI/Pydantic, SQLAlchemy, SQLite, a deterministic in-process fake provider, pytest, Ruff, Docker, Docker Compose, and GitHub Actions. The service is a single-process simulation; it does not connect to a cloud provider or execute GPU workloads.

## Architecture

```mermaid
flowchart LR
    Client[HTTP client or replay CLI] --> API[FastAPI routes and Pydantic schemas]
    API --> Broker[Broker simulation engine]
    Replay[Trace replay CLI] --> Broker
    Broker --> Scheduler[Fair or FIFO scheduler]
    Broker --> Provider[Deterministic fake provider]
    Broker --> Reaper[Idle node reaper]
    Broker --> Costs[Cost and GPU-hour accounting]
    Scheduler --> DB[(SQLite: jobs, nodes, assignments, events, clock, billing)]
    Provider --> DB
    Reaper --> DB
    Costs --> DB
```

### Component responsibilities

- `app/api`: HTTP routes and validated schemas.
- `app/services/broker.py`: job lifecycle, scheduler, simulated event loop, idle reaper, and cost reports.
- `app/services/provider.py`: deterministic launch, capacity, readiness, and reclamation behavior.
- `app/db`: SQLAlchemy schema and SQLite setup.
- `app/trace_replay.py`: chronological replay, policy isolation, statistics, and output generation.

## Scheduling and fairness

The default policy keeps a logical queue per team and interleaves teams in round-robin order. Within a team's queue, high, normal, and low priorities are ordered first, with submission time and job ID as tie-breakers. Every 15 minutes of waiting promotes a job by one priority level, so a job eventually reaches the front even if newer work continues to arrive. The scheduler scans past work that cannot fit and continues placing feasible jobs. When no team-owned node has room, it can request another suitable node while respecting the ten-alive-node limit. A failed capacity request sets one persisted retry deadline to prevent duplicate launch attempts. Running jobs are not preempted.

Nodes are team-bound while alive. A scheduler places jobs only on READY or STARTING nodes belonging to the same team and only when the node has enough unreserved GPUs. The smallest compatible node type is selected. The broker never co-locates active jobs from different teams. This strict isolation can strand free GPUs and increase infrastructure cost; idle and minimum-billing cost stays attributed to the reserved team. Scale-out can reduce wait while increasing idle and minimum-billing cost, so both are reported.

## Lifecycle and provider model

Job lifecycle: `QUEUED -> RUNNING -> SUCCEEDED`, with supported terminal transitions to `CANCELLED` and `FAILED`. Every transition is recorded. Cancellation is immediate for queued work; running work records elapsed execution time. Trace failed and cancelled rows execute for their `actual_minutes`, then reach the corresponding terminal state.

Node lifecycle: `STARTING -> READY -> TERMINATED`, with `STARTING -> FAILED` for readiness failures and `READY -> TERMINATING -> TERMINATED` for reclamation. Launch requests start billing immediately. The fake provider supports `gpu-s` (1 GPU, $1.00/hour), `gpu-m` (4 GPUs, $4.50/hour), and `gpu-l` (8 GPUs, $8.50/hour), a ten-node alive limit, seeded readiness delays and failures, capacity errors with bursts, and optional interruptible pricing/reclamation.

Simulation time is UTC and advances only through trace replay or `POST /simulation/advance`. No wall-clock sleeping is used.

High priority orders queued jobs but does not interrupt running work. The assignment labels stakeholder statements as opinions rather than requirements; strict team isolation is a deliberate security choice with a utilization and cost trade-off, while interruptible nodes remain optional.

## Cost accounting

Each node is billed from launch request through termination, with a 10-minute minimum and per-second cost after that. Interruptible nodes use 35% of normal price. Cost queries compute an active node's accrued interval without inserting duplicate ledger entries; final intervals are persisted once with a unique node interval constraint. The node's reserved team receives all node cost. Idle cost is the billable interval less assigned job intervals, including readiness, idle, and any minimum billing tail. GPU-hours equal requested job GPUs multiplied by actual running time.

## Persistence and recovery

SQLite stores jobs, nodes, historical assignments, job/node lifecycle events, billing intervals, simulation time, random provider state, and scheduling cursor/retry state. The API recreates missing tables on startup and restores simulation state from the database. Docker Compose mounts `/data` as a named volume.

## Assumptions and design trade-offs

Implementation assumptions are listed in [ASSUMPTIONS.md](docs/ASSUMPTIONS.md); isolation, fairness, scaling, and billing trade-offs are explained in [TRADEOFFS.md](docs/TRADEOFFS.md). Strict team isolation can leave GPU capacity idle, while starting additional nodes can lower wait at higher idle and minimum-billing cost.

## HTTP API

FastAPI publishes the OpenAPI schema at `/docs` and `/openapi.json`.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/jobs` | Submit a job; accepts an optional `idempotency_key` in the body or `Idempotency-Key` header |
| `GET` | `/jobs/{job_id}` | Read one job |
| `POST` | `/jobs/{job_id}/cancel` | Cancel queued or running work |
| `GET` | `/jobs` | Paginated job listing; optional `status` and `team` filters |
| `GET` | `/queue` | Paginated queued jobs |
| `GET` | `/nodes` | Paginated provider node listing |
| `GET` | `/costs` | Cost and GPU-hours by team; optional ISO datetime `start` and `end` |
| `GET` | `/health` | Process health check |
| `POST` | `/simulation/advance` | Advance simulated time by a positive number of seconds |

Example submission:

```bash
curl -X POST http://localhost:8000/jobs \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: vision-2025-001' \
  -d '{"team":"vision","gpus":2,"estimated_minutes":45,"priority":"high"}'
```

Example time advancement:

```bash
curl -X POST http://localhost:8000/simulation/advance \
  -H 'Content-Type: application/json' -d '{"seconds":600}'
```

Errors use JSON objects with an `error` code and message or validation details. Invalid fields return 422, unknown jobs return 404, and terminal job cancellation returns 409.

## Local installation

Requires Python 3.11 or newer.

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -e ".[dev]"
uvicorn app.api.routes:app --reload
```

The service listens on `http://127.0.0.1:8000`. Configuration variables and defaults are listed in `.env.example`. The local default database is `./broker.db`.

## Docker

```bash
docker compose up --build
```

To set values from `.env.example`, copy it to `.env` and run `docker compose --env-file .env up --build`. Compose persists data in the `broker-data` volume. The container runs as an unprivileged user and has an HTTP health check.

## Trace replay and policy comparison

```bash
python -m app.trace_replay --trace data/01a_trace.csv --out-dir output --seed 17
```

This writes `output/replay.json` and `output/replay.csv` with overall, per-team, per-job, and invalid-record rows, plus a Markdown report at `docs/BENCHMARK.md`. It also prints a terminal summary. Input is sorted by parsed UTC submission time and original row number; duplicate-looking rows remain separate jobs. Unsupported or malformed records appear in the invalid report and CSV and are counted separately, but are excluded from submitted jobs and scheduling. The baseline policy preserves the prior round-robin implementation; the improved scheduler and FIFO run on the same valid trace and provider configuration.

Each policy receives a fresh in-memory database, same trace fingerprint, seed, provider settings, and initial simulation state. Reports include per-team submitted/succeeded/failed/cancelled jobs, average/p50/p95/p99 wait, GPU-hours, infrastructure cost, and idle cost. Overall results include submitted and invalid counts, outcomes, total cost and GPU-hours, average/p50/p95/p99 wait, average node utilization, and maximum concurrent nodes. Wait includes all jobs that started, including those later failed or cancelled. Percentiles use the same nearest-rank calculation for every policy. GPU-hours use requested GPUs multiplied by actual running hours. Utilization is total GPU-hours divided by node capacity-hours from launch request through termination or replay end; startup is included, minimum-billing tails are excluded.

### Measured benchmark

The current report is generated from replay results; benchmark values are not maintained by hand. Run the command above after code, trace, seed, or provider-setting changes. It records the trace SHA-256, provider configuration, invalid-record treatment, policy metrics, and per-team results. Historical pre-change results remain available in `output/baseline/`; see [the generated benchmark report](docs/BENCHMARK.md).

Current results from the generated report are summarized below; the per-team breakdown and invalid rows are in [BENCHMARK.md](docs/BENCHMARK.md).

| Policy | Mean wait (min) | p50 | p95 | p99 | Total cost | Idle cost | GPU-hours | Utilization | Max nodes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline round robin | 1311.296 | 1043.017 | 3354.217 | 5213.017 | $3021.12 | $147.59 | 2103.700 | 76.123% | 6 |
| Improved round robin | 66.548 | 8.000 | 256.700 | 279.133 | $2937.77 | $220.03 | 2103.700 | 77.975% | 10 |
| FIFO | 74.205 | 8.000 | 287.633 | 305.217 | $3020.41 | $223.88 | 2103.700 | 75.751% | 10 |

Improved round robin has lower mean wait and lower total spend than FIFO, while its p95 and p99 remain much higher than its median. It reaches the 10-node limit and incurs higher idle cost than the archived baseline. The strict "more than N minutes" idle-reaper boundary adds one simulated second before termination; under the ten-node cap this can shift node-release timing and seeded provider events, so current replay values differ from the preserved pre-boundary baseline. Historical baseline artifacts remain unchanged for comparison.

## Tests and CI

```bash
ruff check app tests
ruff format --check app tests
pytest -q
docker build -t northwind-gpu-broker:local .
```

Tests cover submission/idempotency/validation, allocation and team isolation, priority, startup and failure, capacity retry, cancellation and completion, reaping and billing, interruptible reclamation, persistence, API behavior, and trace replay isolation. GitHub Actions runs formatting/lint checks, tests, and a Docker build.

CI runs on pushes and pull requests using Python 3.11. To mirror the workflow locally, run the commands above and then `docker build -t northwind-gpu-broker:local .`.

## Git submission

This project had no independent Git history when the release review began; its parent directory belongs to an unrelated repository. A local project repository has been initialized with a truthful snapshot and review commits. Earlier work history was not reconstructed. To submit without publishing, create a bundle:

```bash
git bundle create submission.bundle --all
git bundle verify submission.bundle
```

To publish, first create a public repository on GitHub, GitLab, or Bitbucket, then add its HTTPS URL and push the `main` branch:

```bash
git remote add origin https://github.com/<account>/<repository>.git
git push -u origin main
```

No remote publication is performed by this project workflow.

## Known limitations

- This is a single-process simulation. It does not coordinate concurrent worker processes or multiple API replicas.
- API simulation time is manual; no background timer advances jobs automatically.
- SQLite is intended for local execution, not a high-write production scheduler.
- Provider distributions approximate the brief and are seeded for repeatable runs; they are not calibrated against a real cloud provider.
- Active development hours, including AI-assisted work, were not tracked and must be supplied by the candidate before submission. The three-hour cap is not claimed as met.

## Future improvements

Add configurable per-team quotas, scheduler and provider event queues, a migration framework, stronger concurrent scheduling coordination, richer request tracing, and a separate cost ledger API.

## AI tools used

OpenAI Codex assisted with repository inspection, architecture planning, implementation, test creation, trace replay, and documentation. The candidate should review and understand the implementation and complete the development-time field before submission.

## Candidate development time

- Start: 2026-11-27 03:08 Asia/Kolkata (candidate reported).
- Finish: 2026-11-27 17:22 Asia/Kolkata (final review completion; candidate work may have continued separately).
- Active hours, including AI-assisted work: not tracked in the repository and not inferred from wall-clock elapsed time. Candidate must enter the actual total before submission.
- The three-hour cap is not claimed as met; the reported start and ongoing work span more than three wall-clock hours.
