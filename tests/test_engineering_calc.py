"""Fits and press fits, tolerance stacks, bearing life, shafts, keys, beams and timing belts (no FreeCAD needed)."""

import math

import pytest

from openfillet.tools import ToolError, build_registry
from openfillet.tools import engineering_calc as ec


def test_fit_limits():
    g6 = ec.fit_limits(20, "H7/g6")
    assert g6["kind"] == "clearance" and g6["hole"]["max"] == 20.021 and g6["shaft"]["min"] == 19.98
    assert (g6["max_clearance"], g6["min_clearance"]) == (0.041, 0.007) and "sliding" in g6["use"]
    p6 = ec.fit_limits(20, "H7 p6")
    assert p6["kind"] == "interference" and p6["max_interference"] == 0.035 and p6["min_interference"] == 0.001
    k6 = ec.fit_limits(20, "H7-k6")
    assert k6["kind"] == "transition" and k6["max_clearance"] > 0 > k6["min_clearance"]
    for fit, msg in (("H7", "hole/shaft"), ("h7/G6", "upper case"), ("H7/z6", ".")):
        with pytest.raises(ToolError, match=msg):
            ec.fit_limits(20, fit)
    with pytest.raises(ToolError, match="500 mm"):
        ec.fit_limits(600, "H7/g6")


def test_press_fit_lame():
    out = ec.press_fit(20, 0.001, 0.035, 40, 25)
    # same material: p = E delta / (2 d) * (1 - (d/D)^2)
    p = 210000 * 0.035 / 40 * (1 - 0.25)
    hi = out["at_max_interference"]
    assert hi["pressure_mpa"] == pytest.approx(p, abs=0.01)
    assert hi["hub_hoop_stress_mpa"] == pytest.approx(p * (1600 + 400) / 1200, abs=0.1)
    assert out["press_force_n"] == pytest.approx(0.12 * p * math.pi * 20 * 25, abs=1)
    assert out["holding_torque_nm"] == out["at_min_interference"]["torque_nm"]
    assert out["shrink_temperature_c"] == pytest.approx(20 + (0.035 + 0.02) / (12e-6 * 20), abs=0.5)
    assert any("yields" in w for w in out["warnings"])  # S235 hub at 137.8 MPa · 1.67 hoop
    rough = ec.press_fit(20, 0.001, 0.035, 40, 25, rz_um=4)
    assert rough["at_max_interference"]["effective_interference"] == pytest.approx(0.035 - 0.0064)
    assert any("no holding force" in w for w in rough["warnings"])
    alu = ec.press_fit(20, 0.01, 0.035, 40, 25, hub_material="aluminium 6061")
    assert alu["at_max_interference"]["pressure_mpa"] < hi["pressure_mpa"] and alu["hub_material"].startswith("Alum")
    hollow = ec.press_fit(20, 0.01, 0.035, 40, 25, shaft_bore=10)
    assert hollow["at_max_interference"]["pressure_mpa"] < hi["pressure_mpa"]
    with pytest.raises(ToolError, match="hub_outer_diameter > diameter"):
        ec.press_fit(20, 0.01, 0.03, 18, 25)


def test_fit_calc_tool_with_press_fit():
    tool = build_registry().get("fit_calc")
    out = tool.func(None, {"fit": "H7/s6", "size": 30, "hub_outer_diameter": 60, "length": 30, "friction": 0.12,
                           "rz_um": 0})
    assert out["kind"] == "interference" and out["press_fit"]["holding_torque_nm"] > 100
    with pytest.raises(ToolError, match="clearance fit"):
        tool.func(None, {"fit": "H7/g6", "size": 30, "hub_outer_diameter": 60, "length": 30, "friction": 0.12,
                         "rz_um": 0})
    with pytest.raises(ToolError, match="both"):
        tool.func(None, {"fit": "H7/s6", "size": 30, "length": 30, "friction": 0.12, "rz_um": 0})


def test_tolerance_stack():
    dims = [{"name": "housing", "nominal": 50, "tolerance": 0.1},
            {"name": "part A", "nominal": 24.9, "upper": 0, "lower": -0.05, "direction": "-"},
            {"name": "part B", "nominal": 24.9, "upper": 0, "lower": -0.05, "direction": "-"}]
    out = ec.tolerance_stack(dims, required_min=0.05, required_max=0.4)
    assert out["nominal"] == 0.2 and out["mean"] == 0.25
    assert out["worst_case"] == {"min": 0.1, "max": 0.4, "tolerance": 0.15}
    assert out["rss"]["tolerance"] == pytest.approx(math.sqrt(0.01 + 2 * 0.025 ** 2), abs=1e-4)
    assert [c["worst_case_percent"] for c in out["contributions"]] == [66.7, 16.7, 16.7]
    assert out["requirement"]["worst_case_ok"] and out["requirement"]["rss_ok"]
    tight = ec.tolerance_stack(dims, required_min=0.2)
    assert not tight["requirement"]["worst_case_ok"]
    assert tight["requirement"]["expected_out_of_spec_percent"] == pytest.approx(
        100 * 0.5 * (1 + math.erf((0.2 - 0.25) / (0.10607 / 3) / math.sqrt(2))), abs=0.01)
    iso = ec.tolerance_stack([{"nominal": 20, "class": "H7"}, {"nominal": 20, "class": "g6", "direction": "-"}])
    assert iso["worst_case"]["min"] == 0.007 and iso["worst_case"]["max"] == 0.041
    with pytest.raises(ToolError, match="nominal"):
        ec.tolerance_stack([{"tolerance": 0.1}])


def test_bearing_life():
    out = ec.bearing_life(1200, 0, 1500, 13500)
    assert out["l10_million_revolutions"] == pytest.approx(11.25 ** 3, abs=0.01)
    assert out["l10_hours"] == pytest.approx(11.25 ** 3 * 1e6 / 90000, abs=1)
    axial = ec.bearing_life(1200, 500, 1500, 13500, 6550)
    assert axial["X"] == 0.56 and axial["Y"] == pytest.approx(1.594, abs=0.002)
    assert axial["equivalent_load_n"] == pytest.approx(0.56 * 1200 + 1.594 * 500, abs=1)
    light = ec.bearing_life(1200, 50, 1500, 13500, 6550)
    assert light["X"] == 1 and light["Y"] == 0  # Fa/Fr below e
    roller = ec.bearing_life(5000, 0, 1000, 50000, kind="roller", reliability=99, required_hours=5000)
    assert roller["l10_million_revolutions"] == pytest.approx(10 ** (10 / 3), rel=1e-3)
    assert roller["life_hours"] == pytest.approx(0.25 * roller["l10_hours"], abs=1)
    assert roller["ok"] and roller["required_dynamic_load_rating_n"] < 50000
    for kw, msg in (({"axial_load": 100}, "static load rating"), ({"reliability": 93}, "reliability")):
        with pytest.raises(ToolError, match=msg):
            ec.bearing_life(**dict({"radial_load": 1000, "axial_load": 0, "rpm": 100, "dynamic_load_rating": 9000},
                                   **kw))


def test_shaft_check():
    out = ec.shaft_check(20, torque_nm=50, bending_nm=30)
    I = math.pi * 20 ** 4 / 64
    sigma, tau = 30000 * 10 / I, 50000 * 10 / (2 * I)
    assert out["bending_stress_mpa"] == pytest.approx(sigma, abs=0.01)
    assert out["von_mises_mpa"] == pytest.approx(math.hypot(sigma, math.sqrt(3) * tau), abs=0.01)
    assert out["safety_factor"] == pytest.approx(235 / out["von_mises_mpa"], abs=0.01) and out["ok"]
    G = 210000 / 2.6
    assert out["twist_deg_per_m"] == pytest.approx(math.degrees(50000 / (G * 2 * I)) * 1000, abs=0.002)
    assert out["min_solid_diameter"] == pytest.approx(20 * (2 * out["von_mises_mpa"] / 235) ** (1 / 3), abs=0.02)
    hollow = ec.shaft_check(20, torque_nm=50, bore=10, length=500)
    assert hollow["shear_stress_mpa"] > out["shear_stress_mpa"] and "twist_deg" in hollow
    with pytest.raises(ToolError, match="torque, bending"):
        ec.shaft_check(20)


def test_keys():
    assert ec.key_size(25) == {"b": 8, "h": 7, "t1": 4.0, "t2": 3.3, "shaft_range": [22, 30]}
    assert ec.key_size(30)["b"] == 8 and ec.key_size(30.5)["b"] == 10
    out = ec.key_check(25, 60)
    assert out["key"] == "DIN 6885 A 8x7x38" and out["effective_length"] == 30
    assert out["pressure_mpa"] == pytest.approx(2000 * 60 / (25 * 3 * 30), abs=0.1) and out["ok"]
    assert out["min_length"] == pytest.approx(2000 * 60 / (25 * 3 * 100) + 8, abs=0.1)
    weak = ec.key_check(25, 200, length=30, hub="aluminium")
    assert not weak["ok"] and weak["allowable_pressure_mpa"] == 40
    assert ec.key_check(25, 60, form="B")["effective_length"] == 38
    for args, msg in (((5, 1), "over 6 up to 130"), ((25, 60, 6), "no straight part")):
        with pytest.raises(ToolError, match=msg):
            ec.key_check(*args)


def test_beams_and_sections():
    I, c, A = ec.section_props("rect_tube", width=20, height=20, wall=2)
    assert I == pytest.approx((20 * 20 ** 3 - 16 * 16 ** 3) / 12) and c == 10 and A == 144
    res = ec.beam("cantilever_point", 500, 100, I, c, 210000)
    assert res["max_deflection"] == pytest.approx(100 * 500 ** 3 / (3 * 210000 * I))
    assert res["max_stress"] == pytest.approx(100 * 500 * 10 / I)
    EI = 210000 * I
    assert ec.beam("simple_uniform", 1000, 500, I, c, 210000)["max_deflection"] == pytest.approx(
        5 * 500 * 1000 ** 3 / (384 * EI))
    off = ec.beam("simple_point", 1000, 500, I, c, 210000, position=250)
    assert off["max_moment_nmm"] == pytest.approx(500 * 250 * 750 / 1000)
    assert off["max_deflection"] == pytest.approx(500 * 250 * (1000 ** 2 - 250 ** 2) ** 1.5 / (9 * math.sqrt(3) * 1000 * EI))
    assert ec.beam("fixed_uniform", 1000, 500, I, c, 210000)["max_deflection"] == pytest.approx(500 * 1e9 / (384 * EI))
    assert ec.section_props("round", diameter=10)[0] == pytest.approx(math.pi * 10 ** 4 / 64)
    with pytest.raises(ToolError, match="inner_diameter"):
        ec.section_props("tube", diameter=10, inner_diameter=12)
    with pytest.raises(ToolError, match="middle"):
        ec.beam("fixed_point", 1000, 10, I, c, 210000, position=200)
    tool = build_registry().get("beam_calc")
    out = tool.func(None, {"case": "cantilever_point", "length": 500, "load": 100, "section": "rect_tube",
                           "width": 20, "height": 20, "wall": 2})
    assert out["max_deflection"] == pytest.approx(res["max_deflection"], abs=1e-4)
    assert out["deflection_ratio"] == "L/%d" % round(500 / res["max_deflection"]) and out["safety_factor"] > 3


def test_belt_drive():
    out = ec.belt_drive("GT2", 20, 60, center_distance=150, rpm=3000)
    assert out["pitch_diameters"] == [pytest.approx(40 / math.pi, abs=1e-3), pytest.approx(120 / math.pi, abs=1e-3)]
    assert out["belt_teeth"] == 191 and out["belt_length"] == 382
    L, _ = ec._belt_length(out["center_distance"], 40 / math.pi, 120 / math.pi)
    assert L == pytest.approx(382, abs=1e-3) and 150 < out["center_distance"] < 151
    assert out["ratio"] == 3 and out["output_rpm"] == 1000 and 9 < out["teeth_in_mesh_small"] < 10
    assert "warnings" not in out
    short = ec.belt_drive("GT2", 12, 60, belt_teeth=100)
    assert any("teeth in mesh" in w or "little wrap" in w for w in short["warnings"])
    with pytest.raises(ToolError, match="too short"):
        ec.belt_drive("GT2", 20, 60, belt_teeth=40)
    with pytest.raises(ToolError, match="center_distance or belt_teeth"):
        ec.belt_drive("GT2", 20, 60)


def test_registry():
    reg = build_registry()
    for name in ("fit_calc", "tolerance_stack", "bearing_life", "shaft_check", "beam_calc", "belt_drive"):
        assert not reg.get(name).mutates
    assert reg.get("key_check").mutates
    out = reg.get("key_check").func(None, {"diameter": 25, "torque_nm": 60, "hub": "steel", "form": "A",
                                           "angle": 0})
    assert out["width"] == 8 and "keyway" not in out


def test_engineering_group_waits_for_load_tools():
    from openfillet.agent.toolsets import GROUPS, ON_REQUEST, group_of

    assert "engineering" in ON_REQUEST and group_of("key_check") == "engineering"
    assert set(GROUPS["engineering"][1]) == {"fit_calc", "tolerance_stack", "bearing_life", "shaft_check",
                                             "fatigue_check", "key_check", "beam_calc", "belt_drive",
                                             "extension_spring", "torsion_spring"}
