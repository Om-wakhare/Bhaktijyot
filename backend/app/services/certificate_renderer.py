"""Certificate renderer: prints gemstone details onto the certificate template.

Built so the text on a certificate can never "break":

- Fonts are bundled (app/assets/fonts, SIL Open Font Licence), so the output is
  identical on every machine. Nothing depends on system fonts.
- Every value has an exact box measured from the template image (its row,
  after the printed colon, up to the end of its underline). Text sits on the
  label's baseline; if it is too wide it is made smaller, then wrapped to two
  lines inside the row. It can never cross its underline, the next column or
  a printed label.
- If text cannot fit even at the smallest readable size, the field is reported
  as too long and `generate_certificate_image` refuses to issue it. The admin
  preview shows these problems live while typing.
- Characters that no bundled font can draw (e.g. emoji) are reported instead of
  printing empty boxes. Devanagari and ₹ fall back to Noto Serif Devanagari.
"""
from __future__ import annotations

import io
import re
import struct
import unicodedata
import uuid
from dataclasses import dataclass, replace
from functools import cached_property, lru_cache
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps, features

from app.core.config import settings

# ---------------------------------------------------------------------------
# Canvas: A4 at 300 DPI
# ---------------------------------------------------------------------------
A4_PORTRAIT = (2480, 3508)
A4_LANDSCAPE = (3508, 2480)

# The portrait layout below is measured on the "Bhakti Jyot Gemstone Laboratory"
# template (uploads/cert_templates/certificateimage.png, 1055 × 1491 px). A
# higher-resolution copy of the same design works too: positions are scaled.
DESIGN_W, DESIGN_H = 1055, 1491

FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"

RGB = Tuple[int, int, int]
INK: RGB = (33, 27, 18)          # values: warm near-black, like the printed labels
CREAM: RGB = (243, 229, 192)     # values on the dark green header band
DEEP_GOLD: RGB = (140, 100, 26)  # stone name: the heading's gold, darkened for print contrast


# ---------------------------------------------------------------------------
# Fonts
# ---------------------------------------------------------------------------

def _cmap_codepoints(path: Path) -> frozenset[int]:
    """Code points a TrueType font can draw (reads its 'cmap' table: format 12 or 4)."""
    data = path.read_bytes()
    (num_tables,) = struct.unpack(">H", data[4:6])
    cmap_off = None
    for i in range(num_tables):
        tag, _chk, offset, _len = struct.unpack(">4sIII", data[12 + 16 * i: 28 + 16 * i])
        if tag == b"cmap":
            cmap_off = offset
            break
    if cmap_off is None:
        return frozenset()
    (_ver, n_sub) = struct.unpack(">HH", data[cmap_off: cmap_off + 4])
    chosen: Optional[Tuple[int, int]] = None
    for i in range(n_sub):
        pid, _eid, off = struct.unpack(">HHI", data[cmap_off + 4 + 8 * i: cmap_off + 12 + 8 * i])
        if pid not in (0, 3):
            continue
        (fmt,) = struct.unpack(">H", data[cmap_off + off: cmap_off + off + 2])
        if fmt == 12:
            chosen = (12, cmap_off + off)
            break
        if fmt == 4 and chosen is None:
            chosen = (4, cmap_off + off)
    if chosen is None:
        return frozenset()

    fmt, o = chosen
    cps: set[int] = set()
    if fmt == 12:
        (n_groups,) = struct.unpack(">I", data[o + 12: o + 16])
        for g in range(n_groups):
            start, end, _gid = struct.unpack(">III", data[o + 16 + 12 * g: o + 28 + 12 * g])
            cps.update(range(start, end + 1))
    else:
        (seg2,) = struct.unpack(">H", data[o + 6: o + 8])
        segs = seg2 // 2
        ends = struct.unpack(f">{segs}H", data[o + 14: o + 14 + seg2])
        starts = struct.unpack(f">{segs}H", data[o + 16 + seg2: o + 16 + 2 * seg2])
        deltas = struct.unpack(f">{segs}h", data[o + 16 + 2 * seg2: o + 16 + 3 * seg2])
        ro_pos = o + 16 + 3 * seg2
        range_offs = struct.unpack(f">{segs}H", data[ro_pos: ro_pos + seg2])
        for s in range(segs):
            for c in range(starts[s], ends[s] + 1):
                if c == 0xFFFF:
                    continue
                if range_offs[s] == 0:
                    gid = (c + deltas[s]) & 0xFFFF
                else:
                    addr = ro_pos + 2 * s + range_offs[s] + 2 * (c - starts[s])
                    (gid,) = struct.unpack(">H", data[addr: addr + 2])
                    if gid:
                        gid = (gid + deltas[s]) & 0xFFFF
                if gid:
                    cps.add(c)
    return frozenset(cps)


@lru_cache(maxsize=512)
def _load_font(path: str, px: int, axes: Tuple[int, ...]) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(path, px)
    if axes:
        font.set_variation_by_axes(list(axes))
    return font


class FontFace:
    """A bundled font file at a fixed weight (variable fonts: axis values in the font's own order)."""

    def __init__(self, filename: str, axes: Tuple[int, ...], fallback: Optional["FontFace"] = None):
        self.path = FONT_DIR / filename
        self.axes = axes
        self.fallback = fallback   # drawn for characters this font lacks (Devanagari, ₹)

    @cached_property
    def codepoints(self) -> frozenset[int]:
        return _cmap_codepoints(self.path)

    def covers(self, ch: str) -> bool:
        return ord(ch) in self.codepoints

    def at(self, px: int) -> ImageFont.FreeTypeFont:
        return _load_font(str(self.path), max(1, int(px)), self.axes)


# Noto Serif Devanagari's axes are (wght, wdth); weights match the Latin face they stand in for
_DEV = "NotoSerifDevanagari-Variable.ttf"
DEVANAGARI_FACE = FontFace(_DEV, (500, 100))
VALUE_FACE = FontFace("EBGaramond-Variable.ttf", (500,), DEVANAGARI_FACE)                 # Medium
HEADER_FACE = FontFace("EBGaramond-Variable.ttf", (600,), FontFace(_DEV, (600, 100)))    # SemiBold
STONE_FACE = FontFace("Cinzel-Variable.ttf", (700,), FontFace(_DEV, (700, 100)))         # Bold caps
FACES = {"value": VALUE_FACE, "header": HEADER_FACE, "stone": STONE_FACE}


# Devanagari needs complex text layout (libraqm) to put vowel signs in the right
# place. Without it Hindi would print scrambled, so it is refused instead.
COMPLEX_LAYOUT = bool(features.check("raqm"))


def _needs_shaping(ch: str) -> bool:
    cp = ord(ch)
    return 0x0900 <= cp <= 0x097F or 0xA8E0 <= cp <= 0xA8FF


# ---------------------------------------------------------------------------
# Text clean-up
# ---------------------------------------------------------------------------
_JOINERS = {"‌", "‍"}  # needed for correct Devanagari shaping
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def clean_text(value: Any) -> str:
    """One tidy line: NFC, no control/format characters, single spaces."""
    s = unicodedata.normalize("NFC", "" if value is None else str(value))
    out = []
    for ch in s:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Zl", "Zp") or cat == "Zs":
            out.append(" ")
        elif cat == "Cf" and ch not in _JOINERS:
            continue
        else:
            out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def format_issue_date(value: Any) -> str:
    """'2026-11-28' → '28 Nov 2026'; anything else is printed as typed."""
    s = clean_text(value)
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{d:02d} {_MONTHS[mo - 1]} {y}"
    return s


# ---------------------------------------------------------------------------
# Layout: where each value goes (design pixels on the 1055 × 1491 template)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Slot:
    key: str
    label: str
    x0: float               # horizontal box for the ink
    x1: float
    top: float              # vertical limits for the ink
    bottom: float
    baseline: Optional[float]  # single-line baseline; None = centred vertically in the box
    align: str              # "left" | "center"
    face: str               # key in FACES
    max_px: int             # font sizes in A4 pixels (300 DPI): 25 px ≈ 6 pt
    min_px: int
    wrap_px: int            # largest size used when wrapping to two lines
    max_lines: int
    color: RGB


def _row(key: str, label: str, baseline: int, x0: int, line_end: int) -> Slot:
    underline = baseline + 18          # every underline is 18 px under the label baseline
    return Slot(
        key=key, label=label, x0=x0, x1=line_end - 3,
        top=underline - 50, bottom=underline - 2,   # stays inside its own row
        baseline=baseline, align="left", face="value",
        max_px=38, min_px=25, wrap_px=32, max_lines=2, color=INK,
    )


# Measured from the template: colons at x 298–299 (left) and 784–785 (right);
# label baselines from the colon dots; underline ends from the gold rules.
_LEFT_X0, _RIGHT_X0 = 311, 798
PORTRAIT_SLOTS: List[Slot] = [
    # Header band (light text on dark green); underlines at y 472
    Slot("certificate_no", "Certificate ID", 104, 335, 437, 470, 464, "center", "header",
         46, 28, 46, 1, CREAM),
    Slot("issue_date", "Date of issue", 716, 947, 437, 470, 464, "center", "header",
         46, 28, 46, 1, CREAM),
    # Left column
    _row("colour", "Colour", 642, _LEFT_X0, 497),
    _row("shape", "Shape", 695, _LEFT_X0, 497),
    _row("transparency", "Transparency", 748, _LEFT_X0, 496),
    _row("hardness", "Hardness", 803, _LEFT_X0, 480),
    _row("magnification", "Magnification", 857, _LEFT_X0, 480),
    _row("treatment", "Treatment", 908, _LEFT_X0, 480),
    _row("remark", "Remark", 960, _LEFT_X0, 480),
    _row("on_behalf", "On behalf", 1013, _LEFT_X0, 480),
    # Right column
    _row("weight", "Weight", 642, _RIGHT_X0, 972),
    _row("cut", "Cut", 695, _RIGHT_X0, 972),
    _row("ri", "Refractive index", 748, _RIGHT_X0, 972),
    _row("specific_gravity", "Specific gravity", 803, _RIGHT_X0, 972),
    _row("observation", "Observation", 857, _RIGHT_X0, 972),
    _row("origin", "Origin", 909, _RIGHT_X0, 972),
    # "Name of the stone" box (frame y 1075–1175; its label tab starts at y 1170)
    Slot("stone_name", "Name of the stone", 304, 736, 1084, 1166, None, "center", "stone",
         84, 36, 58, 2, DEEP_GOLD),
]
SLOT_KEYS = [s.key for s in PORTRAIT_SLOTS]

# Inner area of the "Gemstone image" frame, above its label tab (design px)
PHOTO_BOX = (92, 1170, 234, 1358)
# The printed QR code inside the "Scan to verify" frame (design px)
QR_BOX = (812, 949, 948, 1083)


# ---------------------------------------------------------------------------
# Fitting
# ---------------------------------------------------------------------------

@dataclass
class FieldFit:
    status: str                 # empty | ok | shrunk | wrapped | too_long | unprintable
    text: str = ""
    size_px: int = 0
    lines: List[str] = None     # type: ignore[assignment]
    message: str = ""
    bad_chars: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "size_pt": round(self.size_px * 72 / 300, 1) if self.size_px else 0,
            "lines": len(self.lines or []),
            "message": self.message,
        }


def _runs(text: str, face: FontFace) -> List[Tuple[str, FontFace]]:
    """Split text into runs drawn with the main face or the Devanagari fallback."""
    runs: List[Tuple[str, FontFace]] = []
    for ch in text:
        if ch == " " or unicodedata.category(ch).startswith("M") or ch in _JOINERS:
            target = runs[-1][1] if runs else face  # spaces/marks stay with their run
        elif face.covers(ch) or face.fallback is None:
            target = face
        else:
            target = face.fallback
        if runs and runs[-1][1] is target:
            runs[-1] = (runs[-1][0] + ch, target)
        else:
            runs.append((ch, target))
    return runs


def unprintable_chars(text: str, face: FontFace) -> str:
    bad = []
    for ch in text:
        if not COMPLEX_LAYOUT and _needs_shaping(ch):
            if ch not in bad:
                bad.append(ch)
            continue
        if ch == " " or ch in _JOINERS or unicodedata.category(ch).startswith("M"):
            continue
        if not face.covers(ch) and not (face.fallback and face.fallback.covers(ch)) and ch not in bad:
            bad.append(ch)
    return "".join(bad)


def _width(text: str, face: FontFace, px: int) -> float:
    return sum(f.at(px).getlength(t) for t, f in _runs(text, face))


def _wrap(text: str, face: FontFace, px: int, max_w: float) -> List[str]:
    """Greedy word wrap; a word wider than the box is broken between characters."""
    lines: List[str] = []
    current = ""
    for word in text.split(" "):
        candidate = f"{current} {word}".strip()
        if _width(candidate, face, px) <= max_w:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = ""
        piece = ""
        for ch in word:  # very long word: hard-break it
            if _width(piece + ch, face, px) <= max_w:
                piece += ch
            else:
                lines.append(piece)
                piece = ch
        current = piece
    if current:
        lines.append(current)
    return lines


def _line_height(px: int) -> float:
    return px * 1.08


def _cap_height(face: FontFace, px: int) -> float:
    bbox = face.at(px).getbbox("H", anchor="ls")
    return float(-bbox[1])


def _descent(face: FontFace, px: int) -> float:
    """How far the deepest common descenders reach below the baseline."""
    faces = [face] + ([face.fallback] if face.fallback else [])
    deepest = max(float(f.at(px).getbbox("gjpqyQ", anchor="ls")[3]) for f in faces)
    return deepest


def _line_ink(line: str, face: FontFace, px: int) -> Tuple[float, float, float, float]:
    """Ink extents of a line relative to its origin on the baseline: (left, top, right, bottom)."""
    x = 0.0
    left = top = float("inf")
    right = bottom = float("-inf")
    for run, f in _runs(line, face):
        font = f.at(px)
        if run.strip():
            l, t, r, b = font.getbbox(run, anchor="ls")
            left, top, right, bottom = min(left, x + l), min(top, t), max(right, x + r), max(bottom, b)
        x += font.getlength(run)
    if left == float("inf"):
        return 0.0, 0.0, 0.0, 0.0
    return left, top, right, bottom


def _placement(lines: List[str], slot: Slot, face: FontFace, px: int, scale: float) -> List[Tuple[float, float]]:
    """(x, baseline) for each line, positioned by the ink itself (not the pen origin)."""
    lh = _line_height(px)
    x0, x1 = slot.x0 * scale, slot.x1 * scale
    if slot.baseline is not None and len(lines) == 1:
        baselines = [slot.baseline * scale]                     # sits on the label's baseline
    elif slot.baseline is not None:
        last = slot.bottom * scale - _descent(face, px) - 1     # deepest descender just clears the box
        baselines = [last - lh * (len(lines) - 1 - i) for i in range(len(lines))]
    else:                                                       # centre the block in its box
        cap = _cap_height(face, px)
        block = cap + lh * (len(lines) - 1)
        first = (slot.top + slot.bottom) / 2 * scale - block / 2 + cap
        baselines = [first + lh * i for i in range(len(lines))]
    out = []
    for line, base in zip(lines, baselines):
        l, _t, r, _b = _line_ink(line, face, px)
        if slot.align == "center":
            x = (x0 + x1) / 2 - (l + r) / 2      # centre the ink
        else:
            x = x0 - l                           # ink starts exactly at the box edge
        out.append((x, base))
    return out


def _ink_inside(lines: List[str], slot: Slot, face: FontFace, px: int, scale: float) -> bool:
    """Do the actual glyph shapes (descenders, accents, matras…) stay inside the box?"""
    left, top, right, bottom = slot.x0 * scale, slot.top * scale, slot.x1 * scale, slot.bottom * scale
    for line, (x, base) in zip(lines, _placement(lines, slot, face, px, scale)):
        l, t, r, b = _line_ink(line, face, px)
        if x + l < left - 0.5 or x + r > right + 0.5 or base + t < top - 0.5 or base + b > bottom + 0.5:
            return False
    return True


def fit_slot(raw: Any, slot: Slot, scale: float) -> FieldFit:
    text = clean_text(raw)
    if not text:
        return FieldFit("empty", lines=[])
    face = FACES[slot.face]
    bad = unprintable_chars(text, face)
    if bad:
        if not COMPLEX_LAYOUT and any(_needs_shaping(c) for c in bad):
            msg = "Hindi text can't be printed correctly on this server yet. Please write it in English letters."
        else:
            msg = f"These characters can't be printed on the certificate: {' '.join(bad)}"
        return FieldFit("unprintable", text, lines=[], bad_chars=bad, message=msg)
    max_w = (slot.x1 - slot.x0) * scale
    box_h = (slot.bottom - slot.top) * scale

    # 1) One line: full size, or a little smaller (two comfortable lines read
    #    better than one tiny line, so single-line shrinking stops at ~84%)
    single_floor = max(slot.min_px, round(slot.max_px * 0.84)) if slot.max_lines >= 2 else slot.min_px
    for px in range(slot.max_px, single_floor - 1, -1):
        if _width(text, face, px) <= max_w and _ink_inside([text], slot, face, px, scale):
            status = "ok" if px == slot.max_px else "shrunk"
            msg = "" if status == "ok" else "Printed a little smaller so it fits."
            return FieldFit(status, text, px, [text], msg)

    # 2) Two lines, if the slot allows it, down to the smallest readable size
    if slot.max_lines >= 2:
        for px in range(min(slot.wrap_px, single_floor), slot.min_px - 1, -1):
            lines = _wrap(text, face, px, max_w)
            if (len(lines) <= slot.max_lines and _line_height(px) * len(lines) <= box_h
                    and _ink_inside(lines, slot, face, px, scale)):
                if len(lines) == 1:
                    return FieldFit("shrunk", text, px, lines, "Printed a little smaller so it fits.")
                return FieldFit("wrapped", text, px, lines, "Printed on two lines so it fits.")

    # 3) Doesn't fit: report how much would
    full_w = _width(text, face, slot.min_px)
    fits = max(1, int(len(text) * (max_w * slot.max_lines) / full_w) - 2)
    return FieldFit("too_long", text, slot.min_px, _wrap(text, face, slot.min_px, max_w)[: slot.max_lines],
                    f"Too long to fit on the certificate. Please shorten it (about {fits} characters fit).")


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------

def _draw_line(draw: ImageDraw.ImageDraw, text: str, face: FontFace, px: int,
               x: float, baseline: float, color: RGB) -> None:
    for run, f in _runs(text, face):
        font = f.at(px)
        draw.text((x, baseline), run, font=font, fill=color, anchor="ls")
        x += font.getlength(run)


def draw_fit(draw: ImageDraw.ImageDraw, fit: FieldFit, slot: Slot, scale: float) -> None:
    # Only fitted text is ever drawn; too-long or unprintable values are refused upstream
    if fit.status not in ("ok", "shrunk", "wrapped") or not fit.lines:
        return
    face = FACES[slot.face]
    for line, (x, base) in zip(fit.lines, _placement(fit.lines, slot, face, fit.size_px, scale)):
        _draw_line(draw, line, face, fit.size_px, x, base, slot.color)


def _paste_cover(canvas: Image.Image, src: Path, box: Tuple[int, int, int, int]) -> bool:
    left, top, right, bottom = box
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im).convert("RGBA")
            im = ImageOps.fit(im, (right - left, bottom - top), Image.Resampling.LANCZOS)
            canvas.alpha_composite(im, (left, top))
        return True
    except Exception:  # noqa: BLE001 — a bad photo must not stop the certificate
        return False


def _scaled_box(box: Tuple[float, float, float, float], scale: float) -> Tuple[int, int, int, int]:
    return tuple(int(round(v * scale)) for v in box)  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

class CertificateTextError(ValueError):
    """Raised when some field can't be printed properly; `problems` maps key → message."""

    def __init__(self, problems: Dict[str, str]):
        self.problems = problems
        super().__init__("; ".join(f"{k}: {v}" for k, v in problems.items()))


def _prepare_data(certificate_data: Optional[Dict[str, Any]], certificate_code: str) -> Dict[str, Any]:
    data: Dict[str, Any] = dict(certificate_data or {})
    if not clean_text(data.get("certificate_no")):
        data["certificate_no"] = certificate_code
    if data.get("issue_date"):
        data["issue_date"] = format_issue_date(data["issue_date"])
    return data


@lru_cache(maxsize=6)
def _template_image(path: str, mtime_ns: int, size: Tuple[int, int]) -> Image.Image:
    """Decoded + resized template, kept in memory (re-read automatically if the file changes)."""
    with Image.open(path) as bg:
        bg = bg.convert("RGBA")
        if bg.size != size:
            bg = bg.resize(size, Image.Resampling.LANCZOS)
        return bg


def _template_is_portrait(background_path: Path) -> bool:
    with Image.open(background_path) as bg:   # reads only the header
        return bg.height > bg.width


def _open_canvas(background_path: Path, width: Optional[int] = None) -> Image.Image:
    """A fresh copy of the template at A4 size (or scaled to `width`, keeping A4 proportions)."""
    a4 = A4_PORTRAIT if _template_is_portrait(background_path) else A4_LANDSCAPE
    size = a4 if width is None else (width, round(width * a4[1] / a4[0]))
    st = Path(background_path).stat()
    return _template_image(str(background_path), st.st_mtime_ns, size).copy()


def fit_portrait(data: Dict[str, Any], scale: float) -> Dict[str, FieldFit]:
    return {slot.key: fit_slot(data.get(slot.key), slot, scale) for slot in PORTRAIT_SLOTS}


def render_certificate(
    background_path: Path,
    product_image_path: Optional[Path],
    certificate_data: Optional[Dict[str, Any]],
    free_text: Optional[str],
    certificate_code: str,
) -> Tuple[Image.Image, Dict[str, FieldFit]]:
    """Draw everything; returns the A4 image and how each field was fitted."""
    canvas = _open_canvas(background_path)
    draw = ImageDraw.Draw(canvas)
    data = _prepare_data(certificate_data, certificate_code)
    W, H = canvas.size

    if H > W:
        scale = W / DESIGN_W
        fits = fit_portrait(data, scale)
        for slot in PORTRAIT_SLOTS:
            draw_fit(draw, fits[slot.key], slot, scale)
        if product_image_path:
            _paste_cover(canvas, product_image_path, _scaled_box(PHOTO_BOX, scale))
        qr_raw = data.get("qr_image_path")
        if qr_raw:
            _paste_cover(canvas, Path(str(qr_raw)), _scaled_box(QR_BOX, scale))
    else:
        fits = {}
        _render_landscape(canvas, draw, data, product_image_path, free_text, W, H)
    return canvas.convert("RGB"), fits


def problems_of(fits: Dict[str, FieldFit]) -> Dict[str, str]:
    return {k: f.message for k, f in fits.items() if f.status in ("too_long", "unprintable")}


PREVIEW_WIDTH = 900  # px; the admin page shows it at about 500 px, so this stays sharp on most screens


def preview_certificate(
    background_path: Path,
    product_image_path: Optional[Path],
    certificate_data: Optional[Dict[str, Any]],
    free_text: Optional[str] = None,
    width: int = PREVIEW_WIDTH,
) -> Tuple[bytes, Dict[str, Dict[str, Any]]]:
    """Small JPEG of what will be printed, plus the fitting report.

    Fitting (sizes, line breaks, too long or not) is decided at full A4 print
    size, exactly as for the real certificate; only the drawing happens at
    preview size, so the preview is fast but shows the same layout.
    """
    if not _template_is_portrait(background_path):   # old landscape templates: full render
        image, fits = render_certificate(background_path, product_image_path, certificate_data,
                                         free_text, certificate_code="PREVIEW")
        image.thumbnail((width, width * 2), Image.Resampling.LANCZOS)
    else:
        data = _prepare_data(certificate_data, "PREVIEW")
        fits = fit_portrait(data, A4_PORTRAIT[0] / DESIGN_W)          # print-accurate decisions
        canvas = _open_canvas(background_path, width)
        draw = ImageDraw.Draw(canvas)
        shrink = width / A4_PORTRAIT[0]
        scale = width / DESIGN_W
        for slot in PORTRAIT_SLOTS:
            fit = fits[slot.key]
            if fit.size_px:
                draw_fit(draw, replace(fit, size_px=max(1, round(fit.size_px * shrink))), slot, scale)
        if product_image_path:
            _paste_cover(canvas, product_image_path, _scaled_box(PHOTO_BOX, scale))
        image = canvas.convert("RGB")
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=76, optimize=True, progressive=True)
    return buf.getvalue(), {k: f.as_dict() for k, f in fits.items()}


def generate_certificate_image(
    background_path: Path,
    product_image_path: Optional[Path],
    certificate_data: Optional[Dict[str, Any]],
    free_text: Optional[str],
    certificate_code: Optional[str] = None,
) -> tuple[str, str]:
    """Render and save the certificate (PNG + print-ready PDF at 300 DPI).

    Raises CertificateTextError (nothing is saved) if any field would not print
    properly. Returns (certificate_code, public PNG path).
    """
    if certificate_code is None:
        certificate_code = uuid.uuid4().hex[:10].upper()
    image, fits = render_certificate(background_path, product_image_path, certificate_data,
                                     free_text, certificate_code)
    problems = problems_of(fits)
    if problems:
        raise CertificateTextError(problems)

    out_dir = settings.GENERATED_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / f"{certificate_code}.png"
    pdf_path = out_dir / f"{certificate_code}.pdf"
    image.save(png_path, format="PNG", dpi=(300, 300))
    image.save(pdf_path, format="PDF", resolution=300)
    return certificate_code, str(PurePosixPath("static") / "generated" / f"{certificate_code}.png")


# ---------------------------------------------------------------------------
# Landscape renderer — legacy label + value template (kept for old templates)
# ---------------------------------------------------------------------------
L_DATA_TOP, L_LABEL_X, L_SEP_X, L_VALUE_X = 0.335, 0.040, 0.230, 0.255
L_ROW_PITCH, L_FREE_GAP = 0.057, 0.028
L_IMG_LEFT, L_IMG_TOP, L_IMG_SIZE = 0.640, 0.330, 0.290
L_RF_X, L_RF_Y = 0.190, 0.855
L_FIELDS: Sequence[Tuple[str, str]] = [
    ("certificate_no", "Certificate No."), ("stone_name", "Stone"), ("size", "Size"),
    ("weight", "Weight"), ("shape", "Shape"), ("transparency", "Transparency"),
    ("colour", "Colour"), ("observation", "Observation"),
]


def _render_landscape(bg: Image.Image, draw: ImageDraw.ImageDraw, data: Dict[str, Any],
                      product_image_path: Optional[Path], free_text: Optional[str], W: int, H: int) -> None:
    px = max(14, int(H * 0.016))
    regular, bold = VALUE_FACE, HEADER_FACE
    pitch = max(20, int(H * L_ROW_PITCH))
    lx, sx, vx = int(W * L_LABEL_X), int(W * L_SEP_X), int(W * L_VALUE_X)
    max_value_w = int(W * L_IMG_LEFT) - vx - 20
    row_y = int(H * L_DATA_TOP)

    def line(text: str, face: FontFace, x: int, y: int, limit: Optional[int] = None) -> None:
        size = px
        while limit and size > 10 and _width(text, face, size) > limit:
            size -= 1
        _draw_line(draw, text, face, size, x, y + size, (0, 0, 0))

    for key, label in L_FIELDS:
        val = clean_text(data.get(key))
        if not val:
            continue
        line(label, bold, lx, row_y)
        line(":", bold, sx, row_y)
        line(val, regular, vx, row_y, max_value_w)
        row_y += pitch

    if free_text and free_text.strip():
        row_y += int(H * L_FREE_GAP)
        for raw in free_text.splitlines():
            text = clean_text(raw)
            if not text:
                row_y += pitch // 2
                continue
            line(text, regular, lx, row_y, int(W * L_IMG_LEFT) - lx - 20)
            row_y += pitch

    rf_val = clean_text(data.get("report_for"))
    if rf_val:
        line(rf_val, bold, int(W * L_RF_X), int(H * L_RF_Y))

    if product_image_path:
        side = int(W * L_IMG_SIZE)
        left, top = int(W * L_IMG_LEFT), int(H * L_IMG_TOP)
        _paste_cover(bg, product_image_path, (left, top, left + side, top + side))
