from __future__ import annotations

import copy

import pytest
from fastapi import HTTPException

import app.api as api_module
from tests.conftest import V1


def register(client, subject, schema, **params):
    return client.post(
        f"/subjects/{subject}/versions",
        json={"schema": schema, "registered_by": "test"},
        params=params,
    )


def test_health_and_ready(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/ready").json() == {"status": "ready"}


def test_create_subject_duplicate_and_bad_name(client, subject):
    dup = client.post("/subjects", json={"name": subject})
    assert dup.status_code == 409
    bad = client.post("/subjects", json={"name": "bad name!"})
    assert bad.status_code == 422
    got = client.get(f"/subjects/{subject}").json()
    assert got["compatibility"] == "BACKWARD"
    assert got["latest_version"] is None


def test_unknown_subject_404(client):
    assert client.get("/subjects/nope").status_code == 404
    assert register(client, "nope", V1).status_code == 404


def test_register_and_idempotent_reregister(client, subject):
    first = register(client, subject, V1)
    assert first.status_code == 200
    body = first.json()
    assert body["version"] == 1 and body["created"] is True
    assert body["schema"] == V1

    again = register(client, subject, copy.deepcopy(V1))
    assert again.json()["version"] == 1
    assert again.json()["created"] is False
    assert len(client.get(f"/subjects/{subject}/versions").json()) == 1


def test_incompatible_registration_rejected_with_violations(client, subject):
    register(client, subject, V1)
    breaking = copy.deepcopy(V1)
    breaking["properties"]["trace_id"] = {"type": "string"}
    breaking["required"].append("trace_id")
    resp = register(client, subject, breaking)
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["checked_against"] == [1]
    assert detail["violations"][0]["rule"] == "backward_required_added"
    # nothing was stored
    assert client.get(f"/subjects/{subject}").json()["latest_version"] == 1


def test_invalid_schema_rejected(client, subject):
    resp = register(client, subject, {"type": "object", "properties": {}})
    assert resp.status_code == 422
    assert resp.json()["detail"]["schema_errors"]


def test_check_dry_run_does_not_store(client, subject):
    register(client, subject, V1)
    candidate = copy.deepcopy(V1)
    candidate["properties"]["trace_id"] = {"type": "string"}
    resp = client.post(f"/subjects/{subject}/check", json={"schema": candidate})
    assert resp.json() == {
        "compatible": True,
        "compatibility": "BACKWARD",
        "checked_against": [1],
        "violations": [],
    }
    assert client.get(f"/subjects/{subject}").json()["latest_version"] == 1


def test_transitive_check_catches_break_against_old_version(client, subject):
    # Classic transitive trap: a field is removed in v2, then re-added in
    # v3 with a different type. Pairwise against v2 it looks fine, but
    # consumers still reading v1 data (code: string) break.
    v1 = {
        "type": "object",
        "properties": {
            "service": {"type": "string"},
            "code": {"type": "string"},
        },
        "required": ["service"],
    }
    v2 = {
        "type": "object",
        "properties": {"service": {"type": "string"}},
        "required": ["service"],
    }
    candidate = {
        "type": "object",
        "properties": {
            "service": {"type": "string"},
            "code": {"type": "integer"},
        },
        "required": ["service"],
    }
    register(client, subject, v1)
    register(client, subject, v2)

    pairwise = client.post(
        f"/subjects/{subject}/check", json={"schema": candidate}
    ).json()
    assert pairwise["compatible"] is True
    assert pairwise["checked_against"] == [2]

    transitive = client.post(
        f"/subjects/{subject}/check",
        json={"schema": candidate},
        params={"transitive": True},
    ).json()
    assert transitive["compatible"] is False
    assert transitive["checked_against"] == [1, 2]
    assert transitive["violations"][0]["against_version"] == 1
    assert transitive["violations"][0]["path"] == "$.code"

    rejected = register(client, subject, candidate, transitive=True)
    assert rejected.status_code == 422


def test_validate_payload_endpoint(client, subject):
    register(client, subject, V1)
    ok = client.post(
        f"/subjects/{subject}/versions/1/validate",
        json={"payload": {"service": "api", "level": "info"}},
    ).json()
    assert ok == {"valid": True, "version": 1, "deprecated": False, "errors": []}
    bad = client.post(
        f"/subjects/{subject}/versions/1/validate",
        json={"payload": {"level": "nope"}},
    ).json()
    assert bad["valid"] is False
    assert {e["path"] for e in bad["errors"]} == {"$.service", "$.level"}
    missing = client.post(
        f"/subjects/{subject}/versions/9/validate", json={"payload": {}}
    )
    assert missing.status_code == 404


def test_latest_and_deprecate_and_audit(client, subject):
    register(client, subject, V1)
    v2 = copy.deepcopy(V1)
    v2["properties"]["trace_id"] = {"type": "string"}
    register(client, subject, v2)
    latest = client.get(f"/subjects/{subject}/versions/latest").json()
    assert latest["version"] == 2

    dep = client.post(
        f"/subjects/{subject}/versions/1/deprecate",
        json={"reason": "superseded by v2"},
    )
    assert dep.json()["deprecated"] is True
    again = client.post(
        f"/subjects/{subject}/versions/1/deprecate", json={"reason": "x"}
    )
    assert again.status_code == 409

    audit = client.get(f"/subjects/{subject}/audit").json()
    assert [e["event_type"] for e in audit] == [
        "subject_created",
        "version_registered",
        "version_registered",
        "version_deprecated",
    ]


def test_compatibility_change_is_audited_and_applies(client, subject):
    register(client, subject, V1)
    breaking = copy.deepcopy(V1)
    breaking["required"].append("latency_ms")
    assert register(client, subject, breaking).status_code == 422
    client.patch(f"/subjects/{subject}/compatibility", json={"compatibility": "NONE"})
    assert register(client, subject, breaking).json()["version"] == 2
    audit = client.get(f"/subjects/{subject}/audit").json()
    changed = [e for e in audit if e["event_type"] == "compatibility_changed"]
    assert changed[0]["detail"] == {"from": "BACKWARD", "to": "NONE"}


def test_api_key_required_for_writes_when_configured(client, monkeypatch):
    from app.config import Settings

    monkeypatch.setattr(api_module, "settings", Settings(api_key="s3cret"))
    assert client.post("/subjects", json={"name": "a.b"}).status_code == 401
    ok = client.post(
        "/subjects", json={"name": "a.b"}, headers={"X-API-Key": "s3cret"}
    )
    assert ok.status_code == 201
    # reads stay open
    assert client.get("/subjects/a.b").status_code == 200
    with pytest.raises(HTTPException):
        api_module.require_api_key("wrong")
