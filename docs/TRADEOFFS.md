# Engineering trade-offs

## Team isolation and utilization

Each node is reserved to one team until termination. This is stricter than sharing by job and prevents teams from sharing a node while running. It can leave GPU fragments idle when one team has a small workload, increasing cost. The assigned team receives those idle and minimum-billing costs. Isolation remains a hard placement constraint even when another team has queued work; the resulting utilization loss is an explicit security and cost trade-off.

## Scheduling

The fair scheduler keeps separate logical queues by team and interleaves teams in round-robin order. Within a team, high, normal, and low priority are ordered first, then submission time and ID. Each 15 minutes of waiting raises effective priority by one level. Aging bounds priority inversion because a continuously waiting job eventually reaches highest priority. Running work is never preempted.

The scheduler scans the queue for feasible placements instead of stopping at a large job that cannot fit current capacity. It can launch a suitable team-dedicated node if the ten-node limit permits. Scale-out reduces queueing behind full nodes but can raise idle and minimum-billing spend. One persisted capacity retry deadline suppresses repeated launch requests after a provider capacity error. The exact three-policy replay reports both wait and cost so the change is not judged on average wait alone.

The previous round-robin implementation is retained under the `baseline` policy so the comparison uses the same original algorithm and is reproducible. FIFO orders by submitted time and is useful as a simple alternative; it can keep later teams waiting behind a large early backlog. Each run uses a fresh database, same seed, provider configuration, trace, and initial state. See [BENCHMARK.md](BENCHMARK.md) for aggregate and per-team results.

## Event-driven time

The clock jumps between arrivals, startup completions, job completions, retry times, reclamation, and idle deadlines. This keeps replay fast while preserving simulated timestamps. The configured idle limit is strict: reaping occurs one simulated second after N minutes. At the ten-node cap, that small boundary can change whether a new launch fits, which changes later seeded provider events and benchmark waits. The clock does not model subsecond scheduling races or real provider API latency.

## Persistence

Current states are stored on job and node rows; append-only lifecycle events provide transition history. Billing intervals are uniquely keyed by node and interval. SQLite is sufficient for this local simulation, but concurrent multi-process scheduling would need stronger coordination and a server database.

## Determinism

The provider uses Python's seeded random stream, persisted with the simulation clock. Changing provider behavior can change the sequence of later readiness and capacity events, so benchmark results are tied to the code version and seed.

## Cost allocation

The full node bill is charged to the node's reserved team. Idle cost is identified by subtracting assigned intervals from the billable interval. This is simple and auditable but does not split shared idle time among multiple teams because nodes are never shared across teams.
