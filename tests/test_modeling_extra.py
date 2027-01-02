"""Spring design, unequal chamfer distances, extrusion extents and the new modelling schemas (no FreeCAD needed)."""

import math

import pytest

from openfillet.tools import ToolError, build_registry
from openfillet.tools import modeling_extra as mx
from openfillet.tools.registry import validate


def test_spring_rate_stress_and_lengths():
    out = mx.spring_design(1.0, 30.0, 8, 9.0)  # music wire, closed and ground ends
    assert out["rate_n_per_mm"] == pytest.approx(81000 / (8 * 729 * 8), rel=1e-4)
    assert out["total_coils"] == 10 and out["solid_length"] == 10 and out["travel_to_solid"] == 20
    assert out["pitch"] == pytest.approx((30 - 2) / 8) and out["spring_index"] == 9
    assert out["outer_diameter"] == 10 and out["inner_diameter"] == 8
    assert out["tensile_strength_mpa"] == pytest.approx(2211, abs=1)  # A / d^m at d = 1 mm
    assert out["allowable_shear_stress_mpa"] == pytest.approx(0.45 * 2211, abs=1)
    kb = (4 * 9 + 2) / (4 * 9 - 3)
    f_solid = out["rate_n_per_mm"] * 20
    assert out["stress_at_solid_mpa"] == pytest.approx(kb * 8 * f_solid * 9 / math.pi, rel=1e-3)
    assert out["slenderness"] == pytest.approx(30 / 9, rel=1e-3) and out["buckling_stable"]
    # mass of 10 turns of 1 mm steel wire on a 9 mm mean diameter
    assert out["mass_g"] == pytest.approx(7850 * math.pi / 4 * math.pi * 9 * 10 * 1e-6, abs=0.006)
    assert "warnings" not in out


def test_spring_ends_materials_and_working_point():
    closed = mx.spring_design(1.0, 30.0, 8, 9.0, ends="closed")
    assert closed["pitch"] == pytest.approx((30 - 3) / 8) and closed["solid_length"] == 11
    plain = mx.spring_design(1.0, 30.0, 8, 9.0, ends="open")
    assert plain["total_coils"] == 8 and plain["solid_length"] == 9 and plain["pitch"] == pytest.approx(29 / 8)
    ss = mx.spring_design(1.0, 30.0, 8, 9.0, material="stainless_302")
    assert ss["rate_n_per_mm"] < mx.spring_design(1.0, 30.0, 8, 9.0)["rate_n_per_mm"]
    assert ss["allowable_shear_stress_mpa"] == pytest.approx(0.35 * 1867, abs=1)
    work = mx.spring_design(1.0, 30.0, 8, 9.0, load=10)
    assert work["working"]["deflection"] == pytest.approx(10 / work["rate_n_per_mm"], rel=1e-4)
    deep = mx.spring_design(1.0, 30.0, 8, 9.0, deflection=19)
    assert any("85 %" in w for w in deep["warnings"])
    over = mx.spring_design(1.0, 30.0, 8, 9.0, deflection=25)
    assert any("before it is solid" in w for w in over["warnings"])


def test_spring_warnings_and_errors():
    slender = mx.spring_design(0.5, 60.0, 20, 5.0)
    assert not slender["buckling_stable"] and any("buckle" in w for w in slender["warnings"])
    fat = mx.spring_design(2.0, 30.0, 6, 6.0)
    assert any("hard to coil" in w for w in fat["warnings"])
    for kw, msg in (({"wire_diameter": 1, "free_length": 10, "active_coils": 10, "mean_diameter": 9}, "would touch"),
                    ({"wire_diameter": 1, "free_length": 30, "active_coils": 8, "mean_diameter": 0.8}, "larger than"),
                    ({"wire_diameter": 1, "free_length": 30, "active_coils": 8, "mean_diameter": 9, "ends": "hooks"},
                     "ends is one of"),
                    ({"wire_diameter": 1, "free_length": 30, "active_coils": 8, "mean_diameter": 9, "load": 1,
                      "deflection": 1}, "not both")):
        with pytest.raises(ToolError, match=msg):
            mx.spring_design(**kw)


def test_spring_centerline():
    pts = mx.spring_centerline(1.0, 30.0, 8, 9.0, "closed_ground")
    assert pts[0] == (4.5, 0.0, 0.0) and pts[-1][2] == pytest.approx(30.0)
    assert math.hypot(*pts[-1][:2]) == pytest.approx(4.5)
    # the first turn is at the wire's pitch (closed end): one turn up is z = d
    assert pts[24][2] == pytest.approx(1.0) and pts[24][0] == pytest.approx(4.5)
    lifted = mx.spring_centerline(1.0, 30.0, 8, 9.0, "closed")
    assert lifted[0][2] == 0.5 and lifted[-1][2] == pytest.approx(29.5)
    left = mx.spring_centerline(1.0, 30.0, 8, 9.0, "open", left_hand=True)
    assert left[6][1] < 0  # a quarter turn on, a left-hand coil is at -y


def test_chamfer_second_distance_and_extents():
    assert mx.chamfer_second_distance(2, None, None) is None
    assert mx.chamfer_second_distance(2, 3, None) == 3
    assert mx.chamfer_second_distance(2, None, 60) == pytest.approx(2 * math.sqrt(3))
    for args, msg in (((2, 3, 30), "not both"), ((2, None, 90), "between 0 and 90"), ((2, -1, None), "positive")):
        with pytest.raises(ToolError, match=msg):
            mx.chamfer_second_distance(*args)
    mx.check_extent({"length": 5, "taper": 5, "length2": 2}, "length")
    mx.check_extent({"up_to_face": "Face6"}, "length")
    mx.check_extent({"up_to_face": "Face6", "symmetric": False, "reversed": False, "direction": None}, "length")
    for a, msg in (({}, "give a length"), ({"length": 5, "up_to_face": "Face1"}, "not both"),
                   ({"length": 5, "length2": 2, "symmetric": True}, "symmetric"),
                   ({"up_to_face": "Face1", "taper": 3}, "taper goes with a length"),
                   ({"length": 5, "taper": 70}, "between -60 and 60"), ({"length": -1}, "positive"),
                   ({"up_to_face": "Face1", "symmetric": True}, "leave out symmetric"),
                   ({"up_to_face": "Face1", "reversed": True}, "leave out reversed"),
                   ({"up_to_face": "Face1", "direction": [0, 0, 1]}, "leave out direction")):
        with pytest.raises(ToolError, match=msg):
            mx.check_extent(a, "length")


def test_schemas():
    reg = build_registry()
    ext = reg.get("extrude").parameters
    assert {"taper", "length2", "up_to_face"} <= set(ext["properties"]) and ext["required"] == ["profile"]
    assert "up_to_face" in reg.get("pocket").parameters["properties"]
    assert {"size2", "angle", "faces"} <= set(reg.get("chamfer").parameters["properties"])
    assert "faces" in reg.get("fillet").parameters["properties"]
    assert mx.split_face_ref("Plate.Face6") == ("Plate", "Face6") and mx.split_face_ref("face3") == (None, "Face3")
    assert mx.split_face_ref("Part.v2.Face1") == ("Part.v2", "Face1")
    assert {"count2", "spacing2", "direction2", "mirror_face"} <= set(reg.get("pattern").parameters["properties"])
    for name in ("draft", "split", "offset_solid", "spring"):
        assert reg.get(name).mutates
    args = validate(reg.get("spring").parameters, {"wire_diameter": 1, "outer_diameter": 10, "free_length": 30,
                                                   "active_coils": 8}, "")
    assert args["ends"] == "closed_ground" and args["material"] == "music_wire" and args["model"]
    out = reg.get("spring").func(None, dict(args, model=False))
    assert out["rate_n_per_mm"] == pytest.approx(1.736, abs=1e-3)
    with pytest.raises(ToolError, match="one of outer_diameter"):
        reg.get("spring").func(None, dict(args, model=False, mean_diameter=9))
