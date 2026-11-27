# Assumptions and implementation decisions

These choices follow the supplied `reference/Take_Home_Exercise.docx` and the project brief. The source leaves stakeholder priorities and some simulation details open; the choices below make those decisions explicit.

- The simulation starts at `2025-01-01T00:00:00Z` for API use. Trace replay advances directly to each submission timestamp.
- Simulation advances only when replay or `POST /simulation/advance` moves the clock. The service does not use a wall-clock worker to progress jobs.
- Readiness takes a seeded integer duration from four through eight minutes. Three percent of launch requests remain in `STARTING` until they fail at minute 15.
- Provider capacity errors happen on about four percent of launch attempts, with a two-minute burst window after an error. Scheduler retries use a simulated 60-second backoff.
- Interruptible reclamation times use an exponential distribution with a mean of 20 node-hours, matching a five percent hourly hazard. Reclamation starts a two-minute notice period.
- A trace row with unsupported GPU count, malformed fields, unknown priority or unknown outcome is retained in the invalid-row report and CSV output, but is not scheduled. The supplied trace has two unsupported rows (`3` and `16` GPUs).
- Trace rows are sorted by parsed timestamp and original line number. Duplicate-looking rows remain separate jobs because the trace has no idempotency key.
- Trace `actual_minutes` controls simulated run duration. Failed and cancelled outcomes consume those minutes and then transition to their corresponding terminal state.
- For ordinary API jobs, estimated duration is used as simulated duration. Explicit user cancellation records elapsed execution time.
- Idle node cost, including readiness time and the minimum billing tail, is attributed to the node's reserved team. A node stays team-bound until termination, which avoids charging an unowned idle interval and prevents cross-team placements.
- Billing minimum is charged once when a node's billable interval closes. Cost queries project the current unclosed interval to the simulated `now` and do not insert duplicate ledger rows.
- The policy comparison uses round-to-nearest rank selection for p50/p95/p99, with linear time units in minutes.
- The fair scheduler has one logical queue per team. It interleaves teams, orders each team by effective priority and submission time, and raises effective priority one level for each 15 simulated minutes of waiting.
- Scheduling skips currently infeasible jobs while scanning the queue. It can add a team-dedicated node when queued demand needs capacity and the ten-alive-node limit permits it. A persisted 60-second retry deadline prevents repeated launch attempts during provider capacity failures.
- Strict team isolation intentionally trades some node utilization for preventing cross-team placement. The owning team pays idle and minimum-billing costs; benchmark reports expose this trade-off.
- The idle reaper treats “more than N minutes” strictly at one-second simulation resolution: it terminates at N minutes plus one second. The exact boundary changes node availability under saturation, so current replay numbers may differ from the preserved prior run even with the same input and seed.
- The simulation is single-process and intended for assessment/local use. SQLite transactions protect individual request state changes; this is not a distributed scheduler.
