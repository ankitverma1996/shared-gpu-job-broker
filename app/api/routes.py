"""FastAPI endpoints for broker operations."""

import json
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas import AdvanceRequest, JobCreate, JobResponse
from app.core.config import settings
from app.db.database import Base, make_engine, make_session_factory
from app.db.models import Job, Node
from app.services.broker import Broker


class JsonLogFormatter(logging.Formatter):
    """Render standard log records as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {
                "timestamp": datetime.fromtimestamp(record.created, UTC)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z"),
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
            }
        )


handler = logging.StreamHandler()
handler.setFormatter(JsonLogFormatter())
logging.basicConfig(level=logging.INFO, handlers=[handler])
logger = logging.getLogger("northwind.broker")
engine = make_engine(settings.database_url)
SessionLocal = make_session_factory(engine)


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Create schema on startup and dispose database connections on shutdown."""
    Base.metadata.create_all(engine)
    logger.info("broker started")
    try:
        yield
    finally:
        engine.dispose()
        logger.info("broker stopped")


app = FastAPI(title="Northwind Shared GPU Job Broker", version="0.1.0", lifespan=lifespan)


def get_db():
    """Yield one request-scoped database session."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def get_broker(db: Session = Depends(get_db)) -> Broker:
    return Broker(
        db, settings.random_seed, settings.idle_timeout_seconds, settings.interruptible_enabled
    )


@app.exception_handler(ValueError)
async def value_error_handler(_: Request, exc: ValueError):
    return JSONResponse(status_code=422, content={"error": "invalid_request", "message": str(exc)})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422, content={"error": "validation_error", "details": exc.errors()}
    )


@app.get("/health")
def health():
    return {"status": "ok", "service": "northwind-gpu-broker"}


@app.post("/jobs", response_model=JobResponse, status_code=201)
def create_job(
    payload: JobCreate,
    response: Response,
    idempotency_header: str | None = Header(None, alias="Idempotency-Key"),
    broker: Broker = Depends(get_broker),
):
    key = payload.idempotency_key or idempotency_header
    existing = broker.db.scalar(select(Job).where(Job.idempotency_key == key)) if key else None
    job = broker.submit(
        team=payload.team,
        gpus=payload.gpus,
        estimated_minutes=payload.estimated_minutes,
        priority=payload.priority,
        idempotency_key=key,
    )
    if existing is not None:
        response.status_code = 200
    broker.db.commit()
    return job


@app.get("/jobs", response_model=list[JobResponse])
def list_jobs(
    status: str | None = None,
    team: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    query = select(Job)
    if status:
        query = query.where(Job.status == status.upper())
    if team:
        query = query.where(Job.team == team)
    return list(
        db.scalars(query.order_by(Job.submitted_at, Job.id).limit(limit).offset(offset)).all()
    )


@app.get("/queue", response_model=list[JobResponse])
def queue(limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db)):
    return list(
        db.scalars(
            select(Job)
            .where(Job.status == "QUEUED")
            .order_by(Job.submitted_at, Job.id)
            .limit(limit)
        ).all()
    )


@app.get("/jobs/{job_id}", response_model=JobResponse)
def get_job(job_id: str, db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(404, detail={"error": "not_found", "message": "job not found"})
    return job


@app.post("/jobs/{job_id}/cancel", response_model=JobResponse)
def cancel_job(job_id: str, broker: Broker = Depends(get_broker)):
    try:
        result = broker.cancel(job_id)
        broker.db.commit()
        return result
    except KeyError:
        raise HTTPException(404, detail={"error": "not_found", "message": "job not found"})
    except ValueError as exc:
        raise HTTPException(409, detail={"error": "invalid_state", "message": str(exc)})


@app.get("/nodes")
def nodes(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    items = db.scalars(
        select(Node).order_by(Node.requested_at, Node.id).limit(limit).offset(offset)
    ).all()
    return [
        {
            "id": n.id,
            "type": n.node_type,
            "gpus": n.gpus,
            "state": n.state,
            "team": n.team,
            "interruptible": n.interruptible,
            "hourly_price": n.hourly_price,
            "requested_at": n.requested_at,
            "ready_at": n.ready_at,
            "terminated_at": n.terminated_at,
        }
        for n in items
    ]


@app.get("/costs")
def costs(
    start: datetime | None = None, end: datetime | None = None, broker: Broker = Depends(get_broker)
):
    if start and end and start > end:
        raise HTTPException(
            422, detail={"error": "invalid_window", "message": "start must precede end"}
        )
    return broker.costs(start, end)


@app.post("/simulation/advance")
def advance_simulation(payload: AdvanceRequest, broker: Broker = Depends(get_broker)):
    broker.advance(payload.seconds)
    broker.db.commit()
    return {"current_time": broker.clock.current.isoformat()}
