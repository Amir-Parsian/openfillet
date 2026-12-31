"""Import / export tools."""

from __future__ import annotations

import math
import os
from typing import Any, Dict, List, Optional, Sequence

from ..drawing2d import DRAWING_FORMATS
from .fc import FreeCADContext, global_placement, in_container, replacement_chain
from .registry import ToolError, ToolRegistry, array, boolean, enum, num, string, vec3

MESH_FORMATS = {".stl", ".obj", ".ply", ".off", ".amf", ".3mf", ".smf"}
CAD_FORMATS = {".step", ".stp", ".iges", ".igs", ".brep", ".brp"}
GENERIC_STEP_LABEL = "Open CASCADE STEP translator"
# Containers and links: exported with their structure (STEP) or as one placed compound (other formats).
GROUP_TYPES = ("App::Part", "Assembly::AssemblyObject", "App::Link", "App::LinkGroup")


def resolve_path(ctx: FreeCADContext, path: str) -> str:
    """Absolute path for a tool's ``path`` argument.

    Relative paths are relative to the document's folder (or home). When the
    context has a ``file_root`` (the web app's project folder), paths are relative
    to it and may not leave it.
    """
    root = getattr(ctx, "file_root", None)
    if root:
        return resolve_in_root(root, path)
    path = os.path.expanduser(os.path.expandvars(path.strip()))
    if not os.path.isabs(path):
        doc = ctx.App.ActiveDocument
        base = os.path.dirname(doc.FileName) if doc is not None and doc.FileName else os.path.expanduser("~")
        path = os.path.join(base, path)
    return os.path.normpath(path)


def resolve_in_root(root: str, path: str) -> str:
    """``path`` inside ``root``; raises ToolError for paths that would leave it."""
    rel = path.strip().replace("\\", "/")
    root_real = os.path.realpath(root)
    if os.path.isabs(rel) or rel.startswith("~") or (len(rel) > 1 and rel[1] == ":"):
        # Accept an absolute path only if it already points into the project folder.
        candidate = os.path.realpath(os.path.expanduser(rel))
        if not _inside(root_real, candidate):
            raise ToolError("only files in the project folder are accessible; use a relative path such as 'part.step'")
        return candidate
    candidate = os.path.realpath(os.path.join(root_real, rel))
    if not _inside(root_real, candidate) or candidate == root_real:
        raise ToolError("only files in the project folder are accessible; use a relative path such as 'part.step'")
    return candidate


def _inside(root: str, path: str) -> bool:
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:  # different drives on Windows
        return False


def exportable_objects(ctx: FreeCADContext, mesh_format: bool = False) -> List[Any]:
    """The visible top-level objects that make up the model.

    Solids first; if there are none, visible shapes with faces (surface models).
    Mesh objects are included when exporting to a mesh format. Assemblies, App::Part
    containers and links count as one object each; the parts inside them are not listed.
    The plate under a board layout (explode_assembly) is not part of the model.
    """
    doc = ctx.active_doc()
    top = [
        o for o in doc.Objects
        if getattr(o, "Visibility", True)
        and not getattr(o, "BoardFor", "")
        and (not o.TypeId.startswith(("Sketcher::", "App::")) or o.TypeId in GROUP_TYPES)
        and (ctx.body_of(o) is None or o.TypeId == "PartDesign::Body")
        and not in_container(o)
    ]

    def shape(o):
        try:
            s = export_shape(o)
        except Exception:
            return None
        return s if s is not None and not s.isNull() else None

    objs = [o for o in top if shape(o) is not None and shape(o).Solids]
    if not objs:
        objs = [o for o in top if shape(o) is not None and shape(o).Faces]
    if mesh_format:
        objs += [o for o in top if o.TypeId.startswith("Mesh::") and getattr(o, "Mesh", None) is not None]
    return without_replaced(objs)[0]


def without_replaced(objs: List[Any]):
    """(``objs`` without those that a later object in the list replaced, {dropped name: replacement}).

    A Part fillet or cut keeps its base as a hidden object; exporting both would write the base's solid
    a second time, overlapping the result."""
    names = {o.Name for o in objs}
    kept, dropped = [], {}
    for o in objs:
        later = [c.Name for c in replacement_chain(o) if c.Name in names]
        if later:
            dropped[o.Name] = later[-1]
        else:
            kept.append(o)
    return kept, dropped


def export_objects(ctx: FreeCADContext, objs: List[Any], path: str, linear_deflection: float = 0.05,
                   angular_deflection: float = 5.0) -> int:
    """Write ``objs`` to ``path``; the format follows the extension. Returns the file size."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in MESH_FORMATS | CAD_FORMATS:
        raise ToolError("unsupported extension %r; use one of %s" % (ext, ", ".join(sorted(MESH_FORMATS | CAD_FORMATS))))
    if not objs:
        raise ToolError("nothing to export: the model has no visible solids")
    meshes = [o for o in objs if o.TypeId.startswith("Mesh::")]
    if meshes and ext in CAD_FORMATS:
        raise ToolError("%s %s a mesh; meshes can only be exported to mesh formats (STL, OBJ, 3MF, PLY)"
                        % (", ".join(o.Name for o in meshes), "is" if len(meshes) == 1 else "are"))
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    if ext in (".step", ".stp", ".iges", ".igs"):
        try:
            import Import  # type: ignore

            _export_structured(ctx, Import.export, objs, path)
        except Exception:
            import Part  # type: ignore

            Part.export(objs, path)
    elif ext in (".brep", ".brp"):
        import Part  # type: ignore

        shapes = [export_shape(o) for o in objs]
        (shapes[0] if len(shapes) == 1 else Part.makeCompound(shapes)).exportBrep(path)
    elif ext == ".3mf":  # objects with names, colours and materials; assemblies as multi-part objects
        from .print_tools import write_print_3mf

        write_print_3mf(ctx, objs, path, linear_deflection, angular_deflection)
    else:
        import MeshPart  # type: ignore

        mesh = None
        for o in objs:
            if o.TypeId.startswith("Mesh::"):
                m = o.Mesh.copy()  # already in global coordinates
            else:
                if o.TypeId in GROUP_TYPES:
                    shape = export_shape(o)  # its parts, placed
                else:
                    shape = o.Shape.copy()
                    try:
                        shape.Placement = global_placement(o)
                    except Exception:
                        pass
                m = MeshPart.meshFromShape(
                    Shape=shape,
                    LinearDeflection=float(linear_deflection),
                    AngularDeflection=math.radians(float(angular_deflection)),
                    Relative=False,
                )
            if mesh is None:
                mesh = m
            else:
                mesh.addMesh(m)
        mesh.write(path)
    return os.path.getsize(path) if os.path.exists(path) else 0


def export_shape(obj):
    """The shape an object contributes to an export, in document coordinates (for a top-level object).
    Containers and links give a compound of their visible parts, each in place."""
    if obj.TypeId in GROUP_TYPES:
        import Part  # type: ignore

        return Part.getShape(obj)
    return getattr(obj, "Shape", None)


def _export_structured(ctx: FreeCADContext, write, objs: List[Any], path: str) -> None:
    """STEP/IGES export that keeps assemblies' structure (Import.export writes the hierarchy, with
    shared parts as instances).

    STEP readers ignore the placement of a top-level product, so an assembly that was moved as a
    whole would come back at the origin. Such containers are exported inside a temporary App::Part
    that carries the placement; the temporary objects are removed again.
    """
    doc = ctx.active_doc()
    moved = [o for o in objs if o.TypeId in GROUP_TYPES and o.TypeId != "App::Link"
             and not o.Placement.isIdentity()]
    if not moved or getattr(doc, "HasPendingTransaction", False):
        write(objs, path)
        return
    temp: List[str] = []
    doc.openTransaction("Copilot: export")
    try:
        out = []
        for o in objs:
            if o not in moved:
                out.append(o)
                continue
            wrapper = doc.addObject("App::Part", "CopilotExport")
            temp.append(wrapper.Name)
            wrapper.Label = o.Label
            link = wrapper.newObject("App::Link", "CopilotExportLink")
            temp.append(link.Name)
            link.LinkedObject = o
            link.Placement = o.Placement
            out.append(wrapper)
        write(out, path)
    finally:
        doc.abortTransaction()
        for name in reversed(temp):  # if the document keeps no undo information
            if doc.getObject(name) is not None:
                doc.removeObject(name)


def _has_geometry(shape: Any) -> bool:
    try:
        return shape is not None and not shape.isNull() and bool(shape.Solids or shape.Faces)
    except Exception:
        return False


def _remove_new(doc: Any, before: set) -> None:
    for o in reversed([o for o in doc.Objects if o.Name not in before]):
        if doc.getObject(o.Name) is not None:
            doc.removeObject(o.Name)


def insert_cad(doc: Any, path: str, before: set) -> None:
    """Add the geometry of a STEP / IGES / BREP file to ``doc``; ToolError if it holds no solids or faces.

    STEP goes through ``Import.insert``, which keeps the file's parts, names and colours. IGES and
    BREP are read with ``Part.read`` into one ``Part::Feature``: ``Import.insert`` rejects BREP, and
    for IGES it adds nothing (FreeCAD 26.3) or crashes on a malformed file. ``Part.read`` is also the
    fallback when ``Import`` is missing or adds no geometry.
    """
    name = os.path.basename(path)
    ext = os.path.splitext(path)[1].lower()
    if ext in (".step", ".stp"):
        try:
            import Import  # type: ignore

            Import.insert(path, doc.Name)
            doc.recompute()
        except Exception:
            pass
        if any(_has_geometry(getattr(o, "Shape", None)) for o in doc.Objects if o.Name not in before):
            return
        _remove_new(doc, before)  # empty containers or partial results
    import Part  # type: ignore

    try:
        shape = Part.read(path)
    except Exception as e:
        raise ToolError("could not read %s: %s" % (name, str(e).strip() or type(e).__name__))
    if not _has_geometry(shape):
        raise ToolError("could not import %s: the file holds no solids or surfaces (is it a valid %s file?)"
                        % (name, {".igs": "IGES", ".stp": "STEP", ".brp": "BREP"}.get(ext, ext[1:].upper())))
    obj = doc.addObject("Part::Feature", os.path.splitext(name)[0] or "Import")
    obj.Shape = shape
    obj.Label = os.path.splitext(name)[0] or obj.Name


def import_path(ctx: FreeCADContext, path: str, as_sketch: Optional[bool] = None, plane: str = "XY",
                layers: Optional[Sequence[str]] = None, scale: Optional[float] = None, label: Optional[str] = None,
                body: Optional[str] = None) -> Dict[str, Any]:
    """Import a CAD, mesh, FreeCAD or 2D drawing file into the active document (created if needed).

    The keyword options apply to 2D drawings (DXF, SVG) only; see :func:`io2d.import_drawing`.
    """
    if not os.path.exists(path):
        raise ToolError("file not found: %s" % path)
    ext = os.path.splitext(path)[1].lower()
    if ext in DRAWING_FORMATS:
        from .io2d import import_drawing

        return import_drawing(ctx, path, as_sketch=as_sketch, plane=plane, layers=layers, scale=scale, label=label,
                              body=body)
    doc = ctx.active_doc(create=True)
    before = {o.Name for o in doc.Objects}
    if ext in CAD_FORMATS:
        insert_cad(doc, path, before)
    elif ext in MESH_FORMATS:
        import Mesh  # type: ignore

        Mesh.insert(path, doc.Name)
    elif ext == ".fcstd":
        doc.mergeProject(path)
    else:
        raise ToolError("unsupported file type %r" % ext)
    doc.recompute()
    new = [o for o in doc.Objects if o.Name not in before]
    if ext == ".fcstd" and ctx.Gui is None:
        # Without the GUI FreeCAD drops the colours saved in the file; keep them for the web viewer.
        from ..scene.appearance import apply_fcstd_appearance

        try:
            apply_fcstd_appearance(path, new)
        except Exception:  # colours are nice to have
            pass
    stem = os.path.splitext(os.path.basename(path))[0]
    for o in new:
        # STEP files written by OpenCascade-based tools (FreeCAD itself, CadQuery, ...) carry no part
        # name, so FreeCAD labels them "Open CASCADE STEP translator 7.8 1": use the file name instead.
        if o.Label.startswith(GENERIC_STEP_LABEL):
            o.Label = stem
    return {"imported": path, "objects": [ctx.describe(o) for o in new[:50]], "count": len(new)}


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "export_file",
        """
        Export objects to a file. The format follows the extension: STEP (.step/.stp), IGES, BREP for
        CAD exchange; STL, OBJ, 3MF, PLY, OFF for meshes / 3D printing (3MF keeps each object's name,
        colour and material, an assembly as one multi-part object). Without 'objects' all visible
        solids are exported. Relative paths are relative to the document's folder (or home).
        """,
        {
            "path": string("Target file path, e.g. ~/parts/bracket.step"),
            "objects": array({"type": "string"}, "Objects to export (default: all visible solids)."),
            "overwrite": boolean("Replace an existing file.", default=False),
            "linear_deflection": num("Mesh formats: max deviation from the true surface in mm (default 0.05).",
                                     default=0.05, minimum=0.0001),
            "angular_deflection": num("Mesh formats: max angle between facets in degrees (default 5).", default=5.0,
                                      minimum=0.1),
        },
        required=["path"],
        category="io",
    )
    def export_file(ctx: FreeCADContext, a: Dict[str, Any]):
        path = resolve_path(ctx, a["path"])
        ext = os.path.splitext(path)[1].lower()
        if ext not in MESH_FORMATS | CAD_FORMATS:
            raise ToolError("unsupported extension %r; use one of %s" % (ext, ", ".join(sorted(MESH_FORMATS | CAD_FORMATS))))
        if os.path.exists(path) and not a["overwrite"]:
            raise ToolError("%s already exists; set overwrite=true to replace it" % path)
        skipped: Dict[str, str] = {}
        if a.get("objects"):
            objs, skipped = without_replaced([ctx.get_shape_obj(n) for n in a["objects"]])
        else:
            objs = exportable_objects(ctx, mesh_format=ext in MESH_FORMATS)
            if not objs:
                raise ToolError("nothing to export: no visible solids; pass 'objects'")
        size = export_objects(ctx, objs, path, a["linear_deflection"], a["angular_deflection"])
        out: Dict[str, Any] = {"exported": path, "objects": [o.Name for o in objs], "bytes": size}
        if skipped:
            out["skipped"] = {k: "replaced by %s, which is exported" % v for k, v in skipped.items()}
        return out

    @reg.tool(
        "import_file",
        """
        Import a file into the active document: CAD (STEP, IGES, BREP), mesh (STL, OBJ, PLY), another
        FreeCAD .FCStd, or a 2D drawing (DXF, SVG). A 2D drawing becomes a sketch on a base plane that
        extrude and pocket can use directly (closed outlines become the outer profile and holes).
        Its result gives the size, the unit assumed (check the size is plausible; 'scale' fixes it),
        the file's layers, and closed and open contours with the location of small gaps.
        """,
        {
            "path": string("File path."),
            "as_sketch": boolean("DXF/SVG: create a sketch (default true; very large drawings default to a "
                                 "shape). false creates a plain wire shape instead."),
            "plane": enum("DXF/SVG: plane to put the drawing on (default XY). XY: x->X, y->Y; XZ: x->X, y->Z; "
                          "YZ: x->Y, y->Z.", ["XY", "XZ", "YZ"], default="XY"),
            "layers": array({"type": "string"}, "DXF/SVG: import only these layers (default: all visible layers)."),
            "scale": num("DXF/SVG: millimetres per drawing unit, overriding the unit in the file "
                         "(25.4 for inches, 0.3528 for 72 dpi SVGs).", minimum=1e-9),
            "label": string("DXF/SVG: label of the new sketch or shape (default: the file name)."),
            "body": string("DXF/SVG: PartDesign Body to put the sketch in (default: a free-standing sketch)."),
        },
        required=["path"],
        mutates=True,
        category="io",
    )
    def import_file(ctx: FreeCADContext, a: Dict[str, Any]):
        path = resolve_path(ctx, a["path"])
        ext = os.path.splitext(path)[1].lower()
        options = ("as_sketch", "layers", "scale", "label", "body")
        if ext not in DRAWING_FORMATS and any(a.get(k) is not None for k in options):
            raise ToolError("%s only apply to 2D drawings (DXF, SVG)" % ", ".join(k for k in options if a.get(k) is not None))
        return import_path(ctx, path, as_sketch=a.get("as_sketch"), plane=a["plane"], layers=a.get("layers"),
                           scale=a.get("scale"), label=a.get("label"), body=a.get("body"))

    @reg.tool(
        "export_2d",
        """
        Write a 2D profile as DXF or SVG for laser, waterjet, plasma or CNC-router cutting. DXF is R12
        in millimetres with true LINE, ARC and CIRCLE entities (round holes stay circles); SVG is in
        millimetres too. Modes:
        - face: a planar face ('Pad:Face6'), a sketch or another flat object, as outer outline plus
          holes, drawn in the face's own plane;
        - section: the cut through the object at a plane ('origin', 'normal');
        - projection: the outline seen along 'direction' (hidden edges optional).
        The drawing is seen from outside: x to the right, y up (global Z, or global Y when looking
        straight down). The result lists entity counts, circle diameters, size and open contours.
        """,
        {
            "path": string("Target .dxf or .svg file, e.g. 'plate.dxf'."),
            "source": string("Object, or one face as 'Object:FaceN' (find faces with get_topology)."),
            "mode": enum("face, section or projection. Default: face for a face, sketch or flat object, "
                         "else projection.", ["face", "section", "projection"]),
            "origin": vec3("section: a point on the cutting plane (default: the object's bounding-box center)"),
            "normal": vec3("section: normal of the cutting plane, pointing toward the viewer (default [0, 0, 1])"),
            "direction": vec3("projection: view direction from the part toward the viewer (default [0, 0, 1], "
                              "the top view; front [0, -1, 0], right [1, 0, 0])"),
            "hidden_lines": boolean("projection: also draw hidden edges, dashed, on layer HIDDEN.", default=False),
            "layer": string("Layer of the profile (default CUT).", default="CUT"),
            "approximate_splines": boolean("Replace splines and ellipses with arcs within 'tolerance' (default "
                                           "true, best for CAM). false keeps them as curves in SVG; DXF R12 has "
                                           "no splines, so there they become fine polylines.", default=True),
            "tolerance": num("Largest deviation (mm) when curves are approximated (default 0.01).", default=0.01,
                             minimum=0.0001),
            "move_to_origin": boolean("Put the drawing's lower-left corner at (0, 0) (default true). false keeps "
                                      "the drawing plane's coordinates (a sketch's own coordinates).", default=True),
            "overwrite": boolean("Replace an existing file.", default=False),
        },
        required=["path", "source"],
        category="io",
    )
    def export_2d(ctx: FreeCADContext, a: Dict[str, Any]):
        from .io2d import export_profile

        path = resolve_path(ctx, a["path"])
        ext = os.path.splitext(path)[1].lower()
        if ext not in DRAWING_FORMATS:
            raise ToolError("export_2d writes .dxf or .svg files, not %r; use export_file for 3D formats" % (ext or path))
        if os.path.exists(path) and not a["overwrite"]:
            raise ToolError("%s already exists; set overwrite=true to replace it" % path)
        return export_profile(ctx, path, a)
