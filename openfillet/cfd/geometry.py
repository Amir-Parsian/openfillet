"""Geometry for a flow analysis, on plain tuples: the frame the stream is described in, surfaces as
triangles, their STL and sharp edges for the mesher, and the area a part shows to the stream.

Lengths are metres here (OpenFOAM's unit); the tools convert from the document's millimetres.
"""

from __future__ import annotations

import math
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

Vec = Tuple[float, float, float]
Tri = Tuple[Vec, Vec, Vec]
Frame = Tuple[Vec, Vec, Vec]  # rows: the frame's x, y and z axes in document coordinates


def sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def add(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def scale(a: Sequence[float], s: float) -> Vec:
    return (a[0] * s, a[1] * s, a[2] * s)


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def length(a: Sequence[float]) -> float:
    return math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])


def unit(a: Sequence[float], what: str = "the vector") -> Vec:
    n = length(a)
    if n < 1e-12:
        raise ValueError("%s has no length" % what)
    return (a[0] / n, a[1] / n, a[2] / n)


IDENTITY: Frame = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def flow_frame(direction: Sequence[float], up: Optional[Sequence[float]] = None) -> Frame:
    """The frame a stream is analysed in: x along ``direction`` (the way the fluid moves), z as close
    to ``up`` as a right angle to x allows (the lift direction), y to the side.

    Without ``up``, z is the document's +Z, or +Y for a stream along Z."""
    ex = unit(direction, "the flow direction")
    if up is None:
        up = (0.0, 0.0, 1.0) if abs(ex[2]) < 0.999 else (0.0, 1.0, 0.0)
    upn = unit(up, "the up direction")
    ez = sub(upn, scale(ex, dot(upn, ex)))
    if length(ez) < 1e-6:
        raise ValueError("the up direction is along the flow; give one across it (lift is measured along it)")
    ez = unit(ez)
    return (ex, cross(ez, ex), ez)


def into(frame: Frame, p: Sequence[float]) -> Vec:
    """A document point or vector in the frame's coordinates."""
    return (dot(frame[0], p), dot(frame[1], p), dot(frame[2], p))


def out_of(frame: Frame, p: Sequence[float]) -> Vec:
    """Back to document coordinates."""
    return (frame[0][0] * p[0] + frame[1][0] * p[1] + frame[2][0] * p[2],
            frame[0][1] * p[0] + frame[1][1] * p[1] + frame[2][1] * p[2],
            frame[0][2] * p[0] + frame[1][2] * p[1] + frame[2][2] * p[2])


def bounds(triangles: Iterable[Tri]) -> Tuple[Vec, Vec]:
    lo = [math.inf, math.inf, math.inf]
    hi = [-math.inf, -math.inf, -math.inf]
    for t in triangles:
        for p in t:
            for k in range(3):
                if p[k] < lo[k]:
                    lo[k] = p[k]
                if p[k] > hi[k]:
                    hi[k] = p[k]
    if lo[0] == math.inf:
        raise ValueError("the surface has no triangles")
    return (lo[0], lo[1], lo[2]), (hi[0], hi[1], hi[2])


def tri_normal_area(t: Tri) -> Tuple[Vec, float]:
    n = cross(sub(t[1], t[0]), sub(t[2], t[0]))
    a = length(n)
    if a < 1e-30:
        return (0.0, 0.0, 0.0), 0.0
    return (n[0] / a, n[1] / a, n[2] / a), 0.5 * a


def area(triangles: Iterable[Tri]) -> float:
    return sum(tri_normal_area(t)[1] for t in triangles)


def enclosed_volume(triangles: Iterable[Tri]) -> float:
    """Volume inside a closed surface whose triangles face outward."""
    return sum(dot(t[0], cross(t[1], t[2])) for t in triangles) / 6.0


# ----------------------------------------------------------------------
# files for the mesher
# ----------------------------------------------------------------------

def stl_text(regions: Dict[str, Sequence[Tri]]) -> str:
    """An ASCII STL with one ``solid`` per region; snappyHexMesh makes a patch of each."""
    out: List[str] = []
    for name, tris in regions.items():
        out.append("solid %s" % name)
        for t in tris:
            n, a = tri_normal_area(t)
            if a <= 0.0:
                continue  # a degenerate triangle has nothing to snap to
            out.append(" facet normal %.6e %.6e %.6e\n  outer loop" % n)
            for p in t:
                out.append("   vertex %.9e %.9e %.9e" % (p[0], p[1], p[2]))
            out.append("  endloop\n endfacet")
        out.append("endsolid %s" % name)
    return "\n".join(out) + "\n"


Side = Tuple[Vec, int, int]  # of a triangle at an edge: its normal, its group, its number


def _edges(triangles: Sequence[Tri],
           groups: Optional[Sequence[int]] = None) -> Tuple[List[Vec], Dict[Tuple[int, int], List[Side]]]:
    """(points, edges): the surface's vertices, welded, and for every edge between two of them the
    triangles that meet there."""
    lo, hi = bounds(triangles)
    size = max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) or 1.0
    grid = size * 1e-7  # weld vertices closer than this
    index: Dict[Tuple[int, int, int], int] = {}
    points: List[Vec] = []

    def vertex(p: Vec) -> int:
        key = (int(round(p[0] / grid)), int(round(p[1] / grid)), int(round(p[2] / grid)))
        k = index.get(key)
        if k is None:
            k = index[key] = len(points)
            points.append(p)
        return k

    sides: Dict[Tuple[int, int], List[Side]] = {}
    for number, t in enumerate(triangles):
        n, a = tri_normal_area(t)
        if a <= 0.0:
            continue
        group = groups[number] if groups is not None else 0
        v = [vertex(p) for p in t]
        for i in range(3):
            p, q = v[i], v[(i + 1) % 3]
            if p != q:
                sides.setdefault((p, q) if p < q else (q, p), []).append((n, group, number))
    return points, sides


def feature_edges(triangles: Sequence[Tri], angle: float = 30.0,
                  groups: Optional[Sequence[int]] = None) -> Tuple[List[Vec], List[Tuple[int, int]]]:
    """(points, edges) of the surface's sharp edges: where two triangles meet at more than ``angle``
    degrees, and edges with one or more than two triangles. The mesher snaps cell edges onto them,
    which keeps a part's corners sharp.

    ``groups`` gives each triangle a number (the region of the surface it belongs to); an edge
    between two groups counts as sharp too, so the border of an opening that lies flat in a wall
    is followed as well."""
    points, sides = _edges(triangles, groups)
    limit = math.cos(math.radians(angle))
    sharp = [e for e, met in sides.items()
             if len(met) != 2 or met[0][1] != met[1][1] or dot(met[0][0], met[1][0]) < limit]
    used = sorted({k for e in sharp for k in e})
    renumber = {k: i for i, k in enumerate(used)}
    return [points[k] for k in used], [(renumber[p], renumber[q]) for p, q in sharp]


def curved_share(triangles: Sequence[Tri], angle: float = 30.0, flat: float = 0.1) -> float:
    """The share of the surface's area that is smoothly curved: triangles that meet a neighbour at
    more than ``flat`` and less than ``angle`` degrees. 0 for a box, 1 for a sphere."""
    _points, sides = _edges(triangles)
    least, most = math.cos(math.radians(angle)), math.cos(math.radians(flat))
    curved = set()
    for met in sides.values():
        if len(met) == 2 and least <= dot(met[0][0], met[1][0]) < most:
            curved.update((met[0][2], met[1][2]))
    total = area(triangles)
    return sum(tri_normal_area(triangles[k])[1] for k in curved) / total if total > 0.0 else 0.0


def emesh_text(points: Sequence[Vec], edges: Sequence[Tuple[int, int]], name: str = "part.eMesh") -> str:
    """An OpenFOAM feature edge mesh (``constant/triSurface/*.eMesh``)."""
    out = ["FoamFile\n{\n    version 2.0;\n    format ascii;\n    class featureEdgeMesh;\n"
           "    location \"constant/triSurface\";\n    object %s;\n}\n" % name,
           "%d\n(" % len(points)]
    out += ["(%.9e %.9e %.9e)" % (p[0], p[1], p[2]) for p in points]
    out.append(")\n\n%d\n(" % len(edges))
    out += ["(%d %d)" % e for e in edges]
    out.append(")\n")
    return "\n".join(out)


# ----------------------------------------------------------------------
# the area a part shows to the stream
# ----------------------------------------------------------------------

def projected_area(triangles: Sequence[Tri], axis: int = 0, cells: int = 400) -> float:
    """Area of the surface's shadow along coordinate ``axis`` (0 = x): the frontal area of a part
    whose triangles are in the stream's frame. The shadow is counted on a grid of ``cells`` pixels
    along its longer side, so holes through the part are left out and overlapping faces count once."""
    u, v = [k for k in range(3) if k != axis]
    lo, hi = bounds(triangles)
    width, height = hi[u] - lo[u], hi[v] - lo[v]
    if width <= 0.0 or height <= 0.0:
        return 0.0
    step = max(width, height) / cells
    nx, ny = int(math.ceil(width / step)) + 1, int(math.ceil(height / step)) + 1
    rows = [bytearray(nx) for _ in range(ny)]
    for t in triangles:
        pts = [((p[u] - lo[u]) / step, (p[v] - lo[v]) / step) for p in t]
        y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
        # pixel centres at k + 0.5
        for j in range(max(0, int(math.ceil(y0 - 0.5))), min(ny - 1, int(math.floor(y1 - 0.5))) + 1):
            y = j + 0.5
            xs: List[float] = []
            for i in range(3):
                (xa, ya), (xb, yb) = pts[i], pts[(i + 1) % 3]
                if (ya <= y < yb) or (yb <= y < ya):
                    xs.append(xa + (y - ya) / (yb - ya) * (xb - xa))
            if len(xs) < 2:
                continue
            a = max(0, int(math.ceil(min(xs) - 0.5)))
            b = min(nx - 1, int(math.floor(max(xs) - 0.5)))
            if b >= a:
                rows[j][a:b + 1] = b"\x01" * (b - a + 1)
    return sum(r.count(1) for r in rows) * step * step
