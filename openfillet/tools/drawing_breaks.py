"""Broken views: long parts (shafts, extrusions, rails) drawn shortened, with break lines, while their
dimensions keep the true lengths (ISO 128-2 / ISO 129-1, ASME Y14.2).

OpenFillet removes one or more stretches of constant cross-section along an axis, moves the pieces
together leaving a small gap, and keeps the shortened solid in a hidden helper object that the page's
views project instead of the part. Each view that shows the axis lengthwise gets a break line at both
sides of every gap (a zigzag, or for a round bar or tube the conventional S-break of ASME Y14.2 and
ISO 128-2), and every linear dimension that spans a gap shows the true length.

The planning, the mapping from shortened to true coordinates and the break lines are pure Python.
``shortened_solid``, ``constant_section`` and ``auto_range`` need FreeCAD, which they import lazily.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import drawing_sheet as sheet
from .registry import ToolError

P2 = Tuple[float, float]
Vec = Tuple[float, float, float]

AXES = {"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)}
VIEW_PROP = "CopilotBreak"  # JSON on each view that shows the shortened part
GAP_FRACTION = 0.03  # the gap left between the pieces, of the shortened length
MIN_GAP = 1.0  # model mm
KEEP_FRACTION = 0.2  # of a constant stretch kept on each side of an automatic break
MIN_REMOVED = 0.2  # an automatic break removes at least this fraction of the length
OVERRUN = 2.0  # sheet mm: break lines reach past the outline
ZIG = 2.0  # sheet mm: half height of the zigzag
STYLES = ("auto", "zigzag", "s")
S_DEPTH = 0.25  # an S-break bulges this fraction of the bar's diameter along the axis
S_GAP = 0.8  # ... but at most this fraction of the gap, so the two ends never cross


# ----------------------------------------------------------------------
# planning and coordinates
# ----------------------------------------------------------------------

def plan_breaks(extent: Tuple[float, float], ranges: Sequence[Sequence[float]],
                gap: Optional[float] = None) -> Dict[str, Any]:
    """Check and order the stretches to remove along the axis (model coordinates within ``extent``).

    Returns the extent, the gap and, for each break, its true range [a, b], its start in shortened
    coordinates and how much longer the part really is past it ("extra")."""
    lo, hi = float(extent[0]), float(extent[1])
    length = hi - lo
    if length <= 0:
        raise ToolError("the part has no length along that axis")
    rs = []
    for r in ranges:
        if len(r) != 2:
            raise ToolError("each break is a [from, to] pair of coordinates along the axis")
        a, b = sorted((float(r[0]), float(r[1])))
        if b - a <= 1e-6:
            raise ToolError("a break from %s to %s removes nothing" % (sheet.fmt_num(a), sheet.fmt_num(b)))
        if a <= lo + 1e-6 or b >= hi - 1e-6:
            raise ToolError("a break must lie inside the part (%s to %s along the axis), with some of the part "
                            "left at both ends" % (sheet.fmt_num(lo), sheet.fmt_num(hi)))
        rs.append((a, b))
    if not rs:
        raise ToolError("give at least one break [from, to]")
    rs.sort()
    for (a1, b1), (a2, b2) in zip(rs, rs[1:]):
        if a2 <= b1 + 1e-6:
            raise ToolError("breaks %s-%s and %s-%s overlap or touch: make them one"
                            % tuple(sheet.fmt_num(x) for x in (a1, b1, a2, b2)))
    removed = sum(b - a for a, b in rs)
    if gap is None:
        gap = max(MIN_GAP, GAP_FRACTION * (length - removed))
    gap = float(gap)
    breaks = []
    shift = 0.0
    for a, b in rs:
        if b - a <= gap:
            raise ToolError("the break %s-%s is shorter than the gap it leaves (%s mm): break a longer stretch"
                            % (sheet.fmt_num(a), sheet.fmt_num(b), sheet.fmt_num(gap)))
        breaks.append({"a": a, "b": b, "start": a - shift, "extra": (b - a) - gap})
        shift += (b - a) - gap
    return {"extent": [lo, hi], "gap": gap, "breaks": breaks, "short_extent": [lo, hi - shift]}


def shifts(plan: Dict[str, Any]) -> List[Tuple[float, float, float]]:
    """(from, to, shift) of each piece of the part, true coordinates: the piece moves by -shift."""
    out = []
    lo = plan["extent"][0]
    shift = 0.0
    for br in plan["breaks"]:
        out.append((lo, br["a"], shift))
        shift += br["extra"]
        lo = br["b"]
    out.append((lo, plan["extent"][1], shift))
    return out


def to_true(u: float, breaks: Sequence[Dict[str, Any]], gap: float) -> float:
    """A shortened axis coordinate as the true one (inside a gap: proportionally)."""
    t = u
    for br in breaks:
        s = br["start"]
        if u >= s + gap:
            t += br["extra"]
        elif u > s:
            t += br["extra"] * (u - s) / gap
    return t


def view_info(plan: Dict[str, Any], axis: Sequence[float]) -> Dict[str, Any]:
    """What a view keeps about its break (JSON in the view's CopilotBreak property)."""
    return {"axis": [float(c) for c in axis], "gap": plan["gap"], "umin": plan["short_extent"][0],
            "breaks": [dict({"start": b["start"], "extra": b["extra"]},
                            **({"style": "s"} if b.get("style") == "s" else {})) for b in plan["breaks"]]}


def read_view_info(view: Any) -> Optional[Dict[str, Any]]:
    text = str(getattr(view, VIEW_PROP, "") or "")
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def axis_in_view(info: Dict[str, Any], x: Sequence[float], y: Sequence[float]) -> Optional[P2]:
    """The break axis as a view direction, if the view shows it lengthwise (else None)."""
    a = info["axis"]
    d = (sum(a[k] * x[k] for k in range(3)), sum(a[k] * y[k] for k in range(3)))
    return d if abs(math.hypot(*d) - 1.0) < 1e-6 else None


def view_offset(bounds: Sequence[float], a2: P2, umin: float) -> float:
    """c such that the shortened axis coordinate of a view point p is p.a2 - c: the part's lowest axis
    coordinate is where the view's outline is lowest along a2."""
    corners = [(bounds[0], bounds[2]), (bounds[0], bounds[3]), (bounds[1], bounds[2]), (bounds[1], bounds[3])]
    return min(p[0] * a2[0] + p[1] * a2[1] for p in corners) - umin


def true_measure(p1: P2, p2: P2, dtype: str, info: Dict[str, Any], a2: P2, c: float) -> Tuple[float, bool]:
    """(true value, whether it spans a break) of a linear dimension between view points p1 and p2."""
    u1 = p1[0] * a2[0] + p1[1] * a2[1] - c
    u2 = p2[0] * a2[0] + p2[1] * a2[1] - c
    du_short = u2 - u1
    du_true = to_true(u2, info["breaks"], info["gap"]) - to_true(u1, info["breaks"], info["gap"])
    spans = abs(du_true - du_short) > 1e-9
    d = (p2[0] - p1[0], p2[1] - p1[1])
    # the true difference vector: the component along the axis lengthened
    dt = (d[0] + a2[0] * (du_true - du_short), d[1] + a2[1] * (du_true - du_short))
    if dtype == "DistanceX":
        return abs(dt[0]), spans and abs(a2[0]) > 0.5
    if dtype == "DistanceY":
        return abs(dt[1]), spans and abs(a2[1]) > 0.5
    return math.hypot(*dt), spans


def gap_lines(info: Dict[str, Any], a2: P2, c: float) -> List[float]:
    """Shortened view coordinates along a2 of both ends of every gap (where the break lines go)."""
    out = []
    for br in info["breaks"]:
        out.extend([br["start"] + c, br["start"] + info["gap"] + c])
    return out


def gap_styles(info: Dict[str, Any]) -> List[Tuple[str, float]]:
    """(style, side) of every break line, in the order of :func:`gap_lines`: side +1 for the end of the
    piece before the gap (the gap lies ahead along the axis), -1 for the piece after it."""
    out: List[Tuple[str, float]] = []
    for br in info["breaks"]:
        style = br.get("style") or "zigzag"
        out.extend([(style, 1.0), (style, -1.0)])
    return out


def choose_style(requested: Optional[str], round_bar: bool) -> str:
    """The break line for a stretch: 'auto' takes the S-break for a round bar or tube, else the zigzag."""
    want = (requested or "auto").lower()
    if want not in STYLES:
        raise ToolError("style must be one of %s, got %r" % (", ".join(STYLES), requested))
    if want == "s" and not round_bar:
        raise ToolError("an S-break is for round bars and tubes; this stretch is not round, so use the zigzag "
                        "(style 'zigzag' or 'auto')")
    if want == "auto":
        return "s" if round_bar else "zigzag"
    return want


# ----------------------------------------------------------------------
# drawing
# ----------------------------------------------------------------------

def draw_break_line(canvas: sheet.Canvas, p: P2, q: P2, zig: float = ZIG, overrun: float = OVERRUN) -> None:
    """A thin break line from p to q (page mm) with one zigzag in the middle, reaching ``overrun``
    past both ends (ISO 128-2 line type 01.1 with zigzag)."""
    d = (q[0] - p[0], q[1] - p[1])
    n = math.hypot(*d)
    if n < 1e-9:
        return
    u = (d[0] / n, d[1] / n)
    w = (-u[1], u[0])
    a = (p[0] - u[0] * overrun, p[1] - u[1] * overrun)
    b = (q[0] + u[0] * overrun, q[1] + u[1] * overrun)
    m = ((p[0] + q[0]) / 2.0, (p[1] + q[1]) / 2.0)
    step = min(zig, 0.25 * (n + 2 * overrun))
    pts = [a,
           (m[0] - u[0] * step, m[1] - u[1] * step),
           (m[0] - u[0] * step / 2.0 + w[0] * zig, m[1] - u[1] * step / 2.0 + w[1] * zig),
           (m[0] + u[0] * step / 2.0 - w[0] * zig, m[1] + u[1] * step / 2.0 - w[1] * zig),
           (m[0] + u[0] * step, m[1] + u[1] * step),
           b]
    for s, t in zip(pts, pts[1:]):
        canvas.line(s[0], s[1], t[0], t[1], sheet.THIN)


def draw_s_break(canvas: sheet.Canvas, p: P2, q: P2, toward: P2, gap: float) -> None:
    """The conventional break of a round bar (ASME Y14.2, ISO 128-2) across the outline from p to q (page
    mm): an S whose half next to p bulges towards the gap (``toward``, a unit vector along the axis) and
    whose other half bulges back into the material, with a second, flatter curve closing the lobe on the
    first half. The far end of a gap is drawn from the other side of the outline, so the two bulges
    into the gap lie in opposite halves and never cross."""
    d = (q[0] - p[0], q[1] - p[1])
    n = math.hypot(*d)
    if n < 1e-9:
        return
    depth = min(S_DEPTH * n, S_GAP * gap)
    m = ((p[0] + q[0]) / 2.0, (p[1] + q[1]) / 2.0)

    def half(a: P2, b: P2, bulge: float, steps: int = 12) -> List[P2]:
        pts = []
        for i in range(steps + 1):
            t = i / float(steps)
            k = bulge * math.sin(math.pi * t)
            pts.append((a[0] + (b[0] - a[0]) * t + toward[0] * k, a[1] + (b[1] - a[1]) * t + toward[1] * k))
        return pts

    canvas.polyline(half(p, m, depth) + half(m, q, -depth)[1:], sheet.THIN)
    canvas.polyline(half(p, m, 0.35 * depth), sheet.THIN)


def round_section(ctx: Any, shape: Any, axis: Sequence[float], a: float, b: float) -> bool:
    """Whether the part between a and b is a round bar or a tube about one line along ``axis``: every face
    there (but the cut faces) a cylinder about that line."""
    piece = shape.common(_slab(ctx, shape, axis, a, b))
    if piece.isNull() or not piece.Solids:
        return False
    line = None
    for f in piece.Faces:
        kind = type(f.Surface).__name__
        if kind == "Plane":
            u0, u1, v0, v1 = f.ParameterRange
            nrm = f.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
            if abs(abs(nrm.x * axis[0] + nrm.y * axis[1] + nrm.z * axis[2]) - 1) < 1e-6:
                continue  # a cut face
            return False
        if kind != "Cylinder":
            return False
        ax, c = f.Surface.Axis, f.Surface.Center
        if abs(abs(ax.x * axis[0] + ax.y * axis[1] + ax.z * axis[2]) - 1) > 1e-6:
            return False
        along = c.x * axis[0] + c.y * axis[1] + c.z * axis[2]
        foot = (c.x - axis[0] * along, c.y - axis[1] * along, c.z - axis[2] * along)
        if line is None:
            line = foot
        elif math.dist(line, foot) > 1e-6:
            return False
    return line is not None


def local_span(points: Sequence[P2], a2: P2, at: float, tol: float) -> Optional[Tuple[float, float]]:
    """Across-axis extent of the outline points lying at axis position ``at`` (view mm): how far a break
    line there has to reach."""
    w = (-a2[1], a2[0])
    vals = [p[0] * w[0] + p[1] * w[1] for p in points if abs(p[0] * a2[0] + p[1] * a2[1] - at) <= tol]
    if not vals:
        return None
    return min(vals), max(vals)


def on_line(p: P2, q: P2, a2: P2, at: float, tol: float) -> bool:
    """Whether the segment p-q lies across the axis at axis position ``at`` (the straight end of a piece,
    which the break line replaces)."""
    return all(abs(x[0] * a2[0] + x[1] * a2[1] - at) <= tol for x in (p, q))


# ----------------------------------------------------------------------
# FreeCAD
# ----------------------------------------------------------------------

def axis_extent(shape: Any, axis: Sequence[float]) -> Tuple[float, float]:
    vals = [sum(float(c) * a for c, a in zip((v.Point.x, v.Point.y, v.Point.z), axis)) for v in shape.Vertexes]
    bb = shape.BoundBox
    corners = [(x, y, z) for x in (bb.XMin, bb.XMax) for y in (bb.YMin, bb.YMax) for z in (bb.ZMin, bb.ZMax)]
    if any(abs(a) > 1e-9 and abs(abs(a) - 1) > 1e-9 for a in axis):  # pragma: no cover - axes are X, Y or Z
        vals += [sum(c * a for c, a in zip(p, axis)) for p in corners]
    else:
        k = next(i for i, a in enumerate(axis) if abs(a) > 0.5)
        lo, hi = (bb.XMin, bb.YMin, bb.ZMin)[k], (bb.XMax, bb.YMax, bb.ZMax)[k]
        if axis[k] < 0:
            lo, hi = -hi, -lo
        vals += [lo, hi]
    return min(vals), max(vals)


def _slab(ctx: Any, shape: Any, axis: Sequence[float], a: float, b: float):
    import Part  # type: ignore

    bb = shape.BoundBox
    big = 2.0 * (bb.DiagonalLength + abs(bb.Center.x) + abs(bb.Center.y) + abs(bb.Center.z)) + 100.0
    k = next(i for i, x in enumerate(axis) if abs(x) > 0.5)
    lo = [-big, -big, -big]
    size = [2 * big, 2 * big, 2 * big]
    lo[k] = a if axis[k] > 0 else -b
    size[k] = b - a
    return Part.makeBox(size[0], size[1], size[2], ctx.App.Vector(*lo))


def constant_section(ctx: Any, shape: Any, axis: Sequence[float], a: float, b: float) -> Optional[str]:
    """None if the part is an extrusion along ``axis`` between a and b (every face there runs along the
    axis); else what is in the way."""
    piece = shape.common(_slab(ctx, shape, axis, a, b))
    if piece.isNull() or not piece.Solids:
        return "the part has no material between %s and %s" % (sheet.fmt_num(a), sheet.fmt_num(b))
    for f in piece.Faces:
        kind = type(f.Surface).__name__
        if kind == "Plane":
            u0, u1, v0, v1 = f.ParameterRange
            n = f.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
            dn = abs(n.x * axis[0] + n.y * axis[1] + n.z * axis[2])
            if dn < 1e-6:
                continue
            c = f.CenterOfMass
            level = c.x * axis[0] + c.y * axis[1] + c.z * axis[2]
            if dn > 1 - 1e-6 and min(abs(level - a), abs(level - b)) < 1e-6 * max(1.0, abs(b - a)) + 1e-7:
                continue  # the cut faces
            return "a face at %s along the axis is not parallel to it" % sheet.fmt_num(level)
        if kind == "Cylinder":
            ax = f.Surface.Axis
            if abs(abs(ax.x * axis[0] + ax.y * axis[1] + ax.z * axis[2]) - 1) < 1e-6:
                continue
            c = f.CenterOfMass
            return "a hole or round across the axis near %s" % sheet.fmt_num(
                c.x * axis[0] + c.y * axis[1] + c.z * axis[2])
        c = f.CenterOfMass
        return "a %s face near %s" % (kind.lower(), sheet.fmt_num(c.x * axis[0] + c.y * axis[1] + c.z * axis[2]))
    return None


def auto_range(ctx: Any, shape: Any, axis: Sequence[float]) -> Tuple[float, float]:
    """The middle of the longest stretch of constant cross-section: what to break when none is given."""
    lo, hi = axis_extent(shape, axis)
    levels = sorted({round(sum(c * a for c, a in zip((v.Point.x, v.Point.y, v.Point.z), axis)), 6)
                     for v in shape.Vertexes} | {round(lo, 6), round(hi, 6)})
    stretches = sorted(zip(levels, levels[1:]), key=lambda s: s[0] - s[1])
    for a, b in stretches:
        keep = KEEP_FRACTION * (b - a)
        a2, b2 = a + keep, b - keep
        if b2 - a2 < MIN_REMOVED * (hi - lo):
            break
        if constant_section(ctx, shape, axis, a2, b2) is None:
            return a2, b2
    raise ToolError("no long stretch of constant cross-section along the axis (a break must remove at least "
                    "%d%% of the %s mm length); give 'ranges' or leave the view whole"
                    % (int(MIN_REMOVED * 100), sheet.fmt_num(hi - lo)))


def shortened_solid(ctx: Any, shape: Any, axis: Sequence[float], plan: Dict[str, Any]):
    """The part with the breaks removed and the pieces moved together (a compound of the pieces)."""
    import Part  # type: ignore

    pieces = []
    for a, b, shift in shifts(plan):
        piece = shape.common(_slab(ctx, shape, axis, a, b))
        if piece.isNull() or not piece.Solids:
            continue
        if shift:
            piece.translate(ctx.App.Vector(*[-shift * c for c in axis]))
        pieces.append(piece)
    if not pieces:
        raise ToolError("nothing of the part is left after the breaks")
    return Part.makeCompound(pieces)
