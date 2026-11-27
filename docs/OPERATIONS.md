# Operations guide

## Local install and startup

Requires Python 3.11 or newer. From the repository root:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
uvicorn app.api.routes:app --host 127.0.0.1 --port 8000
```

The API creates the SQLite schema at startup. By default it stores state in `./broker.db`. Set `DATABASE_URL`, `RANDOM_SEED`, `IDLE_TIMEOUT_SECONDS`, and `INTERRUPTIBLE_ENABLED` before startup to override defaults; `.env.example` lists these values without credentials.

## Health and API checks

`GET /health` returns `{"status":"ok","service":"northwind-gpu-broker"}` after startup. FastAPI's OpenAPI UI is available at `/docs`.

```bash
curl http://localhost:8000/health
curl -X POST http://localhost:8000/jobs -H 'Content-Type: application/json' -H 'Idempotency-Key: smoke-001' -d '{"team":"vision","gpus":1,"estimated_minutes":60,"priority":"high"}'
curl http://localhost:8000/jobs
curl http://localhost:8000/queue
curl http://localhost:8000/nodes
curl http://localhost:8000/costs
curl -X POST http://localhost:8000/simulation/advance -H 'Content-Type: application/json' -d '{"seconds":600}'
```

The API supports submit/get/cancel/list jobs, queue and node listing, costs, health, and explicit simulation advancement. Simulation time does not advance in the background. A repeated idempotency key returns the existing job. Queued and running jobs can be cancelled; terminal jobs cannot.

## Docker Compose

```bash
docker compose up --build -d
docker compose ps
docker compose logs -f broker
```

Compose publishes port 8000, waits on the `/health` container check, and stores SQLite data in the named `broker-data` volume mounted at `/data`. For a separate test deployment, pass a unique project name, such as `docker compose -p broker-smoke up --build -d`; this also creates an isolated volume and network.

## Recovery and persistence check

To verify recovery, submit a long-running job, advance the simulation until it is `RUNNING`, then run `docker compose restart broker`. Wait for `/health`, fetch the same job, and confirm its state and `assigned_node_id` remain unchanged. Advance simulated time and query `/costs` to verify persisted clock state and continued billing. Job, node, assignment, lifecycle, simulation RNG/clock, and billing state are stored in SQLite.

Back up the mounted `/data` directory while the container is stopped for a consistent SQLite copy. There is no migration framework; schema initialization uses SQLAlchemy `create_all`, so schema evolution requires a deliberate migration plan before production use.

## Trace replay

```bash
python -m app.trace_replay --trace data/01a_trace.csv --out-dir output --seed 17
```

The command writes JSON and CSV artifacts under `output/` and regenerates `docs/BENCHMARK.md`. Invalid records are retained with source row and validation errors but excluded from scheduling and job cost/utilization metrics. The trace SHA-256 and provider settings are recorded to make replay comparison auditable.

## Troubleshooting

- `422`: request validation failed, including an unsupported GPU count or invalid time window.
- `404`: job ID does not exist.
- `409`: job is terminal and cannot be cancelled.
- Queued work: inspect `/queue` and `/nodes`, then advance simulated time. Startup takes four to eight simulated minutes.
- Capacity errors: the scheduler uses a persisted simulated retry deadline; advance simulation time to retry.
- Database startup errors: check that `DATABASE_URL` targets a writable file. In Compose, `/data` is writable by the unprivileged container user.
- Reset a local simulation only after stopping the service and backing up any needed records; deleting `broker.db` or the Compose volume destroys job and billing history.

## CI and local verification

GitHub Actions runs on push and pull request. It installs `.[dev]`, runs Ruff lint/format checks and pytest, and builds the Docker image. Mirror it with:

```bash
python -m pip install -e ".[dev]"
ruff check app tests
ruff format --check app tests
pytest -q
docker build -t northwind-gpu-broker:local .
```
