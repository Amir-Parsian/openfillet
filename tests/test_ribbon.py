"""The command ribbon's shared logic (scene/ribbon.py): which commands suit a selection, their forms and
arguments, running them, and that the web page's ribbon (static/ribbon.js) offers the same."""

import os
import re

import pytest

from openfillet.scene import ribbon as rb
from openfillet.tools.registry import Tool, ToolError, ToolOutput, ToolRegistry, object_schema

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RIBBON_JS = os.path.join(ROOT, "openfillet", "web", "static", "ribbon.js")

OBJECTS = {
    "Box": rb.ObjectInfo("Box", "Block", "Part::Box"),
    "Pad": rb.ObjectInfo("Pad", "Pad", "PartDesign::Pad", in_body=True),
    "Sketch": rb.ObjectInfo("Sketch", "Sketch", "Sketcher::SketchObject", sketch=True, in_body=True),
    "Loose": rb.ObjectInfo("Loose", "Loose sketch", "Sketcher::SketchObject", sketch=True),
    "Mesh": rb.ObjectInfo("Mesh", "Scan", "Mesh::Feature", mesh=True),
    "Page": rb.ObjectInfo("Page", "Page", "TechDraw::DrawPage", shown=False),
}


def describe(name, label):
    return OBJECTS.get(name) or rb.ObjectInfo(name, label)


def faces(name, face):
    return {"planar": face != "Face2", "center": [1.23456, 2, 3]}


def groups(items, remembered=None, face_info=faces):
    a = rb.analyse(items, describe)
    return a, rb.command_groups(a, face_info, remembered)


def ids(gs):
    return {g.name: [c.id for c in g.commands] for g in gs}


def why(gs, cid):
    return rb.find_command(gs, cid).why


def test_nothing_selected():
    a, gs = groups([])
    assert gs == [] and rb.summary(a) == "Nothing"


class Doc:
    """Document objects as scene/tree.py and assembly_of read them."""

    def __init__(self, name, type_id, group=None, **props):
        self.Name, self.Label, self.TypeId, self.InList = name, props.pop("label", name), type_id, []
        if group is not None:
            self.Group = list(group)
        self.Visibility = props.pop("visible", True)
        self.__dict__.update(props)


def assembly_doc(layout="assembled"):
    """A gearbox assembly (a housing link and a sub-assembly with a gear link), a loose bracket, and
    with ``layout`` "exploded" or "board" the copy that shows it that way (a board with its plate)."""
    gear = Doc("Gear_1", "App::Link")
    sub = Doc("Stage", "Assembly::AssemblyObject", [gear])
    housing = Doc("Housing_1", "App::Link")
    asm = Doc("Assembly", "Assembly::AssemblyObject", [housing, sub, Doc("Joints", "Assembly::JointGroup", [])],
              label="Gearbox", visible=layout == "assembled")
    objs = [asm, housing, sub, gear, Doc("Bracket", "Part::Feature", Shape=object())]
    if layout != "assembled":
        part = Doc("Shown_Housing_1", "App::Link")
        copy = Doc("Shown", "App::Part", [part], ExplodedFrom="Assembly",
                   **({"ExplodedLayout": "board"} if layout == "board" else {}))
        objs += [copy, part]
        if layout == "board":
            objs.append(Doc("BoardPlate", "Part::Feature", Shape=object(), BoardFor="Shown"))
    return objs


def test_assembly_commands():
    objs = assembly_doc()
    asm = rb.assembly_of(objs)
    assert asm == rb.AssemblyInfo("Assembly", "Gearbox", "assembled")
    # offered with nothing selected: the model's only assembly (the sub-assembly is a part of it)
    a = rb.analyse([], describe)
    gs = rb.command_groups(a, faces, None, asm)
    assert ids(gs) == {"Assembly": ["explode", "board", "assemble"]}
    explode, board, assemble = gs[0].commands
    assert (explode.tool, explode.kind, explode.args) == ("explode_assembly", "run",
                                                         {"assembly": "Assembly", "layout": "exploded"})
    assert board.args == {"assembly": "Assembly", "layout": "board"} and board.why is None
    assert assemble.args == {"assembly": "Assembly", "collapse": True} and assemble.why == "It is shown assembled"
    assert explode.title == "Show Gearbox exploded: its parts moved apart along their joints"
    # with a selection, next to the part's commands
    a = rb.analyse([{"object": "Housing_1", "elements": []}], describe)
    assert list(ids(rb.command_groups(a, faces, None, asm))) == ["Part", "Assembly", "Inspect", "Copilot"]
    # a part, a part of the sub-assembly and the assembly itself all mean the whole assembly
    for name in ("Housing_1", "Gear_1", "Stage", "Assembly"):
        assert rb.assembly_of(objs, [name]).name == "Assembly", name
    assert rb.assembly_of(objs, ["Bracket"]).name == "Assembly"  # not a part of it: the model's only one
    # shown exploded or on a board: Assemble puts it back; the copy, its parts and the plate stand for it
    for layout, names in (("exploded", ("Shown", "Shown_Housing_1")), ("board", ("Shown", "Shown_Housing_1",
                                                                                 "BoardPlate"))):
        objs = assembly_doc(layout)
        assert rb.assembly_of(objs) == rb.AssemblyInfo("Assembly", "Gearbox", layout)
        for name in names:
            assert rb.assembly_of(objs, [name]) == rb.AssemblyInfo("Assembly", "Gearbox", layout), name
        gs = rb.command_groups(rb.analyse([], describe), faces, None, rb.assembly_of(objs))
        assert why(gs, "assemble") is None and why(gs, "explode") is None and why(gs, "board") is None
    # a hidden copy (kept for a drawing) is not what is shown
    objs = assembly_doc("exploded")
    objs[0].Visibility, objs[-2].Visibility = True, False
    assert rb.assembly_of(objs).layout == "assembled"


def test_assembly_commands_need_one_assembly():
    assert rb.assembly_of([Doc("Box", "Part::Box", Shape=object())]) is None
    assert rb.assembly_of([]) is None
    # two assemblies: the one the selection belongs to, and none without a selection
    one, two = assembly_doc(), assembly_doc()
    for o in two:
        o.Name = "Other_" + o.Name
    objs = one + two
    assert rb.assembly_of(objs) is None and rb.assembly_of(objs, ["Bracket"]) is None
    assert rb.assembly_of(objs, ["Other_Gear_1"]).name == "Other_Assembly"
    # a container of links made without the Assembly workbench counts; one that holds a solid does not
    links = Doc("Group", "App::Part", [Doc("L1", "App::Link"), Doc("Origin", "App::Origin")], label="Rack")
    assert rb.assembly_of([links] + links.Group) == rb.AssemblyInfo("Group", "Rack", "assembled")
    solid = Doc("Part", "App::Part", [Doc("Body", "PartDesign::Body", [])])
    assert rb.assembly_of([solid] + solid.Group) is None


def test_assembly_done_messages():
    gs = rb.command_groups(rb.analyse([], describe), faces, None, rb.AssemblyInfo("Assembly", "Gearbox", "board"))
    explode, board, assemble = gs[0].commands
    assert rb.done_message(explode, {"exploded": "Exploded"}, []) == "Exploded view shown. Assemble puts the parts back."
    assert rb.done_message(board, {"board": "Board", "count": 12}, []) == \
        "12 parts laid out on a board. Assemble puts them back."
    assert rb.done_message(assemble, {"collapsed": "Assembly"}, []) == "Shown assembled again."


def test_edges():
    a, gs = groups([{"object": "Box", "elements": ["Edge1", "Edge3"]}])
    assert ids(gs) == {"Edges": ["fillet", "chamfer"], "Part": ["material", "colour", "appearance", "mass", "delete"],
                       "Inspect": ["measure"], "Copilot": ["ask"]}
    assert rb.summary(a) == "Block · 2 edges" and why(gs, "fillet") is None
    fillet = rb.find_command(gs, "fillet")
    assert fillet.form.subtitle == "2 edges of Block" and fillet.form.fields[0].value == 1
    assert rb.command_args("fillet", a, {"radius": 2}) == {"object": "Box", "edges": ["Edge1", "Edge3"], "radius": 2}
    assert rb.command_args("chamfer", a, {"size": 1.5})["size"] == 1.5
    assert why(gs, "measure") is None and rb.command_args("measure", a, {}) == {"a": "Box:Edge1", "b": "Box:Edge3"}
    assert rb.find_command(gs, "measure").title == "Distance and angle between the two selected things"
    assert rb.find_command(gs, "ask").menu[0] == "Fillet these edges with the largest radius that still works."
    _, gs = groups([{"object": "Box", "elements": ["Edge1", "Edge2", "Edge3"]}])
    assert why(gs, "measure") == "Measure one or two things at a time"
    # the last values are the next defaults
    _, gs = groups([{"object": "Box", "elements": ["Edge1"]}], remembered={"fillet": {"radius": 4}})
    assert rb.find_command(gs, "fillet").form.fields[0].value == 4


def test_edges_and_faces_together_or_on_meshes():
    _, gs = groups([{"object": "Box", "elements": ["Edge1", "Face2"]}])
    assert why(gs, "fillet") == "Select only edges, all on one part"
    assert why(gs, "hole") == "Select only faces, all on one part"
    _, gs = groups([{"object": "Mesh", "elements": ["Edge1"]}])
    assert why(gs, "fillet") == "Meshes have no edges to round; convert the mesh to a solid first"
    assert why(gs, "material") is None  # closed meshes have a volume (the tool says when one is open)
    # a whole mesh: convert it to a solid, or repair it
    a, gs = groups([{"object": "Mesh", "elements": []}])
    assert ids(gs)["Mesh"] == ["tosolid", "repair"]
    assert rb.command_args("tosolid", a, {"refine": True}) == {"object": "Mesh", "refine": True}
    assert rb.command_args("repair", a, {"fill": True, "intersections": False})["steps"] == [
        "remove_duplicates", "remove_degenerate", "remove_non_manifolds", "fill_holes", "fix_normals"]


def test_faces_and_holes():
    items = [{"object": "Box", "elements": ["Face6"], "points": {"Face6": [10.004, 5.006, 20]}}]
    a, gs = groups(items)
    assert ids(gs)["Faces"] == ["hole", "shell"]
    hole = rb.find_command(gs, "hole")
    assert hole.why is None and hole.close_on_change and hole.form.subtitle == "Face6 of Block"
    fields = {f.name: f for f in hole.form.fields}
    assert fields["position"].value == [10.0, 5.01, 20.0] and fields["position"].reset == [1.235, 2.0, 3.0]
    assert fields["size"].options[0] == ("M1.6", "M1.6") and ("M5", "M5") in fields["size"].options
    # only the fields that are shown count
    values = {"kind": "clearance", "size": "M5", "fit": "normal", "diameter": 5, "head": "none", "through": True,
              "depth": -1, "position": [1, 2, 3]}
    checked = rb.check_values(hole.form, values)
    assert "depth" not in checked and "diameter" not in checked
    assert rb.command_args("hole", a, checked) == {"object": "Box", "face": "Face6", "positions": [[1, 2, 3]],
                                                   "kind": "clearance", "through_all": True, "size": "M5",
                                                   "fit": "normal", "head": "none", "units": "mm"}
    plain = rb.check_values(hole.form, dict(values, kind="plain", diameter=4.2, through=False, depth=8))
    assert rb.command_args("hole", a, plain) == {"object": "Box", "face": "Face6", "positions": [[1, 2, 3]],
                                                 "kind": "plain", "through_all": False, "size": "custom",
                                                 "diameter": 4.2, "depth": 8, "units": "mm"}
    # inch sizes, an optional thread depth
    assert ("1/4-20 UNC", "1/4-20 UNC") in fields["size"].options
    tapped = rb.check_values(hole.form, dict(values, kind="tapped", size="1/4-20 UNC", units="in", through=False,
                                             depth=0.5, threadDepth=None))
    assert tapped["threadDepth"] is None
    x = rb.command_args("hole", a, tapped)
    assert (x["units"], x["depth"], "thread_depth" in x) == ("in", 0.5, False)
    x = rb.command_args("hole", a, dict(tapped, threadDepth=0.375))
    assert x["thread_depth"] == 0.375
    with pytest.raises(ToolError, match="^Enter a positive number for depth.$"):
        rb.check_values(hole.form, dict(values, through=False, depth=0))
    with pytest.raises(ToolError, match="^Enter a position.$"):
        rb.check_values(hole.form, dict(values, position=[1, float("nan"), 3]))
    # no point picked: the face's centre
    _, gs = groups([{"object": "Box", "elements": ["Face6"]}])
    assert {f.name: f for f in rb.find_command(gs, "hole").form.fields}["position"].value == [1.23, 2.0, 3.0]
    shell = rb.find_command(gs, "shell")
    assert rb.command_args("shell", a, rb.check_values(shell.form, {"thickness": 2, "inward": True})) == {
        "object": "Box", "faces": ["Face6"], "thickness": 2, "inward": True}


def test_hole_needs_one_flat_face_it_can_see():
    _, gs = groups([{"object": "Box", "elements": ["Face2"]}])
    assert why(gs, "hole") == "Holes go into flat faces" and why(gs, "shell") is None
    _, gs = groups([{"object": "Box", "elements": ["Face1", "Face6"]}])
    assert why(gs, "hole") == "Select one flat face for the hole"
    _, gs = groups([{"object": "Box", "elements": ["Face6"]}], face_info=lambda o, f: None)
    assert why(gs, "hole") == "Show the part in the 3D view and pick the face there"


def test_sketches():
    a, gs = groups([{"object": "Sketch", "elements": []}])
    assert ids(gs)["Sketch"] == ["extrude", "pocket"] and why(gs, "pocket") is None
    extrude = rb.find_command(gs, "extrude")
    v = rb.check_values(extrude.form, {"length": 12, "direction": "symmetric"})
    assert rb.command_args("extrude", a, v) == {"profile": "Sketch", "length": 12, "reversed": False, "symmetric": True}
    pocket = rb.find_command(gs, "pocket")
    v = rb.check_values(pocket.form, {"through": True, "depth": 5, "reversed": False})
    assert rb.command_args("pocket", a, v) == {"profile": "Sketch", "through_all": True, "reversed": False}
    assert why(gs, "material") == "Only solids and meshes have a material and mass"
    _, gs = groups([{"object": "Loose", "elements": []}])
    assert why(gs, "pocket").startswith("Pocket cuts with sketches inside a Body")


def test_parts():
    items = [{"object": "Box", "elements": []}, {"object": "Pad", "elements": []}, {"object": "Pin", "elements": []},
             {"object": "Cut", "elements": []}]
    a, gs = groups(items)
    assert rb.summary(a) == "4 objects" and "Sketch" not in ids(gs)
    material = rb.find_command(gs, "material")
    assert material.title == "Assign a material to Block, Pad and 2 more (for mass and drawings)"
    with pytest.raises(ToolError, match="^Enter a material.$"):
        rb.check_values(material.form, {"material": "  "})
    assert rb.command_args("material", a, {"material": "PLA"}) == {"objects": ["Box", "Pad", "Pin", "Cut"],
                                                                    "material": "PLA"}
    assert rb.command_args("mass", a, {}) == {"objects": ["Box", "Pad", "Pin", "Cut"]}
    assert rb.command_args("colour", a, {"color": [1, 0, 0]})["color"] == [1, 0, 0]
    # an appearance from the library: a look for show, next to the colour
    look = rb.find_command(gs, "appearance")
    assert (look.tool, look.form.fields[0].name) == ("set_appearance", "appearance")
    assert {"Oak", "Brushed aluminium", "Glossy plastic", "Glass"} <= set(look.form.fields[0].choices)
    assert "Asphalt" not in look.form.fields[0].choices  # floors are for environments
    assert rb.command_args("appearance", a, {"appearance": "Oak"}) == {"objects": ["Box", "Pad", "Pin", "Cut"],
                                                                        "appearance": "Oak"}
    with pytest.raises(ToolError, match="^Choose an appearance.$"):
        rb.check_values(look.form, {"appearance": ""})
    assert rb.find_command(gs, "ask").menu[0] == "Fuse these parts into one."
    a, gs = groups([{"object": "Box", "elements": ["Face1"]}, {"object": "Pad", "elements": ["Edge2"]}])
    assert rb.command_args("measure", a, {}) == {"a": "Box:Face1", "b": "Pad:Edge2"}
    assert rb.summary(a) == "1 face, 1 edge on 2 objects"
    _, gs = groups([{"object": "Page", "elements": []}])
    assert why(gs, "colour") == "Show the part in the 3D view to colour it"


def test_names_and_counts():
    assert rb.names(["A"]) == "A" and rb.names(["A", "B"]) == "A and B" and rb.names(["A", "B", "C"]) == "A, B and C"
    assert rb.count_text(["Face1"]) == "Face1"
    assert rb.count_text(["Face1", "Face2", "Edge1", "Vertex3"]) == "2 faces, 1 edge, 1 vertex"
    assert rb.used_by("Box is used by Cut, Fillet; set with_dependents=true or delete those first") == \
        "Box is used by Cut, Fillet"
    assert rb.used_by("no object named 'x'") is None


def test_object_info_from_freecad_objects():
    class Obj:
        def __init__(self, name, type_id, parent=None, **kw):
            self.Name, self.Label, self.TypeId, self._parent, self.InList = name, kw.pop("label", name), type_id, parent, []
            self.__dict__.update(kw)

        def getParentGeoFeatureGroup(self):
            return self._parent

    body = Obj("Body", "PartDesign::Body")
    info = rb.object_info(Obj("Sketch", "Sketcher::SketchObject", body, Shape=object(), Visibility=False))
    assert info.sketch and info.in_body and info.shown and not info.visible and not info.solid
    assert rb.object_info(Obj("Mesh", "Mesh::Feature", Mesh=object())).mesh
    sheet = rb.object_info(Obj("Sheet", "Spreadsheet::Sheet"))
    assert not sheet.shown and not sheet.solid


def test_result_rows():
    rows = dict(rb.measure_rows({"type": "Circle", "length": 62.83185, "radius": 10, "center": [0, 0, 5],
                                 "axis": [0, 0, 1]}))
    assert rows == {"Type": "Circle", "Length": "62.832 mm", "Radius": "10 mm", "Diameter": "20 mm",
                    "Centre": "(0, 0, 5)", "Axis": "(0, 0, 1)"}
    assert rb.measure_rows({"min_distance": 12.5, "angle_deg": 90, "closest_points": [[0, 0, 0], [1, 2, 3]]}) == [
        ("Distance", "12.5 mm"), ("Angle", "90°"), ("Closest points", "(0, 0, 0) – (1, 2, 3)")]
    assert dict(rb.measure_rows({"volume": 24000, "solids": 1, "faces": 6, "edges": 12}))["Volume"] == \
        "24,000 mm³ (24 cm³)"
    mass = dict(rb.mass_rows({"mass_g": 64.8, "mass_kg": 0.0648, "volume_cm3": 24, "material": "Aluminium 6061-T6",
                              "density_kg_m3": 2700, "center_of_mass_mm": [20, 15, 10]}))
    assert mass == {"Mass": "64.8 g", "Volume": "24 cm³", "Material": "Aluminium 6061-T6 (2,700 kg/m³)",
                    "Centre of mass": "(20, 15, 10)"}
    many = rb.mass_rows({"total": {"mass_g": 1500, "mass_kg": 1.5, "volume_cm3": 200},
                         "objects": [{"label": "A", "mass_g": 1000, "material": "Steel"}], "notes": ["n"]})
    assert many[0] == ("Total Mass", "1.5 kg") and ("A", "1,000 g · Steel") in many and many[-1] == ("Note", "n")


def test_done_messages():
    cmd = lambda cid, label: rb.Command(cid, label, cid, "", None)  # noqa: E731
    assert rb.done_message(cmd("fillet", "Fillet"), {"created": {"name": "Fillet", "label": "Fillet001"}}, ["Box"]) == \
        "Fillet added: Fillet001."
    assert rb.done_message(cmd("extrude", "Extrude"), {"created": "Pad"}, []) == "Extrude added: Pad."
    assert rb.done_message(cmd("material", "Material"), {"material": "PLA", "density_kg_m3": 1240,
                                                         "objects": [{"mass_g": 12.34}]}, ["Box"]) == \
        "PLA (1,240 kg/m³) assigned to Box, 12.3 g."
    assert rb.done_message(cmd("shell", "Shell"), {}, []) == "Shell done."
    assert rb.done_message(cmd("appearance", "Appearance"), {"updated": ["Box"], "appearance": {"Box": "Oak"}},
                           ["Block"]) == "Block: Oak."
    assert rb.done_message(cmd("appearance", "Appearance"), {"updated": ["Box"]}, ["Block"]) == "Appearance changed."


# ----------------------------------------------------------------------
# running commands
# ----------------------------------------------------------------------

class Ctx:
    def __init__(self):
        self.calls = []

    def run_command(self, tool, args):
        self.calls.append((tool.name, args))
        if args.get("radius", 0) > 5:
            raise ToolError("the radius is too large")
        return ToolOutput({"created": {"name": "Fillet"}}) if tool.mutates else {"length": 3}


def registry():
    reg = ToolRegistry()
    reg.add(Tool("fillet", "", object_schema({"object": {"type": "string"}, "radius": {"type": "number"},
                                              "edges": {"type": "array", "items": {"type": "string"}}},
                                             ["object", "radius"]), lambda c, a: None, mutates=True))
    reg.add(Tool("measure", "", object_schema({"a": {"type": "string"}}, ["a"]), lambda c, a: None))
    reg.add(Tool("set_appearance", "", object_schema({"objects": {"type": "array", "items": {"type": "string"}}},
                                                     ["objects"]), lambda c, a: None))
    reg.add(Tool("run_python", "", object_schema({}, []), lambda c, a: None, mutates=True))
    return reg


def test_prepare_and_execute():
    reg, ctx = registry(), Ctx()
    t, args = rb.prepare_command(reg, "fillet", {"object": "Box", "radius": "2", "edges": ["Edge1"]})
    assert args["radius"] == 2  # coerced like a model's call
    changed, result, note = rb.execute_command(ctx, t, args)
    assert changed and result == {"created": {"name": "Fillet"}}
    assert note == 'fillet(object=Box, radius=2.0, edges=["Edge1"]) -> created Fillet'
    t, args = rb.prepare_command(reg, "measure", {"a": "Box:Edge1"})
    assert rb.execute_command(ctx, t, args) == (False, {"length": 3}, None)
    t, args = rb.prepare_command(reg, "set_appearance", {"objects": ["Box"]})
    assert rb.execute_command(ctx, t, args)[0] is True  # a colour changes the model without an undo step
    t, args = rb.prepare_command(reg, "fillet", {"object": "Box", "radius": 9})
    with pytest.raises(ToolError, match="too large"):
        rb.execute_command(ctx, t, args)


@pytest.mark.parametrize("tool, args, status", [
    ("run_python", {}, 400), ("danger", {}, 400), (None, {}, 400), ("fillet", ["Box"], 400),
    ("fillet", {"object": "Box"}, 400), ("shell", {}, 404)])
def test_prepare_refuses(tool, args, status):
    with pytest.raises(rb.CommandError) as info:
        rb.prepare_command(registry(), tool, args)
    assert info.value.status == status


def test_every_ribbon_tool_is_a_real_tool():
    from openfillet.tools import build_registry

    reg = build_registry()
    assert all(reg.get(t) is not None for t in rb.COMMAND_TOOLS)
    asm = rb.AssemblyInfo("Assembly", "Gearbox", "board")
    for g in rb.command_groups(rb.analyse([{"object": "Box", "elements": []}], describe), faces, None, asm):
        for c in g.commands:
            assert c.kind == "menu" or c.tool in rb.COMMAND_TOOLS, c
            if c.kind == "run":  # its arguments are a valid call of its tool
                assert rb.prepare_command(reg, c.tool, c.args)[1]["assembly"] == "Assembly"


# ----------------------------------------------------------------------
# the page's ribbon offers the same
# ----------------------------------------------------------------------

def _js():
    with open(RIBBON_JS, encoding="utf-8") as fh:
        return fh.read()


def _all_commands():
    seen = {}
    for items in ([{"object": "Box", "elements": ["Edge1"]}], [{"object": "Box", "elements": ["Face6"]}],
                  [{"object": "Sketch", "elements": []}], [{"object": "Mesh", "elements": []}]):
        for g in groups(items)[1]:
            for c in g.commands:
                seen[c.id] = (g.name, c)
    for c in rb.assembly_group(rb.AssemblyInfo("Assembly", "Gearbox")).commands:
        seen[c.id] = ("Assembly", c)
    return seen


def test_page_ribbon_has_the_same_commands():
    js = _js()
    found = re.findall(r'\{ id: "(\w+)",(?: tool: "(\w+)",)? label: "([^"]+)", icon: "(\w+)"', js)
    page = {cid: (tool, label, icon) for cid, tool, label, icon in found}
    for cid, (group, c) in _all_commands().items():
        assert cid in page, cid
        tool, label, icon = page[cid]
        assert (label, icon) == (c.label, c.icon), cid
        assert tool == c.tool or (cid == "delete" and c.tool == "delete_objects" and 'exec("delete_objects"' in js), cid
    for group in ("Edges", "Faces", "Sketch", "Part", "Assembly", "Inspect", "Copilot"):
        assert 'name: "%s"' % group in js
    # the Assembly commands run explode_assembly with the same arguments
    for c in rb.assembly_group(rb.AssemblyInfo("Assembly", "Gearbox")).commands:
        args = ", ".join('%s: %s' % (k, "asm.name" if k == "assembly" else _js_literal(v)) for k, v in c.args.items())
        assert 'showAssembly("%s", { %s }' % (c.id, args) in js, c.id
        assert "`%s`" % c.title.replace("Gearbox", "${asm.label}") in js, c.id


# Fields of commands only the page's ribbon has so far: the Feature group (suppress, move, re-attach;
# see propedit.js / ribbon.js featureGroup) and the Printability/Machinability checks (dfm.js). The
# add-on's ribbon does not offer them yet; a new page field must be added here or to scene/ribbon.py.
PAGE_ONLY_FIELDS = {
    ("where", "Place it", "select"), ("target", "Feature", "select"),  # Move in the history
    ("support", "Support", "text"), ("face", "Face", "text"), ("map_mode", "Mode", "select"),  # Re-attach
    ("offset", "Offset", "point"), ("rotation", "Rotation", "number"), ("reversed", "Flip to the other side", "check"),
    ("process", "Process", "select"), ("nozzle", "Nozzle", "number"), ("direction", "Up", "select"),  # checks
    ("tool", "Tool ⌀", "number"), ("pull", "Pull", "select"),
    ("printer", "Printer", "text"), ("material", "Filament", "select"), ("layer", "Layer", "number"),  # Slice
    ("infill", "Infill", "number"), ("supports", "Supports", "select"), ("orientation", "Up", "select"),
    ("copies", "Copies", "number"),
}


def test_page_ribbon_has_the_same_fields():
    js = _js()
    page = set(re.findall(r'\{ name: "(\w+)", label: "([^"]+)", type: "(\w+)"', js))
    ours = {(f.name, f.label, f.type) for _, c in _all_commands().values() if c.form for f in c.form.fields}
    assert ours == page - PAGE_ONLY_FIELDS
    # defaults: `?? 1`, `|| "clearance"` ...
    for _, c in _all_commands().values():
        for f in c.form.fields if c.form else ():
            if f.type in ("number", "select", "check") and f.name not in ("size",):
                assert re.search(r'name: "%s"[^}]*value: [^,]*(\?\?|\|\|) %s' % (
                    f.name, re.escape(_js_literal(f.value))), js), (c.id, f.name, f.value)


def _js_literal(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return '"%s"' % v
    return str(v)


def test_page_ribbon_has_the_same_words():
    """The reasons, titles and suggestions the page shows are the ones shared here."""
    js = _js()
    shared = js[js.index("function groups(a)"):js.index('out.push({ name: "View"')]  # (the View group is the page's)
    shared += js[js.index("function suggestions(a)"):js.index("// ------------------------------------------------------------------ running commands")]
    strings = set(re.findall(r'"([A-Z][^"]{12,})"', shared))
    assert len(strings) > 30
    with open(rb.__file__, encoding="utf-8") as fh:
        source = re.sub(r'"\s*\n\s*"', "", fh.read())  # strings continued on the next line, joined
    for text in strings:
        assert text in source or text.replace("’", "'") in source, text
