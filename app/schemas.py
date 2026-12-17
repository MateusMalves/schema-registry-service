from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

Compatibility = Literal["BACKWARD", "FORWARD", "FULL", "NONE"]
_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,199}$")


class SubjectCreate(BaseModel):
    name: str
    compatibility: Compatibility = "BACKWARD"
    description: str = Field(default="", max_length=2000)

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        if not _NAME_RE.match(value):
            raise ValueError(
                "name must start alphanumeric and contain only [A-Za-z0-9._-]"
            )
        return value


class CompatibilityUpdate(BaseModel):
    compatibility: Compatibility


class SchemaRegister(BaseModel):
    schema_: dict[str, Any] = Field(alias="schema")
    registered_by: str = Field(default="", max_length=200)

    model_config = {"populate_by_name": True}


class SchemaCheck(BaseModel):
    schema_: dict[str, Any] = Field(alias="schema")

    model_config = {"populate_by_name": True}


class PayloadValidate(BaseModel):
    payload: Any


class Deprecate(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


class SubjectOut(BaseModel):
    name: str
    compatibility: str
    description: str
    latest_version: int | None
    created_at: datetime


class VersionOut(BaseModel):
    subject: str
    version: int
    fingerprint: str
    schema_: dict[str, Any] = Field(serialization_alias="schema")
    registered_by: str
    deprecated: bool
    deprecation_reason: str
    created_at: datetime
    # True only on the registration response that created the version;
    # idempotent re-registration of the same schema returns False.
    created: bool | None = None
