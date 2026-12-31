"""simulate_dynamics with parts that collide with their real shape, against a real FreeCAD: a pin
that drops into a hole, a ball that rolls in a cup, and what the result says about the shapes."""

import math

import pytest

from test_assembly_freecad import has_solver

G = 9.80665
STEEL = 7850.0


@pytest.fixture
def solver(App, doc):
    if not has_solver(App):
        pytest.skip("this FreeCAD has no Assembly workbench")


def plate_and_pin(run, size=40.0, lift=5.0, offset=0.0):
    """A plate (its top at z 20) with a blind hole 10.5 mm wide and 12 mm deep, and a 10 mm pin 30 mm
    long above the hole, modelled with the tools a user would use. An assembly without a joint."""
    run("create_primitive", kind="box", length=size, width=size, height=20, position=[-size / 2, -size / 2, 0], label="Blank")
    run("create_primitive", kind="cylinder", radius=5.25, height=12, position=[0, 0, 8], label="Bore")
    run("boolean", operation="cut", base="Blank", tools=["Bore"], label="Plate")
    run("create_primitive", kind="cylinder", radius=5, height=30, position=[offset, 0, 20 + lift], label="Pin")
    run("create_assembly", label="Drop")
    return [run("add_part", source=name)["added"]["name"] for name in ("Plate", "Pin")]


def test_a_pin_drops_into_a_hole_and_stands_on_its_bottom(run, solver):
    plate, pin = plate_and_pin(run, offset=0.1)
    out = run("simulate_dynamics", density=STEEL, duration=0.5, steps=50, contacts=True, hold=[plate])
    moving, = out["moving"]
    x, y, z = moving["position_mm"]
    # on the bottom of the hole (z 8), and within the clearance of its axis (0.25 mm)
    assert z == pytest.approx(8 + 15, abs=0.02) and math.hypot(x, y) < 0.26
    # upright: whatever it turned, it turned about its own axis
    end, = out["end_placements"]
    assert end["rotation_angle_deg"] < 0.05 or abs(end["rotation_axis"][2]) > 0.9999
    assert out["at_rest_at_end"] is True
    weight = math.pi * 5 ** 2 * 30 * STEEL * 1e-9 * G
    contact, = out["contacts"]
    assert contact["between"] == [moving["part"], "Plate_1"] and contact["end_force_N"] == pytest.approx(weight, rel=2e-3)
    # it fell 5 mm to the plate's top and 12 mm more to the bottom of the hole
    assert contact["first_at_s"] == pytest.approx(math.sqrt(2 * 0.017 / G), abs=0.011)
    shapes = {s["part"]: s for s in out["contact_shapes"]}
    assert shapes["Plate_1"]["collides_as"] == "real shape" and "of its convex hull is empty" in shapes["Plate_1"]["why"]
    assert shapes["Plate_1"]["triangles"] > 50 and 0.5 < shapes["Plate_1"]["cell_mm"] < 2.0
    assert shapes[moving["part"]] == {"part": moving["part"], "collides_as": "convex hull", "why": "it is convex"}
    assert any("real shapes are felt through a grid" in note for note in out["notes"])
    assert out["restored"] is True

    # as convex hulls the hole is filled in: the pin stands on the plate
    out = run("simulate_dynamics", density=STEEL, duration=0.3, steps=30, contacts=True, hold=[plate],
              contact_shape="hull")
    assert out["moving"][0]["position_mm"] == pytest.approx([0.1, 0, 20 + 15], abs=0.02)
    assert {s["collides_as"] for s in out["contact_shapes"]} == {"convex hull"} and "notes" not in out


def test_a_part_that_starts_in_a_hole_collides_with_it(run, solver):
    """The hole is too small a share of this plate for 'auto' to take the plate's real shape on its
    own; the pin that starts in it makes it do so. As hulls the two overlap and pass through each
    other."""
    plate, pin = plate_and_pin(run, size=120.0, lift=-10.0)  # 2 mm above the bottom of the hole
    out = run("simulate_dynamics", density=STEEL, duration=0.3, steps=30, contacts=True, hold=[plate])
    assert out["moving"][0]["position_mm"] == pytest.approx([0, 0, 8 + 15], abs=0.02) and out["at_rest_at_end"] is True
    shapes = {s["part"]: s for s in out["contact_shapes"]}
    assert shapes["Plate_1"]["collides_as"] == "real shape"
    assert shapes["Plate_1"]["why"] == "its convex hull is in Pin_1 at the start, its real shape may not be"
    assert "not_colliding" not in out

    out = run("simulate_dynamics", density=STEEL, duration=0.3, steps=30, contacts=True, hold=[plate],
              contact_shape="hull")
    assert out["not_colliding"]["pairs"] == [["Plate_1", "Pin_1"]] and out["moving"][0]["position_mm"][2] < -100
    # a part can be named either way: the plate alone with its real shape, or kept a hull against 'auto'
    out = run("simulate_dynamics", density=STEEL, duration=0.3, steps=30, contacts=True, hold=[plate],
              contact_shape="hull", real_shapes=["Plate"])
    shapes = {s["part"]: s for s in out["contact_shapes"]}
    assert (shapes["Plate_1"]["collides_as"], shapes["Plate_1"]["why"]) == ("real shape", "named in real_shapes")
    assert (shapes["Pin_1"]["collides_as"], shapes["Pin_1"]["why"]) == ("convex hull", "contact_shape is 'hull'")
    assert out["moving"][0]["position_mm"] == pytest.approx([0, 0, 8 + 15], abs=0.02)
    out = run("simulate_dynamics", density=STEEL, duration=0.05, steps=5, contacts=True, hold=[plate], hull_shapes=["Plate"])
    shapes = {s["part"]: s for s in out["contact_shapes"]}
    assert (shapes["Plate_1"]["collides_as"], shapes["Plate_1"]["why"]) == ("convex hull", "named in hull_shapes")
    assert out["not_colliding"]["pairs"] == [["Plate_1", "Pin_1"]]
    res = run.raw("simulate_dynamics", density=STEEL, contacts=True, real_shapes=["Plate"], hull_shapes=["Plate_1"])
    assert res.is_error and "Plate_1 is in both real_shapes and hull_shapes" in res.text


def test_a_ball_rolls_in_a_cup_and_stays_in_it(run, solver, tmp_path):
    """A cup cut out of a block with a sphere (radius 25 about (0, 0, 30)); a 6 mm ball released on its
    wall rolls to and fro like a pendulum of length R - r, slowed by its own turning: the period is
    2 pi sqrt(1.4 (R - r) / g), a little longer for a swing this wide."""
    run("create_primitive", kind="box", length=60, width=60, height=30, position=[-30, -30, 0], label="Block")
    run("create_primitive", kind="sphere", radius=25, position=[0, 0, 30], label="Hollow")
    run("boolean", operation="cut", base="Block", tools=["Hollow"], label="Cup")
    start = math.radians(20.0)
    run("create_primitive", kind="sphere", radius=6, label="Ball",
        position=[19 * math.sin(start), 0, 30 - 19 * math.cos(start)])
    run("create_assembly", label="Bowl")
    cup, ball = [run("add_part", source=name)["added"]["name"] for name in ("Cup", "Ball")]
    table = str(tmp_path / "ball.csv")
    out = run("simulate_dynamics", density=STEEL, duration=1.0, steps=250, contacts=True, hold=[cup], friction=0.6,
              time_step=0.5, csv=table)
    shapes = {s["part"]: s for s in out["contact_shapes"]}
    assert shapes["Cup_1"]["collides_as"] == "real shape" and shapes["Ball_1"]["collides_as"] == "ball"
    with open(table) as fh:
        lines = fh.read().splitlines()
    names = [n.strip('"') for n in lines[0].split(",")]
    rows = [[float(v) for v in line.split(",")] for line in lines[1:]]
    t = [row[0] for row in rows]
    x, y, z = ([row[names.index("Ball_1_%s_mm" % axis)] for row in rows] for axis in "xyz")
    # it stays on the wall of the cup: 19 mm from the centre of the hollow. Sideways it wanders a little:
    # the triangles of the hollow are not the same on both sides of its path, and nothing holds it there
    reach = [math.sqrt(a * a + b * b + (c - 30) ** 2) for a, b, c in zip(x, y, z)]
    print("reach %.4f..%.4f mm, y within %.4f mm" % (min(reach), max(reach), max(abs(v) for v in y)))
    assert min(reach) > 19 - 0.05 and max(reach) < 19 + 0.02 and max(abs(v) for v in y) < 1.0
    passes = [t[k - 1] + (t[k] - t[k - 1]) * x[k - 1] / (x[k - 1] - x[k]) for k in range(1, len(x)) if x[k - 1] * x[k] < 0]
    assert len(passes) >= 5
    period = 2 * (passes[-1] - passes[0]) / (len(passes) - 1)
    ideal = 2 * math.pi * math.sqrt(1.4 * 0.019 / G) * (1 + start ** 2 / 16)
    print("period %.5f s, ideal %.5f s; x at the turns %s" % (period, ideal, [round(v, 3) for v in x if abs(v) > 6.0][:3]))
    assert period == pytest.approx(ideal, rel=0.02)
    # and it keeps swinging, no higher than it started: rolling takes no energy and gives none
    swing = 4 / 3.0 * math.pi * 6 ** 3 * STEEL * 1e-9 * G * 0.019 * (1 - math.cos(start))  # J, top to bottom
    assert 0.97 * x[0] < max(x[len(x) // 2:]) < 1.001 * x[0]
    assert abs(out["energy_J"]["total_change"]) < 0.02 * swing

    # as convex hulls the ball starts inside the cup's hull and falls through it
    out = run("simulate_dynamics", density=STEEL, duration=0.2, steps=20, contacts=True, hold=[cup], contact_shape="hull")
    assert out["not_colliding"]["pairs"] == [["Cup_1", "Ball_1"]] and out["moving"][0]["position_mm"][2] < -100


def test_the_surface_of_a_solid_as_triangles(App):
    import Part

    from openfillet.dynamics.concave import Solid, hollow, mesh_volume
    from openfillet.tools.dynamics_tools import MESH_TRIANGLES, solid_mesh, solid_outline

    plate = Part.makeBox(40, 40, 20).cut(Part.makeCylinder(5.25, 12, App.Vector(20, 20, 8)))
    outline = solid_outline(plate.Solids[0], mesh=True)
    mesh = outline["mesh"]
    assert "mesh" not in solid_outline(plate.Solids[0]) and len(outline["points"]) >= 8
    assert mesh["tolerance"] == pytest.approx(0.012, rel=1e-6) and 50 < len(mesh["triangles"]) <= MESH_TRIANGLES
    # closed, and the volume of the solid to within what the triangles leave of the round hole
    assert mesh_volume(mesh["points"], mesh["triangles"]) == pytest.approx(plate.Volume, rel=2e-3)
    share, dented = hollow(mesh["points"], mesh["triangles"])
    assert dented and share == pytest.approx(math.pi * 5.25 ** 2 * 12 / 32000.0, rel=0.03)
    solid = Solid(mesh["points"], mesh["triangles"], tolerance=mesh["tolerance"])
    assert solid.distance((20, 20, 12))[0] == pytest.approx(4.0, abs=0.02)  # in the hole, 4 mm above its floor
    assert solid.distance((20, 20, 4))[0] == pytest.approx(-4.0, abs=0.02)  # in the material under it
    assert solid.distance((23, 20, 14))[0] == pytest.approx(2.25, abs=0.07)  # 2.25 mm from the wall of the hole
    # a fine round shape is meshed more coarsely rather than with too many triangles; a ball needs none
    torus = solid_mesh(Part.makeTorus(30, 3).Solids[0])
    assert len(torus["triangles"]) <= MESH_TRIANGLES and torus["tolerance"] >= 0.066
    assert hollow(torus["points"], torus["triangles"])[0] > 0.5
    assert solid_outline(Part.makeSphere(8).Solids[0], mesh=True) == {"sphere": [[0.0, 0.0, 0.0], 8.0]}
    box = solid_outline(Part.makeBox(1, 2, 3).Solids[0], mesh=True)["mesh"]
    assert len(box["triangles"]) == 12 and hollow(box["points"], box["triangles"]) == (0.0, False)
