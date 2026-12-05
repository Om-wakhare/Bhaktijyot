"""Certificate text must never break: every value stays inside its own box.

Run either way (no extra packages needed):
    venv/Scripts/python.exe -m pytest tests/test_certificate_renderer.py
    venv/Scripts/python.exe tests/test_certificate_renderer.py

Each field is drawn alone on a transparent A4 canvas with many awkward inputs;
the drawn pixels must lie inside the field's box (its row, after the colon, up
to the end of its underline), or the field must be flagged so the certificate
is refused. Boxes are also checked to never overlap each other.
"""
from __future__ import annotations

import hashlib
import io
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("GENERATED_DIR", tempfile.mkdtemp(prefix="bj-cert-test-"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused/unused")

from PIL import Image, ImageDraw  # noqa: E402

from app.services import certificate_renderer as cr  # noqa: E402

TEMPLATE = BACKEND / "uploads" / "cert_templates" / "certificateimage.png"
W, H = cr.A4_PORTRAIT
SCALE = W / cr.DESIGN_W

SAMPLES = [
    "", " ", "A", "Golden Yellow", "9 (Mohs)", "1.762 – 1.770", "10× loupe", "±0.01", "½ ct",
    "5.25 Cts (5.8 Ratti) / 1.05 g",
    "No indication of heating or any other treatment",
    "Certified natural gemstone, suitable for astrological use as advised",
    "Natural silk inclusions, fingerprints and colour zoning visible under magnification",
    "Supercalifragilisticexpialidociousandevenlongerwordwithoutanyspaces",
    "W" * 60, "WWW WWW " * 12,
    "Line one\nLine two\tand a tab",
    "पुखराज रत्न", "Pukhraj पुखराज ₹ 5,000", "नीलम (Blue Sapphire)",
    "Ruby 💎",                         # emoji: no font can draw it → must be flagged
    "x" * 200,
]


def _ink_bbox(fit: cr.FieldFit, slot: cr.Slot):
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cr.draw_fit(ImageDraw.Draw(layer), fit, slot, SCALE)
    return layer.getchannel("A").getbbox()


def _box(slot: cr.Slot):
    return (slot.x0 * SCALE, slot.top * SCALE, slot.x1 * SCALE, slot.bottom * SCALE)


def test_slots_never_overlap():
    boxes = [(s.key, _box(s)) for s in cr.PORTRAIT_SLOTS]
    for i, (ka, a) in enumerate(boxes):
        for kb, b in boxes[i + 1:]:
            apart = a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]
            assert apart, f"slots {ka} and {kb} overlap"


def test_every_field_stays_inside_its_box():
    checked = 0
    for slot in cr.PORTRAIT_SLOTS:
        x0, y0, x1, y1 = _box(slot)
        for text in SAMPLES:
            fit = cr.fit_slot(text, slot, SCALE)
            if fit.status in ("empty",):
                assert _ink_bbox(fit, slot) is None
                continue
            if fit.status in ("too_long", "unprintable"):
                assert fit.message, f"{slot.key}: flagged without a message"
                continue
            assert fit.status in ("ok", "shrunk", "wrapped"), fit.status
            assert slot.min_px <= fit.size_px <= slot.max_px
            assert 1 <= len(fit.lines) <= slot.max_lines
            bb = _ink_bbox(fit, slot)
            assert bb is not None, f"{slot.key}: nothing drawn for {text!r}"
            tol = 1
            inside = bb[0] >= x0 - tol and bb[1] >= y0 - tol and bb[2] <= x1 + tol and bb[3] <= y1 + tol
            assert inside, f"{slot.key}: {text!r} drew {bb}, outside its box {tuple(round(v) for v in (x0, y0, x1, y1))}"
            checked += 1
    assert checked > 100


def test_problem_inputs_are_flagged():
    slot = next(s for s in cr.PORTRAIT_SLOTS if s.key == "colour")
    assert cr.fit_slot("Ruby 💎", slot, SCALE).status == "unprintable"
    assert cr.fit_slot("x" * 200, slot, SCALE).status == "too_long"
    assert cr.fit_slot("Golden Yellow", slot, SCALE).status == "ok"
    assert cr.fit_slot("पुखराज रत्न", slot, SCALE).status in ("ok", "shrunk")


def test_text_is_cleaned():
    assert cr.clean_text("  Deep \n Red\t ") == "Deep Red"
    assert cr.clean_text("a­b") == "ab"            # soft hyphen removed
    assert cr.format_issue_date("2026-11-28") == "28 Nov 2026"
    assert cr.format_issue_date("23 July 2025") == "23 July 2025"


def test_generate_refuses_when_text_does_not_fit():
    try:
        cr.generate_certificate_image(TEMPLATE, None, {"remark": "x" * 200}, None, "TESTREFUSE")
    except cr.CertificateTextError as exc:
        assert "remark" in exc.problems
    else:
        raise AssertionError("a certificate with overflowing text was issued")
    assert not (Path(os.environ["GENERATED_DIR"]) / "TESTREFUSE.png").exists()


def test_full_certificate_is_identical_every_time():
    data = {
        "certificate_no": "BJ-2026-0042", "issue_date": "2026-11-28", "stone_name": "Yellow Sapphire (Pukhraj)",
        "colour": "Golden Yellow", "shape": "Oval Mixed Cut", "transparency": "Transparent", "hardness": "9 (Mohs)",
        "magnification": "10× loupe, natural inclusions seen", "treatment": "No indication of heating",
        "remark": "Certified natural gemstone, suitable for astrological use", "on_behalf": "Shri Ramesh Kulkarni",
        "weight": "5.25 Cts (5.8 Ratti)", "cut": "Brilliant / Step", "ri": "1.762 – 1.770",
        "specific_gravity": "3.99 – 4.01", "observation": "Natural silk inclusions", "origin": "Ceylon (Sri Lanka)",
    }
    photo = io.BytesIO()
    Image.new("RGB", (600, 600), (200, 150, 30)).save(photo, "PNG")

    def render():
        photo.seek(0)
        image, fits = cr.render_certificate(TEMPLATE, io.BytesIO(photo.getvalue()), data, None, "SAMEEVERYTIME")
        assert not cr.problems_of(fits), cr.problems_of(fits)
        return hashlib.sha256(image.tobytes()).hexdigest()

    assert render() == render()


def test_fonts_are_bundled_and_complete():
    for face in (cr.VALUE_FACE, cr.HEADER_FACE, cr.STONE_FACE, cr.DEVANAGARI_FACE):
        assert face.path.is_file(), face.path
        assert len(face.codepoints) > 300
    for ch in "₹पु":
        assert cr.DEVANAGARI_FACE.covers(ch)


if __name__ == "__main__":
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {name}: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
