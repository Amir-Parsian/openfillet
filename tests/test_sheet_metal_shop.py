"""Sheet metal shop numbers: gauges, bend table interpolation, springback, press brake force, bend
order, grain direction, the blank and nesting, the setup sheet and the cutout checks (no FreeCAD)."""

import pytest

from openfillet.tools import ToolError, build_registry
from openfillet.tools import sheet_metal as sm
from openfillet.tools import sheet_metal_shop as shop
from openfillet.tools.materials import find_material
from openfillet.tools.sheet_metal_tools import shop_data


def make(**desc):
    desc.setdefault("thickness", 2)
    desc.setdefault("base", {"width": 50, "length": 40})
    return sm.plan(sm.normalize(desc))


# ----------------------------------------------------------------------------------------------
# gauges
# ----------------------------------------------------------------------------------------------

def test_gauge_tables_and_systems():
    assert shop.gauge_thickness(16, "steel") == pytest.approx(1.519)  # 0.0598 in
    assert shop.gauge_thickness(16, "stainless") == pytest.approx(1.5875, abs=1e-3)
    assert shop.gauge_thickness(16, "galvanized") == pytest.approx(1.613, abs=1e-3)
    assert shop.gauge_thickness(10, "aluminium") == pytest.approx(2.588, abs=1e-3)  # B&S 0.1019 in
    assert shop.gauge_thickness("18", "steel") == pytest.approx(1.214, abs=1e-3)
    assert shop.gauge_system("stainless 304") == "stainless" and shop.gauge_system("galvanised steel") == "galvanized"
    assert shop.gauge_system("aluminium 5052") == "aluminium" and shop.gauge_system("brass") == "aluminium"
    assert shop.gauge_system("mild steel") == shop.gauge_system(None) == "steel"
    assert shop.gauge_system(None, "hard") == "stainless"
    for bad, msg in ((27, "no gauge 27"), (16.5, "whole number"), ("x", "gauge number"), (40, "from 0 to 30")):
        with pytest.raises(ToolError, match=msg):
            shop.gauge_thickness(bad, "aluminium" if bad == 40 else "steel")


def test_gauge_in_the_description_follows_the_material():
    desc = sm.normalize({"gauge": 16, "material": "stainless 304", "base": {"width": 50, "length": 40}})
    assert desc["thickness"] == pytest.approx(1.5875, abs=1e-3) and desc["gauge"] == 16
    steel = sm.normalize(dict(desc, material="mild steel", material_class=None))
    assert steel["thickness"] == pytest.approx(1.519)
    forced = sm.normalize(dict(desc, gauge_system="galvanized"))
    assert forced["thickness"] == pytest.approx(1.613, abs=1e-3) and forced["gauge_system"] == "galvanized"
    # a thickness given later replaces the gauge
    new, changed = sm.apply_edit(desc, {"thickness": 2.0})
    assert "gauge" not in new and sm.normalize(new)["thickness"] == 2.0 and "thickness" in changed
    new, _ = sm.apply_edit(desc, {"gauge": 14})
    assert sm.normalize(new)["thickness"] == pytest.approx(1.984, abs=1e-3)
    # both in one call: neither is dropped silently
    with pytest.raises(ToolError, match="thickness or gauge, not both"):
        sm.apply_edit(desc, {"thickness": 2.0, "gauge": 14})
    with pytest.raises(ToolError, match="thickness or gauge, not both"):
        sm.check_thickness_or_gauge({"thickness": 2.0, "gauge": 16})
    sm.check_thickness_or_gauge({"gauge": 16})


# ----------------------------------------------------------------------------------------------
# bend table
# ----------------------------------------------------------------------------------------------

def test_bend_table_is_interpolated_between_rows():
    table = [[2, 2, 0.40], [2, 6, 0.48], [1, 1, 0.35]]
    p = make(bend_table=table, flanges=[{"edge": "front", "height": 20, "radius": 4}])
    assert p.bends[0].k == pytest.approx(0.44)
    assert "interpolated by radius between 2 and 6" in p.bends[0].k_source
    exact = make(bend_table=table, flanges=[{"edge": "front", "height": 20, "radius": 2}])
    assert exact.bends[0].k == pytest.approx(0.40) and exact.bends[0].k_source == "bend table"
    outside = make(bend_table=table, flanges=[{"edge": "front", "height": 20, "radius": 8}])
    assert outside.bends[0].k_source.startswith("chart") and "outside its range" in outside.notes[0]
    # rows of other thicknesses: by R/t
    p3 = make(thickness=3, bend_table=[[1, 1, 0.35], [2, 4, 0.45]], flanges=[{"edge": "front", "height": 25,
                                                                              "radius": 4.5}])
    assert p3.bends[0].k == pytest.approx(0.40) and "R/t between 1 and 2" in p3.bends[0].k_source
    assert shop.interpolate_k([{"thickness": 2, "radius": 2, "k_factor": 0.4}], 2, 3, lambda r: r["k_factor"]) is None
    # outside the rows of its own thickness, but between others by R/t
    rows = [{"thickness": a, "radius": b, "k_factor": c} for a, b, c in
            ([2, 1, 0.38], [2, 2, 0.40], [1, 3, 0.45], [3, 12, 0.47])]
    k, source = shop.interpolate_k(rows, 2, 7, lambda r: r["k_factor"])
    assert k == pytest.approx(0.46) and "R/t between 3 and 4" in source


# ----------------------------------------------------------------------------------------------
# springback and press brake
# ----------------------------------------------------------------------------------------------

def test_springback_follows_the_formula():
    sb = shop.springback(90.0, 10.0, 1.0, 70.3, 193.0)
    ri, t = sb["radius_under_load"], 1.0
    x = ri * 193.0 / (70300.0 * t)
    assert ri / (4 * x ** 3 - 3 * x + 1) == pytest.approx(10.0, rel=1e-6)  # springs back to the drawn radius
    assert sb["factor"] == pytest.approx((ri + 0.5) / 10.5)
    assert sb["bend_to"] == pytest.approx(90.0 / sb["factor"]) and 6 < sb["springback"] < 9
    steel = shop.springback(90.0, 2.0, 2.0, 205.0, 240.0)
    assert 0 < steel["springback"] < 0.5  # tight radius in steel: little
    assert shop.springback(45.0, 10.0, 1.0, 70.3, 193.0)["springback"] == pytest.approx(sb["springback"] / 2)
    assert sb["air_bendable"] is True


def test_springback_past_180_degrees_is_not_air_bent():
    # 0.5 mm aluminium at large radii: the bend springs back so far that no air bend reaches it
    for radius in (80.0, 200.0, 1000.0):
        sb = shop.springback(90.0, radius, 0.5, 70.3, 193.0)
        assert sb["air_bendable"] is False and sb["bend_to"] > 180
        x = sb["radius_under_load"] * 193.0 / (70300.0 * 0.5)
        assert x < 0.5 and sb["radius_under_load"] / (4 * x ** 3 - 3 * x + 1) == pytest.approx(radius, rel=1e-6)
    p = make(thickness=0.5, material="aluminium", flanges=[{"edge": "front", "height": 150, "radius": 80}])
    rows, _ = shop.press_brake(p.bends, p.t, shop.bending_properties("soft"))
    assert rows[0]["bend_to_deg"] is None and "too far to air bend" in rows[0]["press_note"]


def test_die_and_force():
    assert [shop.v_die(t) for t in (0.8, 1.0, 2.0, 3.0, 5.0, 10.0)] == [4.0, 8.0, 16.0, 25.0, 50.0, 125.0]
    assert shop.bend_force_kn(2.0, 1000.0, 16.0, 380.0) == pytest.approx(134.9)
    p = make(flanges=[{"edge": "front", "height": 20}, {"edge": "left", "height": 20, "type": "flange"}])
    rows, summary = shop.press_brake(p.bends, p.t, shop.bending_properties("medium"))
    assert summary["v_die_mm"] == 16 and summary["min_flange_mm"] == pytest.approx(11.2)
    assert summary["force_per_metre_kn"] == pytest.approx(134.9, abs=0.1)
    f1 = next(r for r in rows if r["id"] == "F1")
    assert f1["force_kn"] == pytest.approx(134.9 * p.bends[0].span / 1000.0, abs=0.01)
    assert f1["bend_to_deg"] > 90 and summary["max_force_kn"] == max(r["force_kn"] for r in rows)
    hem = make(flanges=[{"edge": "front", "type": "hem", "height": 10}])
    rows, _ = shop.press_brake(hem.bends, hem.t, shop.bending_properties("medium"))
    assert rows[0]["bend_to_deg"] is None and "flatten" in rows[0]["press_note"]


def test_material_numbers_come_from_the_table_where_known():
    props = shop.bending_properties("hard", find_material("304").material)
    assert props["youngs_modulus_gpa"] == 193 and props["yield_strength_mpa"] == 215
    assert props["tensile_strength_mpa"] == 505 and props["source"] == "Stainless steel 304"  # all the table's own
    mdf = shop.bending_properties("medium", find_material("MDF").material)  # nothing but its density
    assert mdf["tensile_strength_mpa"] == 380 and mdf["density"] == 750 and "typical" in mdf["source"]
    given = shop.bending_properties("medium", None, 450)
    assert given["tensile_strength_mpa"] == 450 and "given" in given["source"]
    assert shop.bending_properties("soft")["density"] == 2680


# ----------------------------------------------------------------------------------------------
# bend order, grain
# ----------------------------------------------------------------------------------------------

def test_bend_order_puts_lips_first_and_short_bends_before_long():
    p = make(base={"width": 50, "length": 100},
             flanges=[{"edge": "left", "height": 30}, {"edge": "right", "height": 30},
                      {"edge": "F1", "height": 10}, {"edge": "F2", "height": 10},
                      {"edge": "front", "height": 15, "offset_start": 8, "offset_end": 8}])
    order = shop.bend_order(p.bends, p.flanges)
    ids = [o["bend"] for o in order]
    assert set(ids[:2]) == {"F3", "F4"} and ids.index("F5") < ids.index("F1")  # lips, then the short front
    assert "while F1 is still flat" in order[0]["why"] or "while F2 is still flat" in order[0]["why"]
    assert [o["step"] for o in order] == [1, 2, 3, 4, 5]


def test_grain_relation_and_check():
    assert shop.angle_to_grain(((0, 0), (10, 0)), "x") == pytest.approx(0)
    assert shop.angle_to_grain(((0, 0), (10, 0)), "y") == pytest.approx(90)
    assert shop.angle_to_grain(((0, 0), (-10, -10)), "x") == pytest.approx(45)
    assert shop.grain_relation(10) == "along the grain" and shop.grain_relation(80) == "across the grain"
    assert shop.grain_relation(45) == "at 45 degrees to the grain"
    p = make(grain="x", flanges=[{"edge": "front", "height": 20}, {"edge": "left", "height": 20, "radius": 5}])
    issues, checks = sm.design_checks(p)
    grain = [i for i in issues if i["check"] == "grain_direction"]
    assert [i["feature"] for i in grain] == ["F1"] and grain[0]["severity"] == "warning"  # R = t: tight
    assert next(c for c in checks if c["check"] == "grain_direction")["status"] == "warn"
    soft = make(grain="x", material_class="soft", bend_radius=5, flanges=[{"edge": "front", "height": 20}])
    assert [i["severity"] for i in sm.design_checks(soft)[0] if i["check"] == "grain_direction"] == ["info"]
    with pytest.raises(ToolError, match="grain must be x or y"):
        make(grain="z")


# ----------------------------------------------------------------------------------------------
# blank, nesting, setup sheet
# ----------------------------------------------------------------------------------------------

def test_nesting_on_a_stock_sheet():
    n = shop.nest((100.0, 50.0), (2500.0, 1250.0))
    assert n == {"per_sheet": 506, "grid": [23, 22], "turned": False}
    assert shop.nest((50.0, 100.0), (2500.0, 1250.0))["turned"] is True
    assert shop.nest((50.0, 100.0), (2500.0, 1250.0), turned=False)["per_sheet"] == 495
    assert shop.nest((3000.0, 50.0), (2500.0, 1250.0))["per_sheet"] == 0
    b = shop.blank_summary((100.0, 50.0), 4500.0, 2.0, 7850.0)
    assert b["mass_kg"] == pytest.approx(4500 * 2 * 7850e-9, abs=1e-4) and b["per_sheet"] == 506
    assert b["material_used_percent"] == pytest.approx(100 * 506 * 4500 / (2500 * 1250.0), abs=0.1)
    assert "warning" in shop.blank_summary((3000.0, 50.0), 1.0, 2.0, 7850.0, [2500, 1250])
    assert "grain" in shop.blank_summary((100.0, 50.0), 4500.0, 2.0, 7850.0, grain="x")["note"]
    # the sheet's rolling direction is its length: the blank's grain goes along it, whichever fits more
    for grain, turned in (("x", False), ("y", True)):
        for size in ((100.0, 50.0), (50.0, 100.0)):
            assert shop.blank_summary(size, 4500.0, 2.0, 7850.0, grain=grain)["turned_on_sheet"] is turned
    with pytest.raises(ToolError, match="stock_sheet"):
        make(stock_sheet=[2500])


def test_shop_data_and_setup_sheet_rows():
    p = make(material="aluminium", flanges=[{"edge": "front", "height": 20}, {"edge": "F1", "height": 8}], grain="y")
    data = shop_data(p, None, (60.0, 70.0), 3500.0)
    assert data["blank"]["mass_kg"] == pytest.approx(3500 * 2 * 2680e-9, abs=1e-4)
    assert data["bend_extra"]["F1"]["to_grain"] == "across the grain"
    assert [o["bend"] for o in data["bend_order"]] == ["F2", "F1"]
    bends = [dict(b.describe(), **data["bend_extra"][b.id]) for b in p.bends]
    rows = shop.setup_rows(bends, data["bend_order"])
    assert [r[1] for r in rows] == ["F2", "F1"] and rows[0][0] == "1"
    # text a spreadsheet would run as a formula is written as text; numbers stay numbers
    risky = shop.setup_rows([{"id": "=HYPERLINK(\"x\")", "note": "@SUM(A1)", "springback_deg": -1.5}],
                            [{"bend": "=HYPERLINK(\"x\")"}])[0]
    col = shop.SETUP_COLUMNS.index
    assert risky[col("bend")] == "'=HYPERLINK(\"x\")" and risky[col("note")] == "'@SUM(A1)"
    assert risky[col("springback_deg")] == "-1.5"
    col = shop.SETUP_COLUMNS.index
    assert rows[1][col("direction")] == "UP" and float(rows[1][col("bend_to_deg")]) > 90
    assert rows[1][col("to_grain")] == "across the grain" and float(rows[1][col("length_mm")]) == 50


# ----------------------------------------------------------------------------------------------
# cutout checks
# ----------------------------------------------------------------------------------------------

def test_cutout_spacing_edge_and_width_checks():
    p = make(base={"width": 100, "length": 80},
             cutouts=[{"shape": "rect", "center": [30, 40], "width": 10, "height": 20},
                      {"shape": "slot", "center": [38.5, 40], "length": 20, "width": 1.5, "angle": 90},
                      {"shape": "rect", "center": [97, 40], "width": 4, "height": 10},
                      {"center": [70, 40], "diameter": 5}, {"center": [77, 40], "diameter": 5}])
    issues, checks = sm.design_checks(p)
    by = {}
    for i in issues:
        by.setdefault(i["check"], []).append(i)
    spacing = by["cutout_spacing"]
    assert [(i["feature"], round(i["value"], 2)) for i in spacing] == [("C1", 2.75)]  # two round holes: geometric
    assert [i["feature"] for i in by["cutout_edge_distance"]] == ["C3"] and by["cutout_edge_distance"][0]["value"] == \
        pytest.approx(1.0, abs=0.01)
    assert [i["feature"] for i in by["cutout_width"]] == ["C2"] and by["cutout_width"][0]["limit"] == 2
    status = {c["check"]: c["status"] for c in checks}
    assert status["cutout_spacing"] == status["cutout_edge_distance"] == status["cutout_width"] == "warn"


def test_new_parameters_are_offered():
    reg = build_registry()
    props = reg.get("sheet_metal").parameters["properties"]
    assert {"gauge", "gauge_system", "grain", "stock_sheet", "tensile_strength_mpa"} <= set(props)
    export = reg.get("export_flat_pattern").parameters["properties"]
    assert export["bend_layers"]["enum"] == ["single", "by_direction"] and ".csv" in export["path"]["description"]
