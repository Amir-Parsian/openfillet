"""Sheet metal tools: sheet_metal (make or change a part), unfold_sheet_metal (flatten a bent solid made
elsewhere) and export_flat_pattern.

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
from . import sheet_metal_forms as smf
from . import sheet_metal_shop as shop
from .fc import FreeCADContext, r
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string, vec2

OUTLINE_LAYER = "OUTLINE"
BEND_LAYER = "BEND"
NOTE_LAYER = "BEND_NOTES"
BEND_UP_LAYER = "BEND_UP"
BEND_DOWN_LAYER = "BEND_DOWN"
BEND_LAYER_MODES = ["single", "by_direction"]


def _bend_layer(bend: Dict[str, Any], split: bool) -> str:
    """BEND, or BEND_UP / BEND_DOWN by the bend's direction as seen in the file."""
    if not split:
        return BEND_LAYER
    return BEND_DOWN_LAYER if str(bend.get("direction", "up")).lower() == "down" else BEND_UP_LAYER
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
    out.solid = smf.apply_forms(App, p, solid, out.warnings)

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
                        "Sheet metal description recorded by OpenFillet (JSON); change it with the sheet_metal tool")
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
    raise ToolError("%s is not a sheet metal part made with the sheet_metal tool" % obj.Name)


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
    _hardware_object(ctx, doc, part, p)
    return _result(ctx, p, built, part, flat, notes, resolved)


HARDWARE_PROPERTY = "CopilotHardwareOf"


def hardware_object(ctx: FreeCADContext, part):
    doc = part.Document
    for obj in doc.Objects:
        if getattr(obj, HARDWARE_PROPERTY, None) == part.Name:
            return obj
    return None


def _hardware_object(ctx: FreeCADContext, doc, part, p: sm.Plan) -> None:
    """The self-clinching fasteners as one object next to the part (removed when it has none)."""
    shape = smf.hardware_shape(ctx.App, p)
    obj = hardware_object(ctx, part)
    if shape is None:
        if obj is not None:
            doc.removeObject(obj.Name)
        return
    if obj is None:
        obj = doc.addObject("Part::Feature", part.Name + "_Hardware")
        obj.addProperty("App::PropertyString", HARDWARE_PROPERTY, "Copilot", "The sheet metal part these fasteners "
                        "are pressed into (regenerated with it)")
        setattr(obj, HARDWARE_PROPERTY, part.Name)
    obj.Shape = shape
    obj.Placement = part.Placement
    obj.Label = part.Label + " hardware"


def shop_data(p: sm.Plan, resolved=None, flat_size=None, flat_area: Optional[float] = None) -> Dict[str, Any]:
    """Press brake numbers for each bend (angle to bend to, springback, force), the bend order and,
    with the flat pattern's size and area, the blank and how many fit on a stock sheet."""
    table = resolved.material if resolved is not None else None
    props = shop.bending_properties(p.material_class, table, p.desc.get("tensile_strength_mpa"))
    rows, summary = shop.press_brake(p.bends, p.t, props)
    extra: Dict[str, Dict[str, Any]] = {row["id"]: row for row in rows}
    grain = p.desc.get("grain")
    if grain:
        for b in p.bends:
            extra[b.id]["to_grain"] = shop.grain_relation(shop.angle_to_grain(b.flat_line, grain))
    out: Dict[str, Any] = {"bend_extra": extra, "press_brake": summary,
                           "bend_order": shop.bend_order(p.bends, p.flanges)}
    if flat_size is not None and flat_area is not None:
        density = resolved.density if resolved is not None else props["density"]
        out["blank"] = shop.blank_summary(flat_size, flat_area, p.t, density, p.desc.get("stock_sheet"), grain)
    return out


def _result(ctx: FreeCADContext, p: sm.Plan, built: Built, part, flat, notes: List[str], resolved=None) -> Dict[str, Any]:
    bb = built.flat.BoundBox
    out: Dict[str, Any] = {"created": ctx.later(part), "flat_pattern": {
        "object": flat.Name, "visible": bool(getattr(flat, "Visibility", False)),
        "size": [r(bb.XLength), r(bb.YLength)], "bbox_min": [r(bb.XMin), r(bb.YMin)], "area": r(built.flat.Area, 3),
        "flat_volume": r(built.flat.Area * p.t, 3)}}
    out.update(sm.describe_plan(p))
    out.update(smf.describe(p))
    if p.desc.get("hardware"):
        hw = hardware_object(ctx, part)
        if hw is not None:
            out["hardware_object"] = hw.Name
    if p.desc.get("gauge") is not None:
        out["gauge"] = "%d gauge %s: %s mm" % (p.desc["gauge"], p.desc.get("gauge_system") or shop.gauge_system(
            p.desc.get("material"), p.desc.get("material_class")), _mm(p.t))
    if p.desc.get("grain"):
        out["grain"] = p.desc["grain"]
    data = shop_data(p, resolved, (bb.XLength, bb.YLength), built.flat.Area)
    for b in out["bends"]:
        b.update({k: v for k, v in data["bend_extra"].get(b["id"], {}).items() if k != "id"})
    out["press_brake"] = data["press_brake"]
    if p.bends:
        out["bend_order"] = data["bend_order"]
    out["blank"] = data["blank"]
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


def export_flat(ctx: FreeCADContext, part, path: str, a: Dict[str, Any], unfolded=None) -> Dict[str, Any]:
    """Write the flat pattern of ``part``: a sheet_metal part, or (``unfolded``) the flat pattern object
    that unfold_sheet_metal made for it."""
    if unfolded is None:
        p = sm.plan(sm.normalize(stored_description(part)))
        flat = build(ctx, p).flat
        t = p.t
        rows = [{"id": b.id, "note": b.note(), "direction": b.direction, "angle": r(b.angle),
                 "inside_radius": r(b.radius), "k_factor": r(b.k), "bend_allowance": r(b.allowance),
                 "bend_deduction": r(b.deduction), "width": r(b.span),
                 "line": [list(b.flat_line[0]), list(b.flat_line[1])]}
                for b in p.bends]
        data = shop_data(p, _table_material(p.desc.get("material")))
        order = data["bend_order"]
        summary = data["press_brake"]
        marks = smf.flat_marks(p)
    else:
        from .sheet_metal_unfold import stored

        stored_data = stored(unfolded) or {}
        flat = unfolded.Shape.copy()
        flat.Placement = ctx.App.Placement()
        t = float(stored_data.get("thickness") or 0.0)
        rows = [dict(b) for b in stored_data.get("bends") or []]
        data, order, summary = _unfolded_shop(part, rows, t)
        marks = []
    for row in rows:
        row.update({k: v for k, v in data["bend_extra"].get(row["id"], {}).items() if k != "id"})
    return _write_flat(ctx, part, t, flat, rows, path, a, order, summary, marks)


def _table_material(name: Optional[str]):
    """The material table entry for a description's material, or None."""
    if not name:
        return None
    from . import materials

    try:
        return materials.resolve(name, None)
    except ToolError:
        return None


def _unfolded_shop(part, rows: List[Dict[str, Any]], t: float):
    """Press brake numbers for the bends unfold_sheet_metal found (in the order it reached them)."""
    from types import SimpleNamespace

    from . import materials

    assigned = materials.object_material(part)
    name = assigned.name if assigned is not None else None
    cls = sm.material_class(None, name) or "medium"
    bends = [SimpleNamespace(id=b["id"], kind="hem" if float(b["angle"]) > 179.0 else "flange",
                             angle=float(b["angle"]), radius=float(b["inside_radius"]),
                             span=math.hypot(b["line"][1][0] - b["line"][0][0], b["line"][1][1] - b["line"][0][1]))
             for b in rows]
    for b, row in zip(bends, rows):
        row.setdefault("width", r(b.span))
    props = shop.bending_properties(cls, _table_material(name).material if _table_material(name) else None)
    extra_rows, summary = shop.press_brake(bends, t, props)
    order = [{"step": i, "bend": b.id, "why": "in the order unfold_sheet_metal found it"} for i, b in enumerate(bends, 1)]
    return {"bend_extra": {row["id"]: row for row in extra_rows}}, order, summary


def _write_setup_sheet(part, t: float, rows: List[Dict[str, Any]], path: str, order: List[Dict[str, Any]],
                       summary: Dict[str, Any]) -> Dict[str, Any]:
    """The press brake setup sheet as CSV: one row per bend, in the suggested order."""
    import csv

    table = shop.setup_rows(rows, order)
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(shop.SETUP_COLUMNS)
        w.writerows(table)
    return {"exported": path, "format": "CSV press brake setup sheet (one row per bend, in bend order)",
            "object": part.Name, "bytes": os.path.getsize(path), "thickness": r(t), "bends": len(table),
            "columns": shop.SETUP_COLUMNS, "bend_order": order, "press_brake": summary}


def _write_flat(ctx: FreeCADContext, part, t: float, flat, rows: List[Dict[str, Any]], path: str,
                a: Dict[str, Any], order: Optional[List[Dict[str, Any]]] = None,
                summary: Optional[Dict[str, Any]] = None, marks: Optional[List[Any]] = None) -> Dict[str, Any]:
    from .io2d import Frame, edge_entities

    if os.path.splitext(path)[1].lower() == ".csv":
        return _write_setup_sheet(part, t, rows, path, order or [], summary or {})
    split = a.get("bend_layers") == "by_direction"

    V = ctx.App.Vector
    tol = 0.01
    frame = Frame(V(0, 0, 0), V(1, 0, 0), V(0, 1, 0), V(0, 0, 1))
    outline, approximated = edge_entities(ctx, flat.Edges, frame, tol, True, OUTLINE_LAYER)
    outline = g2.drop_tiny(g2.dedupe(outline), 1e-6)
    bends = [g2.Line(tuple(b["line"][0]), tuple(b["line"][1]), _bend_layer(b, split)) for b in rows]
    box = g2.bbox(outline)
    shift = (0.0, 0.0)
    if a.get("move_to_origin", True):
        shift = (-box[0], -box[1])
        m = g2.Affine.translate(shift[0], shift[1])
        outline, bends = g2.transform_all(outline, m), g2.transform_all(bends, m)
        marks = g2.transform_all(marks or [], m)
    bends = bends + list(marks or [])
    ext = os.path.splitext(path)[1].lower()
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    comment = "OpenFillet flat pattern of %s: thickness %s mm, millimetres" % (part.Label, _mm(t))
    notes_on = a.get("bend_notes", True)
    bend_rows = []
    texts = []
    for b, line in zip(rows, bends):
        (x0, y0), (x1, y1) = line.start, line.end
        length = math.hypot(x1 - x0, y1 - y0)
        ang = math.degrees(math.atan2(y1 - y0, x1 - x0))
        if ang > 90.0 + 1e-9 or ang <= -90.0 - 1e-9:  # keep the text readable
            ang = ang - 180.0 if ang > 0 else ang + 180.0
            (x0, y0), (x1, y1) = (x1, y1), (x0, y0)
        h = max(1.0, min(3.5, 0.08 * length))
        ca, sa = math.cos(math.radians(ang)), math.sin(math.radians(ang))
        tx, ty = x0 + ca * h - sa * h * 0.6, y0 + sa * h + ca * h * 0.6  # just above the line, near its start
        texts.append(_dxf_text(tx, ty, h, ang, b["note"], NOTE_LAYER))
        row = dict(b)
        row["line"] = [[r(line.start[0]), r(line.start[1])], [r(line.end[0]), r(line.end[1])]]
        bend_rows.append(row)
    if ext == ".dxf":
        layers = {OUTLINE_LAYER: {"color": 7}}
        for name in sorted(set(line.layer for line in bends if line.layer != smf.FORM_LAYER)) or [BEND_LAYER]:
            layers[name] = {"color": 5 if name == BEND_DOWN_LAYER else 1, "linetype": "DASHED"}
        if marks:
            layers[smf.FORM_LAYER] = {"color": 6}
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
        svg_layers = {OUTLINE_LAYER: {"color": "#000000"}, BEND_LAYER: {"color": "#d00000", "dashed": True},
                      BEND_UP_LAYER: {"color": "#d00000", "dashed": True},
                      BEND_DOWN_LAYER: {"color": "#0000d0", "dashed": True}, smf.FORM_LAYER: {"color": "#a000a0"}}
        text = write_svg(outline + bends, svg_layers, tol, comment)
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
        "thickness": r(t), "area": r(flat.Area, 3),
        "layers": dict([(OUTLINE_LAYER, "cut contours")] + ([(BEND_UP_LAYER, "bend centre lines of UP bends (dashed)"),
                                                              (BEND_DOWN_LAYER, "bend centre lines of DOWN bends "
                                                               "(dashed)")] if split else
                                                             [(BEND_LAYER, "bend centre lines (dashed)")])),
        "entities": written, "contours": {"closed": info["closed"], "open": info["open"]},
        "bends": bend_rows,
    }
    if order:
        result["bend_order"] = order
    if marks:
        result["layers"][smf.FORM_LAYER] = "form footprints (embosses, ribs, louvres, extruded hole collars) for the " \
                                           "form tools"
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

_POINTS = array(array({"type": "number"}, "[x, y]", minItems=2, maxItems=2), "Polygon [[x, y], ...].", minItems=3)

_FLANGE = {"type": "object", "properties": {
    "id": string("Default F1, F2...; H1 hem, J1 jog."),
    "edge": string("front (y=0), right (x=width), back, left of a rectangle; Ei of an outline (point i to i+1); a "
                   "flange id for its far edge."),
    "type": enum("Default flange; hem: 180 deg fold; jog: a step.", sm.FLANGE_TYPES),
    "height": num("flange: outside height (to the virtual sharp); hem: length; jog: reach past the edge.", minimum=0),
    "angle": num("Degrees, 0.5-150 (default 90).", minimum=0),
    "direction": enum("up (default): the base's top face inside the bend; on flanges up lips point inward.",
                      sm.DIRECTIONS),
    "radius": num("Inside radius (default bend_radius).", minimum=0),
    "offset_start": num("Shorten at the edge's start.", minimum=0),
    "offset_end": num("Shorten at the edge's end.", minimum=0),
    "relief": enum("Where it ends inside its edge (default rect, as wide and deep as t).", sm.RELIEFS),
    "relief_width": num("Default t.", minimum=0),
    "gap": num("hem: inside gap (default t; 0 closed).", minimum=0),
    "offset": num("jog: step, mm.", minimum=0),
}}

_CUTOUT = {"type": "object", "properties": {
    "id": string("Default C1, C2..."),
    "face": string("base (default) or a flange id."),
    "shape": enum("Default circle.", sm.CUTOUT_SHAPES),
    "center": vec2("x, y on the base; on a flange u along its edge, v from its outer virtual sharp"),
    "diameter": num("circle.", minimum=0),
    "width": num("rect: along x/u; slot.", minimum=0),
    "height": num("rect: along y/v.", minimum=0),
    "length": num("slot: overall.", minimum=0),
    "radius": num("rect: corner radius.", minimum=0),
    "angle": num("rect, slot: rotation, deg."),
    "points": _POINTS,
}}

_FORM = {"type": "object", "properties": {
    "id": string("Default M1, M2..."),
    "type": enum("Default emboss.", smf.FORM_TYPES),
    "face": string("base (default) or a flange id."),
    "center": vec2("x, y on the base; u, v on a flange"),
    "start": vec2("rib: one end of its centre line"),
    "end": vec2("rib: the other end"),
    "shape": enum("emboss: circle (default) or rect.", smf.EMBOSS_SHAPES),
    "diameter": num("emboss circle; extruded_hole bore.", minimum=0),
    "width": num("rect emboss along x/u; rib; louvre opening depth.", minimum=0),
    "length": num("rect emboss along y/v; louvre along its angle.", minimum=0),
    "height": num("Depth; extruded_hole: collar height from the far face (default: for a pilot of half the bore, at "
                   "most 2 t).", minimum=0),
    "angle": num("rect emboss, louvre: rotation, deg."),
    "side": enum("up (default): raised toward the top face side.", smf.FORM_SIDES),
    "open": enum("louvre: open long side (default left of its length).", smf.OPEN_SIDES),
    "wall_angle": num("Walls from the normal, deg (default 30).", minimum=0),
    "thread": string("extruded_hole: tap size, e.g. M4 (bore = tap drill)."),
    "wall": num("extruded_hole: collar wall (default 0.4 t).", minimum=0),
}}

_HARDWARE = {"type": "object", "properties": {
    "id": string("Default P1, P2..."),
    "type": enum("Self-clinching nut (default), stud or standoff.", smf.HARDWARE_TYPES),
    "thread": string("M2.5-M8."),
    "face": string("base (default) or a flange id."),
    "center": vec2("x, y on the base; u, v on a flange"),
    "side": enum("up (default): the side it sticks out of.", smf.FORM_SIDES),
    "length": num("stud, standoff: length past the sheet.", minimum=0),
}}


def register(reg: ToolRegistry) -> None:
    props = {
        "object": string("A part to change: only the fields given change; flanges and cutouts with its ids change, "
                         "others are added."),
        "thickness": num("Sheet thickness, mm.", minimum=0),
        "gauge": integer("Or a gauge number (e.g. 16): the thickness from the gauge table for the material (steel, "
                         "galvanized, stainless; aluminium, copper, brass in Brown & Sharpe).", minimum=0, maximum=30),
        "gauge_system": enum("Gauge table, when the material does not say.", shop.GAUGE_SYSTEMS),
        "width": num("Rectangular base along X.", minimum=0),
        "length": num("Rectangular base along Y.", minimum=0),
        "outline": dict(_POINTS, description="Or a polygon base on XY."),
        "bend_radius": num("Inside radius (default: thickness).", minimum=0),
        "k_factor": num("Default: bend_table, else the air-bending chart for material and R/t.", minimum=0, maximum=1),
        "material": string("e.g. 'aluminium 5052', 'mild steel', 'stainless 304'."),
        "bend_table": array(array({"type": "number"}, "[thickness, radius, k_factor]", minItems=3, maxItems=3),
                            "Shop bend table; a matching row sets the K-factor, between rows it is interpolated."),
        "corners": enum("Two 90 deg flanges at a square corner: overlap (default, 0.2 mm gap) or open.", sm.CORNERS),
        "grain": enum("Rolling direction of the sheet in the flat pattern (base x or y): bends along it are flagged, "
                      "and the blank is not turned on the stock sheet.", shop.GRAIN),
        "stock_sheet": vec2("Stock sheet size [length, width] in mm for the blank count (default 2500 x 1250)"),
        "tensile_strength_mpa": num("Tensile strength for the press brake force (default: typical for the material).",
                                    minimum=0),
        "flanges": array(_FLANGE, "Flanges, hems and jogs."),
        "cutouts": array(_CUTOUT, "Holes and cutouts, off the bends."),
        "forms": array(_FORM, "Embosses, ribs, louvres, extruded (tapped) holes, off the bends."),
        "hardware": array(_HARDWARE, "Self-clinching nuts, studs, standoffs; their holes are cut in the blank."),
        "remove": array({"type": "string"}, "With object: flange, cutout, form or hardware ids to remove."),
        "label": string("Label."),
    }

    @reg.tool(
        "sheet_metal",
        """
        Make or change a bent sheet metal part and its flat pattern. The base is on XY from z=0 to the
        thickness: a width x length rectangle from (0, 0) or an outline; it is the part's outside, flanges
        sit flush with its edges. A U bracket 50 wide, 30 high in 2 mm aluminium: thickness 2, width 50,
        length 40, material aluminium, flanges [{edge: left, height: 30}, {edge: right, height: 30}]; four
        flanges close a box. The result gives the bends (K-factor, allowance, deduction), each face's
        (u, v) axes in 3D, size, volume and the hidden flat pattern; for the press brake each bend's
        springback and the angle to bend to, the V die and force, a suggested bend order; the blank's
        size and mass and how many fit on a stock sheet. forms adds embosses, ribs, louvres and extruded
        holes; hardware self-clinching nuts, studs and standoffs. export_flat_pattern writes the DXF.
        """,
        props,
        mutates=True,
        category="create",
    )
    def sheet_metal(ctx: FreeCADContext, a: Dict[str, Any]):
        if not a.get("object"):
            if a.get("remove"):
                raise ToolError("remove needs object: the part to change")
            if a.get("thickness") is None and a.get("gauge") is None:
                raise ToolError("a new part needs thickness or gauge (and width and length, or an outline); to change "
                                "a part give object")
            sm.check_thickness_or_gauge(a)
            return _make(ctx, _description(a), None, a.get("label"))
        part = sheet_metal_part(ctx, a["object"])
        new, changed = sm.apply_edit(stored_description(part), a)
        if not changed and not a.get("label"):
            raise ToolError("nothing to change: give the fields to change, flanges, cutouts, forms or hardware by id, or "
                            "remove")
        out = _make(ctx, new, part, a.get("label"))
        return dict([("changed", changed)] + list(out.items()))

    @reg.tool(
        "export_flat_pattern",
        """
        Write a sheet metal part's flat pattern as a 1:1 DXF (R12, mm): cut contours on layer OUTLINE,
        bend lines on BEND (or BEND_UP and BEND_DOWN), bend notes on BEND_NOTES, forms on FORM. .svg works too, without
        notes. A .csv path writes the press brake setup sheet instead: one row per bend in bend order,
        with the angle to bend to, springback, radius, allowance, length and force.
        """,
        {
            "object": string("The sheet metal part."),
            "path": string("Target .dxf, .svg or .csv (setup sheet) file."),
            "bend_layers": enum("single (default): all bend lines on BEND; by_direction: BEND_UP and BEND_DOWN.",
                                BEND_LAYER_MODES, default="single"),
            "bend_notes": boolean("Write bend notes.", default=True),
            "move_to_origin": boolean("Blank's corner at (0, 0); false keeps the base's x, y.", default=True),
            "overwrite": boolean("Replace an existing file.", default=False),
        },
        required=["object", "path"],
        category="io",
    )
    def export_flat_pattern(ctx: FreeCADContext, a: Dict[str, Any]):
        from .io_tools import resolve_path

        part, unfolded = flat_source(ctx, a["object"])
        path = resolve_path(ctx, a["path"])
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".dxf", ".svg", ".csv"):
            raise ToolError("export_flat_pattern writes .dxf, .svg or .csv (setup sheet) files, not %r" % (ext or path))
        if os.path.exists(path) and not a["overwrite"]:
            raise ToolError("%s already exists; set overwrite=true to replace it" % path)
        return export_flat(ctx, part, path, a, unfolded)


    @reg.tool(
        "unfold_sheet_metal",
        """
        Unfold a bent sheet metal solid that was not made with sheet_metal (an imported STEP, or a
        sheet_metal part changed with hole or booleans) into a hidden flat pattern object. Finds the
        thickness and the bends itself; refuses parts that are not a sheet of constant thickness with
        flat faces and cylindrical bends. Bend allowances use k_factor, else bend_table, else the chart
        for the material. export_flat_pattern then writes the DXF.
        """,
        {
            "object": string("The bent solid."),
            "k_factor": props["k_factor"],
            "material": props["material"],
            "bend_table": props["bend_table"],
        },
        required=["object"],
        mutates=True,
        category="create",
    )
    def unfold_sheet_metal(ctx: FreeCADContext, a: Dict[str, Any]):
        return unfold_object(ctx, ctx.get(a["object"]), a)


# ----------------------------------------------------------------------------------------------
# unfolding solids that were not made with sheet_metal
# ----------------------------------------------------------------------------------------------

def flat_source(ctx: FreeCADContext, ref: str):
    """For export_flat_pattern: the part and, when it was unfolded by unfold_sheet_metal, its flat
    pattern object (None for a sheet_metal part)."""
    from .sheet_metal_unfold import stored

    obj = ctx.get(ref)
    if stored_description(obj) is not None:
        return obj, None
    doc = ctx.active_doc()
    owner_name = getattr(obj, sm.FLAT_PROPERTY, None)
    if owner_name:
        owner = doc.getObject(owner_name)
        if stored(obj) is not None:
            return (owner if owner is not None else obj), obj
        if owner is not None and stored_description(owner) is not None:
            return owner, None
    for o in doc.Objects:
        if getattr(o, sm.FLAT_PROPERTY, None) == obj.Name and stored(o) is not None:
            return obj, o
    raise ToolError("%s has no flat pattern: make sheet metal parts with sheet_metal, or unfold a bent solid with "
                    "unfold_sheet_metal first" % obj.Name)


def _bending_for(obj, a: Dict[str, Any], notes: List[str]) -> Tuple[Dict[str, Any], str]:
    """K-factor settings for unfolding ``obj``: those given, else those of the sheet_metal part it was
    made from; and the material class for the chart."""
    bending = sm.normalize_bending(a)
    origin = described_plan(obj)
    if origin is not None:
        for key in ("k_factor", "bend_table"):
            if key not in bending and origin.desc.get(key) is not None:
                bending[key] = origin.desc[key]
    if a.get("material"):
        res = None
        try:
            from . import materials

            res = materials.resolve(a["material"], None)
        except ToolError:
            pass
        category = res.material.category if res is not None and res.material is not None else None
        cls = sm.material_class(category, a["material"])
        if cls is None:
            notes.append("material %r: K-factors use the generic medium (mild steel) column" % a["material"])
        return bending, cls or "medium"
    if origin is not None:
        return bending, origin.material_class
    from . import materials

    assigned = materials.object_material(obj)
    cls = sm.material_class(None, assigned.name) if assigned is not None else None
    if cls is None and "k_factor" not in bending:
        notes.append("no material given or assigned: K-factors use the generic medium (mild steel) column")
    return bending, cls or "medium"


def unfold_object(ctx: FreeCADContext, obj, a: Dict[str, Any]) -> Dict[str, Any]:
    import Part  # type: ignore

    from .sheet_metal_unfold import UNFOLD_PROPERTY, unfold

    if stored_description(obj) is not None:
        flat = flat_object(ctx, obj)
        raise ToolError("%s was made with sheet_metal and has its flat pattern already (%s); export_flat_pattern "
                        "writes it" % (obj.Name, flat.Name if flat is not None else obj.Name + "_Flat"))
    if getattr(obj, sm.FLAT_PROPERTY, None):
        raise ToolError("%s is a flat pattern; unfold the bent part" % obj.Name)
    shape = getattr(obj, "Shape", None)
    if shape is None or shape.isNull():
        raise ToolError("%s has no shape to unfold" % obj.Name)
    notes: List[str] = []
    bending, cls = _bending_for(obj, a, notes)
    u = unfold(ctx.App, Part, shape, bending, cls)
    notes = notes + u.notes
    doc = ctx.active_doc()
    flat = None
    for o in doc.Objects:
        if getattr(o, sm.FLAT_PROPERTY, None) == obj.Name:
            flat = o
    if flat is None:
        flat = doc.addObject("Part::Feature", obj.Name + "_Flat")
        flat.addProperty("App::PropertyString", sm.FLAT_PROPERTY, "Copilot", "The part this is the flat pattern of")
        setattr(flat, sm.FLAT_PROPERTY, obj.Name)
    if UNFOLD_PROPERTY not in flat.PropertiesList:
        flat.addProperty("App::PropertyString", UNFOLD_PROPERTY, "Copilot", "Thickness and bends found by "
                         "unfold_sheet_metal (JSON); unfold again after changing the part")
    flat.Shape = u.flat
    flat.Placement = ctx.App.Placement()
    data = u.data()
    setattr(flat, UNFOLD_PROPERTY, json.dumps(data, separators=(",", ":"), sort_keys=True))
    flat.Label = obj.Label + " flat pattern"
    ctx.hide(flat)
    bb = u.flat.BoundBox
    out: Dict[str, Any] = {
        "created": ctx.later(flat), "of": obj.Name, "thickness": r(u.thickness, 4),
        "base_face": u.base_face, "faces_unfolded": u.faces,
        "flat_pattern": {"object": flat.Name, "visible": False, "size": [r(bb.XLength), r(bb.YLength)],
                         "area": r(u.flat.Area, 3), "flat_volume": r(u.flat.Area * u.thickness, 3)},
        "volume": r(u.volume, 3), "sheet_volume": r(u.sheet_volume, 3), "bends": data["bends"],
        "next": "export_flat_pattern writes the DXF with bend lines and notes",
    }
    if notes:
        out["notes"] = notes
    return out


def _description(a: Dict[str, Any]) -> Dict[str, Any]:
    desc: Dict[str, Any] = {}
    for key in ("thickness", "gauge", "gauge_system", "bend_radius", "k_factor", "material", "bend_table", "corners",
                "grain", "stock_sheet", "tensile_strength_mpa", "flanges", "cutouts", "forms", "hardware"):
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
