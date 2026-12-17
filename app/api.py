from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import compat, service
from app.config import settings
from app.db import get_db
from app.models import SchemaVersion, Subject
from app.schemas import (
    CompatibilityUpdate,
    Deprecate,
    PayloadValidate,
    SchemaCheck,
    SchemaRegister,
    SubjectCreate,
    SubjectOut,
    VersionOut,
)

router = APIRouter()


def require_api_key(x_api_key: str = Header(default="")) -> None:
    """Writes require X-API-Key when API_KEY is configured; reads stay open."""
    if settings.api_key and not secrets.compare_digest(x_api_key, settings.api_key):
        raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")


def _subject_out(db: Session, subject: Subject) -> SubjectOut:
    latest = service.latest_version(db, subject)
    return SubjectOut(
        name=subject.name,
        compatibility=subject.compatibility,
        description=subject.description,
        latest_version=latest.version if latest else None,
        created_at=subject.created_at,
    )


def _version_out(row: SchemaVersion, created: bool | None = None) -> VersionOut:
    return VersionOut(
        subject=row.subject.name,
        version=row.version,
        fingerprint=row.fingerprint,
        schema_=row.schema_json,
        registered_by=row.registered_by,
        deprecated=row.deprecated_at is not None,
        deprecation_reason=row.deprecation_reason,
        created_at=row.created_at,
        created=created,
    )


def _get_subject_or_404(db: Session, name: str) -> Subject:
    try:
        return service.get_subject(db, name)
    except service.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.get("/ready")
def ready(db: Session = Depends(get_db)) -> dict:
    db.execute(text("SELECT 1"))
    return {"status": "ready"}


@router.post("/subjects", status_code=201, dependencies=[Depends(require_api_key)])
def create_subject(
    body: SubjectCreate, db: Session = Depends(get_db)
) -> SubjectOut:
    try:
        subject = service.create_subject(
            db, body.name, body.compatibility, body.description
        )
    except service.Conflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _subject_out(db, subject)


@router.get("/subjects")
def list_subjects(db: Session = Depends(get_db)) -> list[SubjectOut]:
    return [_subject_out(db, s) for s in service.list_subjects(db)]


@router.get("/subjects/{name}")
def get_subject(name: str, db: Session = Depends(get_db)) -> SubjectOut:
    return _subject_out(db, _get_subject_or_404(db, name))


@router.patch(
    "/subjects/{name}/compatibility", dependencies=[Depends(require_api_key)]
)
def update_compatibility(
    name: str, body: CompatibilityUpdate, db: Session = Depends(get_db)
) -> SubjectOut:
    _get_subject_or_404(db, name)
    subject = service.update_compatibility(db, name, body.compatibility)
    return _subject_out(db, subject)


@router.post(
    "/subjects/{name}/versions", dependencies=[Depends(require_api_key)]
)
def register_version(
    name: str,
    body: SchemaRegister,
    transitive: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> VersionOut:
    subject = _get_subject_or_404(db, name)
    try:
        row, created = service.register(
            db, subject, body.schema_, body.registered_by, transitive=transitive
        )
    except service.InvalidSchema as exc:
        raise HTTPException(
            status_code=422, detail={"schema_errors": exc.errors}
        ) from exc
    except service.Incompatible as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "violations": exc.violations,
                "checked_against": exc.checked_against,
                "compatibility": subject.compatibility,
            },
        ) from exc
    except service.Conflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _version_out(row, created=created)


@router.post("/subjects/{name}/check")
def check_schema(
    name: str,
    body: SchemaCheck,
    transitive: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> dict:
    subject = _get_subject_or_404(db, name)
    try:
        violations, checked = service.check(
            db, subject, body.schema_, transitive=transitive
        )
    except service.InvalidSchema as exc:
        raise HTTPException(
            status_code=422, detail={"schema_errors": exc.errors}
        ) from exc
    return {
        "compatible": not violations,
        "compatibility": subject.compatibility,
        "checked_against": checked,
        "violations": violations,
    }


@router.get("/subjects/{name}/versions")
def list_versions(name: str, db: Session = Depends(get_db)) -> list[VersionOut]:
    subject = _get_subject_or_404(db, name)
    return [_version_out(r) for r in service.list_versions(db, subject)]


@router.get("/subjects/{name}/versions/latest")
def latest_version(name: str, db: Session = Depends(get_db)) -> VersionOut:
    subject = _get_subject_or_404(db, name)
    row = service.latest_version(db, subject)
    if row is None:
        raise HTTPException(
            status_code=404, detail=f"subject {name!r} has no versions yet"
        )
    return _version_out(row)


@router.get("/subjects/{name}/versions/{version}")
def get_version(
    name: str, version: int, db: Session = Depends(get_db)
) -> VersionOut:
    subject = _get_subject_or_404(db, name)
    try:
        row = service.get_version(db, subject, version)
    except service.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _version_out(row)


@router.post("/subjects/{name}/versions/{version}/validate")
def validate_payload(
    name: str,
    version: int,
    body: PayloadValidate,
    db: Session = Depends(get_db),
) -> dict:
    subject = _get_subject_or_404(db, name)
    try:
        row = service.get_version(db, subject, version)
    except service.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    errors = compat.validate_payload(row.schema_json, body.payload)
    return {
        "valid": not errors,
        "version": version,
        "deprecated": row.deprecated_at is not None,
        "errors": errors,
    }


@router.post(
    "/subjects/{name}/versions/{version}/deprecate",
    dependencies=[Depends(require_api_key)],
)
def deprecate_version(
    name: str, version: int, body: Deprecate, db: Session = Depends(get_db)
) -> VersionOut:
    subject = _get_subject_or_404(db, name)
    try:
        row = service.deprecate(db, subject, version, body.reason)
    except service.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except service.Conflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _version_out(row)


@router.get("/subjects/{name}/audit")
def audit_trail(name: str, db: Session = Depends(get_db)) -> list[dict]:
    subject = _get_subject_or_404(db, name)
    return [
        {
            "event_type": event.event_type,
            "detail": event.detail,
            "created_at": event.created_at,
        }
        for event in service.audit_trail(db, subject)
    ]
