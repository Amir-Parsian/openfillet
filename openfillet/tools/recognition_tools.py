"""Feature recognition on solids without a feature history (STEP imports): recognize_features reports
holes (with their standard sizes and patterns), fillets, chamfers, pockets, slots, cut-outs, bosses and
thin walls, by face; record_recognized_holes writes the holes as the hole tool's ``CopilotHoles``
records, so fasten, drawing hole callouts and hole tables treat them like holes drilled with ``hole``.

How the features are found (all from the B-rep, no feature tree):

- Holes: concave cylinders and cones (material outside them) on a common axis, stacked end to end. A
  point on the axis just past each end tells whether the end is open (air) or closed (a floor or a drill
  point). The stack read from the open end gives the type: a wider cylinder first is a counterbore, a
  cone a countersink (or an edge chamfer when it is narrow), a cone narrowing to a point at the bottom a
  drill point.
- Fillets: cylinder and torus faces smaller than a half turn that meet both neighbours smoothly.
- Chamfers: narrow flat faces between two faces at sharp convex edges.
- Pockets: flat floors whose outer edges are concave (walls rise from them); some convex edges make an
  open pocket. Slots are pockets or cut-outs with two parallel walls.
- Cut-outs: openings in flat faces (inner edge loops) that are not holes or pocket mouths.
- Bosses: inner edge loops of flat faces whose edges are concave (something stands on the face).
- Thin walls: opposite flat faces closer than ``min_wall``.

See docs/feature-recognition.md.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional, Set, Tuple

from . import recognition as rec
from . import recognition_more as rm
from .fc import FreeCADContext, r, rv
from .registry import ToolError, ToolRegistry, array, boolean, enum, num, string, vec3

HOLE_PROPERTY = "CopilotHoles"
SOURCE = "recognize_features"
AXIS_TOL = 1e-6
POS_TOL = 1e-4
FULL_TURN = 1.9 * math.pi  # a cylinder covering this much of a turn is a whole bore
MAX_FACES = 5000
MAX_NAMES = 16


def _kind(face) -> str:
    return type(face.Surface).__name__


def _fn(i: int) -> str:
    return "Face%d" % (i + 1)


def _names(idx) -> List[str]:
    names = [_fn(i) for i in sorted(idx)]
    return names if len(names) <= MAX_NAMES else names[:MAX_NAMES] + ["... %d more" % (len(names) - MAX_NAMES)]


def _canon(App, d):
    d = App.Vector(d).normalize()
    for c in (d.x, d.y, d.z):
        if abs(c) > 1e-9:
            return d if c > 0 else d.multiply(-1.0)
    return d


class Topo:
    """The solid's faces, which faces meet at which edges, and whether each edge is convex, concave or
    smooth (tangent)."""

    def __init__(self, App, solid) -> None:
        self.App = App
        self.solid = solid
        self.faces = list(solid.Faces)
        by_edge: Dict[int, List[Tuple[int, Any]]] = {}
        for i, f in enumerate(self.faces):
            for e in f.Edges:
                by_edge.setdefault(e.hashCode(), []).append((i, e))
        self.neighbors: Dict[int, List[Tuple[int, Any]]] = {i: [] for i in range(len(self.faces))}
        for items in by_edge.values():
            for i, e in items:
                for j, e2 in items:
                    if j != i and e.isSame(e2):
                        self.neighbors[i].append((j, e))
        self._edge_kind: Dict[Tuple[int, int, int], str] = {}
        bb = solid.BoundBox
        self.size = max(bb.DiagonalLength, 1e-6)

    def normal_at(self, i: int, p):
        f = self.faces[i]
        u, v = f.Surface.parameter(p)
        return f.normalAt(u, v)

    def inward(self, i: int, edge, p, n):
        """Unit direction in face i, perpendicular to ``edge`` at ``p``, pointing into the face."""
        f = self.faces[i]
        try:
            t = edge.tangentAt(0.5 * (edge.FirstParameter + edge.LastParameter))
        except Exception:
            t = edge.Vertexes[-1].Point - edge.Vertexes[0].Point
        d = n.cross(t)
        if d.Length < 1e-12:
            return None
        d.normalize()
        step = max(1e-4, min(1e-2, 0.01 * edge.Length))
        for cand in (d, d * -1.0):
            q = p + cand * step
            try:
                u, v = f.Surface.parameter(q)
                if f.isPartOfDomain(u, v):
                    return cand
            except Exception:
                continue
        return None

    def edge_kind(self, i: int, j: int, edge) -> str:
        key = (min(i, j), max(i, j), edge.hashCode())
        if key in self._edge_kind:
            return self._edge_kind[key]
        kind = "convex"
        try:
            p = edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter))
            ni, nj = self.normal_at(i, p), self.normal_at(j, p)
            if ni.dot(nj) > 1.0 - 1e-5:
                kind = "smooth"
            else:
                di, dj = self.inward(i, edge, p, ni), self.inward(j, edge, p, nj)
                if di is not None and dj is not None:
                    step = max(1e-4, min(1e-2, 0.01 * edge.Length))
                    q = p + (di + dj) * step
                    kind = "convex" if self.solid.isInside(q, 1e-7, True) else "concave"
        except Exception:
            kind = "convex"
        self._edge_kind[key] = kind
        return kind

    def concave_surface(self, i: int) -> bool:
        """For a cylinder, cone or torus: the material lies outside it (a bore, an inside fillet)."""
        f = self.faces[i]
        s = f.Surface
        u0, u1, v0, v1 = f.ParameterRange
        um, vm = (u0 + u1) / 2, (v0 + v1) / 2
        p = s.value(um, vm)
        n = f.normalAt(um, vm)
        k = _kind(f)
        if k == "Toroid":
            axis, center = s.Axis, s.Center
            q = p - center
            q = q - axis * q.dot(axis)
            ring = center + self.App.Vector(q).normalize() * s.MajorRadius if q.Length > 1e-12 else center
            radial = p - ring
        else:
            axis = s.Axis
            center = s.Apex if k == "Cone" else s.Center
            q = p - center
            radial = q - axis * q.dot(axis)
        return radial.Length > 1e-12 and n.dot(radial) < 0


# ----------------------------------------------------------------------------------------------
# holes
# ----------------------------------------------------------------------------------------------

class _Seg:
    def __init__(self, kind: str, z0: float, z1: float, r0: float, r1: float, span: float, faces: List[int],
                 semi: float = 0.0) -> None:
        self.kind, self.z0, self.z1, self.r0, self.r1 = kind, z0, z1, r0, r1  # radius at z0 and at z1
        self.span, self.faces, self.semi = span, faces, semi


def _axial_extent(face, origin, d) -> Tuple[float, float, List[Tuple[float, float]]]:
    """Min and max of (p - origin) . d over the face's edges, and (z, radius) samples."""
    zs: List[Tuple[float, float]] = []
    for e in face.Edges:
        try:
            pts = e.discretize(Number=17) if e.Length > 1e-9 else [e.Vertexes[0].Point]
        except Exception:
            pts = [v.Point for v in e.Vertexes]
        for p in pts:
            q = p - origin
            z = q.dot(d)
            radial = q - d * z
            zs.append((z, radial.Length))
    lo = min(z for z, _ in zs)
    hi = max(z for z, _ in zs)
    return lo, hi, zs


def _radius_at(samples: List[Tuple[float, float]], z: float, tol: float) -> float:
    near = [rad for zz, rad in samples if abs(zz - z) <= tol]
    return sum(near) / len(near) if near else 0.0


class Hole:
    def __init__(self) -> None:
        self.faces: Set[int] = set()
        self.through = False
        self.entry = None  # point on the axis where the hole meets the part
        self.axis = None  # drilling direction
        self.diameter = 0.0
        self.depth: Optional[float] = None  # blind holes: from the entry to the end of the cylinder
        self.length = 0.0  # entry to the far end of the stack
        self.head: Optional[Dict[str, Any]] = None
        self.entry_chamfer: Optional[Dict[str, float]] = None
        self.drill_point: Optional[float] = None  # angle
        self.steps: List[Dict[str, Any]] = []  # other stacks: their diameters and lengths
        self.type = "simple"
        self.entry_face: Optional[int] = None
        self.partial = False

    def signature(self) -> Tuple:
        head = None
        if self.head:
            head = (self.head["type"], round(self.head["diameter"], 3), round(self.head.get("depth") or 0, 3),
                    round(self.head.get("angle") or 0, 2))
        ax = tuple(round(c, 4) for c in self.axis)
        return (self.type, round(self.diameter, 3), self.through, None if self.depth is None else round(self.depth, 3),
                head, self.drill_point, ax)


def find_holes(App, topo: Topo) -> Tuple[List[Hole], Set[int], List[str]]:
    faces = topo.faces
    solid = topo.solid
    notes: List[str] = []
    groups: List[Dict[str, Any]] = []
    for i, f in enumerate(faces):
        k = _kind(f)
        if k not in ("Cylinder", "Cone") or not topo.concave_surface(i):
            continue
        s = f.Surface
        d = _canon(App, s.Axis)
        base = s.Apex if k == "Cone" else s.Center
        foot = base - d * base.dot(d)
        for g in groups:
            if g["d"].cross(d).Length <= AXIS_TOL:
                off = foot - g["o"]
                if (off - g["d"] * off.dot(g["d"])).Length <= POS_TOL:
                    g["faces"].append(i)
                    break
        else:
            groups.append({"d": d, "o": foot, "faces": [i]})

    holes: List[Hole] = []
    used: Set[int] = set()
    for g in groups:
        d, o = g["d"], g["o"]
        segs: List[_Seg] = []
        for i in g["faces"]:
            f = faces[i]
            lo, hi, samples = _axial_extent(f, o, d)
            u0, u1, _v0, _v1 = f.ParameterRange
            span = u1 - u0
            tol = max(1e-4, 1e-3 * (hi - lo))
            if _kind(f) == "Cylinder":
                rad = f.Surface.Radius
                for sg in segs:  # the other half of a split cylinder
                    if sg.kind == "cyl" and abs(sg.r0 - rad) <= POS_TOL and lo <= sg.z1 + POS_TOL and hi >= sg.z0 - POS_TOL:
                        sg.z0, sg.z1 = min(sg.z0, lo), max(sg.z1, hi)
                        sg.span += span
                        sg.faces.append(i)
                        break
                else:
                    segs.append(_Seg("cyl", lo, hi, rad, rad, span, [i]))
            else:
                r0, r1 = _radius_at(samples, lo, tol), _radius_at(samples, hi, tol)
                semi = abs(f.Surface.SemiAngle)
                for sg in segs:
                    if sg.kind == "cone" and abs(sg.z0 - lo) <= POS_TOL and abs(sg.z1 - hi) <= POS_TOL:
                        sg.span += span
                        sg.faces.append(i)
                        break
                else:
                    segs.append(_Seg("cone", lo, hi, r0, r1, span, [i], semi))
        full = [sg for sg in segs if sg.span >= FULL_TURN]
        if any(sg.span < FULL_TURN and sg.kind == "cyl" for sg in segs) and not full:
            continue  # half bores: slot ends, notches, inside fillets
        full.sort(key=lambda sg: sg.z0)
        stacks: List[List[_Seg]] = []
        for sg in full:
            if stacks and sg.z0 <= stacks[-1][-1].z1 + POS_TOL:
                stacks[-1].append(sg)
            else:
                stacks.append([sg])
        for st in stacks:
            h = _read_stack(App, solid, d, o, st)
            if h is None:
                continue
            for sg in st:
                h.faces.update(sg.faces)
            used.update(h.faces)
            holes.append(h)
    # floors and shoulders: flat faces bounded only by circles on a hole's axis
    for h in holes:
        for i in list(h.faces):
            for j, _e in topo.neighbors[i]:
                if j in used or _kind(faces[j]) != "Plane":
                    continue
                n = faces[j].normalAt(0, 0)
                if abs(abs(n.dot(h.axis)) - 1.0) > 1e-6:
                    continue
                circles = all(type(e.Curve).__name__ == "Circle" for e in faces[j].Edges)
                if circles and all(_on_axis(e, h) for e in faces[j].Edges):
                    h.faces.add(j)
                    used.add(j)
                elif h.entry_face is None and _touches_entry(faces[j], h):
                    h.entry_face = j
        if h.entry_face is None:
            for i in h.faces:
                for j, _e in topo.neighbors[i]:
                    if j not in h.faces and _touches_entry(faces[j], h):
                        h.entry_face = j
                        break
                if h.entry_face is not None:
                    break
    return holes, used, notes


def _on_axis(edge, h: Hole) -> bool:
    curve = edge.Curve
    c = curve.Location if hasattr(curve, "Location") else curve.Center  # Center is deprecated in FreeCAD 26.3
    q = c - h.entry
    return (q - h.axis * q.dot(h.axis)).Length <= 1e-4


def _touches_entry(face, h: Hole) -> bool:
    try:
        return face.distToShape(_vertex(h.entry))[0] <= max(1e-4, 0.01 * h.diameter) + h.diameter
    except Exception:
        return False


def _vertex(p):
    import Part  # type: ignore

    return Part.Vertex(p)


def _read_stack(App, solid, d, o, st: List[_Seg]) -> Optional[Hole]:
    lo, hi = st[0].z0, st[-1].z1
    rmax = max(max(sg.r0, sg.r1) for sg in st)
    eps = max(1e-3, 0.01 * rmax)

    def at(z):
        return o + d * z

    for sg in st:  # the inside of a hole is empty
        zm = 0.5 * (sg.z0 + sg.z1)
        if solid.isInside(at(zm), 1e-7, True):
            return None
    open_lo = not solid.isInside(at(lo - eps), 1e-7, True)
    open_hi = not solid.isInside(at(hi + eps), 1e-7, True)
    if not open_lo and not open_hi:
        return None  # a closed cavity
    h = Hole()
    r_lo = st[0].r0
    r_hi = st[-1].r1
    if open_lo and open_hi:
        h.through = True
        if r_hi > r_lo + POS_TOL:
            from_hi = True
        elif r_lo > r_hi + POS_TOL:
            from_hi = False
        else:  # plain through hole: drilled from the side that faces up (+Z, then +Y, then +X)
            from_hi = (d.z, d.y, d.x) >= (0.0, 0.0, 0.0)
    else:
        from_hi = open_hi
    if from_hi:
        segs = [_Seg(sg.kind, hi - sg.z1, hi - sg.z0, sg.r1, sg.r0, sg.span, sg.faces, sg.semi) for sg in reversed(st)]
        h.entry, h.axis = at(hi), d * -1.0
    else:
        segs = [_Seg(sg.kind, sg.z0 - lo, sg.z1 - lo, sg.r0, sg.r1, sg.span, sg.faces, sg.semi) for sg in st]
        h.entry, h.axis = at(lo), App.Vector(d)
    h.length = hi - lo
    # read the stack from the entry: [chamfer] [counterbore | countersink] drill [point]
    i = 0
    if segs[i].kind == "cone" and segs[i].r0 > segs[i].r1 and i + 1 < len(segs) and segs[i + 1].kind == "cyl":
        cone, nxt = segs[i], segs[i + 1]
        if len(segs) > i + 2 and segs[i + 2].kind == "cyl" and nxt.r0 > segs[i + 2].r0 + POS_TOL:
            h.entry_chamfer = {"size": r(cone.r0 - cone.r1, 4), "angle": r(2 * math.degrees(cone.semi), 3)}
            i += 1
        elif cone.r0 >= rec.COUNTERSINK_RATIO * nxt.r0:
            h.head = {"type": "countersink", "diameter": 2 * cone.r0, "angle": 2 * math.degrees(cone.semi),
                      "depth": cone.z1 - cone.z0}
            i += 1
        else:
            h.entry_chamfer = {"size": r(cone.r0 - cone.r1, 4), "angle": r(2 * math.degrees(cone.semi), 3)}
            i += 1
    if h.head is None and i + 1 < len(segs) and segs[i].kind == "cyl" and segs[i + 1].kind == "cyl" \
            and segs[i].r0 > segs[i + 1].r0 + POS_TOL:
        h.head = {"type": "counterbore", "diameter": 2 * segs[i].r0, "depth": segs[i].z1}
        i += 1
    if i >= len(segs) or segs[i].kind != "cyl":
        return None
    drill = segs[i]
    h.diameter = 2 * drill.r0
    rest = segs[i + 1:]
    if not h.through:
        h.depth = drill.z1
        if rest and rest[-1].kind == "cone" and rest[-1].r1 <= max(1e-3, 0.02 * drill.r0) and len(rest) == 1:
            h.drill_point = r(2 * math.degrees(rest[-1].semi), 2)
            rest = []
    if rest:
        h.type = "stepped"
        h.steps = [{"diameter": r(2 * sg.r0, 4) if sg.kind == "cyl" else None, "kind": sg.kind,
                    "from": r(sg.z0, 4), "to": r(sg.z1, 4)} for sg in segs]
    elif h.head:
        h.type = "counterbored" if h.head["type"] == "counterbore" else "countersunk"
    return h


# ----------------------------------------------------------------------------------------------
# fillets and chamfers
# ----------------------------------------------------------------------------------------------

def find_fillets(topo: Topo, skip: Set[int]) -> List[Dict[str, Any]]:
    out: Dict[Tuple, Dict[str, Any]] = {}
    for i, f in enumerate(topo.faces):
        if i in skip:
            continue
        k = _kind(f)
        if k not in ("Cylinder", "Toroid", "Sphere"):
            continue
        if k == "Cylinder":
            u0, u1, _v0, _v1 = f.ParameterRange
            if u1 - u0 >= math.pi - 1e-3:
                continue
            radius = f.Surface.Radius
        elif k == "Toroid":
            radius = f.Surface.MinorRadius
        else:
            radius = f.Surface.Radius
        smooth = {j for j, e in topo.neighbors[i] if topo.edge_kind(i, j, e) == "smooth"}
        if len(smooth) < 2:
            continue
        concave = topo.concave_surface(i) if k != "Sphere" else False
        key = (round(radius, 4), concave, k)
        g = out.setdefault(key, {"radius": r(radius, 4), "kind": "inside" if concave else "outside",
                                 "shape": {"Cylinder": "edge", "Toroid": "round edge"}.get(k, "corner"),
                                 "faces": set()})
        g["faces"].add(i)
    rows = []
    for g in out.values():
        idx = g.pop("faces")
        g["count"] = len(idx)
        g["faces"] = _names(idx)
        rows.append(g)
    rows.sort(key=lambda g: (g["shape"] != "edge", g["radius"]))
    return rows


def _line(e) -> bool:
    return type(e.Curve).__name__ in ("Line", "LineSegment")


def find_chamfers(App, topo: Topo, skip: Set[int]) -> List[Dict[str, Any]]:
    out: Dict[Tuple, Dict[str, Any]] = {}
    for i, f in enumerate(topo.faces):
        if i in skip or _kind(f) != "Plane":
            continue
        nf = f.normalAt(0, 0)
        lines = [e for e in f.OuterWire.Edges if _line(e)]
        best = None
        for a in range(len(lines)):
            for b in range(a + 1, len(lines)):
                ea, eb = lines[a], lines[b]
                da = (ea.Vertexes[-1].Point - ea.Vertexes[0].Point).normalize()
                db = (eb.Vertexes[-1].Point - eb.Vertexes[0].Point).normalize()
                if da.cross(db).Length > 1e-6:
                    continue
                q = eb.Vertexes[0].Point - ea.Vertexes[0].Point
                w = (q - da * q.dot(da)).Length
                if w < 1e-6:
                    continue
                score = min(ea.Length, eb.Length)
                if best is None or score > best[0]:
                    best = (score, ea, eb, w)
        if best is None:
            continue
        _s, ea, eb, w = best
        if w > 0.5 * min(ea.Length, eb.Length):
            continue
        na = nb = None
        ja = jb = None
        for j, e in topo.neighbors[i]:
            if e.isSame(ea):
                ja = j
            elif e.isSame(eb):
                jb = j
        if ja is None or jb is None or ja == jb:
            continue
        if topo.edge_kind(i, ja, ea) != "convex" or topo.edge_kind(i, jb, eb) != "convex":
            continue
        pa = ea.valueAt(0.5 * (ea.FirstParameter + ea.LastParameter))
        pb = eb.valueAt(0.5 * (eb.FirstParameter + eb.LastParameter))
        na, nb = topo.normal_at(ja, pa), topo.normal_at(jb, pb)
        if na.dot(nf) <= 1e-6 or nb.dot(nf) <= 1e-6 or na.dot(nb) > 0.5:
            continue
        wa = topo.faces[ja].Area / max(ea.Length, 1e-9)
        wb = topo.faces[jb].Area / max(eb.Length, 1e-9)
        if w > 0.5 * min(wa, wb):
            continue
        alpha = math.acos(max(-1.0, min(1.0, nf.dot(na))))
        beta = math.acos(max(-1.0, min(1.0, nf.dot(nb))))
        gamma = alpha + beta
        if math.sin(gamma) < 1e-6:
            continue
        leg_a = w * math.sin(beta) / math.sin(gamma)
        leg_b = w * math.sin(alpha) / math.sin(gamma)
        legs = sorted([r(leg_a, 3), r(leg_b, 3)])
        angle = r(math.degrees(min(alpha, beta)), 2)
        key = (legs[0], legs[1])
        g = out.setdefault(key, {"size": legs[0] if legs[0] == legs[1] else legs,
                                 "angle": 45.0 if legs[0] == legs[1] else angle, "faces": set()})
        g["faces"].add(i)
    rows = []
    for g in out.values():
        idx = g.pop("faces")
        g["count"] = len(idx)
        g["faces"] = _names(idx)
        rows.append(g)
    # conical chamfers on round edges (not part of a hole)
    cones: Dict[Tuple, Dict[str, Any]] = {}
    for i, f in enumerate(topo.faces):
        if i in skip or _kind(f) != "Cone":
            continue
        semi = abs(f.Surface.SemiAngle)
        d = _canon(App, f.Surface.Axis)
        lo, hi, samples = _axial_extent(f, f.Surface.Apex, d)
        axial = hi - lo
        radial = abs(_radius_at(samples, hi, 1e-4 + 1e-3 * axial) - _radius_at(samples, lo, 1e-4 + 1e-3 * axial))
        rmax = max(rad for _z, rad in samples)
        if axial <= 0 or math.hypot(axial, radial) > 0.25 * rmax:
            continue
        if any(topo.edge_kind(i, j, e) == "smooth" for j, e in topo.neighbors[i]):
            continue
        key = (r(axial, 3), r(radial, 3))
        g = cones.setdefault(key, {"size": [r(radial, 3), r(axial, 3)] if abs(axial - radial) > 1e-3 else r(axial, 3),
                                   "angle": r(math.degrees(semi), 2), "on": "round edge", "faces": set()})
        g["faces"].add(i)
    for g in cones.values():
        idx = g.pop("faces")
        g["count"] = len(idx)
        g["faces"] = _names(idx)
        rows.append(g)
    return rows


# ----------------------------------------------------------------------------------------------
# pockets, slots, cut-outs, bosses
# ----------------------------------------------------------------------------------------------

def _frame(App, face, n):
    lines = [e for e in face.OuterWire.Edges if _line(e)]
    if lines:
        e = max(lines, key=lambda x: x.Length)
        x = (e.Vertexes[-1].Point - e.Vertexes[0].Point)
        x = x - n * x.dot(n)
        x.normalize()
    else:
        x = App.Vector(1, 0, 0) if abs(n.x) < 0.9 else App.Vector(0, 1, 0)
        x = x - n * x.dot(n)
        x.normalize()
    return x, n.cross(x)


def _extent(App, shapes, x, y) -> Tuple[float, float]:
    us, vs = [], []
    for s in shapes:
        for e in s.Edges:
            try:
                pts = e.discretize(Number=9) if e.Length > 1e-9 else [e.Vertexes[0].Point]
            except Exception:
                pts = [v.Point for v in e.Vertexes]
            for p in pts:
                us.append(p.dot(x))
                vs.append(p.dot(y))
    return (max(us) - min(us), max(vs) - min(vs)) if us else (0.0, 0.0)


def _wall_kind(topo: Topo, i: int, j: int, e) -> str:
    k = topo.edge_kind(i, j, e)
    if k == "smooth":  # a floor fillet: concave if the fillet is
        f = topo.faces[j]
        if _kind(f) in ("Cylinder", "Toroid", "Cone") and topo.concave_surface(j):
            return "concave"
        return "convex"
    return k


def _walls_shape(App, topo: Topo, walls: Set[int], n) -> Dict[str, Any]:
    """Two parallel flat walls facing each other (a slot), their gap, and the corner/end radii."""
    planes = [j for j in walls if _kind(topo.faces[j]) == "Plane"
              and abs(topo.faces[j].normalAt(0, 0).dot(n)) < 1e-6]
    cyls = [j for j in walls if _kind(topo.faces[j]) == "Cylinder"
            and topo.faces[j].Surface.Axis.cross(n).Length < 1e-6]
    out: Dict[str, Any] = {}
    radii = sorted({round(topo.faces[j].Surface.Radius, 4) for j in cyls})
    if radii:
        out["radii"] = radii
    best = None
    for a in range(len(planes)):
        for b in range(a + 1, len(planes)):
            fa, fb = topo.faces[planes[a]], topo.faces[planes[b]]
            na, nb = fa.normalAt(0, 0), fb.normalAt(0, 0)
            if na.dot(nb) > -1 + 1e-6:
                continue
            gap = abs((fb.Vertexes[0].Point - fa.Vertexes[0].Point).dot(na))
            if best is None or gap < best:
                best = gap
    if best is not None:
        out["gap"] = best
    out["planes"], out["cylinders"] = len(planes), len(cyls)
    return out


def find_pockets(App, topo: Topo, skip: Set[int]) -> Tuple[List[Dict[str, Any]], Set[int]]:
    rows: List[Dict[str, Any]] = []
    wall_faces: Set[int] = set()
    for i, f in enumerate(topo.faces):
        if i in skip or _kind(f) != "Plane":
            continue
        n = f.normalAt(0, 0)
        outer = f.OuterWire
        walls: Set[int] = set()
        convex = 0
        concave = 0
        for j, e in topo.neighbors[i]:
            if not any(e.isSame(x) for x in outer.Edges):
                continue
            k = _wall_kind(topo, i, j, e)
            if k == "concave":
                concave += 1
                walls.add(j)
            else:
                convex += 1
        if not walls or (convex and len(walls) < 2) or walls <= skip:
            continue
        p0 = f.Vertexes[0].Point
        # the walls must rise to a face parallel to the floor (the part's face around the pocket's mouth);
        # otherwise the "floor" is a wall of some other feature
        tops = []
        for j in walls:
            for k, _e in topo.neighbors[j]:
                if k == i or k in walls or _kind(topo.faces[k]) != "Plane":
                    continue
                if topo.faces[k].normalAt(0, 0).dot(n) > 1 - 1e-6:
                    hgt = (topo.faces[k].Vertexes[0].Point - p0).dot(n)
                    if hgt > 1e-6:
                        tops.append(hgt)
        if not tops:
            continue
        heights = tops
        depth = max(heights)
        x, y = _frame(App, f, n)
        lx, ly = _extent(App, [f], x, y)
        shape = _walls_shape(App, topo, walls, n)
        row: Dict[str, Any] = {"floor": _fn(i), "open": convex > 0, "depth": r(depth, 4),
                               "size": [r(max(lx, ly), 4), r(min(lx, ly), 4)], "floor_area": r(f.Area, 3),
                               "normal": rv(n), "walls": _names(walls)}
        if min(heights) < depth - 1e-4:
            row["depth_min"] = r(min(heights), 4)
        if shape.get("radii"):
            row["corner_radii"] = shape["radii"]
        gap = shape.get("gap")
        length = max(lx, ly)
        if gap is not None and gap <= 0.5 * length + 1e-9 and abs(gap - min(lx, ly)) <= 1e-3 + 0.02 * gap:
            row["kind"] = "slot"
            row["width"] = r(gap, 4)
            row["length"] = r(length + (gap if shape.get("cylinders") and not convex and
                                         abs(shape["radii"][-1] * 2 - gap) < 1e-3 else 0.0), 4)
        else:
            row["kind"] = "pocket"
        rows.append(row)
        wall_faces |= walls
    rows.sort(key=lambda w: (w["kind"], -w["depth"]))
    return rows, wall_faces


def find_openings(App, topo: Topo, skip: Set[int], pocket_walls: Set[int]) -> Tuple[List[Dict[str, Any]],
                                                                                   List[Dict[str, Any]]]:
    """Through cut-outs (inner loops with convex edges) and bosses (inner loops with concave edges)."""
    cutouts: Dict[frozenset, Dict[str, Any]] = {}
    bosses: List[Dict[str, Any]] = []
    for i, f in enumerate(topo.faces):
        if _kind(f) != "Plane" or i in skip:
            continue
        n = f.normalAt(0, 0)
        for w in f.Wires:
            if w.isSame(f.OuterWire):
                continue
            walls: Set[int] = set()
            kinds = set()
            for j, e in topo.neighbors[i]:
                if any(e.isSame(x) for x in w.Edges):
                    walls.add(j)
                    kinds.add(_wall_kind(topo, i, j, e))
            if not walls or walls <= skip:
                continue
            x, y = _frame(App, f, n)
            lx, ly = _extent(App, [w], x, y)
            if kinds == {"convex"}:
                if walls & pocket_walls:
                    continue
                key = frozenset(walls)
                if key in cutouts:
                    cutouts[key]["faces"].append(_fn(i))
                    continue
                depth = max(abs((v.Point - f.Vertexes[0].Point).dot(n)) for j in walls for v in topo.faces[j].Vertexes)
                shape = _walls_shape(App, topo, walls, n)
                row: Dict[str, Any] = {"in": _fn(i), "faces": [_fn(i)], "size": [r(max(lx, ly), 4), r(min(lx, ly), 4)],
                                       "depth": r(depth, 4), "walls": _names(walls)}
                gap = shape.get("gap")
                if gap is not None and abs(gap - min(lx, ly)) <= 1e-3 + 0.02 * gap and gap <= 0.5 * max(lx, ly):
                    row["kind"] = "slot"
                    row["width"] = r(gap, 4)
                    row["length"] = r(max(lx, ly), 4)
                elif shape["planes"] == 4 and (shape["cylinders"] in (0, 4)):
                    row["kind"] = "rectangular"
                else:
                    row["kind"] = "cutout"
                if shape.get("radii"):
                    row["corner_radii"] = shape["radii"]
                cutouts[key] = row
            elif kinds == {"concave"}:
                top = None
                for j in walls:
                    for k2, _e2 in topo.neighbors[j]:
                        if k2 == i or k2 in walls or _kind(topo.faces[k2]) != "Plane":
                            continue
                        nk = topo.faces[k2].normalAt(0, 0)
                        if nk.dot(n) > 1 - 1e-6:
                            hgt = (topo.faces[k2].Vertexes[0].Point - f.Vertexes[0].Point).dot(n)
                            if hgt > 1e-6 and (top is None or hgt > top[0]):
                                top = (hgt, k2)
                row = {"on": _fn(i), "size": [r(max(lx, ly), 4), r(min(lx, ly), 4)], "walls": _names(walls)}
                cyl = [j for j in walls if _kind(topo.faces[j]) == "Cylinder"]
                if cyl and len(cyl) == len(walls) and len({round(topo.faces[j].Surface.Radius, 4) for j in cyl}) == 1:
                    row["kind"] = "cylindrical"
                    row["diameter"] = r(2 * topo.faces[cyl[0]].Surface.Radius, 4)
                else:
                    row["kind"] = "boss"
                if top is not None:
                    row["height"] = r(top[0], 4)
                    row["top"] = _fn(top[1])
                bosses.append(row)
    return list(cutouts.values()), bosses


def find_thin_walls(topo: Topo, min_wall: float) -> List[Dict[str, Any]]:
    planes = [(i, f, f.normalAt(0, 0)) for i, f in enumerate(topo.faces) if _kind(f) == "Plane"]
    out = []
    for a in range(len(planes)):
        i, fa, na = planes[a]
        for b in range(a + 1, len(planes)):
            j, fb, nb = planes[b]
            if na.dot(nb) > -1 + 1e-6:
                continue
            t = (fa.Vertexes[0].Point - fb.Vertexes[0].Point).dot(na)
            if not 1e-6 < t < min_wall:
                continue
            bb = fa.BoundBox
            bb.enlarge(min_wall)
            if not bb.intersect(fb.BoundBox):
                continue
            try:
                dist = fa.distToShape(fb)[0]
            except Exception:
                continue
            if abs(dist - t) <= 1e-6:
                out.append({"thickness": r(t, 4), "faces": [_fn(i), _fn(j)]})
    out.sort(key=lambda w: w["thickness"])
    return out


# ----------------------------------------------------------------------------------------------
# putting it together
# ----------------------------------------------------------------------------------------------

def _hole_rows(App, holes: List[Hole], assume_tapped: bool) -> List[Dict[str, Any]]:
    groups: Dict[Tuple, List[Hole]] = {}
    for h in holes:
        groups.setdefault(h.signature(), []).append(h)
    rows = []
    for n, (_sig, hs) in enumerate(sorted(groups.items(), key=lambda kv: (-len(kv[1]), -kv[1][0].diameter)), start=1):
        h = hs[0]
        row: Dict[str, Any] = {"id": "H%d" % n, "count": len(hs), "type": h.type, "diameter": r(h.diameter, 4),
                               "through": h.through}
        if not h.through:
            row["depth"] = r(h.depth or 0.0, 4)
        if h.drill_point:
            row["drill_point"] = h.drill_point
        if h.head:
            head = {"type": h.head["type"], "diameter": r(h.head["diameter"], 4), "depth": r(h.head["depth"], 4)}
            if h.head.get("angle"):
                head["angle"] = r(h.head["angle"], 2)
            row["head"] = head
        if h.entry_chamfer:
            row["entry_chamfer"] = h.entry_chamfer
        if h.steps:
            row["steps"] = h.steps
        row["axis"] = rv(h.axis)
        if h.type != "stepped":
            best, others = rec.pick_standard(h.diameter, h.through, row.get("head"))
            if best is not None:
                row["standard"] = best["label"]
                row["_match"] = best
                if best["kind"] == "tapped":
                    row["kind"] = "tapped" if assume_tapped else "plain"
                else:
                    row["kind"] = "clearance"
                if best.get("head_standard"):
                    row["head"]["standard"] = best["head_standard"]
                if others:
                    row["also"] = others
            else:
                row["kind"] = "plain"
        else:
            row["kind"] = "plain"
        pts = [h2.entry for h2 in hs]
        row["positions"] = [rv(p) for p in pts]
        pattern = rec.find_pattern([(p.x, p.y, p.z) for p in pts], (h.axis.x, h.axis.y, h.axis.z))
        if pattern:
            row["pattern"] = pattern
        row["faces"] = _names(set().union(*[h2.faces for h2 in hs]))
        row["_holes"] = hs
        rows.append(row)
    return rows


def _hole_text(row: Dict[str, Any]) -> str:
    what = row.get("standard") or "%s mm" % rec._fmt(row["diameter"])
    if row["type"] in ("counterbored", "countersunk"):
        what += ", " + row["type"]
    what += ", through" if row["through"] else ", %s deep" % rec._fmt(row["depth"])
    pat = rec.describe_pattern(row.get("pattern"))
    return "%d x %s%s" % (row["count"], what, (", " + pat) if pat else "")


def recognize(App, shape, min_wall: Optional[float] = None, assume_tapped: bool = True,
              kinds: Optional[Set[str]] = None) -> Dict[str, Any]:
    """The features of a one-solid shape; ``kinds`` (recognition_more.KINDS) limits what is looked for
    (holes are always found, so other features skip their faces). ``_topo`` holds the faces read."""
    solids = shape.Solids
    if not solids:
        raise ToolError("the object has no solid to recognise features on")
    if len(solids) > 1:
        raise ToolError("the object is %d solids; recognise features on one solid at a time" % len(solids))
    solid = solids[0]
    if len(solid.Faces) > MAX_FACES:
        raise ToolError("the solid has %d faces; feature recognition handles up to %d" % (len(solid.Faces), MAX_FACES))
    topo = Topo(App, solid)
    holes, hole_faces, notes = find_holes(App, topo)
    hole_rows = _hole_rows(App, holes, assume_tapped)
    want = (lambda k: True) if kinds is None else (lambda k: k in kinds)
    fillets = find_fillets(topo, hole_faces) if want("fillets") else []
    chamfers = find_chamfers(App, topo, hole_faces) if want("chamfers") else []
    pockets, pocket_walls = find_pockets(App, topo, hole_faces) if want("pockets") or want("cutouts") or \
        want("bosses") else ([], set())
    cutouts, bosses = find_openings(App, topo, hole_faces, pocket_walls) if want("cutouts") or want("bosses") \
        else ([], [])
    if not want("pockets"):
        pockets = []
    if not want("cutouts"):
        cutouts = []
    if not want("bosses"):
        bosses = []
    out: Dict[str, Any] = {"faces": len(topo.faces), "holes": hole_rows, "_topo": topo}
    summary = [_hole_text(h) for h in hole_rows] if want("holes") else []
    if fillets:
        out["fillets"] = fillets
        summary.append("fillets " + ", ".join("%d x R%s" % (f["count"], rec._fmt(f["radius"])) for f in fillets))
    if chamfers:
        out["chamfers"] = chamfers
        summary.append("chamfers " + ", ".join(
            "%d x %s" % (c["count"], rec._fmt(c["size"]) if not isinstance(c["size"], list)
                         else "x".join(rec._fmt(s) for s in c["size"])) for c in chamfers))
    slots = [p for p in pockets if p["kind"] == "slot"] + [c for c in cutouts if c["kind"] == "slot"]
    for p in pockets:
        summary.append("%s%s %s x %s, %s deep (floor %s)" % ("open " if p["open"] else "", p["kind"],
                                                           rec._fmt(p["size"][0]), rec._fmt(p["size"][1]),
                                                           rec._fmt(p["depth"]), p["floor"]))
    if pockets:
        out["pockets"] = pockets
    if cutouts:
        out["cutouts"] = cutouts
        for c in cutouts:
            summary.append("through %s %s x %s in %s" % (c["kind"], rec._fmt(c["size"][0]), rec._fmt(c["size"][1]),
                                                         c["in"]))
    if bosses:
        out["bosses"] = bosses
        for b in bosses:
            summary.append("%s boss %s%s on %s" % ("round" if b["kind"] == "cylindrical" else "a",
                                                  ("D%s" % rec._fmt(b["diameter"])) if b.get("diameter") else
                                                  "%s x %s" % (rec._fmt(b["size"][0]), rec._fmt(b["size"][1])),
                                                  (", %s high" % rec._fmt(b["height"])) if b.get("height") else "",
                                                  b["on"]))
    if slots:
        out["slot_count"] = len(slots)
    if min_wall and want("thin_walls"):
        walls = find_thin_walls(topo, float(min_wall))
        out["thin_walls"] = walls
        if walls:
            summary.append("%d wall(s) thinner than %s mm (thinnest %s)" % (len(walls), rec._fmt(min_wall),
                                                                            rec._fmt(walls[0]["thickness"])))
    if notes:
        out["notes"] = notes
    out["summary"] = summary
    return out


def _public(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{k: v for k, v in row.items() if not k.startswith("_")} for row in rows]


# ----------------------------------------------------------------------------------------------
# recording holes for fasten and drawings
# ----------------------------------------------------------------------------------------------

def hole_record(obj, row: Dict[str, Any], face: Optional[str]) -> Dict[str, Any]:
    """A CopilotHoles record like the hole tool writes, for one group of recognised holes."""
    from .hole_tools import resolve_spec

    match = row.get("_match")
    a: Dict[str, Any] = {}
    if match is not None and row.get("kind") in ("clearance", "tapped"):
        a["size"] = match["size"]
        a["kind"] = row["kind"]
        if row["kind"] == "clearance":
            a["fit"] = match["fit"]
    else:
        a["kind"] = "plain"
        a["diameter"] = row["diameter"]
    if row["through"]:
        a["through_all"] = True
    else:
        a["depth"] = row["depth"]
        if row.get("drill_point"):
            a["drill_point"] = "angled"
    head = row.get("head")
    if head:
        a["head"] = head["type"]
        a["head_diameter"] = head["diameter"]
        if head["type"] == "counterbore":
            a["head_depth"] = head["depth"]
        else:
            a["countersink_angle"] = head.get("angle")
    spec = resolve_spec(a)
    out = spec.summary()
    out.update({"object": obj.Name, "axis": row["axis"], "positions": row["positions"], "recognized": row["id"],
                "source": SOURCE})
    if face:
        out["face"] = face
    if row.get("standard"):
        out["recognized_as"] = row["standard"]
    return out


def _write_report(ctx: FreeCADContext, target: str, out: Dict[str, Any], title: str) -> str:
    import os

    from .io_tools import resolve_path

    path = resolve_path(ctx, target)
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".csv", ".md", ".markdown"):
        raise ToolError("write the report to a .csv or .md file")
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    text = rm.report_csv(out) if ext == ".csv" else rm.report_markdown(out, title)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    return path


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "recognize_features",
        """
        Find the features of a solid without a feature history (a STEP import): holes (through or blind;
        simple, counterbored, countersunk; diameter, depth, axis, matched to ISO/ASME tables as 'M6
        clearance (normal)' or 'M8 tap drill', grouped with their pattern: row, grid or PCD), fillets and
        chamfers with their sizes, pockets, slots and through cut-outs with depth and floor face, bosses,
        and with min_wall the walls thinner than that; the material around each hole; the part's kind
        (turned with its diameters and grooves, sheet metal with thickness and bends, plate, prismatic)
        and its stock. Everything is reported by face name. Read only; record_recognized_holes makes the
        holes usable by fasten and drawings.
        """,
        {
            "object": string("The solid."),
            "min_wall": num("Also list walls thinner than this (mm), e.g. 1.", minimum=0),
            "only": array({"type": "string", "enum": list(rm.KINDS)}, "Look for just these."),
            "face": string("Which feature has this face, e.g. 'Face12'."),
            "datum": enum("Hole positions also from the bounding box corner or centre.", ["corner", "center"]),
            "pull": vec3("Mould or casting pull direction: faces without draft, and undercuts."),
            "min_draft": num("Least draft, degrees (default 1).", minimum=0),
            "mate": string("A mating part: which holes line up with its holes, and whether they fit."),
            "report": string("Write a .csv or .md feature list."),
        },
        required=["object"],
        category="inspect",
    )
    def recognize_features(ctx: FreeCADContext, a: Dict[str, Any]):
        obj = ctx.get_shape_obj(a["object"])
        kinds = rm.check_only(a.get("only"))
        shape = ctx.shape_of(obj)
        out = recognize(ctx.App, shape, a.get("min_wall"), kinds=kinds)
        topo = out.pop("_topo")
        want = (lambda k: True) if kinds is None else (lambda k: k in kinds)
        notes = out.pop("notes", [])
        summary = out.pop("summary")
        if want("holes"):
            rm.walls_of(topo, out["holes"])
            notes += [n for n in (rm.hole_wall_note(row) for row in out["holes"]) if n]
        if a.get("datum"):
            bb = shape.BoundBox
            origin = rm.datum_point(a["datum"], ((bb.XMin, bb.YMin, bb.ZMin), (bb.XMax, bb.YMax, bb.ZMax)))
            out["datum"] = [r(c, 4) for c in origin]
            for row in out["holes"]:
                row["from_datum"] = rm.from_datum(row["positions"], origin)
        if a.get("mate"):
            other = ctx.get_shape_obj(a["mate"])
            if other.Name == obj.Name:
                raise ToolError("mate: give another part")
            theirs = recognize(ctx.App, ctx.shape_of(other), kinds=set())
            theirs.pop("_topo")
            m = rm.match_holes(out["holes"], theirs["holes"])
            out["mate"] = dict([("object", other.Name)] + list(m.items()))
            summary.append("with %s: %s" % (other.Label, m["text"]))
        if want("part"):
            part = rm.part_of(ctx.App, topo)
            out["part"] = part
            text = "%s part, %s" % (part["kind"].replace("_", " "), part["stock"]["text"])
            if part.get("turned"):
                text = rm.describe_profile(part["turned"]) + "; " + part["stock"]["text"]
            elif part.get("bends"):
                text += "; %s thick, %d bend(s)" % (rm._fmt(part["thickness"]), sum(b["count"] for b in part["bends"]))
            summary.append(text)
        if a.get("pull"):
            d = rm.draft_of(ctx.App, topo, a["pull"], float(a.get("min_draft", 1.0)))
            out["draft"] = d
            summary.append(d["text"])
        if not want("holes"):
            out.pop("holes")
        else:
            out["holes"] = _public(out["holes"])
        if a.get("face"):
            hits = rm.features_with_face(out, a["face"])
            out["face"] = {"face": a["face"], "features": hits}
            summary.insert(0, "%s: %s" % (a["face"], "; ".join(
                "%s %s" % (h["feature"], h["id"]) for h in hits) or "a plain face, not part of a feature found"))
        if notes:
            out["notes"] = notes
        out["summary"] = summary
        result = dict([("object", obj.Name)] + list(out.items()))
        if a.get("report"):
            result["report"] = _write_report(ctx, a["report"], result, obj.Label)
        return result

    @reg.tool(
        "record_recognized_holes",
        """
        Record the holes recognize_features finds in a solid as hole tool records (CopilotHoles) on
        the object, without changing its geometry: fasten can then put screws into them and drawings
        give them hole callouts. Tap drill holes are recorded as tapped unless tapped=false.
        """,
        {
            "object": string("The solid."),
            "holes": array({"type": "string"}, "Only these groups, e.g. ['H1', 'H3'] (ids from recognize_features)."),
            "tapped": boolean("Record holes of a tap drill diameter as tapped.", default=True),
        },
        required=["object"],
        mutates=True,
        category="modify",
    )
    def record_recognized_holes(ctx: FreeCADContext, a: Dict[str, Any]):
        obj = ctx.get_shape_obj(a["object"])
        existing = getattr(obj, HOLE_PROPERTY, None)
        if existing:
            try:
                data = json.loads(existing)
            except ValueError:
                data = None
            if not (isinstance(data, dict) and data.get("source") == SOURCE):
                raise ToolError("%s already has hole records from the hole tool; its holes are known" % obj.Name)
        found = recognize(ctx.App, ctx.shape_of(obj), None, bool(a.get("tapped", True)))
        rows = found["holes"]
        wanted = [str(x).strip().upper() for x in a.get("holes") or []]
        if wanted:
            ids = {row["id"] for row in rows}
            bad = [w for w in wanted if w not in ids]
            if bad:
                raise ToolError("no hole group %s; recognize_features found %s" % (", ".join(bad), ", ".join(
                    sorted(ids)) or "no holes"))
            rows = [row for row in rows if row["id"] in wanted]
        if not rows:
            raise ToolError("%s has no holes to record" % obj.Name)
        records = []
        for row in rows:
            h = row["_holes"][0]
            face = _fn(h.entry_face) if h.entry_face is not None else None
            records.append(hole_record(obj, row, face))
        if HOLE_PROPERTY not in obj.PropertiesList:
            obj.addProperty("App::PropertyString", HOLE_PROPERTY, "Copilot",
                            "Holes recorded by OpenFillet (JSON): here recognised on the geometry")
        setattr(obj, HOLE_PROPERTY, json.dumps({"source": SOURCE, "holes": records}, separators=(",", ":")))
        return {"object": obj.Name, "recorded": [{"id": rec_["recognized"], "count": len(rec_["positions"]),
                                                  "kind": rec_["kind"], "size": rec_["size"],
                                                  "callout": rec_["callout"]} for rec_ in records],
                "property": HOLE_PROPERTY,
                "next": "fasten puts screws into them; drawings give them hole callouts"}
