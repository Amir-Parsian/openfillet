"""Sheet metal tools: create_sheet_metal, edit_sheet_metal and export_flat_pattern.

:mod:`sheet_metal` plans the part without FreeCAD; this module builds it. Every flat segment (the
base and each flange) is a face in its own (u, v) coordinates: its outline minus bend strips, reliefs,
corner squares and cutouts. Placed in 3D and extruded by the thickness it is a plate; placed in the
flat pattern it is a region of the blank. Every bend is the parent plate's end face revolved about
the bend axis (a cylindrical bend zone) in 3D, and a strip as long as the bend allowance in the flat
pattern. The plates and bends are fused into one solid; the regions and strips into one face.

The description is stored as JSON in the ``CopilotSheetMetal`` property of the folded part (a
``Part::Feature``), so edits regenerate both shapes. See docs/sheet-metal.md.
"""

from __future__ import annotations

import json
import math
import os
from typing import Any, Dict, List, Optional, Tuple

from ..drawing2d import geometry as g2
from ..drawing2d.dxf import dxf_counts, write_dxf
from ..drawing2d.svg import write_svg
from . import sheet_metal as sm
from .fc import FreeCADContext, r
from .registry import ToolError, ToolRegistry, array, boolean, enum, num, string, vec2

OUTLINE_LAYER = "OUTLINE"
BEND_LAYER = "BEND"
NOTE_LAYER = "BEND_NOTES"
COLLISION_TOLERANCE = 1e-4  # mm^3 of overlap between two plates or bends that counts as a collision


# ----------------------------------------------------------------------------------------------
# building
# ----------------------------------------------------------------------------------------------

class Built:
    def __init__(self) -> None:
        self.solid: Any = None
        self.flat: Any = None
        self.region_areas: Dict[str, float] = {}
        self.warnings: List[str] = []


def _v(App, p) -> Any:
    return App.Vector(float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0)


def _prim_face(App, Part, prim) -> Any:
    if prim[0] == "circle":
        return Part.Face(Part.Wire(Part.makeCircle(float(prim[2]), _v(App, prim[1]), App.Vector(0, 0, 1))))
    pts = [_v(App, q) for q in prim[1]]
    return Part.Face(Part.makePolygon(pts + [pts[0]]))


def _cut(face, tools) -> Any:
    if not tools:
        return face
    out = face.cut(tools)
    try:
        out = out.removeSplitter()
    except Exception:  # pragma: no cover - keep the unrefined face
        pass
    return out


def _region(App, Part, p: sm.Plan, seg: sm.Segment, warnings: List[str]) -> Optional[Any]:
    """The segment's flat region in its own (u, v) coordinates (z = 0), or None if it has no area."""
    outline = _prim_face(App, Part, ("poly", seg.outline))
    removals = [_prim_face(App, Part, prim) for _why, prims in seg.removals for prim in prims]
    region = _cut(outline, removals)
    if region.isNull() or region.Area < 1e-9:
        return None
    for cid, prims in seg.cutouts:
        tools = [_prim_face(App, Part, prim) for prim in prims]
        before = region.Area
        region = _cut(region, tools)
        if before - region.Area < 1e-9:
            raise ToolError("cutout %s removes nothing from %s: it lies outside the face's flat part (%s)" % (
                cid, seg.id, sm.flat_range_text(p, seg)))
    faces = region.Faces
    if len(faces) != 1:
        raise ToolError("the cutouts split %s into %d pieces; keep a strip of material between them" % (
            seg.id, len(faces)))
    return faces[0]


def _placement(App, origin, x, y) -> Any:
    """Placement that maps local (u, v, 0) to origin + u x + v y (x, y orthonormal)."""
    X, Y = _v(App, x), _v(App, y)
    Z = X.cross(Y)
    O = _v(App, origin)
    return App.Placement(App.Matrix(X.x, Y.x, Z.x, O.x, X.y, Y.y, Z.y, O.y, X.z, Y.z, Z.z, O.z, 0, 0, 0, 1))


def _placed(face, placement) -> Any:
    out = face.copy()
    out.Placement = placement.multiply(out.Placement)
    return out


def _up(face) -> Any:
    """``face`` with its normal along +Z: a flange's region is mirrored in the flat pattern, and faces of
    opposite orientation do not fuse into one."""
    u0, u1, v0, v1 = face.ParameterRange
    if face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0).z < 0:
        face = face.copy()
        face.reverse()
    return face


def build(ctx: FreeCADContext, p: sm.Plan) -> Built:
    """The folded solid and the flat pattern face for a plan. Raises ToolError when the part cannot be made."""
    import Part  # type: ignore

    App = ctx.App
    out = Built()
    t = p.t
    plates: List[Tuple[str, Any]] = []
    flat_faces: List[Tuple[str, Any]] = []
    for sid in p.order:
        seg = p.segments[sid]
        region = _region(App, Part, p, seg, out.warnings)
        if region is None:
            if sid == "base":
                raise ToolError("the bends take up the whole base; make the base larger or the radius smaller")
            out.region_areas[sid] = 0.0
            continue
        out.region_areas[sid] = region.Area
        face3 = _placed(region, _placement(App, seg.O, seg.D, seg.W))
        plates.append((sid, face3.extrude(_v(App, seg.Z).multiply(t))))
        flat_faces.append((sid, _up(_placed(region, _placement(App, seg.o + (0.0,), seg.d + (0.0,), seg.w + (0.0,))))))
    for b in p.bends:
        pts = [_v(App, q) for q in b.section]
        section = Part.Face(Part.makePolygon(pts + [pts[0]]))
        plates.append(("bend " + b.id, section.revolve(_v(App, b.axis_point), _v(App, b.axis_dir), b.angle)))
        zone = [_v(App, q) for q in b.flat_zone]
        flat_faces.append(("bend " + b.id, _up(Part.Face(Part.makePolygon(zone + [zone[0]])))))

    _check_collisions(plates)
    shapes = [s for _n, s in plates]
    fused = shapes[0].fuse(shapes[1:]) if len(shapes) > 1 else shapes[0]
    try:
        fused = fused.removeSplitter()
    except Exception:  # pragma: no cover
        pass
    if len(fused.Solids) != 1:
        raise ToolError("the folded part is %d separate solids, not one; check that every flange is on an edge of "
                        "the part" % len(fused.Solids))
    solid = fused.Solids[0]
    expected = sm.analytic_volume(p, out.region_areas)
    if abs(solid.Volume - expected) > max(1e-6 * expected, 1e-4):
        raise ToolError("the folded part's volume (%s mm^3) differs from its plates and bends (%s mm^3): some of them "
                        "overlap" % (_mm(solid.Volume), _mm(expected)))
    if not solid.isValid():
        solid.fix(1e-7, 1e-7, 1e-7)
        if not solid.isValid():
            raise ToolError("the folded part is not a valid solid")
    out.solid = solid

    faces = [f for _n, f in flat_faces]
    flat = faces[0].fuse(faces[1:]) if len(faces) > 1 else faces[0]
    try:
        flat = flat.removeSplitter()
    except Exception:  # pragma: no cover
        pass
    total = sum(f.Area for f in faces)
    if flat.Area < total - max(1e-6 * total, 1e-6):
        raise ToolError("the flat pattern overlaps itself by %s mm^2: flanges unfold onto each other (at an inside "
                        "corner, or ears reaching over a corner); shorten them with offset_start / offset_end"
                        % _mm(total - flat.Area))
    if len(flat.Faces) != 1:
        raise ToolError("the flat pattern is %d pieces, not one" % len(flat.Faces))
    out.flat = flat.Faces[0]
    return out


def _check_collisions(pieces: List[Tuple[str, Any]]) -> None:
    for i in range(len(pieces)):
        for j in range(i + 1, len(pieces)):
            (na, a), (nb, b) = pieces[i], pieces[j]
            if not a.BoundBox.intersect(b.BoundBox):
                continue
            try:
                vol = a.common(b).Volume
            except Exception:  # pragma: no cover - a failed boolean is not a collision
                continue
            if vol > COLLISION_TOLERANCE:
                raise ToolError("%s and %s collide (%s mm^3 overlap) in the folded part; shorten one with "
                                "offset_start / offset_end, change the angles or heights, or set corners='open'"
                                % (_name(na), _name(nb), _mm(vol)))


def _name(piece: str) -> str:
    return "the bend of " + piece[5:] if piece.startswith("bend ") else ("the base" if piece == "base" else
                                                                         "flange " + piece)


def _mm(x: float) -> str:
    return ("%.3f" % x).rstrip("0").rstrip(".")


# ----------------------------------------------------------------------------------------------
# description <-> document
# ----------------------------------------------------------------------------------------------

def stored_description(obj) -> Optional[Dict[str, Any]]:
    text = getattr(obj, sm.DESCRIPTION_PROPERTY, None)
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _store(obj, desc: Dict[str, Any]) -> None:
    if sm.DESCRIPTION_PROPERTY not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", sm.DESCRIPTION_PROPERTY, "Copilot",
                        "Sheet metal description recorded by OpenFillet (JSON); edit it with edit_sheet_metal")
    setattr(obj, sm.DESCRIPTION_PROPERTY, json.dumps(desc, separators=(",", ":"), sort_keys=True))


def sheet_metal_part(ctx: FreeCADContext, ref: str):
    """The folded part for ``ref``: the part itself, or its flat pattern object."""
    obj = ctx.get(ref)
    if stored_description(obj) is not None:
        return obj
    owner = getattr(obj, sm.FLAT_PROPERTY, None)
    if owner:
        part = ctx.active_doc().getObject(owner)
        if part is not None and stored_description(part) is not None:
            return part
    raise ToolError("%s is not a sheet metal part made with create_sheet_metal" % obj.Name)


def flat_object(ctx: FreeCADContext, part):
    for o in ctx.active_doc().Objects:
        if getattr(o, sm.FLAT_PROPERTY, None) == part.Name:
            return o
    return None


def described_plan(obj, depth: int = 0) -> Optional[sm.Plan]:
    """The plan of a sheet metal part, for ``obj`` or the object it was cut from (holes, fillets)."""
    desc = stored_description(obj)
    if desc is not None:
        try:
            return sm.plan(sm.normalize(desc))
        except ToolError:
            return None
    if depth < 5:
        for attr in ("Base", "Source"):
            src = getattr(obj, attr, None)
            if src is not None and hasattr(src, "PropertiesList"):
                return described_plan(src, depth + 1)
    return None


def _resolve_material(desc: Dict[str, Any], notes: List[str]):
    """The table material for ``desc['material']`` (or None), and its K-factor class in the description."""
    name = desc.get("material")
    if not name:
        return None
    from . import materials

    res = None
    try:
        res = materials.resolve(name, None)
    except ToolError:
        notes.append("material %r is not in the material table, so it was not assigned (the K-factor class comes "
                     "from its name)" % name)
    category = res.material.category if res is not None and res.material is not None else None
    cls = sm.material_class(category, res.name if res is not None else name) or sm.material_class(None, name)
    if cls is None:
        cls = "medium"
        notes.append("material %r: K-factors use the generic medium (mild steel) column" % name)
    desc["material_class"] = cls
    return res


def _make(ctx: FreeCADContext, desc: Dict[str, Any], part=None, label: Optional[str] = None) -> Dict[str, Any]:
    notes: List[str] = []
    desc = sm.normalize(desc)
    resolved = _resolve_material(desc, notes)
    p = sm.plan(desc)
    built = build(ctx, p)
    doc = ctx.active_doc(create=True)
    if part is None:
        part = doc.addObject("Part::Feature", "SheetMetal")
        part.Label = label or "Sheet metal part"
        part.Shape = built.solid
    else:
        pl = part.Placement
        part.Shape = built.solid
        part.Placement = pl
        if label:
            part.Label = label
    _store(part, desc)
    if resolved is not None:
        from . import materials

        materials.assign_material(part, resolved)
    flat = flat_object(ctx, part)
    if flat is None:
        flat = doc.addObject("Part::Feature", part.Name + "_Flat")
        flat.addProperty("App::PropertyString", sm.FLAT_PROPERTY, "Copilot", "The sheet metal part this is the flat "
                         "pattern of (regenerated with it)")
        setattr(flat, sm.FLAT_PROPERTY, part.Name)
        flat.Shape = built.flat
        ctx.hide(flat)
    else:
        pl = flat.Placement
        flat.Shape = built.flat
        flat.Placement = pl
    flat.Label = part.Label + " flat pattern"
    return _result(ctx, p, built, part, flat, notes)


def _result(ctx: FreeCADContext, p: sm.Plan, built: Built, part, flat, notes: List[str]) -> Dict[str, Any]:
    bb = built.flat.BoundBox
    out: Dict[str, Any] = {"created": ctx.later(part), "flat_pattern": {
        "object": flat.Name, "visible": bool(getattr(flat, "Visibility", False)),
        "size": [r(bb.XLength), r(bb.YLength)], "bbox_min": [r(bb.XMin), r(bb.YMin)], "area": r(built.flat.Area, 3),
        "flat_volume": r(built.flat.Area * p.t, 3)}}
    out.update(sm.describe_plan(p))
    out["volume"] = r(built.solid.Volume, 3)
    sb = built.solid.BoundBox
    out["size"] = [r(sb.XLength), r(sb.YLength), r(sb.ZLength)]
    allnotes = list(out.pop("notes", [])) + notes
    if allnotes:
        out["notes"] = allnotes
    if built.warnings:
        out["warnings"] = built.warnings
    return out


# ----------------------------------------------------------------------------------------------
# flat pattern export
# ----------------------------------------------------------------------------------------------

def _dxf_text(x: float, y: float, height: float, angle: float, text: str, layer: str) -> str:
    """An R12 TEXT entity, left-aligned at (x, y)."""
    def num(v: float) -> str:
        s = ("%.6f" % v).rstrip("0").rstrip(".")
        return "0" if s in ("", "-0") else s

    tags = [(0, "TEXT"), (8, layer), (10, num(x)), (20, num(y)), (30, "0"), (40, num(height)),
            (1, text.replace("\u00b0", "%%d")), (50, num(angle))]
    return "".join("%3d\n%s\n" % tg for tg in tags)


def export_flat(ctx: FreeCADContext, part, path: str, a: Dict[str, Any]) -> Dict[str, Any]:
    from .io2d import Frame, edge_entities

    App = ctx.App
    V = App.Vector
    p = sm.plan(sm.normalize(stored_description(part)))
    built = build(ctx, p)
    tol = 0.01
    frame = Frame(V(0, 0, 0), V(1, 0, 0), V(0, 1, 0), V(0, 0, 1))
    outline, approximated = edge_entities(ctx, built.flat.Edges, frame, tol, True, OUTLINE_LAYER)
    outline = g2.drop_tiny(g2.dedupe(outline), 1e-6)
    bends = [g2.Line(b.flat_line[0], b.flat_line[1], BEND_LAYER) for b in p.bends]
    box = g2.bbox(outline)
    shift = (0.0, 0.0)
    if a.get("move_to_origin", True):
        shift = (-box[0], -box[1])
        m = g2.Affine.translate(shift[0], shift[1])
        outline, bends = g2.transform_all(outline, m), g2.transform_all(bends, m)
    ext = os.path.splitext(path)[1].lower()
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    comment = "OpenFillet flat pattern of %s: thickness %s mm, millimetres" % (part.Label, _mm(p.t))
    notes_on = a.get("bend_notes", True)
    bend_rows = []
    texts = []
    for b, line in zip(p.bends, bends):
        (x0, y0), (x1, y1) = line.start, line.end
        length = math.hypot(x1 - x0, y1 - y0)
        ang = math.degrees(math.atan2(y1 - y0, x1 - x0))
        if ang > 90.0 + 1e-9 or ang <= -90.0 - 1e-9:  # keep the text readable
            ang = ang - 180.0 if ang > 0 else ang + 180.0
            (x0, y0), (x1, y1) = (x1, y1), (x0, y0)
        h = max(1.0, min(3.5, 0.08 * length))
        ca, sa = math.cos(math.radians(ang)), math.sin(math.radians(ang))
        tx, ty = x0 + ca * h - sa * h * 0.6, y0 + sa * h + ca * h * 0.6  # just above the line, near its start
        texts.append(_dxf_text(tx, ty, h, ang, b.note(), NOTE_LAYER))
        row = {"id": b.id, "note": b.note(), "direction": b.direction, "angle": r(b.angle), "inside_radius": r(b.radius),
               "k_factor": r(b.k), "bend_allowance": r(b.allowance), "bend_deduction": r(b.deduction),
               "line": [[r(line.start[0]), r(line.start[1])], [r(line.end[0]), r(line.end[1])]]}
        bend_rows.append(row)
    if ext == ".dxf":
        layers = {OUTLINE_LAYER: {"color": 7}, BEND_LAYER: {"color": 1, "linetype": "DASHED"}}
        if notes_on and texts:
            layers[NOTE_LAYER] = {"color": 3}
        text = write_dxf(outline + bends, layers, tol, comment)
        if notes_on and texts:
            marker = "  0\nENDSEC\n  0\nEOF\n"
            if text.endswith(marker):
                text = text[:-len(marker)] + "".join(texts) + marker
        written: Dict[str, int] = dxf_counts(outline + bends)
        if notes_on and texts:
            written["TEXT"] = len(texts)
        fmt = "DXF R12 (AC1009), millimetres ($INSUNITS = 4)"
        encoding = "cp1252"
    else:
        text = write_svg(outline + bends, {OUTLINE_LAYER: {"color": "#000000"},
                                           BEND_LAYER: {"color": "#d00000", "dashed": True}}, tol, comment)
        written = g2.counts(outline + bends)
        fmt = "SVG, millimetres (1 user unit = 1 mm); bend notes are only written to DXF"
        encoding = "utf-8"
    with open(path, "w", encoding=encoding, errors="replace", newline="\n") as fh:
        fh.write(text)
    out_box = g2.bbox(outline)
    diag = math.hypot(out_box[2] - out_box[0], out_box[3] - out_box[1])
    info = g2.analyze(outline, 1e-4, max(0.5, 0.01 * diag))
    result: Dict[str, Any] = {
        "exported": path, "format": fmt, "object": part.Name, "bytes": os.path.getsize(path),
        "size": [r(out_box[2] - out_box[0]), r(out_box[3] - out_box[1])],
        "base_origin_in_file": [r(shift[0]), r(shift[1])],
        "thickness": r(p.t), "area": r(built.flat.Area, 3),
        "layers": {OUTLINE_LAYER: "cut contours", BEND_LAYER: "bend centre lines (dashed)"},
        "entities": written, "contours": {"closed": info["closed"], "open": info["open"]},
        "bends": bend_rows,
    }
    if ext == ".dxf" and notes_on and texts:
        result["layers"][NOTE_LAYER] = "bend notes: id, UP/DOWN as seen in the file, angle, inside radius"
    circles = g2.circle_summary(outline)
    if circles:
        result["circles"] = circles
    if approximated:
        result["approximated_curves"] = approximated
    return result


# ----------------------------------------------------------------------------------------------
# tools
# ----------------------------------------------------------------------------------------------

def _flange_item(required: bool) -> Dict[str, Any]:
    props = {
        "id": string("Name, used by cutouts and flanges on this one (default F1, F2, ...; H1 for hems, J1 for jogs)."),
        "edge": string("Where it goes: front (y = 0), right (x = width), back (y = length) or left (x = 0) of a "
                       "rectangular base; E1, E2, ... of an outline (Ei runs from point i to point i+1); or a flange's "
                       "id for that flange's far edge."),
        "type": enum("flange (default); hem: a 180 deg fold; jog: a step of 'offset' made of two opposite bends.",
                     sm.FLANGE_TYPES),
        "height": num("flange: outside height from the parent's outer face (to the outer virtual sharp when the angle "
                      "is not 90); hem: length from the outside of the fold; jog: how far the part after the step "
                      "reaches past the edge.", minimum=0),
        "angle": num("Bend angle in degrees, 0.5 to 150 (default 90, square to the parent).", minimum=0),
        "direction": enum("up (default): toward the side of the base's top face, which is then inside the bend; down: "
                          "the other way. On a flange, up bends toward the same face: an up lip on an up flange "
                          "points inward.", sm.DIRECTIONS),
        "radius": num("Inside radius of this bend (default: the part's bend_radius).", minimum=0),
        "offset_start": num("Shorten the flange at the start of its edge, mm (default 0: run to the end, or to the "
                            "neighbouring flange's bend at a corner).", minimum=0),
        "offset_end": num("Shorten the flange at the end of its edge, mm.", minimum=0),
        "relief": enum("Bend relief where the flange ends inside its edge: rect (default), round or none.", sm.RELIEFS),
        "relief_width": num("Relief width, mm (default: thickness).", minimum=0),
        "relief_depth": num("How far the relief goes past the bend, mm (default: thickness).", minimum=0),
        "gap": num("hem: inside gap, mm (default: thickness; 0 makes a closed hem, modelled with 0.05).", minimum=0),
        "offset": num("jog: how far the sheet steps, measured between the same faces, mm.", minimum=0),
    }
    item = {"type": "object", "properties": props}
    if required:
        item["required"] = ["edge", "height"]
    return item


_CUTOUT_ITEM = {"type": "object", "properties": {
    "id": string("Name (default C1, C2, ...)."),
    "face": string("base (default) or a flange's id."),
    "shape": enum("circle (default), rect, slot or polygon.", sm.CUTOUT_SHAPES),
    "center": vec2("Centre in the face's flat coordinates: x, y on the base; on a flange u along its edge and v "
                   "from the outer virtual sharp up the flange (see faces in the result)"),
    "diameter": num("circle: diameter.", minimum=0),
    "width": num("rect: size along x / u; slot: width.", minimum=0),
    "height": num("rect: size along y / v.", minimum=0),
    "length": num("slot: overall length.", minimum=0),
    "radius": num("rect: corner radius.", minimum=0),
    "angle": num("rect, slot: rotation in degrees, counter-clockwise from the x / u axis.", ),
    "points": array(array({"type": "number"}, "[x, y]", minItems=2, maxItems=2), "polygon: corner points.",
                    minItems=3),
}}

_BEND_TABLE = array({"type": "object", "properties": {
    "thickness": num("Sheet thickness, mm.", minimum=0),
    "radius": num("Inside bend radius, mm.", minimum=0),
    "k_factor": num("K-factor for this thickness and radius.", minimum=0),
    "bend_deduction": num("Or: the bend deduction of a 90 deg bend, mm.", ),
}, "required": ["thickness", "radius"]}, "Your shop's bend table: rows of thickness, radius and k_factor (or the 90 "
    "deg bend deduction). Used when a row matches; otherwise the K-factor chart.")


def _common_props() -> Dict[str, Any]:
    return {
        "bend_radius": num("Inside bend radius, mm (default: the thickness).", minimum=0),
        "k_factor": num("K-factor (neutral fibre position, 0 to 1). Default from bend_table, else the air-bending "
                        "chart for the material and R/t: 0.33 to 0.5.", minimum=0, maximum=1),
        "material": string("Sheet material, e.g. 'aluminium 5052', 'mild steel', 'stainless 304': sets the K-factor "
                           "column and, when the table knows it, the part's material."),
        "bend_table": _BEND_TABLE,
        "corners": enum("Where two 90 deg flanges meet at a square base corner: overlap (default; the flange listed "
                        "first covers the corner) or open.", sm.CORNERS),
        "corner_gap": num("Gap between overlapping flanges at a corner, mm (default 0.2).", minimum=0),
    }


def register(reg: ToolRegistry) -> None:
    props = {
        "thickness": num("Sheet thickness, mm.", minimum=0),
        "width": num("Rectangular base: size along X, mm (from x = 0).", minimum=0),
        "length": num("Rectangular base: size along Y, mm (from y = 0).", minimum=0),
        "outline": array(array({"type": "number"}, "[x, y]", minItems=2, maxItems=2),
                         "Or a base of any polygon shape: its corner points in order, in the XY plane.", minItems=3),
    }
    props.update(_common_props())
    props.update({
        "flanges": array(_flange_item(True), "Flanges, hems and jogs on the base's edges or on other flanges' far "
                         "edges. A U channel is two flanges on opposite edges, a box four (corners close by "
                         "themselves), a C channel adds lips on the flanges."),
        "cutouts": array(_CUTOUT_ITEM, "Holes and cutouts on the base or a flange, in that face's flat coordinates; "
                         "they must stay off the bends."),
        "label": string("Label for the part."),
    })

    @reg.tool(
        "create_sheet_metal",
        """
        Make a bent sheet metal part (bracket, enclosure, cover, chassis) and its flat pattern. The base
        lies on the XY plane from z = 0 to the thickness: a rectangle 'width' x 'length' from (0, 0) or a
        polygon 'outline'; its outline is the part's outside. Flanges go on straight edges, outside face
        flush with the edge, height to the outside. Example, a U bracket 50 wide and 30 high in 2 mm
        aluminium: thickness 2, width 50, length 40, material 'aluminium', flanges [{edge: left, height: 30},
        {edge: right, height: 30}]. The result lists every bend (K-factor, bend allowance and deduction,
        bend line), the faces with their flat (u, v) axes in 3D for cutouts, the size, volume and the
        flat pattern object (hidden). Change it later with edit_sheet_metal; write the DXF with
        export_flat_pattern.
        """,
        props,
        required=["thickness"],
        mutates=True,
        category="create",
    )
    def create_sheet_metal(ctx: FreeCADContext, a: Dict[str, Any]):
        desc = _description(a)
        return _make(ctx, desc, None, a.get("label"))

    edit = {
        "object": string("The sheet metal part (or its flat pattern)."),
        "thickness": num("New sheet thickness, mm.", minimum=0),
        "width": num("New base width (rectangular base), mm.", minimum=0),
        "length": num("New base length (rectangular base), mm.", minimum=0),
        "outline": array(array({"type": "number"}, "[x, y]", minItems=2, maxItems=2), "New base outline.", minItems=3),
    }
    edit.update(_common_props())
    edit.update({
        "flanges": array(_flange_item(False), "Flanges to change (by id: only the fields given change) or add (a new "
                         "id, or no id, with edge and height)."),
        "cutouts": array(_CUTOUT_ITEM, "Cutouts to change (by id) or add."),
        "remove": array({"type": "string"}, "Ids of flanges or cutouts to remove (with what is on them)."),
        "label": string("New label."),
    })

    @reg.tool(
        "edit_sheet_metal",
        """
        Change a part made with create_sheet_metal and regenerate the folded part and its flat pattern:
        thickness, bend radius, K-factor, material, base size, or flanges and cutouts by id (change a
        flange's height or angle, add, remove). Features cut into the part afterwards follow it.
        """,
        edit,
        required=["object"],
        mutates=True,
        category="modify",
    )
    def edit_sheet_metal(ctx: FreeCADContext, a: Dict[str, Any]):
        part = sheet_metal_part(ctx, a["object"])
        old = stored_description(part)
        new, changed = sm.apply_edit(old, a)
        if not changed and not a.get("label"):
            raise ToolError("nothing to change: give the parameters to change, flanges or cutouts (by id), or remove")
        out = _make(ctx, new, part, a.get("label"))
        out = {"changed": changed, **out}
        return out

    @reg.tool(
        "export_flat_pattern",
        """
        Write the flat pattern of a sheet metal part as a 1:1 DXF (R12, mm) for laser or punch: cut
        contours on layer OUTLINE, bend centre lines on layer BEND (dashed) and bend notes (UP/DOWN as
        seen in the file, angle, inside radius) as text on BEND_NOTES. SVG is also accepted (no notes).
        The result gives the blank size, each bend line's position and the holes found.
        """,
        {
            "object": string("The sheet metal part (or its flat pattern)."),
            "path": string("Target .dxf or .svg file, e.g. 'bracket_flat.dxf'."),
            "bend_notes": boolean("Write the bend notes (DXF).", default=True),
            "move_to_origin": boolean("Move the blank's bounding box to (0, 0) (default); false keeps the base's x, y.",
                                      default=True),
            "overwrite": boolean("Replace an existing file.", default=False),
        },
        required=["object", "path"],
        category="io",
    )
    def export_flat_pattern(ctx: FreeCADContext, a: Dict[str, Any]):
        from .io_tools import resolve_path

        part = sheet_metal_part(ctx, a["object"])
        path = resolve_path(ctx, a["path"])
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".dxf", ".svg"):
            raise ToolError("export_flat_pattern writes .dxf or .svg files, not %r" % (ext or path))
        if os.path.exists(path) and not a["overwrite"]:
            raise ToolError("%s already exists; set overwrite=true to replace it" % path)
        return export_flat(ctx, part, path, a)


def _description(a: Dict[str, Any]) -> Dict[str, Any]:
    desc: Dict[str, Any] = {}
    for key in ("thickness", "bend_radius", "k_factor", "material", "bend_table", "corners", "corner_gap",
                "flanges", "cutouts"):
        if a.get(key) is not None:
            desc[key] = a[key]
    if a.get("outline"):
        if a.get("width") is not None or a.get("length") is not None:
            raise ToolError("give either width and length or an outline, not both")
        desc["base"] = {"outline": a["outline"]}
    else:
        desc["base"] = {"width": a.get("width"), "length": a.get("length")}
    return desc


def dfm_context(obj) -> Optional[Tuple[sm.Plan, Dict[str, Any]]]:
    """For check_manufacturability: the part's plan and what to report about it, if it is sheet metal."""
    p = described_plan(obj)
    if p is None:
        return None
    return p, {"thickness": r(p.t), "inside_radius": r(p.radius), "flanges": len(p.order) - 1,
               "bends": len(p.bends), "from": "the sheet metal description"}
