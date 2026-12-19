"""Sketcher tools: create and edit 2D sketches with geometry and constraints."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Tuple

from .document_tools import sketch_details
from .fc import FreeCADContext, global_placement, parse_subelements, rv
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string, vec2, without_descriptions

GEOMETRY_ITEM = {
    "type": "object",
    "properties": {
        "type": enum(
            "Geometry type.",
            ["line", "circle", "arc", "rectangle", "polygon", "regular_polygon", "slot", "point"],
        ),
        "start": vec2("line: start point"),
        "end": vec2("line: end point"),
        "center": vec2("circle/arc/regular_polygon center; rectangle center when centered=true; slot first center"),
        "center2": vec2("slot: second arc center"),
        "radius": num("circle/arc/slot radius, or regular_polygon circumradius (mm)."),
        "start_angle": num("arc: start angle in degrees, counter-clockwise from +x."),
        "end_angle": num("arc: end angle in degrees."),
        "corner": vec2("rectangle: lower-left corner"),
        "width": num("rectangle: size along sketch x (mm)."),
        "height": num("rectangle: size along sketch y (mm)."),
        "centered": boolean("rectangle: place the rectangle centered on 'center'."),
        "points": array({"type": "array", "items": {"type": "number"}}, "polygon: list of [x, y] vertices."),
        "closed": boolean("polygon: close the outline (default true)."),
        "sides": integer("regular_polygon: number of sides.", minimum=3),
        "construction": boolean("Construction (reference) geometry, not part of the profile."),
    },
    "required": ["type"],
}

CONSTRAINT_TYPES = [
    "Coincident",
    "PointOnObject",
    "Horizontal",
    "Vertical",
    "Parallel",
    "Perpendicular",
    "Tangent",
    "Equal",
    "Symmetric",
    "Distance",
    "DistanceX",
    "DistanceY",
    "Radius",
    "Diameter",
    "Angle",
    "Block",
]

CONSTRAINT_ITEM = {
    "type": "object",
    "properties": {
        "type": enum("Sketcher constraint type.", CONSTRAINT_TYPES),
        "args": array(
            {"type": "number"},
            "Arguments as for Sketcher.Constraint after the type: geometry indices, point positions "
            "(1=start, 2=end, 3=center; a line has only 1 and 2) and finally the value for dimensional constraints (mm; degrees "
            "for Angle). Examples: Coincident [g1,p1,g2,p2]; Horizontal [g]; DistanceX [g1,p1,g2,p2,value] "
            "or [g,value]; Radius [g,value]; Distance [g1,p1,g2,p2,value]; Angle [g1,g2,deg]. "
            "Geometry -1 is the sketch X axis, -2 the Y axis; point (-1,1) is the sketch origin.",
        ),
        "name": string("Optional constraint name (usable in expressions as Sketch.Constraints.name)."),
    },
    "required": ["type", "args"],
}

_DIMENSIONAL = {"Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle"}

# The argument lists Sketcher.Constraint accepts. Any other length does not raise an error: it ends the
# whole FreeCAD process (seen in 1.1.1), so add_constraints checks before calling it.
_G, _GG, _PP = "[g]", "[g1,g2]", "[g1,p1,g2,p2]"
_LENGTH = ("[g,value]", "[g,p,value]", "[g1,p1,g2,p2,value]")
CONSTRAINT_FORMS = {
    "Coincident": (_PP,),
    "PointOnObject": ("[g1,p1,g2]",),
    "Horizontal": (_G, _PP),
    "Vertical": (_G, _PP),
    "Parallel": (_GG,),
    "Perpendicular": (_GG, "[g1,p1,g2]", _PP),
    "Tangent": (_GG, "[g1,p1,g2]", _PP),
    "Equal": (_GG,),
    "Symmetric": ("[g1,p1,g2,p2,g3]", "[g1,p1,g2,p2,g3,p3]"),
    "Distance": ("[g,value]", "[g1,g2,value]", "[g1,p1,g2,value]", "[g1,p1,g2,p2,value]"),
    "DistanceX": _LENGTH,
    "DistanceY": _LENGTH,
    "Radius": ("[g,value]",),
    "Diameter": ("[g,value]",),
    "Angle": ("[g,degrees]", "[g1,g2,degrees]", "[g1,p1,g2,p2,degrees]"),
    "Block": (_G,),
}


def check_constraint_args(kind: str, args: List[Any]) -> None:
    """Raise a ToolError unless ``args`` has a length that ``Sketcher.Constraint`` accepts for ``kind``."""
    forms = CONSTRAINT_FORMS.get(kind)
    if forms is None:
        raise ToolError("unknown constraint type %r; use one of %s" % (kind, ", ".join(CONSTRAINT_TYPES)))
    if len(args) not in {form.count(",") + 1 for form in forms}:
        raise ToolError("%s does not take %d argument(s) %s; use %s (g: geometry index, p: point 1=start, 2=end, "
                        "3=center)" % (kind, len(args), args, " or ".join(forms)))


def _geo_modules():
    import Part  # type: ignore
    import Sketcher  # type: ignore

    return Part, Sketcher


def add_geometry(ctx: FreeCADContext, sk, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Add geometry items; returns one record per item with the created indices."""
    Part, Sketcher = _geo_modules()
    V = ctx.App.Vector
    created = []

    def P(xy) -> Any:
        return V(float(xy[0]), float(xy[1]), 0)

    def need(item, *keys):
        missing = [k for k in keys if item.get(k) is None]
        if missing:
            raise ToolError("%s needs %s" % (item["type"], ", ".join(missing)))

    for n, item in enumerate(items):
        t = item["type"]
        cons = bool(item.get("construction"))
        idx: List[int] = []
        auto: List[Any] = []
        if t == "line":
            need(item, "start", "end")
            idx.append(sk.addGeometry(Part.LineSegment(P(item["start"]), P(item["end"])), cons))
        elif t == "circle":
            need(item, "center", "radius")
            idx.append(sk.addGeometry(Part.Circle(P(item["center"]), V(0, 0, 1), float(item["radius"])), cons))
        elif t == "arc":
            need(item, "center", "radius", "start_angle", "end_angle")
            a1 = math.radians(float(item["start_angle"]))
            a2 = math.radians(float(item["end_angle"]))
            while a2 <= a1:
                a2 += 2 * math.pi
            circ = Part.Circle(P(item["center"]), V(0, 0, 1), float(item["radius"]))
            idx.append(sk.addGeometry(Part.ArcOfCircle(circ, a1, a2), cons))
        elif t == "point":
            need(item, "center")
            idx.append(sk.addGeometry(Part.Point(P(item["center"])), cons))
        elif t in ("rectangle", "polygon", "regular_polygon"):
            if t == "rectangle":
                need(item, "width", "height")
                w, h = float(item["width"]), float(item["height"])
                if item.get("centered"):
                    c = item.get("center") or [0, 0]
                    x0, y0 = c[0] - w / 2, c[1] - h / 2
                else:
                    corner = item.get("corner") or item.get("center") or [0, 0]
                    x0, y0 = corner[0], corner[1]
                pts = [(x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)]
                closed = True
            elif t == "polygon":
                need(item, "points")
                pts = [tuple(p[:2]) for p in item["points"]]
                if len(pts) < 2:
                    raise ToolError("polygon needs at least 2 points")
                closed = item.get("closed", True)
            else:
                need(item, "center", "radius", "sides")
                cx, cy = item["center"]
                rad, n_sides = float(item["radius"]), int(item["sides"])
                pts = [
                    (cx + rad * math.cos(2 * math.pi * k / n_sides + math.pi / 2), cy + rad * math.sin(2 * math.pi * k / n_sides + math.pi / 2))
                    for k in range(n_sides)
                ]
                closed = True
            segs = list(zip(pts, pts[1:] + pts[:1])) if closed else list(zip(pts, pts[1:]))
            for p1, p2 in segs:
                idx.append(sk.addGeometry(Part.LineSegment(P(p1), P(p2)), cons))
            for k in range(len(idx) - 1):
                auto.append(Sketcher.Constraint("Coincident", idx[k], 2, idx[k + 1], 1))
            if closed:
                auto.append(Sketcher.Constraint("Coincident", idx[-1], 2, idx[0], 1))
            if t == "rectangle":
                auto += [
                    Sketcher.Constraint("Horizontal", idx[0]),
                    Sketcher.Constraint("Horizontal", idx[2]),
                    Sketcher.Constraint("Vertical", idx[1]),
                    Sketcher.Constraint("Vertical", idx[3]),
                ]
            elif t == "regular_polygon":
                auto += [Sketcher.Constraint("Equal", idx[0], idx[k]) for k in range(1, len(idx))]
        elif t == "slot":
            need(item, "center", "center2", "radius")
            (x1, y1), (x2, y2), rad = item["center"], item["center2"], float(item["radius"])
            ang = math.atan2(y2 - y1, x2 - x1)
            nx, ny = -math.sin(ang), math.cos(ang)
            arc1 = Part.ArcOfCircle(Part.Circle(P((x1, y1)), V(0, 0, 1), rad), ang + math.pi / 2, ang + 3 * math.pi / 2)
            arc2 = Part.ArcOfCircle(Part.Circle(P((x2, y2)), V(0, 0, 1), rad), ang - math.pi / 2, ang + math.pi / 2)
            line1 = Part.LineSegment(P((x1 - nx * rad, y1 - ny * rad)), P((x2 - nx * rad, y2 - ny * rad)))
            line2 = Part.LineSegment(P((x2 + nx * rad, y2 + ny * rad)), P((x1 + nx * rad, y1 + ny * rad)))
            a1 = sk.addGeometry(arc1, cons)
            a2 = sk.addGeometry(arc2, cons)
            l1 = sk.addGeometry(line1, cons)
            l2 = sk.addGeometry(line2, cons)
            idx = [a1, a2, l1, l2]
            auto += [
                Sketcher.Constraint("Tangent", a1, 2, l1, 1),
                Sketcher.Constraint("Tangent", l1, 2, a2, 1),
                Sketcher.Constraint("Tangent", a2, 2, l2, 1),
                Sketcher.Constraint("Tangent", l2, 2, a1, 1),
                Sketcher.Constraint("Equal", a1, a2),
            ]
        else:
            raise ToolError("unknown geometry type %r" % t)
        for c in auto:
            sk.addConstraint(c)
        created.append({"item": n, "type": t, "geometry_indices": idx})
    return created


def add_constraints(ctx: FreeCADContext, sk, items: List[Dict[str, Any]]) -> List[int]:
    _, Sketcher = _geo_modules()
    added = []
    for item in items:
        t = item["type"]
        args: List[Any] = list(item.get("args") or [])
        check_constraint_args(t, args)
        if t in _DIMENSIONAL:
            value = float(args[-1])
            if t == "Angle":
                value = math.radians(value)
            ints = [_as_int(x, t) for x in args[:-1]]
            c = Sketcher.Constraint(t, *(ints + [value]))
        else:
            c = Sketcher.Constraint(t, *[_as_int(x, t) for x in args])
        try:
            i = sk.addConstraint(c)
        except Exception as exc:
            raise ToolError("could not add %s%s: %s" % (t, tuple(args), exc))
        if item.get("name"):
            sk.renameConstraint(i, item["name"])
        added.append(i)
    return added


def _as_int(x: Any, t: str) -> int:
    if float(x) != int(float(x)):
        raise ToolError("%s: geometry/point arguments must be integers, got %r" % (t, x))
    return int(float(x))


def _support_prop(sk) -> str:
    return "AttachmentSupport" if hasattr(sk, "AttachmentSupport") else "Support"


_PLANE_ROTATIONS: Dict[str, Tuple[Tuple[float, float, float], float]] = {
    "XY": ((0, 0, 1), 0.0),
    "XZ": ((1, 0, 0), 90.0),  # sketch x -> X, sketch y -> Z, normal -> -Y
    "YZ": ((1, 1, 1), 120.0),  # sketch x -> Y, sketch y -> Z, normal -> +X
}


def plane_placement(ctx: FreeCADContext, plane: str, offset: float = 0.0):
    """Placement of a free-standing sketch on a base plane (XY, XZ or YZ), offset along its normal."""
    App = ctx.App
    axis, angle = _PLANE_ROTATIONS[plane]
    rot = App.Rotation(App.Vector(*axis), angle)
    return App.Placement(rot.multVec(App.Vector(0, 0, offset)), rot)


def place_on_plane(ctx: FreeCADContext, sk, plane: str, offset: float = 0.0, body=None) -> None:
    """Put a new sketch on a base plane: attached to the Body's origin plane, or placed freely."""
    App = ctx.App
    if body is not None:
        setattr(sk, _support_prop(sk), (ctx.origin_feature(body, plane + "_Plane"), [""]))
        sk.MapMode = "FlatFace"
        if offset:
            sk.AttachmentOffset = App.Placement(App.Vector(0, 0, offset), App.Rotation())
    else:
        sk.Placement = plane_placement(ctx, plane, offset)


def _face_owner(target):
    """The object that owns the faces of ``target``. A PartDesign Body's shape is its Tip's shape and
    the Body contains the new sketch, so attaching to the Body itself would make a dependency cycle:
    attach to the Tip feature instead (the faces have the same names there)."""
    if getattr(target, "TypeId", "") != "PartDesign::Body":
        return target
    tip = getattr(target, "Tip", None)
    shape = getattr(tip, "Shape", None)
    if tip is None or shape is None or shape.isNull():
        raise ToolError("%s has no solid feature (Tip) to attach to yet; attach to a base plane or to a "
                        "feature's face instead" % target.Name)
    return tip


def _check_no_cycle(sk, target) -> None:
    """Refuse an attachment whose target depends on the sketch (directly or via a container)."""
    if target == sk or target in (getattr(sk, "InListRecursive", None) or []):
        raise ToolError("cannot attach %s to %s: %s depends on the sketch (circular dependency). Attach to a "
                        "face of a feature that comes before it instead" % (sk.Name, target.Name, target.Name))


def sketch_report(ctx: FreeCADContext, sk) -> Dict[str, Any]:
    d = sketch_details(ctx, sk)
    pl = global_placement(sk)
    V = ctx.App.Vector
    d["sketch_x_axis_global"] = rv(pl.Rotation.multVec(V(1, 0, 0)))
    d["sketch_y_axis_global"] = rv(pl.Rotation.multVec(V(0, 1, 0)))
    return d


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "create_sketch",
        """
        Create a sketch with geometry and optional constraints in one call. Place it on a base plane
        (XY, XZ, YZ with an optional offset along the plane normal) or attach it to a planar face of an
        existing solid. If 'body' is given (or the document has a single active Body) the sketch goes
        into that PartDesign Body; use body="none" to force a free-standing sketch.
        Rectangles, polygons and slots are created with their corners joined (coincident) automatically.
        Each shape is several geometries, numbered from 0 in drawing order. A rectangle is four lines:
        bottom, right, top, left (0-3 if drawn first), already horizontal and vertical; its width is
        DistanceX [0,w], its height DistanceY [1,h]. A slot is two arcs, then two lines.
        Coordinates are 2D sketch coordinates in mm. The result lists the geometry indices to use in
        constraints, whether the profile is closed, and how sketch axes map to global axes.
        Plane conventions: XY: x->X, y->Y; XZ: x->X, y->Z; YZ: x->Y, y->Z.
        """,
        {
            "plane": enum("Base plane (ignored when attach_object is given).", ["XY", "XZ", "YZ"], default="XY"),
            "offset": num("Offset along the plane normal (mm).", default=0.0),
            "attach_object": string("Attach to a face of this object instead of a base plane."),
            "attach_face": string("Face name, e.g. Face6 (see get_topology)."),
            "body": string("PartDesign Body to put the sketch in, or 'none'."),
            "geometry": array(GEOMETRY_ITEM, "Geometry to draw."),
            "constraints": array(CONSTRAINT_ITEM, "Constraints referring to geometry indices."),
            "label": string("Label for the sketch."),
        },
        mutates=True,
        category="sketch",
    )
    def create_sketch(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        doc = ctx.active_doc(create=True)
        body = None
        if (a.get("body") or "").lower() == "none":
            body = None
        elif a.get("body"):
            body = ctx.get(a["body"])
            if body.TypeId != "PartDesign::Body":
                raise ToolError("%s is not a PartDesign Body" % body.Name)
        elif a.get("attach_object"):
            body = ctx.body_of(ctx.get(a["attach_object"]))
        else:
            body = ctx.active_body()

        if body is not None:
            sk = body.newObject("Sketcher::SketchObject", "Sketch")
        else:
            sk = doc.addObject("Sketcher::SketchObject", "Sketch")
        sup = _support_prop(sk)

        offset = float(a.get("offset") or 0.0)
        if a.get("attach_object"):
            target = ctx.get_shape_obj(a["attach_object"])
            if not a.get("attach_face"):
                raise ToolError("attach_face is required with attach_object")
            target = _face_owner(target)
            face = parse_subelements([a["attach_face"]], "Face")[0]
            try:
                f = target.Shape.getElement(face)
            except Exception:
                raise ToolError("%s has no %s" % (target.Name, face))
            if type(f.Surface).__name__ != "Plane":
                raise ToolError("%s is not planar; sketches need a planar face" % face)
            _check_no_cycle(sk, target)
            setattr(sk, sup, (target, [face]))
            sk.MapMode = "FlatFace"
            if offset:
                sk.AttachmentOffset = App.Placement(App.Vector(0, 0, offset), App.Rotation())
        else:
            place_on_plane(ctx, sk, a["plane"], offset, body)

        geo = add_geometry(ctx, sk, a.get("geometry") or [])
        cons = add_constraints(ctx, sk, a.get("constraints") or [])
        if a.get("label"):
            sk.Label = a["label"]
        doc.recompute()
        report = sketch_report(ctx, sk)
        report.update({"created": sk.Name, "label": sk.Label, "body": body.Name if body is not None else None, "added": geo,
                       "constraints_added": cons})
        return report

    @reg.tool(
        "edit_sketch",
        """
        Modify an existing sketch: add geometry and constraints, change dimensional constraint values,
        or delete geometry/constraints by index (deletions are applied first, highest index first).
        """,
        {
            "sketch": string("Sketch name or label."),
            # the item fields are explained in create_sketch's definition, sent alongside
            "add_geometry": array(without_descriptions(GEOMETRY_ITEM), "Geometry to add (items as in create_sketch)."),
            "add_constraints": array(without_descriptions(CONSTRAINT_ITEM), "Constraints to add (as in create_sketch)."),
            "set_values": array(
                {
                    "type": "object",
                    "properties": {
                        "constraint": integer("Constraint index."),
                        "value": num("New value (mm, or degrees for angles)."),
                    },
                    "required": ["constraint", "value"],
                },
                "Change dimensional constraint values.",
            ),
            "delete_constraints": array({"type": "integer"}, "Constraint indices to delete."),
            "delete_geometry": array({"type": "integer"}, "Geometry indices to delete."),
        },
        required=["sketch"],
        mutates=True,
        category="sketch",
    )
    def edit_sketch(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        sk = ctx.get(a["sketch"])
        if not sk.TypeId.startswith("Sketcher::"):
            raise ToolError("%s is not a sketch" % sk.Name)
        for i in sorted(set(a.get("delete_constraints") or []), reverse=True):
            sk.delConstraint(i)
        for i in sorted(set(a.get("delete_geometry") or []), reverse=True):
            sk.delGeometry(i)
        for sv in a.get("set_values") or []:
            i = sv["constraint"]
            if i < 0 or i >= len(sk.Constraints):
                raise ToolError("no constraint %d (sketch has %d)" % (i, len(sk.Constraints)))
            ctype = sk.Constraints[i].Type
            if ctype not in _DIMENSIONAL:
                raise ToolError("constraint %d is %s, which has no value" % (i, ctype))
            unit = "deg" if ctype == "Angle" else "mm"
            sk.setDatum(i, App.Units.Quantity("%r %s" % (float(sv["value"]), unit)))
        geo = add_geometry(ctx, sk, a.get("add_geometry") or [])
        cons = add_constraints(ctx, sk, a.get("add_constraints") or [])
        ctx.active_doc().recompute()
        report = sketch_report(ctx, sk)
        report.update({"sketch": sk.Name, "added": geo, "constraints_added": cons})
        return report
