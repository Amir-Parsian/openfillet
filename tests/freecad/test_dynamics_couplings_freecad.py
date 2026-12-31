"""simulate_dynamics against a real FreeCAD (Assembly workbench, 1.0+): gears, belts, racks and screws
as couplings between joints, distance, parallel, perpendicular and angle joints, and the forces on one
part as loads for a stress analysis."""

import math

import pytest

from test_assembly_freecad import feature, has_solver, local_element

G = 9.80665
STEEL = 7850.0


@pytest.fixture
def solver(App, doc):
    if not has_solver(App):
        pytest.skip("this FreeCAD has no Assembly workbench")


def disc(radius, height=8.0):
    """Mass (kg) and inertia about its axis (kg m^2) of a steel disc (mm)."""
    mass = math.pi * radius ** 2 * height * STEEL * 1e-9
    return mass, 0.5 * mass * (radius * 1e-3) ** 2


def by(items, key, value):
    return next(item for item in items if item[key] == value)


# ----------------------------------------------------------------------
# gears and belts
# ----------------------------------------------------------------------

def wheels(App, doc, run, kind, apart):
    """A plate with a small wheel (r 10) on a revolute about Z through the origin and a large one (r 20)
    on a revolute about the axis of a hole in the plate ``apart`` mm along X, coupled by gears or a belt."""
    import Part

    feature(doc, "Plate", Part.makeBox(apart + 40, 40, 5, App.Vector(-20, -20, -5)).cut(
        Part.makeCylinder(2, 5, App.Vector(apart, 0, -5))))
    feature(doc, "Small", Part.makeCylinder(10, 8))
    feature(doc, "Large", Part.makeCylinder(20, 8), App.Placement(App.Vector(apart, 0, 0), App.Rotation()))
    doc.recompute()
    run("create_assembly", label="Drive")
    plate = run("add_part", source="Plate")["added"]["name"]
    small = run("add_part", source="Small")["added"]["name"]
    large = run("add_part", source="Large")["added"]["name"]
    run("add_joint", type="revolute", a=plate, b=small, label="Motor")
    hole = local_element(doc.getObject("Plate"), "Edge", lambda e: type(e.Curve).__name__ == "Circle"
                         and abs(e.Curve.Radius - 2) < 1e-9 and e.BoundBox.ZMin > -1)
    run("add_joint", type="revolute", a="%s:%s" % (plate, hole), b=large, orientation="aligned", label="Output")
    run("add_joint", type=kind, a=small, b=large, radius=10, radius_b=20, label="Coupling")
    return plate, small, large


@pytest.mark.parametrize("kind, apart", [("gears", 30), ("gears", 80), ("belt", 80)])
def test_a_torque_on_one_wheel_turns_both(App, doc, run, solver, kind, apart):
    if tuple(int(v) for v in App.Version()[:2]) < (1, 1):
        pytest.skip("FreeCAD 1.0 has no working gear or belt joints")
    plate, small, large = wheels(App, doc, run, kind, apart)
    i1, i2 = disc(10)[1], disc(20)[1]
    torque, t = 1e-3, 0.1
    out = run("simulate_dynamics", gravity=[0, 0, 0], density=STEEL, duration=t, steps=20,
              joints=[{"joint": "Motor", "torque": torque}])
    # the large wheel's inertia, seen from the small one, is a quarter of it: half the speed, squared
    alpha = torque / (i1 + i2 / 4.0)
    motor, output = by(out["joints"], "joint", "Motor"), by(out["joints"], "joint", "Output")
    sense = -1.0 if kind == "gears" else 1.0  # gears reverse the turn, a belt keeps it
    assert motor["angle"]["end_speed"] == pytest.approx(math.degrees(alpha * t), rel=1e-3)
    assert output["angle"]["end_speed"] == pytest.approx(sense * math.degrees(alpha * t) / 2.0, rel=1e-3)
    assert output["angle"]["end"] == pytest.approx(sense * motor["angle"]["end"] / 2.0, rel=1e-3)
    coupling, = out["couplings"]
    assert (coupling["coupling"], coupling["type"], coupling["ratio"]) == ("Coupling", kind, sense * 0.5)
    assert coupling["between"] == [doc.getObject(small).Label, doc.getObject(large).Label]
    # what goes through: the torque that speeds the large wheel up, and at its rim the force that gives it
    through = i2 * alpha / 2.0
    assert abs(coupling["torque_on_Output_Nm"]["end"]) == pytest.approx(through, rel=1e-3)
    assert abs(coupling["torque_on_Motor_Nm"]["end"]) == pytest.approx(through / 2.0, rel=1e-3)
    force = coupling["tooth_force_N" if kind == "gears" else "belt_pull_N"]
    assert force["end"] == pytest.approx(through / 0.020, rel=1e-3) and force["rms"] == pytest.approx(force["end"], rel=1e-3)
    # the energy of the two wheels is what the torque put in (the angle runs one time step ahead of
    # the speed, which is 1 % of this run)
    assert out["energy_J"]["kinetic"]["end"] == pytest.approx(0.5 * (i1 + i2 / 4.0) * (alpha * t) ** 2, rel=1e-3)
    assert out["energy_J"]["kinetic"]["end"] == pytest.approx(torque * math.radians(motor["angle"]["end"]), rel=0.012)
    if apart == 30:
        # the pitch circles touch: the teeth push on both wheels there, and the bearings hold against it
        assert "pitch circles touch" in coupling["acts"]
        assert motor["force_N"]["end"] == pytest.approx(through / 0.020, rel=1e-3)
        assert output["force_N"]["end"] == pytest.approx(through / 0.020, rel=1e-3)
        assert "notes" not in out
    else:
        assert "leave out" in coupling["acts"] and motor["force_N"]["end"] == pytest.approx(0.0, abs=1e-9)
        if kind == "gears":
            assert "do not add up to the distance between its axes (80 mm)" in out["notes"][0]
    assert out["restored"] is True


def test_a_motor_through_gears_and_two_motors_on_one_train(App, doc, run, solver):
    if tuple(int(v) for v in App.Version()[:2]) < (1, 1):
        pytest.skip("FreeCAD 1.0 has no working gear or belt joints")
    wheels(App, doc, run, "gears", 30)
    i1, i2 = disc(10)[1], disc(20)[1]
    # the motor speeds up to 360 deg/s in 0.1 s against both wheels, then against nothing; a load on the
    # output comes back at half its size
    out = run("simulate_dynamics", gravity=[0, 0, 0], density=STEEL, duration=0.2, steps=40,
              joints=[{"joint": "Motor", "speed": 360, "ramp": 0.1}, {"joint": "Output", "torque": 0.02}])
    drive = by(out["joints"], "joint", "Motor")["angle"]["drive_torque_Nm"]
    alpha = math.radians(360) / 0.1
    assert abs(drive["end"]) == pytest.approx(0.02 / 2.0, rel=1e-3)
    # the ramp is smooth: half way up it speeds up one and a half times as fast as on average
    assert abs(drive["peak"]) == pytest.approx(0.02 / 2.0 + 1.5 * (i1 + i2 / 4.0) * alpha, rel=2e-3)
    assert by(out["joints"], "joint", "Output")["angle"]["end_speed"] == pytest.approx(-180.0, abs=1e-3)
    res = run.raw("simulate_dynamics", gravity=[0, 0, 0], density=STEEL, duration=0.1,
                  joints=[{"joint": "Motor", "speed": 360}, {"joint": "Output", "speed": 90}])
    assert res.is_error and "Motor and Output are both driven" in res.text and "drive one of them" in res.text
    # without the coupling the output stays where it is
    out = run("simulate_dynamics", gravity=[0, 0, 0], density=STEEL, duration=0.1, steps=10,
              joints=[{"joint": "Motor", "speed": 360}], ignore_joints=["Coupling"])
    assert "couplings" not in out and by(out["joints"], "joint", "Output")["angle"]["end"] == 0.0
    res = run.raw("simulate_dynamics", gravity=[0, 0, 0], density=STEEL, duration=0.1, ignore_joints=["Output"])
    assert res.is_error and "Coupling couples Output, which is in ignore_joints" in res.text


def planetary(App, doc, run):
    """A planetary train about Z: a sun (r 10) and a carrier arm on revolutes to the plate, a planet (r 5)
    on a revolute about the arm's pin at (15, 0), and a ring (r 20) fixed to the plate. The gears joint
    meshes the sun and planet; a belt joint stands in for the internal mesh of planet and ring."""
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
    return names


def test_a_planetary_train_turns_its_carrier_a_third_as_fast(App, doc, run, solver):
    if tuple(int(v) for v in App.Version()[:2]) < (1, 1):
        pytest.skip("FreeCAD 1.0 has no working gear or belt joints")
    names = planetary(App, doc, run)
    torque, t = 2e-4, 0.1
    out = run("simulate_dynamics", density=STEEL, duration=t, steps=20, time_step=0.25,
              joints=[{"joint": "Input", "torque": torque}])
    sun, arm, pin = (by(out["joints"], "joint", name)["angle"] for name in ("Input", "ArmShaft", "PlanetPin"))
    # ring fixed: the carrier turns rs / (rs + rr) of the sun, and the planet rr / rp of that backwards on its pin
    assert arm["end"] == pytest.approx(sun["end"] / 3.0, rel=1e-3) and pin["end"] == pytest.approx(-4.0 * arm["end"], rel=1e-3)
    # what the sun has to speed up: itself, the arm with the planet on it, and the planet's own spin
    solid, = doc.getObject("Arm").Shape.Solids
    arm_inertia = solid.MatrixOfInertia.A33 * STEEL * 1e-15 + solid.Volume * STEEL * 1e-9 * (
        solid.CenterOfMass.x ** 2 + solid.CenterOfMass.y ** 2) * 1e-6
    i_sun, (m_planet, i_planet) = disc(10)[1], disc(5)
    seen = i_sun + (arm_inertia + m_planet * 0.015 ** 2) / 9.0 + i_planet * (1.0 / 3.0 - 4.0 / 3.0) ** 2
    assert sun["end_speed"] == pytest.approx(math.degrees(torque / seen * t), rel=2e-3)
    sun_mesh, ring_mesh = (by(out["couplings"], "coupling", name) for name in ("SunMesh", "RingMesh"))
    assert (sun_mesh["type"], ring_mesh["type"]) == ("gears", "belt")
    assert sun_mesh["relative_to"] == doc.getObject(names["Arm"]).Label
    assert "pitch circles touch" in sun_mesh["acts"] and "pitch circles touch" in ring_mesh["acts"]
    # the sun's teeth carry the torque that is left after its own inertia
    left = torque - i_sun * torque / seen
    assert sun_mesh["tooth_force_N"]["end"] == pytest.approx(left / 0.010, rel=2e-3)
    assert out["held"] == [doc.getObject(names["Plate"]).Label, doc.getObject(names["Ring"]).Label]
    res = run.raw("simulate_dynamics", density=STEEL, duration=0.1,
                  joints=[{"joint": "Input", "speed": 90}, {"joint": "ArmShaft", "speed": 90}])
    assert res.is_error and "Input and ArmShaft are both driven" in res.text and "drive one of them" in res.text


def test_bevel_gears_turn_a_wheel_about_another_axis(App, doc, run, solver):
    """A pinion (r 10) turning about X in a bracket meshes a wheel (r 20) turning about Z; their axes meet."""
    import Part

    if tuple(int(v) for v in App.Version()[:2]) < (1, 1):
        pytest.skip("FreeCAD 1.0 has no working gear joints")
    bracket = Part.makeBox(5, 20, 30, App.Vector(38, -10, 0)).cut(
        Part.makeCylinder(2, 5, App.Vector(38, 0, 20), App.Vector(1, 0, 0)))
    feature(doc, "Plate", Part.makeBox(100, 100, 5, App.Vector(-50, -50, -5)).fuse(bracket))
    feature(doc, "Wheel", Part.makeCylinder(20, 8))
    feature(doc, "Pinion", Part.makeCylinder(10, 8, App.Vector(30, 0, 20), App.Vector(1, 0, 0)))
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
    run("add_joint", type="gears", a="%s:%s" % (n["Pinion"], circle("Pinion", 10, lambda b: b.XMax < 30.5)),
        b="%s:%s" % (n["Wheel"], circle("Wheel", 20, lambda b: b.ZMin > 7.5)), radius=10, radius_b=20, label="Mesh")
    study = run("motion_study", joint="Motor", end=40, relative=True, steps=1)
    i1, i2 = disc(10)[1], disc(20)[1]
    torque, t = 1e-3, 0.1
    out = run("simulate_dynamics", gravity=[0, 0, 0], density=STEEL, duration=t, steps=10,
              joints=[{"joint": "Motor", "torque": torque}])
    alpha = torque / (i1 + i2 / 4.0)
    motor, output = by(out["joints"], "joint", "Motor"), by(out["joints"], "joint", "Output")
    assert motor["angle"]["end_speed"] == pytest.approx(math.degrees(alpha * t), rel=1e-3)
    assert abs(output["angle"]["end_speed"]) == pytest.approx(math.degrees(alpha * t) / 2.0, rel=1e-3)
    mesh, = out["couplings"]
    assert mesh["tooth_force_N"]["end"] == pytest.approx(i2 * alpha / 2.0 / 0.020, rel=1e-3)
    assert "leave out" in mesh["acts"]  # as torques: the bearings of bevel gears also carry thrust it cannot know
    # and the wheel turns the way motion_study turns it
    moved = run("simulate_dynamics", gravity=[0, 0, 0], density=STEEL, duration=0.2, steps=4,
                joints=[{"joint": "Motor", "move_to": study["steps"][-1]["angle"]}])
    expected = {p["part"]: p for p in study["steps"][-1]["placements"]}[n["Wheel"]]
    end = by(moved["end_placements"], "part", n["Wheel"])
    assert end["rotation_angle_deg"] == pytest.approx(expected["rotation_angle_deg"], abs=1e-3)
    assert end["rotation_axis"] == pytest.approx(expected["rotation_axis"], abs=1e-6)


# ----------------------------------------------------------------------
# a screw and a rack
# ----------------------------------------------------------------------

@pytest.mark.parametrize("hand", ["right", "left"])
def test_a_worm_turns_its_wheel_the_way_its_thread_says(App, doc, run, solver, hand):
    """A worm (1 start) turning about X beside a wheel (30 teeth) turning about Z: axes that cross without
    meeting, so the radii only give the ratio."""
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
        b="%s:%s" % (n["Worm"], circle("Worm", 5, lambda b: b.XMin > 14.5)), orientation="aligned", label="Motor")
    run("add_joint", type="gears", a="%s:%s" % (n["Worm"], circle("Worm", 5, lambda b: b.XMax < -14.5)),
        b="%s:%s" % (n["Wheel"], circle("Wheel", 20, lambda b: b.ZMin > 23.5)), radius=1, radius_b=30, hand=hand,
        label="Mesh")
    study = run("motion_study", joint="Motor", end=150, relative=True, steps=1)
    # a torque on the worm: the wheel turns a thirtieth as fast, so a 900th of its inertia is felt
    worm = math.pi * 25 * 30 * STEEL * 1e-9 * 0.5 * 0.005 ** 2
    wheel = math.pi * 400 * 24 * STEEL * 1e-9 * 0.5 * 0.020 ** 2
    torque, t = 1e-4, 0.1
    out = run("simulate_dynamics", gravity=[0, 0, 0], density=STEEL, duration=t, steps=10,
              joints=[{"joint": "Motor", "torque": torque}])
    alpha = torque / (worm + wheel / 900.0)
    motor, output = by(out["joints"], "joint", "Motor"), by(out["joints"], "joint", "Output")
    assert motor["angle"]["end_speed"] == pytest.approx(math.degrees(alpha * t), rel=1e-3)
    assert abs(output["angle"]["end_speed"]) == pytest.approx(math.degrees(alpha * t) / 30.0, rel=1e-3)
    mesh, = out["couplings"]
    assert abs(mesh["torque_on_Output_Nm"]["end"]) == pytest.approx(wheel * alpha / 30.0, rel=1e-3)
    assert abs(mesh["torque_on_Motor_Nm"]["end"]) == pytest.approx(wheel * alpha / 900.0, rel=1e-3)
    # the radii of a worm drive are its teeth, not where they touch: no tooth force is made up from them
    assert "tooth_force_N" not in mesh and "leave out" in mesh["acts"] and "notes" not in out
    # and the wheel ends where motion_study puts it for the same turn of the worm
    moved = run("simulate_dynamics", gravity=[0, 0, 0], density=STEEL, duration=0.2, steps=4,
                joints=[{"joint": "Motor", "move_to": study["steps"][-1]["angle"]}])
    expected = {p["part"]: p for p in study["steps"][-1]["placements"]}[n["Wheel"]]
    end = by(moved["end_placements"], "part", n["Wheel"])
    assert end["rotation_angle_deg"] == pytest.approx(expected["rotation_angle_deg"], abs=1e-3) == pytest.approx(5.0, abs=1e-3)
    assert end["rotation_axis"] == pytest.approx(expected["rotation_axis"], abs=1e-6)


def test_a_screw_lifts_its_nut_by_the_lead(App, doc, run, solver):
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
    run("add_joint", type="slider", a=frame, b=nut, label="Guide")
    run("add_joint", type="screw", a=screw, b=nut, pitch=2, label="Lead")
    weight = (30 * 16 * 8 - math.pi * 16 * 8) * STEEL * 1e-9 * G
    # half a turn in half a second: the nut ends where FreeCAD's own solver puts it for that angle
    study = run("motion_study", joint="Spin", end=180, relative=True, steps=1, objects=[frame])
    expected = {p["part"]: p for p in study["steps"][-1]["placements"]}[nut]
    out = run("simulate_dynamics", density=STEEL, duration=0.5, steps=20, joints=[{"joint": "Spin", "speed": 360}])
    end = by(out["end_placements"], "part", nut)
    assert end["position"] == pytest.approx(expected["position"], abs=1e-3)
    assert abs(end["position"][2]) == pytest.approx(1.0, abs=1e-3)  # half the 2 mm lead
    spin, guide = by(out["joints"], "joint", "Spin"), by(out["joints"], "joint", "Guide")
    assert abs(guide["travel"]["end_speed"]) == pytest.approx(2.0, rel=1e-6)  # mm/s: one lead a second
    # at a steady speed the motor holds the nut's weight through the thread: F * lead / (2 pi)
    torque = weight * 0.002 / (2 * math.pi)
    assert abs(spin["angle"]["drive_torque_Nm"]["end"]) == pytest.approx(torque, rel=1e-3)
    # going down the weight drives the motor, going up the motor lifts it: work = -/+ weight * height
    down = end["position"][2] < 0
    assert spin["angle"]["drive_work_J"] == pytest.approx((-1 if down else 1) * weight * 0.001, rel=0.01)
    lead, = out["couplings"]
    assert (lead["coupling"], lead["type"], lead["lead_mm"]) == ("Lead", "screw", 2.0)
    assert abs(lead["thread_force_N"]["end"]) == pytest.approx(weight, rel=1e-3)
    assert abs(lead["torque_Nm"]["end"]) == pytest.approx(torque, rel=1e-3)
    # the guide keeps the nut from turning with the screw
    assert guide["moment_Nm"]["end"] == pytest.approx(torque, rel=1e-3)
    # let go, the weight turns the screw: the screw's inertia counts (2 pi / lead)^2 times
    out = run("simulate_dynamics", density=STEEL, duration=0.2, steps=20)
    mass, i_screw = weight / G, 0.5 * math.pi * 16 * 60 * STEEL * 1e-9 * 0.004 ** 2
    fall = weight / (mass + i_screw * (2 * math.pi / 0.002) ** 2)
    assert by(out["joints"], "joint", "Guide")["travel"]["end_speed"] == pytest.approx(-fall * 0.2 * 1000, rel=2e-3)
    assert out["energy_J"]["total_change"] == pytest.approx(0.0, abs=0.02 * out["energy_J"]["kinetic"]["end"])
    # driving both ends of the thread is refused
    res = run.raw("simulate_dynamics", density=STEEL, duration=0.1,
                  joints=[{"joint": "Spin", "speed": 360}, {"joint": "Guide", "speed": 1}])
    assert res.is_error and "Spin and Guide are both driven" in res.text


def test_a_weight_on_a_rack_turns_the_pinion(App, doc, run, solver):
    """A pinion (r 10) about Z at the origin and a rack along X on its +Y side, on a rail; gravity along
    -X pulls the rack past the pinion."""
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
    rack = 8 * 6 * 100 * STEEL * 1e-9
    m_pinion, i_pinion = disc(10)
    t = 0.1
    out = run("simulate_dynamics", gravity=[-G, 0, 0], density=STEEL, duration=t, steps=20)
    # like a weight on a string round a wheel: a = m g / (m + I / r^2)
    a = rack * G / (rack + i_pinion / 0.010 ** 2)
    guide, motor = by(out["joints"], "joint", "Guide"), by(out["joints"], "joint", "Motor")
    assert abs(guide["travel"]["end_speed"]) == pytest.approx(a * t * 1000, rel=1e-3)
    assert abs(motor["angle"]["end_speed"]) == pytest.approx(math.degrees(a * t / 0.010), rel=1e-3)
    assert by(out["end_placements"], "part", n["Rack"])["position"][0] < 0  # the way gravity pulls
    mesh, = out["couplings"]
    assert mesh["type"] == "rack and pinion"
    # rack travel per degree of the pinion, as motion_study has it
    assert guide["travel"]["end"] / motor["angle"]["end"] == pytest.approx(mesh["ratio"], rel=1e-3)
    assert abs(mesh["ratio"]) == pytest.approx(math.radians(1) * 10, rel=1e-6)
    # the teeth hold the rack back with m (g - a), and the pinion's bearing carries that and its weight
    assert mesh["rack_force_N"]["end"] == pytest.approx(rack * (G - a), rel=1e-3)
    assert "pitch circles touch" in mesh["acts"]
    assert motor["force_N"]["end"] == pytest.approx(rack * (G - a) + m_pinion * G, rel=1e-3)
    assert out["energy_J"]["total_change"] == pytest.approx(0.0, abs=0.02 * out["energy_J"]["kinetic"]["end"])


# ----------------------------------------------------------------------
# distance, parallel, perpendicular and angle joints
# ----------------------------------------------------------------------

BLOCK = 20 * 20 * 10 * STEEL * 1e-9  # kg


def two_boxes(App, doc, run):
    """A grounded slab (40 x 40 x 10) and a block (20 x 20 x 10) above it, turned out of line."""
    import Part

    feature(doc, "A", Part.makeBox(40, 40, 10))
    feature(doc, "B", Part.makeBox(20, 20, 10), App.Placement(App.Vector(5, 7, 30), App.Rotation(App.Vector(1, 1, 0), 20)))
    doc.recompute()
    run("create_assembly", label="Pair")
    return run("add_part", source="A")["added"]["name"], run("add_part", source="B")["added"]["name"]


def flat(App, doc, part, normal):
    return "%s:%s" % (part, local_element(doc.getObject(part), "Face", lambda f: (
        type(f.Surface).__name__ == "Plane" and f.normalAt(0, 0).isEqual(App.Vector(*normal), 1e-6))))


def frames(doc, label):
    """The two coordinate systems of a joint, in document coordinates."""
    from openfillet.tools import assembly_api as api

    asm = doc.getObject("Assembly")
    joint, = [j for j in api.joints(asm) if j.Label == label]
    return [api.jcs_global(asm, joint, side) for side in (1, 2)]


def z_axes(App, doc, label):
    return [frame.Rotation.multVec(App.Vector(0, 0, 1)) for frame in frames(doc, label)]


def test_a_block_rests_and_slides_on_a_distance_joint_between_two_faces(App, doc, run, solver):
    a, b = two_boxes(App, doc, run)
    run("add_joint", type="distance", a=flat(App, doc, a, (0, 0, 1)), b=flat(App, doc, b, (0, 0, -1)), offset=7, label="Gap")
    start = doc.getObject(b).Placement.Base
    out = run("simulate_dynamics", density=STEEL, duration=0.2, steps=20,
              forces=[{"part": b, "force": [0.01, 0, 0]}])
    gap, = out["joints"]
    assert (gap["joint"], gap["type"], gap["holds"]) == ("Gap", "distance", "two faces parallel and 7 mm apart")
    # the joint carries the block's weight, and lets it slide: x = F t^2 / 2 m
    assert gap["force_N"]["end"] == pytest.approx(BLOCK * G, rel=1e-3)
    block, = out["moving"]
    assert block["moved_mm"] == pytest.approx(0.5 * 0.01 / BLOCK * 0.2 ** 2 * 1000, rel=0.01)
    assert block["turned_deg"] == pytest.approx(0.0, abs=1e-6)
    end, = out["end_placements"]
    assert end["position"][1:] == pytest.approx([start.y, start.z], abs=1e-6) and end["position"][0] > start.x
    assert out["restored"] is True


def test_a_block_swings_on_a_distance_joint_between_two_corners(App, doc, run, solver):
    a, b = two_boxes(App, doc, run)
    run("add_joint", type="distance", a="%s:Vertex8" % a, b="%s:Vertex1" % b, offset=7, label="String")
    on_slab, on_block = (frame.Base for frame in frames(doc, "String"))
    assert on_slab.distanceToPoint(on_block) == pytest.approx(7.0, abs=1e-6)
    corner = doc.getObject(b).Placement.inverse().multVec(on_block)  # in the block's own coordinates
    out = run("simulate_dynamics", density=STEEL, duration=0.3, steps=30)
    string, = out["joints"]
    assert string["holds"] == "the distance between two points (7 mm)" and string["force_N"]["peak"] > 0.1 * BLOCK * G
    # where the block ended, its corner is still 7 mm from the slab's, and no energy is lost
    end, = out["end_placements"]
    there = App.Placement(App.Vector(*end["position"]), App.Rotation(App.Vector(*end["rotation_axis"]),
                                                                    end["rotation_angle_deg"])).multVec(corner)
    assert there.distanceToPoint(on_slab) == pytest.approx(7.0, abs=0.02)
    assert out["moving"][0]["moved_mm"] > 1.0
    assert out["energy_J"]["total_change"] == pytest.approx(0.0, abs=0.02 * out["energy_J"]["kinetic"]["peak"])


@pytest.mark.parametrize("kind", ["parallel", "perpendicular", "angle"])
def test_axes_are_held_against_a_torque(App, doc, run, solver, kind):
    a, b = two_boxes(App, doc, run)
    more = {"angle": 30} if kind == "angle" else {}
    run("add_joint", type=kind, a=flat(App, doc, a, (0, 0, 1)), b=flat(App, doc, b, (0, 0, -1)), label="Hold", **more)
    z1, z2 = z_axes(App, doc, "Hold")
    between = math.degrees(z1.getAngle(z2))
    assert (min(between, 180 - between) if kind == "parallel" else between) == pytest.approx(
        {"parallel": 0, "perpendicular": 90, "angle": 30}[kind], abs=1e-4)
    if kind == "parallel":
        # tilting is held, turning about the common axis is free: w = T t / I
        torque, held, spin = [3e-4, -4e-4, 1e-4], 5e-4, 1e-4
    else:
        # only the angle between the two axes is held: a torque about the line across both
        across = z1.cross(z2).normalize()
        torque, held, spin = [1e-4 * c for c in across], 1e-4, 0.0
    out = run("simulate_dynamics", gravity=[0, 0, 0], density=STEEL, duration=0.1, steps=10,
              forces=[{"part": b, "torque": torque}])
    hold, = out["joints"]
    assert hold["type"] == kind and hold["moment_Nm"]["end"] == pytest.approx(held, rel=1e-3)
    assert hold["force_N"]["peak"] == pytest.approx(0.0, abs=1e-9)
    assert hold["holds"] == ("two axes parallel" if kind == "parallel" else "the angle between two axes (%d deg)"
                             % (90 if kind == "perpendicular" else 30))
    inertia = BLOCK * (20 ** 2 + 20 ** 2) / 12.0 * 1e-6
    block, = out["moving"]
    assert block.get("max_spin_deg_s", 0.0) == pytest.approx(math.degrees(spin / inertia * 0.1), rel=1e-3, abs=1e-6)
    if kind != "parallel":
        # about the slab's axis the block turns freely (at 30 degrees it is not turning about one of its own
        # axes, so the joint has to keep it from wobbling; at 90 degrees it has nothing to do)
        out = run("simulate_dynamics", gravity=[0, 0, 0], density=STEEL, duration=0.1, steps=10,
                  forces=[{"part": b, "torque": [0, 0, 1e-4]}])
        assert out["moving"][0]["max_spin_deg_s"] > 100
        assert kind == "angle" or "moment_Nm" not in out["joints"][0]


def test_distance_joints_the_simulation_does_not_know_are_refused_by_name(App, doc, run, solver):
    import Part

    feature(doc, "A", Part.makeBox(40, 40, 10))
    feature(doc, "Pin", Part.makeCylinder(4, 30, App.Vector(60, 0, 20), App.Vector(1, 0, 0)))
    doc.recompute()
    run("create_assembly", label="Pair")
    a = run("add_part", source="A")["added"]["name"]
    pin = run("add_part", source="Pin")["added"]["name"]
    side = local_element(doc.getObject("Pin"), "Face", lambda f: type(f.Surface).__name__ == "Cylinder")
    made = run.raw("add_joint", type="distance", a=flat(App, doc, a, (0, 0, 1)), b="%s:%s" % (pin, side), offset=5,
                   label="Rest")
    if made.is_error:
        pytest.skip("this FreeCAD does not make that joint")
    name = doc.getObject("Assembly").Document.getObjectsByLabel("Rest")[0].Name
    res = run.raw("simulate_dynamics", density=STEEL, duration=0.1)
    assert res.is_error
    assert "Rest is a distance joint between a flat face and a cylinder, which the simulation cannot follow" in res.text
    assert "ignore_joints=['%s']" % name in res.text
    out = run("simulate_dynamics", density=STEEL, duration=0.1, steps=5, ignore_joints=["Rest"])
    assert out["joints_ignored"] == ["Rest"] and "joints" not in out


# ----------------------------------------------------------------------
# the forces on one part, for a stress analysis
# ----------------------------------------------------------------------

@pytest.fixture
def pendulum(App, doc, run, solver):
    """A steel arm (x -6..50, 12 wide, 5 thick) with a 6 mm hole at the origin, on a revolute joint between
    the rim of that hole and the top of a post. Gravity along -Y: released level, it swings down."""
    import Part

    feature(doc, "Post", Part.makeCylinder(5, 20))
    feature(doc, "Arm", Part.makeBox(56, 12, 5, App.Vector(-6, -6, 20)).cut(Part.makeCylinder(3, 5, App.Vector(0, 0, 20))))
    doc.recompute()
    run("create_assembly", label="Swing")
    post = run("add_part", source="Post")["added"]["name"]
    arm = run("add_part", source="Arm")["added"]["name"]
    top = local_element(doc.getObject("Post"), "Edge", lambda e: type(e.Curve).__name__ == "Circle" and e.BoundBox.ZMin > 19)
    rim = local_element(doc.getObject("Arm"), "Edge", lambda e: type(e.Curve).__name__ == "Circle" and e.BoundBox.ZMax < 21)
    run("add_joint", type="revolute", a="%s:%s" % (post, top), b="%s:%s" % (arm, rim), orientation="aligned", label="Hinge")
    assert doc.getObject(arm).Placement.Base.Length < 1e-6  # nothing moved
    area, hole = 56 * 12.0, math.pi * 9
    mass = (area - hole) * 5 * STEEL * 1e-9
    reach = 22 * area / (area - hole)  # mm from the hinge to the centre of mass
    about = (area * ((56 ** 2 + 12 ** 2) / 12.0 + 22 ** 2) - hole * 4.5) / (area - hole)  # I / m about the hinge, mm^2
    return {"post": post, "arm": arm, "mass": mass, "reach": reach, "about": about,
            "bore": local_element(doc.getObject("Arm"), "Face", lambda f: type(f.Surface).__name__ == "Cylinder"),
            "side": local_element(doc.getObject("Post"), "Face", lambda f: type(f.Surface).__name__ == "Cylinder")}


def test_the_loads_on_a_swinging_arm_at_the_bottom_of_its_swing(App, doc, run, pendulum):
    from openfillet.tools import fem_tools

    m, d, k2 = pendulum["mass"], pendulum["reach"], pendulum["about"]
    out = run("simulate_dynamics", gravity=[0, -G, 0], density=STEEL, duration=0.25, steps=50, loads_on=pendulum["arm"])
    loads, args = out["part_loads"], out["analyze_stress_arguments"]
    # the hinge force is largest straight down: it carries the weight and turns the arm round, m (g + w^2 d)
    spin2 = 2 * G * 1000 * d / k2  # w^2 from the energy
    assert loads["part"] == doc.getObject(pendulum["arm"]).Label and "largest joint force" in loads["moment"]
    assert loads["mass_kg"] == pytest.approx(m, rel=1e-4)
    assert loads["centre_of_mass_mm"] == pytest.approx([d, 0, 22.5], abs=1e-3)
    assert loads["at_s"] == pytest.approx(out["joints"][0]["force_N"]["at_s"], abs=0.006)
    hinge, = loads["loads"]
    force = m * (G + spin2 * d * 1e-3)
    assert hinge["from"] == "Hinge (revolute joint to %s)" % doc.getObject(pendulum["post"]).Label
    assert hinge["size_N"] == pytest.approx(force, rel=2e-3)
    assert out["joints"][0]["force_N"]["peak"] == pytest.approx(force, rel=5e-3)  # a mean over one sample
    # in the arm's own coordinates, where it lies along +X: the hinge pulls it back along -X, gravity points
    # along +X (to within the time step: the arm is at most half a step from straight down)
    assert hinge["force_N"] == pytest.approx([-force, 0, 0], abs=5e-3 * force)
    assert hinge["at_mm"] == pytest.approx([0, 0, 20], abs=0.01) and hinge["faces"] == [pendulum["bore"]]
    # the joint sits on the lower rim of the bore, 2.5 mm under the middle of the arm, where the weight and the
    # pull of the swing act: the hinge keeps the arm from tipping over with a moment of 2.5 mm times its force
    assert hinge["moment_Nm"] == pytest.approx([0, -0.0025 * force, 0], abs=0.02 * 0.0025 * force)
    assert loads["gravity_m_s2"] == pytest.approx([G, 0, 0], abs=0.015 * G)
    assert loads["acceleration_m_s2"] == pytest.approx([-spin2 * d * 1e-3, 0, 0], abs=0.15)
    assert loads["angular_velocity_deg_s"] == pytest.approx([0, 0, -math.degrees(math.sqrt(spin2))], rel=2e-3, abs=1e-6)
    balance = loads["balance"]
    assert balance["balanced"] is True and balance["off_percent"] < 0.01
    assert balance["mass_times_acceleration_N"] == pytest.approx([-m * spin2 * d * 1e-3, 0, 0], abs=0.01 * force)
    assert "the part's own coordinates" in loads["frame"]
    # the same as arguments for analyze_stress
    load, tip = args["loads"]
    assert tip == {"faces": [pendulum["bore"]], "moment": pytest.approx(hinge["moment_Nm"], rel=1e-3, abs=1e-9)}
    assert args["object"] == pendulum["arm"] and args["inertia_relief"] is True and args["gravity"] is True
    assert load["faces"] == [pendulum["bore"]] and load["force"] == pytest.approx(force, rel=2e-3)
    assert load["direction"] == pytest.approx([-1, 0, 0], abs=5e-3) and load["point"] == pytest.approx([0, 0, 20], abs=0.01)
    assert args["gravity_direction"] == pytest.approx([1, 0, 0], abs=0.015)
    assert args["rotation"]["rpm"] == pytest.approx(math.sqrt(spin2) * 60 / (2 * math.pi), rel=2e-3)
    assert args["rotation"]["axis"] == pytest.approx([0, 0, -1], abs=1e-6)
    assert args["rotation"]["point"] == pytest.approx([d, 0, 22.5], abs=1e-3)
    # those coordinates are the ones analyze_stress takes the part in: the face named is the bore, its axis
    # goes through the point of the load, and the solid's centre of mass is the point of the rotation
    solid = fem_tools.solid_of(doc.getObject(pendulum["arm"]))
    bore = solid.Faces[int(load["faces"][0][4:]) - 1]
    assert type(bore.Surface).__name__ == "Cylinder" and bore.Surface.Radius == pytest.approx(3.0)
    assert bore.Surface.Axis.cross(App.Vector(*load["point"]) - bore.Surface.Center).Length < 0.01
    assert list(solid.Solids[0].CenterOfMass) == pytest.approx(args["rotation"]["point"], abs=1e-3)
    assert out["restored"] is True

    # at the moment of release instead: the arm starts to fall about the hinge, which carries what is left
    out = run("simulate_dynamics", gravity=[0, -G, 0], density=STEEL, duration=0.05, steps=10, loads_on="Arm", loads_at=0)
    loads, args = out["part_loads"], out["analyze_stress_arguments"]
    assert loads["moment"].startswith("the time asked for") and loads["at_s"] == pytest.approx(0.001)
    left = m * G * (1 - d * d / k2)
    assert loads["loads"][0]["force_N"] == pytest.approx([0, left, 0], abs=2e-3 * left)
    assert loads["acceleration_m_s2"] == pytest.approx([0, -G * d * d / k2, 0], abs=0.02)
    assert loads["angular_acceleration_deg_s2"] == pytest.approx([0, 0, -math.degrees(G * 1000 * d / k2)], rel=2e-3, abs=1e-3)
    assert loads["balance"]["balanced"] is True
    assert args["gravity"] is True and args["gravity_direction"] == pytest.approx([0, -1, 0], abs=1e-3)
    assert "rotation" not in args and args["inertia_relief"] is True
    res = run.raw("simulate_dynamics", gravity=[0, -G, 0], density=STEEL, duration=0.05, loads_on="Arm", loads_at=2)
    assert res.is_error and "loads_at (2 s) is outside the run" in res.text
    res = run.raw("simulate_dynamics", gravity=[0, -G, 0], density=STEEL, duration=0.05, loads_at=0.01)
    assert res.is_error and "loads_at needs loads_on" in res.text
    res = run.raw("simulate_dynamics", gravity=[0, -G, 0], density=STEEL, duration=0.05, loads_on="Elbow")
    assert res.is_error and "no part named 'Elbow'" in res.text


def test_the_loads_on_the_post_that_carries_the_arm(App, doc, run, pendulum):
    m, d, k2 = pendulum["mass"], pendulum["reach"], pendulum["about"]
    out = run("simulate_dynamics", gravity=[0, -G, 0], density=STEEL, duration=0.25, steps=50, loads_on="Post")
    loads, args = out["part_loads"], out["analyze_stress_arguments"]
    force = m * (G + 2 * G * d * d / k2)
    hinge, = loads["loads"]
    # the post is not turned, so its coordinates are the document's: the arm pulls it down
    # (to within the time step: the arm is at most half a step from straight down)
    assert hinge["force_N"] == pytest.approx([0, -force, 0], abs=0.015 * force) and hinge["at_mm"] == pytest.approx([0, 0, 20], abs=0.01)
    assert hinge["faces"] == [pendulum["side"]] and "balance" not in loads
    assert "is held in place" in loads["notes"][0] and "Fix the faces that hold it" in loads["notes"][0]
    assert args["object"] == pendulum["post"] and "inertia_relief" not in args and "rotation" not in args
    assert args["loads"] == [{"faces": [pendulum["side"]], "force": pytest.approx(force, rel=2e-3),
                              "direction": pytest.approx([0, -1, 0], abs=0.015), "point": pytest.approx([0, 0, 20], abs=0.01)},
                             {"faces": [pendulum["side"]],
                              "moment": pytest.approx([0.0025 * force, 0, 0], abs=0.02 * 0.0025 * force)}]
    assert args["gravity"] is True and args["gravity_direction"] == pytest.approx([0, -1, 0])


def test_analyze_stress_takes_the_loads_of_a_held_part_as_they_come(App, doc, run, pendulum):
    """The arguments go into analyze_stress unchanged (with a support and a material): what the
    support then carries is the force the simulation found."""
    from openfillet.tools import fem_tools

    try:
        fem_tools.find_programs(App)
    except Exception:
        pytest.skip("gmsh and ccx are not installed")
    out = run("simulate_dynamics", gravity=[0, 0, -G], density=STEEL, duration=0.1, steps=10, loads_on="Post",
              joints=[{"joint": "Hinge", "speed": 0}], forces=[{"part": "Arm", "force": [0, 3, 0], "at": [50, 0, 22.5]}])
    args = out["analyze_stress_arguments"]
    assert args["gravity"] is True and "gravity_direction" not in args  # along -Z, as analyze_stress has it
    post = doc.getObject("Post")
    foot = ["Face%d" % (i + 1) for i, f in enumerate(post.Shape.Faces)
            if type(f.Surface).__name__ == "Plane" and abs(f.CenterOfMass.z) < 1e-6]
    res = run("analyze_stress", material="S235", fixed_faces=foot, mesh="coarse", **args)
    weight = (pendulum["mass"] + math.pi * 25 * 20 * STEEL * 1e-9) * G
    # the support holds against the push on the arm and carries the arm and the post
    assert res["reaction_force_n"] == pytest.approx([0, -3, weight], abs=0.01)
