"""Environment-backed application settings."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    """Runtime settings; simulation time and provider randomness are reproducible."""

    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./broker.db")
    random_seed: int = int(os.getenv("RANDOM_SEED", "17"))
    idle_timeout_seconds: int = int(os.getenv("IDLE_TIMEOUT_SECONDS", "600"))
    interruptible_enabled: bool = os.getenv("INTERRUPTIBLE_ENABLED", "false").lower() == "true"


settings = Settings()
