# Schema Registry Service

A versioned registry for event schemas — the piece of platform plumbing that
stops a producer deploy from silently breaking every consumer of a topic.
Schemas are registered per *subject* (e.g. `telemetry.log-event`), each new
version is checked against the subject's compatibility mode before it is
stored, and payloads can be validated against any stored version.

Built with FastAPI + SQLAlchemy + Alembic; PostgreSQL via Docker Compose,
SQLite for tests. No cloud deploy, no paid services.

## What it demonstrates

- **Compatibility engine** (`app/compat.py`, pure Python, no framework):
  BACKWARD / FORWARD / FULL / NONE semantics implemented as a single
  "can this reader read data written under that schema?" primitive, so the
  two directions cannot drift apart. Rules cover required-field changes,
  `integer -> number` widening, enum narrowing/widening,
  `additionalProperties: false`, and recursion into nested objects and
  array items.
- **Transitive checks**: by default a candidate is checked against the
  latest version; `?transitive=true` checks against every version, which
  catches the classic trap of removing a field and later re-adding it with
  a different type.
- **Idempotent registration**: schemas are fingerprinted by canonical-JSON
  SHA-256; re-registering the same schema returns the existing version
  (`created: false`) instead of minting a duplicate. Unique constraints on
  `(subject, version)` and `(subject, fingerprint)` back this up in the DB.
- **Payload validation** against any version, with JSON-path-style error
  locations (`$.items[1].id`), including the `bool` is not an `integer`
  edge case.
- **Audit trail** for subject creation, version registration, deprecation
  and compatibility-mode changes.
- **Write protection**: when `API_KEY` is set, mutating endpoints require
  the `X-API-Key` header (constant-time comparison); reads stay open.

## Supported schema subset (honest limits)

This is deliberately **not** a full JSON Schema implementation. Supported:
object schemas with `properties` / `required` / boolean
`additionalProperties`, scalar types (`string`, `integer`, `number`,
`boolean`), arrays with a single `items` schema, `enum` on scalars, and
`title`/`description` annotations. Anything else (`pattern`, `format`,
`$ref`, `oneOf`, numeric bounds, ...) is **rejected with a 422** instead of
being silently ignored — a schema must never look enforced when it is not.

Other limits: compatibility is checked at registration time only (no
consumer-side enforcement or client library); deprecating a version does
not block validation against it, it only flags it; authentication is a
single shared API key, not per-user auth.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/subjects` | Create subject `{name, compatibility, description}` |
| `GET` | `/subjects` / `/subjects/{name}` | List / inspect subjects |
| `PATCH` | `/subjects/{name}/compatibility` | Change compatibility mode (audited) |
| `POST` | `/subjects/{name}/versions?transitive=` | Register schema version (422 + violations if incompatible) |
| `POST` | `/subjects/{name}/check?transitive=` | Dry-run compatibility check, stores nothing |
| `GET` | `/subjects/{name}/versions` | List versions |
| `GET` | `/subjects/{name}/versions/latest` | Latest version |
| `GET` | `/subjects/{name}/versions/{n}` | One version |
| `POST` | `/subjects/{name}/versions/{n}/validate` | Validate `{payload}` against version `n` |
| `POST` | `/subjects/{name}/versions/{n}/deprecate` | Deprecate with `{reason}` |
| `GET` | `/subjects/{name}/audit` | Audit trail |
| `GET` | `/health` / `/ready` | Liveness / DB readiness |

Example:

```bash
curl -X POST localhost:8011/subjects -H 'X-API-Key: dev-key-change-me' \
  -H 'Content-Type: application/json' \
  -d '{"name": "telemetry.log-event", "compatibility": "BACKWARD"}'

curl -X POST localhost:8011/subjects/telemetry.log-event/versions \
  -H 'X-API-Key: dev-key-change-me' -H 'Content-Type: application/json' \
  -d '{"schema": {"type": "object",
        "properties": {"service": {"type": "string"},
                       "level": {"type": "string",
                                 "enum": ["info", "warn", "error"]}},
        "required": ["service", "level"],
        "additionalProperties": false},
       "registered_by": "platform-team"}'
```

## Run it

```bash
docker compose up --build        # API on :8011, Postgres on :5441
# or locally:
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --reload
python -m scripts.seed           # demo subject with two compatible versions
```

## Tests

```bash
pip install -r requirements-dev.txt
ruff check app tests scripts migrations
pytest -q
```

Unit tests cover the compatibility rules in both directions, schema
structure validation and payload validation paths; API tests cover
registration, idempotency, rejection with violations, transitive checks,
deprecation, audit ordering and API-key enforcement. CI runs lint,
migrations against a real PostgreSQL service container, and the test suite.
