"""SQLAlchemy engine and session configuration."""

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import StaticPool


class Base(DeclarativeBase):
    """Base for persisted broker records."""


def make_engine(url: str):
    """Create a SQLite-ready engine for a configured database URL."""
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine_args = {}
    if url == "sqlite:///:memory:":
        engine_args["poolclass"] = StaticPool
    return create_engine(url, connect_args=connect_args, future=True, **engine_args)


def make_session_factory(engine):
    """Build sessions that do not expire objects after commit."""
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)
