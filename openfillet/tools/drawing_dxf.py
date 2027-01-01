"""A drawing sheet as DXF: the :class:`drawing_sheet.Canvas` the PDF and SVG writers draw, written as
DXF R12 (AC1009) with layers, line types, text and dimension entities. Standard library only.

* Layers: BORDER (frame, centring marks, zones), TITLE (title block), VISIBLE, HIDDEN (line type
  HIDDEN), CENTER (centre lines and marks, line type CENTER), DIMENSIONS, HATCH, ANNOTATION
  (section lines, detail circles, captions, balloons), GDT (datums, feature control frames), SURFACE
  (surface texture symbols), PARTS_LIST and NOTES.
* Circles and arcs are true CIRCLE and ARC entities, straight paths LINE or POLYLINE, other curves
  polylines; filled arrowheads are SOLIDs and dots filled polylines (donuts).
* Each dimension is a DIMENSION entity whose graphics (lines, arrowheads, text) are in its own
  anonymous block, as CAD programs write them: readers that understand dimensions show them as
  drawn, readers that do not can still explode the block.
* Text is a TEXT entity. Its height is the capital height (as in ISO 3098 and CAD programs): the
  sheet's font size times :data:`CAP_HEIGHT`, so text is as large as in the PDF/SVG. Texts drawn
  centred keep their centre as the alignment point, so they stay centred in any reader's font. The file is encoded in
  Windows-1252 (``$DWGCODEPAGE`` ANSI_1252); Ø, ± and ° are written as the %%c, %%p and %%d codes
  that every reader understands, other characters as \\U+XXXX.

Coordinates are sheet millimetres, Y up (``$INSUNITS`` = 4).
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import drawing_sheet as sheet
from .drawing_sheet import Canvas, Point

CAP_HEIGHT = 0.716  # capital height of Arial / Helvetica per em: DXF text heights are capital heights

# name: (ACI colour, line type)
LAYERS: Dict[str, Tuple[int, str]] = {
    "0": (7, "CONTINUOUS"),
    "BORDER": (7, "CONTINUOUS"),
    "TITLE": (7, "CONTINUOUS"),
    "VISIBLE": (7, "CONTINUOUS"),
    "HIDDEN": (8, "HIDDEN"),
    "CENTER": (1, "CENTER"),
    "DIMENSIONS": (5, "CONTINUOUS"),
    "HATCH": (8, "CONTINUOUS"),
    "ANNOTATION": (7, "CONTINUOUS"),
    "GDT": (6, "CONTINUOUS"),
    "SURFACE": (3, "CONTINUOUS"),
    "PARTS_LIST": (7, "CONTINUOUS"),
    "NOTES": (7, "CONTINUOUS"),
    "SHEET_TABLES": (7, "CONTINUOUS"),
}
# name: (description, pattern: dash > 0, gap < 0, in mm)
LINETYPES: Dict[str, Tuple[str, List[float]]] = {
    "CONTINUOUS": ("Solid line", []),
    "HIDDEN": ("Hidden __ __ __ __", [sheet.HIDDEN_DASH[0], -sheet.HIDDEN_DASH[1]]),
    "CENTER": ("Center ____ _ ____ _", [sheet.CHAIN_DASH[0], -sheet.CHAIN_DASH[1], sheet.CHAIN_DASH[2],
                                         -sheet.CHAIN_DASH[3]]),
    "DASHED": ("Dashed __ __ __", [3.0, -1.5]),
}
# DXF dimension types (group 70)
DIM_ROTATED, DIM_ALIGNED, DIM_ANGULAR, DIM_DIAMETER, DIM_RADIUS = 0, 1, 2, 3, 4
_DIM_FLAGS = 32 | 128  # block used by this dimension only; text at a user position
_CONTROL = {"Ø": "%%c", "ø": "%%c", "±": "%%p", "°": "%%d"}


def _num(v: float) -> str:
    s = ("%.6f" % v).rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def dxf_text(text: str) -> str:
    """Text for a DXF R12 string: control codes for Ø ± °, \\U+XXXX for what Windows-1252 lacks."""
    out = []
    for ch in sheet.normalize_text(text):
        if ch in _CONTROL:
            out.append(_CONTROL[ch])
            continue
        try:
            ch.encode("cp1252")
            out.append(ch)
        except UnicodeEncodeError:
            out.append("\\U+%04X" % ord(ch))
    return "".join(out).replace("\n", " ")


def linetype_of(dash: Optional[Sequence[float]]) -> Optional[str]:
    if not dash:
        return None
    if tuple(dash) == tuple(sheet.HIDDEN_DASH):
        return "HIDDEN"
    if tuple(dash) == tuple(sheet.CHAIN_DASH):
        return "CENTER"
    return "DASHED"


def _flatten(segs: Sequence[Tuple[Any, ...]]) -> List[Tuple[List[Point], bool]]:
    """Subpaths of a canvas path as point lists (Bezier curves sampled), with their closed flags."""
    out: List[Tuple[List[Point], bool]] = []
    pts: List[Point] = []
    closed = False
    cur: Point = (0.0, 0.0)
    for seg in segs:
        op = seg[0]
        if op == "M":
            if len(pts) > 1:
                out.append((pts, closed))
            cur = (seg[1], seg[2])
            pts, closed = [cur], False
        elif op == "L":
            cur = (seg[1], seg[2])
            pts.append(cur)
        elif op == "C":
            p0, p1, p2, p3 = cur, (seg[1], seg[2]), (seg[3], seg[4]), (seg[5], seg[6])
            chord = math.hypot(p3[0] - p0[0], p3[1] - p0[1]) + math.hypot(p1[0] - p0[0], p1[1] - p0[1])
            n = max(2, min(32, int(chord / 1.5) + 2))
            for k in range(1, n + 1):
                t = k / float(n)
                a, b, c, d = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
                pts.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
            cur = p3
        elif op == "Z":
            closed = True
    if len(pts) > 1:
        out.append((pts, closed))
    return out


class _Writer:
    def __init__(self) -> None:
        self.out: List[str] = []

    def tag(self, code: int, value: Any) -> None:
        self.out.append("%3d\n%s\n" % (code, value))

    def point(self, p: Point, base: int = 10) -> None:
        self.tag(base, _num(p[0]))
        self.tag(base + 10, _num(p[1]))
        self.tag(base + 20, "0")

    def start(self, kind: str, layer: str, linetype: Optional[str] = None) -> None:
        self.tag(0, kind)
        self.tag(8, layer)
        if linetype:
            self.tag(6, linetype)

    # -- entities ---------------------------------------------------------------
    def item(self, it: Dict[str, Any], layer: str) -> Dict[str, int]:
        """Write one canvas item; returns the entity counts it produced."""
        counts: Dict[str, int] = {}

        def count(kind: str, n: int = 1) -> None:
            counts[kind] = counts.get(kind, 0) + n

        if it["kind"] == "text":
            self.text(it, layer)
            count("TEXT")
            return counts
        if it["kind"] != "path":
            return counts
        lt = linetype_of(it.get("dash"))
        if lt == LAYERS.get(layer, (7, "CONTINUOUS"))[1]:
            lt = None  # BYLAYER
        arc = it.get("arc")
        if arc is not None:
            cx, cy, r, a0, sweep = arc
            if it.get("fill"):  # a dot: a closed polyline of two half circles with width r (a "donut")
                self.start("POLYLINE", layer)
                self.tag(66, 1)
                self.point((0.0, 0.0))
                self.tag(70, 1)
                self.tag(40, _num(r))
                self.tag(41, _num(r))
                for x, b in ((cx - r / 2.0, 1.0), (cx + r / 2.0, 1.0)):
                    self.start("VERTEX", layer)
                    self.point((x, cy))
                    self.tag(42, _num(b))
                self.start("SEQEND", layer)
                count("POLYLINE")
                return counts
            if abs(sweep) >= 360.0 - 1e-6:
                self.start("CIRCLE", layer, lt)
                self.point((cx, cy))
                self.tag(40, _num(r))
                count("CIRCLE")
                return counts
            start, end = (a0, a0 + sweep) if sweep > 0 else (a0 + sweep, a0)
            self.start("ARC", layer, lt)
            self.point((cx, cy))
            self.tag(40, _num(r))
            self.tag(50, _num(start % 360.0))
            self.tag(51, _num(end % 360.0))
            count("ARC")
            return counts
        for pts, closed in _flatten(it["segs"]):
            if it.get("fill"):
                ring = pts[:-1] if closed and len(pts) > 3 and pts[0] == pts[-1] else pts
                for k in range(1, len(ring) - 1):  # fan of triangles (arrowheads are triangles already)
                    self.start("SOLID", layer)
                    for code, p in zip((10, 11, 12, 13), (ring[0], ring[k], ring[k + 1], ring[k + 1])):
                        self.point(p, code)
                    count("SOLID")
                continue
            if len(pts) == 2 and not closed:
                self.start("LINE", layer, lt)
                self.point(pts[0])
                self.point(pts[1], 11)
                count("LINE")
                continue
            if closed and len(pts) > 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-9:
                pts = pts[:-1]
            self.start("POLYLINE", layer, lt)
            self.tag(66, 1)
            self.point((0.0, 0.0))
            self.tag(70, 1 if closed else 0)
            for p in pts:
                self.start("VERTEX", layer)
                self.point(p)
            self.start("SEQEND", layer)
            count("POLYLINE")
        return counts

    def text(self, it: Dict[str, Any], layer: str) -> None:
        align = it.get("align", "start")
        self.start("TEXT", layer)
        self.point((it["x"], it["y"]))
        self.tag(40, _num(it["size"] * CAP_HEIGHT))
        self.tag(1, dxf_text(it["text"]))
        if abs(it.get("angle", 0.0)) > 1e-9:
            self.tag(50, _num(it["angle"] % 360.0))
        self.tag(7, "STANDARD")
        if align in ("middle", "end"):
            self.tag(72, 1 if align == "middle" else 2)
            self.point((it.get("ax", it["x"]), it.get("ay", it["y"])), 11)


def _dimension(w: _Writer, info: Dict[str, Any], block: str, layer: str) -> None:
    w.start("DIMENSION", layer)
    w.tag(2, block)
    w.tag(3, "STANDARD")
    kind = info.get("dxf_type", DIM_ROTATED)
    w.point(info.get("defpoint", (0.0, 0.0)))
    w.point(info.get("text_point", info.get("defpoint", (0.0, 0.0))), 11)
    w.tag(70, kind | _DIM_FLAGS)
    w.tag(1, dxf_text(str(info.get("text", ""))))
    if kind in (DIM_ROTATED, DIM_ALIGNED):
        w.point(info["p1"], 13)
        w.point(info["p2"], 14)
        if kind == DIM_ROTATED:
            w.tag(50, _num(info.get("angle", 0.0)))
    elif kind in (DIM_DIAMETER, DIM_RADIUS):
        w.point(info["p2"], 15)
        w.tag(40, "0")
    elif kind == DIM_ANGULAR:
        w.point(info["p1"], 13)
        w.point(info["p2"], 14)
        w.point(info["p3"], 15)
        w.point(info["arc_point"], 16)


def to_dxf(canvas: Canvas, title: str = "") -> Tuple[bytes, Dict[str, int]]:
    """DXF R12 bytes of the canvas, and the entity counts of its ENTITIES section."""
    items = list(sheet.canvas_items(canvas))
    groups: Dict[int, List[Dict[str, Any]]] = {}
    loose: List[Dict[str, Any]] = []
    for it in items:
        g = it.get("group")
        if g is not None and canvas.groups[g].get("type") == "dimension":
            groups.setdefault(g, []).append(it)
        else:
            loose.append(it)
    used_layers = {it.get("layer", "0") for it in items} | {"0"}
    layers = dict(LAYERS)
    for name in used_layers:
        layers.setdefault(name, (7, "CONTINUOUS"))

    w = _Writer()
    if title:
        w.tag(999, dxf_text(title))
    w.tag(999, "OpenFillet drawing sheet, mm")
    w.tag(0, "SECTION")
    w.tag(2, "HEADER")
    for name, code, value in (("$ACADVER", 1, "AC1009"), ("$DWGCODEPAGE", 3, "ANSI_1252")):
        w.tag(9, name)
        w.tag(code, value)
    for name, p in (("$INSBASE", (0.0, 0.0)), ("$EXTMIN", (0.0, 0.0)), ("$EXTMAX", (canvas.width, canvas.height))):
        w.tag(9, name)
        w.point(p)
    for name, p in (("$LIMMIN", (0.0, 0.0)), ("$LIMMAX", (canvas.width, canvas.height))):
        w.tag(9, name)
        w.tag(10, _num(p[0]))
        w.tag(20, _num(p[1]))
    for name, code, value in (("$INSUNITS", 70, 4), ("$MEASUREMENT", 70, 1), ("$LTSCALE", 40, 1),
                              ("$PSLTSCALE", 70, 0), ("$TEXTSTYLE", 7, "STANDARD"), ("$CLAYER", 8, "0"),
                              ("$DIMSTYLE", 2, "STANDARD"), ("$DIMTXT", 40, sheet.TEXT * CAP_HEIGHT),
                              ("$DIMASZ", 40, sheet.ARROW_LENGTH), ("$DIMEXO", 40, sheet.EXT_GAP),
                              ("$DIMEXE", 40, sheet.EXT_OVER), ("$DIMGAP", 40, sheet.TEXT_LIFT)):
        w.tag(9, name)
        w.tag(code, value if isinstance(value, str) else _num(value))
    w.tag(0, "ENDSEC")

    # tables
    w.tag(0, "SECTION")
    w.tag(2, "TABLES")
    w.tag(0, "TABLE")
    w.tag(2, "VPORT")
    w.tag(70, 1)
    w.tag(0, "VPORT")
    w.tag(2, "*ACTIVE")
    w.tag(70, 0)
    w.tag(10, "0")
    w.tag(20, "0")
    w.tag(11, "1")
    w.tag(21, "1")
    w.tag(12, _num(canvas.width / 2.0))
    w.tag(22, _num(canvas.height / 2.0))
    w.tag(40, _num(canvas.height * 1.05))
    w.tag(41, _num(canvas.width / canvas.height))
    w.tag(0, "ENDTAB")
    w.tag(0, "TABLE")
    w.tag(2, "LTYPE")
    w.tag(70, len(LINETYPES))
    for name, (desc, pattern) in LINETYPES.items():
        w.tag(0, "LTYPE")
        w.tag(2, name)
        w.tag(70, 0)
        w.tag(3, desc)
        w.tag(72, 65)
        w.tag(73, len(pattern))
        w.tag(40, _num(sum(abs(x) for x in pattern)))
        for x in pattern:
            w.tag(49, _num(x))
    w.tag(0, "ENDTAB")
    w.tag(0, "TABLE")
    w.tag(2, "LAYER")
    w.tag(70, len(layers))
    for name, (color, ltype) in layers.items():
        w.tag(0, "LAYER")
        w.tag(2, name)
        w.tag(70, 0)
        w.tag(62, color)
        w.tag(6, ltype)
    w.tag(0, "ENDTAB")
    w.tag(0, "TABLE")
    w.tag(2, "STYLE")
    w.tag(70, 1)
    w.tag(0, "STYLE")
    w.tag(2, "STANDARD")
    w.tag(70, 0)
    w.tag(40, "0")
    w.tag(41, "1")
    w.tag(50, "0")
    w.tag(71, 0)
    w.tag(42, _num(sheet.TEXT * CAP_HEIGHT))
    w.tag(3, "arial.ttf")
    w.tag(4, "")
    w.tag(0, "ENDTAB")
    w.tag(0, "TABLE")
    w.tag(2, "APPID")
    w.tag(70, 1)
    w.tag(0, "APPID")
    w.tag(2, "ACAD")
    w.tag(70, 0)
    w.tag(0, "ENDTAB")
    w.tag(0, "TABLE")
    w.tag(2, "DIMSTYLE")
    w.tag(70, 1)
    w.tag(0, "DIMSTYLE")
    w.tag(2, "STANDARD")
    w.tag(70, 0)
    for code, value in ((40, 1.0), (41, sheet.ARROW_LENGTH), (42, sheet.EXT_GAP), (44, sheet.EXT_OVER),
                        (140, sheet.TEXT * CAP_HEIGHT), (147, sheet.TEXT_LIFT)):
        w.tag(code, _num(value))
    w.tag(0, "ENDTAB")
    w.tag(0, "ENDSEC")

    # blocks: one anonymous block per dimension
    names: Dict[int, str] = {}
    w.tag(0, "SECTION")
    w.tag(2, "BLOCKS")
    for n, (g, members) in enumerate(sorted(groups.items()), start=1):
        name = names[g] = "*D%d" % n
        w.tag(0, "BLOCK")
        w.tag(8, "0")
        w.tag(2, name)
        w.tag(70, 1)
        w.point((0.0, 0.0))
        w.tag(3, name)
        w.tag(1, "")
        for it in members:
            w.item(it, "0")
        w.tag(0, "ENDBLK")
        w.tag(8, "0")
    w.tag(0, "ENDSEC")

    counts: Dict[str, int] = {}
    w.tag(0, "SECTION")
    w.tag(2, "ENTITIES")
    for it in loose:
        for k, v in w.item(it, it.get("layer", "0")).items():
            counts[k] = counts.get(k, 0) + v
    for g in sorted(groups):
        info = canvas.groups[g]
        layer = groups[g][0].get("layer", "DIMENSIONS")
        _dimension(w, info, names[g], layer)
        counts["DIMENSION"] = counts.get("DIMENSION", 0) + 1
    w.tag(0, "ENDSEC")
    w.tag(0, "EOF")
    return "".join(w.out).encode("cp1252", "replace"), counts
