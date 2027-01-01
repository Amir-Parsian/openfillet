"""Pockets for the hardware of 3D printed parts: ``hardware_pocket`` cuts holes for brass heat-set
inserts, hexagon nut traps (open at the face, or buried with a slot to slide the nut in from the
side) and pockets for disc magnets into a planar face, at given positions.

Each cut records what it is for as JSON in a ``CopilotPockets`` property (kind, size, depths, axis,
positions), like ``hole`` records ``CopilotHoles``; ``fasten`` reads it and puts the insert and its
screw, the nut and its screw, or the magnet in. Sizes come from :mod:`part_tables` (vendor tables
for inserts, ISO 4032 / ASME nuts plus a print clearance). Depths are measured from the face along
its inward normal.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional

from . import part_tables as pt
from .fc import FreeCADContext, add_to_frame, feature_frame, frame_placement, geo_parent, parse_subelements, r, rv
from .modeling_tools import _input_in, _label, _set_if, is_partdesign_feature, pd_base_feature
from .registry import ToolError, ToolRegistry, array, enum, num, string, vec3

PROPERTY = "CopilotPockets"
PLANE_TOLERANCE = 0.05  # mm: positions this far from the face's plane are refused (as hole does)
FEATURE_NAMES = {"heat_set_insert": "InsertPockets", "nut_trap": "NutTraps", "magnet": "MagnetPockets",
                 "keyway": "Keyway"}


def _mm(x: float) -> str:
    return ("%.3f" % x).rstrip("0").rstrip(".")


# --------------------------------------------------------------------------------------------
# geometry
# --------------------------------------------------------------------------------------------

def _revolve(App, Part, profile):
    pts = [App.Vector(x, 0, z) for x, z in profile]
    pts.append(pts[0])
    return Part.Face(Part.makePolygon(pts)).revolve(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 360)


def _hexagon(across_flats: float):
    R = across_flats / math.sqrt(3.0)  # the nut's own hexagon (standard_parts.nut_shape): flats normal to X
    return [(R * math.cos(math.radians(30 + 60 * i)), R * math.sin(math.radians(30 + 60 * i))) for i in range(6)]


def _prism(App, Part, points, z0: float, z1: float):
    pts = [App.Vector(x, y, z0) for x, y in points]
    pts.append(pts[0])
    return Part.Face(Part.makePolygon(pts)).extrude(App.Vector(0, 0, z1 - z0))


def pocket_tool(App, Part, spec: Dict[str, Any], through: float):
    """One pocket's cutting solid in its local frame: +Z into the material from the face at z=0, local X
    across the hexagon's flats; it starts 1 mm above the face. ``through`` is the length of a through hole."""
    over = 1.0
    if spec["kind"] in ("heat_set_insert", "magnet"):
        R, D = spec["drill_diameter"] / 2.0, spec["depth"]
        c = spec.get("chamfer") or 0.0
        if c > 0:
            prof = [(0, -over), (R + c + over, -over), (R + c, 0), (R, c), (R, D), (0, D)]
        else:
            prof = [(0, -over), (R, -over), (R, D), (0, D)]
        return _revolve(App, Part, prof)
    p0, p1 = spec["pocket_start"], spec["pocket_end"]
    hex_from = -over if p0 <= 0 else p0
    shape = _prism(App, Part, _hexagon(spec["across_flats"]), hex_from, p1)
    depth = through if spec["depth"] == "through_all" else float(spec["depth"])
    rc = spec["drill_diameter"] / 2.0
    shape = shape.fuse(Part.makeCylinder(rc, depth + over, App.Vector(0, 0, -over), App.Vector(0, 0, 1)))
    if spec.get("slot"):
        half = spec["across_flats"] / 2.0
        box = Part.makeBox(2 * half, through, p1 - hex_from, App.Vector(-half, 0, hex_from))
        shape = shape.fuse(box)
    return shape.removeSplitter()


# --------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------

def _points_on_face(ctx: FreeCADContext, obj, face, face_name: str, positions: List[List[float]]):
    """(inward axis, points projected onto the face). Points off the face are refused."""
    center = face.CenterOfMass
    u, v = face.Surface.parameter(center)
    normal = face.normalAt(u, v)
    normal.normalize()
    bb = face.BoundBox
    tol = max(1e-4, bb.DiagonalLength * 1e-7)
    span = "The face spans x %s..%s, y %s..%s, z %s..%s" % (_mm(bb.XMin), _mm(bb.XMax), _mm(bb.YMin), _mm(bb.YMax),
                                                           _mm(bb.ZMin), _mm(bb.ZMax))
    points = []
    for i, pos in enumerate(positions, start=1):
        p = ctx.vec(pos)
        off = p.sub(center).dot(normal)
        if abs(off) > PLANE_TOLERANCE:
            raise ToolError("position %d %s is %s mm from the plane of %s of %s, so it is not on that face. %s. Face "
                            "names change after every feature: look the face up again with get_topology"
                            % (i, rv(p, 3), _mm(abs(off)), face_name, obj.Name, span))
        q = p - normal * off
        if not face.isInside(q, tol, True):
            raise ToolError("position %d %s is not on %s of %s. %s" % (i, rv(p, 3), face_name, obj.Name, span))
        points.append(q)
    return normal * -1.0, points


def _x_axis(App, w, slot_direction, angle: float):
    """Local X of the pockets (across the hexagon's flats); with a slot, local Y runs along the slot."""
    if slot_direction is not None:
        s = App.Vector(*slot_direction)
        s = s - w * s.dot(w)
        if s.Length < 1e-6:
            raise ToolError("slot_direction must not be along the pocket's axis; give a direction in the face")
        s.normalize()
        return s.cross(w)  # x = y cross z
    ref = App.Vector(1, 0, 0) if abs(w.x) < 0.9 else App.Vector(0, 1, 0)
    x = ref - w * ref.dot(w)
    x.normalize()
    if angle:
        x = App.Rotation(w, float(angle)).multVec(x)
    return x


def _warnings(Part, shape, face, face_name: str, points, w, spec: Dict[str, Any]) -> List[str]:
    out = []
    R = spec["outer_radius"]
    wall = spec.get("min_wall") or 0.0
    for i, p in enumerate(points, start=1):
        vert = Part.Vertex(p)
        try:
            d = min(vert.distToShape(wire)[0] for wire in face.Wires)
        except Exception:
            continue
        if d < R - 1e-6:
            out.append("pocket %d reaches %s mm past the edge of %s" % (i, _mm(R - d), face_name))
        elif wall and d < R + wall - 1e-6:
            out.append("pocket %d leaves a %s mm wall to the edge of %s; the insert maker asks for at least %s mm"
                       % (i, _mm(d - R), face_name, _mm(wall)))
        if spec["kind"] in ("heat_set_insert", "magnet"):
            if not shape.isInside(p + w * (spec["depth"] + 0.3), 1e-6, True):
                out.append("pocket %d (%s mm deep) breaks through the part or into a cavity" % (i, _mm(spec["depth"])))
    for i in range(len(points)):
        for j in range(i + 1, len(points)):
            if (points[i] - points[j]).Length < 2 * R - 1e-6:
                out.append("pockets %d and %d overlap" % (i + 1, j + 1))
    return out


def _cut(ctx: FreeCADContext, obj, solid, kind: str, label: Optional[str], op: str = "Cut"):
    """Cut a tool solid (document coordinates) from a Body (PartDesign::Boolean) or a Part solid (Part::Cut);
    with op 'Fuse', add it (Part::Fuse)."""
    doc = ctx.active_doc()
    body, _base = pd_base_feature(ctx, obj)
    tool = doc.addObject("Part::Feature", "PocketTool")
    tool.Shape = solid
    if body is not None and (obj.TypeId == "PartDesign::Body" or is_partdesign_feature(obj)):
        feat = body.newObject("PartDesign::Boolean", FEATURE_NAMES.get(kind, kind))
        feat.addObjects([tool])
        # FreeCAD 1.0 moves the tool into the Body (Body coordinates); later versions keep it outside.
        if geo_parent(tool) is not None:
            tool.Placement = frame_placement(body).inverse().multiply(tool.Placement)
        feat.Type = op
        ctx.hide(tool)
        _label(feat, label)
        doc.recompute()
        if feat.BaseFeature is None:
            raise ToolError("the new feature has no base feature in %s" % body.Name)
        return feat, feat.BaseFeature.Shape, "PartDesign"
    ctx.check_not_replaced(obj)
    frame = feature_frame(obj)
    tool.Placement = frame_placement(frame).inverse().multiply(tool.Placement)
    add_to_frame(tool, frame)
    feat = doc.addObject("Part::" + op, FEATURE_NAMES.get(kind, kind))
    feat.Base, feat.Tool = _input_in(ctx, obj, frame), tool
    add_to_frame(feat, frame)
    _set_if(feat, "Refine", True)
    ctx.hide(obj, tool)
    _label(feat, label)
    doc.recompute()
    return feat, feat.Base.Shape, "Part"


# --------------------------------------------------------------------------------------------
# tool
# --------------------------------------------------------------------------------------------

def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "hardware_pocket",
        """
        Cut pockets for 3D printed parts' hardware into a planar face at positions: heat_set_insert
        (hole for a brass insert M2-M8, ruthex/CNC Kitchen sizes, L + 1 mm deep, optional chamfer),
        nut_trap (hex pocket for an ISO 4032 or inch hex nut plus print clearance, with a clearance
        hole: open at the face, the screw comes from the back; or buried at nut_depth with an
        optional slot to slide the nut in from the side, the screw comes from the face) or magnet
        (disc magnet 'd x h' plus clearance). Recorded, so fasten puts in the insert, nut or magnet
        and a matching screw.
        """,
        {
            "object": string("Body, PartDesign feature or Part solid."),
            "face": string("Planar face, e.g. Face6 (see get_topology)."),
            "positions": array(array({"type": "number"}, "Point [x, y, z]", minItems=3, maxItems=3),
                               "Pocket centers on the face (document coordinates).", minItems=1),
            "kind": enum("What the pocket holds.", pt.POCKET_KINDS),
            "size": string("Thread ('M3'; nut traps also inch '#8-32', '1/4-20') or magnet 'd x h' mm ('6x3')."),
            "insert_length": num("Short insert length (M3 3, M4 4, M5 5.8 mm); default standard.", minimum=0),
            "depth": num("Pocket depth (mm): insert L+1, magnet h+0.2, nut trap nut height+clearance.", minimum=0),
            "chamfer": num("Insert hole chamfer at the face (mm, 45 deg).", minimum=0, default=0.0),
            "clearance": num("Print clearance (mm): nut trap on width and height (0.2), magnet per side (0.1).",
                             minimum=0),
            "nut_depth": num("Nut trap: bury the nut this deep below the face (mm).", minimum=0),
            "slot_direction": vec3("Nut trap: slot from the nut to the part's side along this direction, to slide "
                                   "the nut in."),
            "screw_from": enum("Nut trap: side the screw comes from (default: back if open at the face, else face).",
                               ["face", "back"]),
            "hole_depth": num("Nut trap: clearance hole depth (mm; default through).", minimum=0),
            "angle": num("Nut trap: hexagon rotation about the axis (deg).", default=0.0),
            "label": string("Label for the new feature."),
        },
        required=["object", "face", "positions", "kind", "size"],
        mutates=True,
        category="modify",
    )
    def hardware_pocket(ctx: FreeCADContext, a: Dict[str, Any]):
        import Part  # type: ignore

        App = ctx.App
        kind = a["kind"]
        if kind != "nut_trap":
            for key in ("nut_depth", "slot_direction", "screw_from", "hole_depth"):
                if a.get(key) is not None:
                    raise ToolError("%s is for nut traps" % key)
        try:
            spec = pt.pocket_spec(kind, a["size"], a.get("insert_length"), a.get("depth"), a.get("chamfer"),
                                  a.get("clearance"), a.get("nut_depth"), a.get("hole_depth"), a.get("screw_from"),
                                  a.get("slot_direction") is not None)
        except ValueError as exc:
            raise ToolError(str(exc))
        obj = ctx.get_shape_obj(a["object"])
        if obj.TypeId.startswith("Sketcher::") or not obj.Shape.Solids:
            raise ToolError("%s is not a solid; give a Body or a solid object" % obj.Name)
        face_name = parse_subelements([a["face"]], "Face")[0]
        shape = ctx.shape_of(obj)
        try:
            face = shape.getElement(face_name)
        except Exception:
            raise ToolError("%s has no %s (it has %d faces; see get_topology)" % (obj.Name, face_name, len(shape.Faces)))
        if type(face.Surface).__name__ != "Plane":
            raise ToolError("%s of %s is not planar; pockets need a planar face" % (face_name, obj.Name))
        w, points = _points_on_face(ctx, obj, face, face_name, a["positions"])
        x = _x_axis(App, w, a.get("slot_direction"), a.get("angle") or 0.0)
        y = w.cross(x)
        rot = App.Rotation(x, y, w, "ZXY")
        through = shape.BoundBox.DiagonalLength + 2.0
        warnings = list(spec.pop("notes"))
        warnings += _warnings(Part, shape, face, face_name, points, w, spec)
        tools = []
        for p in points:
            t = pocket_tool(App, Part, spec, through)
            t.Placement = App.Placement(p, rot)
            tools.append(t)
        solid = tools[0] if len(tools) == 1 else tools[0].fuse(tools[1:])
        feat, before, workflow = _cut(ctx, obj, solid, kind, a.get("label"))
        after = feat.Shape
        removed = before.Volume - after.Volume
        if after.isNull() or removed <= 1e-6:
            raise ToolError("the pockets removed no material; check the face and positions")
        if len(after.Solids) > len(before.Solids):
            warnings.append("the cut splits the part into %d pieces (a slot or pocket cuts it through)" %
                            len(after.Solids))
        record = dict(spec)
        record.pop("outer_radius", None)
        record.update({"object": obj.Name, "face": face_name, "axis": rv(w), "x_axis": rv(x),
                       "positions": [rv(p) for p in points]})
        if not hasattr(feat, PROPERTY):
            feat.addProperty("App::PropertyString", PROPERTY, "Copilot",
                             "Pockets for inserts, nuts or magnets recorded by OpenFillet (JSON)")
        setattr(feat, PROPERTY, json.dumps(record, separators=(",", ":")))
        out: Dict[str, Any] = {"created": ctx.describe(feat, detail=True), "workflow": workflow,
                               "count": len(points), "removed_volume": r(removed, 3)}
        for key in ("kind", "size", "insert", "nut", "magnet", "drill_diameter", "depth", "chamfer", "across_flats",
                    "pocket_start", "pocket_end", "screw_from", "slot"):
            if key in spec and spec[key] not in (None, 0.0, False):
                out[key] = r(spec[key]) if isinstance(spec[key], float) else spec[key]
        out["axis"] = rv(w)
        out["positions"] = [rv(p) for p in points]
        if kind == "nut_trap" and spec["pocket_start"] > 0 and not spec["slot"]:
            out["pause_print_at_depth"] = r(spec["pocket_start"])
        out["next"] = "fasten %s puts %s in" % (feat.Name, "the magnets" if kind == "magnet" else "the %s and matching "
                                               "screws" % ("inserts" if kind == "heat_set_insert" else "nuts"))
        if warnings:
            out["warnings"] = warnings
        return out
