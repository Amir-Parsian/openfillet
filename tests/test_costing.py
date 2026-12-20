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
    for m in mat.MATERIALS:
        assert costing.price_per_kg(m.key, m.category) == costing.PRICE_PER_KG[m.key] > 0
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
