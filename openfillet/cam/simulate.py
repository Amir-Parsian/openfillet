"""Material removal from a G-code program on a height map, compared with the part: gouges (the tool cut
into the part), material left on the part, and rapid moves through the stock.

The stock is a grid of columns seen from above (program coordinates: Z0 on the stock's top), each as
high as the stock until a tool passes over it. Each move lowers the columns within the tool's radius to
the tool's tip, raised by the tool's shape: flat for end mills, a cone for drills (118 degrees) and
V-bits (90 degrees), round for ball and bull nose mills. The part is a height map too, of its highest surface over each column (from its
triangles), so this is a check from above: it suits 2.5D milling from the top, one setup at a time.

To tell a gouge from the grid's own steps at the part's walls, a column counts as gouged only when it is
lower than the part over it and all its neighbours, and as left over only when it is higher than the
part over it and all its neighbours (by ``tolerance``). Features as narrow as a column or two can hide.
Pure Python; the grid is sized to stay near ``MAX_CELLS`` columns, and is made coarser for a program so long
that it would take more than about ``MAX_WORK`` steps.

A flat tool at one height lowers a run of neighbouring columns in each row of the grid to that height, so a
level move is cut a row at a time; only ramps, drills and V-bits are worked out column by column.
"""

import math
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .gcode import Segment

MAX_CELLS = 160000
MAX_WORK = 12e6  # rows and columns to visit: about 10 to 20 seconds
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


def _turn(r: float, res: float) -> int:
    """Straight pieces for a full turn of radius ``r``, off the arc by no more than a tenth of a column."""
    return max(24, min(720, int(math.ceil(math.pi / math.acos(max(0.0, 1.0 - 0.1 * res / max(r, res)))))))


def _pieces(s: Segment, res: float) -> List[Tuple[float, float, float]]:
    return s.path(_turn(s.arc[2], res)) if s.arc else [s.start, s.end]


def _level(p: Sequence[float], q: Sequence[float], slope: float) -> bool:
    """Whether the move cuts to one height: a flat tool, level or straight up and down."""
    return slope == 0.0 and (abs(p[2] - q[2]) < 1e-9 or math.hypot(q[0] - p[0], q[1] - p[1]) < 1e-9)


def _work(moves: Sequence[Tuple[Segment, float, float]], res: float) -> float:
    """About how many rows and columns the cuts ``moves`` (move, radius, slope) visit on a grid of ``res``."""
    total = 0.0
    for s, r, slope in moves:
        pieces = max(1, int(_turn(s.arc[2], res) * abs(s.arc[4]) / (2 * math.pi)) + 1) if s.arc else 1
        if _level(s.start, s.end, slope):
            rise = s.arc[2] if s.arc else abs(s.end[1] - s.start[1])
            total += (pieces * 2 * r + (4 * rise if s.arc else rise)) / res
        else:
            across = math.hypot(s.end[0] - s.start[0], s.end[1] - s.start[1]) if not s.arc else s.arc[2] * abs(s.arc[4])
            total += (pieces * 4 * r * r + 4 * r * across) / (res * res)
    return total


def _cut_level(grid: Grid, p: Tuple[float, float, float], q: Tuple[float, float, float], r: float) -> None:
    """Lower the columns under a flat tool that moves from p to q at the height of the lower one."""
    z = min(p[2], q[2])
    dx, dy = q[0] - p[0], q[1] - p[1]
    length = math.hypot(dx, dy)
    sides: List[Tuple[float, float, float, float]] = []  # the swept body between the two discs, by its edges
    if length > 1e-9:
        nx, ny = -dy / length * r, dx / length * r
        c = [(p[0] + nx, p[1] + ny), (q[0] + nx, q[1] + ny), (q[0] - nx, q[1] - ny), (p[0] - nx, p[1] - ny)]
        sides = [(a[0], a[1], b[0], b[1]) for a, b in zip(c, c[1:] + c[:1]) if abs(a[1] - b[1]) > 1e-12]
    res, h, rr = grid.res, grid.h, r * r
    first = max(0, int(math.ceil((min(p[1], q[1]) - r - grid.y0) / res - 0.5)))
    last = min(grid.ny - 1, int(math.floor((max(p[1], q[1]) + r - grid.y0) / res - 0.5)))
    for j in range(first, last + 1):
        y = grid.y0 + (j + 0.5) * res
        xs = []
        for cx, cy, _ in (p, q):
            left = rr - (y - cy) * (y - cy)
            if left >= 0.0:
                half = math.sqrt(left)
                xs += [cx - half, cx + half]
        for ax, ay, bx, by in sides:
            t = (y - ay) / (by - ay)
            if 0.0 <= t <= 1.0:
                xs.append(ax + t * (bx - ax))
        if not xs:
            continue
        k0 = max(0, int(math.ceil((min(xs) - grid.x0) / res - 0.5 - 1e-9)))
        k1 = min(grid.nx, int(math.floor((max(xs) - grid.x0) / res - 0.5 + 1e-9)) + 1)
        if k0 >= k1:
            continue
        k0 += j * grid.nx
        k1 += j * grid.nx
        row = h[k0:k1]
        if max(row) > z:
            h[k0:k1] = [v if v < z else z for v in row]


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


def cut_round(grid: Grid, p: Tuple[float, float, float], q: Tuple[float, float, float], radius: float,
              corner: float) -> None:
    """Lower the columns a ball or bull nose mill (corner radius ``corner``) sweeps from p to q. On a slope the mill
    cuts beside its tip, so it is set down at points half a column apart; none of them is off the move."""
    across = math.hypot(q[0] - p[0], q[1] - p[1])
    n = max(1, int(math.ceil(across / (0.5 * grid.res))))
    if across < 1e-9:
        p = q = min(p, q, key=lambda v: v[2])
    res, h, nx, rr, flat, cc = grid.res, grid.h, grid.nx, radius * radius, radius - corner, corner * corner
    sqrt = math.sqrt
    for k in range(n + 1):
        t = k / float(n)
        x, y, z = (p[i] + t * (q[i] - p[i]) for i in range(3))
        top = z + corner
        first = max(0, int(math.ceil((y - radius - grid.y0) / res - 0.5)))
        last = min(grid.ny - 1, int(math.floor((y + radius - grid.y0) / res - 0.5)))
        for j in range(first, last + 1):
            dy = grid.y0 + (j + 0.5) * res - y
            left = rr - dy * dy
            if left <= 0.0:
                continue
            half = sqrt(left)
            i0 = max(0, int(math.ceil((x - half - grid.x0) / res - 0.5)))
            i1 = min(nx, int(math.floor((x + half - grid.x0) / res - 0.5)) + 1)
            if i0 >= i1:
                continue
            k0, k1 = j * nx + i0, j * nx + i1
            row = h[k0:k1]
            if max(row) <= z:
                continue
            start = grid.x0 + (i0 + 0.5) * res - x
            if flat <= 0.0:
                cut = [top - sqrt(max(0.0, left - (start + m * res) ** 2)) for m in range(i1 - i0)]
            else:
                cut = []
                for m in range(i1 - i0):
                    e = sqrt(dy * dy + (start + m * res) ** 2) - flat
                    cut.append(z if e <= 0.0 else top - sqrt(max(0.0, cc - e * e)))
            h[k0:k1] = [v if v < w else w for v, w in zip(row, cut)]


def _corner(tool: Sequence[Any]) -> float:
    """A tool's corner radius: the third entry of a ball or bull nose mill."""
    return float(tool[2]) if len(tool) > 2 and tool[2] else 0.0


def simulate(segs: Sequence[Segment], tools: Dict[int, Tuple], box: Tuple[float, float, float, float],
             depth: float, triangles: Optional[Sequence[Sequence[Tuple[float, float, float]]]] = None,
             tolerance: float = 0.05, skip: Sequence[str] = ("thread mill", "tap", "spot drill"), leftover: bool = True,
             stopped: Callable[[], bool] = lambda: False) -> Dict[str, Any]:
    """Run the program over a block of stock ``box`` (xmin, ymin, xmax, ymax), ``depth`` deep below Z0.
    ``tools`` maps T numbers to (kind, diameter), and for ball and bull nose mills the corner radius. Moves by tools of a kind in ``skip`` are left out.
    Raises InterruptedError once ``stopped`` says so."""
    radii = [t[1] / 2.0 for t in tools.values() if t[0] not in skip] or [1.0]
    res = finest = resolution_for(box, min(radii))
    moves = [(s, tools[s.tool][1] / 2.0, CONE.get(tools[s.tool][0], 0.0)) for s in segs
             if s.kind == "feed" and s.length > 0 and s.tool in tools and tools[s.tool][0] not in skip
             and min(s.start[2], s.end[2]) < 0]
    rounded = [(s.length, tools[s.tool][1] / 2.0) for s, _, _ in moves if _corner(tools[s.tool])]
    moves = [m for m in moves if not _corner(tools[m[0].tool])]

    def work(size: float) -> float:  # a round mill is set down twice a column, and its columns are quick to cut
        return _work(moves, size) + sum((2.0 * n / size + 1) * (2 * r / size) ** 2 * 0.2 for n, r in rounded)

    while work(res) > MAX_WORK and res < max(finest, min(radii) / 2.0):
        res = min(res * 1.25, max(finest, min(radii) / 2.0))
    grid = Grid(box, res, 0.0)
    crashes: List[Tuple[float, float, float]] = []
    for count, s in enumerate(segs):
        if count % 64 == 0 and stopped():
            raise InterruptedError("stopped")
        if s.kind not in ("rapid", "feed") or s.length <= 0:
            continue
        tool = tools.get(s.tool, ("end mill", 0.0))
        kind, dia, corner = tool[0], tool[1], _corner(tool)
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
            if corner > 0:
                cut_round(grid, a, b, r, corner)
                continue
            if _level(a, b, slope):
                _cut_level(grid, a, b, r)
                continue
            n = max(1, int(math.ceil(math.hypot(b[0] - a[0], b[1] - a[1]) / max(2 * r, res))))
            for k in range(n):  # short pieces keep the box of columns looked at small
                t0, t1 = k / float(n), (k + 1) / float(n)
                _cut(grid, tuple(a[m] + t0 * (b[m] - a[m]) for m in range(3)),
                     tuple(a[m] + t1 * (b[m] - a[m]) for m in range(3)), r, slope)
    floor = -depth
    out: Dict[str, Any] = {"resolution_mm": round(res, 3), "columns": grid.nx * grid.ny}
    if res > finest:
        out["coarser"] = "the program is long: simulated on a %.3f mm grid instead of %.3f mm" % (res, finest)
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
    top = max(part) - 1e-3  # the part's flat top, which facing leaves nothing on
    on_top, on_top_high, on_top_at = 0, 0.0, None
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
                if part[k] >= top:
                    on_top += 1
                    if h - part[k] > on_top_high:
                        on_top_high, on_top_at = h - part[k], grid.center(i, j)
    out["gouges"] = {"area_mm2": round(gouged * cell_area, 1), "deepest_mm": round(worst_gouge, 3),
                     "at": [round(v, 2) for v in worst_gouge_at] if worst_gouge_at else None}
    if leftover:
        out["left_on_part"] = {"area_mm2": round(left * cell_area, 1), "volume_mm3": round(left_volume, 1),
                               "highest_mm": round(worst_left, 3),
                               "at": [round(v, 2) for v in worst_left_at] if worst_left_at else None}
        if on_top_at:
            out["left_on_part"]["on_top"] = {"area_mm2": round(on_top * cell_area, 1),
                                             "highest_mm": round(on_top_high, 3),
                                             "at": [round(v, 2) for v in on_top_at]}
    return out
