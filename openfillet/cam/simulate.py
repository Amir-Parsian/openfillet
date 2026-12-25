"""Material removal from a G-code program on a height map, compared with the part: gouges (the tool cut
into the part), material left on the part, and rapid moves through the stock.

The stock is a grid of columns seen from above (program coordinates: Z0 on the stock's top), each as
high as the stock until a tool passes over it. Each move lowers the columns within the tool's radius to
the tool's tip, raised by the tool's shape: flat for end mills, a cone for drills (118 degrees) and
V-bits (90 degrees). The part is a height map too, of its highest surface over each column (from its
triangles), so this is a check from above: it suits 2.5D milling from the top, one setup at a time.

To tell a gouge from the grid's own steps at the part's walls, a column counts as gouged only when it is
lower than the part over it and all its neighbours, and as left over only when it is higher than the
part over it and all its neighbours (by ``tolerance``). Features as narrow as a column or two can hide.
Pure Python; the grid is sized to stay near ``MAX_CELLS`` columns.
"""

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .gcode import Segment

MAX_CELLS = 160000
NONE = -1e30  # no part over this column
CONE = {"drill": 1.0 / math.tan(math.radians(59)), "v-bit": 1.0}  # height gained per mm from the axis


class Grid:
    def __init__(self, box: Tuple[float, float, float, float], resolution: float, height: float):
        self.x0, self.y0, x1, y1 = box
        self.res = resolution
        self.nx = max(1, int(math.ceil((x1 - self.x0) / resolution)))
        self.ny = max(1, int(math.ceil((y1 - self.y0) / resolution)))
        self.h = [height] * (self.nx * self.ny)

    def center(self, i: int, j: int) -> Tuple[float, float]:
        return self.x0 + (i + 0.5) * self.res, self.y0 + (j + 0.5) * self.res

    def cells(self, xmin: float, ymin: float, xmax: float, ymax: float):
        i0 = max(0, int(math.floor((xmin - self.x0) / self.res - 0.5)))
        i1 = min(self.nx - 1, int(math.ceil((xmax - self.x0) / self.res - 0.5)))
        j0 = max(0, int(math.floor((ymin - self.y0) / self.res - 0.5)))
        j1 = min(self.ny - 1, int(math.ceil((ymax - self.y0) / self.res - 0.5)))
        for j in range(j0, j1 + 1):
            for i in range(i0, i1 + 1):
                yield i, j

    def at(self, x: float, y: float) -> Optional[int]:
        i, j = int((x - self.x0) / self.res), int((y - self.y0) / self.res)
        if 0 <= i < self.nx and 0 <= j < self.ny:
            return j * self.nx + i
        return None


def resolution_for(box: Tuple[float, float, float, float], smallest_radius: float) -> float:
    area = max(1e-6, (box[2] - box[0]) * (box[3] - box[1]))
    res = max(0.1, math.sqrt(area / MAX_CELLS))
    return min(max(res, 0.1), max(0.1, smallest_radius / 2.0))


def part_heights(grid: Grid, triangles: Sequence[Sequence[Tuple[float, float, float]]]) -> List[float]:
    """The highest point of the part over each column's centre (NONE where there is no part), from its
    triangles in program coordinates."""
    out = [NONE] * len(grid.h)
    for a, b, c in triangles:
        det = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(det) < 1e-12:
            continue  # a wall, seen edge on
        xs, ys = (a[0], b[0], c[0]), (a[1], b[1], c[1])
        for i, j in grid.cells(min(xs), min(ys), max(xs), max(ys)):
            x, y = grid.center(i, j)
            l1 = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (y - c[1])) / det
            l2 = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / det
            l3 = 1.0 - l1 - l2
            if l1 < -1e-9 or l2 < -1e-9 or l3 < -1e-9:
                continue
            z = l1 * a[2] + l2 * b[2] + l3 * c[2]
            k = j * grid.nx + i
            if z > out[k]:
                out[k] = z
    return out


def _pieces(s: Segment, res: float) -> List[Tuple[float, float, float]]:
    if not s.arc:
        return [s.start, s.end]
    r = s.arc[2]
    return s.path(max(24, min(720, int(2 * math.pi * r / max(res, 1e-6)))))


def _cut(grid: Grid, p: Tuple[float, float, float], q: Tuple[float, float, float], radius: float,
         slope: float) -> None:
    """Lower the columns the tool sweeps from p to q (its tip's path) to the tool's surface."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    ll = dx * dx + dy * dy
    nx = grid.nx
    h = grid.h
    for i, j in grid.cells(min(p[0], q[0]) - radius, min(p[1], q[1]) - radius,
                           max(p[0], q[0]) + radius, max(p[1], q[1]) + radius):
        x, y = grid.center(i, j)
        t = 0.0 if ll < 1e-18 else max(0.0, min(1.0, ((x - p[0]) * dx + (y - p[1]) * dy) / ll))
        cx, cy = p[0] + t * dx, p[1] + t * dy
        d = math.hypot(x - cx, y - cy)
        if d > radius:
            continue
        base = min(p[2], q[2]) if ll < 1e-18 else p[2] + t * (q[2] - p[2])  # a plunge ends at its bottom
        z = base + slope * d
        k = j * nx + i
        if z < h[k]:
            h[k] = z


def simulate(segs: Sequence[Segment], tools: Dict[int, Tuple[str, float]], box: Tuple[float, float, float, float],
             depth: float, triangles: Optional[Sequence[Sequence[Tuple[float, float, float]]]] = None,
             tolerance: float = 0.05, skip: Sequence[str] = ("thread mill",), leftover: bool = True) -> Dict[str, Any]:
    """Run the program over a block of stock ``box`` (xmin, ymin, xmax, ymax), ``depth`` deep below Z0.
    ``tools`` maps T numbers to (kind, diameter). Moves by tools of a kind in ``skip`` are left out."""
    radii = [d / 2.0 for kind, d in tools.values() if kind not in skip] or [1.0]
    res = resolution_for(box, min(radii))
    grid = Grid(box, res, 0.0)
    crashes: List[Tuple[float, float, float]] = []
    for s in segs:
        if s.kind not in ("rapid", "feed") or s.length <= 0:
            continue
        kind, dia = tools.get(s.tool, ("end mill", 0.0))
        if kind in skip or dia <= 0:
            continue
        pts = _pieces(s, res)
        if s.kind == "rapid":
            if min(s.start[2], s.end[2]) >= -1e-9:
                continue
            if s.end[2] > s.start[2] and math.hypot(s.end[0] - s.start[0], s.end[1] - s.start[1]) < 1e-9:
                continue  # straight up, out of the cut it is in
            for a, b in zip(pts, pts[1:]):  # a rapid must not touch material (beyond where it starts)
                n = max(1, int(math.hypot(b[0] - a[0], b[1] - a[1]) / res))
                for k in range(1, n + 1):
                    t = k / float(n)
                    x, y, z = a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]), a[2] + t * (b[2] - a[2])
                    cell = grid.at(x, y)
                    if cell is not None and grid.h[cell] > z + tolerance and z > -depth - 1:
                        crashes.append((x, y, z))
                        break
            continue
        if min(s.start[2], s.end[2]) >= 0:
            continue  # above the stock
        slope = CONE.get(kind, 0.0)
        r = dia / 2.0
        for a, b in zip(pts, pts[1:]):
            n = max(1, int(math.ceil(math.hypot(b[0] - a[0], b[1] - a[1]) / max(2 * r, res))))
            for k in range(n):  # short pieces keep the box of columns looked at small
                t0, t1 = k / float(n), (k + 1) / float(n)
                _cut(grid, tuple(a[m] + t0 * (b[m] - a[m]) for m in range(3)),
                     tuple(a[m] + t1 * (b[m] - a[m]) for m in range(3)), r, slope)
    floor = -depth
    out: Dict[str, Any] = {"resolution_mm": round(res, 3), "columns": grid.nx * grid.ny}
    if crashes:
        x, y, z = crashes[0]
        out["rapids_into_stock"] = {"count": len(crashes), "first_at": [round(x, 2), round(y, 2), round(z, 2)]}
    if triangles is None:
        return out
    part = part_heights(grid, triangles)
    cell_area = res * res
    gouged = left = 0
    worst_gouge, worst_gouge_at = 0.0, None
    left_volume, worst_left, worst_left_at = 0.0, 0.0, None
    nx, ny = grid.nx, grid.ny
    for j in range(ny):
        for i in range(nx):
            k = j * nx + i
            if part[k] <= NONE:
                continue
            neighbours = [part[jj * nx + ii] for jj in range(max(0, j - 1), min(ny, j + 2))
                          for ii in range(max(0, i - 1), min(nx, i + 2))]
            lowest, highest = min(neighbours), max(neighbours)
            h = max(grid.h[k], floor)
            if lowest > NONE and h < lowest - tolerance:
                gouged += 1
                if lowest - h > worst_gouge:
                    worst_gouge, worst_gouge_at = lowest - h, grid.center(i, j)
            elif leftover and h > highest + tolerance:
                left += 1
                left_volume += (h - part[k]) * cell_area
                if h - part[k] > worst_left:
                    worst_left, worst_left_at = h - part[k], grid.center(i, j)
    out["gouges"] = {"area_mm2": round(gouged * cell_area, 1), "deepest_mm": round(worst_gouge, 3),
                     "at": [round(v, 2) for v in worst_gouge_at] if worst_gouge_at else None}
    if leftover:
        out["left_on_part"] = {"area_mm2": round(left * cell_area, 1), "volume_mm3": round(left_volume, 1),
                               "highest_mm": round(worst_left, 3),
                               "at": [round(v, 2) for v in worst_left_at] if worst_left_at else None}
    return out
