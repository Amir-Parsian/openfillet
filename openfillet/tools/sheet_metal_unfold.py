"""Unfold a bent sheet metal solid that was not made with the sheet_metal tool: an imported STEP of a
bent part, or a sheet_metal part changed afterwards (holes drilled with ``hole``, cuts).

The solid must be a sheet of constant thickness: flat faces joined by cylindrical bends. One side of
the sheet (its *skin*) is the set of faces that meet the largest flat face smoothly, edge to edge; the
other side and the cut edges meet it at sharp edges. The skin is walked from that face as a tree.
Every flat face is moved rigidly into the plane of the first; every bend is unrolled into a strip as
long as its bend allowance (from the K-factor), and the faces beyond it follow. The flat pattern is the
union of those pieces, seen from the skin side.

The thickness is the distance from the largest flat face to the face opposite it. A solid whose
volume is not what a sheet of that thickness with those faces would have is refused: it is not sheet
metal (a machined block, a casting, a part with fillets or tapered walls).
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional, Tuple

from . import sheet_metal as sm
from .registry import ToolError

UNFOLD_PROPERTY = "CopilotUnfold"
TANGENT_TOL = 1e-5  # 1 - cos(angle) between the normals of two faces that meet smoothly
VOLUME_TOL = 0.005  # relative difference between the solid's volume and a sheet's, for sheet metal
MAX_FACES = 3000


def _fmt(x: float) -> str:
    return ("%.3f" % x).rstrip("0").rstrip(".")


def _kind(face) -> str:
    return type(face.Surface).__name__


def _normal_at(face, point):
    u, v = face.Surface.parameter(point)
    return face.normalAt(u, v)


def _mid(edge):
    return edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter))


class _Bend:
    def __init__(self) -> None:
        self.id = ""
        self.face = -1
        self.angle = 0.0  # degrees
        self.radius = 0.0  # inside radius
        self.up = True
        self.k = 0.0
        self.k_source = ""
        self.allowance = 0.0
        self.line: List[Tuple[float, float]] = []

    def note(self) -> str:
        return "%s %s %s\u00b0 R%s" % (self.id, "UP" if self.up else "DOWN", _fmt(self.angle), _fmt(self.radius))

    def row(self, t: float) -> Dict[str, Any]:
        kind = "hem" if self.angle > 179.0 else "flange"
        deduction = 2.0 * sm.setback(kind, self.angle, self.radius, t) - self.allowance
        out = {"id": self.id, "note": self.note(), "direction": "up" if self.up else "down",
               "angle": round(self.angle, 3), "inside_radius": round(self.radius, 4), "k_factor": round(self.k, 4),
               "k_source": self.k_source, "bend_allowance": round(self.allowance, 4),
               "bend_deduction": round(deduction, 4),
               "line": [[round(self.line[0][0], 4), round(self.line[0][1], 4)],
                        [round(self.line[1][0], 4), round(self.line[1][1], 4)]]}
        return out


class Unfolded:
    def __init__(self) -> None:
        self.flat: Any = None
        self.thickness = 0.0
        self.bends: List[_Bend] = []
        self.base_face = ""
        self.faces = 0
        self.volume = 0.0
        self.sheet_volume = 0.0
        self.notes: List[str] = []

    def data(self) -> Dict[str, Any]:
        """What is stored on the flat pattern object (and what export_flat_pattern needs)."""
        return {"version": 1, "thickness": round(self.thickness, 6), "base_face": self.base_face,
                "bends": [b.row(self.thickness) for b in self.bends]}


def _adjacency(faces) -> Dict[int, List[Tuple[int, Any]]]:
    """For every face index, its neighbours across shared edges: (index, edge)."""
    by_edge: Dict[int, List[Tuple[int, Any]]] = {}
    for i, f in enumerate(faces):
        for e in f.Edges:
            by_edge.setdefault(e.hashCode(), []).append((i, e))
    out: Dict[int, List[Tuple[int, Any]]] = {i: [] for i in range(len(faces))}
    for items in by_edge.values():
        for i, e in items:
            for j, e2 in items:
                if j != i and e.isSame(e2):
                    out[i].append((j, e))
    return out


def _smooth(fa, fb, edge) -> bool:
    if edge.Length < 1e-7:
        return False
    p = _mid(edge)
    try:
        na, nb = _normal_at(fa, p), _normal_at(fb, p)
    except Exception:  # pragma: no cover - a degenerate edge
        return False
    return na.dot(nb) > 1.0 - TANGENT_TOL


def _base_face(faces) -> int:
    planes = [i for i, f in enumerate(faces) if _kind(f) == "Plane"]
    if not planes:
        raise ToolError("the part has no flat faces, so it is not a bent sheet metal part")
    top = max(faces[i].Area for i in planes)
    best = [i for i in planes if faces[i].Area >= top * (1.0 - 1e-6)]

    def key(i):
        n = faces[i].normalAt(0, 0)
        return (round(n.z, 6), round(n.y, 6), round(n.x, 6))

    return max(best, key=key)


def _thickness(faces, base: int) -> float:
    f0 = faces[base]
    n0 = f0.normalAt(0, 0)
    p0 = f0.Vertexes[0].Point
    best = None
    for i, f in enumerate(faces):
        if i == base or _kind(f) != "Plane":
            continue
        n = f.normalAt(0, 0)
        if n.dot(n0) > -1.0 + 1e-6:
            continue
        d = (p0 - f.Vertexes[0].Point).dot(n0)
        if d <= 1e-6 or (best is not None and d >= best):
            continue
        if abs(f0.distToShape(f)[0] - d) <= 1e-6 * max(1.0, d):
            best = d
    if best is None:
        raise ToolError("no face lies opposite the largest flat face (%s) at a constant distance, so the part is not "
                        "a sheet" % ("Face%d" % (base + 1)))
    return best


def _snap_u(u: float, u0: float, u1: float) -> float:
    """``u`` moved by whole turns into [u0, u1] (or as close as it gets)."""
    best = u
    for k in (-2, -1, 0, 1, 2):
        c = u + 2.0 * math.pi * k
        if u0 - 1e-7 <= c <= u1 + 1e-7:
            return min(max(c, u0), u1)
        if abs(c - (u0 + u1) / 2) < abs(best - (u0 + u1) / 2):
            best = c
    return min(max(best, u0), u1)


class _Cyl:
    """A bend in the skin: its surface, the end it is entered from and how long it unrolls."""

    def __init__(self, face, t: float) -> None:
        s = face.Surface
        self.face = face
        self.axis = s.Axis
        self.center = s.Center
        self.r = s.Radius
        self.u0, self.u1, self.v0, self.v1 = face.ParameterRange
        self.theta = self.u1 - self.u0
        p = s.value((self.u0 + self.u1) / 2, (self.v0 + self.v1) / 2)
        radial = self._radial(p)
        self.concave = face.normalAt((self.u0 + self.u1) / 2, (self.v0 + self.v1) / 2).dot(radial) < 0
        self.inside = self.r if self.concave else self.r - t
        self.entry_u = self.u0
        self.w = None
        self.length = 0.0

    def _radial(self, p):
        q = p - self.center
        q = q - self.axis * q.dot(self.axis)
        return q.normalize() if q.Length > 1e-12 else q

    def u_of(self, p) -> float:
        u, _v = self.face.Surface.parameter(p)
        return _snap_u(u, self.u0, self.u1)

    def enter(self, p, length: float) -> None:
        u = self.u_of(p)
        self.entry_u = self.u0 if abs(u - self.u0) <= abs(u - self.u1) else self.u1
        sign = 1.0 if self.entry_u == self.u0 else -1.0
        self.w = self.axis.cross(self._radial(p)).multiply(sign)
        self.length = length

    def exit_u(self) -> float:
        return self.u1 if self.entry_u == self.u0 else self.u0

    def flatten(self, App, p):
        """``p`` on the bend, in the entering face's coordinates (before its transform)."""
        u, v = self.face.Surface.parameter(p)
        u = _snap_u(u, self.u0, self.u1)
        q = self.face.Surface.value(self.entry_u, v)
        frac = abs(u - self.entry_u) / self.theta if self.theta > 1e-12 else 0.0
        return q + App.Vector(self.w).multiply(frac * self.length)


def _rotation(App, center, axis, radians: float):
    return App.Placement(App.Vector(0, 0, 0), App.Rotation(axis, math.degrees(radians)), center).toMatrix()


def _translation(App, vec):
    m = App.Matrix()
    m.move(vec)
    return m


def _base_matrix(App, face):
    n = face.normalAt(0, 0)
    lines = [e for e in face.OuterWire.Edges if type(e.Curve).__name__ in ("Line", "LineSegment")]
    if lines:
        e = max(lines, key=lambda x: x.Length)
        x = (e.Vertexes[-1].Point - e.Vertexes[0].Point).normalize()
        origin = e.Vertexes[0].Point
    else:
        x = App.Vector(1, 0, 0) if abs(n.x) < 0.9 else App.Vector(0, 1, 0)
        x = (x - n * x.dot(n)).normalize()
        origin = face.Vertexes[0].Point
    y = n.cross(x)
    m = App.Matrix(x.x, y.x, n.x, origin.x, x.y, y.y, n.y, origin.y, x.z, y.z, n.z, origin.z, 0, 0, 0, 1)
    return m.inverse()


def _polygon_face(App, Part, points):
    pts = []
    for p in points:
        if not pts or (p - pts[-1]).Length > 1e-7:
            pts.append(p)
    if len(pts) > 1 and (pts[0] - pts[-1]).Length <= 1e-7:
        pts.pop()
    keep = []
    n = len(pts)
    for i in range(n):  # drop points on a straight run (an unrolled arc)
        a, b, c = pts[i - 1], pts[i], pts[(i + 1) % n]
        ab, bc = b - a, c - b
        if ab.Length > 1e-9 and bc.Length > 1e-9 and ab.cross(bc).Length <= 1e-7 * ab.Length * bc.Length \
                and ab.dot(bc) > 0:
            continue
        keep.append(b)
    if len(keep) < 3:
        return None
    return Part.Face(Part.makePolygon(keep + [keep[0]]))


def _up(face):
    u0, u1, v0, v1 = face.ParameterRange
    if face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0).z < 0:
        face = face.copy()
        face.reverse()
    return face


def unfold(App, Part, shape, bending: Dict[str, Any], material_class: str, deflection: float = 0.005) -> Unfolded:
    """The flat pattern of ``shape`` (a bent sheet metal solid). ``bending`` holds k_factor and bend_table,
    as :func:`sheet_metal.normalize_bending` gives them."""
    solids = shape.Solids
    if len(solids) != 1:
        raise ToolError("the shape is %d solids; unfold one sheet metal part at a time" % len(solids))
    solid = solids[0]
    faces = list(solid.Faces)
    if len(faces) > MAX_FACES:
        raise ToolError("the part has %d faces; unfolding handles up to %d" % (len(faces), MAX_FACES))
    out = Unfolded()
    base = _base_face(faces)
    t = _thickness(faces, base)
    out.thickness = t
    out.base_face = "Face%d" % (base + 1)
    adj = _adjacency(faces)

    # the skin: faces joined smoothly to the base face
    skin = {base}
    order = [base]
    parent: Dict[int, Tuple[int, Any]] = {}
    i = 0
    while i < len(order):
        a = order[i]
        i += 1
        for b, edge in adj[a]:
            if b in skin or not _smooth(faces[a], faces[b], edge):
                continue
            kind = _kind(faces[b])
            if kind not in ("Plane", "Cylinder"):
                raise ToolError("Face%d (%s) is part of the sheet's surface; only flat faces and cylindrical bends can "
                                "be unfolded" % (b + 1, kind.lower()))
            skin.add(b)
            order.append(b)
            parent[b] = (a, edge)
    out.faces = len(skin)

    cyls: Dict[int, _Cyl] = {}
    for f in order:
        if _kind(faces[f]) == "Cylinder":
            c = _Cyl(faces[f], t)
            if c.inside < -1e-6:
                raise ToolError("Face%d is a bend of radius %s, smaller than the sheet thickness %s on its outside, so "
                                "the part is not a sheet of constant thickness" % (f + 1, _fmt(c.r), _fmt(t)))
            c.inside = max(c.inside, 0.0)
            cyls[f] = c

    # the volume of a sheet with these faces
    sheet = 0.0
    for f in order:
        area = faces[f].Area
        if f in cyls:
            c = cyls[f]
            sheet += area / c.r * ((c.inside + t) ** 2 - c.inside ** 2) / 2.0 if c.r > 1e-12 else 0.0
        else:
            sheet += area * t
    out.volume, out.sheet_volume = solid.Volume, sheet
    if abs(solid.Volume - sheet) > VOLUME_TOL * solid.Volume + 1e-3:
        raise ToolError("the part is not a sheet of constant thickness: its volume is %s mm^3, while a %s mm sheet with "
                        "its %d flat and bent faces would have %s mm^3 (fillets, tapered or machined walls, or a "
                        "solid block?)" % (_fmt(solid.Volume), _fmt(t), len(order), _fmt(sheet)))

    # walk the skin, moving every face into the base's plane
    T: Dict[int, Any] = {base: _base_matrix(App, faces[base])}
    for f in order[1:]:
        pa, edge = parent[f]
        p = _mid(edge)
        if pa in cyls:
            c = cyls[pa]
            u = c.u_of(p)
            if abs(u - c.entry_u) < 1e-9 and c.theta > 1e-9:
                raise ToolError("Face%d meets the bend Face%d where it starts; the part cannot be unfolded"
                                % (f + 1, pa + 1))
            m = T[pa].multiply(_translation(App, App.Vector(c.w).multiply(c.length)))
            T[f] = m.multiply(_rotation(App, c.center, c.axis, c.entry_u - u))
        else:
            T[f] = T[pa].multiply(App.Matrix())
        if f in cyls:
            c = cyls[f]
            k, source = sm.lookup_k_factor(bending, t, c.inside, material_class, out.notes)
            c.enter(p, c.theta * (c.inside + k * t))
            b = _Bend()
            b.id, b.face = "B%d" % (len(out.bends) + 1), f
            b.angle, b.radius, b.up = math.degrees(c.theta), c.inside, c.concave
            b.k, b.k_source, b.allowance = k, source, c.length
            vs = [c.face.Surface.parameter(q)[1] for w in c.face.Wires for q in w.discretize(Deflection=deflection)]
            mid = App.Vector(c.w).multiply(c.length / 2.0)
            ends = [T[f].multiply(c.face.Surface.value(c.entry_u, v) + mid) for v in (min(vs), max(vs))]
            b.line = [(q.x, q.y) for q in ends]
            out.bends.append(b)
        else:
            n = T[f].multiply(faces[f].normalAt(0, 0)) - T[f].multiply(App.Vector(0, 0, 0))
            if n.z < 1.0 - 1e-6:  # pragma: no cover - a bug, not a property of the part
                raise ToolError("unfolding went wrong at Face%d" % (f + 1))

    # the flat pieces
    pieces = []
    for f in order:
        if f in cyls:
            c = cyls[f]
            outer = None
            holes = []
            for w in c.face.Wires:
                pts = [T[f].multiply(c.flatten(App, q)) for q in w.discretize(Deflection=deflection)]
                pf = _polygon_face(App, Part, pts)
                if pf is None:
                    continue
                if w.isSame(c.face.OuterWire):
                    outer = pf
                else:
                    holes.append(pf)
            if outer is None:
                continue
            piece = outer.cut(holes) if holes else outer
            pieces.extend(_up(x) for x in piece.Faces)
        else:
            piece = faces[f].copy()
            piece.transformShape(T[f])
            pieces.append(_up(piece))
    for q in pieces:
        if abs(q.BoundBox.ZMin) > 1e-5 or abs(q.BoundBox.ZMax) > 1e-5:  # pragma: no cover
            raise ToolError("unfolding went wrong: a piece does not lie in the flat pattern's plane")
    flat = pieces[0].fuse(pieces[1:], 1e-6) if len(pieces) > 1 else pieces[0]
    try:
        flat = flat.removeSplitter()
    except Exception:  # pragma: no cover
        pass
    total = sum(q.Area for q in pieces)
    if flat.Area < total - max(1e-5 * total, 1e-4):
        raise ToolError("the flat pattern overlaps itself by %s mm^2: flanges unfold onto each other"
                        % _fmt(total - flat.Area))
    if len(flat.Faces) != 1:
        raise ToolError("the flat pattern is %d pieces, not one" % len(flat.Faces))
    out.flat = flat.Faces[0]
    return out


def stored(obj) -> Optional[Dict[str, Any]]:
    text = getattr(obj, UNFOLD_PROPERTY, None)
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None
