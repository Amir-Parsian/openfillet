"""Contact with a part's real shape (openfillet.dynamics.concave): the signed distance of meshes with
known shapes, and holes, bowls, channels and inside corners that parts fall into, roll in and stop at,
against what a pin, a ball and a box have to do there."""

import math
import random
import time

import pytest

from openfillet.dynamics import Body, Spring, World, run
from openfillet.dynamics import collide
from openfillet.dynamics.collide import Hull, Sphere
from openfillet.dynamics.concave import MeshError, Solid, hollow, mesh_volume
from openfillet.dynamics.scenario import Scenario
from openfillet.dynamics.vec import dot, norm, sub

G = 9.80665
REST = (1e-3, 1e-2, 0.1)


# ----------------------------------------------------------------------
# meshes made by hand: (points, triangles), counter-clockwise seen from outside
# ----------------------------------------------------------------------

def box_mesh(a, b, c, centre=(0.0, 0.0, 0.0)):
    points = [(centre[0] + i * a / 2.0, centre[1] + j * b / 2.0, centre[2] + k * c / 2.0)
              for i in (-1, 1) for j in (-1, 1) for k in (-1, 1)]
    triangles = []
    for p, q, r, s in ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)):
        triangles += [(p, q, r), (p, r, s)]
    return points, triangles


def revolve(profile, n):
    """A closed profile of (radius, z) points, counter-clockwise with the axis on its left, turned about
    the Z axis in n steps."""
    points, triangles = [], []
    m = len(profile)
    for i in range(n):
        a = 2.0 * math.pi * i / n
        points += [(r * math.cos(a), r * math.sin(a), z) for r, z in profile]
    for i in range(n):
        j = (i + 1) % n
        for k in range(m):
            l = (k + 1) % m
            triangles += [(i * m + k, i * m + l, j * m + l), (i * m + k, j * m + l, j * m + k)]
    return points, triangles


def extrude(outline, triangles, lo, hi):
    """A flat outline of (y, z) points, counter-clockwise, with the triangles that fill it, pulled along
    X from lo to hi."""
    m = len(outline)
    points = [(lo, y, z) for y, z in outline] + [(hi, y, z) for y, z in outline]
    out = [(c, b, a) for a, b, c in triangles] + [(m + a, m + b, m + c) for a, b, c in triangles]
    for k in range(m):
        l = (k + 1) % m
        out += [(k, l, m + l), (k, m + l, m + k)]
    return points, out


def sphere_mesh(radius, n=48):
    half = n // 2
    return revolve([(radius * math.sin(math.pi * k / half), -radius * math.cos(math.pi * k / half))
                    for k in range(half + 1)], n)


def cylinder_mesh(radius, length, n=24):
    """A cylinder about the Z axis, centred on the origin."""
    return revolve([(0.0, -length / 2.0), (radius, -length / 2.0), (radius, length / 2.0), (0.0, length / 2.0)], n)


def bowl_mesh(inner, wall, n=96, rings=24):
    """A hemispherical cup, open upwards, the centre of its two spheres at the origin."""
    quarter = [0.5 * math.pi * k / rings for k in range(rings + 1)]
    outer = inner + wall
    return revolve([(inner * math.sin(a), -inner * math.cos(a)) for a in quarter]
                   + [(outer * math.sin(a), -outer * math.cos(a)) for a in reversed(quarter)], n)


def channel_mesh(width, height, wall, length):
    """A U channel along X: the top of its floor at z = 0, the inner faces of its walls at y = +-width / 2."""
    w, t = width / 2.0, wall
    outline = [(-w - t, -t), (w + t, -t), (w + t, height), (w, height), (w, 0.0), (-w, 0.0), (-w, height), (-w - t, height)]
    return extrude(outline, [(1, 2, 3), (1, 3, 4), (0, 1, 4), (0, 4, 5), (0, 5, 6), (0, 6, 7)], -length / 2.0, length / 2.0)


def bracket_mesh(a, b, t, height):
    """An L standing on z = 0: one leg along X (0..a by 0..t), the other along Y (0..t by 0..b)."""
    points, triangles = extrude([(0.0, 0.0), (a, 0.0), (a, t), (t, t), (t, b), (0.0, b)],
                                [(0, 1, 2), (0, 2, 3), (0, 3, 4), (0, 4, 5)], 0.0, height)
    return [(y, z, x) for x, y, z in points], triangles


def plate_mesh(size, thickness, hole, depth, n=48):
    """A square plate, its top at z = 0, with a round hole of radius ``hole`` down its middle: blind,
    ``depth`` deep, or through when depth is the thickness."""
    half = size / 2.0
    angles = [math.pi / 4 + 2 * math.pi * i / n for i in range(n)]
    ring = [(hole * math.cos(a), hole * math.sin(a)) for a in angles]
    rim = [(half * math.cos(a) / max(abs(math.cos(a)), abs(math.sin(a))),
            half * math.sin(a) / max(abs(math.cos(a)), abs(math.sin(a)))) for a in angles]
    points, triangles = [], []

    def add(x, y, z):
        points.append((x, y, z))
        return len(points) - 1

    top_ring = [add(x, y, 0.0) for x, y in ring]
    top_rim = [add(x, y, 0.0) for x, y in rim]
    low_ring = [add(x, y, -depth) for x, y in ring]
    for i in range(n):
        j = (i + 1) % n
        triangles += [(top_ring[i], top_rim[i], top_rim[j]), (top_ring[i], top_rim[j], top_ring[j])]  # the top
        triangles += [(top_ring[i], top_ring[j], low_ring[j]), (top_ring[i], low_ring[j], low_ring[i])]  # the hole's wall
    if depth >= thickness:
        low_rim = [add(x, y, -thickness) for x, y in rim]
        for i in range(n):
            j = (i + 1) % n
            triangles += [(low_ring[i], low_rim[j], low_rim[i]), (low_ring[i], low_ring[j], low_rim[j])]  # the bottom
            triangles += [(top_rim[i], low_rim[i], low_rim[j]), (top_rim[i], low_rim[j], top_rim[j])]  # the sides
        return points, triangles
    centre = add(0.0, 0.0, -depth)
    triangles += [(centre, low_ring[i], low_ring[(i + 1) % n]) for i in range(n)]  # the hole's floor
    corners = [add(rim[i][0], rim[i][1], -thickness) for i in range(0, n, n // 4)]
    triangles += [(corners[0], corners[2], corners[1]), (corners[0], corners[3], corners[2])]  # the bottom
    for side in range(4):
        first = side * (n // 4)
        low_a, low_b = corners[side], corners[(side + 1) % 4]
        chain = [top_rim[(first + k) % n] for k in range(n // 4 + 1)]
        triangles.append((low_a, low_b, chain[-1]))
        triangles += [(low_a, chain[k + 1], chain[k]) for k in range(len(chain) - 1)]
    return points, triangles


def box_inertia(m, a, b, c):
    return [[m * (b * b + c * c) / 12, 0, 0], [0, m * (a * a + c * c) / 12, 0], [0, 0, m * (a * a + b * b) / 12]]


def ball(world, name, m, radius, pos):
    i = 0.4 * m * radius * radius
    body = Body(name, m, [[i, 0, 0], [0, i, 0], [0, 0, i]], pos)
    body.shapes.append(Sphere((0, 0, 0), radius))
    return world.add_body(body)


def fixed(world, name, mesh, **more):
    body = Body(name, static=True)
    body.shapes.append(Solid(mesh[0], mesh[1], **more))
    return world.add_body(body)


def crossings(times, values, level=0.0):
    return [times[k - 1] + (times[k] - times[k - 1]) * (level - values[k - 1]) / (values[k] - values[k - 1])
            for k in range(1, len(values)) if (values[k - 1] - level) * (values[k] - level) < 0]


def box_distance(p, half):
    q = [abs(p[k]) - half[k] for k in range(3)]
    return math.sqrt(sum(max(x, 0.0) ** 2 for x in q)) + min(max(q), 0.0)


def angle(a, b):
    return math.degrees(math.acos(max(-1.0, min(1.0, dot(a, b)))))


# ----------------------------------------------------------------------
# meshes and the distance from them
# ----------------------------------------------------------------------

def test_a_mesh_has_to_be_closed_and_its_hollowness_is_measured():
    points, triangles = box_mesh(0.04, 0.06, 0.02)
    assert mesh_volume(points, triangles) == pytest.approx(0.04 * 0.06 * 0.02, rel=1e-12)
    assert mesh_volume(points, [(c, b, a) for a, b, c in triangles]) == pytest.approx(4.8e-5)  # inside out: turned round
    assert mesh_volume(points + points, triangles[:6] + [tuple(i + 8 for i in t) for t in triangles[6:]]) == \
        pytest.approx(4.8e-5)  # the same corners twice: welded
    with pytest.raises(MeshError, match="open"):
        Solid(points, triangles[:-1])
    with pytest.raises(MeshError):
        Solid(points[:3], [(0, 1, 2), (0, 2, 1)])  # no volume
    assert hollow(points, triangles) == (0.0, False)
    assert hollow(*cylinder_mesh(5.0, 30.0)) == (pytest.approx(0.0, abs=1e-12), False)
    share, dented = hollow(*plate_mesh(40.0, 20.0, 5.2, 12.0))
    # the hole as a share of the plate (a 48-sided hole is a little smaller than a round one)
    assert dented and share == pytest.approx(math.pi * 5.2 ** 2 * 12 / (40 * 40 * 20.0), rel=0.01)
    assert hollow(*bracket_mesh(80.0, 60.0, 10.0, 30.0)) == (pytest.approx(1 - 1300.0 / 3050.0), True)
    assert hollow(*bowl_mesh(50.0, 4.0, 48, 12))[0] == pytest.approx(0.79, abs=0.01)
    solid = Solid(*plate_mesh(0.04, 0.02, 0.0052, 0.012))
    assert solid.kind == "solid" and solid.volume == pytest.approx(mesh_volume(*plate_mesh(0.04, 0.02, 0.0052, 0.012)))
    assert solid.hull.depth((0.0, 0.0, -0.001))[0] == pytest.approx(0.001)  # its hull has no hole
    assert solid.floor == solid.hull.floor  # the floor meets its outermost points
    assert 0.0008 < solid.cell < 0.0015 and 100 < len(solid.samples) <= 500


def test_signed_distance_of_a_box():
    random.seed(1)
    half = (0.02, 0.03, 0.01)
    started = time.time()
    solid = Solid(*box_mesh(0.04, 0.06, 0.02))
    assert time.time() - started < 2.0
    worst = 0.0
    for _ in range(1500):
        p = tuple(random.uniform(-1.3, 1.3) * h for h in half)
        d, n, q = solid.distance(p)
        exact = box_distance(p, half)
        worst = max(worst, abs(d - exact))
        assert norm(sub(p, q)) == pytest.approx(abs(d), abs=0.02 * solid.cell)  # the point it is measured to
        depth = [half[k] - abs(p[k]) for k in range(3)]
        k = min(range(3), key=lambda i: depth[i])
        if exact < 0.0 and sorted(depth)[1] - depth[k] > 2 * solid.cell:
            # inside, one face clearly the nearest: straight out through it
            assert n == pytest.approx(tuple((1.0 if p[i] > 0 else -1.0) if i == k else 0.0 for i in range(3)), abs=1e-9)
        elif exact > 0.0 and sum(1 for x in depth if x < 0.0) == 3:
            # beyond a corner: straight away from it
            corner = tuple(math.copysign(half[i], p[i]) for i in range(3))
            assert angle(n, tuple(c / exact for c in sub(p, corner))) < 0.01
    assert worst < 0.01 * solid.cell  # exact over the faces and at the edges, interpolated near them
    # far outside its grid as well
    d, n, q = solid.distance((0.5, 0.0, 0.0))
    assert d == pytest.approx(0.48) and n == pytest.approx((1.0, 0.0, 0.0)) and q == pytest.approx((0.02, 0.0, 0.0))


def test_signed_distance_of_a_sphere():
    random.seed(2)
    radius = 0.03
    solid = Solid(*sphere_mesh(radius, 64))
    sag = radius * (1 - math.cos(math.pi / 64))  # how far the triangles are inside the sphere
    worst = turn = 0.0
    count = 0
    while count < 1500:
        p = tuple(random.uniform(-1.3, 1.3) * radius for _ in range(3))
        size = norm(p)
        if size < 0.5 * radius:
            continue  # near the centre every direction is as good as the next
        count += 1
        d, n, _q = solid.distance(p)
        worst = max(worst, abs(d - (size - radius)))
        turn = max(turn, angle(n, tuple(c / size for c in p)))
    print("sphere: distance off by %.3f cells at most, direction by %.2f deg" % (worst / solid.cell, turn))
    assert worst < sag + 0.03 * solid.cell and turn < 5.0


@pytest.mark.parametrize("depth", [0.012, 0.02])
def test_signed_distance_of_a_plate_with_a_hole(depth):
    """Inside the hole, in the material beside and under it, and above the plate: the distance to the
    nearest of the hole's wall, its floor, and the plate's faces."""
    random.seed(3)
    size, thick, hole = 0.04, 0.02, 0.0052
    started = time.time()
    solid = Solid(*plate_mesh(size, thick, hole, depth))
    assert time.time() - started < 2.0
    sag = hole * (1 - math.cos(math.pi / 48))
    through = depth >= thick
    worst = turn = 0.0
    seen = {"hole": 0, "material": 0, "above": 0}
    while min(seen.values()) < 300:
        x, y = random.uniform(-0.55, 0.55) * size, random.uniform(-0.55, 0.55) * size
        z = random.uniform(-1.15, 0.15) * thick
        rho = math.hypot(x, y)
        if rho < 0.1 * hole:
            continue
        box = box_distance((x, y, z + thick / 2), (size / 2, size / 2, thick / 2))
        inward = (-x / rho, -y / rho, 0.0)
        want = None
        if box > 0.0:
            if z <= 0.0 or rho < hole + 2 * solid.cell or max(abs(x), abs(y)) > size / 2:
                continue  # beside or under the plate, or over the hole's rim: not checked here
            where, exact, want = "above", z, (0.0, 0.0, 1.0)
        elif rho < hole and (through or z > -depth):
            where = "hole"
            exact = hole - rho if through else min(hole - rho, z + depth)
            if through or hole - rho < z + depth - 2 * solid.cell:
                want = inward if z < -2 * solid.cell and z > -thick + 2 * solid.cell else None
            elif z + depth < hole - rho - 2 * solid.cell:
                want = (0.0, 0.0, 1.0)
        else:
            where = "material"
            if rho < hole:  # under the floor of the hole
                exact = -min(-box, -depth - z)
            elif through or z > -depth:
                exact = -min(-box, rho - hole)
                if rho - hole < -box - 2 * solid.cell:
                    want = inward  # the way out is into the hole
            else:
                exact = -min(-box, math.hypot(rho - hole, -depth - z))
        seen[where] += 1
        d, n, _q = solid.distance((x, y, z))
        worst = max(worst, abs(d - exact))
        assert (d > 0.0) == (exact > 0.0) or abs(exact) < sag + 0.05 * solid.cell
        if want is not None:
            turn = max(turn, angle(n, want))
    print("plate: distance off by %.3f cells at most, direction by %.2f deg" % (worst / solid.cell, turn))
    # the wall is 48 flat strips: up to their sag off the round hole, and half a strip off its direction
    assert worst < sag + 0.03 * solid.cell and turn < 180.0 / 48 + 2.0


# ----------------------------------------------------------------------
# parts in holes, bowls, channels and corners
# ----------------------------------------------------------------------

def test_a_box_as_its_real_shape_rests_on_the_floor_and_on_another():
    world = World()
    world.set_floor()
    bodies = []
    for name, size, z in (("lower", (0.1, 0.1, 0.1), 0.06), ("upper", (0.08, 0.08, 0.08), 0.17)):
        body = Body(name, 1.0, box_inertia(1.0, *size), (0.005 if name == "upper" else 0.0, 0.0, z))
        body.shapes.append(Solid(*box_mesh(*size)))
        bodies.append(world.add_body(body))
    lower, upper = bodies
    world.pairs.append((upper, lower))
    rec = run(world, 0.6, 60, 1e-3, rest=REST)
    assert lower.x[2] == pytest.approx(0.05, abs=2e-6) and upper.x[2] == pytest.approx(0.14, abs=5e-6)
    assert upper.x[0] == pytest.approx(0.005, abs=1e-5) and norm(upper.v) < 1e-4 and norm(upper.w) < 1e-3
    assert rec.contacts[("upper", "lower")][-1] == pytest.approx(G, rel=0.01)
    assert rec.contacts[("lower", "ground")][-1] == pytest.approx(2 * G, rel=0.01)
    assert any(e["event"] == "rest" for e in rec.events)
    # never more contacts between two parts than the bound, however many points lie on each other
    found = collide.pair_contacts(upper.shapes[0], (upper.x, upper.R), lower.shapes[0], (lower.x, lower.R))
    assert 3 <= len(found) <= 16


@pytest.mark.parametrize("pin_shape, offset", [("hull", 0.0), ("hull", 0.00015), ("solid", 0.00015)])
def test_a_pin_dropped_into_a_blind_hole_stands_on_its_bottom(pin_shape, offset):
    """A 10 mm pin over a 10.4 mm hole, 12 mm deep: it ends on the hole's floor, and stays where it is
    sideways (nothing pushes it: it is within the clearance)."""
    radius, length, hole, depth = 0.005, 0.03, 0.0052, 0.012
    world = World()
    world.friction = 0.5
    plate = fixed(world, "plate", plate_mesh(0.04, 0.02, hole, depth))
    m = 7850 * math.pi * radius ** 2 * length
    side = m * (3 * radius ** 2 + length ** 2) / 12
    pin = world.add_body(Body("pin", m, [[side, 0, 0], [0, side, 0], [0, 0, 0.5 * m * radius ** 2]],
                              (offset, 0.0, length / 2 + 0.002)))
    points, triangles = cylinder_mesh(radius, length)
    pin.shapes.append(Hull(points) if pin_shape == "hull" else Solid(points, triangles))
    world.pairs.append((pin, plate))
    rec = run(world, 0.4, 40, 1e-3, rest=REST)
    assert pin.x[2] - length / 2 == pytest.approx(-depth, abs=2e-6)  # on the floor of the hole, not on the plate
    assert math.hypot(pin.x[0] - offset, pin.x[1]) < 2e-5 and math.hypot(pin.x[0], pin.x[1]) < hole - radius
    assert pin.R[8] == pytest.approx(1.0, abs=1e-8)  # upright
    assert rec.contacts[("pin", "plate")][-1] == pytest.approx(m * G, rel=2e-3)
    hit = next(e for e in rec.events if e["event"] == "contact")
    assert hit["t"] == pytest.approx(math.sqrt(2 * 0.014 / G), abs=1.5e-3)  # it fell 2 mm and the 12 mm of the hole
    assert any(e["event"] == "rest" for e in rec.events)


def test_a_pin_off_centre_is_guided_into_the_hole_or_stays_out_of_it():
    radius, length, hole, depth = 0.005, 0.03, 0.0052, 0.012
    ends = {}
    for offset, height in ((0.0005, 0.05), (0.012, 0.01)):
        world = World()
        plate = fixed(world, "plate", plate_mesh(0.04, 0.02, hole, depth))
        m = 7850 * math.pi * radius ** 2 * length
        side = m * (3 * radius ** 2 + length ** 2) / 12
        pin = world.add_body(Body("pin", m, [[side, 0, 0], [0, side, 0], [0, 0, 0.5 * m * radius ** 2]],
                                  (offset, 0.0, length / 2 + height)))
        pin.shapes.append(Hull(cylinder_mesh(radius, length)[0]))
        world.pairs.append((pin, plate))
        run(world, 0.6, 60, 1e-3, rest=REST)
        ends[offset] = pin
    # half a millimetre off, with 0.2 mm of clearance: its edge meets the rim of the hole, and it slips in
    pin = ends[0.0005]
    assert pin.x[2] - length / 2 == pytest.approx(-depth, abs=5e-6) and math.hypot(pin.x[0], pin.x[1]) < hole - radius + 2e-5
    # beside the hole it stands on the plate
    pin = ends[0.012]
    assert pin.x[2] - length / 2 == pytest.approx(0.0, abs=2e-6) and pin.x[0] == pytest.approx(0.012, abs=2e-5)


def bowl_run(theta, friction, duration, h, solid=None, damper=0.0, radius=0.008, inner=0.05):
    world = World()
    world.friction = friction
    bowl = world.add_body(Body("bowl", static=True))
    bowl.shapes.append(solid or Solid(*bowl_mesh(inner, 0.004)))
    reach = inner - radius
    start = reach - 5e-5  # just clear of the wall, whose flat pieces are up to 0.03 mm inside the round one
    b = ball(world, "ball", 0.01, radius, (start * math.sin(theta), 0.0, -start * math.cos(theta)))
    world.pairs.append((b, bowl))
    if damper:  # two dampers from far away, at right angles: they slow it in every direction along the wall
        world.add_spring(Spring("damper x", world.ground, b, (-1.0, 0.0, -reach), b.x, damping=damper))
        world.add_spring(Spring("damper y", world.ground, b, (0.0, -1.0, -reach), b.x, damping=damper))
    rec = run(world, duration, int(round(duration / 1e-3)), h, rest=REST)
    return world, b, rec


@pytest.mark.parametrize("friction", [0.0, 0.5])
def test_a_ball_in_a_bowl_swings_like_a_pendulum(friction):
    """Released on the wall of a hemispherical bowl, a ball is a pendulum of length R - r. Without
    friction it slides: T = 2 pi sqrt((R - r) / g). With friction it rolls, and its turning slows it:
    T = 2 pi sqrt(1.4 (R - r) / g). (Both a little longer for a swing of 30 degrees.)"""
    theta = math.radians(30.0)
    reach = 0.05 - 0.008
    started = time.time()
    world, b, rec = bowl_run(theta, friction, 2.0, 5e-4)
    x = [pose[0][0] for pose in rec.poses["ball"]]
    period = 2 * (crossings(rec.times, x)[-1] - crossings(rec.times, x)[0]) / (len(crossings(rec.times, x)) - 1)
    ideal = 2 * math.pi * math.sqrt((1.4 if friction else 1.0) * reach / G) * (1 + theta ** 2 / 16 + 11 * theta ** 4 / 3072)
    print("bowl, friction %g: period %.5f s, ideal %.5f s (%.2f s to compute)" % (friction, period, ideal, time.time() - started))
    assert period == pytest.approx(ideal, rel=0.01)
    # it stays on the wall (the bowl is 96 by 24 flat pieces: up to 0.03 mm inside the round one) ...
    away = [norm(pose[0]) for pose in rec.poses["ball"]]
    assert reach - 6e-5 < min(away) and max(away) < reach + 3.5e-5
    # ... and near the plane it started in: a bowl is as easy to cross one way as the other, so the little its
    # flat pieces push sideways adds up, to half a millimetre of 21 in these 2 s
    assert max(abs(pose[0][1]) for pose in rec.poses["ball"]) < 1.5e-3
    # and comes back nearly as high, never higher: the energy does not grow
    energy = [k + p for k, p in zip(rec.kinetic, rec.potential)]
    swing = 0.01 * G * reach * (1 - math.cos(theta))
    assert max(energy) - energy[0] < 0.002 * swing and energy[-1] - energy[0] > -0.06 * swing
    assert max(x[len(x) // 2:]) > 0.96 * x[0]


def test_a_ball_in_a_bowl_with_friction_and_a_damper_comes_to_rest_at_the_bottom():
    world, b, rec = bowl_run(math.radians(30.0), 0.5, 3.0, 1e-3, damper=0.2)
    # the lowest millimetre of the bowl is level to a few thousandths of a millimetre: it stops within it
    assert math.hypot(b.x[0], b.x[1]) < 1e-3 and b.x[2] == pytest.approx(-0.042, abs=2e-5) and norm(b.v) < 1e-4
    assert rec.contacts[("ball", "bowl")][-1] == pytest.approx(0.01 * G, rel=2e-3)
    # It no longer rolls. What is left is a slow spin about the vertical, picked up on its way round the bowl:
    # nothing in a contact at one point stops that, so a run does not call this ball "at rest".
    assert math.hypot(b.w[0], b.w[1]) < 1e-3 and abs(b.w[2]) < 0.5


def test_a_box_slides_into_the_inside_corner_of_a_bracket():
    """An L bracket (legs 10 mm thick) on the floor; a 20 mm box slides into its corner at an angle and
    stops against both inner walls. As a convex hull the bracket is a triangle, and stops the box at
    its long side, far from the corner."""
    ends = {}
    for shape in ("solid", "hull"):
        world = World()
        world.set_floor()
        world.friction = 0.2
        bracket = world.add_body(Body("bracket", static=True))
        points, triangles = bracket_mesh(0.08, 0.06, 0.01, 0.03)
        bracket.shapes.append(Solid(points, triangles) if shape == "solid" else Hull(points))
        box = world.add_body(Body("box", 0.05, box_inertia(0.05, 0.02, 0.02, 0.02), (0.05, 0.06, 0.01)))
        box.shapes.append(Hull(box_mesh(0.02, 0.02, 0.02)[0]))
        box.v = (-0.3, -0.4, 0.0)
        world.pairs.append((box, bracket))
        rec = run(world, 0.6, 60, 1e-3, rest=REST)
        ends[shape] = (box, rec)
    box, rec = ends["solid"]
    assert box.x == pytest.approx((0.02, 0.02, 0.01), abs=1e-5) and norm(box.v) < 1e-4  # against both inner walls
    assert abs(math.degrees(math.atan2(box.R[3], box.R[0]))) < 0.1 and any(e["event"] == "rest" for e in rec.events)
    box, rec = ends["hull"]
    assert box.x[0] > 0.04 and box.x[1] > 0.045  # stopped by the hull's long side


def test_a_ball_rolls_down_a_channel_between_its_walls():
    """A U channel 30 mm wide, tilted 10 degrees along its length; a ball started across it rolls down
    it, to and fro between the walls and never over them."""
    slope = math.radians(10.0)
    for across in (0.0, 0.15):
        world = World((G * math.sin(slope), 0.0, -G * math.cos(slope)))  # the channel lies along X: gravity is tilted
        world.friction, world.restitution = 0.5, 0.6 if across else 0.0
        channel = fixed(world, "channel", channel_mesh(0.03, 0.02, 0.004, 0.3))
        b = ball(world, "ball", 0.01, 0.008, (-0.12, 0.0, 0.008))
        b.v = (0.0, across, 0.0)
        world.pairs.append((b, channel))
        rec = run(world, 0.45, 90, 5e-4)
        y = [pose[0][1] for pose in rec.poses["ball"]]
        z = [pose[0][2] for pose in rec.poses["ball"]]
        assert max(abs(v) for v in y) <= 0.007 + 2e-6  # the walls are at 15 mm, the ball is 8 mm
        assert min(z) > 0.008 - 2e-6 and max(z) < 0.0081  # on the floor of the channel all the way
        travelled = 0.5 * 5 / 7.0 * G * math.sin(slope) * 0.45 ** 2
        if across:
            assert max(y) > 0.0069 and min(y) < -0.0069  # it went from wall to wall
            assert 0.9 * travelled < b.x[0] + 0.12 < travelled  # rubbing on the walls slowed it a little
        else:
            # rolling without slipping: a = 5/7 g sin(slope)
            assert b.x[0] + 0.12 == pytest.approx(0.5 * 5 / 7.0 * G * math.sin(slope) * 0.45 ** 2, rel=0.01)


@pytest.mark.parametrize("mesh, start", [(bowl_mesh(0.05, 0.004), (0.02, 0.005, 0.0)),
                                         (channel_mesh(0.03, 0.02, 0.004, 0.3), (0.0, 0.004, 0.03))])
def test_bouncing_without_friction_never_gains_energy(mesh, start):
    world = World()
    world.friction, world.restitution = 0.0, 0.8
    hollow_part = fixed(world, "part", mesh)
    b = ball(world, "ball", 0.01, 0.006, start)
    world.pairs.append((b, hollow_part))
    rec = run(world, 1.5, 1500, 5e-4)
    energy = [k + p for k, p in zip(rec.kinetic, rec.potential)]
    drop = 0.01 * G * 0.03
    gain = max(energy[i + 1] - energy[i] for i in range(len(energy) - 1))
    print("bounce: largest gain between two samples %.2g of m g 30 mm; lost %.0f %% in all" % (
        gain / drop, 100 * (energy[0] - energy[-1]) / drop))
    assert max(energy) <= energy[0] + 1e-3 * drop and gain < 1e-3 * drop
    assert energy[-1] < energy[0] - 0.3 * drop  # the bounces took energy out
    assert sum(1 for e in rec.events if e["event"] == "contact") >= 3


def test_a_thin_wall_is_not_passed_at_a_normal_speed():
    """A box corner and a ball thrown at a 4 mm wall (1.3 cells of the bowl's grid) at 3 m/s: 1.5 mm per
    step. Neither comes out on the other side."""
    solid = Solid(*bowl_mesh(0.05, 0.004))
    assert 0.6 < 0.004 / solid.cell < 1.6
    for shape in ("ball", "box"):
        world = World((0.0, 0.0, 0.0))
        world.restitution = 0.5
        bowl = world.add_body(Body("bowl", static=True))
        bowl.shapes.append(solid)
        if shape == "ball":
            body = ball(world, "thrown", 0.01, 0.004, (0.0, 0.0, -0.02))
        else:
            body = world.add_body(Body("thrown", 0.01, box_inertia(0.01, 0.008, 0.008, 0.008), (0.0, 0.0, -0.02)))
            body.shapes.append(Hull(box_mesh(0.008, 0.008, 0.008)[0]))
        body.v = (0.6, 0.0, -3.0)
        world.pairs.append((body, bowl))
        rec = run(world, 0.05, 100, 5e-4)
        # its centre never came nearer to the wall than its own 4 mm, and it came back up
        assert all(norm(pose[0]) < 0.05 - 0.004 + 1e-4 for pose in rec.poses["thrown"] if pose[0][2] < 0.0)
        assert body.v[2] > 0.5 and body.x[2] > -0.03 and any(e["event"] == "contact" for e in rec.events)


def test_real_shapes_cost_a_small_multiple_of_hulls():
    """A pin standing in the hole of a plate of some 3000 triangles, against the same pin on the plate's
    hull: the time per step."""
    radius, length = 0.005, 0.03
    points, triangles = plate_mesh(0.04, 0.02, 0.0052, 0.012, 480)
    assert 2500 < len(triangles) < 4000
    taken = {}
    for shape in ("solid", "hull"):
        world = World()
        plate = world.add_body(Body("plate", static=True))
        started = time.time()
        plate.shapes.append(Solid(points, triangles) if shape == "solid" else Hull(points))
        built = time.time() - started
        m = 7850 * math.pi * radius ** 2 * length
        side = m * (3 * radius ** 2 + length ** 2) / 12
        z = length / 2 + (-0.012 if shape == "solid" else 0.0)
        pin = world.add_body(Body("pin", m, [[side, 0, 0], [0, side, 0], [0, 0, 0.5 * m * radius ** 2]], (0.0, 0.0, z)))
        pin.shapes.append(Hull(cylinder_mesh(radius, length)[0]))
        world.pairs.append((pin, plate))
        run(world, 0.02, 1, 1e-3)  # what is worked out once
        started = time.time()
        run(world, 0.2, 1, 1e-3)
        taken[shape] = ((time.time() - started) / 200, built)
        assert pin.x[2] == pytest.approx(z, abs=2e-6)
    print("real shape: %.2f ms a step, built in %.2f s; hull: %.2f ms a step" % (
        taken["solid"][0] * 1e3, taken["solid"][1], taken["hull"][0] * 1e3))
    assert taken["solid"][1] < 3.0  # seconds to build
    assert taken["solid"][0] < 12 * taken["hull"][0] + 1e-3


# ----------------------------------------------------------------------
# from an assembly's description to a report
# ----------------------------------------------------------------------

def meshed(name, mesh, at=(0.0, 0.0, 0.0), mass=None, inertia=None, tolerance=0.0, **more):
    """A part as the FreeCAD side describes it (mm, kg, kg mm^2) when it sends its surface along."""
    points = [[p[0] + at[0], p[1] + at[1], p[2] + at[2]] for p in mesh[0]]
    out = {"name": name, "label": name, "static": mass is None, "mass": mass, "cog": list(at), "inertia": inertia,
           "shapes": [{"points": points, "mesh": {"points": points, "triangles": [list(t) for t in mesh[1]],
                                                  "tolerance": tolerance}}]}
    out.update(more)
    return out


def pin_and_plate(z, plate=40.0, **more):
    """A 10 x 30 mm steel pin with its centre at height z over a plate (top at z = 0) with a 10.4 mm hole
    12 mm deep."""
    m = 7.85e-6 * math.pi * 25 * 30
    side = m * (3 * 25 + 900) / 12
    return {"parts": [meshed("Plate", plate_mesh(plate, 20.0, 5.2, 12.0)),
                      meshed("Pin", cylinder_mesh(5.0, 30.0), (0.0, 0.0, z), m, [[side, 0, 0], [0, side, 0], [0, 0, m * 12.5]],
                             **more)], "joints": []}


def test_auto_takes_the_real_shape_of_a_part_with_a_hole_and_says_so():
    scenario = Scenario(pin_and_plate(18.0), {"duration": 0.3, "steps": 30, "contacts": True})
    plate, pin = scenario.world.bodies
    assert [s.kind for s in plate.shapes] == ["solid"] and [s.kind for s in pin.shapes] == ["hull"]
    out = scenario.report(scenario.run())
    assert out["moving"][0]["position_mm"] == pytest.approx([0, 0, -12 + 15], abs=0.01) and out["at_rest_at_end"] is True
    assert out["contacts"][0]["end_force_N"] == pytest.approx(7.85e-6 * math.pi * 25 * 30 * G, rel=2e-3)
    plate_shape, pin_shape = out["contact_shapes"]
    assert plate_shape == {"part": "Plate", "collides_as": "real shape", "cell_mm": pytest.approx(1.11, abs=0.01),
                           "triangles": 294, "why": "3.18 % of its convex hull is empty (holes, hollows, inside "
                                                    "corners): auto takes the real shape above 2 %"}
    assert pin_shape == {"part": "Pin", "collides_as": "convex hull", "why": "it is convex"}
    note, = out["notes"]
    assert note.startswith("real shapes are felt through a grid of 1.11 mm cells: a hole, slot or step smaller than "
                           "a cell is not felt")
    assert "not_colliding" not in out


def test_as_hulls_the_hole_is_filled_in_and_parts_can_be_named_either_way():
    args = {"duration": 0.3, "steps": 30, "contacts": True}
    out = Scenario(pin_and_plate(18.0), dict(args, contact_shape="hull"))
    assert [s.kind for b in out.world.bodies for s in b.shapes] == ["hull", "hull"]
    out = out.report(out.run())
    assert out["moving"][0]["position_mm"] == pytest.approx([0, 0, 15], abs=0.01)  # on top of the plate
    assert [(s["collides_as"], s["why"]) for s in out["contact_shapes"]] == [("convex hull", "contact_shape is 'hull'")] * 2
    assert "notes" not in out
    # the plate alone, by name (or label, in any case)
    scenario = Scenario(pin_and_plate(18.0), dict(args, contact_shape="hull", real_shapes=["plate"]))
    out = scenario.report(scenario.run())
    assert out["moving"][0]["position_mm"] == pytest.approx([0, 0, 3], abs=0.01)
    assert [(s["collides_as"], s["why"]) for s in out["contact_shapes"]] == [
        ("real shape", "named in real_shapes"), ("convex hull", "contact_shape is 'hull'")]
    # every part
    scenario = Scenario(pin_and_plate(18.0), dict(args, contact_shape="real"))
    assert [s.kind for b in scenario.world.bodies for s in b.shapes] == ["solid", "solid"]
    out = scenario.report(scenario.run())
    assert out["moving"][0]["position_mm"] == pytest.approx([0, 0, 3], abs=0.02) and out["at_rest_at_end"] is True
    assert [s["collides_as"] for s in out["contact_shapes"]] == ["real shape", "real shape"]
    # kept a hull against 'auto'
    scenario = Scenario(pin_and_plate(18.0), dict(args, hull_shapes=["Plate"]))
    out = scenario.report(scenario.run())
    assert out["moving"][0]["position_mm"] == pytest.approx([0, 0, 15], abs=0.01)
    assert out["contact_shapes"][0] == {"part": "Plate", "collides_as": "convex hull", "why": "named in hull_shapes"}


def test_a_part_keeps_its_own_contacts_when_it_collides_with_its_real_shape():
    """Parts fixed together are one body. The loads on one of them (loads_on) are those on its own shapes,
    also when a shape is the part's real one."""
    from test_dynamics import box_inertia as inertia_mm, part

    def loads(ref):
        model = pin_and_plate(18.0)
        model["parts"][0].update({"static": False, "mass": 0.2, "cog": [0, 0, -10], "inertia": inertia_mm(0.2, 40, 40, 20)})
        model["parts"].append(part("Handle", (10, 10, 10), (25, 0, -5), mass=0.01))
        model["joints"].append({"name": "Fix", "label": "Fix", "type": "Fixed", "a": "Plate", "b": "Handle",
                                "point": [20, 0, -5], "axis": [0, 0, 1], "angle": 0.0, "limits": {}, "active": True})
        scenario = Scenario(model, {"duration": 0.3, "steps": 30, "contacts": True, "floor": -20})
        assert [shape.kind for shape in scenario.world.bodies[0].shapes] == ["solid", "hull"]  # the plate, the handle
        watch = scenario.watch(ref, 0.3)
        scenario.run()
        return [load["from"] for load in watch.result()["part_loads"]["loads"]]

    # the pin stands in the plate's hole and the plate on the floor: neither touches the handle
    assert loads("Handle") == ["Fix (fixed joint to Plate)"]
    assert loads("Plate") == ["contact with the floor", "contact with Pin", "Fix (fixed joint to Handle)"]


def test_overlap_at_the_start_is_judged_on_the_real_shapes():
    args = {"duration": 0.2, "steps": 20, "contacts": True}
    # standing in the hole: inside the plate's hull, but not in the plate
    scenario = Scenario(pin_and_plate(3.0), args)
    out = scenario.report(scenario.run())
    assert "not_colliding" not in out and out["moving"][0]["position_mm"] == pytest.approx([0, 0, 3], abs=0.01)
    assert out["at_rest_at_end"] is True and out["at_rest_since_s"] == 0.0
    out = Scenario(pin_and_plate(3.0), dict(args, contact_shape="hull"))
    out = out.report(out.run())
    assert out["not_colliding"] == {"pairs": [["Plate", "Pin"]], "why": "their shapes (convex hulls) overlap at the "
                                                                     "start, so they pass through each other"}
    assert out["moving"][0]["position_mm"][2] < -100
    # a millimetre into the floor of the hole: they overlap for real, and the report says on what that was judged
    scenario = Scenario(pin_and_plate(2.0), args)
    out = scenario.report(scenario.run())
    assert out["not_colliding"]["pairs"] == [["Plate", "Pin"]] and "the real shape where a part collides with it" in \
        out["not_colliding"]["why"]
    assert out["contact_shapes"][0]["collides_as"] == "real shape"
    # a hole that is a small share of its plate: 'auto' keeps the hull and says how to change that ...
    scenario = Scenario(pin_and_plate(18.0, plate=120.0), args)
    out = scenario.report(scenario.run())
    assert out["moving"][0]["position_mm"] == pytest.approx([0, 0, 15], abs=0.01)
    assert out["contact_shapes"][0] == {
        "part": "Plate", "collides_as": "convex hull",
        "why": "0.35 % of its convex hull is empty: auto keeps the hull up to 2 %, name the part in real_shapes to use "
               "its real shape"}
    # ... unless a part starts inside that hull
    scenario = Scenario(pin_and_plate(4.0, plate=120.0), args)
    out = scenario.report(scenario.run())
    assert out["moving"][0]["position_mm"] == pytest.approx([0, 0, 3], abs=0.01) and "not_colliding" not in out
    assert out["contact_shapes"][0]["why"] == "its convex hull is in Pin at the start, its real shape may not be"


def test_convex_parts_and_parts_without_a_surface_stay_hulls():
    def box_part(name, size, centre, mass=None, mesh=True):
        points, triangles = box_mesh(*size)
        part = meshed(name, (points, triangles), centre, mass, box_inertia(mass, *size) if mass else None)
        if not mesh:
            del part["shapes"][0]["mesh"]
        return part

    args = {"duration": 0.4, "steps": 40, "floor": 0, "contacts": True}
    results = []
    for mesh in (True, False):
        model = {"parts": [box_part("Table", (200, 200, 20), (0, 0, 10), mesh=mesh),
                           box_part("Block", (20, 20, 20), (0, 0, 60), 0.008, mesh=mesh)], "joints": []}
        scenario = Scenario(model, args)
        assert [s.kind for b in scenario.world.bodies for s in b.shapes] == ["hull", "hull"]
        results.append(scenario.report(scenario.run()))
    with_mesh, without = results
    assert [s["why"] for s in with_mesh.pop("contact_shapes")] == ["it is convex", "it is convex"]
    assert with_mesh == without and "contact_shapes" not in without  # the same run, to the last digit
    assert with_mesh["moving"][0]["position_mm"] == pytest.approx([0, 0, 30], abs=0.01)
    # asked for the real shape of a part whose surface is missing or open: it stays a hull, and a note says so
    model = pin_and_plate(18.0)
    del model["parts"][0]["shapes"][0]["mesh"]["triangles"][-1]
    del model["parts"][1]["shapes"][0]["mesh"]
    scenario = Scenario(model, dict(args, floor=None, contact_shape="real"))
    out = scenario.report(scenario.run())
    assert [s["collides_as"] for s in out["contact_shapes"]] == ["convex hull", "convex hull"]
    assert out["contact_shapes"][0]["why"] == "its surface is not closed (the surface is open)"
    assert out["notes"] == ["Plate collides as its convex hull: its surface is not closed (the surface is open)",
                            "Pin collides as its convex hull: no closed surface of it was available"]


def test_a_ball_in_a_cup_and_the_options_without_contacts():
    cup = meshed("Cup", bowl_mesh(50.0, 4.0, 48, 12))
    ball_part = {"name": "Ball", "label": "Ball", "static": False, "mass": 0.01, "cog": [10.0, 0.0, -40.0],
                 "inertia": [[0.256, 0, 0], [0, 0.256, 0], [0, 0, 0.256]], "shapes": [{"sphere": [[10.0, 0.0, -40.0], 8.0]}]}
    scenario = Scenario({"parts": [cup, ball_part], "joints": []},
                        {"duration": 2.0, "steps": 100, "contacts": True, "friction": 0.5,
                         "springs": [{"b": "Ball", "point_a": [-1000, 0, -42], "damping": 0.0002},
                                     {"b": "Ball", "point_a": [0, -1000, -42], "damping": 0.0002}]})
    out = scenario.report(scenario.run())
    assert [s["collides_as"] for s in out["contact_shapes"]] == ["real shape", "ball"]
    assert out["contact_shapes"][1]["why"] == "a ball collides as an exact sphere"
    x, y, z = out["moving"][0]["position_mm"]
    assert math.hypot(x, y) < 1.0 and z == pytest.approx(-42, abs=0.06) and out["moving"][0]["end_speed_mm_s"] < 0.01
    assert out["contacts"][0]["end_force_N"] == pytest.approx(0.01 * G, rel=2e-3)
    # the shape options are about contact between parts
    scenario = Scenario({"parts": [cup, ball_part], "joints": []}, {"duration": 0.01, "steps": 1, "contact_shape": "real"})
    out = scenario.report(scenario.run())
    assert "contact_shapes" not in out and out["notes"][0].startswith("contact_shape, real_shapes and hull_shapes are about")
    from openfillet.dynamics import SimulationError

    for args, message in (({"contact_shape": "exact"}, "contact_shape must be 'auto', 'hull' or 'real', not 'exact'"),
                          ({"real_shapes": ["Cap"]}, "no part named 'Cap'. The parts: Cup, Ball"),
                          ({"real_shapes": ["Cup"], "hull_shapes": ["cup"]}, "Cup is in both real_shapes and hull_shapes")):
        with pytest.raises(SimulationError) as err:
            Scenario({"parts": [cup, ball_part], "joints": []}, dict({"contacts": True}, **args))
        assert message in str(err.value)


def test_the_tool_offers_the_contact_shapes():
    from openfillet.dynamics.scenario import CONTACT_SHAPES
    from openfillet.tools import build_registry
    from openfillet.tools import dynamics_tools

    tool = build_registry().get("simulate_dynamics")
    properties = tool.parameters["properties"]
    assert properties["contact_shape"]["enum"] == list(CONTACT_SHAPES) == list(dynamics_tools.CONTACT_SHAPES)
    assert properties["contact_shape"]["default"] == "auto" and properties["contact_shape"]["type"] == "string"
    for key in ("real_shapes", "hull_shapes"):
        assert properties[key]["type"] == "array" and properties[key]["items"] == {"type": "string"}
    assert "real shape" in tool.description and "contact_shapes" in tool.description
