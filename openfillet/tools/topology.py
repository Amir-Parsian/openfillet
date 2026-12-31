"""Topology optimisation without FreeCAD: which part of a design space carries the load?

The ``optimize_topology`` tool (:mod:`openfillet.tools.topology_tools`) meshes the design space with
Gmsh and solves it with CalculiX again and again; everything in between is here, in plain Python, so
it can be tested without FreeCAD or a solver:

1. **Densities.** Every tetrahedron gets a density x between 0 (void) and 1 (solid) and the stiffness
   E0 (e + (1 - e) x^p): the SIMP interpolation, where the penalty p = 3 makes half-dense material
   poor value, so the result tends to solid and void. The solver takes one material per density
   level (:func:`to_levels`, :class:`LevelDeck`), not one per element.
2. **Sensitivities.** A static solve gives each element's strain energy U (:func:`read_element_energies`).
   The compliance c = f . u = 2 sum(U) changes with an element's density by
   dc/dx = -2 U p (1 - e) x^(p-1) / (e + (1 - e) x^p) (:func:`sensitivities`).
3. **Filter.** The sensitivities are averaged over the elements within a radius (:class:`Filter`,
   Sigmund's mesh-independent filter, with element volumes for an irregular mesh). It sets the
   smallest member the result can have and stops the one-element patterns linear tetrahedra like.
4. **Update.** The optimality criteria step (:func:`oc_update`) raises the density where the energy
   per volume is high and lowers it elsewhere, by at most a move limit, keeping the volume at the
   wanted share exactly. Frozen elements (bolt seats, loaded faces) stay solid.
5. **Result.** :func:`threshold` keeps the densest elements up to the wanted volume; pieces that hang
   on nothing are dropped (:func:`components`), places where the kept elements touch at an edge or a
   point only are filled (:func:`make_manifold`), and the boundary of what is left
   (:func:`boundary_triangles`) is smoothed without shrinking (:func:`taubin`) and written as STL
   (:func:`stl_bytes`).

:func:`optimize` runs steps 1 to 4 with a ``solve`` callback, which is CalculiX in the tool and a
formula in the unit tests. Units: mm, N, MPa; energies in N*mm.
"""

from __future__ import annotations

import math
import struct
import time
from array import array
from dataclasses import dataclass, field
from operator import itemgetter, mul
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import fem
from .registry import ToolError

Vec = Tuple[float, float, float]
Tri = Tuple[int, int, int]

PENALTY = 3.0  # SIMP exponent
VOID_STIFFNESS = 1.0e-6  # stiffness of void as a share of the solid's (keeps the equations solvable)
MIN_DENSITY = 1.0e-3  # densities never reach 0, so an element can come back
LEVELS = 40  # density levels the solver sees (one material each)
MOVE = 0.2  # the most a density changes in one iteration
TOLERANCE = 0.01  # converged when no density changes by more than this ...
STALL = 0.002  # ... or the compliance has changed by less than this share ...
STALL_WINDOW = 5  # ... over this many iterations, with ...
STALL_CHANGE = 0.05  # ... densities that change by less than this
MIN_ITERATIONS = 8
MAX_FILTER_LINKS = 4000000  # neighbour links the filter may hold (about 12 bytes each)

TET_FACES = ((0, 1, 2), (0, 1, 3), (1, 2, 3), (0, 2, 3))  # as fem._TET_FACES
TET_EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))  # CalculiX mid-side order (nodes 5 to 10)
_EDGE_MID = {frozenset(e): 4 + k for k, e in enumerate(TET_EDGES)}


# ----------------------------------------------------------------------
# the mesh as the optimiser sees it
# ----------------------------------------------------------------------

def tet_measures(nodes: Dict[int, Sequence[float]], tets: Sequence[Sequence[int]]) -> Tuple[List[float], List[Vec]]:
    """Volume and centroid of every tetrahedron (from its four corners)."""
    volumes: List[float] = []
    centroids: List[Vec] = []
    for t in tets:
        a, b, c, d = nodes[t[0]], nodes[t[1]], nodes[t[2]], nodes[t[3]]
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        wx, wy, wz = d[0] - a[0], d[1] - a[1], d[2] - a[2]
        det = ux * (vy * wz - vz * wy) - uy * (vx * wz - vz * wx) + uz * (vx * wy - vy * wx)
        volumes.append(abs(det) / 6.0)
        centroids.append(((a[0] + b[0] + c[0] + d[0]) / 4.0, (a[1] + b[1] + c[1] + d[1]) / 4.0,
                          (a[2] + b[2] + c[2] + d[2]) / 4.0))
    return volumes, centroids


def face_adjacency(tets: Sequence[Sequence[int]]) -> List[List[int]]:
    """For every element, the element across each of its four faces (in ``TET_FACES`` order), or -1
    where the face is on the boundary of the mesh."""
    across = [[-1, -1, -1, -1] for _ in tets]
    waiting: Dict[Tuple[int, ...], Tuple[int, int]] = {}
    for e, t in enumerate(tets):
        for f, (i, j, k) in enumerate(TET_FACES):
            key = tuple(sorted((t[i], t[j], t[k])))
            hit = waiting.pop(key, None)
            if hit is None:
                waiting[key] = (e, f)
            else:
                across[e][f] = hit[0]
                across[hit[0]][hit[1]] = e
    return across


def node_elements(tets: Sequence[Sequence[int]]) -> Dict[int, List[int]]:
    """Corner node -> the elements that use it."""
    out: Dict[int, List[int]] = {}
    for e, t in enumerate(tets):
        for n in t[:4]:
            out.setdefault(n, []).append(e)
    return out


def element_size(volumes: Sequence[float]) -> float:
    """The edge length of a regular tetrahedron with the elements' mean volume."""
    mean = sum(volumes) / max(1, len(volumes))
    return (6.0 * math.sqrt(2.0) * mean) ** (1.0 / 3.0)


TET_FILL = 0.2  # a tetrahedron's mean volume as a share of (the element size Gmsh is given)^3, as measured
FLAT_FILL = 0.14  # the same for a sheet thinner than the element size: a share of size^2 x thickness


def size_for(volume: float, area: float, elements: int) -> float:
    """The element size (mm) to ask Gmsh for, so that a solid of this volume and surface area gets
    about ``elements`` tetrahedra. A sheet thinner than that size gets one layer of flat elements,
    whose number goes with the size squared."""
    if volume <= 0 or elements <= 0:
        raise ToolError("the design space has no volume")
    size = (volume / (TET_FILL * elements)) ** (1.0 / 3.0)
    thickness = 2.0 * volume / area if area > 0 else size  # a plate's thickness, a third of a cube's side
    if thickness < size:
        size = math.sqrt(volume / (FLAT_FILL * elements * thickness))
    return size


def principal_extents(nodes: Dict[int, Sequence[float]], tets: Sequence[Sequence[int]], volumes: Sequence[float],
                      centroids: Sequence[Vec]) -> List[float]:
    """The size of the meshed body along its three principal axes, largest first: sqrt(12) times the
    standard deviation of its volume along each (a box's own length, width and height, whichever way
    it is turned). Exact for the mesh: a tetrahedron's second moment about its centroid is
    V / 20 x the sum over its corners of (p - c)(p - c)^T."""
    total = sum(volumes)
    if total <= 0:
        return [0.0, 0.0, 0.0]
    mean = [sum(v * c[k] for v, c in zip(volumes, centroids)) / total for k in range(3)]
    cov = [0.0] * 6  # xx, yy, zz, xy, yz, zx
    for t, v, c in zip(tets, volumes, centroids):
        x, y, z = c[0] - mean[0], c[1] - mean[1], c[2] - mean[2]
        xx, yy, zz, xy, yz, zx = x * x, y * y, z * z, x * y, y * z, z * x
        for n in t[:4]:
            p = nodes[n]
            x, y, z = p[0] - c[0], p[1] - c[1], p[2] - c[2]
            xx += 0.05 * x * x
            yy += 0.05 * y * y
            zz += 0.05 * z * z
            xy += 0.05 * x * y
            yz += 0.05 * y * z
            zx += 0.05 * z * x
        cov[0] += v * xx
        cov[1] += v * yy
        cov[2] += v * zz
        cov[3] += v * xy
        cov[4] += v * yz
        cov[5] += v * zx
    values = fem.principal_stresses([c / total for c in cov])  # eigenvalues of a symmetric 3 x 3 matrix
    return [math.sqrt(12.0 * max(0.0, v)) for v in values]


def corner_forces(tets: Sequence[Sequence[int]], forces: Dict[int, List[float]]) -> Dict[int, List[float]]:
    """Nodal forces of a 10-node mesh for the same mesh in 4-node elements: a force on a mid-side node
    goes half each to the two corners of its edge (the same resultant and, for a straight edge, the
    same moment). Forces on corner nodes stay."""
    ends: Dict[int, Tuple[int, int]] = {}
    for t in tets:
        for k, (a, b) in enumerate(TET_EDGES):
            ends[t[4 + k]] = (t[a], t[b])
    out: Dict[int, List[float]] = {}
    for node, f in forces.items():
        targets = ends.get(node)
        share = 0.5 if targets else 1.0
        for n in targets or (node,):
            g = out.setdefault(n, [0.0, 0.0, 0.0])
            for k in range(3):
                g[k] += f[k] * share
    return out


def six_node_triangle(tet: Sequence[int], tri: Sequence[int]) -> Tuple[int, ...]:
    """A face of a 10-node tetrahedron as a 6-node triangle (corners ``tri``, then the mid-side nodes
    of its edges 1-2, 2-3, 3-1)."""
    at = {n: k for k, n in enumerate(tet[:4])}
    a, b, c = tri[0], tri[1], tri[2]
    return (a, b, c, tet[_EDGE_MID[frozenset((at[a], at[b]))]], tet[_EDGE_MID[frozenset((at[b], at[c]))]],
            tet[_EDGE_MID[frozenset((at[c], at[a]))]])


def mirror_map(centroids: Sequence[Vec], axis: int, at: float, tolerance: float) -> List[int]:
    """For every element, the element nearest to its mirror image in the plane ``x[axis] = at``.
    ToolError when the mesh is not mirror symmetric: an image further than ``tolerance`` from every
    element."""
    cell = max(float(tolerance), 1e-9)
    cells: Dict[Tuple[int, int, int], List[int]] = {}
    for e, c in enumerate(centroids):
        cells.setdefault((int(math.floor(c[0] / cell)), int(math.floor(c[1] / cell)),
                          int(math.floor(c[2] / cell))), []).append(e)
    out: List[int] = []
    far = 0
    for e, c in enumerate(centroids):
        image = list(c)
        image[axis] = 2.0 * at - c[axis]
        ki, kj, kk = (int(math.floor(image[0] / cell)), int(math.floor(image[1] / cell)),
                      int(math.floor(image[2] / cell)))
        best, best_d2 = e, cell * cell  # no image within the tolerance: the element's own value
        for i in (ki - 1, ki, ki + 1):
            for j in (kj - 1, kj, kj + 1):
                for k in (kk - 1, kk, kk + 1):
                    for other in cells.get((i, j, k), ()):
                        p = centroids[other]
                        d2 = (p[0] - image[0]) ** 2 + (p[1] - image[1]) ** 2 + (p[2] - image[2]) ** 2
                        if d2 < best_d2:
                            best, best_d2 = other, d2
        if best_d2 >= cell * cell:
            far += 1
        out.append(best)
    if far > 0.02 * len(centroids):
        raise ToolError("the design space is not mirror symmetric about the %s plane through its middle (%d %% "
                        "of it has no mirror image), so the result cannot be made symmetric about it. Leave "
                        "that plane out of symmetry" % ("xyz"[axis], round(100.0 * far / len(centroids))))
    return out


# ----------------------------------------------------------------------
# the filter
# ----------------------------------------------------------------------

class Filter:
    """Cone weights between elements whose centroids are closer than ``radius``: w = radius - distance
    (every element is its own neighbour with w = radius). Neighbours are found once with a grid of
    cells of the radius' size; :meth:`apply` then costs one multiplication per link."""

    def __init__(self, centroids: Sequence[Vec], radius: float, max_links: int = MAX_FILTER_LINKS) -> None:
        n = len(centroids)
        self.radius = radius = max(float(radius), 1e-9)
        index = [array("i", [e]) for e in range(n)]
        weight = [array("f", [radius]) for _ in range(n)]
        cells: Dict[Tuple[int, int, int], List[int]] = {}
        for e, c in enumerate(centroids):
            key = (int(math.floor(c[0] / radius)), int(math.floor(c[1] / radius)), int(math.floor(c[2] / radius)))
            cells.setdefault(key, []).append(e)
        # each pair of cells once: a cell with itself and with the 13 neighbours "ahead" of it
        ahead = [(i, j, k) for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1) if (i, j, k) > (0, 0, 0)]
        r2 = radius * radius
        links = n
        for (ci, cj, ck), members in cells.items():
            for m, a in enumerate(members):
                ax, ay, az = centroids[a]
                ia, wa = index[a], weight[a]
                for b in members[m + 1:]:
                    p = centroids[b]
                    d2 = (p[0] - ax) ** 2 + (p[1] - ay) ** 2 + (p[2] - az) ** 2
                    if d2 < r2:
                        w = radius - math.sqrt(d2)
                        ia.append(b)
                        wa.append(w)
                        index[b].append(a)
                        weight[b].append(w)
                        links += 2
            for di, dj, dk in ahead:
                others = cells.get((ci + di, cj + dj, ck + dk))
                if not others:
                    continue
                for a in members:
                    ax, ay, az = centroids[a]
                    ia, wa = index[a], weight[a]
                    for b in others:
                        p = centroids[b]
                        d2 = (p[0] - ax) ** 2 + (p[1] - ay) ** 2 + (p[2] - az) ** 2
                        if d2 < r2:
                            w = radius - math.sqrt(d2)
                            ia.append(b)
                            wa.append(w)
                            index[b].append(a)
                            weight[b].append(w)
                            links += 2
            if links > max_links:
                raise ToolError(too_many_links(radius))
        self.links = links
        ids = list(range(n))  # shared int objects: a link costs a reference, not an int
        self._pick: List[Any] = []
        for e in range(n):
            idx = [ids[j] for j in index[e]]
            if len(idx) == 1:  # itemgetter with one index returns a value, not a tuple
                idx = idx * 2
                weight[e] = array("f", [radius / 2.0, radius / 2.0])
            self._pick.append(itemgetter(*idx))
        self._weight = weight
        self.total = [sum(w) for w in weight]

    def apply(self, values: Sequence[float]) -> List[float]:
        """sum over the neighbours f of e of w(e, f) values[f], for every element e."""
        return [sum(map(mul, w, pick(values))) for w, pick in zip(self._weight, self._pick)]

    def neighbours(self, e: int) -> int:
        return len(self._weight[e])


def too_many_links(radius: float) -> str:
    return ("min_member_mm is too large for this mesh: the filter (radius %.3g mm) would link every element to "
            "hundreds of others. Use a coarser mesh (mesh='coarse'), or a smaller min_member_mm" % radius)


def filter_sensitivities(filt: Optional[Filter], x: Sequence[float], dc: Sequence[float],
                         volumes: Sequence[float]) -> List[float]:
    """The mesh-independent sensitivity filter for elements of different sizes (Sigmund 2007):
    dc[e] <- sum_f w x[f] dc[f] / v[f]  /  (x[e] / v[e] * sum_f w)."""
    if filt is None:
        return list(dc)
    mixed = filt.apply([xe * d / v for xe, d, v in zip(x, dc, volumes)])
    return [m * v / (max(xe, MIN_DENSITY) * t) for m, v, xe, t in zip(mixed, volumes, x, filt.total)]


# ----------------------------------------------------------------------
# densities, levels and sensitivities
# ----------------------------------------------------------------------

def stiffness(x: float, penalty: float = PENALTY, void: float = VOID_STIFFNESS) -> float:
    """The modulus of material of density ``x`` as a share of the solid's (SIMP)."""
    return void + (1.0 - void) * x ** penalty


def to_levels(x: Sequence[float], levels: int = LEVELS) -> List[int]:
    """Each density as the nearest of ``levels`` evenly spaced ones (0 = void, levels - 1 = solid)."""
    top = levels - 1
    return [int(v * top + 0.5) for v in x]


def level_stiffness(levels: int = LEVELS, penalty: float = PENALTY, void: float = VOID_STIFFNESS) -> List[float]:
    """The relative modulus of every density level."""
    top = float(levels - 1)
    return [stiffness(k / top, penalty, void) for k in range(levels)]


def sensitivities(energies: Sequence[float], x: Sequence[float], level_of: Sequence[int], levels: int = LEVELS,
                  penalty: float = PENALTY, void: float = VOID_STIFFNESS) -> List[float]:
    """dc/dx of the compliance for every element, from the strain energies of a solve with the
    densities rounded to ``level_of``: the energy at the solid's modulus is 2 U / stiffness(level), and
    the derivative of the stiffness is taken at the density itself."""
    scale = level_stiffness(levels, penalty, void)
    grow = 2.0 * (1.0 - void) * penalty
    return [-grow * u * xe ** (penalty - 1.0) / scale[k] for u, xe, k in zip(energies, x, level_of)]


def oc_update(x: Sequence[float], dc: Sequence[float], volumes: Sequence[float], free: Sequence[int],
              target: float, move: float = MOVE) -> List[float]:
    """One optimality-criteria step for the ``free`` elements: x <- x sqrt(-dc / (lambda v)), limited to
    ``move`` up or down and to MIN_DENSITY..1, with the multiplier lambda set so that the free elements'
    volume sum(v x) is ``target``. The other elements keep their density.

    The volume as a function of s = 1 / sqrt(lambda) is piecewise linear and never falls, so s is
    found exactly by walking through the points where an element reaches a limit."""
    out = list(x)
    low: Dict[int, float] = {}
    high: Dict[int, float] = {}
    gain: Dict[int, float] = {}
    events: List[Tuple[float, int, int]] = []  # (s, 0: starts to grow / 1: reaches its upper limit, element)
    const = 0.0
    for e in free:
        lo, hi = max(MIN_DENSITY, x[e] - move), min(1.0, x[e] + move)
        a = x[e] * math.sqrt(max(-dc[e], 0.0) / volumes[e]) if volumes[e] > 0 else 0.0
        low[e], high[e], gain[e] = lo, hi, a
        const += volumes[e] * lo
        if a > 0.0:
            events.append((lo / a, 0, e))
            events.append((hi / a, 1, e))
    events.sort()
    slope, s, found = 0.0, 0.0, False
    for at, kind, e in events:
        if const + slope * at >= target:
            s = (target - const) / slope if slope > 0 else at
            found = True
            break
        if kind == 0:
            const -= volumes[e] * low[e]
            slope += volumes[e] * gain[e]
        else:
            const += volumes[e] * high[e]
            slope -= volumes[e] * gain[e]
    if not found:
        s = math.inf  # even with everything at its upper limit the volume stays below the target
    for e in free:
        a = gain[e]
        if a <= 0.0:
            out[e] = low[e]
        elif s == math.inf:
            out[e] = high[e]
        else:
            out[e] = min(high[e], max(low[e], a * s))
    return out


# ----------------------------------------------------------------------
# the optimisation loop
# ----------------------------------------------------------------------

@dataclass
class Outcome:
    """What :func:`optimize` found. ``history``: one (compliance in N*mm, largest density change) per
    iteration; ``stopped``: "converged", "iterations" (the limit) or "time"."""

    density: List[float]
    history: List[Tuple[float, float]] = field(default_factory=list)
    converged: bool = False
    stopped: str = "iterations"

    @property
    def iterations(self) -> int:
        return len(self.history)


def start_density(volumes: Sequence[float], frozen: Iterable[int], share: float) -> Tuple[float, float, List[int]]:
    """(the free elements' starting density, their target volume, the free elements): the frozen
    elements are solid and the rest shares what is left of ``share`` x the total volume evenly."""
    frozen = set(frozen)
    free = [e for e in range(len(volumes)) if e not in frozen]
    total = sum(volumes)
    kept = sum(volumes[e] for e in frozen)
    room = sum(volumes[e] for e in free)
    target = share * total - kept
    if not free or room <= 0 or target <= MIN_DENSITY * room:
        raise ToolError("the material that is kept anyway (at supports, loads and keep_faces) is %.0f %% of the "
                        "volume, which leaves nothing to place within keep_percent=%g. Raise keep_percent, lower "
                        "keep_depth_mm or name fewer keep_faces" % (100.0 * kept / total if total > 0 else 100.0,
                                                               100.0 * share))
    return min(1.0, target / room), target, free


def optimize(volumes: Sequence[float], share: float, solve: Callable[[List[int]], Sequence[float]],
             filt: Optional[Filter] = None, frozen: Iterable[int] = (), levels: int = LEVELS,
             penalty: float = PENALTY, void: float = VOID_STIFFNESS, move: float = MOVE,
             max_iterations: int = 50, tolerance: float = TOLERANCE, mirror: Sequence[Sequence[int]] = (),
             deadline: Optional[float] = None, clock: Callable[[], float] = time.monotonic,
             progress: Optional[Callable[[int, float, float], None]] = None) -> Outcome:
    """Minimise the compliance with ``share`` (0 to 1) of the volume.

    ``solve(level_of)`` solves the load case with every element's stiffness set by its density level
    (:func:`level_stiffness`) and returns the elements' strain energies. ``frozen`` elements stay
    solid. ``mirror`` holds maps from :func:`mirror_map`: the sensitivities are averaged with their
    mirror images, so the result is symmetric about those planes. The loop stops when the densities
    have settled (:func:`stalled`), after ``max_iterations`` solves, or when the next solve would end
    after ``deadline`` (on ``clock``); ``progress(iteration, compliance, change)`` is called after
    every iteration."""
    frozen = set(frozen)
    x0, target, free = start_density(volumes, frozen, share)
    x = [1.0 if e in frozen else x0 for e in range(len(volumes))]
    out = Outcome(x)
    slowest = 0.0
    while out.iterations < max_iterations:
        started = clock()
        if deadline is not None and out.history and started + slowest > deadline:
            out.stopped = "time"
            break
        level_of = to_levels(x, levels)
        energies = solve(level_of)
        if len(energies) != len(x):
            raise ToolError("the solver returned %d element energies for %d elements" % (len(energies), len(x)))
        compliance = 2.0 * sum(energies)
        dc = sensitivities(energies, x, level_of, levels, penalty, void)
        dc = filter_sensitivities(filt, x, dc, volumes)
        for images in mirror:
            per_volume = [d / v for d, v in zip(dc, volumes)]
            dc = [0.5 * (g + per_volume[m]) * v for g, m, v in zip(per_volume, images, volumes)]
        new = oc_update(x, dc, volumes, free, target, move)
        change = max(abs(a - b) for a, b in zip(new, x))
        x = new
        out.density = x
        out.history.append((compliance, change))
        slowest = max(slowest, clock() - started)
        if progress is not None:
            progress(out.iterations, compliance, change)
        if out.iterations >= MIN_ITERATIONS and (change < tolerance or stalled(out.history)):
            out.converged, out.stopped = True, "converged"
            break
    return out


def stalled(history: Sequence[Tuple[float, float]]) -> bool:
    """True when the compliance has stopped improving: it changed by less than STALL over the last
    STALL_WINDOW iterations while the densities moved little."""
    if len(history) <= STALL_WINDOW:
        return False
    now, change = history[-1]
    then = history[-1 - STALL_WINDOW][0]
    return change < STALL_CHANGE and abs(then - now) <= STALL * abs(now)


# ----------------------------------------------------------------------
# from densities to a shape
# ----------------------------------------------------------------------

def threshold(x: Sequence[float], volumes: Sequence[float], frozen: Iterable[int], share: float) -> List[bool]:
    """Solid or void for every element: the frozen elements, then the densest others until the kept
    volume is as close to ``share`` x the total as whole elements allow."""
    frozen = set(frozen)
    keep = [e in frozen for e in range(len(x))]
    target = share * sum(volumes) - sum(volumes[e] for e in frozen)
    got = 0.0
    for e in sorted((e for e in range(len(x)) if e not in frozen), key=lambda e: -x[e]):
        if got + 0.5 * volumes[e] > target:
            break
        keep[e] = True
        got += volumes[e]
    return keep


def components(across: Sequence[Sequence[int]], keep: Sequence[bool]) -> List[List[int]]:
    """The kept elements in groups joined through shared faces, the largest group (by count) first.
    Elements that touch at an edge or a point only are not joined: such a joint carries no load."""
    seen = [not k for k in keep]
    groups: List[List[int]] = []
    for start in range(len(keep)):
        if seen[start]:
            continue
        seen[start] = True
        group, stack = [], [start]
        while stack:
            e = stack.pop()
            group.append(e)
            for n in across[e]:
                if n >= 0 and not seen[n]:
                    seen[n] = True
                    stack.append(n)
        groups.append(group)
    groups.sort(key=lambda g: -len(g))
    return groups


def drop_loose(across: Sequence[Sequence[int]], keep: List[bool], anchors: Iterable[int]) -> int:
    """Remove (in ``keep``) every group of kept elements that holds none of ``anchors`` (the elements
    at the supports): it would float. Returns the number of elements removed."""
    anchors = set(anchors)
    removed = 0
    for group in components(across, keep):
        if anchors.isdisjoint(group):
            for e in group:
                keep[e] = False
            removed += len(group)
    return removed


def enclosed_voids(across: Sequence[Sequence[int]], keep: Sequence[bool]) -> int:
    """How many pockets of void are closed in by kept material on every side (no way out to the
    boundary of the design space)."""
    void = [not k for k in keep]
    return sum(1 for group in components(across, void) if all(n >= 0 for e in group for n in across[e]))


def boundary_owners(tets: Sequence[Sequence[int]], across: Sequence[Sequence[int]]) -> Dict[Tuple[int, ...], int]:
    """The element behind every triangle of the mesh's own boundary, by the triangle's sorted corners."""
    out: Dict[Tuple[int, ...], int] = {}
    for e, t in enumerate(tets):
        for f, (i, j, k) in enumerate(TET_FACES):
            if across[e][f] < 0:
                out[tuple(sorted((t[i], t[j], t[k])))] = e
    return out


def elements_on(tets: Sequence[Sequence[int]], across: Sequence[Sequence[int]], tris: Sequence[Sequence[int]],
                tri_face: Sequence[int], faces: Iterable[int]) -> List[int]:
    """The elements that have a boundary triangle on one of ``faces`` (``tris`` and ``tri_face`` as in
    :class:`fem.Mesh`)."""
    wanted = set(faces)
    owner = boundary_owners(tets, across)
    out: Set[int] = set()
    for t, f in zip(tris, tri_face):
        if f in wanted:
            e = owner.get(tuple(sorted(t[:3])))
            if e is not None:
                out.add(e)
    return sorted(out)


def elements_near(centroids: Sequence[Vec], points: Sequence[Sequence[float]], depth: float) -> List[int]:
    """The elements whose centroid is within ``depth`` of one of ``points``."""
    if depth <= 0 or not points:
        return []
    grid = fem.NodeGrid({i: (p[0], p[1], p[2]) for i, p in enumerate(points)}, depth)
    return [e for e, c in enumerate(centroids) if grid.within(c, depth)]


def smoothed(filt: Optional[Filter], x: Sequence[float], volumes: Sequence[float]) -> List[float]:
    """The densities averaged over the filter's neighbourhood (by volume and cone weight): the field the
    shape is cut from, without the element-to-element noise that makes a ragged surface."""
    if filt is None:
        return list(x)
    top = filt.apply([v * xe for v, xe in zip(volumes, x)])
    bottom = filt.apply(volumes)
    return [a / b if b > 0 else xe for a, b, xe in zip(top, bottom, x)]


def solidify(x: Sequence[float], volumes: Sequence[float], frozen: Iterable[int], share: float,
             nodes: Dict[int, Sequence[float]], tets: Sequence[Sequence[int]], across: Sequence[Sequence[int]],
             tolerance: float = 0.004, rounds: int = 10) -> Tuple[List[bool], Dict[str, Any]]:
    """The densities as a shape: solid or void for every element, with ``share`` of the volume kept.

    :func:`threshold`, then loose pieces without a frozen element go (:func:`drop_loose`) and contacts
    at an edge or a point are taken out (:func:`make_manifold`). Both change the volume (a little as a
    rule, a lot where walls are one element thick), so the threshold is moved and the steps repeated
    until the kept share is within ``tolerance`` of the one wanted or ``rounds`` are used up; the
    closest try is returned. Returns (kept, {"dropped": elements in loose pieces, "repaired": elements changed at
    edge and point contacts, "manifold": whether the surface is that of a solid, "share": the share
    kept})."""
    frozen = set(frozen)
    total = sum(volumes)
    aim = share
    low: Optional[float] = None  # the highest threshold share that kept too little
    high: Optional[float] = None  # the lowest one that kept too much
    best: Optional[Tuple[float, List[bool], Dict[str, Any]]] = None
    for _ in range(max(1, rounds)):
        keep = threshold(x, volumes, frozen, aim)
        dropped = drop_loose(across, keep, frozen)
        repaired, manifold = make_manifold(nodes, tets, across, keep, frozen)
        dropped += drop_loose(across, keep, frozen)
        got = sum(v for v, k in zip(volumes, keep) if k) / total
        info = {"dropped": dropped, "repaired": repaired, "manifold": manifold, "share": got}
        if best is None or abs(got - share) < best[0]:
            best = (abs(got - share), keep, info)
        if abs(got - share) <= tolerance:
            break
        if got > share:
            high = aim if high is None else min(high, aim)
        else:
            low = aim if low is None else max(low, aim)
        if low is not None and high is not None and low < high:
            aim = 0.5 * (low + high)
        else:
            aim = min(1.0, max(0.0, aim - (got - share)))
    assert best is not None
    return best[1], best[2]


def boundary_triangles(nodes: Dict[int, Sequence[float]], tets: Sequence[Sequence[int]],
                       across: Sequence[Sequence[int]], keep: Sequence[bool]) -> Tuple[List[Tri], List[Tuple[int, int]]]:
    """The surface of the kept elements: (triangles as corner node ids with the normal pointing out of
    the material, the (element, neighbour across or -1) each triangle belongs to)."""
    tris: List[Tri] = []
    source: List[Tuple[int, int]] = []
    for e, t in enumerate(tets):
        if not keep[e]:
            continue
        for f, (i, j, k) in enumerate(TET_FACES):
            other = across[e][f]
            if other >= 0 and keep[other]:
                continue
            a, b, c = t[i], t[j], t[k]
            d = t[6 - i - j - k]  # the corner opposite this face
            pa, pb, pc, pd = nodes[a], nodes[b], nodes[c], nodes[d]
            ux, uy, uz = pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]
            vx, vy, vz = pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2]
            nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            if nx * (pd[0] - pa[0]) + ny * (pd[1] - pa[1]) + nz * (pd[2] - pa[2]) > 0:
                b, c = c, b  # the normal pointed into the element
            tris.append((a, b, c))
            source.append((e, other))
    return tris, source


def non_manifold(triangles: Sequence[Tri]) -> Tuple[List[Tuple[int, int]], List[int]]:
    """Where a closed surface touches itself: (edges that more or fewer than two triangles share,
    nodes where the triangles around them form more than one fan). A watertight surface that bounds
    a solid has neither."""
    edge_tris: Dict[Tuple[int, int], List[int]] = {}
    at: Dict[int, List[int]] = {}
    for i, (a, b, c) in enumerate(triangles):
        for u, w in ((a, b), (b, c), (c, a)):
            edge_tris.setdefault((u, w) if u < w else (w, u), []).append(i)
        for n in (a, b, c):
            at.setdefault(n, []).append(i)
    bad_edges = [e for e, ts in edge_tris.items() if len(ts) != 2]
    on_bad = {n for e in bad_edges for n in e}
    bad_nodes: List[int] = []
    for n, around in at.items():
        if n in on_bad or len(around) < 2:
            continue
        # walk from triangle to triangle through the edges at this node: one fan reaches them all
        link: Dict[int, List[int]] = {}
        for i in around:
            for w in triangles[i]:
                if w != n:
                    link.setdefault(w, []).append(i)
        seen = {around[0]}
        stack = [around[0]]
        while stack:
            i = stack.pop()
            for w in triangles[i]:
                if w != n:
                    for j in link[w]:
                        if j not in seen:
                            seen.add(j)
                            stack.append(j)
        if len(seen) < len(around):
            bad_nodes.append(n)
    return bad_edges, bad_nodes


def _local_groups(members: Sequence[int], across: Sequence[Sequence[int]]) -> List[List[int]]:
    """``members`` in groups joined through shared faces, going through members only."""
    left = set(members)
    groups: List[List[int]] = []
    while left:
        start = left.pop()
        group, stack = [start], [start]
        while stack:
            for n in across[stack.pop()]:
                if n in left:
                    left.discard(n)
                    group.append(n)
                    stack.append(n)
        groups.append(group)
    return groups


def make_manifold(nodes: Dict[int, Sequence[float]], tets: Sequence[Sequence[int]], across: Sequence[Sequence[int]],
                  keep: List[bool], frozen: Iterable[int] = (), rounds: int = 12) -> Tuple[int, bool]:
    """Take out (in ``keep``) the places where pieces of kept material touch at an edge or a point only,
    which no solid has. The kept elements around such an edge or point fall into groups that share no
    face; all but the largest group are removed (a few elements each), and groups with a ``frozen``
    element always stay (if all are frozen, every element around the place is kept instead). Repeats
    until nothing changes or ``rounds`` are used up.

    A point where void pinches one piece of material (a wall one element thick, whose two sides meet
    in a node) is left alone: filling such places thickens thin walls by a large share of the volume.
    The surface is split there instead (:func:`split_pinches`).

    Returns (elements changed, whether no edge of the surface is left with more than two triangles)."""
    users = node_elements(tets)
    frozen = set(frozen)
    changed = 0
    for _ in range(rounds):
        tris, _source = boundary_triangles(nodes, tets, across, keep)
        edges, points = non_manifold(tris)
        before = changed
        places = [set(users[a]).intersection(users[b]) for a, b in edges] + [set(users[n]) for n in points]
        for around in places:
            groups = _local_groups([e for e in around if keep[e]], across)
            if len(groups) < 2:
                continue  # one piece of material, pinched by void
            loose = sorted((g for g in groups if frozen.isdisjoint(g)), key=len)
            if loose:
                if len(loose) == len(groups):
                    loose.pop()  # the largest stays
                for group in loose:
                    for e in group:
                        keep[e] = False
                    changed += len(group)
            else:
                for e in around:
                    if not keep[e]:
                        keep[e] = True
                        changed += 1
        if changed == before:
            break
    tris, _source = boundary_triangles(nodes, tets, across, keep)
    edges, _points = non_manifold(tris)
    return changed, not edges


def split_pinches(triangles: Sequence[Tri], next_id: int) -> Tuple[List[Tri], Dict[int, int]]:
    """Give every fan of triangles around a node its own copy of the node, so that a surface which
    touches itself in a point (:func:`non_manifold`'s nodes) becomes an ordinary closed surface with
    two points in the same place. The first fan keeps the node; copies are numbered from ``next_id``.
    Returns (the triangles, {copy: the node it was copied from})."""
    _edges, bad = non_manifold(triangles)
    if not bad:
        return list(triangles), {}
    wanted = set(bad)
    at: Dict[int, List[int]] = {}
    for i, tri in enumerate(triangles):
        for n in tri:
            if n in wanted:
                at.setdefault(n, []).append(i)
    out = [list(t) for t in triangles]
    origin: Dict[int, int] = {}
    for n in bad:
        link: Dict[int, List[int]] = {}
        for i in at[n]:
            for w in triangles[i]:
                if w != n:
                    link.setdefault(w, []).append(i)
        left = set(at[n])
        first = True
        for start in at[n]:
            if start not in left:
                continue
            left.discard(start)
            fan, stack = [start], [start]
            while stack:
                for w in triangles[stack.pop()]:
                    if w != n:
                        for j in link[w]:
                            if j in left:
                                left.discard(j)
                                fan.append(j)
                                stack.append(j)
            if first:
                first = False
                continue
            origin[next_id] = n
            for i in fan:
                out[i] = [next_id if v == n else v for v in out[i]]
            next_id += 1
    return [(t[0], t[1], t[2]) for t in out], origin


def surface_constraints(nodes: Dict[int, Sequence[float]], triangles: Sequence[Tri],
                        source: Sequence[Tuple[int, int]], flat: float = 0.95
                        ) -> Tuple[Set[int], Dict[int, Vec]]:
    """How the nodes of a kept surface may move when it is smoothed: (nodes that stay, nodes that
    slide -> the unit normal they slide at right angles to).

    A triangle whose neighbour is -1 lies on the design space's own surface, the others are new cuts.
    A node that touches only the design space's surface stays, so its faces and edges keep their
    shape. A node on the rim of a cut slides along the face it lies on, which smooths the rim's
    outline and keeps the face flat; where the triangles of the old surface around it face different
    ways (an edge or corner of the design space) it stays. The other nodes are free."""
    normal_sum: Dict[int, List[float]] = {}
    normals: Dict[int, List[Vec]] = {}
    cut: Set[int] = set()
    for (a, b, c), (_e, other) in zip(triangles, source):
        if other >= 0:
            cut.update((a, b, c))
            continue
        pa, pb, pc = nodes[a], nodes[b], nodes[c]
        ux, uy, uz = pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]
        vx, vy, vz = pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2]
        n = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
        length = math.sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
        if length <= 0:
            continue
        unit = (n[0] / length, n[1] / length, n[2] / length)
        for node in (a, b, c):
            acc = normal_sum.setdefault(node, [0.0, 0.0, 0.0])
            for k in range(3):
                acc[k] += n[k]  # weighted by area
            normals.setdefault(node, []).append(unit)
    fixed: Set[int] = set()
    slide: Dict[int, Vec] = {}
    for node, acc in normal_sum.items():
        if node not in cut:
            fixed.add(node)
            continue
        length = math.sqrt(acc[0] * acc[0] + acc[1] * acc[1] + acc[2] * acc[2])
        mean = (acc[0] / length, acc[1] / length, acc[2] / length) if length > 0 else None
        if mean is None or any(m[0] * mean[0] + m[1] * mean[1] + m[2] * mean[2] < flat for m in normals[node]):
            fixed.add(node)
        else:
            slide[node] = mean
    return fixed, slide


def taubin(points: Dict[int, Sequence[float]], triangles: Sequence[Tri], iterations: int = 10, lam: float = 0.5,
           mu: float = -0.53, fixed: Iterable[int] = (), slide: Optional[Dict[int, Sequence[float]]] = None
           ) -> Dict[int, Vec]:
    """Smooth a triangle surface without shrinking it (Taubin 1995): every node moves towards the mean
    of its neighbours by ``lam``, then away from it by ``mu``, ``iterations`` times, which takes out
    the steps between elements and keeps the volume. ``fixed`` nodes stay; ``slide`` nodes (node ->
    unit normal) move only at right angles to their normal, so they stay on a flat face."""
    ring: Dict[int, Set[int]] = {}
    for a, b, c in triangles:
        ring.setdefault(a, set()).update((b, c))
        ring.setdefault(b, set()).update((a, c))
        ring.setdefault(c, set()).update((a, b))
    pos: Dict[int, Vec] = {n: (float(points[n][0]), float(points[n][1]), float(points[n][2])) for n in ring}
    held = set(fixed)
    moving = [(n, tuple(ring[n]), (slide or {}).get(n)) for n in ring if n not in held]
    for _ in range(max(0, iterations)):
        for factor in (lam, mu):
            new: Dict[int, Vec] = {}
            for n, around, normal in moving:
                sx = sy = sz = 0.0
                for m in around:
                    q = pos[m]
                    sx += q[0]
                    sy += q[1]
                    sz += q[2]
                p = pos[n]
                k = len(around)
                dx, dy, dz = factor * (sx / k - p[0]), factor * (sy / k - p[1]), factor * (sz / k - p[2])
                if normal is not None:
                    along = dx * normal[0] + dy * normal[1] + dz * normal[2]
                    dx, dy, dz = dx - along * normal[0], dy - along * normal[1], dz - along * normal[2]
                new[n] = (p[0] + dx, p[1] + dy, p[2] + dz)
            pos.update(new)
    return pos


def enclosed_volume(points: Dict[int, Sequence[float]], triangles: Sequence[Tri]) -> float:
    """The volume a closed surface with outward normals encloses (divergence theorem)."""
    v = 0.0
    for a, b, c in triangles:
        ax, ay, az = points[a][0], points[a][1], points[a][2]
        bx, by, bz = points[b][0], points[b][1], points[b][2]
        cx, cy, cz = points[c][0], points[c][1], points[c][2]
        v += ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)
    return v / 6.0


def stl_bytes(points: Dict[int, Sequence[float]], triangles: Sequence[Tri], name: str = "OpenFillet") -> bytes:
    """A binary STL file of the surface (mm)."""
    header = ("%s (optimize_topology)" % name).encode("ascii", "replace")[:80].ljust(80, b" ")
    out = [header, struct.pack("<I", len(triangles))]
    pack = struct.Struct("<12fH").pack
    for a, b, c in triangles:
        pa, pb, pc = points[a], points[b], points[c]
        ux, uy, uz = pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]
        vx, vy, vz = pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        length = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        out.append(pack(nx / length, ny / length, nz / length, pa[0], pa[1], pa[2], pb[0], pb[1], pb[2],
                        pc[0], pc[1], pc[2], 0))
    return b"".join(out)


# ----------------------------------------------------------------------
# CalculiX: the deck with one material per density level, and its energies
# ----------------------------------------------------------------------

def _fmt(x: float) -> str:
    return "%.9g" % x


def _id_lines(ids: Sequence[int]) -> List[str]:
    return [",".join(str(n) for n in ids[k:k + 12]) + "," for k in range(0, len(ids), 12)]


class LevelDeck:
    """The CalculiX input of the optimisation's solves: 4-node tetrahedra (the corners of the mesh's
    elements, numbered 1.. in their order), one elastic material per density level in use, the
    supports and loads of one static step, and the elements' strain energies printed to the ``.dat``
    file. Everything but the levels is written once.

    ``sets``: (name, direction 1 to 3, value, nodes) as :func:`fem.support_sets` gives them;
    ``equations``: lines from :func:`fem_more.equation_lines`; ``forces``: node -> [fx, fy, fz]."""

    def __init__(self, nodes: Dict[int, Sequence[float]], tets: Sequence[Sequence[int]], youngs_modulus_mpa: float,
                 poisson_ratio: float, sets: Sequence[Tuple[str, int, float, Sequence[int]]],
                 forces: Dict[int, Sequence[float]], equations: Sequence[str] = ()) -> None:
        self.modulus, self.poisson = float(youngs_modulus_mpa), float(poisson_ratio)
        self.elements = len(tets)
        used = sorted({n for t in tets for n in t[:4]})
        head = ["** written by OpenFillet (optimize_topology); units mm, N, MPa", "*NODE, NSET=Nall"]
        head += ["%d,%s,%s,%s" % (n, _fmt(nodes[n][0]), _fmt(nodes[n][1]), _fmt(nodes[n][2])) for n in used]
        head.append("*ELEMENT, TYPE=C3D4, ELSET=Eall")
        head += ["%d,%d,%d,%d,%d" % (i, t[0], t[1], t[2], t[3]) for i, t in enumerate(tets, 1)]
        tail = ["*STEP", "*STATIC", "*BOUNDARY"]
        for name, dof, value, members in sets:
            head.append("*NSET, NSET=%s" % name)
            head += _id_lines(list(members))
            tail.append("%s,%d,%d,%s" % (name, dof, dof, "0." if value == 0 else _fmt(value)))
        head += list(equations)
        loaded = [(n, f) for n, f in sorted(forces.items()) if any(c != 0 for c in f)]
        if loaded:
            tail.append("*CLOAD")
            for n, f in loaded:
                tail += ["%d,%d,%s" % (n, k + 1, _fmt(f[k])) for k in range(3) if f[k] != 0]
        tail += ["*EL PRINT, ELSET=Eall", "ELSE", "*END STEP"]
        self._head = "\n".join(head) + "\n"
        self._tail = "\n".join(tail) + "\n"

    def text(self, level_of: Sequence[int], scale: Sequence[float]) -> str:
        """The deck for these density levels; ``scale``: each level's modulus as a share of the solid's."""
        by_level: Dict[int, List[int]] = {}
        for i, k in enumerate(level_of, 1):
            by_level.setdefault(k, []).append(i)
        mid: List[str] = []
        for k in sorted(by_level):
            mid.append("*ELSET, ELSET=L%d" % k)
            mid += _id_lines(by_level[k])
            mid += ["*MATERIAL, NAME=M%d" % k, "*ELASTIC", "%s,%s" % (_fmt(self.modulus * scale[k]), _fmt(self.poisson)),
                    "*SOLID SECTION, ELSET=L%d, MATERIAL=M%d" % (k, k)]
        return self._head + "\n".join(mid) + "\n" + self._tail


def read_element_energies(text: str, elements: int) -> List[float]:
    """The strain energy of every element (N*mm, element 1 first) from the ``internal energy`` table
    that ``*EL PRINT`` with ``ELSE`` writes to a ``.dat`` file."""
    out = [0.0] * elements
    found = 0
    inside = False
    for line in text.splitlines():
        if not inside:
            inside = "internal energy" in line and "total" not in line
            continue
        parts = line.split()
        if not parts:
            if found:
                break
            continue
        try:
            number, value = int(parts[0]), float(parts[1])
        except (ValueError, IndexError):
            break
        if 1 <= number <= elements:
            out[number - 1] = value
            found += 1
    if found != elements:
        raise ToolError("CalculiX wrote the strain energy of %d of the %d elements, so the result cannot be "
                        "used. This is not expected: report it with the CalculiX version (ccx -v)"
                        % (found, elements))
    return out
