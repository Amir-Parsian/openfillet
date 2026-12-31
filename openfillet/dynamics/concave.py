"""Contact with a part's real shape: holes, pockets, slots, hollows and inside corners.

A convex hull (``collide.Hull``) fills in every dent of a part. A :class:`Solid` keeps the part as it
is: the triangles of its surface, and around them a grid of signed distances (negative inside the
material). A point of another part is tested against that grid: the distance says how deep it is in,
and the direction in which the distance grows is the way out. Each of two parts is tested with the
points of the other: the corners of a part, points along its edges and points over its faces.

How the distance is worked out:

* The grid holds the exact distance to the triangles at every node within two cells of the surface
  (each triangle is written to the nodes around it), with the sign from the face, edge or corner that is
  nearest. Farther away a node only knows which side it is on, until :meth:`Solid.extend` fills those
  in too, nearest first (balls need that: their centre is a radius away from what they touch).
* Where the surface is flat or gently curved within a cell (its eight nodes are nearest to places that
  face within 20 degrees of each other), the distance at a point is interpolated from the distances at
  those nodes and the directions to the surface there, with cubic curves: exact for a flat face, and
  smooth from cell to cell over a curved one, so a ball rolls over it without rattling.
* Where a cell has an edge or a corner in it (its nodes look at the surface from different sides), the
  distance is taken from the triangles themselves, starting from the ones the nodes are nearest to and
  walking over the mesh to the nearest point. So a pin stands on the bottom of a hole however close
  its wall is, and a ball in a groove touches both of its sides.

A ball is measured at its centre and stays an exact ball. While it slides or rolls along a wall it is
pushed out of it in the direction the wall had where the ball was at the start of the time step: pushed
out where the step took it, it would lose a share of its speed in every step on a hollow wall.

Features smaller than a cell can be missed (the nodes around them do not know of them), and a ball or
a point that crosses a wall thinner than a cell in one time step may not be caught.

Plain Python; the FreeCAD side (``tools/dynamics_tools.py``) supplies the triangles.
"""

from __future__ import annotations

import math
from heapq import heappop, heappush
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import collide
from .vec import Vec, add, dot, m_vec, mt_vec, norm, scale, sub

CELLS = 40000  # grid nodes of one shape
FEWEST_CELLS = 4000
BAND = 2.0  # exact distances are kept this many cells from the surface
SMOOTH = math.cos(math.radians(20.0))  # a cell whose nodes see the surface turn by less is interpolated
SHARP = math.cos(math.radians(25.0))  # an edge where the surface turns by more gets points of its own
NEAR = 0.87  # the interpolated distance is off by less than this many cells (half a cell's diagonal)
ROUGH = 0.1  # and by less than this many where the surface is gently curved
ALMOST = 1.02  # a walk over the mesh goes on over triangles up to 1 % farther than the nearest (squared: 2 %)
MAX_SAMPLES = 400  # points of a shape that are tested against other shapes
MAX_CONTACTS = 16  # of one pair
PER_SIDE = 4  # contacts kept for each direction two shapes touch in, at least
TOUCHING = 0.02  # a ball this many cells from a wall, or nearer, is sliding along it

Contact = Tuple[Vec, Vec, Vec, float]


class MeshError(ValueError):
    """The triangles do not make a closed surface with a volume."""


# ----------------------------------------------------------------------
# the nearest point of a triangle
# ----------------------------------------------------------------------

def _closest(rec: Sequence[float], px: float, py: float, pz: float) -> Tuple[float, float, float, float, int]:
    """The point of a triangle nearest to p: (squared distance, x, y, z, where), where 0 is inside the
    triangle, 1 to 3 its corners a, b, c and 4 to 6 its edges ab, bc, ca."""
    ax, ay, az, abx, aby, abz, acx, acy, acz, abab, abac, acac = rec[:12]
    apx, apy, apz = px - ax, py - ay, pz - az
    d1 = abx * apx + aby * apy + abz * apz
    d2 = acx * apx + acy * apy + acz * apz
    if d1 <= 0.0 and d2 <= 0.0:
        return apx * apx + apy * apy + apz * apz, ax, ay, az, 1
    d3 = d1 - abab
    d4 = d2 - abac
    if d3 >= 0.0 and d4 <= d3:
        qx, qy, qz, where = ax + abx, ay + aby, az + abz, 2
    else:
        vc = d1 * d4 - d3 * d2
        if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
            v = d1 / abab if abab > 0.0 else 0.0
            qx, qy, qz, where = ax + v * abx, ay + v * aby, az + v * abz, 4
        else:
            d5 = d1 - abac
            d6 = d2 - acac
            if d6 >= 0.0 and d5 <= d6:
                qx, qy, qz, where = ax + acx, ay + acy, az + acz, 3
            else:
                vb = d5 * d2 - d1 * d6
                if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
                    w = d2 / acac if acac > 0.0 else 0.0
                    qx, qy, qz, where = ax + w * acx, ay + w * acy, az + w * acz, 6
                else:
                    va = d3 * d6 - d5 * d4
                    e1, e2 = d4 - d3, d5 - d6
                    if va <= 0.0 and e1 >= 0.0 and e2 >= 0.0:
                        w = e1 / (e1 + e2) if e1 + e2 > 0.0 else 0.0
                        v = 1.0 - w
                        qx, qy, qz, where = ax + v * abx + w * acx, ay + v * aby + w * acy, az + v * abz + w * acz, 5
                    else:
                        total = va + vb + vc
                        if total <= 0.0:  # a triangle without area: one of its corners will do
                            return apx * apx + apy * apy + apz * apz, ax, ay, az, 1
                        v, w = vb / total, vc / total
                        qx, qy, qz, where = ax + v * abx + w * acx, ay + v * aby + w * acy, az + v * abz + w * acz, 0
    dx, dy, dz = px - qx, py - qy, pz - qz
    return dx * dx + dy * dy + dz * dz, qx, qy, qz, where


def _weld(points: Sequence[Sequence[float]], triangles: Sequence[Sequence[int]]
          ) -> Tuple[List[Vec], List[Tuple[int, int, int]], Dict[Tuple[int, int], int], float]:
    """The mesh with points that coincide made one and its faces turned outwards: (points, triangles,
    which triangle each directed edge belongs to, volume). Raises MeshError if it is not a closed surface."""
    if not points or not triangles:
        raise MeshError("no triangles")
    size = max(max(abs(float(c)) for c in p) for p in points) or 1.0
    grid = 1e-9 * size
    seen: Dict[Tuple[int, int, int], int] = {}
    index: List[int] = []
    pts: List[Vec] = []
    for p in points:
        key = (int(round(p[0] / grid)), int(round(p[1] / grid)), int(round(p[2] / grid)))
        k = seen.get(key)
        if k is None:
            k = seen[key] = len(pts)
            pts.append((float(p[0]), float(p[1]), float(p[2])))
        index.append(k)
    tris: List[Tuple[int, int, int]] = []
    count = len(index)
    for tri in triangles:
        if not (0 <= tri[0] < count and 0 <= tri[1] < count and 0 <= tri[2] < count):
            raise MeshError("a triangle names a point that does not exist")
        a, b, c = index[tri[0]], index[tri[1]], index[tri[2]]
        if a != b and b != c and a != c:
            tris.append((a, b, c))
    if len(tris) < 4:
        raise MeshError("fewer than four triangles")
    volume = 0.0
    for a, b, c in tris:
        pa, pb, pc = pts[a], pts[b], pts[c]
        volume += (pa[0] * (pb[1] * pc[2] - pb[2] * pc[1]) + pa[1] * (pb[2] * pc[0] - pb[0] * pc[2])
                   + pa[2] * (pb[0] * pc[1] - pb[1] * pc[0]))
    volume /= 6.0
    if volume < 0.0:  # facing inwards: turn every face round
        tris = [(a, c, b) for a, b, c in tris]
        volume = -volume
    edges: Dict[Tuple[int, int], int] = {}
    for t, (a, b, c) in enumerate(tris):
        for e in ((a, b), (b, c), (c, a)):
            if e in edges:
                raise MeshError("an edge has more than two faces, or its faces do not face the same way")
            edges[e] = t
    for a, b in edges:
        if (b, a) not in edges:
            raise MeshError("the surface is open")
    if not volume > 1e-12 * size ** 3:
        raise MeshError("the surface encloses no volume")
    return pts, tris, edges, volume


def mesh_volume(points: Sequence[Sequence[float]], triangles: Sequence[Sequence[int]]) -> float:
    """The volume a closed mesh encloses (MeshError if it is not closed)."""
    return _weld(points, triangles)[3]


def _hull_volume(points: Sequence[Sequence[float]]) -> float:
    """The volume of the convex hull of the points (0 when they have none). Of a large set only the
    outermost are used, which can leave up to about 1.5 % of a round part's hull out."""
    try:
        corners, tris = collide.convex_hull(points if len(points) <= collide.LARGE_SET else collide.outermost(points))
    except collide.HullError:
        return 0.0
    total = 0.0
    for a, b, c in tris:
        pa, pb, pc = corners[a], corners[b], corners[c]
        total += (pa[0] * (pb[1] * pc[2] - pb[2] * pc[1]) + pa[1] * (pb[2] * pc[0] - pb[0] * pc[2])
                  + pa[2] * (pb[0] * pc[1] - pb[1] * pc[0]))
    return abs(total) / 6.0


def hollow(points: Sequence[Sequence[float]], triangles: Sequence[Sequence[int]]) -> Tuple[float, bool]:
    """How far a part is from convex: (the share of its convex hull's volume that is empty, whether its
    surface folds inwards anywhere at all). 0 and False for a convex part. MeshError if the mesh is not
    closed."""
    pts, tris, edges, volume = _weld(points, triangles)
    dented = False
    for (p, q), t in edges.items():
        if p > q:
            continue
        a, b, c = tris[t]
        pa = pts[a]
        n = _cross(sub(pts[b], pa), sub(pts[c], pa))
        other = next(x for x in tris[edges[(q, p)]] if x != p and x != q)
        d = sub(pts[other], pts[p])
        # the corner across the edge stands in front of this face: the surface folds inwards here
        if dot(d, n) > 1e-4 * norm(d) * norm(n):
            dented = True
            break
    around = _hull_volume(pts)
    share = max(0.0, 1.0 - volume / around) if around > 0.0 else 0.0
    return share, dented


def _cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


# ----------------------------------------------------------------------
# the shape
# ----------------------------------------------------------------------

class Solid:
    """A part with its real shape: a closed triangle mesh and the grid of signed distances around it.

    ``points`` and ``triangles`` (three indices each) are in the coordinates of the body the shape
    belongs to; ``cells`` is how many grid nodes it may use, ``tolerance`` how far the triangles are from
    the surface they stand for (a tessellated round face). Raises :class:`MeshError` when the triangles
    do not make a closed surface."""

    kind = "solid"

    def __init__(self, points: Sequence[Sequence[float]], triangles: Sequence[Sequence[int]],
                 cells: int = CELLS, hull: Any = None, tolerance: float = 0.0) -> None:
        pts, tris, edges, volume = _weld(points, triangles)
        self.points: List[Vec] = pts
        self.triangles: List[Tuple[int, int, int]] = tris
        self.volume = volume
        self.hull = hull if hull is not None else collide.Hull(pts)
        self.center: Vec = self.hull.center
        cx, cy, cz = self.center
        self.radius: float = math.sqrt(max((p[0] - cx) ** 2 + (p[1] - cy) ** 2 + (p[2] - cz) ** 2 for p in pts))
        self.floor: List[Vec] = self.hull.floor  # against the floor only the hull's corners can touch
        self.tolerance = float(tolerance)
        self.whole = False  # True once every node of the grid knows its distance (see extend)
        self._heap: Optional[List[Tuple[float, int]]] = None
        self._offered: Dict[int, Tuple[float, int]] = {}
        self._adjacency(edges)
        self._grid(max(int(cells), 64))
        self._band()
        self.samples: List[Vec] = []
        self.features = 0  # the first so many samples are corners and points on edges
        self._sample(MAX_SAMPLES)
        # parts that touch within what the triangles and the grid are off by are not taken to overlap
        self.slack = self.tolerance + (0.05 * self.cell if self.tolerance > 0.0 else 0.0)

    # -- the mesh --------------------------------------------------------------
    def _adjacency(self, edges: Dict[Tuple[int, int], int]) -> None:
        pts, tris = self.points, self.triangles
        recs: List[Tuple[float, ...]] = []
        normals: List[Vec] = []
        areas: List[float] = []
        for a, b, c in tris:
            pa, pb, pc = pts[a], pts[b], pts[c]
            abx, aby, abz = pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]
            acx, acy, acz = pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2]
            nx, ny, nz = aby * acz - abz * acy, abz * acx - abx * acz, abx * acy - aby * acx
            length = math.sqrt(nx * nx + ny * ny + nz * nz)
            longest = max(abx * abx + aby * aby + abz * abz, acx * acx + acy * acy + acz * acz)
            if length > 1e-12 * longest:
                nx, ny, nz = nx / length, ny / length, nz / length
            else:
                nx = ny = nz = length = 0.0  # no area: it only links its neighbours
            normals.append((nx, ny, nz))
            areas.append(0.5 * length)
            recs.append((pa[0], pa[1], pa[2], abx, aby, abz, acx, acy, acz,
                         abx * abx + aby * aby + abz * abz, abx * acx + aby * acy + abz * acz,
                         acx * acx + acy * acy + acz * acz, nx, ny, nz, nx * pa[0] + ny * pa[1] + nz * pa[2]))
        self.recs = recs
        self.normals = normals
        self.areas = areas
        self.across: List[Tuple[int, int, int]] = [(edges[(b, a)], edges[(c, b)], edges[(a, c)]) for a, b, c in tris]
        around: List[List[int]] = [[] for _ in pts]
        corner: List[List[float]] = [[0.0, 0.0, 0.0] for _ in pts]  # the normals around a point, by their angles
        for t, (a, b, c) in enumerate(tris):
            n = normals[t]
            for v, p, q in ((a, b, c), (b, c, a), (c, a, b)):
                around[v].append(t)
                e1, e2 = sub(pts[p], pts[v]), sub(pts[q], pts[v])
                l1, l2 = norm(e1), norm(e2)
                if l1 > 0.0 and l2 > 0.0:
                    angle = math.acos(max(-1.0, min(1.0, dot(e1, e2) / (l1 * l2))))
                    w = corner[v]
                    w[0] += angle * n[0]
                    w[1] += angle * n[1]
                    w[2] += angle * n[2]
        self.around = around
        self.corner_normals: List[Vec] = [(w[0], w[1], w[2]) for w in corner]

    def _outward(self, t: int, where: int) -> Vec:
        """The direction that points out of the material at a triangle's face, corner or edge: the
        normals of the faces that meet there, added up (by their angles at a corner). The side of it a
        point is on says whether the point is inside."""
        if where == 0:
            return self.normals[t]
        if where < 4:
            return self.corner_normals[self.triangles[t][where - 1]]
        return add(self.normals[t], self.normals[self.across[t][where - 4]])

    # -- the grid --------------------------------------------------------------
    def _grid(self, cells: int) -> None:
        pts = self.points
        lo = [min(p[k] for p in pts) for k in range(3)]
        hi = [max(p[k] for p in pts) for k in range(3)]
        size = [hi[k] - lo[k] for k in range(3)]
        longest = max(size)
        h = max((size[0] * size[1] * size[2] / cells) ** (1.0 / 3.0), longest / 400.0)
        pad = 1.5
        while True:
            n = [int(math.ceil(size[k] / h + 2.0 * pad)) + 1 for k in range(3)]
            if n[0] * n[1] * n[2] <= cells:
                break
            h *= 1.03
        self.cell: float = h
        self.n: Tuple[int, int, int] = (n[0], n[1], n[2])
        # the part sits in the middle of the grid
        self.lo: Vec = tuple(0.5 * (lo[k] + hi[k]) - 0.5 * (n[k] - 1) * h for k in range(3))  # type: ignore[assignment]
        self.hi: Vec = tuple(self.lo[k] + (n[k] - 1) * h for k in range(3))  # type: ignore[assignment]

    def _band(self) -> None:
        """The distance at every node near the surface: each triangle is written to the nodes around it,
        and a node keeps the nearest."""
        h = self.cell
        nx, ny, nz = self.n
        x0, y0, z0 = self.lo
        reach = BAND * h
        count = nx * ny * nz
        best = [reach * reach] * count
        near = [-1] * count
        inv = 1.0 / h
        ceil, floor = math.ceil, math.floor
        for t, rec in enumerate(self.recs):
            (ax, ay, az, abx, aby, abz, acx, acy, acz, abab, abac, acac, ux, uy, uz, _d) = rec
            if ux == 0.0 and uy == 0.0 and uz == 0.0:
                continue
            i0 = max(0, int(ceil((ax + min(0.0, abx, acx) - reach - x0) * inv)))
            i1 = min(nx - 1, int(floor((ax + max(0.0, abx, acx) + reach - x0) * inv)))
            j0 = max(0, int(ceil((ay + min(0.0, aby, acy) - reach - y0) * inv)))
            j1 = min(ny - 1, int(floor((ay + max(0.0, aby, acy) + reach - y0) * inv)))
            k0 = max(0, int(ceil((az + min(0.0, abz, acz) - reach - z0) * inv)))
            k1 = min(nz - 1, int(floor((az + max(0.0, abz, acz) + reach - z0) * inv)))
            if i0 > i1:
                continue
            uxh, abxh, acxh = ux * h, abx * h, acx * h
            apx0 = x0 + i0 * h - ax
            for k in range(k0, k1 + 1):
                apz = z0 + k * h - az
                for j in range(j0, j1 + 1):
                    apy = y0 + j * h - ay
                    row = nx * (j + ny * k)
                    apx = apx0
                    pd = ux * apx + uy * apy + uz * apz
                    d1 = abx * apx + aby * apy + abz * apz
                    d2 = acx * apx + acy * apy + acz * apz
                    yz = apy * apy + apz * apz
                    for idx in range(row + i0, row + i1 + 1):
                        limit = best[idx]
                        if pd * pd < limit:
                            # the squared distance to the triangle, by the region the point is over
                            if d1 <= 0.0 and d2 <= 0.0:
                                dist = apx * apx + yz
                            else:
                                d3 = d1 - abab
                                d4 = d2 - abac
                                if d3 >= 0.0 and d4 <= d3:
                                    dist = apx * apx + yz - 2.0 * d1 + abab
                                elif d1 * d4 - d3 * d2 <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
                                    dist = apx * apx + yz - d1 * d1 / abab
                                else:
                                    d5 = d1 - abac
                                    d6 = d2 - acac
                                    if d6 >= 0.0 and d5 <= d6:
                                        dist = apx * apx + yz - 2.0 * d2 + acac
                                    elif d5 * d2 - d1 * d6 <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
                                        dist = apx * apx + yz - d2 * d2 / acac
                                    else:
                                        e1 = d4 - d3
                                        e2 = d5 - d6
                                        if d3 * d6 - d5 * d4 <= 0.0 and e1 >= 0.0 and e2 >= 0.0:
                                            dist = apx * apx + yz - 2.0 * d1 + abab - e1 * e1 / (e1 + e2)
                                        else:
                                            dist = pd * pd
                            if dist < limit:
                                best[idx] = dist if dist > 0.0 else 0.0
                                near[idx] = t
                        apx += h
                        pd += uxh
                        d1 += abxh
                        d2 += acxh
        # the sign: which side of the nearest face, edge or corner the node is on
        phi = [reach] * count
        recs = self.recs
        pending: List[int] = []
        for idx in range(count):
            t = near[idx]
            if t < 0:
                continue
            i = idx % nx
            j = (idx // nx) % ny
            k = idx // (nx * ny)
            px, py, pz = x0 + i * h, y0 + j * h, z0 + k * h
            d, qx, qy, qz, where = _closest(recs[t], px, py, pz)
            out = self._outward(t, where)
            side = (px - qx) * out[0] + (py - qy) * out[1] + (pz - qz) * out[2]
            phi[idx] = -math.sqrt(d) if side < 0.0 else math.sqrt(d)
            pending.append(idx)
        # farther out a node is on the side its neighbour is on: there is no surface between them
        nxy = nx * ny
        while pending:
            following: List[int] = []
            for idx in pending:
                if phi[idx] >= 0.0:
                    continue
                i = idx % nx
                j = (idx // nx) % ny
                k = idx // nxy
                for other, ok in ((idx - 1, i > 0), (idx + 1, i < nx - 1), (idx - nx, j > 0), (idx + nx, j < ny - 1),
                                  (idx - nxy, k > 0), (idx + nxy, k < nz - 1)):
                    if ok and near[other] < 0 and phi[other] > 0.0:
                        phi[other] = -reach
                        following.append(other)
            pending = following
        self.phi: List[float] = phi
        self.near: List[int] = near
        self.reach = reach  # nodes nearer to the surface than this know their distance
        self._kinds: Dict[int, Any] = {}
        self._slopes: Dict[int, Vec] = {}

    def extend(self, limit: Optional[float] = None) -> None:
        """Work out the distance at nodes farther from the surface as well: up to ``limit`` from it, or
        everywhere. The nodes are taken nearest first; each offers the triangle it is nearest to to its
        neighbours, which walk over the mesh from it to their own nearest point."""
        if self.whole or (limit is not None and limit <= self.reach):
            return
        nx, ny, nz = self.n
        nxy = nx * ny
        x0, y0, z0 = self.lo
        h = self.cell
        phi, near = self.phi, self.near
        search = self._search
        heap = self._heap
        offered = self._offered

        def offer(idx: int, t: int) -> None:
            old = offered.get(idx)
            if old is not None and old[1] == t:
                return
            found = search(x0 + (idx % nx) * h, y0 + ((idx // nx) % ny) * h, z0 + (idx // nxy) * h, (t,), 1.0)
            if old is None or found[0] < old[0]:
                offered[idx] = (found[0], found[1])
                heappush(heap, (found[0], idx))

        def neighbours(idx: int) -> List[int]:
            i = idx % nx
            j = (idx // nx) % ny
            k = idx // nxy
            return [other for other, ok in ((idx - 1, i > 0), (idx + 1, i < nx - 1), (idx - nx, j > 0),
                                            (idx + nx, j < ny - 1), (idx - nxy, k > 0), (idx + nxy, k < nz - 1))
                    if ok and near[other] < 0]

        if heap is None:
            heap = self._heap = []
            for idx in range(len(near)):
                t = near[idx]
                if t >= 0:
                    for other in neighbours(idx):
                        offer(other, t)
        stop = None if limit is None else limit * limit
        while heap:
            d, idx = heap[0]
            if stop is not None and d > stop:
                break
            heappop(heap)
            if near[idx] >= 0 or offered[idx][0] != d:
                continue
            t = near[idx] = offered.pop(idx)[1]
            phi[idx] = -math.sqrt(d) if phi[idx] < 0.0 else math.sqrt(d)
            for other in neighbours(idx):
                offer(other, t)
        self._kinds = {}
        self._slopes = {}
        if heap:
            self.reach = max(self.reach, limit or 0.0)
        else:
            self.whole = True
            self.reach = float("inf")

    # -- distance --------------------------------------------------------------
    def _search(self, px: float, py: float, pz: float, seeds: Sequence[int], almost: float = ALMOST
                ) -> Tuple[float, int, float, float, float, int]:
        """The nearest point of the mesh that can be walked to from the ``seeds`` triangles: (squared
        distance, triangle, x, y, z, where on the triangle). The walk goes on from every triangle that is
        nearer than the nearest so far, or all but as near: over the flat strips of a round hole, seen
        from inside, the way to the nearest strip leads over the two triangles of each, and one of the two
        can be a little farther away than the last."""
        recs, across, around, tris = self.recs, self.across, self.around, self.triangles
        best = 1e300
        hit = (-1, 0.0, 0.0, 0.0, 0)
        seen = set()
        stack = list(seeds)
        while stack:
            t = stack.pop()
            if t in seen:
                continue
            seen.add(t)
            d, qx, qy, qz, where = _closest(recs[t], px, py, pz)
            if d < best * almost:
                if d < best:
                    best = d
                    hit = (t, qx, qy, qz, where)
                if where in (1, 2, 3):
                    stack.extend(around[tris[t][where - 1]])
                else:
                    stack.extend(across[t])
        return (best,) + hit  # type: ignore[return-value]

    def _minima(self, px: float, py: float, pz: float, seeds: Sequence[int]
                ) -> List[Tuple[float, int, float, float, float, int]]:
        """Every place the mesh is locally nearest to p, walking from each seed on its own (a ball in a
        groove is nearest to each of its sides)."""
        out: List[Tuple[float, int, float, float, float, int]] = []
        ends = set()
        for seed in seeds:
            found = self._search(px, py, pz, (seed,))
            d, t, qx, qy, qz, _where = found
            if t in ends:
                continue
            ends.add(t)
            if any((qx - o[2]) ** 2 + (qy - o[3]) ** 2 + (qz - o[4]) ** 2 <= 1e-12 * (d + 1e-300) for o in out):
                continue  # the same point, reached over the triangle next to it
            out.append(found)
        return out

    def _signed(self, px: float, py: float, pz: float, hit: Tuple[float, int, float, float, float, int]
                ) -> Tuple[float, float, float, float]:
        """(signed distance, the direction out of the material) for a nearest point found by a walk."""
        d, t, qx, qy, qz, where = hit
        out = self._outward(t, where)
        dx, dy, dz = px - qx, py - qy, pz - qz
        inside = dx * out[0] + dy * out[1] + dz * out[2] < 0.0
        dist = math.sqrt(d)
        if where == 0:  # over a face: straight along its normal
            n = out
        elif dist > 1e-9 * self.radius:
            k = (-1.0 if inside else 1.0) / dist
            n = (dx * k, dy * k, dz * k)
        else:
            length = norm(out) or 1.0
            n = (out[0] / length, out[1] / length, out[2] / length)
        return (-dist if inside else dist), n[0], n[1], n[2]

    def _kind(self, base: int) -> Any:
        """What the cell whose lowest node is ``base`` is like: False when the distance in it can be
        interpolated from its nodes (they all see the surface from the same side), else the triangles its
        nodes are nearest to, to search from."""
        kind = self._kinds.get(base)
        if kind is not None:
            return kind
        nx, ny, _nz = self.n
        nxy = nx * ny
        near = self.near
        seeds: List[int] = []
        first: Optional[Vec] = None
        smooth = True
        for idx in (base, base + 1, base + nx, base + nx + 1, base + nxy, base + nxy + 1, base + nxy + nx,
                    base + nxy + nx + 1):
            t = near[idx]
            if t < 0:
                smooth = False
                continue
            if t not in seeds:
                seeds.append(t)
            if not smooth:
                continue
            n = self._slope(idx)
            if first is None:
                first = n
            elif first[0] * n[0] + first[1] * n[1] + first[2] * n[2] < SMOOTH:
                smooth = False
        kind = False if smooth else tuple(seeds)
        self._kinds[base] = kind
        return kind

    def _cell(self, x: float, y: float, z: float) -> Tuple[int, float, float, float]:
        """The cell a point is in, or the nearest one: (its lowest node, and how far along it the point
        is in x, y and z, from 0 to 1)."""
        nx, ny, nz = self.n
        inv = 1.0 / self.cell
        fx = min(max((x - self.lo[0]) * inv, 0.0), nx - 1.000001)
        fy = min(max((y - self.lo[1]) * inv, 0.0), ny - 1.000001)
        fz = min(max((z - self.lo[2]) * inv, 0.0), nz - 1.000001)
        i, j, k = int(fx), int(fy), int(fz)
        return i + nx * (j + ny * k), fx - i, fy - j, fz - k

    def _lerp(self, base: int, u: float, v: float, w: float) -> Tuple[float, float, float, float]:
        """The distance interpolated in a cell, and its slope in x, y and z."""
        nx, ny, _nz = self.n
        phi = self.phi
        top = base + nx * ny
        c000, c100, c010, c110 = phi[base], phi[base + 1], phi[base + nx], phi[base + nx + 1]
        c001, c101, c011, c111 = phi[top], phi[top + 1], phi[top + nx], phi[top + nx + 1]
        u1, v1, w1 = 1.0 - u, 1.0 - v, 1.0 - w
        a00 = c000 * u1 + c100 * u
        a10 = c010 * u1 + c110 * u
        a01 = c001 * u1 + c101 * u
        a11 = c011 * u1 + c111 * u
        b0 = a00 * v1 + a10 * v
        b1 = a01 * v1 + a11 * v
        inv = 1.0 / self.cell
        gx = ((c100 - c000) * v1 + (c110 - c010) * v) * w1 + ((c101 - c001) * v1 + (c111 - c011) * v) * w
        gy = (a10 - a00) * w1 + (a11 - a01) * w
        return b0 * w1 + b1 * w, gx * inv, gy * inv, (b1 - b0) * inv

    def _slope(self, idx: int) -> Vec:
        """The direction in which the distance grows at a node that knows its nearest triangle: the way
        from the nearest point of the surface (exact for a flat face, whatever is next to it)."""
        slope = self._slopes.get(idx)
        if slope is None:
            nx, ny, _nz = self.n
            h = self.cell
            px = self.lo[0] + (idx % nx) * h
            py = self.lo[1] + ((idx // nx) % ny) * h
            pz = self.lo[2] + (idx // (nx * ny)) * h
            t = self.near[idx]
            hit = _closest(self.recs[t], px, py, pz)
            slope = self._signed(px, py, pz, (hit[0], t) + hit[1:])[1:]  # type: ignore[assignment]
            self._slopes[idx] = slope
        return slope

    def _fair(self, base: int, u: float, v: float, w: float) -> Tuple[float, float, float, float]:
        """The distance and its slope in a cell that can be interpolated, from the distance and its
        direction at the cell's eight nodes (cubic curves between them). Exact over a flat face and close
        over a curved one, and the slope makes no jump from one such cell to the next, so a ball that
        slides along a curved wall is not jolted at every cell."""
        nx, ny, _nz = self.n
        nxy = nx * ny
        phi = self.phi
        h = self.cell
        slope = self._slope
        u2, v2, w2 = u * u, v * v, w * w
        # for each direction: the weights of the value and of the slope at the near and the far node,
        # and how these change along the cell
        au = (2.0 * u2 * u - 3.0 * u2 + 1.0, 3.0 * u2 - 2.0 * u2 * u)
        av = (2.0 * v2 * v - 3.0 * v2 + 1.0, 3.0 * v2 - 2.0 * v2 * v)
        aw = (2.0 * w2 * w - 3.0 * w2 + 1.0, 3.0 * w2 - 2.0 * w2 * w)
        bu = ((u2 * u - 2.0 * u2 + u) * h, (u2 * u - u2) * h)
        bv = ((v2 * v - 2.0 * v2 + v) * h, (v2 * v - v2) * h)
        bw = ((w2 * w - 2.0 * w2 + w) * h, (w2 * w - w2) * h)
        dau = (6.0 * u2 - 6.0 * u, 6.0 * u - 6.0 * u2)
        dav = (6.0 * v2 - 6.0 * v, 6.0 * v - 6.0 * v2)
        daw = (6.0 * w2 - 6.0 * w, 6.0 * w - 6.0 * w2)
        dbu = ((3.0 * u2 - 4.0 * u + 1.0) * h, (3.0 * u2 - 2.0 * u) * h)
        dbv = ((3.0 * v2 - 4.0 * v + 1.0) * h, (3.0 * v2 - 2.0 * v) * h)
        dbw = ((3.0 * w2 - 4.0 * w + 1.0) * h, (3.0 * w2 - 2.0 * w) * h)
        value = gx = gy = gz = 0.0
        for k in (0, 1):
            for j in (0, 1):
                row = base + nx * j + nxy * k
                ajk = av[j] * aw[k]
                for i in (0, 1):
                    idx = row + i
                    f = phi[idx]
                    sx, sy, sz = slope(idx)
                    ai = au[i]
                    # the part that does not depend on u, the part that does
                    along = f * ajk + sy * bv[j] * aw[k] + sz * av[j] * bw[k]
                    value += along * ai + sx * bu[i] * ajk
                    gx += along * dau[i] + sx * dbu[i] * ajk
                    gy += (f * dav[j] * aw[k] + sy * dbv[j] * aw[k] + sz * dav[j] * bw[k]) * ai + sx * bu[i] * dav[j] * aw[k]
                    gz += (f * av[j] * daw[k] + sy * bv[j] * daw[k] + sz * av[j] * dbw[k]) * ai + sx * bu[i] * av[j] * daw[k]
        inv = 1.0 / h
        return value, gx * inv, gy * inv, gz * inv

    def value(self, x: float, y: float, z: float) -> float:
        """The interpolated distance at a point (quick, and off by up to NEAR cells where the surface has
        an edge); outside the grid it is the band's width, far nodes count as that far too."""
        nx, ny, nz = self.n
        inv = 1.0 / self.cell
        fx, fy, fz = (x - self.lo[0]) * inv, (y - self.lo[1]) * inv, (z - self.lo[2]) * inv
        if fx < 0.0 or fy < 0.0 or fz < 0.0 or fx >= nx - 1 or fy >= ny - 1 or fz >= nz - 1:
            return BAND * self.cell
        i, j, k = int(fx), int(fy), int(fz)
        return self._lerp(i + nx * (j + ny * k), fx - i, fy - j, fz - k)[0]

    def distance(self, p: Sequence[float]) -> Tuple[float, Vec, Vec]:
        """The signed distance of a point from the surface (negative inside), the direction in which it
        grows, and the point of the surface it is measured to."""
        x, y, z = float(p[0]), float(p[1]), float(p[2])
        lo, hi = self.lo, self.hi
        inside = lo[0] <= x <= hi[0] and lo[1] <= y <= hi[1] and lo[2] <= z <= hi[2]
        base, u, v, w = self._cell(x, y, z)  # outside the grid: the cell nearest to the point
        if not self.whole and self._far(base):
            self.extend()
        kind = self._kind(base)
        if kind is False and inside:
            d, gx, gy, gz = self._fair(base, u, v, w)
            length = math.sqrt(gx * gx + gy * gy + gz * gz) or 1.0
            n = (gx / length, gy / length, gz / length)
            return d, n, (x - n[0] * d, y - n[1] * d, z - n[2] * d)
        hit = self._search(x, y, z, kind or self._seeds(base))
        d, gx, gy, gz = self._signed(x, y, z, hit)
        return d, (gx, gy, gz), (hit[2], hit[3], hit[4])

    def _far(self, base: int) -> bool:
        """Whether a node of the cell does not know its distance yet."""
        nx, ny, _nz = self.n
        nxy = nx * ny
        near = self.near
        return (near[base] < 0 or near[base + 1] < 0 or near[base + nx] < 0 or near[base + nx + 1] < 0
                or near[base + nxy] < 0 or near[base + nxy + 1] < 0 or near[base + nxy + nx] < 0
                or near[base + nxy + nx + 1] < 0)

    def _seeds(self, base: int) -> Tuple[int, ...]:
        nx, ny, _nz = self.n
        nxy = nx * ny
        near = self.near
        return tuple({near[i] for i in (base, base + 1, base + nx, base + nx + 1, base + nxy, base + nxy + 1,
                                        base + nxy + nx, base + nxy + nx + 1) if near[i] >= 0})

    def probe(self, x: float, y: float, z: float, base: int, u: float, v: float, w: float, value: float
              ) -> Optional[Tuple[float, float, float, float, float, float, float]]:
        """A point in a cell, with its interpolated distance ``value``: None if it is outside the
        material, else (depth, the way out x y z, the point of the surface x y z)."""
        kind = self._kind(base)
        if kind is False:
            if value >= ROUGH * self.cell:
                return None
            d, gx, gy, gz = self._fair(base, u, v, w)
            length = math.sqrt(gx * gx + gy * gy + gz * gz)
            if d >= 0.0 or length < 1e-9:
                return None
            gx, gy, gz = gx / length, gy / length, gz / length
            return -d, gx, gy, gz, x - gx * d, y - gy * d, z - gz * d
        if not kind:  # no node of the cell is near the surface
            if value >= 0.0 or self.whole:
                return None
            self.extend()  # deep in the material: the grid has to know the distance there as well
            return self.probe(x, y, z, base, u, v, w, value)
        hit = self._search(x, y, z, kind)
        d, gx, gy, gz = self._signed(x, y, z, hit)
        if d >= 0.0:
            return None
        return -d, gx, gy, gz, hit[2], hit[3], hit[4]

    def way_out(self, x: float, y: float, z: float) -> Optional[Vec]:
        """The direction out of the material at a point on or near the surface."""
        lo, hi = self.lo, self.hi
        if not (lo[0] <= x <= hi[0] and lo[1] <= y <= hi[1] and lo[2] <= z <= hi[2]):
            return None
        base, u, v, w = self._cell(x, y, z)
        kind = self._kind(base)
        if kind is False:
            _d, gx, gy, gz = self._fair(base, u, v, w)
            length = math.sqrt(gx * gx + gy * gy + gz * gz)
            return (gx / length, gy / length, gz / length) if length > 1e-9 else None
        if not kind:
            return None
        return self._signed(x, y, z, self._search(x, y, z, kind))[1:]  # type: ignore[return-value]

    # -- the points tested against other shapes --------------------------------------
    def _sample(self, budget: int) -> None:
        """Points of the surface: its corners, points along its edges, and points spread over its faces
        (so that two flat faces that lie on each other with their edges in line still touch)."""
        pts, tris, normals, across = self.points, self.triangles, self.normals, self.across
        ridge = [False] * len(pts)  # on an edge that sticks out
        edges: List[Tuple[int, int, float]] = []
        for t, (a, b, c) in enumerate(tris):
            n = normals[t]
            for e, (p, q, r) in enumerate(((a, b, c), (b, c, a), (c, a, b))):
                u = across[t][e]
                if u < t:
                    continue
                m = normals[u]
                if n[0] * m[0] + n[1] * m[1] + n[2] * m[2] >= SHARP:
                    continue
                # the third corner of the triangle across the edge: behind this face on an edge that sticks out
                other = next(x for x in tris[u] if x != p and x != q)
                if dot(sub(pts[other], pts[p]), n) < 0.0 or dot(sub(pts[r], pts[p]), m) < 0.0:
                    ridge[p] = ridge[q] = True
                    edges.append((p, q, norm(sub(pts[q], pts[p]))))
        area = sum(self.areas)
        corners = [pts[v] for v in range(len(pts)) if ridge[v]]
        cell = 0.0
        while len(corners) > budget // 2:  # too many: one per cell of a grid that grows until they fit
            cell = cell * 1.3 if cell else 0.5 * self.cell
            taken = {}
            for p in corners:
                taken.setdefault((int(math.floor(p[0] / cell)), int(math.floor(p[1] / cell)),
                                  int(math.floor(p[2] / cell))), p)
            corners = list(taken.values())
        samples = list(corners)
        length = sum(e[2] for e in edges)
        step = max(length / max(1, budget // 4), 0.75 * self.cell)
        for p, q, size in edges:
            count = int(size / step)
            for i in range(1, count + 1):
                f = i / float(count + 1)
                samples.append(add(scale(pts[p], 1.0 - f), scale(pts[q], f)))
        self.features = len(samples)
        left = max(budget - len(samples), budget // 4)
        step = max(math.sqrt(area / left), 0.75 * self.cell)
        used: Dict[Tuple[int, int, int], bool] = {}

        def free(p: Sequence[float]) -> bool:
            key = (int(math.floor(p[0] / step)), int(math.floor(p[1] / step)), int(math.floor(p[2] / step)))
            if key in used:
                return False
            used[key] = True
            return True

        for p in samples:
            free(p)
        for v, p in enumerate(pts):
            if not ridge[v] and free(p):
                samples.append(p)
        for a, b, c in tris:
            pa, pb, pc = pts[a], pts[b], pts[c]
            longest = max(norm(sub(pb, pa)), norm(sub(pc, pb)), norm(sub(pa, pc)))
            count = int(math.ceil(longest / step))
            if count < 3:
                continue
            for i in range(1, count - 1):
                for j in range(1, count - i):
                    f, g = i / float(count), j / float(count)
                    p = (pa[0] + f * (pb[0] - pa[0]) + g * (pc[0] - pa[0]), pa[1] + f * (pb[1] - pa[1]) + g * (pc[1] - pa[1]),
                         pa[2] + f * (pb[2] - pa[2]) + g * (pc[2] - pa[2]))
                    if free(p):
                        samples.append(p)
        self.samples = samples


# ----------------------------------------------------------------------
# contacts
# ----------------------------------------------------------------------

Pose = collide.Pose


def _between(pose_a: Pose, pose_b: Pose) -> Tuple[Tuple[float, ...], Vec]:
    """The rotation and shift that take a point from a's coordinates to b's."""
    xa, ra = pose_a
    xb, rb = pose_b
    t = mt_vec(rb, sub(xa, xb))
    r = (rb[0] * ra[0] + rb[3] * ra[3] + rb[6] * ra[6], rb[0] * ra[1] + rb[3] * ra[4] + rb[6] * ra[7],
         rb[0] * ra[2] + rb[3] * ra[5] + rb[6] * ra[8],
         rb[1] * ra[0] + rb[4] * ra[3] + rb[7] * ra[6], rb[1] * ra[1] + rb[4] * ra[4] + rb[7] * ra[7],
         rb[1] * ra[2] + rb[4] * ra[5] + rb[7] * ra[8],
         rb[2] * ra[0] + rb[5] * ra[3] + rb[8] * ra[6], rb[2] * ra[1] + rb[5] * ra[4] + rb[8] * ra[7],
         rb[2] * ra[2] + rb[5] * ra[5] + rb[8] * ra[8])
    return r, t


def contacts(a: Any, pose_a: Pose, b: Any, pose_b: Pose,
             before: Optional[Tuple[Pose, Pose]] = None) -> List[Contact]:
    """Where two shapes overlap when one of them (or both) is a :class:`Solid`: as
    ``collide.pair_contacts``, (point on a, point on b, normal from b towards a, depth). ``before`` is
    where the two were at the start of the time step: a point that went into a wall is then sent back
    out the way it came."""
    back = None if before is None else (before[1], before[0])
    if a.kind == "sphere":
        return _ball(a, pose_a, b, pose_b, 1.0, before)
    if b.kind == "sphere":
        return [(pb, pa, n, d) for pa, pb, n, d in _ball(b, pose_b, a, pose_a, -1.0, back)]
    if b.kind == "solid":
        found = _points_in_solid(a.samples if a.kind == "solid" else a.shell, a, pose_a, b, pose_b, 1.0, before)
    else:
        found = _points_in_hull(a.samples, pose_a, b, pose_b, 1.0)
    if a.kind == "solid":
        other = _points_in_solid(b.samples if b.kind == "solid" else b.shell, b, pose_b, a, pose_a, -1.0, back)
    else:
        other = _points_in_hull(b.samples, pose_b, a, pose_a, -1.0)
    found += [(pb, pa, n, d) for pa, pb, n, d in other]
    return _spread(found, pose_a)


def _points_in_solid(points: Sequence[Vec], shape: Any, pose_p: Pose, solid: Solid, pose_s: Pose, sign: float,
                     before: Optional[Tuple[Pose, Pose]]) -> List[Contact]:
    """The points (of ``shape``) that are inside the solid: (the point, the point of the solid's surface
    it is pushed out to, the way out times sign, depth), the points each in its own body's coordinates."""
    r, t = _between(pose_p, pose_s)
    r0, r1, r2, r3, r4, r5, r6, r7, r8 = r
    tx, ty, tz = t
    h = solid.cell
    nx, ny, nz = solid.n
    x0, y0, z0 = solid.lo
    # nothing of the shape reaches the grid: done
    c = shape.center
    cx = r0 * c[0] + r1 * c[1] + r2 * c[2] + tx
    cy = r3 * c[0] + r4 * c[1] + r5 * c[2] + ty
    cz = r6 * c[0] + r7 * c[1] + r8 * c[2] + tz
    reach = shape.radius
    hi = solid.hi
    if (cx + reach < x0 or cy + reach < y0 or cz + reach < z0 or cx - reach > hi[0] or cy - reach > hi[1]
            or cz - reach > hi[2]):
        return []
    near = NEAR * h
    moved = 0.0
    start = None
    if before is not None:
        start = _between(before[0], before[1])
        s, st = start
        turn = math.sqrt(sum((r[i] - s[i]) ** 2 for i in range(9)))
        moved = norm(sub(t, st)) + turn * (norm(c) + reach)
        if moved > 0.5 * h:
            near = max(near, moved)  # fast: a point may have gone right through a wall in this step
    inv = 1.0 / h
    mx, my, mz = nx - 1.0, ny - 1.0, nz - 1.0
    nxy = nx * ny
    phi = solid.phi
    rs = pose_s[1]
    out: List[Contact] = []
    for p in points:
        px, py, pz = p
        x = r0 * px + r1 * py + r2 * pz + tx
        fx = (x - x0) * inv
        if fx < 0.0 or fx >= mx:
            continue
        y = r3 * px + r4 * py + r5 * pz + ty
        fy = (y - y0) * inv
        if fy < 0.0 or fy >= my:
            continue
        z = r6 * px + r7 * py + r8 * pz + tz
        fz = (z - z0) * inv
        if fz < 0.0 or fz >= mz:
            continue
        i, j, k = int(fx), int(fy), int(fz)
        u, v, w = fx - i, fy - j, fz - k
        base = i + nx * (j + ny * k)
        top = base + nxy
        u1 = 1.0 - u
        a00 = phi[base] * u1 + phi[base + 1] * u
        a10 = phi[base + nx] * u1 + phi[base + nx + 1] * u
        a01 = phi[top] * u1 + phi[top + 1] * u
        a11 = phi[top + nx] * u1 + phi[top + nx + 1] * u
        value = (a00 + (a10 - a00) * v) * (1.0 - w) + (a01 + (a11 - a01) * v) * w
        if value >= near:
            continue
        hit = solid.probe(x, y, z, base, u, v, w, value)
        if start is not None and (hit is not None or (moved > 0.5 * h and value < moved)):
            # where the point was at the start of the step, in the solid's coordinates
            s, st = start
            ox = s[0] * px + s[1] * py + s[2] * pz + st[0]
            oy = s[3] * px + s[4] * py + s[5] * pz + st[1]
            oz = s[6] * px + s[7] * py + s[8] * pz + st[2]
            if hit is None:
                hit = _entry(solid, ox, oy, oz, x, y, z)  # it may have gone right through a wall
            elif hit[1] * (x - ox) + hit[2] * (y - oy) + hit[3] * (z - oz) > 0.25 * h:
                # the way out is the way it was going: it came in through the other side of a wall
                hit = _entry(solid, ox, oy, oz, x, y, z) or hit
        if hit is None:
            continue
        depth, gx, gy, gz, qx, qy, qz = hit
        n = (rs[0] * gx + rs[1] * gy + rs[2] * gz, rs[3] * gx + rs[4] * gy + rs[5] * gz,
             rs[6] * gx + rs[7] * gy + rs[8] * gz)
        out.append((p, (qx, qy, qz), (n[0] * sign, n[1] * sign, n[2] * sign), depth))
    return out


def _entry(solid: Solid, ox: float, oy: float, oz: float, x: float, y: float, z: float
           ) -> Optional[Tuple[float, float, float, float, float, float, float]]:
    """Where a point that moved from o (outside) to p went into the solid, as a contact for p: (how far
    p is behind the surface there, the way out, the point it went in at). None if it did not go in."""
    value = solid.value
    if value(ox, oy, oz) <= 0.0:
        return None
    dx, dy, dz = x - ox, y - oy, z - oz
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    steps = max(1, int(math.ceil(length / (0.5 * solid.cell))))
    lo = 0.0
    hi = None
    for i in range(1, steps + 1):
        f = i / float(steps)
        if value(ox + f * dx, oy + f * dy, oz + f * dz) < 0.0:
            hi = f
            break
        lo = f
    if hi is None:
        return None
    for _ in range(12):
        f = 0.5 * (lo + hi)
        if value(ox + f * dx, oy + f * dy, oz + f * dz) < 0.0:
            hi = f
        else:
            lo = f
    ex, ey, ez = ox + lo * dx, oy + lo * dy, oz + lo * dz
    n = solid.way_out(ex, ey, ez)
    if n is None:
        return None
    depth = n[0] * (ex - x) + n[1] * (ey - y) + n[2] * (ez - z)
    if depth <= 0.0:
        return None
    return depth, n[0], n[1], n[2], ex, ey, ez


def _points_in_hull(points: Sequence[Vec], pose_p: Pose, hull: Any, pose_h: Pose, sign: float) -> List[Contact]:
    """The points that are inside the convex hull, each pushed out through the face it is nearest to."""
    r, t = _between(pose_p, pose_h)
    r0, r1, r2, r3, r4, r5, r6, r7, r8 = r
    tx, ty, tz = t
    cx, cy, cz = hull.center
    limit = hull.radius * hull.radius
    planes = hull.planes
    rh = pose_h[1]
    out: List[Contact] = []
    for p in points:
        px, py, pz = p
        x = r0 * px + r1 * py + r2 * pz + tx
        y = r3 * px + r4 * py + r5 * pz + ty
        z = r6 * px + r7 * py + r8 * pz + tz
        dx, dy, dz = x - cx, y - cy, z - cz
        if dx * dx + dy * dy + dz * dz > limit:
            continue
        best, face = -1e300, None
        for n in planes:
            d = n[0] * x + n[1] * y + n[2] * z - n[3]
            if d > best:
                if d >= 0.0:
                    face = None
                    break
                best, face = d, n
        if face is None:
            continue
        world = m_vec(rh, face[:3])
        out.append((p, (x - face[0] * best, y - face[1] * best, z - face[2] * best),
                    (world[0] * sign, world[1] * sign, world[2] * sign), -best))
    return out


def _ball(ball: Any, pose_s: Pose, solid: Solid, pose_b: Pose, sign: float,
          before: Optional[Tuple[Pose, Pose]] = None) -> List[Contact]:
    """A ball against a solid: (point on the ball, point on the solid, the way out of the solid times
    sign, depth). The ball stays an exact ball: its centre is measured against the solid."""
    world_c = collide.to_world(pose_s, ball.center)
    cx, cy, cz = collide.to_local(pose_b, world_c)
    radius = ball.radius
    lo, hi = solid.lo, solid.hi
    if (cx + radius < lo[0] or cy + radius < lo[1] or cz + radius < lo[2] or cx - radius > hi[0]
            or cy - radius > hi[1] or cz - radius > hi[2]):
        return []
    # the centre is a radius from what the ball touches: the grid has to know the distance that far out
    solid.extend(radius + 6.0 * solid.cell)
    inside = lo[0] <= cx <= hi[0] and lo[1] <= cy <= hi[1] and lo[2] <= cz <= hi[2]
    base, u, v, w = solid._cell(cx, cy, cz)
    if solid._far(base):
        if solid.phi[base] > 0.0:
            return []  # farther from the surface than the grid knows: not touching
        solid.extend()  # the centre is deep in the material
    touching: List[Tuple[float, float, float, float]] = []  # depth, and the way out of the solid
    kind = solid._kind(base)
    if inside and kind is False:
        d, gx, gy, gz = solid._fair(base, u, v, w)
        length = math.sqrt(gx * gx + gy * gy + gz * gz)
        if d < radius and length > 1e-9:
            way = (gx / length, gy / length, gz / length)
            if before is not None:
                way = _way_before(ball, solid, before, way)
            touching.append((radius - d, way[0], way[1], way[2]))
    else:
        if inside and solid._lerp(base, u, v, w)[0] > radius + NEAR * solid.cell:
            return []
        seeds = kind if kind else solid._seeds(base)
        hits = solid._minima(cx, cy, cz, seeds)
        if hits:
            nearest = min(hits)
            d, gx, gy, gz = solid._signed(cx, cy, cz, nearest)
            if d <= 0.0:  # the centre itself is in the material
                touching.append((radius - d, gx, gy, gz))
            else:
                for hit in hits:
                    d, gx, gy, gz = solid._signed(cx, cy, cz, hit)
                    if 0.0 < d < radius:
                        touching.append((radius - d, gx, gy, gz))
    # corners and edges that stick into the ball from where the walk did not look
    limit = radius * radius
    samples = solid.samples
    for index in range(solid.features):
        px, py, pz = samples[index]
        dx, dy, dz = cx - px, cy - py, cz - pz
        dd = dx * dx + dy * dy + dz * dz
        if dd >= limit or dd < 1e-24:
            continue
        d = math.sqrt(dd)
        touching.append((radius - d, dx / d, dy / d, dz / d))
    if not touching:
        return []
    touching.sort(reverse=True)
    kept: List[Tuple[float, float, float, float]] = []
    for item in touching:  # one contact per direction, the deepest
        if all(item[1] * o[1] + item[2] * o[2] + item[3] * o[3] < 0.985 for o in kept):
            kept.append(item)
            if len(kept) == 6:
                break
    rb = pose_b[1]
    out: List[Contact] = []
    for depth, gx, gy, gz in kept:
        n = (rb[0] * gx + rb[1] * gy + rb[2] * gz, rb[3] * gx + rb[4] * gy + rb[5] * gz,
             rb[6] * gx + rb[7] * gy + rb[8] * gz)
        on_ball = sub(world_c, scale(n, radius))
        on_solid = add(on_ball, scale(n, depth))
        out.append((collide.to_local(pose_s, on_ball), collide.to_local(pose_b, on_solid),
                    (n[0] * sign, n[1] * sign, n[2] * sign), depth))
    return out


def _way_before(ball: Any, solid: Solid, before: Tuple[Pose, Pose], way: Vec) -> Vec:
    """The way out of the solid for a ball that slides along a curved wall: the one at the start of the
    time step, where the ball was touching already. The free move of the step took the ball a little
    into the wall; pushed back out along the direction at the new place it would have come less far along
    the wall than it went (more, over a bulge), and so lose (or gain) speed in every step."""
    cx, cy, cz = collide.to_local(before[1], collide.to_world(before[0], ball.center))
    lo, hi = solid.lo, solid.hi
    if not (lo[0] <= cx <= hi[0] and lo[1] <= cy <= hi[1] and lo[2] <= cz <= hi[2]):
        return way
    base, u, v, w = solid._cell(cx, cy, cz)
    if solid._kind(base) is not False:
        return way
    d, gx, gy, gz = solid._fair(base, u, v, w)
    length = math.sqrt(gx * gx + gy * gy + gz * gz)
    if d > ball.radius + TOUCHING * solid.cell or length < 1e-9:
        return way  # it was not touching then: it has just arrived
    old = (gx / length, gy / length, gz / length)
    return old if dot(old, way) > SMOOTH else way


def _spread(found: List[Contact], pose_a: Pose) -> List[Contact]:
    """A bounded number of the contacts: they are sorted by the direction they push in (the floor of a
    pocket, each of its walls), and each direction keeps its deepest and those farthest from it."""
    if len(found) <= PER_SIDE:
        return found
    sides: List[Tuple[Vec, List[Contact]]] = []
    for item in found:
        n = item[2]
        for m, members in sides:
            if m[0] * n[0] + m[1] * n[1] + m[2] * n[2] > 0.9:
                members.append(item)
                break
        else:
            sides.append((n, [item]))
    sides.sort(key=lambda side: -max(c[3] for c in side[1]))
    share = max(PER_SIDE, collide.MAX_PAIR_CONTACTS // len(sides))
    out: List[Contact] = []
    for _n, members in sides:
        if len(out) + min(len(members), PER_SIDE) > MAX_CONTACTS:
            break
        out += _far_apart(members, pose_a, min(share, MAX_CONTACTS - len(out)))
    return out


def _far_apart(found: List[Contact], pose_a: Pose, count: int) -> List[Contact]:
    """``count`` of the contacts: the deepest, then those farthest from the ones kept."""
    if len(found) <= count:
        return found
    where = [collide.to_world(pose_a, f[0]) for f in found]
    keep = [max(range(len(found)), key=lambda i: found[i][3])]
    far = [norm(sub(where[i], where[keep[0]])) for i in range(len(found))]
    while len(keep) < count:
        k = max(range(len(found)), key=lambda i: far[i])
        if far[k] <= 0.0:
            break
        keep.append(k)
        far = [min(far[i], norm(sub(where[i], where[k]))) for i in range(len(found))]
    return [found[i] for i in keep]
