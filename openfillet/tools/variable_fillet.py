"""Fillets whose radius changes along the edge: ``variable_fillet``.

What FreeCAD can do (the same in 1.0 and 26.3): ``PartDesign::Fillet`` has one radius for all its edges;
``Part::Fillet`` takes a start and an end radius for each edge, and where tangent edges follow each other
it takes the radius at each joint. So the tool makes a ``Part::Fillet``, also of a Body, and for radii at
points between it first divides the edge there with ordinary Part objects (two halves of the solid, cut by
a plane across the edge and fused again without removing the seam); a ``Part::Refine`` removes the seams
from the result.

FreeCAD calls a fillet valid that is larger than the face beside it (the face opposite just cuts it off), so
its status is not enough. The result is measured: planes across the edge cut the new faces in arcs, whose
radius must be the one asked for and whose ends must run smoothly into the faces beside the edge. When a
fillet doesn't fit, the largest radius that does is searched with FreeCAD itself.

The helpers at the top are plain Python, tested without FreeCAD.
"""

from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

from .fc import FreeCADContext, add_to_frame, element_index, feature_frame, parse_subelements, r, rv
from .registry import ToolError, ToolRegistry, array, string, vec3

LABEL = "Variable fillet "
MAX_POINTS = 12  # radii along one path
RECORD = "CopilotVariableFillet"  # property with the path of each entry of Edges, to change the radii later
SEARCH_SECONDS = 20.0  # for the largest radius that fits
NEAR_END = (0.001, 0.01, 0.03, 0.05, 0.1)  # where to measure an end: right at it, a slanted face cuts the fillet off


# --------------------------------------------------------------------------------------------
# plain Python
# --------------------------------------------------------------------------------------------
def check_radii(radii: Sequence[float], positions: Optional[Sequence[float]], closed: bool = False
                ) -> Tuple[List[float], List[float]]:
    """(radii, positions from 0 to 1) of a path, positions evenly spaced unless given."""
    out = [float(x) for x in radii]
    if len(out) < 2:
        raise ToolError("give at least two radii: at the start and at the end of the edge (one radius: use fillet)")
    if len(out) > MAX_POINTS:
        raise ToolError("at most %d radii along an edge" % MAX_POINTS)
    if min(out) <= 0:
        raise ToolError("every radius must be larger than 0; for a fillet that runs out, end it with a small "
                        "radius such as 0.1")
    if positions is None:
        where = [i / (len(out) - 1.0) for i in range(len(out))]
    else:
        where = [float(x) for x in positions]
        if len(where) == len(out) - 2:  # only the points between were given
            where = [0.0] + where + [1.0]
        if len(where) != len(out) or abs(where[0]) > 1e-9 or abs(where[-1] - 1) > 1e-9:
            raise ToolError("positions are the fractions of the length (0 to 1) of the %d radii between the first "
                            "and the last" % (len(out) - 2))
        if any(b - a < 0.01 for a, b in zip(where, where[1:])):
            raise ToolError("positions must increase from 0 to 1, at least 0.01 apart")
    if closed and abs(out[0] - out[-1]) > 1e-9:
        raise ToolError("the edge is a closed loop, so the last radius must equal the first; put the other radii "
                        "between them, e.g. [2, 5, 2]")
    return out, where


def radius_at(radii: Sequence[float], positions: Sequence[float], s: float) -> float:
    """The radius at fraction ``s`` of the path, in a straight line between the given ones."""
    for i in range(len(positions) - 1):
        if s <= positions[i + 1] + 1e-12:
            t = (s - positions[i]) / (positions[i + 1] - positions[i])
            return radii[i] + (radii[i + 1] - radii[i]) * min(max(t, 0.0), 1.0)
    return radii[-1]


def circle_through(a: Sequence[float], b: Sequence[float], c: Sequence[float]
                   ) -> Optional[Tuple[List[float], float]]:
    """Centre and radius of the circle through three points in space; None when they are in a line."""
    u = [b[i] - a[i] for i in range(3)]
    v = [c[i] - a[i] for i in range(3)]
    n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
    uu, vv, nn = sum(x * x for x in u), sum(x * x for x in v), sum(x * x for x in n)
    if nn <= 1e-18 * max(uu * vv, 1e-300):
        return None
    w = [uu * v[i] - vv * u[i] for i in range(3)]
    # centre = a + (w x n) / (2 |n|^2)
    off = [(w[1] * n[2] - w[2] * n[1]), (w[2] * n[0] - w[0] * n[2]), (w[0] * n[1] - w[1] * n[0])]
    off = [x / (2 * nn) for x in off]
    return [a[i] + off[i] for i in range(3)], math.sqrt(sum(x * x for x in off))


def search_largest(works, low: float, high: float, seconds: float = SEARCH_SECONDS, clock=time.monotonic
                   ) -> Optional[float]:
    """The largest radius in (0, high) for which ``works`` holds, within 0.5 %, rounded down; None when
    none was found in time. ``works(high)`` is known to be False; ``low`` is where to start looking."""
    end = clock() + seconds
    good, bad = None, high
    x = low
    while clock() < end:
        if works(x):
            good = x
            break
        bad = x
        x /= 4.0
        if x < high * 1e-3:
            return None
    if good is None:
        return None
    while bad - good > 0.005 * good and clock() < end:
        x = 0.5 * (good + bad)
        if works(x):
            good = x
        else:
            bad = x
    digits = max(0, 2 - int(math.floor(math.log10(good))))
    down = math.floor(good * 10 ** digits + 1e-9) / 10 ** digits
    return down if down > 0 else good


# --------------------------------------------------------------------------------------------
# edges and paths
# --------------------------------------------------------------------------------------------
class Step(NamedTuple):
    """An edge as a path runs over it."""
    index: int  # of the edge in its shape, from 1
    reverse: bool  # the path runs from the edge's last parameter to its first
    length: float


class Path(NamedTuple):
    steps: List[Step]
    closed: bool

    @property
    def length(self) -> float:
        return sum(s.length for s in self.steps)


def _ends(edge):
    return edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)


def _at(edge, step: Step, s: float):
    """(point, unit tangent along the path) at the fraction ``s`` of the step's length."""
    f = 1.0 - s if step.reverse else s
    if f <= 0.0:
        p = edge.FirstParameter
    elif f >= 1.0:
        p = edge.LastParameter
    else:
        p = edge.getParameterByLength(edge.Length * f)
    t = edge.tangentAt(p)
    return edge.valueAt(p), (t * -1.0 if step.reverse else t)


def _tangent_at(a, b, point, tol: float) -> bool:
    """Whether two edges meet smoothly at ``point``."""
    dirs = []
    for e in (a, b):
        first, last = _ends(e)
        p = e.FirstParameter if (first - point).Length <= (last - point).Length else e.LastParameter
        if (e.valueAt(p) - point).Length > tol:
            return False
        dirs.append(e.tangentAt(p).normalize())
    return dirs[0].cross(dirs[1]).Length < 0.02


def paths_of(shape, indices: Sequence[int], start=None) -> List[Path]:
    """The edges joined into paths where they follow each other smoothly; each path starts at the end near
    ``start``, or at its end with the lowest x, then y, then z."""
    edges = shape.Edges
    tol = 1e-5
    left = list(dict.fromkeys(indices))
    out = []
    while left:
        chain = [Step(left[0], False, edges[left[0] - 1].Length)]
        left.pop(0)
        closed = edges[chain[0].index - 1].isClosed()
        for _ in range(0 if closed else 2):  # grow at the end, turn round, grow at the other end
            grown = True
            while grown:
                grown = False
                last = chain[-1]
                e = edges[last.index - 1]
                end = _ends(e)[0 if last.reverse else 1]
                for i in left:
                    c = edges[i - 1]
                    if c.isClosed() or not _tangent_at(e, c, end, tol):
                        continue
                    chain.append(Step(i, (_ends(c)[0] - end).Length > tol, c.Length))
                    left.remove(i)
                    grown = True
                    break
            chain = [Step(s.index, not s.reverse, s.length) for s in reversed(chain)]
        a = _at(edges[chain[0].index - 1], chain[0], 0.0)[0]
        b = _at(edges[chain[-1].index - 1], chain[-1], 1.0)[0]
        closed = closed or (len(chain) > 1 and (a - b).Length < tol)

        def key(p):
            return (round((p - start).Length, 6),) if start is not None else tuple(round(c, 5) + 0.0 for c in p)

        if not closed and key(b) < key(a):
            chain = [Step(s.index, not s.reverse, s.length) for s in reversed(chain)]
        out.append(Path(chain, closed))
    return out


def smooth_neighbours(shape, path: Path) -> List[int]:
    """Edges that go on smoothly from the path's ends but are not in it: FreeCAD rounds them too."""
    edges = shape.Edges
    have = {s.index for s in path.steps}
    out: List[int] = []
    grown = not path.closed
    while grown:
        grown = False
        for k in list(have):
            for p in _ends(edges[k - 1]):
                for i, e in enumerate(edges, 1):
                    if i not in have and not e.isClosed() and _tangent_at(edges[k - 1], e, p, 1e-5):
                        have.add(i)
                        out.append(i)
                        grown = True
    return sorted(out)


def _beside(shape, edge) -> List[Any]:
    """The faces an edge lies between."""
    import Part  # type: ignore

    return list(shape.ancestorsOfType(edge, Part.Face))


def check_edge(shape, index: int) -> None:
    """ToolError for an edge that can't be rounded: between two faces that already meet smoothly, or a seam."""
    edge = shape.Edges[index - 1]
    faces = _beside(shape, edge)
    if edge.Degenerated or len(faces) < 2:
        raise ToolError("Edge%d is a seam of one face, not an edge between two; it can't be rounded" % index)
    p = edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter))
    normals = [f.normalAt(*f.Surface.parameter(p)) for f in faces[:2]]
    if normals[0].cross(normals[1]).Length < 0.01 and normals[0].dot(normals[1]) > 0:
        raise ToolError("the faces beside Edge%d already meet smoothly there; it can't be rounded" % index)


# --------------------------------------------------------------------------------------------
# measuring the result
# --------------------------------------------------------------------------------------------
class Cut(NamedTuple):
    radius: float
    smooth: bool  # the arc runs into the faces beside the edge


def _inside(face):
    """A point of the face, as near its middle as its holes allow."""
    u0, u1, v0, v1 = face.ParameterRange
    steps = (0.5, 0.4, 0.6, 0.25, 0.75, 0.1, 0.9, 0.03, 0.97)
    for fu in steps:
        for fv in steps:
            u, v = u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)
            if face.isPartOfDomain(u, v):
                return face.valueAt(u, v)
    return face.Edges[0].CenterOfMass


def _new_faces(base, result, edge, reach: float) -> List[Any]:
    """Faces of the result near ``edge`` that are not on the base's surface."""
    import Part  # type: ignore

    box = edge.BoundBox
    box.enlarge(reach)
    near = [f for f in base.Faces if f.BoundBox.intersect(box)]
    skin = Part.makeCompound(near)
    out = []
    for f in result.Faces:
        if not f.BoundBox.intersect(box):
            continue
        if skin.distToShape(Part.Vertex(_inside(f)))[0] > 1e-5:
            out.append(f)
    return out


def measure_at(base, faces: Sequence[Any], edge, step: Step, s: float, size: float) -> Optional[Cut]:
    """The fillet's cross-section at fraction ``s`` of a step: cut its faces with the plane across the edge."""
    import Part  # type: ignore

    p, t = _at(edge, step, s)
    plane = Part.makePlane(2 * size, 2 * size, p, t)  # has its corner at p
    shift = plane.CenterOfMass - p
    plane.translate(shift * -1.0)
    curves = []
    for f in faces:
        try:
            curves.extend(e for e in f.section(plane).Edges if e.Length > 1e-7)
        except Exception:
            continue
    if not curves:
        return None
    best = None
    vertex = Part.Vertex(p)
    for group in Part.sortEdges(curves):
        wire = Part.Wire(group)
        d = wire.distToShape(vertex)[0]
        if best is None or d < best[0]:
            best = (d, wire)
    a, m, b = best[1].discretize(3)
    found = circle_through(a, m, b)
    if found is None:
        return None
    centre, radius = type(p)(*found[0]), found[1]
    return Cut(radius, all(_meets(base, q, (q - centre).normalize(), t, edge, step, s) for q in (a, b)))


def _meets(base, q, radial, along, edge, step: Step, s: float) -> bool:
    """Whether the arc's end ``q`` lies on a face of the base and is tangent to it. Near the path's end
    the face there may cut the arc off, which is how every fillet ends."""
    import Part  # type: ignore

    vertex = Part.Vertex(q)
    touching = []
    for f in base.Faces:
        b = f.BoundBox
        b.enlarge(1e-3)
        if b.isInside(q) and f.distToShape(vertex)[0] < 2e-4:
            touching.append(f)
    for f in touching:
        n = f.normalAt(*f.Surface.parameter(q))
        n = n - along * n.dot(along)  # in the cutting plane
        if n.Length > 1e-6 and n.normalize().cross(radial).Length < 0.05:
            return True
    if s < 0.1 or s > 0.9:
        end = Part.Vertex(_at(edge, step, 0.0 if s < 0.1 else 1.0)[0])
        beside = _beside(base, edge)
        return any(f.distToShape(end)[0] < 1e-5 and not any(f.isSame(x) for x in beside) for f in touching)
    return False


class Piece(NamedTuple):
    """One entry of the fillet's Edges: part ``part`` of path ``path``, from fraction s0 to s1."""
    path: int
    s0: float
    s1: float
    step: Step


def audit(base, feat, pieces: Sequence[Piece], radii: Sequence[float], positions: Sequence[float]
          ) -> Tuple[List[str], List[Dict[str, Any]]]:
    """(what is wrong, the measured radii) of a built fillet."""
    shape = feat.Shape
    if "Invalid" in feat.State or "Error" in feat.State or shape.isNull():
        return ["FreeCAD can't build it"], []
    if not shape.isValid() or len(shape.Solids) != len(base.Solids):
        return ["the result is not a valid solid"], []
    wrong: List[str] = []
    rows: List[Dict[str, Any]] = []
    biggest = max(radii)
    corners = _corners(base, pieces)
    for piece in pieces:
        edge = base.Edges[piece.step.index - 1]
        name = "Edge%d" % piece.step.index
        faces = _new_faces(base, shape, edge, 2 * biggest)
        ends = [radius_at(radii, positions, at) for at in (piece.s0, piece.s1)]
        slack = 0.015 * max(ends) + 2e-3

        def cut_at(s: float) -> Optional[Cut]:
            return measure_at(base, faces, edge, piece.step, s, 4 * biggest)

        middle = cut_at(0.5)
        if middle is None:
            wrong.append("no fillet was found in the middle of %s" % name)
            continue
        if not middle.smooth:
            wrong.append("the fillet is larger than a face beside %s" % name)
        elif not 0.95 * min(ends) - slack <= middle.radius <= 1.05 * max(ends) + slack:
            wrong.append("the radius is %s mm in the middle of %s" % (r(middle.radius, 3), name))
        for end in (0, 1):
            point = _at(edge, piece.step, float(end))[0]
            if any((point - c).Length < 1e-5 for c in corners):
                continue  # the corner takes the end up; reported as not measured
            cuts = []
            for s in NEAR_END:
                cut = cut_at(1.0 - s if end else s)
                if cut is not None:
                    cuts.append((s, cut))
                if len(cuts) == 2:
                    break
            if not cuts:
                continue
            radius = cuts[0][1].radius
            if len(cuts) == 2:  # straight on to the end itself
                (s1, c1), (s2, c2) = cuts
                radius = c1.radius - (c2.radius - c1.radius) * s1 / (s2 - s1)
            if abs(radius - ends[end]) > slack:
                wrong.append("the radius is %s instead of %s mm at the %s of %s"
                             % (r(radius, 3), r(ends[end], 3), "end" if end else "start", name))
            elif not cuts[0][1].smooth:
                wrong.append("the fillet is larger than a face beside %s" % name)
            rows.append({"path": piece.path, "at": piece.s1 if end else piece.s0, "measured": radius})
    return wrong, rows


def _corners(base, pieces: Sequence[Piece]) -> List[Any]:
    """Points where rounded edges of different paths meet."""
    ends = [(p.path, _at(base.Edges[p.step.index - 1], p.step, x)[0]) for p in pieces for x in (0.0, 1.0)]
    return [a for i, (n, a) in enumerate(ends) if any(m != n and (a - b).Length < 1e-5 for m, b in ends)]


# --------------------------------------------------------------------------------------------
# building
# --------------------------------------------------------------------------------------------
def entries(pieces: Sequence[Piece], radii: Sequence[float], positions: Sequence[float]
            ) -> List[Tuple[int, float, float]]:
    """``Edges`` of the Part::Fillet: the first radius belongs to the edge's first parameter."""
    out = []
    for p in pieces:
        a, b = radius_at(radii, positions, p.s0), radius_at(radii, positions, p.s1)
        out.append((p.step.index, b, a) if p.step.reverse else (p.step.index, a, b))
    return out


def _pieces(path_no: int, path: Path) -> List[Piece]:
    out = []
    total, done = path.length, 0.0
    for s in path.steps:
        out.append(Piece(path_no, done / total, (done + s.length) / total, s))
        done += s.length
    return out


def _divide(ctx: FreeCADContext, source, cuts: Sequence[Tuple[Any, Any]], frame):
    """``source`` with the edges through each (point, direction) divided there: its two halves, fused
    without removing the seam. All ordinary Part objects, so the result follows the source."""
    App, doc = ctx.App, ctx.active_doc()
    box = source.Shape.BoundBox
    for point, direction in cuts:
        size = 10 * (box.DiagonalLength + (point - box.Center).Length)  # room for the part to grow
        rot = App.Rotation(App.Vector(0, 0, 1), direction)
        halves = []
        for z in (-size, 0.0):
            half = doc.addObject("Part::Box", "FilletPointSide")
            half.Length = half.Width = half.Height = size
            half.Placement = App.Placement(point + rot.multVec(App.Vector(-size / 2, -size / 2, z)), rot)
            part = doc.addObject("Part::Common", "FilletPointHalf")
            part.Base, part.Tool = source, half
            part.Refine = False
            halves.append(part)
            for o in (half, part):
                add_to_frame(o, frame)
                ctx.hide(o)
        joined = doc.addObject("Part::Fuse", "FilletPoint")
        joined.Base, joined.Tool = halves
        joined.Refine = False
        add_to_frame(joined, frame)
        ctx.hide(joined)
        source = joined
    doc.recompute()
    return source


def _find_pieces(shape, old_shape, paths: Sequence[Path], positions: Sequence[float]) -> List[Piece]:
    """The pieces of ``paths`` (on ``old_shape``) after dividing. A plane that divides one edge can divide
    another too, so each edge is put together again from the edges of ``shape`` that lie on it."""
    import Part  # type: ignore

    middles = [(i, e, e.valueAt(e.getParameterByLength(0.5 * e.Length)))
               for i, e in enumerate(shape.Edges, 1) if not e.Degenerated]
    out = []
    for n, path in enumerate(paths):
        mine = []
        for whole in _pieces(n, path):
            edge, span = old_shape.Edges[whole.step.index - 1], whole.s1 - whole.s0
            box = edge.BoundBox
            box.enlarge(1e-4)
            for i, e, mid in middles:
                if not box.isInside(mid) or edge.distToShape(Part.Vertex(mid))[0] > 1e-5:
                    continue
                f = _fraction(edge, mid)
                half = 0.5 * e.Length / edge.Length
                if whole.step.reverse:
                    f = 1.0 - f
                along = _at(edge, whole.step, f)[1]
                forward = e.tangentAt(e.getParameterByLength(0.5 * e.Length)).dot(along) > 0
                mine.append(Piece(n, whole.s0 + span * (f - half), whole.s0 + span * (f + half),
                                  Step(i, not forward, e.Length)))
        mine.sort(key=lambda p: p.s0)
        joints = [0.0] + [p.s1 for p in mine]
        if not mine or abs(joints[-1] - 1.0) > 1e-4 or \
                any(abs(p.s0 - x) > 1e-4 for p, x in zip(mine, joints)) or \
                any(min(abs(x - j) for j in joints) > 1e-4 for x in positions):
            raise ToolError("%s can't be divided at the points between; give radii for the start and the end only"
                            % _name(path))

        def snap(x: float) -> float:
            return min(positions, key=lambda q: abs(q - x)) if min(abs(q - x) for q in positions) < 1e-4 else x

        out.extend(Piece(n, snap(p.s0), snap(p.s1), p.step) for p in mine)
    return out


def _fraction(edge, point) -> float:
    """How far along the edge's length ``point`` is, from its first parameter."""
    first, last = edge.FirstParameter, edge.LastParameter
    p = edge.Curve.parameter(point)
    if p < first - 1e-9 or p > last + 1e-9:  # a periodic curve
        period = 2 * math.pi if not hasattr(edge.Curve, "period") else edge.Curve.period()
        p = first + (p - first) % period
    return edge.Curve.length(first, p) / edge.Length


def _build(feat, pieces: Sequence[Piece], radii: Sequence[float], positions: Sequence[float]):
    feat.Edges = entries(pieces, radii, positions)
    try:
        feat.recompute()
    except Exception:
        pass  # the state says so


def fit(feat, pieces: Sequence[Piece], radii: List[float], positions: List[float], names: Sequence[str]
        ) -> List[Dict[str, Any]]:
    """Build the fillet and check it; ToolError with the edge at fault and the largest radius that works."""
    base = feat.Base.Shape
    _build(feat, pieces, radii, positions)
    wrong, rows = audit(base, feat, pieces, radii, positions)
    if not wrong:
        return rows
    biggest = max(radii)

    def works(only: Sequence[Piece], limit: float) -> bool:
        lower = [min(x, limit) for x in radii]
        _build(feat, only, lower, positions)
        return not audit(base, feat, only, lower, positions)[0]

    groups = {p.path: [q for q in pieces if q.path == p.path] for p in pieces}
    guilty = [n for n in groups if not works(groups[n], biggest)] if len(groups) > 1 else list(groups)
    if guilty:
        what, only = names[guilty[0]], groups[guilty[0]]
    else:
        what, only = "the edges together (each works alone)", list(pieces)
    largest = search_largest(lambda x: works(only, x), 0.5 * biggest, biggest)
    if largest is None:
        raise ToolError("the fillet doesn't fit on %s: %s. No smaller radius was found that works; check that the edge "
                        "is between two faces, and round it before its neighbours" % (what, wrong[0]))
    others = ", with the smaller radii as given" if min(radii) < largest else ""
    raise ToolError("radius %s mm doesn't fit on %s: %s. The largest radius that works there is %s mm%s"
                    % (r(biggest, 4), what, wrong[0], r(largest, 4), others))


# --------------------------------------------------------------------------------------------
# the tool
# --------------------------------------------------------------------------------------------
def _name(path: Path) -> str:
    return " + ".join("Edge%d" % s.index for s in path.steps)


def _report(feat, pieces: Sequence[Piece], rows: Sequence[Dict[str, Any]], names: Sequence[str],
            radii: Sequence[float], positions: Sequence[float], frame_pl) -> List[Dict[str, Any]]:
    """Per path: where it starts and ends, and the radii asked for and measured."""
    base = feat.Base.Shape
    out = []
    for n, name in enumerate(names):
        mine = [p for p in pieces if p.path == n]
        points = [_at(base.Edges[mine[0].step.index - 1], mine[0].step, 0.0)[0],
                  _at(base.Edges[mine[-1].step.index - 1], mine[-1].step, 1.0)[0]]
        measured = []
        for x in positions:
            hits = [row["measured"] for row in rows if row["path"] == n and abs(row["at"] - x) < 1e-6]
            measured.append(r(hits[0], 3) if hits else None)
        item: Dict[str, Any] = {"edges": name, "start": rv(frame_pl.multVec(points[0])),
                                "end": rv(frame_pl.multVec(points[1])), "measured_radii": measured}
        if None in measured:
            item["note"] = "null: not measured, because a corner with another rounded edge takes that end up"
        out.append(item)
    return out


def _change(ctx: FreeCADContext, feat, a: Dict[str, Any]) -> Dict[str, Any]:
    """New radii for a fillet made by this tool."""
    try:
        record = json.loads(getattr(feat, RECORD, "") or "")
        stored = record["pieces"]
        positions = [float(x) for x in record["positions"]]
        names = list(record["names"])
    except (ValueError, KeyError, TypeError):
        raise ToolError("%s was not made by variable_fillet; give 'edges' to round edges of it" % feat.Label)
    if len(stored) != len(feat.Edges):
        raise ToolError("the edges of %s were changed in FreeCAD; delete it and make the fillet again" % feat.Label)
    if a.get("positions") is not None or len(a["radii"]) != len(positions):
        raise ToolError("%s has %d radii, at the positions %s; to move or add points, delete it and make the fillet "
                        "again" % (feat.Label, len(positions), ", ".join("%g" % x for x in positions)))
    radii, positions = check_radii(a["radii"], positions, bool(record.get("closed")))
    ctx.active_doc().recompute()
    edges = feat.Base.Shape.Edges
    pieces = [Piece(int(p[0]), float(p[1]), float(p[2]), Step(int(e[0]), bool(p[3]), edges[int(e[0]) - 1].Length))
              for p, e in zip(stored, feat.Edges)]
    rows = fit(feat, pieces, radii, positions, names)
    from .fc import frame_placement

    result = _result_of(feat)
    if result.Label.startswith(LABEL):
        result.Label = LABEL + " - ".join("%g" % x for x in radii)
    return {"changed": ctx.later(result), "fillet": feat.Name, "radii": radii,
            "paths": _report(feat, pieces, rows, names, radii, positions, frame_placement(feature_frame(feat)))}


def _result_of(feat):
    """The Refine after a fillet with points between, else the fillet."""
    return next((o for o in feat.InList if o.TypeId == "Part::Refine" and o.Source is feat), feat)


def register(reg: ToolRegistry) -> None:
    from .modeling_tools import _input_in, _label, pd_base_feature

    @reg.tool(
        "variable_fillet",
        """
        Round edges with a radius that changes along them: radii=[2, 6] goes from 2 to 6 mm, [2, 6, 3] is 6 at
        the middle. Edges that follow each other smoothly count as one path; separate edges each get all the
        radii. The result is checked by measuring. Always a Part::Fillet (PartDesign has one radius only), so
        of a Body it makes a new object that follows the Body. To change the radii later, pass the fillet as
        object without edges. For one constant radius use fillet.
        """,
        {
            "object": string("Object (or Body) name or label, or a variable fillet to change."),
            "edges": array({"type": "string"}, "Edges to round, e.g. ['Edge3'] (see get_topology)."),
            "radii": array({"type": "number"}, "Radii (mm) from start to end."),
            "positions": array({"type": "number"}, "Where the radii between are, as fractions of the length "
                                                   "(default evenly spaced)."),
            "start_point": vec3("The path starts at its end nearest this point (default: lowest x, then y, z)"),
            "label": string("Label for the new feature."),
        },
        required=["object", "radii"],
        mutates=True,
        category="modify",
    )
    def variable_fillet(ctx: FreeCADContext, a: Dict[str, Any]):
        from .fc import frame_placement

        doc = ctx.active_doc()
        obj = ctx.get_shape_obj(a["object"])
        if not a.get("edges"):
            source = obj.Source if obj.TypeId == "Part::Refine" and obj.Source is not None else obj
            if source.TypeId == "Part::Fillet" and RECORD in source.PropertiesList:
                return _change(ctx, source, a)
            raise ToolError("give 'edges', e.g. ['Edge3'] (see get_topology)")
        notes: List[str] = []
        body, feature = pd_base_feature(ctx, obj)
        if body is not None:
            if body.Tip is not None and feature is not body.Tip:
                raise ToolError("PartDesign has no variable fillet, so it goes on the finished Body %s, not on %s in the "
                                "middle of it. Pass %s as object, with its edge names (get_topology)"
                                % (body.Label, feature.Label, body.Name))
            obj = body
            notes.append("%s is unchanged and hidden; the rounded part is this new Part::Fillet, which follows the Body. "
                         "Use it for drawings, exports and analyses. Features added to %s go under the fillet; for "
                         "PartDesign features on top of it, select it in FreeCAD and create a Body from it"
                         % (body.Label, body.Label))
        ctx.check_not_replaced(obj)
        names = parse_subelements(a["edges"], "Edge")
        count = len(obj.Shape.Edges)
        bad = [e for e in names if element_index(e) > count]
        if bad:
            raise ToolError("%s has only %d edges; invalid: %s" % (obj.Name, count, ", ".join(bad)))
        frame = feature_frame(obj)
        place = frame_placement(frame)
        source = _input_in(ctx, obj, frame, notes)
        shape = source.Shape
        if not shape.Solids:
            raise ToolError("%s has no solid to round" % obj.Label)
        indices = [element_index(e) for e in names]
        for i in indices:
            check_edge(shape, i)
        start = place.inverse().multVec(ctx.vec(a["start_point"])) if a.get("start_point") is not None else None
        paths = paths_of(shape, indices, start)
        radii, positions = check_radii(a["radii"], a.get("positions"), any(p.closed for p in paths))
        for p in paths:
            more = smooth_neighbours(shape, p)
            if more:
                raise ToolError("%s goes on smoothly in %s, and FreeCAD rounds such edges together. List them too; the "
                                "radii then run over all of them" % (
                                    _name(p), ", ".join("Edge%d" % i for i in more)))

        # points between that fall inside an edge: divide it there
        cuts = []
        for p in paths:
            for piece in _pieces(0, p):
                for x in positions[1:-1]:
                    if piece.s0 + 1e-6 < x < piece.s1 - 1e-6:
                        q, d = _at(shape.Edges[piece.step.index - 1], piece.step,
                                   (x - piece.s0) / (piece.s1 - piece.s0))
                        if not any(abs((q - c).dot(e)) < 1e-6 and d.cross(e).Length < 1e-9 for c, e in cuts):
                            cuts.append((q, d))
        base = source
        if cuts:
            base = _divide(ctx, source, cuts, frame)
            if "Invalid" in base.State or len(base.Shape.Solids) != len(shape.Solids) or \
                    abs(base.Shape.Volume - shape.Volume) > 1e-6 * abs(shape.Volume):
                raise ToolError("the part can't be divided at the points between; give radii for the start and end only")
            notes.append("the points between stay where they are in space when the part changes; the start and the end "
                         "follow the edge")
            if any(p.closed for p in paths):
                notes[-1] = "the points between stay where they are in space when the part changes"
        pieces = _find_pieces(base.Shape, shape, paths, positions)
        feat = doc.addObject("Part::Fillet", "VariableFillet")
        feat.Base = base
        add_to_frame(feat, frame)
        path_names = [_name(p) for p in paths]
        rows = fit(feat, pieces, radii, positions, path_names)
        feat.addProperty("App::PropertyString", RECORD, "Copilot", "Path of each filleted edge (JSON)")
        setattr(feat, RECORD, json.dumps({
            "positions": positions, "names": path_names, "closed": any(p.closed for p in paths),
            "pieces": [[p.path, p.s0, p.s1, p.step.reverse] for p in pieces]}))
        ctx.hide(obj)
        result = feat
        if cuts:
            result = doc.addObject("Part::Refine", "VariableFilletResult")
            result.Source = feat
            add_to_frame(result, frame)
            ctx.hide(feat)
        _label(result, a.get("label") or LABEL + " - ".join("%g" % x for x in radii))
        doc.recompute()
        out: Dict[str, Any] = {"created": ctx.later(result), "radii": radii,
                               "paths": _report(feat, pieces, rows, path_names, radii, positions, place)}
        if result is not feat:
            out["fillet"] = feat.Name
        if notes:
            out["notes"] = notes
        return out
