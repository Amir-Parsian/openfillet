"""Materials, mass and inertia against a real FreeCAD kernel (headless)."""

import math

import pytest

from openfillet.tools import materials as mat


def approx(x, rel=1e-3):
    return pytest.approx(x, rel=rel)


def box_inertia(m, a, b, c):
    """Inertia tensor (kg*mm^2) of an a x b x c box about its centre of mass."""
    return [[m * (b * b + c * c) / 12, 0, 0], [0, m * (a * a + c * c) / 12, 0], [0, 0, m * (a * a + b * b) / 12]]


def assert_tensor(got, expected, rel=1e-3):
    scale = max(abs(x) for row in expected for x in row)
    for i in range(3):
        for j in range(3):
            assert abs(got[i][j] - expected[i][j]) <= rel * scale, (i, j, got, expected)


def has_material_library():
    return mat.material_manager() is not None


def test_aluminium_block_mass_and_inertia(run, doc):
    run("create_primitive", kind="box", length=100, width=50, height=10, label="Block")
    out = run("set_material", objects=["Block"], material="aluminium 6061")
    assert out["material"] == "Aluminium 6061-T6" and out["density_kg_m3"] == 2700
    assert out["objects"][0]["mass_g"] == approx(135)
    if has_material_library():  # FreeCAD 1.0+: stored in FreeCAD's own material system
        assert out["objects"][0]["stored_in"] == "ShapeMaterial (Aluminum-6061-T6)"
        assert doc.getObject("Box").ShapeMaterial.Name == "Aluminum-6061-T6"
    else:  # FreeCAD 0.21: custom properties
        assert doc.getObject("Box").CopilotDensity == 2700
    m = run("mass_properties", objects=["Block"])
    assert m["mass_g"] == approx(135, rel=1e-6) and m["mass_kg"] == approx(0.135, rel=1e-6)
    assert m["volume_mm3"] == approx(50000) and m["volume_cm3"] == approx(50)
    assert m["density_source"] == "assigned" and m["material"] == "Aluminium 6061-T6"
    assert m["center_of_mass_mm"] == [approx(50), approx(25), approx(5)]
    assert_tensor(m["inertia_tensor_kg_mm2"], box_inertia(0.135, 100, 50, 10))
    assert m["principal_moments_kg_mm2"] == [approx(29.25), approx(113.625), approx(140.625)]
    assert m["radii_of_gyration_mm"][0] == approx(math.sqrt(29.25 / 0.135))
    meas = run("measure", a="Block")
    assert meas["mass_g"] == approx(135) and meas["material"] == "Aluminium 6061-T6"


def test_rotated_box_inertia(run, doc):
    run("create_primitive", kind="box", length=100, width=50, height=10, label="Bar",
        position=[10, 20, 30], rotation_axis=[0, 0, 1], rotation_angle=30)
    m = run("mass_properties", objects=["Bar"], density=1000)
    assert m["density_source"] == "override" and m["mass_kg"] == approx(0.05)
    th = math.radians(30)
    c, s = math.cos(th), math.sin(th)
    assert m["center_of_mass_mm"] == [approx(10 + 50 * c - 25 * s), approx(20 + 50 * s + 25 * c), approx(35)]
    local = box_inertia(0.05, 100, 50, 10)
    rot = [[c, -s, 0], [s, c, 0], [0, 0, 1]]
    expected = [[sum(rot[i][k] * local[k][k] * rot[j][k] for k in range(3)) for j in range(3)] for i in range(3)]
    assert_tensor(m["inertia_tensor_kg_mm2"], expected)
    assert m["inertia_tensor_kg_mm2"][0][1] < 0  # long axis at +30 deg: positive product, negative tensor entry
    assert m["principal_axes"][0] == [approx(c), approx(s), pytest.approx(0, abs=1e-6)]


def test_cylinder_mass_and_inertia(run, doc):
    run("create_primitive", kind="cylinder", radius=10, height=50, label="Shaft")
    run("set_material", objects=["Shaft"], material="S355")
    m = run("mass_properties", objects=["Shaft"])
    mass = 7850e-9 * math.pi * 100 * 50
    assert m["mass_kg"] == approx(mass) and m["density_kg_m3"] == 7850
    ixx = mass * (3 * 100 + 50 ** 2) / 12
    assert_tensor(m["inertia_tensor_kg_mm2"], [[ixx, 0, 0], [0, ixx, 0], [0, 0, mass * 100 / 2]])


def test_generic_override_is_reported_as_assumed(run, doc):
    run("create_primitive", kind="box", length=10, width=10, height=10)
    m = run("mass_properties", objects=["Box"], material="stainless steel")
    assert m["material"] == "Stainless steel 304" and m["density_source"] == "assumed"
    assert m["mass_g"] == approx(8.0) and "assumed" in m["notes"][0]
    m = run("mass_properties", objects=["Box"], material="PLA")
    assert m["mass_g"] == approx(1.24) and any("infill" in n for n in m["notes"])


def test_errors_tell_the_model_what_to_do(run, doc):
    run("create_primitive", kind="box", length=10, width=10, height=10)
    res = run.raw("set_material", objects=["Box"], material="alumnium 6016")
    assert res.is_error and "Closest matches" in res.text and "Aluminium 6061-T6" in res.text
    res = run.raw("mass_properties", objects=["Box"])
    assert res.is_error and "no material assigned to Box" in res.text and "set_material" in res.text
    run("create_sketch", body="none", geometry=[{"type": "circle", "center": [0, 0], "radius": 3}])
    res = run.raw("mass_properties", objects=["Sketch"], density=1000)
    assert res.is_error and "no solid" in res.text


def test_materials_survive_save_and_reopen(run, doc, App, tmp_path):
    run("create_primitive", kind="box", length=100, width=50, height=10, label="Al")
    run("create_primitive", kind="box", length=10, width=10, height=10, position=[200, 0, 0], label="Steel")
    run("create_primitive", kind="box", length=10, width=10, height=10, position=[300, 0, 0], label="Foam")
    run("set_material", objects=["Al"], material="6061-T6")
    run("set_material", objects=["Steel"], material="S235")
    run("set_material", objects=["Foam"], material="PU foam", density=40)
    before = run("mass_properties", objects=["Al", "Steel", "Foam"])
    path = str(tmp_path / "materials.FCStd")
    doc.saveCopy(path)
    reopened = App.openDocument(path)  # a separate document read back from the file
    App.setActiveDocument(reopened.Name)
    try:
        assert reopened.Name != doc.Name
        after = run("mass_properties", objects=["Al", "Steel", "Foam"])
        assert [o["material"] for o in after["objects"]] == ["Aluminium 6061-T6", "Structural steel S235", "PU foam"]
        assert [o["mass_g"] for o in after["objects"]] == [approx(135), approx(7.85), approx(0.04)]
        assert after["total"] == before["total"]
    finally:
        App.closeDocument(reopened.Name)
        App.setActiveDocument(doc.Name)


def test_several_objects_total_and_combined_center(run, doc):
    run("create_primitive", kind="box", length=10, width=10, height=10, label="A")
    run("create_primitive", kind="box", length=10, width=10, height=10, position=[90, 0, 0], label="B")
    run("set_material", objects=["A"], density=1000)
    run("set_material", objects=["B"], density=3000)
    out = run("mass_properties", objects=["A", "B"])
    total = out["total"]
    assert total["mass_g"] == approx(4) and total["volume_mm3"] == approx(2000)
    assert total["center_of_mass_mm"] == [approx((5 * 1 + 95 * 3) / 4), approx(5), approx(5)]
    # parallel axis: Izz = sum(own) + sum(m d^2) about the combined centre
    own = box_inertia(0.001, 10, 10, 10)[2][2] + box_inertia(0.003, 10, 10, 10)[2][2]
    assert total["inertia_tensor_kg_mm2"][2][2] == approx(own + 0.001 * 67.5 ** 2 + 0.003 * 22.5 ** 2)
    assert [o["mass_g"] for o in out["objects"]] == [approx(1), approx(3)]


def test_assembly_counts_each_link_instance(run, doc, App):
    V = App.Vector
    part = doc.addObject("App::Part", "Bracket")
    part.Placement = App.Placement(V(100, 0, 0), App.Rotation(V(0, 0, 1), 90))
    plate = doc.addObject("Part::Box", "Plate")
    plate.Length, plate.Width, plate.Height = 100, 50, 10
    part.addObject(plate)
    asm = doc.addObject("App::Part", "Assembly")
    one = doc.addObject("App::Link", "One")
    one.LinkedObject = part
    one.Placement = App.Placement(V(0, 0, 100), App.Rotation())
    row = doc.addObject("App::Link", "Row")
    row.LinkedObject = plate
    row.ElementCount = 3
    doc.recompute()
    for i, element in enumerate(row.ElementList):
        element.Placement = App.Placement(V(0, 0, 200 + 20 * i), App.Rotation())
    asm.addObject(one)
    asm.addObject(row)
    doc.recompute()

    out = run("set_material", objects=["Bracket"], material="6082")
    assert [o["object"] for o in out["objects"]] == ["Plate"]
    single = run("mass_properties", objects=["Bracket"])
    assert single["mass_g"] == approx(135) and single["center_of_mass_mm"] == [approx(75), approx(50), approx(5)]
    m = run("mass_properties", objects=["Assembly"])
    assert m["instances"] == 4 and m["mass_g"] == approx(4 * 135)
    assert m["center_of_mass_mm"] == [approx(50), approx(25), approx((105 + 205 + 225 + 245) / 4)]
    assert m["components"] == [{"object": "Plate", "label": "Plate", "material": "Aluminium 6082-T6",
                                "density_kg_m3": 2700, "density_source": "assigned", "instances": 4,
                                "mass_g_total": approx(540)}]
    # asking for a part of the assembly too does not count it twice
    both = run("mass_properties", objects=["Assembly", "One"])
    assert both["mass_g"] == approx(540) and "counted there" in both["notes"][0]


def test_hidden_children_are_not_counted(run, doc):
    run("create_primitive", kind="box", length=20, width=20, height=20)
    run("create_primitive", kind="cylinder", radius=5, height=20, position=[10, 10, 0])
    run("boolean", operation="cut", base="Box", tools=["Cylinder"], label="Holed")
    part = doc.addObject("App::Part", "Part")
    for name in ("Box", "Cylinder", "Cut"):
        part.addObject(doc.getObject(name))
    doc.recompute()
    run("set_material", objects=["Box"], material="POM")
    m = run("mass_properties", objects=["Part"])  # the cut inherits the box's material
    assert m["mass_g"] == approx(1.41e-3 * (8000 - math.pi * 25 * 20))
    assert m["material"] == "Acetal POM-C (copolymer)" and set(m["hidden_not_counted"]) == {"Box", "Cylinder"}


def test_partdesign_body_material(run, doc):
    body = run("create_body", label="Housing")["created"]["name"]
    sk = run("create_sketch", body=body, plane="XY",
             geometry=[{"type": "rectangle", "corner": [0, 0], "width": 40, "height": 20}])
    pad = run("extrude", profile=sk["created"], length=10)["created"]["name"]
    out = run("set_material", objects=[pad], material="ABS")
    assert out["objects"][0]["object"] == body and "Body" in out["objects"][0]["note"]
    m = run("mass_properties", objects=[body, pad])
    assert m["object"] == body and m["mass_g"] == approx(8 * 1.04)
    assert "already counted" in m["notes"][0]
    info = run("get_document_info")
    assert [o.get("material") for o in info["objects"] if o["name"] == body] == ["ABS"]


def test_set_material_is_one_undo_step(run, doc):
    run("create_primitive", kind="box", length=10, width=10, height=10)
    run("set_material", objects=["Box"], material="brass")
    assert mat.object_material(doc.getObject("Box")).name == "Brass C36000 (free-cutting)"
    run("undo")
    assert mat.object_material(doc.getObject("Box")) is None
    run("set_material", objects=["Box"], material="PEEK")
    out = run("set_material", objects=["Box"], material="none")
    assert out["cleared"][0]["removed"] is True and mat.object_material(doc.getObject("Box")) is None


def test_context_shows_materials(run, doc, ctx):
    from openfillet.agent.context import document_context

    run("create_primitive", kind="box", length=100, width=50, height=10, label="Block")
    run("set_material", objects=["Block"], material="aluminium")
    assert 'size 100 x 50 x 10 mm ["Aluminium 6061-T6"]' in document_context(ctx)


@pytest.mark.skipif(not has_material_library(), reason="FreeCAD 1.0+ material library")
def test_freecad_library_materials(run, doc):
    lib = mat.load_library()
    by_uuid = {lm.uuid: lm for lm in lib}
    for m in mat.MATERIALS:  # the table's FreeCAD counterparts really are the same material
        if m.freecad_uuid in by_uuid:
            assert by_uuid[m.freecad_uuid].density == approx(m.density, rel=1e-3), m.name
    run("create_primitive", kind="box", length=10, width=10, height=10)
    out = run("set_material", objects=["Box"], material="1C22")  # only in FreeCAD's library (Steel-1C22)
    assert out["source"] == "FreeCAD library" and out["objects"][0]["stored_in"].startswith("ShapeMaterial")
    m = run("mass_properties", objects=["Box"])
    assert m["material"] == out["material"] and m["mass_g"] == approx(out["density_kg_m3"] * 1e-6 * 1000)
    # list_materials: FreeCAD's material by its density only, the library's own with its sheet
    sheet = run("list_materials", material="1C22")
    assert sheet["material"] == out["material"] and sheet["source"] == "FreeCAD library" and "note" in sheet
    assert sheet["density_kg_m3"] == approx(out["density_kg_m3"]) and "youngs_modulus_gpa" not in sheet
    own = run("list_materials", material="PA6")  # a name both have: the library's
    assert own["material"] == "Nylon PA6" and own["sources"] and own["youngs_modulus_gpa"] > 0
