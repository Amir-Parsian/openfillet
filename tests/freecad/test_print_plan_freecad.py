"""``plan_print`` on real FreeCAD parts: the orientation it picks, the design changes it names, and that
its settings go straight into ``slice_for_print``. The rules themselves are tested without FreeCAD in
``tests/test_print_plan.py``."""

import pytest


def part(doc, name, shape):
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    doc.recompute()
    return obj


def kinds(res):
    return [c["kind"] for c in res["design_changes"]]


def face(run, obj, name):
    top = run("get_topology", object=obj, kind="faces", limit=100)
    return [f for f in top["elements"] if f["name"] == name][0]


@pytest.fixture
def V(App):
    return App.Vector


@pytest.fixture
def Part():
    import Part

    return Part


@pytest.fixture
def root(run, tmp_path):
    run.ctx.file_root = str(tmp_path)
    return tmp_path


@pytest.fixture
def tee(doc, Part, V):
    """A 10 × 10 stem 20 high under a 40 × 40 cap: as modelled the cap hangs over the bed."""
    shape = Part.makeBox(10, 10, 20, V(15, 15, 0)).fuse(Part.makeBox(40, 40, 5, V(0, 0, 20))).removeSplitter()
    return part(doc, "Tee", shape)


def test_a_part_is_turned_to_print_without_support_and_sliced_as_planned(run, doc, tee, root):
    before = tee.Shape.Volume, tee.Placement.Rotation.Angle, len(doc.Objects)
    res = run("plan_print", object="Tee")
    assert res["object"] == "Tee" and res["verdict"] == "pass" and res["process"] == "FDM"
    o = res["orientation"]
    assert o["build_direction"] == "-Z" and o["changed"] and o["rotation"] == {"axis": [1.0, 0.0, 0.0], "angle": 180.0}
    assert o["why"][0] == "no support instead of about 30000 mm³"
    assert res["settings"]["supports"] == "none" and res["settings"]["layer_height_range"] == [0.1, 0.3]
    est = res["estimate"]
    assert est["saving"]["filament_percent"] > 30 and est["saving"]["time_percent"] > 15
    assert est["as_modelled"]["support_g"] > 4 and est["planned"]["support_g"] == 0
    assert res["design_changes"] == [] and res["problems"] == []
    # planning changes nothing
    assert (tee.Shape.Volume, tee.Placement.Rotation.Angle, len(doc.Objects)) == before
    # the plan's settings are slice_for_print's arguments
    args = res["slice_arguments"]
    assert args == {"objects": ["Tee"], "material": "PLA", "layer_height": 0.2, "infill": 15, "walls": 2,
                    "supports": "none", "brim": 0.0, "orientation": "-Z"}
    sliced = run("slice_for_print", slicer="none", **args)
    assert sliced["estimate"]["rough"] and sliced["orientation"] == {"Tee": "-Z up"}
    assert sliced["estimate"]["filament_g"] == pytest.approx(est["planned"]["filament_g"], rel=0.1)
    assert sliced["estimate"]["print_time_s"] == pytest.approx(est["planned"]["print_time_s"], rel=0.1)


def test_kept_as_modelled_the_overhang_is_a_design_change(run, tee):
    res = run("plan_print", object="Tee", build_direction="+Z", material="PETG")
    assert res["verdict"] == "warn" and res["orientation"]["changed"] is False
    assert res["settings"]["supports"] == "build_plate" and res["settings"]["brim"] == 5.0  # a 10 × 10 foot
    (c,) = res["design_changes"]
    assert c["kind"] == "ceiling" and c["priority"] == "high" and c["tool"] == "chamfer"
    assert c["message"].endswith("hangs level over 1500 mm² with nothing under it")
    f = face(run, "Tee", c["faces"][0])
    assert f["center"][2] == pytest.approx(20) and f["normal"] == pytest.approx([0, 0, -1])
    assert c["saves"]["filament_g"] == pytest.approx(res["estimate"]["planned"]["support_g"], abs=0.2)
    assert res["estimate"]["after_design_changes"]["filament_g"] < res["estimate"]["planned"]["filament_g"] - 4
    assert res["material"]["material"] == "PETG" and "assumed" not in res["material"]
    assert res["slice_arguments"]["orientation"] == "as_modelled"


def test_a_fillet_on_the_bed_and_the_chamfer_that_replaces_it(run, doc, Part):
    block = Part.makeBox(40, 30, 15)
    bottom = [e for e in block.Edges if all(abs(v.Z) < 1e-6 for v in e.Vertexes)]
    part(doc, "Filleted", block.makeFillet(3, bottom))
    part(doc, "Chamfered", block.makeChamfer(3, bottom))
    res = run("plan_print", object="Filleted", build_direction="+Z")
    (c,) = res["design_changes"]
    assert c["kind"] == "bed_fillet" and len(c["faces"]) == 4 and c["tool"] == "chamfer"
    assert c["message"].startswith("The bottom edge is a fillet of R3 mm where it meets the bed")
    assert res["settings"]["supports"] == "none" and res["orientation"]["bed_contact_area"] == pytest.approx(34 * 24)
    assert all(face(run, "Filleted", f)["type"] == "Cylinder" for f in c["faces"])
    # left to choose, the plan turns the fillets to the top
    auto = run("plan_print", object="Filleted")
    assert auto["orientation"]["build_direction"] == "-Z" and auto["design_changes"] == []
    assert "more of it lies on the bed" in auto["orientation"]["why"]
    # the chamfered one prints as it is: a face at 45° is within the limit, not over it
    res = run("plan_print", object="Chamfered", build_direction="+Z")
    assert res["design_changes"] == [] and res["verdict"] == "pass"
    check = run("check_printability", object="Chamfered")
    assert check["verdict"] == "pass" and check["orientation"]["support_volume"] == 0


def test_horizontal_holes(run, doc, Part, V):
    part(doc, "Small", Part.makeBox(30, 20, 20).cut(Part.makeCylinder(3, 20, V(15, 0, 10), V(0, 1, 0))))
    part(doc, "Large", Part.makeBox(40, 20, 30).cut(Part.makeCylinder(8, 20, V(20, 0, 15), V(0, 1, 0))))
    part(doc, "Arch", Part.makeBox(60, 20, 30).cut(Part.makeCylinder(20, 20, V(30, 0, 0), V(0, 1, 0))))
    small = run("plan_print", object="Small")
    assert small["verdict"] == "pass" and small["orientation"]["changed"] is False  # a ⌀6 hole prints as it is
    assert small["design_changes"] == [] and small["settings"]["supports"] == "none"
    assert any(t.startswith("1 horizontal hole") for t in small["tips"])
    large = run("plan_print", object="Large", build_direction="+Z")
    (c,) = large["design_changes"]
    assert c["kind"] == "horizontal_hole" and c["message"].startswith("Horizontal hole ⌀16 mm")
    assert "teardrop" in c["change"] and "11.31 mm above the hole's axis" in c["change"] and c["tool"] == "pocket"
    assert face(run, "Large", c["faces"][0])["type"] == "Cylinder" and c["saves"]["filament_g"] > 0
    assert large["settings"]["supports"] == "auto"  # the support stands in the hole, on the part
    # left to choose, the hole's axis is stood upright
    auto = run("plan_print", object="Large")
    assert auto["orientation"]["build_direction"] in ("+Y", "-Y") and auto["design_changes"] == []
    assert any(t.startswith("1 vertical hole") for t in auto["tips"])
    arch = run("plan_print", object="Arch", build_direction="+Z")
    (c,) = arch["design_changes"]
    assert c["message"].startswith("Arch of radius 20 mm") and "pointed arch" in c["change"]
    assert arch["settings"]["supports"] == "build_plate"


def test_thin_pins_and_parts_with_no_flat_face(run, doc, Part, V):
    part(doc, "Pin", Part.makeBox(40, 40, 5).fuse(Part.makeCylinder(1.5, 12, V(20, 20, 5))))
    res = run("plan_print", object="Pin")
    (c,) = res["design_changes"]
    assert c["kind"] == "standing_pin" and "⌀3 × 12 mm" in c["message"] and c["tool"] == "fillet"
    assert face(run, "Pin", c["faces"][0])["type"] == "Cylinder"
    strong = run("plan_print", object="Pin", goal="strong")
    assert strong["orientation"]["build_direction"][1] != "Z" and "standing_pin" not in kinds(strong)
    assert strong["settings"]["walls"] == 4 and strong["slice_arguments"]["walls"] == 4

    part(doc, "Rod", Part.makeCylinder(5, 60))
    rod = run("plan_print", object="Rod")
    assert rod["orientation"]["build_direction"] == "+Z" and rod["settings"]["brim"] == 5.0  # tall on a small foot
    assert any("weakest along its length" in t for t in rod["tips"])
    lying = run("plan_print", object="Rod", build_direction="+X")
    assert lying["orientation"]["bed_contact_area"] == 0  # it touches the bed along a line
    assert kinds(lying) == ["curved_underside", "no_flat_base"] and lying["settings"]["supports"] == "build_plate"
    assert lying["settings"]["brim"] == 5.0
    # fast or strong, a rod is not laid on its round side
    assert run("plan_print", object="Rod", goal="fast")["orientation"]["build_direction"] == "+Z"

    part(doc, "Ball", Part.makeSphere(15))
    ball = run("plan_print", object="Ball")
    assert ball["orientation"]["build_direction"] == "+Z" and ball["orientation"]["changed"] is False
    assert kinds(ball) == ["no_flat_base"] and ball["settings"]["supports"] == "build_plate"
    resin = run("plan_print", object="Ball", process="SLA")
    assert "slice_arguments" not in resin and resin["estimate"]["resin_ml"] == pytest.approx(14.1, abs=0.1)
    (c,) = resin["design_changes"]
    assert c["kind"] == "hollow" and c["tool"] == "shell" and c["saves"]["resin_ml"] > 5


def test_warping_materials_name_the_corners_to_round(run, doc, Part):
    part(doc, "Tray", Part.makeBox(150, 100, 10))
    res = run("plan_print", object="Tray", material="ABS", printer="Prusa MK4")
    assert res["printer"].startswith("Prusa MK4") and res["settings"]["warping_risk"] == "high"
    assert res["settings"]["brim"] == 8.0 and res["slice_arguments"]["brim"] == 8.0
    assert res["slice_arguments"]["printer"] == "Prusa MK4" and res["slice_arguments"]["material"] == "ABS"
    (c,) = res["design_changes"]
    assert c["kind"] == "sharp_corner" and len(c["edges"]) == 4 and c["tool"] == "fillet"
    top = run("get_topology", object="Tray", kind="edges", limit=50)
    for e in top["elements"]:
        if e["name"] in c["edges"]:
            assert e["length"] == pytest.approx(10)  # the four upright edges
    # with the corners rounded there is nothing left to change
    box = doc.getObject("Tray").Shape
    upright = [e for e in box.Edges if abs(e.Vertexes[0].Z - e.Vertexes[1].Z) > 1]
    part(doc, "Rounded", box.makeFillet(5, upright))
    rounded = run("plan_print", object="Rounded", material="ABS")
    assert rounded["design_changes"] == [] and rounded["settings"]["brim"] == 8.0


def test_printers_and_what_is_refused(run, doc, Part, tee):
    part(doc, "Rail", Part.makeBox(20, 20, 240))  # taller than a MK4 (220 mm), fits lying down
    res = run("plan_print", object="Rail", printer="Prusa MK4")
    assert res["orientation"]["fits"] and res["orientation"]["height"] == pytest.approx(20)
    assert "it fits the build volume" in res["orientation"]["why"]
    part(doc, "Huge", Part.makeBox(300, 300, 300))
    res = run("plan_print", object="Huge", build_volume=[220, 220, 250])
    assert res["verdict"] == "fail" and kinds(res)[0] == "split" and res["summary"].startswith("Not printable yet")
    res = run("plan_print", object="Tee", nozzle_diameter=0.6, goal="fast")
    assert res["settings"]["layer_height"] == 0.42 and res["slice_arguments"]["nozzle"] == 0.6
    assert res["settings"]["layer_height_range"] == [0.15, 0.45]
    bad = run.raw("plan_print", object="Tee", printer="Makerbot Replicator")
    assert bad.is_error and "Prusa MK4" in bad.text
    bad = run.raw("plan_print", object="Tee", material="unobtainium")
    assert bad.is_error and "PETG" in bad.text
    bad = run.raw("plan_print", object="Nothing")
    assert bad.is_error
    group = doc.addObject("App::Part", "Assembly")
    group.addObject(doc.getObject("Rail"))
    doc.recompute()
    bad = run.raw("plan_print", object="Assembly")
    assert bad.is_error and "one at a time" in bad.text


def test_meshes(run, doc, Part, V):
    import MeshPart

    shape = Part.makeBox(10, 10, 20, V(15, 15, 0)).fuse(Part.makeBox(40, 40, 5, V(0, 0, 20)))
    m = doc.addObject("Mesh::Feature", "TeeMesh")
    m.Mesh = MeshPart.meshFromShape(Shape=shape, LinearDeflection=0.1)
    doc.recompute()
    res = run("plan_print", object="TeeMesh", build_direction="+Z")
    (c,) = res["design_changes"]
    assert c["kind"] == "support" and "faces" not in c and "mesh_to_solid" in c["change"]
    assert c["saves"]["filament_g"] > 4 and res["settings"]["supports"] == "build_plate"
    auto = run("plan_print", object="TeeMesh")
    assert auto["orientation"]["build_direction"] == "-Z" and auto["design_changes"] == []
    assert auto["estimate"]["saving"]["filament_percent"] > 30


def test_the_guidelines_and_the_lean_tool_set(run):
    g = run("print_guidelines", material="ASA", topics=["warping", "material"])
    assert g["material"]["enclosure"] is True and list(g["rules"]) == ["warping", "material"]
    from openfillet.agent import toolsets

    # with the full tool set the printing tools are loaded on request; the check is always there
    specs = run.reg.specs(gui_available=False)
    names = {s.name for s in toolsets.lean_specs(specs, set(), toolsets.ON_REQUEST)}
    assert "plan_print" not in names and "print_guidelines" not in names and "check_printability" in names
    loaded = {s.name for s in toolsets.lean_specs(specs, {"printing"}, toolsets.ON_REQUEST)}
    assert {"plan_print", "print_guidelines", "slice_for_print"} <= loaded
