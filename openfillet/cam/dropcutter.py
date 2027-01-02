"""Where a mill comes to rest on a part when it is lowered onto it: the base of 3D milling
(:mod:`openfillet.cam.surfacing`).

The part is a triangle mesh. For a point in X and Y, :meth:`DropCutter.height` gives the lowest height the
mill's tip can have there without cutting into any triangle, and which triangles it then touches. Flat, bull nose
and ball nose mills are one family: a corner radius of 0, something, or the mill's radius. The mill is taken as
endless upwards, so its shank cannot cut into the part either (its holder is not known).

A mill touches a mesh inside a triangle, along an edge or at a corner, and each of these is worked out exactly:

- inside a triangle the touching point lies a fixed distance from the mill's axis, which depends only on the
  triangle's slope;
- along an edge the tip's height is a concave function of the position along the edge: its highest point is found
  in closed form for flat and ball nose mills, and by halving for bull nose mills;
- hollow edges cannot be touched before the triangles beside them and are left out.

Pure Python. Each triangle, edge and corner is listed in the squares of a grid where the mill's axis must be to
touch it, the highest first, so that few have to be looked at for a point.
"""

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

Point = Tuple[float, float, float]
NOTHING = -math.inf  # the height where there is no part under the mill
FLAT = 1e-9  # a triangle with less than this much of its normal upwards is a wall


class Cutter:
    """A mill's shape: its radius and its corner radius (0: flat, the radius: ball nose)."""

    def __init__(self, diameter: float, corner: float = 0.0):
        self.radius = diameter / 2.0
        if self.radius <= 0 or corner < 0 or corner > self.radius + 1e-9:
            raise ValueError("a mill's corner radius is between 0 and half its diameter")
        self.corner = min(corner, self.radius)
        self.flat = self.radius - self.corner  # the radius of its flat bottom

    def rise(self, d: float) -> float:
        """How high the mill's bottom is above its tip, ``d`` from its axis."""
        if d <= self.flat or self.corner == 0.0:
            return 0.0
        e = min(d - self.flat, self.corner)
        return self.corner - math.sqrt(max(0.0, self.corner * self.corner - e * e))


class Mesh:
    """Triangles with outward normals. ``faces`` says which face of the part each one belongs to."""

    def __init__(self, points: Sequence[Point], triangles: Sequence[Tuple[int, int, int]], faces: Optional[Sequence[int]] = None):
        same: Dict[Tuple[int, int, int], int] = {}
        self.points: List[Point] = []
        index = []
        for p in points:  # faces share their borders' points
            key = (int(round(p[0] * 1e5)), int(round(p[1] * 1e5)), int(round(p[2] * 1e5)))
            n = same.get(key)
            if n is None:
                n = same[key] = len(self.points)
                self.points.append((float(p[0]), float(p[1]), float(p[2])))
            index.append(n)
        self.triangles: List[Tuple[int, int, int]] = []
        self.normals: List[Point] = []
        self.areas: List[float] = []
        self.faces: List[int] = []
        for n, t in enumerate(triangles):
            a, b, c = (index[i] for i in t)
            p, q, r = self.points[a], self.points[b], self.points[c]
            u = (q[0] - p[0], q[1] - p[1], q[2] - p[2])
            v = (r[0] - p[0], r[1] - p[1], r[2] - p[2])
            nx, ny, nz = u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]
            size = math.sqrt(nx * nx + ny * ny + nz * nz)
            if a == b or b == c or a == c or size < 1e-14:
                continue
            self.triangles.append((a, b, c))
            self.normals.append((nx / size, ny / size, nz / size))
            self.areas.append(size / 2.0)
            self.faces.append(faces[n] if faces is not None else 0)

    def box(self) -> Tuple[Point, Point]:
        return (tuple(min(p[i] for p in self.points) for i in range(3)),  # type: ignore
                tuple(max(p[i] for p in self.points) for i in range(3)))

    def volume(self) -> float:
        """Above 0 when the normals point outwards."""
        total = 0.0
        for a, b, c in self.triangles:
            p, q, r = self.points[a], self.points[b], self.points[c]
            total += (p[0] * (q[1] * r[2] - q[2] * r[1]) - p[1] * (q[0] * r[2] - q[2] * r[0]) + p[2] * (q[0] * r[1] - q[1] * r[0]))
        return total / 6.0

    def centre(self, t: int) -> Point:
        a, b, c = (self.points[i] for i in self.triangles[t])
        return ((a[0] + b[0] + c[0]) / 3.0, (a[1] + b[1] + c[1]) / 3.0, (a[2] + b[2] + c[2]) / 3.0)


class DropCutter:
    def __init__(self, mesh: Mesh, cutter: Cutter):
        self.mesh, self.cutter = mesh, cutter
        r, flat, corner = cutter.radius, cutter.flat, cutter.corner
        lo, hi = mesh.box()
        self.size = max(r / 2.0, max(hi[0] - lo[0], hi[1] - lo[1]) / 250.0, 1e-3)
        self._squares: Dict[Tuple[int, int], Any] = {}
        # from the touching point to the mill's axis, for each triangle that faces up; None: it is level, and is
        # touched anywhere under the mill's flat bottom
        self.shift: List[Optional[Tuple[float, float]]] = []
        pts = mesh.points
        for t, (ia, ib, ic) in enumerate(mesh.triangles):
            nx, ny, nz = mesh.normals[t]
            side = math.hypot(nx, ny)
            out = (flat / side + corner) if side > 1e-9 else 0.0
            self.shift.append((out * nx, out * ny) if side > 1e-9 else None)
            if nz <= FLAT:
                continue
            ox, oy = out * nx, out * ny
            a, b, c = pts[ia], pts[ib], pts[ic]
            slope_x, slope_y = -nx / nz, -ny / nz
            base = a[2] - slope_x * (a[0] + ox) - slope_y * (a[1] + oy) + corner * nz - corner
            lines = []
            for p, q in ((a, b), (b, c), (c, a)):  # inside is to the left of each side
                dx, dy = q[0] - p[0], q[1] - p[1]
                n = math.hypot(dx, dy) or 1.0
                lines += [-dy / n, dx / n, (dy * (p[0] + ox) - dx * (p[1] + oy)) / n + 1e-7]
            self._add((max(a[2], b[2], c[2]), 0, slope_x, slope_y, base) + tuple(lines) + ((t,),),
                      min(a[0], b[0], c[0]) + ox, min(a[1], b[1], c[1]) + oy, max(a[0], b[0], c[0]) + ox,
                      max(a[1], b[1], c[1]) + oy, 1e-6)
        sides: Dict[Tuple[int, int], List[int]] = {}
        for t, tri in enumerate(mesh.triangles):
            for p, q in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
                sides.setdefault((min(p, q), max(p, q)), []).append(t)
        corners: Dict[int, set] = {}
        for (p, q), around in sides.items():
            if all(mesh.normals[t][2] <= FLAT for t in around) or (len(around) == 2 and not self._ridge(p, q, around)):
                continue
            for end in (p, q):
                corners.setdefault(end, set()).update(around)
            a, b = pts[p], pts[q]
            length = math.hypot(b[0] - a[0], b[1] - a[1])
            if length < 1e-9:
                continue
            reach = self._reach(around) if len(around) == 2 else None
            self._add((max(a[2], b[2]), 1, a[0], a[1], a[2], (b[0] - a[0]) / length, (b[1] - a[1]) / length, length,
                       (b[2] - a[2]) / length, tuple(around)), min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]),
                      max(a[1], b[1]), r, reach)
        around_point: Dict[int, List[int]] = {}
        for t, tri in enumerate(mesh.triangles):
            for i in tri:
                if i in corners:
                    around_point.setdefault(i, []).append(t)
        for i, around in around_point.items():
            p = pts[i]
            self._add((p[2], 2, p[0], p[1], p[2], tuple(around)), p[0], p[1], p[0], p[1], r, self._reach(around))

    def _ridge(self, p: int, q: int, around: Sequence[int]) -> bool:
        """Whether the edge p-q of two triangles sticks out (a hollow or level edge is never touched first)."""
        pts = self.mesh.points
        t, u = around
        other = next(i for i in self.mesh.triangles[u] if i not in (p, q))
        n, a, b = self.mesh.normals[t], pts[p], pts[other]
        far = (b[0] - a[0]) * n[0] + (b[1] - a[1]) * n[1] + (b[2] - a[2]) * n[2]
        return far < -1e-9

    def _reach(self, around: Sequence[int]) -> Optional[Tuple[float, float, float, float]]:
        """Where the mill's axis is, from the edge or corner it touches between these triangles, when they are nearly
        in line: the box round their shifts. None: it can be anywhere within the mill's radius."""
        found = []
        for t in around:
            s = self.shift[t]
            if s is None or self.mesh.normals[t][2] <= FLAT:
                return None
            found.append(s)
        x0, x1 = min(s[0] for s in found), max(s[0] for s in found)
        y0, y1 = min(s[1] for s in found), max(s[1] for s in found)
        wide = math.hypot(x1 - x0, y1 - y0)
        if wide > 0.3 * self.cutter.radius:
            return None
        pad = wide + 1e-3
        return x0 - pad, y0 - pad, x1 + pad, y1 + pad

    def _add(self, item: Tuple, x0: float, y0: float, x1: float, y1: float, by: float,
             reach: Optional[Tuple[float, float, float, float]] = None) -> None:
        left, low, right, high = reach or (-by, -by, by, by)
        s = self.size
        for i in range(int(math.floor((x0 + left) / s)), int(math.floor((x1 + right) / s)) + 1):
            for j in range(int(math.floor((y0 + low) / s)), int(math.floor((y1 + high) / s)) + 1):
                self._squares.setdefault((i, j), []).append(item)

    def height(self, x: float, y: float) -> Tuple[float, Tuple[int, ...]]:
        """The lowest height of the mill's tip at x, y, and the triangles it touches there: one inside it, those
        on both sides of an edge, or all round a corner. (-inf, ()) where nothing is under the mill."""
        key = (int(math.floor(x / self.size)), int(math.floor(y / self.size)))
        items = self._squares.get(key)
        if items is None:
            return NOTHING, ()
        if type(items) is list:  # the first time here
            items = self._squares[key] = tuple(sorted(items, key=lambda i: -i[0]))
        best, touched = NOTHING, ()
        r, corner = self.cutter.radius, self.cutter.corner
        ball = corner >= r - 1e-12
        for item in items:
            if item[0] <= best:
                break  # everything after it is lower
            kind = item[1]
            if kind == 0:
                if (item[5] * x + item[6] * y + item[7] < 0 or item[8] * x + item[9] * y + item[10] < 0
                        or item[11] * x + item[12] * y + item[13] < 0):
                    continue
                z = item[2] * x + item[3] * y + item[4]
            elif kind == 1:
                _, _, ax, ay, az, ux, uy, length, slope, _ = item
                along = (x - ax) * ux + (y - ay) * uy
                aside = (y - ay) * ux - (x - ax) * uy
                left = r * r - aside * aside
                if left <= 0:
                    continue
                half = math.sqrt(left)
                lo, hi = max(0.0, along - half), min(length, along + half)
                if lo > hi:
                    continue
                if ball:
                    at = min(hi, max(lo, along + slope * half / math.sqrt(1.0 + slope * slope)))
                elif corner == 0.0:
                    at = hi if slope > 0 else lo
                else:
                    at = self._highest(lo, hi, along, aside, slope)
                z = az + slope * at - self.cutter.rise(math.hypot(at - along, aside))
            else:
                d = math.hypot(x - item[2], y - item[3])
                if d > r:
                    continue
                z = item[4] - self.cutter.rise(d)
            if z > best:
                best, touched = z, item[-1]
        return best, touched

    def _highest(self, lo: float, hi: float, along: float, aside: float, slope: float) -> float:
        """The point of an edge that holds a bull nose mill highest: where the edge is as steep as the mill's bottom."""
        flat, corner = self.cutter.flat, self.cutter.corner

        def steeper(s: float) -> bool:  # than the mill's bottom, going along the edge
            d = math.hypot(s - along, aside)
            e = d - flat
            if e <= 0 or d <= 0:
                return slope > 0
            if e >= corner:
                return s < along
            return slope > e / math.sqrt(corner * corner - e * e) * (s - along) / d

        for _ in range(40):
            mid = 0.5 * (lo + hi)
            if steeper(mid):
                lo = mid
            else:
                hi = mid
        return 0.5 * (lo + hi)


class Roof:
    """The part's highest point over any X, Y: what is open from above."""

    def __init__(self, mesh: Mesh):
        self.drop = DropCutter(mesh, Cutter(2e-3))

    def open(self, p: Point, normal: Point, off: float = 0.01) -> bool:
        """Whether nothing of the part is over a point of its surface, seen from a little in front of it."""
        x, y, z = p[0] + off * normal[0], p[1] + off * normal[1], p[2] + off * normal[2]
        return self.drop.height(x, y)[0] <= z + 2e-3 + (off if normal[2] > 0 else 0.0)


def turned(mesh: Mesh, turn) -> Mesh:
    """The mesh with every point moved by ``turn`` (a rotation)."""
    return Mesh([turn(p) for p in mesh.points], mesh.triangles, mesh.faces)
