"""Persistable UTC simulation clock."""

from datetime import UTC, datetime, timedelta


class SimClock:
    """A manually advanced UTC clock that never waits in wall-clock time."""

    def __init__(self, current: datetime | None = None) -> None:
        self.current = current or datetime(2025, 1, 1, tzinfo=UTC)
        if self.current.tzinfo is None:
            self.current = self.current.replace(tzinfo=UTC)
        self.current = self.current.astimezone(UTC)

    def advance(self, seconds: float) -> datetime:
        """Advance simulation time by a nonnegative number of seconds."""
        if seconds < 0:
            raise ValueError("simulation time cannot move backwards")
        self.current += timedelta(seconds=seconds)
        return self.current
