"""The rigid-body simulation (openfillet.dynamics) against cases with known answers: pendulums, springs,
motors, joint stops and friction, free fall, sliding, rolling and stacking; and the layer that turns
an assembly's description into a simulation and a report."""

import math

import pytest

from openfillet.dynamics import Body, Joint, Load, SimulationError, Spring, World, engine, run, step_count
from openfillet.dynamics.collide import Hull, Rim, Sphere, outermost, pair_contacts
from openfillet.dynamics.scenario import Scenario, move_profile, speed_profile
from openfillet.dynamics.vec import IDENTITY_M, m_vec, mt_vec, norm, q_from_rotvec, q_matrix, q_rotvec, sub

G = 9.80665


def box_inertia(m, a, b, c):
    return [[m * (b * b + c * c) / 12, 0, 0], [0, m * (a * a + c * c) / 12, 0], [0, 0, m * (a * a + b * b) / 12]]


def box_points(a, b, c, centre=(0, 0, 0)):
    return [(centre[0] + i * a / 2.0, centre[1] + j * b / 2.0, centre[2] + k * c / 2.0)
            for i in (-1, 1) for j in (-1, 1) for k in (-1, 1)]


def box(world, name, m, size, pos, static=False):
    body = Body(name, m, box_inertia(m, *size), pos, static=static)
    body.shapes.append(Hull(box_points(*size)))  # shapes are in the body's coordinates (origin: centre of mass)
    return world.add_body(body)


def rod(world, m=1.0, length=0.5, axis=(0, 1, 0)):
    """A slender rod along +X from the origin, hinged there."""
    i = m * length * length / 12
    body = world.add_body(Body("rod", m, [[1e-6 * m, 0, 0], [0, i, 0], [0, 0, i]], (length / 2, 0, 0)))
    joint = world.add_joint(Joint("hinge", "revolute", world.ground, body, (0, 0, 0), axis))
    return body, joint


def link(world, name, m, p, q):
    """A slender bar from p to q, both (x, z) in the plane Y = 0."""
    length = math.hypot(q[0] - p[0], q[1] - p[1])
    c, s = (q[0] - p[0]) / length, (q[1] - p[1]) / length
    along, across = 1e-6 * m, m * length * length / 12
    inertia = [[along * c * c + across * s * s, 0, (along - across) * c * s], [0, across, 0],
               [(along - across) * c * s, 0, along * s * s + across * c * c]]
    return world.add_body(Body(name, m, inertia, ((p[0] + q[0]) / 2, 0, (p[1] + q[1]) / 2)))


FOUR_BAR = (0.04, 0.12, 0.08, 0.10)  # crank AB, coupler BC, rocker DC, and from A to D on the ground (m)


def four_bar(masses=(0.05, 0.15, 0.10), theta=math.radians(60)):
    """A four-bar linkage in the XZ plane without gravity, its crank at ``theta`` from the ground link:
    the world (joints A, B, C and D, angles counter-clockwise seen with X to the right and Z up) and the
    angles of the crank, the coupler and the rocker."""
    a, b, c, d = FOUR_BAR
    world = World(gravity=(0, 0, 0))
    pa, pd, pb = (0.0, 0.0), (d, 0.0), (a * math.cos(theta), a * math.sin(theta))
    # C is b from B and c from D, on the upper side
    ex, ez = pd[0] - pb[0], pd[1] - pb[1]
    e = math.hypot(ex, ez)
    along = (b * b - c * c + e * e) / (2 * e)
    up = math.sqrt(b * b - along * along)
    pc = (pb[0] + (along * ex - up * ez) / e, pb[1] + (along * ez + up * ex) / e)
    crank, coupler, rocker = (link(world, name, m, p, q) for name, m, p, q in (
        ("crank", masses[0], pa, pb), ("coupler", masses[1], pb, pc), ("rocker", masses[2], pd, pc)))
    for name, first, second, at in (("A", world.ground, crank, pa), ("B", crank, coupler, pb),
                                    ("C", coupler, rocker, pc), ("D", world.ground, rocker, pd)):
        world.add_joint(Joint(name, "revolute", first, second, (at[0], 0, at[1]), (0, -1, 0)))
    return world, (theta, math.atan2(pc[1] - pb[1], pc[0] - pb[0]), math.atan2(pc[1] - pd[1], pc[0] - pd[0]))


def four_bar_energy(masses, angles, crank_speed):
    """The kinetic energy of the four-bar by hand: B moves with the crank, and C with the coupler about B
    as well as with the rocker about D, which gives the angular velocities of those two."""
    a, b, c, _d = FOUR_BAR
    t2, t3, t4 = angles
    w3 = a * crank_speed * math.sin(t4 - t2) / (b * math.sin(t3 - t4))
    w4 = a * crank_speed * math.sin(t2 - t3) / (c * math.sin(t4 - t3))
    # the middle of the coupler: the velocity of B, and half the coupler's length about B
    vx = -a * crank_speed * math.sin(t2) - w3 * b / 2 * math.sin(t3)
    vz = a * crank_speed * math.cos(t2) + w3 * b / 2 * math.cos(t3)
    m2, m3, m4 = masses
    return (0.5 * m2 * a * a / 3 * crank_speed ** 2 + 0.5 * m3 * (vx * vx + vz * vz) + 0.5 * m3 * b * b / 12 * w3 ** 2
            + 0.5 * m4 * c * c / 3 * w4 ** 2)


def crossings(times, values, level):
    out = []
    for k in range(1, len(values)):
        if (values[k - 1] - level) * (values[k] - level) < 0:
            f = (level - values[k - 1]) / (values[k] - values[k - 1])
            out.append(times[k - 1] + f * (times[k] - times[k - 1]))
    return out


# ----------------------------------------------------------------------
# vectors and shapes
# ----------------------------------------------------------------------

def test_rotations_round_trip():
    q = q_from_rotvec((0.3, -0.4, 1.2))
    assert q_rotvec(q) == pytest.approx((0.3, -0.4, 1.2))
    r = q_matrix(q)
    assert mt_vec(r, m_vec(r, (1.0, 2.0, 3.0))) == pytest.approx((1.0, 2.0, 3.0))
    assert q_matrix((0.0, 0.0, 0.0, 1.0)) == pytest.approx(IDENTITY_M)


def test_hull_of_a_box_and_of_points_with_some_inside():
    hull = Hull(box_points(1, 2, 3) + [(0, 0, 0), (0.2, 0.5, 1.0), (0.5, 0, 0)])
    assert (len(hull.points), len(hull.planes), len(hull.edges), hull.boxed) == (8, 6, 12, False)
    assert hull.depth((0, 0, 0))[0] == pytest.approx(0.5) and hull.depth((0.6, 0, 0))[0] == pytest.approx(-0.1)
    point, distance = hull.closest((2.0, 0.0, 0.0))
    assert point == pytest.approx((0.5, 0.0, 0.0)) and distance == pytest.approx(1.5)
    # flat or too few points: the bounding box stands in
    flat = Hull([(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0)])
    assert flat.boxed and len(flat.planes) == 6


def test_large_point_sets_are_thinned_to_the_outermost_points():
    points = []
    for i in range(40):
        for j in range(60):
            lat, lon = math.pi * (i + 0.5) / 40, 2 * math.pi * j / 60
            points.append((5 * math.sin(lat) * math.cos(lon), 5 * math.sin(lat) * math.sin(lon), 5 * math.cos(lat)))
    assert len(outermost(points)) <= 518
    hull = Hull(points)
    assert not hull.boxed and len(hull.points) <= 70
    assert hull.radius == pytest.approx(5.0, rel=0.02) and norm(hull.center) < 0.2


def test_equal_boxes_stacked_flush_hold_each_other():
    # every corner of the upper box is exactly on a side face of the lower one
    world = World()
    world.set_floor()
    lower = box(world, "lower", 1.0, (0.1, 0.1, 0.1), (0, 0, 0.05))
    upper = box(world, "upper", 1.0, (0.1, 0.1, 0.1), (0, 0, 0.17))
    world.pairs.append((upper, lower))
    rec = run(world, 0.4, 4, 1e-3)
    assert upper.x == pytest.approx((0, 0, 0.15), abs=1e-5) and lower.x == pytest.approx((0, 0, 0.05), abs=1e-5)
    assert rec.contacts[("upper", "lower")][-1] == pytest.approx(G, rel=1e-3)


def test_contact_between_shapes():
    pose = ((0.0, 0.0, 0.0), IDENTITY_M)
    a, b = Hull(box_points(1, 1, 1)), Hull(box_points(1, 1, 1))
    assert pair_contacts(a, ((0.0, 0.0, 1.2), IDENTITY_M), b, pose) == []
    hits = pair_contacts(a, ((0.0, 0.0, 0.9), IDENTITY_M), b, pose)
    assert hits and all(n == pytest.approx((0, 0, 1)) and d == pytest.approx(0.1) for _pa, _pb, n, d in hits)
    (pa, _pb, n, depth), = pair_contacts(Sphere((0, 0, 0), 0.5), ((0.0, 0.0, 0.95), IDENTITY_M), b, pose)
    assert pa == pytest.approx((0, 0, -0.5)) and n == pytest.approx((0, 0, 1)) and depth == pytest.approx(0.05)
    rim = Rim((0, 0, 0), (0, 1, 0), 2.0)
    assert rim.lowest((0, 0, -1)) == [pytest.approx((0, 0, -2.0))] and len(rim.lowest((0, 1, 0))) == 4
    assert rim.holds((2.0, 0, 0), 1e-6) and not rim.holds((2.0, 0.1, 0), 1e-6)


# ----------------------------------------------------------------------
# joints
# ----------------------------------------------------------------------

def test_pendulum_keeps_its_energy_and_loads_its_hinge():
    world = World()
    rod(world)
    rec = run(world, 1.0, 200, 5e-4)
    angle = rec.axes[("hinge", "angle")]["value"]
    assert math.degrees(max(angle)) == pytest.approx(180.0, abs=0.5)  # released level, it swings up level
    energy = [k + p for k, p in zip(rec.kinetic, rec.potential)]
    assert max(abs(e - energy[0]) for e in energy) < 0.01 * max(rec.kinetic)
    # at the bottom the hinge carries the weight and the centripetal force: 2.5 m g for a rod
    assert max(f[2] for f in rec.joints["hinge"]["force"]) == pytest.approx(2.5 * G, rel=0.005)


def test_small_swings_have_the_period_of_a_physical_pendulum():
    world = World()
    m, length, theta = 1.0, 0.5, math.radians(5)
    d = (math.sin(theta), 0.0, -math.cos(theta))
    i = m * length * length / 12
    inertia = [[i * ((r == k) - d[r] * d[k]) + 1e-9 * (r == k) for k in range(3)] for r in range(3)]
    body = world.add_body(Body("rod", m, inertia, tuple(c * length / 2 for c in d)))
    world.add_joint(Joint("hinge", "revolute", world.ground, body, (0, 0, 0), (0, 1, 0)))
    rec = run(world, 3.0, 3000, 1e-3)
    angle = rec.axes[("hinge", "angle")]["value"]
    passes = crossings(rec.times, angle, (max(angle) + min(angle)) / 2)
    period = 2 * (passes[-1] - passes[0]) / (len(passes) - 1)
    assert period == pytest.approx(2 * math.pi * math.sqrt(2 * length / (3 * G)) * (1 + theta ** 2 / 16), rel=1e-4)


def test_double_pendulum_stays_together_without_gaining_energy():
    world = World()
    m, length = 1.0, 0.3
    inertia = [[1e-6, 0, 0], [0, m * length ** 2 / 12, 0], [0, 0, m * length ** 2 / 12]]
    b1 = world.add_body(Body("b1", m, inertia, (length / 2, 0, 0)))
    b2 = world.add_body(Body("b2", m, inertia, (1.5 * length, 0, 0)))
    world.add_joint(Joint("j1", "revolute", world.ground, b1, (0, 0, 0), (0, 1, 0)))
    elbow = world.add_joint(Joint("j2", "revolute", b1, b2, (length, 0, 0), (0, 1, 0)))
    rec = run(world, 2.0, 40, 1e-3)
    energy = [k + p for k, p in zip(rec.kinetic, rec.potential)]
    assert max(abs(e - energy[0]) for e in energy) < 0.01 * max(rec.kinetic)
    assert norm(sub(b2.world(elbow.pb), b1.world(elbow.pa))) < 1e-6


def test_spring_on_a_slider_oscillates_at_its_frequency():
    world = World(gravity=(0, 0, 0))
    m, k = 2.0, 800.0
    body = world.add_body(Body("m", m, box_inertia(m, 0.1, 0.1, 0.1), (0, 0, 0)))
    axis = world.add_joint(Joint("s", "slider", world.ground, body, (0, 0, 0), (1, 0, 0))).axis()
    axis.stiffness, axis.rest = k, 0.01
    assert world.stiffest() == pytest.approx(math.sqrt(k / m)) and world.mark_stiff(1e-3) == []
    rec = run(world, 1.0, 1000, 1e-3)
    travel = rec.axes[("s", "slide")]["value"]
    passes = crossings(rec.times, travel, 0.01)
    assert 2 * (passes[-1] - passes[0]) / (len(passes) - 1) == pytest.approx(2 * math.pi * math.sqrt(m / k), rel=1e-4)
    assert max(travel[-400:]) == pytest.approx(0.02, rel=1e-3)  # no amplitude lost


def test_a_spring_too_stiff_for_the_step_settles_instead_of_blowing_up():
    world = World()
    body, joint = rod(world, m=2.0, length=0.4)
    axis = joint.axis()
    axis.stiffness, axis.rest = 5e5, 0.0
    assert world.mark_stiff(1e-3) == ["hinge"]
    rec = run(world, 0.5, 50, 1e-3)
    sag = rec.axes[("hinge", "angle")]["value"][-1]
    assert sag == pytest.approx(2.0 * G * 0.2 / 5e5, rel=0.01)


def test_a_motor_holding_an_arm_level_delivers_the_weight_times_the_arm():
    world = World()
    m, length = 2.0, 0.4
    _body, joint = rod(world, m, length)
    joint.axis().drive = lambda t: 0.0
    rec = run(world, 0.2, 20, 1e-3)
    # turning about +Y lowers the arm, so holding it takes a negative torque
    assert rec.axes[("hinge", "angle")]["drive"][-1] == pytest.approx(-m * G * length / 2, rel=1e-6)
    assert rec.joints["hinge"]["force"][-1] == pytest.approx((0, 0, m * G), abs=1e-6)


def test_a_driven_eccentric_mass_starts_at_speed_and_pulls_on_its_bearing():
    world = World(gravity=(0, 0, 0))
    m, radius, speed = 1.0, 0.1, 20.0
    body = world.add_body(Body("mass", m, box_inertia(m, 0.05, 0.05, 0.05), (radius, 0, 0)))
    axis = world.add_joint(Joint("hinge", "revolute", world.ground, body, (0, 0, 0), (0, 0, 1))).axis()
    axis.drive = lambda t: speed * t
    rec = run(world, 0.25, 25, 1e-3)
    forces = [norm(f) for f in rec.joints["hinge"]["force"][1:]]
    assert forces[0] == pytest.approx(m * speed ** 2 * radius, rel=0.005)  # no jerk at the start
    assert forces[-1] == pytest.approx(m * speed ** 2 * radius, rel=0.005)
    assert max(abs(t) for t in rec.axes[("hinge", "angle")]["drive"]) < 1e-6  # steady turning needs no torque
    assert rec.axes[("hinge", "angle")]["value"][-1] == pytest.approx(speed * 0.25)


def test_a_joint_given_a_starting_speed_keeps_spinning():
    world = World(gravity=(0, 0, 0))
    body = world.add_body(Body("mass", 1.0, box_inertia(1.0, 0.05, 0.05, 0.05), (0.1, 0, 0)))
    axis = world.add_joint(Joint("hinge", "revolute", world.ground, body, (0, 0, 0), (0, 0, 1))).axis()
    axis.initial_rate = 20.0
    rec = run(world, 1.0, 10, 1e-3)
    rate = rec.axes[("hinge", "angle")]["rate"]
    assert rate[0] == pytest.approx(20.0, rel=1e-6) and rate[-1] == pytest.approx(20.0, rel=1e-6)
    assert rec.axes[("hinge", "angle")]["value"][-1] == pytest.approx(20.0, rel=1e-6)  # angles are not wrapped
    assert rec.kinetic[-1] == pytest.approx(rec.kinetic[0], rel=1e-6)


def test_a_driven_four_bar_starts_at_the_speeds_of_its_velocity_analysis():
    speed = 2 * math.pi  # 360 deg/s
    world, angles = four_bar()
    world.joints[0].axis().drive = lambda t: speed * t
    rec = run(world, 1.0, 1000, 1e-3)  # one turn of the crank
    assert rec.kinetic[0] == pytest.approx(four_bar_energy((0.05, 0.15, 0.10), angles, speed), rel=0.005)
    assert rec.start_settled
    # so the motor does not have to jerk it to speed in the first step
    row = rec.axes[("A", "angle")]
    assert abs(row["drive"][1]) < 0.02 * max(abs(torque) for torque in row["drive"])
    # and after a full turn without gravity everything moves as at the start: the motor did no work on balance
    # (it used to supply the energy missing at the start, a sixth of it)
    work = sum(row["drive"][i] * (row["value"][i] - row["value"][i - 1]) for i in range(1, len(rec.times)))
    assert rec.kinetic[-1] == pytest.approx(rec.kinetic[0], rel=0.005) and abs(work) < 0.005 * rec.kinetic[0]


@pytest.mark.parametrize("masses", [(0.01, 5.0, 0.01), (1.0, 0.001, 1.0), (0.01, 0.01, 5.0), (0.0005, 1.0, 1.0)])
def test_parts_of_very_different_mass_start_at_the_right_speeds_too(masses):
    # a light part that moves a heavy one: sweeping over the joints alone would take thousands of sweeps
    world, angles = four_bar(masses)
    world.joints[0].axis().drive = lambda t: 10.0 * t
    settled = world.start_moving(1e-4)
    assert world.kinetic_energy() == pytest.approx(four_bar_energy(masses, angles, 10.0), rel=0.002)
    assert settled is True


def sweeps_to_start(world, h=1e-3):
    """How many times the first joint is solved to find the starting velocities."""
    joint, calls = world.joints[0], []
    solve = joint.solve
    joint.solve = lambda *args, **more: calls.append(1) or solve(*args, **more)
    world.start_moving(h)
    return len(calls)


def test_starting_velocities_of_open_chains_take_few_sweeps():
    def chain(links, **drive):
        world = World()
        inertia = [[1e-6, 0, 0], [0, 0.3 ** 2 / 12, 0], [0, 0, 0.3 ** 2 / 12]]
        last = world.ground
        for k in range(links):
            body = world.add_body(Body("b%d" % k, 1.0, inertia, (0.3 * k + 0.15, 0, 0)))
            world.add_joint(Joint("j%d" % k, "revolute", last, body, (0.3 * k, 0, 0), (0, 1, 0)))
            last = body
        for key, value in drive.items():
            setattr(world.joints[0].axis(), key, value)
        return world

    # fewer than the 40 that used to be made whatever the mechanism
    assert sweeps_to_start(chain(1, drive=lambda t: 5.0 * t)) <= 6
    assert sweeps_to_start(chain(2, drive=lambda t: 5.0 * t)) <= 16
    assert sweeps_to_start(chain(5, initial_rate=5.0)) <= 24
    # a motor that holds the chain where it is has nothing to find
    assert sweeps_to_start(chain(5, drive=lambda t: 0.0)) <= 2
    # with the other hinges starting at no speed, the five links turn as one bar about the first: I = m L^2 / 3
    world = chain(5, drive=lambda t: 5.0 * t)
    for joint in world.joints[1:]:
        joint.axis().initial_rate = 0.0
    assert world.start_moving(1e-3) is True
    assert world.kinetic_energy() == pytest.approx(0.5 * 5.0 * 1.5 ** 2 / 3 * 5.0 ** 2, rel=1e-3)


def test_a_joint_driven_into_a_dead_point_gets_an_estimate_and_the_result_says_so(monkeypatch):
    a, b, c, d = FOUR_BAR
    # crank and coupler in one line: the rocker is as far out as it gets, and cannot be driven further
    dead = math.acos(((a + b) ** 2 + d * d - c * c) / (2 * (a + b) * d))
    world, _angles = four_bar(theta=dead + 0.01)
    world.joints[3].axis().drive = lambda t: 3.0 * t  # one step earlier it would have been beyond
    assert world.start_moving(1e-3) is False
    assert world.kinetic_energy() < 0.01  # not thrown about: sweeping on gets to hundreds of joules
    # the other way there are speeds to find (high ones: near the dead point the crank whips round)
    world, _angles = four_bar(theta=dead + 0.01)
    world.joints[3].axis().drive = lambda t: -3.0 * t
    assert world.start_moving(1e-3) is True and world.kinetic_energy() == pytest.approx(0.2, rel=0.1)

    scenario = Scenario(swing_arm(), {"duration": 0.1, "steps": 10, "joints": [{"joint": "Hinge", "speed": -90}]})
    assert "notes" not in scenario.report(scenario.run())
    monkeypatch.setattr(engine, "START_SWEEPS", 1)  # too few even for one hinge
    scenario = Scenario(swing_arm(), {"duration": 0.1, "steps": 10, "joints": [{"joint": "Hinge", "speed": -90}]})
    out = scenario.report(scenario.run())
    assert len(out["notes"]) == 1 and "the speeds at the start are an estimate" in out["notes"][0]
    assert out["joints"][0]["angle"]["end_speed"] == -90.0


HEAVY_COUPLER = (0.01, 5.0, 0.01)  # kg: a light crank and rocker with a heavy coupler between them


def solves(world):
    """Count how often the first joint is solved from now on: once in every sweep over the joints."""
    joint, calls = world.joints[0], []
    solve = joint.solve
    joint.solve = lambda *args, **more: calls.append(1) or solve(*args, **more)
    return calls


def motor_work(rec, joint="A"):
    row = rec.axes[(joint, "angle")]
    return sum(row["drive"][i] * (row["value"][i] - row["value"][i - 1]) for i in range(1, len(rec.times)))


def hanging_chain(masses, length=0.3):
    """Slender links in a row along +X from the origin, hinged about Y to each other and to the ground."""
    world = World()
    last = world.ground
    for k, m in enumerate(masses):
        inertia = [[1e-6 * m, 0, 0], [0, m * length ** 2 / 12, 0], [0, 0, m * length ** 2 / 12]]
        body = world.add_body(Body("b%d" % k, m, inertia, (length * (k + 0.5), 0, 0)))
        world.add_joint(Joint("j%d" % k, "revolute", last, body, (length * k, 0, 0), (0, 1, 0)))
        last = body
    return world


@pytest.mark.parametrize("sweeps", [2, 4])  # what a world sweeps by itself, and what a scenario sets for a loop
def test_a_light_crank_turns_a_heavy_coupler_without_making_or_losing_energy(sweeps):
    # a sweep over the joints takes away a hundredth of what is wrong here, so with a few sweeps a step the
    # forces came a hundred steps late: a fifth of the energy was gone after a turn (or 7 % more was there)
    speed = 2 * math.pi  # 360 deg/s
    world, angles = four_bar(HEAVY_COUPLER)
    world.iterations = sweeps
    world.joints[0].axis().drive = lambda t: speed * t
    calls = solves(world)
    rec = run(world, 1.0, 1000, 1e-3)  # one turn of the crank, without gravity
    assert world.settling is True and rec.unsettled == 0
    assert rec.kinetic[0] == pytest.approx(four_bar_energy(HEAVY_COUPLER, angles, speed), rel=0.005)
    assert rec.kinetic[-1] == pytest.approx(rec.kinetic[0], rel=1e-4)
    assert abs(motor_work(rec)) < 1e-4 * rec.kinetic[0]
    # the motor gives and takes back as the coupler speeds up and slows down: on the way the energy is what it put in
    work, row = 0.0, rec.axes[("A", "angle")]
    for i in range(1, len(rec.times)):
        work += row["drive"][i] * (row["value"][i] - row["value"][i - 1])
        assert rec.kinetic[i] - rec.kinetic[0] == pytest.approx(work, abs=2e-3 * rec.kinetic[0])
    assert max(abs(torque) for torque in row["drive"]) == pytest.approx(0.506, rel=0.005)
    # in some ten sweeps a step, not the thousands that sweeping alone would need
    assert len(calls) < 16 * 1000


def test_mechanisms_whose_joints_agree_soon_are_stepped_as_before():
    def loop():
        world, _angles = four_bar()
        world.iterations = 4
        world.joints[0].axis().drive = lambda t: 2 * math.pi * t
        return world

    def chain():
        world = hanging_chain((1.0, 1.0, 1.0))
        world.joints[1].axis().friction = 0.05
        world.joints[2].axis().lo = -0.3
        world.add_spring(Spring("spring", world.ground, world.bodies[2], (0.9, 0, 0.2), (0.75, 0, 0), 40.0,
                                damping=0.5))
        return world

    for make in (loop, chain):
        plain = make()
        plain.settling = False  # never sweep on
        before = run(plain, 0.3, 300, 1e-3)
        world = make()
        calls = solves(world)
        rec = run(world, 0.3, 300, 1e-3)
        # it tried the first steps with the joints swept until they agree, saw that the usual sweeps do, and took
        # them back: the same numbers as without, for a tenth more sweeps over a thousand steps
        assert world.settling is False and rec.unsettled == 0
        assert rec.kinetic == before.kinetic and rec.poses == before.poses
        assert rec.joints == before.joints and rec.axes == before.axes and rec.springs == before.springs
        assert rec.events == before.events
        assert len(calls) < 300 * world.iterations + 400


def test_a_light_arm_that_carries_a_heavy_one_is_found_once_it_moves():
    # from rest the joints have little to do, and the usual sweeps do it; some milliseconds on they no longer do
    def energy(rec):
        return [k + p for k, p in zip(rec.kinetic, rec.potential)]

    world = hanging_chain((0.01, 5.0))
    rec = run(world, 0.4, 400, 1e-3)
    assert world.settling is True and rec.unsettled == 0
    total = energy(rec)
    assert max(abs(e - total[0]) for e in total) < 0.005 * max(rec.kinetic)
    plain = hanging_chain((0.01, 5.0))
    plain.settling = False
    total = energy(run(plain, 0.4, 400, 1e-3))
    assert max(abs(e - total[0]) for e in total) > 0.03 * max(rec.kinetic)
    # the other way round there is nothing to find: a heavy arm does not notice the light one it carries
    world = hanging_chain((5.0, 0.01))
    run(world, 0.05, 50, 1e-3)
    assert world.settling is False


def test_friction_in_the_joints_of_a_heavy_coupler_takes_the_energy_it_should():
    # the linkage swings out, stops and comes back; friction that holds in one sweep and slips in the next would
    # mislead the mixing of sweeps, so it holds or slips through a whole round of them
    def swing(friction):
        world, _angles = four_bar(HEAVY_COUPLER)
        world.gravity = (0.0, 0.0, -G)
        world.joints[0].axis().initial_rate = 6.0
        for joint in world.joints:
            joint.axis().friction = friction
        rec = run(world, 0.15, 150, 1e-3)
        assert world.settling is True and rec.unsettled == 0
        return rec, rec.kinetic[-1] + rec.potential[-1] - rec.kinetic[0] - rec.potential[0]

    rec, change = swing(0.05)
    rate = rec.axes[("A", "angle")]["rate"]
    assert rate[10] > 4.0 and rate[-1] < -10.0  # it turned round on the way
    lost = 0.0
    for name in "ABCD":
        row = rec.axes[(name, "angle")]
        assert max(abs(f) for f in row["friction"]) <= 0.05 * (1 + 1e-9)
        lost += sum(row["friction"][i] * (row["value"][i] - row["value"][i - 1]) for i in range(1, len(rec.times)))
    # (the steps themselves lose a little, with friction or without)
    _rec, without = swing(0.0)
    assert lost < -0.05 and change - without == pytest.approx(lost, rel=0.01)


def test_joints_that_do_not_come_to_agree_keep_the_usual_sweeps_and_the_result_says_so(monkeypatch):
    def loop():
        world, _angles = four_bar()
        world.joints[0].axis().drive = lambda t: 2 * math.pi * t
        return world

    plain = loop()
    plain.settling = False
    before = run(plain, 0.2, 200, 1e-3)
    monkeypatch.setattr(engine, "STEP_SWEEPS", 1)  # too few for any loop
    world = loop()
    world.settling = True
    calls = solves(world)
    rec = run(world, 0.2, 200, 1e-3)
    assert rec.unsettled == 200
    assert rec.kinetic == before.kinetic and rec.joints == before.joints and rec.axes == before.axes
    # and it is not tried again in every step: after 1, 3, 7, ... steps, then every 64th
    assert len(calls) - sweeps_to_start(loop()) - 200 * world.iterations == 9
    # left to itself the world does not take to settling when that does not work
    world = loop()
    run(world, 0.05, 50, 1e-3)
    assert world.settling is False

    scenario = Scenario(swing_arm(), {"duration": 0.1, "steps": 10, "joints": [{"joint": "Hinge", "speed": -90}]})
    assert "notes" not in scenario.report(scenario.run())
    monkeypatch.setattr(engine, "STEP_SWEEPS", 0)
    scenario = Scenario(swing_arm(), {"duration": 0.1, "steps": 10, "joints": [{"joint": "Hinge", "speed": -90}]})
    scenario.world.settling = True
    out = scenario.report(scenario.run())
    assert len(out["notes"]) == 1 and "the joints did not come to agree" in out["notes"][0]
    assert "are an estimate" in out["notes"][0]


def test_a_joint_limit_stops_the_arm_and_then_carries_it():
    world = World()
    m, length = 2.0, 0.4
    _body, joint = rod(world, m, length)
    axis = joint.axis()
    axis.hi = math.radians(30)
    rec = run(world, 0.5, 50, 1e-3, rest=(1e-3, 1e-2, 0.1))
    row = rec.axes[("hinge", "angle")]
    assert row["value"][-1] == pytest.approx(math.radians(30), abs=1e-9) and row["rate"][-1] == pytest.approx(0, abs=1e-9)
    assert row["stop"][-1] == pytest.approx(-m * G * length / 2 * math.cos(math.radians(30)), rel=1e-6)
    stop = next(e for e in rec.events if e["event"] == "stop")
    assert (stop["joint"], stop["axis"], stop["side"]) == ("hinge", "angle", "hi")
    # theta'' = 1.5 g cos(theta) / L: about 0.17 s to 30 degrees, arriving at sqrt(3 g sin(30) / L)
    assert stop["t"] == pytest.approx(0.17, abs=0.005)
    assert stop["speed"] == pytest.approx(math.sqrt(3 * G * 0.5 / length), rel=0.02)
    rest = next(e for e in rec.events if e["event"] == "rest")
    assert rest["since"] == pytest.approx(stop["t"], abs=0.003)


def test_joint_friction_holds_until_the_load_exceeds_it():
    weight = 2.0 * G * 0.2  # N m about the hinge
    world = World()
    _body, joint = rod(world, 2.0, 0.4)
    joint.axis().friction = 1.2 * weight
    rec = run(world, 0.2, 20, 1e-3)
    row = rec.axes[("hinge", "angle")]
    assert abs(row["value"][-1]) < 1e-9 and row["friction"][-1] == pytest.approx(-weight, rel=1e-6)

    world = World()
    _body, joint = rod(world, 2.0, 0.4)
    joint.axis().friction = 0.5 * weight
    rec = run(world, 0.05, 50, 2.5e-4)
    # it slips with what is left of the weight: theta'' = (1 - 0.5) * 1.5 g / L at the start
    assert rec.axes[("hinge", "angle")]["rate"][4] == pytest.approx(0.5 * 1.5 * G / 0.4 * rec.times[4], rel=0.01)


def test_torque_and_damping_in_a_joint():
    world = World(gravity=(0, 0, 0))
    m, length = 2.0, 0.4
    _body, joint = rod(world, m, length, axis=(0, 0, 1))
    axis = joint.axis()
    axis.effort = 0.5
    rec = run(world, 1.0, 10, 1e-3)
    inertia = m * length ** 2 / 3
    assert rec.axes[("hinge", "angle")]["rate"][-1] == pytest.approx(0.5 / inertia, rel=1e-4)

    axis.effort, axis.damping = 0.0, 0.2
    start = axis.rate
    rec = run(world, 0.5, 10, 1e-3)
    assert rec.axes[("hinge", "angle")]["rate"][-1] == pytest.approx(start * math.exp(-0.2 / inertia * 0.5), rel=0.005)


def test_a_free_body_keeps_its_angular_momentum():
    world = World(gravity=(0, 0, 0))
    body = world.add_body(Body("brick", 1.0, box_inertia(1.0, 0.3, 0.2, 0.1), (0, 0, 0)))
    body.w = (0.1, 5.0, 0.1)  # about the middle axis: it tumbles

    def momentum():
        return m_vec(body.R, m_vec(body.I, mt_vec(body.R, body.w)))

    before, energy = momentum(), world.kinetic_energy()
    run(world, 2.0, 20, 1e-3)
    assert norm(sub(momentum(), before)) < 0.005 * norm(before)
    assert world.kinetic_energy() == pytest.approx(energy, rel=0.01)
    assert abs(body.w[0]) > 0.5  # it did tumble


def test_point_spring_load_and_a_window_of_time():
    world = World(gravity=(0, 0, 0))
    m, k = 1.0, 400.0
    body = world.add_body(Body("m", m, box_inertia(m, 0.1, 0.1, 0.1), (0.2, 0, 0)))
    world.add_joint(Joint("s", "slider", world.ground, body, (0, 0, 0), (1, 0, 0)))
    spring = world.add_spring(Spring("k", world.ground, body, (0, 0, 0), (0.2, 0, 0), k, damping=2 * math.sqrt(k * m)))
    world.add_load(Load(body, force=(8.0, 0, 0), start=0.0, end=1.0))
    rec = run(world, 1.0, 20, 1e-3)
    assert rec.springs["k"]["length"][-1] == pytest.approx(0.2 + 8.0 / k, rel=1e-3)  # critically damped: settled
    assert rec.springs["k"]["force"][-1] == pytest.approx(-8.0, rel=1e-3)  # it pulls the ends together
    assert spring.energy() == pytest.approx(0.5 * 8.0 ** 2 / k, rel=1e-2)
    rec = run(world, 1.0, 20, 1e-3)  # the load has ended: back to the free length
    assert rec.springs["k"]["length"][-1] == pytest.approx(0.2, abs=1e-4)


def test_blow_up_is_reported_and_steps_divide_the_duration():
    assert step_count(1.0, 100, 1e-3) == (10, pytest.approx(1e-3))
    assert step_count(1.0, 3, 1e-3)[0] == 334
    with pytest.raises(SimulationError, match="no mass"):
        Body("empty", 0.0, box_inertia(1, 1, 1, 1))
    with pytest.raises(SimulationError, match="unknown joint kind"):
        world = World()
        Joint("j", "gear", world.ground, world.ground, (0, 0, 0))


# ----------------------------------------------------------------------
# contact
# ----------------------------------------------------------------------

def test_a_dropped_box_lands_when_and_as_fast_as_free_fall_says_and_rests():
    world = World()
    world.set_floor()
    body = box(world, "box", 1.0, (0.1, 0.1, 0.1), (0, 0, 0.15))
    rec = run(world, 0.6, 60, 1e-3, rest=(1e-3, 1e-2, 0.1))
    hit = next(e for e in rec.events if e["event"] == "contact")
    assert (hit["a"], hit["b"]) == ("box", "ground")
    assert hit["t"] == pytest.approx(math.sqrt(2 * 0.1 / G), abs=1.5e-3)
    assert hit["speed"] == pytest.approx(math.sqrt(2 * G * 0.1), rel=0.01)
    assert body.x[2] == pytest.approx(0.05, abs=1e-6) and norm(body.v) < 1e-6
    assert rec.contacts[("box", "ground")][-1] == pytest.approx(G, rel=1e-4)
    assert any(e["event"] == "rest" for e in rec.events)


def test_restitution_sends_it_back_up():
    world = World()
    world.set_floor()
    world.restitution = 0.5
    box(world, "box", 1.0, (0.1, 0.1, 0.1), (0, 0, 0.25))
    rec = run(world, 0.5, 500, 2.5e-4)
    z = [pose[0][2] for pose in rec.poses["box"]]
    landed = next(k for k in range(1, len(z)) if z[k] >= z[k - 1])
    assert rec.times[landed] == pytest.approx(math.sqrt(2 * 0.2 / G), abs=2e-3)
    top = next(k for k in range(landed + 1, len(z)) if z[k] < z[k - 1]) - 1
    assert z[top] - 0.05 == pytest.approx(0.25 * 0.2, rel=0.03)  # e^2 times the drop


@pytest.mark.parametrize("mu", [0.5, 0.2])
def test_friction_on_a_slope(mu):
    theta = math.radians(20)  # the floor is level; gravity leans instead
    world = World(gravity=(G * math.sin(theta), 0, -G * math.cos(theta)))
    world.set_floor()
    world.friction = mu
    body = box(world, "box", 1.0, (0.1, 0.1, 0.05), (0, 0, 0.025))
    run(world, 0.5, 5, 1e-3)
    if mu > math.tan(theta):
        assert abs(body.x[0]) < 1e-4  # it stays
    else:
        assert body.x[0] == pytest.approx(0.5 * G * (math.sin(theta) - mu * math.cos(theta)) * 0.25, rel=0.01)
    assert body.x[2] == pytest.approx(0.025, abs=1e-5)


def test_balls_and_cylinders_roll_without_slipping():
    theta = math.radians(10)
    gravity = (G * math.sin(theta), 0, -G * math.cos(theta))
    radius, m = 0.02, 0.1
    world = World(gravity)
    world.set_floor()
    i = 0.4 * m * radius ** 2
    ball = Body("ball", m, [[i, 0, 0], [0, i, 0], [0, 0, i]], (0, 0, radius))
    ball.shapes.append(Sphere((0, 0, 0), radius))
    world.add_body(ball)
    run(world, 0.6, 6, 1e-3)
    assert ball.x[0] == pytest.approx(0.5 * 5 / 7 * G * math.sin(theta) * 0.36, rel=0.005)
    assert ball.w[1] == pytest.approx(ball.v[0] / radius, rel=1e-3)

    world = World(gravity)
    world.set_floor()
    length, m = 0.05, 0.2
    side = m * (3 * radius ** 2 + length ** 2) / 12
    roller = Body("roller", m, [[side, 0, 0], [0, 0.5 * m * radius ** 2, 0], [0, 0, side]], (0, 0, radius))
    roller.shapes += [Rim((0, -length / 2, 0), (0, 1, 0), radius), Rim((0, length / 2, 0), (0, 1, 0), radius)]
    world.add_body(roller)
    run(world, 0.6, 6, 1e-3)
    assert roller.x[0] == pytest.approx(0.5 * 2 / 3 * G * math.sin(theta) * 0.36, rel=0.005)
    assert roller.x[1] == pytest.approx(0, abs=1e-6) and roller.x[2] == pytest.approx(radius, abs=1e-6)


def test_parts_rest_on_each_other():
    world = World()
    world.set_floor()
    lower = box(world, "lower", 1.0, (0.1, 0.1, 0.1), (0, 0, 0.05))
    upper = box(world, "upper", 1.0, (0.08, 0.08, 0.08), (0.005, 0, 0.14))
    world.pairs.append((upper, lower))
    rec = run(world, 0.5, 10, 1e-3)
    assert lower.x[2] == pytest.approx(0.05, abs=1e-5) and upper.x[2] == pytest.approx(0.14, abs=1e-5)
    assert rec.contacts[("upper", "lower")][-1] == pytest.approx(G, rel=1e-3)
    assert rec.contacts[("lower", "ground")][-1] == pytest.approx(2 * G, rel=1e-3)

    # a beam across two rails touches them edge to edge only
    world = World()
    rails = [box(world, "rail%d" % k, 0, (0.02, 0.4, 0.02), (0.2 * k, 0, 0.01), static=True) for k in (0, 1)]
    beam = box(world, "beam", 1.0, (0.5, 0.02, 0.02), (0.1, 0, 0.05))
    world.pairs += [(beam, rail) for rail in rails]
    rec = run(world, 0.4, 4, 1e-3)
    assert beam.x[2] == pytest.approx(0.03, abs=1e-4) and norm(beam.v) < 1e-4
    assert sum(series[-1] for series in rec.contacts.values()) == pytest.approx(G, rel=1e-3)


# ----------------------------------------------------------------------
# from an assembly's description to a report
# ----------------------------------------------------------------------

def part(name, size, centre, mass=None, **more):
    """A box-shaped part as the FreeCAD side describes it (mm, kg, kg mm^2)."""
    out = {"name": name, "label": name, "static": False, "mass": mass, "cog": list(centre),
           "inertia": box_inertia(mass, *size) if mass else None,
           "shapes": [{"points": box_points(size[0], size[1], size[2], centre)}]}
    out.update(more)
    return out


def swing_arm(**joint):
    """A 200 mm arm (0.5 kg) hinged to a grounded base about Y at the origin, level."""
    hinge = {"name": "Joint", "label": "Hinge", "type": "Revolute", "a": "Base", "b": "Arm", "point": [0, 0, 0],
             "axis": [0, 1, 0], "angle": 0.0, "limits": {}, "active": True}
    hinge.update(joint)
    return {"parts": [part("Base", (40, 40, 40), (0, 0, -20), static=True),
                      part("Arm", (200, 20, 20), (100, 0, 0), mass=0.5)],
            "joints": [hinge]}


def test_profiles():
    at = speed_profile(1.0, 2.0, 0.5)
    assert at(0.0) == 1.0 and at(0.5) == pytest.approx(1.5) and at(1.5) == pytest.approx(3.5)
    assert (at(0.5 + 1e-6) - at(0.5 - 1e-6)) / 2e-6 == pytest.approx(2.0, rel=1e-4)  # at speed, without a jump
    assert speed_profile(0.0, 3.0, 0.0)(2.0) == 6.0
    to = move_profile(10.0, 30.0, 2.0)
    assert (to(0.0), to(1.0), to(2.0), to(5.0)) == (10.0, pytest.approx(20.0), 30.0, 30.0)


def test_report_of_an_arm_falling_onto_its_stop():
    scenario = Scenario(swing_arm(limits={"max_angle": 60.0}), {"duration": 1.0, "steps": 50})
    rec = scenario.run()
    out = scenario.report(rec)
    assert out["simulated_s"] == 1.0 and out["samples"] == 50 and out["time_step_ms"] == 1.0
    arm, = out["moving"]
    assert arm["part"] == "Arm" and arm["mass_kg"] == 0.5 and out["held"] == ["Base"]
    assert arm["turned_deg"] == pytest.approx(60.0) and arm["position_mm"] == pytest.approx([50.0, 0.0, -86.6], abs=0.01)
    hinge, = out["joints"]
    angle = hinge["angle"]
    assert (hinge["joint"], hinge["type"], angle["unit"]) == ("Hinge", "revolute", "deg")
    assert (angle["start"], angle["end"], angle["max"], angle["limits"]) == (0.0, 60.0, 60.0, [None, 60.0])
    # resting on the stop, it carries the arm's weight at half the reach
    assert angle["stop_torque_Nm"]["end"] == pytest.approx(-0.5 * G * 0.1 * 0.5, rel=1e-3)
    assert hinge["force_N"]["end"] == pytest.approx(0.5 * G, rel=1e-3)
    assert "Hinge reached its upper limit (60 deg)" in out["events"][0]["event"]
    assert out["events"][0]["t_s"] == pytest.approx(0.172, abs=0.003)
    assert out["at_rest_at_end"] is True and out["at_rest_since_s"] == pytest.approx(0.172, abs=0.003)
    assert out["energy_J"]["potential_change"] == pytest.approx(-0.5 * G * 0.0866, rel=1e-3)
    assert out["series"]["columns"] == ["t_s", "Hinge_deg"] and out["series"]["rows"][-1] == [1.0, 60.0]
    assert len(out["series"]["rows"]) == 11
    # every sample as a table
    lines = scenario.csv(rec).splitlines()
    assert lines[0].split(",")[:3] == ['"t_s"', '"Hinge_deg"', '"Hinge_deg_s"'] and len(lines) == 52
    assert '"Hinge_stop_Nm"' in lines[0] and '"Arm_z_mm"' in lines[0] and '"kinetic_J"' in lines[0]
    # where the part is at a sample: turned 60 degrees about Y, about the origin
    rotation, shift = scenario.placement(rec, "Arm", 50)
    assert rotation == pytest.approx((0, math.sin(math.radians(30)), 0, math.cos(math.radians(30))), abs=1e-6)
    assert shift == pytest.approx((0, 0, 0), abs=1e-6)
    assert scenario.moving_parts() == ["Arm"]


def test_report_of_a_motor():
    scenario = Scenario(swing_arm(), {"duration": 1.0, "steps": 20, "joints": [{"joint": "Hinge", "speed": -90}],
                                     "until": {"joint": "Joint", "value": -45}})
    out = scenario.report(scenario.run())
    angle = out["joints"][0]["angle"]
    assert angle["driven"] == "at -90 deg/s" and angle["end_speed"] == -90.0
    # stopped where 'until' said, half way up
    assert out["stopped"] == "the joint reached the value in 'until'"
    assert out["reached"] == {"joint": "Hinge", "value": -45.0, "unit": "deg", "at_s": pytest.approx(0.5, abs=1e-3),
                              "speed": -90.0}
    # lifting the arm at a steady speed takes its weight times the reach, and the work is the height gained
    assert angle["drive_torque_Nm"]["peak"] == pytest.approx(-0.5 * G * 0.1, rel=0.01)
    assert angle["drive_work_J"] == pytest.approx(0.5 * G * 0.1 * math.sin(math.radians(45)), rel=0.02)
    assert angle["drive_power_W"]["peak"] == pytest.approx(0.5 * G * 0.1 * math.radians(90), rel=0.01)

    scenario = Scenario(swing_arm(), {"duration": 1.0, "steps": 20,
                                     "joints": [{"joint": "Hinge", "move_to": -90, "move_time": 0.5}]})
    out = scenario.report(scenario.run())
    angle = out["joints"][0]["angle"]
    assert angle["end"] == -90.0 and angle["end_speed"] == 0.0 and angle["driven"] == "to -90 deg in 0.5 s"
    assert angle["drive_torque_Nm"]["end"] == pytest.approx(0.0, abs=1e-6)  # straight up: nothing to hold
    # a fast joint shortens the step: about a degree per step
    fast = Scenario(swing_arm(), {"duration": 0.1, "steps": 10, "joints": [{"joint": "Hinge", "speed": 3600}]})
    assert fast.step == pytest.approx(0.02 / math.radians(3600), rel=0.05)


def test_joint_spring_units_and_a_stiff_spring_note():
    args = {"duration": 1.0, "steps": 20, "joints": [{"joint": "Hinge", "stiffness": 0.05, "damping": 0.002}]}
    scenario = Scenario(swing_arm(), args)
    out = scenario.report(scenario.run())
    angle = out["joints"][0]["angle"]
    # 0.05 N m per degree against 0.49 N m of weight: about 9.6 degrees of sag (less the cosine)
    sag = angle["end"]
    assert sag == pytest.approx(0.5 * G * 0.1 * math.cos(math.radians(sag)) / 0.05, rel=0.01)
    assert angle["spring_torque_Nm"]["end"] == pytest.approx(-0.05 * sag, rel=1e-3)
    args["joints"][0]["stiffness"] = 5000.0
    args["time_step"] = 1.0
    scenario = Scenario(swing_arm(), args)
    assert any("integrated implicitly" in note and "Hinge" in note for note in scenario.notes)
    assert scenario.report(scenario.run())["joints"][0]["angle"]["end"] == pytest.approx(0.0, abs=0.01)


def test_fixed_joints_make_one_body_and_hold_keeps_parts_in_place():
    model = swing_arm()
    model["parts"].append(part("Weight", (20, 20, 20), (190, 0, 20), mass=0.5))
    model["joints"].append({"name": "Glue", "label": "Glue", "type": "Fixed", "a": "Arm", "b": "Weight",
                            "point": [190, 0, 10], "axis": [0, 0, 1], "active": True})
    scenario = Scenario(model, {"duration": 0.1, "steps": 10})
    out = scenario.report(scenario.run())
    body, = out["moving"]
    assert body["part"] == "Arm" and body["with"] == ["Weight"] and body["mass_kg"] == 1.0
    assert scenario.moving_parts() == ["Arm", "Weight"]
    assert scenario.placement(scenario.run(), "Weight", 0)[1] == pytest.approx((0, 0, 0), abs=1e-9)
    with pytest.raises(SimulationError, match="Glue is not simulated: it is a fixed joint"):
        Scenario(model, {"joints": [{"joint": "Glue", "speed": 1}]})

    # holding a part holds what is fixed to it
    with pytest.raises(SimulationError, match="nothing can move"):
        Scenario(model, {"hold": ["Weight"]})
    model["parts"].append(part("Loose", (10, 10, 10), (0, 100, 0), mass=0.1))
    held = Scenario(model, {"duration": 0.1, "steps": 10, "hold": ["Weight"]})
    out = held.report(held.run())
    assert out["held"] == ["Base", "Arm", "Weight"] and [m["part"] for m in out["moving"]] == ["Loose"]
    assert out["joints_without_effect"] == ["Hinge (both its parts are held, or move as one)"]


def test_what_cannot_be_simulated_is_said():
    model = swing_arm()
    model["joints"].append({"name": "Mesh", "label": "Mesh", "type": "Gears", "a": "Base", "b": "Arm",
                            "point": [0, 0, 0], "axis": [0, 1, 0], "active": True})
    with pytest.raises(SimulationError, match=r"Mesh is a gears joint.*ignore_joints=\['Mesh'\]"):
        Scenario(model, {})
    out = Scenario(model, {"duration": 0.05, "steps": 5, "ignore_joints": ["Mesh"]})
    assert out.report(out.run())["joints_ignored"] == ["Mesh"]

    model = swing_arm()
    model["parts"][1].update(mass=None, inertia=None)
    with pytest.raises(SimulationError, match="Arm has no mass: assign a material with set_material, or pass 'density'"):
        Scenario(model, {})
    for args, message in [
        ({"joints": [{"joint": "Hinge", "speed": 1, "torque": 2}]}, "give one of speed, move_to and torque"),
        ({"joints": [{"joint": "Hinge", "force": 2}]}, "Hinge turns, so it takes 'torque', not 'force'"),
        ({"joints": [{"joint": "Hinge"}]}, "nothing is set for Hinge"),
        ({"joints": [{"joint": "Elbow", "speed": 1}]}, "no joint named 'Elbow'. The joints: Joint \\(Hinge\\)"),
        ({"forces": [{"part": "Base", "force": [1, 0, 0]}]}, "Base does not move"),
        ({"forces": [{"part": "Arm"}]}, "give force \\(N\\) or torque"),
        ({"springs": [{"a": "Arm", "b": "Arm", "stiffness": 1}]}, "both ends are on parts that do not move against"),
        ({"duration": 500, "time_step": 0.01}, "shorten the duration or use a larger time_step"),
        ({"steps": 5000, "duration": 1}, "steps must be 1 to 2000"),
        ({"duration": -1}, "duration must be positive"),
    ]:
        with pytest.raises(SimulationError, match=message):
            Scenario(swing_arm(), dict({"steps": 10}, **args))


def test_forces_springs_and_starting_velocities_between_free_parts():
    model = {"parts": [part("Block", (20, 20, 20), (0, 0, 0), mass=0.2), part("Wall", (10, 100, 100), (-100, 0, 0),
                                                                                static=True)], "joints": []}
    # a push for 0.1 s without gravity: impulse / mass
    scenario = Scenario(model, {"duration": 0.2, "steps": 20, "gravity": [0, 0, 0],
                                "forces": [{"part": "Block", "force": [2, 0, 0], "to": 0.1}]})
    out = scenario.report(scenario.run())
    assert out["moving"][0]["end_speed_mm_s"] == pytest.approx(1000.0, rel=1e-3)
    assert out["series"]["columns"][:4] == ["t_s", "Block_x_mm", "Block_y_mm", "Block_z_mm"]
    # a spring to the wall, 1 N/mm, stretched by a starting velocity: x = v / w * sin(w t), w = sqrt(k / m)
    scenario = Scenario(model, {"duration": 0.05, "steps": 50, "gravity": [0, 0, 0],
                                "springs": [{"name": "tie", "a": "Wall", "b": "Block", "stiffness": 1.0}],
                                "velocities": [{"part": "Block", "linear": [500, 0, 0]}]})
    out = scenario.report(scenario.run())
    spring, = out["springs"]
    omega = math.sqrt(1000.0 / 0.2)
    assert spring["spring"] == "tie" and spring["between"] == ["Wall", "Block"]
    assert spring["length_mm"]["start"] == 100.0
    assert spring["length_mm"]["max"] == pytest.approx(100.0 + 500.0 / omega, rel=0.005)
    assert spring["force_N"]["peak"] == pytest.approx(-500.0 / omega, rel=0.01)  # it pulls: negative
    assert out["time_step_ms"] <= 1.0


def test_floor_and_contact_between_parts():
    model = {"parts": [part("Table", (200, 200, 20), (0, 0, 10), static=True),
                       part("Block", (20, 20, 20), (0, 0, 60), mass=0.008),
                       part("Peg", (10, 10, 30), (0, 0, 15), mass=0.01),  # inside the table: no contact with it
                       {"name": "Ball", "label": "Ball", "static": False, "mass": 0.002, "cog": [300, 0, 30],
                        "inertia": [[0.0512, 0, 0], [0, 0.0512, 0], [0, 0, 0.0512]],
                        "shapes": [{"sphere": [[300, 0, 30], 8.0]}]}],
             "joints": [{"name": "J", "label": "J", "type": "Fixed", "a": "Table", "b": "Peg", "point": [0, 0, 0],
                         "axis": [0, 0, 1], "active": True}]}
    scenario = Scenario(model, {"duration": 0.4, "steps": 40, "floor": 0, "contacts": True})
    out = scenario.report(scenario.run())
    by = {m["part"]: m for m in out["moving"]}
    assert by["Block"]["position_mm"] == pytest.approx([0, 0, 40], abs=0.01)  # on the peg, which stands 10 mm proud
    assert by["Ball"]["position_mm"] == pytest.approx([300, 0, 8], abs=0.01)
    contacts = {tuple(c["between"]): c for c in out["contacts"]}
    assert contacts[("Ball", "the floor")]["end_force_N"] == pytest.approx(0.002 * G, rel=1e-3)
    assert contacts[("Ball", "the floor")]["first_at_s"] == pytest.approx(math.sqrt(2 * 0.022 / G), abs=0.011)
    assert contacts[("Block", "Peg")]["end_force_N"] == pytest.approx(0.008 * G, rel=1e-3)
    assert any(e["event"].startswith("Ball touched the floor at") for e in out["events"])
    assert out["at_rest_at_end"] is True

    # parts that overlap at the start pass through each other, and the report says so
    model["parts"].append(part("Sunk", (20, 20, 20), (50, 0, 25), mass=0.01))
    scenario = Scenario(model, {"duration": 0.05, "steps": 5, "contacts": True})
    assert scenario.report(scenario.run())["not_colliding"]["pairs"] == [["Table", "Sunk"]]


def test_round_edges_take_over_from_the_corners_they_run_through():
    points = [(15 * math.cos(2 * math.pi * k / 24), y, 15 + 15 * math.sin(2 * math.pi * k / 24))
              for k in range(24) for y in (0.0, 10.0)]
    wheel = {"name": "Wheel", "label": "Wheel", "static": False, "mass": 0.05, "cog": [0, 5, 15],
             "inertia": [[3.2, 0, 0], [0, 5.6, 0], [0, 0, 3.2]],
             "shapes": [{"points": points, "rims": [([0, 0, 15], [0, 1, 0], 15.0), ([0, 10, 15], [0, 1, 0], 15.0),
                                                    ([0, 5, 15], [0, 1, 0], 5.0)]}]}
    theta = math.radians(5)
    scenario = Scenario({"parts": [wheel], "joints": []},
                        {"duration": 0.3, "steps": 30, "floor": 0, "friction": 0.8,
                         "gravity": [G * math.sin(theta), 0, -G * math.cos(theta)]})
    body = scenario.world.moving()[0]
    hull = body.shapes[0]
    assert hull.floor == [] and [s.kind for s in body.shapes] == ["hull", "rim", "rim"]  # the bore's edge is inside
    out = scenario.report(scenario.run())
    # it rolls smoothly (a polygon would bump along): a = g sin / (1 + I / (m r^2))
    expect = 0.5 * G * math.sin(theta) / (1 + 5.6 / (0.05 * 15 ** 2)) * 0.09 * 1000
    assert out["moving"][0]["position_mm"] == pytest.approx([expect, 5.0, 15.0], abs=0.02 * expect)


def test_the_tool_waits_in_its_own_group():
    from openfillet.agent.toolsets import GROUPS, ON_REQUEST, group_of
    from openfillet.tools import build_registry

    tool = build_registry().get("simulate_dynamics")
    assert tool is not None and not tool.mutates and tool.category == "assembly"
    assert "dynamics" in ON_REQUEST and group_of("simulate_dynamics") == "dynamics"
    assert GROUPS["dynamics"][1] == ("simulate_dynamics",)
    joint = tool.parameters["properties"]["joints"]["items"]["properties"]
    assert {"speed", "move_to", "torque", "force", "stiffness", "damping", "friction", "initial_speed"} <= set(joint)
