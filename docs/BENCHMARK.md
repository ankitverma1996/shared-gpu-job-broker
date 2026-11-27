# Trace replay benchmark

## Method

- Trace: `data\01a_trace.csv` (9be604ab57c053e1398ca2f56164db1a4c7112cbb3e4bbf29ab602bcd97b51bb)
- Seed: 17
- Valid jobs: 492; invalid records: 2; input records: 494.
- Provider: idle timeout 600 seconds; interruptible enabled: False; node types: `{"gpu-l": {"gpus": 8, "hourly_price": 8.5}, "gpu-m": {"gpus": 4, "hourly_price": 4.5}, "gpu-s": {"gpus": 1, "hourly_price": 1.0}}`.
- Initial state: fresh in-memory database and default simulation clock per policy.
- All policies receive the same valid, chronologically sorted records and provider configuration. Each policy uses the same seed and a fresh database.
- Wait percentiles use nearest rank: sorted value at `ceil(p * n)` (one-indexed). Wait metrics include every submitted job that started, including jobs that later failed or were cancelled. `jobs_without_start` is reported separately.
- GPU-hours are requested GPUs multiplied by elapsed time from start to completion. Average node utilization is total GPU-hours divided by GPU capacity-hours from node launch request through termination or replay end; startup time is in the denominator, while minimum-billing tails after termination are excluded.
- Invalid records are preserved below with source line and validation errors. They count toward total invalid records, but are excluded from submitted jobs, scheduling, wait, cost, GPU-hours, and utilization because no job was run for them.

## Overall results

| Policy | Jobs | Invalid | Succeeded | Failed | Cancelled | Mean wait (min) | p50 | p95 | p99 | Cost | Idle cost | GPU-hours | Node utilization | Max nodes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| baseline | 492 | 2 | 443 | 31 | 18 | 1311.296 | 1043.017 | 3354.217 | 5213.017 | $3021.12 | $147.59 | 2103.700 | 76.123% | 6 |
| improved_priority_round_robin | 492 | 2 | 443 | 31 | 18 | 66.548 | 8.000 | 256.700 | 279.133 | $2937.77 | $220.03 | 2103.700 | 77.975% | 10 |
| fifo | 492 | 2 | 443 | 31 | 18 | 74.205 | 8.000 | 287.633 | 305.217 | $3020.41 | $223.88 | 2103.700 | 75.751% | 10 |

## Per-team results

### baseline

| Team | Submitted | Succeeded | Failed | Cancelled | Mean wait (min) | p50 | p95 | p99 | GPU-hours | Infrastructure cost | Idle cost |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| forecast | 64 | 56 | 3 | 5 | 414.085 | 311.000 | 1530.017 | 1807.000 | 167.583 | $231.21 | $11.69 |
| nlp | 83 | 69 | 10 | 4 | 524.859 | 364.050 | 1674.017 | 2860.000 | 370.400 | $603.44 | $40.43 |
| platform | 25 | 22 | 3 | 0 | 14.242 | 6.000 | 58.000 | 81.000 | 194.450 | $360.54 | $6.80 |
| speech | 56 | 50 | 4 | 2 | 410.756 | 254.000 | 1763.000 | 1876.000 | 985.600 | $1137.70 | $51.31 |
| vision | 264 | 246 | 11 | 7 | 2089.903 | 2015.983 | 3431.050 | 5256.000 | 385.667 | $688.22 | $37.36 |

### improved_priority_round_robin

| Team | Submitted | Succeeded | Failed | Cancelled | Mean wait (min) | p50 | p95 | p99 | GPU-hours | Infrastructure cost | Idle cost |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| forecast | 64 | 56 | 3 | 5 | 9.238 | 4.000 | 44.017 | 76.017 | 167.583 | $274.83 | $19.31 |
| nlp | 83 | 69 | 10 | 4 | 8.411 | 5.017 | 31.000 | 46.017 | 370.400 | $504.09 | $56.10 |
| platform | 25 | 22 | 3 | 0 | 10.285 | 4.000 | 44.033 | 115.050 | 194.450 | $377.19 | $9.12 |
| speech | 56 | 50 | 4 | 2 | 10.662 | 6.000 | 24.000 | 235.017 | 985.600 | $1160.54 | $89.35 |
| vision | 264 | 246 | 11 | 7 | 115.902 | 109.017 | 270.467 | 280.050 | 385.667 | $621.11 | $46.16 |

### fifo

| Team | Submitted | Succeeded | Failed | Cancelled | Mean wait (min) | p50 | p95 | p99 | GPU-hours | Infrastructure cost | Idle cost |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| forecast | 64 | 56 | 3 | 5 | 8.894 | 5.000 | 43.017 | 48.000 | 167.583 | $265.28 | $20.04 |
| nlp | 83 | 69 | 10 | 4 | 7.617 | 5.000 | 33.000 | 55.017 | 370.400 | $549.40 | $59.04 |
| platform | 25 | 22 | 3 | 0 | 44.525 | 0.000 | 293.033 | 294.033 | 194.450 | $409.21 | $6.86 |
| speech | 56 | 50 | 4 | 2 | 7.430 | 7.000 | 24.000 | 36.000 | 985.600 | $1177.37 | $91.47 |
| vision | 264 | 246 | 11 | 7 | 127.947 | 122.050 | 297.433 | 308.050 | 385.667 | $619.14 | $46.47 |

## Invalid records

| Input line | Errors |
|---:|---|
| 88 | unsupported GPU requirement: 3 |
| 393 | unsupported GPU requirement: 16 |
