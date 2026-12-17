from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL", "sqlite:///./schema_registry.db"
    )
    # Empty means writes are open (local dev only). Set API_KEY to require
    # the X-API-Key header on mutating endpoints.
    api_key: str = os.getenv("API_KEY", "")


settings = Settings()
