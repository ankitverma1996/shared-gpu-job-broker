# Historical compliance audit (superseded)

> **Historical record only.** This audit captures an earlier implementation and report schema. Its readiness verdict, requirement statuses, gaps, and benchmark figures are not current. It is superseded by the [final submission review](FINAL_SUBMISSION_REVIEW.md), which records the later fixes and final verification. Retained only to preserve the audit trail.


**Original audit assessment (pre-fairness changes):** not ready for submission yet. The findings below record the state at the time of the audit and are retained as an audit trail.

## Follow-up: fairness implementation

The targeted scheduler follow-up addressed the scale-out and head-of-line findings in the original audit. Fair and FIFO scheduling now skip infeasible jobs, dispatch from a per-team round-robin queue (fair policy), age waiting jobs, launch suitable team-owned capacity up to the ten-node limit, and persist a shared retry deadline after capacity failures. Strict cross-team isolation remains enforced. Replay now emits named per-team p50/p95/p99 and maximum concurrent nodes. Regression coverage includes sustained multi-team/backlog dispatch, feasible-job skipping, priority/aging, launch retry uniqueness, node limit, isolation, and persisted restart recovery. See [BENCHMARK.md](BENCHMARK.md) for the new results and [TRADEOFFS.md](TRADEOFFS.md) for the utilization and cost trade-off.

The original audit's delivery findings about Git history, submission procedure, and candidate-reported development hours are independent of this scheduler task and remain as stated below. No candidate time has been inferred.

No production code was changed during this audit. Test-only coverage was added for capacity bursts/recovery, the 10-node cap, the exact readiness timeout, a running job's restart recovery and continued billing, and trace failure/cancellation durations.

## Source and method

I read all text and tables in `reference/Take_Home_Exercise.docx`, including its clarifications and delivery instructions, inspected the application, tests and documentation, ran the full replay, checked the CSV records, and ran the tests and local container workflows. The DOCX says stakeholder statements are opinions rather than requirements; the security statement is therefore a design choice the candidate must justify, not a separate mandatory clause in the source document.

Status meanings: **PASS** meets the source requirement with implementation evidence; **PARTIAL** works in part or has a material gap; **FAIL** a required delivery item is absent; **NOT VERIFIED** cannot be established from the repository or local checks.

**Passed:** 1, 2, 4, 6, 7, 8, 9, 10, 11, 13–19, 22–24. **Partial:** 3, 5, 12, 20, 21. **Failed:** 25, because required Git history and submission instructions are absent. Candidate development hours and a remote CI run are **NOT VERIFIED**.

## Requirement compliance matrix

| Requirement | Source requirement | Implementation evidence | Test evidence | Status | Gap |
|---|---|---|---|---|---|
| 1. Job submission | Submit team, 1/2/4/8 GPUs, estimate, priority; return job ID. | `app/api/schemas.py:9` `JobCreate`; `app/services/broker.py:86` `Broker.submit`. | `tests/test_api.py::test_job_endpoints_and_idempotency`; `tests/test_broker.py::test_submission_idempotency_and_validation`. | PASS | — |
| 2. Client idempotency | Repeated client key must not create another job. | Unique `Job.idempotency_key` in `app/db/models.py:16`; duplicate lookup in `Broker.submit`. | API and broker idempotency tests above. | PASS | — |
| 3. Scheduling and compatible allocation | Place queued jobs on nodes with free GPUs; launch a fitting node if needed; keep working through provider failure. Provider operations are named `launch_node(type)` and `terminate_node(node_id)`. | `app/services/broker.py:183` `schedule`, `:239` `_next_job`, `:261` `_start_ready_assignments`; `app/services/provider.py:40,84`. | `test_team_isolation_and_gpu_capacity`, `test_startup_and_completion_lifecycle`, `test_provider_seeded_capacity_retry_and_readiness_failure`. | PARTIAL | When any same-team STARTING/READY node has enough *total* GPUs, `reserved_same_team` makes the scheduler `break` even if that node is full. It will not add another same-team node for a queued workload. That can serialize a team's jobs. The `break` also blocks later schedulable jobs/teams. Provider method signatures include team/current time (`launch_node(node_type, team)`, `terminate_node(node, now)`) instead of the DOCX sketch's signatures. |
| 4. CapacityUnavailable bursts | Capacity errors can cluster; service should keep working. | `app/services/provider.py:40` `launch_node` models a 4% initial error and a 45% error chance during a two-minute burst; `Broker.schedule` records a 60-second simulated retry. | `test_provider_seeded_capacity_retry_and_readiness_failure` covers a two-error burst and eventual retry. | PASS | Replay output does not expose incident counts, so their contribution to benchmark waits cannot be measured from saved results. |
| 5. Readiness 4–8 minutes | A successful launch becomes ready in 4–8 simulated minutes. | `app/services/provider.py:72` uses `randint(4, 8)`. | `test_startup_and_completion_lifecycle` now asserts the generated delay is in that interval. | PASS | — |
| 6. Readiness failure around 3% after 15 minutes | About 3% fail readiness at minute 15. | `app/services/provider.py:61-74`; `:102-113`; failure nodes stay STARTING until minute 15. | `test_readiness_failure_occurs_at_fifteen_minutes` checks the exact 900-second transition with a deterministic seed. | PASS | The test verifies one seeded failure, not the aggregate 3% rate across many launches. |
| 7. Maximum 10 alive nodes | No more than 10 nodes may be alive simultaneously. | `FakeProvider.launch_node` counts STARTING, READY and TERMINATING nodes and rejects launch 11. | `test_provider_enforces_ten_alive_node_limit`. | PASS | — |
| 8. Same-team sharing | Jobs may share a node when free GPU capacity permits. | `Broker.schedule` reserves GPU counts and places compatible same-team jobs together. | `test_team_isolation_and_gpu_capacity` places 2-GPU and 1-GPU jobs on one 4-GPU node. | PASS | Scale-out when that node becomes full is the separate gap in item 3. |
| 9. Cross-team isolation | The DOCX presents this as a Security stakeholder opinion and says stakeholder statements are not requirements. | Nodes carry a team reservation; scheduler compatibility requires `node.team == job.team`; README documents the utilization/cost impact. | `test_team_isolation_and_gpu_capacity` verifies a different team receives a different node. | PASS | This is a conservative policy choice, not a mandatory source requirement. Reassess its cost/latency impact with the employer's scoring priorities. |
| 10. Configurable idle reaper | Terminate a node with no running work after configurable N minutes. | `app/core/config.py` exposes `IDLE_TIMEOUT_SECONDS`; `Broker._reap_idle_nodes` at `app/services/broker.py:409`. | `test_idle_reaper_and_minimum_billing`. | PASS | The implementation also protects nodes with assigned queued work, a documented conservative interpretation. |
| 11. Job lifecycle and cancellation | Queued → running → succeeded/failed/cancelled; cancel queued or running work. | `Broker._finish_job`, `Broker.cancel`, and persisted `LifecycleEvent` rows. | `test_startup_and_completion_lifecycle`, `test_queued_and_running_cancel`, API cancel check. | PASS | — |
| 12. Fairness between teams | Choose and justify a reasonable fairness policy. | `Broker._next_job` uses priority-aware team round robin; policy is documented in README and `docs/TRADEOFFS.md`. | `test_fair_scheduler_rotates_teams_before_prioritizing_within_team`; trace compares it with FIFO. | PARTIAL | The unit test exercises the selection helper, not sustained multi-team queue behavior. Team scale-out blocking limits the fairness policy's effect under a team's backlog. |
| 13. GPU-hours and cost attribution | Requested GPUs × actual run time; cost and idle time attributed per team for a window. | `Broker.costs` and `_running_seconds` in `app/services/broker.py:452,482`; idle time is charged to the node's reserved team. | `test_cost_reporting_attributes_team_and_gpu_hours`, billing tests, replay. | PASS | — |
| 14. Billing begins at launch | Charge from the launch request even during startup. | `Node.requested_at` is set in `FakeProvider.launch_node`; cost intervals begin there; live interval is recalculated after restart. | `test_running_job_restart_recovers_assignment_and_continued_billing`; Compose restart check below. | PASS | — |
| 15. Ten-minute minimum and per-second billing | Apply $10-minute minimum, then per-second price. | `Broker._record_billing` and `Broker.costs`; unique `BillingInterval` avoids duplicate close entries. | `test_idle_reaper_and_minimum_billing`; `test_per_second_billing_and_idempotent_billing_interval` checks 900 seconds = $0.25 at $1/hour and one ledger row. | PASS | — |
| 16. Optional interruptible price | Optional nodes cost 35% of standard rate. | `FakeProvider.launch_node` multiplies price by `0.35` when enabled by configuration. | `test_interruptible_pricing_and_reclamation_notice`. | PASS | Disabled by default, as the source makes interruptible use optional. |
| 17. Reclamation notice and rate | Two minutes' notice; about 5% of interruptible node-hours reclaimed. | Exponential time with mean 20 hours in `FakeProvider.launch_node`; transition through TERMINATING for two minutes; running jobs fail on termination. | `test_interruptible_pricing_and_reclamation_notice` forces and checks the notice and failed-job behavior. | PASS | Test checks behavior, not the long-run reclamation rate. README documents that limitation. |
| 18. Restart safety | Restore jobs, nodes, simulation time and cost history; live nodes continue billing. | `SimulationState`, job/node/assignment/event/billing models in `app/db/models.py`; `Broker.__init__` restores clock/RNG; costs use persisted launch time. | `test_running_job_restart_recovers_assignment_and_continued_billing`; manual Compose restart preserved RUNNING state and billing. | PASS | Automated test reuses the persisted SQLite session; process restart itself was verified with Compose, not an automated test. |
| 19. HTTP API | Submit/get/cancel/list jobs and queue/nodes/costs; document API. | `app/api/routes.py:85-199` implements health, jobs, queue, nodes, costs, simulation advance; FastAPI serves OpenAPI docs. | `tests/test_api.py` exercises health, submit, idempotency, get, queue, cancel and validation. Compose smoke submitted a job. | PASS | `/nodes` and `/costs` route response shapes are not directly asserted by the API test. |
| 20. Trace replay | Replay all rows chronologically; failed/cancelled consume actual minutes; estimate is scheduling information; preserve invalid outcomes. | `app/trace_replay.py:23` parses/normalizes/sorts; `:127` runs isolated policies; `:180` emits JSON/CSV. `Broker._finish_job` uses trace actual duration. | `tests/test_trace_replay.py::test_replay_sorts_preserves_duplicate_rows_and_reports_invalid` checks duplicates, invalid rows, failed/cancelled outcome and actual durations. Full supplied trace ran. | PARTIAL | The trace runner passes `actual_minutes` and `outcome` into `Broker.submit` before `schedule()` runs. `schedule()` currently does not read either field, but they are present on the scheduler-visible `Job`. The scheduler also does not currently use estimated duration for placement. Keep actual/outcome in a separate completion schedule to enforce the stated information boundary. |
| 21. Per-team p50/p95/p99 wait | Report wait percentiles per team. | `summarize` in `app/trace_replay.py:73` emits per-team median and p95 only. | Metrics below were independently derived from the generated job-level CSV with nearest-rank percentiles. | PARTIAL | p50 is represented only as `median_wait_minutes`; per-team p99 is absent from `replay.json`. The generated audit table cannot replace the missing CLI/API output. |
| 22. Total infrastructure cost | Report total cost for the trace. | `summarize` includes `total_infrastructure_cost`; `Broker.costs` returns window totals. | Full replay generated both policy totals below. | PASS | — |
| 23. Alternative policy comparison | Compare chosen policy against one alternative. | `run_policy` creates a fresh in-memory database for each policy and seeds both with the same provider settings. | Full replay under priority round robin and FIFO; same valid job count, outcomes and GPU-hours. | PASS | Individual provider event streams diverge after policies make different launch decisions, which is expected for seeded simulations. |
| 24. Pipeline / delivery | Make service packageable and operable; source assigns this about 45 minutes of the candidate's three-hour work. | `Dockerfile`, `docker-compose.yml`, `.env.example`, `pyproject.toml`, `.github/workflows/ci.yml`, README and `docs/OPERATIONS.md`. | Clean venv dependency installation took 47.8 seconds; final clean-environment lint and 17-test run passed in 1.25 seconds. Docker build succeeded; Compose health, submit, restart recovery and continued billing succeeded. | PASS | CI workflow is locally mirrored; no remote GitHub Actions run exists. |
| 25. Documentation, Git history and submission | Explain decisions, record real time, commit in small unsquashed steps, submit a public repo link or `git bundle`; do not submit a ZIP. | README and three docs explain architecture/operation/tradeoffs. `README.md:155` still has a candidate-time placeholder. No `.git` directory is present; README has no public-repo/bundle submission instructions. | Repository inspection found no local Git history to audit. | FAIL | Documentation is substantive, but the required Git history and submission instructions are absent. Candidate start/finish/actual hours are not known and must not be fabricated. |

## Trace validation and findings

The source CSV has 494 data rows with the required seven columns. Every timestamp parses; all timestamps are UTC `Z`. The input has 15 adjacent out-of-order timestamp transitions and 13 repeated full rows. `parse_trace` sorts by timestamp and original line number and does not deduplicate.

Rows 88 and 393 request 3 and 16 GPUs. Both are retained in `invalid_rows` and in the CSV output with an explicit unsupported-GPU reason; neither is scheduled. The other 492 records have supported GPUs, valid priorities/outcomes, and positive durations. The two invalid rows both have succeeded outcomes. Thus replay counts are 443 succeeded, 31 failed and 18 cancelled. Every accepted row started; failed/cancelled rows were included in wait, run time, GPU-hours and cost using `actual_minutes`.

The current job-level output includes `trace_outcome`, making original outcomes visible. The scheduler policy functions use team, GPU count, priority, submission time and node capacity, not actual duration. However, actual duration is stored on the same `Job` before scheduling, so the information boundary is not enforced by data separation.

### Per-team wait percentiles

These values were calculated from each policy's generated job-level `replay.csv`, using nearest-rank p50/p95/p99. Counts include failed and cancelled jobs because each accepted job started. They are included here for audit; only the per-team p50 label and p99 field are missing from the generated summary JSON.

| Policy | Team | Jobs | p50 wait (min) | p95 wait (min) | p99 wait (min) |
|---|---|---:|---:|---:|---:|
| Round robin | forecast | 64 | 237.000 | 1,611.000 | 1,906.000 |
| Round robin | nlp | 83 | 307.000 | 882.000 | 954.000 |
| Round robin | platform | 25 | 4.000 | 39.000 | 84.000 |
| Round robin | speech | 56 | 248.000 | 1,834.000 | 1,954.000 |
| Round robin | vision | 264 | 1,889.117 | 3,312.000 | 5,193.000 |
| FIFO | forecast | 64 | 6,874.000 | 10,539.000 | 10,763.000 |
| FIFO | nlp | 83 | 6,343.000 | 9,793.000 | 10,771.000 |
| FIFO | platform | 25 | 6,108.000 | 9,195.000 | 9,837.000 |
| FIFO | speech | 56 | 6,141.000 | 10,430.000 | 11,234.000 |
| FIFO | vision | 264 | 5,481.883 | 8,214.000 | 9,235.000 |

### Overall policy comparison

The following results are from the generated full-trace replay with seed 17, 10-minute idle timeout, and non-interruptible nodes:

| Metric | Priority round robin | FIFO |
|---|---:|---:|
| Mean wait (min) | 1,226.149 | 5,562.802 |
| Median wait (min) | 887.500 | 5,642.667 |
| p50 wait (min, nearest rank) | 882.000 | 5,640.200 |
| p95 wait (min) | 3,188.217 | 9,634.000 |
| p99 wait (min) | 5,097.000 | 10,701.000 |
| Maximum wait (min) | 5,247.000 | 11,234.000 |
| Total infrastructure cost | $2,988.891667 | $3,011.008333 |
| GPU-hours | 2,103.700 | 2,103.700 |
| Idle node cost | $141.383333 | $119.483333 |
| Completed / failed / cancelled | 443 / 31 / 18 | 443 / 31 / 18 |

Round robin lowers measured mean wait substantially and total cost by $22.12, while its idle cost is $21.90 higher. Both policies run the same accepted jobs for the same total GPU-hours. These are outputs of the current scheduling implementation, including its scale-out and head-of-line defects; they are not evidence that this scheduler is well-utilized.

## Why waiting is high

The evidence points primarily to scheduler design and queue/node allocation, amplified by team isolation and the ten-node cap:

1. `Broker.schedule` stops after the first new launch. For an existing same-team node, `reserved_same_team` considers total GPU capacity, not available capacity. If the node is full but has enough total GPUs for the queued job, the scheduler breaks instead of launching a second node. With 1-GPU `gpu-s` work, a team can therefore process a backlog through a single node even while global node slots remain.
2. The same `break` exits the whole scheduling pass. Under FIFO, the oldest unassigned job can block later teams that could use other nodes. The FIFO result's 5,562.802-minute mean and 10,701-minute p99 fit this head-of-line effect.
3. Round robin moves turns across teams, explaining why platform's mean is 9.4 minutes under round robin but 5,896.48 minutes under FIFO. Vision contributes 264/492 valid jobs (53.7%) and still has a 1,979.623-minute round-robin mean; fairness alone cannot resolve the single-team scale-out cap.
4. Strict team reservation reduces sharing across teams. The DOCX labels Security's statement an opinion rather than a requirement, so this isolation is a defensible choice but a major throughput/cost trade-off.
5. Startup (4–8 minutes), 60-second retry backoff, 3% readiness failure and idle reaping can add delay, but the schedule source shows the first two queue/allocation issues can dominate. The replay does not export provider failure counters or maximum concurrent node count, so their exact contribution cannot be quantified from its artifacts.

There is no evidence that event ordering artificially advances jobs slowly: `Broker.advance_to` jumps to the next startup, completion, retry, reclaim or idle event. Actual durations are used for completion as intended. The scheduler's duration fields are not used to prioritize work.

## Test and DevOps verification

- Existing suite was run before audit additions: 14 tests passed.
- Added tests for 4–8-minute startup selection, capacity failure burst and retry recovery, the 10-live-node cap, a deterministic readiness failure at exactly 15 minutes, running-job restart assignment and continued billing, and failed/cancelled trace actual durations.
- Final suite: `pytest -q` — **17 passed**. `ruff check app tests` and `ruff format --check app tests` passed. One Starlette/httpx deprecation warning is emitted by TestClient; it does not fail tests.
- Clean virtual environment installed `.[dev]` from `pyproject.toml`, then ran lint and tests in 47.8 seconds total. This is below the employer's 10-minute limit.
- `docker build -t northwind-gpu-broker:local .` succeeded. Running image health and submission checks succeeded.
- Compose smoke test returned `GET /health`, submitted a job, and advanced simulated time. A separate Compose restart test observed a RUNNING job before and after restart; cost was $1.000000 immediately after restart and $1.016667 after one simulated minute. The named test volume was removed after the check.
- `.github/workflows/ci.yml` installs dependencies, runs Ruff and pytest, and builds Docker. It has not run on a remote CI runner because there is no repository/remote configured.
- `docs/OPERATIONS.md` covers local/Compose run, health, logs, persistence, recovery and troubleshooting.

## Remaining risks and recommended fixes

1. **Fix scale-out and head-of-line blocking before submission.** Keep one pending launch reservation while a compatible node is STARTING, but allow another launch when READY capacity is fully reserved and queued demand remains, subject to the 10-node cap. A blocked job should not stop independent teams from using available nodes. Add integration tests for same-team saturation, launch-storm avoidance, and FIFO's stated runnable-job behavior.
2. **Emit per-team p50, p95 and p99 in `summarize` and JSON/CSV results.** Add output tests so the artifact, not only an external audit calculation, contains all required percentiles.
3. **Separate scheduler-visible job data from trace completion data.** Keep actual duration/outcome in an event schedule keyed by job ID; test that changing actual duration while holding estimate and job inputs fixed cannot change assignment or ordering.
4. **Preserve FIFO ties by an explicit submission sequence/original trace line.** Current ties are broken by seeded UUID, which is repeatable but not FIFO source order.
5. **Expose replay diagnostics** (launch count, capacity errors, readiness failures, max alive nodes, idle-reaper terminations) to support credible wait-time attribution.
6. **Complete delivery records.** Add actual start/finish/hours honestly, document public GitHub/GitLab/Bitbucket or `git bundle create submission.bundle --all` submission and no-ZIP rule, and create genuine small-step Git history. Do not fabricate historical commits or candidate time.

## Final submission assessment

**Not ready yet.** The service runs, replay and Compose recovery work, and clean installation/tests meet the time limit. Submission readiness is blocked by the scheduler throughput defect, missing per-team p99 output, the trace-data separation concern, and absent Git history/submission procedure. Candidate development time is unknown and still requires a truthful entry in README before submission.
