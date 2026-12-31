"""Collision shapes for the rigid-body simulation: convex hulls, spheres and rims.

A part collides as its convex hull: the hull's faces as planes (a point is inside when it is behind
all of them) and a shell of points (the corners, and points along the edges, so that two edges that
cross are noticed as well). A ball is an exact sphere, and the round edges of a turned part (the rims
of a cylinder, a wheel, a washer) are exact circles against the floor, so those roll smoothly instead
of bumping along as polygons. Everything is in the coordinates of the body the shape belongs to.
A part that is to collide with its real shape, holes and hollows included, is a ``concave.Solid``.

Plain Python; the FreeCAD side (``tools/dynamics_tools.py``) supplies the points.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

from .vec import Vec, add, cross, dot, m_vec, mt_vec, norm, perpendicular, scale, sub, unit

Plane = Tuple[float, float, float, float]  # nx, ny, nz, d: inside where n.p <= d

MAX_HULL_POINTS = 64  # more corners than this are thinned out (a finely faceted round part)
EDGE_SAMPLES = 3  # points along each edge of the shell, between its two corners
MAX_PAIR_CONTACTS = 8
ROUND = ("sphere", "rim")  # shapes that touch with a different point of themselves in every step
LARGE_SET = 800  # more points than this are thinned to the outermost ones before the hull is built


class HullError(ValueError):
    """The points have no volume (all in one plane or on one line)."""


def convex_hull(points: Sequence[Sequence[float]]) -> Tuple[List[Vec], List[Tuple[int, int, int]]]:
    """The convex hull of ``points``: its corner points and its triangles (indices into them, counter-clockwise
    seen from outside). Raises HullError when the points have no volume."""
    pts = _unique(points)
    if len(pts) < 4:
        raise HullError("fewer than four different points")
    lo = [min(p[k] for p in pts) for k in range(3)]
    hi = [max(p[k] for p in pts) for k in range(3)]
    size = max(hi[k] - lo[k] for k in range(3))
    eps = 1e-8 * size
    # a first tetrahedron: the two points farthest apart on the widest axis, the point farthest from their
    # line, and the point farthest from the plane of those three
    axis = max(range(3), key=lambda k: hi[k] - lo[k])
    i0 = min(range(len(pts)), key=lambda i: pts[i][axis])
    i1 = max(range(len(pts)), key=lambda i: pts[i][axis])
    line = unit(sub(pts[i1], pts[i0]))
    i2 = max(range(len(pts)), key=lambda i: norm(cross(sub(pts[i], pts[i0]), line)))
    normal = cross(sub(pts[i1], pts[i0]), sub(pts[i2], pts[i0]))
    if norm(normal) <= 1e-7 * size * size:
        raise HullError("the points are on one line")
    normal = unit(normal)
    i3 = max(range(len(pts)), key=lambda i: abs(dot(sub(pts[i], pts[i0]), normal)))
    if abs(dot(sub(pts[i3], pts[i0]), normal)) <= 1e-7 * size:
        raise HullError("the points are in one plane")
    inside = scale(add(add(pts[i0], pts[i1]), add(pts[i2], pts[i3])), 0.25)

    faces: Dict[int, Tuple[int, int, int]] = {}  # id -> corners
    planes: Dict[int, Plane] = {}
    outside: Dict[int, List[int]] = {}  # id -> the points in front of the face
    counter = [0]

    def make(a: int, b: int, c: int) -> Optional[int]:
        n = cross(sub(pts[b], pts[a]), sub(pts[c], pts[a]))
        length = norm(n)
        if length <= 1e-14 * size * size:
            return None  # no area: three points on a line
        n = scale(n, 1.0 / length)
        d = dot(n, pts[a])
        if dot(n, inside) > d:  # facing in: turn it round
            b, c = c, b
            n, d = scale(n, -1.0), -d
        counter[0] += 1
        faces[counter[0]] = (a, b, c)
        planes[counter[0]] = (n[0], n[1], n[2], d)
        outside[counter[0]] = []
        return counter[0]

    def assign(candidates: Sequence[int], to: Sequence[int]) -> None:
        for i in candidates:
            p = pts[i]
            best, far = None, eps
            for f in to:
                n = planes[f]
                dist = n[0] * p[0] + n[1] * p[1] + n[2] * p[2] - n[3]
                if dist > far:
                    best, far = f, dist
            if best is not None:
                outside[best].append(i)

    first = [make(i0, i1, i2), make(i0, i1, i3), make(i0, i2, i3), make(i1, i2, i3)]
    assign([i for i in range(len(pts)) if i not in (i0, i1, i2, i3)], [f for f in first if f is not None])
    for _ in range(20 * len(pts) + 100):
        f = next((f for f in faces if outside[f]), None)
        if f is None:
            break
        n = planes[f]
        apex = max(outside[f], key=lambda i: n[0] * pts[i][0] + n[1] * pts[i][1] + n[2] * pts[i][2])
        p = pts[apex]
        seen = [g for g in faces if planes[g][0] * p[0] + planes[g][1] * p[1] + planes[g][2] * p[2]
                - planes[g][3] > eps]
        edges = set()
        for g in seen:
            a, b, c = faces[g]
            edges.update(((a, b), (b, c), (c, a)))
        orphans: List[int] = []
        for g in seen:
            orphans += outside.pop(g)
            del faces[g], planes[g]
        new = []
        for a, b in edges:
            if (b, a) not in edges:  # the horizon: the other side of this edge is a face that stays
                made = make(a, b, apex)
                if made is not None:
                    new.append(made)
        assign([i for i in orphans if i != apex], new)
    used = sorted({i for f in faces.values() for i in f})
    index = {i: k for k, i in enumerate(used)}
    return [pts[i] for i in used], [(index[a], index[b], index[c]) for a, b, c in faces.values()]


def _unique(points: Sequence[Sequence[float]]) -> List[Vec]:
    if not points:
        return []
    size = max(max(abs(float(c)) for c in p) for p in points) or 1.0
    grid = 1e-9 * size
    seen = {}
    for p in points:
        key = (round(p[0] / grid), round(p[1] / grid), round(p[2] / grid))
        if key not in seen:
            seen[key] = (float(p[0]), float(p[1]), float(p[2]))
    return list(seen.values())


def _directions(count: int) -> List[Vec]:
    """``count`` directions spread evenly over the sphere (a Fibonacci spiral)."""
    out = []
    golden = math.pi * (3.0 - math.sqrt(5.0))
    for i in range(count):
        z = 1.0 - 2.0 * (i + 0.5) / count
        r = math.sqrt(max(0.0, 1.0 - z * z))
        out.append((r * math.cos(golden * i), r * math.sin(golden * i), z))
    return out


def outermost(points: Sequence[Sequence[float]], count: int = 256) -> List[Sequence[float]]:
    """The points farthest out in ``count`` directions and along the axes: enough to build the hull of a
    large point set from, in a time that grows only with the number of points."""
    keep = set()
    for d in _directions(count) + [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]:
        dx, dy, dz = d
        values = [dx * p[0] + dy * p[1] + dz * p[2] for p in points]
        keep.add(values.index(max(values)))
        keep.add(values.index(min(values)))
    return [points[i] for i in sorted(keep)]


class Hull:
    """A convex shape: its corners, its faces as planes, and the shell of points that is tested against
    other shapes."""

    kind = "hull"

    def __init__(self, points: Sequence[Sequence[float]], max_points: int = MAX_HULL_POINTS) -> None:
        self.boxed = False  # True when the hull could not be built and the bounding box stands in
        try:
            if len(points) > LARGE_SET:
                points = outermost(points)
            corners, tris = convex_hull(points)
            if len(corners) > max_points:
                keep = {max(range(len(corners)), key=lambda i: dot(corners[i], d)) for d in _directions(max_points)}
                for k in range(3):  # the extremes along the axes stay, so the size is kept
                    keep.add(max(range(len(corners)), key=lambda i: corners[i][k]))
                    keep.add(min(range(len(corners)), key=lambda i: corners[i][k]))
                corners, tris = convex_hull([corners[i] for i in sorted(keep)])
            planes, edges = _faces(corners, tris)
            worst = max(max(n[0] * p[0] + n[1] * p[1] + n[2] * p[2] - n[3] for n in planes) for p in corners)
            size = max(norm(sub(p, corners[0])) for p in corners) or 1.0
            if worst > 1e-6 * size or len(planes) < 4:
                raise HullError("inconsistent hull")
        except HullError:
            corners, planes, edges = _box(points)
            self.boxed = True
        self.points: List[Vec] = corners
        self.planes: List[Plane] = planes
        self.edges: List[Tuple[int, int]] = edges
        self.center: Vec = scale(tuple(sum(p[k] for p in corners) for k in range(3)), 1.0 / len(corners))
        self.radius: float = max(norm(sub(p, self.center)) for p in corners)
        shell = list(corners)
        for a, b in edges:
            for k in range(1, EDGE_SAMPLES + 1):
                f = k / float(EDGE_SAMPLES + 1)
                shell.append(add(scale(corners[a], 1.0 - f), scale(corners[b], f)))
        self.shell: List[Vec] = shell
        self.hints: Dict[int, int] = {}  # per other hull: the face it was found to rest on last time
        self.floor: List[Vec] = corners  # the corners tested against the floor (those on a rim are left to it)

    def depth(self, p: Sequence[float]) -> Tuple[float, int]:
        """How far the point is inside (negative: outside, and then only an upper bound), and the face it
        is closest to."""
        best, face = -1e300, 0
        x, y, z = p
        for i, n in enumerate(self.planes):
            d = n[0] * x + n[1] * y + n[2] * z - n[3]
            if d > best:
                best, face = d, i
                if d > 0.0:
                    break
        return -best, face

    def closest(self, p: Sequence[float]) -> Tuple[Vec, float]:
        """The point of the hull closest to an outside point, and its distance."""
        dist, face = -1e300, 0
        for i, n in enumerate(self.planes):
            d = n[0] * p[0] + n[1] * p[1] + n[2] * p[2] - n[3]
            if d > dist:
                dist, face = d, i
        n = self.planes[face]
        q = (p[0] - n[0] * dist, p[1] - n[1] * dist, p[2] - n[2] * dist)
        tol = 1e-9 * (self.radius or 1.0)
        if all(m[0] * q[0] + m[1] * q[1] + m[2] * q[2] - m[3] <= tol for m in self.planes):
            return q, dist
        best, best_d = self.points[0], 1e300
        for a, b in self.edges:
            pa, pb = self.points[a], self.points[b]
            ab = sub(pb, pa)
            t = max(0.0, min(1.0, dot(sub(p, pa), ab) / (dot(ab, ab) or 1.0)))
            c = add(pa, scale(ab, t))
            d = norm(sub(p, c))
            if d < best_d:
                best, best_d = c, d
        return best, best_d


def _faces(corners: List[Vec], tris: List[Tuple[int, int, int]]) -> Tuple[List[Plane], List[Tuple[int, int]]]:
    """The hull's planes (one per flat face, however many triangles it is made of) and its edges (where
    two different faces meet)."""
    size = max(norm(sub(p, corners[0])) for p in corners) or 1.0
    planes: List[Plane] = []
    of_tri = []
    for a, b, c in tris:
        n = unit(cross(sub(corners[b], corners[a]), sub(corners[c], corners[a])))
        d = dot(n, corners[a])
        for k, m in enumerate(planes):
            if m[0] * n[0] + m[1] * n[1] + m[2] * n[2] > 1.0 - 1e-9 and abs(m[3] - d) < 1e-7 * size:
                of_tri.append(k)
                break
        else:
            of_tri.append(len(planes))
            planes.append((n[0], n[1], n[2], d))
    sides: Dict[Tuple[int, int], List[int]] = {}
    for t, (a, b, c) in enumerate(tris):
        for e in ((a, b), (b, c), (c, a)):
            sides.setdefault((min(e), max(e)), []).append(of_tri[t])
    edges = [e for e, faces in sides.items() if len(set(faces)) > 1 or len(faces) < 2]
    return planes, edges


def _box(points: Sequence[Sequence[float]]) -> Tuple[List[Vec], List[Plane], List[Tuple[int, int]]]:
    lo = [min(float(p[k]) for p in points) for k in range(3)]
    hi = [max(float(p[k]) for p in points) for k in range(3)]
    pad = 1e-6 * (max(hi[k] - lo[k] for k in range(3)) or 1.0)
    for k in range(3):
        if hi[k] - lo[k] < pad:
            lo[k], hi[k] = lo[k] - pad, hi[k] + pad
    corners = [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    planes = [(-1.0, 0.0, 0.0, -lo[0]), (1.0, 0.0, 0.0, hi[0]), (0.0, -1.0, 0.0, -lo[1]), (0.0, 1.0, 0.0, hi[1]),
              (0.0, 0.0, -1.0, -lo[2]), (0.0, 0.0, 1.0, hi[2])]
    edges = [(a, b) for a in range(8) for b in range(a + 1, 8) if bin(a ^ b).count("1") == 1]
    return corners, planes, edges


class Sphere:
    kind = "sphere"

    def __init__(self, center: Sequence[float], radius: float) -> None:
        self.center: Vec = (float(center[0]), float(center[1]), float(center[2]))
        self.radius = float(radius)


class Rim:
    """A full circle on a part's outside (the edge of a cylinder's end, say): against the floor its
    lowest point touches, wherever on the circle that is."""

    kind = "rim"

    def __init__(self, center: Sequence[float], axis: Sequence[float], radius: float) -> None:
        self.center: Vec = (float(center[0]), float(center[1]), float(center[2]))
        self.axis: Vec = unit(axis)
        self.radius = float(radius)
        u, v = perpendicular(self.axis)
        self.flat = [add(self.center, scale(d, self.radius)) for d in (u, v, scale(u, -1.0), scale(v, -1.0))]

    def holds(self, p: Sequence[float], tol: float) -> bool:
        """Whether the point is on the circle (within ``tol``)."""
        d = sub(p, self.center)
        along = dot(d, self.axis)
        return abs(along) <= tol and abs(norm(sub(d, scale(self.axis, along))) - self.radius) <= tol

    def lowest(self, down: Sequence[float]) -> List[Vec]:
        """The point(s) of the circle farthest along ``down`` (same coordinates as the circle)."""
        d = sub(down, scale(self.axis, dot(down, self.axis)))
        n = norm(d)
        if n < 1e-4:  # lying flat: every point is as low as the others
            return self.flat
        return [add(self.center, scale(d, self.radius / n))]


# ----------------------------------------------------------------------
# contacts
# ----------------------------------------------------------------------

Pose = Tuple[Vec, Sequence[float]]  # position, rotation matrix


def to_world(pose: Pose, p: Sequence[float]) -> Vec:
    return add(pose[0], m_vec(pose[1], p))


def to_local(pose: Pose, p: Sequence[float]) -> Vec:
    return mt_vec(pose[1], sub(p, pose[0]))


def floor_points(shape, pose: Pose, normal: Sequence[float], offset: float) -> List[Tuple[Vec, float]]:
    """The points of a shape (in its body's coordinates) that are below the plane n.p = offset, each
    with its height above it (negative)."""
    x, rot = pose
    out: List[Tuple[Vec, float]] = []
    if shape.kind == "sphere":
        c = to_world(pose, shape.center)
        h = dot(normal, c) - offset - shape.radius
        if h < 0.0:
            out.append((to_local(pose, sub(c, scale(normal, shape.radius))), h))
        return out
    if shape.kind == "rim":
        down = mt_vec(rot, scale(normal, -1.0))
        for p in shape.lowest(down):
            h = dot(normal, to_world(pose, p)) - offset
            if h < 0.0:
                out.append((p, h))
        return out
    c = to_world(pose, shape.center)
    if dot(normal, c) - offset > shape.radius:
        return out
    n = mt_vec(rot, normal)  # the plane in the body's coordinates
    d = offset - dot(normal, x)
    for p in shape.floor:
        h = n[0] * p[0] + n[1] * p[1] + n[2] * p[2] - d
        if h < 0.0:
            out.append((p, h))
    return out


def pair_contacts(a, pose_a: Pose, b, pose_b: Pose,
                  before: Optional[Tuple[Pose, Pose]] = None) -> List[Tuple[Vec, Vec, Vec, float]]:
    """Where two shapes overlap: (point on a, point on b, normal from b towards a, depth) with the
    points in each body's coordinates and the normal in the world's. Rims collide through their hull.
    ``before`` is where the two were at the start of the time step (used by real shapes only)."""
    if a.kind == "rim" or b.kind == "rim":
        return []
    ca, cb = to_world(pose_a, a.center), to_world(pose_b, b.center)
    reach = a.radius + b.radius
    gap = sub(ca, cb)
    if dot(gap, gap) > reach * reach:
        return []
    if a.kind == "solid" or b.kind == "solid":
        from . import concave  # it builds on this module

        return concave.contacts(a, pose_a, b, pose_b, before)
    if a.kind == "sphere" and b.kind == "sphere":
        dist = norm(gap)
        n = scale(gap, 1.0 / dist) if dist > 1e-12 else (0.0, 0.0, 1.0)
        return [(to_local(pose_a, sub(ca, scale(n, a.radius))), to_local(pose_b, add(cb, scale(n, b.radius))), n,
                 reach - dist)]
    if a.kind == "sphere":
        return _sphere_hull(a, pose_a, b, pose_b, 1.0)
    if b.kind == "sphere":
        return [(pb, pa, n, d) for pa, pb, n, d in _sphere_hull(b, pose_b, a, pose_a, -1.0)]
    found = _shell_in_hull(a, pose_a, b, pose_b, 1.0)
    found += [(pb, pa, n, d) for pa, pb, n, d in _shell_in_hull(b, pose_b, a, pose_a, -1.0)]
    return _thin(found, pose_a)


def _sphere_hull(s, pose_s: Pose, h, pose_h: Pose, sign: float) -> List[Tuple[Vec, Vec, Vec, float]]:
    """(point on the sphere, point on the hull, normal (from the hull to the sphere, times sign), depth)."""
    c = to_local(pose_h, to_world(pose_s, s.center))
    depth, face = h.depth(c)
    if depth >= 0.0:  # the centre is inside the hull: out through the nearest face
        n = h.planes[face][:3]
        on_hull = add(c, scale(n, depth))
        depth += s.radius
    else:
        on_hull, dist = h.closest(c)
        if dist >= s.radius:
            return []
        n = unit(sub(c, on_hull))
        depth = s.radius - dist
    world_n = m_vec(pose_h[1], n)
    on_sphere = sub(to_world(pose_s, s.center), scale(world_n, s.radius))
    return [(to_local(pose_s, on_sphere), on_hull, scale(world_n, sign), depth)]


def _shell_in_hull(a, pose_a: Pose, b, pose_b: Pose, sign: float) -> List[Tuple[Vec, Vec, Vec, float]]:
    """The shell points of hull ``a`` that are inside hull ``b``: (point on a, point on b, b's face normal
    times sign, depth).

    All of them are pushed out through one face of ``b``: the one ``a`` as a whole is least far behind
    (the face it rests on). Choosing a face per point instead would send the corners of a box that sits
    flush on an equal one out sideways, since they are exactly on its side faces."""
    xa, ra = pose_a
    xb, rb = pose_b
    t = mt_vec(rb, sub(xa, xb))
    # the rotation from a's coordinates to b's: Rb^T Ra
    r = (rb[0] * ra[0] + rb[3] * ra[3] + rb[6] * ra[6], rb[0] * ra[1] + rb[3] * ra[4] + rb[6] * ra[7],
         rb[0] * ra[2] + rb[3] * ra[5] + rb[6] * ra[8],
         rb[1] * ra[0] + rb[4] * ra[3] + rb[7] * ra[6], rb[1] * ra[1] + rb[4] * ra[4] + rb[7] * ra[7],
         rb[1] * ra[2] + rb[4] * ra[5] + rb[7] * ra[8],
         rb[2] * ra[0] + rb[5] * ra[3] + rb[8] * ra[6], rb[2] * ra[1] + rb[5] * ra[4] + rb[8] * ra[7],
         rb[2] * ra[2] + rb[5] * ra[5] + rb[8] * ra[8])

    def into_b(p: Sequence[float]) -> Vec:
        return (r[0] * p[0] + r[1] * p[1] + r[2] * p[2] + t[0], r[3] * p[0] + r[4] * p[1] + r[5] * p[2] + t[1],
                r[6] * p[0] + r[7] * p[1] + r[8] * p[2] + t[2])

    corners = [into_b(p) for p in a.points]
    cx, cy, cz = into_b(a.center)
    planes = b.planes
    # the face a is least far behind; none when a face has all of a in front of it. The face found for
    # this pair last time is tried first, and a face that a's centre is farther behind than the best so
    # far cannot be it.
    hint = b.hints.get(id(a), 0)
    best, face = -1e300, -1
    for i in [hint] + [k for k in range(len(planes)) if k != hint]:
        n = planes[i]
        if n[0] * cx + n[1] * cy + n[2] * cz - n[3] <= best:
            continue
        behind = min(n[0] * x + n[1] * y + n[2] * z for x, y, z in corners) - n[3]
        if behind > best:
            best, face = behind, i
            if behind >= 0.0:
                break
    b.hints[id(a)] = face
    if best >= 0.0:
        return []
    n = planes[face]
    tol = 1e-3 * b.radius  # points on the edge of the face count as on it
    out = []
    count = len(corners)
    for k, p in enumerate(a.shell):  # the corners come first in the shell
        x, y, z = corners[k] if k < count else into_b(p)
        d = n[0] * x + n[1] * y + n[2] * z - n[3]
        if d >= 0.0:
            continue
        if any(o[0] * x + o[1] * y + o[2] * z - o[3] > tol for o in planes):
            continue
        on_b = (x - n[0] * d, y - n[1] * d, z - n[2] * d)
        out.append((p, on_b, scale(m_vec(rb, n[:3]), sign), -d))
    return out


def _thin(found: List[Tuple[Vec, Vec, Vec, float]], pose_a: Pose) -> List[Tuple[Vec, Vec, Vec, float]]:
    """At most MAX_PAIR_CONTACTS of the contacts: the deepest, then those farthest from the ones kept."""
    if len(found) <= MAX_PAIR_CONTACTS:
        return found
    where = [to_world(pose_a, f[0]) for f in found]
    keep = [max(range(len(found)), key=lambda i: found[i][3])]
    far = [norm(sub(where[i], where[keep[0]])) for i in range(len(found))]
    while len(keep) < MAX_PAIR_CONTACTS:
        k = max(range(len(found)), key=lambda i: far[i])
        if far[k] <= 0.0:
            break
        keep.append(k)
        far = [min(far[i], norm(sub(where[i], where[k]))) for i in range(len(found))]
    return [found[i] for i in keep]
