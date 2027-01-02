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
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from . import assembly_api as api
from . import materials as mat
from .fc import FreeCADContext, geo_parent, global_placement, is_link, r, root_path, rv, version_tuple
from .io_tools import CAD_FORMATS, MESH_FORMATS, exportable_objects, import_path, resolve_path
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string, vec3, without_descriptions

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
    top = [o for o in doc.Objects if api.is_container(o) and geo_parent(o) is None
           and not getattr(o, "ExplodedFrom", "")]  # not exploded views (assembly_motion)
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


def find_interferences(items: List[Tuple[str, str, Any]], clearance: float = 0.0, tol: float = 1e-6,
                       only: Optional[Set[str]] = None) -> Tuple[List[Dict[str, Any]], int]:
    """Pairs of shapes that overlap, touch, or come closer than ``clearance``.

    ``items`` holds (id, label, shape) with shapes in global coordinates. Bounding boxes filter the
    pairs first; the minimum distance is computed for the rest, and the overlap volume (a boolean
    common) only for pairs that touch. With ``only``, just the pairs with at least one of those ids.
    Returns (pairs, number of pairs measured).
    """
    boxes = [s.BoundBox for _, _, s in items]
    out: List[Dict[str, Any]] = []
    measured = 0
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if only is not None and items[i][0] not in only and items[j][0] not in only:
                continue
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

def bom_rows(container, flatten: bool = True, targets: Optional[List[Any]] = None) -> List[Dict[str, Any]]:
    """One row per distinct part (links to the same object grouped), in assembly order. Instances of
    one part that carry different materials (a link can have its own) get a row each. ``targets``, if
    given, receives each row's part object, in the same order."""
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
            if targets is not None:
                targets.append(target)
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
                ("mass_g", "Mass (g)"), ("size", "Size (mm)"), ("source_file", "Source file"),
                ("unit_cost", "Unit cost"), ("line_cost", "Cost")]
_COST_KEYS = ("unit_cost", "line_cost")  # only with bill_of_materials cost_batch


def _columns(rows: List[Dict[str, Any]]) -> List[Tuple[str, str]]:
    return [c for c in _BOM_COLUMNS if c[0] not in _COST_KEYS or any(c[0] in row for row in rows)]


def _cell(row: Dict[str, Any], key: str) -> str:
    value = row.get(key)
    if value is None:
        return ""
    if key == "size":
        return " x ".join("%g" % v for v in value)
    if key in _COST_KEYS:
        return "%.2f" % value
    if isinstance(value, float):
        return "%g" % value
    return str(value)


def bom_csv(rows: List[Dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    cols = _columns(rows)
    writer.writerow([title for _, title in cols])
    for row in rows:
        writer.writerow([_cell(row, key) for key, _ in cols])
    return buf.getvalue()


def bom_markdown(rows: List[Dict[str, Any]], title: str = "") -> str:
    lines = ["# Bill of materials: %s" % title, ""] if title else []
    cols = _columns(rows)
    lines.append("| " + " | ".join(t for _, t in cols) + " |")
    lines.append("|" + "|".join("---:" if k in ("item", "quantity", "mass_g") + _COST_KEYS else "---"
                                for k, _ in cols) + "|")
    for row in rows:
        lines.append("| " + " | ".join(_cell(row, k).replace("|", "\\|") for k, _ in cols) + " |")
    return "\n".join(lines) + "\n"


def bom_totals(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    totals: Dict[str, Any] = {"parts": sum(row["quantity"] for row in rows), "distinct_parts": len(rows)}
    if rows and all("mass_g" in row for row in rows):
        totals["mass_g"] = r(sum(row["mass_g"] * row["quantity"] for row in rows), 3)
    if any("line_cost" in row for row in rows):
        totals["parts_cost"] = round(sum(row.get("line_cost", 0.0) for row in rows), 2)
    return totals


def cost_footer(cost: Dict[str, Any], fmt: str) -> str:
    """The lines under a costed bill of materials: labour, the total per assembly, and that it is an estimate."""
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(["", "", "assembly labour per assembly", "", "", "", "", "", "",
                         "%.2f" % cost["assembly_labour_per_assembly"]])
        writer.writerow(["", "", "total per assembly (batch of %d, %s)" % (cost["batch"], cost["currency"]), "", "", "",
                         "", "", "", "%.2f" % cost["per_assembly"]])
        return buf.getvalue()
    lines = ["", "Costs in %s per assembly, in a batch of %d: assembly labour %.2f, total %.2f." % (
        cost["currency"], cost["batch"], cost["assembly_labour_per_assembly"], cost["per_assembly"])]
    for x in cost.get("not_estimated", []):
        lines.append("Not costed: %s (%s)." % (x["label"], x["reason"]))
    lines += ["", "> %s" % cost["estimate_only"]]
    return "\n".join(lines) + "\n"


def add_costs(ctx: FreeCADContext, asm, rows: List[Dict[str, Any]], batch: int) -> Dict[str, Any]:
    """Unit and line costs per assembly, for a batch of ``batch`` assemblies (estimate_assembly_cost with
    its defaults), on the rows of the same assembly; returns the cost summary for the result."""
    from .cost_tools import estimate_assembly

    est = estimate_assembly(ctx, {"assembly": asm.Name, "quantities": [batch]})
    by_item = {p["item"]: p for p in est["parts"]}
    for row in rows:
        p = by_item.get(row["item"])
        if p is None:
            continue
        line = p["cost"][0]["per_assembly"]
        row["line_cost"] = line
        row["unit_cost"] = round(line / row["quantity"], 2)
    b = est["batches"][0]
    summary = {"batch": batch, "currency": est["currency"], "per_assembly": b["per_assembly"],
               "assembly_labour_per_assembly": round(b["assembly_labour"] / batch, 2),
               "estimate_only": est["estimate_only"]}
    if est.get("not_estimated"):
        summary["not_estimated"] = est["not_estimated"]
    return summary


# ----------------------------------------------------------------------
# tools
# ----------------------------------------------------------------------

def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "create_assembly",
        """
        Create an assembly: a container whose parts are positioned by joints (FreeCAD's Assembly
        workbench, FreeCAD 1.0+). Then add parts with add_part and mate them with add_joint. On older
        FreeCAD this makes a plain App::Part container without joints. Ground one part, usually the
        base or housing, and position the others with joints rather than absolute coordinates; check
        the placements add_joint returns, then run check_interference. Change a joint with edit_joint
        rather than deleting it.
        """,
        {"label": string("Display label, e.g. 'Gearbox'.", default="Assembly"),
         "parts": array({"type": "string"}, "Objects to put in at once, where they are, as add_part does (the first "
                        "is grounded).")},
        mutates=True,
        category="assembly",
    )
    def create_assembly(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc(create=True)
        targets = [_loose_part(ctx, name) for name in a.get("parts") or []]
        if len({t.Name for t in targets}) != len(targets):
            raise ToolError("the same part is listed twice; add further instances with add_part")
        if targets:
            with ctx.link_creation_step(doc, "create_assembly"):
                asm = api.create(doc, a["label"], ctx.gui_available)
                links = []
                for t in targets:
                    label = _instance_label(doc, t.Label)
                    links.append(asm.newObject("App::Link", _object_name(label)))
                    links[-1].Label = label
            for link, t in zip(links, targets):
                link.LinkedObject = t
                link.Placement = global_placement(t)
                t.Visibility = False
            if api.has_solver(asm):
                api.ground(asm, links[0], ctx.gui_available)
        else:
            asm = api.create(doc, a["label"], ctx.gui_available)
            links = []
        out: Dict[str, Any] = {"created": asm.Name, "label": asm.Label, "type": asm.TypeId, "solver": api.has_solver(asm)}
        if links:
            out["parts"] = [link.Name for link in links]
            if api.has_solver(asm):
                out["grounded"] = links[0].Name
        if api.has_solver(asm) and not links:
            out["next"] = "add parts with add_part (the first one is grounded), then mate them with add_joint"
        elif not api.has_solver(asm):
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
    limit_params = {
        "min_angle": num("Revolute, cylindrical: angle limits (degrees, -180..180), on the scale of the "
                         "'position' the result reports.", minimum=-180, maximum=180),
        "max_angle": num("", minimum=-180, maximum=180),
        "min_length": num("Slider, cylindrical: length limits (mm), on the scale of 'position'."),
        "max_length": num(""),
    }
    for _k in ("max_angle", "max_length"):
        del limit_params[_k]["description"]

    shared = {  # add_joint's values, which edit_joint takes too
        "offset": num("Fixed, revolute, ball: distance of b's reference from a's along a's direction "
                      "(mm; with opposed faces a positive value leaves a gap). Distance joint: the distance."),
        "angle": num("Fixed, slider: rotation of b about the joint axis (degrees). Angle joint: the angle "
                     "between the axes."),
        "radius": num("rack_pinion: pitch radius of the pinion (b). gears, belt: pitch radius of a's gear or "
                      "pulley.", minimum=0),
        "radius_b": num("gears, belt: pitch radius of b's gear or pulley.", minimum=0),
        "pitch": num("screw: lead (mm per turn).", minimum=0),
        "hand": enum("gears whose axes cross without meeting (crossed helical gears, with radius and radius_b "
                     "in the ratio of the teeth; a worm drive, in the ratio starts : teeth, the worm's the "
                     "smaller): the hand of the teeth (of the gear with the larger helix angle, the worm, if the "
                     "two differ). Default right.", ["right", "left"]),
        "hypoid": boolean("gears whose axes cross without meeting: true for hypoid gears (offset bevel gears, "
                          "with radius and radius_b in the ratio of the teeth), which turn the way bevel gears "
                          "do, from the side of the crossing each gear is on; hand is then not used. Default "
                          "false: crossed helical gears or a worm drive."),
    }

    @reg.tool(
        "add_joint",
        """
        Mate two parts of an assembly with a joint, solve, and return the parts that moved (global
        placements) and the remaining degrees of freedom (an estimate: 6 per free part minus what each
        joint removes). The joint's coordinate systems sit on the references: a planar face's center
        with its normal, a cylinder's or circle's axis through its center, a vertex, or the part's
        origin. Joints: fixed (no motion), revolute (turns about the axis), cylindrical (turns and
        slides), slider (slides), ball, distance, parallel, perpendicular, angle; couplings between
        joints: rack_pinion, screw (the rack or nut part needs a slider joint), gears, belt; grounded
        fixes part 'a' in place. Revolute, slider and cylindrical joints can have limits and report
        their 'position' (angle, length). If the solver fails the joint is not added. Pick references
        with get_topology on the part in the assembly, where the parts meet: a circular edge or
        cylindrical face for coaxial parts, a planar face for flush or touching faces; orientation
        'aligned' for flush faces, 'opposed' for faces in contact.
        """,
        dict({
            "type": enum("Joint type.", joint_types),
            "a": string("First reference 'Part:Face3' / 'Part:Edge5' / 'Part:Vertex1' or just 'Part' (its "
                        "origin). Usually on the part that stays put."),
            "b": string("Second reference, on the part to move (not used for grounded)."),
            "assembly": string("Assembly name (default: the assembly the parts belong to)."),
            "orientation": enum("How the reference directions (face normal, axis) end up: 'aligned' (same way: "
                                "flush faces), 'opposed' (facing each other: faces in contact), or 'auto' (whichever "
                                "is closer to the current position). Fixed, revolute, cylindrical, slider only.",
                                ["auto", "aligned", "opposed"], default="auto"),
            "label": string("Label for the joint."),
        }, **dict(shared, **limit_params)),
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
        limits = _limit_args(jtype, a)
        _check_hand(jtype, a)
        _check_coupling(asm, jtype, part_a, part_b)
        before = {p.Name: api.global_placement_of(asm, p) for p in api.components(asm)}

        with ctx.link_creation_step(asm.Document, "add_joint"):
            joint = api.new_joint(asm, ftype, a.get("label") or "", ctx.gui_available)
            api.set_values(joint, **values)
            if a.get("hand"):
                api.set_worm_hand(joint, a["hand"])
            if a.get("hypoid"):
                api.set_hypoid(joint, True)
        _set_limits(joint, limits)
        api.connect(joint, api.make_ref(asm, part_a, el_a), api.make_ref(asm, part_b, el_b))
        side_a = api.side_of(asm, joint, part_a)
        sign = _axis_sign(ctx, asm, joint, side_a, part_a, el_a)
        if ftype in ("Fixed", "Revolute", "Cylindrical", "Slider", "Ball") and (a.get("offset") or a.get("angle")):
            api.set_offset(joint, side_a, sign * float(a.get("offset") or 0.0), sign * float(a.get("angle") or 0.0))
        code = api.solve(asm)
        code, orientation = _orient(asm, joint, code, part_a, el_a, part_b, el_b, a["orientation"])
        _check_solved(asm, joint, code, "the joint was not added")
        out = _joint_result(ctx, asm, joint, jtype, part_a, el_a, part_b, el_b, side_a, sign, orientation)
        out["moved"] = _moved(ctx, asm, before)
        out.update(_status(asm))
        if code == -2:
            out["warning"] = "redundant constraints: another joint already removes some of the same motion"
        return out

    @reg.tool(
        "edit_joint",
        """
        Change a joint in place and solve again; the values mean what they mean in add_joint, and only
        those you pass change: references, type, orientation, offset, angle, radius, radius_b, pitch,
        limits, label, suppressed. Returns what add_joint returns. If the solver fails, nothing changes.
        """,
        dict({
            "joint": string("Joint name or label."),
            "assembly": string("Assembly name (default: the joint's)."),
            "type": enum("New joint type.", list(api.JOINT_TYPES)),
            "a": string("New references 'Part:Face3' (pass both a and b)."),
            "b": without_descriptions(string("")),
            "orientation": enum("'aligned', 'opposed', or 'auto' (keep).", ["auto", "aligned", "opposed"],
                                default="auto"),
            "clear_limits": boolean("Remove all limits first.", default=False),
            "suppressed": boolean("Suppress the joint, or false to activate it again."),
            "label": string("New label."),
        }, **{k: without_descriptions(v) for k, v in dict(shared, **limit_params).items()}),
        required=["joint"],
        mutates=True,
        category="assembly",
    )
    def edit_joint(ctx: FreeCADContext, a: Dict[str, Any]):
        joint, asm = find_joint(ctx, a["joint"], a.get("assembly"))
        if bool(a.get("a")) != bool(a.get("b")):
            raise ToolError("pass both 'a' and 'b' to change the references (the current ones are %s and %s)"
                            % _joint_refs(asm, joint))
        ftype = api.joint_type(joint)
        if a.get("type"):
            ftype = api.JOINT_TYPES[a["type"]]
            if ftype not in api.supported_joint_types():
                raise ToolError("this FreeCAD has no %s joint" % a["type"])
        jtype = _tool_type(ftype)
        if a.get("a"):
            name_a, el_a = split_ref(a["a"])
            name_b, el_b = split_ref(a["b"])
            part_a, part_b = part_in(ctx, asm, name_a), part_in(ctx, asm, name_b)
            if part_a is part_b:
                raise ToolError("a and b are both on %s; a joint connects two different parts" % part_a.Name)
            _check_element(part_a, el_a)
            _check_element(part_b, el_b)
        else:
            part_a, part_b = api.joint_parts(asm, joint)
            if part_a is None or part_b is None:
                raise ToolError("%s has no two parts to connect; pass 'a' and 'b'" % joint.Name)
            el_a, el_b = api.ref_element(joint.Reference1), api.ref_element(joint.Reference2)
        values = _joint_values(jtype, a, current=joint) if _has_value_args(jtype, a) or a.get("type") else {}
        limits = _limit_args(jtype, a)
        _check_hand(jtype, a)
        if a.get("type"):
            _check_coupling(asm, jtype, part_a, part_b)
        before = {p.Name: api.global_placement_of(asm, p) for p in api.components(asm)}
        changed: List[str] = []

        if a.get("label"):
            joint.Label = a["label"]
            changed.append("label")
        if a.get("suppressed") is not None:
            api.suppress(joint, a["suppressed"])
            changed.append("suppressed" if a["suppressed"] else "activated")
        if a.get("type") and ftype != api.joint_type(joint):
            label = joint.Label
            api.set_type(joint, ftype)
            if a.get("label"):
                joint.Label = label
            changed.append("type")
        if values:
            api.set_values(joint, **values)
            changed.append("values")
        if a.get("hand"):
            api.set_worm_hand(joint, a["hand"])
            changed.append("hand")
        if a.get("hypoid") is not None and (a["hypoid"] or api.is_hypoid(joint)):
            api.set_hypoid(joint, a["hypoid"])
            changed.append("hypoid")
        if a.get("clear_limits"):
            for name in api.LIMIT_PROPS:
                if hasattr(joint, api.LIMIT_PROPS[name][0]):
                    api.set_limit(joint, name, None)
            changed.append("limits cleared")
        if limits:
            _set_limits(joint, limits)
            changed.append("limits")
        if a.get("a"):
            api.connect(joint, api.make_ref(asm, part_a, el_a), api.make_ref(asm, part_b, el_b))
            changed.append("references")
        side_a = api.side_of(asm, joint, part_a)
        sign = _axis_sign(ctx, asm, joint, side_a, part_a, el_a)
        if ftype in ("Fixed", "Revolute", "Cylindrical", "Slider", "Ball") and (
                a.get("offset") is not None or a.get("angle") is not None):
            cur_off, cur_angle = api.get_offset(joint, side_a)
            off = sign * float(a["offset"]) if a.get("offset") is not None else cur_off
            ang = sign * float(a["angle"]) if a.get("angle") is not None else cur_angle
            api.set_offset(joint, side_a, off, ang)
            changed.append("offset")
        if not changed and a["orientation"] == "auto":
            raise ToolError("nothing to change: pass the values to change (references, offset, angle, limits, "
                            "type, suppressed, label)")
        code = api.solve(asm)
        code, orientation = _orient(asm, joint, code, part_a, el_a, part_b, el_b, a["orientation"])
        if a["orientation"] != "auto":
            changed.append("orientation")
        if api.is_active(joint):
            _check_solved(asm, joint, code, "the joint was not changed")
        elif code not in (0, -2):
            raise ToolError("the assembly solver failed (%s) without this joint, so it was not changed"
                            % api.SOLVE_ERRORS.get(code, "code %d" % code))
        out = _joint_result(ctx, asm, joint, jtype, part_a, el_a, part_b, el_b, side_a, sign, orientation)
        out["changed"] = changed
        if not api.is_active(joint):
            out["suppressed"] = True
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
            "holes": boolean("Also check holes in touching parts that should line up: offset axes (a bolt "
                             "would not pass) or different sizes.", default=False),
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
        if a.get("holes"):
            from .assembly_more import hole_report

            out.update(hole_report(items, pairs))
            out["ok"] = out["ok"] and not out["misaligned"]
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
            "cost_batch": integer("Add each part's rough unit and line cost per assembly, for a batch of this many "
                                  "assemblies (as estimate_assembly_cost: an estimate, not a quote).", minimum=1),
        },
        category="assembly",
    )
    def bill_of_materials(ctx: FreeCADContext, a: Dict[str, Any]):
        asm = find_assembly(ctx, a.get("assembly"))
        rows = bom_rows(asm, a["flatten"])
        cost = None
        if a.get("cost_batch"):
            if not a["flatten"]:
                raise ToolError("costs are per part: leave flatten on with cost_batch")
            cost = add_costs(ctx, asm, rows, int(a["cost_batch"]))
        out: Dict[str, Any] = {"assembly": asm.Name, "label": asm.Label, "rows": rows, "totals": bom_totals(rows)}
        if cost is not None:
            out["cost"] = cost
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
            if cost is not None:
                text += cost_footer(cost, fmt)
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


def _loose_part(ctx: FreeCADContext, name: str):
    """An object that create_assembly can put into the new assembly as a part: a shape of its own (a
    PartDesign feature stands for its Body), not a part of another assembly."""
    obj = ctx.get(name)
    body = ctx.body_of(obj)
    if body is not None:
        obj = body
    if not _has_geometry(obj):
        raise ToolError("%s is no solid, surface or mesh, so it cannot be a part" % obj.Label)
    ctx.check_not_replaced(obj)
    if api.has_solver(geo_parent(obj)):
        raise ToolError("%s is already a part of %s" % (obj.Label, geo_parent(obj).Label))
    return obj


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


def _joint_values(jtype: str, a: Dict[str, Any], current=None) -> Dict[str, Any]:
    """The joint's own values from the tool's arguments. With ``current`` (edit_joint), missing values keep
    the joint's current ones."""
    def given(key: str) -> bool:
        return a.get(key) is not None

    def now(prop: str) -> float:
        return api._number(getattr(current, prop, 0.0)) if current is not None else 0.0

    if jtype == "distance":
        return {"distance": float(a["offset"]) if given("offset") else now("Distance")}
    if jtype == "angle":
        if not given("angle"):
            if current is None:
                raise ToolError("an angle joint needs 'angle' (degrees between the two axes)")
            return {}
        return {"angle": float(a["angle"])}
    if jtype == "rack_pinion":
        radius = float(a["radius"]) if given("radius") else now("Distance")
        if not radius:
            raise ToolError("a rack_pinion joint needs 'radius', the pitch radius of the pinion")
        return {"distance": radius}
    if jtype == "screw":
        pitch = float(a["pitch"]) if given("pitch") else now("Distance")
        if not pitch:
            raise ToolError("a screw joint needs 'pitch', the lead of the thread (mm per turn)")
        return {"distance": pitch}
    if jtype in ("gears", "belt"):
        r1 = float(a["radius"]) if given("radius") else now("Distance")
        r2 = float(a["radius_b"]) if given("radius_b") else now("Distance2")
        if not r1 or not r2:
            raise ToolError("a %s joint needs 'radius' and 'radius_b', the pitch radii of both %s"
                            % (jtype, "gears" if jtype == "gears" else "pulleys"))
        return {"distance": r1, "distance2": r2}
    return {}


def _check_hand(jtype: str, a: Dict[str, Any]) -> None:
    if a.get("hand") and jtype != "gears":
        raise ToolError("'hand' is the hand of the teeth, for a gears joint between crossed helical gears or a "
                        "worm drive; this is a %s joint" % jtype)
    if a.get("hypoid") and jtype != "gears":
        raise ToolError("'hypoid' marks a gears joint between hypoid gears; this is a %s joint" % jtype)


def _has_value_args(jtype: str, a: Dict[str, Any]) -> bool:
    keys = {"distance": ("offset",), "angle": ("angle",), "rack_pinion": ("radius",), "screw": ("pitch",),
            "gears": ("radius", "radius_b"), "belt": ("radius", "radius_b")}.get(jtype, ())
    return any(a.get(k) is not None for k in keys)


def _limit_args(jtype: str, a: Dict[str, Any]) -> Dict[str, float]:
    """The limits passed to add_joint / edit_joint, checked against the joint type."""
    wanted = {k: float(a[k]) for k in api.LIMIT_PROPS if a.get(k) is not None}
    if not wanted:
        return {}
    allowed = api.limit_kinds(api.JOINT_TYPES.get(jtype, ""))
    bad = [k for k in wanted if k not in allowed]
    if bad:
        raise ToolError("a %s joint has %s; %s %s not apply. Angle limits: revolute and cylindrical joints; "
                        "length limits: slider and cylindrical joints."
                        % (jtype, "limits " + ", ".join(allowed) if allowed else "no limits", ", ".join(bad),
                           "does" if len(bad) == 1 else "do"))
    for lo, hi in (("min_angle", "max_angle"), ("min_length", "max_length")):
        if lo in wanted and hi in wanted and wanted[lo] > wanted[hi]:
            raise ToolError("%s (%g) is larger than %s (%g)" % (lo, wanted[lo], hi, wanted[hi]))
    return wanted


def _set_limits(joint, limits: Dict[str, float]) -> None:
    if not limits:
        return
    if not api.has_limits(joint):
        raise ToolError("this FreeCAD's joints have no limits (they need FreeCAD 1.0 or newer)")
    for name, value in limits.items():
        api.set_limit(joint, name, value)
    current = api.get_limits(joint)  # a limit left over on the other side must not cross the new one
    for lo, hi in (("min_angle", "max_angle"), ("min_length", "max_length")):
        if lo in current and hi in current and current[lo] > current[hi]:
            raise ToolError("%s (%g) would be larger than %s (%g); change both, or pass clear_limits"
                            % (lo, current[lo], hi, current[hi]))


def _check_coupling(asm, jtype: str, part_a, part_b) -> None:
    """A screw or rack-and-pinion joint couples a turning part with a sliding one: FreeCAD ignores it
    unless one of the two parts has a slider joint. Gears and belt joints crash FreeCAD 1.0's solver."""
    if jtype in ("gears", "belt"):
        import FreeCAD

        if (0, 0) < version_tuple(FreeCAD) < (1, 1):
            raise ToolError("%s joints crash FreeCAD 1.0's assembly solver; they need FreeCAD 1.1 or newer. "
                            "Use a revolute joint on each part and drive them separately." % jtype)
    if jtype not in ("screw", "rack_pinion"):
        return
    for j in api.joints(asm):
        if api.joint_type(j) == "Slider" and api.is_active(j) and {p.Name for p in api.joint_parts(asm, j) if p} & {
                part_a.Name, part_b.Name}:
            return
    raise ToolError("a %s joint couples a turning part with a sliding one, and FreeCAD ignores it unless one of "
                    "%s and %s has a slider joint (the %s). Add that slider joint first, and a revolute joint "
                    "for the turning part." % (jtype, part_a.Name, part_b.Name,
                                               "nut or carriage" if jtype == "screw" else "rack"))


def _tool_type(ftype: str) -> str:
    for k, v in api.JOINT_TYPES.items():
        if v == ftype:
            return k
    return ftype.lower()


def find_joint(ctx: FreeCADContext, ref: str, assembly: Optional[str] = None):
    """(joint, assembly) for a joint name or label."""
    obj = ctx.get(ref)
    if not api.is_joint(obj):
        asm = find_assembly(ctx, assembly, hint=obj) if assembly or api.is_container(geo_parent(obj)) else None
        names = ", ".join("%s (%s)" % (j.Name, j.Label) for j in api.joints(asm))[:600] if asm is not None else ""
        raise ToolError("%s is not a joint%s" % (obj.Name, "; joints: " + names if names else ""))
    asm = None
    for o in obj.InList:
        if o.TypeId == api.JOINT_GROUP_TYPE:
            asm = geo_parent(o) or next((p for p in o.InList if api.has_solver(p)), None)
    if asm is None:
        asm = find_assembly(ctx, assembly)
    return obj, asm


def _joint_refs(asm, joint) -> Tuple[str, str]:
    a, b = api.joint_parts(asm, joint)
    return (_ref_text(a, api.ref_element(joint.Reference1)) if a else "none",
            _ref_text(b, api.ref_element(joint.Reference2)) if b else "none")


def _axis_sign(ctx: FreeCADContext, asm, joint, side_a: int, part_a, el_a: str) -> float:
    """-1 when the joint axis (Z of a's coordinate system) points against a's face normal or axis."""
    dir_a = element_direction(asm, part_a, el_a)
    z = api.jcs_global(asm, joint, side_a).Rotation.multVec(ctx.App.Vector(0, 0, 1))
    return -1.0 if dir_a is not None and z.dot(dir_a) < 0 else 1.0


def _orient(asm, joint, code: int, part_a, el_a: str, part_b, el_b: str, wanted: str) -> Tuple[int, Optional[str]]:
    """Flip the free part if the joint's orientation is not the one wanted. Returns (solver code,
    orientation)."""
    ftype = api.joint_type(joint)
    orientation = None
    if ftype in api.ORIENTED_JOINTS:
        orientation = _orientation(asm, part_a, el_a, part_b, el_b)
        if orientation is not None and wanted != "auto" and orientation != wanted and code in (0, -2):
            api.flip(joint)
            code = api.solve(asm)
            orientation = _orientation(asm, part_a, el_a, part_b, el_b)
            if orientation != wanted and code in (0, -2):
                raise ToolError("could not turn %s %s to %s; the other joints hold it. Nothing was changed."
                                % (part_b.Name, orientation, wanted))
    return code, orientation


def _check_solved(asm, joint, code: int, what: str) -> None:
    if code not in (0, -2):
        raise ToolError(
            "the assembly solver failed (%s), so %s. %s"
            % (api.SOLVE_ERRORS.get(code, "code %d" % code), what,
               "Ground a part first (add_joint type=grounded)." if code == -6 else
               "Check the references, or whether existing joints already fix these parts (get_object_details on "
               "the joints).")
        )
    problems = api.check_joint(asm, joint)
    if problems:
        raise ToolError("the solver could not satisfy the joint (%s); it probably conflicts with the existing "
                        "joints, so %s." % ("; ".join(problems), what))


def _joint_result(ctx: FreeCADContext, asm, joint, jtype: str, part_a, el_a: str, part_b, el_b: str, side_a: int,
                  sign: float, orientation: Optional[str]) -> Dict[str, Any]:
    frame = api.jcs_global(asm, joint, side_a)
    out: Dict[str, Any] = {
        "joint": joint.Name, "label": joint.Label, "type": jtype, "a": _ref_text(part_a, el_a),
        "b": _ref_text(part_b, el_b), "location": rv(frame.Base),
        "axis": rv(frame.Rotation.multVec(ctx.App.Vector(0, 0, sign))),
    }
    if orientation:
        out["orientation"] = orientation
    position = api.joint_position(asm, joint)
    if position:
        out["position"] = {k: r(v, 3) for k, v in position.items()}
    limits = api.get_limits(joint)
    if limits:
        out["limits"] = {k: r(v, 3) for k, v in limits.items()}
        outside = _outside_limits(position, limits)
        if outside:
            out["limit_warning"] = outside
    return out


def _outside_limits(position: Dict[str, float], limits: Dict[str, float], tol: float = 1e-3) -> str:
    """Why ``position`` is outside ``limits`` ('' when it is within them)."""
    for kind, unit in (("angle", "deg"), ("length", "mm")):
        if kind not in position:
            continue
        v = position[kind]
        lo, hi = limits.get("min_" + kind), limits.get("max_" + kind)
        if (lo is not None and v < lo - tol) or (hi is not None and v > hi + tol):
            return ("the joint's %s (%.4g %s) is outside its limits (%s to %s); the solver did not move it "
                    "inside them, so check them against the position" % (
                        kind, v, unit, "%g" % lo if lo is not None else "-", "%g" % hi if hi is not None else "-"))
    return ""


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
