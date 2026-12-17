"""The European accident statement («Declaración amistosa de accidente»), front side, as a one-page A4 PDF.

Our own vector drawing of the official form: same boxes and numbering (1–15), vehicle A in blue on the left, the 17 circumstances
in the middle and vehicle B in yellow on the right. It is filled with the data of `report` (see `render`); a missing field leaves
its box empty, so an empty report gives the blank form to print and keep in the glovebox. Photos follow on their own pages and,
when given, a last page with the document's evidence (when and where each driver signed, the content hash…).

Every text goes through `_()` (app.i18n): the PDF comes out in the language of the request. Helvetica (Latin-1), like the car book.
"""
from __future__ import annotations

import base64
import binascii
import datetime
import io
import math
import re
from typing import Any, Iterable, List, Optional, Sequence, Tuple

from PIL import Image, ImageOps
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas as rl_canvas

from app.i18n import _

# Spanish source texts of box 12 (translated with `_()` when drawn); index 0 is circumstance number 1. The web app uses them too.
CIRCUMSTANCES: List[str] = [
    "Estaba estacionado/parado",
    "Salía de un estacionamiento/abriendo puerta",
    "Iba a estacionar",
    "Salía de un aparcamiento, de un lugar privado, de un camino de tierra",
    "Entraba a un aparcamiento, a un lugar privado, a un camino de tierra",
    "Entraba a una plaza de sentido giratorio",
    "Circulaba por una plaza de sentido giratorio",
    "Colisionó en la parte de atrás al otro vehículo que circulaba en el mismo sentido y en el mismo carril",
    "Circulaba en el mismo sentido y en carril diferente",
    "Cambiaba de carril",
    "Adelantaba",
    "Giraba a la derecha",
    "Giraba a la izquierda",
    "Daba marcha atrás",
    "Invadía la parte reservada a la circulación en sentido inverso",
    "Venía de la derecha (en un cruce)",
    "No respetó la señal de preferencia o semáforo en rojo",
]

PAGE_W, PAGE_H = A4
MARGIN = 14.0
CONTENT_W = PAGE_W - 2 * MARGIN
GAP = 4.0
SIDE_W = 198.0                                   # columns of vehicles A and B
MID_W = CONTENT_W - 2 * SIDE_W - 2 * GAP         # column of the circumstances
NARROW_W = 132.0                                 # boxes 10 and 11, beside the sketch

# vertical layout (distances from the top of the page)
TITLE_BASE = 31.0
ROW1_TOP, ROW1_H = 38.0, 34.0
ROW2_TOP, ROW2_H = 76.0, 38.0
MAIN_TOP = 120.0
BAND_H = 18.0
SPLIT = 545.0                                    # where the sketch (13) and boxes 10/11 start
BOX10_H = 112.0
BOTTOM_TOP = 722.0                               # boxes 14 and 15
BOTTOM_END = PAGE_H - MARGIN

SKETCH_X = MARGIN + NARROW_W + GAP
SKETCH_W = CONTENT_W - 2 * (NARROW_W + GAP)
SKETCH_H = BOTTOM_TOP - GAP - SPLIT
# width / height of the sketch grid: the web app draws on a canvas with this shape so the strokes keep their proportions
SKETCH_ASPECT = SKETCH_W / SKETCH_H

HEAD_H = 13.0                                    # header line of a box
ROW_H = 11.6                                     # one labelled line
VEH_ROW = 17.2                                   # a label with its value below (box 7)
LABEL_SIZE = 6.6
VALUE_SIZE = 8.0
MIN_SIZE = 5.2
MAX_LINE = 400                                   # characters kept of a one-line field
MAX_MULTILINE = 6000                             # and of a free text

INK = colors.HexColor("#0f172a")
LABEL = colors.HexColor("#475569")
DOTS = colors.HexColor("#94a3b8")
PEN = colors.HexColor("#0b2a6b")                 # what was filled in: a dark blue, like a ball pen
FRAME = colors.HexColor("#64748b")
GRID = colors.HexColor("#cbd5e1")
RED = colors.HexColor("#dc2626")
WHITE = colors.white

SIDES = {
    "a": {"strong": colors.HexColor("#1f86cc"), "tint": colors.HexColor("#e7f3fc"), "frame": colors.HexColor("#1f86cc"),
          "on_strong": WHITE},
    "b": {"strong": colors.HexColor("#f2c200"), "tint": colors.HexColor("#fff8d9"), "frame": colors.HexColor("#d1a600"),
          "on_strong": colors.HexColor("#3a2e00")},
    None: {"strong": colors.HexColor("#334155"), "tint": WHITE, "frame": FRAME, "on_strong": WHITE},
}

PHOTO_MAX_PX = 1600
PHOTO_QUALITY = 80
SIGNATURE_MAX_PX = 1000
SIGNATURE_MAX_BYTES = 3 * 1024 * 1024


# ───────────────────────── text helpers ─────────────────────────
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _latin(text: str) -> str:
    """Only what the standard PDF fonts can show (WinAnsi); anything else becomes «?»."""
    return text.encode("cp1252", "replace").decode("cp1252")


def _clean(value: Any, multiline: bool = False) -> str:
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return ""
    text = str(value)[:MAX_MULTILINE if multiline else MAX_LINE]     # more than any box can show
    text = _CONTROL.sub(" ", text).replace("\r\n", "\n").replace("\r", "\n")
    if multiline:
        text = "\n".join(" ".join(line.split()) for line in text.split("\n")).strip("\n")
    else:
        text = " ".join(text.split())
    return _latin(text)


def _width(text: str, font: str, size: float) -> float:
    return stringWidth(text, font, size)


def _prefix_len(text: str, font: str, size: float, max_w: float, suffix: str = "") -> int:
    """How many characters of `text` (followed by `suffix`) fit in `max_w`: a binary search, long texts stay fast."""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _width(text[:mid] + suffix, font, size) <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _ellipsize(text: str, font: str, size: float, max_w: float) -> str:
    if _width(text, font, size) <= max_w:
        return text
    text = text[:_prefix_len(text, font, size, max_w, "…")].rstrip()
    return (text + "…") if text else ""


def _fit(text: str, font: str, size: float, max_w: float, min_size: float = MIN_SIZE) -> Tuple[str, float]:
    """One line: shrunk down to `min_size` and then cut with an ellipsis so it never leaves its box."""
    if max_w <= 0:
        return "", size
    while size > min_size and _width(text, font, size) > max_w:
        size = max(min_size, size - 0.25)
    return _ellipsize(text, font, size, max_w), size


def _wrap(text: str, font: str, size: float, max_w: float) -> List[str]:
    """Lines no wider than `max_w`; a word longer than a line (a hash, a URL) is broken by characters."""
    lines: List[str] = []
    for para in text.split("\n"):
        current = ""
        for word in para.split(" "):
            if not word:
                continue
            while _width(word, font, size) > max_w and len(word) > 1:
                cut = max(1, _prefix_len(word, font, size, max_w))
                if current:
                    lines.append(current)
                    current = ""
                lines.append(word[:cut])
                word = word[cut:]
            candidate = f"{current} {word}" if current else word
            if _width(candidate, font, size) <= max_w:
                current = candidate
            else:
                lines.append(current)
                current = word
        lines.append(current)
    while lines and not lines[-1]:
        lines.pop()
    return lines


def _fit_lines(text: str, font: str, size: float, max_w: float, max_h: float, leading: float = 1.2,
               min_size: float = MIN_SIZE) -> Tuple[List[str], float]:
    """Several lines inside `max_w` × `max_h`: smaller type first, then the last line that fits ends with an ellipsis."""
    while True:
        lines = _wrap(text, font, size, max_w)
        if len(lines) * size * leading <= max_h or size <= min_size:
            break
        size = max(min_size, size - 0.25)
    room = max(1, int(max_h // (size * leading)))
    if len(lines) > room:
        lines = lines[:room]
        lines[-1] = _ellipsize(lines[-1] + "…", font, size, max_w)
    return lines, size


def _date(value: Any) -> str:
    """ISO date (or date-time) → dd/mm/aaaa; anything else is printed as it came."""
    text = _clean(value)
    if not text:
        return ""
    try:
        return datetime.date.fromisoformat(text[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return text


def _time(value: Any) -> str:
    text = _clean(value)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2}(?:\.\d+)?)?", text)
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else text


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _bool(value: Any) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def _circumstances(value: Any) -> Optional[set]:
    """The numbers 1–17 that were marked; None when the list was not given at all (the blank form)."""
    if not isinstance(value, (list, tuple, set)):
        return None
    out = set()
    for item in value:
        try:
            n = int(item)
        except (TypeError, ValueError):
            continue
        if 1 <= n <= len(CIRCUMSTANCES):
            out.add(n)
    return out


def _decode_image(data: Any, max_px: int) -> Optional[Image.Image]:
    """A picture from bytes or a `data:` URL, upright (EXIF) and no larger than `max_px`; None when it cannot be read."""
    if isinstance(data, str):
        payload = data.split(",", 1)[1] if data.startswith("data:") and "," in data else data
        if len(payload) > SIGNATURE_MAX_BYTES * 4 // 3 + 4:
            return None
        try:
            data = base64.b64decode(payload, validate=False)
        except (binascii.Error, ValueError):
            return None
    if not isinstance(data, (bytes, bytearray)) or not data:
        return None
    try:
        img = Image.open(io.BytesIO(bytes(data)))
        img.draft("RGB", (max_px, max_px))          # JPEG: decode at a reduced scale straight away
        img = ImageOps.exif_transpose(img)
        img.thumbnail((max_px, max_px))
        img.load()
        return img
    except Exception:                               # noqa: BLE001 - any broken or unsupported picture is just left out
        return None


def _photo_reader(data: bytes) -> Optional[Tuple[ImageReader, int, int]]:
    img = _decode_image(data, PHOTO_MAX_PX)
    if img is None:
        return None
    buf = io.BytesIO()
    try:
        if img.mode in ("RGBA", "LA", "P", "PA"):
            img = img.convert("RGBA")
            flat = Image.new("RGB", img.size, (255, 255, 255))
            flat.paste(img, mask=img.split()[-1])
            img = flat
        elif img.mode != "RGB":
            img = img.convert("RGB")
        img.save(buf, "JPEG", quality=PHOTO_QUALITY, optimize=True)
    except Exception:                               # noqa: BLE001 - an odd pixel format: shown as unreadable
        return None
    buf.seek(0)
    return ImageReader(buf), img.width, img.height


def _signature_reader(data: Any) -> Optional[Tuple[ImageReader, int, int]]:
    img = _decode_image(data, SIGNATURE_MAX_PX)
    if img is None:
        return None
    img = img.convert("RGBA")
    bbox = img.split()[-1].getbbox()                # trim the empty margin around the strokes
    if bbox is None:
        return None
    img = img.crop(bbox)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return ImageReader(buf), img.width, img.height


# ───────────────────────── the canvas ─────────────────────────
class _NumberedCanvas(rl_canvas.Canvas):
    """Writes «Página X de Y» on every page once the total is known."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages: List[dict] = []

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            self.setFont("Helvetica", 6.5)
            self.setFillColor(LABEL)
            self.drawRightString(PAGE_W - MARGIN, PAGE_H - 14, _latin(_("Página {p0} de {p1}", p0=self._pageNumber, p1=total)))
            super().showPage()
        super().save()


class _Form:
    """Drawing helpers with y measured from the top of the page, like the layout constants."""

    def __init__(self, c: rl_canvas.Canvas):
        self.c = c

    # primitives
    def y(self, top: float) -> float:
        return PAGE_H - top

    def rect(self, x: float, top: float, w: float, h: float, stroke=FRAME, fill=None, width: float = 0.7) -> None:
        c = self.c
        c.setLineWidth(width)
        if stroke is not None:
            c.setStrokeColor(stroke)
        if fill is not None:
            c.setFillColor(fill)
        c.rect(x, self.y(top + h), w, h, stroke=1 if stroke is not None else 0, fill=1 if fill is not None else 0)

    def text(self, x: float, base: float, text: str, font: str = "Helvetica", size: float = LABEL_SIZE, color=LABEL,
             align: str = "left") -> None:
        c = self.c
        c.setFont(font, size)
        c.setFillColor(color)
        y = self.y(base)
        if align == "center":
            c.drawCentredString(x, y, text)
        elif align == "right":
            c.drawRightString(x, y, text)
        else:
            c.drawString(x, y, text)

    def dots(self, x0: float, x1: float, base: float) -> None:
        if x1 - x0 < 4:
            return
        c = self.c
        c.saveState()
        c.setStrokeColor(DOTS)
        c.setLineWidth(0.5)
        c.setDash(0.6, 1.6)
        c.line(x0, self.y(base + 1.4), x1, self.y(base + 1.4))
        c.restoreState()

    def checkbox(self, x: float, top: float, checked: bool, size: float = 7.5) -> None:
        self.rect(x, top, size, size, stroke=FRAME, fill=WHITE, width=0.6)
        if checked:
            c = self.c
            c.saveState()
            c.setStrokeColor(PEN)
            c.setLineWidth(1.3)
            c.setLineCap(1)
            p = 1.4
            c.line(x + p, self.y(top + p), x + size - p, self.y(top + size - p))
            c.line(x + p, self.y(top + size - p), x + size - p, self.y(top + p))
            c.restoreState()

    # pieces of the form
    def box(self, x: float, top: float, w: float, h: float, number: Optional[int], title: str, note: str = "",
            side: Optional[str] = None) -> None:
        tone = SIDES[side]
        self.rect(x, top, w, h, stroke=tone["frame"], fill=tone["tint"], width=0.8)
        tx = x + 3
        if number is not None:
            label = str(number)
            sq = max(11.0, _width(label, "Helvetica-Bold", 7.5) + 4)
            self.rect(x, top, sq, 11, stroke=None, fill=tone["strong"])
            self.text(x + sq / 2, top + 8.3, label, "Helvetica-Bold", 7.5, tone["on_strong"], "center")
            tx = x + sq + 3
        room = x + w - 3 - tx
        title, size = _fit(_latin(title), "Helvetica-Bold", 7.4, room)
        self.text(tx, top + 8.3, title, "Helvetica-Bold", size, INK)
        if note:
            nx = tx + _width(title, "Helvetica-Bold", size) + 3
            note, nsize = _fit(_latin(note), "Helvetica", 6, x + w - 3 - nx, min_size=4.8)
            if note:
                self.text(nx, top + 8.3, note, "Helvetica", nsize, LABEL)

    def field(self, x: float, base: float, w: float, label: str, value: Any, *, date: bool = False) -> None:
        """«Label: ……value……» on one line, the value shrunk or cut to the room left."""
        label = _latin(label)
        self.text(x, base, label, size=LABEL_SIZE)
        vx = x + _width(label, "Helvetica", LABEL_SIZE) + 3
        self.dots(vx, x + w, base)
        text = _date(value) if date else _clean(value)
        if text:
            text, size = _fit(text, "Helvetica", VALUE_SIZE, x + w - vx - 1)
            self.text(vx + 1, base - 0.3, text, size=size, color=PEN)

    def stacked(self, x: float, top: float, w: float, label: str, value: Any) -> None:
        """A small label with the value on a dotted line below it (box 7)."""
        self.text(x, top + 6.2, _fit(_latin(label), "Helvetica", LABEL_SIZE, w)[0], size=LABEL_SIZE)
        base = top + 15.2
        self.dots(x, x + w, base)
        text = _clean(value)
        if text:
            text, size = _fit(text, "Helvetica", VALUE_SIZE, w - 2)
            self.text(x + 1, base - 0.3, text, size=size, color=PEN)

    def yes_no(self, x: float, top: float, value: Optional[bool], gap: float = 26.0) -> float:
        """«no □  sí □» starting at x; returns the x where it ends."""
        for word, flag in ((_("no"), False), (_("sí"), True)):
            word = _latin(word)
            self.text(x, top + 6.4, word, size=6.8, color=INK)
            x += _width(word, "Helvetica", 6.8) + 2.5
            self.checkbox(x, top, value is flag)
            x += 7.5 + gap
        return x - gap

    def paragraph(self, x: float, top: float, w: float, h: float, value: Any, ruled: bool = True) -> None:
        """Free text (witnesses, damage, remarks) on dotted lines, shrunk or cut to fit the area."""
        size, leading = VALUE_SIZE, 1.32
        text = _clean(value, multiline=True)
        lines: List[str] = []
        if text:
            lines, size = _fit_lines(text, "Helvetica", size, w - 2, h, leading)
        step = size * leading                       # the rules follow the lines of the text, also when it was shrunk
        if ruled:
            base = top + step
            while base <= top + h + 0.5:
                self.dots(x, x + w, base)
                base += step
        for i, line in enumerate(lines):
            self.text(x + 1, top + step * (i + 1) - 0.3 - (size * 0.05), line, size=size, color=PEN)


# ───────────────────────── page 1: the statement ─────────────────────────
def _header(f: _Form, report: dict) -> None:
    acc = _dict(report.get("accident"))
    f.text(MARGIN, TITLE_BASE, _fit(_latin(_("DECLARACIÓN AMISTOSA DE ACCIDENTE")), "Helvetica-Bold", 15.5, CONTENT_W - 80)[0],
           "Helvetica-Bold", 15.5, INK)

    # 1 date and time
    x, w1 = MARGIN, 150.0
    f.box(x, ROW1_TOP, w1, ROW1_H, 1, _("Fecha del accidente"))
    split = x + 94
    f.c.setStrokeColor(FRAME)
    f.c.setLineWidth(0.5)
    f.c.line(split, f.y(ROW1_TOP + 2), split, f.y(ROW1_TOP + ROW1_H - 2))
    f.text(split + 4, ROW1_TOP + 8.3, _fit(_latin(_("Hora")), "Helvetica-Bold", 7.4, w1 - 98)[0], "Helvetica-Bold", 7.4, INK)
    base = ROW1_TOP + ROW1_H - 6
    f.dots(x + 4, split - 4, base)
    f.dots(split + 4, x + w1 - 4, base)
    date, time = _date(acc.get("date")), _time(acc.get("time"))
    if date:
        f.text(x + 5, base - 0.5, _fit(date, "Helvetica", 10, split - x - 10)[0], size=_fit(date, "Helvetica", 10, split - x - 10)[1], color=PEN)
    if time:
        t, s = _fit(time, "Helvetica", 10, x + w1 - split - 10)
        f.text(split + 5, base - 0.5, t, size=s, color=PEN)

    # 2 location
    x2 = x + w1 + GAP
    w3 = 116.0
    w2 = CONTENT_W - w1 - w3 - 2 * GAP
    f.box(x2, ROW1_TOP, w2, ROW1_H, 2, _("Localización"))
    country_w = 96.0
    f.field(x2 + 4, ROW1_TOP + 22, country_w, _("País"), acc.get("country"))
    f.field(x2 + country_w + 12, ROW1_TOP + 22, w2 - country_w - 16, _("Lugar"), acc.get("place"))

    # 3 injuries
    x3 = x2 + w2 + GAP
    f.box(x3, ROW1_TOP, w3, ROW1_H, 3, _("Víctima(s) incluso leve(s)"))
    f.yes_no(x3 + 14, ROW1_TOP + 17, _bool(acc.get("injuries")), gap=30)

    # 4 material damage
    w4 = 236.0
    f.box(MARGIN, ROW2_TOP, w4, ROW2_H, 4, _("Daños materiales"))
    half = w4 / 2
    f.c.setStrokeColor(FRAME)
    f.c.setLineWidth(0.5)
    f.c.line(MARGIN + half, f.y(ROW2_TOP + 14), MARGIN + half, f.y(ROW2_TOP + ROW2_H - 3))
    for i, (label, key) in enumerate(((_("Vehículos distintos de A y B"), "other_vehicles_damaged"),
                                      (_("Objetos distintos al vehículo"), "other_objects_damaged"))):
        cx = MARGIN + i * half
        f.text(cx + half / 2, ROW2_TOP + 21, _fit(_latin(label), "Helvetica", 6.8, half - 8)[0], size=_fit(_latin(label), "Helvetica", 6.8, half - 8)[1],
               color=INK, align="center")
        f.yes_no(cx + half / 2 - 31, ROW2_TOP + 26.5, _bool(acc.get(key)), gap=18)

    # 5 witnesses
    x5 = MARGIN + w4 + GAP
    w5 = CONTENT_W - w4 - GAP
    f.box(x5, ROW2_TOP, w5, ROW2_H, 5, _("Testigos: nombre, dirección, tel."))
    f.paragraph(x5 + 4, ROW2_TOP + 13, w5 - 8, ROW2_H - 15, acc.get("witnesses"))


def _side(f: _Form, side: str, data: dict, x: float) -> None:
    tone = SIDES[side]
    letter = side.upper()
    w = SIDE_W
    inner_x, inner_w = x + 4, w - 8

    # band
    f.rect(x, MAIN_TOP, w, BAND_H, stroke=None, fill=tone["strong"])
    title = _latin(_("Vehículo A") if side == "a" else _("Vehículo B"))
    f.text(x + w / 2, MAIN_TOP + 12.8, _fit(title, "Helvetica-Bold", 11.5, w - 10)[0], "Helvetica-Bold", 11.5, tone["on_strong"], "center")

    # 6 policyholder
    holder = _dict(data.get("policyholder"))
    top = MAIN_TOP + BAND_H + 3
    h6 = HEAD_H + 5 * ROW_H + 3
    f.box(x, top, w, h6, 6, _("Asegurado"), _("(véase póliza de seguro)"), side)
    base = top + HEAD_H + ROW_H - 2.5
    f.field(inner_x, base, inner_w, _("Apellidos"), holder.get("surname"))
    base += ROW_H
    f.field(inner_x, base, inner_w, _("Nombre"), holder.get("name"))
    base += ROW_H
    f.field(inner_x, base, inner_w, _("Dirección"), holder.get("address"))
    base += ROW_H
    f.field(inner_x, base, 86, _("Código postal"), holder.get("postcode"))
    f.field(inner_x + 92, base, inner_w - 92, _("País"), holder.get("country"))
    base += ROW_H
    f.field(inner_x, base, inner_w, _("Tel. o e-mail"), holder.get("phone_email"))

    # 7 vehicle
    veh = _dict(data.get("vehicle"))
    top += h6 + 3
    h7 = HEAD_H + 10 + 3 * VEH_ROW + 3
    f.box(x, top, w, h7, 7, _("Vehículo"), side=side)
    col_w = (inner_w - 6) / 2
    for i, head in enumerate((_("Vehículo a motor"), _("Remolque"))):
        cx = inner_x + i * (col_w + 6)
        f.rect(cx, top + HEAD_H, col_w, 9, stroke=None, fill=WHITE)
        head = _latin(head).upper()
        head, size = _fit(head, "Helvetica-Bold", 6.3, col_w - 4)
        f.text(cx + col_w / 2, top + HEAD_H + 6.6, head, "Helvetica-Bold", size, INK, "center")
    rows = top + HEAD_H + 10
    f.stacked(inner_x, rows, col_w, _("Marca, modelo"), veh.get("make_model"))
    f.stacked(inner_x, rows + VEH_ROW, col_w, _("Matrícula (o bastidor)"), veh.get("plate"))
    f.stacked(inner_x, rows + 2 * VEH_ROW, col_w, _("País de matrícula"), veh.get("plate_country"))
    tx = inner_x + col_w + 6
    f.stacked(tx, rows + VEH_ROW, col_w, _("Matrícula (o bastidor)"), veh.get("trailer_plate"))
    f.stacked(tx, rows + 2 * VEH_ROW, col_w, _("País de matrícula"), veh.get("trailer_country"))

    # 8 insurer
    ins = _dict(data.get("insurer"))
    top += h7 + 3
    h8 = HEAD_H + 9 * ROW_H + 3
    f.box(x, top, w, h8, 8, _("Aseguradora"), _("(véase póliza de seguro)"), side)
    base = top + HEAD_H + ROW_H - 2.5
    f.field(inner_x, base, inner_w, _("Nombre"), ins.get("name"))
    base += ROW_H
    f.field(inner_x, base, inner_w, _("N.º de póliza"), ins.get("policy_number"))
    base += ROW_H
    f.field(inner_x, base, inner_w, _("N.º de Carta Verde"), ins.get("green_card"))
    base += ROW_H
    f.field(inner_x, base, 104, _("Válida desde"), ins.get("valid_from"), date=True)
    f.field(inner_x + 110, base, inner_w - 110, _("hasta"), ins.get("valid_to"), date=True)
    base += ROW_H
    f.field(inner_x, base, inner_w, _("Agencia (oficina o corredor)"), ins.get("agency"))
    base += ROW_H
    f.field(inner_x, base, inner_w, _("Dirección"), ins.get("agency_address"))
    base += ROW_H
    f.field(inner_x, base, inner_w, _("País"), ins.get("agency_country"))
    base += ROW_H
    f.field(inner_x, base, inner_w, _("Tel. o e-mail"), ins.get("agency_phone_email"))
    base += ROW_H
    q = _latin(_("¿Los daños propios del vehículo están asegurados?"))
    q, qs = _fit(q, "Helvetica", LABEL_SIZE, inner_w - 62)
    f.text(inner_x, base, q, size=qs, color=INK)
    f.yes_no(x + w - 62, base - 6.6, _bool(ins.get("own_damage_covered")), gap=8)

    # 9 driver
    drv = _dict(data.get("driver"))
    top += h8 + 3
    h9 = HEAD_H + 9 * ROW_H + 3
    f.box(x, top, w, h9, 9, _("Conductor"), _("(véase permiso de conducir)"), side)
    base = top + HEAD_H + ROW_H - 2.5
    for label, key, is_date in ((_("Apellidos"), "surname", False), (_("Nombre"), "name", False),
                                (_("Fecha de nacimiento"), "birth_date", True), (_("Dirección"), "address", False),
                                (_("País"), "country", False), (_("Tel. o e-mail"), "phone_email", False),
                                (_("Permiso de conducir n.º"), "licence_number", False),
                                (_("Categoría (A, B…)"), "licence_category", False),
                                (_("Permiso válido hasta"), "licence_valid_until", True)):
        f.field(inner_x, base, inner_w, label, drv.get(key), date=is_date)
        base += ROW_H

    # 10 point of initial impact, 11 visible damage (narrow, beside the sketch)
    nx = x if side == "a" else x + w - NARROW_W
    f.box(nx, SPLIT, NARROW_W, BOX10_H, 10, _("Punto de choque inicial"), side=side)
    f.text(nx + 3, SPLIT + 19, _fit(_latin(_("Indíquelo con una flecha")), "Helvetica", 6, NARROW_W - 6)[0], size=6, color=LABEL)
    _impact(f, nx, SPLIT + 22, NARROW_W, BOX10_H - 24, data.get("impact"))

    top11 = SPLIT + BOX10_H + GAP
    h11 = BOTTOM_TOP - GAP - top11
    f.box(nx, top11, NARROW_W, h11, 11, _("Daños visibles del vehículo A") if side == "a" else _("Daños visibles del vehículo B"),
          side=side)
    f.paragraph(nx + 4, top11 + HEAD_H, NARROW_W - 8, h11 - HEAD_H - 3, data.get("damage"))

    # 14 remarks
    w14 = (CONTENT_W - 2 * GAP) * 0.3
    rx = MARGIN if side == "a" else MARGIN + CONTENT_W - w14
    h14 = BOTTOM_END - BOTTOM_TOP
    f.box(rx, BOTTOM_TOP, w14, h14, 14, _("Observaciones"), side=side)
    f.paragraph(rx + 4, BOTTOM_TOP + HEAD_H, w14 - 8, h14 - HEAD_H - 4, data.get("remarks"))
    # the letter of the side in the corner, like the big A and B of the official form
    f.rect(rx + w14 - 13, BOTTOM_TOP, 13, 13, stroke=None, fill=tone["strong"])
    f.text(rx + w14 - 6.5, BOTTOM_TOP + 9.8, letter, "Helvetica-Bold", 9.5, tone["on_strong"], "center")


def _impact(f: _Form, x: float, top: float, w: float, h: float, impact: Any) -> None:
    """A car seen from above (front at the top) and, when given, an arrow to the point of initial impact."""
    c = f.c
    ch = min(h - 24, 72.0)
    cw = ch * 0.45
    cx0 = x + (w - cw) / 2
    cy0 = top + (h - ch) / 2
    c.saveState()
    c.setStrokeColor(INK)
    c.setLineWidth(0.9)
    # wheels
    c.setFillColor(INK)
    ww, wh = 3.2, ch * 0.16
    for wx in (cx0 - ww + 0.8, cx0 + cw - 0.8):
        for wy in (cy0 + ch * 0.14, cy0 + ch * 0.68):
            c.roundRect(wx, f.y(wy + wh), ww, wh, 1, stroke=0, fill=1)
    # mirrors
    for mx, dx in ((cx0, -3.2), (cx0 + cw, 3.2)):
        p = c.beginPath()
        p.moveTo(mx, f.y(cy0 + ch * 0.30))
        p.lineTo(mx + dx, f.y(cy0 + ch * 0.32))
        p.lineTo(mx, f.y(cy0 + ch * 0.35))
        c.drawPath(p, stroke=1, fill=1)
    # body
    c.setFillColor(WHITE)
    c.roundRect(cx0, f.y(cy0 + ch), cw, ch, cw * 0.32, stroke=1, fill=1)
    # windscreen, roof and rear window
    c.setFillColor(colors.HexColor("#dbe4ee"))
    ws = c.beginPath()
    ws.moveTo(cx0 + cw * 0.12, f.y(cy0 + ch * 0.27))
    ws.lineTo(cx0 + cw * 0.88, f.y(cy0 + ch * 0.27))
    ws.lineTo(cx0 + cw * 0.80, f.y(cy0 + ch * 0.38))
    ws.lineTo(cx0 + cw * 0.20, f.y(cy0 + ch * 0.38))
    ws.close()
    c.drawPath(ws, stroke=1, fill=1)
    rw = c.beginPath()
    rw.moveTo(cx0 + cw * 0.20, f.y(cy0 + ch * 0.74))
    rw.lineTo(cx0 + cw * 0.80, f.y(cy0 + ch * 0.74))
    rw.lineTo(cx0 + cw * 0.86, f.y(cy0 + ch * 0.83))
    rw.lineTo(cx0 + cw * 0.14, f.y(cy0 + ch * 0.83))
    rw.close()
    c.drawPath(rw, stroke=1, fill=1)
    c.setLineWidth(0.5)
    c.rect(cx0 + cw * 0.20, f.y(cy0 + ch * 0.74), cw * 0.60, ch * 0.36, stroke=1, fill=0)
    # headlights
    c.setFillColor(colors.HexColor("#fde68a"))
    for hx in (cx0 + cw * 0.12, cx0 + cw * 0.70):
        c.roundRect(hx, f.y(cy0 + ch * 0.065), cw * 0.18, ch * 0.035, 0.8, stroke=1, fill=1)
    c.restoreState()

    imp = _dict(impact)
    try:
        px_n = min(1.0, max(0.0, float(imp["x"])))
        py_n = min(1.0, max(0.0, float(imp["y"])))
    except (KeyError, TypeError, ValueError):
        return
    if not (math.isfinite(px_n) and math.isfinite(py_n)):
        return
    px, py = cx0 + px_n * cw, cy0 + py_n * ch
    dx, dy = (px_n - 0.5) / 0.5, (py_n - 0.5) / 0.5 * 0.9
    norm = math.hypot(dx, dy)
    if norm < 0.15:
        dx, dy, norm = -1.0, -0.6, math.hypot(1.0, 0.6)
    dx, dy = dx / norm, dy / norm
    # the arrow starts outside the car, inside the box
    length = 30.0
    sx, sy = px + dx * length, py + dy * length
    sx = min(x + w - 4, max(x + 4, sx))
    sy = min(top + h - 2, max(top + 2, sy))
    if math.hypot(px - sx, py - sy) < 8:
        return
    c.saveState()
    c.setStrokeColor(RED)
    c.setFillColor(RED)
    c.setLineWidth(1.6)
    c.setLineCap(1)
    ang = math.atan2(py - sy, px - sx)
    head = 6.0
    bx, by = px - math.cos(ang) * head * 0.8, py - math.sin(ang) * head * 0.8
    c.line(sx, f.y(sy), bx, f.y(by))
    p = c.beginPath()
    p.moveTo(px, f.y(py))
    for side_ang in (ang + 2.6, ang - 2.6):
        p.lineTo(px + math.cos(side_ang) * head, f.y(py + math.sin(side_ang) * head))
    p.close()
    c.drawPath(p, stroke=0, fill=1)
    c.restoreState()


def _middle(f: _Form, report: dict) -> None:
    x = MARGIN + SIDE_W + GAP
    w = MID_W
    a = _circumstances(_dict(report.get("a")).get("circumstances"))
    b = _circumstances(_dict(report.get("b")).get("circumstances"))

    # band
    f.rect(x, MAIN_TOP, w, BAND_H, stroke=None, fill=SIDES[None]["strong"])
    title = _latin(f"12  {_('CIRCUNSTANCIAS')}")
    f.text(x + w / 2, MAIN_TOP + 12.6, _fit(title, "Helvetica-Bold", 10.5, w - 8)[0], "Helvetica-Bold", 10.5, WHITE, "center")

    top13 = SPLIT - 36.0
    count_h = 17.0
    frame_top = MAIN_TOP + BAND_H
    frame_bottom = top13 - GAP
    f.rect(x, frame_top, w, frame_bottom - frame_top, stroke=FRAME, fill=WHITE, width=0.8)
    # instruction with A and B
    tone_a, tone_b = SIDES["a"], SIDES["b"]
    f.rect(x, frame_top, 13, 22, stroke=None, fill=tone_a["strong"])
    f.rect(x + w - 13, frame_top, 13, 22, stroke=None, fill=tone_b["strong"])
    f.text(x + 6.5, frame_top + 15, "A", "Helvetica-Bold", 10, tone_a["on_strong"], "center")
    f.text(x + w - 6.5, frame_top + 15, "B", "Helvetica-Bold", 10, tone_b["on_strong"], "center")
    lines, size = _fit_lines(_latin(_("Marque con una X cada casilla que corresponda para precisar el croquis")),
                             "Helvetica-Bold", 6.6, w - 32, 19, 1.15)
    base = frame_top + 11 - (len(lines) - 1) * size * 0.575 + size * 0.35
    for line in lines:
        f.text(x + w / 2, base, line, "Helvetica-Bold", size, INK, "center")
        base += size * 1.15

    # the 17 rows
    rows_top = frame_top + 24
    rows_bottom = frame_bottom - count_h - 2
    text_x0, text_x1 = x + 22, x + w - 22
    text_w = text_x1 - text_x0
    texts = [_latin(_(t)) for t in CIRCUMSTANCES]
    size = 6.8
    while True:
        wrapped = [_wrap(t, "Helvetica", size, text_w) for t in texts]
        need = sum(max(1, len(ln)) * size * 1.12 + 3 for ln in wrapped)
        if need <= rows_bottom - rows_top or size <= MIN_SIZE:
            break
        size -= 0.2
    spare = max(0.0, (rows_bottom - rows_top) - need) / len(texts)
    top = rows_top
    c = f.c
    for i, lines in enumerate(wrapped):
        n = i + 1
        row_h = max(1, len(lines)) * size * 1.12 + 3 + spare
        if i:
            c.saveState()
            c.setStrokeColor(colors.HexColor("#e2e8f0"))
            c.setLineWidth(0.4)
            c.line(x + 2, f.y(top), x + w - 2, f.y(top))
            c.restoreState()
        mid = top + row_h / 2
        f.checkbox(x + 3, mid - 3.75, a is not None and n in a)
        f.checkbox(x + w - 10.5, mid - 3.75, b is not None and n in b)
        f.text(x + 12, mid + 2.4, str(n), size=6.5, color=LABEL)
        f.text(x + w - 12, mid + 2.4, str(n), size=6.5, color=LABEL, align="right")
        block = len(lines) * size * 1.12
        base = mid - block / 2 + size * 0.86
        for line in lines:
            f.text(x + w / 2, base, line, size=size, color=INK, align="center")
            base += size * 1.12
        top += row_h

    # number of boxes marked
    ct = frame_bottom - count_h
    c.saveState()
    c.setStrokeColor(FRAME)
    c.setLineWidth(0.6)
    c.line(x, f.y(ct), x + w, f.y(ct))
    c.restoreState()
    for bx, marks in ((x + 3, a), (x + w - 16, b)):
        f.rect(bx, ct + 2.5, 13, 12, stroke=PEN if marks else FRAME, fill=WHITE, width=0.8)
        if marks is not None:
            f.text(bx + 6.5, ct + 11.5, str(len(marks)), "Helvetica-Bold", 8.5, PEN, "center")
    lines, size = _fit_lines(_latin(_("Número de casillas marcadas")), "Helvetica-Bold", 6.6, w - 40, 15, 1.1)
    base = ct + count_h / 2 - (len(lines) - 1) * size * 0.55 + size * 0.35
    for line in lines:
        f.text(x + w / 2, base, line, "Helvetica-Bold", size, INK, "center")
        base += size * 1.1

    # 13 header, just above the sketch
    f.box(x, top13, w, SPLIT - top13, 13, _("Croquis del accidente en el momento del choque"))
    note = _latin(_("Indique: 1. trazado de las vías · 2. dirección de los vehículos A y B con flechas · 3. su posición en el momento del choque · 4. señales de tráfico · 5. nombre de las calles (o carreteras)"))
    lines, size = _fit_lines(note, "Helvetica-Oblique", 5.8, w - 8, SPLIT - top13 - 14, 1.12, min_size=4.6)
    base = top13 + 13 + size
    for line in lines:
        f.text(x + 4, base, line, "Helvetica-Oblique", size, LABEL)
        base += size * 1.12


def _strokes(value: Any) -> Iterable[Tuple[List[Tuple[float, float]], Any]]:
    for stroke in value if isinstance(value, list) else []:
        colour = INK
        if isinstance(stroke, dict):
            if isinstance(stroke.get("color"), str) and re.fullmatch(r"#[0-9a-fA-F]{6}", stroke["color"]):
                colour = colors.HexColor(stroke["color"])
            stroke = stroke.get("points")
        if not isinstance(stroke, list):
            continue
        points = []
        for p in stroke[:5000]:
            try:
                px, py = float(p[0]), float(p[1])
            except (TypeError, ValueError, IndexError, KeyError):
                continue
            if math.isfinite(px) and math.isfinite(py):
                points.append((px, py))
        if points:
            yield points, colour


def _sketch(f: _Form, report: dict) -> None:
    x, top, w, h = SKETCH_X, SPLIT, SKETCH_W, SKETCH_H
    c = f.c
    f.rect(x, top, w, h, stroke=FRAME, fill=WHITE, width=0.8)
    cell = 5 * 2.834645669                          # 5 mm squares, like the paper form
    c.saveState()
    c.setStrokeColor(GRID)
    c.setLineWidth(0.35)
    gx = x + cell
    while gx < x + w - 0.5:
        c.line(gx, f.y(top), gx, f.y(top + h))
        gx += cell
    gy = top + cell
    while gy < top + h - 0.5:
        c.line(x, f.y(gy), x + w, f.y(gy))
        gy += cell
    c.restoreState()

    sketch = _dict(report.get("sketch"))
    c.saveState()
    clip = c.beginPath()
    clip.rect(x, f.y(top + h), w, h)
    c.clipPath(clip, stroke=0, fill=0)
    c.setLineWidth(1.4)
    c.setLineCap(1)
    c.setLineJoin(1)
    for points, colour in _strokes(sketch.get("strokes")):
        c.setStrokeColor(colour)
        c.setFillColor(colour)
        if len(points) == 1:
            px, py = points[0]
            c.circle(x + px * w, f.y(top + py * h), 0.9, stroke=0, fill=1)
            continue
        p = c.beginPath()
        p.moveTo(x + points[0][0] * w, f.y(top + points[0][1] * h))
        for px, py in points[1:]:
            p.lineTo(x + px * w, f.y(top + py * h))
        c.drawPath(p, stroke=1, fill=0)
    c.restoreState()


def _signatures(f: _Form, report: dict) -> None:
    w14 = (CONTENT_W - 2 * GAP) * 0.3
    x = MARGIN + w14 + GAP
    w = CONTENT_W - 2 * (w14 + GAP)
    top, h = BOTTOM_TOP, BOTTOM_END - BOTTOM_TOP
    f.box(x, top, w, h, 15, _("Firma de los conductores"))
    sigs = _dict(report.get("signatures"))
    half = (w - 12) / 2
    for i, side in enumerate(("a", "b")):
        tone = SIDES[side]
        sx = x + 4 + i * (half + 4)
        st = top + HEAD_H + 2
        sh = h - HEAD_H - 6
        f.rect(sx, st, half, sh, stroke=tone["frame"], fill=tone["tint"], width=0.6)
        f.rect(sx, st, 12, 12, stroke=None, fill=tone["strong"])
        f.text(sx + 6, st + 9, side.upper(), "Helvetica-Bold", 8.5, tone["on_strong"], "center")
        image = _signature_reader(sigs.get(side))
        if image is None:
            continue
        reader, iw, ih = image
        room_w, room_h = half - 8, sh - 18
        scale = min(room_w / iw, room_h / ih)
        dw, dh = iw * scale, ih * scale
        ix = sx + (half - dw) / 2
        it = st + 14 + (room_h - dh) / 2
        f.c.drawImage(reader, ix, f.y(it + dh), dw, dh, mask="auto")


def _statement(c: rl_canvas.Canvas, report: dict) -> None:
    f = _Form(c)
    _header(f, report)
    _side(f, "a", _dict(report.get("a")), MARGIN)
    _middle(f, report)
    _side(f, "b", _dict(report.get("b")), MARGIN + CONTENT_W - SIDE_W)
    _sketch(f, report)
    _signatures(f, report)


# ───────────────────────── photos and evidence ─────────────────────────
def _page_title(f: _Form, title: str) -> float:
    f.text(MARGIN, TITLE_BASE, _fit(_latin(title), "Helvetica-Bold", 15.5, CONTENT_W - 80)[0], "Helvetica-Bold", 15.5, INK)
    c = f.c
    c.setStrokeColor(SIDES["a"]["strong"])
    c.setLineWidth(1.2)
    c.line(MARGIN, f.y(TITLE_BASE + 6), PAGE_W - MARGIN, f.y(TITLE_BASE + 6))
    return TITLE_BASE + 16


def _photo_pages(c: rl_canvas.Canvas, photos: Sequence[Tuple[bytes, str]]) -> None:
    per_page = 2
    total = len(photos)
    for start in range(0, total, per_page):
        f = _Form(c)
        top = _page_title(f, _("Fotografías"))
        slot_h = (BOTTOM_END - top - GAP * (per_page - 1)) / per_page
        for k, item in enumerate(photos[start:start + per_page]):
            data, caption = (item[0], item[1]) if isinstance(item, (list, tuple)) and len(item) >= 2 else (item, "")
            st = top + k * (slot_h + GAP)
            number = _latin(_("Foto {p0} de {p1}", p0=start + k + 1, p1=total))
            caption = _clean(caption, multiline=True)
            cap_h = 26.0
            img_h = slot_h - cap_h
            image = _photo_reader(data) if isinstance(data, (bytes, bytearray)) else None
            if image is None:
                f.rect(MARGIN, st, CONTENT_W, img_h, stroke=GRID, fill=colors.HexColor("#f8fafc"))
                f.text(PAGE_W / 2, st + img_h / 2, _latin(_("No se ha podido leer la imagen")), size=9, color=LABEL, align="center")
            else:
                reader, iw, ih = image
                scale = min(CONTENT_W / iw, img_h / ih)
                dw, dh = iw * scale, ih * scale
                c.drawImage(reader, MARGIN + (CONTENT_W - dw) / 2, f.y(st + dh), dw, dh)
                img_h = dh
            base = st + img_h + 11
            f.text(MARGIN, base, number, "Helvetica-Bold", 8, INK)
            if caption:
                nx = MARGIN + _width(number, "Helvetica-Bold", 8) + 6
                lines, size = _fit_lines(caption, "Helvetica", 8, PAGE_W - MARGIN - nx, 20, 1.2)
                for i, line in enumerate(lines):
                    f.text(nx, base + i * size * 1.2, line, size=size, color=INK)
        c.showPage()


def _evidence_rows(evidence: dict) -> List[Tuple[List[str], List[str], float]]:
    key_w, val_w = 150.0, CONTENT_W - 150.0 - 16
    rows = []
    for key, value in evidence.items():
        k = _wrap(_clean(key), "Helvetica-Bold", 8.5, key_w - 6) or [""]
        v = _wrap(_clean(value, multiline=True), "Courier" if _looks_like_code(value) else "Helvetica", 8.5, val_w) or ["—"]
        rows.append((k, v, max(len(k), len(v)) * 11.5 + 8))
    return rows


def _looks_like_code(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-fA-F]{32,}", value.strip()))


def _evidence_pages(c: rl_canvas.Canvas, evidence: dict) -> None:
    key_w = 150.0
    rows = _evidence_rows(evidence)
    f = _Form(c)
    top = _page_title(f, _("Datos del documento")) + 8
    if not rows:
        c.showPage()
        return
    for (k, v, h), value in zip(rows, evidence.values(), strict=True):
        h = min(h, BOTTOM_END - (TITLE_BASE + 24))
        if top + h > BOTTOM_END:
            c.showPage()
            f = _Form(c)
            top = _page_title(f, _("Datos del documento")) + 8
        c.setStrokeColor(GRID)
        c.setLineWidth(0.5)
        c.line(MARGIN, f.y(top), PAGE_W - MARGIN, f.y(top))
        font = "Courier" if _looks_like_code(value) else "Helvetica"
        room = int((h - 8) // 11.5)
        for i, line in enumerate(k[:room]):
            f.text(MARGIN + 2, top + 13 + i * 11.5, line, "Helvetica-Bold", 8.5, INK)
        for i, line in enumerate(v[:room]):
            f.text(MARGIN + key_w + 8, top + 13 + i * 11.5, line, font, 8.5, INK)
        top += h
    c.setStrokeColor(GRID)
    c.line(MARGIN, f.y(top), PAGE_W - MARGIN, f.y(top))
    c.showPage()


# ───────────────────────── entry point ─────────────────────────
def render(report: dict, photos: Sequence[Tuple[bytes, str]] = (), evidence: Optional[dict] = None) -> bytes:
    """The statement (page 1) filled with `report`, then the photos (two per page) and the evidence page when given.

    `report` (every key optional, a missing one leaves its box empty):
        {"accident": {"date", "time", "country", "place", "injuries", "other_vehicles_damaged", "other_objects_damaged",
                      "witnesses"},
         "a": SIDE, "b": SIDE,
         "sketch": {"strokes": [[[x, y], ...], ...]},           # 0..1 over the sketch grid (y down), see SKETCH_ASPECT
         "signatures": {"a": "data:image/png;base64,...", "b": ...}}
        SIDE = {"policyholder": {...}, "vehicle": {...}, "insurer": {...}, "driver": {...}, "impact": {"x", "y"} | None,
                "damage": str, "circumstances": [1..17], "remarks": str}
    `photos`: (bytes of a JPEG/PNG/WebP, caption). `evidence`: already translated labels → values, printed as given.
    """
    report = _dict(report)
    buf = io.BytesIO()
    c = _NumberedCanvas(buf, pagesize=A4, pageCompression=1)
    c.setTitle(_latin(_("Declaración amistosa de accidente")))
    c.setAuthor("EVbro")
    c.setCreator("EVbro · evbro.app")
    _statement(c, report)
    c.showPage()
    photos = list(photos or ())
    if photos:
        _photo_pages(c, photos)
    if evidence:
        _evidence_pages(c, _dict(evidence))
    c.save()
    return buf.getvalue()
