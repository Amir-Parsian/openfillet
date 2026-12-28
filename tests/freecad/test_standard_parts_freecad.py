"""Standard parts and fasten with real FreeCAD geometry."""

import json
import math

import pytest

PI = math.pi


def approx(x, rel=1e-3, abs=None):
    return pytest.approx(x, rel=rel, abs=abs)


def _obj(doc, out):
    return doc.getObject(out["created"]["name"])


def _bbox(obj):
    bb = obj.Shape.optimalBoundingBox()  # tight: BoundBox is loose around curved intersections
    return [bb.XLength, bb.YLength, bb.ZLength], (bb.ZMin, bb.ZMax)


def _hex_area(s):
    return math.sqrt(3) / 2 * s * s


def _cyl_radii(shape):
    return sorted({round(f.Surface.Radius, 4) for f in shape.Faces if type(f.Surface).__name__ == "Cylinder"})


# --------------------------------------------------------------------------------------------
# add_standard_part
# --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("size,length,dk,k,s,t", [("M3", 10, 5.5, 3.0, 2.5, 1.3), ("M5", 20, 8.5, 5.0, 4.0, 2.5),
                                                  ("M12", 50, 18.0, 12.0, 10.0, 6.0)])
def test_socket_head_cap_screw(run, doc, size, length, dk, k, s, t):
    out = run("add_standard_part", type="socket_head_cap_screw", size=size, length=length, position=[0, 0, 0])
    obj = _obj(doc, out)
    d = float(size[1:])
    assert obj.Label == "ISO 4762 %sx%d" % (size, length) and obj.Designation == obj.Label
    assert out["part"]["head"]["diameter"] == dk and out["material"].startswith("Structural steel")
    assert out["axis"] == [0, 0, -1]  # shank down, head up
    size3, (zmin, zmax) = _bbox(obj)
    assert size3 == [approx(dk), approx(dk), approx(length + k)]
    assert (zmin, zmax) == (approx(-length), approx(k))
    # volume: head cylinder and shank, less the hex socket, the head's edge chamfer and the tip chamfer
    pitch = {"M3": 0.5, "M5": 0.8, "M12": 1.75}[size]
    c, tip = min(0.1 * k, 0.5), min(0.6 * pitch, d / 4)
    head = PI * (dk / 2) ** 2 * k - PI * c * c * (dk - c) / 2  # approx: a chamfer ring of section c^2/2
    shank = PI * (d / 2) ** 2 * length - PI * tip * tip * (d - tip) / 2 - PI * tip ** 3 / 3
    socket = _hex_area(s) * t
    assert obj.Shape.Volume == approx(head + shank - socket, rel=0.01)
    assert obj.Shape.isValid() and len(obj.Shape.Solids) == 1
    data = json.loads(obj.CopilotStandardPart)
    assert data["standard"] == "ISO 4762" and data["thread"] == "%s-6g" % size


def test_other_screws(run, doc):
    hexs = _obj(doc, run("add_standard_part", type="hex_head_screw", size="M10", length=40, axis=[0, 0, 1]))
    size3, (zmin, zmax) = _bbox(hexs)
    e = 16 / math.cos(math.radians(30))
    assert size3 == [approx(16), approx(e, rel=2e-3), approx(46.4)] and zmin == approx(-6.4)
    assert hexs.Shape.isValid()
    csk = _obj(doc, run("add_standard_part", type="countersunk_screw", size="M6", length=20))
    size3, (zmin, zmax) = _bbox(csk)
    assert size3 == [approx(13.44), approx(13.44), approx(20)] and zmax == approx(0)  # length includes the head
    button = _obj(doc, run("add_standard_part", type="button_head_screw", size="M5", length=10))
    size3, (zmin, zmax) = _bbox(button)
    # the dome is k = 2.75 high; the socket takes its apex, so the top is the socket's rim
    assert size3[:2] == [approx(9.5), approx(9.5)] and 2.4 < zmax < 2.75 and zmin == approx(-10)
    bolt = run("add_standard_part", type="hex_head_bolt", size="M12", length=60)
    assert bolt["part"]["thread_length"] == 30 and bolt["created"]["label"] == "ISO 4014 M12x60"
    bad = run.raw("add_standard_part", type="socket_head_cap_screw", size="M5", length=22)
    assert bad.is_error and "20, 25" in bad.text


def test_nut_washer_pin_bearing_profile(run, doc):
    nut = _obj(doc, run("add_standard_part", type="hex_nut", size="M8"))
    size3, _ = _bbox(nut)
    assert size3[0] == approx(13) and size3[2] == approx(6.8)
    assert _cyl_radii(nut.Shape) == [4.0]
    washer = _obj(doc, run("add_standard_part", type="washer", size="M6"))
    assert washer.Shape.Volume == approx(PI / 4 * (12 ** 2 - 6.4 ** 2) * 1.6)
    chamfered = _obj(doc, run("add_standard_part", type="chamfered_washer", size="M10"))
    assert chamfered.Shape.Volume < PI / 4 * (20 ** 2 - 10.5 ** 2) * 2.0
    pin = _obj(doc, run("add_standard_part", type="dowel_pin", size="6", length=20))
    size3, (zmin, zmax) = _bbox(pin)
    assert size3 == [approx(6), approx(6), approx(20)] and zmin == approx(-20)
    bearing = run("add_standard_part", type="ball_bearing", size="6204-2RS", position=[0, 0, 5])
    b = _obj(doc, bearing)
    size3, (zmin, zmax) = _bbox(b)
    assert size3 == [approx(47), approx(47), approx(14)] and (zmin, zmax) == (approx(5), approx(19))
    assert 10.0 in _cyl_radii(b.Shape) and 23.5 in _cyl_radii(b.Shape)
    assert b.Label == "6204-2RS"
    profile = run("add_standard_part", type="tslot_profile", size="20x20", length=100, axis=[1, 0, 0])
    p = _obj(doc, profile)
    size3, _ = _bbox(p)
    assert size3 == [approx(100), approx(20), approx(20)]
    assert 0.5 < p.Shape.Volume * 2.7e-6 / 0.1 < 0.62  # kg per metre of 6061
    assert profile["material"].startswith("Aluminium")


def test_gear_pair_meshes_without_interference(run, doc):
    g1 = run("add_standard_part", type="spur_gear", module=2, teeth=20, face_width=10, bore=8, label="Pinion")
    gear1 = _obj(doc, g1)
    size3, _ = _bbox(gear1)
    assert size3[2] == approx(10) and size3[0] == approx(44, rel=2e-3)
    assert gear1.Shape.isValid() and len(gear1.Shape.Faces) > 4 * 20
    g2 = run("add_standard_part", type="spur_gear", module=2, teeth=31, face_width=10, hub_diameter=30, hub_length=8,
             bore=10, mesh_with="Pinion", mesh_angle=30)
    assert g2["mesh"]["center_distance"] == approx(51)
    gear2 = _obj(doc, g2)
    c = gear2.Placement.Base
    assert (c.x, c.y) == (approx(51 * math.cos(PI / 6)), approx(51 * math.sin(PI / 6)))
    check = run("check_interference", objects=[gear1.Name, gear2.Name])
    assert check["interferences"] == 0, check
    # half a tooth out of phase they would collide
    import FreeCAD

    turned = gear2.Shape.copy()
    turned.rotate(c, FreeCAD.Vector(0, 0, 1), 180.0 / 31)
    assert gear1.Shape.common(turned).Volume > 1.0
    # a rack meshing with the pinion
    rack = run("add_standard_part", type="rack", module=2, teeth=12, face_width=10, mesh_with="Pinion", mesh_angle=-90)
    check = run("check_interference", objects=[gear1.Name, rack["created"]["name"]])
    assert check["interferences"] == 0, check
    assert rack["mesh"]["pitch_line_distance"] == approx(20)


def test_part_in_an_assembly_and_bom(run, doc):
    run("create_assembly", label="Gearbox")
    plate = run("create_primitive", kind="box", length=60, width=40, height=5, label="Plate")["created"]["name"]
    run("add_part", source=plate)
    for x in (10, 50):
        out = run("add_standard_part", type="ball_bearing", size="608", position=[x, 20, 5], assembly="Gearbox")
        assert out["assembly"] and out["created"]["type"] == "App::Link"
    bom = run("bill_of_materials")
    rows = {row["label"]: row for row in bom["rows"]}
    assert rows["608"]["quantity"] == 2 and rows["608"]["designation"] == "608"
    assert rows["608"]["material"].startswith("Structural steel")


# --------------------------------------------------------------------------------------------
# fasten
# --------------------------------------------------------------------------------------------

def _plate(run, workflow, height=12):
    if workflow == "PartDesign":
        obj = run("create_body", label="Plate")["created"]["name"]
        sk = run("create_sketch", body=obj, plane="XY",
                 geometry=[{"type": "rectangle", "corner": [0, 0], "width": 60, "height": 40}])
        run("extrude", profile=sk["created"], length=height)
    else:
        obj = run("create_primitive", kind="box", length=60, width=40, height=height, label="Plate")["created"]["name"]
    top = run("get_topology", object=obj, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    return obj, top


CORNERS = [[8, 8, 12], [52, 8, 12], [8, 32, 12], [52, 32, 12]]


@pytest.mark.parametrize("workflow", ["PartDesign", "Part"])
def test_fasten_counterbored_holes(run, doc, workflow):
    obj, top = _plate(run, workflow)
    hole = run("hole", object=obj, face=top, positions=CORNERS, size="M5", head="counterbore", through_all=True)
    result = hole["created"]["name"]
    out = run("fasten", object=result if workflow == "Part" else obj)
    assert out["fastened"] == 4 and out["parts"] == [{"designation": "ISO 4762 M5x16", "quantity": 4}]
    row = out["holes"][0]
    assert row["seat_depth"] == approx(5.4) and row["grip"] == approx(6.6) and row["engagement"] == approx(7.5)
    check = out["interference_check"]
    assert check["ok"] and check["interferences"] == 0 and check["contacts"] >= 4, check
    # each head bears on its counterbore floor, 5.4 mm below the top
    for name in out["created"]:
        import Part

        shape = Part.getShape(doc.getObject(name))
        assert shape.BoundBox.ZMax == approx(12 - 5.4 + 5.0)
        assert shape.BoundBox.ZMin == approx(12 - 5.4 - 16)
        assert shape.common(doc.getObject(result if workflow == "Part" else obj).Shape).Volume < 1e-6
    # check_interference over the whole model agrees
    every = run("check_interference")
    assert every["interferences"] == 0, every
    # and the sources are shared: one hidden screw, four links
    assert len(out["sources"]) == 1 and not doc.getObject(out["sources"][0]).Visibility
    # fastening again adds nothing twice
    res = run.raw("fasten", object=result if workflow == "Part" else obj)
    assert res.is_error and "already has ISO 4762 M5x16" in res.text


def test_fasten_countersunk_with_nut_and_washer(run, doc):
    obj, top = _plate(run, "Part", height=8)
    pts = [[10, 10, 8], [50, 30, 8]]
    cut = run("hole", object=obj, face=top, positions=pts, size="M4", head="countersink", through_all=True)
    out = run("fasten", object=cut["created"]["name"], nut=True, washer=True)
    assert out["parts"] == [{"designation": "ISO 10642 M4x14", "quantity": 2},
                            {"designation": "ISO 7089 M4", "quantity": 2},
                            {"designation": "ISO 4032 M4", "quantity": 2}]
    assert out["holes"][0]["seat_depth"] == approx(0.12) and out["holes"][0]["protrusion"] >= 1.4 - 1e-6
    assert out["interference_check"]["ok"], out["interference_check"]
    assert run("check_interference")["interferences"] == 0


def test_fasten_tapped_hole_with_grip(run, doc):
    obj, top = _plate(run, "Part", height=15)
    tapped = run("hole", object=obj, face=top, positions=[[30, 20, 15]], size="M6", kind="tapped", depth=12)
    out = run("fasten", object=tapped["created"]["name"], grip=5, washer=True)
    assert out["parts"][0] == {"designation": "ISO 4762 M6x16", "quantity": 1}  # 5 + 1.6 washer + 9 engagement
    check = out["interference_check"]
    assert check["ok"] and check["thread_engagements"] == 1, check


def test_fasten_in_an_assembly_lists_the_screws_in_the_bom(run, doc):
    obj, top = _plate(run, "Part")
    cut = run("hole", object=obj, face=top, positions=CORNERS, size="M5", head="counterbore", through_all=True)
    run("create_assembly", label="Fixture")
    part = run("add_part", source=cut["created"]["name"], position=[100, 0, 0])["added"]["name"]
    out = run("fasten", object=part, size="M5")
    assert out["assembly"]
    for name in out["created"]:
        import Part

        bb = Part.getShape(doc.getObject(out["assembly"]), name + ".").BoundBox
        assert bb.XMin > 100 - 1e-6  # placed where the link is, not where the source was drilled
    bom = run("bill_of_materials")
    rows = {row["label"]: row for row in bom["rows"]}
    assert rows["ISO 4762 M5x16"]["quantity"] == 4 and rows["ISO 4762 M5x16"]["designation"] == "ISO 4762 M5x16"
    assert run("check_interference")["interferences"] == 0


def test_fasten_errors_leave_the_document_unchanged(run, doc):
    obj, top = _plate(run, "Part")
    names = {o.Name for o in doc.Objects}
    res = run.raw("fasten", object=obj)
    assert res.is_error and "no holes made by the hole tool" in res.text
    cut = run("hole", object=obj, face=top, positions=[[30, 20, 12]], size="M5", depth=6)
    names = {o.Name for o in doc.Objects}
    res = run.raw("fasten", object=cut["created"]["name"])
    assert res.is_error and "blind" in res.text
    assert {o.Name for o in doc.Objects} == names
    res = run.raw("fasten", object=cut["created"]["name"], screw="countersunk_screw")
    assert res.is_error and "countersunk" in res.text


# --------------------------------------------------------------------------------------------
# more part types: lock, thin and flange nuts, spring washers, set screws, threaded rod, fine and
# inch threads, NdFeB magnets
# --------------------------------------------------------------------------------------------

def test_nut_types(run, doc):
    lock = _obj(doc, run("add_standard_part", type="lock_nut", size="M8"))
    size3, (zmin, zmax) = _bbox(lock)
    assert (zmin, zmax) == (approx(0, abs=1e-6), approx(8.0)) and size3[0] == approx(13)  # flats along X
    assert lock.Shape.isValid() and len(lock.Shape.Solids) == 1 and _cyl_radii(lock.Shape)[0] == 4.0
    # the round collar holding the insert is narrower than the hexagon
    hexagon = _hex_area(13) * 8 - PI * 16 * 8
    assert lock.Shape.Volume < hexagon and lock.Shape.Volume > 0.75 * hexagon * 0.8
    thin = _obj(doc, run("add_standard_part", type="thin_nut", size="M10"))
    assert _bbox(thin)[1] == (approx(0, abs=1e-6), approx(5.0))
    assert thin.Shape.Volume == approx(_hex_area(16) * 5 - PI * 25 * 5, rel=0.06)  # less the chamfered corners
    flange = _obj(doc, run("add_standard_part", type="flange_nut", size="M8"))
    size3, (zmin, zmax) = _bbox(flange)
    assert size3[:2] == [approx(17.9), approx(17.9)] and zmax == approx(8.0)
    assert flange.Shape.isValid() and len(flange.Shape.Solids) == 1


def test_spring_washer_set_screws_and_rod(run, doc):
    sw = _obj(doc, run("add_standard_part", type="spring_washer", size="M6"))
    assert sw.Shape.isValid() and len(sw.Shape.Solids) == 1
    ring = PI * (5.9 ** 2 - 3.05 ** 2) * 1.6
    assert sw.Shape.Volume == approx(ring - (5.9 - 3.05) * 1.6 * 1.6, rel=0.01)  # less the split
    flat = run("add_standard_part", type="set_screw", size="M6", length=10, position=[0, 0, 0])
    screw = _obj(doc, flat)
    assert flat["axis"] == [0, 0, -1] and _bbox(screw)[1] == (approx(-10), approx(0, abs=1e-6))
    assert screw.Shape.isValid() and len(screw.Shape.Solids) == 1
    cup = _obj(doc, run("add_standard_part", type="cup_point_set_screw", size="M6", length=10, position=[20, 0, 0]))
    assert cup.Shape.Volume < screw.Shape.Volume  # the cup is hollowed
    rod = run("add_standard_part", type="threaded_rod", size="M10x1.25", length=300, material="stainless 304")
    obj = _obj(doc, rod)
    assert rod["part"]["pitch"] == 1.25 and _bbox(obj)[0][2] == approx(300) and rod["axis"] == [0, 0, 1]
    assert obj.Shape.Volume == approx(PI * 25 * 300, rel=0.005)


def test_fine_and_inch_screws(run, doc):
    fine = run("add_standard_part", type="hex_head_screw", size="M10x1", length=40)
    assert fine["created"]["label"] == "ISO 8676 M10x1x40" and fine["part"]["pitch"] == 1.0
    cap = _obj(doc, run("add_standard_part", type="hex_head_bolt", size="1/2-13", length=2))
    size3, (zmin, zmax) = _bbox(cap)
    assert zmax == approx(5 / 16.0 * 25.4) and zmin == approx(-2 * 25.4) and size3[0] == approx(0.75 * 25.4)
    button = _obj(doc, run("add_standard_part", type="button_head_screw", size="#10-32", length=0.5))
    # the dome is 0.120 in high; the socket takes its apex
    assert 0.85 * 0.120 * 25.4 < _bbox(button)[1][1] < 0.120 * 25.4 and button.Shape.isValid()


def test_magnets_weigh_as_ndfeb(run, doc):
    out = run("add_standard_part", type="magnet", size="10x5")
    assert out["material"].startswith("Neodymium")
    mass = run("mass_properties", objects=[out["created"]["name"]])["mass_kg"]
    assert mass == approx(PI * 25 * 5 * 7500e-9, rel=0.01)  # slightly less: edge chamfers


def test_fasten_with_lock_nuts_and_flange_nuts(run, doc):
    obj, top = _plate(run, "Part", height=8)
    cut = run("hole", object=obj, face=top, positions=[[10, 10, 8], [50, 30, 8]], size="M6", through_all=True)
    out = run("fasten", object=cut["created"]["name"], nut=True, nut_type="lock_nut", washer=True)
    designations = [p["designation"] for p in out["parts"]]
    assert "ISO 10511 M6" in designations and out["holes"][0]["protrusion"] >= 2 * 1.0 - 1e-6
    assert out["interference_check"]["ok"], out["interference_check"]
    obj2, top2 = _plate(run, "Part", height=8)
    cut2 = run("hole", object=obj2, face=top2, positions=[[30, 20, 8]], size="M8", through_all=True)
    out2 = run("fasten", object=cut2["created"]["name"], nut=True, nut_type="flange_nut", washer=True)
    names = [p["designation"] for p in out2["parts"]]
    assert "DIN 6923 M8" in names and sum(p["quantity"] for p in out2["parts"] if p["designation"] == "ISO 7089 M8") == 1
