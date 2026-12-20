"""What the professional parts of a drawing are made of, found with FreeCAD: centre marks and centre
lines of a view, detail views, item balloons for an assembly's parts, the parts list rows and the
tolerances stored on dimensions.

FreeCAD is imported inside functions only. The drawing itself happens in :mod:`drawing_annotations`
(pure Python) and :mod:`drawing_pages` (the page renderer).
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import drawing_annotations as annot
from . import drawing_sheet as sheet
from .drawing_geometry import (
    P2, Projector, ViewGeom, add_string_property, as_float, as_vec, canonical_axis, dot, edge_info, kept_piece,
    normalized, scaled, source_shape, sub, user_arbitrary,
)
from .fc import FreeCADContext, center_of

TOLERANCE_PROP = "CopilotTolerance"
DETAIL_FACTOR = 2.0  # an 'auto' detail view is at least this many times larger than the page


# ----------------------------------------------------------------------
# centre marks and centre lines
# ----------------------------------------------------------------------

def _cylinders(shape: Any) -> List[Dict[str, Any]]:
    """Full cylindrical features (holes and shafts), coaxial ones merged: axis, foot, t0, t1, radius."""
    groups: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    for face in shape.Faces:
        surf = face.Surface
        if type(surf).__name__ != "Cylinder":
            continue
        axis = canonical_axis(as_vec(surf.Axis))
        c = as_vec(center_of(surf))
        foot = sub(c, scaled(axis, dot(c, axis)))
        key = tuple(round(x, 4) for x in axis) + tuple(round(x, 3) for x in foot) + (round(surf.Radius, 4),)
        g = groups.setdefault(key, {"axis": axis, "foot": foot, "radius": surf.Radius, "span": 0.0, "ts": []})
        u0, u1, _v0, _v1 = face.ParameterRange
        g["span"] += abs(u1 - u0)
        g["ts"].extend(dot(sub(as_vec(v.Point), foot), axis) for v in face.Vertexes)
    merged: List[Dict[str, Any]] = []
    for g in groups.values():
        if g["span"] < 2 * math.pi - 1e-3 or not g["ts"]:
            continue  # partial cylinders (fillets, slot ends) have no centre line of their own
        t0, t1 = min(g["ts"]), max(g["ts"])
        for m in merged:
            if abs(abs(dot(m["axis"], g["axis"])) - 1) < 1e-6:
                d = sub(g["foot"], m["foot"])
                if math.sqrt(max(0.0, dot(d, d) - dot(d, m["axis"]) ** 2)) < 1e-3:
                    m["t0"], m["t1"] = min(m["t0"], t0), max(m["t1"], t1)
                    m["radius"] = max(m["radius"], g["radius"])
                    break
        else:
            merged.append({"axis": g["axis"], "foot": g["foot"], "t0": t0, "t1": t1, "radius": g["radius"]})
    return merged


def _circles(geom: ViewGeom, skip: Optional[Tuple[P2, float]] = None) -> List[Tuple[P2, float, bool]]:
    """(centre, radius, full circle) of the circles and large arcs (at least 170 degrees) of a view."""
    out = []
    for e in geom.edges:
        info = edge_info(e)
        if info["kind"] not in ("circle", "arc"):
            continue
        full = info["kind"] == "circle"
        if not full:
            try:
                sweep = abs(e.LastParameter - e.FirstParameter)
            except Exception:
                continue
            if sweep < math.radians(170.0):
                continue
        c, r = info["center"], info["radius"]
        if skip is not None and math.hypot(c[0] - skip[0][0], c[1] - skip[0][1]) < 1e-3 and \
                abs(r - skip[1]) < 0.05 * skip[1]:
            continue  # the boundary of a detail view
        out.append(((c[0], c[1]), r, full))
    return out


def centre_geometry(ctx: FreeCADContext, view: Any, geom: ViewGeom, geoms: Dict[str, ViewGeom],
                    roles: Dict[str, str]) -> Dict[str, Any]:
    """Centre marks, centre lines and bolt circles of a view, in view coordinates (model mm).

    Returns {"marks": [(centre, radius)], "lines": [(p1, p2)], "bolt_circles": [{center, radius, hub,
    holes: [(centre, radius)]}]}. Circles seen end-on get a mark (concentric ones share one, sized
    to the largest); holes evenly spaced on a pitch circle get the pitch circle and radial marks; full
    cylinders seen from the side get their axis. Isometric views get none.
    """
    out: Dict[str, Any] = {"marks": [], "lines": [], "bolt_circles": []}
    role = roles.get(view.Name, "")
    if role == "iso":
        return out
    detail = view.TypeId == "TechDraw::DrawViewDetail"
    skip = None
    if detail:
        r = as_float(view.Radius)
        skip = ((0.0, 0.0), r * 1.01)
    circles = _circles(geom, skip)
    # one mark per centre, sized to the largest circle there
    centres: List[Tuple[P2, float]] = []
    for c, r, _full in circles:
        for k, (q, rq) in enumerate(centres):
            if math.hypot(c[0] - q[0], c[1] - q[1]) < 1e-3:
                centres[k] = (q, max(rq, r))
                break
        else:
            centres.append((c, r))
    holes = [(c, r) for c, r, full in circles if full]
    bolt = annot.find_bolt_circles(holes, [c for c, _r in centres])
    on_pitch = set()
    for b in bolt:
        members = [holes[i] for i in b["members"]]
        out["bolt_circles"].append({"center": b["center"], "radius": b["radius"], "hub": b["hub"],
                                    "holes": [(c, max(rq for q, rq in centres if math.hypot(q[0] - c[0], q[1] - c[1])
                                                      < 1e-3)) for c, _r in members]})
        on_pitch.update((round(c[0], 3), round(c[1], 3)) for c, _r in members)
    out["marks"] = [(c, r) for c, r in centres if (round(c[0], 3), round(c[1], 3)) not in on_pitch]
    out["lines"] = _axis_lines(ctx, view, geom, geoms)
    return out


def _axis_lines(ctx: FreeCADContext, view: Any, geom: ViewGeom, geoms: Dict[str, ViewGeom]) -> List[Tuple[P2, P2]]:
    """Axes of full cylinders seen from the side, projected into the view (clipped for detail views)."""
    detail = view.TypeId == "TechDraw::DrawViewDetail"
    try:
        if detail:
            base = view.BaseView
            if base is None or base.Name not in geoms:
                return []
            shape, pview, pgeom = _view_shape(ctx, base), base, geoms[base.Name]
        else:
            shape, pview, pgeom = _view_shape(ctx, view), view, geom
        pr = Projector(ctx, pview, pgeom, shape)
    except Exception:
        return []
    lines: List[Tuple[P2, P2]] = []
    seen = set()
    for cyl in _cylinders(shape):
        if abs(dot(cyl["axis"], pr.axes[2])) > 1e-6:
            continue  # not seen from the side
        a = pr(tuple(cyl["foot"][i] + cyl["axis"][i] * cyl["t0"] for i in range(3)))
        b = pr(tuple(cyl["foot"][i] + cyl["axis"][i] * cyl["t1"] for i in range(3)))
        if detail:
            anchor = as_vec(view.AnchorPoint)
            a, b = (a[0] - anchor[0], a[1] - anchor[1]), (b[0] - anchor[0], b[1] - anchor[1])
            clipped = _clip_to_circle(a, b, as_float(view.Radius))
            if clipped is None:
                continue
            a, b = clipped
        key = tuple(sorted(((round(a[0], 3), round(a[1], 3)), (round(b[0], 3), round(b[1], 3)))))
        if key in seen or math.hypot(b[0] - a[0], b[1] - a[1]) < 1e-6:
            continue
        seen.add(key)
        lines.append((a, b))
    return lines


def _view_shape(ctx: FreeCADContext, view: Any):
    shape = source_shape(ctx, list(view.Source))
    if view.TypeId == "TechDraw::DrawViewSection":
        shape = kept_piece(ctx, shape, as_vec(view.SectionOrigin), normalized(as_vec(view.SectionNormal)))
    return shape


def _clip_to_circle(a: P2, b: P2, r: float) -> Optional[Tuple[P2, P2]]:
    d = (b[0] - a[0], b[1] - a[1])
    A = d[0] * d[0] + d[1] * d[1]
    if A < 1e-18:
        return None
    B = 2 * (a[0] * d[0] + a[1] * d[1])
    C = a[0] * a[0] + a[1] * a[1] - r * r
    disc = B * B - 4 * A * C
    if disc <= 0:
        return None
    sq = math.sqrt(disc)
    t0, t1 = max(0.0, (-B - sq) / (2 * A)), min(1.0, (-B + sq) / (2 * A))
    if t1 <= t0:
        return None
    return (a[0] + d[0] * t0, a[1] + d[1] * t0), (a[0] + d[0] * t1, a[1] + d[1] * t1)


# ----------------------------------------------------------------------
# detail views
# ----------------------------------------------------------------------

def detail_scale(entry: Dict[str, Any], page_scale: float) -> float:
    """A detail view's scale: fixed, or the smallest standard scale at least DETAIL_FACTOR x the page's."""
    if entry.get("scale"):
        return float(entry["scale"])
    want = page_scale * float(entry.get("factor") or DETAIL_FACTOR)
    bigger = [s for s in sheet.STANDARD_SCALES if s >= want - 1e-12]
    return min(bigger) if bigger else sheet.STANDARD_SCALES[0]


# ----------------------------------------------------------------------
# parts list and balloons
# ----------------------------------------------------------------------

def assembly_of(objs: Sequence[Any]) -> Optional[Any]:
    """The assembly among the drawing's objects (the first one), if any."""
    from . import assembly_api as api

    for o in objs:
        try:
            if api.is_container(o) and api.components(o):
                return o
        except Exception:
            continue
    return None


def parts_rows(asm: Any) -> List[Dict[str, Any]]:
    """The assembly's bill of materials (assembly_tools.bom_rows), flattened."""
    from .assembly_tools import bom_rows

    return bom_rows(asm, True)


def balloon_anchors(ctx: FreeCADContext, view: Any, geom: ViewGeom, asm: Any,
                    rows: Sequence[Dict[str, Any]]) -> Dict[int, P2]:
    """For each parts-list item: a point (view coordinates, model mm) inside the visible area of that
    part, where its balloon's leader ends in a dot (ISO 6433).

    A visible edge belongs to the part that the line of sight through its midpoint meets first. Each
    item takes its longest such edge, preferring edges across the (mostly horizontal) leaders, and
    the point a little inside the part next to that edge's midpoint. Items whose parts are hidden
    get none.
    """
    import Part  # type: ignore

    from .assembly_tools import leaf_shape

    shapes: List[Tuple[int, Any]] = []
    for row in rows:
        for inst in row.get("instances") or []:
            try:
                s = leaf_shape(asm, inst + ".")
            except Exception:
                continue
            if s is not None and not s.isNull():
                shapes.append((row["item"], s))
    if not shapes:
        return {}
    full = Part.makeCompound([s for _, s in shapes])
    pr = Projector(ctx, view, geom, full)
    x, y, d = pr.axes
    reach = full.BoundBox.DiagonalLength * 2.0 + 10.0
    App = ctx.App

    def owner_at(m2: P2) -> Optional[int]:
        """The item seen first along the line of sight through a view point, if any."""
        p = tuple(x[k] * (m2[0] + pr.offset[0]) + y[k] * (m2[1] + pr.offset[1]) for k in range(3))
        ray = Part.LineSegment(App.Vector(*[p[k] - d[k] * reach for k in range(3)]),
                               App.Vector(*[p[k] + d[k] * reach for k in range(3)])).toShape()
        owner, depth = None, -1e30
        for item, s in shapes:
            try:
                dist, pts, _info = s.distToShape(ray)
            except Exception:
                continue
            if dist > 1e-3 or not pts:
                continue
            t = max(dot(as_vec(q[0]), d) for q in pts)
            if t > depth + 1e-6:
                owner, depth = item, t
        return owner

    cands: Dict[int, List[Tuple[float, P2, P2, float]]] = {}
    for e in geom.edges[: geom.n_visible]:
        if e.Length < 1e-6:
            continue
        u = (e.FirstParameter + e.LastParameter) / 2.0
        mid = e.valueAt(u)
        m2 = (float(mid.x), float(mid.y))
        owner = owner_at(m2)
        if owner is None:
            continue
        try:
            tv = e.tangentAt(u)
            n = math.hypot(tv.x, tv.y)
            tan = (tv.x / n, tv.y / n) if n > 1e-12 else (1.0, 0.0)
        except Exception:
            tan = (1.0, 0.0)
        score = e.Length * (abs(tan[1]) + 0.25)  # leaders are mostly horizontal: cross them, not follow
        cands.setdefault(owner, []).append((score, m2, (-tan[1], tan[0]), e.Length))
    scale = max(as_float(getattr(view, "Scale", 1.0)) or 1.0, 1e-9)
    out: Dict[int, P2] = {}
    for item, items in cands.items():
        items.sort(key=lambda c: -c[0])
        out[item] = items[0][1]
        done = False
        for _score, m2, nrm, length in items[:3]:
            step = min(0.25 * length, 2.5 / scale)  # 2.5 mm on the sheet, inside the part
            for sign in (1.0, -1.0):
                q = (m2[0] + sign * step * nrm[0], m2[1] + sign * step * nrm[1])
                if owner_at(q) == item:
                    out[item], done = q, True
                    break
            if done:
                break
    return out


# ----------------------------------------------------------------------
# tolerances on dimensions
# ----------------------------------------------------------------------

def tolerance_of(d: Any) -> Optional[Dict[str, Any]]:
    """The tolerance of a dimension: the copilot's own record, else TechDraw's native properties."""
    text = getattr(d, TOLERANCE_PROP, "")
    if text:
        try:
            data = json.loads(text)
            if isinstance(data, dict) and data.get("kind"):
                return data
        except ValueError:
            pass
    try:
        if getattr(d, "TheoreticalExact", False):
            return {"kind": "basic"}
        over, under = as_float(d.OverTolerance), as_float(d.UnderTolerance)
    except Exception:
        return None
    if abs(over) < 1e-12 and abs(under) < 1e-12:
        return None
    if getattr(d, "EqualTolerance", False) or abs(over + under) < 1e-12:
        return {"kind": "symmetric", "value": abs(over)}
    return {"kind": "deviation", "upper": over, "lower": under}


def set_tolerance(d: Any, spec: Optional[Dict[str, Any]]) -> None:
    """Store a (normalized) tolerance on a dimension: as JSON for the built-in renderer, and in
    TechDraw's own properties so FreeCAD's page shows it too (as TechDraw's hole/shaft fit tool does)."""
    add_string_property(d, TOLERANCE_PROP, json.dumps(spec, sort_keys=True) if spec else "",
                        "Tolerance set by OpenFillet")

    def put(prop: str, value: Any) -> None:
        if prop in d.PropertiesList:
            try:
                setattr(d, prop, value)
            except Exception:
                pass

    put("TheoreticalExact", bool(spec and spec["kind"] == "basic"))
    fmt = str(getattr(d, "FormatSpec", "") or "")
    base_fmt = getattr(d, "CopilotFormatSpec", "") or fmt
    if spec and spec["kind"] == "fit":
        if not user_arbitrary(d):
            add_string_property(d, "CopilotFormatSpec", base_fmt, "FormatSpec before OpenFillet added a fit")
            put("FormatSpec", "%s %s" % (base_fmt, spec["fit"]))
    elif getattr(d, "CopilotFormatSpec", ""):
        put("FormatSpec", d.CopilotFormatSpec)
    if not spec or spec["kind"] == "basic":
        put("EqualTolerance", True)
        put("OverTolerance", 0.0)
        put("UnderTolerance", 0.0)
        return
    if spec["kind"] == "symmetric":
        put("EqualTolerance", True)
        put("OverTolerance", spec["value"])
        put("UnderTolerance", -spec["value"])
        return
    if "upper" in spec:
        put("EqualTolerance", False)
        put("OverTolerance", spec["upper"])
        put("UnderTolerance", spec["lower"])
        if spec["kind"] == "fit":  # as TechDraw's own hole/shaft fit tool writes them
            for prop, v in (("FormatSpecOverTolerance", spec["upper"]), ("FormatSpecUnderTolerance", spec["lower"])):
                put(prop, "(+%-0.6w)" if v > 0 else ("(%-0.6w)" if v < 0 else "( %-0.6w)"))
