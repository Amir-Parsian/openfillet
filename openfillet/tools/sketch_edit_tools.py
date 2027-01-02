"""Sketch geometry edits: trim or split a curve, offset curves and wires.

``trim_sketch`` uses the Sketcher's own trim and split, which keep the constraints of the parts that
stay. ``offset_sketch`` offsets chains of sketch curves with OpenCascade (``makeOffset2D``) in sketch
coordinates and adds the result as sketch geometry, joined by coincident (or, where the curves meet
smoothly, tangent) constraints so the new outline stays closed when the sketch is solved.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from .document_tools import sketch_problems
from .fc import FreeCADContext, center_of
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string, vec2

TOL = 1e-6


def _sketch(ctx: FreeCADContext, ref: str):
    sk = ctx.get(ref)
    if not sk.TypeId.startswith("Sketcher::"):
        raise ToolError("%s is not a sketch" % sk.Label)
    return sk


def _status(ctx: FreeCADContext, sk) -> Dict[str, Any]:
    from .sketch_tools import sketch_report

    return sketch_report(ctx, sk)


def _constraint_words(c) -> str:
    """A constraint without its index, e.g. 'DistanceX 20 "width"'."""
    words = c.Type
    if c.Type in ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle"):
        words += " %g" % (math.degrees(c.Value) if c.Type == "Angle" else c.Value)
    return words + (' "%s"' % c.Name if c.Name else "")


def _check_solved(sk, what: str, before: Dict[str, List[int]]) -> None:
    """Fail when the edited sketch cannot be solved. ``before`` is ``sketch_problems`` from before the
    edit: the edit is undone when this fails, so only those indices still fit the sketch."""
    try:
        code = sk.solve()
    except Exception as exc:  # pragma: no cover - FreeCAD raises on broken sketches
        raise ToolError("after %s the sketch cannot be solved: %s" % (what, exc))
    if code not in (0, None):
        if before:
            raise ToolError("the sketch could not be solved before %s either (%s); delete or change these "
                            "constraints with edit_sketch first"
                            % (what, "; ".join("%s constraints %s" % item for item in before.items())))
        bad = ["%s constraints: %s" % (key, ", ".join(_constraint_words(sk.Constraints[i]) for i in found))
               for key, found in sketch_problems(sk).items()]
        raise ToolError("after %s the sketch cannot be solved%s" % (what, " (%s)" % "; ".join(bad) if bad else ""))


def nearest_geometry(sk, point: Tuple[float, float], include_construction: bool = False) -> Tuple[int, float]:
    """(index, distance) of the sketch curve closest to ``point`` (sketch coordinates)."""
    import Part  # type: ignore

    p = Part.Vertex(point[0], point[1], 0)
    best: Tuple[int, float] = (-1, float("inf"))
    for i, g in enumerate(sk.Geometry):
        if type(g).__name__ == "GeomPoint" or (not include_construction and sk.getConstruction(i)):
            continue
        try:
            d = g.toShape().distToShape(p)[0]
        except Exception:
            continue
        if d < best[1]:
            best = (i, d)
    return best


# ----------------------------------------------------------------------
# offset: OpenCascade edges back to sketch geometry
# ----------------------------------------------------------------------

def _xy(v) -> Tuple[float, float]:
    return (float(v.x), float(v.y))


def _edge_geometry(App, Part, edge):
    """Sketch geometry for an edge of an offset (lines, arcs, circles; anything else as a B-spline)."""
    curve = edge.Curve
    kind = type(curve).__name__
    first, last = edge.FirstParameter, edge.LastParameter
    p1 = edge.valueAt(first)
    p2 = edge.valueAt(last)
    if kind in ("Line", "LineSegment"):
        if (p1 - p2).Length < TOL:
            return None
        a, b = (p1, p2) if edge.Orientation != "Reversed" else (p2, p1)
        return Part.LineSegment(App.Vector(a.x, a.y, 0), App.Vector(b.x, b.y, 0))
    if kind == "Circle":
        c = center_of(curve)
        circle = Part.Circle(App.Vector(c.x, c.y, 0), App.Vector(0, 0, 1), curve.Radius)
        if edge.isClosed():
            return circle
        pm = edge.valueAt((first + last) / 2.0)
        a1 = math.atan2(p1.y - c.y, p1.x - c.x)
        a2 = math.atan2(p2.y - c.y, p2.x - c.x)
        am = math.atan2(pm.y - c.y, pm.x - c.x)

        def ccw_span(s, e):
            return (e - s) % (2 * math.pi)

        if ccw_span(a1, am) > ccw_span(a1, a2):  # the arc runs clockwise from p1: swap its ends
            a1, a2 = a2, a1
        while a2 <= a1:
            a2 += 2 * math.pi
        return Part.ArcOfCircle(circle, a1, a2)
    spline = curve.toBSpline(first, last)
    return spline


def _ends(g) -> List[Tuple[int, Tuple[float, float]]]:
    """[(sketch point id, (x, y))]: 1 = start, 2 = end (none for closed curves)."""
    name = type(g).__name__
    if name in ("Circle", "Ellipse"):
        return []
    try:
        return [(1, _xy(g.StartPoint)), (2, _xy(g.EndPoint))]
    except Exception:
        return []


def _tangent_at(g, pid: int) -> Optional[Tuple[float, float]]:
    try:
        par = g.FirstParameter if pid == 1 else g.LastParameter
        t = g.tangent(par)[0]
        n = math.hypot(t.x, t.y)
        return (t.x / n, t.y / n) if n > 0 else None
    except Exception:
        return None


def join_constraints(Sketcher, geos: List[Tuple[int, Any]]) -> List[Any]:
    """Constraints joining the ends of new curves that touch: tangent where they meet smoothly."""
    out = []
    ends = [(gi, pid, xy, g) for gi, g in geos for pid, xy in _ends(g)]
    used = set()
    for i, (g1, p1, xy1, geo1) in enumerate(ends):
        for g2, p2, xy2, geo2 in ends[i + 1:]:
            if g1 == g2 or (g1, p1) in used or (g2, p2) in used:
                continue
            if math.hypot(xy1[0] - xy2[0], xy1[1] - xy2[1]) > 1e-5:
                continue
            used.update({(g1, p1), (g2, p2)})
            t1, t2 = _tangent_at(geo1, p1), _tangent_at(geo2, p2)
            smooth = t1 is not None and t2 is not None and abs(t1[0] * t2[1] - t1[1] * t2[0]) < 1e-7
            arcs = "ArcOfCircle" in (type(geo1).__name__, type(geo2).__name__)
            kind = "Tangent" if smooth and arcs else "Coincident"
            out.append(Sketcher.Constraint(kind, g1, p1, g2, p2))
    return out


def _open_offset(App, Part, wire, left: float, join: int):
    """Offset an open chain to its left (``left`` > 0) or right: OpenCascade picks the side from the
    plane it finds, so the side is checked; a straight chain (no plane to find) is moved directly."""
    start = wire.OrderedVertexes[0].Point
    first = wire.OrderedEdges[0]
    pts = first.discretize(8)
    if (pts[-1] - start).Length < (pts[0] - start).Length:
        pts.reverse()
    t = pts[1] - pts[0]
    n = App.Vector(-t.y, t.x, 0)
    n.normalize()
    lines = all(type(e.Curve).__name__ in ("Line", "LineSegment") for e in wire.Edges)
    if lines and all(abs((e.Vertexes[-1].Point - e.Vertexes[0].Point).normalize().cross(t.normalize()).Length) < 1e-9
                     for e in wire.Edges):
        moved = wire.copy()
        moved.translate(n * left)
        return moved
    result = wire.makeOffset2D(left, join, False, True, False)
    probe = Part.Vertex(start + n * left)
    other = Part.Vertex(start - n * left)
    if result.distToShape(probe)[0] > result.distToShape(other)[0] + 1e-9:
        result = wire.makeOffset2D(-left, join, False, True, False)
    return result


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "trim_sketch",
        """
        Trim or split a curve of a sketch at a point (sketch coordinates, mm). mode "trim" deletes the
        piece of the curve between the intersections on either side of the point (like the Sketcher's
        trim tool); mode "split" cuts the curve in two at the point. 'geometry' is the curve's index; omit
        it to use the curve nearest the point. Constraints on the parts that stay are kept.
        """,
        {
            "sketch": string("Sketch name or label."),
            "point": vec2("Point on the curve, in sketch coordinates"),
            "geometry": integer("Index of the curve (see get_object_details); default: the nearest one.", minimum=0),
            "mode": enum("trim: remove the piece between intersections; split: cut the curve at the point.",
                         ["trim", "split"], default="trim"),
        },
        required=["sketch", "point"],
        mutates=True,
        category="sketch",
    )
    def trim_sketch(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        sk = _sketch(ctx, a["sketch"])
        x, y = float(a["point"][0]), float(a["point"][1])
        count = len(sk.Geometry)
        if count == 0:
            raise ToolError("%s has no geometry" % sk.Label)
        gi = a.get("geometry")
        if gi is None:
            gi, dist = nearest_geometry(sk, (x, y))
            if gi < 0:
                raise ToolError("%s has no curve to trim" % sk.Label)
        else:
            if gi >= count:
                raise ToolError("%s has no geometry %d (it has %d, numbered from 0)" % (sk.Label, gi, count))
            import Part  # type: ignore

            dist = sk.Geometry[gi].toShape().distToShape(Part.Vertex(x, y, 0))[0]
        size = max(sk.Shape.BoundBox.DiagonalLength, 1.0) if not sk.Shape.isNull() else 1.0
        if dist > max(0.02 * size, 0.5):
            raise ToolError("(%g, %g) is %.3g mm from geometry %d; give a point on the curve" % (x, y, dist, gi))
        before = (count, len(sk.Constraints))
        problems = sketch_problems(sk)
        if a["mode"] == "split" and not hasattr(sk, "split"):  # added in FreeCAD 0.20
            raise ToolError("this FreeCAD cannot split sketch curves; trim them, or delete and redraw the curve")
        try:
            if a["mode"] == "split":
                sk.split(gi, App.Vector(x, y, 0))
            else:
                sk.trim(gi, App.Vector(x, y, 0))
        except Exception as exc:
            raise ToolError("could not %s geometry %d at (%g, %g): %s" % (a["mode"], gi, x, y, exc))
        if (len(sk.Geometry), len(sk.Constraints)) == before and a["mode"] == "split":
            raise ToolError("the point is at an end of geometry %d; nothing to split" % gi)
        _check_solved(sk, a["mode"] == "split" and "splitting" or "trimming", problems)
        ctx.active_doc().recompute()
        report = _status(ctx, sk)
        report.update({"sketch": sk.Name, "geometry": gi, "mode": a["mode"],
                       "geometry_count": [before[0], len(sk.Geometry)],
                       "constraint_count": [before[1], len(sk.Constraints)]})
        return report

    @reg.tool(
        "offset_sketch",
        """
        Offset sketch curves: each chain of connected curves (a closed outline, or an open path) is copied
        at 'distance' mm, outward or inward (for open paths: to the left or right of the first curve's
        direction). join "arc" rounds the corners of an outward offset, "intersection" keeps them sharp.
        'geometry' lists curve indices (default: all non-construction curves). The new curves are added to
        the sketch, joined by constraints; keep_original=false deletes the original curves.
        """,
        {
            "sketch": string("Sketch name or label."),
            "distance": num("Offset distance (mm).", minimum=0.000001),
            "direction": enum("outward / inward for closed outlines; left / right for open paths.",
                              ["outward", "inward", "left", "right"], default="outward"),
            "geometry": array({"type": "integer"}, "Curve indices to offset (default: all non-construction curves)."),
            "join": enum("Corner joins of the offset.", ["arc", "intersection"], default="arc"),
            "keep_original": boolean("Keep the original curves (default true).", default=True),
            "construction": boolean("Add the offset curves as construction geometry.", default=False),
        },
        required=["sketch", "distance"],
        mutates=True,
        category="sketch",
    )
    def offset_sketch(ctx: FreeCADContext, a: Dict[str, Any]):
        import Part  # type: ignore
        import Sketcher  # type: ignore

        App = ctx.App
        sk = _sketch(ctx, a["sketch"])
        count = len(sk.Geometry)
        if a.get("geometry"):
            ids = sorted(set(int(i) for i in a["geometry"]))
            bad = [i for i in ids if i < 0 or i >= count]
            if bad:
                raise ToolError("%s has no geometry %s (it has %d, numbered from 0)" % (sk.Label, bad, count))
        else:
            ids = [i for i in range(count) if not sk.getConstruction(i)]
        ids = [i for i in ids if type(sk.Geometry[i]).__name__ != "GeomPoint"]
        if not ids:
            raise ToolError("%s has no curves to offset" % sk.Label)
        edges = [sk.Geometry[i].toShape() for i in ids]
        chains = Part.sortEdges(edges)
        d = float(a["distance"])
        join = 0 if a["join"] == "arc" else 2
        new_geo: List[Any] = []
        for chain in chains:
            wire = Part.Wire(chain)
            closed = wire.isClosed()
            if closed and a["direction"] in ("left", "right"):
                raise ToolError("the curves form a closed outline; use direction outward or inward")
            if not closed and a["direction"] in ("outward", "inward"):
                raise ToolError("the curves form an open path; use direction left or right")
            try:
                if closed:
                    result = wire.makeOffset2D(d if a["direction"] == "outward" else -d, join, False, False, False)
                else:
                    result = _open_offset(App, Part, wire, d if a["direction"] == "left" else -d, join)
            except Exception as exc:
                raise ToolError("could not offset by %g mm %s: %s (is the distance larger than the outline allows?)"
                                % (d, a["direction"], exc))
            if result.isNull() or not result.Edges:
                raise ToolError("offsetting by %g mm %s leaves nothing" % (d, a["direction"]))
            for e in result.Edges:
                g = _edge_geometry(App, Part, e)
                if g is not None:
                    new_geo.append(g)
        problems = sketch_problems(sk)
        cons = bool(a["construction"])
        added = [sk.addGeometry(g, cons) for g in new_geo]
        geos = [(gi, sk.Geometry[gi]) for gi in added]
        joins = join_constraints(Sketcher, geos)
        constraints = [sk.addConstraint(c) for c in joins]
        deleted: List[int] = []
        if not a["keep_original"]:
            for i in sorted(ids, reverse=True):
                sk.delGeometry(i)
                deleted.append(i)
            shift = len(ids)
            added = [g - shift for g in added]
        _check_solved(sk, "offsetting", problems)
        ctx.active_doc().recompute()
        report = _status(ctx, sk)
        report.update({"sketch": sk.Name, "added_geometry": added, "join_constraints": len(constraints),
                       "deleted_geometry": sorted(deleted)})
        return report
