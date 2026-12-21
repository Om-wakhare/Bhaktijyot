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

The admin can also change what the certificate shows: the title ("Natural
Gemstone", "Natural Rudraksha", …), the two tags ("Name of the stone",
"Gemstone image") and the list of fields (choose, rename, reorder, add,
remove; up to 16). Parts that differ from the printed template are erased
from the template (filled in from the surrounding paper) and drawn again with
the same icons, fonts, colons and gold underlines. Parts left as they are keep
the template's original artwork, so a certificate with the default fields
looks exactly like the designed template.
"""
from __future__ import annotations

import base64
import io
import math
import random
import re
import struct
import unicodedata
import uuid
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
from pathlib import Path, PurePosixPath
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps, features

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
LABEL_INK: RGB = (22, 20, 17)    # redrawn field labels and colons (the template's are near-black)
TAG_CREAM: RGB = (252, 247, 226) # redrawn text on the dark green tags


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
# Redrawn parts of the template. The printed title is Cinzel (its width matches to
# 0.5%); labels are closest to Crimson Pro; Cinzel prints lowercase as small caps,
# exactly like the template's "NATURAL GEMSTONE".
LABEL_FACE = FontFace("CrimsonPro-Variable.ttf", (500,), DEVANAGARI_FACE)                # Medium
TITLE_FACE = FontFace("Cinzel-Variable.ttf", (600,), FontFace(_DEV, (600, 100)))         # SemiBold caps
TAG_FACE = FontFace("CrimsonPro-Variable.ttf", (600,), FontFace(_DEV, (600, 100)))       # SemiBold caps
FACES = {"value": VALUE_FACE, "header": HEADER_FACE, "stone": STONE_FACE,
         "label": LABEL_FACE, "title": TITLE_FACE, "tag": TAG_FACE}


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

HEADER_SLOTS = PORTRAIT_SLOTS[:2]
VALUE_SLOTS = PORTRAIT_SLOTS[2:16]      # the 14 printed rows, in DEFAULT_FIELDS order
STONE_SLOT = PORTRAIT_SLOTS[16]

# Inner area of the "Gemstone image" frame, above its label tab (design px)
PHOTO_BOX = (92, 1170, 234, 1358)
# The printed QR code inside the "Scan to verify" frame (design px)
QR_BOX = (812, 949, 948, 1083)
QR_FRAME_TOP = 935


# ---------------------------------------------------------------------------
# Fields the admin can choose (the template's 14 printed rows are the defaults)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FieldDef:
    id: str
    label: str
    icon: str


DEFAULT_FIELDS: Tuple[FieldDef, ...] = (
    FieldDef("colour", "Color", "colour"),
    FieldDef("shape", "Shape", "shape"),
    FieldDef("transparency", "Transparency", "transparency"),
    FieldDef("hardness", "Hardness", "hardness"),
    FieldDef("magnification", "Magnification", "magnification"),
    FieldDef("treatment", "Treatment", "treatment"),
    FieldDef("remark", "Remark", "remark"),
    FieldDef("on_behalf", "On Behalf", "on_behalf"),
    FieldDef("weight", "Weight", "weight"),
    FieldDef("cut", "Cut", "cut"),
    FieldDef("ri", "Refractive Index (RI)", "ri"),
    FieldDef("specific_gravity", "Specific Gravity", "specific_gravity"),
    FieldDef("observation", "Observation", "observation"),
    FieldDef("origin", "Origin", "origin"),
)

# The icons printed on the template (cut from it, so they always match), by key.
ICONS: Dict[str, str] = {
    "colour": "Palette", "shape": "Hexagon", "transparency": "Light through a lens",
    "hardness": "Diamond", "magnification": "Magnifying glass", "treatment": "Shield",
    "remark": "Note and pen", "on_behalf": "Person", "weight": "Scales", "cut": "Cut gem",
    "ri": "Prism", "specific_gravity": "Drop", "observation": "Eye", "origin": "Globe",
}
DEFAULT_ICON = "remark"
# Disc centres on the template (design px), measured; outer radius includes the gold ring
ICON_CENTRES: Dict[str, Tuple[float, float]] = {
    "colour": (100.0, 636.5), "shape": (100.0, 689.8), "transparency": (99.5, 742.8),
    "hardness": (99.5, 796.5), "magnification": (99.5, 850.5), "treatment": (99.5, 902.5),
    "remark": (99.5, 955.2), "on_behalf": (100.0, 1009.0),
    "weight": (571.0, 636.8), "cut": (571.0, 689.8), "ri": (571.0, 742.8),
    "specific_gravity": (571.0, 796.8), "observation": (571.0, 850.5), "origin": (571.0, 902.5),
}
ICON_R = 25.5

ORIGINAL_TITLE = "Natural Gemstone"
ORIGINAL_NAME_LABEL = "Name of the Stone"
ORIGINAL_PHOTO_LABEL = "Gemstone Image"

MAX_ROWS = 16
TITLE_MAX_CHARS = 40
TAG_MAX_CHARS = 30
LABEL_MAX_CHARS = 40

# Row geometry (design px), measured from the printed rows. Rows are spaced 53 px
# apart; with more than 14 fields they move closer (down to 44.5 px) and the whole
# row (icon, label, value) shrinks with them.
ROW_PITCH = 53.0
MIN_ROW_PITCH = 44.5
FIRST_BASELINE = 642.0
LAST_BASELINE = (1013.0, 909.0)     # left column ends above the stone box, right above the QR
ICON_X = (99.75, 571.0)
ICON_DY = 5.5                       # disc centre sits this far above the label baseline
LABEL_X = (139.0, 611.0)
COLON_X = (298.0, 784.0)
VALUE_X = (311.0, 798.0)
LINE_X = ((138.0, 497.0), (610.0, 972.0))
UNDERLINE_DY = 17.0
LABEL_PX = 52                       # A4 px; cap height ≈ 13 design px, like the printed labels
LINE_COLOURS: Tuple[Tuple[int, RGB], ...] = (   # (row offset, colour): highlight, then 2 gold rows
    (-1, (255, 254, 248)), (0, (221, 184, 122)), (1, (215, 179, 117)),
)

# Title between the two flourishes; tags inside the dark green pills (design px)
TITLE_SLOT = Slot("title", "Title", 224, 848, 528, 599, 583.5, "center", "title",
                  140, 84, 140, 1, DEEP_GOLD)
NAME_TAG_SLOT = Slot("name_label", "Name tag", 413, 628, 1175, 1194, 1189, "center", "tag",
                     44, 30, 44, 1, TAG_CREAM)
PHOTO_TAG_SLOT = Slot("photo_label", "Photo tag", 88, 237, 1369, 1388, 1383, "center", "tag",
                      40, 28, 40, 1, TAG_CREAM)

# Areas erased from the template before a changed part is drawn again (design px)
ERASE: Dict[str, Tuple[Tuple[int, int, int, int], ...]] = {
    "title": ((210, 527, 852, 601),),
    "rows": ((66, 606, 507, 1040), (538, 606, 982, 931)),
    "name_tag": ((409, 1174, 632, 1195),),
    "photo_tag": ((85, 1368, 240, 1389),),
}


@dataclass(frozen=True)
class CertRow:
    id: str
    label: str
    icon: str
    value: Any = ""


@dataclass(frozen=True)
class Layout:
    title: str
    name_label: str
    photo_label: str
    rows: Tuple[CertRow, ...]

    @property
    def standard_rows(self) -> bool:
        """Exactly the template's printed rows (same labels and icons, same order)?"""
        return len(self.rows) == len(DEFAULT_FIELDS) and all(
            same_text(r.label, d.label) and r.icon == d.icon for r, d in zip(self.rows, DEFAULT_FIELDS)
        )


def same_text(a: Any, b: Any) -> bool:
    return clean_text(a).casefold() == clean_text(b).casefold()


def title_case(text: str) -> str:
    """'natural rudraksha' / 'NATURAL RUDRAKSHA' → 'Natural Rudraksha' (mixed case is kept)."""
    if text != text.lower() and text != text.upper():
        return text
    return " ".join(w[:1].upper() + w[1:].lower() for w in text.split(" "))


def layout_of(data: Dict[str, Any]) -> Layout:
    """What the certificate shows. Old data (fixed keys, no 'rows') = the template's own rows."""
    raw_rows = data.get("rows")
    rows: List[CertRow] = []
    if isinstance(raw_rows, list):
        seen: set[str] = set()
        for i, r in enumerate(raw_rows):
            if not isinstance(r, dict):
                continue
            rid = clean_text(r.get("id")) or f"row{i + 1}"
            while rid in seen:
                rid += "_"
            seen.add(rid)
            icon = r.get("icon") if r.get("icon") in ICONS else DEFAULT_ICON
            rows.append(CertRow(rid, clean_text(r.get("label")), icon, r.get("value")))
    else:
        rows = [CertRow(f.id, f.label, f.icon, data.get(f.id)) for f in DEFAULT_FIELDS]

    def text(key: str, original: str) -> str:
        return clean_text(data[key]) if key in data else original

    return Layout(text("title", ORIGINAL_TITLE), text("name_label", ORIGINAL_NAME_LABEL),
                  text("photo_label", ORIGINAL_PHOTO_LABEL), tuple(rows))


@dataclass(frozen=True)
class RowGeom:
    col: int            # 0 = left column, 1 = right column
    baseline: float     # label baseline (design px)
    f: float            # row size relative to the printed rows (1 = same)

    @property
    def underline(self) -> float:
        return self.baseline + UNDERLINE_DY * self.f


def plan_rows(n: int) -> Optional[List[RowGeom]]:
    """Place n fields: left column first, the right one never longer. None if they can't fit."""
    if n <= 0:
        return []
    pitch = ROW_PITCH
    while pitch >= MIN_ROW_PITCH - 1e-9:
        cap = [int((LAST_BASELINE[c] - FIRST_BASELINE) / pitch + 1e-9) + 1 for c in (0, 1)]
        right = min(cap[1], n // 2)
        left = n - right
        if left <= cap[0]:
            f = pitch / ROW_PITCH
            return ([RowGeom(0, FIRST_BASELINE + i * pitch, f) for i in range(left)]
                    + [RowGeom(1, FIRST_BASELINE + i * pitch, f) for i in range(right)])
        pitch -= 0.5
    return None


def label_slot(row: CertRow, g: RowGeom) -> Slot:
    c, b, f = g.col, g.baseline, g.f
    return Slot(f"label:{row.id}", row.label, LABEL_X[c], COLON_X[c] - 8, b - 24 * f, b + 10 * f, b,
                "left", "label", round(LABEL_PX * f), round(LABEL_PX * 0.78 * f), round(LABEL_PX * f), 1,
                LABEL_INK)


def value_slot(row: CertRow, g: RowGeom) -> Slot:
    c, b, f = g.col, g.baseline, g.f
    u = g.underline
    return Slot(row.id, row.label, VALUE_X[c], LINE_X[c][1] - 3, u - 50 * f, u - 2, b, "left", "value",
                max(25, round(38 * f)), 25, max(25, round(32 * f)), 2, INK)


# ---------------------------------------------------------------------------
# Fitting
# ---------------------------------------------------------------------------

@dataclass
class FieldFit:
    status: str                 # empty | ok | shrunk | wrapped | too_long | unprintable | invalid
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


def fit_required(raw: Any, slot: Slot, scale: float, empty_message: str) -> FieldFit:
    """Like fit_slot, but empty text is a problem (titles, tags and field names must say something)."""
    fit = fit_slot(raw, slot, scale)
    if fit.status == "empty":
        return FieldFit("invalid", lines=[], message=empty_message)
    return fit


PROBLEM_STATUSES = ("too_long", "unprintable", "invalid")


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


# Gold of the printed title, from the top of the capitals down to the baseline
_GOLD_STOPS: Tuple[Tuple[float, RGB], ...] = (
    (0.0, (246, 214, 128)), (0.32, (222, 170, 66)), (0.66, (184, 128, 38)), (1.0, (140, 92, 24)),
)


def _gold_at(t: float) -> RGB:
    t = min(1.0, max(0.0, t))
    for (t0, c0), (t1, c1) in zip(_GOLD_STOPS, _GOLD_STOPS[1:]):
        if t <= t1:
            k = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
            return tuple(round(a + (b - a) * k) for a, b in zip(c0, c1))  # type: ignore[return-value]
    return _GOLD_STOPS[-1][1]


def draw_gold(canvas: Image.Image, fit: FieldFit, slot: Slot, scale: float) -> None:
    """The title: gold gradient with a soft shadow, like the template's heading."""
    if fit.status not in ("ok", "shrunk", "wrapped") or not fit.lines:
        return
    face, px = FACES[slot.face], fit.size_px
    for line, (x, base) in zip(fit.lines, _placement(fit.lines, slot, face, px, scale)):
        l, t, r, b = _line_ink(line, face, px)
        pad = max(2, round(px * 0.08))
        left, top = math.floor(x + l) - pad, math.floor(base + t) - pad
        w, h = math.ceil(x + r) + pad - left, math.ceil(base + b) + pad - top
        mask = Image.new("L", (w, h), 0)
        _draw_line(ImageDraw.Draw(mask), line, face, px, x - left, base - top, 255)  # type: ignore[arg-type]
        shift = max(1, round(px * 0.022))
        shadow = Image.new("RGBA", (w, h), (92, 58, 16, 0))
        shadow.putalpha(mask.filter(ImageFilter.GaussianBlur(max(0.5, px * 0.012))).point(lambda v: v * 45 // 100))
        canvas.alpha_composite(shadow, (left + shift, top + shift))
        cap_top = base - _cap_height(face, px)
        column = Image.new("RGB", (1, h))
        column.putdata([_gold_at((top + y - cap_top) / max(1.0, base - cap_top)) for y in range(h)])
        gold = column.resize((w, h), Image.Resampling.NEAREST).convert("RGBA")
        gold.putalpha(mask)
        canvas.alpha_composite(gold, (left, top))


def draw_row_frame(canvas: Image.Image, draw: ImageDraw.ImageDraw, row: CertRow, g: RowGeom, scale: float,
                   shrink: float, icons: Dict[str, Image.Image]) -> None:
    """Icon, colon and gold underline of a redrawn row (its label and value are drawn as text)."""
    c = g.col
    sprite = icons.get(row.icon)
    if sprite is not None:
        d = max(1, round(2 * ICON_R * g.f * scale))
        icon = sprite.resize((d, d), Image.Resampling.LANCZOS)
        cx, cy = ICON_X[c] * scale, (g.baseline - ICON_DY * g.f) * scale
        canvas.alpha_composite(icon, (round(cx - d / 2), round(cy - d / 2)))
    font = LABEL_FACE.at(max(1, round(LABEL_PX * g.f * shrink)))
    ink_left = font.getbbox(":", anchor="ls")[0]
    draw.text((COLON_X[c] * scale - ink_left, g.baseline * scale), ":", font=font, fill=LABEL_INK, anchor="ls")
    u = g.underline
    if c == 1 and u + 2 > QR_FRAME_TOP - 8:
        return   # like the template: no underline right above the QR frame
    x0, x1 = round(LINE_X[c][0] * scale), round(LINE_X[c][1] * scale)
    for dy, colour in LINE_COLOURS:
        y0 = round((u + dy) * scale)
        y1 = max(y0, round((u + dy + 1) * scale) - 1)
        draw.rectangle([x0, y0, x1, y1], fill=colour)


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


def _template_is_portrait(background_path: Path) -> bool:
    with Image.open(background_path) as bg:   # reads only the header
        return bg.height > bg.width


def _stamp(path: Path) -> Tuple[str, int]:
    """Cache key for a template file: path + modification time (a replaced file is re-read)."""
    return str(path), Path(path).stat().st_mtime_ns


# --- Erasing parts of the template ------------------------------------------

def _content_mask(region: Image.Image, part: str) -> Image.Image:
    """Pixels of a printed part (255) in an area, grown a little to catch soft edges.

    Rows and title: anything darker than the paper or clearly gold. The paper's faint
    watermark is lighter than both, so it stays. Tags: the light text on dark green.
    """
    lum = region.convert("L")
    if part in ("name_tag", "photo_tag"):
        return lum.point(lambda v: 255 if v > 95 else 0).filter(ImageFilter.MaxFilter(3))
    r, _g, b = region.split()
    dark = lum.point(lambda v: 255 if v < 212 else 0)
    gold = ImageChops.multiply(ImageChops.subtract(r, b).point(lambda v: 255 if v > 48 else 0),
                               lum.point(lambda v: 255 if v < 232 else 0))
    return ImageChops.lighter(dark, gold).filter(ImageFilter.MaxFilter(5))


def _fill_holes(region: Image.Image, holes: Image.Image) -> Image.Image:
    """Fill the masked pixels smoothly from the pixels around them ("pull-push").

    Each smaller level averages only known pixels (Pillow resizes RGBA with
    premultiplied alpha), so a hole takes the colour of the paper around it.
    """
    known = ImageOps.invert(holes)
    if known.getextrema()[1] == 0:
        return region
    level = region.convert("RGBA")
    level.putalpha(known)
    pyramid = [level]
    while pyramid[-1].getchannel("A").getextrema()[0] == 0 and max(pyramid[-1].size) > 1:
        cur = pyramid[-1]
        pyramid.append(cur.resize((max(1, (cur.width + 1) // 2), max(1, (cur.height + 1) // 2)),
                                  Image.Resampling.BOX))
    filled = pyramid[-1].copy()
    filled.putalpha(255)
    for finer in reversed(pyramid[:-1]):
        up = filled.resize(finer.size, Image.Resampling.BILINEAR)
        up.putalpha(255)
        filled = Image.alpha_composite(up, finer)
    # The paper has a fine grain (about ±2 levels); a perfectly smooth patch would show,
    # so the filled pixels get the same grain. Seeded: the result is the same every time.
    w, h = region.size
    rnd = random.Random(w * 7919 + h)
    grain = Image.frombytes("L", (w, h), rnd.randbytes(w * h))
    grain = grain.point(lambda v: 128 + (v - 128) * 4 // 128).filter(ImageFilter.GaussianBlur(0.5))
    grainy = ImageChops.add(filled.convert("RGB"), Image.merge("RGB", (grain, grain, grain)), 1.0, -128)
    out = region.copy()
    out.paste(grainy.convert(region.mode), (0, 0), holes)
    return out


def _boxes(part: str, k: float) -> List[Tuple[int, int, int, int]]:
    return [tuple(round(v * k) for v in rect) for rect in ERASE[part]]  # type: ignore[misc]


ICON_HALO_R = 29.0   # each printed icon has a thin white glow just outside its gold ring


@lru_cache(maxsize=3)
def _erased_template(path: str, mtime_ns: int) -> Image.Image:
    """The template at its own resolution with every changeable part erased."""
    with Image.open(path) as im:
        im = im.convert("RGB")
    k = im.width / DESIGN_W
    for part in ERASE:
        for box in _boxes(part, k):
            region = im.crop(box)
            holes = _content_mask(region, part)
            if part == "rows":   # the whole icon disc and its glow, not just its dark pixels
                draw = ImageDraw.Draw(holes)
                r = ICON_HALO_R * k
                for cx, cy in ICON_CENTRES.values():
                    x, y = cx * k - box[0], cy * k - box[1]
                    draw.ellipse([x - r, y - r, x + r, y + r], fill=255)
            im.paste(_fill_holes(region, holes), box[:2])
    return im


def _compose_base(path: str, mtime_ns: int, size: Tuple[int, int], parts: FrozenSet[str]) -> Image.Image:
    with Image.open(path) as im:
        base = im.convert("RGBA")
    if parts:
        erased = _erased_template(path, mtime_ns)
        k = base.width / DESIGN_W
        for part in sorted(parts):
            for box in _boxes(part, k):
                base.paste(erased.crop(box), box[:2])
    if base.size != size:
        base = base.resize(size, Image.Resampling.LANCZOS)
    return base


# Preview-sized backgrounds are kept in memory (a few MB each); full A4 ones
# (35 MB) are only needed when a certificate is issued, so they are not cached.
_cached_base = lru_cache(maxsize=8)(_compose_base)


@lru_cache(maxsize=8)
def _supports_layout(path: str, mtime_ns: int) -> bool:
    with Image.open(path) as im:
        if im.height <= im.width or abs(im.height / im.width - DESIGN_H / DESIGN_W) > 0.02:
            return False
        lum = im.convert("L")
    k = lum.width / DESIGN_W
    found = 0
    for cx, cy in ICON_CENTRES.values():
        probes = [(cx - 17, cy), (cx + 17, cy), (cx, cy - 17), (cx, cy + 17)]
        if sum(lum.getpixel((round(x * k), round(y * k))) < 90 for x, y in probes) >= 2:
            found += 1
    return found >= len(ICON_CENTRES) - 2


def template_supports_layout(background_path: Path) -> bool:
    """Is this the standard design (rows and icons where we measured them)?"""
    try:
        return _supports_layout(*_stamp(background_path))
    except OSError:
        return False


@lru_cache(maxsize=4)
def _icon_sprites(path: str, mtime_ns: int) -> Dict[str, Image.Image]:
    """The 14 printed icons, cut out as round stickers (gold ring included)."""
    with Image.open(path) as im:
        im = im.convert("RGBA")
    k = im.width / DESIGN_W
    r = ICON_R * k
    sprites: Dict[str, Image.Image] = {}
    for key, (cx, cy) in ICON_CENTRES.items():
        box = (round(cx * k - r), round(cy * k - r), round(cx * k + r), round(cy * k + r))
        crop = im.crop(box)
        ss = 4
        disc = Image.new("L", (crop.width * ss, crop.height * ss), 0)
        ImageDraw.Draw(disc).ellipse([0, 0, crop.width * ss - 1, crop.height * ss - 1], fill=255)
        crop.putalpha(disc.resize(crop.size, Image.Resampling.LANCZOS))
        sprites[key] = crop
    return sprites


def _open_canvas(background_path: Path, width: Optional[int] = None,
                 parts: FrozenSet[str] = frozenset()) -> Image.Image:
    """A fresh copy of the template at A4 size (or scaled to `width`, keeping A4 proportions),
    with the given parts erased."""
    a4 = A4_PORTRAIT if _template_is_portrait(background_path) else A4_LANDSCAPE
    size = a4 if width is None else (width, round(width * a4[1] / a4[0]))
    path, mtime = _stamp(background_path)
    if size[0] <= 1200:
        return _cached_base(path, mtime, size, parts).copy()
    return _compose_base(path, mtime, size, parts)


# --- What goes where --------------------------------------------------------

@dataclass
class Plan:
    """Everything to draw on a portrait certificate, decided at print size."""
    layout: Layout
    parts: FrozenSet[str]                                   # template parts erased and redrawn
    texts: List[Tuple[Slot, FieldFit]] = field(default_factory=list)
    frames: List[Tuple[CertRow, RowGeom]] = field(default_factory=list)
    fits: Dict[str, FieldFit] = field(default_factory=dict)


def plan_portrait(data: Dict[str, Any], scale: float, supported: bool = True) -> Plan:
    layout = layout_of(data)
    parts: set[str] = set()
    texts: List[Tuple[Slot, FieldFit]] = []
    frames: List[Tuple[CertRow, RowGeom]] = []
    fits: Dict[str, FieldFit] = {}

    def add(slot: Slot, fit: FieldFit) -> None:
        fits[slot.key] = fit
        texts.append((slot, fit))

    for slot in (*HEADER_SLOTS, STONE_SLOT):
        add(slot, fit_slot(data.get(slot.key), slot, scale))

    changed: List[Tuple[Slot, FieldFit]] = []
    if not same_text(layout.title, ORIGINAL_TITLE):
        parts.add("title")
        changed.append((TITLE_SLOT, fit_required(title_case(layout.title), TITLE_SLOT, scale,
                                                 "Enter the title printed at the top.")))
    if not same_text(layout.name_label, ORIGINAL_NAME_LABEL):
        parts.add("name_tag")
        changed.append((NAME_TAG_SLOT, fit_required(layout.name_label.upper(), NAME_TAG_SLOT, scale,
                                                    "Enter the text for the tag under the name box.")))
    if not same_text(layout.photo_label, ORIGINAL_PHOTO_LABEL):
        parts.add("photo_tag")
        changed.append((PHOTO_TAG_SLOT, fit_required(layout.photo_label.upper(), PHOTO_TAG_SLOT, scale,
                                                     "Enter the text for the tag under the photo.")))

    row_texts: List[Tuple[Slot, FieldFit]] = []
    if layout.standard_rows:
        for row, slot in zip(layout.rows, VALUE_SLOTS):
            s = replace(slot, key=row.id, label=row.label)
            row_texts.append((s, fit_slot(row.value, s, scale)))
    else:
        parts.add("rows")
        geoms = plan_rows(len(layout.rows))
        if geoms is None:
            extra = len(layout.rows) - MAX_ROWS
            fits["layout"] = FieldFit("invalid", lines=[], message=(
                f"At most {MAX_ROWS} fields fit on the certificate. "
                f"Turn off or remove {extra} field{'s' if extra != 1 else ''}."))
        else:
            for row, g in zip(layout.rows, geoms):
                ls, vs = label_slot(row, g), value_slot(row, g)
                row_texts.append((ls, fit_required(row.label, ls, scale, "Give this field a name.")))
                row_texts.append((vs, fit_slot(row.value, vs, scale)))
                frames.append((row, g))

    if parts and not supported:
        # Not the standard design: we don't know where its parts are, so nothing is changed on it
        fits["layout"] = FieldFit("invalid", lines=[], message=(
            "This template isn't the standard BhaktiJyot design, so its title, tags and fields can't be "
            "changed. Use the default fields, or choose the standard template."))
        return Plan(layout, frozenset(), texts, [], fits)

    for slot, fit in (*changed, *row_texts):
        add(slot, fit)
    return Plan(layout, frozenset(parts), texts, frames, fits)


def fit_portrait(data: Dict[str, Any], scale: float) -> Dict[str, FieldFit]:
    return plan_portrait(data, scale).fits


def _draw_plan(canvas: Image.Image, plan: Plan, scale: float, shrink: float,
               icons: Dict[str, Image.Image]) -> None:
    draw = ImageDraw.Draw(canvas)
    for row, g in plan.frames:
        draw_row_frame(canvas, draw, row, g, scale, shrink, icons)
    for slot, fit in plan.texts:
        if not fit.size_px or fit.status not in ("ok", "shrunk", "wrapped"):
            continue
        drawn = fit if shrink == 1 else replace(fit, size_px=max(1, round(fit.size_px * shrink)))
        if slot.face == "title":
            draw_gold(canvas, drawn, slot, scale)
        else:
            draw_fit(draw, drawn, slot, scale)


def _render_portrait(background_path: Path, data: Dict[str, Any], width: Optional[int],
                     product_image_path: Optional[Any]) -> Tuple[Image.Image, Dict[str, FieldFit]]:
    """Fit at A4 print size, then draw at `width` (None = A4)."""
    plan = plan_portrait(data, A4_PORTRAIT[0] / DESIGN_W, template_supports_layout(background_path))
    canvas = _open_canvas(background_path, width, plan.parts)
    scale = canvas.width / DESIGN_W
    shrink = canvas.width / A4_PORTRAIT[0]
    icons = _icon_sprites(*_stamp(background_path)) if plan.frames else {}
    _draw_plan(canvas, plan, scale, shrink, icons)
    if product_image_path:
        _paste_cover(canvas, product_image_path, _scaled_box(PHOTO_BOX, scale))
    qr_raw = data.get("qr_image_path")
    if qr_raw:
        _paste_cover(canvas, Path(str(qr_raw)), _scaled_box(QR_BOX, scale))
    return canvas, plan.fits


def render_certificate(
    background_path: Path,
    product_image_path: Optional[Path],
    certificate_data: Optional[Dict[str, Any]],
    free_text: Optional[str],
    certificate_code: str,
) -> Tuple[Image.Image, Dict[str, FieldFit]]:
    """Draw everything; returns the A4 image and how each field was fitted."""
    data = _prepare_data(certificate_data, certificate_code)
    if _template_is_portrait(background_path):
        canvas, fits = _render_portrait(background_path, data, None, product_image_path)
    else:
        canvas = _open_canvas(background_path)
        fits = {}
        _render_landscape(canvas, ImageDraw.Draw(canvas), data, product_image_path, free_text, *canvas.size)
    return canvas.convert("RGB"), fits


def problems_of(fits: Dict[str, FieldFit]) -> Dict[str, str]:
    return {k: f.message for k, f in fits.items() if f.status in PROBLEM_STATUSES}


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
        data.pop("qr_image_path", None)
        canvas, fits = _render_portrait(background_path, data, width, product_image_path)
        image = canvas.convert("RGB")
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=76, optimize=True, progressive=True)
    return buf.getvalue(), {k: f.as_dict() for k, f in fits.items()}


def field_library(background_path: Optional[Path]) -> Dict[str, Any]:
    """What the admin can choose from: icons (as small PNGs), the default fields and the limits."""
    supported = bool(background_path) and _template_is_portrait(background_path) \
        and template_supports_layout(background_path)
    sprites = _icon_sprites(*_stamp(background_path)) if supported else {}
    icons = []
    for key, name in ICONS.items():
        image = None
        if key in sprites:
            buf = io.BytesIO()
            sprites[key].save(buf, "PNG", optimize=True)
            image = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        icons.append({"key": key, "name": name, "image": image})
    return {
        "supported": supported,
        "icons": icons,
        "default_fields": [{"id": f.id, "label": f.label, "icon": f.icon} for f in DEFAULT_FIELDS],
        "original": {"title": ORIGINAL_TITLE, "name_label": ORIGINAL_NAME_LABEL,
                     "photo_label": ORIGINAL_PHOTO_LABEL},
        "max_fields": MAX_ROWS,
        "limits": {"title": TITLE_MAX_CHARS, "tag": TAG_MAX_CHARS, "label": LABEL_MAX_CHARS},
    }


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
