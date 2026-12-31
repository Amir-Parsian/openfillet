"""Hands-on mode: the model as rigid bodies for the page's physics (openfillet/dynamics/handson.py), the
route that serves it, and the page that loads it. No FreeCAD: parts are described as the FreeCAD side
describes them. The engine in the page has its own tests (tests/js/physics.test.js, run by
tests/test_web_viewer.py), and tests/freecad/test_handson_freecad.py reads real documents."""

import json
import os

import pytest

from openfillet.dynamics import handson
from openfillet.tools import ToolError

from test_dynamics import box_inertia, box_points
from test_web import new_project, web  # noqa: F401  (the fixture)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "openfillet", "web", "static")


def part(name, size, centre, mass=None, **more):
    """A box-shaped part as the FreeCAD side describes it (mm, kg, kg mm^2)."""
    out = {"name": name, "label": name, "static": False, "mass": mass, "cog": list(centre),
           "inertia": box_inertia(mass, *size) if mass else None,
           "shapes": [{"points": box_points(size[0], size[1], size[2], centre)}]}
    out.update(more)
    return out


def joint(name, kind, a, b, point=(0, 0, 0), axis=(0, 0, 1), **more):
    out = {"name": name, "label": name, "type": kind, "a": a, "b": b, "point": point and list(point),
           "axis": axis and list(axis), "limits": {}, "active": True}
    out.update(more)
    return out


def names(result):
    return [b["name"] for b in result["bodies"]]


def test_a_handle_on_a_grounded_base():
    model = {"parts": [part("Base", (100, 60, 20), (0, 0, 10), mass=0.9, static=True),
                       part("Handle", (80, 10, 10), (40, 0, 35), mass=0.05, objects=["Handle", "Grip"])],
             "joints": [joint("Joint", "Revolute", "Base", "Handle", point=(0, 0, 35), axis=(0, 1, 0), label="Hinge",
                              angle=0.0, limits={"min_angle": -30.0, "max_angle": 0.0})]}
    r = handson.build(model)
    assert r["version"] == handson.VERSION and r["gravity"] == [0.0, 0.0, -9.80665] and r["floor"] == 0.0
    base, handle = r["bodies"]
    assert (base["name"], base["held"], base["mass"], base["objects"]) == ("Base", True, 0.9, ["Base"])
    assert (handle["held"], handle["mass"], handle["cog"], handle["objects"]) == (False, 0.05, [40.0, 0.0, 35.0], ["Handle", "Grip"])
    assert handle["inertia"][0][0] == pytest.approx(0.05 * (10 ** 2 + 10 ** 2) / 12)
    # the outline the page collides with: the box's corners, its faces as planes, and its edges
    shape, = handle["shapes"]
    assert len(shape["points"]) == 8 and len(shape["planes"]) == 6 and len(shape["edges"]) == 12
    assert sorted(shape["floor"]) == list(range(8))
    for nx, ny, nz, d in shape["planes"]:
        assert all(nx * p[0] + ny * p[1] + nz * p[2] <= d + 1e-6 for p in shape["points"])
    assert r["joints"] == [{"name": "Joint", "label": "Hinge", "kind": "revolute", "a": 0, "b": 1, "point": [0.0, 0.0, 35.0],
                            "axis": [0.0, 1.0, 0.0], "angle": 0.0, "min_angle": -30.0, "max_angle": 0.0}]
    assert r["notes"] == []
    json.dumps(r)  # plain data


def test_what_moves_as_one_body():
    model = {"parts": [part("Plate", (100, 100, 10), (0, 0, 5), mass=0.8),
                       part("Bracket", (20, 20, 40), (0, 0, 30), mass=0.1),  # fixed to the plate
                       part("Arm", (60, 10, 10), (40, 0, 55), mass=0.05),  # on a hinge
                       part("Screw", (4, 4, 30), (30, 30, 10), mass=0.004),  # in its hole in the plate: no joint
                       part("Washer", (8, 8, 1), (30, 30, 24.5), mass=0.001),  # on the screw
                       part("Nut", (10, 10, 5), (200, 0, 2.5), mass=0.002)],  # lies next to it
             "joints": [joint("J1", "Fixed", "Plate", "Bracket"),
                        joint("J2", "Revolute", "Bracket", "Arm", point=(10, 0, 55), axis=(0, 1, 0)),
                        joint("J3", "Revolute", "Plate", "Nut", active=False)]}
    r = handson.build(model)
    assert names(r) == ["Plate", "Arm", "Nut"]
    plate = r["bodies"][0]
    assert plate["parts"] == ["Plate", "Bracket", "Screw", "Washer"] and plate["label"] == "Plate"
    assert plate["objects"] == ["Plate", "Bracket", "Screw", "Washer"] and len(plate["shapes"]) == 4
    assert plate["mass"] == pytest.approx(0.905)
    # the centre of gravity and the inertia of the whole: the bracket sits 25 mm above the plate's
    z = (0.8 * 5 + 0.1 * 30 + 0.004 * 10 + 0.001 * 24.5) / 0.905
    assert plate["cog"][2] == pytest.approx(z, abs=1e-4)
    assert plate["inertia"][0][0] > 0.8 * (100 ** 2 + 10 ** 2) / 12 + 0.1 * (20 ** 2 + 40 ** 2) / 12
    assert [(j["a"], j["b"]) for j in r["joints"]] == [(0, 1)]  # the hinge is between the bodies now
    assert any("sit inside another part's outline" in n for n in r["notes"])
    assert not any(b["held"] for b in r["bodies"])


def test_a_loose_part_between_two_bodies_joins_one_of_them_only():
    # a pin through the eyes of two hinged links: fixing it to both would lock the hinge
    model = {"parts": [part("Link1", (60, 10, 10), (0, 0, 5), mass=0.05), part("Link2", (60, 10, 10), (50, 0, 15), mass=0.05),
                       part("Pin", (4, 4, 30), (25, 0, 10), mass=0.003)],
             "joints": [joint("J", "Revolute", "Link1", "Link2", point=(25, 0, 10))]}
    r = handson.build(model)
    assert names(r) == ["Link1", "Link2"] and len(r["joints"]) == 1
    assert sorted(len(b["parts"]) for b in r["bodies"]) == [1, 2]


def test_parts_without_a_weight_and_joints_that_are_not_followed():
    model = {"parts": [part("Base", (50, 50, 10), (0, 0, 5), mass=0.2, static=True),
                       part("Gear1", (20, 20, 5), (0, 0, 20), mass=0.01, density_assumed=True),
                       part("Gear2", (20, 20, 5), (30, 0, 20), mass=0.01, density_assumed=True),
                       part("Cover", (50, 50, 2), (0, 0, 60), mass=0.02),
                       part("Sketch", (10, 10, 10), (100, 100, 5))],  # nothing to weigh
             "joints": [joint("J1", "Revolute", "Base", "Gear1", point=(0, 0, 20)),
                        joint("J2", "Revolute", "Base", "Gear2", point=(30, 0, 20)),
                        joint("J3", "Gears", "Gear1", "Gear2", label="Gear pair", point=None, axis=None),
                        joint("J4", "Distance", "Base", "Cover", label="Gap"),
                        joint("J5", "Parallel", "Gear1", "Gear2", label="Level")],
             "without_solid": ["Wire"], "left_out": ["Scan"]}
    r = handson.build(model, default_density=2700.0)
    assert names(r) == ["Base", "Gear1", "Gear2", "Sketch"]  # the cover is fixed to the base
    assert r["bodies"][0]["parts"] == ["Base", "Cover"] and r["bodies"][0]["held"]
    sketch = r["bodies"][3]
    assert sketch["mass"] is None and sketch["inertia"] is None and sketch["cog"] == [100.0, 100.0, 5.0]
    assert [j["name"] for j in r["joints"]] == ["J1", "J2"]
    notes = " ".join(r["notes"])
    assert "weighed at 2.7 g/cm³: Gear1, Gear2" in notes and r["default_density"] == 2700.0
    assert "Cannot be weighed, so it stays where it is: Sketch." in notes
    assert "Fixed to its partner" in notes and "Cover (Gap)" in notes
    assert "Not followed (distance, parallel, perpendicular and angle joints): Level." in notes
    assert "Gear pair" in notes and "turn or slide on their own joints" in notes
    assert "Not a solid, so it stays where it is and nothing touches it: Wire, Scan." in notes


def test_the_floor_is_the_lowest_point_and_round_parts_keep_their_shape():
    wheel = {"name": "Wheel", "label": "Wheel", "static": False, "mass": 0.3, "cog": [0, 0, 15],
             "inertia": [[50.0, 0, 0], [0, 90.0, 0], [0, 0, 50.0]],
             "shapes": [{"points": [(15 * c, y, 15 + 15 * s) for y in (0, 10)
                                    for c, s in ((1, 0), (0.7071, 0.7071), (0, 1), (-0.7071, 0.7071), (-1, 0),
                                                 (-0.7071, -0.7071), (0, -1), (0.7071, -0.7071))],
                         "rims": [([0, 0, 15], [0, 1, 0], 15.0), ([0, 10, 15], [0, 1, 0], 15.0)]}]}
    ball = {"name": "Ball", "label": "Ball", "static": False, "mass": 0.01, "cog": [50, 0, -4],
            "inertia": [[0.4, 0, 0], [0, 0.4, 0], [0, 0, 0.4]], "shapes": [{"sphere": [[50, 0, -4], 8.0]}]}
    r = handson.build({"parts": [wheel, ball], "joints": []})
    assert r["floor"] == -12.0  # under the ball
    kinds = [sorted(s)[0] for s in r["bodies"][0]["shapes"]]
    assert kinds.count("rim") == 2 and kinds.count("edges") == 1  # the wheel rolls on its two rims
    hull = next(s for s in r["bodies"][0]["shapes"] if "points" in s)
    assert hull["floor"] == []  # its corners are on the rims: the rims touch the floor for them
    assert r["bodies"][1]["shapes"] == [{"sphere": [[50.0, 0.0, -4.0], 8.0]}]


def test_a_joint_outside_its_limits_starts_from_where_it_is():
    model = {"parts": [part("Rail", (200, 20, 10), (0, 0, 5), mass=0.5, static=True),
                       part("Carriage", (30, 30, 20), (70, 0, 20), mass=0.1)],
             "joints": [joint("J", "Slider", "Rail", "Carriage", point=(70, 0, 20), axis=(1, 0, 0), label="Travel",
                              length=70.0, limits={"min_length": -50.0, "max_length": 50.0})]}
    r = handson.build(model)
    j, = r["joints"]
    assert (j["kind"], j["length"], j["min_length"], j["max_length"]) == ("slider", 70.0, -50.0, 70.0)
    assert "Travel starts outside its limits" in " ".join(r["notes"])
    # a cylindrical joint has both an angle and a travel; a ball joint neither
    model["joints"] = [joint("C", "Cylindrical", "Rail", "Carriage", angle=10.0, length=5.0, limits={"max_angle": 90.0}),
                       joint("B", "Ball", "Rail", "Carriage")]
    c, b = handson.build(model)["joints"]
    assert (c["angle"], c["min_angle"], c["max_angle"], c["length"], c["min_length"]) == (10.0, None, 90.0, 5.0, None)
    assert b["kind"] == "ball" and "angle" not in b and "length" not in b


def test_an_empty_model_and_a_single_part():
    assert handson.build({})["bodies"] == [] and handson.build({"parts": []})["floor"] == 0.0
    r = handson.build({"parts": [part("Block", (40, 30, 10), (20, 15, 5), mass=0.1)]})
    assert names(r) == ["Block"] and r["joints"] == [] and r["notes"] == [] and r["floor"] == 0.0


# ----------------------------------------------------------------------
# the route and the page
# ----------------------------------------------------------------------

def test_physics_route(web):  # noqa: F811
    c = web.client
    pid = new_project(c)
    url = "/api/projects/%s/physics" % pid
    status, data = c.json("GET", url)  # an engine that cannot describe the model
    assert status == 501 and "hands-on" in data["error"]
    seen = []

    def physics(ctx):
        seen.append(ctx)
        return handson.build({"parts": [part("Block", (40, 30, 10), (20, 15, 5), mass=0.1)]})

    web.backend.physics = physics
    status, data = c.json("GET", url)
    assert status == 200 and [b["name"] for b in data["bodies"]] == ["Block"] and data["floor"] == 0.0
    assert seen and seen[0] is not None  # with the project's document
    web.backend.physics = lambda ctx: (_ for _ in ()).throw(ToolError("the model is being rebuilt"))
    assert c.json("GET", url) == (409, {"error": "the model is being rebuilt"})
    assert c.json("GET", "/api/projects/nope/physics")[0] == 404
    assert c.json("POST", url, {})[0] in (404, 405)  # reading only: it changes nothing


def test_the_page_loads_hands_on_mode():
    with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as fh:
        page = fh.read()
    # the engine before the mode, both after the viewer and before the app
    assert (page.index("/static/viewer.js") < page.index("/static/physics.js") < page.index("/static/handson.js")
            < page.index("/static/app.js"))
    assert 'id="handson-btn"' in page and 'id="viewer-hint"' in page
    for name, exported in (("physics.js", "CopilotPhysics"), ("handson.js", "CopilotHandsOn")):
        with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
            assert exported in fh.read()
    with open(os.path.join(STATIC, "app.js"), encoding="utf-8") as fh:
        app = fh.read()
    assert '"/physics"' in app and "CopilotHandsOn" in app
