"""3D milling of slopes, fillets and freeform faces on a three-axis mill: finishing with a ball or bull nose mill,
after roughing with an end mill that leaves a little stock. Plain Python on a triangle mesh of the part.

Every position of a mill comes from :class:`openfillet.cam.dropcutter.DropCutter`: the lowest it can go there without
cutting into the part. So a path may leave material, but does not cut into the mesh.

Finishing (:func:`finish`) is in two parts, by how steep the surface is under the mill:

- up to ``STEEP`` degrees: rows side by side, as far apart in X or Y as the wanted scallop height allows on the
  steepest slope across them;
- steeper: level loops round the part, one below the other, which also finish the walls that stand on such
  surfaces. A pocket with a fillet round its floor has those, and no other operation mills them.

Only what the mill touches on the chosen faces is milled; the rest belongs to the other operations.

Roughing (:func:`rough`) works on a height map of the stock, where the operations before it have been taken off. It
clears what the finishing mill would otherwise meet, in layers, back and forth, and keeps ``leave`` mm off the part
on all sides. It goes down into each layer on a slope, and across the other way where the rows left something.

Coordinates are the setup's: Z up, the height map's columns as in :mod:`openfillet.cam.simulate`.
"""

import math
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .dropcutter import FLAT, NOTHING, Cutter, DropCutter, Mesh
from .simulate import Grid, _cut_level, cut_round

Point = Tuple[float, float, float]
Command = Tuple[str, Dict[str, float]]

STEEP = 50.0  # degrees from level: steeper surfaces are finished in level loops
OVERLAP = 2.0  # degrees the two ways of finishing overlap
TOLERANCE = 0.005  # mm the straight pieces of a path are off the height worked out between its points
SIMPLIFY = 0.002  # mm a point may be off the line between its neighbours to be left out
RAMP = math.tan(math.radians(3.0))  # how steeply a roughing cut goes down into the stock
PLUNGE_SLOPE = 30.0  # degrees: a roughing move down that is steeper takes the plunge feed
LESS = 0.05  # mm of stock not worth a roughing cut
WALL = 0.02  # upward part of a normal: less than this is a wall


def spacing(corner: float, scallop: float) -> float:
    """How far apart, along the surface, passes of a corner radius may be to leave ridges ``scallop`` high."""
    h = min(scallop, corner)
    return 2.0 * math.sqrt(max(1e-12, 2.0 * corner * h - h * h))


def scallop(corner: float, apart: float) -> float:
    return corner - math.sqrt(max(0.0, corner * corner - apart * apart / 4.0))


class Chosen:
    """The triangles to finish: those of the chosen faces that face up, and the walls that stand on them."""

    def __init__(self, mesh: Mesh, faces: Iterable[int], walls: Iterable[int] = ()):
        faces, walls = set(faces), set(walls)
        steep = math.cos(math.radians(STEEP - OVERLAP))
        shallow = math.cos(math.radians(STEEP + OVERLAP))
        self.flat: Set[int] = set()
        self.steep: Set[int] = set()
        self.walls: Set[int] = set()
        self.all: Set[int] = set()
        for t, f in enumerate(mesh.faces):
            nz = mesh.normals[t][2]
            if f in faces and nz > WALL:
                self.all.add(t)
                if nz >= shallow:
                    self.flat.add(t)
                if nz <= steep:
                    self.steep.add(t)
            elif (f in faces or f in walls) and abs(nz) <= WALL:
                self.walls.add(t)

    def __bool__(self) -> bool:
        return bool(self.all)


def _regions(drop: DropCutter, chosen: Iterable[int], by: float) -> List[Tuple[float, float, float, float]]:
    """Where the mill's axis can be when it touches the chosen triangles: a box (x0, y0, x1, y1) for each."""
    out = []
    pts = drop.mesh.points
    for t in chosen:
        s = drop.shift[t]
        ox, oy = s or (0.0, 0.0)
        pad = by + (drop.cutter.flat if s is None else 0.0)
        p = [pts[i] for i in drop.mesh.triangles[t]]
        out.append((min(v[0] for v in p) + ox - pad, min(v[1] for v in p) + oy - pad,
                    max(v[0] for v in p) + ox + pad, max(v[1] for v in p) + oy + pad))
    return out


class _Surface:
    """The lowest the mill's tip may go, not below ``floor``."""

    def __init__(self, drop: DropCutter, floor: float):
        self.drop, self.floor = drop, floor
        self.held = False  # whether the floor has held the mill up

    def at(self, x: float, y: float) -> Tuple[Point, Tuple[int, ...]]:
        z, touched = self.drop.height(x, y)
        if z < self.floor:
            self.held = self.held or z > NOTHING
            z = self.floor
        return (x, y, z), touched

    def between(self, p: Point, q: Point, out: List[Point], deep: int = 0) -> None:
        """The points after p up to q that keep the path on the surface."""
        across = math.hypot(q[0] - p[0], q[1] - p[1])
        if across < 0.02 or deep > 14:
            if abs(q[2] - p[2]) > 3.0 * across:  # a wall: straight up it, and straight down
                out.append((p[0], p[1], q[2]) if q[2] > p[2] else (q[0], q[1], p[2]))
            out.append(q)
            return
        m, _ = self.at((p[0] + q[0]) / 2.0, (p[1] + q[1]) / 2.0)
        if abs(m[2] - (p[2] + q[2]) / 2.0) <= TOLERANCE:
            out.append(q)
            return
        self.between(p, m, out, deep + 1)
        self.between(m, q, out, deep + 1)

    def over(self, p: Point, q: Point, step: float) -> List[Point]:
        """From p to q on the surface, both on it or above it."""
        n = max(1, int(math.ceil(math.hypot(q[0] - p[0], q[1] - p[1]) / step)))
        out: List[Point] = []
        last = p
        for k in range(1, n + 1):
            t = k / float(n)
            to = q if k == n else self.at(p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]))[0]
            self.between(last, to, out)
            last = to
        return out


def simplify(path: Sequence[Point], off: float = SIMPLIFY) -> List[Point]:
    """The path without the points that are within ``off`` of the line between those kept."""
    keep = [False] * len(path)
    keep[0] = keep[-1] = True
    todo = [(0, len(path) - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        p, q = path[a], path[b]
        d = (q[0] - p[0], q[1] - p[1], q[2] - p[2])
        size = d[0] * d[0] + d[1] * d[1] + d[2] * d[2]
        worst, at = -1.0, a
        for i in range(a + 1, b):
            v = (path[i][0] - p[0], path[i][1] - p[1], path[i][2] - p[2])
            t = min(1.0, max(0.0, (v[0] * d[0] + v[1] * d[1] + v[2] * d[2]) / size)) if size > 0 else 0.0
            e = sum((v[k] - t * d[k]) ** 2 for k in range(3))
            if e > worst:
                worst, at = e, i
        if worst > off * off:
            keep[at] = True
            todo += [(a, at), (at, b)]
    return [p for p, k in zip(path, keep) if k]


def _rows(surface: _Surface, chosen: Set[int], apart: float, along_x: bool, stopped: Callable[[], bool]) -> List[List[Point]]:
    """Runs along X or Y, ``apart`` from each other, where the mill touches the chosen triangles."""
    drop = surface.drop
    step = min(0.5, drop.cutter.radius / 4.0)
    boxes = [b if along_x else (b[1], b[0], b[3], b[2]) for b in _regions(drop, chosen, 0.3 * drop.cutter.radius)]
    if not boxes:
        return []
    low, high = min(b[1] for b in boxes), max(b[3] for b in boxes)
    count = max(1, int(math.ceil((high - low) / apart)))
    spans: List[List[Tuple[float, float]]] = [[] for _ in range(count + 1)]
    for a0, b0, a1, b1 in boxes:
        for k in range(max(0, int(math.ceil((b0 - low) / apart))), min(count, int(math.floor((b1 - low) / apart))) + 1):
            spans[k].append((a0, a1))

    def at(a: float, b: float) -> Tuple[Point, bool]:
        p, touched = surface.at(*((a, b) if along_x else (b, a)))
        return p, bool(touched) and all(t in chosen for t in touched)

    runs: List[List[Point]] = []
    for k, found in enumerate(spans):
        if stopped():
            raise InterruptedError("stopped")
        b = low + k * apart
        merged: List[List[float]] = []
        for a0, a1 in sorted(found):
            if merged and a0 <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], a1)
            else:
                merged.append([a0, a1])
        for a0, a1 in merged:
            n = max(1, int(math.ceil((a1 - a0) / step)))
            run: List[Point] = []
            before: Optional[Tuple[float, Point, bool]] = None
            for m in range(n + 1):
                a = a0 + (a1 - a0) * m / n
                p, on = at(a, b)
                if before is not None and on != before[2]:  # find where the chosen surface starts or ends
                    inside, outside = (a, before[0]) if on else (before[0], a)
                    edge = p if on else before[1]
                    for _ in range(6):
                        mid = (inside + outside) / 2.0
                        e, still = at(mid, b)
                        if still:
                            inside, edge = mid, e
                        else:
                            outside = mid
                    if on:
                        run = [edge]
                    elif run:
                        surface.between(run[-1], edge, run)
                        runs.append(run)
                        run = []
                if on:
                    if run:
                        surface.between(run[-1], p, run)
                    else:
                        run = [p]
                before = (a, p, on)
            if run:
                runs.append(run)
    return [r for r in runs if len(r) > 1]


def _loops(surface: _Surface, steep: Set[int], walls: Set[int], down: float,
           stopped: Callable[[], bool]) -> List[Tuple[int, List[Point]]]:
    """Level passes ``down`` mm below each other where the mill touches the steep triangles or stands against the
    walls: (which level, path), a closed loop's ends at the same point. The material is on the path's right, so
    a mill that turns clockwise climbs."""
    drop = surface.drop
    r = drop.cutter.radius
    g = min(0.4, math.sqrt(8.0 * r * 0.004))
    nodes: Dict[Tuple[int, int], Tuple[float, Tuple[int, ...]]] = {}
    boxes = _regions(drop, steep, 2 * g)
    lows, highs = [], []
    for t in walls:
        p = [drop.mesh.points[i] for i in drop.mesh.triangles[t]]
        n = drop.mesh.normals[t]
        x0, x1 = min(v[0] for v in p) + n[0] * r, max(v[0] for v in p) + n[0] * r
        y0, y1 = min(v[1] for v in p) + n[1] * r, max(v[1] for v in p) + n[1] * r
        boxes.append((x0 - 2 * g, y0 - 2 * g, x1 + 2 * g, y1 + 2 * g))
        highs.append(max(v[2] for v in p))
    for x0, y0, x1, y1 in boxes:
        for i in range(int(math.floor(x0 / g)), int(math.ceil(x1 / g)) + 1):
            for j in range(int(math.floor(y0 / g)), int(math.ceil(y1 / g)) + 1):
                if (i, j) not in nodes:
                    nodes[(i, j)] = (0.0, ())
    for n, (i, j) in enumerate(nodes):
        if n % 2000 == 0 and stopped():
            raise InterruptedError("stopped")
        p, touched = surface.at(i * g, j * g)
        nodes[(i, j)] = (p[2], touched)
        if touched and all(t in steep for t in touched):
            lows.append(p[2])
            highs.append(p[2])
    if not highs:
        return []
    top = max(highs)
    if walls:
        lows.append(max(surface.floor, min(z for z, _ in nodes.values())))
    bottom = min(lows)
    levels = [top - (k + 1) * down for k in range(int((top - bottom) / down))]
    if not levels or levels[-1] > bottom + 1e-3:
        levels.append(bottom + 1e-4)
    cells: List[List[Tuple[int, int]]] = [[] for _ in levels]
    for i, j in nodes:
        around = [nodes.get((i + a, j + b)) for a, b in ((0, 0), (1, 0), (1, 1), (0, 1))]
        if None in around:
            continue
        zs = [v[0] for v in around]  # type: ignore
        first = max(0, int(math.floor((top - max(zs)) / down)) - 1)
        for k in range(first, len(levels)):
            if levels[k] < min(zs):
                break
            if levels[k] < max(zs):
                cells[k].append((i, j))

    def crossing(z: float, a: Tuple[int, int], b: Tuple[int, int]) -> Tuple[Point, bool]:
        """The last point from node a towards b, where the mill would have to be higher, and whether it belongs."""
        (za, ta), (zb, tb) = nodes[a], nodes[b]
        p, q = (a[0] * g, a[1] * g), (b[0] * g, b[1] * g)
        lo, hi = 0.0, 1.0
        for n in range(14):
            if z - za < 0.003 or (hi - lo) * g < 0.002:
                break
            share = (z - za) / (zb - za) if n % 2 == 0 and zb > za else 0.5
            mid = lo + (hi - lo) * min(0.95, max(0.05, share))
            zm = surface.at(p[0] + mid * (q[0] - p[0]), p[1] + mid * (q[1] - p[1]))[0][2]
            if zm <= z:
                lo, za = mid, zm
            else:
                hi, zb = mid, zm
        x, y = p[0] + lo * (q[0] - p[0]), p[1] + lo * (q[1] - p[1])
        ta = drop.height(x, y)[1]
        tb = drop.height(p[0] + hi * (q[0] - p[0]), p[1] + hi * (q[1] - p[1]))[1]
        on = (bool(ta) and all(t in steep for t in ta)) or any(t in walls for t in tb)
        return (x, y, z), on

    out: List[Tuple[int, List[Point]]] = []
    ring = ((0, 0), (1, 0), (1, 1), (0, 1))
    for k, z in enumerate(levels):
        if stopped():
            raise InterruptedError("stopped")
        follow: Dict[Any, Any] = {}
        where: Dict[Any, Tuple[Point, bool]] = {}
        for i, j in cells[k]:
            corner = [(i + a, j + b) for a, b in ring]
            free = [nodes[c][0] <= z for c in corner]
            joined = False
            if sum(free) == 2 and free[0] == free[2]:  # two free corners across from each other
                joined = surface.at((i + 0.5) * g, (j + 0.5) * g)[0][2] <= z
            for e in range(4):
                f = (e + 1) % 4
                if free[e] and not free[f]:
                    to = e
                    for _ in range(3):
                        to = (to + (1 if joined else -1)) % 4
                        if not free[to] and free[(to + 1) % 4]:
                            break
                    start = (corner[e], corner[f])
                    end = (corner[(to + 1) % 4], corner[to])
                    follow[start] = end
                    for key in (start, end):
                        if key not in where:
                            where[key] = crossing(z, *key)
        ends = set(follow.values())
        begins = [s for s in follow if s not in ends] + list(follow)
        used: Set[Any] = set()
        for s in begins:
            if s in used:
                continue
            chain, at = [], s
            while at is not None and at not in used:
                used.add(at)
                chain.append(where[at])
                at = follow.get(at)
            closed = at == s
            # short stretches off the surface, such as the joint of two faces, stay in
            on = [c[1] for c in chain]
            n = len(chain)
            if n < 2 or not any(on):
                continue
            if closed and not all(on):  # start after a stretch that is left out
                first = next(m for m in range(n) if not on[m])
                chain = chain[first:] + chain[:first]
                on = on[first:] + on[:first]
            m = 0
            runs: List[List[int]] = []
            while m < n:
                if on[m]:
                    a = m
                    while m + 1 < n and on[m + 1]:
                        m += 1
                    if runs and a - runs[-1][1] <= 3:
                        runs[-1][1] = m
                    else:
                        runs.append([a, m])
                m += 1
            for a, b in runs:
                path = [c[0] for c in chain[a:b + 1]]
                if closed and a == 0 and b == n - 1:
                    path.append(path[0])
                if sum(_far(p, q) for p, q in zip(path, path[1:])) > 0.1 * r:
                    out.append((k, path))
    return out


def _far(p: Sequence[float], q: Sequence[float]) -> float:
    return math.hypot(q[0] - p[0], q[1] - p[1])


def _closed(path: Sequence[Point]) -> bool:
    return len(path) > 2 and _far(path[0], path[-1]) < 1e-9


def _started_near(path: List[Point], near: Point) -> List[Point]:
    """A closed loop that starts at its point nearest to ``near``."""
    n = min(range(len(path) - 1), key=lambda i: _far(path[i], near))
    return path[n:-1] + path[:n + 1]


def _nearest(runs: List[List[Point]], start: Optional[Point]) -> List[List[Point]]:
    """The runs, each followed by the one that starts or ends nearest to where it ends."""
    left = list(runs)
    out: List[List[Point]] = []
    at = start
    while left:
        if at is None:
            n, back = 0, False
        else:
            n, back, best = 0, False, math.inf
            for m, run in enumerate(left):
                for turn, p in ((False, run[0]), (True, run[-1])):
                    d = (p[0] - at[0]) ** 2 + (p[1] - at[1]) ** 2
                    if d < best:
                        n, back, best = m, turn, d
        run = left.pop(n)
        out.append(run[::-1] if back else run)
        at = out[-1][-1]
    return out


def _stacks(loops: List[Tuple[int, List[Point]]], size: float) -> List[List[Tuple[int, List[Point]]]]:
    """Loops that lie over each other, so that one place is finished from its top down before the next."""
    home = list(range(len(loops)))

    def root(n: int) -> int:
        while home[n] != n:
            home[n] = home[home[n]]
            n = home[n]
        return n

    last: Dict[Tuple[int, int], Tuple[int, int]] = {}
    for n, (k, path) in enumerate(loops):
        squares = {(int(p[0] // size) + a, int(p[1] // size) + b) for p in path for a in (0, 1) for b in (0, 1)}
        for s in squares:
            if s in last and last[s][0] >= k - 1:
                home[root(n)] = root(last[s][1])
            last[s] = (k, n)
    out: Dict[int, List[Tuple[int, List[Point]]]] = {}
    for n, loop in enumerate(loops):
        out.setdefault(root(n), []).append(loop)
    return list(out.values())


def finish(drop: DropCutter, chosen: Chosen, height: float, floor: float, apart: Optional[float] = None,
           stopped: Callable[[], bool] = lambda: False) -> Tuple[List[List[Point]], Dict[str, Any]]:
    """The finishing paths (each one cut without lifting the mill), and how they were made. ``height``: the scallops
    between passes; ``apart`` is the distance between passes along the surface instead. ``floor``: the lowest
    the mill's tip may go."""
    w = apart or spacing(drop.cutter.corner, height)
    surface = _Surface(drop, floor)
    mesh = drop.mesh
    cross = {True: 0.0, False: 0.0}
    for t in chosen.flat:
        cross[True] += mesh.areas[t] * abs(mesh.normals[t][1])
        cross[False] += mesh.areas[t] * abs(mesh.normals[t][0])
    along_x = cross[True] <= cross[False] + 1e-9
    tilt = [abs(mesh.normals[t][1 if along_x else 0]) / mesh.normals[t][2] for t in chosen.flat]
    step = w / math.sqrt(1.0 + max(tilt or [0.0]) ** 2)
    rows = _nearest(_rows(surface, chosen.flat, step, along_x, stopped), None)
    # a level loop on the least steep surface it is used for is the furthest from the next one
    down = w * math.sin(math.radians(STEEP - OVERLAP))
    loops = _loops(surface, chosen.steep, chosen.walls, down, stopped) if chosen.steep or chosen.walls else []
    runs: List[List[Point]] = []
    at: Optional[Point] = None
    stacks = _stacks(loops, max(1.0, 2 * down))
    while stacks:
        stack = stacks.pop(0 if at is None else min(range(len(stacks)), key=lambda n: _far(stacks[n][0][1][0], at)))
        for k in sorted({k for k, _ in stack}):
            level = [path for n, path in stack if n == k]
            while level:
                n = 0 if at is None else min(range(len(level)), key=lambda m: min(_far(level[m][0], at), _far(level[m][-1], at)))
                path = level.pop(n)
                if at is not None:
                    path = (_started_near(path, at) if _closed(path) else
                            path[::-1] if _far(path[-1], at) < _far(path[0], at) else path)
                runs.append(path)
                at = path[-1]
    runs += _nearest_from(rows, at)
    near = max(3.0 * w, drop.cutter.radius)
    joined: List[List[Point]] = []
    for run in runs:
        if joined and _far(joined[-1][-1], run[0]) <= near:
            end = joined[-1][-1]
            link = surface.over(end, run[0], min(0.5, drop.cutter.radius / 4.0))
            if max(p[2] for p in link) <= max(end[2], run[0][2]) + 0.5 * drop.cutter.radius:
                joined[-1] += link + run[1:]
                continue
        joined.append(list(run))
    info = {"rows": len(rows), "loops": len(loops), "apart": w, "step": step, "down": down, "along": "X" if along_x else "Y",
            "held": surface.held}
    return [simplify(p) for p in joined], info


def _nearest_from(rows: List[List[Point]], at: Optional[Point]) -> List[List[Point]]:
    """The rows in their order, or the other way round when that starts nearer."""
    if rows and at is not None and _far(rows[-1][-1], at) < _far(rows[0][0], at):
        return [r[::-1] for r in reversed(rows)]
    return rows


# ----------------------------------------------------------------------
# the stock as a height map
# ----------------------------------------------------------------------

def copied(grid: Grid) -> Grid:
    out = Grid((grid.x0, grid.y0, grid.x0 + grid.res, grid.y0 + grid.res), grid.res, 0.0)
    out.nx, out.ny, out.h = grid.nx, grid.ny, list(grid.h)
    return out


def _disc(grid: Grid, x: float, y: float, r: float) -> Iterable[Tuple[int, int]]:
    """The columns within r of a point, as pieces of grid.h (from, to)."""
    first = max(0, int(math.ceil((y - r - grid.y0) / grid.res - 0.5)))
    last = min(grid.ny - 1, int(math.floor((y + r - grid.y0) / grid.res - 0.5)))
    for j in range(first, last + 1):
        dy = grid.y0 + (j + 0.5) * grid.res - y
        half = math.sqrt(max(0.0, r * r - dy * dy))
        i0 = max(0, int(math.ceil((x - half - grid.x0) / grid.res - 0.5)))
        i1 = min(grid.nx, int(math.floor((x + half - grid.x0) / grid.res - 0.5)) + 1)
        if i0 < i1:
            yield j * grid.nx + i0, j * grid.nx + i1


def highest(grid: Grid, x: float, y: float, r: float) -> float:
    return max((max(grid.h[a:b]) for a, b in _disc(grid, x, y, r)), default=NOTHING)


def lowest(h: Sequence[float], grid: Grid, x: float, y: float, r: float) -> float:
    return min((min(h[a:b]) for a, b in _disc(grid, x, y, r)), default=math.inf)


def take_off(grid: Grid, path: Sequence[Point], cutter: Cutter) -> None:
    """Take what a mill cuts along a path off the height map."""
    for p, q in zip(path, path[1:]):
        if cutter.corner > 0:
            cut_round(grid, p, q, cutter.radius, cutter.corner)
        elif abs(p[2] - q[2]) < 1e-9 or _far(p, q) < 1e-9:
            _cut_level(grid, p, q, cutter.radius)
        else:
            n = max(1, int(math.ceil(_far(p, q) / (0.5 * grid.res))))
            for k in range(n + 1):
                at = tuple(p[i] + (q[i] - p[i]) * k / n for i in range(3))
                _cut_level(grid, at, at, cutter.radius)  # type: ignore


def _ramped(path: List[Point], above: float) -> List[Point]:
    """The path, entered on a slope from ``above``: back and forth over its start until the mill is down."""
    length = sum(_far(p, q) for p, q in zip(path, path[1:]))
    drop = above - path[0][2]
    if drop <= LESS or length < 0.3:
        return path
    need = min(length, drop / RAMP / 2.0)
    start = [path[0]]
    went = 0.0
    for p, q in zip(path, path[1:]):
        d = _far(p, q)
        if went + d >= need:
            t = (need - went) / d if d > 0 else 0.0
            start.append(tuple(p[i] + t * (q[i] - p[i]) for i in range(3)))  # type: ignore
            break
        went += d
        start.append(q)
    out: List[Point] = []
    z, at = above, start[0]
    for _ in range(40):  # there and back each time, so it always ends where the path starts
        for way in (start, start[::-1]):
            for p in way:
                z -= _far(at, p) * RAMP
                at = p
                out.append((p[0], p[1], max(p[2], z)))
        if z <= min(p[2] for p in start):
            break
    return out + path


def rough(mesh: Mesh, tool_d: float, leave: float, stock: Grid, wanted: Sequence[float], depth: float, stepover: float,
          tilt: Tuple[float, float], stopped: Callable[[], bool] = lambda: False) -> List[List[Point]]:
    """Roughing paths of a flat end mill that bring ``stock`` near the height map ``wanted`` (what the finishing mill
    sweeps), ``leave`` mm off the part, in layers ``depth`` deep. ``tilt``: how steep the surfaces are along
    Y and along X, which says which way the rows go and how far apart they are. The stock is cut as it goes."""
    r = tool_d / 2.0
    drop = DropCutter(mesh, Cutter(tool_d + 2 * leave))
    mill = Cutter(tool_d)
    g = max(0.1, min(0.5, r / 6.0))
    along_x = tilt[0] <= tilt[1]
    across = max(1, int(min(stepover, max(0.3 * stepover, depth / max(1e-6, min(tilt)))) / g))
    cols = [n for n, (v, h) in enumerate(zip(wanted, stock.h)) if v < h - LESS]
    if not cols:
        return []
    must = copied(stock)  # the columns to clear only: what stands beside them is no reason for a cut
    for n, (v, h) in enumerate(zip(wanted, stock.h)):
        if v >= h - LESS:
            must.h[n] = NOTHING
    i0, i1 = min(n % stock.nx for n in cols), max(n % stock.nx for n in cols)
    j0, j1 = min(n // stock.nx for n in cols), max(n // stock.nx for n in cols)
    x0, x1 = stock.x0 + i0 * stock.res, stock.x0 + (i1 + 1) * stock.res
    y0, y1 = stock.y0 + j0 * stock.res, stock.y0 + (j1 + 1) * stock.res
    nx, ny = max(1, int(math.ceil((x1 - x0) / g))), max(1, int(math.ceil((y1 - y0) / g)))
    # how low the mill goes at each node: not into the part, nor lower than the finishing mill needs
    low: List[List[float]] = []
    for j in range(ny + 1):
        if stopped():
            raise InterruptedError("stopped")
        row = []
        for i in range(nx + 1):
            x, y = x0 + i * g, y0 + j * g
            row.append(max(drop.height(x, y)[0] + leave, lowest(wanted, stock, x, y, 0.9 * r)))
        low.append(row)
    top = max(stock.h[n] for n in cols)
    bottom = min(min(row) for row in low)
    paths: List[List[Point]] = []

    def node(a: int, b: int, by_x: bool) -> Tuple[float, float, float]:
        i, j = (a, b) if by_x else (b, a)
        return x0 + i * g, y0 + j * g, low[j][i]

    for k in range(max(0, int(math.ceil((top - bottom) / depth - 1e-9)))):
        over, z = top - k * depth, max(top - (k + 1) * depth, bottom)
        for by_x in (along_x, not along_x):  # the other way: what stands along walls between the rows
            if stopped():
                raise InterruptedError("stopped")
            runs: List[List[Point]] = []
            count, rows = (nx, ny) if by_x else (ny, nx)
            lines = list(range(0, rows + 1, across)) + ([rows] if rows % across else [])
            for b in lines:
                run: List[Point] = []
                for a in range(count + 1):
                    x, y, least = node(a, b, by_x)
                    at = max(least, z)
                    if least < over - LESS and highest(must, x, y, r) > at + (LESS if by_x == along_x else leave + LESS):
                        # up a wall beside it, and down one when past it; on a slope straight from node to node
                        if run and abs(run[-1][2] - at) > g:
                            last = run[-1]
                            run.append((last[0], last[1], at) if at > last[2] else (x, y, last[2]))
                        run.append((x, y, at))
                    elif run:
                        runs.append(run)
                        run = []
                if run:
                    runs.append(run)
            at_end: Optional[Point] = None
            for run in _nearest([r_ for r_ in runs if len(r_) > 1 or highest(must, r_[0][0], r_[0][1], r) > r_[0][2] + LESS], None):
                if len(run) == 1:
                    run = [run[0], run[0]]
                surface = highest(stock, run[0][0], run[0][1], r)
                join = None
                if at_end is not None and _far(at_end, run[0]) <= 1.6 * across * g:
                    up = max([at_end[2], run[0][2]] + [drop.height(
                        at_end[0] + (run[0][0] - at_end[0]) * m / 6.0, at_end[1] + (run[0][1] - at_end[1]) * m / 6.0)[0] + leave
                        for m in range(1, 6)])
                    if up <= max(at_end[2], run[0][2]) + depth:
                        join = [(at_end[0], at_end[1], up), (run[0][0], run[0][1], up)]
                if join:
                    for grid in (stock, must):
                        take_off(grid, [paths[-1][-1]] + join + run, mill)
                    paths[-1] += join + run
                else:
                    run = _ramped(run, min(surface, over) if surface > NOTHING else over)
                    for grid in (stock, must):
                        take_off(grid, run, mill)
                    paths.append(run)
                at_end = run[-1]
    return [simplify(p) for p in paths]


def commands(paths: Sequence[Sequence[Point]], stock: Grid, cutter: Cutter, clear: float, feed: float, plunge: float,
             cut: bool = True) -> List[Command]:
    """The paths as moves. Between them the mill goes up to ``clear`` and comes down as a rapid to 1 mm above what
    stands under it on the height map. ``cut``: take each path off the map. Downhill, the feed is lowered so that
    the mill goes down no faster than the plunge feed."""
    cmds: List[Command] = [("G0", {"Z": clear})]
    for path in paths:
        x, y, z = path[0]
        down = min(clear, max(z, highest(stock, x, y, cutter.radius)) + 1.0)
        cmds += [("G0", {"X": x, "Y": y}), ("G0", {"Z": down}), ("G1", {"Z": z, "F": plunge})]
        for p, q in zip(path, path[1:]):
            length = math.sqrt(sum((a - b) ** 2 for a, b in zip(p, q)))
            if length < 1e-6:
                continue
            fall = (p[2] - q[2]) / length
            f = min(feed, plunge / fall) if fall > 1e-3 else feed
            f = feed if f > 0.95 * feed else max(plunge, round(f / 20.0) * 20.0 if f > 100 else f)
            cmds.append(("G1", {"X": q[0], "Y": q[1], "Z": q[2], "F": min(f, feed)}))
        cmds.append(("G0", {"Z": clear}))
        if cut:
            take_off(stock, path, cutter)
    return cmds


def left_on(mesh: Mesh, chosen: Set[int], stock: Grid, tolerance: float) -> Dict[int, Tuple[float, float]]:
    """What is left on the chosen triangles that are open from above, by face: (area from above, highest). Like the
    simulation, a column counts when it is higher than the part over it and its neighbours."""
    part = [NOTHING] * len(stock.h)
    owner = [-1] * len(stock.h)
    for t, (ia, ib, ic) in enumerate(mesh.triangles):
        nx, ny, nz = mesh.normals[t]
        if nz <= FLAT:
            continue
        a, b, c = (mesh.points[i] for i in (ia, ib, ic))
        for i, j in stock.cells(min(a[0], b[0], c[0]), min(a[1], b[1], c[1]), max(a[0], b[0], c[0]), max(a[1], b[1], c[1])):
            x, y = stock.center(i, j)
            if any((q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0]) < -1e-9 for p, q in ((a, b), (b, c), (c, a))):
                continue
            z = a[2] - (nx * (x - a[0]) + ny * (y - a[1])) / nz
            n = j * stock.nx + i
            if z > part[n]:
                part[n], owner[n] = z, t
    out: Dict[int, Tuple[float, float]] = {}
    for n, t in enumerate(owner):
        if t not in chosen:
            continue
        i, j = n % stock.nx, n // stock.nx
        top = max(part[jj * stock.nx + ii] for jj in range(max(0, j - 1), min(stock.ny, j + 2))
                  for ii in range(max(0, i - 1), min(stock.nx, i + 2)))
        over = stock.h[n] - top
        if over > tolerance:
            area, most = out.get(mesh.faces[t], (0.0, 0.0))
            out[mesh.faces[t]] = (area + stock.res * stock.res, max(most, stock.h[n] - part[n]))
    return out
