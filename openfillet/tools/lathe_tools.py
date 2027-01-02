"""``generate_lathe_program``: a round part's profile from its solid, turned into programs for a CNC lathe.

:mod:`openfillet.cam.turning` plans the cuts and :mod:`openfillet.cam.lathe` writes them, reads them back and turns
the stock with them on a grid. This module reads the profile: the turning axis is the one
:mod:`openfillet.tools.turning` finds, and the profile is the section of the part by the half plane through that axis
that shows the most material, so that keyways, flats and cross holes do not show. Material outside that profile would be
cut away, so the whole part is checked against it.
"""

from __future__ import annotations

import json
import math
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..cam import lathe, turning
from ..cam.gcode import COOLANTS, UNITS, format_duration
from ..cam.turning import Contour, Elem, Part, Thread
from .cnc_machine_tools import LATHE_TOOL_ITEM, pick_lathe
from .fc import FreeCADContext
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string

ROUND = 1e-6  # mm: profile coordinates are rounded to this
ON_AXIS = 1e-4  # mm
SPLINE = 0.002  # mm a curve that is no arc may differ from the lines it is cut with
LEAST_TURNED = 0.4  # share of the surface turned about the axis below which a lathe is no way to make the part
SECTIONS = 24  # half planes tried all round, besides those through the part's corners
MAX_WARNINGS = 10

Seg = Tuple[Tuple[float, float], Tuple[float, float], Optional[Tuple[float, float]], bool]  # from, to, centre, clockwise


# ----------------------------------------------------------------------
# the profile
# ----------------------------------------------------------------------

def _classify(edge, flip: bool) -> List[Seg]:
    """A section edge as lines and arcs in (z, r), in the direction it is walked."""
    first, last = edge.FirstParameter, edge.LastParameter

    def at(t: float) -> Tuple[float, float]:
        p = edge.valueAt(first + (last - first) * (1 - t if flip else t))
        return p.z, p.x

    pts = [at(i / 8.0) for i in range(9)]
    a, b = pts[0], pts[-1]
    chord = math.hypot(b[0] - a[0], b[1] - a[1])
    if chord < 1e-7 and max(math.hypot(p[0] - a[0], p[1] - a[1]) for p in pts) < 1e-7:
        return []

    def off(p: Tuple[float, float]) -> float:
        return abs((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) / max(chord, 1e-9)

    if chord > 1e-7 and max(off(p) for p in pts) < 1e-5:
        return [(a, b, None, False)]
    m = pts[4]
    d = 2 * (a[0] * (m[1] - b[1]) + m[0] * (b[1] - a[1]) + b[0] * (a[1] - m[1]))
    if abs(d) > 1e-12:
        sa, sm, sb = a[0] ** 2 + a[1] ** 2, m[0] ** 2 + m[1] ** 2, b[0] ** 2 + b[1] ** 2
        c = ((sa * (m[1] - b[1]) + sm * (b[1] - a[1]) + sb * (a[1] - m[1])) / d,
             (sa * (b[0] - m[0]) + sm * (a[0] - b[0]) + sb * (m[0] - a[0])) / d)
        r = math.hypot(a[0] - c[0], a[1] - c[1])
        if r < 1e5 and max(abs(math.hypot(p[0] - c[0], p[1] - c[1]) - r) for p in pts) < 1e-4:
            return [(a, b, c, (m[0] - a[0]) * (b[1] - a[1]) - (m[1] - a[1]) * (b[0] - a[0]) < 0)]
    n = 16
    while n < 2048:
        pts = [at(i / float(n)) for i in range(n + 1)]
        mids = [at((i + 0.5) / n) for i in range(n)]
        if max(math.hypot((p[0] + q[0]) / 2 - s[0], (p[1] + q[1]) / 2 - s[1])
               for p, q, s in zip(pts, pts[1:], mids)) < SPLINE:
            break
        n *= 2
    return [(p, q, None, False) for p, q in zip(pts, pts[1:])]


def _angles(shape, plain: bool) -> List[float]:
    """Where to cut the part: one plane for a part that is round all over, else all round and through its corners."""
    if plain:
        return [0.1234]
    out = [2 * math.pi * (i + 0.137) / SECTIONS for i in range(SECTIONS)]
    for v in shape.Vertexes:
        if math.hypot(v.Point.x, v.Point.y) > ON_AXIS and len(out) < 4 * SECTIONS:
            a = math.atan2(v.Point.y, v.Point.x)
            if all(abs(math.remainder(a - b, 2 * math.pi)) > 1e-3 for b in out):
                out.append(a)
    return out


def _section(ctx: FreeCADContext, shape, radius: float, top: float, bottom: float, angle: float):
    """The part's section by the half plane at ``angle`` about Z, turned into the XZ plane, or None."""
    import Part as Part_  # type: ignore

    V = ctx.App.Vector
    turned = shape.copy()
    turned.rotate(V(0, 0, 0), V(0, 0, 1), -math.degrees(angle))
    half = Part_.Face(Part_.makePolygon([V(0, 0, bottom - 1), V(radius + 1, 0, bottom - 1), V(radius + 1, 0, top + 1),
                                         V(0, 0, top + 1), V(0, 0, bottom - 1)]))
    cut = half.common(turned)
    return cut if cut.Faces else None


def _loop(section) -> List[Seg]:
    """The section's outline as lines and arcs, anticlockwise with z to the right and r up."""
    if len(section.Faces) > 1:
        section = section.removeSplitter() if hasattr(section, "removeSplitter") else section
    if len(section.Faces) != 1:
        raise ToolError("the part's section is in %d pieces: it has a cavity right across, or is more than one solid"
                        % len(section.Faces))
    face = section.Faces[0]  # wires inside it are holes across the part
    segs: List[Seg] = []
    wire = face.OuterWire
    for e in wire.OrderedEdges:
        segs += _classify(e, str(e.Orientation) == "Reversed")
    # edges join end to end; where the kernel gives one the other way round, turn it
    for i, s in enumerate(segs):
        before, after = segs[i - 1], segs[(i + 1) % len(segs)]
        if i and math.dist(s[0], before[1]) > 1e-4 and math.dist(s[1], before[1]) < 1e-4 or (
                not i and math.dist(s[1], after[0]) > 1e-4 and math.dist(s[1], after[1]) > 1e-4):
            segs[i] = (s[1], s[0], s[2], not s[3])
    for s, t in zip(segs, segs[1:] + segs[:1]):
        if math.dist(s[1], t[0]) > 1e-3:
            raise ToolError("could not follow the part's section")
    area = sum(p[0] * q[1] - q[0] * p[1] for p, q, _, _ in segs)
    if area < 0:
        segs = [(q, p, c, not cw) for p, q, c, cw in reversed(segs)]
    return segs


def _contour(segs: Sequence[Seg], start: Optional[Tuple[float, float]] = None) -> Contour:
    def rounded(p: Tuple[float, float]) -> Tuple[float, float]:
        return (round(p[0] / ROUND) * ROUND, max(0.0, round(p[1] / ROUND) * ROUND))

    c = Contour(rounded(segs[0][0] if segs else start))  # type: ignore[arg-type]
    for p, q, centre, cw in segs:
        z, r = rounded(q)
        c.elems.append(Elem(z, r, centre, cw))
    return turning.merged(c)


def _split(segs: List[Seg], length: float) -> Part:
    """The outline as the outside and the bore, each from the front (z 0) on."""
    def front(p: Tuple[float, float]) -> bool:
        return abs(p[0]) < ON_AXIS

    def back(p: Tuple[float, float]) -> bool:
        return abs(p[0] + length) < ON_AXIS

    def run(a: Tuple[float, float], b: Tuple[float, float]) -> List[Seg]:
        """The segments from the corner ``a`` to the corner ``b``."""
        i = next(i for i, s in enumerate(segs) if s[0] == a)
        out: List[Seg] = []
        while (out[-1][1] if out else a) != b:
            out.append(segs[i % len(segs)])
            i += 1
            if len(out) > len(segs):
                raise ToolError("could not follow the part's section")
        return out

    segs[:] = [(segs[i - 1][1], s[1], s[2], s[3]) for i, s in enumerate(segs)]  # corners exactly the same
    corners = [s[0] for s in segs]
    fronts, backs = [p for p in corners if front(p)], [p for p in corners if back(p)]
    if not fronts or not backs:
        raise ToolError("could not find the part's ends")
    outer = _contour(run(max(fronts, key=lambda p: p[1]), max(backs, key=lambda p: p[1])))
    b_in, f_in = min(backs, key=lambda p: p[1]), min(fronts, key=lambda p: p[1])
    inside = run(b_in, f_in) if b_in != f_in else []
    axis = [s for s in inside if s[0][1] < ON_AXIS and s[1][1] < ON_AXIS]
    part = Part(length, outer)
    if not axis:
        bore = [(q, p, c, not cw) for p, q, c, cw in reversed(inside)]
        part.bore, part.through = _contour(bore), True
        return part
    i, j = inside.index(axis[0]), inside.index(axis[-1])
    # where the outline leaves the axis between these and comes back, a cross hole goes through the axis: left for the mill
    if i:
        part.back_bore = turning.from_other_end(_contour([(q, p, c, not cw) for p, q, c, cw in reversed(inside[:i])]), length)
    if j + 1 < len(inside):
        part.bore = _contour([(q, p, c, not cw) for p, q, c, cw in reversed(inside[j + 1:])])
    return part


def _heights(c: Contour) -> List[Tuple[float, float, float, float]]:
    """A contour's lines and arcs as short (z0, r0, z1, r1)."""
    out, last = [], c.start
    for p, e in c.pairs():
        for q in (turning.along(p, e, 0.1) if e.centre else [(e.z, e.u)]):
            out.append((last[0], last[1], q[0], q[1]))
            last = q
    return out


def _reach(lines: Sequence[Tuple[float, float, float, float]], z: float, tol: float, top: bool) -> Optional[float]:
    """The largest or smallest radius of a contour within ``tol`` of ``z``."""
    best: Optional[float] = None
    for z0, r0, z1, r1 in lines:
        lo, hi = max(min(z0, z1), z - tol), min(max(z0, z1), z + tol)
        if lo > hi:
            continue
        for v in (lo, hi):
            r = r0 + (r1 - r0) * (v - z0) / (z1 - z0) if abs(z1 - z0) > 1e-9 else max(r0, r1) if top else min(r0, r1)
            best = r if best is None else (max if top else min)(best, r)
    return best


def _check_round(shape, part: Part) -> None:
    """No material of the part may be outside the profile: it would be turned away."""
    points, _ = shape.tessellate(0.05)
    outer = _heights(part.outer)
    bores = [_heights(b) for b in (part.bore, turning.from_other_end(part.back_bore, part.length)
                                   if part.back_bore else None) if b is not None]
    worst = 0.0
    where = (0.0, 0.0)
    for p in points:
        r = math.hypot(p.x, p.y)
        out = _reach(outer, p.z, 0.02, True)
        over = r - out if out is not None else 0.0
        for b in bores:
            inner = _reach(b, p.z, 0.02, False)
            if inner is not None:
                over = max(over, inner - r)
        if over > worst:
            worst, where = over, (p.z, r)
    if worst > 0.05:
        raise ToolError("the part is not round enough to turn: at Z%.1f (from its front face) it is up to %.2f mm outside "
                        "the profile a lathe would cut (radius %.2f mm)" % (where[0], worst, where[1]))


def _revolved_volume(c: Contour) -> float:
    """The volume inside a contour's surface, signed by its direction."""
    return sum(math.pi * (z0 - z1) * (r0 * r0 + r0 * r1 + r1 * r1) / 3.0 for z0, r0, z1, r1 in _heights(c))


def read_profile(ctx: FreeCADContext, obj) -> Tuple[Part, Any, Dict[str, Any]]:
    """The part as the lathe sees it from one end, the placement that moves the model there (axis on Z, front face
    at Z0) and how it was found."""
    from .cost_tools import _face_info, _is_mesh
    from .turning import analyse

    if _is_mesh(obj):
        raise ToolError("%s is a mesh; a lathe program needs a solid (mesh_to_solid)" % obj.Label)
    shape = ctx.shape_of(obj)
    if shape is None or shape.isNull() or len(shape.Solids) != 1:
        raise ToolError("%s is not one solid" % obj.Label)
    if len(shape.Solids[0].Shells) > 1:
        raise ToolError("%s has a closed cavity inside, which no tool reaches" % obj.Label)
    found = analyse([_face_info(f) for f in shape.Faces], max(1e-4, 1e-5 * shape.BoundBox.DiagonalLength))
    share = found.get("share", 0.0)
    if "direction" not in found or share < LEAST_TURNED:
        raise ToolError("%s is not a turned part: %d %% of its surface is round about one axis; mill it with "
                        "generate_toolpaths" % (obj.Label, int(100 * share)))
    App = ctx.App
    p, d = found["point"], found["direction"]
    place = App.Placement(App.Vector(), App.Rotation(App.Vector(*d), App.Vector(0, 0, 1))).multiply(
        App.Placement(App.Vector(-p[0], -p[1], -p[2]), App.Rotation()))

    def moved(pl):
        s = shape.copy()
        s.transformShape(pl.toMatrix())
        return s

    local = moved(place)
    try:
        bb = local.optimalBoundingBox(False)
    except Exception:  # pragma: no cover - older OCC
        bb = local.BoundBox
    place = App.Placement(App.Vector(0, 0, -bb.ZMax), App.Rotation()).multiply(place)
    local = moved(place)
    radius = max(-bb.XMin, bb.XMax, -bb.YMin, bb.YMax, max(math.hypot(v.Point.x, v.Point.y) for v in local.Vertexes))
    best = None
    for a in _angles(local, not found["other_faces"]):
        s = _section(ctx, local, 1.5 * radius, 0.0, -bb.ZLength, a)
        if s is not None and (best is None or s.Area > best.Area * (1 + 1e-9)):
            best = s
    if best is None:
        raise ToolError("could not cut %s along its axis" % obj.Label)
    segs = _loop(best)
    lo, hi = min(s[0][0] for s in segs), max(s[0][0] for s in segs)
    if abs(hi) > 1e-9:  # exactly at the front face
        place = App.Placement(App.Vector(0, 0, -hi), App.Rotation()).multiply(place)
        local = moved(place)
        segs = [((a[0] - hi, a[1]), (b[0] - hi, b[1]), (c[0] - hi, c[1]) if c else None, cw) for a, b, c, cw in segs]
    length = round((hi - lo) / ROUND) * ROUND
    part = _split(segs, length)
    _check_round(local, part)
    volume = _revolved_volume(part.outer) - (_revolved_volume(part.bore) if part.bore else 0.0) - (
        _revolved_volume(part.back_bore) if part.back_bore else 0.0)
    return part, place, {"share": share, "other_faces": len(found["other_faces"]), "features": found["features"],
                         "not_turned": volume - shape.Volume}


# ----------------------------------------------------------------------
# threads
# ----------------------------------------------------------------------

def _cylinders(part: Part, internal: bool) -> List[Tuple[float, float, float]]:
    """(front, back, radius) of the cylinders outside or in the bores."""
    contours = [part.outer] if not internal else [c for c in (
        part.bore, turning.from_other_end(part.back_bore, part.length) if part.back_bore else None) if c]
    return [(p[0], e.z, e.u) for c in contours for p, e in c.pairs()
            if not e.centre and abs(e.u - p[1]) < 1e-4 and p[0] - e.z > 0.5]


# coarse pitches of ISO 261 above the sizes the fastener tables have
COARSE = {27: 3.0, 30: 3.5, 33: 3.5, 36: 4.0, 39: 4.0, 42: 4.5, 45: 4.5, 48: 5.0, 52: 5.0, 56: 5.5, 60: 5.5, 64: 6.0}


def _profile(size: Any) -> Tuple[str, Dict[str, float]]:
    """A thread's name and basic profile: the standard sizes, and metric threads of any diameter and pitch, which a lathe
    cuts as easily (M30x1.5, M52x2)."""
    from . import standards

    try:
        name = standards.normalize_size(size)
        if standards.is_taper(name):
            raise ToolError("%s is a taper thread; only parallel threads are cut" % name)
        return name, standards.thread_profile(name)
    except ValueError as exc:
        m = re.match(r"^M(\d+(?:\.\d+)?)(?:\s*[xX*]\s*(\d+(?:\.\d+)?))?$", str(size or "").strip().upper())
        d = float(m.group(1)) if m else 0.0
        p = float(m.group(2)) if m and m.group(2) else COARSE.get(d, 0.0)  # type: ignore[call-overload]
        if not (p and 0.2 <= p <= 8 and 4 * p <= d <= 500):
            raise ToolError("%s; a lathe also cuts metric threads of any size, given as M30x1.5" % exc)
        return "M%s%s" % (_n(d), "" if COARSE.get(d) == p else "x" + _n(p)), {  # type: ignore[call-overload]
            "major": d, "pitch": p, "minor_internal": d - 1.082532 * p, "minor_external": d - 1.226869 * p, "angle": 60.0}


def _thread(size: str, internal: bool, front: float, back: float, radius: float, length: Optional[float],
            left: bool, starts: int) -> Thread:
    size, prof = _profile(size)
    root = (prof.get("major_internal") or prof["major"]) / 2.0 if internal else prof["minor_external"] / 2.0
    return Thread(size, front, back, radius, root, prof["pitch"], starts, left, internal, int(round(prof["angle"])), length)


def recorded_threads(ctx: FreeCADContext, obj, part: Part, place) -> Tuple[List[Thread], List[str]]:
    """The threads the thread and hole tools recorded on the part, on the cylinders they are on."""
    from .thread_tools import INTENT_PROPERTY

    App = ctx.App
    rows: List[Dict[str, Any]] = []
    seen = set()
    for o in [obj] + list(getattr(obj, "Group", []) or []) + list(getattr(obj, "OutListRecursive", []) or []):
        if o.Name in seen:
            continue
        seen.add(o.Name)
        for prop in (INTENT_PROPERTY, "CopilotHoles"):
            try:
                data = json.loads(getattr(o, prop, None) or "[]")
            except ValueError:
                continue
            data = data.get("holes") or [data] if isinstance(data, dict) else data
            rows += [dict(r, _hole=prop != INTENT_PROPERTY) for r in data if isinstance(r, dict)
                     and r.get("kind") in ("external", "tapped") and r.get("size")]
    out: List[Thread] = []
    notes: List[str] = []
    for r in rows:
        internal = r["kind"] == "tapped"
        size = str(r["size"])
        try:
            if r["_hole"]:
                spots = [place.multVec(App.Vector(*p)) for p in r.get("positions") or []]
                spots = [(s.z, None) for s in spots if math.hypot(s.x, s.y) < 0.01]
            else:
                a, b = place.multVec(App.Vector(*r["start"])), place.multVec(App.Vector(*r["end"]))
                spots = [((a.z + b.z) / 2, abs(a.z - b.z))] if max(math.hypot(a.x, a.y), math.hypot(b.x, b.y)) < 0.01 else []
        except (KeyError, TypeError, ValueError):
            continue
        if not spots:
            continue  # off the axis: a tapped hole for the mill
        if r.get("modeled"):
            raise ToolError("the thread %s is modelled as a helix, which a turned profile cannot show; use a cosmetic thread "
                            "(modeled=false) for the lathe program" % size)
        prof = _profile(size)[1]
        lo, hi = ((prof["minor_internal"] - 1.0, prof["major"]) if internal else (prof["minor_external"], prof["major"] + 0.6))
        fits = [c for c in _cylinders(part, internal) if lo <= 2 * c[2] <= hi]
        for z, length in spots:
            near = sorted(fits, key=lambda c: max(c[1] - z, z - c[0], 0.0))
            if not near or (length is not None and not near[0][1] - 0.6 <= z <= near[0][0] + 0.6):
                notes.append("the thread %s recorded on the part is not on a cylinder that fits it: not cut" % size)
                continue
            front, back, radius = near[0]
            depth = r.get("thread_depth") if r["_hole"] else length
            full = depth is None or not isinstance(depth, (int, float)) or depth > front - back - 0.6 * prof["pitch"]
            info = r.get("thread") if isinstance(r.get("thread"), dict) else {}
            t = _thread(size, internal, front, back, radius, None if full else float(depth),  # type: ignore[arg-type]
                        bool(r.get("left_hand") or info.get("left_hand")), int(r.get("starts") or info.get("starts") or 1))
            if not any(abs(t.front - q.front) < 0.01 and t.internal == q.internal for q in out):
                out.append(t)
    return out, notes


def asked_threads(part: Part, wanted: Sequence[Dict[str, Any]], have: List[Thread]) -> None:
    """Add the threads a call asks for, each on the cylinder with its diameter."""
    for w in wanted:
        size, prof = _profile(w.get("size"))
        internal = bool(w.get("internal"))
        lo, hi = ((prof["minor_internal"] - 0.3, (prof["minor_internal"] + prof["major"]) / 2) if internal
                  else (prof["major"] - max(0.3, 0.15 * prof["pitch"]), prof["major"] + 0.02))
        cyl = _cylinders(part, internal)
        fits = [c for c in cyl if lo - 1e-6 <= 2 * c[2] <= hi + 1e-6]
        at = w.get("z")
        if at is not None:
            fits = [c for c in fits if c[1] - 0.01 <= at <= c[0] + 0.01]
        if not fits:
            raise ToolError("no %s takes the thread %s: it needs a diameter of %.2f to %.2f mm; the part has %s" % (
                "bore" if internal else "cylinder", size, lo, hi,
                ", ".join("D%.3f at Z%.1f to Z%.1f" % (2 * c[2], c[0], c[1]) for c in cyl) or "none"))
        if len(fits) > 1:
            raise ToolError("%s fits %s: give z, a Z inside the one you mean" % (size, ", ".join(
                "D%.3f at Z%.1f to Z%.1f" % (2 * c[2], c[0], c[1]) for c in fits)))
        front, back, radius = fits[0]
        have[:] = [t for t in have if t.internal != internal or abs(t.front - front) > 0.01]
        length = w.get("length")
        have.append(_thread(size, internal, front, back, radius, length if length and length < front - back else None,
                            bool(w.get("left_hand")), int(w.get("starts") or 1)))


# ----------------------------------------------------------------------
# the tool
# ----------------------------------------------------------------------

def _end_name(App, place) -> str:
    """Which end of the model is the front face: its place on the axis and the way it faces."""
    back = place.inverse()
    p = back.multVec(App.Vector(0, 0, 0))
    d = back.Rotation.multVec(App.Vector(0, 0, 1))
    k = max(range(3), key=lambda i: abs(d[i]))
    return "the end that faces %s%s, at %s %s" % ("+" if d[k] > 0 else "-", "XYZ"[k], "XYZ"[k], _n(round(p[k], 3) + 0.0))


def _n(v: float) -> str:
    return turning._n(v)


def _sheet(label: str, out: Dict[str, Any], warnings: Sequence[str]) -> str:
    """A Markdown setup sheet for the machine operator."""
    lines = ["# Setup sheet: %s" % label, "",
             "- %sController: %s%s" % ("Machine: %s. " % out["machine"] if out.get("machine") else "", out["post"],
                                       ", inch" if out.get("units") else ""),
             "- Material: %s" % out["material"], "- Stock: %s" % out["stock"]["description"],
             "- Total time: %s (estimate)" % out["time"],
             "- Enter in the tool offsets for nose radius compensation: %s" % out["tool_offsets"], ""]
    for i, s in enumerate(out["setups"]):
        lines += ["## Setup %d of %d: %s" % (i + 1, len(out["setups"]), s["setup"]), "",
                  "- Program: `%s` (%s)" % (s["file"], s["time"]), "- Front: %s" % s["front"], "- Hold: %s" % s["hold"],
                  "- Zero: X0 on the axis, Z0 on %s" % s["zero"], "",
                  "| Operation | Tool | Speed | Time |", "| --- | --- | --- | --- |"]
        lines += ["| %s | T%d | %s | %s |" % (o["operation"], o["tool"], o["speed"], format_duration(o["time_s"]))
                  for o in s["operations"]]
        lines.append("")
    lines += ["## Tools", "", "| Tool | Description |", "| --- | --- |"]
    lines += ["| T%d | %s |" % (t["number"], t["tool"]) for t in out["tools"]] + [""]
    if warnings:
        lines += ["## Check before running", ""] + ["- %s" % w for w in warnings] + [""]
    lines += ["Run the program in the control's graphics and then without a part first, one block at a time. "
              "Made by OpenFillet.", ""]
    return "\n".join(lines)


def generate_lathe_program(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    from ..cam import machine
    from . import costing
    from .cam_tools import _material, _output
    from .cost_tools import remember

    obj = ctx.get(a["object"])
    name, m, warnings = pick_lathe(ctx, a)
    post = a.get("post") or m.get("controller")
    if not post:
        raise ToolError("say which controller the lathe has: post (%s), or save the lathe with cnc_machine, type lathe"
                        % ", ".join(lathe.POSTS))
    material = _material(ctx, obj, a.get("material"))
    if material.key not in turning.DATA:
        raise ToolError("there are no turning speeds for %s; give material, one of %s" % (material.name, ", ".join(turning.DATA)))
    part, place, found = read_profile(ctx, obj)
    threads, notes = recorded_threads(ctx, obj, part, place)
    warnings += notes
    part.threads = threads
    asked_threads(part, a.get("threads") or [], part.threads)
    if turning.best_end(part) != bool(a.get("other_end")):
        part = turning.turned_round(part)
        place = ctx.App.Placement(ctx.App.Vector(0, 0, -part.length), ctx.App.Rotation(ctx.App.Vector(1, 0, 0), 180)).multiply(place)

    largest = 2 * max([part.outer.start[1]] + [max(u for _, u in turning.along(p, e)) for p, e in part.outer.pairs()])
    stock = a.get("stock_diameter") or costing.bar_size(largest + 0.5)
    settings = lathe.program_settings(m)
    for key in ("units", "coolant", "max_rpm"):
        if a.get(key) is not None:
            settings[key] = min(a[key], m.get(key, a[key])) if key == "max_rpm" else a[key]
    if a.get("program_number") is not None:
        settings["number"] = a["program_number"]
    if a.get("canned_cycles") is not None:
        settings["canned"] = a["canned_cycles"]
    try:
        tools = machine.check_lathe_tools(a["tools"]) if a.get("tools") else m.get("tools") or []
    except ValueError as exc:
        raise ToolError(str(exc))
    turret = turning.Turret(tools)
    allowance = 1.0 if a.get("face_allowance") is None else float(a["face_allowance"])
    options = turning.Options(
        material.key, stock / 2.0, float(a.get("stock_bore") or 0.0) / 2.0, allowance, allowance, a.get("back") or "auto",
        settings.get("max_rpm", 3000), m.get("min_rpm", 0), m.get("max_feed", 0), a.get("depth_of_cut"),
        a.get("surface_roughness"))
    try:
        plan = turning.plan(part, options, turret)
    except turning.PlanError as exc:
        raise ToolError(str(exc))
    if plan.back == "as_supplied":
        options.back_allowance = 0.0

    ext = m.get("extension") or lathe.CONTROLS[post]["ext"]
    suffixes = [""] if len(plan.setups) == 1 else ["_1", "_2"]
    paths = [_output(ctx, a, "%s_lathe" % obj.Label, ext, s) for s in suffixes]
    extras = [os.path.splitext(p)[0] + ".svg" for p in paths] if a.get("preview") else []
    sheet = os.path.splitext(_output(ctx, a, "%s_lathe" % obj.Label, ext))[0] + "_setup.md" if a.get("setup_sheet") else None
    for path in paths + extras + ([sheet] if sheet else []):
        if os.path.exists(path) and not a.get("overwrite"):
            raise ToolError("%s already exists; set overwrite=true to replace it, or give another path" % os.path.basename(path))

    stock_text = "D%s%s %s bar" % (_n(stock), " x D%s tube," % _n(2 * options.stock_bore) if options.stock_bore else "",
                                   material.name.lower())
    long = part.length + allowance + options.back_allowance
    stock_text += ", %s" % ("longer than the part: it is parted off" if plan.back == "part_off"
                            else "%s mm long" % _n(round(long, 3)))
    texts, moves = [], []
    number = settings.pop("number", 1001)
    rapid = float(m.get("rapid_rate") or lathe.RAPID_RATE)
    for i, s in enumerate(plan.setups):
        header = (["Lathe: %s" % name] if name else []) + [
            "Setup %d of %d" % (i + 1, len(plan.setups))] * (len(plan.setups) > 1) + [
            "Stock: %s" % stock_text, "X is a diameter, Z0 is %s" % s.zero, "Hold %s" % s.hold]
        program = lathe.Program(obj.Label, post, s.operations, options.stock_radius, header, number=number + i, **settings)
        try:
            texts.append(lathe.post(program))
            moves.append(lathe.parse(texts[-1]))
        except ValueError as exc:
            raise ToolError(str(exc))
    checked = lathe.verify(plan.setups, moves, part, options.stock_radius, options.stock_bore, options.back_allowance)
    warnings = ["check of the program: " + w for w in checked.texts()] + warnings + plan.warnings
    if turret.missing:
        warnings.insert(0, "not in %s: %s. Load them, or give tools the ones the lathe has" % (
            "%s's tool list" % name if name and not a.get("tools") else "the tools given",
            ", ".join("T%d %s" % kv for kv in sorted(turret.missing.items()))))
    if m.get("max_diameter") and stock > m["max_diameter"]:
        warnings.insert(0, "the stock is D%s and %s turns at most D%s" % (_n(stock), name, _n(m["max_diameter"])))
    if m.get("max_length") and part.length > m["max_length"]:
        warnings.insert(0, "the part is %s mm long and %s turns at most %s mm" % (_n(part.length), name, _n(m["max_length"])))
    if found["not_turned"] > 1.0 and found["other_faces"]:
        warnings.append("%d feature%s the lathe does not make (%s cm3: flats, keyways, cross holes) must be milled or "
                        "drilled afterwards" % (found["features"], "" if found["features"] == 1 else "s",
                                                _n(round(found["not_turned"] / 1000.0, 2))))

    root = getattr(ctx, "file_root", None)

    def rel(path: str) -> str:
        return os.path.relpath(path, os.path.realpath(root)).replace(os.sep, "/") if root else path

    def write(path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    used: Dict[int, turning.Tool] = {}
    setups, total = [], 0.0
    for i, (s, path, text, mv) in enumerate(zip(plan.setups, paths, texts, moves)):
        write(path, text)
        seconds, by = lathe.times(mv, rapid)
        total += seconds
        own = {o.tool.number: o.tool for o in s.operations}
        used.update(own)
        here = place if not i else ctx.App.Placement(
            ctx.App.Vector(0, 0, -part.length), ctx.App.Rotation(ctx.App.Vector(1, 0, 0), 180)).multiply(place)
        rows = []
        for o in s.operations:
            speed = "%d m/min" % round(o.speed.css) if o.speed.css else "%d rpm" % o.speed.rpm
            label = next((k for k in by if k.upper() == lathe.comment_text(o.label, True)), None)
            row: Dict[str, Any] = {"operation": o.label, "tool": o.tool.number, "speed": speed,
                                   "time_s": round(by.get(label, 0.0), 1)}
            rows.append(row)
        setups.append({"setup": s.name, "file": rel(path), "front": _end_name(ctx.App, here), "zero": s.zero, "hold": s.hold,
                       "time": format_duration(seconds), "time_s": round(seconds, 1), "operations": rows,
                       "lines": text.count("\n")})
        if extras:
            view = part if not i else turning.turned_round(part)
            title = obj.Label if len(plan.setups) == 1 else "%s, setup %d" % (obj.Label, i + 1)
            write(extras[i], lathe.svg(mv, own, view, s, options.stock_radius, options.stock_bore, title))
            setups[-1]["preview"] = rel(extras[i])
    remember(ctx, obj, turning_time_min=total / 60.0)
    out: Dict[str, Any] = {"post": post, "material": material.name}
    if name:
        out["machine"] = name
    if settings.get("units") == "inch":
        out["units"] = "inch (the results here are in mm)"
    out.update({
        "stock": {"diameter_mm": stock, "bore_mm": 2 * options.stock_bore, "description": stock_text},
        "part": {"length_mm": round(part.length, 3), "largest_diameter_mm": round(largest, 3),
                 "turned_share": round(found["share"], 2)},
        "back": plan.back, "time": format_duration(total), "time_s": round(total, 1), "setups": setups,
        "tools": [{"number": n, "tool": used[n].describe()} for n in sorted(used)],
        "tool_offsets": lathe.offsets_note([used[n] for n in sorted(used)]),
        "checked": ("the program was read back and turned the stock on a grid: no gouge, nothing left over, no rapid move "
                    "into the work") if not checked.texts() else "see the warnings",
        "warnings": warnings[:MAX_WARNINGS] + (["and %d more" % (len(warnings) - MAX_WARNINGS)]
                                               if len(warnings) > MAX_WARNINGS else [])})
    if part.threads:
        out["threads"] = [t.name for t in part.threads]
    if sheet:
        write(sheet, _sheet(obj.Label, out, warnings))
        out["setup_sheet"] = rel(sheet)
    out["note"] = ("X is a diameter and every tool is set to its programmed corner (a grooving or parting tool: its "
                   "chuck-side corner). Speeds and feeds are starting values for carbide on a rigid lathe; the chuck, its "
                   "jaws and the tool holders are not checked: run it in the control's graphics first.")
    return out


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "generate_lathe_program",
        """
        CNC lathe program (G-code for fanuc, haas or linuxcnc) that turns a round solid from bar or tube: facing,
        roughing, finishing with nose radius compensation, grooves, drilling and boring, threads, parting off. Reads
        the profile from the solid (any axis) and threads from the thread tool's records or threads. What
        faces the chuck is cut in a second setup with its own program, when parting off is not enough. The program is
        read back and checked against the part. Returns files, time, tools with the offsets to enter, how to hold the
        part, and warnings: report them. Keyways, flats and cross holes stay for generate_toolpaths.
        """,
        {
            "object": string("The part to turn."),
            "material": string("aluminium, steel, stainless, cast_iron, titanium, brass, copper or plastic (default: the "
                               "part's material)."),
            "stock_diameter": num("Bar diameter in mm (default: the next stocked size). A surface with the bar's own "
                                  "diameter stays as it is.", minimum=1, maximum=1000),
            "stock_bore": num("Inside diameter of tube stock in mm (default 0, solid).", minimum=0),
            "back": enum("The chuck end: part_off; second_setup (turned round and finished); as_supplied (the stock "
                         "has the part's length). Default auto: part off if that is enough.", list(turning.BACKS)),
            "other_end": boolean("Start from the other end than it would choose.", default=False),
            "face_allowance": num("Stock to face off each end in mm (default 1).", minimum=0, maximum=20),
            "threads": array({"type": "object", "properties": {
                "size": string("E.g. M24x2."), "internal": boolean("In the bore."),
                "length": num("Full thread in mm (default: the whole cylinder)."),
                "z": num("A Z on its cylinder, if the size fits several."), "left_hand": boolean("Left-hand."),
                "starts": integer("Starts.")}, "required": ["size"]},
                "Threads to cut that the model has no record of (an imported part)."),
            "surface_roughness": num("Ra wanted in um; sets the finishing feed.", minimum=0.2, maximum=25),
            "depth_of_cut": num("Roughing depth on the radius in mm (default by material).", minimum=0.1, maximum=10),
            "tools": array(LATHE_TOOL_ITEM, "The turret's tools for this program, in mm, as in cnc_machine with type lathe "
                                            "(default: the lathe's, else a usual set)."),
            "post": enum("Controller (default: the lathe's).", list(lathe.POSTS)),
            "machine": string("A lathe saved with cnc_machine (default: the project's default lathe; none: only post)."),
            "max_rpm": num("Highest spindle speed for this part and chuck (default 3000, or the lathe's).", minimum=50),
            "units": enum("Program units.", list(UNITS)),
            "coolant": enum("Coolant (default flood).", list(COOLANTS)),
            "canned_cycles": boolean("fanuc: G71, G70 and G76 (default) or everything written out."),
            "program_number": integer("O number.", minimum=1, maximum=7999),
            "path": string("File to write, in the project folder."),
            "overwrite": boolean("Replace existing files.", default=False),
            "preview": boolean("Also write an SVG of the section with the toolpaths.", default=False),
            "setup_sheet": boolean("Also write a Markdown setup sheet.", default=False),
        },
        required=["object"], category="io",
    )
    def _generate_lathe_program(ctx: FreeCADContext, a: Dict[str, Any]):
        return generate_lathe_program(ctx, a)
