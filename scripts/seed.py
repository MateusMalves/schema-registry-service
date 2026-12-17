"""Seed a demo subject with two backward-compatible versions.

Usage: DATABASE_URL=... python -m scripts.seed
Safe to re-run: subject creation conflicts and identical schemas are
idempotent no-ops.
"""

from __future__ import annotations

from app import compat, service
from app.db import SessionLocal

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

# Backward compatible: adds an optional property and widens integer->number.
V2 = {
    "type": "object",
    "properties": {
        "service": {"type": "string"},
        "level": {"type": "string", "enum": ["info", "warn", "error"]},
        "latency_ms": {"type": "number"},
        "trace_id": {"type": "string"},
    },
    "required": ["service", "level"],
    "additionalProperties": False,
}


def main() -> None:
    db = SessionLocal()
    try:
        try:
            subject = service.create_subject(
                db, "telemetry.log-event", "BACKWARD", "Structured log events"
            )
        except service.Conflict:
            subject = service.get_subject(db, "telemetry.log-event")
        for schema in (V1, V2):
            row, created = service.register(db, subject, schema, "seed")
            print(f"version {row.version} created={created} fp={row.fingerprint[:12]}")
        payload = {"service": "api", "level": "warn", "latency_ms": 12}
        errors = compat.validate_payload(V2, payload)
        print(f"sample payload valid={not errors} errors={errors}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
