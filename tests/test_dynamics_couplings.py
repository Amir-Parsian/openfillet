"""Couplings between joints (gears, belts, racks, screws), the joints that hold a distance or a
direction, and the forces on one part as loads for a stress analysis, against cases with known answers."""

import math

import pytest

from openfillet.dynamics import Body, Coupling, Joint, Load, Mate, SimulationError, World, run
from openfillet.dynamics.scenario import Scenario
from openfillet.dynamics.vec import add, cross, m_vec, norm, q_rotvec, scale, sub, unit

from test_dynamics import G, box_inertia, crossings, four_bar_energy, part, swing_arm
from test_dynamics import four_bar as four_bar_world

R1, R2 = 0.010, 0.020  # pitch radii of the two wheels (m)
M1, M2 = 0.2, 1.5
I1, I2 = 0.5 * M1 * R1 ** 2, 0.5 * M2 * R2 ** 2


def disc(world, name, m, r, pos, axis="z"):
    """A disc that turns about ``axis``."""
    flat, round_ = 0.25 * m * r * r, 0.5 * m * r * r
    values = [round_ if k == "xyz".index(axis) else flat for k in range(3)]
    return world.add_body(Body(name, m, [[values[0], 0, 0], [0, values[1], 0], [0, 0, values[2]]], pos))


def wheels(mesh=False, sense=1.0, apart=None, gravity=(0, 0, 0)):
    """Two wheels on parallel shafts through a fixed frame: geared (``sense`` 1, they turn opposite ways)
    or on a belt (-1). With ``mesh`` the coupling acts where the pitch circles touch."""
    world = World(gravity)
    apart = R1 + R2 if apart is None else apart
    small, large = disc(world, "small", M1, R1, (0, 0, 0)), disc(world, "large", M2, R2, (apart, 0, 0))
    j1 = world.add_joint(Joint("in", "revolute", world.ground, small, (0, 0, 0), (0, 0, 1)))
    j2 = world.add_joint(Joint("out", "revolute", world.ground, large, (apart, 0, 0), (0, 0, 1)))
    coupling = world.add_coupling(Coupling("mesh", [(j1.axis(), sense * R1 / R2), (j2.axis(), 1.0)]))
    if mesh:
        def teeth():
            return (R1, 0.0, 0.0), (0.0, 1.0, 0.0)
        assert coupling.mesh(small, large, teeth)
    return world, j1, j2, coupling


# ----------------------------------------------------------------------
# gears and belts
# ----------------------------------------------------------------------

@pytest.mark.parametrize("mesh", [False, True])
def test_a_torque_on_one_geared_wheel_speeds_both_up_as_the_reflected_inertia_says(mesh):
    world, j1, j2, coupling = wheels(mesh)
    j1.axis().effort = 0.3
    rec = run(world, 0.5, 50, 1e-3)
    ratio = R1 / R2
    seen = I1 + I2 * ratio ** 2  # the large wheel turns half as fast: a quarter of its inertia is felt
    alpha = 0.3 / seen
    assert rec.axes[("in", "angle")]["rate"][-1] == pytest.approx(alpha * 0.5, rel=1e-9)
    assert rec.axes[("out", "angle")]["rate"][-1] == pytest.approx(-ratio * alpha * 0.5, rel=1e-9)
    assert j2.axis().value == pytest.approx(-ratio * j1.axis().value, rel=1e-12)
    # the coupling puts into each joint what it takes out of the other, times the ratio
    on_in, on_out = coupling.efforts()
    assert on_out == pytest.approx(-I2 * ratio * alpha, rel=1e-9) and on_in == pytest.approx(ratio * on_out, rel=1e-12)
    assert rec.couplings["mesh"][-1] == pytest.approx(on_out, rel=1e-9)
    # no energy is made or lost: what the two wheels have is 1/2 (I1 + I2 n^2) w^2
    assert rec.kinetic[-1] == pytest.approx(0.5 * seen * (alpha * 0.5) ** 2, rel=1e-9)
    tooth = I2 * ratio * alpha / R2
    if mesh:
        # the teeth push at the pitch radius, and each bearing holds its wheel against that push
        assert abs(coupling.force) == pytest.approx(tooth, rel=1e-9)
        assert rec.joints["in"]["force"][-1] == pytest.approx((0.0, tooth, 0.0), abs=1e-9)
        assert rec.joints["out"]["force"][-1] == pytest.approx((0.0, -tooth, 0.0), abs=1e-9)
    else:
        assert coupling.force == 0.0 and norm(rec.joints["out"]["force"][-1]) == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize("mesh", [False, True])
def test_a_geared_pendulum_keeps_its_energy_and_its_period(mesh):
    """A rod on the large wheel's shaft, a flywheel on the small one: the flywheel swings three times as
    far, so its inertia counts nine times."""
    world = World((0.0, -G, 0.0))
    r1, r2 = 0.01, 0.03
    fly = disc(world, "fly", 0.8, 0.02, (0, 0, 0))
    m, length, start = 0.5, 0.2, math.radians(4)
    along = (math.sin(start), -math.cos(start), 0.0)
    pivot = (r1 + r2, 0.0, 0.0)
    slender = m * length ** 2 / 12
    inertia = [[slender * ((i == k) - along[i] * along[k]) + 1e-9 * (i == k) for k in range(3)] for i in range(3)]
    rod = world.add_body(Body("rod", m, inertia, add(pivot, scale(along, length / 2))))
    j1 = world.add_joint(Joint("fly", "revolute", world.ground, fly, (0, 0, 0), (0, 0, 1)))
    j2 = world.add_joint(Joint("rod", "revolute", world.ground, rod, pivot, (0, 0, 1)))
    coupling = world.add_coupling(Coupling("mesh", [(j1.axis(), r1 / r2), (j2.axis(), 1.0)]))
    if mesh:
        assert coupling.mesh(fly, rod, lambda: ((r1, 0.0, 0.0), (0.0, 1.0, 0.0)))
    rec = run(world, 3.0, 3000, 1e-3)
    angle = rec.axes[("rod", "angle")]["value"]
    passes = crossings(rec.times, angle, 0.5 * (max(angle) + min(angle)))
    period = 2 * (passes[-1] - passes[0]) / (len(passes) - 1)
    seen = m * length ** 2 / 3 + 0.5 * 0.8 * 0.02 ** 2 * (r2 / r1) ** 2
    assert period == pytest.approx(2 * math.pi * math.sqrt(seen / (m * G * length / 2)) * (1 + start ** 2 / 16), rel=1e-4)
    energy = [k + p for k, p in zip(rec.kinetic, rec.potential)]
    assert max(abs(e - energy[0]) for e in energy) < 0.005 * max(rec.kinetic)
    assert coupling.error() == pytest.approx(0.0, abs=1e-7)  # radians, after 3000 steps


def test_a_motor_on_one_wheel_carries_what_the_other_is_loaded_with():
    world, j1, j2, _coupling = wheels(mesh=True)
    j1.axis().drive = lambda t: 10.0 * t
    j2.axis().effort = 0.8
    rec = run(world, 0.2, 20, 1e-3)
    # at a steady speed: the load on the large wheel, times the ratio (the wheel turns the other way)
    assert rec.axes[("in", "angle")]["drive"][-1] == pytest.approx(0.8 * R1 / R2, rel=1e-9)
    assert rec.axes[("out", "angle")]["rate"][-1] == pytest.approx(-5.0, rel=1e-9)
    assert rec.axes[("out", "angle")]["rate"][0] == pytest.approx(-5.0, rel=1e-9)  # it starts at that speed
    # speeding up: the motor turns its own wheel and a quarter of the other
    world, j1, j2, _coupling = wheels()
    j1.axis().drive = lambda t: 25.0 * t * t
    rec = run(world, 0.2, 20, 1e-3)
    assert rec.axes[("in", "angle")]["drive"][-1] == pytest.approx(50.0 * (I1 + I2 * (R1 / R2) ** 2), rel=1e-6)


def test_a_belt_turns_the_same_way_and_gears_the_other_way():
    for sense in (1.0, -1.0):
        world, j1, j2, _coupling = wheels(sense=sense, apart=0.1)
        j1.axis().effort = 0.3
        rec = run(world, 0.1, 10, 1e-3)
        fast, slow = rec.axes[("in", "angle")]["rate"][-1], rec.axes[("out", "angle")]["rate"][-1]
        assert fast == pytest.approx(0.3 / (I1 + I2 / 4.0) * 0.1, rel=1e-9) and slow == pytest.approx(-sense * fast / 2.0, rel=1e-9)


def test_a_mechanism_with_a_coupling_keeps_the_usual_sweeps(monkeypatch):
    # sweeping on until the joints agree mixes what joints, springs and contacts add up over a step; a
    # coupling's share is not among that, and the joints it ties are solved as one group already. So such a
    # world is stepped as before, also where settling is asked for
    def never(*args, **kwargs):
        raise AssertionError("a world with a coupling was swept until its joints agree")

    monkeypatch.setattr(World, "_agree", never)
    monkeypatch.setattr(World, "_slow", never)
    ends = []
    for settling in (None, True):
        world, j1, _j2, _coupling = wheels()
        world.settling = settling
        j1.axis().effort = 0.3
        rec = run(world, 0.1, 10, 1e-3)
        assert rec.unsettled == 0
        ends.append(rec.axes[("out", "angle")]["rate"][-1])
    assert ends[0] == ends[1] == pytest.approx(-0.3 / (I1 + I2 / 4.0) * 0.1 / 2.0, rel=1e-9)
    # without a coupling the same wheels are looked at before their first step, as on any world
    world, j1, _j2, _coupling = wheels()
    del world.couplings[:]
    j1.axis().effort = 0.3
    with pytest.raises(AssertionError, match="swept until its joints agree"):
        run(world, 0.01, 1, 1e-3)


def test_a_train_of_three_gears():
    world = World((0, 0, 0))
    radii, at, masses = [0.010, 0.020, 0.015], [0.0, 0.030, 0.065], [0.2, 1.5, 0.7]
    gears = [disc(world, "g%d" % k, masses[k], radii[k], (at[k], 0, 0)) for k in range(3)]
    joints = [world.add_joint(Joint("j%d" % k, "revolute", world.ground, gears[k], (at[k], 0, 0), (0, 0, 1)))
              for k in range(3)]
    world.add_coupling(Coupling("first", [(joints[0].axis(), radii[0] / radii[1]), (joints[1].axis(), 1.0)]))
    world.add_coupling(Coupling("second", [(joints[1].axis(), radii[1] / radii[2]), (joints[2].axis(), 1.0)]))
    joints[0].axis().effort = 0.1
    rec = run(world, 0.3, 30, 1e-3)
    inertia = [0.5 * masses[k] * radii[k] ** 2 for k in range(3)]
    seen = inertia[0] + inertia[1] * (radii[0] / radii[1]) ** 2 + inertia[2] * (radii[0] / radii[2]) ** 2
    speed = 0.1 / seen * 0.3
    # the idler reverses twice: the last wheel turns the way the first does, by the ratio of first to last
    assert rec.axes[("j0", "angle")]["rate"][-1] == pytest.approx(speed, rel=1e-9)
    assert rec.axes[("j1", "angle")]["rate"][-1] == pytest.approx(-speed * radii[0] / radii[1], rel=1e-9)
    assert rec.axes[("j2", "angle")]["rate"][-1] == pytest.approx(speed * radii[0] / radii[2], rel=1e-9)
    # what the second mesh carries is what turns the last wheel
    assert rec.couplings["second"][-1] == pytest.approx(inertia[2] * speed / 0.3 * radii[0] / radii[2], rel=1e-9)


def test_a_motor_geared_to_the_crank_of_a_four_bar_starts_everything_at_speed():
    # the starting velocities have to agree over the gear mesh and round the loop of the four-bar at once:
    # the motor turns a pinion at 720 deg/s, the wheel on the crank turns half as fast the other way
    masses, speed = (0.05, 0.15, 0.10), 4 * math.pi
    world, angles = four_bar_world(masses)
    crank = world.joints[0]
    pinion = disc(world, "pinion", 0.3, 0.02, (-0.06, 0, 0), axis="y")
    motor = world.add_joint(Joint("motor", "revolute", world.ground, pinion, (-0.06, 0, 0), (0, -1, 0)))
    world.add_coupling(Coupling("mesh", [(motor.axis(), 0.5), (crank.axis(), 1.0)]))
    motor.axis().drive = lambda t: speed * t
    rec = run(world, 1.0, 1000, 1e-3)  # one turn of the crank
    assert rec.start_settled
    assert rec.axes[("A", "angle")]["rate"][0] == pytest.approx(-speed / 2, rel=1e-6)
    turning = 0.5 * (0.5 * 0.3 * 0.02 ** 2) * speed ** 2
    assert rec.kinetic[0] == pytest.approx(four_bar_energy(masses, angles, speed / 2) + turning, rel=0.005)
    # so the motor does not have to jerk the linkage to speed: its torque is from the first step what the
    # links take to speed up and slow down, and after a full turn everything moves as at the start
    torque = rec.axes[("motor", "angle")]["drive"]
    assert torque[1] == pytest.approx(torque[3], rel=0.05) and abs(torque[1]) < 0.25 * max(abs(t) for t in torque)
    assert torque[1] * speed * 1e-3 == pytest.approx(rec.kinetic[1] - rec.kinetic[0], rel=0.05)
    assert rec.kinetic[-1] == pytest.approx(rec.kinetic[0], rel=0.005)


@pytest.mark.parametrize("mesh", [False, True])
def test_a_planet_between_a_sun_and_a_fixed_ring_carries_its_arm_round(mesh):
    """Sun r 10, planet r 5 on an arm, ring r 20 fixed: the arm turns rs / (rs + rr) = 1/3 of the sun."""
    world = World((0, 0, 0))
    rs, rp, rr = 0.010, 0.005, 0.020
    sun = disc(world, "sun", 0.3, rs, (0, 0, 0))
    arm = world.add_body(Body("arm", 0.2, box_inertia(0.2, 0.04, 0.01, 0.005), (0.0075, 0, 0.01)))
    planet = disc(world, "planet", 0.05, rp, (rs + rp, 0, 0))
    js = world.add_joint(Joint("sun", "revolute", world.ground, sun, (0, 0, 0), (0, 0, 1)))
    ja = world.add_joint(Joint("arm", "revolute", world.ground, arm, (0, 0, 0), (0, 0, 1)))
    jp = world.add_joint(Joint("pin", "revolute", arm, planet, (rs + rp, 0, 0), (0, 0, 1)))
    # both meshes relative to the arm: the planet against the sun, and against the ring (the same way round)
    first = world.add_coupling(Coupling("sun-planet", [(jp.axis(), 1.0), (js.axis(), rs / rp), (ja.axis(), -rs / rp)]))
    second = world.add_coupling(Coupling("planet-ring", [(jp.axis(), 1.0), (ja.axis(), rr / rp)]))
    if mesh:
        def at_sun():
            out = unit(sub(planet.world(jp.pb), sun.world(js.pb)))
            return add(sun.world(js.pb), scale(out, rs)), cross((0, 0, 1), out)

        def at_ring():
            out = unit(sub(planet.world(jp.pb), arm.world(ja.pb)))
            return add(planet.world(jp.pb), scale(out, rp)), cross((0, 0, 1), out)

        assert first.mesh(sun, planet, at_sun) and second.mesh(world.ground, planet, at_ring)
    js.axis().effort = 0.02
    rec = run(world, 0.2, 20, 2.5e-4)
    turn = {name: rec.axes[(name, "angle")]["value"][-1] for name in ("sun", "arm", "pin")}
    assert turn["arm"] / turn["sun"] == pytest.approx(1.0 / 3.0, rel=1e-7)
    assert turn["pin"] / turn["sun"] == pytest.approx(-4.0 / 3.0, rel=1e-7)
    # the sun feels itself, the arm with the planet on it at a third of its speed, and the planet's spin
    arm_inertia = 0.2 * (0.04 ** 2 + 0.01 ** 2) / 12 + 0.2 * 0.0075 ** 2 + 0.05 * (rs + rp) ** 2
    seen = 0.5 * 0.3 * rs ** 2 + arm_inertia / 9.0 + 0.5 * 0.05 * rp ** 2 * (1.0 / 3.0 - 4.0 / 3.0) ** 2
    assert rec.axes[("sun", "angle")]["rate"][-1] == pytest.approx(0.02 / seen * 0.2, rel=1e-4)
    assert len(world._groups) == 1 and len(world._groups[0].joints) == 3  # solved as one system


# ----------------------------------------------------------------------
# a screw and a rack
# ----------------------------------------------------------------------

def screw_and_nut():
    """A screw on a bearing and a 2 kg nut on a guide, both along Z; the thread's lead is 5 mm."""
    world = World()
    lead = 0.005
    screw = disc(world, "screw", 0.3, 0.006, (0, 0, 0.05))
    nut = world.add_body(Body("nut", 2.0, box_inertia(2.0, 0.05, 0.05, 0.02), (0, 0, 0.03)))
    spin = world.add_joint(Joint("spin", "revolute", world.ground, screw, (0, 0, 0), (0, 0, 1)))
    guide = world.add_joint(Joint("guide", "slider", world.ground, nut, (0, 0, 0.03), (0, 0, 1)))
    # the nut's travel along the screw is the lead times its turn about it; a free joint measures both
    thread = world.add_gauge(Joint("thread", "free", screw, nut, (0, 0, 0.03), (0, 0, 1)))
    coupling = world.add_coupling(Coupling("lead", [(thread.axes["slide"], 1.0),
                                                    (thread.axes["angle"], -lead / (2 * math.pi))]))
    return world, spin, guide, coupling, lead


def test_a_screw_lifts_a_mass_with_its_weight_times_the_lead_over_two_pi():
    world, spin, guide, coupling, lead = screw_and_nut()
    spin.axis().drive = lambda t: -20.0 * t  # the nut does not turn, so it climbs as the screw turns back
    rec = run(world, 0.2, 20, 1e-3)
    assert rec.axes[("guide", "slide")]["value"][-1] == pytest.approx(20.0 * 0.2 * lead / (2 * math.pi), rel=1e-9)
    torque = 2.0 * G * lead / (2 * math.pi)
    assert rec.axes[("spin", "angle")]["drive"][-1] == pytest.approx(-torque, rel=1e-9)
    # the thread carries the nut's weight, and the same torque as the motor; the guide keeps the nut from turning
    assert coupling.efforts() == pytest.approx([2.0 * G, -torque], rel=1e-9)
    assert rec.joints["guide"]["moment"][-1] == pytest.approx((0.0, 0.0, torque), abs=1e-9)
    assert rec.joints["spin"]["force"][-1] == pytest.approx((0.0, 0.0, 2.3 * G), rel=1e-9)  # screw and nut hang on it


def test_a_weight_turns_a_screw_that_is_let_go_against_its_reflected_inertia():
    world, _spin, guide, coupling, lead = screw_and_nut()
    rec = run(world, 0.2, 20, 1e-3)
    turns = 2 * math.pi / lead  # radians of the screw per metre of the nut
    fall = 2.0 * G / (2.0 + 0.5 * 0.3 * 0.006 ** 2 * turns ** 2)
    assert rec.axes[("guide", "slide")]["rate"][-1] == pytest.approx(-fall * 0.2, rel=1e-9)
    assert coupling.efforts()[0] == pytest.approx(2.0 * (G - fall), rel=1e-9)
    energy = [k + p for k, p in zip(rec.kinetic, rec.potential)]
    assert max(abs(e - energy[0]) for e in energy) < 0.006 * rec.kinetic[-1]  # one time step in 200


@pytest.mark.parametrize("mesh", [False, True])
def test_a_weight_on_a_rack_turns_its_pinion_like_a_weight_on_a_string(mesh):
    world = World()
    r, m, rack_mass = 0.012, 0.4, 1.2
    pinion = disc(world, "pinion", m, r, (0, 0, 0), axis="y")
    rack = world.add_body(Body("rack", rack_mass, box_inertia(rack_mass, 0.01, 0.01, 0.2), (r + 0.005, 0, 0)))
    turn = world.add_joint(Joint("turn", "revolute", world.ground, pinion, (0, 0, 0), (0, 1, 0)))
    rail = world.add_joint(Joint("rail", "slider", world.ground, rack, (r + 0.005, 0, 0), (0, 0, 1)))
    # the rack on the +X side goes down as the pinion turns about +Y: z = -r * angle
    coupling = world.add_coupling(Coupling("rack", [(rail.axis(), 1.0), (turn.axis(), r)]))
    if mesh:
        assert coupling.mesh(pinion, rack, lambda: ((r, 0.0, 0.0), (0.0, 0.0, 1.0)))
    rec = run(world, 0.3, 30, 1e-3)
    fall = rack_mass * G / (rack_mass + 0.5 * m * r * r / (r * r))
    assert rec.axes[("rail", "slide")]["rate"][-1] == pytest.approx(-fall * 0.3, rel=1e-9)
    assert rec.axes[("turn", "angle")]["rate"][-1] == pytest.approx(fall * 0.3 / r, rel=1e-9)
    tooth = rack_mass * (G - fall)  # what the teeth hold the rack up with
    assert coupling.efforts() == pytest.approx([tooth, tooth * r], rel=1e-9)
    weight = m * G
    if mesh:
        # the pinion's bearing carries its weight and the push of the rack; the rail keeps the rack upright
        assert coupling.force == pytest.approx(tooth, rel=1e-9)
        assert rec.joints["turn"]["force"][-1] == pytest.approx((0.0, 0.0, weight + tooth), rel=1e-9)
        assert rec.joints["rail"]["moment"][-1] == pytest.approx((0.0, -tooth * 0.005, 0.0), abs=1e-9)
    else:
        assert rec.joints["turn"]["force"][-1] == pytest.approx((0.0, 0.0, weight), rel=1e-9)
    energy = [k + p for k, p in zip(rec.kinetic, rec.potential)]
    assert max(abs(e - energy[0]) for e in energy) < 0.004 * rec.kinetic[-1]


def test_a_mesh_that_does_not_fit_the_equation_is_not_taken():
    world, j1, j2, coupling = wheels()
    small, large = j1.b, j2.b
    # at the pitch point but along the line of centres, at a wrong radius, and for a belt (which turns the same way)
    assert not coupling.mesh(small, large, lambda: ((R1, 0.0, 0.0), (1.0, 0.0, 0.0)))
    assert not Coupling("belt", [(j1.axis(), -R1 / R2), (j2.axis(), 1.0)]).mesh(
        small, large, lambda: ((R1, 0.0, 0.0), (0.0, 1.0, 0.0)))
    assert not Coupling("other", [(j1.axis(), 0.3), (j2.axis(), 1.0)]).mesh(
        small, large, lambda: ((R1, 0.0, 0.0), (0.0, 1.0, 0.0)))
    assert coupling.pair is None and coupling.mesh(small, large, lambda: ((R1, 0.0, 0.0), (0.0, 1.0, 0.0)))
    with pytest.raises(SimulationError, match="couples nothing"):
        Coupling("empty", [(j1.axis(), 0.0)])


# ----------------------------------------------------------------------
# stops, springs, friction and motors on either side of a coupling
# ----------------------------------------------------------------------

@pytest.mark.parametrize("mesh", [False, True])
def test_friction_and_a_stop_on_one_wheel_hold_a_torque_on_the_other(mesh):
    seen = I1 + I2 * (R1 / R2) ** 2
    # 0.3 N m on the small wheel is 0.6 N m at the large one: friction of 1 N m there holds it
    world, j1, j2, _coupling = wheels(mesh)
    j1.axis().effort, j2.axis().friction = 0.3, 1.0
    rec = run(world, 0.1, 10, 1e-3)
    assert j1.axis().value == pytest.approx(0.0, abs=1e-12) and rec.axes[("out", "angle")]["friction"][-1] == pytest.approx(0.6, rel=1e-9)
    # friction of 0.4 N m slips, and takes 0.2 N m of the 0.3 at the small wheel
    world, j1, j2, _coupling = wheels(mesh)
    j1.axis().effort, j2.axis().friction = 0.3, 0.4
    rec = run(world, 0.1, 10, 1e-3)
    assert rec.axes[("in", "angle")]["rate"][-1] == pytest.approx((0.3 - 0.4 * R1 / R2) / seen * 0.1, rel=1e-6)
    # a stop on the large wheel stops both, and then carries the 0.6 N m
    world, j1, j2, _coupling = wheels(mesh)
    j1.axis().effort, j2.axis().lo = 0.3, -0.5
    rec = run(world, 0.2, 20, 1e-3)
    assert j2.axis().value == pytest.approx(-0.5, abs=1e-9) and j1.axis().value == pytest.approx(1.0, abs=1e-9)
    assert rec.axes[("out", "angle")]["stop"][-1] == pytest.approx(0.6, rel=1e-9)
    assert rec.axes[("in", "angle")]["rate"][-1] == pytest.approx(0.0, abs=1e-9)
    hit, = [e for e in rec.events if e["event"] == "stop"]
    assert hit["joint"] == "out" and hit["t"] == pytest.approx(math.sqrt(2 * 1.0 / (0.3 / seen)), abs=2e-3)


def test_a_spring_on_one_wheel_swings_the_inertia_of_both():
    world, j1, j2, _coupling = wheels()
    stiffness = 40.0
    j2.axis().stiffness, j1.axis().effort = stiffness, 0.05
    rec = run(world, 0.1, 2000, 5e-5)
    angle = rec.axes[("out", "angle")]["value"]
    # about where the spring holds the torque (0.1 N m at the large wheel, turning it backwards)
    assert 0.5 * (max(angle) + min(angle)) == pytest.approx(-0.05 * R2 / R1 / stiffness, rel=1e-3)
    passes = crossings(rec.times, angle, 0.5 * (max(angle) + min(angle)))
    period = 2 * (passes[-1] - passes[0]) / (len(passes) - 1)
    assert period == pytest.approx(2 * math.pi * math.sqrt((I2 + I1 * (R2 / R1) ** 2) / stiffness), rel=1e-3)


def test_what_couplings_make_impossible_is_found():
    # two motors on the two wheels of one pair: only one of them can set the speed
    world, j1, j2, _coupling = wheels()
    assert world.conflicts() == ([], []) and world.stuck == []
    j1.axis().drive = lambda t: t
    assert world.conflicts() == ([], []) and world.stuck == []
    j2.axis().drive = lambda t: -0.5 * t
    assert world.conflicts() == ([[j1.axis(), j2.axis()]], [])
    # a starting speed on the second wheel is as much of a second master
    j2.axis().drive, j2.axis().initial_rate = None, 3.0
    assert world.conflicts()[0] == [[j1.axis(), j2.axis()]]
    # the same coupling twice says nothing new
    world, j1, j2, coupling = wheels()
    again = world.add_coupling(Coupling("again", [(j1.axis(), 2 * R1 / R2), (j2.axis(), 2.0)]))
    assert world.conflicts() == ([], [again])
    j1.axis().effort = 0.3
    rec = run(world, 0.1, 10, 1e-3)  # and it still runs: the two share what one would carry
    assert rec.axes[("in", "angle")]["rate"][-1] == pytest.approx(0.3 / (I1 + I2 / 4.0) * 0.1, rel=1e-9)
    assert coupling.efforts()[1] + again.efforts()[1] == pytest.approx(-I2 * 0.5 * 0.3 / (I1 + I2 / 4.0), rel=1e-9)
    # three gears that each mesh with the other two cannot turn: a motor on one of them is locked
    world = World((0, 0, 0))
    gears = [disc(world, "g%d" % k, 0.2, 0.01, (0.02 * math.cos(k * 2.0944), 0.02 * math.sin(k * 2.0944), 0))
             for k in range(3)]
    joints = [world.add_joint(Joint("j%d" % k, "revolute", world.ground, gears[k], gears[k].x, (0, 0, 1)))
              for k in range(3)]
    for k in range(3):
        world.add_coupling(Coupling("c%d" % k, [(joints[k].axis(), 1.0), (joints[(k + 1) % 3].axis(), 1.0)]))
    assert world.conflicts() == ([], []) and world.stuck == [j.axis() for j in joints]
    joints[1].axis().drive = lambda t: t
    assert world.conflicts() == ([[joints[1].axis()]], [])
    # a screw ties the turn of its bearing to the travel of its guide through the thread
    world, spin, guide, _coupling, _lead = screw_and_nut()
    spin.axis().drive, guide.axis().drive = (lambda t: t), (lambda t: 0.001 * t)
    assert world.conflicts() == ([[spin.axis(), guide.axis()]], [])


# ----------------------------------------------------------------------
# joints that hold a distance or a direction
# ----------------------------------------------------------------------

def period_of(rec, values):
    passes = crossings(rec.times, values, 0.0)
    return 2 * (passes[-1] - passes[0]) / (len(passes) - 1)


def test_a_distance_between_two_points_is_a_pendulum_of_that_length():
    world = World()
    length, m, start = 0.25, 0.3, math.radians(5)
    i = 0.4 * m * 0.01 ** 2
    ball = world.add_body(Body("ball", m, [[i, 0, 0], [0, i, 0], [0, 0, i]],
                               (length * math.sin(start), 0, -length * math.cos(start))))
    world.add_mate(Mate("string", "distance", world.ground, ball, (0, 0, 0), ball.x))
    rec = run(world, 3.0, 3000, 1e-3)
    assert period_of(rec, [p[0][0] for p in rec.poses["ball"]]) == pytest.approx(
        2 * math.pi * math.sqrt(length / G) * (1 + start ** 2 / 16), rel=1e-5)
    assert norm(ball.x) == pytest.approx(length, abs=1e-9)
    energy = [k + p for k, p in zip(rec.kinetic, rec.potential)]
    assert max(abs(e - energy[0]) for e in energy) < 0.005 * max(rec.kinetic)
    # the string pulls hardest at the bottom: the weight and what turns the ball round, m g (3 - 2 cos)
    assert max(f[2] for f in rec.mates["string"]["force"]) == pytest.approx(m * G * (3 - 2 * math.cos(start)), rel=1e-4)
    assert max(norm(t) for t in rec.mates["string"]["moment"]) == pytest.approx(0.0, abs=1e-12)


def plate(kind, axis_b, torque):
    """A plate on a ball joint, with a mate between the fixed Z axis and an axis of its own."""
    world = World((0, 0, 0))
    body = world.add_body(Body("plate", 1.0, box_inertia(1.0, 0.2, 0.1, 0.01), (0.05, 0.02, 0)))
    world.add_joint(Joint("ball", "ball", world.ground, body, (0, 0, 0)))
    world.add_mate(Mate("mate", kind, world.ground, body, (0, 0, 0), (0, 0, 0), (0, 0, 1), axis_b))
    world.add_load(Load(body, moment=torque))
    return world, body


def test_parallel_axes_hold_against_tilting_and_turn_freely_about_themselves():
    world, body = plate("parallel", (0, 0, 1), (0.3, -0.2, 0.0))
    rec = run(world, 0.2, 20, 1e-3)
    assert rec.mates["mate"]["moment"][-1] == pytest.approx((-0.3, 0.2, 0.0), abs=1e-5)
    assert q_rotvec(body.q)[:2] == pytest.approx((0.0, 0.0), abs=1e-9) and abs(q_rotvec(body.q)[2]) < 1e-4
    # pointing opposite ways is parallel as well; about the axis the plate spins up as a free body would
    world, body = plate("parallel", (0, 0, -1), (0.3, -0.2, 0.05))
    rec = run(world, 0.2, 20, 1e-3)
    about_z = (0.2 ** 2 + 0.1 ** 2) / 12 + 0.05 ** 2 + 0.02 ** 2
    assert body.w[2] == pytest.approx(0.05 / about_z * 0.2, rel=1e-3)  # beside seven times the torque, held
    assert q_rotvec(body.q)[:2] == pytest.approx((0.0, 0.0), abs=1e-7)
    # (the mate now also holds the plate, which turns off-centre, in its plane)
    assert rec.mates["mate"]["moment"][1][:2] == pytest.approx((-0.3, 0.2), abs=1e-3)


@pytest.mark.parametrize("angle", [90.0, 30.0])
def test_an_angle_between_two_axes_is_held_by_a_moment_about_the_line_across_both(angle):
    lean = math.radians(angle)
    world, body = plate("angle", (math.sin(lean), 0, math.cos(lean)), (0.0, 0.25, 0.0))
    rec = run(world, 0.05, 5, 1e-3)
    assert rec.mates["mate"]["moment"][-1] == pytest.approx((0.0, -0.25, 0.0), abs=1e-5)
    assert q_rotvec(body.q)[1] == pytest.approx(0.0, abs=1e-9) and norm(q_rotvec(body.q)) < 1e-4
    # a torque about the fixed axis is not held: the plate turns about it, and keeps its angle
    world, body = plate("angle", (math.sin(lean), 0, math.cos(lean)), (0.0, 0.0, 0.05))
    run(world, 0.05, 50, 1e-3)
    axis = m_vec(body.R, (math.sin(lean), 0.0, math.cos(lean)))
    assert math.degrees(math.acos(axis[2])) == pytest.approx(angle, abs=1e-6)
    about_z = (0.2 ** 2 + 0.1 ** 2) / 12 + 0.05 ** 2 + 0.02 ** 2
    assert q_rotvec(body.q)[2] == pytest.approx(0.5 * 0.05 / about_z * 0.05 ** 2 * (1 + 1e-3 / 0.05), rel=1e-3)


def test_two_faces_a_gap_apart_carry_the_weight_and_slide():
    world = World()
    block = world.add_body(Body("block", 2.0, box_inertia(2.0, 0.1, 0.1, 0.1), (0, 0, 0.1)))
    world.add_mate(Mate("rest", "plane", world.ground, block, (0.3, 0.2, 0.05), (0.02, 0.01, 0.05), (0, 0, 1), (0, 0, -1)))
    world.add_load(Load(block, force=(1.0, 0, 0), point=block.x))
    rec = run(world, 0.5, 5, 1e-3)
    # x = F t^2 / 2 m (the stepping is a step ahead: 1 in 500), and no lower
    assert block.x == pytest.approx((0.5 * 0.5 * 0.25 * (1 + 1e-3 / 0.5), 0.0, 0.1), abs=1e-9)
    assert rec.mates["rest"]["force"][-1] == pytest.approx((0.0, 0.0, 2.0 * G), abs=1e-9)
    # the force is given at the mate's point on the block, which is off its centre: with the moment that makes up for it
    assert rec.mates["rest"]["moment"][-1] == pytest.approx(cross((-0.02, -0.01, 0.0), (0, 0, 2.0 * G)), abs=1e-9)
    assert norm(q_rotvec(block.q)) == pytest.approx(0.0, abs=1e-9)


def test_lines_and_points_that_keep_their_distance_swing_about_the_line():
    start = math.radians(5)
    # a bar parallel to a fixed line, 100 mm from it: it swings without turning, like a weight on a string
    world = World()
    bar = world.add_body(Body("bar", 1.0, box_inertia(1.0, 0.02, 0.3, 0.02), (0.1 * math.sin(start), 0, -0.1 * math.cos(start))))
    world.add_mate(Mate("lines", "lines", world.ground, bar, (0, 0, 0), bar.x, (0, 1, 0), (0, 1, 0)))
    rec = run(world, 2.0, 2000, 1e-3)
    assert period_of(rec, [p[0][0] for p in rec.poses["bar"]]) == pytest.approx(
        2 * math.pi * math.sqrt(0.1 / G) * (1 + start ** 2 / 16), rel=1e-4)
    assert norm(bar.w) == pytest.approx(0.0, abs=1e-9)
    # a point (the centre of a block) 200 mm from a fixed line
    world = World()
    block = world.add_body(Body("block", 2.0, box_inertia(2.0, 0.1, 0.1, 0.1), (0.2 * math.sin(start), 0, -0.2 * math.cos(start))))
    mate = world.add_mate(Mate("point", "point_line", world.ground, block, (0.0, 0.3, 0.0), block.x, (0, 1, 0)))
    rec = run(world, 2.0, 2000, 1e-3)
    assert period_of(rec, [p[0][0] for p in rec.poses["block"]]) == pytest.approx(
        2 * math.pi * math.sqrt(0.2 / G) * (1 + start ** 2 / 16), rel=1e-4)
    assert mate.off == pytest.approx(0.2) and math.hypot(block.x[0], block.x[2]) == pytest.approx(0.2, abs=1e-9)


def test_a_point_and_a_line_over_a_face_keep_their_height():
    world = World()
    block = world.add_body(Body("block", 2.0, box_inertia(2.0, 0.1, 0.1, 0.1), (0, 0, 0.1)))
    world.add_mate(Mate("point", "point_plane", world.ground, block, (0.3, 0.2, 0.0), (0.0, 0.0, 0.1), (0, 0, 1)))
    rec = run(world, 0.2, 2, 1e-3)
    assert block.x[2] == pytest.approx(0.1, abs=1e-9) and rec.mates["point"]["force"][-1] == pytest.approx((0, 0, 2 * G), abs=1e-9)
    # a line in the block along X, 100 mm over the face: it cannot tip out of that plane (about Y), but turns in it
    world = World()
    block = world.add_body(Body("block", 2.0, box_inertia(2.0, 0.3, 0.02, 0.02), (0, 0, 0.1)))
    world.add_mate(Mate("line", "line_plane", world.ground, block, (0.3, 0.2, 0.0), (0.0, 0.0, 0.1), (0, 0, 1), (1, 0, 0)))
    push = world.add_load(Load(block, moment=(0, 0.1, 0)))
    rec = run(world, 0.2, 20, 1e-3)
    assert block.x[2] == pytest.approx(0.1, abs=1e-9) and rec.mates["line"]["force"][-1] == pytest.approx((0, 0, 2 * G), abs=1e-6)
    assert rec.mates["line"]["moment"][-1] == pytest.approx((0, -0.1, 0), abs=1e-9)
    assert norm(q_rotvec(block.q)) == pytest.approx(0.0, abs=1e-9)
    push.moment = (0.0, 0.0, 0.02)
    run(world, 0.2, 20, 1e-3)
    assert block.w == pytest.approx((0, 0, 0.02 / (2.0 * (0.3 ** 2 + 0.02 ** 2) / 12) * 0.2), abs=1e-7)


def test_mates_with_nothing_to_hold_are_refused():
    world = World()
    block = world.add_body(Body("block", 2.0, box_inertia(2.0, 0.1, 0.1, 0.1), (0, 0, 0.1)))
    for kind, point, axis_b, message in [
        ("distance", (0, 0, 0), (0, 0, 1), "the two points of m are in one place: that is a ball joint"),
        ("point_line", (0, 0, 0.3), (0, 0, 1), "m has no distance to keep: its point is on the line"),
        ("angle", (0, 0, 0.3), (0, 0, -1), "the axes of m are parallel"),
        ("parallel", (0, 0, 0.3), (0, 1, 1), "the axes of m are 45 degrees from parallel"),
        ("lines", (0, 0, 0.3), (0, 0, 0), "an axis of m has no direction"),
        ("hinge", (0, 0, 0.3), (0, 0, 1), "unknown mate kind 'hinge'"),
    ]:
        with pytest.raises(SimulationError, match=message):
            Mate("m", kind, world.ground, block, (0, 0, 0), point, (0, 0, 1), axis_b)


# ----------------------------------------------------------------------
# through the scenario: what the assembly says, and what the report gives
# ----------------------------------------------------------------------

def wheel(name, radius, centre, mass, axis=2):
    """A disc-shaped part (mm, kg, kg mm^2) that turns about X, Y or Z."""
    out = part(name, (2 * radius, 2 * radius, 10), centre, mass=mass)
    out["inertia"] = [[mass * radius ** 2 / (2.0 if i == k == axis else 4.0) * (i == k) for k in range(3)] for i in range(3)]
    return out


def joint(name, label, kind, a, b, point, axis=(0, 0, 1), **more):
    out = {"name": name, "label": label, "type": kind, "a": a, "b": b, "point": list(point), "axis": list(axis),
           "angle": 0.0, "length": 0.0, "limits": {}, "active": True}
    out.update(more)
    return out


def geared(kind="Gears", apart=30.0, **more):
    """Two wheels (pitch radii 10 and 20 mm) on a frame, with a gears or a belt joint between them as
    the tool reads it from the assembly: the joints it couples, each with its factor."""
    sign = 1.0 if kind == "Gears" else -1.0
    mesh = joint("J3", "Mesh", kind, "Small", "Large", (0, 0, 0), point_b=[apart, 0, 0], axis_b=[0, 0, 1],
                 radius=10.0, radius_b=20.0, ratio=-0.5 * sign,
                 terms=[{"joint": "J1", "coef": 0.5 * sign, "motion": "angle", "part": "Small"},
                        {"joint": "J2", "coef": 1.0, "motion": "angle", "part": "Large"}])
    mesh.update(more)
    return {"parts": [part("Frame", (100, 40, 5), (15, 0, -10), static=True), wheel("Small", 10, (0, 0, 0), 0.2),
                      wheel("Large", 20, (apart, 0, 0), 1.5)],
            "joints": [joint("J1", "Motor", "Revolute", "Frame", "Small", (0, 0, 0)),
                       joint("J2", "Output", "Revolute", "Frame", "Large", (apart, 0, 0)), mesh]}


PUSH = {"duration": 0.2, "steps": 20, "gravity": [0, 0, 0], "joints": [{"joint": "Motor", "torque": 0.3}]}
SEEN = (I1 + I2 / 4.0)  # the wheels above are those of the first tests: 0.2 and 1.5 kg, 10 and 20 mm


def test_report_of_two_gears_that_mesh():
    scenario = Scenario(geared(), PUSH)
    rec = scenario.run()
    out = scenario.report(rec)
    alpha = 0.3 / SEEN
    tooth = I2 * 0.5 * alpha / R2
    mesh, = out["couplings"]
    assert (mesh["coupling"], mesh["type"], mesh["between"], mesh["ratio"]) == ("Mesh", "gears", ["Small", "Large"], -0.5)
    # what the mesh puts into each joint: it holds the small wheel back and turns the large one (backwards)
    assert mesh["torque_on_Output_Nm"]["end"] == pytest.approx(-I2 * 0.5 * alpha, rel=1e-3)
    assert mesh["torque_on_Motor_Nm"] == {"peak": pytest.approx(-I2 * 0.25 * alpha, rel=1e-3), "at_s": pytest.approx(0.2, abs=0.2),
                                          "rms": pytest.approx(I2 * 0.25 * alpha, rel=1e-3),
                                          "end": pytest.approx(-I2 * 0.25 * alpha, rel=1e-3)}
    assert mesh["tooth_force_N"]["peak"] == pytest.approx(tooth, rel=1e-3) and "pitch circles touch" in mesh["acts"]
    motor, output = out["joints"]
    assert motor["angle"]["end_speed"] == pytest.approx(math.degrees(alpha * 0.2), rel=1e-3)
    assert output["angle"]["end_speed"] == pytest.approx(-math.degrees(alpha * 0.2) / 2, rel=1e-3)
    assert motor["force_N"]["end"] == pytest.approx(tooth, rel=1e-3) == output["force_N"]["end"]  # the bearings carry it
    assert out["series"]["columns"] == ["t_s", "Motor_deg", "Output_deg", "Mesh_tooth_force_N"]
    assert out["series"]["rows"][-1][3] == pytest.approx(tooth, rel=1e-3)
    header = scenario.csv(rec).splitlines()[0]
    assert '"Mesh_tooth_force_N","Mesh_torque_on_Motor_Nm","Mesh_torque_on_Output_Nm"' in header
    assert "notes" not in out


def test_report_of_gears_and_a_belt_whose_radii_do_not_say_where_they_touch():
    scenario = Scenario(geared(apart=80.0), PUSH)
    out = scenario.report(scenario.run())
    mesh, = out["couplings"]
    tooth = I2 * 0.5 * 0.3 / SEEN / R2
    assert out["notes"] == ["the pitch radii of Mesh (10 and 20 mm) do not add up to the distance between its axes "
                            "(80 mm), so it acts as torques in the joints and the bearing forces leave out its tooth force"]
    assert "leave out what the teeth put on their bearings" in mesh["acts"] and "torque over the pitch radius" in mesh["acts"]
    assert mesh["tooth_force_N"]["end"] == pytest.approx(tooth, rel=1e-3)
    assert [j["force_N"]["peak"] for j in out["joints"]] == [0.0, 0.0]
    assert out["joints"][1]["angle"]["end"] == pytest.approx(-out["joints"][0]["angle"]["end"] / 2, rel=1e-3)

    scenario = Scenario(geared("Belt", 80.0), PUSH)
    rec = scenario.run()
    out = scenario.report(rec)
    belt, = out["couplings"]
    assert belt["type"] == "belt" and belt["ratio"] == 0.5 and "notes" not in out
    assert belt["belt_pull_N"]["end"] == pytest.approx(tooth, rel=1e-3) and "tooth_force_N" not in belt
    assert "leave out what the belt's tension puts on their bearings" in belt["acts"]
    assert out["joints"][1]["angle"]["end"] == pytest.approx(out["joints"][0]["angle"]["end"] / 2, rel=1e-3)  # the same way
    assert belt["torque_on_Output_Nm"]["end"] == pytest.approx(I2 * 0.5 * 0.3 / SEEN, rel=1e-3)
    assert out["series"]["columns"][-1] == "Mesh_belt_pull_N"


def test_a_ring_gear_that_is_held_meshes_through_its_own_reference():
    """A planet (r 5) on an arm inside a ring (r 20) that is part of the frame: as the Assembly workbench
    has it, a belt joint between planet and ring (they turn the same way against the arm)."""
    model = {"parts": [part("Ring", (60, 60, 5), (0, 0, -10), static=True), part("Arm", (40, 10, 5), (7.5, 0, 10), mass=0.2),
                       wheel("Planet", 5, (15, 0, 0), 0.05)],
             "joints": [joint("J1", "Carrier", "Revolute", "Ring", "Arm", (0, 0, 0)),
                        joint("J2", "Pin", "Revolute", "Arm", "Planet", (15, 0, 0)),
                        joint("J3", "Teeth", "Belt", "Planet", "Ring", (15, 0, 0), point_b=[0, 0, 0], axis_b=[0, 0, 1],
                              radius=5.0, radius_b=20.0, ratio=0.25, relative_to="Carrier",
                              terms=[{"joint": "J2", "coef": 1.0, "motion": "angle", "part": "Planet"},
                                     {"joint": "J1", "coef": 4.0, "motion": "angle", "part": "Ring"}])]}
    scenario = Scenario(model, {"duration": 0.1, "steps": 10, "gravity": [0, 0, 0],
                                "joints": [{"joint": "Carrier", "torque": 0.01}]})
    out = scenario.report(scenario.run())
    teeth, = out["couplings"]
    assert teeth["relative_to"] == "Carrier" and "pitch circles touch" in teeth["acts"]
    carrier, pin = out["joints"]
    assert pin["angle"]["end"] == pytest.approx(-4 * carrier["angle"]["end"], rel=1e-3)
    # the arm with the planet on it, and the planet's own spin: three times the arm's, the other way
    spin = 0.5 * 0.05 * 0.005 ** 2
    seen = 0.2 * (0.04 ** 2 + 0.01 ** 2) / 12 + 0.2 * 0.0075 ** 2 + 0.05 * 0.015 ** 2 + spin * 9
    assert carrier["angle"]["end_speed"] == pytest.approx(math.degrees(0.01 / seen * 0.1), rel=1e-3)
    # the ring's teeth turn the planet about its pin
    assert teeth["tooth_force_N"]["end"] == pytest.approx(spin * 3 * 0.01 / seen / 0.005, rel=1e-3)


def test_what_a_coupling_cannot_do_is_said():
    for change, args, message in [
        ({}, {"joints": [{"joint": "Motor", "speed": 90}, {"joint": "Output", "speed": -45}]},
         r"Motor and Output are both driven or given a starting speed, but the joints and couplings between them "
         r"\(Mesh\) leave them one motion: drive one of them"),
        ({}, {"joints": [{"joint": "Motor", "speed": 90}, {"joint": "Output", "initial_speed": 10}]}, "Motor and Output are both"),
        ({}, {"joints": [{"joint": "Mesh", "speed": 90}]},
         "Mesh is a gears joint: it has no position of its own to drive or measure; drive one of the joints it couples"),
        ({}, {"ignore_joints": ["Output"]},
         r"Mesh couples Output, which is in ignore_joints: keep that joint, or pass ignore_joints=\['J3'\]"),
        ({"terms": None}, {}, r"Mesh is a gears joint, which the simulation cannot follow here: nothing says which joints "
                              r"it couples. Change that, or pass ignore_joints=\['J3'\]"),
        ({"problem": "Small has no joint to turn on"}, {}, "cannot follow here: Small has no joint to turn on"),
        ({"terms": [{"joint": "J1", "coef": 0.5, "motion": "slide", "part": "Small"},
                    {"joint": "J2", "coef": 1.0, "motion": "angle", "part": "Large"}]}, {}, "Mesh moves Motor, which does not slide"),
    ]:
        with pytest.raises(SimulationError, match=message):
            Scenario(geared(**change), dict({"duration": 0.1, "steps": 5}, **args))
    # a motor on one side is what couplings are for, and one that is ignored leaves two free wheels
    scenario = Scenario(geared(), {"duration": 0.1, "steps": 5, "joints": [{"joint": "Output", "speed": 90}]})
    assert scenario.report(scenario.run())["joints"][0]["angle"]["end"] == pytest.approx(-18.0, rel=1e-3)
    scenario = Scenario(geared(), dict(PUSH, ignore_joints=["Mesh"]))
    out = scenario.report(scenario.run())
    assert "couplings" not in out and out["joints"][1]["angle"]["end"] == 0.0
    # with the large wheel held there is nothing left to couple: the joint between two held parts does not move
    scenario = Scenario(geared(), dict(PUSH, hold=["Large"]))
    out = scenario.report(scenario.run())
    assert "couplings" in out and out["joints"][0]["angle"]["end"] == pytest.approx(0.0, abs=1e-9)
    assert out["notes"] == ["Motor cannot move: the joints and the couplings (Mesh) hold it still (a gear in mesh with one "
                            "that is held, or meshes that ask for different turns)"]
    assert out["couplings"][0]["torque_on_Motor_Nm"]["end"] == pytest.approx(-0.3, rel=1e-3)  # it holds the torque
    # a second coupling that says the same again is run, with a word on what cannot be known
    model = geared()
    model["joints"].append(dict(model["joints"][2], name="J4", label="Twin"))
    scenario = Scenario(model, PUSH)
    assert any(note.startswith("Twin only repeats what the joints and the other couplings say already")
               for note in scenario.notes)
    out = scenario.report(scenario.run())
    assert out["joints"][0]["angle"]["end_speed"] == pytest.approx(math.degrees(0.3 / SEEN * 0.2), rel=1e-3)


def test_a_screw_and_a_rack_as_the_assembly_has_them():
    # a screw joint between the screw and its nut, pitch 5 mm: the motor on the screw's bearing lifts the nut
    model = {"parts": [part("Frame", (100, 40, 5), (0, 0, -10), static=True), wheel("Screw", 6, (0, 0, 50), 0.3),
                       part("Nut", (50, 50, 20), (0, 0, 30), mass=2.0)],
             "joints": [joint("J1", "Spin", "Revolute", "Frame", "Screw", (0, 0, 0)),
                        joint("J2", "Guide", "Slider", "Frame", "Nut", (0, 0, 30)),
                        joint("J3", "Thread", "Screw", "Screw", "Nut", (0, 0, 30), point_b=[0, 0, 30], axis_b=[0, 0, 1],
                              pitch=5.0)]}
    scenario = Scenario(model, {"duration": 0.2, "steps": 20, "joints": [{"joint": "Spin", "speed": -360.0}]})
    rec = scenario.run()
    out = scenario.report(rec)
    spin, guide = out["joints"]
    torque = 2.0 * G * 0.005 / (2 * math.pi)
    assert guide["travel"]["end"] == pytest.approx(1.0, rel=1e-4) and guide["travel"]["end_speed"] == pytest.approx(5.0, rel=1e-4)
    assert spin["angle"]["drive_torque_Nm"]["end"] == pytest.approx(-torque, rel=1e-3)
    assert spin["angle"]["drive_power_W"]["end"] == pytest.approx(2.0 * G * 0.005, rel=1e-3)  # the weight times its speed
    thread, = out["couplings"]
    assert (thread["type"], thread["lead_mm"], thread["between"]) == ("screw", 5.0, ["Screw", "Nut"])
    assert thread["thread_force_N"]["end"] == pytest.approx(2.0 * G, rel=1e-3)
    assert thread["torque_Nm"]["end"] == pytest.approx(-torque, rel=1e-3)
    assert guide["moment_Nm"]["end"] == pytest.approx(torque, rel=1e-3)  # the guide keeps the nut from turning
    assert "Thread_thread_force_N" in out["series"]["columns"] and '"Thread_torque_Nm"' in scenario.csv(rec)
    with pytest.raises(SimulationError, match=r"Spin and Guide are both driven"):
        Scenario(model, {"joints": [{"joint": "Spin", "speed": 360}, {"joint": "Guide", "speed": 1}]})
    model["joints"][2]["pitch"] = 0.0
    with pytest.raises(SimulationError, match=r"Thread has no pitch \(the lead of its thread, mm per turn\)"):
        Scenario(model, {})

    # a rack (the first part) on a pinion of radius 12 mm: its weight turns the pinion
    pinion = wheel("Pinion", 12, (0, 0, 0), 0.4, axis=1)
    model = {"parts": [part("Frame", (100, 40, 5), (0, 50, -10), static=True), pinion, part("Rack", (10, 10, 200), (17, 0, 0), mass=1.2)],
             "joints": [joint("J1", "Turn", "Revolute", "Frame", "Pinion", (0, 0, 0), (0, 1, 0)),
                        joint("J2", "Rail", "Slider", "Frame", "Rack", (17, 0, 0)),
                        joint("J3", "Teeth", "RackPinion", "Rack", "Pinion", (12, 0, 0), point_b=[0, 0, 0], axis_b=[0, 1, 0],
                              radius=12.0,
                              terms=[{"joint": "J2", "coef": 1.0, "motion": "slide", "part": "Rack"},
                                     {"joint": "J1", "coef": math.radians(12.0), "motion": "angle", "part": "Pinion"}])]}
    scenario = Scenario(model, {"duration": 0.3, "steps": 30})
    out = scenario.report(scenario.run())
    fall = 1.2 * G / (1.2 + 0.5 * 0.4)
    turn, rail = out["joints"]
    assert rail["travel"]["end_speed"] == pytest.approx(-fall * 0.3 * 1000, rel=1e-3)
    assert turn["angle"]["end_speed"] == pytest.approx(math.degrees(fall * 0.3 / 0.012), rel=1e-3)
    teeth, = out["couplings"]
    assert teeth["type"] == "rack and pinion" and teeth["rack_force_N"]["end"] == pytest.approx(1.2 * (G - fall), rel=1e-3)
    assert teeth["force_on_Rail_N"]["end"] == pytest.approx(1.2 * (G - fall), rel=1e-3)
    assert teeth["torque_on_Turn_Nm"]["end"] == pytest.approx(1.2 * (G - fall) * 0.012, rel=1e-3)
    assert turn["force_N"]["end"] == pytest.approx(0.4 * G + 1.2 * (G - fall), rel=1e-3)  # its weight and the rack's push


def test_distance_and_angle_joints_as_the_assembly_has_them():
    start = math.radians(5)
    x, z = 250 * math.sin(start), -250 * math.cos(start)
    model = {"parts": [part("Base", (40, 40, 40), (0, 0, 20), static=True), part("Bob", (20, 20, 20), (x, 0, z), mass=0.3)],
             "joints": [joint("J", "String", "Distance", "Base", "Bob", (0, 0, 0), point_b=[x, 0, z], axis_b=[0, 0, 1],
                              mate="distance")]}
    scenario = Scenario(model, {"duration": 0.6, "steps": 60})
    rec = scenario.run()
    out = scenario.report(rec)
    string, = out["joints"]
    assert string == {"joint": "String", "type": "distance", "holds": "the distance between two points (250 mm)",
                      "force_N": {"peak": pytest.approx(0.3 * G * (3 - 2 * math.cos(start)), rel=1e-3),
                                  "at_s": pytest.approx(0.25 * 2 * math.pi * math.sqrt(0.25 / G), abs=0.011),
                                  "end": pytest.approx(0.3 * G, rel=0.01)}}
    assert '"String_force_N"' in scenario.csv(rec)
    for change, args, message in [
        ({"mate": None, "problem": "between a flat face and a cylinder"}, {},
         r"String is a distance joint between a flat face and a cylinder, which the simulation cannot follow \(it follows "
         r"distance joints between vertices, straight edges and flat faces\). Replace it, or pass ignore_joints=\['J'\]"),
        ({"point_b": [0, 0, 0]}, {}, r"the two points of String are in one place: that is a ball joint; change the joint, "
                                     r"or pass ignore_joints=\['J'\]"),
        ({}, {"joints": [{"joint": "String", "speed": 1}]}, "String is a distance joint: it has no position of its own"),
    ]:
        with pytest.raises(SimulationError, match=message):
            Scenario({"parts": model["parts"], "joints": [dict(model["joints"][0], **change)]}, dict({"duration": 0.1}, **args))

    # a face of the block 7 mm over a face of the base; the joint names the block first, so the two are swapped
    model = {"parts": [part("Base", (40, 40, 40), (0, 0, -20), static=True), part("Block", (20, 20, 20), (0, 0, 17), mass=0.3)],
             "joints": [joint("J", "Gap", "Distance", "Block", "Base", (0, 0, 7), (0, 0, -1), point_b=[10, 10, 0],
                              axis_b=[0, 0, 1], mate="plane", swap=True)]}
    scenario = Scenario(model, {"duration": 0.2, "steps": 20, "forces": [{"part": "Block", "force": [0.3, 0, 0]}]})
    out = scenario.report(scenario.run())
    assert out["joints"][0]["holds"] == "two faces parallel and 7 mm apart"
    assert out["joints"][0]["force_N"]["end"] == pytest.approx(0.3 * G, rel=1e-3)
    assert out["moving"][0]["position_mm"] == pytest.approx([0.5 * 1000 * 0.2 ** 2 * 1.005, 0, 17], abs=1e-2)

    # an angle joint of 90 degrees between a plate on a ball joint and the base: the torque about Y is held
    model = {"parts": [part("Base", (40, 40, 40), (0, 0, -20), static=True), part("Plate", (200, 100, 10), (50, 20, 0), mass=1.0)],
             "joints": [joint("J1", "Ball", "Ball", "Base", "Plate", (0, 0, 0)),
                        joint("J2", "Square", "Perpendicular", "Base", "Plate", (0, 0, 0), point_b=[0, 0, 0], axis_b=[1, 0, 0],
                              mate="angle")]}
    scenario = Scenario(model, {"duration": 0.05, "steps": 5, "gravity": [0, 0, 0],
                                "forces": [{"part": "Plate", "torque": [0, 0.25, 0]}]})
    rec = scenario.run()
    out = scenario.report(rec)
    ball, square = out["joints"]
    assert square["type"] == "perpendicular" and square["holds"] == "the angle between two axes (90 deg)"
    assert square["moment_Nm"]["end"] == pytest.approx(0.25, rel=1e-3) and square["force_N"]["peak"] == pytest.approx(0.0, abs=1e-9)
    assert '"Square_moment_Nm"' in scenario.csv(rec) and out["moving"][0]["turned_deg"] == pytest.approx(0.0, abs=1e-3)


# ----------------------------------------------------------------------
# the forces on one part, as the loads of a stress analysis
# ----------------------------------------------------------------------

def loads_on(model, args, ref, at=None):
    scenario = Scenario(model, args)
    watch = scenario.watch(ref, at)
    scenario.run()
    out = watch.result()
    return out["part_loads"], out["analyze_stress_arguments"]


ARM_M, ARM_D = 0.5, 0.1  # the arm of swing_arm: its mass, and how far its centre of mass is from the hinge (m)
ARM_I = ARM_M * (0.2 ** 2 + 0.02 ** 2) / 12 + ARM_M * ARM_D ** 2  # about the hinge


def test_the_loads_on_a_pendulum_at_the_bottom_of_its_swing():
    loads, args = loads_on(swing_arm(faces_a=["Face1"], faces_b=["Face3", "Face4"]), {"duration": 0.4, "steps": 40}, "Arm")
    spin2 = 2 * ARM_M * G * ARM_D / ARM_I  # w^2 straight down, from the energy
    force = ARM_M * (G + spin2 * ARM_D)  # the hinge carries the weight and turns the arm round
    assert loads["part"] == "Arm" and loads["mass_kg"] == 0.5 and loads["centre_of_mass_mm"] == [100.0, 0.0, 0.0]
    assert loads["moment"] == "the largest joint force on the part: 12.24 N in Hinge"
    # a quarter of the period, which from level is 1.18 times that of small swings
    quarter = 0.25 * 2 * math.pi * math.sqrt(ARM_I / (ARM_M * G * ARM_D)) * 1.18034
    assert loads["at_s"] == pytest.approx(quarter, abs=0.002) and "the part's own coordinates" in loads["frame"]
    hinge, = loads["loads"]
    # in the arm's own coordinates it still lies along +X: the hinge pulls it back, and gravity points along it
    assert hinge["from"] == "Hinge (revolute joint to Base)" and hinge["faces"] == ["Face3", "Face4"]
    assert hinge["force_N"] == pytest.approx([-force, 0, 0], abs=2e-3 * force) and hinge["size_N"] == pytest.approx(force, rel=1e-4)
    assert hinge["at_mm"] == pytest.approx([0, 0, 0], abs=1e-6) and "moment_Nm" not in hinge
    assert loads["gravity_m_s2"] == pytest.approx([G, 0, 0], abs=0.01)
    assert loads["acceleration_m_s2"] == pytest.approx([-spin2 * ARM_D, 0, 0], abs=0.03)
    assert loads["angular_velocity_deg_s"] == pytest.approx([0, math.degrees(math.sqrt(spin2)), 0], rel=1e-4, abs=1e-6)
    balance = loads["balance"]
    assert balance["balanced"] is True and balance["off_percent"] < 1e-3
    assert balance["forces_and_weight_N"] == balance["mass_times_acceleration_N"]
    assert balance["mass_times_acceleration_N"] == pytest.approx([-ARM_M * spin2 * ARM_D, 0, 0], abs=0.02)
    assert "faces_to_choose" not in loads
    # the same as arguments of analyze_stress
    assert args == {
        "object": "Arm",
        "loads": [{"faces": ["Face3", "Face4"], "force": pytest.approx(force, rel=1e-4),
                   "direction": pytest.approx([-1, 0, 0], abs=2e-3), "point": pytest.approx([0, 0, 0], abs=1e-6)}],
        "gravity": True, "gravity_direction": pytest.approx([1, 0, 0], abs=2e-3),
        "rotation": {"rpm": pytest.approx(math.sqrt(spin2) * 60 / (2 * math.pi), rel=1e-4), "axis": [0.0, 1.0, 0.0],
                     "point": [100.0, 0.0, 0.0]},
        "inertia_relief": True}
    assert any("gravity may also be left out" in note for note in loads["notes"])


def test_the_loads_at_a_time_and_on_the_part_that_is_held():
    # the moment of release: the arm starts to fall about the hinge, which carries what is left of the weight
    loads, args = loads_on(swing_arm(faces_a=["Face1"]), {"duration": 0.4, "steps": 40}, "Arm", 0.0)
    alpha = ARM_M * G * ARM_D / ARM_I
    assert loads["moment"] == "the time asked for (the step that ends then)" and loads["at_s"] == 0.001
    hinge, = loads["loads"]
    assert hinge["force_N"] == pytest.approx([0, 0, ARM_M * (G - alpha * ARM_D)], abs=1e-3)
    assert loads["acceleration_m_s2"] == pytest.approx([0, 0, -alpha * ARM_D], abs=1e-3)
    assert loads["angular_acceleration_deg_s2"] == pytest.approx([0, math.degrees(alpha), 0], rel=1e-4)
    assert loads["balance"]["balanced"] is True and loads["balance"]["to_turn_the_part_Nm"] == pytest.approx(
        [0, (ARM_I - ARM_M * ARM_D ** 2) * alpha, 0], abs=1e-6)
    # nothing says which faces the hinge has on the arm: the load is there, the faces are left to be chosen
    assert hinge["faces"] == [] and loads["faces_to_choose"] == ["Hinge (revolute joint to Base): the faces of the joint Hinge"]
    assert args == {"object": "Arm", "gravity": True, "inertia_relief": True,
                    "loads": [{"faces": [], "force": pytest.approx(ARM_M * (G - alpha * ARM_D), rel=1e-4),
                               "direction": pytest.approx([0, 0, 1], abs=1e-3), "point": pytest.approx([0, 0, 0], abs=1e-6)}]}
    assert any("fill them in from get_topology" in note for note in loads["notes"])

    # the base carries the opposite, and is held: it has faces to fix, not a motion to balance
    loads, args = loads_on(swing_arm(faces_a=["Face1"]), {"duration": 0.4, "steps": 40}, "Base", 0.0)
    assert loads["loads"] == [{"from": "Hinge (revolute joint to Arm)", "faces": ["Face1"], "size_N": pytest.approx(1.235, rel=1e-3),
                               "force_N": pytest.approx([0, 0, -ARM_M * (G - alpha * ARM_D)], abs=1e-3),
                               "at_mm": pytest.approx([0, 0, 0], abs=1e-6)}]
    assert "balance" not in loads and "mass_kg" not in loads
    note, = loads["notes"]
    assert note.startswith("Base is held in place (grounded, held, or fixed to a part that is): what holds it carries 1.235 N and ")
    assert note.endswith(" N m (about its centre of mass), without its own weight, which is not known (no material). "
                         "Fix the faces that hold it in analyze_stress")
    assert set(args) == {"object", "loads"} and args["loads"][0]["faces"] == ["Face1"]

    for at, message in [(0.5, r"loads_at \(0.5 s\) is outside the run: 0 to 0.4 s"), (-1, "is outside the run")]:
        with pytest.raises(SimulationError, match=message):
            Scenario(swing_arm(), {"duration": 0.4}).watch("Arm", at)
    with pytest.raises(SimulationError, match="no part named 'Elbow'"):
        Scenario(swing_arm(), {"duration": 0.4}).watch("Elbow")


def test_a_motor_and_a_stop_are_part_of_what_a_joint_does_to_the_part():
    # a motor holds the arm level: the hinge carries the weight, and the motor's torque is its moment about the axis
    loads, args = loads_on(swing_arm(), {"duration": 0.1, "steps": 10, "joints": [{"joint": "Hinge", "speed": 0}]}, "Arm")
    hinge, = loads["loads"]
    assert hinge["force_N"] == pytest.approx([0, 0, ARM_M * G], rel=1e-4)
    assert hinge["moment_Nm"] == pytest.approx([0, -ARM_M * G * ARM_D, 0], rel=1e-4) and hinge["includes"] == "motor -0.4903 N m"
    assert loads["balance"]["balanced"] is True and loads["acceleration_m_s2"] == [0.0, 0.0, 0.0]
    assert args["loads"][1] == {"faces": [], "moment": pytest.approx([0, -ARM_M * G * ARM_D, 0], rel=1e-4)}
    assert args["gravity"] is True and "gravity_direction" not in args and "rotation" not in args
    # falling onto a stop: the largest joint force is the blow, which is said
    loads, _args = loads_on(swing_arm(limits={"max_angle": 30.0}), {"duration": 0.3, "steps": 30}, "Arm")
    assert any("Hinge reached its stop" in note and "depends on the time step" in note for note in loads["notes"])
    assert "stop" in loads["loads"][0]["includes"]
    # on the moon the weight is not what analyze_stress would apply
    loads, args = loads_on(swing_arm(), {"duration": 0.1, "steps": 10, "gravity": [0, 0, -1.62]}, "Arm", 0.0)
    assert "gravity" not in args and any(note.startswith("gravity is 1.62 m/s^2 here") for note in loads["notes"])


def test_the_loads_on_a_part_that_is_fixed_to_another():
    """A weight glued to the arm moves with it: what the glue carries is what it takes to move the weight
    the way the arm does."""
    model = swing_arm(faces_b=["Face3"])
    model["parts"].append(part("Weight", (20, 20, 20), (190, 0, 20), mass=0.5))
    model["joints"].append(joint("Glue", "Glue", "Fixed", "Arm", "Weight", (190, 0, 10), faces_a=["Face6"], faces_b=["Face5"]))
    about = ARM_I + 0.5 * (0.02 ** 2 + 0.02 ** 2) / 12 + 0.5 * (0.19 ** 2 + 0.02 ** 2)
    alpha = (0.5 * 0.1 + 0.5 * 0.19) * G / about  # at release, about +Y
    acc = [alpha * 0.02, 0.0, -alpha * 0.19]  # of the weight's centre
    force = [0.5 * acc[0], 0.0, 0.5 * (acc[2] + G)]
    moment = 0.5 * (0.02 ** 2 + 0.02 ** 2) / 12 * alpha + 0.01 * force[0]  # about the glued point, 10 mm under the centre
    loads, args = loads_on(model, {"duration": 0.3, "steps": 30}, "Weight", 0.0)
    glue, = loads["loads"]
    assert glue["from"] == "Glue (fixed joint to Arm)" and glue["faces"] == ["Face5"]
    assert glue["force_N"] == pytest.approx(force, abs=1e-3) and glue["at_mm"] == pytest.approx([190, 0, 10])
    assert glue["moment_Nm"] == pytest.approx([0, moment, 0], abs=1e-5)
    assert loads["acceleration_m_s2"] == pytest.approx(acc, abs=2e-3) and "balance" not in loads
    assert "The load of the fixed joint Glue is what the other loads leave for it to carry" in loads["notes"][0]
    assert args["inertia_relief"] is True and [load["faces"] for load in args["loads"]] == [["Face5"], ["Face5"]]
    # the arm has the hinge as well, and the same from the glue the other way
    loads, args = loads_on(model, {"duration": 0.3, "steps": 30}, "Arm", 0.0)
    hinge, glue = loads["loads"]
    assert glue["force_N"] == pytest.approx([-c for c in force], abs=1e-3) and glue["faces"] == ["Face6"]
    assert glue["moment_Nm"] == pytest.approx([0, -moment, 0], abs=1e-5)
    # together they hold the two parts up, less what lets them fall
    total = 1.0 * G - (0.5 * 0.1 + 0.5 * 0.19) * alpha
    assert hinge["force_N"][2] == pytest.approx(total, abs=1e-3) and hinge["faces"] == ["Face3"]
    # glued in two places, nothing says which carries what
    model["parts"].append(part("Clip", (10, 10, 10), (100, 0, 15), mass=0.01))
    model["joints"] += [joint("G2", "G2", "Fixed", "Arm", "Clip", (100, 0, 10)), joint("G3", "G3", "Fixed", "Weight", "Clip", (150, 0, 15))]
    loads, args = loads_on(model, {"duration": 0.3, "steps": 30}, "Clip", 0.0)
    assert loads["loads"] == [] and "inertia_relief" not in args
    assert "through 2 fixed joints" in loads["notes"][0] and "how they share that is not known" in loads["notes"][0]


def test_tooth_forces_coupling_torques_and_the_thread_are_loads_on_the_part():
    # the large wheel of two that mesh: its bearing and the tooth force are a couple that spins it up
    loads, args = loads_on(geared(), PUSH, "Large")
    tooth = I2 * 0.5 * 0.3 / SEEN / R2
    bearing, teeth = loads["loads"]
    assert bearing["from"] == "Output (revolute joint to Frame)" and bearing["size_N"] == pytest.approx(tooth, rel=1e-4)
    assert teeth["from"] == "Mesh (tooth force from Small where the pitch circles touch)"
    assert teeth["size_N"] == pytest.approx(tooth, rel=1e-4)
    assert [a + b for a, b in zip(bearing["force_N"], teeth["force_N"])] == pytest.approx([0, 0, 0], abs=1e-6)
    # it acts on the pitch circle of the wheel (which has turned: the point is where that is on the part as drawn)
    assert math.hypot(teeth["at_mm"][0] - 30.0, teeth["at_mm"][1]) == pytest.approx(20.0, rel=1e-4) and teeth["at_mm"][2] == 0.0
    balance = loads["balance"]
    assert balance["balanced"] is True and balance["to_turn_the_part_Nm"] == pytest.approx([0, 0, -I2 * 0.5 * 0.3 / SEEN], rel=1e-4)
    assert loads["faces_to_choose"][1] == "Mesh (tooth force from Small where the pitch circles touch): the flank of the tooth in mesh"
    assert args["rotation"]["axis"] == [0.0, 0.0, -1.0] and args["inertia_relief"] is True and "gravity" not in args
    # where the radii do not say where the teeth are, the coupling is a torque about the wheel's joint
    loads, args = loads_on(geared(apart=80.0), PUSH, "Large")
    assert loads["loads"] == [{"from": "Mesh (what the gears put into the joint Output)", "faces": [],
                               "moment_Nm": pytest.approx([0, 0, -I2 * 0.5 * 0.3 / SEEN], rel=1e-4), "about_mm": [80.0, 0.0, 0.0]}]
    assert loads["balance"]["balanced"] is True
    assert loads_on(geared("Belt", 80.0), PUSH, "Large")[0]["loads"][0]["from"] == "Mesh (what the belt puts into the joint Output)"

    # a nut lifted by a screw: the thread carries its weight and turns it, the guide keeps it from turning
    model = {"parts": [part("Frame", (100, 40, 5), (0, 0, -10), static=True), wheel("Screw", 6, (0, 0, 50), 0.3),
                       part("Nut", (50, 50, 20), (0, 0, 30), mass=2.0)],
             "joints": [joint("J1", "Spin", "Revolute", "Frame", "Screw", (0, 0, 0)),
                        joint("J2", "Guide", "Slider", "Frame", "Nut", (0, 0, 30), faces_b=["Face1", "Face2"]),
                        joint("J3", "Thread", "Screw", "Screw", "Nut", (0, 0, 30), point_b=[0, 0, 30], axis_b=[0, 0, 1],
                              pitch=5.0, faces_b=["Face7"])]}
    loads, args = loads_on(model, {"duration": 0.2, "steps": 20, "joints": [{"joint": "Spin", "speed": -360.0}]}, "Nut")
    torque = 2.0 * G * 0.005 / (2 * math.pi)
    assert [(item["from"], item["faces"]) for item in loads["loads"]] == [
        ("Guide (slider joint to Frame)", ["Face1", "Face2"]), ("Thread (the thread: its force along the screw)", ["Face7"]),
        ("Thread (the thread: its torque about the screw)", ["Face7"])]
    assert loads["loads"][0]["moment_Nm"] == pytest.approx([0, 0, torque], rel=1e-4)
    assert loads["loads"][1]["force_N"] == pytest.approx([0, 0, 2.0 * G], rel=1e-4)
    assert loads["loads"][2]["moment_Nm"] == pytest.approx([0, 0, -torque], rel=1e-4)
    assert loads["balance"]["balanced"] is True and "faces_to_choose" not in loads and "notes" not in loads
    assert args == {"object": "Nut", "gravity": True, "inertia_relief": True, "loads": [
        {"faces": ["Face1", "Face2"], "moment": pytest.approx([0, 0, torque], rel=1e-4)},
        {"faces": ["Face7"], "force": pytest.approx(2.0 * G, rel=1e-4), "direction": [0.0, 0.0, 1.0], "point": [0.0, 0.0, 30.0]},
        {"faces": ["Face7"], "moment": pytest.approx([0, 0, -torque], rel=1e-4)}]}


def test_springs_applied_forces_and_contacts_are_loads_on_the_part():
    model = {"parts": [part("Block", (20, 20, 20), (0, 0, 0), mass=0.2), part("Wall", (10, 100, 100), (-100, 0, 0), static=True)],
             "joints": []}
    loads, args = loads_on(model, {"duration": 0.02, "steps": 20, "gravity": [0, 0, 0],
                                   "springs": [{"name": "tie", "a": "Wall", "b": "Block", "stiffness": 1.0, "point_b": [10, 0, 0]}],
                                   "forces": [{"part": "Block", "force": [5, 0, 0], "at": [10, 0, 0]}]}, "Block", 0.02)
    pull, push = loads["loads"]
    # pushed against the spring, the block is at (F / k) (1 - cos w t), and the spring pulls back with k times that
    # (over the last step of 1 ms: at its middle)
    held = 5.0 * (1 - math.cos(math.sqrt(1000.0 / 0.2) * 0.0195))
    assert pull["from"] == "spring tie" and pull["force_N"] == pytest.approx([-held, 0, 0], abs=0.005 * held)
    assert pull["at_mm"] == [10.0, 0.0, 0.0]  # on the part as drawn, though it has moved 4 mm by now
    assert push == {"from": "forces[0] (applied)", "force_N": [5.0, 0.0, 0.0], "size_N": 5.0, "at_mm": [10.0, 0.0, 0.0], "faces": []}
    assert loads["acceleration_m_s2"] == pytest.approx([(5.0 - held) / 0.2, 0, 0], abs=0.5) and loads["balance"]["balanced"] is True
    assert loads["balance"]["force_difference_N"] == pytest.approx(0.0, abs=1e-9)
    assert loads["faces_to_choose"] == ["spring tie: where the spring is attached", "forces[0] (applied): where the force is applied"]
    assert "gravity" not in args and args["inertia_relief"] is True

    # a block dropped on the floor: the largest load is the blow, which depends on the time step and is said to
    model = {"parts": [part("Block", (20, 20, 20), (0, 0, 30), mass=0.008)], "joints": []}
    loads, _args = loads_on(model, {"duration": 0.3, "steps": 30, "floor": 0}, "Block")
    assert loads["moment"] == "the largest load on the part" and loads["at_s"] == pytest.approx(math.sqrt(2 * 0.02 / G), abs=0.002)
    assert loads["loads"][0]["size_N"] > 10 * 0.008 * G and loads["balance"]["balanced"] is True
    assert any(note.startswith("at this moment the part struck something. The force of a blow is spread over one time "
                               "step (1 ms)") for note in loads["notes"])
    # at rest it stands on its weight, under the middle of its lower face
    loads, args = loads_on(model, {"duration": 0.3, "steps": 30, "floor": 0}, "Block", 0.3)
    floor, = loads["loads"]
    assert floor["from"] == "contact with the floor" and floor["force_N"] == pytest.approx([0, 0, 0.008 * G], abs=1e-6)
    assert floor["at_mm"] == pytest.approx([0, 0, 20], abs=1e-3) and "moment_Nm" not in floor
    assert loads["balance"]["balanced"] is True and loads["acceleration_m_s2"] == pytest.approx([0, 0, 0], abs=1e-6)
    assert loads["faces_to_choose"] == ["contact with the floor: the faces that touch"]
    assert not any("struck" in note for note in loads["notes"])
    assert args["loads"] == [{"faces": [], "force": pytest.approx(0.008 * G, rel=1e-4), "direction": pytest.approx([0, 0, 1], abs=1e-5),
                              "point": pytest.approx([0, 0, 20], abs=1e-3)}]


def test_the_tool_takes_the_part_and_the_moment():
    from openfillet.tools import build_registry

    tool = build_registry().get("simulate_dynamics")
    properties = tool.parameters["properties"]
    assert properties["loads_on"]["type"] == "string" and properties["loads_at"]["type"] == "number"
    assert "analyze_stress" in properties["loads_on"]["description"] and "largest" in properties["loads_at"]["description"]
    for word in ("gears", "belts", "racks", "screws", "distance", "parallel", "tooth force", "loads_on", "analyze_stress"):
        assert word in tool.description.lower()
    assert "part_loads" in properties["loads_on"]["description"]


def four_bar():
    """A crank (40 mm, driven), a coupler (120 mm) and a rocker (80 mm) on pivots 100 mm apart, in the XZ plane."""
    a, d, lean = (0.0, 0.0, 0.0), (100.0, 0.0, 0.0), math.radians(60)
    b = (40 * math.cos(lean), 0.0, 40 * math.sin(lean))
    gap = math.hypot(d[0] - b[0], d[2] - b[2])
    along = (120 ** 2 - 80 ** 2 + gap ** 2) / (2 * gap)
    up = math.sqrt(120 ** 2 - along ** 2)
    ux, uz = (d[0] - b[0]) / gap, (d[2] - b[2]) / gap
    c = (b[0] + along * ux - up * uz, 0.0, b[2] + along * uz + up * ux)

    def bar(name, p, q, mass):
        length = math.dist(p, q)
        out = part(name, (length, 10, 10), [(p[i] + q[i]) / 2 for i in range(3)], mass=mass)
        x, z = (q[0] - p[0]) / length, (q[2] - p[2]) / length
        slender = mass * length ** 2 / 12
        out["inertia"] = [[slender * z * z + 1, 0, -slender * x * z], [0, slender + 1, 0], [-slender * x * z, 0, slender * x * x + 1]]
        return out

    return {"parts": [part("Ground", (120, 10, 10), (50, 0, -20), static=True), bar("Crank", a, b, 0.1),
                      bar("Coupler", b, c, 0.3), bar("Rocker", c, d, 0.2)],
            "joints": [joint("JA", "A", "Revolute", "Ground", "Crank", a, (0, 1, 0)),
                       joint("JB", "B", "Revolute", "Crank", "Coupler", b, (0, 1, 0)),
                       joint("JC", "C", "Revolute", "Coupler", "Rocker", c, (0, 1, 0)),
                       joint("JD", "D", "Revolute", "Rocker", "Ground", d, (0, 1, 0))]}


def test_the_loads_on_the_coupler_of_a_four_bar_move_it_the_way_it_moves():
    model = four_bar()
    scenario = Scenario(model, {"duration": 0.2, "steps": 200, "time_step": 1.0, "joints": [{"joint": "A", "speed": 360}]})
    watch = scenario.watch("Coupler", 0.15)
    rec = scenario.run()
    loads = watch.result()["part_loads"]
    # the joints of the loop are solved as one system for this. The run starts at speed: with the crank at
    # 360 deg/s the coupler and the rocker turn as the loop makes them (v_B + w2 x BC = w3 x DC)
    a, b, c, d = (j["point"] for j in model["joints"])
    spin = 2 * math.pi
    v_b = (spin * b[2], -spin * b[0])
    bc, dc = (c[0] - b[0], c[2] - b[2]), (c[0] - d[0], c[2] - d[2])
    det = bc[1] * dc[0] - dc[1] * bc[0]
    w2 = (-v_b[0] * dc[0] - dc[1] * v_b[1]) / det
    w3 = (-bc[1] * v_b[1] - bc[0] * v_b[0]) / det
    v_g = (v_b[0] + w2 * bc[1] / 2, v_b[1] - w2 * bc[0] / 2)
    about = [mass * length ** 2 / 12 + 1 for mass, length in ((0.1, 40), (0.3, 120), (0.2, 80))]  # kg mm^2, as four_bar has them
    kinetic = 0.5e-6 * ((about[0] + 0.1 * 20 ** 2) * spin ** 2 + 0.3 * (v_g[0] ** 2 + v_g[1] ** 2) + about[1] * w2 ** 2
                        + (about[2] + 0.2 * 40 ** 2) * w3 ** 2)
    assert rec.kinetic[0] == pytest.approx(kinetic, rel=5e-3)
    out = scenario.report(rec)
    assert out["joints"][0]["angle"]["end"] == pytest.approx(72.0, abs=1e-6)  # 360 deg/s for 0.2 s
    # what the motor put in is what the mechanism gained
    assert out["joints"][0]["angle"]["drive_work_J"] == pytest.approx(out["energy_J"]["total_change"], rel=5e-3)
    # the acceleration is that of the positions the run recorded (one sample per step: the step that ends at 0.15 s)
    k = 150
    assert rec.times[k] == pytest.approx(0.15)
    x = [rec.poses["Coupler"][n][0] for n in (k - 2, k - 1, k)]
    seen = scale(add(sub(x[2], scale(x[1], 2.0)), x[0]), 1e6)
    assert norm(loads["acceleration_m_s2"]) == pytest.approx(norm(seen), rel=1e-4)
    # and the two joint forces with the weight are the mass times it, in the part's own (turned) coordinates
    at_b, at_c = loads["loads"]
    assert (at_b["from"], at_c["from"]) == ("B (revolute joint to Crank)", "C (revolute joint to Rocker)")
    total = [at_b["force_N"][i] + at_c["force_N"][i] + 0.3 * loads["gravity_m_s2"][i] for i in range(3)]
    assert total == pytest.approx([0.3 * c for c in loads["acceleration_m_s2"]], abs=2e-4)
    assert norm(loads["gravity_m_s2"]) == pytest.approx(G, rel=1e-4) and abs(loads["gravity_m_s2"][0]) > 0.5  # it has turned
    # the joints sit at the ends of the bar as drawn
    assert math.dist(at_b["at_mm"], at_c["at_mm"]) == pytest.approx(120.0, abs=1e-3)
    assert loads["balance"]["balanced"] is True and loads["balance"]["off_percent"] < 0.1
