# Final submission review

## Verdict

The application, tests, replay, and container passed local verification. The project is a technically verified release candidate, but external submission is not complete: no remote is configured or published, active development hours were not tracked, and no remote GitHub Actions run exists. The candidate supplied a start time of 2026-11-27 03:08 Asia/Kolkata and said work was ongoing; this review records its finish separately in the README. The actual active-hours total cannot be inferred from elapsed wall time. Do not claim the assignment's three-hour cap was met.

This review read `reference/Take_Home_Exercise.docx` directly. The source says stakeholder statements are opinions, not requirements. Fairness and cost reporting are requirements with unspecified policies; strict team isolation is a chosen response to the security opinion. Interruptible nodes are optional. The 10-node maximum, simulated clock, idempotency, restart, API, trace report, and Pipeline/delivery requirements are explicit.

## Requirement compliance

| Area | Source requirement | Evidence | Result |
|---|---|---|---|
| Submission and idempotency | Submit team, supported GPU count, estimate and priority; repeated client key must not duplicate a job. | `JobCreate`, `Broker.submit`, unique idempotency key, API smoke and `test_api.py`. | Pass |
| Scheduling and allocation | Place on a fitting node or launch one; keep working after `CapacityUnavailable`. | `Broker.schedule`, baseline/fair/FIFO dispatch, cached GPU reservations, `FakeProvider.launch_node`, persisted retry deadline. | Pass |
| Provider and node limits | Simulate node types/pricing, startup/readiness failures, capacity bursts, optional interruption, maximum 10 live nodes. | `FakeProvider`; provider and 10-node regression tests; latest trace max was 6/10/10. | Pass |
| Idle reaper | Terminate after more than configurable N idle minutes. | `Broker._reap_idle_nodes`; boundary is N minutes plus one simulated second; strict-boundary regression test. | Pass |
| Lifecycle and cancellation | Queue, run, succeed/fail/cancel; queued and running cancellation. | `Broker.cancel`, `_finish_job`, lifecycle events; unit/API and fresh-environment smoke checks. | Pass |
| Fairness | Choose and justify a policy. | Per-team round robin, high/normal/low priority, 15-minute aging, feasible-job skipping, scale-out, retry guard; sustained backlog, priority, aging, node-cap and isolation tests. | Pass; policy is documented |
| Cost reporting | Per-team GPU-hours and cost for a window, including idle cost. | `Broker.costs`, actual elapsed GPU-hours, team-owned full node cost, idle cost; endpoint and trace tests. | Pass |
| Restart safety | Preserve jobs, nodes, simulated time and costs. | Persisted `SimulationState`, assignments/events/billing; Compose restart retained a RUNNING job and its node, then continued billing. | Pass locally |
| Replay | Per-team wait percentiles and total cost; compare one alternative. | Baseline, improved round robin and FIFO use the same trace hash/config/seed and fresh DBs; generated JSON/CSV/Markdown include per-team p50/p95/p99. Invalid rows are retained and counted but not scheduled. | Pass; current metrics differ from preserved reference as explained below |
| HTTP API | Submit/get/cancel/list queue/nodes/costs. | All routes in `app/api/routes.py`; fresh-environment smoke checked health, submit, idempotency, get/list/queue/nodes, cancel, advance and cost. | Pass |
| Pipeline/delivery | Package, ship and operate; repository contents and tests runnable within ten minutes. | Dockerfile, Compose health/volume, push/PR workflow, clean venv install/test/API smoke and restart test. | Pass locally; remote workflow not run |

The source's â€œwithin 10 minutesâ€ ML-engineer preference and Finance/security/Platform statements are stakeholder opinions. High priority orders queued work but does not preempt running jobs. Cross-team node isolation is retained deliberately, although the source does not require it. Interruptible capacity remains optional.

## Verification commands and actual outputs

Commands were run from the project root. `output/baseline/replay.json` and `.csv` were preserved; the current replay regenerated `output/replay.json`, `output/replay.csv`, and this report's linked [benchmark summary](BENCHMARK.md).

| Check | Command | Actual result |
|---|---|---|
| Clean Python environment | `python -m venv <temp>` then `python -m pip install -e ".[dev]"` | Install succeeded in 50.1 seconds; this host used its local pip wheel cache. |
| Ruff | `ruff check app tests` and `ruff format --check app tests` | Both passed; 18 Python files already formatted. Repeated in the isolated venv after the final code change. |
| Tests | `pytest -q` | **24 passed**, one third-party Starlette/httpx deprecation warning, 1.89 seconds in the final run. Isolated venv also passed all 24 after the final code change. |
| Fresh-environment API smoke | Uvicorn from the isolated venv with a temporary SQLite database | Health `ok`; job create/replay idempotency; get/list/queue/nodes; queued cancellation; simulated advance to RUNNING; costs; running cancellation all succeeded. Clean venv/install/test/Ruff/API total: **56.1 seconds**. |
| Docker build and Compose | `docker compose -p gpu-broker-final-review build` and `up -d` | Final-source image build succeeded; package installation took 15.8 seconds. Current-source Compose endpoint returned health `ok`; a submitted job remained retrievable after container restart. Test-only project volume/network/container were removed afterward. |
| Compose persistence | Restarted `broker`, fetched the same job/node, advanced 60 simulated seconds | Job remained `RUNNING`, node assignment persisted, cost rose from `$0.166667` to `$0.183333`; health returned to `healthy`. Test-only project volume/network/container were removed afterward. |
| Final trace replay | `python -m app.trace_replay --trace data/01a_trace.csv --out-dir output --seed 17` | Completed: 494 input records, 492 valid jobs, 2 invalid records; report consistency and policy fields validated. |
| Dataset unchanged | SHA-256 of `data/01a_trace.csv` before and after replay | `9be604ab57c053e1398ca2f56164db1a4c7112cbb3e4bbf29ab602bcd97b51bb` both times. |
| Report consistency | Parsed JSON/CSV and compared Markdown to `render_markdown_summary(JSON)` | Passed: 3 overall rows, 15 team rows, 1,476 per-job rows, 2 invalid rows; Markdown exactly matches generated JSON. |
| Security/source scan | Searched source/docs/config for credential patterns, local machine paths, `.env`, database and log files | No credential-pattern/local-path matches; `.env.example` contains configuration defaults only. No database or local log files are included. `northwind_gpu_broker.egg-info` is ignored generated metadata. |

The total clean-environment install/check/smoke took under one minute on this host; Compose build/start/health/restart checks also completed in under a minute. These are local timings, not guarantees for another network or machine.

## Replay: preserved reference and final observed results

All current policies used trace SHA-256 `9be604ab57c053e1398ca2f56164db1a4c7112cbb3e4bbf29ab602bcd97b51bb`, seed 17, idle timeout 600 seconds, interruptible nodes disabled, the same fake-provider node types and a fresh database/default clock per policy. Each processed the same 492 valid records; 443 succeeded, 31 failed and 18 were cancelled. The two invalid requests (CSV lines 88 and 393: 3 and 16 GPUs) remain reported and excluded from all scheduling/job totals. Total GPU-hours are 2,103.70 for each policy.

| Policy | Result set | Mean wait (min) | p50 | p95 | p99 | Cost | Idle cost | GPU-hours | Utilization | Max nodes |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline round robin | Preserved reference | 1,226.149 | 882.000 | 3,188.217 | 5,097.000 | $2,988.89 | $141.38 | 2,103.70 | not in archived schema | 6 |
| Baseline round robin | Final replay | 1,311.296 | 1,043.017 | 3,354.217 | 5,213.017 | $3,021.12 | $147.59 | 2,103.70 | 76.1225% | 6 |
| Improved round robin | Supplied reference | 68.533 | 8.000 | 262.000 | 284.133 | $2,943.30 | $225.13 | 2,103.70 | 77.8615% | 10 |
| Improved round robin | Final replay | 66.548 | 8.000 | 256.700 | 279.133 | $2,937.77 | $220.03 | 2,103.70 | 77.9749% | 10 |
| FIFO | Supplied reference | 65.684 | 8.000 | 254.633 | 274.217 | $3,003.99 | $217.36 | 2,103.70 | 76.2915% | 10 |
| FIFO | Final replay | 74.205 | 8.000 | 287.633 | 305.217 | $3,020.41 | $223.88 | 2,103.70 | 75.7507% | 10 |

The archived baseline schema predates utilization reporting, so its node utilization is unavailable in the preserved artifact. Other preserved reference values are in `output/baseline/replay.json` and `.csv`.

The observed difference was investigated. Between the preserved run and this release review, the idle reaper was corrected from terminating at exactly N minutes to terminating strictly after N minutes (N + one simulated second). At the ten-node cap, keeping a node alive for that extra second can change whether a launch fits; that changes later provider RNG consumption and subsequent queue waits/costs even with the same trace and seed. The current results are reproducible under the corrected rule; the earlier reference files were not overwritten. This boundary correction slightly improves the current improved-round-robin result, while worsening the current baseline and FIFO waits. Current improved round robin has lower mean wait and total spend than current FIFO, but its p95/p99 are still about 4.3/4.7 hours. Strict isolation, increased idle cost over baseline, and use of all ten nodes remain material trade-offs.

## Production-code review and known risks

No unnecessary app module or credential was found. API sessions close in dependency cleanup; the application engine is disposed at lifespan shutdown; trace engines are disposed in a `finally` block, including when a policy run fails. State and RNG persistence support deterministic restarts. Provider and broker timestamps are normalized as UTC. The main remaining risks are:

- No distributed/concurrent scheduler lock: concurrent API workers or replicas may race between queue inspection and launch/assignment. The supported deployment is a single process.
- SQLite `create_all` is not a schema migration strategy; backups and future schema changes need an explicit migration plan.
- There is no authentication/authorization. The service is a local assessment simulation, not an internet-facing service.
- Dependency ranges and the `python:3.11-slim` tag are not locked to immutable versions, so future builds can resolve newer compatible packages/base image contents.
- Synthetic provider rates are seeded approximations, not calibrated cloud data; the 3% and 5% rates are not statistically validated by tests.
- No remote GitHub Actions execution was available; the workflow was reviewed and its commands were run locally.
- The candidate's active development hours, including AI assistance, remain unrecorded. Do not infer them from the start/finish elapsed window.

## Git and submission status

The project initially had no independent Git directory and was nested under `C:\Users\ankit`, an unrelated repository with unrelated staged files. That parent repository was not modified or committed. A standalone `main` repository was initialized in this project. Commit `f1e3cdf` records the honest current-state snapshot; the following review commit records the final verification. No historical commits or dates were fabricated. No remote is configured and nothing was pushed. A local `submission.bundle` was generated and verified as an offline submission artifact.

To verify or recreate the bundle:

```bash
git bundle verify submission.bundle
# Recreate after any committed changes:
git bundle create submission.bundle --all
git bundle verify submission.bundle
```

For public submission, create a public HTTPS repository on GitHub/GitLab/Bitbucket and run the `git remote add origin ...` and `git push -u origin main` commands in README. Publishing remains the candidate's action.

## Submission checklist

- [x] Original assignment reviewed; mandatory requirements separated from opinions/optional features.
- [x] Tests, Ruff, clean venv installation, API endpoints, Docker build, Compose health and restart persistence checked.
- [x] Current replay generated; baseline artifact preserved; trace unchanged; metric discrepancy explained.
- [x] Local Git commits and bundle created without fabricated history; no remote push.
- [ ] Candidate supplies actual active hours (including AI-assisted time) and confirms whether the three-hour cap was met.
- [ ] Candidate publishes to a public HTTPS remote **or** sends the verified bundle; no publication was performed here.
- [ ] Candidate reviews the code and is prepared to explain/change it live.
