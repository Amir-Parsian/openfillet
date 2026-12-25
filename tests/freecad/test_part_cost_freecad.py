"""estimate_cost with real FreeCAD geometry: printing, milling (setups from reachability) and sheet metal."""

import math

import pytest

from openfillet.tools import costing


def approx(x, rel=1e-3, abs=None):
    return pytest.approx(x, rel=rel, abs=abs)


def _batch(out, q):
    return next(b for b in out["batches"] if b["quantity"] == q)


def _check_totals(out):
    per_part = sum(out["per_part_costs"].values())
    fixed = sum(out["per_batch_costs"].values())
    for b in out["batches"]:
        rounding = 0.005 * (len(out["per_part_costs"]) * b["quantity"] + len(out["per_batch_costs"])) + 0.01
        assert b["total"] == approx(fixed + b["quantity"] * per_part, abs=rounding)
        assert b["per_part"] == approx(b["total"] / b["quantity"], abs=0.01)
    totals = [b["per_part"] for b in out["batches"]]
    assert totals == sorted(totals, reverse=True)  # larger batches cost less per part
    assert "not a quote" in out["estimate_only"]


def _block(run, label="Block", material=None):
    run("create_primitive", kind="box", length=60, width=40, height=20, label=label)
    if material:
        run("set_material", objects=[label], material=material)
    return label


def test_cnc_one_setup_for_a_top_pocket(run, doc):
    _block(run)
    run("create_primitive", kind="box", length=30, width=20, height=10, position=[15, 10, 10], label="Cavity")
    run("boolean", operation="cut", base="Block", tools=["Cavity"], label="Housing")
    run("set_material", objects=["Housing"], material="aluminium 6082")
    name = doc.getObjectsByLabel("Housing")[0].Name
    out = run("estimate_cost", object=name)
    assert out["process"] == "cnc" and "metal" in out["process_chosen"]
    d = out["details"]
    assert d["setups"] == 1 and d["setup_directions"] == ["+Z"]
    assert d["stock_mm"] == [66, 46, 26] and d["machining_class"] == "aluminium"
    volume = 60 * 40 * 20 - 30 * 20 * 10
    assert d["removed_cm3"] == approx((66 * 46 * 26 - volume) / 1000.0, abs=0.06)
    assert out["material"]["price_per_kg"] == costing.PRICE_PER_KG["al-6082-t6"]
    assert out["per_part_costs"]["material"] == approx(66 * 46 * 26 * 2700e-9 * 6.0, abs=0.01)
    assert out["per_batch_costs"] == {"programming": 60.0, "setups": 40.0}
    _check_totals(out)


def test_cnc_time_from_toolpaths(run, doc, tmp_path):
    pytest.importorskip("Path.Op.PocketShape", reason="FreeCAD has no CAM workbench")
    run.ctx.file_root = str(tmp_path)
    _block(run)
    run("create_primitive", kind="box", length=30, width=20, height=10, position=[15, 10, 10], label="Cavity")
    run("boolean", operation="cut", base="Block", tools=["Cavity"], label="Housing")
    run("set_material", objects=["Housing"], material="aluminium 6082")
    name = doc.getObjectsByLabel("Housing")[0].Name
    rough = run("estimate_cost", object=name)
    cam = run("generate_toolpaths", object=name, material="aluminium", tool_diameter=6, path="housing.nc")
    minutes = cam["time_s"] / 60.0
    timed = run("estimate_cost", object=name, machining_time_min=minutes)
    assert timed["details"]["cutting_basis"] == "toolpaths" and rough["details"]["cutting_basis"] != "toolpaths"
    assert timed["details"]["cutting_minutes"] == approx(minutes, abs=0.051)
    assert timed["per_part_costs"]["machine_time"] == approx((minutes + 2) / 60 * 60.0, abs=0.01)
    assert timed["per_part_costs"]["material"] == rough["per_part_costs"]["material"]
    assert any("from the toolpaths" in n for n in timed["notes"])
    _check_totals(timed)
    # without machining_time_min, the last toolpaths of this shape are used
    kept = run("estimate_cost", object=name)
    assert kept["details"]["cutting_basis"] == "toolpaths" and any("last generate_toolpaths" in n for n in kept["notes"])
    assert kept["details"]["cutting_minutes"] == timed["details"]["cutting_minutes"]


def test_cnc_side_hole_adds_a_setup_and_rates_change_it(run, doc):
    _block(run)
    run("create_primitive", kind="cylinder", radius=4, height=80, position=[-10, 20, 10], rotation_axis=[0, 1, 0],
        rotation_angle=90, label="Bore")
    run("boolean", operation="cut", base="Block", tools=["Bore"], label="Drilled")
    name = doc.getObjectsByLabel("Drilled")[0].Name
    out = run("estimate_cost", object=name, process="cnc", material="steel S235", quantities=[5, 1],
              rates={"setup_cost": 100, "machine_rate": 90})
    assert out["details"]["setups"] == 1 and out["details"]["setup_directions"][0] in ("+X", "-X")
    assert out["per_batch_costs"]["setups"] == 100 and out["rates"]["machine_rate"] == 90
    assert [b["quantity"] for b in out["batches"]] == [1, 5]
    assert out["details"]["machining_class"] == "steel" and out["details"]["removal_rate_cm3_min"] == 8.0
    _check_totals(out)
    # a pocket on top as well: two setups
    run("create_primitive", kind="box", length=20, width=10, height=5, position=[5, 5, 15], label="Slot")
    run("boolean", operation="cut", base=name, tools=["Slot"], label="Both")
    both = run("estimate_cost", object=doc.getObjectsByLabel("Both")[0].Name, process="cnc")
    assert both["details"]["setups"] == 2 and "+Z" in both["details"]["setup_directions"]


def test_fdm_rough_and_from_slicer(run, doc):
    _block(run, material="PETG")
    out = run("estimate_cost", object="Block")
    assert out["process"] == "fdm" and out["material"]["name"].startswith("PETG")
    assert out["details"]["basis"].startswith("rough model") and any("rough" in n for n in out["notes"])
    from openfillet.slicing import results

    est = results.rough_estimate(48000.0, 2 * (60 * 40 + 60 * 20 + 40 * 20), 20.0, support_volume=4800.0,
                                 density=1.27, price_per_kg=24.0)
    assert out["details"]["filament_g"] == approx(est["filament_g"], abs=0.2)
    assert out["per_part_costs"]["material"] == approx(est["filament_g"] / 1000 * 24.0, abs=0.01)
    _check_totals(out)
    sliced = run("estimate_cost", object="Block", process="fdm", print_time_h=2.5, filament_g=40, currency="CHF",
                 price_per_kg=30)
    assert sliced["details"]["basis"] == "slicer" and sliced["currency"] == "CHF"
    assert sliced["per_part_costs"] == {"material": 1.2, "machine_time": 7.5, "post_processing": 1.0}
    assert not any("exchange" in n for n in sliced.get("notes", []))  # the price was given in CHF


def test_sla(run, doc):
    _block(run)
    out = run("estimate_cost", object="Block", process="sla", quantities=[1])
    d = out["details"]
    assert d["layers"] == 400 and d["resin_g"] == approx(48000 * 1.1 * 1150e-6, abs=0.1)
    assert out["per_part_costs"]["machine_time"] == approx(400 * 10 / 3600 * 5.0, abs=0.01)
    assert out["material"]["source"] == "assumed"


def test_sheet_metal_from_its_flat_pattern(run, doc):
    res = run("sheet_metal", thickness=2, width=50, length=40, material="steel S235",
              flanges=[{"edge": "front", "height": 20}, {"edge": "back", "height": 20}])
    part = res["created"]["name"]
    out = run("estimate_cost", object=part)
    assert out["process"] == "sheet_metal" and "flat pattern" in out["process_chosen"]
    d = out["details"]
    flat = doc.getObject(res["flat_pattern"]["object"]).Shape
    assert d["bends"] == 2 and d["contours"] == 1 and d["thickness_mm"] == 2
    assert d["cut_length_mm"] == approx(sum(e.Length for e in flat.Edges), abs=0.1)
    assert d["laser_speed_mm_min"] == 6000
    assert out["per_part_costs"]["bending"] == 1.0
    assert out["per_batch_costs"] == {"laser_setup": 20.0, "bend_setup": 30.0}  # both bends are 90 deg
    box = sorted([flat.BoundBox.XLength, flat.BoundBox.YLength], reverse=True)
    kg = box[0] * box[1] * 1.2 * 2 * 7850e-9
    assert d["sheet_kg"] == approx(kg, abs=0.002)
    _check_totals(out)
    # the flat pattern object gives the same estimate
    again = run("estimate_cost", object=res["flat_pattern"]["object"])
    assert again["details"]["cut_length_mm"] == d["cut_length_mm"]


def test_errors(run, doc):
    _block(run)
    bad = run.raw("estimate_cost", object="Block", process="sheet_metal")
    assert bad.is_error and "flat pattern" in bad.text
    bad = run.raw("estimate_cost", object="Block", rates={"coffee": 3})
    assert bad.is_error and "coffee" in bad.text
    bad = run.raw("estimate_cost", object="Block", quantities=[0])
    assert bad.is_error
    out = run("estimate_cost", object="Block", currency="USD")
    assert any("exchange" in n for n in out["notes"])


def _cup(run):
    """An open box with 2 mm walls: a moulded housing."""
    run("create_primitive", kind="box", length=80, width=50, height=30, label="Box")
    top = run("get_topology", object="Box", kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    return run("shell", object="Box", faces=[top], thickness=2)["created"]["name"]


def test_injection_molding(run, doc):
    cup = _cup(run)
    out = run("estimate_cost", object=cup, process="injection_molding")
    assert out["process"] == "injection_molding" and out["material"]["name"].startswith("ABS")
    assert out["material"]["price_per_kg"] == costing.PELLET_PRICE_PER_KG["abs"]
    assert [b["quantity"] for b in out["batches"]] == costing.MOLDING_QUANTITIES
    d = out["details"]
    assert d["wall_mm"] == approx(2.0, abs=0.05) and d["side_actions"] == 0 and d["faces"] == 11
    assert d["projected_area_cm2"] == approx(40.0, abs=0.1) and d["mould_plate_mm"] == [230, 200]
    assert d["clamp_t"] == approx(20.0, abs=0.1) and d["pull_direction"] == "+Z"
    volume = 80 * 50 * 30 - 76 * 46 * 28
    density = out["material"]["density_kg_m3"]
    assert d["shot_g"] == approx(volume * density * 1e-6 * 1.1, abs=0.1)
    assert out["per_batch_costs"]["mould"] == d["mould_cost"] > 5000
    assert out["batches"][-1]["per_part"] < 2.0 < out["batches"][0]["per_part"]
    assert out["repeat_batches"][0]["total"] < out["batches"][0]["total"] - 5000
    _check_totals(out)
    # a cross hole through the side walls needs a side action; two cavities share it per cavity
    run("create_primitive", kind="cylinder", radius=4, height=200, position=[40, -50, 15], rotation_axis=[1, 0, 0],
        rotation_angle=-90, label="Bore")
    holed = run("boolean", operation="cut", base=cup, tools=["Bore"], label="Holed")["created"]["name"]
    side = run("estimate_cost", object=holed, process="injection_molding", quantities=[1000],
               rates={"cavities": 2}, material="PA12")
    assert side["details"]["side_actions"] == 1 and side["details"]["cavities"] == 2
    assert any("side action" in n for n in side["notes"])
    assert side["material"]["price_per_kg"] == costing.PELLET_PRICE_PER_KG["pa12"]
    # opening along X: the open top is now across the pull, so it needs a slide
    across = run("estimate_cost", object=cup, process="injection_molding", pull_direction="+X")
    assert across["details"]["side_actions"] >= 1 and across["details"]["pull_direction"] == "+X"


def test_injection_molding_compare_and_errors(run, doc):
    cup = _cup(run)
    out = run("estimate_cost", object=cup, process="compare", material="ABS")
    assert [c["quantity"] for c in out["comparison"]] == costing.COMPARE_QUANTITIES
    assert out["comparison"][0]["cheapest"] != "injection_molding"
    assert out["comparison"][-1]["cheapest"] == "injection_molding"
    even = {x["against"]: x["from_quantity"] for x in out["molding_break_even"]}
    assert set(even) == {"fdm", "sla", "cnc"} and all(q and 10 < q < 10000 for q in even.values())
    assert out["processes"]["injection_molding"]["mould_cost"] > 0
    run("set_material", objects=[cup], material="aluminium 6061")
    res = run.raw("estimate_cost", object=cup, process="injection_molding")
    assert res.is_error and "die casting" in res.text
    res = run.raw("estimate_cost", object=cup, process="injection_molding", material="ABS", rates={"cavities": 1.5})
    assert res.is_error and "whole number" in res.text


def test_cnc_drilling_and_tapping_time(run, doc):
    _block(run, material="aluminium 6082")
    top = run("get_topology", object="Block", kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    plain = run("estimate_cost", object="Block", process="cnc")
    assert "drilling" not in plain["details"] and "hole_seconds" not in plain["rates"]
    cut = run("hole", object="Block", face=top, positions=[[10, 10, 20], [50, 10, 20]], size="M6", kind="tapped",
              depth=12)
    out = run("estimate_cost", object=cut["created"]["name"], process="cnc")
    d = out["details"]["drilling"]
    assert d["holes"] == 2 and d["tapped"] == 2
    assert out["rates"]["hole_seconds"] == 15 and out["rates"]["tap_seconds"] == 20
    # two holes: 15 s each plus their depth at 400 mm/min, and two taps of 20 s
    assert d["minutes"] == approx((2 * 15 + 2 * 20) / 60.0 + 2 * 12 / 400.0, abs=0.05)
    assert out["details"]["cutting_minutes"] > plain["details"]["cutting_minutes"]


def test_finish_by_surface_area(run, doc):
    _block(run, material="aluminium 6082")
    out = run("estimate_cost", object="Block", process="cnc", finish="anodize", quantities=[1, 10])
    area = 2 * (60 * 40 + 60 * 20 + 40 * 20)
    assert out["details"]["finish"]["area_dm2"] == approx(area / 1e4, abs=0.01)
    assert out["per_part_costs"]["finish"] == approx(area / 1e4 * 0.6, abs=0.01)
    assert out["per_batch_costs"]["finish_setup"] == 60
    _check_totals(out)
    res = run.raw("estimate_cost", object="Block", process="cnc", finish="zinc_plate")
    assert res.is_error and "zinc plating" in res.text
    own = run("estimate_cost", object="Block", process="fdm", finish="paint", finish_price_per_dm2=1,
              finish_setup=0, material="PETG")
    assert own["per_part_costs"]["finish"] == approx(area / 1e4, abs=0.01)


def test_flat_plate_is_laser_cut(run, doc):
    run("create_primitive", kind="box", length=120, width=80, height=4, label="Base")
    run("create_primitive", kind="cylinder", radius=5, height=10, position=[20, 20, -2], label="Hole")
    run("boolean", operation="cut", base="Base", tools=["Hole"], label="Plate")
    name = doc.getObjectsByLabel("Plate")[0].Name
    run("set_material", objects=[name], material="steel S235")
    out = run("estimate_cost", object=name)
    assert out["process"] == "sheet_metal" and "flat plate 4 mm" in out["process_chosen"]
    d = out["details"]
    assert d["cut_from"] == "plate" and d["thickness_mm"] == approx(4) and d["bends"] == 0
    assert d["contours"] == 2 and d["cut_length_mm"] == approx(2 * (120 + 80) + 2 * math.pi * 5, abs=0.1)
    assert d["flat_size_mm"] == [120, 80] and "bend_setup" not in out["per_batch_costs"]
    _check_totals(out)
    compare = run("estimate_cost", object=name, process="compare", quantities=[10])
    assert "sheet_metal" in compare["processes"]
    # a chamfered or thick block is not a plate
    run("create_primitive", kind="box", length=60, width=40, height=30, label="Thick")
    run("set_material", objects=["Thick"], material="steel S235")
    res = run.raw("estimate_cost", object="Thick", process="sheet_metal")
    assert res.is_error and "not a flat plate" in res.text
    assert run("estimate_cost", object="Thick")["process"] == "cnc"


def test_slicer_results_kept_for_the_shape(run, doc):
    from openfillet.tools.cost_tools import remember

    _block(run, material="PETG")
    obj = doc.getObjectsByLabel("Block")[0]
    remember(run.ctx, obj, print_time_h=3.0, filament_g=55.0, sliced_with="PrusaSlicer, PETG")
    out = run("estimate_cost", object="Block", process="fdm")
    assert out["details"]["print_time_h"] == 3.0 and out["details"]["filament_g"] == 55.0
    assert any("PrusaSlicer, PETG" in n for n in out["notes"])
    given = run("estimate_cost", object="Block", process="fdm", print_time_h=1.0)  # what is given wins
    assert given["details"]["print_time_h"] == 1.0
    obj.Length = 70  # a changed shape: the slice no longer applies
    doc.recompute()
    again = run("estimate_cost", object="Block", process="fdm")
    assert again["details"]["basis"].startswith("rough")


def test_shop_rates_file(run, doc, tmp_path):
    run.ctx.file_root = str(tmp_path)
    _block(run, material="aluminium 6082")
    empty = run("shop_rates")
    assert empty["exists"] is False and empty["changed"] is False and empty["rates"] == {}
    set_ = run("shop_rates", rates={"machine_rate": 85, "setup_cost": 60}, currency="CHF",
               prices_per_kg=[{"material": "aluminium 6082", "price": 9.5}])
    assert set_["exists"] and (tmp_path / "shop-rates.json").is_file()
    assert set_["rates"] == {"machine_rate": 85, "setup_cost": 60} and set_["currency"] == "CHF"
    out = run("estimate_cost", object="Block", process="cnc")
    assert out["rates"]["machine_rate"] == 85 and out["per_batch_costs"]["setups"] == 60
    assert out["currency"] == "CHF" and out["shop_rates"] == "shop-rates.json"
    assert out["material"]["price_per_kg"] == 9.5 and out["material"]["price_source"] == "shop-rates.json"
    assert not any("exchange" in n for n in out.get("notes", []))
    # the call's own values win
    own = run("estimate_cost", object="Block", process="cnc", rates={"machine_rate": 70}, price_per_kg=8, currency="EUR")
    assert own["rates"]["machine_rate"] == 70 and own["per_batch_costs"]["setups"] == 60
    assert own["material"]["price_per_kg"] == 8 and own["currency"] == "EUR"
    # reset one rate, remove a price, then clear
    back = run("shop_rates", reset_rates=["setup_cost"], prices_per_kg=[{"material": "aluminium 6082"}])
    assert back["rates"] == {"machine_rate": 85} and back["prices_per_kg"] == {}
    bad = run.raw("shop_rates", rates={"machine_rate": -5})
    assert bad.is_error
    (tmp_path / "shop-rates.json").write_text('{"rates": {"speed": 3}}', encoding="utf-8")
    broken = run.raw("estimate_cost", object="Block", process="cnc")
    assert broken.is_error and "shop-rates.json" in broken.text and "speed" in broken.text
    cleared = run("shop_rates", clear=True)
    assert cleared["exists"] is False and run("estimate_cost", object="Block")["currency"] == "EUR"


def test_metal_printing(run, doc):
    _block(run, material="titanium Ti-6Al-4V")
    out = run("estimate_cost", object="Block", process="metal_printing", quantities=[1, 5])
    d = out["details"]
    assert d["layers"] == 500 and d["powder_kg"] == approx(48000 * 1.3 * 4430e-9, abs=0.002)
    assert out["material"]["price_per_kg"] == 300 and out["per_part_costs"]["post_processing"] == 25
    _check_totals(out)
    res = run.raw("estimate_cost", object="Block", process="metal_printing", material="PETG")
    assert res.is_error and "metal printing is for metals" in res.text
