"""3D surface milling without FreeCAD: where a mill comes to rest on triangles, the roughing and finishing paths, round mills
in the simulation, and how a part is turned for a setup on its side."""

import math
import random

import pytest

from openfillet.cam import gcode, machine, simulate, surfacing
from openfillet.cam.dropcutter import Cutter, DropCutter, Mesh, Roof
from openfillet.tools import cam_sides


def height_field(f, nx, ny, step, bottom=0.0):
    """A solid under z = f(x, y): its top (face 1) as triangles, walls (2 to 5) and floor (6)."""
    points, triangles, faces = [], [], []

    def quad(a, b, c, d, face):
        base = len(points)
        points.extend([a, b, c, d])
        triangles.extend([(base, base + 1, base + 2), (base, base + 2, base + 3)])
        faces.extend([face, face])

    def p(i, j, z=None):
        x, y = i * step, j * step
        return (x, y, f(x, y) if z is None else z)

    for i in range(nx):
        for j in range(ny):
            quad(p(i, j), p(i + 1, j), p(i + 1, j + 1), p(i, j + 1), 1)
            quad(p(i, j, bottom), p(i, j + 1, bottom), p(i + 1, j + 1, bottom), p(i + 1, j, bottom), 6)
    for i in range(nx):
        quad(p(i, 0, bottom), p(i + 1, 0, bottom), p(i + 1, 0), p(i, 0), 2)
        quad(p(i + 1, ny, bottom), p(i, ny, bottom), p(i, ny), p(i + 1, ny), 3)
    for j in range(ny):
        quad(p(0, j + 1, bottom), p(0, j, bottom), p(0, j), p(0, j + 1), 4)
        quad(p(nx, j, bottom), p(nx, j + 1, bottom), p(nx, j + 1), p(nx, j), 5)
    return Mesh(points, triangles, faces)


def slope(x, y):
    return 10.0 - 0.4 * x


def block(z=10.0):
    return height_field(lambda x, y: z, 1, 1, 20.0)


def test_the_mesh_is_closed_and_faces_out():
    assert block().volume() == pytest.approx(4000)
    assert height_field(slope, 4, 4, 5.0).volume() == pytest.approx(20 * 20 * 6)


@pytest.mark.parametrize("corner", [0.0, 1.0, 3.0])
def test_a_mill_on_a_flat_top_a_slope_and_beside_an_edge(corner):
    cutter = Cutter(6.0, corner)
    drop = DropCutter(block(), cutter)
    assert drop.height(10, 10)[0] == pytest.approx(10)
    # off the block by 1 mm less than the radius: the edge meets the corner's round side
    out = 2.0
    meets = 0.0 if corner == 0 else corner - math.sqrt(max(0.0, corner ** 2 - max(0.0, out - (3 - corner)) ** 2))
    assert drop.height(20 + out, 10)[0] == pytest.approx(10 - meets, abs=1e-9)
    assert drop.height(23.5, 10)[0] < 0  # past it: nothing to rest on
    tilt = math.atan(0.4)
    tip = slope(10, 10) + (3 - corner) * math.tan(tilt) + corner / math.cos(tilt) - corner
    assert DropCutter(height_field(slope, 4, 4, 5.0), cutter).height(10, 10)[0] == pytest.approx(tip, abs=1e-9)


@pytest.mark.parametrize("corner", [0.0, 0.8, 2.0])
def test_a_mill_at_rest_touches_the_mesh_and_does_not_go_into_it(corner):
    mesh = height_field(lambda x, y: 6 + 2 * math.sin(x * 0.9) + 1.5 * math.cos(y * 1.1), 10, 10, 1.5)
    cutter = Cutter(4.0, corner)
    drop = DropCutter(mesh, cutter)
    rng = random.Random(3)
    spots = []  # many points on the triangles of the top
    for t, (a, b, c) in enumerate(mesh.triangles):
        if mesh.faces[t] == 1:
            p, q, r = (mesh.points[i] for i in (a, b, c))
            for i in range(13):
                for j in range(13 - i):
                    u, v = i / 12.0, j / 12.0
                    spots.append(tuple(p[k] + u * (q[k] - p[k]) + v * (r[k] - p[k]) for k in range(3)))
    for _ in range(25):
        x, y = rng.uniform(0, 15), rng.uniform(0, 15)
        z = drop.height(x, y)[0]
        need = max(s[2] - cutter.rise(math.hypot(s[0] - x, s[1] - y)) for s in spots
                   if math.hypot(s[0] - x, s[1] - y) <= 2.0)
        assert need - 1e-6 <= z <= need + (0.06 if corner else 0.3)  # the points are 0.12 mm apart, and a sharp edge meets a slope


def test_scallop_height_and_stepover_belong_together():
    apart = surfacing.spacing(3.0, 0.02)
    assert surfacing.scallop(3.0, apart) == pytest.approx(0.02)
    assert apart == pytest.approx(2 * math.sqrt(2 * 3 * 0.02 - 0.02 ** 2))


def finished(mesh, cutter, **kw):
    chosen = surfacing.Chosen(mesh, {1})
    return surfacing.finish(DropCutter(mesh, cutter), chosen, kw.pop("height", 0.05), kw.pop("floor", -0.2), **kw)


def points_of(paths, step=0.1):
    for path in paths:
        for p, q in zip(path, path[1:]):
            n = max(1, int(math.dist(p, q) / step))
            for k in range(n + 1):
                yield tuple(p[i] + (q[i] - p[i]) * k / n for i in range(3))


@pytest.mark.parametrize("corner,wave", [  # a bull nose mill does not fit a hollow: a hump for it, waves for the ball
    (0.5, lambda x, y: 5 - 0.03 * (x - 5) ** 2), (2.0, lambda x, y: 5 + 0.9 * math.sin(x * 0.6))])
def test_finishing_covers_the_face_to_the_scallop_height_and_never_cuts_in(corner, wave):
    mesh = height_field(wave, 24, 6, 0.5)
    cutter = Cutter(4.0, corner)
    drop = DropCutter(mesh, cutter)
    paths, info = finished(mesh, cutter)
    grid = simulate.Grid((0.0, 0.0, 12.0, 3.0), 0.1, 10.0)
    for path in paths:
        surfacing.take_off(grid, path, cutter)
    for n, p in enumerate(points_of(paths, 0.3)):
        if n % 3 == 0:
            assert p[2] >= drop.height(p[0], p[1])[0] - 0.006
    left = []
    for j in range(grid.ny):
        for i in range(grid.nx):
            x, y = grid.center(i, j)
            left.append(grid.h[j * grid.nx + i] - wave(x, y))
    assert min(left) > -0.03 and max(left) < 0.05 + 0.06  # the map's columns are 0.1 mm wide
    assert info["apart"] > 0


def test_roughing_leaves_its_stock_and_makes_room_for_finishing():
    mesh = height_field(slope, 4, 4, 5.0)
    box = (-5.0, -5.0, 25.0, 25.0)
    stock = simulate.Grid(box, 0.25, 11.0)
    ball = Cutter(4.0, 2.0)
    wanted = simulate.Grid(box, 0.25, 11.0)
    for path in finished(mesh, ball)[0]:
        surfacing.take_off(wanted, path, ball)
    paths = surfacing.rough(mesh, 5.0, 0.3, surfacing.copied(stock), wanted.h, 1.5, 2.0, (0.4, 0.0), lambda: False)
    flat = Cutter(5.0)
    drop = DropCutter(mesh, flat)
    assert paths
    for path in paths:
        surfacing.take_off(stock, path, flat)
    for n, p in enumerate(points_of(paths, 0.5)):
        if n % 3 == 0 and 0 < p[0] < 20 and 0 < p[1] < 20:
            assert p[2] >= drop.height(p[0], p[1])[0] + 0.29
    # no more than a pass is left anywhere the ball goes
    assert max(a - b for a, b in zip(stock.h, wanted.h) if b < 11.0) < 1.5 + 0.3 + 1.0


def test_stop_is_seen():
    mesh = height_field(slope, 4, 4, 5.0)
    with pytest.raises(InterruptedError):
        surfacing.finish(DropCutter(mesh, Cutter(4.0, 2.0)), surfacing.Chosen(mesh, {1}), 0.02, -0.2, stopped=lambda: True)


def test_the_simulation_knows_a_ball_from_a_flat_mill():
    """A ball at Z-2 leaves its round shape: a program checked as if the mill were flat would be refused, and the other way
    round a gouge would be missed."""
    segs = gcode.parse("(OP 1: Cut, T1)\nG0 X-5 Y10 Z5\nG1 Z-2 F300\nG1 X25\nG0 Z5\n", 3000)
    box = (0.0, 0.0, 20.0, 20.0)
    top = [[(0, 0, 0), (20, 0, 0), (20, 20, 0)], [(0, 0, 0), (20, 20, 0), (0, 20, 0)]]
    flat = simulate.simulate(segs, {1: ("end mill", 6.0)}, box, 10.0, top, leftover=False)
    ball = simulate.simulate(segs, {1: ("ball mill", 6.0, 3.0)}, box, 10.0, top, leftover=False)
    bull = simulate.simulate(segs, {1: ("bull nose mill", 6.0, 1.0)}, box, 10.0, top, leftover=False)
    assert flat["gouges"]["deepest_mm"] == ball["gouges"]["deepest_mm"] == pytest.approx(2)
    wide = 2 * math.sqrt(9 - 1)  # a ball 2 mm deep is this wide at the top
    assert ball["gouges"]["area_mm2"] == pytest.approx(20 * wide, rel=0.05)
    assert ball["gouges"]["area_mm2"] < bull["gouges"]["area_mm2"] <= flat["gouges"]["area_mm2"]


def test_a_round_mill_along_a_slope_in_the_simulation():
    grid = simulate.Grid((0.0, 0.0, 20.0, 10.0), 0.1, 10.0)
    p, q = (0.0, 5.0, 8.0), (20.0, 5.0, 2.0)
    simulate.cut_round(grid, p, q, 3.0, 3.0)
    tilt = math.atan2(6.0, 20.0)
    for i in range(50, 150, 20):
        x = grid.center(i, 50)[0]
        at = grid.h[grid.at(x, 5.0)]
        # the ball's centre is 3 mm over the tip; the swept cylinder is 3 mm under that line, at right angles
        assert at == pytest.approx(8.0 - 0.3 * x + 3.0 - 3.0 / math.cos(tilt), abs=0.03)


def test_roof():
    roof = Roof(block())
    assert roof.open((10, 10, 10), (0, 0, 1)) and not roof.open((10, 10, 0), (0, 0, -1))
    assert roof.open((20, 10, 5), (1, 0, 0))


def test_bull_nose_mills_in_the_magazine_have_a_corner():
    mills = [{"number": 3, "kind": "bull nose mill", "diameter": 6, "corner_radius": 0.5},
             {"number": 5, "kind": "bull nose mill", "diameter": 6, "corner_radius": 1},
             {"number": 6, "kind": "ball mill", "diameter": 6}]
    numbers = machine.ToolNumbers(machine.check_tools(mills))
    assert numbers.take("bull nose mill", 6.0, corner=1.0) == 5
    assert numbers.take("ball mill", 6.0) == 6
    other = numbers.take("bull nose mill", 6.0, corner=2.0)
    assert other not in (3, 5, 6) and other in numbers.missing
    assert "ball" in gcode.Tool(6, 6.0, "ball mill", 2, "carbide", corner=3.0).describe()
    assert "1" in gcode.Tool(5, 6.0, "bull nose mill", 2, "carbide", corner=1.0).describe()


@pytest.mark.parametrize("side", cam_sides.SIDES)
def test_a_side_comes_up_and_the_words_for_it_are_right(side):
    """The notes are written out by hand in the module; here they are worked out from the turn itself."""
    out = {"front": (0, -1, 0), "back": (0, 1, 0), "left": (-1, 0, 0), "right": (1, 0, 0), "top": (0, 0, 1), "bottom": (0, 0, -1)}
    at = {name: tuple(round(v) for v in cam_sides.turn_vector(v, side)) for name, v in out.items()}
    assert at[side] == (0, 0, 1)
    _, _, down, top = cam_sides.TURNS[side]
    assert at[down] == (0, 0, -1)
    where = {"away from you": (0, 1, 0), "towards you": (0, -1, 0), "the right": (1, 0, 0), "the left": (-1, 0, 0)}
    assert at["top"] == next(v for words, v in where.items() if top.endswith(words))
    round_it = [next(n for n, v in at.items() if v == way) for way in ((-1, 0, 0), (1, 0, 0), (0, -1, 0), (0, 1, 0))]
    assert tuple(round_it) == cam_sides.ROUND[side]
    # a turn, not a mirror image: x cross y is z
    x, y, z = (cam_sides.turn_vector(v, side) for v in ((1, 0, 0), (0, 1, 0), (0, 0, 1)))
    assert (x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]) == pytest.approx(z)
    # and the axis and angle the shape is turned by give the same
    axis, angle = cam_sides.TURNS[side][:2]
    s, v = math.sin(math.radians(angle)), (1.0, 2.0, 3.0)
    dot = sum(a * b for a, b in zip(axis, v))
    cross = (axis[1] * v[2] - axis[2] * v[1], axis[2] * v[0] - axis[0] * v[2], axis[0] * v[1] - axis[1] * v[0])
    assert cam_sides.turn_vector(v, side) == pytest.approx([axis[i] * dot + cross[i] * s for i in range(3)])


def test_finished_faces_and_the_warnings_about_them():
    mesh = height_field(slope, 4, 4, 5.0)
    assert cam_sides.finished([mesh], False) == {2, 3, 4, 5}  # its walls; the slope only with a ball
    assert cam_sides.finished([mesh], True) == {1, 2, 3, 4, 5}
    assert cam_sides.finished([mesh, cam_sides.flipped_mesh(mesh)], True) == {1, 2, 3, 4, 5, 6}
    said = ["Face1 Face6 at Z3: under an overhang, so not milled; this needs another setup from the side",
            "Face7, Face8: sloped or curved but under an overhang, so not milled; this needs another setup",
            "Face2 at Z1: under an overhang, so not milled; this needs another setup from the side", "another warning on Face2"]
    assert cam_sides.still_open(said, {2, 6, 8}) == [
        said[0].replace(" Face6", ""), said[1].replace(", Face8", ""), said[3]]
