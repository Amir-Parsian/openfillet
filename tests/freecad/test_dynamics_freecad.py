"""simulate_dynamics against a real FreeCAD (Assembly workbench, 1.0+): assemblies read into the
simulation, results with known answers, and the document left as it was."""

import json
import math
import os

import pytest

from test_assembly_freecad import feature, has_solver

G = 9.80665
STEEL = 7850.0


@pytest.fixture
def solver(App, doc):
    if not has_solver(App):
        pytest.skip("this FreeCAD has no Assembly workbench")


@pytest.fixture
def swing(App, doc, run, solver):
    """A steel arm (x 6..50, y -3..3, 5 thick) on a revolute joint about the Z axis through the origin,
    on a post. With gravity along -Y it is a pendulum released level: 10.36 g, its centre 28 mm out."""
    import Part

    feature(doc, "Post", Part.makeCylinder(5, 20))
    feature(doc, "Arm", Part.makeBox(44, 6, 5, App.Vector(6, -3, 5)))
    doc.recompute()
    run("create_assembly", label="Swing")
    post = run("add_part", source="Post")["added"]["name"]
    arm = run("add_part", source="Arm")["added"]["name"]
    hinge = run("add_joint", type="revolute", a=post, b=arm, label="Hinge")
    return {"post": post, "arm": arm, "joint": hinge["joint"], "mass": 44 * 6 * 5 * STEEL * 1e-9,
            "gravity": [0, -G, 0]}


def test_an_arm_falls_onto_its_stop_and_the_document_stays_as_it_was(App, doc, run, swing):
    run("edit_joint", joint="Hinge", min_angle=-60)
    arm = doc.getObject(swing["arm"])
    before = App.Placement(arm.Placement)
    objects = len(doc.Objects)
    out = run("simulate_dynamics", gravity=swing["gravity"], density=STEEL, duration=0.4, steps=80)
    m = swing["mass"]
    assert out["assembly"] == "Assembly" and out["simulated_s"] == 0.4 and out["samples"] == 80
    part, = out["moving"]
    assert part["part"] == arm.Label and part["mass_kg"] == pytest.approx(m, rel=1e-3) and out["held"] == ["Post_1"]
    hinge, = out["joints"]
    angle = hinge["angle"]
    assert (hinge["joint"], hinge["type"]) == ("Hinge", "revolute")
    assert (angle["start"], angle["end"], angle["min"], angle["limits"]) == (0.0, -60.0, -60.0, [-60.0, None])
    # resting on the stop: it carries the arm's weight at the reach of its centre, 28 mm * cos(60)
    assert angle["stop_torque_Nm"]["end"] == pytest.approx(m * G * 0.014, rel=2e-3)
    assert hinge["force_N"]["end"] == pytest.approx(m * G, rel=2e-3)
    # the speed it arrives with, from the energy: w^2 = 2 g d sin(60) / (I / m)
    radius2 = (44 ** 2 + 6 ** 2) / 12.0 + 28 ** 2  # mm^2
    speed = math.degrees(math.sqrt(2 * G * 1000 * 28 * math.sin(math.radians(60)) / radius2))
    stop = out["events"][0]
    assert stop["event"].startswith("Hinge reached its lower limit (-60 deg) at ")
    assert float(stop["event"].split(" at ")[1].split()[0]) == pytest.approx(speed, rel=0.01)
    assert angle["max_speed"] == pytest.approx(speed, rel=0.02)
    assert out["at_rest_at_end"] is True and out["at_rest_since_s"] == pytest.approx(stop["t_s"], abs=0.003)
    # where the arm ended, as a placement: turned 60 degrees about -Z
    end, = out["end_placements"]
    assert end["part"] == swing["arm"] and end["rotation_angle_deg"] == pytest.approx(60.0, abs=1e-3)
    assert end["rotation_axis"] == pytest.approx([0, 0, -1], abs=1e-6)
    # nothing in the document changed
    assert out["restored"] is True and arm.Placement.isSame(before, 1e-12) and len(doc.Objects) == objects
    assert doc.getObject(swing["joint"]).JointType == "Revolute"


def test_what_a_motor_has_to_deliver(run, swing):
    m = swing["mass"]
    hold = run("simulate_dynamics", gravity=swing["gravity"], density=STEEL, duration=0.2, steps=20,
               joints=[{"joint": "Hinge", "speed": 0}])
    drive = hold["joints"][0]["angle"]["drive_torque_Nm"]
    assert drive["end"] == pytest.approx(m * G * 0.028, rel=2e-3) and drive["rms"] == pytest.approx(drive["end"], rel=1e-3)
    # lifting it a quarter turn: the work is the weight times the height gained
    lift = run("simulate_dynamics", gravity=swing["gravity"], density=STEEL, duration=0.5, steps=50,
               joints=[{"joint": swing["joint"], "move_to": 90}])
    angle = lift["joints"][0]["angle"]
    assert angle["driven"] == "to 90 deg in 0.5 s" and angle["end"] == 90.0
    assert angle["drive_work_J"] == pytest.approx(m * G * 0.028, rel=0.02)
    lift = run("simulate_dynamics", gravity=swing["gravity"], density=STEEL, duration=0.5, steps=50,
               joints=[{"joint": swing["joint"], "move_to": 90}], until={"joint": "Hinge", "value": 45})
    assert lift["reached"]["joint"] == "Hinge" and lift["reached"]["value"] == 45.0
    assert lift["reached"]["at_s"] == pytest.approx(0.25, abs=0.002)  # half way, half the time
    assert lift["stopped"] == "the joint reached the value in 'until'" and lift["simulated_s"] < 0.3


def test_masses_come_from_materials_or_a_density(run, swing):
    res = run.raw("simulate_dynamics", gravity=swing["gravity"], duration=0.1)
    assert res.is_error and "Arm_1 has no mass: assign a material with set_material, or pass 'density'" in res.text
    run("set_material", objects=["Arm"], material="aluminium 6061-T6")
    out = run("simulate_dynamics", gravity=swing["gravity"], duration=0.1, steps=10)
    assert out["moving"][0]["mass_kg"] == pytest.approx(44 * 6 * 5 * 2700e-9, rel=0.01)
    assert out["held"] == ["Post_1"]  # the grounded post needs no mass


def test_a_slider_with_limits_a_spring_and_a_motor(App, doc, run, solver):
    import Part

    feature(doc, "Rail", Part.makeBox(10, 10, 100, App.Vector(-5, -5, 0)))
    feature(doc, "Carriage", Part.makeBox(30, 30, 20, App.Vector(-15, -15, 0)))
    doc.recompute()
    run("create_assembly", label="Lift")
    rail = run("add_part", source="Rail")["added"]["name"]
    carriage = run("add_part", source="Carriage")["added"]["name"]
    run("add_joint", type="slider", a=rail, b=carriage, label="Slide", min_length=-40, max_length=50)
    weight = 30 * 30 * 20 * STEEL * 1e-9 * G
    # it drops to the lower limit and hangs there
    out = run("simulate_dynamics", density=STEEL, duration=0.3, steps=30)
    travel = out["joints"][0]["travel"]
    assert (travel["unit"], travel["end"], travel["limits"]) == ("mm", -40.0, [-40.0, 50.0])
    assert travel["stop_force_N"]["end"] == pytest.approx(weight, rel=1e-3)
    assert out["events"][0]["t_s"] == pytest.approx(math.sqrt(2 * 0.04 / G), abs=0.002)
    assert out["end_placements"][0]["position"] == pytest.approx([0, 0, -40], abs=1e-3)
    # on a spring of 2 N/mm it sags by its weight / 2 mm
    out = run("simulate_dynamics", density=STEEL, duration=1.0, steps=20,
              joints=[{"joint": "Slide", "stiffness": 2.0, "damping": 0.02}])
    travel = out["joints"][0]["travel"]
    assert travel["end"] == pytest.approx(-weight / 2.0, rel=0.01)
    assert travel["spring_force_N"]["end"] == pytest.approx(weight, rel=0.01)
    # a motor lifting it holds its weight at the end
    out = run("simulate_dynamics", density=STEEL, duration=0.6, steps=20,
              joints=[{"joint": "Slide", "move_to": 50, "move_time": 0.5}])
    travel = out["joints"][0]["travel"]
    assert travel["end"] == 50.0 and travel["drive_force_N"]["end"] == pytest.approx(weight, rel=1e-3)
    assert travel["drive_work_J"] == pytest.approx(weight * 0.05, rel=0.02)
    res = run.raw("simulate_dynamics", density=STEEL, joints=[{"joint": "Slide", "torque": 3}])
    assert res.is_error and "Slide slides, so it takes 'force', not 'torque'" in res.text
    # without the joint it falls to the floor
    out = run("simulate_dynamics", density=STEEL, duration=0.3, steps=30, ignore_joints=["Slide"], floor=-50)
    assert out["joints_ignored"] == ["Slide"] and "joints" not in out
    assert out["moving"][0]["position_mm"] == pytest.approx([0, 0, -40], abs=0.01)
    assert out["contacts"][0]["between"] == [carriage, "the floor"]
    assert out["contacts"][0]["end_force_N"] == pytest.approx(weight, rel=1e-3)


@pytest.fixture
def table(App, doc, run, solver):
    """A grounded slab (top at z 10) with a block above it, and a ball and a wheel beside it."""
    import Part

    feature(doc, "Base", Part.makeBox(60, 60, 10, App.Vector(-30, -30, 0)))
    feature(doc, "Block", Part.makeBox(20, 20, 20, App.Vector(-10, -10, 40)))
    feature(doc, "Ball", Part.makeSphere(8, App.Vector(100, 0, 30)))
    feature(doc, "Wheel", Part.makeCylinder(15, 10, App.Vector(200, 0, 20), App.Vector(0, 1, 0)))
    doc.recompute()
    run("create_assembly", label="Drop")
    return [run("add_part", source=name)["added"]["name"] for name in ("Base", "Block", "Ball", "Wheel")]


def test_parts_land_on_the_floor_and_on_each_other(run, table):
    out = run("simulate_dynamics", density=1000, duration=0.5, steps=50, floor=0, contacts=True)
    by = {m["part"]: m for m in out["moving"]}
    assert by["Block_1"]["position_mm"] == pytest.approx([0, 0, 20], abs=0.01)  # on the slab
    assert by["Ball_1"]["position_mm"] == pytest.approx([100, 0, 8], abs=0.01)  # on the floor, on its radius
    assert by["Wheel_1"]["position_mm"] == pytest.approx([200, 5, 15], abs=0.01)
    contacts = {tuple(c["between"]): c for c in out["contacts"]}
    assert set(contacts) == {("Block_1", "Base_1"), ("Ball_1", "the floor"), ("Wheel_1", "the floor")}
    assert contacts[("Block_1", "Base_1")]["end_force_N"] == pytest.approx(0.008 * G, rel=1e-3)
    assert contacts[("Block_1", "Base_1")]["first_at_s"] == pytest.approx(math.sqrt(2 * 0.03 / G), abs=0.011)
    assert contacts[("Ball_1", "the floor")]["end_force_N"] == pytest.approx(4 / 3.0 * math.pi * 8 ** 3 * 1e-6 * G, rel=1e-3)
    assert [e["event"].split(" at ")[0] for e in out["events"][:3]] == [
        "Wheel_1 touched the floor", "Ball_1 touched the floor", "Block_1 touched Base_1"]
    assert out["at_rest_at_end"] is True and out["restored"] is True
    # without contact between parts the block falls through the slab to the floor
    out = run("simulate_dynamics", density=1000, duration=0.5, steps=50, floor=0, stop_at_rest=True)
    assert {m["part"]: m for m in out["moving"]}["Block_1"]["position_mm"] == pytest.approx([0, 0, 10], abs=0.01)
    assert out["stopped"] == "everything came to rest" and out["simulated_s"] < 0.3


def test_a_wheel_rolls_and_a_push_sends_the_block_sliding(run, table):
    # a push on the wheel's axle for 50 ms, then it rolls on: no slipping, so its rim speed is its speed
    out = run("simulate_dynamics", density=1000, duration=0.4, steps=40, floor=5, hold=["Block", "Ball"],
              forces=[{"part": "Wheel", "force": [0.05, 0, 0], "to": 0.05}])
    wheel, = out["moving"]
    m = math.pi * 15 ** 2 * 10 * 1e-6
    speed = 0.05 * 0.05 / (1.5 * m) * 1000  # impulse over the mass and half again for its turning
    assert wheel["end_speed_mm_s"] == pytest.approx(speed, rel=0.02)
    assert wheel["max_spin_deg_s"] == pytest.approx(math.degrees(speed / 15.0), rel=0.02)
    assert wheel["position_mm"][1:] == pytest.approx([5, 20], abs=0.3) and out["held"] == ["Base_1", "Block_1", "Ball_1"]
    # the block, started at 300 mm/s on the slab, is stopped by friction after v^2 / (2 mu g)
    out = run("simulate_dynamics", density=1000, duration=0.4, steps=40, contacts=True, friction=0.4,
              hold=["Ball", "Wheel"], velocities=[{"part": "Block", "linear": [300, 0, -700]}])
    block, = out["moving"]
    drop = math.sqrt(2 * 0.03 / G)  # until it lands it flies on
    # it lands going down at 700 mm/s more than free fall: the impact takes sideways speed too (friction)
    assert block["end_speed_mm_s"] < 1.0 and 0 < block["position_mm"][0] < 300 * drop + 300 ** 2 / (2 * 0.4 * G * 1000)
    assert block["position_mm"][2] == pytest.approx(20, abs=0.01)


def test_frames_gif_and_csv(App, doc, run, swing, tmp_path):
    arm = doc.getObject(swing["arm"])
    before = App.Placement(arm.Placement)
    gif, table = str(tmp_path / "out" / "swing.gif"), str(tmp_path / "swing.csv")
    res = run.raw("simulate_dynamics", gravity=swing["gravity"], density=STEEL, duration=0.2, steps=40, frames=4,
                  path=gif, csv=table)
    assert not res.is_error, res.text
    out = json.loads(res.text)
    assert len(res.images) == 1 and res.images[0].media_type == "image/png"
    assert out["frames"] == {"count": 4, "at_s": [0.0, 0.065, 0.135, 0.2], "gif": gif} and out["csv"] == table
    with open(gif, "rb") as fh:
        assert fh.read(6) == b"GIF89a"
    with open(table) as fh:
        lines = fh.read().splitlines()
    assert len(lines) == 42 and lines[0].startswith('"t_s","Hinge_deg","Hinge_deg_s","Hinge_force_N","Arm_1_x_mm"')
    assert float(lines[-1].split(",")[0]) == pytest.approx(0.2)
    assert out["restored"] is True and arm.Placement.isSame(before, 1e-12)
    # existing files are kept unless asked
    res = run.raw("simulate_dynamics", gravity=swing["gravity"], density=STEEL, duration=0.1, csv=table)
    assert res.is_error and "already exists; set overwrite=true" in res.text
    res = run.raw("simulate_dynamics", gravity=swing["gravity"], density=STEEL, duration=0.1, path=table)
    assert res.is_error and "the animation is written as a .gif file" in res.text
    run("simulate_dynamics", gravity=swing["gravity"], density=STEEL, duration=0.1, steps=5, csv=table, overwrite=True)
    assert os.path.getsize(table) < 1000


def test_outlines_of_solids(App):
    import Part

    from openfillet.tools.dynamics_tools import solid_outline

    assert solid_outline(Part.makeSphere(8, App.Vector(1, 2, 3)).Solids[0]) == {"sphere": [[1.0, 2.0, 3.0], 8.0]}
    wheel = solid_outline(Part.makeCylinder(15, 10, App.Vector(0, 0, 20), App.Vector(0, 1, 0)).Solids[0])
    assert sorted(wheel["rims"]) == [([0.0, 0.0, 20.0], [0.0, 1.0, 0.0], 15.0), ([0.0, 10.0, 20.0], [0.0, 1.0, 0.0], 15.0)]
    assert len(wheel["points"]) >= 16 and all(abs(math.hypot(p[0], p[2] - 20) - 15) < 1e-6 or abs(p[0]) < 1e-9
                                              for p in wheel["points"])
    block = solid_outline(Part.makeBox(1, 2, 3).Solids[0])
    assert block["rims"] == [] and sorted(block["points"])[0] == [0.0, 0.0, 0.0] and len(block["points"]) == 8


def test_joint_positions_are_on_the_scale_of_motion_study(App, doc, run, solver):
    """Joints made on faces: a motor moving a joint to a value leaves the part where motion_study puts
    it at that value."""
    import Part

    from test_assembly_freecad import local_element

    feature(doc, "Post", Part.makeCylinder(5, 20))
    feature(doc, "Arm", Part.makeBox(44, 6, 5, App.Vector(6, -3, 30)))
    feature(doc, "Rail", Part.makeBox(10, 10, 100, App.Vector(100, -5, 0)))
    feature(doc, "Car", Part.makeBox(30, 30, 20, App.Vector(150, -15, 0)))
    doc.recompute()
    run("create_assembly", label="Stage")
    post = run("add_part", source="Post")["added"]["name"]
    arm = run("add_part", source="Arm")["added"]["name"]
    rail = run("add_part", source="Rail", grounded=True)["added"]["name"]
    car = run("add_part", source="Car")["added"]["name"]

    def face(part, normal):
        return "%s:%s" % (part, local_element(doc.getObject(part), "Face", lambda f: (
            type(f.Surface).__name__ == "Plane" and f.normalAt(0, 0).isEqual(App.Vector(*normal), 1e-6))))

    hinge = run("add_joint", type="revolute", a=face(post, (0, 0, 1)), b=face(arm, (0, 0, -1)), label="Hinge",
                orientation="opposed")
    slide = run("add_joint", type="slider", a=face(rail, (1, 0, 0)), b=face(car, (-1, 0, 0)), label="Slide",
                orientation="opposed")
    for name, part, start, travel in (("Hinge", arm, hinge["position"]["angle"], 40.0),
                                      ("Slide", car, slide["position"]["length"], 25.0)):
        study = run("motion_study", joint=name, start=start, end=start + travel, steps=1)
        expected, = study["steps"][-1]["placements"]
        out = run("simulate_dynamics", gravity=[0, 0, 0], density=1000, duration=0.5, steps=10,
                  joints=[{"joint": name, "move_to": start + travel}])
        end = next(p for p in out["end_placements"] if p["part"] == part)
        assert end["position"] == pytest.approx(expected["position"], abs=1e-3)
        assert end["rotation_angle_deg"] == pytest.approx(expected["rotation_angle_deg"], abs=1e-3)
        moved = next(j for j in out["joints"] if j["joint"] == name)
        assert moved.get("angle", moved.get("travel"))["end"] == pytest.approx(start + travel, abs=1e-6)
