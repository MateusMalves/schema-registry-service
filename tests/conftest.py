from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("DATABASE_URL", "sqlite://")

from app.db import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402

V1 = {
    "type": "object",
    "properties": {
        "service": {"type": "string"},
        "level": {"type": "string", "enum": ["info", "warn", "error"]},
        "latency_ms": {"type": "integer"},
    },
    "required": ["service", "level"],
    "additionalProperties": False,
}


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture()
def subject(client):
    resp = client.post(
        "/subjects",
        json={"name": "telemetry.log-event", "compatibility": "BACKWARD"},
    )
    assert resp.status_code == 201
    return "telemetry.log-event"
