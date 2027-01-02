"""Turning on a CNC lathe: from the profile of a round part to the operations that cut it. Pure Python;
``tools/lathe_tools.py`` reads the profile from a FreeCAD solid and :mod:`openfillet.cam.lathe` writes, reads
back and checks the program.

**Coordinates.** ``z`` runs along the spindle: 0 on the finished front face, negative towards the chuck.
Radii are true radii here; programs show diameters. The outside and a bore are planned by the same code in
the coordinate ``u``, the height of the material's surface as its tool sees it: ``u = r`` outside and
``u = -r`` in a bore. The tool is always at larger ``u``, and cutting lowers it.

**What is cut with what.** Seen from the front, the contour's running maximum (:func:`hull`) is what a tool
that feeds towards the chuck reaches. Where the contour falls below it is a *valley*: a groove, cut with a
grooving tool, when it rises again; a side that faces the chuck when it does not. That side is cut with the
parting tool when it is small (the chamfer on a parted-off bushing), otherwise from the other end in a second
setup.

Nothing is left out silently: everything a plan does not cut is in its ``warnings``.
"""

import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import feeds

EPS = 1e-6
TOL = 1e-4  # mm: lengths closer than this are the same
START = 2.0  # mm in front of the face where cuts start
CLEAR = 2.0  # mm of radius outside the stock for moves along it
RETRACT = 0.5  # mm the roughing tool pulls out after a pass
ROUGH_U, ROUGH_W = 0.2, 0.1  # mm left for finishing, on the radius and on the faces
FACE_DEPTH = 1.5  # mm per facing pass
FINE = 0.1  # mm left by grooving plunges on walls and floor for the finishing pass
DRILL_POINT = 0.3004  # height of a 118 degree point, per mm of diameter
OVERTRAVEL = 1.0  # mm past the part's end
THREAD_FINISH = 0.05  # mm of depth for the finishing passes of a thread

TOOL_KINDS = ("rough turning", "finish turning", "grooving", "parting", "threading", "drill", "boring",
              "internal grooving", "internal threading")
STATION = {"rough turning": 1, "finish turning": 2, "grooving": 3, "parting": 3, "threading": 4, "drill": 5, "boring": 6,
           "internal grooving": 7, "internal threading": 8}  # where a tool goes when the lathe's own are not known
INTERNAL = ("boring", "internal grooving", "internal threading")
# tip direction (Fanuc's T, the same numbers as LinuxCNC's tool orientation mirrored by the control's own setup page)
TIP = {"rough turning": 3, "finish turning": 3, "grooving": 3, "parting": 3, "threading": 8, "boring": 2,
       "internal grooving": 2, "internal threading": 6, "drill": 7}
# boring bars as sold: (shank, smallest bore), mm
BARS = ((8, 11), (10, 13), (12, 16), (16, 20), (20, 25), (25, 32), (32, 40))
# grooving and parting blades: (width, how deep they reach), mm
BLADES = ((1.0, 2.0), (1.5, 4.0), (2.0, 12.0), (2.5, 15.0), (3.0, 20.0), (4.0, 25.0), (5.0, 32.0), (6.0, 40.0))


@dataclass(frozen=True)
class Cutting:
    """Carbide inserts: cutting speeds in m/min, feeds in mm per revolution, depth of cut on the radius in mm."""

    rough: float
    finish: float
    rough_feed: float
    finish_feed: float
    depth: float
    force: float  # specific cutting force at about 0.25 mm/rev, N/mm2


# Starting values from the low to middle part of the ranges in Machinery's Handbook (turning, coated and uncoated
# carbide) and insert makers' catalogues (Sandvik Coromant, Kennametal), for a rigid 2-axis lathe and a short part
DATA: Dict[str, Cutting] = {
    "aluminium": Cutting(350, 500, 0.25, 0.10, 2.5, 800),
    "steel": Cutting(200, 250, 0.25, 0.10, 2.0, 2100),
    "stainless": Cutting(130, 160, 0.20, 0.10, 1.5, 2400),
    "cast_iron": Cutting(160, 200, 0.25, 0.12, 2.0, 1400),
    "titanium": Cutting(45, 60, 0.15, 0.08, 1.0, 1700),
    "brass": Cutting(200, 250, 0.20, 0.10, 2.0, 800),
    "copper": Cutting(200, 250, 0.20, 0.10, 1.5, 1100),
    "plastic": Cutting(250, 300, 0.25, 0.10, 2.5, 200),
}
GROOVE_SPEED, BORE_SPEED, THREAD_SPEED = 0.45, 0.75, 0.5  # of the roughing speed
GROOVE_FEED, PART_FEED = 0.06, 0.06
THREAD_RPM = 1500


class PlanError(ValueError):
    """The part, the stock and the options do not fit together; the text says what to change."""


# ----------------------------------------------------------------------
# contours
# ----------------------------------------------------------------------

Point = Tuple[float, float]  # z, u


@dataclass(frozen=True)
class Elem:
    """A line to (z, u), or an arc round ``centre``, clockwise with z to the right and u up (G2)."""

    z: float
    u: float
    centre: Optional[Point] = None
    cw: bool = False


@dataclass
class Contour:
    start: Point
    elems: List[Elem] = field(default_factory=list)

    def pairs(self):
        """(from, element) for every element."""
        p = self.start
        for e in self.elems:
            yield p, e
            p = (e.z, e.u)

    @property
    def end(self) -> Point:
        return (self.elems[-1].z, self.elems[-1].u) if self.elems else self.start

    def line(self, z: float, u: float) -> "Contour":
        """With a line to (z, u) added, unless the contour is there already."""
        if abs(self.end[0] - z) > EPS or abs(self.end[1] - u) > EPS:
            self.elems.append(Elem(z, u))
        return self


def flipped(c: Contour) -> Contour:
    """r to u in a bore, and back."""
    return Contour((c.start[0], -c.start[1]),
                   [Elem(e.z, -e.u, (e.centre[0], -e.centre[1]) if e.centre else None, not e.cw) for e in c.elems])


def from_other_end(c: Contour, length: float) -> Contour:
    """The contour of the same part turned end for end: it starts where this one ends."""
    def z(v: float) -> float:
        return -length - v

    pts = [c.start] + [(e.z, e.u) for e in c.elems]
    return Contour((z(pts[-1][0]), pts[-1][1]),
                   [Elem(z(pts[i][0]), pts[i][1], (z(c.elems[i].centre[0]), c.elems[i].centre[1])
                         if c.elems[i].centre else None, c.elems[i].cw)
                    for i in range(len(c.elems) - 1, -1, -1)])


def shifted(c: Contour, dz: float, du: float) -> Contour:
    return Contour((c.start[0] + dz, c.start[1] + du),
                   [Elem(e.z + dz, e.u + du, (e.centre[0] + dz, e.centre[1] + du) if e.centre else None, e.cw)
                    for e in c.elems])


def arc_angles(p: Point, e: Elem) -> Tuple[float, float, float]:
    """Radius, start angle and signed sweep of an arc element from ``p``."""
    cz, cu = e.centre  # type: ignore[misc]
    a0, a1 = math.atan2(p[1] - cu, p[0] - cz), math.atan2(e.u - cu, e.z - cz)
    sweep = a1 - a0
    if e.cw and sweep > EPS:
        sweep -= 2 * math.pi
    elif not e.cw and sweep < -EPS:
        sweep += 2 * math.pi
    return math.hypot(p[0] - cz, p[1] - cu), a0, sweep


def along(p: Point, e: Elem, step: float = 0.05) -> List[Point]:
    """Points on an element after ``p``, at most ``step`` apart, its end included."""
    if not e.centre:
        n = max(1, int(math.ceil(math.hypot(e.z - p[0], e.u - p[1]) / step)))
        return [(p[0] + (e.z - p[0]) * i / n, p[1] + (e.u - p[1]) * i / n) for i in range(1, n + 1)]
    r, a0, sweep = arc_angles(p, e)
    n = max(1, int(math.ceil(r * abs(sweep) / step)))
    return [(e.centre[0] + r * math.cos(a0 + sweep * i / n), e.centre[1] + r * math.sin(a0 + sweep * i / n))
            for i in range(1, n)] + [(e.z, e.u)]


def quartered(c: Contour) -> Contour:
    """Arcs split where they turn round in z or u, so every element goes one way in both."""
    out = Contour(c.start)
    for p, e in c.pairs():
        if e.centre:
            r, a0, sweep = arc_angles(p, e)
            cuts = sorted((k * math.pi / 2 - a0) / sweep for k in range(-8, 9)
                          if sweep and 1e-6 < (k * math.pi / 2 - a0) / sweep < 1 - 1e-6)
            for t in cuts:
                a = a0 + sweep * t
                out.elems.append(Elem(e.centre[0] + r * math.cos(a), e.centre[1] + r * math.sin(a), e.centre, e.cw))
        out.elems.append(e)
    return out


def _z_at(p: Point, e: Elem, u: float) -> float:
    """Where an element that goes one way passes the height ``u``."""
    if not e.centre:
        return e.z if abs(e.u - p[1]) < EPS else p[0] + (e.z - p[0]) * (u - p[1]) / (e.u - p[1])
    r = math.hypot(p[0] - e.centre[0], p[1] - e.centre[1])
    d = math.sqrt(max(0.0, r * r - (u - e.centre[1]) ** 2))
    lo, hi = min(p[0], e.z), max(p[0], e.z)
    return min((e.centre[0] - d, e.centre[0] + d), key=lambda z: max(lo - z, z - hi, 0.0))


def _u_at(p: Point, e: Elem, z: float) -> float:
    """The height of an element that goes one way, at ``z``."""
    if not e.centre:
        return max(p[1], e.u) if abs(e.z - p[0]) < EPS else p[1] + (e.u - p[1]) * (z - p[0]) / (e.z - p[0])
    r = math.hypot(p[0] - e.centre[0], p[1] - e.centre[1])
    d = math.sqrt(max(0.0, r * r - (z - e.centre[0]) ** 2))
    lo, hi = min(p[1], e.u), max(p[1], e.u)
    return min((e.centre[1] - d, e.centre[1] + d), key=lambda u: max(lo - u, u - hi, 0.0))


def without_face_recesses(c: Contour) -> Tuple[Contour, List[Tuple[float, float, float]]]:
    """Close recesses that open towards the front (a groove in a flange's face): no tool here reaches
    them. Returns the contour that only ever runs towards the chuck, and the recesses: (z of the face, lowest u,
    highest u)."""
    c = quartered(c)
    found = []
    while True:
        pairs = list(c.pairs())
        i = next((k for k, (p, e) in enumerate(pairs) if e.z > p[0] + TOL), None)
        if i is None:
            return c, found
        j = i
        while j + 1 < len(pairs) and pairs[j + 1][1].z > pairs[j + 1][0][0] + TOL:
            j += 1
        top, height = pairs[j][1].z, pairs[j][1].u  # it comes back out to here
        k = next((k for k, (p, e) in enumerate(pairs[:i]) if p[0] >= top - EPS and e.z < top - EPS), None)
        out = Contour(c.start)
        if k is None:  # it even comes out past the contour's start
            out.start, u0 = (top, height), min(c.start[1], height)
        else:
            out.elems = [e for _, e in pairs[:k]]
            p, e = pairs[k]
            u0 = _u_at(p, e, top)
            if p[0] > top + EPS:
                out.elems.append(Elem(top, u0, e.centre, e.cw))
            out.line(top, height)
        found.append((top, min(u0, height), max(u0, height)))
        out.elems += [e for _, e in pairs[j + 1:]]
        c = out


@dataclass
class Valley:
    """Where the contour falls below its running maximum: from ``level`` down and, unless ``open``, up again."""

    contour: Contour
    level: float
    open: bool = False
    slope: Optional[Elem] = None  # the slope behind it that goes on above the level
    shoulder: bool = False  # the wall behind it goes on above the level

    @property
    def front(self) -> float:
        return self.contour.start[0]

    @property
    def back(self) -> float:
        return self.contour.end[0]

    @property
    def floor(self) -> float:
        return min([self.contour.start[1]] + [e.u for e in self.contour.elems])


def hull(c: Contour) -> Tuple[Contour, List[Valley]]:
    """The contour's running maximum from the front, and its valleys. ``c`` runs towards the chuck only."""
    c = quartered(c)
    out, valleys = Contour(c.start), []  # type: Contour, List[Valley]
    level = c.start[1]
    low: Optional[Contour] = None
    for p, e in c.pairs():
        if low is None:
            if e.u >= p[1] - EPS:
                out.elems.append(e)
                level = max(level, e.u)
                continue
            low = Contour(p)
        if e.u <= level + EPS:
            low.elems.append(e)
            if e.u >= level - EPS:  # back up exactly to the level
                valleys.append(Valley(low, level))
                out.line(e.z, level)
                low = None
            continue
        z = _z_at(p, e, level)
        if abs(z - p[0]) > EPS or abs(level - p[1]) > EPS:
            low.elems.append(Elem(z, level, e.centre, e.cw))
        valleys.append(Valley(low, level, slope=e if z - e.z > TOL else None, shoulder=z - e.z <= TOL))
        out.line(z, level)
        out.elems.append(e)
        level, low = e.u, None
    if low is not None:
        valleys.append(Valley(low, level, open=True))
        out.line(low.end[0], level)
    return out, valleys


def clip(c: Contour, top: float) -> Contour:
    """A rising contour up to the height ``top``, where the stock's own surface starts."""
    out = Contour(c.start)
    for p, e in c.pairs():
        if p[1] >= top - TOL:
            break
        if e.u > top + EPS:
            out.elems.append(Elem(_z_at(p, e, top), top, e.centre, e.cw))
            break
        out.elems.append(e)
    return out


def leave(c: Contour, top: float, out: float) -> Contour:
    """A contour led off the work to the height ``out``: on in its own direction, so the nose cuts its last edge
    to the end, or straight up from a cylinder below the stock's surface ``top``."""
    if not c.elems:
        return c
    p, e = list(c.pairs())[-1]
    if e.centre:
        r, a0, sweep = arc_angles(p, e)
        a = a0 + sweep + math.copysign(math.pi / 2, sweep)
        dz, du = math.cos(a), math.sin(a)
    else:
        n = math.hypot(e.z - p[0], e.u - p[1])
        dz, du = (e.z - p[0]) / n, (e.u - p[1]) / n
    if du > 0.5:
        return c.line(e.z + dz * (out - e.u) / du, out)
    if du > 1e-3 or e.u > top - TOL:
        c.line(e.z + 1.2 * dz, e.u + 1.2 * du)
    return c.line(c.end[0], out)


def merged(c: Contour) -> Contour:
    """Lines that run on in the same direction as one."""
    out = Contour(c.start)
    for p, e in c.pairs():
        if out.elems and not e.centre and not out.elems[-1].centre:
            a = out.start if len(out.elems) < 2 else (out.elems[-2].z, out.elems[-2].u)
            v, w = (p[0] - a[0], p[1] - a[1]), (e.z - p[0], e.u - p[1])
            if abs(v[0] * w[1] - v[1] * w[0]) < 1e-6 * math.hypot(*v) * math.hypot(*w) and v[0] * w[0] + v[1] * w[1] > 0:
                out.elems.pop()
        out.elems.append(e)
    return out


def for_nose(c: Contour, nose: float) -> Tuple[Contour, List[float], bool]:
    """A finishing contour a round nose can follow with the control's compensation: inside corners rounded
    less than the nose become sharp ones, where the nose leaves its own radius. Returns the contour, the
    radii that come out larger, and whether an element is still shorter than the nose (controls may stop there)."""
    pairs = list(merged(c).pairs())
    out, larger = Contour(c.start), []  # type: Contour, List[float]
    i = 0
    while i < len(pairs):
        p, e = pairs[i]
        nxt = pairs[i + 1][1] if i + 1 < len(pairs) else None
        if e.centre and e.cw and nxt is not None and not nxt.centre and out.elems and not out.elems[-1].centre:
            r, a0, sweep = arc_angles(p, e)
            if r < nose - TOL:  # clockwise towards the chuck is hollow: a fillet
                q = ((p, out.start if len(out.elems) < 2 else (out.elems[-2].z, out.elems[-2].u)),
                     ((e.z, e.u), (nxt.z, nxt.u)))
                x = _crossing(q[0], q[1])
                if x is not None:
                    out.elems[-1] = Elem(x[0], x[1])
                    larger.append(r)
                    i += 1
                    continue
        out.elems.append(e)
        i += 1
    short = any(math.hypot(e.z - p[0], e.u - p[1]) < nose - TOL for p, e in list(out.pairs())[:-1])
    return out, larger, short


def _crossing(a: Tuple[Point, Point], b: Tuple[Point, Point]) -> Optional[Point]:
    (x1, y1), (x2, y2) = a
    (x3, y3), (x4, y4) = b
    d = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(d) < 1e-12:
        return None
    s, t = x1 * y2 - y1 * x2, x3 * y4 - y3 * x4
    return ((s * (x3 - x4) - (x1 - x2) * t) / d, (s * (y3 - y4) - (y1 - y2) * t) / d)


# ----------------------------------------------------------------------
# paths
# ----------------------------------------------------------------------

Cmd = Tuple[str, Dict[str, Any]]


def rough_path(c: Contour, start: float, depth: float, feed: float, retract: float = RETRACT, du: float = ROUGH_U,
               dz: float = ROUGH_W, z0: float = START) -> List[Cmd]:
    """Longitudinal passes ``depth`` apart from the height ``start`` down to a rising contour, then once along
    it, with ``du`` and ``dz`` left on: what G71 does with the same numbers."""
    s = shifted(c, dz, du)
    out: List[Cmd] = []
    low = s.start[1]
    u = start - depth
    while u > low + 1e-3:
        z = z0
        for p, e in s.pairs():
            if e.u >= u - EPS:
                z = _z_at(p, e, u) if p[1] < u - EPS else p[0]
                break
        if z < z0 - EPS:
            out += [("rapid", {"u": u}), ("feed", {"z": z, "u": u, "f": feed}),
                    ("feed", {"z": z + retract, "u": u + retract, "f": feed}), ("rapid", {"z": z0})]
        u -= depth
    out += [("rapid", {"u": low}), ("feed", {"z": s.start[0], "u": low, "f": feed})]
    out += contour_path(s, feed)
    out += [("rapid", {"z": z0})]
    return out


def contour_path(c: Contour, feed: float) -> List[Cmd]:
    return [("arc", {"z": e.z, "u": e.u, "centre": e.centre, "cw": e.cw, "f": feed}) if e.centre
            else ("feed", {"z": e.z, "u": e.u, "f": feed}) for e in c.elems]


def even_depth(height: float, depth: float) -> float:
    """The depth of cut, at most ``depth``, that divides ``height`` into equal passes, to 0.001 mm."""
    n = max(1, int(math.ceil(height / depth - 1e-6)))
    return math.ceil(height / n * 1000 - 1e-6) / 1000.0


def groove_limit(c: Contour, width: float, corner: float) -> List[Point]:
    """How deep a grooving tool may go over a valley, by the z of its chuck-side corner (the programmed
    point): corners with lines between them, from the front wall to the back one."""
    pts = [c.start]
    for p, e in c.pairs():
        pts += along(p, e, 0.02) if e.centre or abs(e.u - p[1]) > TOL and abs(e.z - p[0]) > TOL else [(e.z, e.u)]
    front, back = c.start[0], c.end[0]
    # the surface's height where it matters: at its points, and at the ends of a run of them under the tool
    # (just before and after a step it is another)
    zs = sorted({round(min(max(z + d, back), front - width), 6) for p, _ in pts for d in (0.0, 2 * TOL, -2 * TOL)
                 for z in (p, p - width, p - corner, p - width + corner)}, reverse=True)
    if corner > TOL:  # a sloped or round wall against the tool's round corner
        zs = sorted(set(zs) | {round(front - width - k * 0.02, 6) for k in range(int((front - back - width) / 0.02) + 1)},
                    reverse=True) if any(abs(e.u - p[1]) > TOL and abs(e.z - p[0]) > TOL for p, e in c.pairs()) else zs

    def lift(d: float) -> float:
        """How far the tool's rounded corner is above its flat bottom, ``d`` in from its side."""
        return corner - math.sqrt(max(0.0, corner ** 2 - (corner - d) ** 2)) if d < corner else 0.0

    out: List[Point] = []
    down = [-z for z, _ in pts]
    # the upper edge of a step in the floor: the tool clears it with its full width
    edges = {k for k, (z, h) in enumerate(pts) for q in pts[max(0, k - 1):k] + pts[k + 1:k + 2]
             if abs(q[0] - z) < TOL and q[1] < h - TOL}
    for zt in zs:
        u = -math.inf
        for k in range(bisect_left(down, -zt - width - TOL), min(len(pts), bisect_right(down, -zt + TOL) + 1)):
            z, h = pts[k]
            if zt + TOL < z < zt + width - TOL:
                u = max(u, h - (0.0 if k in edges else lift(min(z - zt, zt + width - z))))
            elif k and pts[k - 1][0] > z + TOL:  # a run of the surface that only partly lies under the tool
                za, ha = pts[k - 1]
                for edge in (zt + TOL, zt + width - TOL):
                    if z <= edge <= za:
                        u = max(u, h + (ha - h) * (edge - z) / (za - z) - lift(0.0))
        if u == -math.inf:
            u = max(h for z, h in pts if zt - TOL <= z <= zt + width + TOL)
        out.append((zt, u))
    if corner > TOL:  # a flat floor limits the flat bottom, not only the corners at its ends
        out = [(z, max(u, _floor_under(pts, z + corner, z + width - corner))) for z, u in out]
    return simplified(out, 0.0005)


class _Down:
    """The points' z, negated so that they rise, for bisect."""

    def __init__(self, pts: Sequence[Point]):
        self.pts = pts

    def __len__(self) -> int:
        return len(self.pts)

    def __getitem__(self, i: int) -> float:
        return -self.pts[i][0]


def _floor_under(pts: Sequence[Point], a: float, b: float) -> float:
    """The highest surface between z = a and b."""
    if b < a:
        a = b = (a + b) / 2
    best = -math.inf
    first = bisect_left(_Down(pts), -b)
    for k in range(max(0, first - 1), len(pts) - 1):
        (z0, u0), (z1, u1) = pts[k], pts[k + 1]
        if z0 < a:
            break
        hi, lo = min(z0, b), max(z1, a)
        if lo <= hi and z0 - z1 > TOL:
            best = max(best, u0 + (u1 - u0) * (z0 - hi) / (z0 - z1), u0 + (u1 - u0) * (z0 - lo) / (z0 - z1))
    return best


def simplified(pts: Sequence[Point], tol: float) -> List[Point]:
    """Fewer points on the same line, none further than ``tol`` from it in u."""
    if len(pts) < 3:
        return list(pts)
    a, b = pts[0], pts[-1]
    worst, at = tol, 0
    for i in range(1, len(pts) - 1):
        t = (pts[i][0] - a[0]) / (b[0] - a[0]) if abs(b[0] - a[0]) > EPS else 0.0
        d = abs(pts[i][1] - (a[1] + (b[1] - a[1]) * t))
        if d > worst:
            worst, at = d, i
    if not at:
        return [a, b]
    return simplified(pts[:at + 1], tol)[:-1] + simplified(pts[at:], tol)


def _height(limit: Sequence[Point], z: float) -> float:
    for (z0, u0), (z1, u1) in zip(limit, limit[1:]):
        if z1 - EPS <= z <= z0 + EPS:
            return max(u0, u1) if z0 - z1 < EPS else u0 + (u1 - u0) * (z0 - z) / (z0 - z1)
    return limit[0][1]


def groove_rest(v: Valley, width: float, corner: float) -> float:
    """The most a flat tool leaves on a valley's surface, apart from its corner radius."""
    step = 0.1
    limit = groove_limit(v.contour, width, corner)
    pts = [v.contour.start]
    for p, e in v.contour.pairs():
        pts += along(p, e, step) if e.centre else [(e.z, e.u)]
    n = int(round((v.front - v.back - width) / step))
    at = [(v.back + (v.front - width - v.back) * i / max(n, 1)) for i in range(max(n, 1) + 1)]
    tool = [(z, _height(limit, z)) for z in at] + list(limit)
    rest = 0.0
    for i in range(1, int((v.front - v.back) / step)):
        z = v.front - i * step
        low = [u for zt, u in tool if zt - TOL <= z <= zt + width + TOL]
        if low:
            rest = max(rest, min(low) - _floor_under(pts, z - corner - step, z + corner + step))
    return rest if rest > 0.05 else 0.0


def groove_path(v: Valley, width: float, corner: float, feed: float, clear: float, dwell: float) -> List[Cmd]:
    """Cut a valley with a grooving tool ``width`` wide: plunges side by side, then down both walls and
    along the floor. ``clear`` is the height between plunges, ``dwell`` the seconds to turn round on the floor."""
    limit = groove_limit(v.contour, width, corner)
    front, back = v.front - width, v.contour.end[0]
    out: List[Cmd] = []
    if front - back < 2 * FINE:  # one plunge, as wide as the tool
        z = (front + back) / 2
        if v.shoulder:  # no rapid along the wall
            return [("rapid", {"z": z + 0.2}), ("rapid", {"u": clear}), ("feed", {"z": z, "u": clear, "f": feed}),
                    ("feed", {"z": z, "u": _height(limit, z), "f": feed}), ("dwell", {"s": dwell}), ("rapid", {"u": clear}),
                    ("rapid", {"z": z + 0.2})]
        return [("rapid", {"z": z}), ("rapid", {"u": clear}), ("feed", {"z": z, "u": _height(limit, z), "f": feed}),
                ("dwell", {"s": dwell}), ("rapid", {"u": clear})]
    a, b = front - FINE, back + FINE
    n = max(1, int(math.ceil((a - b) / (0.75 * width) - 1e-6)))
    for i in range(n + 1):
        z = a - (a - b) * i / n
        out += [("rapid", {"z": z})] + ([("rapid", {"u": clear})] if not i else [])
        out += [("feed", {"z": z, "u": _height(limit, z) + FINE, "f": feed}), ("rapid", {"u": clear})]
        if a - b < EPS:
            break
    lowest = min(u for _, u in limit)
    turn = max(i for i, (_, u) in enumerate(limit) if u < lowest + TOL)  # the floor's chuck end
    for pts in ([p for p in reversed(limit[turn:])], limit[:turn + 1]):
        if len(pts) == 1 and pts[0][0] > back + EPS:
            continue
        z = pts[0][0]
        if z <= back + EPS:  # there may be a shoulder: no rapid right up to it
            out += [("rapid", {"z": z + 0.2}), ("feed", {"z": z, "u": clear, "f": feed})]
        out += [("rapid", {"z": z}), ("feed", {"z": z, "u": pts[0][1], "f": feed})]
        out += [("feed", {"z": z, "u": u, "f": feed}) for z, u in pts[1:]]
        out += [("rapid", {"u": clear})]
    return out


# ----------------------------------------------------------------------
# tools
# ----------------------------------------------------------------------

@dataclass
class Tool:
    number: int
    kind: str
    nose: float = 0.0  # nose or corner radius
    width: float = 0.0  # a blade's
    reach: float = math.inf  # how deep a blade goes
    diameter: float = 0.0  # a drill's
    min_bore: float = 0.0  # the smallest hole an internal tool enters
    bar: float = 0.0  # a boring bar's shank
    pitch: Optional[float] = None  # a full-profile threading insert's

    @property
    def internal(self) -> bool:
        return self.kind in INTERNAL

    def describe(self) -> str:
        n = _n
        if self.kind == "drill":
            return "%s mm drill" % n(self.diameter)
        if self.width:
            return "%s tool %s mm wide, corners R%s" % (self.kind, n(self.width), n(self.nose))
        if self.kind in ("threading", "internal threading"):
            return "%s tool%s" % (self.kind, ", pitch %s" % n(self.pitch) if self.pitch else "")
        bar = ", bar D%s" % n(self.bar) if self.bar else ""
        return "%s tool, nose R%s, tip direction %d%s" % (self.kind, n(self.nose), TIP[self.kind], bar)


def _n(v: float) -> str:
    return ("%.3f" % v).rstrip("0").rstrip(".") or "0"


class Turret:
    """The lathe's tools: those it has, and for what it lacks the next free stations (``missing``: number -> what
    to load there)."""

    def __init__(self, tools: Sequence[Dict[str, Any]] = ()):
        self.own = [self._tool(t) for t in tools]
        self.given = bool(self.own)
        self.extra: List[Tool] = []
        self.missing: Dict[int, str] = {}

    @staticmethod
    def _tool(t: Dict[str, Any]) -> Tool:
        kind = t["kind"]
        nose = t.get("nose_radius")
        if nose is None:
            nose = {"rough turning": 0.8, "finish turning": 0.4, "boring": 0.4}.get(
                kind, 0.2 if t.get("width") else 0.0)
        width = float(t.get("width") or 0.0)
        reach = t.get("reach")
        if reach is None and width:
            reach = next((r for w, r in reversed(BLADES) if w <= width + TOL), 2.0) if kind != "internal grooving" else 4.0
        return Tool(int(t["number"]), kind, float(nose), width, float(reach) if reach is not None else math.inf,
                    float(t.get("diameter") or 0.0), float(t.get("min_bore") or 0.0), float(t.get("bar") or 0.0),
                    t.get("pitch"))

    def all(self) -> List[Tool]:
        return self.own + self.extra

    def _add(self, **kw: Any) -> Tool:
        taken = {t.number for t in self.all()}
        wanted = STATION[kw["kind"]]
        if self.given or wanted in taken:
            wanted = next(n for n in range(1 if self.given else 9, 1000) if n not in taken)
        tool = Tool(wanted, **kw)
        self.extra.append(tool)
        if self.given:
            self.missing[tool.number] = tool.describe()
        return tool

    def turning(self, kind: str) -> Tool:
        have = [t for t in self.all() if t.kind == kind]
        if not have and kind == "finish turning":
            have = [t for t in self.own if t.kind == "rough turning"] if self.given else []
        if have:
            return have[0]
        return self._add(kind=kind, nose=0.8 if kind == "rough turning" else 0.4)

    def blade(self, kind: str, widest: float, depth: float, bore: float = math.inf) -> Optional[Tool]:
        """The widest blade that fits ``widest`` and reaches ``depth``; for parting, the narrowest that does."""
        kinds = (kind, "grooving") if kind == "parting" else (kind,)
        for k in kinds:
            have = [t for t in self.all() if t.kind == k and t.width <= widest + TOL and t.reach >= depth - TOL
                    and t.min_bore <= bore + TOL]
            if have:
                return (min if kind == "parting" else max)(have, key=lambda t: t.width)
        if kind == "internal grooving":
            fits = [w for w in (1.0, 1.5, 2.0, 3.0) if w <= widest + TOL]
            size = next(((r, d) for r, d in ((4.0, 20.0), (2.0, 12.0)) if bore >= d - TOL and depth <= r + TOL), None)
            if not fits or size is None:
                return None
            return self._add(kind=kind, nose=min(0.2, fits[-1] / 10), width=fits[-1], reach=size[0], min_bore=size[1])
        fits = [(w, r) for w, r in BLADES if w <= widest + TOL and r >= depth - TOL and (w >= 2.0 or kind != "parting")]
        if not fits:
            return None
        if kind != "parting":
            fits = [f for f in fits if f[0] <= 3.0] or fits[:1]  # 3 mm does all but the deepest grooves
        w, r = fits[0] if kind == "parting" else fits[-1]
        return self._add(kind="grooving", nose=min(0.2, w / 10), width=w, reach=r)

    def widths(self, kind: str, below: float, depth: float) -> List[float]:
        """The widths of the blades narrower than ``below`` that reach ``depth``, widest first."""
        own = [t.width for t in self.all() if t.kind == kind and t.reach >= depth - TOL]
        usual = [w for w, r in BLADES if r >= depth - TOL] if kind == "grooving" else [1.0, 1.5, 2.0]
        return sorted({w for w in own + usual if w < below - TOL}, reverse=True)

    def drill(self, exact: Optional[float], largest: float, smallest: float = 0.0) -> Optional[Tool]:
        have = [t for t in self.all() if t.kind == "drill"]
        if exact is not None:
            near = [t for t in have if abs(t.diameter - exact) < 0.011]
            return near[0] if near else self._add(kind="drill", diameter=exact)
        near = [t for t in have if smallest - TOL <= t.diameter <= largest + TOL]
        if near:
            return max(near, key=lambda t: t.diameter)
        d = math.floor(largest * 2 + 1e-6) / 2.0
        d = math.floor(d) if d > 13 and math.floor(d) >= smallest - TOL else d  # whole sizes above 13 mm
        return self._add(kind="drill", diameter=float(d)) if d >= max(smallest - TOL, 1.0) else None

    def boring(self, bore: float) -> Optional[Tool]:
        have = [t for t in self.all() if t.kind == "boring" and t.min_bore <= bore + TOL]
        if have:
            return max(have, key=lambda t: t.min_bore)
        fits = [b for b in BARS if b[1] <= bore + TOL]
        if not fits:
            return None
        return self._add(kind="boring", nose=0.4, min_bore=float(fits[-1][1]), bar=float(fits[-1][0]))

    def threading(self, pitch: float, internal: bool, bore: float = math.inf) -> Optional[Tool]:
        kind = "internal threading" if internal else "threading"
        have = [t for t in self.all() if t.kind == kind and t.min_bore <= bore + TOL
                and (t.pitch is None or abs(t.pitch - pitch) < 0.004)]
        if have:
            return max(have, key=lambda t: t.pitch is not None)
        if internal and bore < 12.0:
            return None
        return self._add(kind=kind, pitch=pitch, min_bore=12.0 if internal else 0.0)


# ----------------------------------------------------------------------
# the plan
# ----------------------------------------------------------------------

@dataclass
class Speed:
    """Constant surface speed ``css`` in m/min, or ``rpm``."""

    css: Optional[float] = None
    rpm: int = 0


@dataclass
class Operation:
    label: str
    tool: Tool
    speed: Speed
    commands: List[Cmd]  # in z and u; see the writer in openfillet.cam.lathe
    internal: bool = False
    note: str = ""


@dataclass
class Thread:
    """A thread on the cylinder from ``front`` to ``back`` (z), cut from its surface to the radius ``root``."""

    name: str
    front: float
    back: float
    surface: float  # radius
    root: float
    pitch: float
    starts: int = 1
    left_hand: bool = False
    internal: bool = False
    angle: int = 60
    length: Optional[float] = None  # of full thread from the front, when shorter than the cylinder


@dataclass
class Part:
    """The part as the lathe sees it, from the end that is machined first."""

    length: float
    outer: Contour  # r, from the front face to the back one
    bore: Optional[Contour] = None  # r, from the front; ends at the back face (through) or on the axis or in solid
    through: bool = False
    back_bore: Optional[Contour] = None  # r, a blind bore from the back, seen from the back (z 0 on the back face)
    threads: List[Thread] = field(default_factory=list)


def turned_round(p: Part) -> Part:
    """The same part with its other end in front."""
    L = p.length
    return Part(L, from_other_end(p.outer, L),
                from_other_end(p.bore, L) if p.through and p.bore else p.back_bore, p.through,
                None if p.through else p.bore,
                [Thread(t.name, -L - t.back, -L - t.front, t.surface, t.root, t.pitch, t.starts, t.left_hand,
                        t.internal, t.angle, t.length) for t in p.threads])


@dataclass
class Options:
    material: str
    stock_radius: float
    stock_bore: float = 0.0  # radius of a tube
    face_allowance: float = 1.0
    back_allowance: float = 1.0
    back: str = "auto"  # part_off, second_setup, as_supplied
    max_rpm: float = 3000
    min_rpm: float = 0
    max_feed: float = 0  # mm/min, limits the speed for threads
    depth: Optional[float] = None
    ra: Optional[float] = None  # surface roughness wanted, um
    drill_material: str = "hss"
    thread_passes: Optional[int] = None


@dataclass
class Setup:
    name: str
    operations: List[Operation]
    length: float  # of the part
    reach: float  # z the tools go to (negative)
    outside: float  # the same for those outside: the jaws must be behind it
    covers: float  # the outside is finished from z 0 down to here
    bore_covers: float
    face: float  # stock in front of z 0
    zero: str
    hold: str
    parted: bool = False
    threads: List[Thread] = field(default_factory=list)


@dataclass
class Plan:
    setups: List[Setup]
    warnings: List[str]
    back: str


BACKS = ("auto", "part_off", "second_setup", "as_supplied")


def thread_depths(depth: float, pitch: float, passes: Optional[int] = None) -> List[float]:
    """Depths of a thread's passes: each takes the same area of chip, the last ones finish."""
    n = passes or (4 if pitch < 0.9 else max(5, int(round(1 + 3.6 * pitch))))
    rough = max(depth - THREAD_FINISH, depth * 0.8)
    return [rough * math.sqrt((i + 1) / float(n)) for i in range(n)] + [depth, depth]


def flank(angle: float) -> float:
    """How far a thread's passes move along z per mm of depth: in along one flank, a degree inside it."""
    return math.tan(math.radians(angle / 2.0 - 1.0))


def run_in(lead: float, rpm: float) -> float:
    """How far in front of a thread the tool must start for the slide to have reached its speed."""
    return max(2 * lead, 3.6 * lead * rpm / 1800.0 + 1.0)


class _Planner:
    def __init__(self, part: Part, opts: Options, turret: Turret):
        self.part, self.o, self.turret = part, opts, turret
        if opts.material not in DATA:
            raise PlanError("there are no turning speeds for %s; use one of %s" % (opts.material, ", ".join(DATA)))
        self.c = DATA[opts.material]
        self.warnings: List[str] = []
        self.ops: List[Operation] = []
        self.reach = self.outside_reach = 0.0

    # -- small helpers --------------------------------------------------

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def rpm(self, speed: float, radius: float, most: float = math.inf) -> int:
        n = speed * 1000.0 / (2 * math.pi * max(radius, 0.5))
        n = min(n, self.o.max_rpm, most)
        if n < self.o.min_rpm:
            n = self.o.min_rpm
        return int(round(n / 10.0) * 10) if n >= 100 else int(round(n))

    def finish_feed(self, nose: float) -> float:
        if not self.o.ra:
            return self.c.finish_feed
        # a round nose leaves ridges: Ra = f^2 / (32 r)
        return min(0.9 * self.c.rough_feed, math.floor(math.sqrt(32 * nose * self.o.ra / 1000.0) * 1000) / 1000.0)

    def add(self, label: str, tool: Tool, speed: Speed, commands: List[Cmd], note: str = "") -> None:
        self.ops.append(Operation(label, tool, speed, commands, tool.internal or tool.kind == "drill", note))
        for _, q in commands:
            ends = [e.z for e in q["contour"].elems] if "contour" in q else []
            ends += [q[k] for k in ("z", "z1") if k in q]
            self.reach = min([self.reach] + ends)
            if tool.kind != "drill" and not tool.internal:  # what goes down the bore may reach in between the jaws
                self.outside_reach = min([self.outside_reach] + ends)

    # -- operations -----------------------------------------------------

    def face(self, allowance: float, inner: float) -> None:
        """Take ``allowance`` off the end, from outside the stock to past the middle or into the bore."""
        if allowance <= TOL:
            return
        t = self.turret.turning("rough turning")
        top = self.o.stock_radius + CLEAR
        end = (inner if inner > TOL else 0.0) - t.nose - 0.1  # the nose past the edge, or past the middle
        n = int(math.ceil(allowance / FACE_DEPTH - 1e-6))
        cmds: List[Cmd] = []
        for i in range(n):
            z = allowance * (n - 1 - i) / n
            cmds += [("rapid", {"z": z, "u": top}), ("feed", {"z": z, "u": end, "f": 0.6 * self.c.rough_feed}),
                     ("rapid", {"z": z + 1.0}), ("rapid", {"u": top})]
        self.add("Face", t, Speed(css=self.c.rough), cmds)

    def finishing_contour(self, h: Contour, tool: Tool, where: str) -> Contour:
        c, larger, short = for_nose(h, tool.nose)
        if larger:
            self.warn("%s: %d inside corner%s R%s come%s out with the finishing tool's nose radius R%s; use a tool with a "
                      "smaller nose" % (where, len(larger), "s" if len(larger) > 1 else "", _n(min(larger)),
                                        "" if len(larger) > 1 else "s", _n(tool.nose)))
        if short:
            self.warn("%s: an edge is shorter than the finishing tool's nose radius R%s, where some controls stop with a "
                      "compensation alarm: use a smaller nose, or leave that edge to be broken by hand" % (where, _n(tool.nose)))
        return c

    def outside(self, h: Contour, end: float) -> List[Operation]:
        """Rough the rising contour ``h``, run on to z ``end``, and return its finishing."""
        top = self.o.stock_radius
        c = clip(h, top)
        if not c.elems and c.start[1] >= top - TOL:
            return []
        if c.end[1] < top - TOL:
            c.line(min(end, c.end[0]), c.end[1])
        out = top + CLEAR / 2
        leave(c, top, out)
        rough, fine = self.turret.turning("rough turning"), self.turret.turning("finish turning")
        begin: List[Cmd] = [("rapid", {"z": START, "u": top + CLEAR})]
        if top - c.start[1] - ROUGH_U > 0.05:
            depth = even_depth(out - c.start[1] - ROUGH_U, self.o.depth or self.c.depth)
            self.add("Rough the outside", rough, Speed(css=self.c.rough), begin + [
                ("rough", {"contour": c, "from": out, "depth": depth, "f": self.c.rough_feed,
                           "finish": self.finish_feed(fine.nose)}), ("rapid", {"u": top + CLEAR})])
        c = self.finishing_contour(c, fine, "outside")
        if self.ops and self.ops[-1].label == "Rough the outside":
            self.ops[-1].commands[1][1]["contour"] = c  # a canned cycle finishes along the lines it roughed
        before, self.ops = self.ops, []
        self.add("Finish the outside", fine, Speed(css=self.c.finish), begin + [
            ("finish", {"contour": c, "from": out, "f": self.finish_feed(fine.nose)}), ("rapid", {"u": top + CLEAR})])
        after, self.ops = self.ops, before
        return after

    def grooves(self, valleys: Sequence[Valley], internal: bool) -> None:
        where = "internal groove" if internal else "groove"
        kind = "internal grooving" if internal else "grooving"
        for v in valleys:
            width, depth = v.front - v.back, v.level - v.floor
            at = "%s at Z%s to Z%s, D%s" % (where, _n(v.front), _n(v.back), _n(2 * abs(v.floor)))
            if v.slope is not None:  # on up the slope, where the turning tool's nose left its radius in the corner
                end = v.contour.end
                full = math.hypot(v.slope.z - end[0], v.slope.u - end[1])
                part = [q for q in along(end, v.slope, 0.05)][:int(round(1.0 / (full / math.ceil(full / 0.05))))] \
                    if v.slope.centre else [(end[0] + (v.slope.z - end[0]) * min(1.0, 1.0 / full),
                                             end[1] + (v.slope.u - end[1]) * min(1.0, 1.0 / full))]
                v = Valley(Contour(v.contour.start, v.contour.elems + [Elem(*q) for q in part]), v.level)
            hole = 2 * abs(max(v.level, v.contour.end[1])) if internal else math.inf
            t = self.turret.blade(kind, width, depth, hole)
            if t is None:
                self.warn("%s: not cut: no tool %s mm wide or less reaches %s mm deep%s" % (
                    at, _n(width), _n(depth), " in this bore" if internal else ""))
                continue
            rest = groove_rest(v, t.width, t.nose)
            if rest:  # a narrower tool may get into every step of it
                for w in self.turret.widths(kind, t.width, depth):
                    if width <= 6 * w and not groove_rest(v, w, min(0.2, w / 10)):
                        t = self.turret.blade(kind, w, depth, hole) or t
                        break
                rest = groove_rest(v, t.width, t.nose)
            if rest:
                self.warn("%s: a flat tool %s mm wide cannot follow its shape and leaves up to %s mm: finish it with a round or "
                          "profiling tool" % (at, _n(t.width), _n(math.ceil(rest * 10) / 10)))
            if t.nose > TOL and any(e.centre is None and abs(e.z - p[0]) < TOL for p, e in v.contour.pairs()):
                sharp = min((arc_angles(p, e)[0] for p, e in v.contour.pairs() if e.centre), default=0.0)
                if sharp < t.nose - TOL and not any(w.startswith("the corners of the groove") for w in self.warnings):
                    self.warn("the corners of the grooves get the grooving tool's radius R%s" % _n(t.nose))
            if width > 6 * t.width:
                self.warn("%s: %s mm wide, cut in many plunges with a %s mm tool; a profiling tool would be faster"
                          % (at, _n(width), _n(t.width)))
            rpm = self.rpm(self.c.rough * GROOVE_SPEED, max(abs(v.level), abs(v.floor)))
            room = max(0.3, min(1.0, hole - t.min_bore))  # an internal tool's shank may just fit the hole
            clear = max(v.level, v.contour.end[1]) + room
            start: List[Cmd] = ([("rapid", {"z": START, "u": clear})] if internal
                                else [("rapid", {"z": v.back + (0.2 if v.shoulder else 0.0),
                                                "u": self.o.stock_radius + CLEAR})])
            cmds = start + groove_path(v, t.width, t.nose, GROOVE_FEED, clear, round(max(0.1, 75.0 / rpm), 2))
            cmds += ([("rapid", {"z": START})] if internal else [("rapid", {"u": self.o.stock_radius + CLEAR})])
            self.add("Cut the " + at, t, Speed(rpm=rpm), cmds)

    def holes(self, bore: Contour, through: bool, have: float, deep: float) -> List[Valley]:
        """Drill and bore ``bore`` (r, from this end) from the hole of radius ``have`` that is there. Returns
        the valleys: internal grooves, and an open one for what only the other end reaches."""
        c, recesses = without_face_recesses(flipped(bore))
        for z, a, b in recesses:
            self.warn("a recess behind the bore's step at Z%s is not cut" % _n(z))
        h, valleys = hull(c)
        # a blind bore's floor is a face to the axis or the drill's cone: neither is a wall to bore
        floor = None
        elems = h.elems
        if not through:
            while elems and elems[-1].u > -TOL:
                floor = elems.pop()
        if not elems and h.start[1] > -TOL:
            return valleys
        smallest = -max([h.start[1]] + [e.u for e in elems])
        bottom = h.end[0]
        if through:
            deepest = h.end[0]
        elif floor is not None and abs(floor.z - bottom) > TOL:
            deepest = floor.z
        else:
            deepest = bottom
        if have < smallest - TOL:
            bar = self.turret.boring(2 * smallest - 0.5)
            plain = len(elems) == 1 and abs(elems[0].u - h.start[1]) < TOL
            if bar is None or 2 * smallest - 0.5 < bar.min_bore:
                bar = None
            if bar is None:  # too small to bore: the drill makes the size
                d = self.turret.drill(2 * smallest, 2 * smallest)
                self.warn("the D%s hole is drilled to size: ream or bore it if it needs a tolerance" % _n(2 * smallest))
            else:
                d = self.turret.drill(None, 2 * smallest - 1.0, bar.min_bore)
                if d is None:
                    raise PlanError("no drill between D%s and D%s for the bore D%s" % (
                        _n(bar.min_bore), _n(2 * smallest - 1), _n(2 * smallest)))
            point = DRILL_POINT * d.diameter
            if have * 2 < d.diameter - TOL:
                flat = not through and deepest >= bottom - TOL
                tip = deep - point if through else deepest
                if not flat:
                    if floor is not None and floor.centre is None and abs((bottom - deepest) - DRILL_POINT * 2 * smallest) > 0.05 * smallest:
                        self.warn("the bottom of the D%s bore is left as the D%s drill's point makes it" % (
                            _n(2 * smallest), _n(d.diameter)))
                else:
                    self.warn("the flat bottom of the D%s bore keeps the drill's cone, up to %s mm high in the middle: "
                              "finish it with a flat-bottomed drill if it matters" % (_n(2 * smallest), _n(point)))
                sp = feeds.drill(self.o.material, d.diameter, self.o.drill_material, self.o.max_rpm, self.o.min_rpm)
                per_rev = sp.feed / max(sp.rpm, 1)
                z = max(tip, -max(3 * d.diameter, 5.0))
                cmds: List[Cmd] = [("rapid", {"z": 5.0, "u": 0.0}), ("rapid", {"z": START}),
                                   ("feed", {"z": z, "u": 0.0, "f": per_rev})]
                while z > tip + TOL:  # out of the hole for the chips, and on
                    cmds += [("rapid", {"z": 5.0}), ("rapid", {"z": z + 0.5})]
                    z = max(tip, z - max(1.5 * d.diameter, 3.0))
                    cmds.append(("feed", {"z": z, "u": 0.0, "f": per_rev}))
                cmds.append(("rapid", {"z": 5.0}))
                self.add("Drill D%s to Z%s" % (_n(d.diameter), _n(tip)), d, Speed(rpm=sp.rpm), cmds)
                have = d.diameter / 2
                if d.diameter > 25:
                    self.warn("a %s mm drill needs a lot of torque: drill a smaller hole first if the spindle stalls"
                              % _n(d.diameter))
            if bar is None and plain:
                return valleys
        else:
            bar = None
        work = clip(h, -have)
        if not work.elems or work.start[1] >= -have - TOL:
            return valleys
        bar = bar or self.turret.boring(2 * have)
        if bar is None:
            self.warn("the bore D%s is not cut: no boring bar enters a D%s hole" % (_n(-2 * h.start[1]), _n(2 * have)))
            return valleys
        if bar.bar and -work.end[0] > 4 * bar.bar:
            self.warn("the boring bar D%s reaches %s mm in, more than 4 times its diameter: it may chatter; use a "
                      "carbide bar or lighter cuts" % (_n(bar.bar), _n(-work.end[0])))
        if through and work.end[1] < -have - TOL:
            work.line(deep, work.end[1])
        out = -have + min(0.5, have / 4)
        leave(work, -have, out)
        css = Speed(css=self.c.rough * BORE_SPEED)
        begin: List[Cmd] = [("rapid", {"z": START, "u": out})]
        fine = self.finishing_contour(work, bar, "bore")
        if -have - work.start[1] - ROUGH_U > 0.05:
            depth = even_depth(out - work.start[1] - ROUGH_U, min(self.o.depth or self.c.depth, 1.5))
            self.add("Rough the bore", bar, css, begin + [
                ("rough", {"contour": fine, "from": out, "depth": depth, "f": 0.6 * self.c.rough_feed,
                           "finish": self.finish_feed(bar.nose)})])
        self.add("Finish the bore", bar, css, begin + [
            ("finish", {"contour": fine, "from": out, "f": self.finish_feed(bar.nose)}), ("rapid", {"z": 5.0})])
        return valleys

    def thread(self, t: Thread, valleys: Sequence[Valley], free_from: float) -> bool:
        """Cut one thread from this end; ``free_from`` is where nothing is in the way in front of it (z)."""
        sign = -1.0 if t.internal else 1.0
        surface, root = sign * t.surface, sign * t.root
        depth = surface - root
        tool = self.turret.threading(t.pitch, t.internal, 2 * t.surface if t.internal else math.inf)
        if t.left_hand:
            self.warn("thread %s is left-hand: not cut; it needs the spindle turning the other way and the tool set for it"
                      % t.name)
            return False
        if tool is None:
            self.warn("thread %s: not cut: no threading bar enters a D%s hole; tap it" % (t.name, _n(2 * t.surface)))
            return False
        lead = t.pitch * t.starts
        most = min(THREAD_RPM, self.o.max_feed / lead if self.o.max_feed else math.inf)
        rpm = self.rpm(self.c.rough * THREAD_SPEED, t.surface, most)
        room = free_from - t.front
        need = run_in(lead, rpm)
        if room < need:
            if room < 2 * lead:
                self.warn("thread %s: not cut: the tool needs %s mm in front of it to get up to speed and has %s"
                          % (t.name, _n(need), _n(max(0.0, room))))
                return False
            rpm = min(rpm, max(50, int((room - 1.0) * 1800.0 / (3.6 * lead) // 10 * 10)))
            need = min(room, run_in(lead, rpm))
        z0 = t.front + math.ceil(need)
        relief = next((v for v in valleys if abs(v.front - t.back) < 0.6 * t.pitch and v.floor <= root + TOL), None)
        pull = 0.0
        if relief is not None:
            z1 = (relief.front + relief.back) / 2
            if relief.front - relief.back < 2 * t.pitch:
                self.warn("thread %s runs out in a groove %s mm wide, less than twice its pitch: check that the insert "
                          "clears its far wall" % (t.name, _n(relief.front - relief.back)))
        else:
            z1 = t.front - t.length if t.length else t.back
            if t.back > -self.part.length + TOL or not t.internal:
                pull = lead
                # the insert reaches past its point: keep it off a shoulder
                z1 = max(z1, t.back + lead + (0.6 * t.pitch + 0.3 if self._shoulder(t) else 0.0))
                self.warn("thread %s has no groove to run out in: full thread ends at Z%s and fades out over %s mm more"
                          % (t.name, _n(z1), _n(lead)))
            else:
                z1 -= lead
        depths = thread_depths(depth, t.pitch, self.o.thread_passes)
        out = surface + max(1.0, min(2.0, 0.25 * t.surface if t.internal else 2.0))
        begin: List[Cmd] = [("rapid", {"z": z0 + flank(t.angle) * depth, "u": out if t.internal else self.o.stock_radius + CLEAR})]
        cmds = begin + ([] if t.internal else [("rapid", {"u": out})])
        for k in range(t.starts):
            cmds.append(("thread", {"z0": z0 + k * t.pitch, "z1": z1, "u": out, "surface": surface, "root": root, "lead": lead,
                                    "depths": depths, "pull": pull, "angle": t.angle}))
        cmds.append(("rapid", {"z": START}) if t.internal else ("rapid", {"u": self.o.stock_radius + CLEAR}))
        self.add("Thread %s" % t.name, tool, Speed(rpm=rpm), cmds,
                 "needs a %s insert, %d degrees" % ("partial or full profile", t.angle))
        return True

    def _shoulder(self, t: Thread) -> bool:
        """Whether the material stands higher than the thread right behind it."""
        sign = -1.0 if t.internal else 1.0
        c = self.part.bore if t.internal else self.part.outer
        return any(abs(a[0] - t.back) < 0.05 and max(a[1], e.u) > sign * t.surface + 0.05
                   for a, e in (flipped(c) if t.internal else c).pairs()) if c is not None else False

    def part_off(self, outer: float, inner: float, side: Optional[Valley]) -> None:
        """Cut the part off at its length; first the chamfer on its back edge (``side``)."""
        L = self.part.length
        depth = outer - inner
        t = self.turret.blade("parting", math.inf, depth + (0.5 if inner > TOL else 0.2))
        if t is None:
            raise PlanError("no parting tool reaches %s mm deep (bar D%s): choose back: second_setup or as_supplied, or give "
                            "the blade you have in tools" % (_n(depth), _n(2 * self.o.stock_radius)))
        rpm = self.rpm(self.c.rough * GROOVE_SPEED, outer)
        z, top = -L - t.width, self.o.stock_radius + CLEAR
        cmds: List[Cmd] = [("rapid", {"z": z, "u": top}), ("rapid", {"u": outer + 0.5})]
        u = outer
        if side is not None:
            u = side.contour.end[1]
            slot = Contour(side.contour.start, list(side.contour.elems)).line(z, u)
            cmds += [("feed", {"z": z, "u": u, "f": PART_FEED}), ("rapid", {"u": outer + 0.5})]
            limit = groove_limit(slot, t.width, t.nose)
            cmds += [("rapid", {"z": limit[0][0]})]
            cmds += [("feed", {"z": a, "u": b, "f": GROOVE_FEED}) for a, b in limit]
        end = inner - t.nose - 0.3 if inner > TOL else -t.nose
        cmds.append(("m", {"which": "catcher_out"}))
        slow = max(end, inner, 3.0) if u > 3.5 and inner < 3.0 else end
        if slow > end + TOL:
            cmds.append(("feed", {"z": z, "u": slow, "f": PART_FEED}))
        cmds += [("feed", {"z": z, "u": end, "f": PART_FEED / 2 if slow > end + TOL else PART_FEED}),
                 ("rapid", {"u": top}), ("m", {"which": "catcher_in"})]
        self.add("Part off at Z%s" % _n(-L), t, Speed(rpm=rpm), cmds)


def open_side(part: Part) -> Optional[Valley]:
    """The side of the outside that faces the chuck, if the part has one."""
    c, _ = without_face_recesses(part.outer)
    _, valleys = hull(c)
    return valleys[-1] if valleys and valleys[-1].open else None


def _small_side(v: Optional[Valley]) -> bool:
    """Whether a side that faces the chuck is an edge the parting tool can chamfer."""
    return v is None or (v.front - v.back <= 4.0 and v.level - v.floor <= 4.0
                         and all(e.u <= p[1] + TOL for p, e in v.contour.pairs()))


def best_end(part: Part) -> bool:
    """Whether the part is better started from its other end: the end that leaves least for a second setup."""
    def rest(p: Part) -> float:
        v = open_side(p)
        area = (v.front - v.back) * max(v.level - v.floor, 0.1) if v else 0.0
        if p.bore is not None and p.through:
            _, inside = hull(without_face_recesses(flipped(p.bore))[0])
            if inside and inside[-1].open:
                area += (inside[-1].front - inside[-1].back) * max(inside[-1].level - inside[-1].floor, 0.1)
        if p.back_bore is not None:
            area += p.length * 10
        return area

    return rest(turned_round(part)) < rest(part) - 1e-3


def _hole_radius(ops: Sequence[Operation], have: float) -> float:
    """The smallest radius of the hole after these operations."""
    return max([have] + [o.tool.diameter / 2 for o in ops if o.tool.kind == "drill"])


def plan(part: Part, opts: Options, turret: Turret) -> Plan:
    """The setups that turn the part out of its stock."""
    if opts.back not in BACKS:
        raise PlanError("back is one of %s" % ", ".join(BACKS))
    top = max([part.outer.start[1]] + [max(u for _, u in along(p, e)) for p, e in part.outer.pairs()])
    R = opts.stock_radius
    if top > R + TOL:
        raise PlanError("the part is D%s, larger than the D%s stock" % (_n(2 * top), _n(2 * R)))
    if opts.stock_bore and part.bore is None:
        raise PlanError("the stock is a tube and the part is solid")
    if opts.stock_bore and not part.through:
        raise PlanError("the stock is a tube, and the part's bore does not go through")
    if opts.stock_bore:
        narrow = min([part.bore.start[1]] + [e.u for e in part.bore.elems])  # type: ignore[union-attr]
        if opts.stock_bore > narrow + TOL:
            raise PlanError("the tube's bore D%s is larger than the part's D%s" % (_n(2 * opts.stock_bore), _n(2 * narrow)))
    side = open_side(part)
    bore_back = part.back_bore is not None
    if part.bore is not None and part.through:
        _, inside = hull(without_face_recesses(flipped(part.bore))[0])
        bore_back = bool(inside) and inside[-1].open and inside[-1].floor < -opts.stock_bore - TOL
    back = opts.back
    if back == "auto":
        back = "part_off" if _small_side(side) and not bore_back else "second_setup"
        if back == "part_off":
            inner = part.bore.end[1] if part.bore is not None and part.through else 0.0
            need = min(R, top) - inner + 0.5
            probe = Turret()
            probe.own, probe.given = list(turret.own), turret.given
            if probe.blade("parting", math.inf, need) is None:
                back = "second_setup"
    p = _Planner(part, opts, turret)
    setups = [_one_side(p, back, side)]
    if back == "second_setup":
        q = _Planner(turned_round(part), opts, turret)
        q.warnings = p.warnings
        done = [t.name for t in setups[0].threads]
        setups.append(_other_side(q, p, setups[0], done))
    elif back == "part_off" and not _small_side(side):
        p.warn("the side that faces the chuck is cut with the parting tool, which leaves steps in it: back: second_setup turns it")
    if bore_back and back != "second_setup":
        p.warn("the bore is wider at the back: that is not cut; use back: second_setup")
    return Plan(setups, p.warnings, back)


def _outer_hull(p: _Planner) -> Tuple[Contour, List[Valley]]:
    c, recesses = without_face_recesses(p.part.outer)
    for z, a, b in recesses:
        p.warn("the recess in the face at Z%s, D%s to D%s, is not cut: it needs a face grooving tool" % (
            _n(z), _n(2 * a), _n(2 * b)))
    return hull(c)


def _threads(p: _Planner, outer_valleys: Sequence[Valley], inner_valleys: Sequence[Valley], covers: float,
             bore_covers: float, skip: Sequence[str] = ()) -> List[Thread]:
    done = []
    for t in p.part.threads:
        if t.name in skip or t.back < (bore_covers if t.internal else covers) - TOL:
            continue
        sign = -1.0 if t.internal else 1.0
        c = p.part.bore if t.internal else p.part.outer
        assert c is not None
        free = math.inf
        for a, e in (flipped(c) if t.internal else c).pairs():  # what stands higher than the root in front of the thread
            if max(a[1], e.u) > sign * t.surface + TOL and a[0] > t.front + TOL:
                free = max(e.z, t.front)
        if p.thread(t, inner_valleys if t.internal else outer_valleys, free):
            done.append(t)
    return done


def _one_side(p: _Planner, back: str, side: Optional[Valley]) -> Setup:
    """The first setup: everything reached from the front, and the parting off."""
    o, part, L = p.o, p.part, p.part.length
    R = o.stock_radius
    h, valleys = _outer_hull(p)
    closed = [v for v in valleys if not v.open and v.level > -math.inf]
    level = h.end[1]
    blade = None
    inner = part.bore.end[1] if part.bore is not None and part.through else 0.0
    if back == "part_off":
        blade = p.turret.blade("parting", math.inf, level - inner + 0.5)
        end = -L - (blade.width if blade else 3.0) - OVERTRAVEL
    elif back == "second_setup":
        # as far as the largest diameter goes, and a little past its edge
        end = (side.front if side is not None else -L) - OVERTRAVEL
        h = _until(h, side.front if side is not None else -L)
        if side is None:
            p.warn("nothing of the outside is left for the second setup but the back face: part off instead if "
                   "its surface may come from the parting tool")
    else:
        end = -L
        if level < R - TOL:
            raise PlanError("the outside is turned over its whole length, so nothing of it is left to hold with back: "
                            "as_supplied; use part_off or second_setup")
        if side is not None:
            p.warn("the side that faces the chuck, from Z%s, is not cut: use back: second_setup" % _n(side.front))
    p.face(o.face_allowance, o.stock_bore)
    finishing = p.outside(h, end)
    inner_valleys: List[Valley] = []
    bore_covers = 0.0
    if part.bore is not None:
        deep = end if back == "part_off" else -L - (o.back_allowance if back == "second_setup" else 0) - OVERTRAVEL
        inner_valleys = p.holes(part.bore, part.through, o.stock_bore, deep)
        bore_covers = (inner_valleys[-1].front if inner_valleys and inner_valleys[-1].open else -L) if part.through \
            else _walls_end(part.bore)
        p.grooves([v for v in inner_valleys if not v.open], True)
    p.ops += finishing
    covers = side.front if side is not None and (back != "part_off") else -L
    p.grooves([v for v in closed if v.back >= covers - TOL], False)
    done = _threads(p, closed, inner_valleys, covers, bore_covers)
    if back == "part_off":
        p.part_off(level, inner, side)
    if back != "second_setup":
        for t in part.threads:
            if t not in done and not any(t.name in w for w in p.warnings):
                p.warn("thread %s is not cut from this end" % t.name)
    out = o.face_allowance - p.outside_reach + 5
    if out > 4 * 2 * R:
        p.warn("the bar sticks out %s mm, more than 4 times its diameter: it will bend and chatter; hold its end with a "
               "tailstock or steady rest, which the program does not know about" % _n(math.ceil(out)))
    if back != "part_off":
        _check_grip(p, L + (o.back_allowance if back == "second_setup" else 0.0) + p.outside_reach)
    hold = "the bar D%s, sticking out at least %s mm" % (_n(2 * R), _n(math.ceil(out)))
    return Setup("front", p.ops, L, p.reach, p.outside_reach, covers, bore_covers, o.face_allowance, "the finished front face", hold,
                 back == "part_off", done)


def _walls_end(bore: Contour) -> float:
    """Where a blind bore's walls end and its floor, or the cone a drill leaves, begins."""
    return next((a[0] for a, e in bore.pairs() if e.u < TOL), bore.end[0])


def _until(h: Contour, z: float) -> Contour:
    """A contour down to ``z``."""
    out = Contour(h.start)
    for p, e in h.pairs():
        if e.z < z - EPS:
            if p[0] > z + EPS:
                out.elems.append(Elem(z, _u_at(p, e, z), e.centre, e.cw))
            break
        out.elems.append(e)
    return out


def _other_side(p: _Planner, first: _Planner, one: Setup, done: Sequence[str]) -> Setup:
    """The second setup: the part turned end for end, from its back face to where the first one ended."""
    o, part, L = p.o, p.part, p.part.length
    h, valleys = _outer_hull(p)
    limit = -L - one.covers  # where the first setup's outside starts, seen from here
    peak = h.end[1]
    # up to the largest diameter, which the first setup turned
    z = next((e.z for a, e in h.pairs() if e.u >= peak - TOL), 0.0) if h.start[1] < peak - TOL else 0.0
    h = _until(h, max(z, limit))
    hole = _hole_radius(first.ops, o.stock_bore) if part.through else 0.0
    p.face(o.back_allowance, hole)
    finishing: List[Operation] = []
    if h.elems:
        finishing = p.outside(h, limit)
    inner_valleys: List[Valley] = []
    bore_covers = 0.0
    if part.bore is not None:
        other = -L - one.bore_covers
        if part.through:
            bored = flipped(part.bore)
            b, inner_valleys = hull(without_face_recesses(bored)[0])
            b = _until(b, other)
            if other < -TOL and b.elems:
                inner_valleys = [v for v in inner_valleys if v.back >= other - TOL and not v.open]
                narrow = -max([bored.start[1]] + [e.u for e in bored.elems])
                p.holes(flipped(b), True, max(hole, narrow if one.bore_covers > -L + TOL else 0.0), other)
            else:
                inner_valleys = []
            bore_covers = other
        else:
            inner_valleys = p.holes(part.bore, False, 0.0, -L)
            bore_covers = _walls_end(part.bore)
        p.grooves([v for v in inner_valleys if not v.open], True)
    p.ops += finishing
    p.grooves([v for v in valleys if not v.open and v.back >= limit - TOL], False)
    threads = _threads(p, valleys, inner_valleys, limit, bore_covers, done)
    for t in part.threads:
        if t.name not in done and t not in threads and not any(t.name in w for w in p.warnings):
            p.warn("thread %s is not cut from either end" % t.name)
    _check_grip(p, L + p.outside_reach)
    grip = _grip(p.part, limit)
    return Setup("back", p.ops, L, p.reach, p.outside_reach, limit, bore_covers, o.back_allowance, "the finished back face",
                 "the part turned end for end, %s" % grip)


def _check_grip(p: _Planner, left: float) -> None:
    if left < 10.0:
        p.warn("only %s mm of the work is left behind the tools for the chuck's jaws: start from a longer bar and part off"
               % _n(max(0.0, left)))


def _grip(part: Part, limit: float) -> str:
    """Where to hold the part in the second setup: its largest finished cylinder beyond ``limit``."""
    best: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    for a, e in part.outer.pairs():
        if not e.centre and abs(e.u - a[1]) < TOL and min(a[0], limit) - e.z > 5.0 and not any(
                not t.internal and t.back < a[0] - TOL and t.front > e.z + TOL for t in part.threads):
            best = max(best, (min(a[0], limit) - e.z, e.u, a[0]), key=lambda b: min(b[0], 30.0) * b[1])
    if not best[0]:
        return "in soft jaws bored to it (no cylinder longer than 5 mm is free to grip)"
    return "in soft jaws on the finished D%s" % _n(2 * best[1])
