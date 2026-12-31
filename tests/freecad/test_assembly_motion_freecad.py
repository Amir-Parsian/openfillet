"""Joint limits, edit_joint, screw and belt joints, motion studies and exploded views against a real
FreeCAD (Assembly workbench, 1.0+)."""

import math

import pytest

from test_assembly_freecad import bb_list, bbox, close, feature, has_solver, is_top_face, local_element, top_circle, topo


@pytest.fixture
def solver(App, doc):
    if not has_solver(App):
        pytest.skip("this FreeCAD has no Assembly workbench")


def turn_angle(pl):
    """Signed rotation of a placement about +Z (degrees)."""
    import FreeCAD

    x = pl.Rotation.multVec(FreeCAD.Vector(1, 0, 0))
    return math.degrees(math.atan2(x.y, x.x))


# ----------------------------------------------------------------------
# an arm that swings about a post (revolute joint on the parts' origins, axis +Z) towards a stop
# ----------------------------------------------------------------------

@pytest.fixture
def arm(App, doc, run, solver):
    """Post (grounded, r 5 at the origin), Stop (grounded block x 5..15, y 20..30) and Arm (x 6..50,
    y -3..3) on a revolute joint about the Z axis through the origin. Turning the arm towards +Y, its
    leading side first touches the stop's corner (15, 20) at 53.13 - asin(3/25) = 46.24 degrees."""
    import Part

    feature(doc, "Post", Part.makeCylinder(5, 20))
    feature(doc, "Stop", Part.makeBox(10, 10, 20, App.Vector(5, 20, 0)))
    feature(doc, "Arm", Part.makeBox(44, 6, 5, App.Vector(6, -3, 5)))
    doc.recompute()
    run("create_assembly", label="Swing")
    post = run("add_part", source="Post")["added"]["name"]
    stop = run("add_part", source="Stop", grounded=True)["added"]["name"]
    arm = run("add_part", source="Arm")["added"]["name"]
    hinge = run("add_joint", type="revolute", a=post, b=arm, label="Hinge")
    assert hinge["position"] == {"angle": pytest.approx(0, abs=1e-6)}
    return {"post": post, "stop": stop, "arm": arm, "joint": hinge["joint"]}


def first_contact_angle():
    return math.degrees(math.atan2(20, 15)) - math.degrees(math.asin(3 / 25.0))


def test_motion_study_finds_the_first_collision(App, doc, run, arm):
    part = doc.getObject(arm["arm"])
    before = App.Placement(part.Placement)
    joint = doc.getObject(arm["joint"])
    out = run("motion_study", joint="Hinge", start=0, end=90, steps=9)
    assert out["moves"] == "angle" and out["unit"] == "deg" and out["range"] == [0, 90]
    assert [s["angle"] for s in out["steps"]] == [10.0 * i for i in range(10)]
    assert out["moving_parts"] == [{"part": arm["arm"], "label": part.Label}]
    hit = out["first_collision"]
    assert first_contact_angle() == pytest.approx(46.24, abs=0.01)
    assert hit["step"] == 5 and hit["angle"] == 50  # 40 degrees is clear, 50 is not
    assert {tuple(sorted(p["parts"])) for p in hit["pairs"]} == {tuple(sorted([part.Label, "Stop_1"]))}
    assert all("collisions" not in s for s in out["steps"][:5]) and out["collision_free"] is False
    # each step reports where the arm is: turned by the step's angle about Z
    for s in out["steps"]:
        pl = s["placements"][0]
        assert pl["part"] == arm["arm"]
        signed = pl["rotation_angle_deg"] * (1 if pl["rotation_axis"][2] >= 0 else -1)
        assert signed == pytest.approx(s["angle"], abs=1e-3) or (s["angle"] == 0 and abs(signed) < 1e-3)
    # the arm is 1 mm from the post all the way round
    assert out["steps"][0]["min_clearance"] == pytest.approx(1.0, abs=1e-3)
    # everything is back as it was
    assert out["restored"] is True and part.Placement.isSame(before, 1e-9)
    assert joint.JointType == "Revolute" and joint.Label == "Hinge" and joint.Detach1 is False


def test_motion_study_against_chosen_parts_and_relative_range(App, doc, run, arm):
    out = run("motion_study", joint=arm["joint"], start=0, end=40, steps=4, objects=["Stop_1"])
    assert out["first_collision"] is None and out["collision_free"] is True
    # at 40 degrees the stop's corner (15, 20) is 2.68 mm from the arm's side
    a = math.radians(40)
    expected = (-15 * math.sin(a) + 20 * math.cos(a)) - 3
    assert out["steps"][-1]["min_clearance"] == pytest.approx(expected, abs=0.01)
    assert out["steps"][-1]["closest"] == [doc.getObject(arm["arm"]).Label, "Stop_1"]
    assert out["min_clearance"]["step"] == 4
    rel = run("motion_study", joint="Hinge", end=-30, relative=True, steps=3)
    assert rel["range"] == [0, -30] and rel["first_collision"] is None


def test_limits_set_the_default_range(App, doc, run, arm):
    out = run("edit_joint", joint="Hinge", min_angle=-5, max_angle=40)
    assert out["limits"] == {"min_angle": -5, "max_angle": 40} and "limit_warning" not in out
    assert out["position"]["angle"] == pytest.approx(0, abs=1e-3)  # the limits did not move the arm
    joint = doc.getObject(arm["joint"])
    assert joint.EnableAngleMin and joint.EnableAngleMax and float(getattr(joint.AngleMax, "Value", joint.AngleMax)) == 40
    study = run("motion_study", joint="Hinge", steps=9)
    assert study["range"] == [-5, 40] and study["first_collision"] is None and study["limits"]["max_angle"] == 40
    wide = run("motion_study", joint="Hinge", end=60, steps=6)  # from the lower limit, -5
    assert wide["beyond_limits"] == "steps 5-6 are outside the joint's limits"
    bad = run.raw("edit_joint", joint="Hinge", min_length=1)
    assert bad.is_error and "min_length does not apply" in bad.text
    run("edit_joint", joint="Hinge", clear_limits=True)
    assert not joint.EnableAngleMin and not joint.EnableAngleMax
    from openfillet.agent.context import document_context

    run("edit_joint", joint="Hinge", max_angle=75)
    assert "limits angle ..75 deg" in document_context(run.ctx)


def test_motion_study_frames_and_gif(App, doc, run, arm, tmp_path):
    from openfillet.llm.types import ImageBlock

    path = str(tmp_path / "swing.gif")
    res = run.raw("motion_study", joint="Hinge", start=0, end=90, steps=9, frames=4, path=path)
    assert not res.is_error, res.text
    images = [b for b in res.content if isinstance(b, ImageBlock)]
    assert len(images) == 1 and images[0].media_type == "image/png"
    import json

    out = json.loads(res.content[0].text)
    assert out["frames"]["steps"] == [0, 3, 5, 9]  # step 5, the first collision, is one of them
    data = open(path, "rb").read()
    assert data[:6] == b"GIF89a" and data.count(b"\x21\xf9\x04") == 4
    assert out["restored"] is True
    assert run.raw("motion_study", joint="Hinge", end=10, path=path).is_error  # no silent overwrite


def test_motion_study_refuses_other_joints(App, doc, run, solver):
    import Part

    feature(doc, "A", Part.makeBox(10, 10, 10))
    feature(doc, "B", Part.makeBox(10, 10, 10, App.Vector(20, 0, 0)))
    doc.recompute()
    run("create_assembly")
    a = run("add_part", source="A")["added"]["name"]
    b = run("add_part", source="B")["added"]["name"]
    fixed = run("add_joint", type="fixed", a=a + ":Face6", b=b + ":Face5")
    res = run.raw("motion_study", joint=fixed["joint"], end=10)
    assert res.is_error and "revolute, slider and cylindrical" in res.text


# ----------------------------------------------------------------------
# a carriage on a slider, moving up into a ceiling
# ----------------------------------------------------------------------

@pytest.fixture
def carriage(App, doc, run, solver):
    import Part

    feature(doc, "Rail", Part.makeBox(100, 10, 10, App.Vector(-50, -5, -10)))
    feature(doc, "Ceiling", Part.makeBox(10, 10, 5, App.Vector(-5, -5, 25)))
    feature(doc, "Carriage", Part.makeBox(10, 10, 10, App.Vector(-5, -5, 0)))
    doc.recompute()
    run("create_assembly", label="Lift")
    rail = run("add_part", source="Rail")["added"]["name"]
    run("add_part", source="Ceiling", grounded=True)
    car = run("add_part", source="Carriage")["added"]["name"]
    slide = run("add_joint", type="slider", a=rail, b=car, label="Slide", min_length=-1, max_length=30)
    assert slide["limits"] == {"min_length": -1, "max_length": 30}
    assert slide["position"] == {"length": pytest.approx(0, abs=1e-6)} and slide["remaining_dof"] == 1
    return {"rail": rail, "car": car, "joint": slide["joint"]}


def test_slider_motion_study(App, doc, run, carriage):
    part = doc.getObject(carriage["car"])
    before = App.Placement(part.Placement)
    out = run("motion_study", joint="Slide", start=0, end=30, steps=3)
    assert out["moves"] == "length" and out["range"] == [0, 30] and out["limits"]["max_length"] == 30
    zs = [s["placements"][0]["position"][2] for s in out["steps"]]
    assert zs == pytest.approx([0, 10, 20, 30], abs=1e-4)
    # the carriage (z 0..10) reaches the ceiling (z 25..30) after 15 mm
    assert out["first_collision"]["step"] == 2 and out["steps"][1]["min_clearance"] == pytest.approx(5, abs=1e-3)
    assert part.Placement.isSame(before, 1e-9) and out["restored"] is True


def test_edit_slider_limits_and_suppress(App, doc, run, carriage):
    out = run("edit_joint", joint="Slide", max_length=12)
    assert out["limits"] == {"min_length": -1, "max_length": 12}
    bad = run.raw("edit_joint", joint="Slide", min_length=20)
    assert bad.is_error and "larger than max_length" in bad.text
    off = run("edit_joint", joint="Slide", suppressed=True)
    assert off["suppressed"] is True and "suppressed" in off["changed"]
    res = run.raw("motion_study", joint="Slide", end=5)
    assert res.is_error and "suppressed" in res.text
    on = run("edit_joint", joint="Slide", suppressed=False)
    assert "suppressed" not in on and on["remaining_dof"] == 1


# ----------------------------------------------------------------------
# editing a joint in place
# ----------------------------------------------------------------------

@pytest.fixture
def stacked(App, doc, run, solver):
    import Part

    feature(doc, "Base", Part.makeBox(10, 10, 10))
    feature(doc, "Block", Part.makeBox(10, 10, 10), App.Placement(App.Vector(30, 0, 0), App.Rotation()))
    doc.recompute()
    run("create_assembly")
    base = run("add_part", source="Base")["added"]["name"]
    block = run("add_part", source="Block")["added"]["name"]
    out = run("add_joint", type="fixed", a=base + ":Face6", b=block + ":Face5", orientation="opposed", offset=2,
              label="Seat")
    assert close(bb_list(bbox(doc.getObject(block))), [0, 0, 12, 10, 10, 22])
    return {"base": base, "block": block, "joint": out["joint"]}


def test_edit_joint_offset_angle_and_references(App, doc, run, stacked):
    block = doc.getObject(stacked["block"])
    n = len(doc.Objects)
    out = run("edit_joint", joint="Seat", offset=5)
    assert out["changed"] == ["offset"] and [m["part"] for m in out["moved"]] == [stacked["block"]]
    assert close(bb_list(bbox(block)), [0, 0, 15, 10, 10, 25])
    out = run("edit_joint", joint="Seat", angle=90)  # the offset stays
    assert close(bb_list(bbox(block)), [0, 0, 15, 10, 10, 25])
    assert math.degrees(block.Placement.Rotation.Angle) == pytest.approx(90)
    # new references: flush top faces
    out = run("edit_joint", joint="Seat", a=stacked["base"] + ":Face6", b=stacked["block"] + ":Face6",
              orientation="aligned", offset=0, angle=0)
    assert out["orientation"] == "aligned" and out["b"] == stacked["block"] + ":Face6"
    assert close(bb_list(bbox(block)), [0, 0, 0, 10, 10, 10])
    assert len(doc.Objects) == n  # edited in place, nothing added
    assert run("edit_joint", joint="Seat", label="Flush")["label"] == "Flush"
    nothing = run.raw("edit_joint", joint="Flush")
    assert nothing.is_error and "nothing to change" in nothing.text
    half = run.raw("edit_joint", joint="Flush", a=stacked["base"])
    assert half.is_error and "pass both 'a' and 'b'" in half.text


def test_edit_joint_type_and_rollback(App, doc, run, stacked):
    block = doc.getObject(stacked["block"])
    joint = doc.getObject(stacked["joint"])
    out = run("edit_joint", joint="Seat", type="revolute")
    assert out["type"] == "revolute" and joint.JointType == "Revolute" and out["remaining_dof"] == 1
    assert set(out["position"]) == {"angle"}
    run("edit_joint", joint="Seat", type="fixed")
    run("add_joint", type="grounded", a=stacked["block"])  # now both parts are fixed in place
    before = App.Placement(block.Placement)
    offset = App.Placement(joint.Offset1), App.Placement(joint.Offset2)
    res = run.raw("edit_joint", joint="Seat", offset=7)
    assert res.is_error and "not changed" in res.text
    assert block.Placement.isSame(before, 1e-9)
    assert joint.Offset1.isSame(offset[0], 1e-9) and joint.Offset2.isSame(offset[1], 1e-9)
    notjoint = run.raw("edit_joint", joint=stacked["block"], offset=1)
    assert notjoint.is_error and "is not a joint" in notjoint.text


# ----------------------------------------------------------------------
# screw and belt joints
# ----------------------------------------------------------------------

def test_screw_joint_moves_the_nut_by_the_lead(App, doc, run, solver):
    import Part

    feature(doc, "Frame", Part.makeBox(40, 40, 5, App.Vector(-20, -20, -5)))
    feature(doc, "Screw", Part.makeCylinder(4, 60))
    feature(doc, "Nut", Part.makeBox(30, 16, 8, App.Vector(-15, -8, 20)).cut(Part.makeCylinder(4, 60)))
    doc.recompute()
    run("create_assembly", label="Drive")
    frame = run("add_part", source="Frame")["added"]["name"]
    screw = run("add_part", source="Screw")["added"]["name"]
    nut = run("add_part", source="Nut")["added"]["name"]
    run("add_joint", type="revolute", a=frame, b=screw, label="Spin")
    lonely = run.raw("add_joint", type="screw", a=screw, b=nut, pitch=2)
    assert lonely.is_error and "slider joint" in lonely.text
    run("add_joint", type="slider", a=frame, b=nut, label="Guide")
    out = run("add_joint", type="screw", a=screw, b=nut, pitch=2, label="Lead")
    assert out["type"] == "screw"
    assert float(getattr(doc.getObject(out["joint"]).Distance, "Value", doc.getObject(out["joint"]).Distance)) == 2
    study = run("motion_study", joint="Spin", end=180, relative=True, steps=6, objects=[frame])
    zs = [s["placements"] for s in study["steps"]]
    nut_z = [next(p["position"][2] for p in pls if p["part"] == nut) for pls in zs]
    assert abs(nut_z[-1] - nut_z[0]) == pytest.approx(1.0, abs=0.02)  # half a turn of a 2 mm lead
    assert study["restored"] is True


def pulleys(App, doc, run, kind):
    """A plate with a motor pulley (r 10) on a revolute about Z through the origin and an output pulley
    (r 20) on a revolute about the axis of a hole in the plate at (80, 0), coupled by a belt or gears."""
    import Part

    feature(doc, "Plate", Part.makeBox(120, 40, 5, App.Vector(-20, -20, -5)).cut(
        Part.makeCylinder(2, 5, App.Vector(80, 0, -5))))
    feature(doc, "Small", Part.makeCylinder(10, 8))
    feature(doc, "Large", Part.makeCylinder(20, 8), App.Placement(App.Vector(80, 0, 0), App.Rotation()))
    doc.recompute()
    run("create_assembly", label="Drive")
    plate = run("add_part", source="Plate")["added"]["name"]
    small = run("add_part", source="Small")["added"]["name"]
    large = run("add_part", source="Large")["added"]["name"]
    run("add_joint", type="revolute", a=plate, b=small, label="Motor")
    hole = local_element(doc.getObject("Plate"), "Edge", lambda e: type(e.Curve).__name__ == "Circle"
                         and abs(e.Curve.Radius - 2) < 1e-9 and e.BoundBox.ZMin > -1)
    run("add_joint", type="revolute", a="%s:%s" % (plate, hole), b=large, orientation="aligned", label="Output")
    assert close(bb_list(bbox(doc.getObject(large))), [60, -20, 0, 100, 20, 8])
    out = run("add_joint", type=kind, a=small, b=large, radius=10, radius_b=20, label="Coupling")
    assert out["type"] == kind
    assert close(bb_list(bbox(doc.getObject(large))), [60, -20, 0, 100, 20, 8])  # nothing moved
    return small, large


def turned(step, part):
    pl = {p["part"]: p for p in step["placements"]}[part]
    return pl["rotation_angle_deg"] * (1 if pl["rotation_axis"][2] >= 0 else -1), pl["position"]


@pytest.mark.parametrize("kind", ["belt", "gears"])
def test_motion_study_turns_the_coupled_pulley_or_gear(App, doc, run, solver, kind):
    import Part

    from openfillet.tools import assembly_api as api

    if tuple(int(v) for v in App.Version()[:2]) < (1, 1):  # FreeCAD 1.0 has no working gear or belt joints
        feature(doc, "A", Part.makeBox(1, 1, 1))
        feature(doc, "B", Part.makeBox(1, 1, 1, App.Vector(5, 0, 0)))
        doc.recompute()
        run("create_assembly")
        pa = run("add_part", source="A")["added"]["name"]
        pb = run("add_part", source="B")["added"]["name"]
        with pytest.raises(Exception, match="need FreeCAD 1.1"):
            run("add_joint", type=kind, a=pa, b=pb, radius=10, radius_b=20)
        return
    small, large = pulleys(App, doc, run, kind)
    before = App.Placement(doc.getObject(large).Placement)
    study = run("motion_study", joint="Motor", end=90, relative=True, steps=6)
    assert "blocked" not in study, study
    ratio = 0.5 if kind == "belt" else -0.5  # a belt turns both pulleys the same way, gears opposite ways
    assert study["couplings"] == [{"coupling": "Coupling", "type": kind, "turns": doc.getObject(large).Label,
                                   "on": "Output", "ratio": ratio}]
    assert {p["part"] for p in study["moving_parts"]} == {small, large}
    for i, s in enumerate(study["steps"]):
        a_small, _ = turned(s, small)
        a_large, at = turned(s, large)
        assert a_small == pytest.approx(15 * i, abs=0.05) and a_large == pytest.approx(ratio * 15 * i, abs=0.05)
        assert close(at, [80, 0, 0], 1e-4)  # turning about its own axis
    # everything is back, the coupling active again
    assert study["restored"] is True and doc.getObject(large).Placement.isSame(before, 1e-9)
    coupling = doc.getObjectsByLabel("Coupling")[0]
    assert api.is_active(coupling) and api.joint_type(coupling) == kind.capitalize()


def test_a_coupled_part_needs_a_joint_to_turn_on(App, doc, run, solver):
    if tuple(int(v) for v in App.Version()[:2]) < (1, 1):
        pytest.skip("FreeCAD 1.0 has no working belt joints")
    small, large = pulleys(App, doc, run, "belt")
    run("edit_joint", joint="Output", suppressed=True)
    res = run.raw("motion_study", joint="Motor", end=30, relative=True, steps=2)
    assert res.is_error and "no revolute or cylindrical joint" in res.text
    run("edit_joint", joint="Output", suppressed=False)
    res = run.raw("motion_study", joint="Motor", end=30, relative=True, steps=2,
                  also=[{"joint": "Output", "end": 10, "relative": True}])
    assert res.is_error and "drive only one" in res.text


# ----------------------------------------------------------------------
# exploded views
# ----------------------------------------------------------------------

@pytest.fixture
def spindle(App, doc, run, solver):
    """The housing / bearing / shaft assembly of test_assembly_freecad, assembled."""
    import Part

    feature(doc, "Housing", Part.makeBox(60, 60, 20, App.Vector(-30, -30, 0)).cut(Part.makeCylinder(11, 20)))
    feature(doc, "Bearing", Part.makeCylinder(11, 8).cut(Part.makeCylinder(5, 8)),
            App.Placement(App.Vector(100, 0, 0), App.Rotation()))
    feature(doc, "Shaft", Part.makeCylinder(5, 50), App.Placement(App.Vector(0, 100, 0), App.Rotation()))
    doc.recompute()
    asm = run("create_assembly", label="Spindle")["created"]
    h = run("add_part", source="Housing")["added"]["name"]
    b = run("add_part", source="Bearing")["added"]["name"]
    s = run("add_part", source="Shaft")["added"]["name"]
    top = topo(run, h, "faces", aligned="+z", at="max_z")[0]["name"]
    bearing_top = local_element(doc.getObject("Bearing"), "Face", is_top_face)
    run("add_joint", type="fixed", a="%s:%s" % (h, top), b="%s:%s" % (b, bearing_top), orientation="aligned")
    bore_top = [e for e in topo(run, b, "edges", type_filter="Circle", at="max_z") if e["radius"] == 5][0]["name"]
    shaft_top = local_element(doc.getObject("Shaft"), "Edge", top_circle(5))
    run("add_joint", type="revolute", a="%s:%s" % (b, bore_top), b="%s:%s" % (s, shaft_top), orientation="aligned")
    assert close(bb_list(bbox(doc.getObject(b))), [-11, -11, 12, 11, 11, 20])
    assert close(bb_list(bbox(doc.getObject(s))), [-5, -5, -30, 5, 5, 20])
    return {"asm": asm, "housing": h, "bearing": b, "shaft": s}


def placements(doc, names):
    return {n: doc.getObject(n).Placement.toMatrix().A for n in names}


def test_explode_moves_parts_apart_and_collapses_exactly(App, doc, run, spindle):
    names = [spindle["housing"], spindle["bearing"], spindle["shaft"]]
    before = placements(doc, names)
    asm = doc.getObject(spindle["asm"])
    out = run("explode_assembly")
    copy = doc.getObject(out["exploded"])
    assert copy is not None and copy.Visibility and not asm.Visibility
    moves = {m["part"]: m for m in out["moves"]}
    assert moves[spindle["housing"]]["distance"] == 0
    assert moves[spindle["bearing"]]["direction"] == [0, 0, 1] and moves[spindle["bearing"]]["distance"] > 8
    assert moves[spindle["shaft"]]["direction"][2] in (-1, 1)
    assert "still_overlapping" not in out
    # the exploded copy has no collisions, and its parts list is the assembly's
    clash = run("check_interference", objects=[copy.Name])
    assert clash["interferences"] == 0 and clash["contacts"] == 0 and clash["parts"] == 3
    bom = run("bill_of_materials", assembly=spindle["asm"])
    bom_copy = run("bill_of_materials", assembly=copy.Name)
    assert [(r["label"], r["quantity"]) for r in bom_copy["rows"]] == [(r["label"], r["quantity"]) for r in bom["rows"]]
    # the assembly, its parts and joints are untouched
    assert placements(doc, names) == before
    # again with more space: the same copy, further apart
    wider = run("explode_assembly", spacing=3)
    assert wider["exploded"] == copy.Name
    assert {m["part"]: m["distance"] for m in wider["moves"]}[spindle["bearing"]] > moves[spindle["bearing"]]["distance"]
    copy_name = copy.Name
    gone = run("explode_assembly", collapse=True)
    assert gone["removed"] == [copy_name] and doc.getObject(copy_name) is None and asm.Visibility
    assert placements(doc, names) == before
    assert run("explode_assembly", collapse=True)["note"].endswith("was not exploded")


def test_explicit_explode_steps(App, doc, run, spindle):
    out = run("explode_assembly", steps=[{"parts": [spindle["shaft"]], "direction": [0, 0, -2], "distance": 60}])
    moves = {m["part"]: m for m in out["moves"]}
    assert moves[spindle["shaft"]]["distance"] == 60 and moves[spindle["shaft"]]["direction"] == [0, 0, -1]
    assert moves[spindle["bearing"]]["distance"] == 0
    copy = doc.getObject(out["exploded"])
    shaft = [o for o in copy.Group if o.ExplodedPart == spindle["shaft"]][0]
    assert close(bb_list(bbox(shaft)), [-5, -5, -90, 5, 5, -40])
    bad = run.raw("explode_assembly", steps=[{"parts": ["Nope"], "direction": [0, 0, 1], "distance": 5}])
    assert bad.is_error
    run("undo")
    assert doc.getObject(out["exploded"]) is None and doc.getObject(spindle["asm"]).Visibility


def test_exploded_drawing_with_balloons(App, doc, run, spindle):
    out = run("explode_assembly")
    page = run("create_drawing", views=["iso"])  # the visible model is the exploded copy
    assert [(r["label"], r["quantity"]) for r in page["parts_list"]] == [("Housing", "1"), ("Bearing", "1"),
                                                                         ("Shaft", "1")]
    assert [b["item"] for b in page["balloons"]] == ["1", "2", "3"] and "balloons_missing" not in page
    kept = run("explode_assembly", collapse=True)
    assert kept["kept_hidden"] and doc.getObject(out["exploded"]) is not None
    assert not doc.getObject(out["exploded"]).Visibility and doc.getObject(spindle["asm"]).Visibility
    run("undo")  # nothing was removed, and still Undo shows the exploded view again
    assert doc.getObject(out["exploded"]).Visibility and not doc.getObject(spindle["asm"]).Visibility


def test_explode_nested_sub_assembly(App, doc, run, spindle):
    """A sub-assembly is exploded as one part, and the bill of materials still counts its parts."""
    import Part

    feature(doc, "Base", Part.makeBox(100, 100, 10, App.Vector(-50, -50, -40)))
    doc.recompute()
    machine = run("create_assembly", label="Machine")["created"]
    run("add_part", source="Base", assembly=machine)
    run("add_part", source=spindle["asm"], assembly=machine, grounded=False)
    out = run("explode_assembly", assembly=machine)
    assert len(out["moves"]) == 2
    rows = run("bill_of_materials", assembly=out["exploded"])["rows"]
    assert sorted((r["label"], r["quantity"]) for r in rows) == [("Base", 1), ("Bearing", 1), ("Housing", 1),
                                                                 ("Shaft", 1)]


# ----------------------------------------------------------------------
# the parts separated on a board
# ----------------------------------------------------------------------

def overlap(a, b, tol=1e-6):
    """True when two bounding boxes share some of the board (seen from above)."""
    return a.XMin < b.XMax - tol and b.XMin < a.XMax - tol and a.YMin < b.YMax - tol and b.YMin < a.YMax - tol


def test_board_lays_the_parts_flat_and_apart(App, doc, run, spindle):
    from openfillet.scene.tessellate import scene_objects
    from openfillet.tools.io_tools import exportable_objects

    names = [spindle["housing"], spindle["bearing"], spindle["shaft"]]
    before = placements(doc, names)
    asm = doc.getObject(spindle["asm"])
    out = run("explode_assembly", layout="board")
    board = doc.getObject(out["board"])
    assert board is not None and board.Visibility and not asm.Visibility
    assert out["layout"] == "board" and out["count"] == 3 and out["rows"] == 2
    labels = [doc.getObject(n).Label for n in names]
    assert [p["part"] for p in out["parts"]] == labels  # the deepest first
    links = {o.ExplodedPart: o for o in board.Group}
    assert set(links) == set(names)
    boxes = {n: bbox(links[n]) for n in names}
    # every part stands on the board, whose top is where the assembly's lowest point was (z -30)
    assert all(abs(b.ZMin + 30) < 1e-6 for b in boxes.values())
    # the shaft (r 5, 50 long along Z) lies on its side along X; the others stay as they were modelled
    shaft = boxes[spindle["shaft"]]
    assert close([shaft.XLength, shaft.YLength, shaft.ZLength], [50, 10, 10])
    assert close([boxes[spindle["housing"]].XLength, boxes[spindle["housing"]].ZLength], [60, 20])
    assert [p["lies"] for p in out["parts"]] == ["as modelled", "as modelled", "on its side"]
    # apart: no two share a place on the board, with the gap between neighbours
    gap = out["gap"]
    assert gap > 1
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            assert not overlap(boxes[a], boxes[b])
    assert abs(boxes[spindle["bearing"]].XMin - boxes[spindle["housing"]].XMax - gap) < 1e-3
    clash = run("check_interference", objects=[board.Name])
    assert clash["interferences"] == 0 and clash["contacts"] == 0 and clash["parts"] == 3
    # the plate lies under them, with a margin, centred under the assembly
    plate = doc.getObject(out["plate"]["name"])
    pb = plate.Shape.BoundBox
    assert abs(pb.ZMax + 30) < 1e-6 and abs(pb.ZLength - out["plate"]["thickness"]) < 1e-6
    assert close([pb.XLength, pb.YLength], out["size"][:2], 1e-3)
    for b in boxes.values():
        assert pb.XMin + gap <= b.XMin + 1e-3 and b.XMax <= pb.XMax - gap + 1e-3
        assert pb.YMin + gap <= b.YMin + 1e-3 and b.YMax <= pb.YMax - gap + 1e-3
    total = bbox(asm)
    assert close([pb.Center.x, pb.Center.y], [total.Center.x, total.Center.y], 1e-3)
    # the plate is drawn with the model but is no part of it: not exported, not in the parts list
    assert [o.Name for o in exportable_objects(ctx_of(run))] == [board.Name]
    assert plate.Name in [o.Name for o in scene_objects(ctx_of(run))]
    bom = run("bill_of_materials", assembly=spindle["asm"])
    bom_board = run("bill_of_materials", assembly=board.Name)
    assert [(r["label"], r["quantity"]) for r in bom_board["rows"]] == [(r["label"], r["quantity"]) for r in bom["rows"]]
    # the assembly, its parts and joints are untouched
    assert placements(doc, names) == before
    # again with more space: the same board, larger
    wider = run("explode_assembly", layout="board", spacing=3)
    assert wider["board"] == board.Name and wider["gap"] > 2.9 * gap and wider["size"][0] > out["size"][0]
    assert len(board.Group) == 3 and len([o for o in doc.Objects if getattr(o, "BoardFor", "")]) == 1
    # without the plate
    plate_name = plate.Name
    bare = run("explode_assembly", layout="board", board=False)
    assert "plate" not in bare and doc.getObject(plate_name) is None
    board_name = board.Name
    gone = run("explode_assembly", collapse=True)
    assert gone["removed"] == [board_name] and doc.getObject(board_name) is None and asm.Visibility
    assert placements(doc, names) == before


def ctx_of(run):
    return run.ctx


def test_board_and_exploded_view_take_turns(App, doc, run, spindle):
    from openfillet.scene.tessellate import scene_objects

    asm = doc.getObject(spindle["asm"])
    board = doc.getObject(run("explode_assembly", layout="board")["board"])
    plate = [o for o in doc.Objects if getattr(o, "BoardFor", "") == board.Name][0]
    exploded = doc.getObject(run("explode_assembly")["exploded"])
    # one at a time: the exploded view replaces the board in the view, and the board is kept
    assert exploded.Visibility and not board.Visibility and not plate.Visibility and not asm.Visibility
    assert plate.Name not in [o.Name for o in scene_objects(run.ctx)]
    assert exploded.Name != board.Name and len(exploded.Group) == 3
    again = run("explode_assembly", layout="board")
    assert again["board"] == board.Name
    assert board.Visibility and plate.Visibility and not exploded.Visibility and not asm.Visibility
    # naming either copy (or the plate) stands for the assembly
    assert run("explode_assembly", assembly=plate.Name, layout="board")["board"] == board.Name
    # an exploded drawing uses the exploded view, not the board
    page = run("create_drawing", objects=[board.Name], views=["iso"], exploded=True, centerlines=False)
    assert page["exploded"]["copy"] == exploded.Name
    board_name, plate_name = board.Name, plate.Name
    gone = run("explode_assembly", collapse=True)
    assert gone["removed"] == [board_name] and gone["kept_hidden"]  # the drawing still shows the exploded view
    assert doc.getObject(plate_name) is None and asm.Visibility and not exploded.Visibility


def test_exploded_view_keeps_its_moves_when_shown_again(App, doc, run, spindle):
    """Explode, Board, Explode: the exploded view comes back with the steps it was given."""
    step = {"parts": [spindle["shaft"]], "direction": [0, 0, -1], "distance": 60}
    made = run("explode_assembly", steps=[step], auto=False)
    run("explode_assembly", layout="board")
    again = run("explode_assembly")
    assert again["exploded"] == made["exploded"]
    moves = {m["part"]: m["distance"] for m in again["moves"]}
    assert moves == {spindle["housing"]: 0, spindle["bearing"]: 0, spindle["shaft"]: 60}
    # more space keeps them too; auto=true replaces them with the automatic view
    assert {m["part"]: m["distance"] for m in run("explode_assembly", spacing=2)["moves"]} == moves
    auto = {m["part"]: m for m in run("explode_assembly", auto=True)["moves"]}
    assert auto[spindle["bearing"]]["distance"] > 8 and auto[spindle["shaft"]]["distance"] != 60
    assert {m["part"]: m["distance"] for m in run("explode_assembly")["moves"]} == {
        k: v["distance"] for k, v in auto.items()}


def test_views_shown_again_keep_their_spacing_and_plate(App, doc, run, spindle):
    """The Board and Explode buttons name only the layout: what the copilot set up stays."""
    wide = run("explode_assembly", layout="board", spacing=3, board=False)
    assert "plate" not in wide and doc.getObject("BoardPlate") is None
    far = run("explode_assembly", spacing=2)
    near = {m["part"]: m["distance"] for m in run("explode_assembly", spacing=1)["moves"]}
    run("explode_assembly", spacing=2)
    again = run("explode_assembly", layout="board")
    assert (again["gap"], again["size"]) == (wide["gap"], wide["size"]) and "plate" not in again
    assert doc.getObject("BoardPlate") is None
    moves = {m["part"]: m["distance"] for m in run("explode_assembly")["moves"]}
    assert moves == {m["part"]: m["distance"] for m in far["moves"]} and moves != near
    # asked for, they change
    back = run("explode_assembly", layout="board", spacing=1, board=True)
    assert back["gap"] == pytest.approx(wide["gap"] / 3, abs=1e-3) and doc.getObject(back["plate"]["name"]) is not None
    assert run("explode_assembly", layout="board")["plate"]["name"] == back["plate"]["name"]


def test_board_is_one_undo_step(App, doc, run, spindle):
    asm = doc.getObject(spindle["asm"])
    out = run("explode_assembly", layout="board")
    plate = out["plate"]["name"]
    assert doc.getObject(out["board"]) is not None and doc.getObject(plate) is not None
    # undoing each step shows what was shown before it: the board, then the exploded view, ...
    exploded = run("explode_assembly")["exploded"]
    run("explode_assembly", collapse=True)
    assert asm.Visibility and doc.getObject(exploded) is None
    run("undo")  # Assemble
    assert doc.getObject(exploded).Visibility and not asm.Visibility
    assert not doc.getObject(out["board"]).Visibility and not doc.getObject(plate).Visibility
    run("undo")  # Explode
    assert doc.getObject(exploded) is None and not asm.Visibility
    assert doc.getObject(out["board"]).Visibility and doc.getObject(plate).Visibility
    run("undo")  # Board
    assert doc.getObject(out["board"]) is None and doc.getObject(plate) is None and asm.Visibility
    bad = run.raw("explode_assembly", layout="board",
                  steps=[{"parts": [spindle["shaft"]], "direction": [0, 0, 1], "distance": 5}])
    assert bad.is_error and "layout='exploded'" in bad.text
    assert not [o for o in doc.Objects if getattr(o, "ExplodedFrom", "")]


def test_board_opens_up_sub_assemblies(App, doc, run, spindle):
    """On the board every part lies on its own, those of a sub-assembly too, and identical parts lie
    next to each other."""
    import Part

    feature(doc, "Base", Part.makeBox(100, 100, 10, App.Vector(-50, -50, -40)))
    feature(doc, "Pin", Part.makeCylinder(2, 30))
    doc.recompute()
    machine = run("create_assembly", label="Machine")["created"]
    run("add_part", source="Base", assembly=machine)
    run("add_part", source=spindle["asm"], assembly=machine, grounded=False)
    pins = [run("add_part", source="Pin", assembly=machine, position=[40 * k, 70, 0])["added"]["name"]
            for k in range(2)]
    out = run("explode_assembly", assembly=machine, layout="board")
    assert out["count"] == 6
    board = doc.getObject(out["board"])
    boxes = [bbox(o) for o in board.Group]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not overlap(a, b)
    assert max(abs(b.ZMin - boxes[0].ZMin) for b in boxes) < 1e-6
    # the two pins follow each other, lying on their sides in one row
    listed = [p["part"] for p in out["parts"]]
    first = min(i for i, label in enumerate(listed) if label.startswith("Pin"))
    assert all(label.startswith("Pin") for label in listed[first:first + 2])
    pin_links = [o for o in board.Group if o.ExplodedPart in pins]
    assert len(pin_links) == 2 and len({round(bbox(o).Center.y, 6) for o in pin_links}) == 1
    assert all(close([bbox(o).XLength, bbox(o).ZLength], [30, 4]) for o in pin_links)
    # the sub-assembly's parts are named by their path in the assembly
    assert sum(1 for o in board.Group if "." in o.ExplodedPart) == 3
    rows = run("bill_of_materials", assembly=board.Name)["rows"]
    assert sorted((r["label"], r["quantity"]) for r in rows) == [("Base", 1), ("Bearing", 1), ("Housing", 1),
                                                                 ("Pin", 2), ("Shaft", 1)]


def test_board_drawing_has_a_parts_list_and_balloons(App, doc, run, spindle):
    out = run("explode_assembly", layout="board")
    page = run("create_drawing", views=["top"], centerlines=False)  # the visible model is the board
    assert sorted((r["label"], r["quantity"]) for r in page["parts_list"]) == [("Bearing", "1"), ("Housing", "1"),
                                                                              ("Shaft", "1")]
    assert sorted(b["item"] for b in page["balloons"]) == ["1", "2", "3"] and "balloons_missing" not in page
    view = [v for v in doc.Objects if v.isDerivedFrom("TechDraw::DrawViewPart")][0]
    assert [o.Name for o in view.Source] == [out["board"]]  # (without the plate)


# ----------------------------------------------------------------------
# exploded view on a drawing
# ----------------------------------------------------------------------

def test_drawing_with_an_exploded_isometric_view(App, doc, run, spindle, tmp_path):
    asm = doc.getObject(spindle["asm"])
    page = run("create_drawing", exploded=True, centerlines=False)
    ex = page["exploded"]
    copy = doc.getObject(ex["copy"])
    # the copy was made for the drawing and stays hidden: the model still shows the assembly
    assert copy is not None and not copy.Visibility and asm.Visibility
    iso = doc.getObject(ex["view"])
    assert [o.Name for o in iso.Source] == [copy.Name]
    roles = {v["role"] for v in page["views"]}
    assert {"front", "top", "right", "iso"} <= roles
    others = [v for v in doc.Objects if v.isDerivedFrom("TechDraw::DrawViewPart") and v.Name != iso.Name]
    assert others and all([o.Name for o in v.Source] == [asm.Name] for v in others)
    # parts list and balloons: the assembly's items, balloons on the exploded view
    assert [(r["label"], r["quantity"]) for r in page["parts_list"]] == [("Housing", "1"), ("Bearing", "1"),
                                                                         ("Shaft", "1")]
    assert sorted(b["item"] for b in page["balloons"]) == ["1", "2", "3"] and "balloons_missing" not in page
    assert {b["view"] for b in page["balloons"]} == {iso.Name}
    # trails: one per moved part (the housing stays), drawn as chain lines in the export; the same
    # drawing without them has exactly that many chain lines fewer (the sheet has some of its own)
    assert ex["trails"] == 2
    plain = run("create_drawing", exploded=True, trails=False, centerlines=False)
    assert plain["exploded"]["copy"] == copy.Name and plain["exploded"]["trails"] == 0
    chain = 'stroke-dasharray="6,1,1,1"'
    counts = []
    for name, out in (("with", page), ("without", plain)):
        path = tmp_path / ("%s.svg" % name)
        run("export_drawing", page=out["page"], path=str(path))
        counts.append(path.read_text().count(chain))
    assert counts[0] - counts[1] == 2, counts


def test_exploded_drawing_reuses_the_exploded_view(App, doc, run, spindle):
    made = run("explode_assembly", steps=[{"parts": [spindle["shaft"]], "direction": [0, 0, -1], "distance": 60}],
               auto=False)
    page = run("create_drawing", views=["front"], exploded=True, trails=False, centerlines=False)
    assert page["exploded"]["copy"] == made["exploded"] and page["exploded"]["trails"] == 0
    assert {v["role"] for v in page["views"]} == {"front", "iso"}  # the exploded view is added
    res = run.raw("create_drawing", objects=[spindle["shaft"]], exploded=True)
    assert res.is_error and "needs an assembly" in res.text


# ----------------------------------------------------------------------
# two joints driven together
# ----------------------------------------------------------------------

@pytest.fixture
def two_link_arm(App, doc, run, solver):
    """Post (grounded) at the origin; Upper (x 6..50, z 5..10, with a pin r 3 up to z 12 at x 50) on a
    revolute 'Shoulder' about Z through the origin; Fore (x 50..90, z 12..17, its origin on the pin) on a
    revolute 'Elbow' about the pin."""
    import Part

    feature(doc, "Post", Part.makeCylinder(5, 20, App.Vector(0, 0, -20)))
    upper = Part.makeBox(44, 6, 5, App.Vector(6, -3, 5)).fuse(Part.makeCylinder(3, 7, App.Vector(50, 0, 5)))
    feature(doc, "Upper", upper.removeSplitter())
    feature(doc, "Fore", Part.makeBox(40, 6, 5, App.Vector(0, -3, 0)),
            App.Placement(App.Vector(50, 0, 12), App.Rotation()))
    doc.recompute()
    run("create_assembly", label="Arm")
    post = run("add_part", source="Post")["added"]["name"]
    up = run("add_part", source="Upper")["added"]["name"]
    fore = run("add_part", source="Fore")["added"]["name"]
    run("add_joint", type="revolute", a=post, b=up, label="Shoulder")
    pin = local_element(doc.getObject("Upper"), "Edge",
                        lambda e: type(e.Curve).__name__ == "Circle" and abs(e.Curve.Radius - 3) < 1e-9
                        and e.BoundBox.ZMin > 11)
    run("add_joint", type="revolute", a="%s:%s" % (up, pin), b=fore, orientation="aligned", label="Elbow")
    assert close(bb_list(bbox(doc.getObject(fore))), [50, -3, 12, 90, 3, 17])
    return {"post": post, "upper": up, "fore": fore}


def test_two_joints_driven_together(App, doc, run, two_link_arm):
    fore = doc.getObject(two_link_arm["fore"])
    before = App.Placement(fore.Placement)
    out = run("motion_study", joint="Shoulder", end=90, relative=True, steps=6,
              also=[{"joint": "Elbow", "end": -90, "relative": True}])
    assert "blocked" not in out, out
    assert out["also"][0]["label"] == "Elbow" and out["also"][0]["moves"] == "angle"
    assert [s["also"] for s in out["steps"]] == [[pytest.approx(out["also"][0]["current"] - 15 * i, abs=1e-3)]
                                                 for i in range(7)]
    assert {p["part"] for p in out["moving_parts"]} == {two_link_arm["upper"], two_link_arm["fore"]}
    for i, s in enumerate(out["steps"]):
        pl = {p["part"]: p for p in s["placements"]}[two_link_arm["fore"]]
        t = math.radians(15 * i)
        # the elbow follows the shoulder round: the forearm's origin is on the pin, 50 mm from the axis
        assert close(pl["position"], [50 * math.cos(t), 50 * math.sin(t), 12], 1e-3), (i, pl)
        # and the elbow turns back as much as the shoulder turned: the forearm keeps pointing along +X
        # (or, if FreeCAD put the elbow's references the other way round, turns twice as far)
        angle = pl["rotation_angle_deg"] * (1 if pl["rotation_axis"][2] >= 0 else -1)
        assert min(abs(angle), abs(abs(angle) - 30 * i)) < 0.05, (i, pl)
    assert out["restored"] is True and fore.Placement.isSame(before, 1e-9)
    assert {api_type(doc, n) for n in ("Shoulder", "Elbow")} == {"Revolute"}


def api_type(doc, label):
    from openfillet.tools import assembly_api as api

    return api.joint_type(doc.getObjectsByLabel(label)[0])


def test_driving_more_joints_is_checked(App, doc, run, two_link_arm):
    res = run.raw("motion_study", joint="Shoulder", end=10, relative=True, also=[{"joint": "Shoulder", "end": 5}])
    assert res.is_error and "driven twice" in res.text
    res = run.raw("motion_study", joint="Shoulder", end=10, relative=True, also=[{"joint": "Nope", "end": 5}])
    assert res.is_error


def planetary(App, doc, run):
    """A planetary train about Z: a sun (r 10) and a carrier arm on revolutes to the plate, a planet (r 5)
    on a revolute about the arm's pin at (15, 0), and a ring (r 20) fixed to the plate. The gears joint
    meshes the sun and planet; a belt joint stands in for the internal mesh of planet and ring (both
    turn the same way)."""
    import Part

    feature(doc, "Plate", Part.makeBox(80, 80, 5, App.Vector(-40, -40, -5)))
    feature(doc, "Sun", Part.makeCylinder(10, 8))
    feature(doc, "Planet", Part.makeCylinder(5, 8), App.Placement(App.Vector(15, 0, 0), App.Rotation()))
    feature(doc, "Ring", Part.makeCylinder(25, 8).cut(Part.makeCylinder(20, 8)))
    feature(doc, "Arm", Part.makeBox(21, 6, 3, App.Vector(-3, -3, 9)).fuse(
        Part.makeCylinder(2, 9, App.Vector(15, 0, 0))))
    doc.recompute()
    run("create_assembly", label="Planetary")
    names = {n: run("add_part", source=n)["added"]["name"] for n in ("Plate", "Sun", "Planet", "Ring", "Arm")}
    run("add_joint", type="revolute", a=names["Plate"], b=names["Sun"], label="Input")
    run("add_joint", type="revolute", a=names["Plate"], b=names["Arm"], label="ArmShaft")
    pin = local_element(doc.getObject("Arm"), "Edge", lambda e: type(e.Curve).__name__ == "Circle"
                        and abs(e.Curve.Radius - 2) < 1e-9 and abs(e.BoundBox.ZMax) < 1e-9)
    run("add_joint", type="revolute", a="%s:%s" % (names["Arm"], pin), b=names["Planet"], orientation="aligned",
        label="PlanetPin")
    run("add_joint", type="fixed", a=names["Plate"], b=names["Ring"], label="RingFix")
    run("add_joint", type="gears", a=names["Sun"], b=names["Planet"], radius=10, radius_b=5, label="SunMesh")
    run("add_joint", type="belt", a=names["Planet"], b=names["Ring"], radius=5, radius_b=20, label="RingMesh")
    assert close(bb_list(bbox(doc.getObject(names["Planet"]))), [10, -5, 0, 20, 5, 8])  # nothing moved
    assert close(bb_list(bbox(doc.getObject(names["Ring"]))), [-25, -25, 0, 25, 25, 8])
    return names


@pytest.mark.parametrize("drive", ["Input", "ArmShaft"])
def test_motion_study_follows_a_planetary_train(App, doc, run, solver, drive):
    if tuple(int(v) for v in App.Version()[:2]) < (1, 1):
        pytest.skip("FreeCAD 1.0 has no working gear or belt joints")
    names = planetary(App, doc, run)
    ring_before = App.Placement(doc.getObject(names["Ring"]).Placement)
    # ring held: the carrier turns a third of the sun's turn, the planet as far as the sun the other way
    study = run("motion_study", joint=drive, end=90 if drive == "Input" else 30, relative=True, steps=6)
    assert "blocked" not in study, study
    followed = {c["coupling"]: c for c in study["couplings"]}
    assert set(followed) == {"SunMesh", "RingMesh"}
    assert all(c["relative_to"] == doc.getObject(names["Arm"]).Label and c["on"] == "PlanetPin"
               for c in followed.values())
    for i, s in enumerate(study["steps"]):
        sun, _ = turned(s, names["Sun"])
        arm, _ = turned(s, names["Arm"])
        planet, at = turned(s, names["Planet"])
        assert sun == pytest.approx(15 * i, abs=0.05) and arm == pytest.approx(5 * i, abs=0.05)
        assert planet == pytest.approx(-15 * i, abs=0.05)
        a = math.radians(5 * i)  # the planet rides round with the arm
        assert close(at, [15 * math.cos(a), 15 * math.sin(a), 0], 1e-3)
    assert names["Ring"] not in {p["part"] for p in study["moving_parts"]}
    assert study["restored"] is True and doc.getObject(names["Ring"]).Placement.isSame(ring_before, 1e-9)


def test_motion_study_follows_a_stepped_planet(App, doc, run, solver):
    """A compound planetary train: the planet is two gears (r 20 meshing the sun r 10, r 10 meshing the
    ring r 40) fixed together, so the carrier turns 1/9 of the sun and the planet -1/3."""
    import Part

    if tuple(int(v) for v in App.Version()[:2]) < (1, 1):
        pytest.skip("FreeCAD 1.0 has no working gear or belt joints")
    feature(doc, "Plate", Part.makeBox(100, 100, 5, App.Vector(-50, -50, -5)))
    feature(doc, "Sun", Part.makeCylinder(10, 8))
    feature(doc, "Planet", Part.makeCylinder(20, 8, App.Vector(30, 0, 0)))
    feature(doc, "Planet2", Part.makeCylinder(10, 8, App.Vector(30, 0, 10)))
    feature(doc, "Ring", Part.makeCylinder(45, 8, App.Vector(0, 0, 10)).cut(
        Part.makeCylinder(40, 8, App.Vector(0, 0, 10))))
    feature(doc, "Arm", Part.makeBox(36, 6, 3, App.Vector(-3, -3, 20)).fuse(
        Part.makeCylinder(2, 20, App.Vector(30, 0, 0))))
    doc.recompute()
    run("create_assembly", label="Compound")
    n = {k: run("add_part", source=k)["added"]["name"] for k in ("Plate", "Sun", "Planet", "Planet2", "Ring", "Arm")}
    run("add_joint", type="revolute", a=n["Plate"], b=n["Sun"], label="Input")
    run("add_joint", type="revolute", a=n["Plate"], b=n["Arm"], label="ArmShaft")
    pin = local_element(doc.getObject("Arm"), "Edge", lambda e: type(e.Curve).__name__ == "Circle"
                        and abs(e.Curve.Radius - 2) < 1e-9 and abs(e.BoundBox.ZMax) < 1e-9)
    bore = local_element(doc.getObject("Planet"), "Edge", lambda e: type(e.Curve).__name__ == "Circle"
                         and abs(e.BoundBox.ZMax) < 1e-9)
    run("add_joint", type="revolute", a="%s:%s" % (n["Arm"], pin), b="%s:%s" % (n["Planet"], bore),
        orientation="aligned", label="PlanetPin")
    run("add_joint", type="fixed", a=n["Planet"], b=n["Planet2"], label="Step")
    run("add_joint", type="fixed", a=n["Plate"], b=n["Ring"], label="RingFix")
    # the planet parts' origins are on the sun's axis: the couplings take their axes from circle edges
    step = local_element(doc.getObject("Planet2"), "Edge", lambda e: type(e.Curve).__name__ == "Circle"
                         and abs(e.BoundBox.ZMax - 10) < 1e-9)
    run("add_joint", type="gears", a=n["Sun"], b="%s:%s" % (n["Planet"], bore), radius=10, radius_b=20,
        label="SunMesh")
    run("add_joint", type="belt", a="%s:%s" % (n["Planet2"], step), b=n["Ring"], radius=10, radius_b=40,
        label="RingMesh")
    assert close(bb_list(bbox(doc.getObject(n["Planet2"]))), [20, -10, 10, 40, 10, 18])  # nothing moved
    assert close(bb_list(bbox(doc.getObject(n["Ring"]))), [-45, -45, 10, 45, 45, 18])
    study = run("motion_study", joint="Input", end=90, relative=True, steps=6)
    assert "blocked" not in study, study
    assert {c["coupling"]: c["on"] for c in study["couplings"]} == {"SunMesh": "PlanetPin", "RingMesh": "PlanetPin"}
    for i, s in enumerate(study["steps"]):
        assert turned(s, n["Sun"])[0] == pytest.approx(15 * i, abs=0.05)
        assert turned(s, n["Arm"])[0] == pytest.approx(15 * i / 9.0, abs=0.05)
        planet, at = turned(s, n["Planet"])
        assert planet == pytest.approx(-5 * i, abs=0.05)
        planet2, at2 = turned(s, n["Planet2"])
        assert planet2 == pytest.approx(planet, abs=0.05) and close(at2, at, 1e-4)  # one body
    assert n["Ring"] not in {p["part"] for p in study["moving_parts"]}
    assert study["restored"] is True


@pytest.mark.parametrize("offset", [0, 6])
def test_motion_study_follows_bevel_gears(App, doc, run, solver, offset):
    """A right-angle drive: a pinion (r 10) turning about X in a bracket, meshing a wheel (r 20) turning
    about Z; the axes meet at (0, 0, 20), the pinion beside it, the wheel below. With an offset the
    pinion's axis passes that far from the wheel's: hypoid gears, which turn the same way."""
    import Part

    if tuple(int(v) for v in App.Version()[:2]) < (1, 1):
        pytest.skip("FreeCAD 1.0 has no working gear joints")
    bracket = Part.makeBox(5, 20, 30, App.Vector(38, -10, 0)).cut(
        Part.makeCylinder(2, 5, App.Vector(38, offset, 20), App.Vector(1, 0, 0)))
    feature(doc, "Plate", Part.makeBox(100, 100, 5, App.Vector(-50, -50, -5)).fuse(bracket))
    feature(doc, "Wheel", Part.makeCylinder(20, 8))
    feature(doc, "Pinion", Part.makeCylinder(10, 8, App.Vector(30, offset, 20), App.Vector(1, 0, 0)))
    doc.recompute()
    run("create_assembly", label="RightAngle")
    n = {k: run("add_part", source=k)["added"]["name"] for k in ("Plate", "Wheel", "Pinion")}

    def circle(obj, radius, test):
        return local_element(doc.getObject(obj), "Edge", lambda e: type(e.Curve).__name__ == "Circle"
                             and abs(e.Curve.Radius - radius) < 1e-9 and test(e.BoundBox))

    run("add_joint", type="revolute", a=n["Plate"], b=n["Wheel"], label="Output")
    run("add_joint", type="revolute", a="%s:%s" % (n["Plate"], circle("Plate", 2, lambda b: b.XMax < 38.5)),
        b="%s:%s" % (n["Pinion"], circle("Pinion", 10, lambda b: b.XMin > 37.5)), orientation="aligned",
        label="Motor")
    # nothing moved
    assert close(bb_list(bbox(doc.getObject(n["Pinion"]))), [30, offset - 10, 10, 38, offset + 10, 30])
    run("add_joint", type="gears", a="%s:%s" % (n["Pinion"], circle("Pinion", 10, lambda b: b.XMax < 30.5)),
        b="%s:%s" % (n["Wheel"], circle("Wheel", 20, lambda b: b.ZMin > 7.5)), radius=10, radius_b=20,
        hypoid=bool(offset), label="Mesh")
    assert close(bb_list(bbox(doc.getObject(n["Wheel"]))), [-20, -20, 0, 20, 20, 8])
    study = run("motion_study", joint="Motor", end=90, relative=True, steps=6)
    assert "blocked" not in study, study
    assert study["couplings"] == [{"coupling": "Mesh", "type": "gears", "turns": doc.getObject(n["Wheel"]).Label,
                                   "on": "Output", "ratio": 0.5}]  # the same way, as it turns
    for i, s in enumerate(study["steps"]):
        pl = {p["part"]: p for p in s["placements"]}[n["Pinion"]]
        pinion = pl["rotation_angle_deg"] * (1 if pl["rotation_axis"][0] >= 0 else -1)  # about +X
        wheel, at = turned(s, n["Wheel"])
        assert abs(pinion) == pytest.approx(15 * i, abs=0.05)
        # the pinion beside the meeting point and the wheel below it: the wheel turns half as far,
        # the same way about +Z as the pinion about +X
        assert wheel == pytest.approx(0.5 * pinion, abs=0.05) and close(at, [0, 0, 0], 1e-4)
    assert study["restored"] is True


@pytest.mark.parametrize("hand", ["right", "left"])
def test_motion_study_follows_a_worm_drive(App, doc, run, solver, hand):
    """A worm (1 start) turning about X in a bracket, on the line y = 25, z = 12, and a wheel (30 teeth)
    turning about Z: the wheel turns 1/30 of the worm, the way the thread's hand says."""
    import Part

    if tuple(int(v) for v in App.Version()[:2]) < (1, 1):
        pytest.skip("FreeCAD 1.0 has no working gear joints")
    bracket = Part.makeBox(5, 20, 20, App.Vector(15, 15, 0)).cut(
        Part.makeCylinder(2, 5, App.Vector(15, 25, 12), App.Vector(1, 0, 0)))
    feature(doc, "Plate", Part.makeBox(100, 100, 5, App.Vector(-50, -50, -5)).fuse(bracket))
    feature(doc, "Wheel", Part.makeCylinder(20, 24))
    feature(doc, "Worm", Part.makeCylinder(5, 30, App.Vector(-15, 25, 12), App.Vector(1, 0, 0)))
    doc.recompute()
    run("create_assembly", label="WormDrive")
    n = {k: run("add_part", source=k)["added"]["name"] for k in ("Plate", "Wheel", "Worm")}

    def circle(obj, radius, test):
        return local_element(doc.getObject(obj), "Edge", lambda e: type(e.Curve).__name__ == "Circle"
                             and abs(e.Curve.Radius - radius) < 1e-9 and test(e.BoundBox))

    run("add_joint", type="revolute", a=n["Plate"], b=n["Wheel"], label="Output")
    run("add_joint", type="revolute", a="%s:%s" % (n["Plate"], circle("Plate", 2, lambda b: b.XMax < 15.5)),
        b="%s:%s" % (n["Worm"], circle("Worm", 5, lambda b: b.XMin > 14.5)), orientation="aligned",
        label="Motor")
    assert close(bb_list(bbox(doc.getObject(n["Worm"]))), [-15, 20, 7, 15, 30, 17])  # nothing moved
    out = run("add_joint", type="gears", a="%s:%s" % (n["Worm"], circle("Worm", 5, lambda b: b.XMax < -14.5)),
              b="%s:%s" % (n["Wheel"], circle("Wheel", 20, lambda b: b.ZMin > 23.5)), radius=1, radius_b=30,
              hand=hand, label="Mesh")
    assert out["type"] == "gears"
    assert close(bb_list(bbox(doc.getObject(n["Wheel"]))), [-20, -20, 0, 20, 20, 24])
    study = run("motion_study", joint="Motor", end=150, relative=True, steps=5)
    assert "blocked" not in study, study
    assert study["couplings"][0]["turns"] == doc.getObject(n["Wheel"]).Label
    for i, s in enumerate(study["steps"]):
        pl = {p["part"]: p for p in s["placements"]}[n["Worm"]]
        worm = pl["rotation_angle_deg"] * (1 if pl["rotation_axis"][0] >= 0 else -1)  # about +X
        wheel, at = turned(s, n["Wheel"])
        assert abs(worm) == pytest.approx(30 * i, abs=0.05)
        # the worm on the +Y side of the wheel: a right-hand worm turns it the same way about +Z as the
        # worm turns about +X, a left-hand one the other way
        assert wheel == pytest.approx((1 if hand == "right" else -1) * worm / 30.0, abs=0.02)
        assert close(at, [0, 0, 0], 1e-4)
    assert study["restored"] is True


@pytest.mark.parametrize("hand", ["right", "left"])
def test_motion_study_follows_crossed_helical_gears(App, doc, run, solver, hand):
    """A helical pinion (r 10) turning about X + Z on a grounded bearing, its axis passing 30 mm from a
    wheel (r 20) turning about Z: the axes cross at 45 degrees, and the wheel turns half the pinion's
    turn, the way the hand of the teeth says."""
    import Part

    if tuple(int(v) for v in App.Version()[:2]) < (1, 1):
        pytest.skip("FreeCAD 1.0 has no working gear joints")
    tilt = App.Rotation(App.Vector(0, 1, 0), 45)  # these parts' Z axis points along X + Z
    d = tilt.multVec(App.Vector(0, 0, 1))
    at = App.Placement(App.Vector(0, 30, 4), tilt)
    feature(doc, "Plate", Part.makeBox(100, 100, 5, App.Vector(-50, -50, -5)))
    feature(doc, "Wheel", Part.makeCylinder(20, 8))
    feature(doc, "Bearing", Part.makeCylinder(2, 6, App.Vector(0, 0, 6)), at)
    feature(doc, "Pinion", Part.makeCylinder(10, 8, App.Vector(0, 0, -4)), at)
    doc.recompute()
    run("create_assembly", label="CrossedHelical")
    n = {k: run("add_part", source=k)["added"]["name"] for k in ("Plate", "Wheel", "Pinion")}
    n["Bearing"] = run("add_part", source="Bearing", grounded=True)["added"]["name"]

    def circle(obj, radius, test):
        return local_element(doc.getObject(obj), "Edge", lambda e: type(e.Curve).__name__ == "Circle"
                             and abs(e.Curve.Radius - radius) < 1e-9 and test(e.Curve.Center))

    run("add_joint", type="revolute", a=n["Plate"], b=n["Wheel"], label="Output")
    run("add_joint", type="revolute", a=n["Bearing"], b=n["Pinion"], label="Motor")
    before = bb_list(bbox(doc.getObject(n["Pinion"])))
    out = run("add_joint", type="gears", a="%s:%s" % (n["Pinion"], circle("Pinion", 10, lambda c: c.x > 0)),
              b="%s:%s" % (n["Wheel"], circle("Wheel", 20, lambda c: c.z > 7.5)), radius=10, radius_b=20,
              hand=hand, label="Mesh")
    assert out["type"] == "gears"
    assert close(bb_list(bbox(doc.getObject(n["Pinion"]))), before)  # nothing moved
    assert close(bb_list(bbox(doc.getObject(n["Wheel"]))), [-20, -20, 0, 20, 20, 8])
    study = run("motion_study", joint="Motor", end=120, relative=True, steps=4)
    assert "blocked" not in study, study
    assert study["couplings"][0]["turns"] == doc.getObject(n["Wheel"]).Label
    assert abs(study["couplings"][0]["ratio"]) == pytest.approx(0.5)
    for i, s in enumerate(study["steps"]):
        pl = {p["part"]: p for p in s["placements"]}[n["Pinion"]]
        rot = App.Rotation(App.Vector(*pl["rotation_axis"]), pl["rotation_angle_deg"]).multiply(tilt.inverted())
        pinion = math.degrees(rot.Angle) * (1 if rot.Axis.dot(d) >= 0 else -1)  # about +d
        wheel, _ = turned(s, n["Wheel"])
        assert abs(pinion) == pytest.approx(30 * i, abs=0.05)
        # the pinion on the +Y side of the wheel: right-hand teeth turn the wheel the same way about +Z
        # as the pinion about X + Z, left-hand ones the other way
        assert wheel == pytest.approx((1 if hand == "right" else -1) * pinion / 2.0, abs=0.05)
    assert study["restored"] is True


@pytest.mark.parametrize("drive", ["Motor", "Guide"])
def test_motion_study_follows_a_rack_and_pinion(App, doc, run, solver, drive):
    """A pinion (r 10) turning about Z at the origin and a rack along X on its +Y side, sliding on a
    rail: turning the pinion moves the rack, and sliding the rack turns the pinion."""
    import Part

    along_x = App.Rotation(App.Vector(0, 1, 0), 90)  # these parts' Z axis points along X
    feature(doc, "Plate", Part.makeBox(120, 60, 5, App.Vector(-60, -30, -5)))
    feature(doc, "Pinion", Part.makeCylinder(10, 8))
    feature(doc, "Rail", Part.makeBox(8, 2, 100, App.Vector(-4, 3, -50)), App.Placement(App.Vector(0, 13, 4), along_x))
    feature(doc, "Rack", Part.makeBox(8, 6, 100, App.Vector(-4, -3, -50)), App.Placement(App.Vector(0, 13, 4), along_x))
    doc.recompute()
    run("create_assembly", label="RackDrive")
    n = {k: run("add_part", source=k)["added"]["name"] for k in ("Plate", "Pinion", "Rack")}
    n["Rail"] = run("add_part", source="Rail", grounded=True)["added"]["name"]
    run("add_joint", type="revolute", a=n["Plate"], b=n["Pinion"], label="Motor")
    run("add_joint", type="slider", a=n["Rail"], b=n["Rack"], label="Guide")
    run("add_joint", type="rack_pinion", a=n["Rack"], b=n["Pinion"], radius=10, label="Mesh")
    assert close(bb_list(bbox(doc.getObject(n["Rack"]))), [-50, 10, 0, 50, 16, 8])  # nothing moved
    step = 10 * math.pi / 180 * 30  # mm per 30 degrees of the pinion
    if drive == "Motor":
        study = run("motion_study", joint="Motor", end=90, relative=True, steps=3)
    else:
        study = run("motion_study", joint="Guide", end=3 * step, relative=True, steps=3)
    assert "blocked" not in study, study
    assert study["couplings"][0]["type"] == "rack_pinion"
    assert study["couplings"][0]["mm_per_turn"] == pytest.approx(-2 * math.pi * 10, abs=1e-3)
    sign = 1 if drive == "Motor" else -1  # turning the pinion +30 moves the rack -step along X
    for i, s in enumerate(study["steps"]):
        pinion, _ = turned(s, n["Pinion"])
        rack = {p["part"]: p for p in s["placements"]}[n["Rack"]]
        assert pinion == pytest.approx(sign * 30 * i, abs=0.05)
        assert close(rack["position"], [-sign * step * i, 13, 4], 1e-3)
    assert study["restored"] is True
    assert api_active(doc, "Mesh")


def api_active(doc, label):
    from openfillet.tools import assembly_api as api

    return api.is_active(doc.getObjectsByLabel(label)[0])
