"""Certificate types: saved titles, tags and field lists ("Natural Gemstone", "Natural Rudraksha", …)."""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.certificates import _find_template
from app.core.security import get_current_admin
from app.db.session import get_db
from app.models.certificate_type import CertificateType
from app.schemas.certificate_type import CertificateTypeIn, CertificateTypeRead
from app.services.certificate_renderer import (
    DEFAULT_FIELDS,
    ORIGINAL_NAME_LABEL,
    ORIGINAL_PHOTO_LABEL,
    ORIGINAL_TITLE,
    field_library,
)

router = APIRouter(prefix="/certificates", tags=["certificate types"])


def _f(id_: str, label: str, icon: str) -> dict:
    return {"id": id_, "label": label, "icon": icon, "enabled": True}


# Created the first time the admin opens the page; the admin can change or delete them.
DEFAULT_TYPES = [
    {
        "name": ORIGINAL_TITLE,
        "name_label": ORIGINAL_NAME_LABEL,
        "photo_label": ORIGINAL_PHOTO_LABEL,
        "fields": [_f(f.id, f.label, f.icon) for f in DEFAULT_FIELDS],
    },
    {
        "name": "Natural Rudraksha",
        "name_label": "Name of the Rudraksha",
        "photo_label": "Rudraksha Image",
        "fields": [
            _f("mukhi", "Mukhi (Faces)", "hardness"),
            _f("weight", "Weight", "weight"),
            _f("size", "Size", "cut"),
            _f("shape", "Shape", "shape"),
            _f("colour", "Color", "colour"),
            _f("origin", "Origin", "origin"),
            _f("test_method", "Test Method", "magnification"),
            _f("treatment", "Treatment", "treatment"),
            _f("observation", "Observation", "observation"),
            _f("remark", "Remark", "remark"),
            _f("on_behalf", "On Behalf", "on_behalf"),
        ],
    },
]


def _seed_defaults(db: Session) -> None:
    if db.query(CertificateType.id).first() is not None:
        return
    for i, t in enumerate(DEFAULT_TYPES):
        db.add(CertificateType(**t, position=i))
    try:
        db.commit()
    except IntegrityError:   # another request seeded them at the same moment
        db.rollback()


def _ensure_name_free(db: Session, name: str, exclude_id: Optional[int] = None) -> None:
    q = db.query(CertificateType.id).filter(func.lower(CertificateType.name) == name.lower())
    if exclude_id is not None:
        q = q.filter(CertificateType.id != exclude_id)
    if q.first() is not None:
        raise HTTPException(409, f"A certificate type called “{name}” already exists. Choose another title.")


def _get(db: Session, type_id: int) -> CertificateType:
    t = db.query(CertificateType).filter(CertificateType.id == type_id).first()
    if t is None:
        raise HTTPException(404, "Certificate type not found")
    return t


def _commit(db: Session, t: CertificateType) -> CertificateType:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A certificate type with this title already exists. Choose another title.")
    db.refresh(t)
    return t


@router.get("/types", response_model=List[CertificateTypeRead])
def list_types(db: Session = Depends(get_db), _: str = Depends(get_current_admin)):
    _seed_defaults(db)
    return db.query(CertificateType).order_by(CertificateType.position, CertificateType.id).all()


@router.post("/types", response_model=CertificateTypeRead, status_code=status.HTTP_201_CREATED)
def create_type(body: CertificateTypeIn, db: Session = Depends(get_db), _: str = Depends(get_current_admin)):
    _ensure_name_free(db, body.name)
    position = (db.query(func.max(CertificateType.position)).scalar() or 0) + 1
    t = CertificateType(**body.model_dump(), position=position)
    db.add(t)
    return _commit(db, t)


@router.put("/types/{type_id}", response_model=CertificateTypeRead)
def update_type(type_id: int, body: CertificateTypeIn, db: Session = Depends(get_db),
                _: str = Depends(get_current_admin)):
    t = _get(db, type_id)
    _ensure_name_free(db, body.name, exclude_id=type_id)
    for key, value in body.model_dump().items():
        setattr(t, key, value)
    return _commit(db, t)


@router.delete("/types/{type_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_type(type_id: int, db: Session = Depends(get_db), _: str = Depends(get_current_admin)):
    t = _get(db, type_id)
    if db.query(func.count(CertificateType.id)).scalar() <= 1:
        raise HTTPException(400, "Keep at least one certificate type.")
    db.delete(t)
    db.commit()   # issued certificates keep their own copy of the title and fields
    return None


@router.get("/field-library")
async def get_field_library(template_name: Optional[str] = None, _: str = Depends(get_current_admin)):
    """Icons (cut from the chosen template), the default fields and the limits."""
    path = _find_template(template_name) if template_name else None
    return await run_in_threadpool(field_library, path)
