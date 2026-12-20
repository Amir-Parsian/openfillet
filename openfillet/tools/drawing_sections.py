"""Offset (stepped) and aligned section views.

An ordinary section cuts the part with one plane. An offset section cuts it with several parallel
planes joined by right-angled steps, so that one view shows features that do not lie on one line
(ISO 128-44, ASME Y14.3). The steps are not drawn in the section. An aligned section cuts along two
legs that meet at a bend, usually on a centre; the inclined leg is revolved about the bend into the
plane of the other leg before it is projected, so a hole or rib at an angle shows at its true distance.

OpenFillet builds the cut solid itself: the part with the stepped region removed, or the two slabs
behind the legs with the inclined one revolved. The solid is kept in a hidden helper object that an
ordinary TechDraw view projects. The cutting line with its steps or bend goes on the base view.

The planning and the drawing of the cutting line are pure Python. ``cut_solid`` and ``cut_faces``
need FreeCAD, which they import lazily.

Coordinates: a section is planned in the base view's plane with (s, h) coordinates, where h runs
along the section normal (the side h > leg is removed and the viewer stands there) and s across it.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Sequence, Tuple

from . import drawing_sheet as sheet
from .registry import ToolError

P2 = Tuple[float, float]
Vec = Tuple[float, float, float]

ALONG = 1e-5  # a leg is perpendicular (parallel) to the normal when its slope is below this
END_STROKE = 5.0  # thick stroke at each end of the cutting line, sheet mm
CORNER_STROKE = 3.5  # thick strokes either side of a step or bend, sheet mm
ARROW_STEM = 7.0
LETTER = 5.0


# ----------------------------------------------------------------------
# small 2D / 3D helpers
# ----------------------------------------------------------------------

def _sub(a: P2, b: P2) -> P2:
    return (a[0] - b[0], a[1] - b[1])


def _unit(v: Sequence[float]) -> P2:
    n = math.hypot(v[0], v[1])
    return (v[0] / n, v[1] / n) if n > 1e-15 else (0.0, 0.0)


def _cross2(a: P2, b: P2) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _dot2(a: P2, b: P2) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _rot(v: P2, angle: float) -> P2:
    c, s = math.cos(angle), math.sin(angle)
    return (c * v[0] - s * v[1], s * v[0] + c * v[1])


def _cross3(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot3(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def frame(normal: Vec, view_dir: Vec) -> Tuple[Vec, Vec, Vec]:
    """(t, n, d): s runs along t, h along n (the section normal), d is the base view's direction.
    The three form a right-handed set, so boxes built on them are not mirrored."""
    t = _cross3(normal, view_dir)
    return t, tuple(normal), tuple(view_dir)  # type: ignore[return-value]


def to_plane(p: Sequence[float], fr: Tuple[Vec, Vec, Vec]) -> P2:
    return (_dot3(p, fr[0]), _dot3(p, fr[1]))


def from_plane(q: Sequence[float], fr: Tuple[Vec, Vec, Vec], depth: float = 0.0) -> Vec:
    t, n, d = fr
    return tuple(q[0] * t[k] + q[1] * n[k] + depth * d[k] for k in range(3))  # type: ignore[return-value]


def plane_dir(v: Sequence[float], fr: Tuple[Vec, Vec, Vec]) -> Vec:
    t, n, _d = fr
    return tuple(v[0] * t[k] + v[1] * n[k] for k in range(3))  # type: ignore[return-value]


# ----------------------------------------------------------------------
# planning
# ----------------------------------------------------------------------

def _corners(points: Sequence[Sequence[float]]) -> List[P2]:
    """The path without repeated points and with straight runs merged into one leg."""
    pts = [(float(p[0]), float(p[1])) for p in points]
    size = max([abs(c) for p in pts for c in p] + [1.0])
    tol = 1e-7 * size
    out: List[P2] = []
    for p in pts:
        if not out or math.hypot(*_sub(p, out[-1])) > tol:
            out.append(p)
    merged: List[P2] = out[:2]
    for p in out[2:]:
        a = _unit(_sub(merged[-1], merged[-2]))
        b = _unit(_sub(p, merged[-1]))
        if abs(_cross2(a, b)) < ALONG:
            if _dot2(a, b) < 0:
                raise ToolError("the cutting line doubles back on itself at point %d" % len(merged))
            merged[-1] = p
        else:
            merged.append(p)
    return merged


def plan_path(points: Sequence[Sequence[float]]) -> Dict[str, Any]:
    """Classify a cutting path given as (s, h) points.

    Offset: every leg runs across the normal (h constant) or along it (a step), the first and last
    legs run across, and the path moves one way in s. Returns legs sorted by s, each with its depth h
    and its s range (None at the open ends), and the s of each step.

    Aligned: exactly two legs meeting at a bend, one of them across the normal (it stays in place).
    Returns the bend, both leg directions, the angle that revolves the inclined leg in line with the
    other, and the inclined leg's own normal (its removed side).
    """
    if len(points) < 3:
        raise ToolError("an offset or aligned section needs 3 or more points along the cutting line")
    pts = _corners(points)
    if len(pts) < 3:
        raise ToolError("the points lie on one straight line: give 'point' for an ordinary section instead")
    legs = [_sub(b, a) for a, b in zip(pts, pts[1:])]
    dirs = [_unit(v) for v in legs]
    across = [abs(u[1]) < ALONG for u in dirs]
    along = [abs(u[0]) < ALONG for u in dirs]
    ends = [{"index": 0, "arrow": (0.0, -1.0)}, {"index": len(pts) - 1, "arrow": (0.0, -1.0)}]
    if all(a or b for a, b in zip(across, along)) and across[0] and across[-1]:
        signs = {1 if u[0] > 0 else -1 for u, a in zip(dirs, across) if a}
        if len(signs) > 1:
            raise ToolError("the cutting line must run one way across the part (its legs go both ways)")
        cut = []  # (h, s at start, s at end) of each leg across the normal
        steps = []
        for (a, b), acr in zip(zip(pts, pts[1:]), across):
            if acr:
                cut.append((a[1], min(a[0], b[0]), max(a[0], b[0])))
            else:
                steps.append(a[0])
        cut.sort(key=lambda c: c[1])
        steps.sort()
        out_legs = []
        for i, (h, _lo, _hi) in enumerate(cut):
            out_legs.append({"h": h, "lo": steps[i - 1] if i > 0 else None,
                             "hi": steps[i] if i < len(steps) else None})
        return {"kind": "offset", "corners": pts, "legs": out_legs, "steps": steps, "ends": ends}
    if len(pts) != 3:
        raise ToolError("an offset section needs legs perpendicular to 'normal' joined by steps along it, "
                        "starting and ending with a perpendicular leg; an aligned section has exactly one "
                        "bend (3 points, the bend - usually a centre - in the middle)")
    c = pts[1]
    arm_a, arm_b = _unit(_sub(pts[0], c)), _unit(_sub(pts[2], c))
    if abs(arm_a[1]) < ALONG:
        main, other, other_end = arm_a, arm_b, 2
    elif abs(arm_b[1]) < ALONG:
        main, other, other_end = arm_b, arm_a, 0
    else:
        raise ToolError("one leg of an aligned section must be perpendicular to 'normal': that leg stays in "
                        "place and the other is revolved into its plane")
    target = (-main[0], -main[1])
    alpha = math.atan2(_cross2(other, target), _dot2(other, target))
    n_other = _rot((0.0, 1.0), -alpha)
    ends[0 if other_end == 0 else 1]["arrow"] = (-n_other[0], -n_other[1])
    return {"kind": "aligned", "corners": pts, "center": c, "main": main, "other": other, "alpha": alpha,
            "n_other": n_other, "ends": ends}


def seams(plan: Dict[str, Any]) -> List[float]:
    """s of the lines in the section where the cut changes plane: they are not drawn."""
    if plan["kind"] == "offset":
        return list(plan["steps"])
    return [plan["center"][0]]


def levels(plan: Dict[str, Any]) -> List[float]:
    """h of the cut faces once the section is built (aligned: all revolved into the bend's plane)."""
    if plan["kind"] == "offset":
        return [leg["h"] for leg in plan["legs"]]
    return [plan["center"][1]]


# ----------------------------------------------------------------------
# the cutting line on the base view (page coordinates)
# ----------------------------------------------------------------------

def extend_end(corner: P2, end: P2, box: Tuple[float, float, float, float], ext: float) -> P2:
    """The end of a leg running from ``corner`` through ``end``, moved to where the leg leaves ``box``
    (x0, x1, y0, y1) plus ``ext``: the cutting line reaches just past the view whatever the user gave."""
    u = _unit(_sub(end, corner))
    if u == (0.0, 0.0):
        return end
    t_hi = math.inf
    for k, (lo, hi) in enumerate(((box[0], box[1]), (box[2], box[3]))):
        if abs(u[k]) < 1e-12:
            if not lo - 1e-9 <= corner[k] <= hi + 1e-9:
                return end
            continue
        t_hi = min(t_hi, max((lo - corner[k]) / u[k], (hi - corner[k]) / u[k]))
    if not math.isfinite(t_hi) or t_hi < 0:
        return end
    t = t_hi + ext
    return (corner[0] + u[0] * t, corner[1] + u[1] * t)


def draw_cutting_path(canvas: sheet.Canvas, pts: Sequence[P2], arrows: Sequence[P2], symbol: str) -> None:
    """A cutting line through ``pts`` (page mm): thin chain line, thick strokes at the ends and at each
    step or bend, arrows at both ends in the viewing directions ``arrows`` and the section letter."""
    pts = [tuple(p) for p in pts]
    for a, b in zip(pts, pts[1:]):
        canvas.line(a[0], a[1], b[0], b[1], sheet.THIN, sheet.CHAIN_DASH)
    for i in range(1, len(pts) - 1):  # steps and bends
        c = pts[i]
        for other in (pts[i - 1], pts[i + 1]):
            u = _unit(_sub(other, c))
            k = min(CORNER_STROKE, 0.5 * math.hypot(*_sub(other, c)))
            canvas.line(c[0], c[1], c[0] + u[0] * k, c[1] + u[1] * k, 0.7)
    for end, inner_pt, v in ((pts[0], pts[1], arrows[0]), (pts[-1], pts[-2], arrows[1])):
        u = _unit(_sub(inner_pt, end))
        k = min(END_STROKE, 0.5 * math.hypot(*_sub(inner_pt, end)))
        canvas.line(end[0], end[1], end[0] + u[0] * k, end[1] + u[1] * k, 0.7)
        v = _unit(v)
        tip = (end[0] + v[0] * ARROW_STEM, end[1] + v[1] * ARROW_STEM)
        canvas.line(end[0], end[1], tip[0], tip[1], sheet.THIN)
        canvas.arrow(tip, v, 3.0, 1.0)
        canvas.text(tip[0] + v[0] * (2.0 + 0.3 * sheet.text_width(symbol, LETTER) + abs(v[1]) * 1.0),
                    tip[1] + v[1] * 3.5 - 0.36 * LETTER, symbol, LETTER, "middle")


def on_seam(p: P2, q: P2, origin: P2, direction: P2, tol: float) -> bool:
    """Whether the segment p-q lies on the line through ``origin`` along ``direction`` (view mm)."""
    u = _unit(direction)
    if u == (0.0, 0.0):
        return False
    return all(abs(_cross2(u, _sub(x, origin))) <= tol for x in (p, q))


# ----------------------------------------------------------------------
# FreeCAD: the cut solid and its cut faces
# ----------------------------------------------------------------------

def _box(ctx: Any, origin: Vec, e1: Vec, e2: Vec, size: Tuple[float, float, float]):
    """A box with one corner at ``origin`` and edges along e1, e2 and e1 x e2."""
    import Part  # type: ignore

    e3 = _cross3(e1, e2)
    box = Part.makeBox(*size)
    m = ctx.App.Matrix(e1[0], e2[0], e3[0], origin[0], e1[1], e2[1], e3[1], origin[1],
                       e1[2], e2[2], e3[2], origin[2], 0, 0, 0, 1)
    box.transformShape(m)
    return box


def _solids(shape: Any) -> bool:
    return shape is not None and not shape.isNull() and bool(shape.Solids)


def cut_solid(ctx: Any, shape: Any, plan: Dict[str, Any], fr: Tuple[Vec, Vec, Vec]):
    """The solid an offset or aligned section shows, in document coordinates."""
    import Part  # type: ignore

    bb = shape.BoundBox
    big = 2.0 * (bb.DiagonalLength + math.sqrt(bb.Center.x ** 2 + bb.Center.y ** 2 + bb.Center.z ** 2)) + 100.0
    t, n, d = fr
    if plan["kind"] == "offset":
        kept = shape
        for leg in plan["legs"]:
            lo = leg["lo"] if leg["lo"] is not None else -big
            hi = leg["hi"] if leg["hi"] is not None else big
            corner = from_plane((lo, leg["h"]), fr, -big)
            kept = kept.cut(_box(ctx, corner, t, n, (hi - lo, big, 2.0 * big)))
        out = kept
    else:
        c3 = from_plane(plan["center"], fr)
        pieces = []
        for u, nk, angle in ((plan["main"], (0.0, 1.0), 0.0), (plan["other"], plan["n_other"], plan["alpha"])):
            e1, e2 = plane_dir(u, fr), plane_dir(nk, fr)
            e3 = _cross3(e1, e2)
            corner = tuple(c3[k] - big * e2[k] - big * e3[k] for k in range(3))
            piece = shape.common(_box(ctx, corner, e1, e2, (big, big, 2.0 * big)))  # type: ignore[arg-type]
            if not _solids(piece):
                continue
            if angle:
                piece = piece.copy()
                piece.rotate(ctx.App.Vector(*c3), ctx.App.Vector(*d), math.degrees(angle))
            pieces.append(piece)
        if not pieces:
            raise ToolError("the cutting line misses the part")
        out = pieces[0]
        if len(pieces) > 1:
            try:
                out = pieces[0].fuse(pieces[1])
            except Exception:
                out = Part.makeCompound(pieces)
    try:
        out = out.removeSplitter()
    except Exception:
        pass
    if not _solids(out):
        raise ToolError("nothing of the part lies behind the cutting line; flip the normal or move the points")
    return out


def cut_faces(solid: Any, plan: Dict[str, Any], fr: Tuple[Vec, Vec, Vec]) -> List[Any]:
    """The faces the cut made: planar, facing the viewer (+normal), on a cutting level."""
    n = fr[1]
    size = max(solid.BoundBox.DiagonalLength, 1.0)
    tol = 1e-6 * size + 1e-7
    hs = levels(plan)
    out = []
    for f in solid.Faces:
        if type(f.Surface).__name__ != "Plane":
            continue
        u0, u1, v0, v1 = f.ParameterRange
        nv = f.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
        if _dot3((nv.x, nv.y, nv.z), n) < 1 - 1e-6:
            continue
        c = f.CenterOfMass
        if any(abs(_dot3((c.x, c.y, c.z), n) - h) <= tol for h in hs):
            out.append(f)
    return out


def signature(shape: Any) -> List[float]:
    """Changes when the part does: the cut solid is built again then."""
    bb = shape.BoundBox
    return [round(float(x), 4) for x in (shape.Volume, shape.Area, bb.XMin, bb.XMax, bb.YMin, bb.YMax,
                                         bb.ZMin, bb.ZMax)]


def record(plan: Dict[str, Any], points: Sequence[Sequence[float]], normal: Sequence[float],
           view_dir: Sequence[float], base: str, helper: str, letter: str, sig: Sequence[float]) -> Dict[str, Any]:
    """What the page keeps about an offset or aligned section (JSON)."""
    return {"kind": plan["kind"], "points": [[float(c) for c in p] for p in points],
            "normal": [float(c) for c in normal], "view_dir": [float(c) for c in view_dir], "base": base,
            "helper": helper, "letter": letter, "sig": list(sig)}


def frame_of(rec: Dict[str, Any]) -> Tuple[Vec, Vec, Vec]:
    return frame(tuple(rec["normal"]), tuple(rec["view_dir"]))  # type: ignore[arg-type]


def plan_of(rec: Dict[str, Any]) -> Dict[str, Any]:
    fr = frame_of(rec)
    return plan_path([to_plane(p, fr) for p in rec["points"]])


def describe(rec: Dict[str, Any]) -> str:
    return "%s section %s-%s through %d points" % (rec["kind"], rec["letter"], rec["letter"], len(rec["points"]))

