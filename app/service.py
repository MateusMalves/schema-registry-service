from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import compat
from app.models import AuditEvent, SchemaVersion, Subject


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class InvalidSchema(Exception):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


class Incompatible(Exception):
    def __init__(self, violations: list[dict], checked_against: list[int]):
        self.violations = violations
        self.checked_against = checked_against
        super().__init__("schema is not compatible with existing version(s)")


def _audit(db: Session, subject: Subject, event_type: str, detail: dict) -> None:
    db.add(AuditEvent(subject_id=subject.id, event_type=event_type, detail=detail))


def get_subject(db: Session, name: str) -> Subject:
    subject = db.scalar(select(Subject).where(Subject.name == name))
    if subject is None:
        raise NotFound(f"subject {name!r} not found")
    return subject


def create_subject(
    db: Session, name: str, compatibility: str, description: str
) -> Subject:
    subject = Subject(name=name, compatibility=compatibility, description=description)
    db.add(subject)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict(f"subject {name!r} already exists") from exc
    _audit(db, subject, "subject_created", {"compatibility": compatibility})
    db.commit()
    db.refresh(subject)
    return subject


def update_compatibility(db: Session, name: str, compatibility: str) -> Subject:
    subject = get_subject(db, name)
    previous = subject.compatibility
    subject.compatibility = compatibility
    _audit(
        db,
        subject,
        "compatibility_changed",
        {"from": previous, "to": compatibility},
    )
    db.commit()
    db.refresh(subject)
    return subject


def list_subjects(db: Session) -> list[Subject]:
    return list(db.scalars(select(Subject).order_by(Subject.name)))


def list_versions(db: Session, subject: Subject) -> list[SchemaVersion]:
    return list(
        db.scalars(
            select(SchemaVersion)
            .where(SchemaVersion.subject_id == subject.id)
            .order_by(SchemaVersion.version)
        )
    )


def get_version(db: Session, subject: Subject, version: int) -> SchemaVersion:
    row = db.scalar(
        select(SchemaVersion).where(
            SchemaVersion.subject_id == subject.id,
            SchemaVersion.version == version,
        )
    )
    if row is None:
        raise NotFound(f"subject {subject.name!r} has no version {version}")
    return row


def latest_version(db: Session, subject: Subject) -> SchemaVersion | None:
    return db.scalar(
        select(SchemaVersion)
        .where(SchemaVersion.subject_id == subject.id)
        .order_by(SchemaVersion.version.desc())
        .limit(1)
    )


def check(
    db: Session, subject: Subject, schema: dict, *, transitive: bool = False
) -> tuple[list[dict], list[int]]:
    """Dry-run compatibility. Returns (violations, versions checked against).

    Non-transitive checks only the latest version (the common registry
    default); transitive checks every existing version, which matters when
    old consumers/producers are still running several versions behind.
    """
    errors = compat.validate_schema(schema)
    if errors:
        raise InvalidSchema(errors)
    versions = list_versions(db, subject)
    targets = versions if transitive else versions[-1:]
    violations: list[dict] = []
    for target in targets:
        for violation in compat.check_compatibility(
            target.schema_json, schema, subject.compatibility
        ):
            entry = violation.as_dict()
            entry["against_version"] = target.version
            violations.append(entry)
    return violations, [t.version for t in targets]


def register(
    db: Session,
    subject: Subject,
    schema: dict,
    registered_by: str = "",
    *,
    transitive: bool = False,
) -> tuple[SchemaVersion, bool]:
    """Register a schema version. Returns (version, created).

    Re-registering a byte-identical (canonically equal) schema is
    idempotent: the existing version is returned with ``created=False``
    instead of minting a duplicate version or failing the compatibility
    check against itself.
    """
    errors = compat.validate_schema(schema)
    if errors:
        raise InvalidSchema(errors)
    fp = compat.fingerprint(schema)
    existing = db.scalar(
        select(SchemaVersion).where(
            SchemaVersion.subject_id == subject.id,
            SchemaVersion.fingerprint == fp,
        )
    )
    if existing is not None:
        return existing, False

    violations, checked = check(db, subject, schema, transitive=transitive)
    if violations:
        raise Incompatible(violations, checked)

    next_version = (
        db.scalar(
            select(func.coalesce(func.max(SchemaVersion.version), 0)).where(
                SchemaVersion.subject_id == subject.id
            )
        )
        + 1
    )
    row = SchemaVersion(
        subject_id=subject.id,
        version=next_version,
        fingerprint=fp,
        schema_json=schema,
        registered_by=registered_by,
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:  # concurrent registration of same schema/version
        db.rollback()
        raise Conflict(
            "concurrent registration conflict; retry the request"
        ) from exc
    _audit(
        db,
        subject,
        "version_registered",
        {"version": next_version, "fingerprint": fp, "registered_by": registered_by},
    )
    db.commit()
    db.refresh(row)
    return row, True


def deprecate(
    db: Session, subject: Subject, version: int, reason: str
) -> SchemaVersion:
    row = get_version(db, subject, version)
    if row.deprecated_at is not None:
        raise Conflict(f"version {version} is already deprecated")
    row.deprecated_at = datetime.now(UTC)
    row.deprecation_reason = reason
    _audit(db, subject, "version_deprecated", {"version": version, "reason": reason})
    db.commit()
    db.refresh(row)
    return row


def audit_trail(db: Session, subject: Subject) -> list[AuditEvent]:
    return list(
        db.scalars(
            select(AuditEvent)
            .where(AuditEvent.subject_id == subject.id)
            .order_by(AuditEvent.id)
        )
    )
