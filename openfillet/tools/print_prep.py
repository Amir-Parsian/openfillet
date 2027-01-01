"""Getting a part ready for the printer, and what comes after the slicer.

``prepare_print`` changes the model the way printed parts are usually changed: vertical holes made
larger by the amount they print small, teardrop tops on horizontal holes, a 45° chamfer on the edges
that lie on the bed (elephant's foot), mouse ears at sharp footprint corners against warping, and a resin
part hollowed with drain holes. Each is one feature (a cut, or a fuse for the ears) on the Body or solid.

``split_for_print`` cuts a part that is too big for the printer into pieces that fit, with holes for
alignment pins across each cut. ``print_test_part`` makes calibration pieces (a clearance gauge, a hole
gauge, an overhang fan and bridges). ``inspect_gcode`` reads a G-code file: the extruded size on the bed,
the layers, temperatures, filament, pauses, and whether it fits a printer.

The numbers (hole oversize, bottom chamfer, resin wall) come from :mod:`print_guide`. See
``docs/print-design.md``.
"""

from __future__ import annotations

import math
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..slicing import gcode, printers, results
from . import print_guide
from .fc import FreeCADContext, r, rv
from .io_tools import resolve_path
from .print_pockets import _cut
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string, vec3

AXES = {"+Z": (0, 0, 1), "-Z": (0, 0, -1), "+X": (1, 0, 0), "-X": (-1, 0, 0), "+Y": (0, 1, 0), "-Y": (0, -1, 0)}
OPERATIONS = ("holes", "teardrops", "hollow", "elephant_foot", "mouse_ears")  # the order they are done in
TEST_KINDS = ("clearance", "holes", "overhang", "bridge")
MAX_PIECES = 12
SQRT2 = math.sqrt(2.0)


# ----------------------------------------------------------------------
# pure helpers
# ----------------------------------------------------------------------

def hole_oversize(diameter: float, oversize: float) -> float:
    """How much larger to make a vertical hole: the guide's oversize, 0.1 mm more under ⌀5 mm."""
    return oversize + (0.1 if diameter < 5.0 else 0.0)


def teardrop_profile(radius: float, cap: bool = False) -> List[Tuple[float, float]]:
    """The part of a teardrop above a hole's centre, as (sideways, up) points: from the right tangent
    point over the apex (r√2 up) or a flat cap at r to the left one, and back to the centre."""
    k = radius / SQRT2
    if cap:
        w = radius * (SQRT2 - 1.0)
        top = [(w, radius), (-w, radius)]
    else:
        top = [(0.0, radius * SQRT2)]
    return [(k, k)] + top + [(-k, k), (0.0, 0.0)]


def interior_angle(d1: Sequence[float], d2: Sequence[float], inside: bool) -> float:
    """The angle inside a face at a corner whose edges leave along d1 and d2 (degrees); ``inside`` says
    whether the bisector points into the face."""
    n1 = math.sqrt(sum(x * x for x in d1))
    n2 = math.sqrt(sum(x * x for x in d2))
    c = max(-1.0, min(1.0, sum(a * b for a, b in zip(d1, d2)) / (n1 * n2)))
    a = math.degrees(math.acos(c))
    return a if inside else 360.0 - a


def pieces_for(size: Sequence[float], volume: Sequence[float], axis: Optional[int] = None,
               margin: float = 2.0) -> Tuple[int, int]:
    """(axis index, number of pieces) to cut a part of ``size`` into so each piece fits ``volume`` in some
    orientation (turned about the axes only): the fewest pieces, along the longest axis first."""
    vol = sorted(v - margin for v in volume)
    order = [axis] if axis is not None else sorted(range(3), key=lambda i: -size[i])
    for i in order:
        for n in range(1, MAX_PIECES + 1):
            dims = list(size)
            dims[i] = size[i] / n
            if all(d <= v + 1e-9 for d, v in zip(sorted(dims), vol)):
                return i, n
    raise ValueError("the part does not fit in %d pieces along %s" % (MAX_PIECES, "XYZ"[order[0]] if axis is not None
                                                                           else "one axis"))


def farthest_pair(points: Sequence[Sequence[float]]) -> List[Sequence[float]]:
    """The two points farthest apart (or the one point)."""
    if len(points) < 2:
        return list(points)
    best, pair = -1.0, [points[0], points[1]]
    for i, p in enumerate(points):
        for q in points[i + 1:]:
            d = sum((a - b) ** 2 for a, b in zip(p, q))
            if d > best:
                best, pair = d, [p, q]
    return pair


def gcode_report(info: Dict[str, Any], summary: Dict[str, Any], volume: Optional[Sequence[float]] = None,
                 printer: str = "") -> Dict[str, Any]:
    """inspect_gcode's answer from gcode.analyze and the slicer's numbers."""
    out: Dict[str, Any] = {}
    if summary.get("slicer"):
        out["slicer"] = ("%s %s" % (summary["slicer"], summary.get("slicer_version", ""))).strip()
    for key in ("layers", "layer_height_mm", "first_layer_mm", "height_mm", "size_mm", "extents_mm", "nozzle_c",
                "bed_c", "tools", "pauses", "fan_max_percent"):
        if key in info:
            out[key] = info[key]
    if summary.get("time"):
        out["print_time_s"] = int(summary["time"])
        out["print_time"] = results.format_duration(summary["time"])
    fil = summary.get("filament_mm") or info.get("filament_mm")
    if fil:
        out["filament_m"] = round(fil / 1000.0, 2)
        out["filament_from"] = "slicer" if summary.get("filament_mm") else "moves"
    if summary.get("filament_g"):
        out["filament_g"] = round(summary["filament_g"], 1)
    if summary.get("cost"):
        out["cost"] = round(summary["cost"], 2)
    if volume:
        problems = gcode.bed_problems(info, volume)
        centred = gcode.bed_problems(info, volume, origin_center=True)
        if problems and not centred:  # a printer with its origin in the middle of the bed (delta, some Klipper)
            problems = []
        out["bed"] = {"printer": printer, "build_volume_mm": [round(v, 1) for v in volume], "fits": not problems}
        if problems:
            out["bed"]["problems"] = problems
    return out


# ----------------------------------------------------------------------
# geometry (FreeCAD)
# ----------------------------------------------------------------------

def _solid_obj(ctx: FreeCADContext, ref: str):
    obj = ctx.get_shape_obj(ref)
    if obj.TypeId.startswith("Mesh::"):
        raise ToolError("%s is a mesh; convert it to a solid first (mesh_to_solid)" % obj.Name)
    shape = ctx.shape_of(obj)
    if shape.isNull() or not shape.Solids:
        raise ToolError("%s is not a solid" % obj.Name)
    return obj, shape


def _span(shape, u) -> Tuple[float, float]:
    """(lowest, highest) of a shape along an axis direction."""
    bb = shape.BoundBox
    i = [abs(u.x), abs(u.y), abs(u.z)].index(1.0)
    lo, hi = [(bb.XMin, bb.XMax), (bb.YMin, bb.YMax), (bb.ZMin, bb.ZMax)][i]
    s = (u.x, u.y, u.z)[i]
    return (lo, hi) if s > 0 else (-hi, -lo)


def hole_cylinders(App, shape) -> List[Dict[str, Any]]:
    """Whole cylindrical holes: axis, a point on it, radius, extent along the axis (t0, t1), face numbers."""
    groups: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    for index, face in enumerate(shape.Faces, start=1):
        s = face.Surface
        if type(s).__name__ != "Cylinder":
            continue
        ax = App.Vector(s.Axis).normalize()
        for c in (ax.x, ax.y, ax.z):
            if abs(c) > 1e-9:
                if c < 0:
                    ax = ax * -1
                break
        centre = App.Vector(s.Center)
        u0, u1, v0, v1 = face.ParameterRange
        p = face.valueAt((u0 + u1) / 2, (v0 + v1) / 2)
        n = face.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
        rel = p - centre
        radial = rel - ax * rel.dot(ax)
        if n.dot(radial) >= 0:
            continue
        foot = centre - ax * centre.dot(ax)
        key = tuple(round(x, 4) for x in ax) + tuple(round(x, 3) for x in foot) + (round(s.Radius, 4),)
        g = groups.setdefault(key, {"axis": ax, "foot": foot, "radius": s.Radius, "faces": [], "span": 0.0, "ts": []})
        g["faces"].append(index)
        g["span"] += abs(u1 - u0)
        g["ts"] += [(v.Point - foot).dot(ax) for v in face.Vertexes]
    out = []
    for g in groups.values():
        if g["span"] < 2 * math.pi - 1e-3 or not g["ts"]:
            continue
        g["t0"], g["t1"] = min(g["ts"]), max(g["ts"])
        if g["t1"] - g["t0"] > 1e-6:
            out.append(g)
    return out


def _cutter(App, Part, tools: List[Any]):
    return tools[0] if len(tools) == 1 else tools[0].fuse(tools[1:]).removeSplitter()


def _bed_faces(shape, u, lo: float) -> List[Any]:
    out = []
    for f in shape.Faces:
        if type(f.Surface).__name__ != "Plane":
            continue
        u0, u1, v0, v1 = f.ParameterRange
        n = f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
        if n.dot(u) < -1 + 1e-6 and abs(f.CenterOfMass.dot(u) - lo) < 1e-4:
            out.append(f)
    return out


def _corners(App, face, max_angle: float) -> List[Tuple[Any, float]]:
    """Corners of a face's outer outline whose inside angle is at most ``max_angle`` degrees."""
    wire = face.OuterWire
    out = []
    for v in wire.Vertexes:
        dirs = []
        for e in wire.Edges:
            a, b = e.FirstParameter, e.LastParameter
            f = min(0.01, 0.5 / max(e.Length, 1e-9))
            if (e.valueAt(a) - v.Point).Length < 1e-6:
                dirs.append(e.valueAt(a + f * (b - a)) - v.Point)
            elif (e.valueAt(b) - v.Point).Length < 1e-6:
                dirs.append(e.valueAt(b - f * (b - a)) - v.Point)
        if len(dirs) != 2:
            continue
        d1, d2 = App.Vector(dirs[0]).normalize(), App.Vector(dirs[1]).normalize()
        bis = d1 + d2
        if bis.Length < 1e-6:
            continue
        p = v.Point + App.Vector(bis).normalize() * 0.05
        angle = interior_angle((d1.x, d1.y, d1.z), (d2.x, d2.y, d2.z), face.isInside(p, 1e-4, True))
        if angle <= max_angle + 1e-6:
            out.append((v.Point, angle))
    return out


def _op_holes(App, Part, shape, u, a, n) -> Tuple[List[Any], Dict[str, Any]]:
    over = float(a["oversize"]) if a.get("oversize") is not None else n["hole_oversize"]
    faces = set(a.get("faces") or [])
    tools, done = [], []
    for h in hole_cylinders(App, shape):
        if abs(abs(h["axis"].dot(u)) - 1.0) > 1e-6:
            continue
        if faces and not faces & {"Face%d" % i for i in h["faces"]}:
            continue
        d = 2 * h["radius"]
        extra = hole_oversize(d, over)
        base = h["foot"] + h["axis"] * h["t0"]
        tools.append(Part.makeCylinder(h["radius"] + extra / 2.0, h["t1"] - h["t0"], base, h["axis"]))
        done.append({"diameter": r(d, 3), "now": r(d + extra, 3), "faces": ["Face%d" % i for i in h["faces"]]})
    if not tools:
        raise ToolError("no vertical holes (along the build direction) to enlarge")
    return tools, {"holes": done}


def _op_teardrops(App, Part, shape, u, a, n) -> Tuple[List[Any], Dict[str, Any]]:
    least = float(a.get("min_diameter") or 0.0)
    tools, done = [], []
    for h in hole_cylinders(App, shape):
        if abs(h["axis"].dot(u)) > 1e-6 or 2 * h["radius"] < least - 1e-9:
            continue
        side = h["axis"].cross(u).normalize()
        c0 = h["foot"] + h["axis"] * h["t0"]
        pts = [c0 + side * x + u * y for x, y in teardrop_profile(h["radius"], bool(a.get("teardrop_cap")))]
        face = Part.Face(Part.makePolygon(pts + [pts[0]]))
        tools.append(face.extrude(h["axis"] * (h["t1"] - h["t0"])))
        done.append({"diameter": r(2 * h["radius"], 3), "faces": ["Face%d" % i for i in h["faces"]],
                     "top": r(h["radius"] * (1.0 if a.get("teardrop_cap") else SQRT2), 3)})
    if not tools:
        raise ToolError("no horizontal holes%s to give a teardrop top" %
                        (" from ⌀%g mm" % least if least else ""))
    return tools, {"teardrops": done}


def _op_elephant(App, Part, shape, u, a, n) -> Tuple[List[Any], Dict[str, Any]]:
    size = float(a.get("chamfer") or n.get("bottom_chamfer") or 0.4)
    lo, _hi = _span(shape, u)
    faces = _bed_faces(shape, u, lo)
    if not faces:
        raise ToolError("no flat face lies on the bed; nothing to chamfer")
    edges = [e for f in faces for e in f.Edges]
    try:
        chamfered = shape.makeChamfer(size, edges)
    except Exception:
        edges = [e for f in faces for e in f.OuterWire.Edges]
        try:
            chamfered = shape.makeChamfer(size, edges)
        except Exception as exc:
            raise ToolError("a %g mm chamfer does not fit on the bottom edges (%s); try a smaller chamfer" % (size, exc))
    removed = shape.cut(chamfered)
    if removed.isNull() or removed.Volume < 1e-9:
        raise ToolError("the chamfer removed nothing")
    return [removed], {"chamfer": r(size, 3), "edges": len(edges)}


def _op_ears(App, Part, shape, u, a, n) -> Tuple[List[Any], Dict[str, Any]]:
    radius = float(a.get("ear_diameter") or 10.0) / 2.0
    thick = float(a.get("ear_thickness") or 0.4)
    lo, _hi = _span(shape, u)
    faces = _bed_faces(shape, u, lo)
    corners = [c for f in faces for c in _corners(App, f, float(a.get("ear_angle") or 100.0))]
    if not corners:
        raise ToolError("the footprint has no corners sharper than %g°; it needs no mouse ears"
                        % float(a.get("ear_angle") or 100.0))
    tools = [Part.makeCylinder(radius, thick, p, u) for p, _angle in corners]
    return tools, {"ears": [{"at": rv(p, 3), "corner_angle": r(ang, 1)} for p, ang in corners],
                   "ear_diameter": r(2 * radius, 3), "ear_thickness": r(thick, 3)}


def _op_hollow(App, Part, shape, u, a, n) -> Tuple[List[Any], Dict[str, Any]]:
    resin = print_guide.numbers("SLA")
    wall = float(a.get("wall") or resin["hollow_wall"])
    drain = float(a.get("drain_diameter") or resin["drain_hole"])
    try:
        inner = shape.makeOffsetShape(-wall, 1e-3)
        if inner.ShapeType != "Solid" and inner.Solids:
            inner = inner.Solids[0]
        elif inner.ShapeType != "Solid":
            inner = Part.Solid(Part.Shell(inner.Faces))
    except Exception as exc:
        raise ToolError("could not offset %s inwards by %g mm (%s)" % ("the part", wall, exc))
    if inner.isNull() or not inner.isValid() or inner.Volume < 1e-6 or inner.Volume > shape.Volume:
        raise ToolError("the part is too thin or too complex to hollow with %g mm walls" % wall)
    lo, _hi = _span(shape, u)
    ilo, _ihi = _span(inner, u)
    # drain holes: two points far apart where the cavity's floor is right above the bed
    i = [abs(u.x), abs(u.y), abs(u.z)].index(1.0)
    others = [k for k in range(3) if k != i]
    bb = inner.BoundBox
    lows = [bb.XMin, bb.YMin, bb.ZMin]
    highs = [bb.XMax, bb.YMax, bb.ZMax]
    cands = []
    for s in range(1, 8):
        for t in range(1, 8):
            q = [0.0, 0.0, 0.0]
            q[others[0]] = lows[others[0]] + (highs[others[0]] - lows[others[0]]) * s / 8.0
            q[others[1]] = lows[others[1]] + (highs[others[1]] - lows[others[1]]) * t / 8.0
            base = App.Vector(*q)
            base = base - u * base.dot(u)
            if inner.isInside(base + u * (ilo + 0.3), 1e-4, True) and shape.isInside(base + u * (lo + 0.1), 1e-4, True):
                cands.append(base)
    holes = farthest_pair([(p.x, p.y, p.z) for p in cands])
    tools = [inner]
    for p in holes:
        tools.append(Part.makeCylinder(drain / 2.0, ilo - lo + 2.0, App.Vector(*p) + u * (lo - 1.0), u))
    info = {"wall": r(wall, 3), "drain_diameter": r(drain, 3), "cavity_volume": r(inner.Volume, 1),
            "drain_holes": [rv(App.Vector(*p) + u * lo, 3) for p in holes]}
    if len(holes) < 2:
        info["warning"] = ("only %d drain hole fits on the bottom: resin stays trapped; add one by hand"
                           % len(holes))
    return tools, info


OPS = {"holes": (_op_holes, "Cut", "HoleCompensation"), "teardrops": (_op_teardrops, "Cut", "Teardrops"),
       "elephant_foot": (_op_elephant, "Cut", "BottomChamfer"), "hollow": (_op_hollow, "Cut", "Hollow"),
       "mouse_ears": (_op_ears, "Fuse", "MouseEars")}


def prepare_print(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    import Part  # type: ignore

    App = ctx.App
    obj, shape = _solid_obj(ctx, a["object"])
    ops = [o for o in OPERATIONS if o in (a.get("operations") or [])]
    if not ops:
        raise ToolError("say which operations: %s" % ", ".join(OPERATIONS))
    u = App.Vector(*AXES[a.get("build_direction") or "+Z"])
    n = print_guide.numbers("FDM", float(a.get("nozzle_diameter") or print_guide.DEFAULT_NOZZLE))
    out: Dict[str, Any] = {"build_direction": a.get("build_direction") or "+Z", "done": {}}
    volume0 = shape.Volume
    for op in ops:
        fn, boolean_op, name = OPS[op]
        tools, info = fn(App, Part, shape, u, a, n)
        feat, _before, workflow = _cut(ctx, obj, _cutter(App, Part, tools), name, a.get("label"), boolean_op)
        if feat.Shape.isNull() or not feat.Shape.isValid():
            raise ToolError("%s made an invalid solid" % op)
        info["feature"] = feat.Name
        out["done"][op] = info
        out["workflow"] = workflow
        obj = feat
        shape = ctx.shape_of(feat)
    out["object"] = obj.Name
    out["volume_change"] = r(shape.Volume - volume0, 2)
    if len(shape.Solids) > 1:
        out["warning"] = "the part is now %d pieces" % len(shape.Solids)
    out["next"] = "plan_print or slice_for_print %s" % obj.Name
    return out


def _pin_points(App, shape, u_axis: int, t: float, margin: float) -> List[Any]:
    """Points on the plane at ``t`` along axis ``u_axis`` with material at least ``margin`` around them."""
    bb = shape.BoundBox
    lows = [bb.XMin, bb.YMin, bb.ZMin]
    highs = [bb.XMax, bb.YMax, bb.ZMax]
    others = [k for k in range(3) if k != u_axis]
    found = []
    steps = 12
    for s in range(1, steps):
        for q in range(1, steps):
            p = [0.0, 0.0, 0.0]
            p[u_axis] = t
            p[others[0]] = lows[others[0]] + (highs[others[0]] - lows[others[0]]) * s / steps
            p[others[1]] = lows[others[1]] + (highs[others[1]] - lows[others[1]]) * q / steps
            v = App.Vector(*p)
            ok = shape.isInside(v, 1e-4, False)
            for k in others:
                for sign in (1, -1):
                    d = [0.0, 0.0, 0.0]
                    d[k] = sign * margin
                    ok = ok and shape.isInside(v + App.Vector(*d), 1e-4, False)
            if ok:
                found.append(v)
    return found


def split_for_print(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    import Part  # type: ignore

    App = ctx.App
    obj, shape = _solid_obj(ctx, a["object"])
    if a.get("build_volume"):
        volume, label = [float(v) for v in a["build_volume"]], "the build volume"
    else:
        entry = printers.find_printer(a.get("printer") or "")
        if entry is None:
            raise ToolError("give printer (one the printer table knows) or build_volume [x, y, z]")
        volume, label = [float(v) for v in entry.volume], entry.name
    bb = shape.BoundBox
    size = [bb.XLength, bb.YLength, bb.ZLength]
    axis = "XYZ".index(a["axis"]) if a.get("axis") else None
    try:
        i, count = pieces_for(size, volume, axis)
    except ValueError as exc:
        raise ToolError("%s is %s mm, %s is %s mm: %s" % (obj.Label, " × ".join("%.0f" % s for s in size), label,
                                                           " × ".join("%.0f" % v for v in volume), exc))
    if a.get("pieces"):
        count = max(count, int(a["pieces"]))
    if count == 1:
        return {"pieces": [], "fits": True, "note": "%s fits %s as it is" % (obj.Label, label)}
    lows = [bb.XMin, bb.YMin, bb.ZMin]
    step = size[i] / count
    cuts = [lows[i] + step * k for k in range(1, count)]
    pin_d = float(a.get("pin_diameter") or 0.0)
    pins: List[Dict[str, Any]] = []
    work = shape
    if pin_d > 0:
        hole_d = pin_d + float(a.get("pin_clearance") if a.get("pin_clearance") is not None else 0.2)
        depth = float(a.get("pin_depth") or max(5.0, 2.5 * pin_d))
        d = [0.0, 0.0, 0.0]
        d[i] = 1.0
        dv = App.Vector(*d)
        tools = []
        for t in cuts:
            for p in farthest_pair(_pin_points(App, shape, i, t, hole_d / 2.0 + 1.5)):
                tools.append(Part.makeCylinder(hole_d / 2.0, 2 * depth, p - dv * depth, dv))
                pins.append({"at": rv(p, 3)})
        if tools:
            work = shape.cut(_cutter(App, Part, tools))
        pin_note = {"pin_diameter": r(pin_d, 3), "hole_diameter": r(hole_d, 3), "pin_length": r(2 * depth - 1.0, 2),
                    "count": len(pins)}
    doc = ctx.active_doc()
    far = max(size) * 10 + 100
    made = []
    for k in range(count):
        lo = lows[i] + step * k
        base = [bb.XMin - far / 2, bb.YMin - far / 2, bb.ZMin - far / 2]
        dims = [far + size[0], far + size[1], far + size[2]]
        base[i], dims[i] = lo, step
        if k == 0:
            base[i], dims[i] = lo - far / 2, step + far / 2
        if k == count - 1:
            dims[i] += far / 2
        box = Part.makeBox(dims[0], dims[1], dims[2], App.Vector(*base))
        piece = work.common(box).removeSplitter()
        feat = doc.addObject("Part::Feature", "Piece")
        feat.Shape = piece
        feat.Label = ctx.unique_label("%s piece %d" % (obj.Label, k + 1)) or feat.Label
        pbb = piece.BoundBox
        psize = [pbb.XLength, pbb.YLength, pbb.ZLength]
        made.append({"object": feat.Name, "label": feat.Label, "size_mm": [r(s, 1) for s in psize],
                     "fits": all(x <= v + 1e-6 for x, v in zip(sorted(psize), sorted(volume)))})
    ctx.hide(obj)
    doc.recompute()
    out: Dict[str, Any] = {"split_along": "XYZ"[i], "cuts_at": [r(t, 2) for t in cuts], "pieces": made,
                           "printer": label, "build_volume_mm": volume}
    if pin_d > 0:
        out["pins"] = pin_note
        if len(pins) < 2 * len(cuts):
            out["warning"] = "some cuts are too thin for two pins: %d pins for %d cuts" % (len(pins), len(cuts))
    out["next"] = "glue the pieces (or pin them), then slice_for_print the pieces"
    return out


def _notch(App, Part, height: float):
    """A small triangular prism at the origin corner: cut away, it marks where a test piece starts."""
    pts = [App.Vector(0, 0, 0), App.Vector(3, 0, 0), App.Vector(0, 3, 0)]
    return Part.Face(Part.makePolygon(pts + [pts[0]])).extrude(App.Vector(0, 0, height))


def _test_part(App, Part, kind: str, a: Dict[str, Any]) -> Tuple[Any, Dict[str, Any]]:
    if kind == "clearance":
        d = float(a.get("diameter") or 10.0)
        gaps = [float(g) for g in (a.get("values") or [0.1, 0.15, 0.2, 0.25, 0.3, 0.4])]
        pitch = d + 2 * max(gaps) + 4.0
        bar = Part.makeBox(pitch * len(gaps), pitch, 5.0)
        for k, g in enumerate(gaps):
            bar = bar.cut(Part.makeCylinder(d / 2.0 + g, 5.0, App.Vector(pitch * (k + 0.5), pitch / 2.0, 0)))
        bar = bar.cut(_notch(App, Part, 5.0))  # marks the end with the first value
        pin = Part.makeCylinder(d / 2.0, 10.0, App.Vector(-pitch / 2.0, pitch / 2.0, 0))
        shape = Part.makeCompound([bar, pin])
        return shape, {"pin_diameter": d, "holes": [{"gap_per_side": g, "hole_diameter": r(d + 2 * g, 3)} for g in gaps],
                       "read": "the notched corner is the first hole; the tightest hole the pin slides into is the "
                               "clearance for a free fit, one smaller for a snug one"}
    if kind == "holes":
        sizes = [float(s) for s in (a.get("values") or [2, 3, 4, 5, 6, 8, 10])]
        pitch = max(sizes) + 4.0
        plate = Part.makeBox(pitch * len(sizes), pitch, 4.0)
        for k, s in enumerate(sizes):
            plate = plate.cut(Part.makeCylinder(s / 2.0, 4.0, App.Vector(pitch * (k + 0.5), pitch / 2.0, 0)))
        plate = plate.cut(_notch(App, Part, 4.0))
        return plate, {"holes": sizes, "read": "measure each hole with a pin gauge or drill shanks; the difference "
                                               "is the oversize for prepare_print holes"}
    if kind == "overhang":
        angles = [float(x) for x in (a.get("values") or [30, 40, 45, 50, 55, 60, 70])]
        h, w, gap = 10.0, 8.0, 2.0
        parts = [Part.makeBox((w + gap) * len(angles), 12.0, 2.0)]
        for k, ang in enumerate(angles):
            x0 = (w + gap) * k + gap / 2
            reach = h * math.tan(math.radians(ang))
            prof = [App.Vector(x0, 0, 2), App.Vector(x0 + w, 0, 2), App.Vector(x0 + w, 0, 2 + h),
                    App.Vector(x0, 0, 2 + h)]
            block = Part.Face(Part.makePolygon(prof + [prof[0]])).extrude(App.Vector(0, 4, 0))
            wedge = Part.Face(Part.makePolygon([App.Vector(x0, 4, 2), App.Vector(x0, 4, 2 + h),
                                                App.Vector(x0, 4 + reach, 2 + h), App.Vector(x0, 4, 2)])).extrude(
                App.Vector(w, 0, 0))
            parts.append(block.fuse(wedge))
        shape = parts[0].fuse(parts[1:]).removeSplitter()
        return shape, {"overhangs_deg": angles, "read": "the steepest fin whose underside is still smooth is the "
                                                        "printer's overhang limit (from vertical)"}
    spans = [float(x) for x in (a.get("values") or [10, 20, 30, 40, 50])]
    post, gap = 5.0, 4.0
    parts = [Part.makeBox(max(spans) + 2 * post, (post + gap) * len(spans), 1.0)]
    for k, s in enumerate(spans):
        y = (post + gap) * k
        parts.append(Part.makeBox(post, post, 10.0, App.Vector(0, y, 1)))
        parts.append(Part.makeBox(post, post, 10.0, App.Vector(post + s, y, 1)))
        parts.append(Part.makeBox(s + 2 * post, post, 1.0, App.Vector(0, y, 11)))
    shape = parts[0].fuse(parts[1:]).removeSplitter()
    return shape, {"bridges_mm": spans, "read": "the longest bridge that does not sag is the printer's bridge limit"}


def print_test_part(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    import Part  # type: ignore

    App = ctx.App
    kind = a["kind"]
    doc = ctx.active_doc(create=True)
    shape, info = _test_part(App, Part, kind, a)
    feat = doc.addObject("Part::Feature", "TestPart")
    feat.Shape = shape
    feat.Label = ctx.unique_label(a.get("label") or "%s test" % kind.capitalize()) or feat.Label
    if a.get("position"):
        feat.Placement.Base = ctx.vec(a["position"])
    doc.recompute()
    out = {"created": ctx.describe(feat, detail=False), "kind": kind}
    out.update(info)
    out["next"] = "slice_for_print %s" % feat.Name
    return out


def inspect_gcode(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    import zipfile

    path = resolve_path(ctx, a["path"])
    if not os.path.isfile(path):
        raise ToolError("file not found: %s" % a["path"])
    volume, label = None, ""
    if a.get("build_volume"):
        volume, label = [float(v) for v in a["build_volume"]], "the build volume"
    elif a.get("printer"):
        entry = printers.find_printer(a["printer"])
        if entry is None:
            raise ToolError("%r is not in the printer table; give build_volume [x, y, z]" % a["printer"])
        volume, label = [float(v) for v in entry.volume], entry.name
    with open(path, "rb") as fh:
        magic = fh.read(4)
    if magic == b"GCDE":
        summary = results.read_gcode_summary(path)
        out = gcode_report({}, summary)
        out["note"] = "binary G-code: only the slicer's summary was read, not the moves"
        return dict(out, file=a["path"], format="bgcode")
    if magic[:2] == b"PK":
        with zipfile.ZipFile(path) as zf:
            plates = sorted(n for n in zf.namelist() if n.lower().startswith("metadata/plate_") and n.endswith(".gcode"))
            if not plates:
                raise ToolError("%s has no G-code inside" % a["path"])
            text = zf.read(plates[0]).decode("utf-8", "replace")
        lines = text.splitlines()
        summary = results.parse_comments("\n".join(l for l in lines if l.startswith(";")))
        info = gcode.analyze(lines)
        fmt = "gcode.3mf (%s)" % plates[0].split("/")[-1]
    else:
        with open(path, encoding="utf-8", errors="replace") as fh:
            info = gcode.analyze(fh)
        summary = results.read_gcode_summary(path)
        fmt = "gcode"
    if not info.get("layers"):
        raise ToolError("%s has no extruding moves; is it G-code?" % a["path"])
    out = gcode_report(info, summary, volume, label)
    return dict(out, file=a["path"], format=fmt, lines=info["lines"])


# ----------------------------------------------------------------------
# tools
# ----------------------------------------------------------------------

def register(reg: ToolRegistry) -> None:
    axes = list(AXES)

    @reg.tool(
        "prepare_print",
        """
        Change a part for FDM or resin printing, each operation one feature: holes (vertical holes larger by
        what they print small, print_guidelines' oversize), teardrops (horizontal holes get a 45° teardrop
        or flat-capped top: no support), elephant_foot (45° chamfer on the edges on the bed), mouse_ears
        (thin discs at sharp footprint corners against warping; cut off after printing), hollow (resin: 2 mm
        walls, two drain holes). plan_print says which a part needs.
        """,
        {
            "object": string("Body or solid."),
            "operations": array({"type": "string", "enum": list(OPERATIONS)}, "What to do (done in the order listed here).",
                                minItems=1),
            "build_direction": enum("The part's direction that points up on the printer (default +Z).", axes,
                                    default="+Z"),
            "nozzle_diameter": num("Nozzle (mm, default 0.4), for the oversize and chamfer.", minimum=0.1, maximum=2),
            "oversize": num("holes: diameter added (mm; default print_guidelines', +0.1 under ⌀5).", minimum=0),
            "faces": array({"type": "string"}, "holes: only holes with these faces (default all vertical)."),
            "min_diameter": num("teardrops: only holes from this diameter (mm).", minimum=0),
            "teardrop_cap": boolean("teardrops: flat top at the hole's radius instead of a point."),
            "chamfer": num("elephant_foot: chamfer size (mm; default 2 layers, at least 0.4).", minimum=0.05),
            "ear_diameter": num("mouse_ears: disc diameter (mm, default 10).", minimum=2),
            "ear_thickness": num("mouse_ears: thickness (mm, default 0.4).", minimum=0.1),
            "ear_angle": num("mouse_ears: corners up to this inside angle (deg, default 100).", minimum=10,
                             maximum=179),
            "wall": num("hollow: wall thickness (mm, default 2).", minimum=0.5),
            "drain_diameter": num("hollow: drain hole diameter (mm, default 3.5).", minimum=1),
            "label": string("Label for the new features."),
        },
        required=["object", "operations"],
        mutates=True,
        category="modify",
    )
    def _prepare(ctx: FreeCADContext, a: Dict[str, Any]):
        return prepare_print(ctx, a)

    @reg.tool(
        "split_for_print",
        """
        Cut a part that is too big for the printer into the fewest pieces that fit (along its longest axis,
        or axis), with holes for alignment pins across each cut (pin_diameter: 1.75 for filament pieces, 3 for
        dowels; 0 for none). The pieces are new objects; the part is hidden.
        """,
        {
            "object": string("Body or solid."),
            "printer": string("Printer, for its build volume, e.g. 'Prusa MK4'."),
            "build_volume": vec3("Build volume in mm, instead of printer"),
            "axis": enum("Cut across this axis (default: the longest that works).", ["X", "Y", "Z"]),
            "pieces": integer("At least this many pieces.", minimum=2, maximum=MAX_PIECES),
            "pin_diameter": num("Alignment pin diameter (mm, default 1.75; 0: no pin holes).", minimum=0,
                                default=1.75),
            "pin_clearance": num("Added to the pin hole's diameter (mm, default 0.2).", minimum=0),
            "pin_depth": num("Pin hole depth on each side (mm, default 2.5 × pin, at least 5).", minimum=1),
        },
        required=["object"],
        mutates=True,
        category="modify",
    )
    def _split(ctx: FreeCADContext, a: Dict[str, Any]):
        return split_for_print(ctx, a)

    @reg.tool(
        "print_test_part",
        """
        Make a calibration print: clearance (holes with a gap per side of each value around a pin of
        diameter), holes (a plate with holes of each diameter, to measure the oversize), overhang (fins at
        each angle from vertical) or bridge (bridges of each span). Returns how to read it.
        """,
        {
            "kind": enum("What to test.", list(TEST_KINDS)),
            "values": array({"type": "number", "exclusiveMinimum": 0}, "The gaps, diameters, angles or spans "
                            "(default: a useful range)."),
            "diameter": num("clearance: pin diameter (mm, default 10).", minimum=2),
            "position": vec3("Where to put it"),
            "label": string("Label."),
        },
        required=["kind"],
        mutates=True,
        category="create",
    )
    def _test(ctx: FreeCADContext, a: Dict[str, Any]):
        return print_test_part(ctx, a)

    @reg.tool(
        "inspect_gcode",
        """
        Read a G-code file (.gcode, .gcode.3mf, .bgcode summary only): slicer, print time, filament, layers and
        layer height, size and position on the bed, temperatures, tools, pauses and filament changes; with
        printer or build_volume, whether it fits.
        """,
        {
            "path": string("G-code file in the project folder."),
            "printer": string("Printer to check the bed against."),
            "build_volume": vec3("Build volume in mm, instead of printer"),
        },
        required=["path"],
        category="inspect",
    )
    def _inspect(ctx: FreeCADContext, a: Dict[str, Any]):
        return inspect_gcode(ctx, a)
