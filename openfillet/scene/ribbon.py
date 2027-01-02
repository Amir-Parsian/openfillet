"""The command ribbon: the commands that suit a selection, their parameters, and running them.

Two interfaces show the ribbon. The web page's (``static/ribbon.js``) runs a command through
``POST /api/projects/<id>/command`` (:meth:`openfillet.web.service.ProjectService.run_command`);
the FreeCAD add-on's (``gui/ribbon.py``) draws the groups below as Qt buttons and small dialogs
and runs the same tools in the open document. Both go through :func:`prepare_command` and
:func:`execute_command`: only the ribbon's tools, with arguments validated like a copilot tool
call, and every change one undo transaction ("Copilot: fillet") that "Undo turn" reverts.

The selection is a list of items like the page sends::

    [{"object": "Pad", "label": "Pad", "elements": ["Edge3", "Edge7"], "points": {"Edge3": [x, y, z]}}]

and what the commands need to know about each object comes from ``describe(name)`` (see
:class:`ObjectInfo` and :func:`object_info`, which reads it off a FreeCAD object). Nothing here
imports FreeCAD or Qt; ``tests/test_ribbon.py`` checks the commands against ``ribbon.js``.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from ..tools import standards
from ..tools.materials import MATERIALS
from .appearance_library import APPEARANCES
from ..tools.registry import ToolError, ToolOutput

# Tools the ribbon runs directly for the selection, without the copilot. Nothing here runs code; only
# slice_for_print (the page's Slice command) writes files (G-code and 3MF in the project folder) and runs a
# program: the slicer installed on the computer, which the user asked for with the click.
COMMAND_TOOLS = ("fillet", "chamfer", "shell", "hole", "extrude", "pocket", "measure", "mass_properties",
                 "set_material", "set_appearance", "delete_objects", "check_printability",
                 "check_manufacturability", "mesh_to_solid", "repair_mesh")
# ... and the web Properties panel's edits and the feature commands of the web ribbon and design tree
COMMAND_TOOLS += ("set_property", "suppress_feature", "reorder_feature", "set_tip", "reattach_sketch")
COMMAND_TOOLS += ("slice_for_print",)  # the web ribbon's Slice command
COMMAND_TOOLS += ("simulation_studies",)  # the web app's Simulations panel: rerun, rename, delete
COMMAND_TOOLS += ("explode_assembly",)  # the Assembly group: exploded, on a board, assembled again
COMMAND_TOOLS += ("set_environment",)  # the 3D view's Environment menu
# building by hand in the page (static/build.js): shapes, join and cut, copies, moving, assemblies and mates
COMMAND_TOOLS += ("create_primitive", "boolean", "pattern", "pattern_part", "transform_object", "create_assembly",
                  "add_part", "edit_part", "add_joint", "edit_joint")
# commands that change the model outside an undo step (a colour or an appearance is kept on the object, the
# environment with the document)
NO_UNDO_COMMANDS = ("set_appearance", "set_environment")

HOLE_SIZES = list(standards.SIZES)
HOLE_SIZES_INCH = list(getattr(standards, "INCH_SIZES", ()))  # '1/4-20 UNC', '#10-32 UNF', ...
# the Size list in the Hole form, in these groups (the page shows the group names; the add-on lists them in order)
HOLE_SIZE_GROUPS = (
    ("Metric", HOLE_SIZES),
    ("Inch, coarse (UNC)", [s for s in HOLE_SIZES_INCH if s.endswith(" UNC")]),
    ("Inch, fine (UNF)", [s for s in HOLE_SIZES_INCH if s.endswith(" UNF")]),
    ("Inch, extra fine (UNEF)", [s for s in HOLE_SIZES_INCH if s.endswith(" UNEF")]),
)
MATERIAL_NAMES = [m.name for m in MATERIALS]
APPEARANCE_NAMES = [a.name for a in APPEARANCES if a.category != "Ground"]

COLOURS = (
    ("Red", (0.84, 0.24, 0.22)), ("Orange", (0.93, 0.55, 0.18)), ("Yellow", (0.95, 0.8, 0.25)),
    ("Green", (0.3, 0.66, 0.35)), ("Teal", (0.18, 0.62, 0.66)), ("Blue", (0.25, 0.48, 0.85)),
    ("Purple", (0.55, 0.38, 0.78)), ("Grey", (0.62, 0.64, 0.68)), ("Dark grey", (0.27, 0.29, 0.32)),
    ("White", (0.94, 0.94, 0.94)),
)

_NOT_SOLID = re.compile(r"^(TechDraw|Spreadsheet|App::Origin|App::Plane|App::Line)")
_USED_BY = re.compile(r"^(.+? is used by [^;]+)")


# ----------------------------------------------------------------------
# what is selected
# ----------------------------------------------------------------------

class ObjectInfo(NamedTuple):
    name: str
    label: str
    type: str = ""
    mesh: bool = False
    sketch: bool = False
    in_body: bool = False  # inside a PartDesign Body
    shown: bool = True  # drawn in the 3D view
    visible: bool = True

    @property
    def solid(self) -> bool:
        return not self.mesh and not self.sketch and not _NOT_SOLID.match(self.type)


def object_info(obj: Any) -> ObjectInfo:
    """What the commands need to know about a FreeCAD object (duck-typed: Name, Label, TypeId, ...)."""
    type_id = str(getattr(obj, "TypeId", "") or "")
    in_body = False
    try:
        parent = obj.getParentGeoFeatureGroup()
        in_body = parent is not None and parent.TypeId == "PartDesign::Body"
    except Exception:
        pass
    if not in_body:
        in_body = any(getattr(o, "TypeId", "") == "PartDesign::Body" for o in getattr(obj, "InList", None) or [])
    has_geometry = any(hasattr(obj, attr) for attr in ("Shape", "Mesh", "Points"))
    return ObjectInfo(
        name=obj.Name, label=getattr(obj, "Label", obj.Name) or obj.Name, type=type_id,
        mesh=type_id.startswith("Mesh::"), sketch=type_id.startswith("Sketcher::"), in_body=in_body,
        shown=has_geometry, visible=bool(getattr(obj, "Visibility", True)),
    )


class AssemblyInfo(NamedTuple):
    """The assembly the Assembly commands are about."""

    name: str
    label: str
    layout: str = "assembled"  # how it is shown now: assembled, exploded or board


def assembly_of(objects: Sequence[Any], selected: Sequence[str] = ()) -> Optional[AssemblyInfo]:
    """The assembly the Assembly commands are about, among a document's ``objects`` (duck-typed, as
    in scene/tree.py): the one a selected object belongs to (the assembly itself, something inside it,
    or its exploded view, its board layout, a part of those or the board's plate), else the document's
    only assembly. None without one, or when it is not clear which of several is meant."""
    from .tree import is_assembly

    by_name = {o.Name: o for o in objects}
    parent: Dict[str, Any] = {}
    for o in objects:
        group = getattr(o, "Group", None)
        for child in group if isinstance(group, (list, tuple)) else ():
            parent.setdefault(getattr(child, "Name", ""), o)

    def outermost(o: Any) -> Any:
        found = None
        for _ in range(64):
            if o is None:
                break
            plate = getattr(o, "BoardFor", "")
            if plate and isinstance(plate, str):  # the plate stands for the layout lying on it
                o = by_name.get(plate, o)
            shows = getattr(o, "ExplodedFrom", "")
            if shows and isinstance(shows, str):  # a copy stands for its assembly
                o = by_name.get(shows)
                continue
            if is_assembly(o):
                found = o
            o = parent.get(o.Name)
        return found

    asm = None
    for name in selected:
        asm = outermost(by_name.get(name))
        if asm is not None:
            break
    if asm is None:
        top = [o for o in objects if is_assembly(o) and outermost(parent.get(o.Name)) is None]
        if len(top) != 1:
            return None
        asm = top[0]
    layout = "assembled"
    for o in objects:
        if getattr(o, "ExplodedFrom", "") == asm.Name and getattr(o, "Visibility", True):
            layout = "board" if getattr(o, "ExplodedLayout", "") == "board" else "exploded"
            break
    return AssemblyInfo(asm.Name, str(getattr(asm, "Label", "") or asm.Name), layout)


class Ref(NamedTuple):
    object: str
    element: str
    point: Optional[List[float]] = None


class Analysis(NamedTuple):
    items: List[Dict[str, Any]]
    faces: List[Ref]
    edges: List[Ref]
    objects: List[ObjectInfo]
    one: Optional[Dict[str, Any]]  # the item when one object is selected
    whole: bool  # objects only, no faces or edges
    only_edges: bool  # edges of one object, nothing else
    only_faces: bool
    refs: List[str]  # "Box:Edge1" or "Box", for measure


def clean_items(items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The selection as {object, label, elements, points}, one item per object, in order."""
    out: List[Dict[str, Any]] = []
    by_name: Dict[str, Dict[str, Any]] = {}
    for it in items:
        name = str(it.get("object") or "")
        if not name:
            continue
        item = by_name.get(name)
        if item is None:
            item = by_name[name] = {"object": name, "label": str(it.get("label") or name), "elements": [], "points": {}}
            out.append(item)
        for e in it.get("elements") or []:
            if e and e not in item["elements"]:
                item["elements"].append(str(e))
        item["points"].update(it.get("points") or {})
    return out


def analyse(items: Sequence[Dict[str, Any]], describe: Callable[[str, str], ObjectInfo]) -> Analysis:
    """``describe(name, label)`` tells what each selected object is."""
    items = clean_items(items)
    faces: List[Ref] = []
    edges: List[Ref] = []
    for it in items:
        for e in it["elements"]:
            ref = Ref(it["object"], e, (it.get("points") or {}).get(e))
            if e.startswith("Face"):
                faces.append(ref)
            elif e.startswith("Edge"):
                edges.append(ref)
    objects = [describe(it["object"], it["label"]) for it in items]
    one = items[0] if len(items) == 1 else None
    refs: List[str] = []
    for it in items:
        refs.extend(["%s:%s" % (it["object"], e) for e in it["elements"]] if it["elements"] else [it["object"]])
    return Analysis(
        items, faces, edges, objects, one,
        whole=bool(items) and all(not it["elements"] for it in items),
        only_edges=one is not None and bool(edges) and not faces,
        only_faces=one is not None and bool(faces) and not edges,
        refs=refs,
    )


def count_text(elements: Sequence[str]) -> str:
    """"Edge3", "2 faces, 1 edge"."""
    if len(elements) == 1:
        return elements[0]
    parts = []
    for prefix, one, many in (("Face", "face", "faces"), ("Edge", "edge", "edges"), ("Vertex", "vertex", "vertices")):
        c = sum(1 for e in elements if e.startswith(prefix))
        if c:
            parts.append("%d %s" % (c, one if c == 1 else many))
    return ", ".join(parts)


def summary(a: Analysis) -> str:
    """What is selected, in a few words: "Box · 2 edges", "3 objects"."""
    if not a.items:
        return "Nothing"
    if a.one is not None:
        label = a.objects[0].label
        return "%s · %s" % (label, count_text(a.one["elements"])) if a.one["elements"] else label
    every = [e for it in a.items for e in it["elements"]]
    if every:
        return "%s on %d objects" % (count_text(every), len(a.items))
    return "%d objects" % len(a.items)


def names(labels: Sequence[str]) -> str:
    """"Box", "Box and Cut", "Box, Cut and Pad", "Box, Cut and 2 more"."""
    labels = list(labels)
    if len(labels) > 3:
        return "%s and %d more" % (", ".join(labels[:2]), len(labels) - 2)
    if len(labels) == 3:
        return "%s, %s and %s" % tuple(labels)
    return " and ".join(labels)


# ----------------------------------------------------------------------
# the commands
# ----------------------------------------------------------------------

class Field(NamedTuple):
    """A parameter in a command's form. ``when`` = (field, "==" or "!=", value) shows the field only
    while another field has (or has not) that value."""

    name: str
    label: str
    type: str  # number, check, select, text, point, colour
    value: Any
    unit: str = ""
    positive: bool = False
    options: Tuple[Tuple[str, str], ...] = ()  # (value, label) for select
    when: Optional[Tuple[str, str, Any]] = None
    required: str = ""  # text: the message when it is empty
    choices: Tuple[str, ...] = ()  # text: suggestions
    placeholder: str = ""
    note: str = ""
    remember: bool = True  # kept as the next default
    reset: Optional[List[float]] = None  # point: the "Face centre" button's value
    optional: bool = False  # number: may be left empty (None)
    unit_field: str = ""  # number: its unit is the value of this other field (e.g. "units": mm or in)


class Form(NamedTuple):
    title: str
    subtitle: str
    fields: Tuple[Field, ...]
    note: str = ""


class Command(NamedTuple):
    id: str
    label: str
    icon: str
    title: str  # the tooltip
    why: Optional[str]  # why it cannot run for this selection (None: it can)
    tool: str = ""
    # form (parameters, then the tool), result (the tool, then its answer), run (the tool with ``args``, at
    # once), menu, delete
    kind: str = "form"
    form: Optional[Form] = None
    menu: Tuple[str, ...] = ()
    danger: bool = False
    close_on_change: bool = False
    args: Optional[Dict[str, Any]] = None  # run: the tool's arguments
    active: bool = False  # drawn pressed: what the command shows is what is shown now


class Group(NamedTuple):
    name: str
    commands: Tuple[Command, ...]


def _remembered(remembered: Dict[str, Dict[str, Any]], cid: str, key: str, default: Any) -> Any:
    value = (remembered.get(cid) or {}).get(key)
    return default if value is None or value == "" and isinstance(default, str) else value


def assembly_group(asm: AssemblyInfo) -> Group:
    """Explode, Board and Assemble: three ways to show an assembly. They change what is shown, never
    the assembly or its joints."""
    target = {"assembly": asm.name}
    return Group("Assembly", (
        Command("explode", "Explode", "explode",
                "Show %s exploded: its parts moved apart along their joints" % asm.label, None,
                tool="explode_assembly", kind="run", args=dict(target, layout="exploded"),
                active=asm.layout == "exploded"),
        Command("board", "Board", "board",
                "Show the parts of %s separated, lying side by side on a board" % asm.label, None,
                tool="explode_assembly", kind="run", args=dict(target, layout="board"),
                active=asm.layout == "board"),
        Command("assemble", "Assemble", "assemble", "Show %s assembled again" % asm.label,
                "It is shown assembled" if asm.layout == "assembled" else None,
                tool="explode_assembly", kind="run", args=dict(target, collapse=True)),
    ))


def command_groups(a: Analysis, face_info: Optional[Callable[[str, str], Optional[Dict[str, Any]]]] = None,
                   remembered: Optional[Dict[str, Dict[str, Any]]] = None,
                   assembly: Optional[AssemblyInfo] = None) -> List[Group]:
    """The command groups for a selection, as the web ribbon shows them (without its View group).

    ``face_info(object, face)`` is {"planar": bool, "center": [x, y, z]} or None when the face cannot
    be looked at; ``remembered`` holds each command's last values ({"fillet": {"radius": 2}});
    ``assembly`` is the assembly the selection belongs to or the model's only one (:func:`assembly_of`):
    its commands are offered with nothing selected too."""
    r = remembered or {}
    out: List[Group] = []
    if not a.items:
        return [assembly_group(assembly)] if assembly is not None else out
    objs = a.objects
    obj = objs[0] if a.one is not None else None

    if a.edges:
        why = None
        if not a.only_edges:
            why = "Select only edges, all on one part"
        elif obj is not None and obj.mesh:
            why = "Meshes have no edges to round; convert the mesh to a solid first"
        target = "%s of %s" % (count_text(a.one["elements"]), obj.label) if a.only_edges and obj else ""
        out.append(Group("Edges", (
            Command("fillet", "Fillet", "fillet", "Round the selected edges", why, tool="fillet",
                    form=Form("Fillet", target, (
                        Field("radius", "Radius", "number", _remembered(r, "fillet", "radius", 1), unit="mm",
                              positive=True),))),
            Command("chamfer", "Chamfer", "chamfer", "Bevel the selected edges", why, tool="chamfer",
                    form=Form("Chamfer", target, (
                        Field("size", "Size", "number", _remembered(r, "chamfer", "size", 1), unit="mm",
                              positive=True),))),
        )))

    if a.faces:
        one_part = None
        if not a.only_faces:
            one_part = "Select only faces, all on one part"
        elif obj is not None and obj.mesh:
            one_part = "Meshes have no faces to work on"
        hole_why = one_part or ("Select one flat face for the hole" if len(a.faces) > 1 else None)
        face = None
        if not hole_why:
            face = face_info(a.one["object"], a.faces[0].element) if face_info else None
            if not face:
                hole_why = "Show the part in the 3D view and pick the face there"
            elif not face.get("planar"):
                hole_why = "Holes go into flat faces"
        start = a.faces[0].point or (face and face.get("center"))
        hole = lambda key, default: _remembered(r, "hole", key, default)  # noqa: E731
        shell = lambda key, default: _remembered(r, "shell", key, default)  # noqa: E731
        out.append(Group("Faces", (
            Command("hole", "Hole", "hole", "Drill a hole where you clicked the face: screw clearance, tapped or plain",
                    hole_why, tool="hole", close_on_change=True,
                    form=Form("Hole", "%s of %s" % (a.faces[0].element, obj.label) if a.only_faces and obj else "", (
                        Field("kind", "Type", "select", hole("kind", "clearance"), options=(
                            ("clearance", "Clearance for a screw"), ("tapped", "Tapped (threaded)"),
                            ("plain", "Plain, any diameter"))),
                        Field("size", "Size", "select", hole("size", "M5"),
                              options=tuple((s, s) for _, sizes in HOLE_SIZE_GROUPS for s in sizes),
                              when=("kind", "!=", "plain")),
                        Field("fit", "Fit", "select", hole("fit", "normal"),
                              options=(("close", "Close"), ("normal", "Normal"), ("loose", "Loose")),
                              when=("kind", "==", "clearance")),
                        Field("units", "Units", "select", hole("units", "mm"),
                              options=(("mm", "Millimetres"), ("in", "Inches (the centre stays in mm)"))),
                        Field("diameter", "Diameter", "number", hole("diameter", 5), unit="mm", positive=True,
                              when=("kind", "==", "plain"), unit_field="units"),
                        Field("head", "Head", "select", hole("head", "none"),
                              options=(("none", "None"), ("counterbore", "Counterbore"), ("countersink", "Countersink"),
                                       ("spotface", "Spotface")),
                              when=("kind", "==", "clearance")),
                        Field("through", "Through all", "check", hole("through", True)),
                        Field("depth", "Depth", "number", hole("depth", 10), unit="mm", positive=True,
                              when=("through", "==", False), unit_field="units"),
                        Field("threadDepth", "Thread depth", "number", hole("threadDepth", ""), unit="mm",
                              positive=True, optional=True, unit_field="units",
                              when=("kind", "==", "tapped"), note="Leave empty to thread the whole depth."),
                        Field("position", "Centre", "point", [_round(x, 2) for x in start] if start else [0, 0, 0],
                              remember=False, reset=[_round(x, 3) for x in face["center"]] if face else None,
                              note="Where you clicked the face. Edit it, or use the face's centre."),
                    ))),
            Command("shell", "Shell", "shell", "Hollow the part, leaving the selected faces open", one_part,
                    tool="shell",
                    form=Form("Shell", "open at %s of %s" % (count_text(a.one["elements"]), obj.label)
                              if a.only_faces and obj else "", (
                                  Field("thickness", "Wall", "number", shell("thickness", 2), unit="mm", positive=True),
                                  Field("inward", "Keep the outside size", "check", shell("inward", True)),
                              ), note="The selected faces are removed to leave openings.")),
        )))

    if a.whole and obj is not None and obj.sketch:
        ex = lambda key, default: _remembered(r, "extrude", key, default)  # noqa: E731
        pk = lambda key, default: _remembered(r, "pocket", key, default)  # noqa: E731
        out.append(Group("Sketch", (
            Command("extrude", "Extrude", "extrude", "Turn the sketch into a solid (a Pad inside a Body)", None,
                    tool="extrude", form=Form("Extrude", obj.label, (
                        Field("length", "Length", "number", ex("length", 10), unit="mm", positive=True),
                        Field("direction", "Direction", "select", ex("direction", "normal"), options=(
                            ("normal", "Along the sketch normal"), ("reversed", "Reversed"), ("symmetric", "Both sides"))),
                    ))),
            Command("pocket", "Pocket", "pocket", "Cut the sketch's shape into the Body",
                    None if obj.in_body else "Pocket cuts with sketches inside a Body; ask the copilot to cut this one "
                                             "from a part",
                    tool="pocket", form=Form("Pocket", obj.label, (
                        Field("through", "Through all", "check", pk("through", False)),
                        Field("depth", "Depth", "number", pk("depth", 5), unit="mm", positive=True,
                              when=("through", "==", False)),
                        Field("reversed", "Reversed", "check", pk("reversed", False)),
                    ))),
        )))

    if a.whole and obj is not None and obj.mesh:
        ts = lambda key, default: _remembered(r, "tosolid", key, default)  # noqa: E731
        rp = lambda key, default: _remembered(r, "repair", key, default)  # noqa: E731
        out.append(Group("Mesh", (
            Command("tosolid", "Convert to solid", "tosolid",
                    "Turn the mesh into a solid you can drill, fillet and export as STEP (it must be watertight)",
                    None, tool="mesh_to_solid",
                    form=Form("Convert to solid", obj.label, (
                        Field("refine", "Merge flat triangles into faces", "check", ts("refine", True)),),
                        note="The mesh is sewn into a closed solid and checked. Run Repair first if it has holes. "
                             "The mesh is hidden, not deleted.")),
            Command("repair", "Repair", "repair",
                    "Fix holes, flipped and duplicate triangles, and non-manifold parts of the mesh", None,
                    tool="repair_mesh",
                    form=Form("Repair mesh", obj.label, (
                        Field("fill", "Fill holes", "check", rp("fill", True)),
                        Field("intersections", "Fix self-intersections", "check", rp("intersections", True))),
                        note="Also merges duplicate points and triangles, removes degenerate and non-manifold "
                             "triangles and turns the normals outwards.")),
        )))

    # the parts the selection belongs to
    labels = [o.label for o in objs]
    solid_why = None
    if not all(o.solid or o.mesh for o in objs):  # closed meshes have a volume too (the tool says when one is open)
        solid_why = "Only solids and meshes have a material and mass"
    out.append(Group("Part", (
        Command("material", "Material", "material", "Assign a material to %s (for mass and drawings)" % names(labels),
                solid_why, tool="set_material", form=Form("Material", names(labels), (
                    Field("material", "Material", "text", _remembered(r, "material", "material", ""),
                          choices=tuple(MATERIAL_NAMES), placeholder="for example Aluminium 6061-T6 or PLA",
                          required="Enter a material"),))),
        Command("colour", "Colour", "colour", "Change the colour of %s" % names(labels),
                None if any(o.shown for o in objs) else "Show the part in the 3D view to colour it",
                tool="set_appearance", form=Form("Colour", names(labels), (
                    Field("color", "Colour", "colour", _remembered(r, "colour", "color", [0.25, 0.48, 0.85])),))),
        Command("appearance", "Appearance", "appearance",
                "Give %s a look for show: wood, metal, plastic, glass" % names(labels),
                None if any(o.shown for o in objs) else "Show the part in the 3D view to change its appearance",
                tool="set_appearance", form=Form("Appearance", names(labels), (
                    Field("appearance", "Appearance", "text", _remembered(r, "appearance", "appearance", ""),
                          choices=tuple(APPEARANCE_NAMES), placeholder="for example Oak, Brushed aluminium or Glossy plastic",
                          required="Choose an appearance"),),
                    note="A look for the 3D view and rendered pictures. It does not change the material. Plastics, "
                         "paints and glass keep the part's colour.")),
        Command("mass", "Mass", "mass", "Mass, volume and centre of mass of %s (needs a material)" % names(labels),
                solid_why, tool="mass_properties", kind="result"),
        Command("delete", "Delete", "remove", "Delete %s from the model" % names(labels), None, tool="delete_objects",
                kind="delete", danger=True),
    )))

    if assembly is not None:
        out.append(assembly_group(assembly))

    out.append(Group("Inspect", (
        Command("measure", "Measure", "measure",
                "Distance and angle between the two selected things" if len(a.refs) == 2
                else "Size, length, area or volume of the selection",
                "Measure one or two things at a time" if len(a.refs) > 2 else None, tool="measure", kind="result"),
    )))

    out.append(Group("Copilot", (
        Command("ask", "Ask copilot", "ask", "Ask the copilot to do something with the selection (it is sent with "
                "your message)", None, kind="menu", menu=tuple(suggestions(a))),
    )))
    return out


def find_command(groups: Sequence[Group], cid: str) -> Optional[Command]:
    for g in groups:
        for c in g.commands:
            if c.id == cid:
                return c
    return None


def suggestions(a: Analysis) -> List[str]:
    """Requests about the selection, for the "Ask copilot" menu; they fill the message box."""
    if a.only_edges:
        return ["Fillet these edges with the largest radius that still works.",
                "How long are these edges, and which faces do they join?",
                "Make these edges a 1 mm × 45° chamfer and keep the overall size."]
    if a.only_faces and len(a.faces) == 1:
        return ["Add four M4 clearance holes 6 mm from the corners of this face.",
                "Sketch a 20 × 10 mm rectangle centred on this face and pad it 5 mm.",
                "Move this face out by 5 mm.",
                "How far is this face from the opposite side of the part?"]
    if len(a.faces) + len(a.edges) == 2:
        return ["What is the distance and the angle between these two?",
                "Make these two parallel."]
    if a.whole and a.one is not None and a.objects[0].sketch:
        return ["Pad this sketch 10 mm.", "Make this sketch 5 mm wider and keep it centred.",
                "Revolve this sketch 360° around its vertical axis."]
    if len(a.items) > 1:
        return ["Fuse these parts into one.", "Subtract the second part from the first.",
                "Do these parts collide? Give me the clearance between them."]
    return ["What is this part? Give me its size, volume and mass.",
            "Make a copy 50 mm along X.",
            "Make an A3 drawing of this part with dimensions, as PDF.",
            "Check this part for problems before 3D printing it.",
            "Make this part efficient to 3D print: best orientation, settings and design changes."]


# ----------------------------------------------------------------------
# form values -> tool arguments
# ----------------------------------------------------------------------

def field_shown(f: Field, values: Dict[str, Any]) -> bool:
    if f.when is None:
        return True
    name, op, expected = f.when
    same = values.get(name) == expected
    return same if op == "==" else not same


def _finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def check_values(form: Form, values: Dict[str, Any]) -> Dict[str, Any]:
    """The values of the fields that are shown, checked as the page checks them (ToolError with the
    page's message, like "Enter a positive number for radius.")."""
    out: Dict[str, Any] = {}
    for f in form.fields:
        if not field_shown(f, values):
            continue
        v = values.get(f.name, f.value)
        if f.type == "number" and f.optional and (v is None or v == ""):
            out[f.name] = None
            continue
        if f.type == "number":
            bad = not _finite(v) or (f.positive and v <= 0)
        elif f.type == "point":
            bad = not isinstance(v, (list, tuple)) or len(v) != 3 or not all(_finite(x) for x in v)
        elif f.type == "text":
            v = str(v or "").strip()
            bad = bool(f.required) and not v
        else:
            bad = False
        if bad:
            if f.type == "text":
                raise ToolError("%s." % f.required)
            if f.type == "point":
                raise ToolError("Enter a position.")
            raise ToolError("Enter a %snumber for %s." % ("positive " if f.positive else "", f.label.lower()))
        out[f.name] = list(v) if f.type in ("point", "colour") else v
    return out


def remembered_values(form: Form, values: Dict[str, Any]) -> Dict[str, Any]:
    """The values to offer next time."""
    return {f.name: values[f.name] for f in form.fields if f.remember and f.name in values}


def command_args(command: str, a: Analysis, v: Dict[str, Any]) -> Dict[str, Any]:
    """The tool arguments for a command's form values (checked with :func:`check_values`) or, for a
    result or delete command, for the selection."""
    one = a.one
    if command == "fillet":
        return {"object": one["object"], "edges": list(one["elements"]), "radius": v["radius"]}
    if command == "chamfer":
        return {"object": one["object"], "edges": list(one["elements"]), "size": v["size"]}
    if command == "hole":
        x: Dict[str, Any] = {"object": one["object"], "face": a.faces[0].element, "positions": [v["position"]],
                             "kind": v["kind"], "through_all": v["through"], "units": v.get("units") or "mm"}
        if v["kind"] == "plain":
            x.update(size="custom", diameter=v["diameter"])
        else:
            x["size"] = v["size"]
        if v["kind"] == "clearance":
            x.update(fit=v["fit"], head=v["head"])
        if not v["through"]:
            x["depth"] = v["depth"]
        if v["kind"] == "tapped" and not v["through"] and v.get("threadDepth") is not None:
            x["thread_depth"] = v["threadDepth"]
        return x
    if command == "tosolid":
        return {"object": one["object"], "refine": v["refine"]}
    if command == "repair":
        return {"object": one["object"], "steps": ["remove_duplicates", "remove_degenerate", "remove_non_manifolds"]
                + (["fix_self_intersections"] if v["intersections"] else []) + (["fill_holes"] if v["fill"] else [])
                + ["fix_normals"]}
    if command == "shell":
        return {"object": one["object"], "faces": list(one["elements"]), "thickness": v["thickness"],
                "inward": v["inward"]}
    if command == "extrude":
        return {"profile": one["object"], "length": v["length"], "reversed": v["direction"] == "reversed",
                "symmetric": v["direction"] == "symmetric"}
    if command == "pocket":
        x = {"profile": one["object"], "through_all": v["through"], "reversed": v["reversed"]}
        if not v["through"]:
            x["depth"] = v["depth"]
        return x
    objects = [o.name for o in a.objects]
    if command == "material":
        return {"objects": objects, "material": v["material"]}
    if command == "colour":
        return {"objects": objects, "color": v["color"]}
    if command == "appearance":
        return {"objects": objects, "appearance": v["appearance"]}
    if command == "mass":
        return {"objects": objects}
    if command == "delete":
        return {"objects": objects}
    if command == "measure":
        return {"a": a.refs[0], "b": a.refs[1]} if len(a.refs) == 2 else {"a": a.refs[0]}
    raise ToolError("unknown command %r" % command)


def used_by(error: str) -> Optional[str]:
    """"Box is used by Cut" from delete_objects' error when other objects depend on the ones to delete
    (the ribbon then offers to delete those too)."""
    m = _USED_BY.match(error or "")
    return m.group(1) if m else None


# ----------------------------------------------------------------------
# running a command
# ----------------------------------------------------------------------

def prepare_command(registry: Any, tool: Any, args: Any) -> Tuple[Any, Dict[str, Any]]:
    """Check a ribbon command: one of COMMAND_TOOLS, offered by ``registry``, with arguments that
    validate like a model's tool call (and are coerced the same way). Returns (tool, arguments).

    Raises :class:`CommandError` with an HTTP-like ``status``: 400 for a bad request, 404 when the
    registry does not offer the tool."""
    from ..llm.types import ToolCall

    name = str(tool or "")
    if name not in COMMAND_TOOLS:
        raise CommandError("%r is not a toolbar command" % name[:80])
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise CommandError("args must be an object")
    t = registry.get(name)
    if t is None:
        raise CommandError("the %s command is not available" % name, 404)
    try:
        checked = registry.prepare(ToolCall("command", name, args))
    except ToolError as exc:
        raise CommandError(str(exc))
    return t, checked


def execute_command(ctx: Any, tool: Any, checked: Dict[str, Any]) -> Tuple[bool, Any, Optional[str]]:
    """Run a prepared command in the tool context: one undo transaction ("Copilot: <tool>"), rolled back
    if it fails, and the step the context's undo_turn reverts. Returns (changed, result, note) where
    ``result`` is JSON data and ``note`` describes a change for the copilot (None if nothing changed).
    Tool errors raise ToolError; FreeCAD's own errors are raised as they are."""
    result = ctx.run_command(tool, checked)
    if isinstance(result, ToolOutput):
        result = result.data
    result = json.loads(json.dumps(result, default=str))
    changed = bool(tool.mutates or tool.name in NO_UNDO_COMMANDS)
    note = describe_command(tool.name, checked, result) if changed else None
    return changed, result, note


class CommandError(ToolError):
    status = 400

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        if status is not None:
            self.status = status


def describe_command(tool: str, args: Dict[str, Any], result: Any) -> str:
    """A ribbon command for the copilot's context, like 'fillet(object=Box, edges=["Edge1"], radius=2) ->
    created Fillet'. Arguments left at false or unset are left out."""
    parts = []
    for key, value in args.items():
        if value is None or value is False or value == []:
            continue
        shown = json.dumps(value, ensure_ascii=False, separators=(", ", ":")) if isinstance(value, list) else value
        parts.append("%s=%s" % (key, shown))
    text = "%s(%s)" % (tool, ", ".join(parts))
    if isinstance(result, dict):
        created = result.get("created")
        if isinstance(created, dict):
            created = created.get("name")
        if created and isinstance(created, str):
            text += " -> created %s" % created
        elif result.get("deleted"):
            text += " -> deleted %s" % ", ".join(str(n) for n in result["deleted"])
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")  # no control characters
    return " ".join(text.strip()[:400].split())


# ----------------------------------------------------------------------
# what a command reports
# ----------------------------------------------------------------------

def _round(x: float, digits: int) -> float:
    p = 10 ** digits
    return math.floor(float(x) * p + 0.5) / p


def num(x: Any, digits: int = 3) -> str:
    """A number for reading: at most ``digits`` decimals, thousands grouped (like the page's)."""
    if not _finite(x):
        return str(x)
    text = "{:,.{}f}".format(_round(x, digits), digits)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def vec(v: Any) -> str:
    return "(%s)" % ", ".join(num(x) for x in v) if isinstance(v, (list, tuple)) else str(v)


TYPE_NAMES = {"Plane": "Flat", "Cylinder": "Cylindrical", "Cone": "Conical", "Sphere": "Spherical",
              "Toroid": "Toroidal", "Line": "Straight", "Circle": "Circle", "ArcOfCircle": "Arc",
              "BSplineCurve": "Spline", "BSplineSurface": "Freeform"}


def measure_rows(r: Dict[str, Any]) -> List[Tuple[str, str]]:
    """measure's result as (label, value) rows."""
    rows: List[Tuple[str, str]] = []

    def add(label: str, value: Any) -> None:
        if value is not None and value != "":
            rows.append((label, value))

    if r.get("min_distance") is not None:
        add("Distance", "%s mm" % num(r["min_distance"]))
        if r.get("angle_deg") is not None:
            add("Angle", "%s°" % num(r["angle_deg"], 2))
        if r.get("closest_points"):
            add("Closest points", "%s – %s" % (vec(r["closest_points"][0]), vec(r["closest_points"][1])))
        return rows
    if r.get("type"):
        add("Type", TYPE_NAMES.get(r["type"], r["type"]))
    if r.get("length") is not None:
        add("Length", "%s mm" % num(r["length"]))
    if r.get("radius") is not None:
        add("Radius", "%s mm" % num(r["radius"]))
        add("Diameter", "%s mm" % num(r["radius"] * 2))
    if r.get("size"):
        add("Size", "%s mm" % " × ".join(num(x) for x in r["size"]))
    if r.get("volume") is not None:
        add("Volume", "%s mm³ (%s cm³)" % (num(r["volume"], 1), num(r["volume"] / 1000.0, 3)))
    if r.get("area") is not None:
        add("Area", "%s mm²" % num(r["area"], 2))
    if r.get("mass_g") is not None:
        add("Mass", "%s g%s" % (num(r["mass_g"], 2), " (%s)" % r["material"] if r.get("material") else ""))
    if r.get("center_of_mass"):
        add("Centre of mass", vec(r["center_of_mass"]))
    elif r.get("center"):
        add("Centre", vec(r["center"]))
    if r.get("normal"):
        add("Normal", vec(r["normal"]))
    if r.get("axis"):
        add("Axis", vec(r["axis"]))
    if r.get("start") and r.get("end") and not r.get("closed"):
        add("From – to", "%s – %s" % (vec(r["start"]), vec(r["end"])))
    if r.get("solids") is not None:
        add("Topology", "%d solid%s, %s faces, %s edges" % (r["solids"], "" if r["solids"] == 1 else "s",
                                                            r.get("faces"), r.get("edges")))
    return rows


def mass_rows(r: Dict[str, Any]) -> List[Tuple[str, str]]:
    """mass_properties' result as (label, value) rows."""
    rows: List[Tuple[str, str]] = []

    def one(x: Dict[str, Any], prefix: str = "") -> None:
        kg = x.get("mass_kg") or 0
        rows.append((prefix + "Mass", "%s kg" % num(kg, 3) if kg >= 1 else "%s g" % num(x.get("mass_g", 0), 2)))
        rows.append((prefix + "Volume", "%s cm³" % num(x.get("volume_cm3", 0), 3)))
        if x.get("material"):
            rows.append((prefix + "Material", "%s (%s kg/m³)" % (x["material"], num(x["density_kg_m3"], 0))
                         if x.get("density_kg_m3") else x["material"]))
        if x.get("center_of_mass_mm"):
            rows.append((prefix + "Centre of mass", vec(x["center_of_mass_mm"])))

    if r.get("objects") and r.get("total"):
        one(r["total"], "Total ")
        for o in r["objects"]:
            rows.append((o.get("label") or o.get("object") or "", "%s g · %s" % (num(o.get("mass_g", 0), 2),
                                                                                o.get("material") or "")))
    else:
        one(r)
    for n in r.get("notes") or []:
        rows.append(("Note", n))
    return rows


def done_message(command: Command, result: Any, labels: Sequence[str]) -> str:
    """What to tell the user after a command changed the model."""
    if command.id == "material" and isinstance(result, dict):
        rows = [x for x in result.get("objects") or [] if isinstance(x, dict) and x.get("mass_g") is not None]
        mass_text = ", %s g" % num(rows[0]["mass_g"], 1) if len(rows) == 1 else ""
        return "%s (%s kg/m³) assigned to %s%s." % (result.get("material"), num(result.get("density_kg_m3"), 0),
                                                     names(labels), mass_text)
    if command.id == "colour":
        return "Colour changed."
    if command.id == "appearance" and isinstance(result, dict):
        looks = sorted(set(str(x) for x in (result.get("appearance") or {}).values()))
        return "%s: %s." % (names(labels), names(looks)) if looks else "Appearance changed."
    if command.id == "explode":
        return "Exploded view shown. Assemble puts the parts back."
    if command.id == "board" and isinstance(result, dict):
        return "%s parts laid out on a board. Assemble puts them back." % num(result.get("count") or 0, 0)
    if command.id == "assemble":
        return "Shown assembled again."
    if command.id == "delete" and isinstance(result, dict):
        return "Deleted %s." % names([str(n) for n in result.get("deleted") or []])
    created = result.get("created") if isinstance(result, dict) else None
    name = created if isinstance(created, str) else (created.get("label") or created.get("name")) \
        if isinstance(created, dict) else None
    return "%s added: %s." % (command.label, name) if name else "%s done." % command.label
