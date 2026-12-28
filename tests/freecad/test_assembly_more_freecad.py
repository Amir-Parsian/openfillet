"""assembly_properties, edit_part, pattern_part and check_interference holes against a real FreeCAD."""

import math

import pytest
from pytest import approx

from test_assembly_freecad import feature, has_solver


@pytest.fixture
def solver(App, doc):
    if not has_solver(App):
        pytest.skip("this FreeCAD has no Assembly workbench")


def test_mass_centre_and_inertia_of_two_blocks(App, run, doc):
    import Part

    feature(doc, "Block", Part.makeBox(10, 20, 30))
    feature(doc, "Plate", Part.makeBox(100, 10, 10))
    run("set_material", objects=["Block"], density=7850)
    run("create_assembly")
    run("add_part", source="Block")
    run("add_part", source="Block", position=[100, 0, 0], label="Block B")
    run("add_part", source="Plate", position=[0, 0, 40])
    out = run("assembly_properties")
    assert out["not_included"] == ["Plate_1"]
    m = 10 * 20 * 30 * 7850e-9
    assert out["mass_kg"] == approx(2 * m, rel=1e-6)
    assert out["center_of_gravity"] == approx([55, 10, 15], abs=1e-6)
    tensor = out["inertia_kg_mm2"]["tensor"]
    own_zz = m * (10 ** 2 + 20 ** 2) / 12
    assert tensor[2][2] == approx(2 * (own_zz + m * 50 ** 2), rel=1e-4)
    assert tensor[0][1] == approx(0, abs=1e-6)
    assert out["inertia_kg_mm2"]["principal_moments"][0] == approx(2 * m * (20 ** 2 + 30 ** 2) / 12, rel=1e-4)
    with_plate = run("assembly_properties", density=2700, axis=[0, 0, 1], point=[0, 0, 0])
    m_plate = 100 * 10 * 10 * 2700e-9
    assert with_plate["mass_kg"] == approx(2 * m + m_plate, rel=1e-6) and "not_included" not in with_plate
    zz = with_plate["inertia_kg_mm2"]["about_axis"]["moment"]
    assert zz == approx(with_plate["inertia_kg_mm2"]["about_point"]["tensor"][2][2], rel=1e-6)


def test_freedom_of_each_part(App, run, doc, solver):
    import Part

    feature(doc, "Base", Part.makeBox(50, 50, 10))
    feature(doc, "Pin", Part.makeCylinder(3, 20))
    run("create_assembly")
    run("set_material", objects=["Base", "Pin"], density=7850)
    base = run("add_part", source="Base")["added"]["name"]
    pin = run("add_part", source="Pin", position=[25, 25, 10])["added"]["name"]
    loose = run("add_part", source="Pin", position=[100, 0, 0])["added"]["name"]
    run("add_joint", type="revolute", a=base + ":Face6", b=pin + ":Face2")
    states = {p["part"]: p for p in run("assembly_properties")["freedom"]}
    assert states[base]["state"] == "grounded" and states[pin]["state"] == "held"
    assert states[pin]["dof_estimate"] == 1 and states[loose]["state"] == "free"


def test_pattern_part_linear_and_circular_follow_the_original(App, run, doc, solver):
    import Part

    feature(doc, "Plate", Part.makeBox(100, 100, 5))
    feature(doc, "Bolt", Part.makeCylinder(2, 10))
    run("create_assembly")
    plate = run("add_part", source="Plate")["added"]["name"]
    bolt = run("add_part", source="Bolt", position=[10, 10, 5], grounded=True)["added"]["name"]
    assert plate
    row = run("pattern_part", part=bolt, count=4, spacing=20)
    assert row["instances"] == 4 and row["positions"] == [approx([30, 10, 5]), approx([50, 10, 5]),
                                                          approx([70, 10, 5])]
    ring = run("pattern_part", part=bolt, count=4, axis=[0, 0, 1], center=[50, 50, 0])
    assert ring["positions"][0] == approx([90, 10, 5], abs=1e-6)  # 90 degrees about (50, 50)
    assert ring["positions"][1] == approx([90, 90, 5], abs=1e-6)
    assert ring["kind"] == "circular" and ring["angles"] == [90, 180, 270]
    bom = run("bill_of_materials")
    assert {r["label"]: r["quantity"] for r in bom["rows"]}["Bolt"] == 7  # the original and 3 + 3 copies
    # moving the original takes the copies with it
    run("edit_part", part=bolt, position=[10, 10, 50])
    asm = doc.getObject(row["assembly"])
    from openfillet.tools import assembly_api

    moved = doc.getObject(row["copies"][0])
    assert assembly_api.global_placement_of(asm, moved).Base.z == approx(50, abs=1e-6)


def test_edit_part_remove_replace_ground_and_rename(App, run, doc, solver):
    import Part

    feature(doc, "Base", Part.makeBox(50, 50, 10))
    feature(doc, "Short", Part.makeCylinder(3, 10))
    feature(doc, "Long", Part.makeCylinder(3, 30))
    feature(doc, "Ball", Part.makeSphere(5))
    run("create_assembly")
    base = run("add_part", source="Base")["added"]["name"]
    pin = run("add_part", source="Short", position=[25, 25, 10])["added"]["name"]
    run("add_joint", type="revolute", a=base + ":Face6", b=pin + ":Face2")
    out = run("edit_part", part=pin, source="Long", label="Long pin")
    assert out["replaced"] == {"was": "Short", "now": "Long"} and "joints_suppressed" not in out
    assert doc.getObject(pin).Label == "Long pin" and set(out["changed"]) == {"source", "label"}
    ball = run("edit_part", part=pin, source="Ball")
    assert ball["joints_suppressed"]  # a sphere has one face: Face2 is gone
    free = run("edit_part", part=base, grounded=False)
    assert "ungrounded" in free["changed"]
    gone = run("edit_part", part=pin, remove=True)
    assert gone["removed"] == pin and len(gone["joints_removed"]) == 1 and doc.getObject(pin) is None
    raw = run.raw("edit_part", part=base)
    assert raw.is_error and "nothing to change" in raw.text


def test_holes_that_do_not_line_up(App, run, doc):
    import Part

    plate = Part.makeBox(60, 30, 5)
    for x in (15, 45):
        plate = plate.cut(Part.makeCylinder(3.3, 5, App.Vector(x, 15, 0)))
    bracket = Part.makeBox(60, 30, 5, App.Vector(0, 0, 5))
    bracket = bracket.cut(Part.makeCylinder(3.3, 5, App.Vector(15, 15, 5)))
    bracket = bracket.cut(Part.makeCylinder(3.3, 5, App.Vector(45.8, 15, 5)))  # 0.8 mm off
    feature(doc, "Plate", plate)
    feature(doc, "Bracket", bracket)
    run("create_assembly")
    run("add_part", source="Plate")
    run("add_part", source="Bracket")
    out = run("check_interference", holes=True)
    assert out["holes_found"] == 4 and out["misaligned"] == 1 and not out["ok"]
    bad = out["hole_pairs"][0]
    assert bad["status"] == "offset" and bad["axis_offset"] == approx(0.8, abs=1e-6)
    assert bad["passage"] == approx(5.8, abs=1e-6) and math.isclose(bad["at"][0], 45, abs_tol=1)
    assert out["hole_pairs"][1]["status"] == "aligned"
    assert "hole_pairs" not in run("check_interference")
