"""Power transmission parts: helical and internal gears, timing pulleys, sprockets, collars, retaining rings and
spline shafts (specs and mesh maths; no FreeCAD needed)."""

import math

import pytest

from openfillet.tools import ToolError, build_registry
from openfillet.tools import drive_parts as dp
from openfillet.tools import part_tables as pt
from openfillet.tools import standard_parts as sp


def spec(**a):
    return sp.part_spec(a)


def test_helical_gear_dimensions():
    g = spec(type="helical_gear", module=2, teeth=20, helix_angle=15)
    mt = 2 / math.cos(math.radians(15))
    assert g["transverse_module"] == pytest.approx(mt) and g["pitch_diameter"] == pytest.approx(20 * mt)
    assert g["tip_diameter"] == pytest.approx(20 * mt + 4) and g["root_diameter"] == pytest.approx(20 * mt - 5)
    assert g["transverse_pressure_angle"] == pytest.approx(math.degrees(math.atan(math.tan(math.radians(20))
                                                                                  / math.cos(math.radians(15)))))
    assert g["lead"] == pytest.approx(math.pi * 20 * mt / math.tan(math.radians(15)))
    assert g["designation"] == "Helical gear mn2 z20 15deg RH" and g["face_width"] == 20
    assert spec(type="helical_gear", module=2, teeth=20, helix_angle=15, hand="left")["designation"].endswith("LH")
    assert "undercut_warning" in spec(type="helical_gear", module=1, teeth=10, helix_angle=20)
    for bad, msg in (({"helix_angle": 0}, "over 0"), ({"helix_angle": 50}, "45"), ({"hand": "up"}, "right or left"),
                     ({"helix_angle": None}, "helix_angle")):
        with pytest.raises(ToolError, match=msg):
            spec(**dict({"type": "helical_gear", "module": 2, "teeth": 20, "helix_angle": 15}, **bad))


def test_internal_gear_dimensions():
    g = spec(type="internal_gear", module=1, teeth=60)
    assert g["tip_diameter"] == 58 and g["root_diameter"] == 62.5 and g["outer_diameter"] == 68.5
    small = spec(type="internal_gear", module=2, teeth=24)
    assert small["tip_diameter"] == pytest.approx(small["base_diameter"] * 1.0005) and "trimmed" in small["note"]
    cut = dp.internal_cutter(g)
    assert cut["tip_diameter"] == 62.5 and cut["root_diameter"] == 58 and cut["backlash"] == 0
    with pytest.raises(ToolError, match="20 teeth"):
        spec(type="internal_gear", module=1, teeth=18)
    with pytest.raises(ToolError, match="outer_diameter"):
        spec(type="internal_gear", module=1, teeth=60, outer_diameter=63)


def test_mesh_gears():
    a = spec(type="helical_gear", module=2, teeth=20, helix_angle=15)
    b = spec(type="helical_gear", module=2, teeth=31, helix_angle=15, hand="left")
    dist, theta = dp.mesh_gears(a, b, 0)
    assert dist == pytest.approx(2 / math.cos(math.radians(15)) * 51 / 2)
    assert (dist, theta) == pytest.approx(pt.mesh_placement(dp.transverse(a), dp.transverse(b), 0))
    with pytest.raises(ValueError, match="opposite hands"):
        dp.mesh_gears(a, spec(type="helical_gear", module=2, teeth=31, helix_angle=15), 0)
    with pytest.raises(ValueError, match="only with a helical"):
        dp.mesh_gears(a, pt.gear_spec(2, 30), 0)
    ring, pinion = spec(type="internal_gear", module=1, teeth=60), pt.gear_spec(1, 20)
    dist, theta = dp.mesh_gears(ring, pinion, 0)
    assert dist == 20 and theta == pytest.approx(0)  # a ring space on +X, a pinion tooth pointing into it
    dist, theta = dp.mesh_gears(ring, pinion, 3)  # 3 deg = half a ring pitch: the pinion turns half its pitch back
    assert theta == pytest.approx((3 - 0.5 * 18) % 360)
    dist, theta = dp.mesh_gears(pinion, ring, 0)  # a ring around a pinion: its space faces the pinion's tooth at 180
    assert dist == 20 and theta == pytest.approx(180)
    with pytest.raises(ValueError, match="10 teeth more"):
        dp.mesh_gears(ring, pt.gear_spec(1, 55), 0)


def test_timing_pulley():
    p = spec(type="timing_pulley", profile="GT2", teeth=20)
    assert p["pitch_diameter"] == pytest.approx(40 / math.pi) and p["outer_diameter"] == pytest.approx(40 / math.pi - 0.508)
    assert p["flange_diameter"] > p["outer_diameter"] and p["face_width"] == 7
    assert "flange_diameter" not in spec(type="timing_pulley", profile="htd-5m", teeth=24, flanges=False)
    assert "at least 12" in spec(type="timing_pulley", profile="GT2", teeth=10)["note"]
    hub = spec(type="timing_pulley", profile="GT2", teeth=20, bore=5, hub_diameter=16, hub_length=7, set_screw="M3")
    assert hub["set_screw"] == "M3" and hub["set_screw_drill"] == 2.5
    for bad, msg in (({"profile": "V"}, "profile"), ({"teeth": 6}, "8 teeth"), ({"bore": 11}, "no rim"),
                     ({"set_screw": "M3"}, "hub_diameter")):
        with pytest.raises(ToolError, match=msg):
            spec(**dict({"type": "timing_pulley", "profile": "GT2", "teeth": 20}, **bad))


def test_sprocket_iso_606():
    s = spec(type="sprocket", size="08B", teeth=17)
    p, d1 = 12.7, 8.51
    d = p / math.sin(math.pi / 17)
    assert s["pitch_diameter"] == pytest.approx(d)
    assert s["root_diameter"] == pytest.approx(d - 2 * (0.505 * d1 + 0.069 * d1 ** (1 / 3)))
    assert s["tip_diameter"] == pytest.approx((d + 1.25 * p - d1 + d + p * (1 - 1.6 / 17) - d1) / 2)
    assert s["face_width"] == pytest.approx(0.93 * 7.75) and s["designation"] == "Sprocket 08B z17"
    assert spec(type="sprocket", size="ANSI 40", teeth=20)["pitch"] == 12.7
    assert "17 or more" in spec(type="sprocket", size="25", teeth=12)["note"]
    for bad, msg in (({"size": "99"}, "chain"), ({"teeth": 8}, "9 to 150")):
        with pytest.raises(ToolError, match=msg):
            spec(**dict({"type": "sprocket", "size": "08B", "teeth": 17}, **bad))


def test_set_screw_on_gears():
    g = spec(type="spur_gear", module=2, teeth=20, bore=8, hub_diameter=24, hub_length=10, set_screw="4")
    assert g["set_screw"] == "M4" and g["set_screw_drill"] == 3.3
    with pytest.raises(ToolError, match="through a hub"):
        spec(type="spur_gear", module=2, teeth=20, set_screw="M4")
    with pytest.raises(ToolError, match="too thin"):
        spec(type="spur_gear", module=2, teeth=20, bore=20, hub_diameter=24, hub_length=10, set_screw="M5")
    with pytest.raises(ToolError, match="unknown set screw"):
        spec(type="spur_gear", module=2, teeth=20, bore=8, hub_diameter=24, hub_length=10, set_screw="1/4-20")


def test_collars_rings_and_splines():
    c = spec(type="shaft_collar", size="20")
    assert (c["outer_diameter"], c["width"], c["set_screw"]) == (32, 14, "M6") and c["designation"] == "DIN 705 A 20x32x14"
    ext = spec(type="external_retaining_ring", size="20")
    assert ext["groove_diameter"] == 19 and ext["groove_depth"] == 0.5 and ext["inner_diameter"] == 18.5
    internal = spec(type="internal_retaining_ring", size=42)
    assert internal["outer_diameter"] == 45.5 and internal["groove_diameter"] == 44.5 and internal["bore_diameter"] == 42
    sh = spec(type="spline_shaft", size="8x32x38", length=60)
    assert (sh["splines"], sh["inner_diameter"], sh["outer_diameter"], sh["spline_width"]) == (8, 32, 38, 6)
    assert sh["series"] == "medium" and spec(type="spline_shaft", size="6x23x26")["length"] == 78
    for a, msg in (({"type": "shaft_collar", "size": "21"}, "sizes"), ({"type": "internal_retaining_ring"}, "size"),
                   ({"type": "spline_shaft", "size": "6x20x24"}, "ISO 14")):
        with pytest.raises(ToolError, match=msg):
            spec(**a)


def test_tool_schema_lists_the_new_types():
    tool = build_registry().get("add_standard_part")
    props = tool.parameters["properties"]
    assert set(pt.DRIVE_TYPES) <= set(props["type"]["enum"])
    assert {"helix_angle", "hand", "profile", "flanges", "set_screw", "outer_diameter"} <= set(props)
    assert set(props["profile"]["enum"]) == set(dp.PULLEYS)


def test_every_new_part_has_a_price():
    from openfillet.tools import costing

    for a in ({"type": "helical_gear", "module": 2, "teeth": 20, "helix_angle": 15},
              {"type": "internal_gear", "module": 1, "teeth": 60}, {"type": "timing_pulley", "profile": "GT2", "teeth": 20},
              {"type": "sprocket", "size": "08B", "teeth": 17}, {"type": "shaft_collar", "size": "20"},
              {"type": "external_retaining_ring", "size": "20"}, {"type": "internal_retaining_ring", "size": "42"},
              {"type": "spline_shaft", "size": "6x23x26"}):
        price = costing.bought_price(spec(**a))
        assert price and 0.03 < price < 60, (a, price)
    assert costing.bought_price(spec(type="timing_pulley", profile="GT2", teeth=20)) == pytest.approx(
        3 + 0.08 * 40 / math.pi, abs=0.01)
