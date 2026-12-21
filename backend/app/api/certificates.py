import base64
import io
import json
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import get_current_admin
from app.db.session import get_db
from app.models.certificate import Certificate
from app.schemas.certificate import CertificateListResponse, CertificateRead
from app.schemas.certificate_type import FIELD_ID, RESERVED_IDS
from app.services.certificate_renderer import (
    DEFAULT_ICON,
    ICONS,
    PROBLEM_STATUSES,
    SLOT_KEYS,
    CertificateTextError,
    clean_text,
    generate_certificate_image,
    preview_certificate,
)
from app.services.storage import delete_public_file, is_inside, public_path, public_to_disk

router = APIRouter(prefix="/certificates", tags=["certificates"])

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_TEMPLATE_BYTES = 15 * 1024 * 1024
MAX_PHOTO_BYTES = 8 * 1024 * 1024
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,79}$")


# ── Helpers ────────────────────────────────────────────────────────────────────

def _safe_template_name(name: str) -> str:
    """Template names become file names: letters, digits, spaces, '-' and '_' only."""
    cleaned = re.sub(r"[^A-Za-z0-9 _-]+", "-", (name or "").strip()).strip(" -_")[:80]
    if not cleaned or not _SAFE_NAME.match(cleaned):
        raise HTTPException(400, "Template name must use letters, numbers, spaces, hyphens or underscores.")
    return cleaned


def _check_image_bytes(content: bytes, max_bytes: int, what: str) -> None:
    if len(content) > max_bytes:
        raise HTTPException(400, f"{what} is too large (max {max_bytes // (1024 * 1024)} MB).")
    try:
        Image.open(io.BytesIO(content)).verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(400, f"{what} is not a readable image.")


# Fields a certificate can carry (portrait slots + legacy landscape fields)
_DATA_KEYS = set(SLOT_KEYS) | {"size", "report_for"}
# What the certificate shows: title, tags, and its own list of fields ("rows")
_LAYOUT_TEXT_KEYS = {"title", "name_label", "photo_label"}
MAX_VALUE_CHARS = 200  # hard ceiling; whether text fits is decided by the renderer
MAX_LAYOUT_CHARS = 100  # same for titles, tags and field names
MAX_SENT_ROWS = 40      # more than the renderer's 16 is reported as a problem, not an error


def _clean_value(key: str, value: Any, max_chars: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise HTTPException(400, f"{key} must be text")
    text = clean_text(value)
    if len(text) > max_chars:
        raise HTTPException(400, f"{key} is longer than {max_chars} characters")
    return text


def _parse_rows(value: Any) -> List[Dict[str, str]]:
    if not isinstance(value, list):
        raise HTTPException(400, "rows must be a list of fields")
    if len(value) > MAX_SENT_ROWS:
        raise HTTPException(400, f"A certificate can't list more than {MAX_SENT_ROWS} fields")
    rows: List[Dict[str, str]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise HTTPException(400, "Each field must be an object")
        rid = str(item.get("id") or "").strip()
        if not FIELD_ID.match(rid) or rid in RESERVED_IDS or rid in seen:
            raise HTTPException(400, "Each field needs its own id (lowercase letters, digits, '-' or '_')")
        seen.add(rid)
        icon = item.get("icon")
        rows.append({
            "id": rid,
            "label": _clean_value("Field name", item.get("label"), MAX_LAYOUT_CHARS),
            "icon": icon if icon in ICONS else DEFAULT_ICON,
            "value": _clean_value(f"Value of {rid}", item.get("value"), MAX_VALUE_CHARS),
        })
    return rows


def _parse_certificate_data(raw: Optional[str]) -> Dict[str, Any]:
    """Validate and tidy the JSON of certificate fields (unknown keys are ignored)."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(400, "certificate_data must be a valid JSON object")
    if not isinstance(parsed, dict):
        raise HTTPException(400, "certificate_data must be a JSON object")
    data: Dict[str, Any] = {}
    for key, value in parsed.items():
        if key == "qr_image_path" and value:
            data[key] = str(value)
            continue
        if key == "rows" and value is not None:
            data["rows"] = _parse_rows(value)
            continue
        if key in _LAYOUT_TEXT_KEYS and value is not None:
            data[key] = _clean_value(key, value, MAX_LAYOUT_CHARS)   # kept even if empty: reported
            continue
        if key == "type_id" and isinstance(value, int) and not isinstance(value, bool):
            data[key] = value
            continue
        if key not in _DATA_KEYS or value is None:
            continue
        text = _clean_value(key, value, MAX_VALUE_CHARS)
        if text:
            data[key] = text
    return data


def _number_taken(db: Session, number: str) -> bool:
    """Is this certificate number already printed on (or issued as the code of) another certificate?"""
    n = number.strip().upper()
    if not n:
        return False
    return db.query(Certificate.id).filter(or_(
        Certificate.certificate_code == n,
        func.upper(Certificate.certificate_data["certificate_no"].as_string()) == n,
    )).first() is not None


async def _read_photo(product_image: Optional[UploadFile]) -> Optional[tuple[bytes, str]]:
    if product_image is None or not product_image.filename:
        return None
    ext = Path(product_image.filename).suffix.lower()
    if ext not in _IMAGE_EXTS:
        raise HTTPException(400, "Gemstone photo must be a PNG, JPG or WebP image.")
    content = await product_image.read(MAX_PHOTO_BYTES + 1)
    _check_image_bytes(content, MAX_PHOTO_BYTES, "Gemstone photo")
    return content, ext


def _text_problem_response(problems: Dict[str, str], data: Optional[Dict[str, Any]] = None) -> JSONResponse:
    labels = {
        "certificate_no": "Certificate ID", "issue_date": "Date of issue", "stone_name": "Name of the stone",
        "colour": "Colour", "shape": "Shape", "transparency": "Transparency", "hardness": "Hardness",
        "magnification": "Magnification", "treatment": "Treatment", "remark": "Remark", "on_behalf": "On behalf",
        "weight": "Weight", "cut": "Cut", "ri": "Refractive index", "specific_gravity": "Specific gravity",
        "observation": "Observation", "origin": "Origin",
        "title": "Title", "name_label": "Tag under the name", "photo_label": "Tag under the photo",
        "layout": "Fields",
    }
    for row in (data or {}).get("rows") or []:
        labels[row["id"]] = row["label"] or "Unnamed field"
        labels[f"label:{row['id']}"] = f"Name of field “{row['label']}”" if row["label"] else "Field name"
    summary = " · ".join(f"{labels.get(k, k)}: {v}" for k, v in problems.items())
    return JSONResponse(status_code=422, content={
        "detail": f"Some details won't print properly. {summary}",
        "fields": problems,
    })


def _find_template(name: str) -> Optional[Path]:
    """Return the Path for a stored template by stem name, or None."""
    if not name or not _SAFE_NAME.match(name):
        return None
    d = settings.CERT_TEMPLATES_DIR
    for ext in _IMAGE_EXTS:
        candidate = d / f"{name}{ext}"
        if candidate.exists():
            return candidate
    return None


# ── Template management ────────────────────────────────────────────────────────

@router.get("/templates", response_model=List[dict])
def list_templates(_: str = Depends(get_current_admin)):
    """Return all stored certificate templates."""
    d = settings.CERT_TEMPLATES_DIR
    if not d.exists():
        return []
    return [
        {
            "name": f.stem,
            "filename": f.name,
            "url": f"static/uploads/cert_templates/{f.name}",
        }
        for f in sorted(d.iterdir())
        if f.is_file() and f.suffix.lower() in _IMAGE_EXTS
    ]


@router.post("/templates", status_code=status.HTTP_201_CREATED)
async def upload_template(
    file: UploadFile = File(...),
    _: str = Depends(get_current_admin),
):
    """Upload (or replace) a certificate template image."""
    if not file.filename:
        raise HTTPException(400, "Filename is required")
    ext = Path(file.filename).suffix.lower()
    if ext not in _IMAGE_EXTS:
        raise HTTPException(400, "Only png / jpg / jpeg / webp files are accepted")

    stem = _safe_template_name(Path(file.filename).stem)
    content = await file.read(MAX_TEMPLATE_BYTES + 1)
    _check_image_bytes(content, MAX_TEMPLATE_BYTES, "Template")
    d = settings.CERT_TEMPLATES_DIR
    d.mkdir(parents=True, exist_ok=True)

    # Remove any existing template with the same stem (different extension)
    for old_ext in _IMAGE_EXTS:
        old = d / f"{stem}{old_ext}"
        if old.exists():
            old.unlink()

    dest = d / f"{stem}{ext}"
    dest.write_bytes(content)

    return {"name": stem, "filename": dest.name, "url": f"static/uploads/cert_templates/{dest.name}"}


@router.delete("/templates/{template_name}", status_code=status.HTTP_204_NO_CONTENT)
def delete_template(template_name: str, _: str = Depends(get_current_admin)):
    """Delete a stored template by name (without extension)."""
    path = _find_template(template_name)
    if path is None:
        raise HTTPException(404, "Template not found")
    path.unlink()
    return None


# ── Certificate generation ─────────────────────────────────────────────────────

@router.post("/preview")
async def preview_certificate_endpoint(
    template_name: str = Form(...),
    product_image: Optional[UploadFile] = File(default=None),
    certificate_data: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    """Exactly what would be printed (smaller JPEG) plus how each field fits. Nothing is saved."""
    bg_path = _find_template(template_name)
    if bg_path is None:
        raise HTTPException(404, f"Template '{template_name}' not found")
    data = _parse_certificate_data(certificate_data)
    data.pop("qr_image_path", None)
    photo = await _read_photo(product_image)
    jpeg, report = await run_in_threadpool(
        preview_certificate, bg_path, io.BytesIO(photo[0]) if photo else None, data,
    )
    problems = {k: v["message"] for k, v in report.items() if v["status"] in PROBLEM_STATUSES}
    if data.get("certificate_no") and _number_taken(db, data["certificate_no"]):
        problems["certificate_no"] = "A certificate with this number already exists. Use a different number."
        report["certificate_no"] = {**report.get("certificate_no", {}), "status": "duplicate",
                                    "message": problems["certificate_no"]}
    # The image goes as plain JPEG bytes (a third smaller than base64 in JSON); the
    # fit report rides along in a header, base64-encoded so it stays ASCII.
    fit = json.dumps({"fields": report, "problems": problems}, ensure_ascii=False).encode("utf-8")
    return Response(
        content=jpeg,
        media_type="image/jpeg",
        headers={"X-Certificate-Fit": base64.b64encode(fit).decode("ascii"), "Cache-Control": "no-store"},
    )


@router.post("", response_model=CertificateRead, status_code=status.HTTP_201_CREATED)
async def create_certificate(
    template_name: Optional[str] = Form(default=None),
    product_image: Optional[UploadFile] = File(default=None),
    certificate_data: Optional[str] = Form(default=None),
    free_text: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    """
    Generate a certificate using a stored template selected by name.

    - template_name: stem name of a stored template (required)
    - product_image: gemstone photo (optional)
    - certificate_data: JSON object with gemstone fields
    - free_text: extra lines (legacy landscape template only)

    Refused with 422 (nothing saved) if any field would not print properly.
    """
    if not template_name:
        raise HTTPException(400, "template_name is required — upload a template first")
    bg_path = _find_template(template_name)
    if bg_path is None:
        raise HTTPException(404, f"Template '{template_name}' not found")
    bg_rel_path = f"static/uploads/cert_templates/{bg_path.name}"

    parsed_data = _parse_certificate_data(certificate_data)
    if parsed_data.get("certificate_no") and _number_taken(db, parsed_data["certificate_no"]):
        raise HTTPException(409, f"A certificate numbered {parsed_data['certificate_no']} already exists. "
                                 "Use a different number, or leave it empty for an automatic one.")

    # A QR image may only come from our own uploads folder, never an arbitrary server path.
    # The renderer gets the disk path; what we store (and show publicly) keeps the public path.
    render_data = dict(parsed_data)
    if parsed_data.get("qr_image_path"):
        qr = public_to_disk(str(parsed_data["qr_image_path"]))
        if qr is None or not is_inside(qr, settings.UPLOAD_DIR) or not qr.is_file():
            parsed_data.pop("qr_image_path", None)
            render_data.pop("qr_image_path", None)
        else:
            render_data["qr_image_path"] = str(qr)

    photo = await _read_photo(product_image)
    certificate_code = uuid.uuid4().hex[:10].upper()
    while db.query(Certificate.id).filter(Certificate.certificate_code == certificate_code).first():
        certificate_code = uuid.uuid4().hex[:10].upper()

    # Pillow renders a 300-DPI A4 image + PDF: run it off the event loop
    try:
        certificate_code, generated_rel_path = await run_in_threadpool(
            generate_certificate_image,
            background_path=bg_path,
            product_image_path=io.BytesIO(photo[0]) if photo else None,
            certificate_data=render_data,
            free_text=free_text,
            certificate_code=certificate_code,
        )
    except CertificateTextError as exc:
        return _text_problem_response(exc.problems, parsed_data)

    # Keep the gemstone photo only once the certificate exists
    product_rel_path: Optional[str] = None
    if photo:
        prod_dir = settings.UPLOAD_DIR / settings.PRODUCT_SUBDIR
        prod_dir.mkdir(parents=True, exist_ok=True)
        prod_filename = f"cert_product_{uuid.uuid4().hex[:12]}{photo[1]}"
        (prod_dir / prod_filename).write_bytes(photo[0])
        product_rel_path = public_path("uploads", settings.PRODUCT_SUBDIR, prod_filename)

    certificate = Certificate(
        certificate_code=certificate_code,
        certificate_data=parsed_data or None,
        free_text=free_text,
        background_image_path=bg_rel_path,
        product_image_path=product_rel_path,
        generated_image_path=generated_rel_path,
    )
    db.add(certificate)
    db.commit()
    db.refresh(certificate)
    return certificate


# ── Public verification ────────────────────────────────────────────────────────

@router.get("/verify/{certificate_code}", response_model=CertificateRead)
def verify_certificate(certificate_code: str, db: Session = Depends(get_db)):
    # Codes are issued in upper case; accept whatever case customers type
    code = clean_text(certificate_code).upper()
    if not code:
        raise HTTPException(404, "Certificate not found")
    # Customers may type the automatic code or the number printed as the Certificate ID
    cert = (
        db.query(Certificate).filter(Certificate.certificate_code == code).first()
        or db.query(Certificate).filter(
            func.upper(Certificate.certificate_data["certificate_no"].as_string()) == code
        ).first()
    )
    if not cert:
        raise HTTPException(404, "Certificate not found")
    return cert


# ── Admin list / detail / delete ───────────────────────────────────────────────

@router.get("/admin", response_model=CertificateListResponse)
def admin_list_certificates(
    search: Optional[str] = None,
    page: int = 1,
    limit: int = 20,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    if page < 1:
        raise HTTPException(400, "page must be >= 1")
    if limit < 1 or limit > 100:
        raise HTTPException(400, "limit must be between 1 and 100")

    query = db.query(Certificate)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.filter(or_(
            Certificate.certificate_code.ilike(term),
            Certificate.certificate_data["certificate_no"].as_string().ilike(term),
            Certificate.certificate_data["stone_name"].as_string().ilike(term),
        ))

    total = query.count()
    items = (
        query.order_by(Certificate.created_at.desc(), Certificate.id.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    return CertificateListResponse(items=items, page=page, limit=limit, total=total)


@router.get("/admin/{certificate_id}", response_model=CertificateRead)
def admin_get_certificate(
    certificate_id: int,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    cert = db.query(Certificate).filter(Certificate.id == certificate_id).first()
    if not cert:
        raise HTTPException(404, "Certificate not found")
    return cert


@router.delete("/admin/{certificate_id}", status_code=status.HTTP_204_NO_CONTENT)
def admin_delete_certificate(
    certificate_id: int,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_admin),
):
    cert = db.query(Certificate).filter(Certificate.id == certificate_id).first()
    if not cert:
        raise HTTPException(404, "Certificate not found")

    bg_path = cert.background_image_path
    prod_path = cert.product_image_path
    gen_path = cert.generated_image_path

    db.delete(cert)
    db.commit()

    delete_public_file(prod_path)
    delete_public_file(gen_path)
    if gen_path and gen_path.endswith(".png"):
        delete_public_file(gen_path[:-4] + ".pdf")  # the renderer writes a PDF beside the PNG
    # Do NOT delete the template (bg_path) — it's shared across certificates

    return None
