"""Integration tests against a real FreeCAD kernel (headless)."""

import math

import pytest

PI = math.pi


def approx(x, rel=1e-3):
    return pytest.approx(x, rel=rel)


def test_box_measure_and_details(run, doc):
    out = run("create_primitive", kind="box", length=10, width=20, height=30, label="Block")
    obj = out["created"]
    assert obj["label"] == "Block" and obj["volume"] == approx(6000)
    m = run("measure", a="Block")
    assert m["center_of_mass"] == [approx(5), approx(10), approx(15)]
    d = run("get_object_details", object="Block")
    assert d["properties"]["Length"]["value"].startswith("10")
    info = run("get_document_info")
    assert info["object_count"] == 1 and info["objects"][0]["name"] == obj["name"]


def test_boolean_cut(run, doc):
    run("create_primitive", kind="box", length=20, width=20, height=20, label="Base")
    run("create_primitive", kind="cylinder", radius=5, height=20, position=[10, 10, 0], label="Hole")
    out = run("boolean", operation="cut", base="Base", tools=["Hole"], label="Plate")
    assert out["created"]["volume"] == approx(8000 - PI * 25 * 20)
    assert doc.getObjectsByLabel("Base")[0].Visibility is False


def test_topology_filters(run, doc):
    run("create_primitive", kind="box", length=10, width=10, height=10)
    top = run("get_topology", object="Box", kind="faces", aligned="+z", at="max_z")
    assert top["count"] == 1
    assert top["elements"][0]["normal"] == [0, 0, 1]
    edges = run("get_topology", object="Box", kind="edges", at="max_z")
    assert edges["count"] == 4
    vertical = run("get_topology", object="Box", kind="edges", aligned="z")
    assert vertical["count"] == 4


def test_fillet_and_chamfer(run, doc):
    run("create_primitive", kind="box", length=10, width=10, height=10)
    out = run("fillet", object="Box", all_edges=True, radius=1)
    assert 900 < out["created"]["volume"] < 1000 and out["created"]["valid"]
    run("create_primitive", kind="box", length=10, width=10, height=10, position=[20, 0, 0], label="B2")
    edges = run("get_topology", object="B2", kind="edges", at="max_z")
    names = [e["name"] for e in edges["elements"]]
    out = run("chamfer", object="B2", edges=names, size=1)
    assert out["created"]["volume"] == approx(1000 - 4 * 0.5 * 10, rel=1e-2)


def test_failed_operation_rolls_back(run, doc):
    run("create_primitive", kind="box", length=10, width=10, height=10)
    n_before = len(doc.Objects)
    res = run.raw("fillet", object="Box", all_edges=True, radius=50)
    assert res.is_error
    assert len(doc.Objects) == n_before
    assert doc.getObject("Box").Visibility is True


def test_partdesign_pad_pocket_pattern(run, doc):
    body = run("create_body", label="Plate")["created"]["name"]
    sk = run("create_sketch", body=body, plane="XY",
             geometry=[{"type": "rectangle", "corner": [0, 0], "width": 60, "height": 20}])
    assert sk["closed_wires"] == 1
    pad = run("extrude", profile=sk["created"], length=5)
    assert pad["created"]["volume"] == approx(6000)
    hole = run("create_sketch", body=body, plane="XY", geometry=[{"type": "circle", "center": [10, 10], "radius": 3}])
    pocket = run("pocket", profile=hole["created"], through_all=True, symmetric=True)
    assert pocket["created"]["volume"] == approx(6000 - PI * 9 * 5)
    pat = run("pattern", object=pocket["created"]["name"], kind="linear", direction="x", spacing=20, count=3)
    assert pat["created"]["volume"] == approx(6000 - 3 * PI * 9 * 5)


def test_sketch_on_face_and_pocket(run, doc):
    body = run("create_body")["created"]["name"]
    sk = run("create_sketch", body=body, geometry=[{"type": "rectangle", "center": [0, 0], "centered": True,
                                                    "width": 40, "height": 40}])
    pad = run("extrude", profile=sk["created"], length=10)["created"]["name"]
    top = run("get_topology", object=pad, kind="faces", at="max_z")["elements"][0]["name"]
    hole = run("create_sketch", attach_object=pad, attach_face=top,
               geometry=[{"type": "circle", "center": [0, 0], "radius": 5}])
    assert hole["body"] == body and hole["normal"] == [0, 0, 1]
    pocket = run("pocket", profile=hole["created"], depth=4)
    assert pocket["created"]["volume"] == approx(16000 - PI * 25 * 4)


def test_part_pocket_with_target(run, doc):
    run("create_primitive", kind="box", length=20, width=20, height=10)
    sk = run("create_sketch", body="none", plane="XY", offset=10,
             geometry=[{"type": "circle", "center": [10, 10], "radius": 4}])
    out = run("pocket", profile=sk["created"], depth=5, target="Box")
    assert out["created"]["volume"] == approx(4000 - PI * 16 * 5)


def test_revolve_free_sketch(run, doc):
    sk = run("create_sketch", body="none", plane="XZ",
             geometry=[{"type": "rectangle", "corner": [5, 0], "width": 5, "height": 10}])
    assert sk["sketch_y_axis_global"] == [0, 0, 1]
    out = run("revolve", profile=sk["created"], axis="z")
    assert out["created"]["volume"] == approx(PI * (100 - 25) * 10)


def test_shell_keeps_outer_size(run, doc):
    run("create_primitive", kind="box", length=20, width=20, height=20)
    top = run("get_topology", object="Box", kind="faces", at="max_z")["elements"][0]["name"]
    out = run("shell", object="Box", faces=[top], thickness=2)
    c = out["created"]
    assert c["size"] == [approx(20), approx(20), approx(20)]
    assert c["volume"] == approx(8000 - 16 * 16 * 18, rel=1e-2)


def test_slot_and_constraints(run, doc):
    sk = run("create_sketch", body="none", geometry=[
        {"type": "slot", "center": [0, 0], "center2": [20, 0], "radius": 3},
        {"type": "line", "start": [0, 10], "end": [10, 10]},
    ], constraints=[{"type": "DistanceX", "args": [4, 1, 4, 2, 10]}, {"type": "Horizontal", "args": [4]}])
    assert sk["closed_wires"] == 1 and sk["open_wires"] == 1
    idx = sk["constraints_added"][0]
    out = run("edit_sketch", sketch=sk["created"], set_values=[{"constraint": idx, "value": 15}])
    line = [g for g in out["geometry"] if g["index"] == 4][0]
    assert abs(line["end"][0] - line["start"][0]) == approx(15)


def test_parameters_and_expressions(run, doc):
    run("create_primitive", kind="box", length=10, width=10, height=10)
    run("set_property", object="Box", property="Length", value="25 mm")
    assert doc.getObject("Box").Length.Value == approx(25)
    p = run("set_parameters", parameters=[{"name": "width", "value": "12 mm"}, {"name": "height", "value": "3"}])
    sheet = p["spreadsheet"]
    run("set_expression", object="Box", property="Width", expression="%s.width" % sheet)
    run("set_expression", object="Box", property="Height", expression="%s.height * 2" % sheet)
    doc.recompute()
    box = doc.getObject("Box")
    assert box.Width.Value == approx(12) and box.Height.Value == approx(6)
    run("set_parameters", parameters=[{"name": "width", "value": "20 mm"}])
    doc.recompute()
    assert box.Width.Value == approx(20)


def test_set_parameters_on_a_sheet_made_by_hand(run, doc):
    """A spreadsheet without the tool's layout: aliases in the first row and in another column."""
    sheet = doc.addObject("Spreadsheet::Sheet", "Params")
    sheet.set("B1", "=80 mm")
    sheet.setAlias("B1", "width")
    sheet.set("D3", "=6 mm")
    sheet.setAlias("D3", "thickness")
    box = doc.addObject("Part::Box", "Box")
    doc.recompute()
    box.setExpression("Length", "Params.width")
    box.setExpression("Height", "Params.thickness")
    p = run("set_parameters", parameters=[{"name": "width", "value": "100 mm"}, {"name": "thickness", "value": "8 mm"},
                                          {"name": "depth", "value": "50 mm", "description": "along Y"}])
    doc.recompute()
    assert p["values"] == {"width": "100 mm", "thickness": "8 mm", "depth": "50 mm"}
    assert box.Length.Value == approx(100) and box.Height.Value == approx(8)
    assert sheet.getContents("B1") == "=100 mm" and sheet.getContents("D3") == "=8 mm"
    assert sheet.getAlias("B4") == "depth"  # a new parameter goes under what is there
    assert [sheet.getContents(c).lstrip("'") for c in ("A4", "C4")] == ["depth", "along Y"]


def test_a_parameter_change_reaches_the_model_after_reopening(App, run, doc, tmp_path):
    """FreeCAD 26 left the model as it was when a spreadsheet cell changed in a document opened from a file."""
    import shutil

    run("set_parameters", parameters=[{"name": "width", "value": "80 mm"}])
    run("create_primitive", kind="box", length=80, width=50, height=6)
    run("set_expression", object="Box", property="Length", expression="Params.width")
    doc.recompute()
    doc.saveAs(str(tmp_path / "plate.FCStd"))
    shutil.copy(str(tmp_path / "plate.FCStd"), str(tmp_path / "copy.FCStd"))
    again = App.openDocument(str(tmp_path / "copy.FCStd"))
    App.setActiveDocument(again.Name)
    try:
        box = again.getObject("Box")
        run("set_parameters", parameters=[{"name": "width", "value": "100 mm"}])
        assert box.Shape.BoundBox.XLength == approx(100)
        out = run("run_variants", variants=[{"name": "wide", "values": ["width=120 mm"]}])
        assert out["variants"][0]["size"] == approx([120, 50, 6]) and out["restored"] is True
        assert box.Shape.BoundBox.XLength == approx(100)
        goal = run("goal_seek", parameter="width", quantity="volume_mm3", target=90 * 50 * 6, start=60, stop=140)
        assert abs(float(goal["goal"]["value"].split()[0]) - 90) < 0.1
    finally:
        App.closeDocument(again.Name)
        App.setActiveDocument(doc.Name)


def test_transform_copy_mirror_delete(run, doc):
    run("create_primitive", kind="box", length=10, width=10, height=10)
    run("transform_object", object="Box", translate=[5, 0, 0])
    run("transform_object", object="Box", rotation_axis=[0, 0, 1], rotation_angle=90, rotation_center=[0, 0, 0])
    bb = doc.getObject("Box").Shape.BoundBox
    assert bb.XMin == approx(-10, rel=1e-6) and bb.YMin == approx(5, rel=1e-6)
    copy = run("copy_object", object="Box", translate=[0, 0, 20])["created"]["name"]
    mirror = run("pattern", object="Box", kind="mirror", plane="YZ")["created"]
    assert mirror["bbox_min"][0] == approx(0, rel=1e-6) or mirror["bbox_max"][0] == approx(10)
    with pytest.raises(AssertionError):
        run("delete_objects", objects=["Box"])  # used by the mirror
    run("delete_objects", objects=["Box"], with_dependents=True)
    assert doc.getObject("Box") is None and doc.getObject(copy) is not None


def test_check_geometry(run, doc):
    run("create_primitive", kind="sphere", radius=5)
    out = run("check_geometry", object="Sphere")
    assert out["ok"] and out["solids"] == 1


def test_run_python_and_rollback(run, doc, ctx):
    out = run("run_python", code="b = doc.addObject('Part::Box', 'PyBox')\nb.Length = 3\nb.Length.Value")
    assert out["result"] == "3.0" and out["new_objects"][0]["name"] == "PyBox"
    res = run.raw("run_python", code="doc.addObject('Part::Box', 'Doomed')\nraise ValueError('oops')")
    assert res.is_error and "ValueError: oops" in res.text
    assert doc.getObject("Doomed") is None
    api = run("inspect_api", path="Part.makeBox")
    assert "doc" in api


def test_export_import(run, doc, tmp_path, App):
    run("create_primitive", kind="cylinder", radius=5, height=10)
    step = str(tmp_path / "part.step")
    stl = str(tmp_path / "part.stl")
    assert run("export_file", path=step)["bytes"] > 0
    assert run("export_file", path=stl, linear_deflection=0.1)["bytes"] > 0
    assert run.raw("export_file", path=step).is_error  # no overwrite by default
    other = App.newDocument("ImportTarget")
    App.setActiveDocument(other.Name)
    try:
        out = run("import_file", path=step)
        assert out["count"] >= 1
        solids = [o for o in other.Objects if hasattr(o, "Shape") and o.Shape.Solids]
        assert solids and solids[0].Shape.Volume == approx(PI * 25 * 10)
    finally:
        App.closeDocument(other.Name)


def test_undo_turn(run, doc, ctx):
    ctx.begin_turn()
    run("create_primitive", kind="box", length=1, width=1, height=1)
    run("create_primitive", kind="sphere", radius=1)
    assert len(doc.Objects) == 2
    assert ctx.undo_turn() == 2
    assert len(doc.Objects) == 0


def test_undo_turn_skips_steps_that_changed_nothing(run, doc, ctx):
    # FreeCAD drops empty transactions; a read-only run_python must not stop "undo turn" early.
    run("create_primitive", kind="box", length=1, width=1, height=1, label="Before")
    ctx.begin_turn()
    run("create_primitive", kind="sphere", radius=1)
    run("run_python", code="round(doc.Objects[-1].Shape.Volume, 3)")
    run("run_python", code="len(doc.Objects)")
    assert [o.Label for o in doc.Objects] == ["Before", "Sphere"]
    assert ctx.undo_turn() == 1
    assert [o.Label for o in doc.Objects] == ["Before"]  # the earlier work is kept


def test_document_context(run, doc, ctx):
    from openfillet.agent.context import document_context

    run("create_body", label="Housing")
    text = document_context(ctx)
    assert "Housing" in text and text.startswith("<freecad_context>")


def test_agent_end_to_end(doc, ctx, reg):
    """Full loop with a scripted model driving real FreeCAD tools."""
    from openfillet.agent import Agent
    from openfillet.agent.context import document_context
    from openfillet.llm import ChatResponse, Message, ProviderConfig
    from openfillet.llm.base import Provider
    from openfillet.llm.types import STOP_END, STOP_TOOL_USE, TextBlock, ToolCall

    script = [
        [ToolCall("a", "create_primitive", {"kind": "box", "length": 30, "width": 20, "height": 10, "label": "Base"})],
        [ToolCall("b", "get_topology", {"object": "Base", "kind": "edges", "aligned": "z"})],
        None,  # filled from the previous tool result
        [ToolCall("d", "measure", {"a": "Fillet"})],
        "Done: 30x20x10 block with filleted vertical edges.",
    ]

    class Scripted(Provider):
        kind = "scripted"

        def __init__(self):
            super().__init__(ProviderConfig(kind="scripted", model="s"))
            self.i = 0

        def generate(self, request, on_event=None, cancel=None):
            step = script[self.i]
            if step is None:  # choose edges from the topology result, like a model would
                import json

                topo = json.loads(request.messages[-1].tool_results[0].text)
                names = [e["name"] for e in topo["elements"]]
                step = [ToolCall("c", "fillet", {"object": "Base", "edges": names, "radius": 2})]
            self.i += 1
            if isinstance(step, str):
                return ChatResponse(Message("assistant", [TextBlock(step)]), STOP_END)
            return ChatResponse(Message("assistant", list(step)), STOP_TOOL_USE)

    agent = Agent(Scripted(), reg, ctx, "system", context_builder=lambda: document_context(ctx))
    res = agent.run("Make a 30x20x10 block and round the vertical edges with r=2")
    assert res.status == "done", res
    assert res.tool_calls == 4
    fillet = doc.getObjectsByLabel("Fillet") or [o for o in doc.Objects if o.TypeId == "Part::Fillet"]
    assert fillet and fillet[0].Shape.Volume == approx(6000 - 4 * (4 - PI) * 10)
    for m in agent.messages:
        for r in m.tool_results:
            assert not r.is_error, r.text


# --------------------------------------------------------------------------
# hole tool
# --------------------------------------------------------------------------

WORKFLOWS = ["PartDesign", "Part"]


def _plate(run, workflow, length=60, width=40, height=8):
    """A plate in the given workflow; returns (object to drill, name of its top face)."""
    if workflow == "PartDesign":
        obj = run("create_body", label="Plate")["created"]["name"]
        sk = run("create_sketch", body=obj, plane="XY",
                 geometry=[{"type": "rectangle", "corner": [0, 0], "width": length, "height": width}])
        run("extrude", profile=sk["created"], length=height)
    else:
        obj = run("create_primitive", kind="box", length=length, width=width, height=height, label="Plate")["created"]["name"]
    top = run("get_topology", object=obj, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    return obj, top


def _hole_feature(doc, out):
    return doc.getObject(out["created"]["name"])


CORNERS = [[5, 5, 8], [55, 5, 8], [5, 35, 8], [55, 35, 8]]


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_hole_counterbored_m3_at_corners(run, doc, workflow):
    obj, top = _plate(run, workflow)
    out = run("hole", object=obj, face=top, positions=CORNERS, size="M3", head="counterbore", through_all=True)
    assert out["workflow"] == workflow and out["count"] == 4
    assert out["drill_diameter"] == approx(3.4)
    assert out["head"] == {"type": "counterbore", "diameter": 6.5, "depth": 3.3, "standard": "ISO 4762"}
    assert out["axis"] == [0, 0, -1]
    one = PI * 3.25 ** 2 * 3.3 + PI * 1.7 ** 2 * (8 - 3.3)
    assert out["removed_volume"] == approx(4 * one, rel=1e-3)
    assert out["created"]["volume"] == approx(60 * 40 * 8 - 4 * one, rel=1e-3)
    assert out["new_cylindrical_faces"] >= 4 and "warnings" not in out
    feat = _hole_feature(doc, out)
    if workflow == "PartDesign":
        assert feat.TypeId == "PartDesign::Hole"
        assert feat.HoleCutType == "Counterbore" and feat.Threaded is False
        assert feat.ThreadSize.split("x")[0] == "M3" and feat.DepthType == "ThroughAll"
    else:
        assert feat.TypeId == "Part::Cut"
    import json

    intent = json.loads(feat.CopilotHoles)
    assert intent["size"] == "M3" and intent["head"]["standard"] == "ISO 4762" and len(intent["positions"]) == 4


def test_hole_tapped_m5_partdesign(run, doc):
    obj, top = _plate(run, "PartDesign", height=20)
    out = run("hole", object=obj, face=top, positions=[[30, 20, 20]], size="M5", kind="tapped", depth=10)
    feat = _hole_feature(doc, out)
    assert feat.TypeId == "PartDesign::Hole"
    assert feat.ThreadSize.split("x")[0] == "M5" and feat.Threaded is True
    assert feat.Diameter.Value == approx(4.2) and feat.ModelThread is False
    if hasattr(feat, "CosmeticThread"):
        assert feat.CosmeticThread is True
    assert out["thread"] == {"designation": "M5-6H", "pitch": 0.8, "modeled": False}
    assert out["drill_diameter"] == approx(4.2)
    assert out["removed_volume"] == approx(PI * 2.1 ** 2 * 10, rel=1e-3)


def test_hole_tapped_part_workflow_records_thread(run, doc):
    obj, top = _plate(run, "Part", height=20)
    out = run("hole", object=obj, face=top, positions=[[30, 20, 20]], size="M5", kind="tapped", depth=10)
    assert out["workflow"] == "Part" and out["thread"]["designation"] == "M5-6H"
    assert out["removed_volume"] == approx(PI * 2.1 ** 2 * 10, rel=1e-3)
    # the Part workflow models threads too (a helical sweep fused to the core cut)
    cut = out["created"]["name"]
    top = run("get_topology", object=cut, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    modeled = run("hole", object=cut, face=top, positions=[[10, 10, 20]], size="M5", kind="tapped", depth=10,
                  model_thread=True)
    assert modeled["thread"]["modeled"] is True
    assert doc.getObject(modeled["created"]["name"]).Shape.isValid()


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_hole_countersink_through(run, doc, workflow):
    obj, top = _plate(run, workflow)
    out = run("hole", object=obj, face=top, positions=[[30, 20, 8]], size="M4", head="countersink", through_all=True)
    R, rad = 9.2 / 2, 4.5 / 2
    h = R - rad  # 90 degrees
    assert out["head"]["depth"] == approx(h) and out["head"]["standard"] == "ISO 10642"
    expected = PI * h / 3 * (R * R + R * rad + rad * rad) + PI * rad * rad * (8 - h)
    assert out["removed_volume"] == approx(expected, rel=1e-3)


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_hole_blind_with_drill_point(run, doc, workflow):
    obj, top = _plate(run, workflow, height=20)
    out = run("hole", object=obj, face=top, positions=[[20, 20, 20], [40, 20, 20]], size="M6", fit="close", depth=12,
              drill_point="angled")
    rad = 6.4 / 2
    cone = rad / math.tan(math.radians(59))
    one = PI * rad * rad * 12 + PI * rad * rad * cone / 3
    assert out["drill_diameter"] == approx(6.4) and out["drill_point"] == "angled"
    assert out["removed_volume"] == approx(2 * one, rel=1e-3)
    target = out["created"]["name"] if workflow == "Part" else obj
    # face names change after every feature: a stale name must not silently drill another face
    side = run("get_topology", object=target, kind="faces", aligned="+x")["elements"][0]["name"]
    stale = run.raw("hole", object=target, face=side, positions=[[30, 30, 20]], kind="plain", diameter=5, depth=7)
    assert stale.is_error and "30 mm from the plane of " + side in stale.text and "get_topology" in stale.text
    top = run("get_topology", object=target, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    flat = run("hole", object=target, face=top, positions=[[30, 30, 20]], kind="plain", diameter=5, depth=7)
    assert flat["removed_volume"] == approx(PI * 2.5 ** 2 * 7, rel=1e-3) and flat["drill_point"] == "flat"


def test_hole_off_face_leaves_document_unchanged(run, doc):
    obj, top = _plate(run, "PartDesign")
    names = [o.Name for o in doc.Objects]
    undo = list(doc.UndoNames)
    res = run.raw("hole", object=obj, face=top, positions=[[5, 5, 8], [70, 5, 8]], size="M3", through_all=True)
    assert res.is_error
    assert "position 2" in res.text and "not on " + top in res.text and "x 0..60" in res.text
    assert [o.Name for o in doc.Objects] == names and list(doc.UndoNames) == undo


def test_hole_side_face_of_moved_body(run, doc, App):
    obj, _ = _plate(run, "PartDesign", length=40, width=40, height=20)
    body = doc.getObject(obj)
    body.Placement = App.Placement(App.Vector(100, 0, 0), App.Rotation(App.Vector(0, 0, 1), 90))
    doc.recompute()
    side = run("get_topology", object=obj, kind="faces", aligned="+x")["elements"][0]
    c = side["center"]
    out = run("hole", object=obj, face=side["name"], positions=[c], size="M8", depth=15)
    assert out["axis"] == [-1, 0, 0]
    assert out["removed_volume"] == approx(PI * 4.5 ** 2 * 15, rel=1e-3)
    sk = doc.getObject(out["sketch"])
    assert sk.FullyConstrained if hasattr(sk, "FullyConstrained") else True


def test_hole_argument_errors(run, doc):
    obj, top = _plate(run, "Part")
    cases = [
        (dict(size="M3"), "depth"),
        (dict(size="M3", kind="tapped", through_all=True, head="counterbore"), "head_diameter"),
        (dict(kind="plain", through_all=True), "diameter"),
        (dict(size="M3", depth=2, head="counterbore"), "only 2 mm deep"),
    ]
    for args, msg in cases:
        res = run.raw("hole", object=obj, face=top, positions=[[30, 20, 8]], **args)
        assert res.is_error and msg in res.text, res.text
    cyl = run("get_topology", object=obj, kind="faces", type_filter="Plane", aligned="-z")["elements"][0]["name"]
    res = run.raw("hole", object=obj, face="Face99", positions=[[30, 20, 8]], size="M3", through_all=True)
    assert res.is_error and "has no Face99" in res.text
    out = run("hole", object=obj, face=cyl, positions=[[30, 20, 0]], size="M3", depth=3)
    assert out["axis"] == [0, 0, 1]


def _states(doc):
    return {o.Name: list(o.State) for o in doc.Objects if "Touched" in o.State or "Invalid" in o.State}


def test_sketch_on_body_face_attaches_to_tip_without_cycle(run, doc):
    # "Body.Face6": the Body's shape is its Tip's, but the Body also contains the new sketch, so
    # attaching to the Body itself made a dependency cycle while the tool reported success
    body = run("create_body")["created"]["name"]
    sk = run("create_sketch", body=body, geometry=[{"type": "rectangle", "center": [0, 0], "centered": True,
                                                    "width": 40, "height": 40}],
             constraints=[{"type": "DistanceX", "args": [0, 1, 0, 2, 40]}])
    pad = run("extrude", profile=sk["created"], length=10)["created"]["name"]
    top = run("get_topology", object=body, kind="faces", at="max_z")["elements"][0]["name"]
    hole = run("create_sketch", attach_object=body, attach_face=top,
               geometry=[{"type": "circle", "center": [0, 0], "radius": 5}])
    assert hole["body"] == body and hole["normal"] == [0, 0, 1]
    assert hole["attached_to"] == [{"object": pad, "elements": [top]}]
    hsk = doc.getObject(hole["created"])
    assert doc.getObject(body) not in hsk.OutListRecursive
    assert hsk not in hsk.OutListRecursive
    # editing an earlier dimension still recomputes the whole chain cleanly
    run("edit_sketch", sketch=sk["created"], set_values=[{"constraint": sk["constraints_added"][0], "value": 50}])
    doc.recompute()
    assert _states(doc) == {}
    assert doc.getObject(pad).Shape.Volume == approx(50 * 40 * 10)
    pocket = run("pocket", profile=hole["created"], depth=4)
    assert pocket["created"]["volume"] == approx(50 * 40 * 10 - PI * 25 * 4)


def test_sketch_attach_refuses_dependency_cycle(run, doc):
    body = run("create_body")["created"]["name"]
    sk = run("create_sketch", body=body, geometry=[{"type": "rectangle", "corner": [0, 0], "width": 20, "height": 20}])
    run("extrude", profile=sk["created"], length=10)
    mirror = doc.addObject("Part::Mirroring", "Mirror")  # depends on the Body
    mirror.Source = doc.getObject(body)
    mirror.Normal = (1, 0, 0)
    doc.recompute()
    top = run("get_topology", object="Mirror", kind="faces", at="max_z")["elements"][0]["name"]
    n_before = len(doc.Objects)
    res = run.raw("create_sketch", body=body, attach_object="Mirror", attach_face=top,
                  geometry=[{"type": "circle", "center": [0, 0], "radius": 2}])
    assert res.is_error and "circular dependency" in res.text
    assert len(doc.Objects) == n_before
    # an empty Body has no Tip to attach to
    empty = run("create_body")["created"]["name"]
    res = run.raw("create_sketch", attach_object=empty, attach_face="Face1",
                  geometry=[{"type": "circle", "center": [0, 0], "radius": 2}])
    assert res.is_error and "no solid feature" in res.text


@pytest.mark.parametrize("kind,extra,holes", [
    ("linear", dict(direction="x", spacing=10, count=5), 5),
    ("polar", dict(axis="z", count=4), 4),
    ("mirror", dict(plane="YZ"), 2),
])
def test_partdesign_pattern_becomes_body_tip(run, doc, tmp_path, App, kind, extra, holes):
    """The pattern must be the Body's Tip, so the Body and exports match what the tool reports."""
    body = run("create_body", label="Plate")["created"]["name"]
    sk = run("create_sketch", body=body, plane="XY",
             geometry=[{"type": "rectangle", "center": [0, 0], "centered": True, "width": 80, "height": 80}])
    run("extrude", profile=sk["created"], length=5)
    hole = run("create_sketch", body=body, plane="XY", geometry=[{"type": "circle", "center": [-20, 20], "radius": 3}])
    pocket = run("pocket", profile=hole["created"], through_all=True, symmetric=True)["created"]["name"]
    pat = run("pattern", object=pocket, kind=kind, **extra)["created"]
    expected = 6400 * 5 - holes * PI * 9 * 5
    assert pat["volume"] == approx(expected)
    b = doc.getObject(body)
    assert b.Tip.Name == pat["name"]
    assert b.Shape.Volume == approx(expected)
    assert run("measure", a=body)["volume"] == approx(expected)
    step = str(tmp_path / "plate.step")
    run("export_file", path=step)
    other = App.newDocument("PatternImport")
    App.setActiveDocument(other.Name)
    try:
        run("import_file", path=step)
        solids = [o for o in other.Objects if hasattr(o, "Shape") and o.Shape.Solids]
        assert solids and solids[0].Shape.Volume == approx(expected)
    finally:
        App.closeDocument(other.Name)


def test_constraint_argument_counts(run, doc):
    """A wrong argument count must be a readable error: Sketcher.Constraint would end the process."""
    import FreeCAD
    import Part
    import Sketcher

    from openfillet.tools.sketch_tools import CONSTRAINT_FORMS, CONSTRAINT_TYPES

    assert set(CONSTRAINT_FORMS) == set(CONSTRAINT_TYPES)
    sk = doc.addObject("Sketcher::SketchObject", "Forms")
    v = FreeCAD.Vector
    sk.addGeometry([Part.LineSegment(v(0, 0, 0), v(10, 1, 0)), Part.LineSegment(v(0, 5, 0), v(10, 9, 0))], False)
    for kind, forms in CONSTRAINT_FORMS.items():
        for form in forms:  # each accepted form can be constructed
            dimensional = form.endswith(("value]", "degrees]"))
            ints = [0, 1, 1, 1, -1, 1][:form.count(",") + (0 if dimensional else 1)]
            assert Sketcher.Constraint(kind, *(ints + ([5.0] if dimensional else []))).Type == kind
        longest = max(form.count(",") + 1 for form in forms)
        r = run.raw("edit_sketch", sketch=sk.Name, add_constraints=[{"type": kind, "args": [0] * (longest + 1)}])
        assert r.is_error and kind in r.text and "use [" in r.text


def test_rectangle_lines_are_as_described(run, doc):
    """create_sketch's description names a rectangle's lines and how to dimension them."""
    sk = run("create_sketch", body="none", geometry=[{"type": "rectangle", "corner": [0, 0], "width": 20, "height": 10}],
             constraints=[{"type": "DistanceX", "args": [0, 30]}, {"type": "DistanceY", "args": [1, 15]}])
    assert sk["added"][0]["geometry_indices"] == [0, 1, 2, 3]
    lines = doc.getObject(sk["created"]).Geometry
    ends = [(g.StartPoint, g.EndPoint) for g in lines]
    x0, y0 = ends[0][0].x, ends[0][0].y
    corners = [(round(a.x - x0, 6), round(a.y - y0, 6)) for a, _ in ends]
    assert corners == [(0, 0), (30, 0), (30, 15), (0, 15)]  # bottom, right, top, left
