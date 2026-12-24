"""estimate_cost process cnc_turning with real FreeCAD geometry: the turning axis, bar size, features
that are not turned, auto and compare."""

import math

import pytest

from openfillet.tools import costing


def approx(x, rel=1e-3, abs=None):
    return pytest.approx(x, rel=rel, abs=abs)


def _name(doc, label):
    return doc.getObjectsByLabel(label)[0].Name


def _shaft(run, doc, label="Shaft", axis=None):
    """A stepped shaft: 20 mm across and 60 long, with a 30 mm collar 10 long, along Z or ``axis``."""
    kw = {}
    if axis is not None:
        kw = {"rotation_axis": axis, "rotation_angle": 90}
    run("create_primitive", kind="cylinder", radius=10, height=60, label="Body1", **kw)
    run("create_primitive", kind="cylinder", radius=15, height=10, label="Collar", **kw)
    run("boolean", operation="union", base="Body1", tools=["Collar"], label=label)
    return _name(doc, label)


def test_a_stepped_shaft_is_turned_from_bar(run, doc):
    name = _shaft(run, doc)
    run("set_material", objects=[name], material="steel S235")
    out = run("estimate_cost", object=name)
    assert out["process"] == "cnc_turning" and "turned about one axis" in out["process_chosen"]
    d = out["details"]
    assert d["turned_share"] == 1.0 and d["features"] == 0 and "milling" not in out["per_part_costs"]
    assert d["largest_diameter_mm"] == approx(30, abs=0.01) and d["length_mm"] == approx(60, abs=0.01)
    assert d["bar_diameter_mm"] == 32 and d["bar_length_mm"] == 63 and d["machining_class"] == "steel"
    bar = math.pi / 4 * 32 ** 2 * 63
    volume = math.pi * (100 * 50 + 225 * 10)
    assert d["removed_cm3"] == approx((bar - volume) / 1000, abs=0.06)
    assert out["per_part_costs"]["material"] == approx(bar * 7850e-9 * costing.PRICE_PER_KG["steel-s235"], abs=0.01)
    area = math.pi * (2 * 10 * 50 + 2 * 15 * 10 + 100 + 225 + 125)  # the two cylinders, ends and shoulder
    minutes = (bar - volume) / 1000 / 20 + area / 100 / 30
    assert d["turning_minutes"] == approx(minutes, abs=0.06)
    assert out["per_part_costs"]["lathe_time"] == approx((minutes + 0.5) / 60 * 55, abs=0.01)
    assert out["per_batch_costs"] == {"programming": 30.0, "lathe_setup": 35.0}
    assert d["axis"] in ([0, 0, 1], [0, 0, -1])
    # milled from a block for comparison: turning costs less
    milled = run("estimate_cost", object=name, process="cnc")
    assert out["batches"][0]["per_part"] < milled["batches"][0]["per_part"]


def test_axis_along_x_and_features_milled_in_a_second_setup(run, doc):
    name = _shaft(run, doc, axis=[0, 1, 0])  # along X
    run("create_primitive", kind="cylinder", radius=2.5, height=40, position=[40, 0, -20], label="Cross")
    run("create_primitive", kind="box", length=20, width=30, height=10, position=[10, -15, 8], label="Flat")
    run("boolean", operation="cut", base=name, tools=["Cross", "Flat"], label="Pin")
    pin = _name(doc, "Pin")
    out = run("estimate_cost", object=pin, process="cnc_turning", material="aluminium 6061", quantities=[1, 50])
    d = out["details"]
    assert d["axis"] in ([1, 0, 0], [-1, 0, 0]) and d["length_mm"] == approx(60, abs=0.01)
    assert d["features"] == 2 and 0.6 < d["turned_share"] < 1
    assert out["per_batch_costs"]["milling_setup"] == 40.0 and out["per_part_costs"]["milling"] > 0
    assert any("live tooling" in n for n in out["notes"])
    assert d["bar_diameter_mm"] == 32 and d["machining_class"] == "aluminium"
    totals = [b["per_part"] for b in out["batches"]]
    assert totals == sorted(totals, reverse=True)


def test_a_block_is_not_turned(run, doc):
    run("create_primitive", kind="box", length=60, width=40, height=20, label="Block")
    run("set_material", objects=["Block"], material="steel S235")
    res = run.raw("estimate_cost", object="Block", process="cnc_turning")
    assert res.is_error and "not a turned part" in res.text and " 0 %" in res.text
    assert run("estimate_cost", object="Block")["process"] == "cnc"  # auto mills it


def test_compare_includes_turning_for_round_parts(run, doc):
    name = _shaft(run, doc)
    out = run("estimate_cost", object=name, process="compare", material="POM", quantities=[1, 100])
    assert "cnc_turning" in out["processes"] and "cnc" in out["processes"]
    run("create_primitive", kind="box", length=60, width=40, height=20, label="Block")
    block = run("estimate_cost", object="Block", process="compare", material="steel S235")
    skipped = {s["process"]: s["reason"] for s in block["skipped"]}
    assert set(block["processes"]) == {"cnc", "metal_printing"} and "not a turned part" in skipped["cnc_turning"]


def test_quote_sheet_names_turning(run, doc, tmp_path):
    run.ctx.file_root = str(tmp_path)
    name = _shaft(run, doc)
    run("estimate_cost", object=name, process="cnc_turning", path="shaft.md")
    text = (tmp_path / "shaft.md").read_text(encoding="utf-8")
    assert "CNC turning" in text and "bar diameter mm" in text


def test_flange_with_bolt_holes_a_cone_and_a_ball_end(run, doc):
    run("create_primitive", kind="cylinder", radius=40, height=10, label="Disc")
    run("create_primitive", kind="cylinder", radius=15, height=30, position=[0, 0, 10], label="Hub")
    run("create_primitive", kind="cone", radius1=15, radius2=10, height=5, position=[0, 0, 40], label="Chamfer")
    run("create_primitive", kind="sphere", radius=10, position=[0, 0, 45], label="Ball")
    run("boolean", operation="union", base="Disc", tools=["Hub", "Chamfer", "Ball"], label="Blank")
    holes = []
    for i in range(4):
        a = math.radians(90 * i + 45)
        label = "Hole%d" % i
        run("create_primitive", kind="cylinder", radius=3, height=20, position=[28 * math.cos(a), 28 * math.sin(a), -5],
            label=label)
        holes.append(label)
    run("boolean", operation="cut", base=_name(doc, "Blank"), tools=holes, label="Flange")
    out = run("estimate_cost", object=_name(doc, "Flange"), process="cnc_turning", material="steel S355")
    d = out["details"]
    assert d["features"] == 4 and d["largest_diameter_mm"] == approx(80, abs=0.01)
    assert d["length_mm"] == approx(55, abs=0.01) and d["bar_diameter_mm"] == 90
    assert d["turned_share"] > 0.8
