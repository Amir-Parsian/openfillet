"""Manufacturing cost estimates (costing.py): rates, prices, printing, milling and sheet metal arithmetic."""

import math

import pytest

from openfillet.agent import toolsets
from openfillet.slicing import results
from openfillet.tools import costing
from openfillet.tools import materials as mat


def _sum_check(out):
    per_part = sum(out["per_part_costs"].values())
    fixed = sum(out["per_batch_costs"].values())
    for b in out["batches"]:
        slack = 0.005 * (len(out["per_part_costs"]) * b["quantity"] + len(out["per_batch_costs"])) + 0.01
        assert b["total"] == pytest.approx(fixed + b["quantity"] * per_part, abs=slack)
        assert b["setup_share_per_part"] == pytest.approx(fixed / b["quantity"], abs=0.01)
    per = [b["per_part"] for b in out["batches"]]
    assert per == sorted(per, reverse=True)


def test_every_table_material_has_a_price():
    # a material is priced by its own entry, else by its category's typical price; the categories with
    # neither make the estimate ask for price_per_kg
    unpriced = {"nickel alloy", "magnesium", "zinc", "metal", "elastomer", "composite", "ceramic", "concrete"}
    for m in mat.MATERIALS:
        price = costing.price_per_kg(m.key, m.category)
        if m.category in unpriced:
            assert price is None, m.name
        else:
            assert price == costing.PRICE_PER_KG.get(m.key, costing.PRICE_BY_CATEGORY[m.category]) > 0, m.name
    assert set(costing.PRICE_PER_KG) <= set(mat.BY_KEY)
    assert unpriced | set(costing.PRICE_BY_CATEGORY) == {m.category for m in mat.MATERIALS}
    assert costing.price_per_kg(None, "Aluminium") == costing.PRICE_BY_CATEGORY["aluminium"]
    assert costing.price_per_kg("unobtainium", "magic") is None
    # sanity: titanium dearer than stainless dearer than aluminium dearer than mild steel
    p = costing.PRICE_PER_KG
    assert p["ti-6al-4v"] > p["ss-316"] > p["al-6061-t6"] > p["steel-s235"]


def test_rates_and_quantities():
    r = costing.rates()
    assert r["machine_rate"] == costing.RATES["machine_rate"][0] and len(r) == len(costing.RATES)
    assert costing.rates({"machine_rate": "75"})["machine_rate"] == 75.0
    for bad in ({"nope": 1}, {"machine_rate": -1}, {"machine_rate": "fast"}):
        with pytest.raises(ValueError):
            costing.rates(bad)
    assert costing.quantities(None) == [1, 10, 100]
    assert costing.quantities([50, 5, 5.0]) == [5, 50]
    for bad in ([0], [2.5], [-3]):
        with pytest.raises(ValueError):
            costing.quantities(bad)
    for key, (value, text) in costing.RATES.items():
        assert value >= 0 and text  # documented


def test_machining_class():
    assert costing.machining_class("stainless steel") == "stainless steel"
    assert costing.machining_class(None, "Aluminium 7075") == "aluminium"
    assert costing.machining_class(None, "brass") == "copper alloy"
    assert costing.machining_class("plastic", "PEEK") == "plastic"
    assert costing.machining_class(None, "something odd") == "aluminium"
    # the library's other categories: the nearest class, not aluminium by default
    assert costing.machining_class("nickel alloy", "Inconel 718 (aged)") == "titanium"
    assert costing.machining_class("magnesium", "Magnesium AZ31B-H24") == "aluminium"
    assert costing.machining_class("metal", "Tungsten heavy alloy (90 % W)") == "steel"
    assert costing.machining_class("composite", "Glass-epoxy laminate G-10 / FR-4") == "plastic"
    for m in mat.MATERIALS:
        if m.category not in costing.NOT_MACHINED and m.category != "magnet":
            assert costing.machining_class(m.category, m.name) in costing.REMOVAL, m.name
    assert costing.compare_plan("nickel alloy", False)[0] == ["metal_printing", "cnc", "cnc_turning"]
    procs, skipped = costing.compare_plan("ceramic", False)
    assert procs == [] and all("ground" in s["reason"] for s in skipped if s["process"] != "sheet_metal")
    rates = [costing.REMOVAL[c][0] for c in ("aluminium", "steel", "stainless steel", "titanium")]
    assert rates == sorted(rates, reverse=True)


def test_fdm_uses_the_slicer_rough_model():
    r = costing.rates()
    out = costing.fdm(48000.0, 8800.0, 20.0, 1240.0, 22.0, r, [1, 10, 100])
    est = results.rough_estimate(48000.0, 8800.0, 20.0, support_volume=4800.0, density=1.24, price_per_kg=22.0)
    assert out["details"]["filament_g"] == pytest.approx(est["filament_g"], abs=0.1)
    assert out["per_part_costs"]["material"] == pytest.approx(est["filament_g"] / 1000 * 22.0, abs=0.01)
    assert out["per_part_costs"]["machine_time"] == pytest.approx(est["print_time_s"] / 3600 * 3.0, abs=0.01)
    assert out["per_batch_costs"] == {"setup": 10.0} and out["process"] == "fdm"
    assert "not a quote" in out["estimate_only"] and out["notes"]
    _sum_check(out)
    sliced = costing.fdm(48000.0, 8800.0, 20.0, 1240.0, 22.0, r, [1], print_time_h=3, filament_g=50)
    assert sliced["per_part_costs"]["material"] == 1.1 and sliced["per_part_costs"]["machine_time"] == 9.0
    assert sliced["details"]["basis"] == "slicer" and not sliced["notes"]
    half = costing.fdm(48000.0, 8800.0, 20.0, 1240.0, 22.0, r, [1], filament_g=50)
    assert half["details"]["basis"] == "slicer and rough model"
    denser = costing.fdm(48000.0, 8800.0, 20.0, 1240.0, 22.0, costing.rates({"infill_percent": 50}), [1])
    assert denser["details"]["filament_g"] > out["details"]["filament_g"]


def test_sla():
    r = costing.rates()
    out = costing.sla(10000.0, 30.0, r, [1, 10])
    assert out["details"]["layers"] == 600
    assert out["details"]["resin_g"] == pytest.approx(10000 * 1.1 * 1.15e-3, abs=0.051)  # rounded to 0.1 g
    assert out["per_part_costs"]["machine_time"] == pytest.approx(600 * 10 / 3600.0 * 5, abs=0.01)
    _sum_check(out)


def test_setup_summary():
    assert costing.setup_summary(["+Z"], 0.0)["count"] == 1
    assert costing.setup_summary([], 0.0)["count"] == 1
    s = costing.setup_summary(["+Z", "-Z"], 0.1)
    assert s["count"] == 3 and s["angled"]
    assert costing.setup_summary(["+Z"], 0.01)["count"] == 1  # below the threshold


def test_cnc():
    r = costing.rates()
    setups = costing.setup_summary(["+Z", "-Z"], 0.0)
    out = costing.cnc(40000.0, 8000.0, [60, 40, 20], 2700.0, 7.0, "aluminium", setups, r, [1, 10, 100])
    stock = 66 * 46 * 26
    d = out["details"]
    assert d["stock_mm"] == [66, 46, 26] and d["setups"] == 2
    assert d["removed_cm3"] == pytest.approx((stock - 40000) / 1000.0, abs=0.05)
    minutes = (stock - 40000) / 1000.0 / 25.0 + 8000 / 100.0 / 30.0
    assert d["cutting_minutes"] == pytest.approx(minutes, abs=0.051)  # rounded to 0.1 min
    assert out["per_part_costs"]["machine_time"] == pytest.approx((minutes + 2 * 2) / 60 * 60.0, abs=0.01)
    assert out["per_part_costs"]["material"] == pytest.approx(stock * 2.7e-6 * 7.0, abs=0.01)
    assert out["per_batch_costs"] == {"programming": 60.0, "setups": 80.0}
    _sum_check(out)
    steel = costing.cnc(40000.0, 8000.0, [60, 40, 20], 7850.0, 1.8, "steel", setups, r, [1])
    assert steel["details"]["cutting_minutes"] > d["cutting_minutes"] * 2
    hollow = costing.cnc(5000.0, 8000.0, [60, 40, 20], 2700.0, 7.0, "aluminium", setups, r, [1])
    assert any("cut away" in n for n in hollow["notes"])
    angled = costing.cnc(40000.0, 8000.0, [60, 40, 20], 2700.0, 7.0, "aluminium",
                         costing.setup_summary(["+Z"], 0.2), r, [1])
    assert angled["details"]["setups"] == 2 and any("4/5-axis" in n for n in angled["notes"])
    timed = costing.cnc(40000.0, 8000.0, [60, 40, 20], 2700.0, 7.0, "aluminium", setups, r, [1, 10],
                        machining_time_min=12.0)
    assert timed["details"]["cutting_minutes"] == 12.0 and timed["details"]["cutting_basis"] == "toolpaths"
    assert timed["per_part_costs"]["machine_time"] == pytest.approx((12 + 2 * 2) / 60 * 60.0, abs=0.01)
    assert timed["per_part_costs"]["material"] == out["per_part_costs"]["material"]
    assert any("from the toolpaths" in n for n in timed["notes"])
    assert d["cutting_basis"] == "removal and finishing rates"
    _sum_check(timed)


def test_laser_speed():
    assert costing.laser_speed(2.0, "steel") == 6000
    assert costing.laser_speed(2.5, "steel") == pytest.approx(5000)
    assert costing.laser_speed(2.0, "stainless steel") == pytest.approx(4800)
    assert costing.laser_speed(0.2, "steel") == 20000
    assert costing.laser_speed(40, "steel") == pytest.approx(200)
    speeds = [costing.laser_speed(t, "steel") for t in (0.5, 1, 3, 6, 12, 20, 30)]
    assert speeds == sorted(speeds, reverse=True)


def test_sheet_metal():
    r = costing.rates()
    out = costing.sheet_metal(600.0, 3, 4, 1, [150.0, 100.0], 2.0, 7850.0, 1.6, "steel", r, [1, 10, 100])
    d = out["details"]
    minutes = 600 / 6000.0 + 3 / 60.0
    assert d["cutting_minutes"] == pytest.approx(minutes, abs=0.005)
    assert out["per_part_costs"]["laser_time"] == pytest.approx(minutes / 60 * 90, abs=0.01)
    assert out["per_part_costs"]["bending"] == 2.0
    kg = 150 * 100 * 1.2 * 2 * 7.85e-6
    assert d["sheet_kg"] == pytest.approx(kg, abs=1e-3)
    assert out["per_part_costs"]["material"] == pytest.approx(kg * 1.6, abs=0.01)
    assert out["per_batch_costs"] == {"laser_setup": 20.0, "bend_setup": 30.0}
    _sum_check(out)
    flat = costing.sheet_metal(600.0, 1, 0, 0, [150.0, 100.0], 2.0, 7850.0, 1.6, "steel", r, [1])
    assert "bend_setup" not in flat["per_batch_costs"] and flat["per_part_costs"]["bending"] == 0
    two_angles = costing.sheet_metal(600.0, 1, 2, 2, [150.0, 100.0], 2.0, 7850.0, 1.6, "steel", r, [1])
    assert two_angles["per_batch_costs"]["bend_setup"] == 60.0
    odd = costing.sheet_metal(600.0, 1, 0, 0, [150.0, 100.0], 2.0, 1240.0, 22, "plastic", r, [1])
    assert any("mild steel" in n for n in odd["notes"])


def test_grouped_on_request():
    assert toolsets.group_of("estimate_cost") == "costing"
    assert "costing" in toolsets.ON_REQUEST
    assert math.isclose(costing.RATES["machine_rate"][0], 60.0)


def test_compare_plan():
    procs, skipped = costing.compare_plan("aluminium", False)
    assert procs == ["metal_printing", "cnc", "cnc_turning"]
    assert {s["process"] for s in skipped} == {"fdm", "sla", "sheet_metal", "injection_molding"}
    assert "die casting" in [s for s in skipped if s["process"] == "injection_molding"][0]["reason"]
    assert costing.compare_plan("steel", True)[0] == ["metal_printing", "cnc", "cnc_turning", "sheet_metal"]
    assert costing.compare_plan("plastic", False)[0] == ["fdm", "sla", "cnc", "cnc_turning", "injection_molding"]
    procs, skipped = costing.compare_plan("plastic", True)
    reasons = {x["process"]: x["reason"] for x in skipped}
    assert "sheet_metal" not in procs and reasons["sheet_metal"].startswith("sheet metal parts are metal")
    assert costing.compare_plan(None, True)[0] == ["fdm", "sla", "cnc", "cnc_turning", "injection_molding",
                                                   "sheet_metal"]
    assert costing.compare_plan("wood", False)[0] == ["cnc", "cnc_turning"]


def test_rank():
    r = costing.rates()
    a = {"batches": costing.batches(100.0, 2.0, [1, 100])}
    b = {"batches": costing.batches(10.0, 5.0, [1, 100])}
    out = costing.rank({"cnc": a, "fdm": b}, [1, 100])
    assert [x["cheapest"] for x in out] == ["fdm", "cnc"]
    assert out[0]["ranking"] == [{"process": "fdm", "per_part": 15.0, "total": 15.0},
                                 {"process": "cnc", "per_part": 102.0, "total": 102.0}]
    assert r["fit_seconds"] == 60


def test_bought_price():
    screw = {"type": "socket_head_cap_screw", "diameter": 5.0, "length": 16.0}
    assert costing.bought_price(screw) == pytest.approx(0.04 + 0.0012 * 5 * 16, abs=0.005)
    assert costing.bought_price(screw, "Stainless steel 304") == pytest.approx(2.5 * (0.04 + 0.0012 * 80), abs=0.01)
    assert costing.bought_price({"type": "hex_nut", "diameter": 8}) == pytest.approx(0.02 + 0.0015 * 64, abs=0.005)
    assert costing.bought_price({"type": "washer", "inner_diameter": 5.3}) == pytest.approx(0.027, abs=0.005)
    assert costing.bought_price({"type": "ball_bearing", "outer_diameter": 22}) == pytest.approx(2.21, abs=0.005)
    assert costing.bought_price({"type": "ball_bearing", "outer_diameter": 22}, "stainless") == 2.21  # not a fastener
    assert costing.bought_price({"type": "magnet", "diameter": 6, "height": 3}) == pytest.approx(0.14, abs=0.005)
    assert costing.bought_price({"type": "heat_set_insert", "outer_diameter": 4.6}) == pytest.approx(0.14, abs=0.005)
    assert costing.bought_price({"type": "dowel_pin", "diameter": 6, "length": 20}) == pytest.approx(0.23, abs=0.005)
    gear = costing.bought_price({"type": "spur_gear", "pitch_diameter": 30, "face_width": 10})
    assert gear == pytest.approx(4 + 0.04 * 3.14159 * 225 * 10 * 7.85e-3, abs=0.01)
    rack = costing.bought_price({"type": "rack", "length": 100, "face_width": 10, "height": 10})
    assert rack == pytest.approx(5 + 0.03 * 10000 * 7.85e-3, abs=0.01)
    assert costing.bought_price({"type": "tslot_profile", "size": "20x20", "length": 500}) == 5.5
    assert costing.bought_price({"type": "tslot_profile", "size": "45x45", "length": 500}) is None
    assert costing.bought_price({"type": "motor"}) is None
    # every standard part type has a rule
    from openfillet.tools import part_tables

    assert set(part_tables.PART_TYPES) <= set(costing.FASTENERS) | {"magnet", "ball_bearing", "spur_gear", "rack",
                                                                     "tslot_profile"} | set(part_tables.DRIVE_TYPES)


def test_assembly_batches():
    r = costing.rates({"assembly_rate": 36})
    assert costing.fit_seconds(r, "hex_nut") == 20 and costing.fit_seconds(r, None) == 60
    lines = [{"quantity": 2, "totals": {2: 50.0, 20: 140.0}}, {"quantity": 4, "unit_price": 0.5}]
    out = costing.assembly_batches(lines, 200.0, r, [1, 10])
    assert out[0] == {"assemblies": 1, "per_assembly": 54.0, "total": 54.0, "made_parts": 50.0, "bought_parts": 2.0,
                      "assembly_labour": 2.0}
    assert out[1]["total"] == 140 + 20 + 20 and out[1]["per_assembly"] == 18.0


def test_molding():
    r = costing.rates()
    out = costing.molding(20000.0, 4000.0, (80.0, 50.0), 11, 2.0, 0, 1050.0, 2.6, r, [100, 1000, 10000])
    d = out["details"]
    mould = 2000 + 0.06 * 230 * 200 + 70 * (30 + 0.8 * 11)
    assert d["mould_cost"] == pytest.approx(mould, abs=0.01) and out["per_batch_costs"]["mould"] == d["mould_cost"]
    assert d["cooling_s"] == 8.0 and d["cycle_s"] == 14.0 and d["clamp_t"] == 20.0
    assert d["press_rate"] == pytest.approx(30 + 0.12 * 20)
    shot = 20000 * 1e-3 * 1.05 * 1.1  # g, with 10 % runner
    assert d["shot_g"] == pytest.approx(shot, abs=0.05)
    assert out["per_part_costs"]["material"] == pytest.approx(shot / 1000 * 2.6, abs=0.005)
    assert out["per_part_costs"]["machine_time"] == pytest.approx(14 / 3600 * 32.4, abs=0.005)
    assert out["per_batch_costs"]["setup"] == 150
    _sum_check(out)
    # repeat batches: no mould
    assert out["repeat_batches"][0]["total"] == pytest.approx(150 + 100 * sum(out["per_part_costs"].values()), abs=0.6)
    assert out["repeat_batches"][0]["total"] == pytest.approx(out["batches"][0]["total"] - mould, abs=0.02)
    assert any("one-off" in n for n in out["notes"])
    # side actions, cavities, a thick wall
    two = costing.molding(20000.0, 4000.0, (80.0, 50.0), 11, 6.0, 2, 1050.0, 2.6, costing.rates({"cavities": 2}),
                          [1000], internal_undercuts=True)
    d2 = two["details"]
    assert d2["mould_cost"] == pytest.approx(2000 + 0.06 * 230 * 200 * 1.6 + 70 * (30 + 8.8) * 1.7 + 1500 * 2 * 2,
                                             abs=0.01)
    assert d2["clamp_t"] == 40.0 and d2["cooling_s"] == 72.0 and d2["shot_g"] == pytest.approx(2 * shot, abs=0.1)
    assert two["per_part_costs"]["machine_time"] == pytest.approx(78 / 2 / 3600 * (30 + 0.12 * 40), abs=0.005)
    text = " ".join(two["notes"])
    assert "2 side action" in text and "core the part out" in text and "internal" in text
    with pytest.raises(ValueError):
        costing.rates({"cavities": 1.5})
    with pytest.raises(ValueError):
        costing.rates({"cavities": 0})


def test_pellet_price_and_break_even():
    assert costing.pellet_price("abs") == 2.6 and costing.pellet_price("pa12") == 9.0
    assert costing.pellet_price(None) == costing.pellet_price("unknown") == costing.PELLET_PRICE_DEFAULT
    assert set(costing.PELLET_PRICE_PER_KG) <= set(costing.PRICE_PER_KG)
    mold = {"per_batch_costs": {"mould": 5000.0, "setup": 150.0}, "per_part_costs": {"material": 0.1, "machine_time": 0.1}}
    fdm = {"per_batch_costs": {"setup": 10.0}, "per_part_costs": {"material": 2.0, "machine_time": 3.0}}
    cnc = {"per_batch_costs": {"programming": 60.0}, "per_part_costs": {"machine_time": 0.1}}
    out = costing.break_even({"injection_molding": mold, "fdm": fdm, "cnc": cnc})
    q = out[0]["from_quantity"]
    assert out[0]["against"] == "fdm" and q == 1071  # (5150 - 10) / (5.0 - 0.2) = 1070.8
    assert 5150 + q * 0.2 <= 10 + q * 5.0 and 5150 + (q - 1) * 0.2 > 10 + (q - 1) * 5.0
    assert out[1] == {"against": "cnc", "from_quantity": None}  # never cheaper per part
    assert costing.break_even({"fdm": fdm}) == []


def test_drilling_and_tapping():
    r = costing.rates({"tap_seconds": 30})
    holes = [{"count": 4, "diameter": 5.5, "depth": 12.0, "head": True}, {"count": 2, "diameter": 5.0, "depth": 8.0}]
    out = costing.drilling(holes, 5, "steel", r)
    assert out["holes"] == 6 and out["tapped"] == 5 and out["feed_mm_min"] == 150
    seconds = 4 * (2 * 15 + 12 / 150 * 60) + 2 * (15 + 8 / 150 * 60) + 5 * 30
    assert out["minutes"] == pytest.approx(seconds / 60, abs=0.006)
    assert costing.drilling(holes, 99, "steel", r)["tapped"] == 6  # never more threads than holes
    rates = [costing.DRILL_FEED[c] for c in ("aluminium", "steel", "stainless steel", "titanium")]
    assert rates == sorted(rates, reverse=True) and set(costing.DRILL_FEED) == set(costing.REMOVAL)


def test_cnc_adds_drilling():
    r = costing.rates()
    setups = costing.setup_summary(["+Z"], 0.0)
    base = costing.cnc(40000.0, 8000.0, [60, 40, 20], 2700.0, 7.0, "aluminium", setups, r, [1])
    holes = costing.drilling([{"count": 4, "depth": 20.0}], 4, "aluminium", r)
    drilled = costing.cnc(40000.0, 8000.0, [60, 40, 20], 2700.0, 7.0, "aluminium", setups, r, [1], holes=holes)
    assert drilled["details"]["cutting_minutes"] == pytest.approx(base["details"]["cutting_minutes"] + holes["minutes"],
                                                                 abs=0.11)  # each rounded to 0.1 min
    assert drilled["details"]["drilling"]["tapped"] == 4 and "tap_seconds" in drilled["rates"]
    timed = costing.cnc(40000.0, 8000.0, [60, 40, 20], 2700.0, 7.0, "aluminium", setups, r, [1], machining_time_min=5.0, holes=holes)
    assert timed["details"]["cutting_minutes"] == 5.0 and any("drilling" in n for n in timed["notes"])


def test_finish():
    r = costing.rates()
    setups = costing.setup_summary(["+Z"], 0.0)
    out = costing.cnc(40000.0, 8000.0, [60, 40, 20], 2700.0, 7.0, "aluminium", setups, r, [1, 10])
    before = {b["quantity"]: b["total"] for b in out["batches"]}
    costing.finish(out, "anodize", 8000.0, "aluminium", [1, 10])
    assert out["per_part_costs"]["finish"] == pytest.approx(0.8 * 0.6, abs=0.005)
    assert out["per_batch_costs"]["finish_setup"] == 60.0
    after = {b["quantity"]: b["total"] for b in out["batches"]}
    assert after[10] == pytest.approx(before[10] + 60 + 10 * 0.48, abs=0.1)  # costs are rounded to cents
    assert out["details"]["finish"]["area_dm2"] == 0.8 and any("anodising" in n for n in out["notes"])
    with pytest.raises(ValueError):
        costing.finish(out, "anodize", 8000.0, "steel", [1])
    with pytest.raises(ValueError):
        costing.finish(out, "chrome", 8000.0, "steel", [1])
    own = costing.finish(costing.sla(1000.0, 10.0, r, [1]), "paint", 5000.0, "plastic", [1], price_per_dm2=2, setup=0)
    assert own["per_part_costs"]["finish"] == 1.0 and own["per_batch_costs"]["finish_setup"] == 0.0


def test_finish_keeps_the_mould_out_of_repeat_batches():
    r = costing.rates()
    out = costing.molding(10000.0, 2000.0, (50, 40), 20, 2.0, 0, 1050.0, 2.6, r, [100, 1000])
    costing.finish(out, "paint", 3000.0, "plastic", [100, 1000])
    rep = {b["quantity"]: b["total"] for b in out["repeat_batches"]}
    part = sum(out["per_part_costs"].values())
    assert rep[100] == pytest.approx(150 + 40 + 100 * part, abs=0.02)


def test_price_breaks():
    assert costing.price_break("hex_nut", 1) == 1.0 and costing.price_break("hex_nut", 99) == 1.0
    assert costing.price_break("hex_nut", 100) == 0.7 and costing.price_break("washer", 20000) == 0.3
    assert costing.price_break("ball_bearing", 10) == 0.9 and costing.price_break(None, 5000) == 0.7
    lines = [{"quantity": 4, "unit_price": 0.1, "unit_prices": {1: 0.1, 100: 0.045}},
             {"quantity": 1, "unit_price": 5.0}]  # a given price: no breaks
    b = costing.assembly_batches(lines, 0.0, costing.rates(), [1, 100])
    assert b[0]["bought_parts"] == pytest.approx(0.4 + 5.0) and b[1]["bought_parts"] == pytest.approx(18 + 500)


def test_shop_file_is_checked():
    out = costing.shop({"currency": " CHF ", "rates": {"machine_rate": "85"}, "prices_per_kg": {"Aluminium 6082": 9},
                        "note": "Workshop B"})
    assert out == {"currency": "CHF", "rates": {"machine_rate": 85.0}, "prices_per_kg": {"Aluminium 6082": 9.0},
                   "note": "Workshop B"}
    assert costing.shop({}) == {"rates": {}, "prices_per_kg": {}}
    for bad in ([], {"rates": {"nope": 1}}, {"rates": {"machine_rate": -1}}, {"prices_per_kg": {"PLA": "cheap"}},
                {"prices_per_kg": {"PLA": -2}}, {"currency": 5}, {"colour": "red"}, {"rates": [1]}):
        with pytest.raises(ValueError):
            costing.shop(bad)


def test_nest():
    out = costing.nest([(100, 50)] * 10, 1250, 2500, 5)  # one row of ten, 50 mm deep
    assert out["sheets"] == 1 and out["last_sheet_used_mm"] == 60 and out["charged_mm2"] == 1250 * 60
    assert out["utilisation"] == pytest.approx(50000 / 75000, abs=1e-3)
    big = costing.nest([(1000, 1200)] * 3, 1250, 2500, 5)  # turned to lie 1200 across, two rows a sheet
    assert big["sheets"] == 2 and big["last_sheet_used_mm"] == 1010
    assert big["charged_mm2"] == 1250 * 2500 + 1250 * 1010
    long = costing.nest([(1240, 1500)], 1250, 2500, 5)  # too wide across: it lies along the sheet
    assert long["sheets"] == 1 and long["last_sheet_used_mm"] == 1510
    with pytest.raises(ValueError):
        costing.nest([(3000, 1300)], 1250, 2500, 5)


def test_metal_printing():
    r = costing.rates()
    out = costing.metal_print(10000.0, 40.0, 8000.0, 50.0, r, [1, 10])
    d = out["details"]
    melted = 10000 * 1.3
    assert d["layers"] == 1000 and d["powder_kg"] == pytest.approx(melted * 8e-6, abs=1e-3)
    hours = melted / 1000 / 12 + 1000 * 8 / 3600
    assert d["print_time_h"] == pytest.approx(hours, abs=0.01)
    assert out["per_part_costs"]["machine_time"] == pytest.approx(hours * 80, abs=0.01)
    assert out["per_part_costs"]["post_processing"] == 25 and out["per_batch_costs"] == {"setup": 150.0}
    assert costing.powder_price("ti-6al-4v", None) == 300 and costing.powder_price(None, "aluminium") == 70
    assert costing.powder_price(None, "wood") is None
    _, skipped = costing.compare_plan("plastic", False)
    assert "metal_printing" in {s["process"] for s in skipped}


def test_markup():
    r = costing.rates()
    out = costing.sla(10000.0, 20.0, r, [1, 10])
    cost = {b["quantity"]: b["total"] for b in out["batches"]}
    assert costing.markup(out, 0, [1, 10]) is out and "markup" not in out["per_part_costs"]
    costing.markup(out, 25, [1, 10])
    priced = {b["quantity"]: b["total"] for b in out["batches"]}
    assert priced[10] == pytest.approx(cost[10] * 1.25, abs=0.1) and any("25 %" in n for n in out["notes"])
    mould = costing.molding(10000.0, 2000.0, (50, 40), 20, 2.0, 0, 1050.0, 2.6, r, [100])
    before = mould["repeat_batches"][0]["total"]
    costing.markup(mould, 10, [100])
    assert mould["repeat_batches"][0]["total"] == pytest.approx(before * 1.1, abs=1.0)  # cent-rounded part costs, x100
    rows = costing.assembly_markup([{"assemblies": 10, "total": 200.0, "per_assembly": 20.0}], 20)
    assert rows[0] == {"assemblies": 10, "total": 240.0, "per_assembly": 24.0, "markup": 40.0}
