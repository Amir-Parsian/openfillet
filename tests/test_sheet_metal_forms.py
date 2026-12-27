"""Forms and self-clinching hardware on sheet metal parts, without FreeCAD: the description, the
placement on faces, the pilot holes, edits, the design checks, the FORM layer marks and the cost."""

import math

import pytest

from openfillet.drawing2d.geometry import Arc, Circle, Line
from openfillet.tools import ToolError, build_registry
from openfillet.tools import costing
from openfillet.tools import sheet_metal as sm
from openfillet.tools import sheet_metal_forms as smf
from openfillet.tools.registry import validate
from openfillet.tools.sheet_metal_tools import _description


def make(**desc):
    desc.setdefault("thickness", 1.5)
    desc.setdefault("base", {"width": 100, "length": 60})
    return sm.plan(sm.normalize(desc))


def error(**desc):
    with pytest.raises(ToolError) as exc:
        make(**desc)
    return str(exc.value)


def test_forms_are_normalized_with_ids_and_defaults():
    p = make(forms=[{"center": [30, 30], "diameter": 20, "height": 2},
                    {"type": "rib", "start": [60, 10], "end": [60, 50], "width": 10, "height": 2},
                    {"type": "louvre", "center": [85, 30], "length": 30, "width": 8, "height": 3, "angle": 90},
                    {"type": "extruded_hole", "center": [15, 10], "thread": "m3"}])
    forms = p.desc["forms"]
    assert [f["id"] for f in forms] == ["M1", "M2", "M3", "M4"]
    assert forms[0]["shape"] == "circle" and forms[0]["side"] == "up" and forms[0]["wall_angle"] == 30.0
    assert forms[2]["open"] == "left" and forms[2]["angle"] == 90
    hole = forms[3]
    assert hole["thread"] == "M3" and hole["diameter"] == 2.5 and hole["wall"] == 0.6
    # the default collar is as high as a pilot of half the bore allows (here less than 2 t)
    assert hole["height"] < 3.0 and smf.pilot_diameter(hole, 1.5) == pytest.approx(1.25, abs=2e-3)
    assert smf.default_collar_height(5.0, 0.4, 1.0) == 2.0  # capped at 2 t
    # ids must not clash with flanges or cutouts
    p = make(cutouts=[{"id": "M1", "center": [10, 50], "diameter": 3}], forms=[{"center": [50, 30], "diameter": 10,
                                                                                  "height": 1}])
    assert p.desc["forms"][0]["id"] == "M2"


def test_extruded_hole_pilot_keeps_the_volume():
    f = {"id": "X1", "diameter": 3.3, "height": 3.0, "wall": 0.6}
    t = 1.5
    dp = smf.pilot_diameter(f, t)
    collar = (4.5 ** 2 - 3.3 ** 2) * (3.0 - t)
    assert collar == pytest.approx((3.3 ** 2 - dp ** 2) * t)
    with pytest.raises(ToolError, match="more metal"):
        smf.pilot_diameter({"id": "X1", "diameter": 3.3, "height": 6.0, "wall": 1.0}, t)
    # the pilot hole is a cutout of its face, so it is in the flat pattern
    p = make(forms=[{"id": "X1", "type": "extruded_hole", "center": [50, 30], "thread": "M4"}])
    (cid, prims), = p.segments["base"].cutouts
    assert cid == "X1" and prims[0][0] == "circle" and 2 * prims[0][2] == pytest.approx(smf.pilot_diameter(
        p.desc["forms"][0], 1.5))


def test_description_errors_a_model_can_act_on():
    assert "type must be one of" in error(forms=[{"type": "dimple", "center": [10, 10]}])
    assert "too narrow" in error(forms=[{"center": [50, 30], "diameter": 5, "height": 3}])
    assert "start and end" in error(forms=[{"type": "rib", "start": [5, 5], "end": [5, 5], "width": 5, "height": 1}])
    assert "louvre" in error(forms=[{"type": "louvre", "center": [50, 30], "length": 5, "width": 8, "height": 1}])
    assert "more than the" in error(forms=[{"type": "extruded_hole", "center": [50, 30], "diameter": 3, "height": 1}])
    assert "no tap drill" in error(forms=[{"type": "extruded_hole", "center": [50, 30], "thread": "Q7"}])
    assert "sizes: M2.5" in error(hardware=[{"thread": "M20", "center": [50, 30]}])
    assert "not a face" in error(hardware=[{"face": "F9", "thread": "M3", "center": [50, 30]}])
    assert "past the edge" in error(forms=[{"center": [3, 30], "diameter": 10, "height": 1}])
    msg = error(flanges=[{"id": "F1", "edge": "front", "height": 20}],
                forms=[{"center": [50, 1], "diameter": 10, "height": 1}])
    assert "bend F1" in msg


def test_hardware_cuts_its_mounting_hole():
    p = make(hardware=[{"thread": "M4", "center": [20, 30]},
                       {"type": "stud", "thread": "m5", "center": [50, 30]},
                       {"type": "standoff", "thread": "M3", "center": [80, 30], "side": "down"}])
    hw = p.desc["hardware"]
    assert [h["id"] for h in hw] == ["P1", "P2", "P3"]
    assert hw[1]["length"] == smf.DEFAULT_LENGTH["stud"] and "length" not in hw[0]
    holes = {cid: 2 * prims[0][2] for cid, prims in p.segments["base"].cutouts}
    assert holes == {"P1": smf.NUTS["M4"][0], "P2": smf.STUDS["M5"][0], "P3": smf.STANDOFFS["M3"][0]}
    rows = smf.describe(p)["hardware"]
    assert rows[0]["type"] == "self-clinching nut" and rows[0]["min_edge_distance"] == smf.NUTS["M4"][2]


def test_hardware_table_is_consistent():
    for kind, table in smf.HARDWARE.items():
        for size, (hole, min_t, edge, body_d, body_h) in table.items():
            d = float(size[1:])
            assert hole >= d - 1e-9, (kind, size)  # the shank fills the hole
            assert edge > hole / 2.0 and min_t > 0 and body_h > 0, (kind, size)
            if kind != "stud":
                assert body_d >= d


def test_edit_forms_and_hardware_by_id_and_remove():
    desc = sm.normalize({"thickness": 1, "base": {"width": 80, "length": 50},
                         "flanges": [{"id": "F1", "edge": "back", "height": 20}],
                         "forms": [{"id": "E1", "center": [20, 20], "diameter": 10, "height": 1.5},
                                   {"id": "E2", "face": "F1", "center": [40, 12], "diameter": 8, "height": 1}],
                         "hardware": [{"id": "P1", "thread": "M3", "center": [60, 20]}]})
    new, changed = sm.apply_edit(desc, {"forms": [{"id": "E1", "height": 2}, {"id": "R1", "type": "rib",
                                                                            "start": [10, 35], "end": [60, 35],
                                                                            "width": 6, "height": 1}]})
    assert "form E1: height" in changed and "added form R1" in changed
    assert sm.normalize(new)["forms"][0]["height"] == 2
    new, changed = sm.apply_edit(desc, {"remove": ["F1", "P1"]})
    assert "removed with their face E2" in changed
    assert [f["id"] for f in new["forms"]] == ["E1"] and new["hardware"] == []
    with pytest.raises(ToolError, match="forms and hardware: E1, E2, P1"):
        sm.apply_edit(desc, {"remove": ["Z9"]})
    with pytest.raises(ToolError, match="remove it and add"):
        sm.apply_edit(desc, {"forms": [{"id": "E1", "type": "rib"}]})


def test_design_checks_for_forms_and_hardware():
    p = make(thickness=1.0, base={"width": 80, "length": 50}, material="stainless 304",
             flanges=[{"id": "F1", "edge": "front", "height": 20}],
             forms=[{"id": "E1", "center": [40, 9], "diameter": 8, "height": 1.2},
                    {"id": "R1", "type": "rib", "start": [10, 30], "end": [60, 30], "width": 8, "height": 3.5},
                    {"id": "E2", "center": [5.5, 44], "diameter": 8, "height": 1}],
             hardware=[{"id": "P1", "thread": "M6", "center": [70, 42]},
                       {"id": "P2", "thread": "M3", "center": [64, 30]}])
    issues, checks = sm.design_checks(p)
    found = {(i["check"], i.get("feature")) for i in issues}
    assert ("form_bend_distance", "E1") in found
    assert ("form_height", "R1") in found
    assert ("form_edge_distance", "E2") in found
    assert ("form_spacing", "R1") in found  # P2 sits near the rib's end
    assert ("hardware_edge_distance", "P1") in found and ("hardware_sheet", "P1") in found
    assert any(i["check"] == "hardware_sheet" and "stainless" in i["message"] for i in issues)
    names = {c["check"] for c in checks}
    assert {"form_bend_distance", "form_edge_distance", "form_height", "form_spacing", "hardware_edge_distance",
            "hardware_sheet"} <= names
    # a part without forms or hardware has none of these checks
    _issues, checks = sm.design_checks(make())
    assert not any(c["check"].startswith(("form_", "hardware_")) for c in checks)


def test_form_layer_marks_follow_the_flat_pattern():
    p = make(flanges=[{"id": "F1", "edge": "front", "height": 20}],
             forms=[{"id": "E1", "center": [30, 30], "diameter": 20, "height": 2},
                    {"id": "R1", "type": "rib", "start": [60, 15], "end": [60, 45], "width": 10, "height": 2},
                    {"id": "L1", "face": "F1", "type": "louvre", "center": [50, 12], "length": 30, "width": 6,
                     "height": 2}])
    marks = smf.flat_marks(p)
    assert all(m.layer == smf.FORM_LAYER for m in marks)
    circles = [m for m in marks if isinstance(m, Circle)]
    assert circles[0].center == pytest.approx((30, 30)) and circles[0].radius == 10
    arcs = [m for m in marks if isinstance(m, Arc)]
    assert len(arcs) == 2 and all(a.radius == pytest.approx(5) for a in arcs)
    # the louvre on the flange: a rectangle in the flange's region of the blank (below the base, y < 0)
    seg = p.segments["F1"]
    corner = seg.flat((50 - 15, 12 - 3))
    lines = [m for m in marks if isinstance(m, Line)]
    assert any(m.start == pytest.approx(corner) or m.end == pytest.approx(corner) for m in lines)
    assert corner[1] < 0


def test_cost_adds_forming_and_hardware():
    out = costing.sheet_metal(500, 3, 2, 1, (100, 60), 1.5, 7850, 1.2, "steel", costing.rates(), [1, 10])
    before = out["batches"][1]["total"]
    costing.sheet_extras(out, 3, 2, 4, costing.rates(), [1, 10])
    assert out["per_part_costs"]["forming"] == pytest.approx(0.9)
    assert out["per_part_costs"]["hardware"] == pytest.approx(1.0)
    assert out["per_batch_costs"]["form_setup"] == pytest.approx(50.0)
    assert out["batches"][1]["total"] == pytest.approx(before + 10 * 1.9 + 50.0, abs=0.02)
    assert {"form_cost", "form_setup", "hardware_cost"} <= set(out["rates"])
    assert smf.counts({"forms": [{"type": "rib"}, {"type": "rib"}, {"type": "emboss"}], "hardware": [{}]}) == (3, 2, 1)


def test_schema_accepts_forms_and_hardware():
    reg = build_registry()
    tool = reg.get("sheet_metal")
    args = validate(tool.parameters, {"thickness": 1.5, "width": 100, "length": 60,
                                      "forms": [{"type": "rib", "start": [10, 10], "end": [80, 10], "width": 8,
                                                 "height": 2}],
                                      "hardware": [{"type": "stud", "thread": "M4", "center": [50, 40]}]}, "")
    desc = _description(args)
    assert desc["forms"][0]["type"] == "rib" and desc["hardware"][0]["thread"] == "M4"
    props = tool.parameters["properties"]
    assert props["forms"]["items"]["properties"]["type"]["enum"] == smf.FORM_TYPES
    assert props["hardware"]["items"]["properties"]["type"]["enum"] == smf.HARDWARE_TYPES
    assert math.isclose(smf.DEFAULT_WALL_ANGLE, 30.0)
