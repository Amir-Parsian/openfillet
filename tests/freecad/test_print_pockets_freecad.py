"""hardware_pocket (heat-set inserts, nut traps, magnet pockets), fasten into them, and inch fasteners,
with real FreeCAD geometry."""

import json
import math

import pytest

PI = math.pi
INCH = 25.4


def approx(x, rel=1e-3, abs=None):
    return pytest.approx(x, rel=rel, abs=abs)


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


def _shape(doc, name):
    import Part

    return Part.getShape(doc.getObject(name))


def _by_label(doc, out, prefix):
    return [doc.getObject(n) for n in out["created"] if doc.getObject(n).Label.startswith(prefix)]


CORNERS = [[8, 8, 12], [52, 8, 12], [8, 32, 12], [52, 32, 12]]


@pytest.mark.parametrize("workflow", ["PartDesign", "Part"])
def test_heat_set_inserts_and_fasten(run, doc, workflow):
    obj, top = _plate(run, workflow)
    out = run("hardware_pocket", object=obj, face=top, positions=CORNERS, kind="heat_set_insert", size="M3",
              chamfer=0.5)
    assert out["count"] == 4 and out["drill_diameter"] == 4.0 and out["depth"] == approx(6.7)
    assert out["insert"] == "Heat-set insert M3x5.7" and out["workflow"] == workflow and "warnings" not in out
    # cylinder 4 x 6.7 plus a 0.5 mm 45 deg chamfer ring at the face
    R, c = 2.0, 0.5
    cone = PI * c / 3 * ((R + c) ** 2 + (R + c) * R + R * R) - PI * R * R * c
    assert out["removed_volume"] == approx(4 * (PI * R * R * 6.7 + cone), rel=2e-3)
    feat = doc.getObject(out["created"]["name"])
    rec = json.loads(feat.CopilotPockets)
    assert rec["kind"] == "heat_set_insert" and rec["axis"] == [0, 0, -1] and len(rec["positions"]) == 4

    target = feat.Name if workflow == "Part" else obj
    fast = run("fasten", object=target, grip=3)
    assert fast["fastened"] == 4
    assert {p["designation"]: p["quantity"] for p in fast["parts"]} == {"ISO 4762 M3x8": 4,
                                                                        "Heat-set insert M3x5.7": 4}
    row = fast["holes"][0]
    assert row["pocket"] == "heat_set_insert" and row["insert"] == "Heat-set insert M3x5.7" and row["grip"] == 3
    check = fast["interference_check"]
    assert check["ok"] and check["thread_engagements"] == 4, check  # the knurl in the plastic is expected
    inserts = _by_label(doc, fast, "Heat-set insert")
    assert len(inserts) == 4
    bb = _shape(doc, inserts[0].Name).BoundBox
    assert bb.ZMax == approx(12) and bb.ZMin == approx(12 - 5.7)
    src = inserts[0].getLinkedObject(True)
    from openfillet.tools import materials as mat

    assert "brass" in mat.object_material(src).name.lower()
    screws = _by_label(doc, fast, "ISO 4762 M3x8")
    sb = _shape(doc, screws[0].Name).BoundBox
    assert sb.ZMax == approx(12 + 3 + 3) and sb.ZMin == approx(12 + 3 - 8)  # head on the 3 mm clamped part
    again = run.raw("fasten", object=target, grip=3)
    assert again.is_error and "already has" in again.text


def test_nut_trap_open_at_face(run, doc):
    obj, top = _plate(run, "Part", height=10)
    pts = [[15, 20, 10], [45, 20, 10]]
    out = run("hardware_pocket", object=obj, face=top, positions=pts, kind="nut_trap", size="M3")
    assert out["across_flats"] == approx(5.7) and out["pocket_end"] == approx(2.6) and out["screw_from"] == "back"
    cut = doc.getObject(out["created"]["name"])
    # hexagon 5.7 AF x 2.6 deep, then a 3.4 mm clearance hole through the remaining 7.4 mm
    expected = 2 * (math.sqrt(3) / 2 * 5.7 ** 2 * 2.6 + PI * 1.7 ** 2 * 7.4)
    assert out["removed_volume"] == approx(expected, rel=2e-3)
    fast = run("fasten", object=cut.Name)
    assert {p["designation"]: p["quantity"] for p in fast["parts"]} == {"ISO 4762 M3x12": 2, "ISO 4032 M3": 2}
    assert fast["holes"][0]["screw_from"] == "back"
    assert fast["interference_check"]["ok"] and fast["interference_check"]["interferences"] == 0
    nut = _by_label(doc, fast, "ISO 4032")[0]
    nb = _shape(doc, nut.Name).BoundBox
    assert nb.ZMin == approx(10 - 2.6) and nb.ZMax == approx(10 - 2.6 + 2.4)
    # the nut lies in its pocket, flats parallel to the pocket's: it does not touch the walls
    assert _shape(doc, nut.Name).common(cut.Shape).Volume < 1e-6
    screw = _by_label(doc, fast, "ISO 4762")[0]
    sb = _shape(doc, screw.Name).BoundBox
    assert sb.ZMin == approx(-3) and sb.ZMax == approx(12)  # head under the part, tip 2 mm above the face
    assert any("out of the face" in n for n in fast["holes"][0]["notes"])
    assert run("check_interference")["interferences"] == 0


def test_buried_nut_trap_with_slot(run, doc):
    obj, top = _plate(run, "Part", height=12)
    out = run("hardware_pocket", object=obj, face=top, positions=[[50, 20, 12]], kind="nut_trap", size="M4",
              nut_depth=4, slot_direction=[1, 0, 0])
    assert out["screw_from"] == "face" and out["slot"] and "pause_print_at_depth" not in out
    cut = doc.getObject(out["created"]["name"])
    # the slot opens the pocket to the side face at x = 60
    assert not cut.Shape.isInside(_v(59.9, 20, 12 - 5.5), 1e-6, True)
    assert cut.Shape.isInside(_v(59.9, 20, 12 - 2), 1e-6, True)  # above the slot: material
    fast = run("fasten", object=cut.Name, grip=3, washer=True)
    parts = {p["designation"]: p["quantity"] for p in fast["parts"]}
    assert parts == {"ISO 4762 M4x14": 1, "ISO 7089 M4": 1, "ISO 4032 M4": 1}  # 3 + 0.8 + 4 + 3.2 + 2 x 0.7 = 12.4
    assert fast["interference_check"]["ok"], fast["interference_check"]
    nut = _by_label(doc, fast, "ISO 4032")[0]
    nb = _shape(doc, nut.Name).BoundBox
    assert nb.ZMax == approx(12 - 4) and nb.ZMin == approx(12 - 4 - 3.2)


def _v(x, y, z):
    import FreeCAD

    return FreeCAD.Vector(x, y, z)


def test_buried_nut_without_slot_says_pause(run, doc):
    obj, top = _plate(run, "Part", height=12)
    out = run("hardware_pocket", object=obj, face=top, positions=[[30, 20, 12]], kind="nut_trap", size="M5",
              nut_depth=3, angle=30)
    assert out["pause_print_at_depth"] == 3 and any("pause" in w for w in out["warnings"])
    fast = run("fasten", object=out["created"]["name"], grip=5)
    assert fast["interference_check"]["ok"], fast["interference_check"]
    nut = _by_label(doc, fast, "ISO 4032")[0]
    cut = doc.getObject(out["created"]["name"])
    assert _shape(doc, nut.Name).common(cut.Shape).Volume < 1e-6  # turned 30 deg with its pocket


def test_magnet_pockets(run, doc):
    obj, top = _plate(run, "PartDesign", height=6)
    pts = [[10, 10, 6], [50, 30, 6]]
    out = run("hardware_pocket", object=obj, face=top, positions=pts, kind="magnet", size="6x3")
    assert out["drill_diameter"] == approx(6.2) and out["depth"] == approx(3.2)
    assert out["removed_volume"] == approx(2 * PI * 3.1 ** 2 * 3.2, rel=1e-3)
    fast = run("fasten", object=obj)
    assert fast["parts"] == [{"designation": "Disc magnet 6x3", "quantity": 2}]
    assert fast["interference_check"]["ok"] and fast["interference_check"]["interferences"] == 0
    mag = _shape(doc, fast["created"][0]).BoundBox
    assert mag.ZMin == approx(6 - 3.2) and mag.ZMax == approx(6 - 0.2)
    src = doc.getObject(fast["sources"][0])
    assert src.Designation == "Disc magnet 6x3"


def test_pocket_errors_and_warnings(run, doc):
    obj, top = _plate(run, "Part", height=10)
    bad = run.raw("hardware_pocket", object=obj, face=top, positions=[[30, 20, 10]], kind="magnet", size="6x3",
                  nut_depth=2)
    assert bad.is_error and "nut traps" in bad.text
    bad = run.raw("hardware_pocket", object=obj, face=top, positions=[[30, 20, 10]], kind="heat_set_insert",
                  size="M7")
    assert bad.is_error and "M2, M2.5, M3" in bad.text
    bad = run.raw("hardware_pocket", object=obj, face=top, positions=[[30, 20, 10]], kind="nut_trap", size="M3",
                  screw_from="face")
    assert bad.is_error and "from the back" in bad.text
    near = run("hardware_pocket", object=obj, face=top, positions=[[3.5, 20, 10]], kind="heat_set_insert", size="M3")
    assert any("wall" in w for w in near["warnings"])
    top = run("get_topology", object=near["created"]["name"], kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    deep = run("hardware_pocket", object=near["created"]["name"], face=top, positions=[[30, 20, 10]],
               kind="heat_set_insert", size="M8")
    assert any("breaks through" in w for w in deep["warnings"])


# --------------------------------------------------------------------------------------------
# inch fasteners
# --------------------------------------------------------------------------------------------

def test_inch_standard_parts(run, doc):
    out = run("add_standard_part", type="socket_head_cap_screw", size="1/4-20", length=0.75)
    assert out["part"]["designation"] == "ASME B18.3 SHCS 1/4-20 UNC x 3/4" and out["part"]["length"] == approx(19.05)
    obj = doc.getObject(out["created"]["name"])
    bb = obj.Shape.optimalBoundingBox()
    assert bb.ZLength == approx(19.05 + 0.25 * INCH) and bb.XLength == approx(0.375 * INCH)
    same = run("add_standard_part", type="socket_head_cap_screw", size="1/4-20", length=19.05)
    assert same["part"]["designation"] == out["part"]["designation"]
    flat = run("add_standard_part", type="countersunk_screw", size="#10-32", length=0.5)
    assert flat["part"]["head"]["angle"] == 82 and flat["part"]["designation"] == "ASME B18.3 flat head #10-32 UNF x 1/2"
    nut = run("add_standard_part", type="hex_nut", size="#6-32")
    assert nut["part"]["designation"] == "ASME B18.6.3 hex nut #6-32 UNC"
    assert nut["part"]["across_flats"] == approx(5 / 16 * INCH)
    uss = run("add_standard_part", type="uss_washer", size="3/8")
    assert uss["part"]["designation"] == "ASME B18.22.1 USS 3/8" and uss["part"]["outer_diameter"] == approx(INCH)
    bad = run.raw("add_standard_part", type="button_head_screw", size="1/4-20", length=0.5)
    assert bad.is_error and "metric sizes only" in bad.text


def test_fasten_inch_counterbore_with_nut(run, doc):
    obj, top = _plate(run, "Part", height=12.7)
    pts = [[10, 10, 12.7], [50, 30, 12.7]]
    cut = run("hole", object=obj, face=top, positions=pts, size="1/4-20", head="counterbore", through_all=True)
    out = run("fasten", object=cut["created"]["name"], nut=True, washer=True)
    parts = {p["designation"]: p["quantity"] for p in out["parts"]}
    # 6.6 mm grip under the 6.76 mm counterbore + 1.65 washer + 5.56 nut + 2 pitches = 15.7 -> 5/8 in
    assert parts == {"ASME B18.3 SHCS 1/4-20 UNC x 5/8": 2, "ASME B18.22.1 SAE 1/4": 2,
                     "ASME B18.2.2 hex nut 1/4-20 UNC": 2}, parts
    assert out["interference_check"]["ok"], out["interference_check"]
    assert run("check_interference")["interferences"] == 0


def test_fasten_inch_tapped_and_countersunk(run, doc):
    obj, top = _plate(run, "Part", height=15)
    tapped = run("hole", object=obj, face=top, positions=[[15, 20, 15]], size="#10-32", kind="tapped", depth=12)
    out = run("fasten", object=tapped["created"]["name"], grip=6)
    # 6 mm clamped + 1.5 d (7.24 mm) = 13.2 mm -> 5/8 in
    assert out["parts"] == [{"designation": "ASME B18.3 SHCS #10-32 UNF x 5/8", "quantity": 1}], out
    assert out["interference_check"]["ok"] and out["interference_check"]["thread_engagements"] == 1
    top = run("get_topology", object=tapped["created"]["name"], kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    csk = run("hole", object=tapped["created"]["name"], face=top, positions=[[45, 20, 15]], size="#8-32",
              head="countersink", through_all=True)
    out = run("fasten", object=csk["created"]["name"], holes=[csk["created"]["name"]], nut=True)
    names = [p["designation"] for p in out["parts"]]
    assert names[0].startswith("ASME B18.3 flat head #8-32 UNC x") and names[1] == "ASME B18.6.3 hex nut #8-32 UNC"
    assert out["interference_check"]["ok"], out["interference_check"]


def test_inch_nut_trap(run, doc):
    obj, top = _plate(run, "Part", height=12)
    out = run("hardware_pocket", object=obj, face=top, positions=[[30, 20, 12]], kind="nut_trap", size="#8-32")
    assert out["nut"] == "ASME B18.6.3 hex nut #8-32 UNC"
    fast = run("fasten", object=out["created"]["name"], grip=3)
    assert fast["interference_check"]["ok"], fast["interference_check"]
    assert fast["holes"][0]["screw"].startswith("ASME B18.3 SHCS #8-32 UNC x")
