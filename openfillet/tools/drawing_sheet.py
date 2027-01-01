"""Drawing sheets without FreeCAD: sheet sizes and scales, the title-block template, view layout,
and a small vector writer for SVG and PDF.

TechDraw renders and exports pages through its GUI. In the web app (and any other headless session)
there is no GUI, so :mod:`drawing_tools` draws the page itself onto a :class:`Canvas` and writes it
with :func:`to_svg` or :func:`to_pdf`. The same code draws the title block for the template that
TechDraw shows, so both routes produce the same sheet.

Coordinates are page millimetres with the origin at the bottom left and Y pointing up, as in
TechDraw. Nothing here imports FreeCAD.
"""

from __future__ import annotations

import math
import zlib
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, Union

Point = Tuple[float, float]

# ----------------------------------------------------------------------
# sheets, frames and scales
# ----------------------------------------------------------------------

SHEETS: Dict[str, Tuple[float, float]] = {  # ISO 216 and ASME Y14.1 (ANSI): (short side, long side) in mm
    "A4": (210.0, 297.0),
    "A3": (297.0, 420.0),
    "A2": (420.0, 594.0),
    "A1": (594.0, 841.0),
    "A0": (841.0, 1189.0),
    "ANSI A": (215.9, 279.4),
    "ANSI B": (279.4, 431.8),
    "ANSI C": (431.8, 558.8),
    "ANSI D": (558.8, 863.6),
    "ANSI E": (863.6, 1117.6),
}
ORIENTATIONS = ("landscape", "portrait")
PROJECTIONS = ("first_angle", "third_angle")

# ISO 5457: a 20 mm filing margin on the left, 10 mm on the other sides.
FRAME_LEFT = 20.0
FRAME_OTHER = 10.0
# ISO 7200: the title block is at most 180 mm wide, in the bottom right corner of the frame.
TB_WIDTH = 180.0
TB_HEIGHT = 41.0
# ISO 5457 grid reference zones: fields of 50 mm counted from the centring marks, in a 5 mm band
# outside the frame.
ZONE_FIELD = 50.0
ZONE_BAND = 5.0

# ISO 5455 recommended scales, largest first.
STANDARD_SCALES = [50.0, 20.0, 10.0, 5.0, 2.0, 1.0, 1 / 2, 1 / 5, 1 / 10, 1 / 20, 1 / 50, 1 / 100, 1 / 200,
                   1 / 500, 1 / 1000]
AUTO_MAX_SCALE = 10.0  # "auto" does not enlarge beyond 10:1

# Title-block fields (TechDraw "editable texts" of the template).
FIELDS = ("title", "drawing_number", "material", "author", "date", "revision", "scale", "sheet_size", "sheet",
          "general_tolerance", "surface_finish", "approved_by")
DEFAULT_GENERAL_TOLERANCE = "ISO 2768-m"

# Line widths (ISO 128: 0.35 / 0.18 mm pair) and text heights, in mm.
THICK = 0.35
THIN = 0.18
FRAME_WIDTH = 0.7
TEXT = 3.5
SMALL_TEXT = 1.8
HIDDEN_DASH = (2.0, 1.0)
CHAIN_DASH = (6.0, 1.0, 1.0, 1.0)
ARROW_LENGTH = 2.5
ARROW_WIDTH = 0.85


class Rect:
    """Axis-aligned rectangle (x0, y0) - (x1, y1)."""

    __slots__ = ("x0", "y0", "x1", "y1")

    def __init__(self, x0: float, y0: float, x1: float, y1: float) -> None:
        self.x0, self.y0, self.x1, self.y1 = float(x0), float(y0), float(x1), float(y1)

    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    @property
    def center(self) -> Point:
        return ((self.x0 + self.x1) / 2.0, (self.y0 + self.y1) / 2.0)

    def moved(self, dx: float, dy: float) -> "Rect":
        return Rect(self.x0 + dx, self.y0 + dy, self.x1 + dx, self.y1 + dy)

    def expanded(self, d: float) -> "Rect":
        return Rect(self.x0 - d, self.y0 - d, self.x1 + d, self.y1 + d)

    def overlaps(self, o: "Rect", eps: float = 1e-6) -> bool:
        return self.x0 < o.x1 - eps and o.x0 < self.x1 - eps and self.y0 < o.y1 - eps and o.y0 < self.y1 - eps

    def inside(self, o: "Rect", eps: float = 1e-6) -> bool:
        return self.x0 >= o.x0 - eps and self.y0 >= o.y0 - eps and self.x1 <= o.x1 + eps and self.y1 <= o.y1 + eps

    def union(self, o: "Rect") -> "Rect":
        return Rect(min(self.x0, o.x0), min(self.y0, o.y0), max(self.x1, o.x1), max(self.y1, o.y1))

    def as_list(self, nd: int = 2) -> List[float]:
        return [round(self.x0, nd), round(self.y0, nd), round(self.x1, nd), round(self.y1, nd)]

    def __repr__(self) -> str:
        return "Rect(%g, %g, %g, %g)" % (self.x0, self.y0, self.x1, self.y1)


def sheet_size(sheet: str, orientation: str = "landscape") -> Tuple[float, float]:
    """(width, height) of an ISO or ANSI sheet in mm."""
    short, long_ = SHEETS[" ".join(sheet.upper().split())]
    return (long_, short) if orientation == "landscape" else (short, long_)


def frame_rect(width: float, height: float) -> Rect:
    return Rect(FRAME_LEFT, FRAME_OTHER, width - FRAME_OTHER, height - FRAME_OTHER)


def title_block_rect(width: float, height: float) -> Rect:
    f = frame_rect(width, height)
    return Rect(f.x1 - TB_WIDTH, f.y0, f.x1, f.y0 + TB_HEIGHT)


def parse_scale(text: Any) -> Optional[float]:
    """'auto' -> None; '1:2', '1/2', '2:1', '0.5' -> the ratio. Raises ValueError for bad input."""
    s = str(text if text is not None else "auto").strip().lower().replace(" ", "")
    if s in ("", "auto", "fit"):
        return None
    for sep in (":", "/"):
        if sep in s:
            a, b = s.split(sep, 1)
            value = float(a) / float(b)
            break
    else:
        value = float(s)
    if not (value > 0 and math.isfinite(value)):
        raise ValueError("scale must be positive")
    return value


def format_scale(scale: float) -> str:
    """0.5 -> '1:2', 2 -> '2:1', 0.4 -> '1:2.5'."""
    if scale >= 1:
        return "%s:1" % fmt_num(scale, 3)
    return "1:%s" % fmt_num(1.0 / scale, 3)


def fmt_num(value: float, digits: int = 2) -> str:
    """80.0 -> '80', 6.5 -> '6.5', 3.14159 -> '3.14' (no trailing zeros, no '-0')."""
    text = ("%." + str(digits) + "f") % float(value)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


# ----------------------------------------------------------------------
# text metrics (Helvetica, the PDF base font; Arial and Liberation Sans share its widths)
# ----------------------------------------------------------------------

_ASCII_WIDTHS = (
    [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278]
    + [556] * 10
    + [278, 278, 584, 584, 584, 556, 1015]
    + [667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722,
       667, 944, 667, 667, 611]
    + [278, 278, 278, 469, 556, 333]
    + [556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556,
       500, 722, 500, 500, 500]
    + [334, 260, 334, 584]
)
_WIDTHS = {chr(32 + i): w for i, w in enumerate(_ASCII_WIDTHS)}
_WIDTHS.update({"×": 584, "Ø": 778, "ø": 611, "°": 400, "±": 584, "µ": 556, "²": 333, "³": 333, "·": 278,
                "–": 556, "—": 1000, "…": 1000, "‘": 222, "’": 222, "“": 333, "”": 333, "Ä": 667, "Ö": 778,
                "Ü": 722, "ä": 556, "ö": 556, "ü": 556, "ß": 611, "é": 556, "è": 556, "à": 556})

# Symbols drawn as lines (they are missing from the PDF base fonts and from many system fonts).
SYMBOLS = {"⌴": "counterbore", "⌵": "countersink", "↧": "depth"}
_SYMBOL_ADVANCE = {"counterbore": 0.85, "countersink": 0.9, "depth": 0.7}
_ALIASES = {"⌀": "Ø", " ": " ", " ": " "}


def normalize_text(text: str) -> str:
    return "".join(_ALIASES.get(ch, ch) for ch in str(text))


def text_width(text: str, size: float = TEXT) -> float:
    """Width in mm of ``text`` at font ``size`` (mm)."""
    total = 0.0
    for ch in normalize_text(text):
        if ch in SYMBOLS:
            total += _SYMBOL_ADVANCE[SYMBOLS[ch]] * 1000
        else:
            total += _WIDTHS.get(ch, 556)
    return total * size / 1000.0


def _runs(text: str) -> List[Tuple[str, str]]:
    """Split text into ('text', str) and ('symbol', name) runs."""
    out: List[Tuple[str, str]] = []
    buf = ""
    for ch in normalize_text(text):
        if ch in SYMBOLS:
            if buf:
                out.append(("text", buf))
                buf = ""
            out.append(("symbol", SYMBOLS[ch]))
        else:
            buf += ch
    if buf:
        out.append(("text", buf))
    return out


# ----------------------------------------------------------------------
# canvas
# ----------------------------------------------------------------------

def _bezier_arc(cx: float, cy: float, r: float, a0: float, sweep: float) -> List[Tuple[Any, ...]]:
    """Cubic Bezier segments ("C", ...) for an arc from angle a0 sweeping ``sweep`` degrees (CCW > 0)."""
    n = max(1, int(math.ceil(abs(sweep) / 90.0 - 1e-9)))
    step = math.radians(sweep) / n
    k = 4.0 / 3.0 * math.tan(step / 4.0)
    segs = []
    t = math.radians(a0)
    for _ in range(n):
        t2 = t + step
        c1, s1, c2, s2 = math.cos(t), math.sin(t), math.cos(t2), math.sin(t2)
        segs.append(("C", cx + r * (c1 - k * s1), cy + r * (s1 + k * c1), cx + r * (c2 + k * s2),
                     cy + r * (s2 - k * c2), cx + r * c2, cy + r * s2))
        t = t2
    return segs


class Canvas:
    """A page of vector primitives: stroked or filled paths, text and (for the template) title-block fields.

    Every item records the canvas's current ``layer`` (BORDER, TITLE, VISIBLE, DIMENSIONS ...), which
    the DXF writer uses, and the current ``group``: the items of one dimension form a group, written
    to DXF as one DIMENSION entity. SVG and PDF ignore both.
    """

    def __init__(self, width: float, height: float) -> None:
        self.width, self.height = float(width), float(height)
        self.items: List[Dict[str, Any]] = []
        self.layer = "0"
        self.group: Optional[int] = None
        self.groups: List[Dict[str, Any]] = []

    def _add(self, item: Dict[str, Any]) -> None:
        item["layer"] = self.layer
        if self.group is not None:
            item["group"] = self.group
        self.items.append(item)

    @contextmanager
    def on(self, layer: str) -> Iterator["Canvas"]:
        """Draw on ``layer`` inside the ``with`` block."""
        previous, self.layer = self.layer, layer
        try:
            yield self
        finally:
            self.layer = previous

    @contextmanager
    def grouped(self, info: Dict[str, Any]) -> Iterator[int]:
        """Collect the items drawn inside the ``with`` block into a group described by ``info``."""
        previous = self.group
        self.groups.append(dict(info))
        self.group = len(self.groups) - 1
        try:
            yield self.group
        finally:
            self.group = previous

    # -- paths --------------------------------------------------------------
    def path(self, segs: List[Tuple[Any, ...]], width: float = THIN, dash: Optional[Sequence[float]] = None,
             fill: bool = False, arc: Optional[Tuple[float, float, float, float, float]] = None) -> None:
        """``arc`` (cx, cy, r, start angle, sweep in degrees) marks a path that is a circular arc or circle."""
        if segs:
            item = {"kind": "path", "segs": segs, "width": width, "dash": tuple(dash) if dash else None, "fill": fill}
            if arc is not None:
                item["arc"] = tuple(float(v) for v in arc)
            self._add(item)

    def line(self, x1: float, y1: float, x2: float, y2: float, width: float = THIN,
             dash: Optional[Sequence[float]] = None) -> None:
        self.path([("M", x1, y1), ("L", x2, y2)], width, dash)

    def polyline(self, pts: Sequence[Point], width: float = THIN, dash: Optional[Sequence[float]] = None,
                 closed: bool = False, fill: bool = False) -> None:
        if len(pts) < 2:
            return
        segs: List[Tuple[Any, ...]] = [("M", pts[0][0], pts[0][1])]
        segs += [("L", p[0], p[1]) for p in pts[1:]]
        if closed or fill:
            segs.append(("Z",))
        self.path(segs, width, dash, fill)

    def rect(self, r: Rect, width: float = THIN) -> None:
        self.polyline([(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)], width, closed=True)

    def arc(self, cx: float, cy: float, r: float, a0: float, sweep: float, width: float = THIN,
            dash: Optional[Sequence[float]] = None) -> None:
        """Arc of radius r around (cx, cy) from angle a0 (degrees), sweeping ``sweep`` degrees (CCW > 0)."""
        if r <= 0 or abs(sweep) < 1e-9:
            return
        t = math.radians(a0)
        segs: List[Tuple[Any, ...]] = [("M", cx + r * math.cos(t), cy + r * math.sin(t))]
        segs += _bezier_arc(cx, cy, r, a0, sweep)
        self.path(segs, width, dash, arc=(cx, cy, r, a0, sweep))

    def circle(self, cx: float, cy: float, r: float, width: float = THIN, dash: Optional[Sequence[float]] = None,
               fill: bool = False) -> None:
        if r <= 0:
            return
        segs: List[Tuple[Any, ...]] = [("M", cx + r, cy)] + _bezier_arc(cx, cy, r, 0.0, 360.0) + [("Z",)]
        self.path(segs, width, dash, fill, arc=(cx, cy, r, 0.0, 360.0))

    def arrow(self, tip: Point, direction: Point, length: float = ARROW_LENGTH, width: float = ARROW_WIDTH) -> None:
        """Filled arrowhead with its tip at ``tip``, pointing along ``direction``."""
        dx, dy = _unit(direction)
        bx, by = tip[0] - dx * length, tip[1] - dy * length
        nx, ny = -dy * width / 2.0, dx * width / 2.0
        self.polyline([tip, (bx + nx, by + ny), (bx - nx, by - ny)], width=THIN, fill=True)

    # -- text -----------------------------------------------------------------
    def text(self, x: float, y: float, text: str, size: float = TEXT, anchor: str = "start", angle: float = 0.0,
             max_width: Optional[float] = None) -> float:
        """Draw ``text`` with its baseline at y; anchor start / middle / end. Returns the width used.

        Text wider than ``max_width`` is set smaller (down to 60 %), then shortened with an ellipsis.
        """
        text = normalize_text(text)
        if not text.strip():
            return 0.0
        if max_width is not None and text_width(text, size) > max_width:
            size = max(size * 0.6, size * max_width / text_width(text, size))
            while len(text) > 1 and text_width(text, size) > max_width:
                text = text[:-2].rstrip() + "…"
        w = text_width(text, size)
        shift = {"start": 0.0, "middle": -w / 2.0, "end": -w}[anchor]
        ca, sa = math.cos(math.radians(angle)), math.sin(math.radians(angle))

        def at(u: float, v: float) -> Point:  # text-local (u along the baseline) -> page
            return (x + (u + shift) * ca - v * sa, y + (u + shift) * sa + v * ca)

        u = 0.0
        runs = _runs(text)
        for kind, value in runs:
            if kind == "text":
                px, py = at(u, 0.0)
                tw = text_width(value, size)
                item = {"kind": "text", "x": px, "y": py, "text": value, "size": size, "angle": angle, "length": tw,
                        "align": "start", "ax": px, "ay": py}
                if len(runs) == 1:  # one run: keep the anchor, so other fonts stay centred where they belong
                    item.update(align=anchor, ax=x, ay=y)
                self._add(item)
                u += tw
            else:
                self._symbol(value, at, u, size)
                u += _SYMBOL_ADVANCE[value] * size
        return w

    def _symbol(self, name: str, at: Any, u: float, h: float) -> None:
        lw = max(THIN, 0.08 * h)
        cap = 0.72 * h
        if name == "counterbore":
            pts = [(u + 0.12 * h, cap), (u + 0.12 * h, 0.0), (u + 0.72 * h, 0.0), (u + 0.72 * h, cap)]
            self.polyline([at(*p) for p in pts], width=lw)
        elif name == "countersink":
            pts = [(u + 0.08 * h, cap), (u + 0.45 * h, 0.0), (u + 0.82 * h, cap)]
            self.polyline([at(*p) for p in pts], width=lw)
        else:  # depth: bar on top, line down, arrowhead at the bottom
            mid = u + 0.35 * h
            self.polyline([at(u + 0.08 * h, cap), at(u + 0.62 * h, cap)], width=lw)
            self.polyline([at(mid, cap), at(mid, 0.25 * h)], width=lw)
            self.polyline([at(mid, 0.0), at(mid - 0.16 * h, 0.3 * h), at(mid + 0.16 * h, 0.3 * h)], width=THIN,
                          fill=True)

    def field(self, name: str, x: float, y: float, value: str, size: float, max_width: float) -> None:
        """A title-block field: an editable text in the TechDraw template, plain text everywhere else."""
        self._add({"kind": "field", "name": name, "x": x, "y": y, "text": value, "size": size, "max_width": max_width})


def _unit(v: Point) -> Point:
    n = math.hypot(v[0], v[1])
    return (v[0] / n, v[1] / n) if n > 1e-12 else (1.0, 0.0)


# ----------------------------------------------------------------------
# dimension text with tolerances
# ----------------------------------------------------------------------

STACK_SCALE = 0.7  # deviations are written smaller than the nominal size (ISO 129-1 allows it)


class Label:
    """Dimension text: ``text`` (e.g. 'Ø10 H7' or '50 ±0.1'), then optional deviations stacked upper
    over lower (ISO 14405-1 / ISO 129-1: the lower deviation on the text's baseline), optionally in
    brackets (after a tolerance class); ``framed`` boxes the text (a theoretically exact dimension).
    ``plain`` is the one-line form for search, DXF dimension text and tool results; ``scale`` is the
    stacked text's size relative to the main text (limits of size are written larger than deviations).
    """

    __slots__ = ("text", "upper", "lower", "brackets", "framed", "plain", "scale")

    def __init__(self, text: str, upper: str = "", lower: str = "", brackets: bool = False, framed: bool = False,
                 plain: str = "", scale: float = STACK_SCALE) -> None:
        self.text, self.upper, self.lower = str(text), str(upper or ""), str(lower or "")
        self.brackets, self.framed = bool(brackets), bool(framed)
        self.scale = float(scale)
        if not plain:
            plain = self.text
            if self.upper or self.lower:
                stack = "%s/%s" % (self.upper, self.lower)
                plain += " (%s)" % stack if self.brackets else " " + stack
        self.plain = plain

    @property
    def stacked(self) -> bool:
        return bool(self.upper or self.lower)

    def __str__(self) -> str:
        return self.plain

    def __repr__(self) -> str:
        return "Label(%r)" % self.plain


TextLike = Union[str, Label]


def _parts(label: TextLike, size: float) -> Dict[str, float]:
    """Widths of a label's pieces at text size ``size``."""
    if not isinstance(label, Label):
        return {"main": text_width(label, size), "gap": 0.0, "stack": 0.0, "bracket": 0.0, "pad": 0.0}
    ss = size * label.scale
    stack = max(text_width(label.upper, ss), text_width(label.lower, ss)) if label.stacked else 0.0
    return {"main": text_width(label.text, size), "gap": 0.35 * size if label.stacked and label.text else 0.0, "stack": stack,
            "bracket": 0.45 * size if label.stacked and label.brackets else 0.0,
            "pad": 0.6 if label.framed else 0.0}


def label_width(label: TextLike, size: float = TEXT) -> float:
    p = _parts(label, size)
    return p["main"] + 2 * p["pad"] + p["gap"] + p["stack"] + 2 * p["bracket"]


def draw_label(canvas: "Canvas", x: float, y: float, label: TextLike, size: float = TEXT, anchor: str = "start",
               angle: float = 0.0) -> float:
    """Draw a dimension text (plain or :class:`Label`) with its baseline at y. Returns its width."""
    if not isinstance(label, Label) or (not label.stacked and not label.framed):
        return canvas.text(x, y, str(label.text if isinstance(label, Label) else label), size, anchor, angle)
    p = _parts(label, size)
    w = label_width(label, size)
    shift = {"start": 0.0, "middle": -w / 2.0, "end": -w}[anchor]
    ca, sa = math.cos(math.radians(angle)), math.sin(math.radians(angle))

    def at(u: float, v: float) -> Point:
        return (x + (u + shift) * ca - v * sa, y + (u + shift) * sa + v * ca)

    u = p["pad"]
    base = at(u, 0.0)
    canvas.text(base[0], base[1], label.text, size, "start", angle)
    if label.framed:
        top = 0.72 * size + p["pad"] + 0.3
        corners = [at(0.0, -p["pad"] - 0.3), at(u + p["main"] + p["pad"], -p["pad"] - 0.3),
                   at(u + p["main"] + p["pad"], top), at(0.0, top)]
        canvas.polyline(corners, THIN, closed=True)
    u += p["main"] + p["pad"] + p["gap"]
    if label.stacked:
        ss = size * label.scale
        v_low, v_up = 0.0, ss * 1.3
        v_bottom, v_top = -0.2 * size, v_up + 0.75 * ss
        if p["bracket"]:
            _bracket(canvas, at, u + p["bracket"] * 0.75, v_bottom, v_top, -1.0)
            u += p["bracket"]
        for text, v in ((label.upper, v_up), (label.lower, v_low)):
            if text:
                q = at(u, v)
                canvas.text(q[0], q[1], text, ss, "start", angle)
        u += p["stack"]
        if p["bracket"]:
            _bracket(canvas, at, u + p["bracket"] * 0.25, v_bottom, v_top, 1.0)
    return w


def _bracket(canvas: "Canvas", at: Any, u: float, v0: float, v1: float, side: float) -> None:
    """A round bracket from v0 to v1 at u, bulging towards ``side`` (-1 left, +1 right)."""
    n = 8
    half = (v1 - v0) / 2.0
    bulge = 0.18 * (v1 - v0)
    pts = []
    for i in range(n + 1):
        t = -1.0 + 2.0 * i / n
        pts.append(at(u + side * bulge * (1 - t * t), v0 + half * (1 + t)))
    canvas.polyline(pts, THIN)


# ----------------------------------------------------------------------
# the sheet: frame, title block, projection symbol
# ----------------------------------------------------------------------

# (field, label, x0, x1, y0, y1) relative to the title block's bottom left corner
_TB_CELLS = (
    ("title", "Title", 0, 120, 18, 32),
    ("drawing_number", "Drawing No.", 120, 180, 18, 32),
    ("material", "Material", 0, 70, 9, 18),
    ("author", "Drawn by", 70, 120, 9, 18),
    ("date", "Date", 120, 150, 9, 18),
    ("revision", "Rev.", 150, 180, 9, 18),
    ("scale", "Scale", 0, 30, 0, 9),
    ("sheet_size", "Size", 30, 55, 0, 9),
    ("units", "Units", 55, 80, 0, 9),
    ("projection", "Projection", 80, 130, 0, 9),
    ("sheet", "Sheet", 130, 180, 0, 9),
    ("general_tolerance", "General tolerances", 0, 65, 32, 41),
    ("surface_finish", "Surface finish", 65, 120, 32, 41),
    ("approved_by", "Approved by", 120, 180, 32, 41),
)


def draw_sheet(canvas: Canvas, fields: Dict[str, str], projection: str = "first_angle",
               editable: bool = False, zones: bool = True, finish_symbol: Optional[bool] = None) -> Rect:
    """Frame, centring marks, grid reference zones and title block. Returns the title block's rectangle.

    ``editable`` emits the field values as TechDraw editable texts (for the template SVG).
    ``finish_symbol`` draws the surface texture symbol in front of the surface finish (default: when
    the field has a value).
    """
    w, h = canvas.width, canvas.height
    f = frame_rect(w, h)
    with canvas.on("BORDER"):
        canvas.rect(f, FRAME_WIDTH)
        # centring marks (ISO 5457)
        cx, cy = (f.x0 + f.x1) / 2.0, (f.y0 + f.y1) / 2.0
        canvas.line(cx, 0.0 + 5.0, cx, f.y0, FRAME_WIDTH)
        canvas.line(cx, h - 5.0, cx, f.y1, FRAME_WIDTH)
        canvas.line(5.0, cy, f.x0, cy, FRAME_WIDTH)
        canvas.line(w - 5.0, cy, f.x1, cy, FRAME_WIDTH)
        if zones:
            draw_zones(canvas)

    tb = title_block_rect(w, h)
    if finish_symbol is None:
        finish_symbol = bool(str(fields.get("surface_finish", "") or "").strip())
    with canvas.on("TITLE"):
        canvas.rect(tb, 0.5)
        for name, label, x0, x1, y0, y1 in _TB_CELLS:
            cell = Rect(tb.x0 + x0, tb.y0 + y0, tb.x0 + x1, tb.y0 + y1)
            canvas.rect(cell, THIN)
            canvas.text(cell.x0 + 1.2, cell.y1 - 2.4, label, SMALL_TEXT)
            if name == "projection":
                draw_projection_symbol(canvas, cell.x0 + cell.w / 2.0, cell.y0 + 3.3, projection)
                continue
            if name == "units":
                canvas.text(cell.x0 + 1.5, cell.y0 + 1.8, "mm", TEXT)
                continue
            size = 5.0 if name == "title" else TEXT
            y = cell.y0 + (4.5 if name in ("title", "drawing_number") else 1.8)
            x = cell.x0 + 1.5
            if name == "surface_finish" and finish_symbol:
                x += draw_surface_symbol(canvas, x + 0.3, cell.y0 + 1.0, 4.6) + 0.8
            value = str(fields.get(name, "") or "")
            if editable:
                canvas.field(name, x, y, value, size, cell.x1 - 1.5 - x)
            else:
                canvas.text(x, y, value, size, max_width=cell.x1 - 1.5 - x)
    return tb


def zone_bounds(width: float, height: float) -> Tuple[List[float], List[float]]:
    """x and y boundaries of the ISO 5457 grid fields: every 50 mm from the centring marks, out to the frame."""
    f = frame_rect(width, height)
    out = []
    for lo, hi in ((f.x0, f.x1), (f.y0, f.y1)):
        c = (lo + hi) / 2.0
        n = int(math.ceil((hi - c) / ZONE_FIELD - 1e-9))
        cuts = sorted({max(lo, min(hi, c + k * ZONE_FIELD)) for k in range(-n, n + 1)})
        out.append(cuts)
    return out[0], out[1]


ZONE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # ISO 5457: capital letters without I and O


def draw_zones(canvas: Canvas) -> None:
    """Grid reference zones (ISO 5457): numbered columns (left to right) and lettered rows (top down)
    in a band outside the frame, on all four sides."""
    w, h = canvas.width, canvas.height
    f = frame_rect(w, h)
    o = Rect(f.x0 - ZONE_BAND, f.y0 - ZONE_BAND, f.x1 + ZONE_BAND, f.y1 + ZONE_BAND)
    canvas.rect(o, THIN)
    xs, ys = zone_bounds(w, h)
    for x in xs[1:-1]:
        canvas.line(x, o.y0, x, f.y0, THICK)
        canvas.line(x, f.y1, x, o.y1, THICK)
    for y in ys[1:-1]:
        canvas.line(o.x0, y, f.x0, y, THICK)
        canvas.line(f.x1, y, o.x1, y, THICK)
    size = 3.5 if ZONE_BAND >= 5 else 2.5
    for i in range(len(xs) - 1):
        mx = (xs[i] + xs[i + 1]) / 2.0
        for band_y in (o.y0 + ZONE_BAND / 2.0, f.y1 + ZONE_BAND / 2.0):
            canvas.text(mx, band_y - 0.36 * size, str(i + 1), size, "middle")
    rows = len(ys) - 1
    for j in range(rows):
        my = (ys[j] + ys[j + 1]) / 2.0
        letter = ZONE_LETTERS[(rows - 1 - j) % len(ZONE_LETTERS)]
        for band_x in (o.x0 + ZONE_BAND / 2.0, f.x1 + ZONE_BAND / 2.0):
            canvas.text(band_x, my - 0.36 * size, letter, size, "middle")


def zone_of(width: float, height: float, x: float, y: float) -> str:
    """The grid zone (e.g. 'C4') of a sheet point."""
    xs, ys = zone_bounds(width, height)
    col = max(1, min(len(xs) - 1, sum(1 for b in xs[1:-1] if x >= b) + 1))
    row = max(0, min(len(ys) - 2, sum(1 for b in ys[1:-1] if y >= b)))
    return "%s%d" % (ZONE_LETTERS[(len(ys) - 2 - row) % len(ZONE_LETTERS)], col)


def draw_surface_symbol(canvas: Canvas, x: float, y: float, height: float = 5.2) -> float:
    """ISO 21920-1 (formerly ISO 1302) surface texture symbol 'material removal required', its tip
    at (x, y) on the left; the long leg's extension line covers the text written after it. Returns
    the width up to the long leg's top."""
    t = math.tan(math.radians(30.0))
    short, long_ = height * 0.55, height
    tip = (x + short * t, y)
    left = (tip[0] - short * t, y + short)
    top = (tip[0] + long_ * t, y + long_)
    canvas.polyline([left, tip, top], THIN)
    canvas.line(left[0], left[1], tip[0] + short * t, y + short, THIN)  # bar: material removal required
    canvas.line(top[0], top[1], top[0] + 2.5 * height, top[1], THIN)
    return top[0] - x


def draw_projection_symbol(canvas: Canvas, cx: float, cy: float, projection: str) -> None:
    """ISO 5456-2 projection symbol (a truncated cone and its end view), about 12 x 5 mm."""
    d1, d2, length, gap = 5.0, 2.5, 5.0, 1.6
    total = length + gap + d1
    left = cx - total / 2.0
    if projection == "third_angle":
        circle_x, cone_x = left + d1 / 2.0, left + d1 + gap
    else:  # first angle: the end view is on the right
        cone_x, circle_x = left, left + length + gap + d1 / 2.0
    canvas.polyline([(cone_x, cy - d2 / 2), (cone_x + length, cy - d1 / 2), (cone_x + length, cy + d1 / 2),
                     (cone_x, cy + d2 / 2)], THICK, closed=True)
    canvas.circle(circle_x, cy, d1 / 2.0, THICK)
    canvas.circle(circle_x, cy, d2 / 2.0, THICK)
    canvas.line(cone_x - 1.0, cy, cone_x + length + 1.0, cy, THIN, CHAIN_DASH)
    canvas.line(circle_x - d1 / 2 - 1.0, cy, circle_x + d1 / 2 + 1.0, cy, THIN, CHAIN_DASH)
    canvas.line(circle_x, cy - d1 / 2 - 1.0, circle_x, cy + d1 / 2 + 1.0, THIN, CHAIN_DASH)


def template_svg(width: float, height: float, projection: str = "first_angle",
                 fields: Optional[Dict[str, str]] = None, zones: bool = True, finish_symbol: bool = False) -> str:
    """The TechDraw page template: frame, zones and title block with editable fields."""
    canvas = Canvas(width, height)
    draw_sheet(canvas, fields or {}, projection, editable=True, zones=zones, finish_symbol=finish_symbol)
    return to_svg(canvas, title="OpenFillet drawing template", background=False, template=True)


# ----------------------------------------------------------------------
# dimensions, section lines and hatching (page coordinates)
# ----------------------------------------------------------------------

EXT_GAP = 1.0  # gap between the geometry and an extension line
EXT_OVER = 1.5  # extension lines run past the dimension line
TEXT_LIFT = 1.0  # baseline above the dimension line
LABEL_TO_LINE = TEXT_LIFT + 0.36 * TEXT  # label centre (TechDraw's X/Y) to dimension line


def draw_linear_dimension(canvas: Canvas, p1: Point, p2: Point, label: Point, text: TextLike,
                          kind: str = "x") -> Dict[str, Any]:
    """Linear dimension between p1 and p2. kind: 'x' (horizontal), 'y' (vertical) or 'aligned'.

    ``label`` is the centre of the text, as TechDraw stores it; the dimension line runs just below it.
    Returns the definition points a DXF DIMENSION entity needs.
    """
    if kind == "x":
        u = (1.0, 0.0)
    elif kind == "y":
        u = (0.0, 1.0)
    else:
        u = _unit((p2[0] - p1[0], p2[1] - p1[1]))
        if u[0] < -1e-9 or (abs(u[0]) <= 1e-9 and u[1] < 0):
            u = (-u[0], -u[1])  # keep the text readable
    # The text sits on the left of the direction u: above horizontal lines, left of vertical ones
    # (vertical text reads from the right, as ISO 129 asks).
    n = (-u[1], u[0])
    s1 = p1[0] * u[0] + p1[1] * u[1]
    s2 = p2[0] * u[0] + p2[1] * u[1]
    t_line = label[0] * n[0] + label[1] * n[1] - LABEL_TO_LINE

    def pt(s: float, t: float) -> Point:
        return (u[0] * s + n[0] * t, u[1] * s + n[1] * t)

    lo, hi = (s1, s2) if s1 <= s2 else (s2, s1)
    # extension lines from the geometry to just past the dimension line
    for p, s in ((p1, s1), (p2, s2)):
        tp = p[0] * n[0] + p[1] * n[1]
        if abs(tp - t_line) > EXT_GAP + 0.1:
            sign = 1.0 if t_line > tp else -1.0
            a, b = pt(s, tp + sign * EXT_GAP), pt(s, t_line + sign * EXT_OVER)
            canvas.line(a[0], a[1], b[0], b[1])
    s_text = label[0] * u[0] + label[1] * u[1]
    tw = label_width(text)
    line_lo, line_hi = min(lo, s_text - tw / 2.0), max(hi, s_text + tw / 2.0)
    inside = hi - lo >= 2 * ARROW_LENGTH + 1.0
    if not inside:  # too narrow: arrows outside, pointing in
        line_lo, line_hi = min(line_lo, lo - ARROW_LENGTH - 3.0), max(line_hi, hi + ARROW_LENGTH + 3.0)
    a, b = pt(line_lo, t_line), pt(line_hi, t_line)
    canvas.line(a[0], a[1], b[0], b[1])
    sign = 1.0 if inside else -1.0
    canvas.arrow(pt(lo, t_line), (-u[0] * sign, -u[1] * sign))
    canvas.arrow(pt(hi, t_line), (u[0] * sign, u[1] * sign))
    angle = math.degrees(math.atan2(u[1], u[0]))
    base = pt(s_text, t_line + TEXT_LIFT)
    draw_label(canvas, base[0], base[1], text, TEXT, "middle", angle)
    return {"dxf_type": 1 if kind == "aligned" else 0, "p1": p1, "p2": p2, "defpoint": pt(s2, t_line),
            "text_point": pt(s_text, t_line + TEXT_LIFT + 0.36 * TEXT), "angle": {"x": 0.0, "y": 90.0}.get(kind, angle)}


def draw_radial_dimension(canvas: Canvas, center: Point, radius: float, label: Point, text: TextLike,
                          kind: str = "radius") -> Dict[str, Any]:
    """Radius, diameter or leader (hole callout) to a circle.

    ``label`` is the centre of the text, as TechDraw stores it. The text sits on a shoulder line; the
    leader runs from the circle to the shoulder's near end.
    """
    tw = label_width(text)
    base_y = label[1] - 0.36 * TEXT
    shoulder_y = base_y - TEXT_LIFT
    right = label[0] >= center[0]
    near = (label[0] - tw / 2.0 - 1.0, shoulder_y) if right else (label[0] + tw / 2.0 + 1.0, shoulder_y)
    far_end = (label[0] + tw / 2.0, shoulder_y) if right else (label[0] - tw / 2.0, shoulder_y)
    u = _unit((near[0] - center[0], near[1] - center[1]))
    on = (center[0] + u[0] * radius, center[1] + u[1] * radius)
    if kind == "diameter":
        opposite = (center[0] - u[0] * radius, center[1] - u[1] * radius)
        canvas.line(opposite[0], opposite[1], near[0], near[1])
        canvas.arrow(opposite, (-u[0], -u[1]))
        canvas.arrow(on, u)
    elif kind == "radius":
        canvas.line(center[0], center[1], near[0], near[1])
        canvas.arrow(on, u)
    else:  # leader: the arrow touches the circle from outside
        canvas.line(on[0], on[1], near[0], near[1])
        canvas.arrow(on, (-u[0], -u[1]))
    canvas.line(near[0], near[1], far_end[0], far_end[1])
    draw_label(canvas, label[0], base_y, text, TEXT, "middle")
    opposite = (center[0] - u[0] * radius, center[1] - u[1] * radius)
    if kind == "radius":
        return {"dxf_type": 4, "defpoint": center, "p2": on, "text_point": label}
    return {"dxf_type": 3, "defpoint": opposite, "p2": on, "text_point": label}


def draw_angle_dimension(canvas: Canvas, vertex: Point, d1: Point, d2: Point, label: Point,
                         text: TextLike) -> Dict[str, Any]:
    """Angle between rays d1 and d2 from ``vertex``; the arc passes through ``label``."""
    r = max(math.hypot(label[0] - vertex[0], label[1] - vertex[1]), 4.0)
    a1 = math.degrees(math.atan2(d1[1], d1[0]))
    a2 = math.degrees(math.atan2(d2[1], d2[0]))
    sweep = (a2 - a1) % 360.0
    if sweep > 180.0:
        a1, sweep = a2, 360.0 - sweep
    canvas.arc(vertex[0], vertex[1], r, a1, sweep)
    for ang, sign in ((a1, -1.0), (a1 + sweep, 1.0)):
        t = math.radians(ang)
        tip = (vertex[0] + r * math.cos(t), vertex[1] + r * math.sin(t))
        canvas.arrow(tip, (-math.sin(t) * sign, math.cos(t) * sign))
    mid = math.radians(a1 + sweep / 2.0)
    c, s = math.cos(mid), math.sin(mid)
    tw = label_width(text)
    # put the text just outside the arc, on the bisector
    pos = (vertex[0] + (r + 1.5) * c + (tw / 2.0) * (1 if c > 0.2 else (-1 if c < -0.2 else 0)),
           vertex[1] + (r + 1.5) * s + (0.0 if s >= -0.2 else -TEXT))
    draw_label(canvas, pos[0], pos[1], text, TEXT, "middle")
    u1, u2 = _unit(d1), _unit(d2)
    return {"dxf_type": 2, "p1": vertex, "p2": (vertex[0] + u1[0] * r, vertex[1] + u1[1] * r), "p3": vertex,
            "defpoint": (vertex[0] + u2[0] * r, vertex[1] + u2[1] * r),
            "arc_point": (vertex[0] + r * c, vertex[1] + r * s), "text_point": pos}


def draw_section_line(canvas: Canvas, a: Point, b: Point, view_dir: Point, symbol: str) -> None:
    """Cutting-plane line from a to b with arrows in the viewing direction and the section letter."""
    canvas.line(a[0], a[1], b[0], b[1], THIN, CHAIN_DASH)
    u = _unit((b[0] - a[0], b[1] - a[1]))
    v = _unit(view_dir)
    for end, sign in ((a, 1.0), (b, -1.0)):
        inner = (end[0] + sign * u[0] * 5.0, end[1] + sign * u[1] * 5.0)
        canvas.line(end[0], end[1], inner[0], inner[1], 0.7)
        tip = (end[0] + v[0] * 7.0, end[1] + v[1] * 7.0)
        canvas.line(end[0], end[1], tip[0], tip[1], THIN)
        canvas.arrow(tip, v, 3.0, 1.0)
        # the letter goes beyond the arrow tip, vertically centred on it
        canvas.text(tip[0] + v[0] * (2.0 + 0.3 * text_width(symbol, 5.0) + abs(v[1]) * 1.0),
                    tip[1] + v[1] * 3.5 - 0.36 * 5.0, symbol, 5.0, "middle")


def hatch(canvas: Canvas, polygons: Sequence[Sequence[Point]], spacing: float = 2.5, angle: float = 45.0) -> int:
    """Hatch the area inside ``polygons`` (even-odd rule) with thin parallel lines. Returns the line count."""
    polys = [list(p) for p in polygons if len(p) >= 3]
    if not polys:
        return 0
    ca, sa = math.cos(math.radians(angle)), math.sin(math.radians(angle))

    def rot(p: Point) -> Point:  # into hatch coordinates: hatch lines are horizontal there
        return (p[0] * ca + p[1] * sa, -p[0] * sa + p[1] * ca)

    def back(u: float, v: float) -> Point:
        return (u * ca - v * sa, u * sa + v * ca)

    rpolys = [[rot(p) for p in poly] for poly in polys]
    vs = [p[1] for poly in rpolys for p in poly]
    count = 0
    v = math.floor(min(vs) / spacing) * spacing + spacing / 2.0
    while v < max(vs):
        xs = []
        for poly in rpolys:
            for i in range(len(poly)):
                (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % len(poly)]
                if (y1 <= v < y2) or (y2 <= v < y1):
                    xs.append(x1 + (v - y1) * (x2 - x1) / (y2 - y1))
        xs.sort()
        for i in range(0, len(xs) - 1, 2):
            if xs[i + 1] - xs[i] > 1e-6:
                p, q = back(xs[i], v), back(xs[i + 1], v)
                canvas.line(p[0], p[1], q[0], q[1], THIN)
                count += 1
        v += spacing
    return count


# ----------------------------------------------------------------------
# layout
# ----------------------------------------------------------------------

# (column, row) of each orthographic view relative to the front view
GROUP_SLOTS = {
    "first_angle": {"front": (0, 0), "top": (0, -1), "bottom": (0, 1), "right": (-1, 0), "left": (1, 0),
                    "back": (2, 0)},
    "third_angle": {"front": (0, 0), "top": (0, 1), "bottom": (0, -1), "right": (1, 0), "left": (-1, 0),
                    "back": (2, 0)},
}
VIEW_GAP = 4.0  # minimum free space between the margins of two views
DEFAULT_MARGIN = 10.0


def _margin(margins: Dict[str, Sequence[float]], key: str) -> Tuple[float, float, float, float]:
    m = margins.get(key)
    if m is None:
        return (DEFAULT_MARGIN,) * 4  # type: ignore[return-value]
    return (float(m[0]), float(m[1]), float(m[2]), float(m[3]))


def group_offsets(sizes: Dict[str, Tuple[float, float]], margins: Dict[str, Sequence[float]], projection: str,
                  gap: float = VIEW_GAP) -> Tuple[Dict[str, Point], Rect]:
    """Centres of the orthographic views relative to the front view, and the group's bounding box.

    ``sizes`` are the views' sizes on the sheet (already scaled); ``margins`` (left, right, bottom, top)
    reserve room around each view for dimensions and labels.
    """
    slots = GROUP_SLOTS[projection]
    roles = [r for r in sizes if r in slots]
    m = {r: _margin(margins, r) for r in roles}

    def ext(r: str) -> Tuple[float, float, float, float]:  # left, right, down, up extents from the centre
        w, h = sizes[r]
        return (w / 2 + m[r][0], w / 2 + m[r][1], h / 2 + m[r][2], h / 2 + m[r][3])

    col0 = [r for r in roles if slots[r][0] == 0]
    row0 = [r for r in roles if slots[r][1] == 0]
    left0 = max([ext(r)[0] for r in col0] or [0.0])
    right0 = max([ext(r)[1] for r in col0] or [0.0])
    down0 = max([ext(r)[2] for r in row0] or [0.0])
    up0 = max([ext(r)[3] for r in row0] or [0.0])
    pos: Dict[str, Point] = {}
    if "front" in roles:
        pos["front"] = (0.0, 0.0)
    for r in roles:
        col, row = slots[r]
        if col == 0 and row == 1:
            pos[r] = (0.0, up0 + gap + ext(r)[2])
        elif col == 0 and row == -1:
            pos[r] = (0.0, -(down0 + gap + ext(r)[3]))
        elif col == 1:
            pos[r] = (right0 + gap + ext(r)[0], 0.0)
        elif col == -1:
            pos[r] = (-(left0 + gap + ext(r)[1]), 0.0)
    for r in roles:
        if slots[r][0] == 2:  # the back view goes right of everything in the middle row
            right = right0
            for o in roles:
                if slots[o][0] == 1:
                    right = pos[o][0] + ext(o)[1]
            pos[r] = (right + gap + ext(r)[0], 0.0)
    box: Optional[Rect] = None
    for r in roles:
        e = ext(r)
        rr = Rect(pos[r][0] - e[0], pos[r][1] - e[2], pos[r][0] + e[1], pos[r][1] + e[3])
        box = rr if box is None else box.union(rr)
    return pos, box or Rect(0, 0, 0, 0)


def _pack(area: Rect, blocked: List[Rect], sizes: List[Tuple[float, float]], gap: float) -> Optional[List[Rect]]:
    """Place rectangles one by one at the highest, then leftmost, free spot (or None if one does not fit)."""
    placed: List[Rect] = []
    for w, h in sizes:
        obstacles = blocked + placed
        xs = sorted({area.x0} | {o.x1 + gap for o in obstacles})
        ys = sorted({area.y1} | {o.y0 - gap for o in obstacles}, reverse=True)
        found = None
        for yt in ys:
            for x in xs:
                r = Rect(x, yt - h, x + w, yt)
                if not r.inside(area):
                    continue
                if any(r.overlaps(o.expanded(gap - 1e-6)) for o in obstacles):
                    continue
                found = r
                break
            if found is not None:
                break
        if found is None:
            return None
        placed.append(found)
    return placed


def _centre(area: Rect, blocked: List[Rect], rects: List[Rect], gap: float) -> List[Rect]:
    """Move the whole arrangement towards the middle of the area as far as the title block allows."""
    if not rects:
        return rects
    u = rects[0]
    for r in rects[1:]:
        u = u.union(r)
    dx = area.center[0] - u.center[0]
    dy = area.center[1] - u.center[1]
    for fx, fy in ((1, 1), (1, 0), (0, 1)):
        for i in range(10, -1, -1):
            t = i / 10.0
            moved = [r.moved(dx * fx * t, dy * fy * t) for r in rects]
            if all(r.inside(area) for r in moved) and not any(
                    r.overlaps(b.expanded(gap - 1e-6)) for r in moved for b in blocked):
                if t > 0:
                    return moved
                break
    return rects


def layout_views(width: float, height: float, group: Dict[str, Tuple[float, float]],
                 extras: List[Tuple[str, float, float]], margins: Dict[str, Sequence[float]],
                 projection: str = "first_angle", scale: Optional[float] = None,
                 max_scale: Optional[float] = None, gap: float = VIEW_GAP, blocked: Sequence[Rect] = (),
                 view_scales: Optional[Callable[[str, float], float]] = None) -> Dict[str, Any]:
    """Choose a scale and place the views on the sheet.

    ``group`` maps orthographic roles (front, top, ...) to their model size (w, h) in mm; they are
    aligned around the front view by projection rules. ``extras`` are free views (iso, sections) as
    (key, w, h). With ``scale`` None the largest standard scale that fits is chosen (not above
    ``max_scale``, default :data:`AUTO_MAX_SCALE`). ``blocked`` are further areas to keep free (parts
    list, notes); ``view_scales(key, scale)`` gives an extra view its own scale (detail views).

    Returns {scale, fits, positions: {key: (x, y) centre on the sheet}, boxes: {key: Rect incl. margins},
    needed: (w, h) of the arrangement at the chosen scale, scales: {extra key: its scale}}.
    """
    area = frame_rect(width, height).expanded(-3.0)
    obstacles = [title_block_rect(width, height)] + list(blocked)
    if scale is not None:
        candidates = [scale]
    else:
        top = AUTO_MAX_SCALE if max_scale is None else max_scale
        candidates = [s for s in STANDARD_SCALES if s <= top + 1e-12] or [STANDARD_SCALES[-1]]
    result: Dict[str, Any] = {}
    for s in candidates:
        sizes = {r: (w * s, h * s) for r, (w, h) in group.items()}
        offsets, gbox = group_offsets(sizes, margins, projection, gap) if group else ({}, None)
        items: List[Tuple[str, float, float]] = []
        if gbox is not None:
            items.append(("__group__", gbox.w, gbox.h))
        scales: Dict[str, float] = {}
        for key, w, h in extras:
            ml, mr, mb, mt = _margin(margins, key)
            vs = scales[key] = view_scales(key, s) if view_scales is not None else s
            items.append((key, w * vs + ml + mr, h * vs + mb + mt))
        packed = _pack(area, obstacles, [(w, h) for _, w, h in items], gap)
        fits = packed is not None
        if packed is None:
            # best effort: everything at the top left, overlapping if need be
            packed = [Rect(area.x0, area.y1 - h, area.x0 + w, area.y1) for _, w, h in items]
        else:
            packed = _centre(area, obstacles, packed, gap)
        positions: Dict[str, Point] = {}
        boxes: Dict[str, Rect] = {}
        for (key, _w, _h), rect in zip(items, packed):
            if key == "__group__":
                assert gbox is not None
                fx, fy = rect.x0 - gbox.x0, rect.y0 - gbox.y0  # sheet position of the front view centre
                for role, (ox, oy) in offsets.items():
                    positions[role] = (fx + ox, fy + oy)
                    w, h = sizes[role]
                    ml, mr, mb, mt = _margin(margins, role)
                    boxes[role] = Rect(fx + ox - w / 2 - ml, fy + oy - h / 2 - mb, fx + ox + w / 2 + mr,
                                       fy + oy + h / 2 + mt)
            else:
                ml, mr, mb, mt = _margin(margins, key)
                positions[key] = (rect.x0 + ml + (rect.w - ml - mr) / 2.0, rect.y0 + mb + (rect.h - mb - mt) / 2.0)
                boxes[key] = rect
        needed = (sum(w for _, w, _h in items), max([h for _, _w, h in items] or [0.0]))
        result = {"scale": s, "fits": fits, "positions": positions, "boxes": boxes, "needed": needed,
                  "scales": scales}
        if fits:
            return result
    return result


# ----------------------------------------------------------------------
# writers
# ----------------------------------------------------------------------

def _n(v: float) -> str:
    text = "%.3f" % v
    text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _xml(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def canvas_items(canvas: Canvas, keep_fields: bool = False) -> Iterable[Dict[str, Any]]:
    """The canvas items, with title-block fields drawn as plain text unless ``keep_fields``."""
    for it in canvas.items:
        if it["kind"] == "field" and not keep_fields:
            sub = Canvas(canvas.width, canvas.height)
            sub.layer = it.get("layer", "0")
            sub.text(it["x"], it["y"], it["text"], it["size"], max_width=it["max_width"])
            for sub_item in sub.items:
                yield sub_item
        else:
            yield it


SVG_FONT = "Helvetica, Arial, 'Liberation Sans', 'DejaVu Sans', sans-serif"
FREECAD_NS = "http://www.freecad.org/wiki/index.php?title=Svg_Namespace"


def to_svg(canvas: Canvas, title: str = "", background: bool = True, template: bool = False) -> str:
    """SVG of the canvas (Y flipped to SVG's downward axis), sized in mm."""
    w, h = canvas.width, canvas.height
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<svg xmlns="http://www.w3.org/2000/svg"%s version="1.1" width="%smm" height="%smm" viewBox="0 0 %s %s">'
           % (' xmlns:freecad="%s"' % FREECAD_NS if template else "", _n(w), _n(h), _n(w), _n(h))]
    if title:
        out.append("<title>%s</title>" % _xml(title))
    if background:
        out.append('<rect x="0" y="0" width="%s" height="%s" fill="#ffffff"/>' % (_n(w), _n(h)))
    out.append('<g fill="none" stroke="#000000" stroke-linecap="round" stroke-linejoin="round">')
    for it in canvas_items(canvas, keep_fields=template):
        kind = it["kind"]
        if kind == "path":
            d = []
            for seg in it["segs"]:
                op = seg[0]
                if op == "Z":
                    d.append("Z")
                else:
                    coords = seg[1:]
                    d.append(op + " ".join("%s %s" % (_n(coords[i]), _n(h - coords[i + 1]))
                                           for i in range(0, len(coords), 2)))
            attrs = ' stroke-width="%s"' % _n(it["width"])
            if it["dash"]:
                attrs += ' stroke-dasharray="%s"' % ",".join(_n(x) for x in it["dash"])
            if it["fill"]:
                attrs += ' fill="#000000"'
            out.append('<path d="%s"%s/>' % (" ".join(d), attrs))
        elif kind == "text":
            x, y = it["x"], h - it["y"]
            rot = ' transform="rotate(%s %s %s)"' % (_n(-it["angle"]), _n(x), _n(y)) if abs(it["angle"]) > 1e-9 else ""
            fit = ' textLength="%s" lengthAdjust="spacingAndGlyphs"' % _n(it["length"]) if it["length"] > 0 else ""
            out.append('<text xml:space="preserve" x="%s" y="%s" font-size="%s" font-family="%s" fill="#000000" '
                       'stroke="none"%s%s>%s</text>'
                       % (_n(x), _n(y), _n(it["size"]), SVG_FONT, fit, rot, _xml(it["text"])))
        elif kind == "field":
            out.append('<text freecad:editable="%s" x="%s" y="%s" font-size="%s" font-family="%s" fill="#000000" '
                       'stroke="none"><tspan>%s</tspan></text>'
                       % (it["name"], _n(it["x"]), _n(h - it["y"]), _n(it["size"]), SVG_FONT, _xml(it["text"])))
    out.append("</g>")
    out.append("</svg>")
    return "\n".join(out) + "\n"


def _pdf_string(text: str) -> bytes:
    data = text.encode("cp1252", "replace")
    return b"(" + data.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def _pdf_info_string(text: str) -> bytes:
    return b"<FEFF" + text.encode("utf-16-be").hex().upper().encode("ascii") + b">"


def to_pdf(canvas: Canvas, title: str = "", producer: str = "OpenFillet") -> bytes:
    """A one-page PDF of the canvas: vector lines, curves and Helvetica text."""
    return to_pdf_pages([canvas], title, producer)


def _pdf_content(canvas: Canvas) -> bytes:
    k = 72.0 / 25.4
    ops: List[str] = ["q %.6f 0 0 %.6f 0 0 cm 1 J 1 j 0 G 0 g" % (k, k)]
    for item in canvas_items(canvas):
        if item["kind"] == "path":
            ops.append("%s w %s" % (_n(item["width"]), "[%s] 0 d" % " ".join(_n(x) for x in item["dash"])
                                    if item["dash"] else "[] 0 d"))
            parts = []
            for seg in item["segs"]:
                op = seg[0]
                if op == "M":
                    parts.append("%s %s m" % (_n(seg[1]), _n(seg[2])))
                elif op == "L":
                    parts.append("%s %s l" % (_n(seg[1]), _n(seg[2])))
                elif op == "C":
                    parts.append("%s c" % " ".join(_n(x) for x in seg[1:]))
                else:
                    parts.append("h")
            parts.append("f" if item["fill"] else "S")
            ops.append(" ".join(parts))
        elif item["kind"] == "text":
            a = math.radians(item["angle"])
            ca, sa = math.cos(a), math.sin(a)
            ops.append("BT /F1 %s Tf %s %s %s %s %s %s Tm %s Tj ET" % (
                _n(item["size"]), _n(ca), _n(sa), _n(-sa), _n(ca), _n(item["x"]), _n(item["y"]),
                _pdf_string(item["text"]).decode("latin-1")))
    ops.append("Q")
    return zlib.compress("\n".join(ops).encode("latin-1"))


def to_pdf_pages(canvases: Sequence[Canvas], title: str = "", producer: str = "OpenFillet") -> bytes:
    """A PDF with one page per canvas (each page its own size)."""
    k = 72.0 / 25.4
    n = len(canvases)
    # 1 catalog, 2 pages, 3 font, 4 info, then a page and its content per canvas
    kids = " ".join("%d 0 R" % (5 + 2 * i) for i in range(n))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        ("<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, n)).encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Producer " + _pdf_info_string(producer) + b" /Title " + _pdf_info_string(title or "Drawing") + b" >>",
    ]
    for i, canvas in enumerate(canvases):
        content = _pdf_content(canvas)
        wpt, hpt = canvas.width * k, canvas.height * k
        objects.append(("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %s %s] /Resources << /Font << /F1 3 0 R >> >> "
                        "/Contents %d 0 R >>" % (_n(wpt), _n(hpt), 6 + 2 * i)).encode("ascii"))
        objects.append(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(content) + content + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R /Info 4 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, xref)
    return bytes(out)


def polygon_area(pts: Iterable[Point]) -> float:
    p = list(pts)
    return 0.5 * sum(p[i][0] * p[(i + 1) % len(p)][1] - p[(i + 1) % len(p)][0] * p[i][1] for i in range(len(p)))
