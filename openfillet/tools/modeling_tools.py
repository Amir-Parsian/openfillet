"""Solid modeling tools.

Most tools work in both FreeCAD workflows and pick the right feature type
automatically:

* **Part (CSG)** - free-standing parametric objects combined with booleans.
* **PartDesign** - a Body containing a chain of features (sketch -> Pad ->
  Pocket -> Fillet ...). When the input belongs to a Body, the PartDesign
  feature is created inside that Body.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .fc import (FreeCADContext, add_to_frame, document_placement, document_shape, element_index, feature_frame,
                 frame_placement, geo_parent, is_identity, parse_subelements, to_frame)
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string, vec3

_PRIMITIVES = {
    # kind: (Part type, PartDesign suffix, {arg: property})
    "box": ("Part::Box", "Box", {"length": "Length", "width": "Width", "height": "Height"}),
    "cylinder": ("Part::Cylinder", "Cylinder", {"radius": "Radius", "height": "Height", "angle": "Angle"}),
    "sphere": ("Part::Sphere", "Sphere", {"radius": "Radius"}),
    "cone": ("Part::Cone", "Cone", {"radius1": "Radius1", "radius2": "Radius2", "height": "Height", "angle": "Angle"}),
    "tube": ("Part::FeaturePython", None, {"radius": "OuterRadius", "inner_radius": "InnerRadius", "height": "Height"}),
    "torus": ("Part::Torus", "Torus", {"radius1": "Radius1", "radius2": "Radius2"}),
    "prism": ("Part::Prism", "Prism", {"sides": "Polygon", "radius": "Circumradius", "height": "Height"}),
    "ellipsoid": ("Part::Ellipsoid", "Ellipsoid", {"radius1": "Radius1", "radius2": "Radius2", "radius3": "Radius3"}),
    "wedge": ("Part::Wedge", "Wedge", {}),
    "plane": ("Part::Plane", None, {"length": "Length", "width": "Width"}),
    "helix": ("Part::Helix", None, {"pitch": "Pitch", "height": "Height", "radius": "Radius"}),
}

_PLACEMENT_PROPS = {
    "position": vec3("Position of the object's origin"),
    "rotation_axis": vec3("Rotation axis"),
    "rotation_angle": num("Rotation angle in degrees about rotation_axis."),
}


def is_partdesign_feature(obj) -> bool:
    return obj.TypeId.startswith("PartDesign::") and obj.TypeId != "PartDesign::Body"


def pd_base_feature(ctx: FreeCADContext, obj):
    """For PartDesign operations: (body, feature whose shape the edges/faces refer to)."""
    body = ctx.body_of(obj)
    if body is None:
        return None, None
    if obj.TypeId == "PartDesign::Body":
        tip = getattr(obj, "Tip", None)
        if tip is None:
            raise ToolError("Body %s has no features yet" % obj.Name)
        return body, tip
    return body, obj


def _new_tube(doc, a: Dict[str, Any]):
    """A tube: FreeCAD's own parametric one (the Part workbench's Create Tube)."""
    from BasicShapes import Shapes  # type: ignore

    outer, inner = float(a.get("radius") or 5.0), float(a.get("inner_radius") or 2.0)
    if not 0 < inner < outer:
        raise ToolError("a tube's inner_radius (%g) must be positive and smaller than its radius (%g)" % (inner, outer))
    obj = Shapes.addTube(doc, "Tube")
    obj.Label = "Tube"
    obj.OuterRadius, obj.InnerRadius = outer, inner
    return obj


def _face_placement(ctx: FreeCADContext, a: Dict[str, Any], inward: bool):
    """Where a primitive stands on the flat face ``on_face``, in document coordinates: its Z axis along the
    face's outward normal (into the part with ``inward``), its origin at the face's centre or where
    ``position`` meets the face, turned by ``rotation_angle`` about the normal."""
    from .assembly_tools import split_ref
    from .hole_tools import _face_axes
    from .modeling_extra import face_plane

    name, face = split_ref(a["on_face"])
    if not face.startswith("Face"):
        raise ToolError("on_face is a flat face such as 'Box:Face6', not %r" % a["on_face"])
    if a.get("rotation_axis") is not None:
        raise ToolError("with on_face, rotation_angle turns about the face's normal; leave rotation_axis out")
    point, normal = face_plane(document_shape(ctx.get_shape_obj(name)), face)
    if a.get("position") is not None:
        at = ctx.vec(a["position"])
        point = at.sub(normal * at.sub(point).dot(normal))
    u, v = (ctx.vec(x) for x in _face_axes(tuple(normal)))
    if inward:
        v, normal = v * -1.0, normal * -1.0
    m = ctx.App.Matrix(u.x, v.x, normal.x, point.x, u.y, v.y, normal.y, point.y, u.z, v.z, normal.z, point.z, 0, 0, 0, 1)
    turn = ctx.App.Rotation(ctx.App.Vector(0, 0, 1), float(a.get("rotation_angle") or 0.0))
    return ctx.App.Placement(m).multiply(ctx.App.Placement(ctx.App.Vector(), turn))


def _set_if(obj, prop: str, value: Any) -> bool:
    if hasattr(obj, prop):
        setattr(obj, prop, value)
        return True
    return False


def _set_midplane(feat, symmetric: bool) -> None:
    if not symmetric:
        return
    if not _set_if(feat, "Midplane", True):
        for value in ("Symmetric", "Symmetric to plane"):
            try:
                feat.SideType = value
                return
            except Exception:
                continue


def _set_originals(feat, objs) -> None:
    """Transformed features list their inputs in 'Originals' (<= 1.0) or 'Features' (newer)."""
    for prop in ("Originals", "Features"):
        if hasattr(feat, prop):
            setattr(feat, prop, list(objs))
            return
    raise ToolError("%s has no Originals/Features property" % feat.TypeId)


def _profile_body(ctx: FreeCADContext, profile):
    body = ctx.body_of(profile)
    return body if body is not None and body is not profile else None


def _new_in(ctx: FreeCADContext, body, type_id: str, name: str):
    if body is not None:
        return body.newObject(type_id, name)
    return ctx.active_doc().addObject(type_id, name)


def _label(obj, label: Optional[str]) -> None:
    if label:
        obj.Label = label


def _axis_vec(ctx: FreeCADContext, axis: str):
    return ctx.App.Vector(*{"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}[axis.lower()[-1]])


def _input_in(ctx: FreeCADContext, obj, frame, notes: Optional[List[str]] = None):
    """``obj`` as an input for a new Part feature in ``frame`` (see feature_frame).

    A Part feature reads its inputs' shapes in its own container's coordinates. When ``obj`` sits in a
    container that is placed differently (another App::Part or assembly, a moved Body), a static copy
    of its shape, moved into ``frame``'s coordinates, stands in for it so the feature uses it where it
    is in the document."""
    rel = to_frame(obj, frame)
    if is_identity(rel):
        return obj
    shape = document_shape(obj)
    shape.Placement = frame_placement(frame).inverse().multiply(shape.Placement)
    copy = ctx.active_doc().addObject("Part::Feature", obj.Name + "_placed")
    copy.Shape = shape
    copy.Label = obj.Label + " (placed)"
    add_to_frame(copy, frame)
    ctx.hide(copy)
    if notes is not None:
        notes.append("%s is in another, differently placed container, so a static copy of its shape (%s) was used "
                     "in its place" % (obj.Name, copy.Name))
    return copy


def _to_local(ctx: FreeCADContext, frame, point=None, direction=None):
    """A document point or direction in the local coordinates of ``frame``."""
    inv = frame_placement(frame).inverse()
    if point is not None:
        return inv.multVec(point)
    return inv.Rotation.multVec(direction)


def register(reg: ToolRegistry) -> None:
    # ------------------------------------------------------------------
    props = {
        "kind": enum("Primitive type.", list(_PRIMITIVES)),
        "length": num("Box/plane length along X (mm)."),
        "width": num("Box/plane width along Y (mm)."),
        "height": num("Height along Z (mm) for box, cylinder, cone, tube, prism, helix."),
        "radius": num("Radius (mm) for cylinder, sphere, tube (outer), prism circumradius, helix."),
        "inner_radius": num("Tube: inner radius (mm)."),
        "radius1": num("Cone bottom radius / torus major radius / ellipsoid radius (mm)."),
        "radius2": num("Cone top radius / torus minor radius / ellipsoid radius (mm)."),
        "radius3": num("Third ellipsoid radius (mm)."),
        "angle": num("Sweep angle in degrees for cylinder/cone (default 360)."),
        "sides": integer("Number of sides for a prism.", minimum=3),
        "pitch": num("Helix pitch (mm)."),
        "label": string("Display label for the new object."),
        "body": string("PartDesign mode: Body name to add the primitive to as an additive/subtractive feature."),
        "subtractive": boolean("PartDesign mode only: subtract instead of add.", default=False),
    }
    props.update(_PLACEMENT_PROPS)
    props.update({
        "on_face": string("Stand it on this flat face, 'Box:Face6': Z along the face's outward normal, at the "
                          "face's centre or where 'position' meets the face."),
        "inward": boolean("With on_face: grow into the part (default: only when subtractive)."),
        "centered": boolean("Box: centre its base on the position (default with on_face)."),
    })

    @reg.tool(
        "create_primitive",
        """
        Create a parametric solid primitive (box, cylinder, sphere, cone, tube, torus, prism, ellipsoid,
        wedge, plane, helix). Boxes grow from their position corner along +X/+Y/+Z; cylinders, cones
        and prisms stand on the XY plane centered on the position, extending along +Z. Units: mm and
        degrees. Pass 'body' to create a PartDesign additive (or subtractive) primitive inside a Body.
        """,
        props,
        required=["kind"],
        mutates=True,
        category="create",
    )
    def create_primitive(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc(create=True)
        part_type, pd_suffix, mapping = _PRIMITIVES[a["kind"]]
        if a.get("body"):
            if not pd_suffix:
                raise ToolError("%s is not available as a PartDesign primitive" % a["kind"])
            body = ctx.get(a["body"])
            if body.TypeId != "PartDesign::Body":
                raise ToolError("%s is not a PartDesign Body" % body.Name)
            type_id = "PartDesign::%s%s" % ("Subtractive" if a["subtractive"] else "Additive", pd_suffix)
            obj = body.newObject(type_id, pd_suffix)
        elif a["kind"] == "tube":
            obj = _new_tube(doc, a)
        else:
            obj = doc.addObject(part_type, a["kind"].capitalize())
        for arg, prop in mapping.items():
            if a.get(arg) is not None:
                if arg == "sides":
                    setattr(obj, prop, int(a[arg]))
                else:
                    if a[arg] <= 0 and arg not in ("angle", "radius2"):
                        raise ToolError("%s must be positive" % arg)
                    setattr(obj, prop, float(a[arg]))
        if a.get("on_face"):
            inward = a["inward"] if a.get("inward") is not None else bool(a.get("body") and a["subtractive"])
            pl = _face_placement(ctx, a, inward)
            if a.get("body"):
                pl = document_placement(body).inverse().multiply(pl)
            obj.Placement = pl
        elif a.get("inward") is not None:
            raise ToolError("inward needs on_face")
        elif a.get("position") is not None or a.get("rotation_angle") is not None:
            obj.Placement = ctx.placement(a.get("position"), a.get("rotation_axis"), a.get("rotation_angle"))
        centered = a["centered"] if a.get("centered") is not None else bool(a.get("on_face"))
        if centered and a["kind"] == "box":
            half = ctx.App.Vector(-float(obj.Length) / 2, -float(obj.Width) / 2, 0)
            obj.Placement = obj.Placement.multiply(ctx.App.Placement(half, ctx.App.Rotation()))
        _label(obj, a.get("label"))
        return {"created": ctx.later(obj)}

    # ------------------------------------------------------------------
    @reg.tool(
        "boolean",
        """
        Combine solids: union (fuse), cut (subtract tools from base) or intersection (common).
        Creates a parametric Part boolean; inputs are hidden. Works with Part objects and whole
        PartDesign Bodies.
        """,
        {
            "operation": enum("Boolean operation.", ["union", "cut", "intersection"]),
            "base": string("Base object name or label."),
            "tools": array({"type": "string"}, "Tool object names or labels (one or more).", minItems=1),
            "refine": boolean("Merge coplanar faces in the result (default true).", default=True),
            "label": string("Label for the result."),
        },
        required=["operation", "base", "tools"],
        mutates=True,
        category="modify",
    )
    def boolean_op(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        base = ctx.get_shape_obj(a["base"])
        tools = [ctx.get_shape_obj(t) for t in a["tools"]]
        for o in [base] + tools:
            ctx.check_not_replaced(o)
        op = a["operation"]
        # The result goes into the base's container, and works on the inputs where they are in the document.
        frame = feature_frame(base)
        notes: List[str] = []
        base_in = _input_in(ctx, base, frame, notes)
        tools_in = [_input_in(ctx, t, frame, notes) for t in tools]
        if op == "union":
            if len(tools) == 1:
                res = doc.addObject("Part::Fuse", "Fusion")
                res.Base, res.Tool = base_in, tools_in[0]
            else:
                res = doc.addObject("Part::MultiFuse", "Fusion")
                res.Shapes = [base_in] + tools_in
        elif op == "intersection":
            if len(tools) == 1:
                res = doc.addObject("Part::Common", "Common")
                res.Base, res.Tool = base_in, tools_in[0]
            else:
                res = doc.addObject("Part::MultiCommon", "Common")
                res.Shapes = [base_in] + tools_in
        else:
            tool = tools_in[0]
            if len(tools) > 1:
                tool = doc.addObject("Part::MultiFuse", "CutTools")
                tool.Shapes = tools_in
                add_to_frame(tool, frame)
                ctx.hide(tool)
            res = doc.addObject("Part::Cut", "Cut")
            res.Base, res.Tool = base_in, tool
        add_to_frame(res, frame)
        _set_if(res, "Refine", a["refine"])
        ctx.hide(base, *tools)
        _label(res, a.get("label"))
        doc.recompute()
        info = ctx.describe(res, detail=True)
        if op != "union" and info.get("solids") == 0:
            info["warning"] = "the result is empty - the inputs may not overlap"
        out: Dict[str, Any] = {"created": info}
        if notes:
            out["notes"] = notes
        return out

    # ------------------------------------------------------------------
    @reg.tool(
        "transform_object",
        """
        Move and/or rotate an object. 'translate' is relative; 'position' sets the absolute
        position; rotation is about rotation_axis through rotation_center (default: the object's
        current position). For PartDesign features move the whole Body; for attached objects the
        attachment offset is changed.
        """,
        {
            "object": string("Object name or label."),
            "translate": vec3("Relative move (mm)"),
            "position": vec3("Absolute position (mm)"),
            "rotation_axis": vec3("Rotation axis"),
            "rotation_angle": num("Rotation angle in degrees."),
            "rotation_center": vec3("Point the rotation axis passes through"),
        },
        required=["object"],
        mutates=True,
        category="modify",
    )
    def transform_object(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        obj = ctx.get(a["object"])
        if is_partdesign_feature(obj) and not obj.TypeId.startswith("PartDesign::Additive") and not obj.TypeId.startswith(
            "PartDesign::Subtractive"
        ):
            body = ctx.body_of(obj)
            raise ToolError("%s is a PartDesign feature; transform its Body %s instead" % (obj.Name, body.Name if body else "?"))
        attached = getattr(obj, "MapMode", "Deactivated") not in ("Deactivated", None) and hasattr(obj, "AttachmentOffset")
        prop = "AttachmentOffset" if attached else "Placement"
        if not hasattr(obj, prop):
            raise ToolError("%s cannot be transformed" % obj.Name)
        pl = getattr(obj, prop).copy() if hasattr(getattr(obj, prop), "copy") else App.Placement(getattr(obj, prop))
        # Positions are in document coordinates: work on the placement as seen there (through the containers).
        frame_pl = frame_placement(geo_parent(obj)) if prop == "Placement" else App.Placement()
        pl = frame_pl.multiply(pl)
        if a.get("position") is not None:
            pl.Base = ctx.vec(a["position"])
        if a.get("translate") is not None:
            pl.Base = pl.Base.add(ctx.vec(a["translate"]))
        if a.get("rotation_angle"):
            rot = App.Rotation(ctx.vec(a.get("rotation_axis") or (0, 0, 1)), float(a["rotation_angle"]))
            center = ctx.vec(a["rotation_center"]) if a.get("rotation_center") is not None else pl.Base
            pl = App.Placement(App.Vector(0, 0, 0), rot, center).multiply(pl)
        setattr(obj, prop, frame_pl.inverse().multiply(pl))
        if prop == "Placement":
            for g in getattr(obj, "InList", []):  # FreeCAD 1.0 keeps a grounded part's placement on its grounded joint
                if getattr(g, "ObjectToGround", None) is obj and hasattr(g, "Placement"):
                    g.Placement = obj.Placement
        return {"object": obj.Name, "changed": prop, "placement": ctx.describe_placement(pl), "result": ctx.later(obj, False)}

    # ------------------------------------------------------------------
    @reg.tool(
        "copy_object",
        """
        Duplicate an object. 'simple' (default) makes a static solid copy of the current shape;
        'parametric' duplicates the object with its parameters (and dependencies when deep=true).
        """,
        {
            "object": string("Object name or label."),
            "mode": enum("Copy type.", ["simple", "parametric"], default="simple"),
            "deep": boolean("Parametric mode: also copy dependencies (default false).", default=False),
            "translate": vec3("Move the copy by this offset (mm)"),
            "label": string("Label for the copy."),
        },
        required=["object"],
        mutates=True,
        category="create",
    )
    def copy_object(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        obj = ctx.get(a["object"])
        if a["mode"] == "simple":
            if not hasattr(obj, "Shape"):
                raise ToolError("%s has no shape to copy" % obj.Name)
            new = doc.addObject("Part::Feature", obj.Name + "_copy")
            new.Shape = document_shape(obj)  # where obj is in the document, also inside moved containers
            new.Label = obj.Label + " copy"
        else:
            new = doc.copyObject(obj, bool(a["deep"]))
            parent = geo_parent(obj)
            if parent is not None and parent.TypeId != "PartDesign::Body":
                add_to_frame(new, parent)
        if a.get("translate") is not None:
            pl = new.Placement.copy()
            pl.Base = pl.Base.add(ctx.vec(a["translate"]))
            new.Placement = pl
        _label(new, a.get("label"))
        return {"created": ctx.later(new)}

    # ------------------------------------------------------------------
    edge_props = {
        "object": string("Object (or Body) name or label."),
        "edges": array({"type": "string"}, "Edge names like Edge1, Edge5 (see get_topology)."),
        "all_edges": boolean("Use every edge of the shape.", default=False),
        "faces": array({"type": "string"}, "Also all edges of these faces."),
        "label": string("Label for the new feature."),
    }

    def _edges_for(ctx: FreeCADContext, shape_obj, a: Dict[str, Any]) -> List[str]:
        from .modeling_extra import edges_of_faces

        if a["all_edges"]:
            names = ["Edge%d" % i for i in range(1, len(shape_obj.Shape.Edges) + 1)]
        else:
            if not a.get("edges") and not a.get("faces"):
                raise ToolError("give 'edges' (e.g. ['Edge1','Edge3']), 'faces' or set all_edges=true")
            names = parse_subelements(a.get("edges") or [], "Edge")
            n = len(shape_obj.Shape.Edges)
            bad = [e for e in names if element_index(e) > n]
            if bad:
                raise ToolError("%s has only %d edges; invalid: %s" % (shape_obj.Name, n, ", ".join(bad)))
            if a.get("faces"):
                names += [e for e in edges_of_faces(shape_obj.Shape, parse_subelements(a["faces"], "Face"))
                          if e not in names]
        return names

    def _chamfer_second(a: Dict[str, Any], size: float) -> Optional[float]:
        """The second distance of an unequal chamfer (None for an equal one)."""
        from .modeling_extra import chamfer_second_distance

        return chamfer_second_distance(size, a.get("size2"), a.get("angle"))

    def _edge_feature(ctx: FreeCADContext, a: Dict[str, Any], kind: str, size: float):
        obj = ctx.get_shape_obj(a["object"])
        if size <= 0:
            raise ToolError("size must be positive")
        body, base = pd_base_feature(ctx, obj)
        if body is not None and (is_partdesign_feature(obj) or obj.TypeId == "PartDesign::Body"):
            edges = _edges_for(ctx, base, a)
            feat = body.newObject("PartDesign::" + kind, kind)
            feat.Base = (base, edges)
            if kind == "Fillet":
                feat.Radius = size
            else:
                feat.Size = size
                second = _chamfer_second(a, size)
                if second is not None:
                    if a.get("angle") is not None:
                        feat.ChamferType = "Distance and Angle"
                        feat.Angle = float(a["angle"])
                    else:
                        feat.ChamferType = "Two distances"
                        feat.Size2 = second
        else:
            ctx.check_not_replaced(obj)
            edges = _edges_for(ctx, obj, a)
            frame = feature_frame(obj)  # make it where obj is, in obj's container
            feat = ctx.active_doc().addObject("Part::" + kind, kind)
            feat.Base = _input_in(ctx, obj, frame)
            second = _chamfer_second(a, size) if kind == "Chamfer" else None
            s1, s2 = (size, size) if second is None else (size, second)
            feat.Edges = [(element_index(e), s1, s2) for e in edges]
            add_to_frame(feat, frame)
            ctx.hide(obj)
        _label(feat, a.get("label"))
        return {"created": ctx.later(feat), "edges": len(edges)}

    @reg.tool(
        "fillet",
        "Fillet (round) edges of a solid with a radius. Uses PartDesign::Fillet inside Bodies, Part::Fillet otherwise.",
        dict(edge_props, radius=num("Fillet radius (mm).")),
        required=["object", "radius"],
        mutates=True,
        category="modify",
    )
    def fillet(ctx: FreeCADContext, a: Dict[str, Any]):
        return _edge_feature(ctx, a, "Fillet", a["radius"])

    chamfer_props = dict(
        edge_props,
        size=num("Chamfer size (mm)."),
        size2=num("Size on the other face (mm)."),
        angle=num("Or: angle to the first face (deg)."),
    )

    @reg.tool(
        "chamfer",
        "Chamfer (bevel) edges of a solid by a distance. Uses PartDesign::Chamfer inside Bodies, Part::Chamfer "
        "otherwise.",
        chamfer_props,
        required=["object", "size"],
        mutates=True,
        category="modify",
    )
    def chamfer(ctx: FreeCADContext, a: Dict[str, Any]):
        return _edge_feature(ctx, a, "Chamfer", a["size"])

    # ------------------------------------------------------------------
    @reg.tool(
        "shell",
        """
        Hollow a solid into a shell of the given wall thickness, removing the listed faces to leave
        openings (e.g. the top face for a box-shaped container).
        """,
        {
            "object": string("Object (or Body) name or label."),
            "faces": array({"type": "string"}, "Faces to remove, e.g. ['Face6'] (see get_topology).", minItems=1),
            "thickness": num("Wall thickness (mm)."),
            "inward": boolean("Keep the outer dimensions and grow walls inward (default true).", default=True),
            "label": string("Label for the new feature."),
        },
        required=["object", "faces", "thickness"],
        mutates=True,
        category="modify",
    )
    def shell(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        obj = ctx.get_shape_obj(a["object"])
        faces = parse_subelements(a["faces"], "Face")
        t = float(a["thickness"])
        if t <= 0:
            raise ToolError("thickness must be positive")
        body, base = pd_base_feature(ctx, obj)
        ref_bb = (base or obj).Shape.BoundBox
        if body is not None and (is_partdesign_feature(obj) or obj.TypeId == "PartDesign::Body"):
            feat = body.newObject("PartDesign::Thickness", "Thickness")
            feat.Base = (base, faces)
            feat.Value = t
            flip_prop = "Reversed"
            _set_if(feat, "Reversed", bool(a["inward"]))
        else:
            ctx.check_not_replaced(obj)
            frame = feature_frame(obj)  # make it where obj is, in obj's container
            source = _input_in(ctx, obj, frame)
            ref_bb = source.Shape.BoundBox
            feat = doc.addObject("Part::Thickness", "Thickness")
            feat.Faces = (source, faces)
            feat.Value = -t if a["inward"] else t
            flip_prop = "Value"
            add_to_frame(feat, frame)
            ctx.hide(obj)
        doc.recompute()
        # The sign convention differs between versions/feature types: verify against the bounding box.
        try:
            grown = feat.Shape.BoundBox.DiagonalLength > ref_bb.DiagonalLength + t * 0.5
            if a["inward"] == grown:
                if flip_prop == "Value":
                    feat.Value = -feat.Value
                elif hasattr(feat, "Reversed"):
                    feat.Reversed = not feat.Reversed
                doc.recompute()
        except Exception:
            pass
        _label(feat, a.get("label"))
        return {"created": ctx.later(feat)}

    # ------------------------------------------------------------------
    @reg.tool(
        "extrude",
        """
        Extrude a closed sketch (or face) into a solid along its normal: a Pad in a Body, otherwise a
        Part Extrusion.
        """,
        {
            "profile": string("Sketch (or face object) name or label."),
            "length": num("Extrusion length (mm)."),
            "symmetric": boolean("Extrude half the length to each side.", default=False),
            "reversed": boolean("Extrude opposite to the sketch normal.", default=False),
            "direction": vec3("Custom direction vector"),
            "taper": num("Taper (deg), + narrows."),
            "length2": num("Length to the other side (mm)."),
            "up_to_face": string("Or: face to reach, 'Face6' (Body tip) or 'Plate.Face6'."),
            "label": string("Label for the new feature."),
        },
        required=["profile"],
        mutates=True,
        category="create",
    )
    def extrude(ctx: FreeCADContext, a: Dict[str, Any]):
        from .modeling_extra import check_extent, distance_to_face, set_two_sides, split_face_ref, tapered_side

        doc = ctx.active_doc()
        profile = ctx.get(a["profile"])
        check_extent(a, "length")
        length = float(a.get("length") or 0.0)
        body = _profile_body(ctx, profile)
        notes: List[str] = []
        if a.get("up_to_face") and body is None:
            length, flip = distance_to_face(ctx, profile, a, notes)
            a = dict(a, reversed=bool(a["reversed"]) != flip)
        if body is not None:
            tip = body.Tip  # newObject makes the new feature the tip
            feat = body.newObject("PartDesign::Pad", "Pad")
            feat.Profile = profile
            if a.get("up_to_face"):
                feat.Type = "UpToFace"
                owner, face = split_face_ref(a["up_to_face"])
                target = ctx.get_shape_obj(owner) if owner else tip
                if target is None:
                    raise ToolError("the Body has no solid yet to extrude up to; write up_to_face as 'Object.FaceN'")
                feat.UpToFace = (target, [face])
            else:
                feat.Length = length
            _set_midplane(feat, a["symmetric"])
            if a.get("length2"):
                set_two_sides(feat, float(a["length2"]))
            feat.Reversed = bool(a["reversed"])
            if a.get("direction") is not None:
                _set_if(feat, "UseCustomVector", True)
                _set_if(feat, "Direction", ctx.vec(a["direction"]))
            if a.get("taper"):
                tapered_side(ctx, feat, float(a["taper"]), two_sides=bool(a.get("length2")))
        else:
            frame = feature_frame(profile)  # make it where the profile is, in its container
            feat = doc.addObject("Part::Extrusion", "Extrude")
            feat.Base = _input_in(ctx, profile, frame)
            add_to_frame(feat, frame)
            if a.get("direction") is not None:
                feat.DirMode = "Custom"
                feat.Dir = _to_local(ctx, frame, direction=ctx.vec(a["direction"]))
            else:
                feat.DirMode = "Normal"
            feat.LengthFwd = length
            feat.Solid = True
            feat.Symmetric = bool(a["symmetric"])
            feat.Reversed = bool(a["reversed"])
            if a.get("length2"):
                feat.LengthRev = float(a["length2"])
            if a.get("taper"):
                # a symmetric Part::Extrusion makes its reverse half with TaperAngleRev
                tapered_side(ctx, feat, float(a["taper"]), two_sides=bool(a.get("length2")) or bool(a["symmetric"]))
        ctx.hide(profile)
        _label(feat, a.get("label"))
        out: Dict[str, Any] = {"created": ctx.later(feat)}
        if notes:
            out["notes"] = notes
        return out

    # ------------------------------------------------------------------
    @reg.tool(
        "pocket",
        """
        Cut a closed sketch into a solid. Inside a Body this is a PartDesign Pocket (cuts against the
        sketch normal by default). Outside a Body give 'target': the sketch is extruded and subtracted
        from the target with a boolean cut.
        """,
        {
            "profile": string("Sketch name or label."),
            "depth": num("Cut depth (mm); ignored when through_all is true."),
            "through_all": boolean("Cut through the whole part.", default=False),
            "reversed": boolean("Cut in the other direction.", default=False),
            "symmetric": boolean("Cut to both sides of the sketch plane.", default=False),
            "up_to_face": string("Or: face to reach, 'Face6' (tip, target) or 'Plate.Face6'."),
            "target": string("Part workflow only: object to cut from."),
            "label": string("Label for the new feature."),
        },
        required=["profile"],
        mutates=True,
        category="modify",
    )
    def pocket(ctx: FreeCADContext, a: Dict[str, Any]):
        from .modeling_extra import split_face_ref

        doc = ctx.active_doc()
        profile = ctx.get(a["profile"])
        if not a["through_all"] and not a.get("depth") and not a.get("up_to_face"):
            raise ToolError("give a depth, up_to_face or set through_all=true")
        body = _profile_body(ctx, profile)
        if body is not None:
            tip = body.Tip  # newObject makes the new feature the tip
            feat = body.newObject("PartDesign::Pocket", "Pocket")
            feat.Profile = profile
            if a.get("up_to_face"):
                feat.Type = "UpToFace"
                owner, face = split_face_ref(a["up_to_face"])
                target = ctx.get_shape_obj(owner) if owner else tip
                if target is None:
                    raise ToolError("write up_to_face as 'Object.FaceN': the object the face belongs to")
                feat.UpToFace = (target, [face])
            elif a["through_all"]:
                feat.Type = "ThroughAll"
            else:
                feat.Length = float(a["depth"])
            _set_midplane(feat, a["symmetric"])
            feat.Reversed = bool(a["reversed"])
            ctx.hide(profile)
            _label(feat, a.get("label"))
            return {"created": ctx.later(feat)}
        if not a.get("target"):
            raise ToolError("%s is not in a Body; give 'target' (the object to cut from)" % profile.Name)
        target = ctx.get_shape_obj(a["target"])
        ctx.check_not_replaced(target)
        if a.get("up_to_face"):
            from .modeling_extra import distance_to_face

            depth, flip = distance_to_face(ctx, profile, a, default_owner=a["target"])
            # the pocket cuts against the sketch normal: a face on the normal's side needs reversed
            a = dict(a, depth=depth, through_all=False, symmetric=False, reversed=not flip)
        frame = feature_frame(target)  # cut where the target is, in its container
        tool = doc.addObject("Part::Extrusion", "PocketTool")
        tool.Base = profile
        add_to_frame(tool, feature_frame(profile))
        tool.DirMode = "Normal"
        tool.Solid = True
        if a["through_all"]:
            tool.LengthFwd = max(target.Shape.BoundBox.DiagonalLength * 2.0, 1.0)
            tool.Symmetric = True
        else:
            tool.LengthFwd = float(a["depth"])
            tool.Symmetric = bool(a["symmetric"])
            # like a PartDesign pocket: cut against the sketch normal unless reversed
            tool.Reversed = not a["reversed"]
        notes: List[str] = []
        if not is_identity(to_frame(tool, frame)):
            doc.recompute()  # the tool's shape, to place it in the target's container
        cut = doc.addObject("Part::Cut", "Pocket")
        cut.Base, cut.Tool = _input_in(ctx, target, frame, notes), _input_in(ctx, tool, frame, notes)
        add_to_frame(cut, frame)
        _set_if(cut, "Refine", True)
        ctx.hide(profile, tool, target)
        _label(cut, a.get("label"))
        doc.recompute()
        info = ctx.describe(cut, detail=True)
        if target.Shape.Volume and abs(cut.Shape.Volume - target.Shape.Volume) < 1e-9:
            info["warning"] = "nothing was removed - the cut does not intersect the target; try reversed=true"
        out: Dict[str, Any] = {"created": info}
        if notes:
            out["notes"] = notes
        return out

    # ------------------------------------------------------------------
    @reg.tool(
        "revolve",
        """
        Revolve a sketch around an axis (lathe-like). Inside a Body this creates a PartDesign
        Revolution, or a Groove when subtractive=true. axis: 'sketch_v' / 'sketch_h' (the sketch's
        own vertical/horizontal axis) or 'x'/'y'/'z' (global / body origin axes).
        """,
        {
            "profile": string("Sketch name or label."),
            "axis": enum("Axis of revolution.", ["sketch_v", "sketch_h", "x", "y", "z"]),
            "angle": num("Angle in degrees (default 360).", default=360.0),
            "subtractive": boolean("PartDesign only: cut (Groove) instead of add.", default=False),
            "label": string("Label for the new feature."),
        },
        required=["profile", "axis"],
        mutates=True,
        category="create",
    )
    def revolve(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        doc = ctx.active_doc()
        profile = ctx.get(a["profile"])
        axis = a["axis"]
        body = _profile_body(ctx, profile)
        if body is not None:
            feat = body.newObject("PartDesign::Groove" if a["subtractive"] else "PartDesign::Revolution",
                                  "Groove" if a["subtractive"] else "Revolution")
            feat.Profile = profile
            if axis.startswith("sketch_"):
                feat.ReferenceAxis = (profile, ["V_Axis" if axis == "sketch_v" else "H_Axis"])
            else:
                feat.ReferenceAxis = (ctx.origin_feature(body, axis.upper() + "_Axis"), [""])
            feat.Angle = float(a["angle"])
        else:
            if a["subtractive"]:
                raise ToolError("subtractive revolve needs a sketch inside a Body; otherwise revolve and use boolean cut")
            frame = feature_frame(profile)  # make it where the profile is, in its container
            feat = doc.addObject("Part::Revolution", "Revolve")
            feat.Source = _input_in(ctx, profile, frame)
            add_to_frame(feat, frame)
            # the axis in the container's coordinates
            pl = frame_placement(frame).inverse().multiply(document_placement(profile))
            if axis == "sketch_v":
                feat.Axis = pl.Rotation.multVec(App.Vector(0, 1, 0))
                feat.Base = pl.Base
            elif axis == "sketch_h":
                feat.Axis = pl.Rotation.multVec(App.Vector(1, 0, 0))
                feat.Base = pl.Base
            else:
                feat.Axis = _to_local(ctx, frame, direction=_axis_vec(ctx, axis))
                feat.Base = _to_local(ctx, frame, point=App.Vector(0, 0, 0))
            feat.Angle = float(a["angle"])
            feat.Solid = True
        ctx.hide(profile)
        _label(feat, a.get("label"))
        return {"created": ctx.later(feat)}

    # ------------------------------------------------------------------
    @reg.tool(
        "pattern",
        """
        Repeat an object or PartDesign feature: linear (a row, or a grid with count2), polar (around an
        axis) or mirror (across a plane through 'center'). In a Body: Linear/PolarPattern, Mirrored
        (axes and planes through the Body origin); otherwise Draft arrays or a Part mirror.
        """,
        {
            "object": string("Object or PartDesign feature name or label."),
            "kind": enum("Pattern type.", ["linear", "polar", "mirror"]),
            "count": integer("Total number of instances including the original (linear/polar).", minimum=2),
            "spacing": num("Linear: distance between neighbours (mm)."),
            "direction": enum("Linear: direction axis.", ["x", "y", "z"]),
            "axis": enum("Polar: rotation axis.", ["x", "y", "z"]),
            "angle": num("Polar: total angle in degrees (default 360).", default=360.0),
            "center": vec3("Polar axis point / mirror plane point (default origin)"),
            "plane": enum("Mirror: plane to mirror across.", ["XY", "XZ", "YZ"]),
            "count2": integer("Grid rows.", minimum=2),
            "spacing2": num("Row spacing (mm)."),
            "direction2": enum("Row direction.", ["x", "y", "z"]),
            "mirror_face": string("Or: planar face to mirror across."),
            "join": boolean("Mirror outside a Body: fuse the mirror image with the original.", default=False),
            "label": string("Label for the result."),
        },
        required=["object", "kind"],
        mutates=True,
        category="create",
    )
    def pattern(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        doc = ctx.active_doc()
        obj = ctx.get(a["object"])
        kind = a["kind"]
        if kind in ("linear", "polar") and not a.get("count"):
            raise ToolError("count is required for %s patterns" % kind)
        if kind == "linear" and (not a.get("spacing") or not a.get("direction")):
            raise ToolError("linear patterns need spacing and direction")
        if kind == "polar" and not a.get("axis"):
            raise ToolError("polar patterns need an axis")
        if kind == "mirror" and not a.get("plane") and not a.get("mirror_face"):
            raise ToolError("mirror needs a plane (XY, XZ or YZ) or a mirror_face")
        grid = kind == "linear" and bool(a.get("count2"))
        if grid and (not a.get("spacing2") or not a.get("direction2")):
            raise ToolError("a linear grid needs count2, spacing2 and direction2")
        if grid and a["direction2"] == a["direction"]:
            raise ToolError("direction2 must differ from direction")
        center = ctx.vec(a.get("center"))

        if is_partdesign_feature(obj):
            body = ctx.body_of(obj)
            if grid:
                from .modeling_extra import pd_grid

                feat = pd_grid(ctx, body, obj, a)
            elif kind == "linear":
                feat = body.newObject("PartDesign::LinearPattern", "LinearPattern")
                _set_originals(feat, [obj])
                feat.Direction = (ctx.origin_feature(body, a["direction"].upper() + "_Axis"), [""])
                feat.Length = float(a["spacing"]) * (a["count"] - 1)
                feat.Occurrences = a["count"]
            elif kind == "polar":
                feat = body.newObject("PartDesign::PolarPattern", "PolarPattern")
                _set_originals(feat, [obj])
                feat.Axis = (ctx.origin_feature(body, a["axis"].upper() + "_Axis"), [""])
                feat.Angle = float(a["angle"])
                feat.Occurrences = a["count"]
            else:
                feat = body.newObject("PartDesign::Mirrored", "Mirrored")
                _set_originals(feat, [obj])
                if a.get("mirror_face"):
                    feat.MirrorPlane = (obj, parse_subelements([a["mirror_face"]], "Face"))
                else:
                    feat.MirrorPlane = (ctx.origin_feature(body, a["plane"].upper() + "_Plane"), [""])
            # Body.newObject only moves the Tip to features it sees as solid, and a pattern with no
            # Originals yet looks like a MultiTransform member, so the Tip stays on the previous
            # feature and the Body (and any export) would ignore the pattern. Make it the Tip.
            if body.Tip is not feat:
                body.Tip = feat
            _label(feat, a.get("label"))
            return {"created": ctx.later(feat)}

        ctx.check_not_replaced(obj)
        # Make the pattern where obj is, in its container; axes, directions and points are document ones.
        frame = feature_frame(obj)
        source = _input_in(ctx, obj, frame)
        local_center = _to_local(ctx, frame, point=center)
        if kind == "mirror":
            feat = doc.addObject("Part::Mirroring", "Mirror")
            feat.Source = source
            if a.get("mirror_face"):
                from .modeling_extra import face_plane

                center, normal = face_plane(document_shape(obj), a["mirror_face"])
                local_center = _to_local(ctx, frame, point=center)
            else:
                normal = {"XY": App.Vector(0, 0, 1), "XZ": App.Vector(0, 1, 0), "YZ": App.Vector(1, 0, 0)}[a["plane"]]
            feat.Normal = _to_local(ctx, frame, direction=normal)
            feat.Base = local_center
            add_to_frame(feat, frame)
            if a["join"]:
                whole = doc.addObject("Part::Fuse", "Fusion")
                whole.Base, whole.Tool = source, feat
                _set_if(whole, "Refine", True)
                add_to_frame(whole, frame)
                ctx.hide(obj, feat)
                _label(whole, a.get("label"))
                return {"created": ctx.later(whole)}
            _label(feat, a.get("label"))
            return {"created": ctx.later(feat), "note": "the original is kept; fuse them with boolean union if needed"}

        try:
            import Draft  # type: ignore
        except Exception:
            Draft = None
        if Draft is not None:
            if kind == "linear":
                step = _to_local(ctx, frame, direction=_axis_vec(ctx, a["direction"])) * float(a["spacing"])
                step2 = (_to_local(ctx, frame, direction=_axis_vec(ctx, a["direction2"])) * float(a["spacing2"])
                         if grid else App.Vector(0, 1, 0))
                feat = Draft.make_ortho_array(source, v_x=step, v_y=step2, v_z=App.Vector(0, 0, 1),
                                              n_x=a["count"], n_y=a["count2"] if grid else 1, n_z=1, use_link=False)
            else:
                feat = Draft.make_polar_array(source, number=a["count"], angle=float(a["angle"]), center=local_center,
                                              use_link=False)
                feat.Axis = _to_local(ctx, frame, direction=_axis_vec(ctx, a["axis"]))
            _set_if(feat, "Fuse", True)
            add_to_frame(feat, frame)
        else:  # static fallback without Draft
            import Part  # type: ignore

            total = float(a["angle"])
            step_angle = total / a["count"] if abs(total - 360.0) < 1e-9 else total / (a["count"] - 1)
            shapes = []
            for i in range(a["count"]):
                for j in range(a["count2"] if grid else 1):
                    s = document_shape(obj)
                    if kind == "linear":
                        s.translate(_axis_vec(ctx, a["direction"]) * (float(a["spacing"]) * i))
                        if grid:
                            s.translate(_axis_vec(ctx, a["direction2"]) * (float(a["spacing2"]) * j))
                    else:
                        s.rotate(center, _axis_vec(ctx, a["axis"]), step_angle * i)
                    shapes.append(s)
            feat = doc.addObject("Part::Feature", "Array")
            feat.Shape = Part.makeCompound(shapes)  # in document coordinates, at the top level
            ctx.hide(obj)
        _label(feat, a.get("label"))
        return {"created": ctx.later(feat)}

    # ------------------------------------------------------------------
    @reg.tool(
        "create_body",
        "Create a PartDesign Body (one parametric part: a chain of pads, pockets, holes and fillets) and make it "
        "active.",
        {"label": string("Label for the Body.")},
        mutates=True,
        category="create",
    )
    def create_body(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc(create=True)
        body = doc.addObject("PartDesign::Body", "Body")
        _label(body, a.get("label"))
        if ctx.Gui is not None:
            try:
                ctx.Gui.ActiveDocument.ActiveView.setActiveObject("pdbody", body)
            except Exception:
                pass
        return {"created": {"name": body.Name, "label": body.Label}}

    # ------------------------------------------------------------------
    @reg.tool(
        "loft",
        "Loft a solid through two or more closed profiles (sketches) in order, e.g. a square into a circle.",
        {
            "profiles": array({"type": "string"}, "Profile sketches in order.", minItems=2),
            "ruled": boolean("Straight (ruled) faces between profiles.", default=False),
            "closed": boolean("Connect the last profile back to the first.", default=False),
            "label": string("Label for the result."),
        },
        required=["profiles"],
        mutates=True,
        category="create",
    )
    def loft(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        profs = [ctx.get(p) for p in a["profiles"]]
        body = _profile_body(ctx, profs[0])
        if body is not None:
            feat = body.newObject("PartDesign::AdditiveLoft", "AdditiveLoft")
            feat.Profile = profs[0]
            feat.Sections = profs[1:]
        else:
            frame = feature_frame(profs[0])  # make it where the profiles are, in their container
            feat = doc.addObject("Part::Loft", "Loft")
            feat.Sections = [_input_in(ctx, p, frame) for p in profs]
            add_to_frame(feat, frame)
            feat.Solid = True
        feat.Ruled = bool(a["ruled"])
        feat.Closed = bool(a["closed"])
        ctx.hide(*profs)
        _label(feat, a.get("label"))
        return {"created": ctx.later(feat)}

    @reg.tool(
        "sweep",
        "Sweep a closed profile along a path (sketch, wire or edge object) into a solid: pipes, rails, bent rods.",
        {
            "profile": string("Profile sketch name or label."),
            "path": string("Path object name or label."),
            "frenet": boolean("Use a Frenet frame (good for helices).", default=False),
            "label": string("Label for the result."),
        },
        required=["profile", "path"],
        mutates=True,
        category="create",
    )
    def sweep(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        prof = ctx.get(a["profile"])
        path = ctx.get_shape_obj(a["path"])
        body = _profile_body(ctx, prof)
        edges = ["Edge%d" % i for i in range(1, len(path.Shape.Edges) + 1)]
        if body is not None:
            feat = body.newObject("PartDesign::AdditivePipe", "AdditivePipe")
            feat.Profile = prof
            feat.Spine = (path, edges)
            if a["frenet"]:
                _set_if(feat, "Mode", "Frenet")
        else:
            frame = feature_frame(prof)  # make it where the profile is, in its container
            feat = doc.addObject("Part::Sweep", "Sweep")
            feat.Sections = [_input_in(ctx, prof, frame)]
            feat.Spine = (_input_in(ctx, path, frame), edges)
            add_to_frame(feat, frame)
            feat.Solid = True
            feat.Frenet = bool(a["frenet"])
        ctx.hide(prof, path)
        _label(feat, a.get("label"))
        return {"created": ctx.later(feat)}
