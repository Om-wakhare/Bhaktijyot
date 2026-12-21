from __future__ import annotations

import re
from typing import List

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from app.services.certificate_renderer import (
    ICONS,
    LABEL_MAX_CHARS,
    MAX_ROWS,
    TAG_MAX_CHARS,
    TITLE_MAX_CHARS,
    clean_text,
)

FIELD_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
# Keys the certificate data already uses for other things
RESERVED_IDS = {"certificate_no", "issue_date", "stone_name", "title", "name_label", "photo_label",
                "rows", "layout", "type_id", "qr_image_path", "report_for"}
MAX_TYPE_FIELDS = 30   # fields a type may list (switched off ones included)


def check_field_id(value: str) -> str:
    v = (value or "").strip()
    if not FIELD_ID.match(v) or v in RESERVED_IDS:
        raise ValueError("Field id must be 1–40 lowercase letters, digits, '-' or '_'.")
    return v


def check_text(value: str, what: str, max_chars: int) -> str:
    v = clean_text(value)
    if not v:
        raise ValueError(f"{what} can't be empty.")
    if len(v) > max_chars:
        raise ValueError(f"{what} is too long (at most {max_chars} characters).")
    return v


class FieldSpec(BaseModel):
    id: str
    label: str
    icon: str
    enabled: bool = True

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return check_field_id(v)

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        return check_text(v, "Field name", LABEL_MAX_CHARS)

    @field_validator("icon")
    @classmethod
    def _icon(cls, v: str) -> str:
        if v not in ICONS:
            raise ValueError("Unknown icon.")
        return v


class CertificateTypeIn(BaseModel):
    name: str
    name_label: str
    photo_label: str
    fields: List[FieldSpec]

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return check_text(v, "Title", TITLE_MAX_CHARS)

    @field_validator("name_label", "photo_label")
    @classmethod
    def _tag(cls, v: str) -> str:
        return check_text(v, "Tag text", TAG_MAX_CHARS)

    @model_validator(mode="after")
    def _fields(self) -> "CertificateTypeIn":
        if len(self.fields) > MAX_TYPE_FIELDS:
            raise ValueError(f"A type can list at most {MAX_TYPE_FIELDS} fields.")
        ids = [f.id for f in self.fields]
        if len(ids) != len(set(ids)):
            raise ValueError("Two fields have the same id.")
        if sum(f.enabled for f in self.fields) > MAX_ROWS:
            raise ValueError(f"At most {MAX_ROWS} fields fit on the certificate. Switch some off.")
        return self


class CertificateTypeRead(CertificateTypeIn):
    model_config = ConfigDict(from_attributes=True)

    id: int
    position: int = 0
