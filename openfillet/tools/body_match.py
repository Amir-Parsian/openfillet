"""Finding identical bodies: the rigid motion that puts one solid onto another, in plain Python.

``import_assembly`` turns a multi-body STEP file into an assembly and makes identical bodies links to
one part, so the bill of materials counts them. Two bodies are taken as the same part when their
volume, area, vertex count and principal moments of inertia agree, and a rotation and translation
puts every vertex of one onto a vertex of the other. The rotation candidates come from the
principal axes of inertia (each axis up to its sign); where two principal moments are equal (a
screw, a washer, a pin), the axes in that plane come from the vertices farthest from the axis
instead, so a hexagon head still lines up. The result is checked, never assumed: bodies that only
look alike stay separate parts.

Vectors are tuples, matrices are tuples of rows. Nothing here imports FreeCAD.
"""

from __future__ import annotations

import math
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

Vec = Tuple[float, float, float]
Mat = Tuple[Vec, Vec, Vec]

IDENTITY: Mat = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
REL_TOL = 1e-6  # volumes, areas and moments are equal within this fraction
MAX_PLANE_CANDIDATES = 48


def sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def add(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def scale(a: Sequence[float], s: float) -> Vec:
    return (a[0] * s, a[1] * s, a[2] * s)


def norm(a: Sequence[float]) -> float:
    return math.sqrt(dot(a, a))


def unit(a: Sequence[float]) -> Vec:
    n = norm(a)
    return scale(a, 1.0 / n) if n > 1e-300 else (0.0, 0.0, 0.0)


def mat_vec(m: Mat, v: Sequence[float]) -> Vec:
    return (dot(m[0], v), dot(m[1], v), dot(m[2], v))


def mat_mul(a: Mat, b: Mat) -> Mat:
    cols = list(zip(*b))
    return tuple(tuple(dot(row, c) for c in cols) for row in a)  # type: ignore[return-value]


def transpose(m: Mat) -> Mat:
    return tuple(zip(*m))  # type: ignore[return-value]


def columns(*cols: Sequence[float]) -> Mat:
    """The matrix whose columns are the given vectors."""
    return transpose(tuple(tuple(c) for c in cols))  # type: ignore[arg-type]


def det(m: Mat) -> float:
    return dot(m[0], cross(m[1], m[2]))


def eigen_symmetric(m: Sequence[Sequence[float]], sweeps: int = 60) -> Tuple[List[float], List[Vec]]:
    """Eigenvalues (ascending) and unit eigenvectors of a symmetric 3x3 matrix (Jacobi rotations)."""
    a = [[float(m[i][j]) for j in range(3)] for i in range(3)]
    v = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    for _ in range(sweeps):
        off = sum(a[i][j] ** 2 for i in range(3) for j in range(3) if i != j)
        if off <= 1e-30 * max(1e-300, sum(a[i][i] ** 2 for i in range(3))):
            break
        for p in range(2):
            for q in range(p + 1, 3):
                if abs(a[p][q]) < 1e-300:
                    continue
                theta = (a[q][q] - a[p][p]) / (2.0 * a[p][q])
                t = (1.0 if theta >= 0 else -1.0) / (abs(theta) + math.sqrt(theta * theta + 1.0))
                c = 1.0 / math.sqrt(t * t + 1.0)
                s = t * c
                for k in range(3):  # A <- A J
                    akp, akq = a[k][p], a[k][q]
                    a[k][p], a[k][q] = c * akp - s * akq, s * akp + c * akq
                for k in range(3):  # A <- J^T A
                    apk, aqk = a[p][k], a[q][k]
                    a[p][k], a[q][k] = c * apk - s * aqk, s * apk + c * aqk
                for k in range(3):
                    vkp, vkq = v[k][p], v[k][q]
                    v[k][p], v[k][q] = c * vkp - s * vkq, s * vkp + c * vkq
    pairs = sorted(((a[i][i], (v[0][i], v[1][i], v[2][i])) for i in range(3)), key=lambda p: p[0])
    return [p[0] for p in pairs], [unit(p[1]) for p in pairs]


class Body:
    """What the matcher needs of a solid: volume, area, centre of mass, inertia tensor about it, and
    its vertices, all in one (global) coordinate system."""

    def __init__(self, volume: float, area: float, center: Sequence[float], inertia: Sequence[Sequence[float]],
                 vertices: Iterable[Sequence[float]]) -> None:
        self.volume, self.area = float(volume), float(area)
        self.center: Vec = (float(center[0]), float(center[1]), float(center[2]))
        self.moments, self.axes = eigen_symmetric(inertia)
        self.vertices: List[Vec] = [(float(p[0]), float(p[1]), float(p[2])) for p in vertices]
        self.size = max([norm(sub(p, self.center)) for p in self.vertices] + [abs(self.volume) ** (1.0 / 3.0), 1e-9])

    def tol(self) -> float:
        return 1e-6 * self.size + 1e-5


def _close(a: float, b: float, rel: float = REL_TOL, floor: float = 0.0) -> bool:
    return abs(a - b) <= rel * max(abs(a), abs(b)) + floor


def similar(a: Body, b: Body) -> bool:
    """Same volume, area, vertex count and principal moments: worth trying to match."""
    if len(a.vertices) != len(b.vertices):
        return False
    if not (_close(a.volume, b.volume) and _close(a.area, b.area)):
        return False
    scale_m = max(abs(m) for m in a.moments + b.moments) or 1.0
    return all(abs(x - y) <= 1e-5 * scale_m for x, y in zip(a.moments, b.moments))


def _degenerate(moments: Sequence[float]) -> List[bool]:
    """For each pair (0,1) and (1,2): are the two moments equal?"""
    big = max(abs(m) for m in moments) or 1.0
    return [abs(moments[0] - moments[1]) <= 1e-5 * big, abs(moments[1] - moments[2]) <= 1e-5 * big]


def _in_plane_refs(body: Body, axis: Vec) -> List[Vec]:
    """Unit directions, perpendicular to ``axis``, towards the vertices farthest from the axis through
    the centre (ties within tolerance all count; the most distinctive height first)."""
    pts = []
    for p in body.vertices:
        d = sub(p, body.center)
        h = dot(d, axis)
        radial = sub(d, scale(axis, h))
        pts.append((norm(radial), h, radial))
    if not pts:
        return []
    rmax = max(p[0] for p in pts)
    if rmax <= body.tol():
        return []
    far = [p for p in pts if p[0] >= rmax - 10 * body.tol()]
    # vertices at the most extreme height among the farthest ones: fewest ties
    hmax = max(p[1] for p in far)
    top = [p for p in far if p[1] >= hmax - 10 * body.tol()]
    return [unit(p[2]) for p in top]


def _frames(body: Body) -> List[Mat]:
    """Candidate orthonormal frames (columns: x, y, z axes, det +1) attached to the body: the same
    construction on two identical bodies gives frames that the rigid motion maps onto each other (for
    at least one of the candidates)."""
    e = body.axes
    deg01, deg12 = _degenerate(body.moments)
    out: List[Mat] = []
    if deg01 and deg12:  # all moments equal (sphere, cube): orientation from the vertices only
        refs = _in_plane_refs(body, (0.0, 0.0, 1.0)) or [(1.0, 0.0, 0.0)]
        for r in refs[:MAX_PLANE_CANDIDATES]:
            for s in (1.0, -1.0):
                z = (0.0, 0.0, s)
                x = unit(sub(r, scale(z, dot(r, z))))
                if norm(x) < 0.5:
                    continue
                out.append(columns(x, cross(z, x), z))
        return out or [IDENTITY]
    if deg01 or deg12:
        axis = e[2] if deg01 else e[0]  # the distinct one
        for s in (1.0, -1.0):
            z = scale(axis, s)
            refs = _in_plane_refs(body, z)
            if not refs:  # a solid of revolution without vertices off the axis: any angle will do
                refs = [unit(cross(z, (1.0, 0.0, 0.0)) if abs(z[0]) < 0.9 else cross(z, (0.0, 1.0, 0.0)))]
            for x in refs[:MAX_PLANE_CANDIDATES]:
                out.append(columns(x, cross(z, x), z))
        return out
    for sx in (1.0, -1.0):
        for sz in (1.0, -1.0):
            x, z = scale(e[0], sx), scale(e[2], sz)
            out.append(columns(x, cross(z, x), z))
    return out


class _PointSet:
    """Vertices hashed on a grid, for 'is there a vertex within tol of p' queries."""

    def __init__(self, pts: Sequence[Vec], tol: float) -> None:
        self.tol = tol
        self.cell = 4.0 * tol
        self.grid: Dict[Tuple[int, int, int], List[Vec]] = {}
        for p in pts:
            self.grid.setdefault(self._key(p), []).append(p)

    def _key(self, p: Sequence[float]) -> Tuple[int, int, int]:
        return (int(math.floor(p[0] / self.cell)), int(math.floor(p[1] / self.cell)), int(math.floor(p[2] / self.cell)))

    def has(self, p: Sequence[float]) -> bool:
        k = self._key(p)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for q in self.grid.get((k[0] + dx, k[1] + dy, k[2] + dz), ()):
                        if abs(p[0] - q[0]) <= self.tol and abs(p[1] - q[1]) <= self.tol and abs(p[2] - q[2]) <= self.tol:
                            return True
        return False


def maps_onto(a: Body, b: Body, rot: Mat, shift: Sequence[float], target: Optional[_PointSet] = None) -> bool:
    """Whether p -> rot p + shift puts every vertex of ``a`` on a vertex of ``b`` and the centres
    of mass on each other."""
    tol = max(a.tol(), b.tol())
    if norm(sub(add(mat_vec(rot, a.center), shift), b.center)) > 10 * tol:
        return False
    target = target or _PointSet(b.vertices, 10 * tol)
    return all(target.has(add(mat_vec(rot, p), shift)) for p in a.vertices)


def find_motion(a: Body, b: Body, hints: Sequence[Tuple[Mat, Vec]] = ()) -> Optional[Tuple[Mat, Vec]]:
    """A rigid motion (rotation matrix, translation) that puts ``a`` onto ``b``, or None. ``hints`` are
    tried first (for instance the motion between two placements of one STEP part)."""
    if not similar(a, b):
        return None
    tol = max(a.tol(), b.tol())
    target = _PointSet(b.vertices, 10 * tol)
    for rot, shift in hints:
        if abs(det(rot) - 1.0) < 1e-6 and maps_onto(a, b, rot, shift, target):
            return rot, shift
    frames_a = _frames(a)[:1]  # one frame of a; every candidate of b against it
    for fa in frames_a:
        for fb in _frames(b):
            rot = mat_mul(fb, transpose(fa))
            if abs(det(rot) - 1.0) > 1e-6:
                continue
            shift = sub(b.center, mat_vec(rot, a.center))
            if maps_onto(a, b, rot, shift, target):
                return rot, shift
    return None


def group_bodies(bodies: Sequence[Body], hint: Optional[Callable[[int, int], Optional[Tuple[Mat, Vec]]]] = None
                 ) -> List[List[Tuple[int, Mat, Vec]]]:
    """Groups of identical bodies, in the order of their first member. Each member is (index, rotation,
    translation) of the motion from the group's first body onto it (the identity for the first).
    ``hint(base, i)`` may propose a motion to try first."""
    groups: List[List[Tuple[int, Mat, Vec]]] = []
    for i, b in enumerate(bodies):
        for g in groups:
            base = g[0][0]
            guess = hint(base, i) if hint is not None else None
            found = find_motion(bodies[base], b, [guess] if guess else [])
            if found is not None:
                g.append((i, found[0], found[1]))
                break
        else:
            groups.append([(i, IDENTITY, (0.0, 0.0, 0.0))])
    return groups
