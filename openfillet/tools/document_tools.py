"""Document, object and property tools."""

from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, List

from . import assembly_api as api
from .drawing_pages import drawing_summary
from .fc import PREPARE_SUFFIX, FreeCADContext, center_of, geo_parent, global_placement, r, recompute_from_sheet, rv
from .io_tools import resolve_in_root
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string, vec3
from .units import quantity_text

_HELPER_TYPES = {"App::Origin", "App::Line", "App::Plane", "App::Point", "App::LocalCoordinateSystem"}
_SKIP_PROPS = {"Shape", "Proxy", "ExpressionEngine", "Label2", "Visibility", "AttacherType", "_Body", "AttacherEngine"}


def format_value(ctx: FreeCADContext, obj, prop: str) -> Any:
    try:
        value = obj.getPropertyByName(prop)
    except Exception as exc:
        return "<unreadable: %s>" % exc
    return _fmt(ctx, value)


def _fmt(ctx: FreeCADContext, value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return r(value, 6)
    tname = type(value).__name__
    if tname == "Quantity":
        return quantity_text(value)  # exact, in mm/deg/...: not the user's unit schema or decimals
    if tname == "Vector":
        return rv(value, 6)
    if tname == "Placement":
        return ctx.describe_placement(value)
    if tname == "Rotation":
        return {"axis": rv(value.Axis), "angle_deg": r(math.degrees(value.Angle))}
    if hasattr(value, "TypeId") and hasattr(value, "Name") and hasattr(value, "Document"):
        return value.Name  # linked document object
    if isinstance(value, tuple) and len(value) == 2 and hasattr(value[0], "Name"):
        return {"object": value[0].Name, "elements": list(value[1]) if isinstance(value[1], (list, tuple)) else value[1]}
    if isinstance(value, (list, tuple)):
        if depth > 1:
            return "<%d items>" % len(value)
        items = [_fmt(ctx, v, depth + 1) for v in value[:50]]
        if len(value) > 50:
            items.append("... %d more" % (len(value) - 50))
        return items
    if tname in ("Shape", "TopoShape"):
        return "<shape>"
    if tname == "Material" and hasattr(value, "UUID"):  # FreeCAD 1.0+ ShapeMaterial
        return getattr(value, "Name", "") or "<material>"
    text = str(value)
    return text if len(text) < 300 else text[:300] + "..."


def _used_cells(sheet: Any) -> List[str]:
    """The addresses of a spreadsheet's cells that hold something (content or an alias)."""
    for name in ("getUsedCells", "getNonEmptyCells"):
        fn = getattr(sheet, name, None)
        if fn is not None:
            try:
                return list(fn())
            except Exception:
                continue
    return ["%s%d" % (col, row) for row in range(1, 500) for col in "ABCDEFGH"]  # pragma: no cover


def _users(obj) -> List[Any]:
    """The objects that depend on ``obj``: not a Body, a group or an assembly that only holds it (deleting a
    joint or a part must not take its assembly along)."""
    def only_holds(other) -> bool:
        if other.TypeId == "PartDesign::Body":
            return True
        return other.TypeId.startswith(("App::DocumentObjectGroup", "App::Part", "Assembly::")) and any(
            member is obj or getattr(member, "Name", None) == obj.Name for member in getattr(other, "Group", None) or [])

    users = [o for o in obj.InList if not only_holds(o)]
    asm = geo_parent(obj)
    if api.has_solver(asm) and not api.is_joint(obj) and not api.is_ground(obj):
        # FreeCAD 1.0's joints refer to the assembly and the part's path in it, not to the part
        names = {o.Name for o in users}
        users += [j for j in api.joints(asm) if j.Name not in names and any(p is obj for p in api.joint_parts(asm, j))]
    return users


def register(reg: ToolRegistry) -> None:
    # ------------------------------------------------------------------
    @reg.tool(
        "get_document_info",
        """
        Overview of the active FreeCAD document: every object with its internal name, label, type,
        parent body, bounding box, volume and validity, plus the current selection. Call this first
        to understand the model before changing it.
        """,
        {
            "include_hidden": boolean("Include hidden objects (default true).", default=True),
            "max_objects": integer("Maximum number of objects to list (default 200).", default=200, minimum=1),
        },
        category="inspect",
    )
    def get_document_info(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        doc = App.ActiveDocument
        docs = [d for d in App.listDocuments()]
        if doc is None:
            return {"active_document": None, "open_documents": docs, "hint": "use manage_document to create one"}
        objs = [o for o in doc.Objects if o.TypeId not in _HELPER_TYPES]
        # drawing views, dimensions and templates are summarised by their page (see get_drawing_info)
        objs = [o for o in objs if not o.TypeId.startswith("TechDraw::") or o.TypeId == "TechDraw::DrawPage"]
        if not a["include_hidden"]:
            objs = [o for o in objs if getattr(o, "Visibility", True)]
        listed = []
        for o in objs[: a["max_objects"]]:
            d = ctx.describe(o)
            if o.TypeId == "TechDraw::DrawPage":
                d["drawing"] = drawing_summary(o)
            listed.append(d)
        info: Dict[str, Any] = {
            "active_document": doc.Name,
            "label": doc.Label,
            "file": doc.FileName or None,
            "open_documents": docs,
            "object_count": len(objs),
            "objects": listed,
        }
        if len(objs) > a["max_objects"]:
            info["truncated"] = True
        body = ctx.active_body()
        if body is not None:
            info["active_body"] = body.Name
            tip = getattr(body, "Tip", None)
            info["active_body_tip"] = tip.Name if tip is not None else None
        sel = _selection(ctx)
        if sel:
            info["selection"] = sel
        bad = ctx.invalid_objects(doc)
        if bad:
            info["objects_with_errors"] = bad
        return info

    # ------------------------------------------------------------------
    @reg.tool(
        "get_object_details",
        """
        Full details of one object: shape summary, placement, editable properties with values and
        units, expressions, and for sketches the geometry and constraints (with indices) and whether
        the sketch is fully constrained.
        """,
        {
            "object": string("Object name or label."),
            "include_properties": boolean("Include the property list (default true).", default=True),
        },
        required=["object"],
        category="inspect",
    )
    def get_object_details(ctx: FreeCADContext, a: Dict[str, Any]):
        obj = ctx.get(a["object"])
        d = ctx.describe(obj, detail=True)
        if a["include_properties"]:
            props = {}
            for p in obj.PropertiesList:
                if p in _SKIP_PROPS:
                    continue
                try:
                    mode = obj.getEditorMode(p) or []
                except Exception:
                    mode = []
                if "Hidden" in mode:
                    continue
                props[p] = {"type": obj.getTypeIdOfProperty(p).replace("App::Property", ""), "value": format_value(ctx, obj, p)}
                if "ReadOnly" in mode:
                    props[p]["read_only"] = True
            d["properties"] = props
        expressions = getattr(obj, "ExpressionEngine", None) or []
        if expressions:
            d["expressions"] = {p: e for p, e in expressions}
        if obj.TypeId.startswith("Sketcher::"):
            d["sketch"] = sketch_details(ctx, obj)
        group = getattr(obj, "Group", None)
        if group:
            d["children"] = [o.Name for o in group]
        d["depends_on"] = [o.Name for o in obj.OutList if o.TypeId not in _HELPER_TYPES][:50]
        d["used_by"] = [o.Name for o in obj.InList][:50]
        return d

    # ------------------------------------------------------------------
    @reg.tool(
        "get_topology",
        """
        List faces, edges or vertices of an object's shape with geometric descriptions (type, center,
        normal/direction, radius, length, area). Use it to pick sub-elements for fillet, chamfer,
        shell, sketch attachment or measurement instead of guessing indices.
        Filters: 'aligned' keeps planar faces whose normal (or edges whose line direction / circle
        axis) is parallel to an axis; 'at' keeps elements lying at the extreme of the shape's
        bounding box (e.g. at='max_z' gives the top face or top edges).
        """,
        {
            "object": string("Object name or label."),
            "kind": enum("Which sub-elements to list.", ["faces", "edges", "vertices"]),
            "type_filter": string("Only this geometry type, e.g. Plane, Cylinder, Line, Circle."),
            "aligned": enum("Keep elements aligned with an axis; a sign (+z/-z) also checks the face normal direction.",
                            ["x", "y", "z", "+x", "-x", "+y", "-y", "+z", "-z"]),
            "at": enum("Keep elements at the bounding-box extreme.", ["min_x", "max_x", "min_y", "max_y", "min_z", "max_z"]),
            "near": vec3("Sort by distance to this point"),
            "limit": integer("Maximum elements to return (default 60).", default=60, minimum=1),
        },
        required=["object", "kind"],
        category="inspect",
    )
    def get_topology(ctx: FreeCADContext, a: Dict[str, Any]):
        obj = ctx.get_shape_obj(a["object"])
        shape = ctx.shape_of(obj)
        kind = a["kind"]
        elems = {"faces": shape.Faces, "edges": shape.Edges, "vertices": shape.Vertexes}[kind]
        prefix = {"faces": "Face", "edges": "Edge", "vertices": "Vertex"}[kind]
        bb = shape.BoundBox
        tol = max(bb.DiagonalLength * 1e-6, 1e-7)
        out = []
        for i, el in enumerate(elems, start=1):
            info = describe_element(ctx, el, prefix + str(i))
            if a.get("type_filter") and info.get("type", "").lower() != a["type_filter"].lower():
                continue
            if a.get("aligned") and not _aligned(info, a["aligned"]):
                continue
            if a.get("at") and not _at_extreme(el.BoundBox, bb, a["at"], tol):
                continue
            if a.get("near"):
                p = ctx.vec(a["near"])
                try:
                    info["distance"] = r(el.distToShape(_vertex(ctx, p))[0])
                except Exception:
                    info["distance"] = None
            out.append(info)
        if a.get("near"):
            out.sort(key=lambda d: d.get("distance") if d.get("distance") is not None else 1e30)
        total = len(out)
        out = out[: a["limit"]]
        res: Dict[str, Any] = {"object": obj.Name, "kind": kind, "count": total, "elements": out}
        if total > len(out):
            res["truncated"] = "%d more not shown; use filters" % (total - len(out))
        return res

    # ------------------------------------------------------------------
    @reg.tool(
        "get_selection",
        "The objects and sub-elements (faces/edges/vertices) the user has selected in the 3D view (\"this\", "
        "\"these edges\").",
        {},
        category="inspect",
    )
    def get_selection(ctx: FreeCADContext, a: Dict[str, Any]):
        return {"selection": _selection(ctx)}

    # ------------------------------------------------------------------
    @reg.tool(
        "manage_document",
        """
        Create, open, save or switch documents.
        actions: new (name), open (path), save (current file), save_as (path), activate (name), list.
        """,
        {
            "action": enum("What to do.", ["new", "open", "save", "save_as", "activate", "list"]),
            "name": string("Document name for new/activate."),
            "path": string("File path (.FCStd) for open/save_as."),
        },
        required=["action"],
        category="document",
    )
    def manage_document(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        action = a["action"]
        if action == "list":
            return {"documents": list(App.listDocuments()), "active": App.ActiveDocument.Name if App.ActiveDocument else None}
        if action == "new":
            doc = App.newDocument(a.get("name") or "Unnamed")
            ctx.ensure_undo(doc)
            _activate(ctx, doc.Name)
            return {"created": doc.Name}
        if action == "open":
            if not a.get("path"):
                raise ToolError("path is required")
            doc = App.openDocument(_confined(ctx, a["path"]))
            ctx.ensure_undo(doc)
            _activate(ctx, doc.Name)
            return {"opened": doc.Name, "objects": len(doc.Objects)}
        doc = ctx.active_doc()
        if action == "save":
            if not doc.FileName:
                raise ToolError("the document has never been saved; use save_as with a path")
            doc.save()
            return {"saved": doc.FileName}
        if action == "save_as":
            path = a.get("path")
            if not path:
                raise ToolError("path is required")
            if not path.lower().endswith(".fcstd"):
                path += ".FCStd"
            doc.saveAs(_confined(ctx, path))
            return {"saved": doc.FileName}
        if action == "activate":
            if a.get("name") not in App.listDocuments():
                raise ToolError("no open document %r; open documents: %s" % (a.get("name"), list(App.listDocuments())))
            _activate(ctx, a["name"])
            return {"active": a["name"]}
        raise ToolError("unknown action %r" % action)

    # ------------------------------------------------------------------
    @reg.tool(
        "delete_objects",
        "Delete objects (solids, sketches, features). Fails if other objects depend on them unless with_dependents "
        "is true.",
        {
            "objects": array({"type": "string"}, "Object names or labels."),
            "with_dependents": boolean("Also delete objects that use them (default false).", default=False),
        },
        required=["objects"],
        mutates=True,
        category="edit",
    )
    def delete_objects(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        targets = [ctx.get(n) for n in a["objects"]]
        names = {o.Name for o in targets}
        if a["with_dependents"]:
            stack = list(targets)
            while stack:
                o = stack.pop()
                for dep in _users(o):
                    if dep.Name not in names:
                        names.add(dep.Name)
                        stack.append(dep)
        else:
            for o in targets:
                deps = [d.Name for d in _users(o) if d.Name not in names]
                if deps:
                    raise ToolError("%s is used by %s; set with_dependents=true or delete those first" % (o.Name, ", ".join(deps)))
        doomed = [o for o in (doc.getObject(name) for name in names) if o is not None]
        for body in [o for o in doomed if o.TypeId == "PartDesign::Body"]:
            doomed += body.Group  # removed with their Body
        ctx.link_removal_step(doc, "delete_objects", doomed)
        removed = []
        for name in list(names):
            obj = doc.getObject(name)
            if obj is None:
                continue
            if obj.TypeId == "PartDesign::Body" and hasattr(obj, "removeObjectsFromDocument"):
                obj.removeObjectsFromDocument()
            else:
                body = ctx.body_of(obj)
                if body is not None and body is not obj:
                    try:
                        body.removeObject(obj)  # lets the Body relink its Tip / BaseFeature
                    except Exception:
                        pass
            if doc.getObject(name) is not None:
                doc.removeObject(name)
            removed.append(name)
        return {"deleted": sorted(removed)}

    # ------------------------------------------------------------------
    @reg.tool(
        "set_property",
        """
        Set a property of an object, as the user does in the Properties panel. 'value' is text:
        numbers or quantities with units ("12.5", "10 mm", "0.5 in", "45 deg"), yes/no, enumeration
        names, object names for links, vectors "(x, y, z) mm" or JSON [x,y,z], placements
        "(10, 0, 5) mm, 30 deg about +Z" or JSON {"position":[x,y,z],"rotation_axis":[0,0,1],"rotation_angle":30}.
        A value starting with "=" binds an expression ("=Params.thickness * 2"); a plain value replaces
        an expression that drove the property. 'property' may be a path: Placement.Base.x,
        Placement.Rotation.Angle, AttachmentOffset.Base.z, a sketch dimension Constraints.width (by name)
        or Constraints[5] (index from 0), Label to rename. Read-only properties are refused with the reason.
        Use get_object_details to see property names and types.
        """,
        {
            "object": string("Object name or label."),
            "property": string("Property name or path, e.g. Length, Radius, Placement.Base.z, Reversed, Constraints.width."),
            "value": string("New value as text (see description), or =expression."),
        },
        required=["object", "property", "value"],
        mutates=True,
        category="edit",
    )
    def set_property(ctx: FreeCADContext, a: Dict[str, Any]):
        from .property_edit import set_property as apply

        obj = ctx.get(a["object"])
        out = apply(ctx, obj, a["property"], a["value"], legacy=lambda ptype, text: coerce_property_value(ctx, ptype, text))
        out["result"] = ctx.later(obj, False)
        return out

    # ------------------------------------------------------------------
    @reg.tool(
        "set_expression",
        """
        Bind a property to an expression so it updates automatically (parametric design), e.g.
        object="Pad", property="Length", expression="Params.thickness * 2". Reference other objects by
        name (Box.Length) or label (<<My Box>>.Length). An empty expression removes the binding.
        """,
        {
            "object": string("Object name or label."),
            "property": string("Property name (use dotted paths for sub-values, e.g. Placement.Base.x)."),
            "expression": string("FreeCAD expression; empty string clears it."),
        },
        required=["object", "property", "expression"],
        mutates=True,
        category="edit",
    )
    def set_expression(ctx: FreeCADContext, a: Dict[str, Any]):
        obj = ctx.get(a["object"])
        expr = a["expression"].strip()
        try:
            obj.setExpression(a["property"], expr or None)
        except Exception as exc:
            raise ToolError("invalid expression for %s.%s: %s" % (obj.Name, a["property"], exc))
        return {"object": obj.Name, "property": a["property"], "expression": expr or None, "result": ctx.later(obj, False)}

    # ------------------------------------------------------------------
    @reg.tool(
        "set_parameters",
        """
        Create or update a parameter spreadsheet (one named parameter per row with an alias) so
        dimensions can be driven by set_expression. Values may include units ("25 mm").
        Returns the expression prefix to reference them, e.g. Params.width.
        """,
        {
            "spreadsheet": string("Spreadsheet name/label (default Params).", default="Params"),
            "parameters": array(
                {
                    "type": "object",
                    "properties": {
                        "name": string("Alias, a valid identifier like wall_thickness."),
                        "value": string("Value or expression, e.g. 3, '25 mm', 'width / 2'."),
                        "description": string("Optional comment."),
                    },
                    "required": ["name", "value"],
                },
                "Parameters to set.",
            ),
        },
        required=["parameters"],
        mutates=True,
        category="edit",
    )
    def set_parameters(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        label = a["spreadsheet"]
        sheet = doc.getObject(label) or (doc.getObjectsByLabel(label) or [None])[0]
        if sheet is None:
            sheet = doc.addObject("Spreadsheet::Sheet", label)
            sheet.Label = label
            sheet.set("A1", "Parameter")
            sheet.set("B1", "Value")
            sheet.set("C1", "Description")
        elif sheet.TypeId != "Spreadsheet::Sheet":
            raise ToolError("%s is not a spreadsheet" % label)
        # Existing aliases -> their cells, wherever they are: a sheet the user made by hand need not have
        # this tool's layout (a header row, names in column A, aliased values in column B).
        cells: Dict[str, str] = {}
        last_row = 1
        for cell in _used_cells(sheet):
            m = re.match(r"[A-Z]+(\d+)$", cell)
            if not m:
                continue
            last_row = max(last_row, int(m.group(1)))
            alias = sheet.getAlias(cell)
            if alias:
                cells[alias] = cell
        written = []
        for p in a["parameters"]:
            name = p["name"].strip()
            if not name.isidentifier():
                raise ToolError("parameter name %r must be a valid identifier" % name)
            value = str(p["value"]).strip()
            if not value.startswith(("=", "'")):
                value = "=" + value  # numbers, quantities and expressions all evaluate
            cell = cells.get(name)
            if cell is None:  # a new parameter: a row of its own under everything that is there
                last_row += 1
                cell = cells[name] = "B%d" % last_row
                sheet.set("A%d" % last_row, name)
                sheet.set(cell, value)
                sheet.setAlias(cell, name)
            else:
                sheet.set(cell, value)
            if p.get("description") and cell.startswith("B") and cell[1:].isdigit():
                sheet.set("C%s" % cell[1:], p["description"])
            written.append(name)
        recompute_from_sheet(doc, sheet)
        values = {}
        for name in written:
            try:
                values[name] = _fmt(ctx, getattr(sheet, name))
            except Exception:
                values[name] = None
        return {"spreadsheet": sheet.Name, "reference_as": "%s.<name>" % sheet.Name, "values": values}

    # ------------------------------------------------------------------
    @reg.tool(
        "set_appearance",
        "Show or hide objects, or set their color, transparency or appearance (a look for show, not a material).",
        {
            "objects": array({"type": "string"}, "Object names or labels."),
            "visible": boolean("Show or hide."),
            "color": array({"type": "number"}, "RGB color with components 0-1, e.g. [0.8, 0.2, 0.2].", minItems=3, maxItems=3),
            "transparency": integer("0 (opaque) to 100.", minimum=0, maximum=100),
            # every model reads these with each request, small context windows too: they stay short, and the
            # library checks the values (find_appearance, make_spec)
            "appearance": string("Library look, e.g. Oak, Chrome, Glossy plastic (takes the color). Default removes it."),
            "roughness": num("0 mirror, 1 matte."),
            "metallic": num("0 or 1."),
            "pattern_scale": num("2: twice as coarse."),
            "grain": string("auto, x, y or z."),
            "glow": num("1-2: a lit lamp."),
        },
        required=["objects"],
        category="view",
    )
    def set_appearance(ctx: FreeCADContext, a: Dict[str, Any]):
        from ..scene import appearance_library as library
        from ..scene.appearance import store_appearance, store_look, stored_appearance, stored_look

        entry = library.find_appearance(a["appearance"]) if a.get("appearance") is not None else None
        changes = {k: a[k] for k in library.OVERRIDES if a.get(k) is not None}
        changed = []
        looks: Dict[str, str] = {}
        for n in a["objects"]:
            obj = ctx.get(n)
            if a.get("visible") is not None:
                obj.Visibility = a["visible"]
            # A Body is drawn as one solid, so what is asked for one of its features goes to the Body.
            body = ctx.body_of(obj)
            target = body if body is not None else obj
            vo = getattr(obj, "ViewObject", None)
            color, transparency = a.get("color"), a.get("transparency")
            if entry is not None or changes:
                previous = stored_look(target)
                base = entry or library.find_appearance(previous["name"] if previous else library.DEFAULT_NAME)
                spec = library.make_spec(base, previous, **changes)
                if entry is not None:
                    # the appearance's own colour, unless it takes any colour and the object has one already
                    was = library.find_appearance(previous["name"]) if previous else None
                    own = (was is None or was.tintable) and (vo is not None or stored_appearance(target)[0] is not None)
                    if color is None and not (entry.tintable and own):
                        color = entry.color
                    if transparency is None:
                        transparency = entry.transparency
                store_look(target, None if spec == {"name": library.DEFAULT_NAME} else spec)
                looks[target.Name] = library.describe(spec)
            if vo is not None:
                views = [vo] + ([target.ViewObject] if target is not obj and getattr(target, "ViewObject", None) else [])
                for view in views if entry is not None else [vo]:
                    if color is not None and hasattr(view, "ShapeColor"):
                        view.ShapeColor = tuple(float(c) for c in color)
                    if transparency is not None and hasattr(view, "Transparency"):
                        view.Transparency = int(transparency)
            elif color is not None or transparency is not None:
                # No GUI: keep the colour on the object (the web viewer and capture_view use it).
                store_appearance(target, color, transparency)
            if vo is None or looks.get(target.Name):
                obj = target
            if obj.Name not in changed:
                changed.append(obj.Name)
        out: Dict[str, Any] = {"updated": changed}
        if looks:
            out["appearance"] = looks
        return out

    # ------------------------------------------------------------------
    @reg.tool(
        "undo",
        "Undo (or redo) the last changes to the model, e.g. to revert your own step that went wrong.",
        {
            "steps": integer("How many steps (default 1).", default=1, minimum=1, maximum=50),
            "redo": boolean("Redo instead of undo.", default=False),
        },
        category="edit",
    )
    def undo(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        stack = "RedoNames" if a["redo"] else "UndoNames"
        step = doc.redo if a["redo"] else doc.undo
        done = []
        for _ in range(a["steps"]):
            names = list(getattr(doc, stack, []) or [])
            if not names:
                break
            step()
            done.append(names[0])
            # A tool that ran as a "(prepare)" step plus its main step is undone / redone as one.
            follow = list(getattr(doc, stack, []) or [])
            if follow and (follow[0] == names[0] + PREPARE_SUFFIX if not a["redo"]
                           else names[0].endswith(PREPARE_SUFFIX) and follow[0] == names[0][:-len(PREPARE_SUFFIX)]):
                step()
                done.append(follow[0])
        doc.recompute()
        return {"redone" if a["redo"] else "undone": done, "remaining_undo": list(getattr(doc, "UndoNames", []) or [])[:10]}

    # ------------------------------------------------------------------
    @reg.tool(
        "recompute",
        "Recompute (rebuild) the active FreeCAD document and report objects in an error state.",
        {},
        category="edit",
    )
    def recompute(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        doc.recompute()
        bad = ctx.invalid_objects(doc)
        return {"recomputed": doc.Name, "objects_with_errors": bad or None}


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------


def _confined(ctx: FreeCADContext, path: str) -> str:
    """``path`` unchanged, or resolved inside the context's ``file_root`` (MCP --root) when it has one."""
    root = getattr(ctx, "file_root", None)
    return resolve_in_root(root, path) if root else path


def _activate(ctx: FreeCADContext, name: str) -> None:
    # Tools act on App.ActiveDocument; the GUI follows the application's active document.
    ctx.App.setActiveDocument(name)


def _selection(ctx: FreeCADContext) -> List[Dict[str, Any]]:
    if ctx.Gui is None:
        # The web app stores what the user picked in its viewer with each message.
        return [dict(item) for item in ctx.state.get("selection") or []]
    out = []
    try:
        for s in ctx.Gui.Selection.getSelectionEx():
            item: Dict[str, Any] = {"object": s.ObjectName, "label": s.Object.Label}
            if s.SubElementNames:
                item["elements"] = list(s.SubElementNames)
            if getattr(s, "PickedPoints", None):
                item["picked_points"] = [rv(p) for p in s.PickedPoints[:5]]
            out.append(item)
    except Exception:
        pass
    return out


def _vertex(ctx: FreeCADContext, p):
    import Part  # type: ignore

    return Part.Vertex(p)


def describe_element(ctx: FreeCADContext, el, name: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {"name": name}
    st = type(el).__name__
    try:
        if st == "Face":
            surf = el.Surface
            info["type"] = type(surf).__name__
            info["area"] = r(el.Area, 3)
            c = el.CenterOfMass
            info["center"] = rv(c)
            try:
                u, v = el.Surface.parameter(c)
                n = el.normalAt(u, v)
                if info["type"] == "Plane":
                    info["normal"] = rv(n)
            except Exception:
                pass
            if hasattr(surf, "Radius"):
                info["radius"] = r(surf.Radius)
            if hasattr(surf, "Axis") and info["type"] in ("Cylinder", "Cone", "Toroid", "SurfaceOfRevolution"):
                info["axis"] = rv(surf.Axis)
                try:
                    info["axis_point"] = rv(center_of(surf))
                except Exception:
                    pass
        elif st == "Edge":
            curve = el.Curve
            info["type"] = type(curve).__name__
            info["length"] = r(el.Length)
            vs = el.Vertexes
            if vs:
                info["start"] = rv(vs[0].Point)
                if len(vs) > 1:
                    info["end"] = rv(vs[-1].Point)
            if info["type"] == "Line":
                d = vs[-1].Point.sub(vs[0].Point) if len(vs) > 1 else None
                if d is not None and d.Length > 0:
                    d.normalize()
                    info["direction"] = rv(d)
            if hasattr(curve, "Radius"):
                info["radius"] = r(curve.Radius)
            if info["type"] in ("Circle", "ArcOfCircle", "Ellipse", "ArcOfEllipse"):
                info["center"] = rv(center_of(curve))
            if hasattr(curve, "Axis") and info["type"] in ("Circle", "Ellipse"):
                info["axis"] = rv(curve.Axis)
            info["closed"] = bool(el.isClosed())
        elif st == "Vertex":
            info["type"] = "Vertex"
            info["point"] = rv(el.Point)
    except Exception as exc:  # pragma: no cover
        info["error"] = str(exc)
    return info


def _aligned(info: Dict[str, Any], spec: str) -> bool:
    axis = spec[-1]
    sign = spec[0] if len(spec) == 2 else ""
    idx = "xyz".index(axis)
    vec = info.get("normal") or info.get("direction") or info.get("axis")
    if not vec:
        return False
    comp = vec[idx]
    others = [abs(vec[i]) for i in range(3) if i != idx]
    if abs(abs(comp) - 1.0) > 1e-3 or max(others) > 1e-3:
        return False
    if sign and "normal" in info:
        return (comp > 0) == (sign == "+")
    return True


def _at_extreme(ebb, bb, spec: str, tol: float) -> bool:
    which, axis = spec.split("_")
    A = axis.upper()
    if which == "max":
        return getattr(ebb, A + "Min") >= getattr(bb, A + "Max") - tol
    return getattr(ebb, A + "Max") <= getattr(bb, A + "Min") + tol


def sketch_details(ctx: FreeCADContext, sk) -> Dict[str, Any]:
    geo = []
    for i, g in enumerate(sk.Geometry):
        item: Dict[str, Any] = {"index": i, "type": type(g).__name__}
        try:
            construction = sk.getConstruction(i) if hasattr(sk, "getConstruction") else False
        except Exception:
            construction = False
        if construction:
            item["construction"] = True
        tname = item["type"]
        try:
            if tname == "LineSegment":
                item["start"] = [r(g.StartPoint.x), r(g.StartPoint.y)]
                item["end"] = [r(g.EndPoint.x), r(g.EndPoint.y)]
            elif tname in ("Circle", "ArcOfCircle"):
                c = center_of(g)
                item["center"] = [r(c.x), r(c.y)]
                item["radius"] = r(g.Radius)
                if tname == "ArcOfCircle":
                    item["start"] = [r(g.StartPoint.x), r(g.StartPoint.y)]
                    item["end"] = [r(g.EndPoint.x), r(g.EndPoint.y)]
            elif tname == "Point":
                item["point"] = [r(g.X), r(g.Y)]
        except Exception:
            pass
        geo.append(item)
    cons = []
    for i, c in enumerate(sk.Constraints):
        item = {"index": i, "type": c.Type, "first": c.First}
        if c.Second not in (-2000, None) and c.Second >= -2:
            item["second"] = c.Second
        if c.Type in ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle"):
            val = c.Value
            item["value"] = r(math.degrees(val)) if c.Type == "Angle" else r(val)
        if c.Name:
            item["name"] = c.Name
        cons.append(item)
    out: Dict[str, Any] = {"geometry": geo, "constraints": cons}
    for attr in ("FullyConstrained",):
        if hasattr(sk, attr):
            try:
                out["fully_constrained"] = bool(getattr(sk, attr))
            except Exception:
                pass
    for attr, key in (("Conflicting", "conflicting"), ("Redundant", "redundant"), ("MalformedConstraints", "malformed")):
        val = getattr(sk, attr, None)
        if val:
            out[key] = list(val) if isinstance(val, (list, tuple)) else val
    try:
        out["closed_wires"] = sum(1 for w in sk.Shape.Wires if w.isClosed())
        out["open_wires"] = sum(1 for w in sk.Shape.Wires if not w.isClosed())
    except Exception:
        pass
    sup = getattr(sk, "AttachmentSupport", None)
    if sup is None:
        sup = getattr(sk, "Support", None)
    if sup:
        out["attached_to"] = _fmt(ctx, sup)
    out["map_mode"] = getattr(sk, "MapMode", None)
    pl = global_placement(sk)
    out["global_placement"] = ctx.describe_placement(pl)
    out["normal"] = rv(pl.Rotation.multVec(ctx.App.Vector(0, 0, 1)))
    return out


def coerce_property_value(ctx: FreeCADContext, ptype: str, text: str) -> Any:
    App = ctx.App
    t = ptype.replace("App::Property", "")
    s = text.strip()
    if t in ("Bool",):
        if s.lower() in ("true", "1", "yes", "on"):
            return True
        if s.lower() in ("false", "0", "no", "off"):
            return False
        raise ToolError("expected true/false")
    if t in ("Integer", "IntegerConstraint", "PercentConstraint"):
        return int(float(s))
    if t in ("Float", "FloatConstraint", "Precision"):
        return float(s)
    if t in ("String", "Enumeration", "Font", "Path", "File", "FileIncluded", "UUID"):
        return s
    if t in (
        "Length", "Distance", "Angle", "Quantity", "QuantityConstraint", "Area", "Volume", "Speed", "Acceleration",
        "Force", "Pressure", "Frequency", "VacuumPermittivity", "Mass",
    ):
        try:
            return float(s)
        except ValueError:
            try:
                return App.Units.Quantity(s)
            except Exception as exc:
                raise ToolError("could not parse quantity %r: %s" % (s, exc))
    if t in ("Vector", "VectorDistance", "Position", "Direction", "Move"):
        v = _json(s)
        if not isinstance(v, list) or len(v) != 3:
            raise ToolError("expected a JSON vector [x, y, z]")
        return ctx.vec(v)
    if t == "Placement":
        v = _json(s)
        if not isinstance(v, dict):
            raise ToolError('expected {"position":[x,y,z],"rotation_axis":[x,y,z],"rotation_angle":deg}')
        return ctx.placement(v.get("position"), v.get("rotation_axis"), v.get("rotation_angle", 0))
    if t in ("Link", "LinkChild", "LinkGlobal", "LinkHidden"):
        return None if s in ("", "null", "None") else ctx.get(s)
    if t in ("LinkList", "LinkListChild", "LinkListGlobal", "LinkListHidden"):
        v = _json(s)
        return [ctx.get(n) for n in (v if isinstance(v, list) else [v])]
    if t in ("LinkSub", "LinkSubChild", "LinkSubGlobal", "LinkSubHidden"):
        v = _json(s)
        if not isinstance(v, dict) or "object" not in v:
            raise ToolError('expected {"object": name, "elements": ["Face1", ...]}')
        return (ctx.get(v["object"]), list(v.get("elements") or []))
    if t in ("Color",):
        v = _json(s)
        return tuple(float(x) for x in v)
    # generic: try JSON, then the raw string
    try:
        return json.loads(s)
    except ValueError:
        return s


def _json(s: str) -> Any:
    try:
        return json.loads(s)
    except ValueError:
        raise ToolError("value must be valid JSON here, got %r" % s)
