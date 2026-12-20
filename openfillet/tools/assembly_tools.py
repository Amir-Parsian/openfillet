"""Assembly tools: put parts together, mate them with joints, check for collisions, list the parts.

Parts are added as ``App::Link`` objects, so repeated parts share their geometry and the bill of
materials can count them. Joints use FreeCAD's Assembly workbench (1.0+) through the adapter in
``assembly_api.py``. Without it (FreeCAD 0.21), an ``App::Part`` container stands in for the
assembly: adding parts, interference checks and the bill of materials still work, joints don't.
"""

from __future__ import annotations

import csv
import io
import os
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple

from . import assembly_api as api
from . import materials as mat
from .fc import FreeCADContext, geo_parent, global_placement, is_link, r, root_path, rv
from .io_tools import CAD_FORMATS, MESH_FORMATS, exportable_objects, import_path, resolve_path
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string, vec3

PART_FILE_EXTENSIONS = CAD_FORMATS | MESH_FORMATS | {".fcstd"}
BOM_FORMATS = {".csv": "csv", ".md": "markdown", ".markdown": "markdown"}
_HELPER_TYPES = ("App::Origin", "App::Line", "App::Plane", "App::Point", "App::LocalCoordinateSystem", "Sketcher::")
NO_SOLVER = (
    "%s is a plain App::Part container without a solver%s, so it cannot have joints. Position its parts "
    "with add_part's position / rotation or with transform_object."
)


# ----------------------------------------------------------------------
# finding assemblies, parts and references
# ----------------------------------------------------------------------

def target_of(obj):
    """The object a link finally points to (the object itself if it is not a link)."""
    if is_link(obj):
        try:
            target = obj.getLinkedObject(True)
            if target is not None:
                return target
        except Exception:
            pass
    return obj


def find_assembly(ctx: FreeCADContext, ref: Optional[str], hint=None):
    """The assembly named ``ref``; else the one ``hint`` is a part of; else the document's only one."""
    if ref:
        obj = ctx.get(ref)
        if api.is_container(obj):
            return obj
        parent = geo_parent(obj)
        extra = " (it is a part of %s)" % parent.Name if api.is_container(parent) else ""
        raise ToolError("%s is not an assembly%s. Assemblies: %s"
                        % (obj.Name, extra, ", ".join(o.Name for o in _assemblies(ctx)) or "none"))
    if hint is not None and api.is_container(geo_parent(hint)):
        return geo_parent(hint)
    found = _assemblies(ctx)
    if len(found) == 1:
        return found[0]
    if not found:
        raise ToolError("the document has no assembly; create one with create_assembly")
    raise ToolError("the document has several assemblies (%s); pass 'assembly'" % ", ".join(o.Name for o in found))


def _assemblies(ctx: FreeCADContext) -> List[Any]:
    """Top-level assemblies; without any, App::Part containers that hold only links (assemblies made
    without the Assembly workbench), not ones that hold a Body."""
    doc = ctx.active_doc()
    top = [o for o in doc.Objects if api.is_container(o) and geo_parent(o) is None]
    real = [o for o in top if api.has_solver(o)]
    return real or [o for o in top if all(is_link(p) for p in api.components(o))]


def part_in(ctx: FreeCADContext, asm, name: str):
    """A part of ``asm`` by name or label; a source object stands for its only link in the assembly."""
    obj = ctx.get(name)
    parts = api.components(asm)
    names = {p.Name for p in parts}
    if obj.Name in names:
        return obj
    target = target_of(obj)
    links = [p for p in parts if is_link(p) and target_of(p) is target]
    if len(links) == 1:
        return links[0]
    if links:
        raise ToolError("%s is in %s %d times (%s); name the instance you mean"
                        % (obj.Name, asm.Name, len(links), ", ".join("%s (%s)" % (p.Name, p.Label) for p in links)))
    listed = ", ".join("%s (%s)" % (p.Name, p.Label) for p in parts[:40]) or "none yet"
    raise ToolError("%s is not a part of %s. Its parts: %s. Add it with add_part." % (obj.Name, asm.Name, listed))


def split_ref(ref: str) -> Tuple[str, str]:
    """'Shaft:Face3' or 'Shaft.Face3' -> ('Shaft', 'Face3'); 'Shaft' -> ('Shaft', '')."""
    ref = ref.strip()
    for sep in (":", "."):
        if sep in ref:
            head, tail = ref.rsplit(sep, 1)
            if tail.strip()[:4].lower() in ("face", "edge", "vert"):
                return head.strip(), normalize_element(tail)
    return ref, ""


def normalize_element(name: str) -> str:
    low = name.strip().lower()
    for prefix in ("Face", "Edge", "Vertex"):
        rest = low[len(prefix):]
        if low.startswith(prefix.lower()) and rest.isdigit() and int(rest) > 0:
            return prefix + rest
    raise ToolError("bad sub-element %r; use names such as Face3, Edge5 or Vertex1 (from get_topology)" % name)


def _check_element(part, element: str) -> None:
    if not element:
        return
    shape = getattr(part, "Shape", None)
    if shape is None or shape.isNull():
        raise ToolError("%s has no shape to pick %s from" % (part.Name, element))
    kind = "".join(ch for ch in element if not ch.isdigit())
    count = {"Face": len(shape.Faces), "Edge": len(shape.Edges), "Vertex": len(shape.Vertexes)}[kind]
    if int(element[len(kind):]) > count:
        raise ToolError("%s has only %d %s%s; look them up with get_topology"
                        % (part.Name, count, kind.lower(), "es" if kind == "Vertex" else "s"))


def element_direction(asm, part, element: str):
    """Global direction of a sub-element: outward normal of a planar face, axis of a cylinder, cone or
    circle, direction of a straight edge (None for vertices, whole parts and other geometry)."""
    if not element:
        return None
    import Part  # type: ignore

    root, sub = root_path(asm)
    try:
        el = Part.getShape(root, sub + part.Name + "." + element, needSubElement=True)
    except Exception:
        return None
    try:
        if el.ShapeType == "Face":
            face = el.Faces[0]
            surface = face.Surface
            kind = type(surface).__name__
            if kind == "Plane":
                u, v = surface.parameter(face.CenterOfMass)
                return face.normalAt(u, v)
            if kind in ("Cylinder", "Cone"):
                return surface.Axis
        elif el.ShapeType == "Edge":
            edge = el.Edges[0]
            kind = type(edge.Curve).__name__
            if kind in ("Circle", "ArcOfCircle"):
                return edge.Curve.Axis
            if kind == "Line" and len(edge.Vertexes) > 1:
                d = edge.Vertexes[-1].Point.sub(edge.Vertexes[0].Point)
                if d.Length > 0:
                    d.normalize()
                    return d
    except Exception:
        return None
    return None


def walk(container, flatten: bool = True, prefix: str = "", count: int = 1) -> Iterator[Tuple[Any, str, int]]:
    """(object, subpath from ``container``, quantity) for each part. With ``flatten``, sub-assemblies and
    App::Part containers (also linked ones) are opened up and their parts multiplied by their count."""
    for c in api.components(container):
        path = prefix + c.Name + "."
        n = count * max(1, int(getattr(c, "ElementCount", 0) or 0))
        target = target_of(c)
        if flatten and api.is_container(target) and not getattr(c, "ElementCount", 0):
            for item in walk(target, flatten, path, n):
                yield item
        else:
            yield c, path, n


def leaf_shape(container, path: str):
    import Part  # type: ignore

    root, sub = root_path(container)
    return Part.getShape(root, sub + path)


# ----------------------------------------------------------------------
# interference
# ----------------------------------------------------------------------

def _bbox_gap(a, b) -> float:
    """Largest separation between two bounding boxes along any axis (<= 0 when they overlap)."""
    return max(a.XMin - b.XMax, b.XMin - a.XMax, a.YMin - b.YMax, b.YMin - a.YMax, a.ZMin - b.ZMax, b.ZMin - a.ZMax)


def find_interferences(items: List[Tuple[str, str, Any]], clearance: float = 0.0, tol: float = 1e-6
                       ) -> Tuple[List[Dict[str, Any]], int]:
    """Pairs of shapes that overlap, touch, or come closer than ``clearance``.

    ``items`` holds (id, label, shape) with shapes in global coordinates. Bounding boxes filter the
    pairs first; the minimum distance is computed for the rest, and the overlap volume (a boolean
    common) only for pairs that touch. Returns (pairs, number of pairs measured).
    """
    boxes = [s.BoundBox for _, _, s in items]
    out: List[Dict[str, Any]] = []
    measured = 0
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if _bbox_gap(boxes[i], boxes[j]) > clearance + tol:
                continue
            (ida, la, sa), (idb, lb, sb) = items[i], items[j]
            measured += 1
            try:
                dist, points, _ = sa.distToShape(sb)
            except Exception as exc:
                out.append({"a": ida, "b": idb, "labels": [la, lb], "status": "unknown", "error": str(exc)[:200]})
                continue
            if dist > clearance + tol or (dist > tol and clearance <= 0):
                continue
            pair: Dict[str, Any] = {"a": ida, "b": idb, "labels": [la, lb]}
            if dist > tol:
                pair.update(status="clearance", min_clearance=r(dist))
                if points:
                    pair["closest_points"] = [rv(points[0][0]), rv(points[0][1])]
                out.append(pair)
                continue
            pair["min_clearance"] = 0.0
            try:
                common = sa.common(sb)
                volume = sum(s.Volume for s in common.Solids)
            except Exception as exc:
                pair.update(status="interference", overlap_volume=None, error="boolean failed: %s" % str(exc)[:200])
                out.append(pair)
                continue
            limit = max(tol, 1e-6 * min(_volume(sa), _volume(sb)))
            if volume > limit:
                pair.update(status="interference", overlap_volume=r(volume, 4))
                center = _center(common.Solids)
                if center is not None:
                    pair["overlap_location"] = rv(center)
                bb = common.BoundBox
                pair["overlap_size"] = [r(bb.XLength), r(bb.YLength), r(bb.ZLength)]
            else:
                pair["status"] = "contact"
                if points:
                    pair["contact_point"] = rv(points[0][0])
            out.append(pair)
    order = {"interference": 0, "unknown": 1, "clearance": 2, "contact": 3}
    out.sort(key=lambda p: (order.get(p["status"], 9), -(p.get("overlap_volume") or 0), p.get("min_clearance") or 0))
    return out, measured


def _volume(shape) -> float:
    try:
        return sum(s.Volume for s in shape.Solids)
    except Exception:
        return 0.0


def _center(solids):
    total = sum(s.Volume for s in solids)
    if total <= 0:
        return None
    c = solids[0].CenterOfMass * 0.0
    for s in solids:
        c = c + s.CenterOfMass * (s.Volume / total)
    return c


# ----------------------------------------------------------------------
# bill of materials
# ----------------------------------------------------------------------

def bom_rows(container, flatten: bool = True) -> List[Dict[str, Any]]:
    """One row per distinct part (links to the same object grouped), in assembly order. Instances of
    one part that carry different materials (a link can have its own) get a row each."""
    import Part  # type: ignore

    rows: Dict[str, Dict[str, Any]] = {}
    for obj, path, qty in walk(container, flatten):
        target = target_of(obj)
        try:
            assigned = mat.object_material(obj)
        except Exception:
            assigned = None
        key = "%s#%s#%s" % (target.Document.Name, target.Name, assigned.name if assigned else "")
        row = rows.get(key)
        if row is None:
            row = rows[key] = {"quantity": 0, "label": target.Label, "name": target.Name, "instances": []}
            if api.is_container(target):
                row["type"] = "assembly"
            designation = getattr(target, "Designation", "")  # standard parts (add_standard_part, fasten)
            if designation and isinstance(designation, str):
                row["designation"] = designation
            source = getattr(target, "SourceFile", "") or ""
            if not source and target.Document is not container.Document:
                source = target.Document.FileName or target.Document.Name
            if source:
                row["source_file"] = source
            try:
                shape = Part.getShape(target, transform=False)
            except Exception:
                shape = None
            volume = 0.0
            if shape is not None and not shape.isNull():
                bb = shape.BoundBox
                row["size"] = [r(bb.XLength, 3), r(bb.YLength, 3), r(bb.ZLength, 3)]
                volume = _volume(shape)
                if volume:
                    row["volume"] = r(volume, 3)
            if assigned is not None:
                row["material"] = assigned.name
                if volume:
                    row["mass_g"] = r(mat.mass_g(volume, assigned.density), 3)
        row["quantity"] += qty
        if len(row["instances"]) < 12:
            row["instances"].append(path.rstrip("."))
    out = list(rows.values())
    for i, row in enumerate(out, start=1):
        row["item"] = i
    return out


_BOM_COLUMNS = [("item", "Item"), ("quantity", "Qty"), ("label", "Part"), ("name", "Object"), ("material", "Material"),
                ("mass_g", "Mass (g)"), ("size", "Size (mm)"), ("source_file", "Source file")]


def _cell(row: Dict[str, Any], key: str) -> str:
    value = row.get(key)
    if value is None:
        return ""
    if key == "size":
        return " x ".join("%g" % v for v in value)
    if isinstance(value, float):
        return "%g" % value
    return str(value)


def bom_csv(rows: List[Dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([title for _, title in _BOM_COLUMNS])
    for row in rows:
        writer.writerow([_cell(row, key) for key, _ in _BOM_COLUMNS])
    return buf.getvalue()


def bom_markdown(rows: List[Dict[str, Any]], title: str = "") -> str:
    lines = ["# Bill of materials: %s" % title, ""] if title else []
    lines.append("| " + " | ".join(t for _, t in _BOM_COLUMNS) + " |")
    lines.append("|" + "|".join("---:" if k in ("item", "quantity", "mass_g") else "---" for k, _ in _BOM_COLUMNS) + "|")
    for row in rows:
        lines.append("| " + " | ".join(_cell(row, k).replace("|", "\\|") for k, _ in _BOM_COLUMNS) + " |")
    return "\n".join(lines) + "\n"


def bom_totals(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    totals: Dict[str, Any] = {"parts": sum(row["quantity"] for row in rows), "distinct_parts": len(rows)}
    if rows and all("mass_g" in row for row in rows):
        totals["mass_g"] = r(sum(row["mass_g"] * row["quantity"] for row in rows), 3)
    return totals


# ----------------------------------------------------------------------
# tools
# ----------------------------------------------------------------------

def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "create_assembly",
        """
        Create an assembly: a container whose parts are positioned by joints (FreeCAD's Assembly
        workbench, FreeCAD 1.0+). Then add parts with add_part and mate them with add_joint. On older
        FreeCAD this makes a plain App::Part container without joints.
        """,
        {"label": string("Display label, e.g. 'Gearbox'.", default="Assembly")},
        mutates=True,
        category="assembly",
    )
    def create_assembly(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc(create=True)
        asm = api.create(doc, a["label"], ctx.gui_available)
        out: Dict[str, Any] = {"created": asm.Name, "label": asm.Label, "type": asm.TypeId, "solver": api.has_solver(asm)}
        if api.has_solver(asm):
            out["next"] = "add parts with add_part (the first one is grounded), then mate them with add_joint"
        else:
            out["note"] = NO_SOLVER % (asm.Name, " (this FreeCAD has no Assembly workbench; it needs 1.0+)")
        return out

    @reg.tool(
        "add_part",
        """
        Add a part to an assembly as a link, so repeated parts share geometry and are counted in the
        bill of materials. 'source' is an object in the document (it is hidden; the link shows it) or a
        file to import (STEP, IGES, BREP, STL, FCStd; a file already imported is reused). The part
        starts where the source is, or at 'position' / rotation (assembly coordinates); joints then
        move it. The first part of an assembly is grounded (fixed in place) unless grounded=false.
        """,
        {
            "source": string("Object name or label, or a file path such as 'bearing.step'."),
            "assembly": string("Assembly name or label (default: the document's only assembly)."),
            "grounded": boolean("Fix this part in place (default: only if it is the assembly's first part)."),
            "label": string("Label for the new part (default: the source's label and a number, e.g. 'Bolt_2')."),
            "position": vec3("Initial position of the part's origin (mm)"),
            "rotation_axis": vec3("Initial rotation axis"),
            "rotation_angle": num("Initial rotation angle in degrees."),
        },
        required=["source"],
        mutates=True,
        category="assembly",
    )
    def add_part(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        asm = find_assembly(ctx, a.get("assembly"))
        with ctx.link_creation_step(doc, "add_part"):
            src, imported = _source(ctx, a["source"])
            if src is asm or _contains(src, asm):
                raise ToolError("%s contains the assembly %s; it cannot be added to it" % (src.Name, asm.Name))
            if geo_parent(src) is asm and not is_link(src):
                raise ToolError("%s is already a part of %s (not a link); use add_part with another source, or "
                                "copy_object" % (src.Name, asm.Name))
            target = target_of(src)
            body = ctx.body_of(target)
            if body is not None and body is not target:
                target = body  # a PartDesign feature stands for its Body
            label = a.get("label") or _instance_label(doc, target.Label)
            link = asm.newObject("App::Link", _object_name(label))
        if geo_parent(src) is asm:
            base = src.Placement  # another instance of a part already in the assembly
        else:
            base = _assembly_placement(asm).inverse().multiply(global_placement(target))
        pl = ctx.placement(a.get("position"), a.get("rotation_axis"), a.get("rotation_angle"), base=base)
        link.LinkedObject = target
        link.Label = label
        link.Placement = pl
        if geo_parent(target) is not asm:
            target.Visibility = False
        out: Dict[str, Any] = {"added": ctx.later(link, detail=True), "assembly": asm.Name, "source": target.Name}
        if imported:
            out["imported_from"] = imported
        out["instances_of_source"] = sum(1 for p in api.components(asm) if is_link(p) and target_of(p) is target)
        if api.has_solver(asm):
            wanted = a.get("grounded")
            if wanted is None:
                wanted = not api.grounded(asm)
            if wanted:
                api.ground(asm, link, ctx.gui_available)
            out["grounded"] = bool(wanted)
        elif a.get("grounded"):
            out["note"] = "grounded ignored: %s has no solver, so nothing moves its parts anyway" % asm.Name
        doc.recompute()
        return out

    joint_types = list(api.JOINT_TYPES) + ["grounded"]

    @reg.tool(
        "add_joint",
        """
        Mate two parts of an assembly with a joint, solve, and return the parts that moved (global
        placements) and the remaining degrees of freedom (an estimate: 6 per free part minus what each
        joint removes). The joint's coordinate systems sit on the references: a planar face's center
        with its normal, a cylinder's or circle's axis through its center, a vertex, or the part's
        origin. Joints: fixed (no motion), revolute (turns about the axis), cylindrical (turns and
        slides), slider (slides), ball, distance, parallel, perpendicular, angle, rack_pinion, gears;
        grounded fixes part 'a' in place. If the solver fails the joint is not added.
        """,
        {
            "type": enum("Joint type.", joint_types),
            "a": string("First reference 'Part:Face3' / 'Part:Edge5' / 'Part:Vertex1' or just 'Part' (its "
                        "origin). Usually on the part that stays put."),
            "b": string("Second reference, on the part to move (not used for grounded)."),
            "assembly": string("Assembly name (default: the assembly the parts belong to)."),
            "orientation": enum("How the reference directions (face normal, axis) end up: 'aligned' (same way: "
                                "flush faces), 'opposed' (facing each other: faces in contact), or 'auto' (whichever "
                                "is closer to the current position). Fixed, revolute, cylindrical, slider only.",
                                ["auto", "aligned", "opposed"], default="auto"),
            "offset": num("Fixed, revolute, ball: distance of b's reference from a's along a's direction "
                          "(mm; with opposed faces a positive value leaves a gap). Distance joint: the distance."),
            "angle": num("Fixed, slider: rotation of b about the joint axis (degrees). Angle joint: the angle "
                         "between the axes."),
            "radius": num("rack_pinion: pitch radius of the pinion (b). gears: pitch radius of a's gear.", minimum=0),
            "radius_b": num("gears: pitch radius of b's gear.", minimum=0),
            "label": string("Label for the joint."),
        },
        required=["type", "a"],
        mutates=True,
        category="assembly",
    )
    def add_joint(ctx: FreeCADContext, a: Dict[str, Any]):
        jtype = a["type"]
        name_a, el_a = split_ref(a["a"])
        asm = find_assembly(ctx, a.get("assembly"), hint=_lookup(ctx, name_a))
        if not api.has_solver(asm):
            raise ToolError(NO_SOLVER % (asm.Name, ""))
        part_a = part_in(ctx, asm, name_a)
        if jtype == "grounded":
            return _ground(ctx, asm, part_a)
        if not a.get("b"):
            raise ToolError("a %s joint connects two parts; pass 'b'" % jtype)
        name_b, el_b = split_ref(a["b"])
        part_b = part_in(ctx, asm, name_b)
        if part_a is part_b:
            raise ToolError("a and b are both on %s; a joint connects two different parts" % part_a.Name)
        _check_element(part_a, el_a)
        _check_element(part_b, el_b)
        ftype = api.JOINT_TYPES[jtype]
        if ftype not in api.supported_joint_types():
            raise ToolError("this FreeCAD has no %s joint" % jtype)
        values = _joint_values(jtype, a)
        before = {p.Name: api.global_placement_of(asm, p) for p in api.components(asm)}
        dir_a, dir_b = element_direction(asm, part_a, el_a), element_direction(asm, part_b, el_b)

        with ctx.link_creation_step(asm.Document, "add_joint"):
            joint = api.new_joint(asm, ftype, a.get("label") or "", ctx.gui_available)
            api.set_values(joint, **values)
        api.connect(joint, api.make_ref(asm, part_a, el_a), api.make_ref(asm, part_b, el_b))
        side_a = api.side_of(asm, joint, part_a)
        # The joint axis is the Z axis of a's coordinate system, which may point against a's face normal.
        z = api.jcs_global(asm, joint, side_a).Rotation.multVec(ctx.App.Vector(0, 0, 1))
        sign = -1.0 if dir_a is not None and z.dot(dir_a) < 0 else 1.0
        if ftype in ("Fixed", "Revolute", "Cylindrical", "Slider", "Ball") and (a.get("offset") or a.get("angle")):
            api.set_offset(joint, side_a, sign * float(a.get("offset") or 0.0), sign * float(a.get("angle") or 0.0))
        code = api.solve(asm)

        orientation = None
        if ftype in api.ORIENTED_JOINTS and dir_a is not None and dir_b is not None:
            orientation = _orientation(asm, part_a, el_a, part_b, el_b)
            wanted = a["orientation"]
            if wanted != "auto" and orientation != wanted and code in (0, -2):
                api.flip(joint)
                code = api.solve(asm)
                orientation = _orientation(asm, part_a, el_a, part_b, el_b)
                if orientation != wanted and code in (0, -2):
                    raise ToolError("could not turn %s %s to %s; the other joints hold it. The joint was not added."
                                    % (part_b.Name, orientation, wanted))
        if code not in (0, -2):
            raise ToolError(
                "the assembly solver failed (%s), so the joint was not added. %s"
                % (api.SOLVE_ERRORS.get(code, "code %d" % code),
                   "Ground a part first (add_joint type=grounded)." if code == -6 else
                   "Check the references, or whether existing joints already fix these parts (get_object_details on "
                   "the joints).")
            )
        problems = api.check_joint(asm, joint)
        if problems:
            raise ToolError("the solver could not satisfy the joint (%s); it probably conflicts with the existing "
                            "joints. The joint was not added." % "; ".join(problems))

        frame = api.jcs_global(asm, joint, side_a)
        out: Dict[str, Any] = {
            "joint": joint.Name, "label": joint.Label, "type": jtype, "a": _ref_text(part_a, el_a),
            "b": _ref_text(part_b, el_b), "location": rv(frame.Base),
            "axis": rv(frame.Rotation.multVec(ctx.App.Vector(0, 0, sign))),
        }
        if orientation:
            out["orientation"] = orientation
        out["moved"] = _moved(ctx, asm, before)
        out.update(_status(asm))
        if code == -2:
            out["warning"] = "redundant constraints: another joint already removes some of the same motion"
        return out

    @reg.tool(
        "check_interference",
        """
        Check parts for collisions: pairs that overlap (with overlap volume and location), touch, or
        come closer than 'clearance'. Uses the parts' positions in the assembly. Run it after
        assembling. Touching ('contact') is normal for mating faces; an overlap volume is a collision.
        """,
        {
            "objects": array({"type": "string"}, "Parts or assemblies to check (default: every part of the "
                             "assembly; without an assembly, every visible solid)."),
            "assembly": string("Assembly name (default: the document's only assembly)."),
            "clearance": num("Also report pairs closer than this (mm, default 0).", default=0.0, minimum=0),
            "max_pairs": integer("Maximum pairs to list (default 50).", default=50, minimum=1),
        },
        category="assembly",
    )
    def check_interference(ctx: FreeCADContext, a: Dict[str, Any]):
        started = time.time()
        items, skipped, scope = _interference_items(ctx, a)
        if len(items) < 2:
            raise ToolError("need at least two solid parts to check (found %d%s)"
                            % (len(items), "; skipped without solids: " + ", ".join(skipped) if skipped else ""))
        pairs, measured = find_interferences(items, float(a["clearance"]))
        counts = {s: sum(1 for p in pairs if p["status"] == s) for s in ("interference", "contact", "clearance")}
        out: Dict[str, Any] = {"checked": scope, "parts": len(items), "pairs_measured": measured,
                               "interferences": counts["interference"], "contacts": counts["contact"]}
        if a["clearance"] > 0:
            out["below_clearance"] = counts["clearance"]
        limit = int(a["max_pairs"])
        out["pairs"] = pairs[:limit]
        if len(pairs) > limit:
            out["truncated"] = "%d more pairs not shown" % (len(pairs) - limit)
        if skipped:
            out["skipped"] = skipped[:20]
        out["ok"] = not counts["interference"] and not counts["clearance"] and not any(
            p["status"] == "unknown" for p in pairs)
        out["seconds"] = round(time.time() - started, 2)
        return out

    @reg.tool(
        "bill_of_materials",
        """
        Bill of materials of an assembly: one row per distinct part with quantity (links to the same
        part are grouped), label, source file, material and mass (when assigned) and size. Optionally
        write it to a .csv or .md file.
        """,
        {
            "assembly": string("Assembly name (default: the document's only assembly)."),
            "flatten": boolean("List the parts inside sub-assemblies instead of the sub-assemblies (default true).",
                               default=True),
            "path": string("Write the table to this .csv or .md file."),
            "overwrite": boolean("Replace an existing file.", default=False),
        },
        category="assembly",
    )
    def bill_of_materials(ctx: FreeCADContext, a: Dict[str, Any]):
        asm = find_assembly(ctx, a.get("assembly"))
        rows = bom_rows(asm, a["flatten"])
        out: Dict[str, Any] = {"assembly": asm.Name, "label": asm.Label, "rows": rows, "totals": bom_totals(rows)}
        if a.get("path"):
            path = resolve_path(ctx, a["path"])
            fmt = BOM_FORMATS.get(os.path.splitext(path)[1].lower())
            if fmt is None:
                raise ToolError("write the bill of materials to a .csv or .md file")
            if os.path.exists(path) and not a["overwrite"]:
                raise ToolError("%s already exists; set overwrite=true to replace it" % path)
            folder = os.path.dirname(path)
            if folder and not os.path.isdir(folder):
                os.makedirs(folder, exist_ok=True)
            text = bom_csv(rows) if fmt == "csv" else bom_markdown(rows, asm.Label)
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            out["written"] = path
        return out


# ----------------------------------------------------------------------
# tool helpers
# ----------------------------------------------------------------------

def _lookup(ctx: FreeCADContext, name: str):
    try:
        return ctx.get(name)
    except ToolError:
        return None


def _contains(obj, inner) -> bool:
    node = geo_parent(inner)
    while node is not None:
        if node is obj:
            return True
        node = geo_parent(node)
    return False


def _assembly_placement(asm):
    return global_placement(asm)


def _instance_label(doc, base: str) -> str:
    """'Bolt_1', 'Bolt_2', ...: the first free label for another instance of ``base``."""
    used = {o.Label for o in doc.Objects}
    n = 1
    while "%s_%d" % (base, n) in used:
        n += 1
    return "%s_%d" % (base, n)


def _object_name(label: str) -> str:
    name = "".join(ch if ch.isalnum() else "_" for ch in label).strip("_") or "Part"
    return name if not name[0].isdigit() else "Part_" + name


def _source(ctx: FreeCADContext, text: str) -> Tuple[Any, Optional[str]]:
    """The source object for add_part, importing the file if ``text`` is a path. Returns (object, file)."""
    try:
        return ctx.get(text), None
    except ToolError as exc:
        not_found = exc
    ext = os.path.splitext(text.strip())[1].lower()
    if ext not in PART_FILE_EXTENSIONS:
        raise ToolError("%s. 'source' can also be a file to import (STEP, IGES, BREP, STL, FCStd)." % not_found)
    path = resolve_path(ctx, text)
    root = getattr(ctx, "file_root", None)
    key = os.path.relpath(path, os.path.realpath(root)).replace(os.sep, "/") if root else path
    doc = ctx.active_doc()
    for o in doc.Objects:
        if getattr(o, "SourceFile", None) == key:
            return o, key
    before = {o.Name for o in doc.Objects}
    import_path(ctx, path)
    new = [o for o in doc.Objects if o.Name not in before]
    roots = [o for o in new if geo_parent(o) is None and getattr(o, "Visibility", True)
             and not o.TypeId.startswith(_HELPER_TYPES) and _has_geometry(o)]
    if not roots:
        raise ToolError("%s holds no shapes to add" % os.path.basename(path))
    stem = os.path.splitext(os.path.basename(path))[0]
    if len(roots) == 1:
        src = roots[0]
    else:
        src = doc.addObject("App::Part", _object_name(stem))
        src.Label = stem
        src.addObjects(roots)
    try:
        src.addProperty("App::PropertyString", "SourceFile", "Copilot", "File this part was imported from")
        src.SourceFile = key
    except Exception:
        pass
    return src, key


def _has_geometry(obj) -> bool:
    if api.is_container(obj) or obj.TypeId.startswith("Mesh::"):
        return True
    shape = getattr(obj, "Shape", None)
    try:
        return shape is not None and not shape.isNull() and bool(shape.Faces)
    except Exception:
        return False


def _joint_values(jtype: str, a: Dict[str, Any]) -> Dict[str, Any]:
    if jtype == "distance":
        return {"distance": float(a.get("offset") or 0.0)}
    if jtype == "angle":
        if a.get("angle") is None:
            raise ToolError("an angle joint needs 'angle' (degrees between the two axes)")
        return {"angle": float(a["angle"])}
    if jtype == "rack_pinion":
        if not a.get("radius"):
            raise ToolError("a rack_pinion joint needs 'radius', the pitch radius of the pinion")
        return {"distance": float(a["radius"])}
    if jtype == "gears":
        if not a.get("radius") or not a.get("radius_b"):
            raise ToolError("a gears joint needs 'radius' and 'radius_b', the pitch radii of both gears")
        return {"distance": float(a["radius"]), "distance2": float(a["radius_b"])}
    return {}


def _orientation(asm, part_a, el_a: str, part_b, el_b: str) -> Optional[str]:
    da, db = element_direction(asm, part_a, el_a), element_direction(asm, part_b, el_b)
    if da is None or db is None:
        return None
    return "aligned" if da.dot(db) > 0 else "opposed"


def _ref_text(part, element: str) -> str:
    return "%s:%s" % (part.Name, element) if element else part.Name


def _moved(ctx: FreeCADContext, asm, before: Dict[str, Any]) -> List[Dict[str, Any]]:
    moved = []
    for p in api.components(asm):
        pl = api.global_placement_of(asm, p)
        old = before.get(p.Name)
        if old is not None and old.isSame(pl, 1e-9):
            continue
        item: Dict[str, Any] = {"part": p.Name, "label": p.Label}
        item.update(ctx.describe_placement(pl))
        moved.append(item)
    return moved


def _status(asm) -> Dict[str, Any]:
    fixed = {o.Name for o in api.grounded(asm)}
    loose = [p.Name for p in api.components(asm) if p.Name not in fixed and not api.is_connected(asm, p)]
    out: Dict[str, Any] = {"remaining_dof": api.remaining_dof(asm)}
    if loose:
        out["not_connected_to_ground"] = loose[:30]
    return out


def _ground(ctx: FreeCADContext, asm, part) -> Dict[str, Any]:
    if any(o is part for o in api.grounded(asm)):
        return {"grounded": part.Name, "note": "%s was already grounded" % part.Name}
    api.ground(asm, part, ctx.gui_available)
    code = api.solve(asm)
    out: Dict[str, Any] = {"grounded": part.Name, "label": part.Label}
    if code not in (0, -2):
        out["solver"] = api.SOLVE_ERRORS.get(code, "code %d" % code)
    out.update(_status(asm))
    return out


def _interference_items(ctx: FreeCADContext, a: Dict[str, Any]) -> Tuple[List[Tuple[str, str, Any]], List[str], str]:
    """(id, label, global shape) of each solid part to check, the parts skipped, and what was checked."""
    entries: List[Tuple[Any, Any, str]] = []  # (container or None, object, path)
    if a.get("objects"):
        scope = ", ".join(a["objects"])
        for name in a["objects"]:
            obj = ctx.get(name)
            if api.is_container(obj):
                entries += [(obj, o, path) for o, path, _ in walk(obj)]
            else:
                entries.append((None, obj, ""))
    else:
        found = _assemblies(ctx) if not a.get("assembly") else [find_assembly(ctx, a["assembly"])]
        if len(found) > 1:
            raise ToolError("the document has several assemblies (%s); pass 'assembly'" % ", ".join(o.Name for o in found))
        if found:
            scope = found[0].Name
            entries = [(found[0], o, path) for o, path, _ in walk(found[0])]
        else:
            scope = "visible solids"
            for obj in exportable_objects(ctx):
                if api.is_container(obj) or (is_link(obj) and api.is_container(target_of(obj))):
                    entries += [(obj, o, path) for o, path, _ in walk(target_of(obj))]
                else:
                    entries.append((None, obj, ""))
    items, skipped, seen = [], [], set()
    for container, obj, path in entries:
        ident = (container.Name + "." if container is not None else "") + (path or obj.Name + ".")
        if ident in seen:
            continue
        seen.add(ident)
        try:
            shape = leaf_shape(container, path) if container is not None else ctx.shape_of(obj)
        except Exception:
            shape = None
        if shape is None or shape.isNull() or not shape.Solids:
            skipped.append(obj.Label)
            continue
        items.append(((path.rstrip(".") if container is not None else obj.Name), obj.Label, shape))
    return items, skipped, scope
