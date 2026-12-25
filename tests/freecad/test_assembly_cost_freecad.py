"""Cost of a whole assembly (``estimate_assembly_cost``) and the process comparison of ``estimate_cost``
(process compare) on real FreeCAD parts."""

from __future__ import annotations

from pytest import approx

from openfillet.tools import costing

CORNERS = [[8, 8, 12], [52, 8, 12], [8, 32, 12], [52, 32, 12]]


def _fixture(run, doc):
    """A drilled aluminium plate with four M5 screws, two 608 bearings and a printed cover."""
    plate = run("create_primitive", kind="box", length=60, width=40, height=12, label="Plate")["created"]["name"]
    run("set_material", objects=[plate], material="aluminium 6082")
    top = run("get_topology", object=plate, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    cut = run("hole", object=plate, face=top, positions=CORNERS, size="M5", head="counterbore", through_all=True)
    cover = run("create_primitive", kind="box", length=60, width=40, height=3, label="Cover")["created"]["name"]
    run("create_assembly", label="Fixture")
    part = run("add_part", source=cut["created"]["name"])["added"]["name"]
    run("add_part", source=cover, position=[0, 0, 40])
    run("fasten", object=part, size="M5")
    for x in (20, 40):
        run("add_standard_part", type="ball_bearing", size="608", position=[x, 20, 60], assembly="Fixture")
    return doc.getObjectsByLabel("Plate")[0]


def _rows(out):
    return {p["label"]: p for p in out["parts"]}


def test_assembly_cost_made_and_bought_parts(run, doc):
    _fixture(run, doc)
    out = run("estimate_assembly_cost", quantities=[1, 10])
    assert "not a quote" in out["estimate_only"] and out["currency"] == "EUR"
    rows = _rows(out)
    screw = rows["ISO 4762 M5x16"]
    assert screw["kind"] == "bought" and screw["quantity"] == 4
    assert screw["unit_price"] == costing.bought_price({"type": "socket_head_cap_screw", "diameter": 5, "length": 16})
    bearing = rows["608"]
    assert bearing["kind"] == "bought" and bearing["quantity"] == 2
    assert bearing["unit_price"] == approx(1.0 + 0.0025 * 22 ** 2, abs=0.01)
    # price breaks: 40 screws for 10 assemblies are still under 100, 20 bearings get the 10-off price
    assert [x["unit_price"] for x in screw["unit_prices"]] == approx([screw["unit_price"]] * 2, abs=1e-4)
    assert bearing["unit_prices"][1]["unit_price"] == approx(bearing["unit_price"] * 0.9, abs=1e-3)
    assert bearing["cost"][1]["per_assembly"] == approx(2 * bearing["unit_price"] * 0.9, abs=0.01)
    plate = [p for p in out["parts"] if p["kind"] == "made" and p["process"] == "cnc"]
    assert len(plate) == 1 and plate[0]["material"].startswith("Aluminium 6082")
    cover = rows["Cover"]
    assert cover["kind"] == "made" and cover["process"] == "fdm"  # no material: printed
    # the parts' costs and the labour add up to the batch totals
    labour_s = 4 * 20 + 2 * 60 + 60 + 60  # fasteners a third of fit_seconds
    assert out["assembly_labour"]["seconds_per_assembly"] == labour_s
    for i, b in enumerate(out["batches"]):
        n = b["assemblies"]
        parts = sum(p["cost"][i]["per_assembly"] for p in out["parts"])
        assert b["per_assembly"] == approx(parts + labour_s / 3600.0 * 40, abs=0.05)
        assert b["total"] == approx(b["made_parts"] + b["bought_parts"] + b["assembly_labour"], abs=0.02)
        assert b["assembly_labour"] == approx(n * labour_s / 3600.0 * 40, abs=0.01)
    assert out["batches"][1]["per_assembly"] < out["batches"][0]["per_assembly"]
    # the plate's batch costs (programming, setups) are spread over 10 plates in a batch of 10
    assert plate[0]["cost"][0]["per_assembly"] > plate[0]["cost"][1]["per_assembly"]
    assert out["largest_costs"][0]["label"] == plate[0]["label"]


def test_assembly_cost_with_processes_prices_and_rates(run, doc):
    _fixture(run, doc)
    out = run("estimate_assembly_cost", quantities=[5], processes=[{"part": "Cover", "process": "sla"}],
              prices=[{"part": "608", "unit_price": 4.5}, {"part": "Cover", "unit_price": 12}],
              rates={"assembly_rate": 60, "fit_seconds": 30}, currency="USD")
    rows = _rows(out)
    assert rows["608"]["unit_price"] == 4.5 and rows["608"]["price_source"] == "given"
    assert rows["Cover"]["kind"] == "bought" and rows["Cover"]["unit_price"] == 12  # a price makes it bought
    assert out["rates"] == {"assembly_rate": 60, "fit_seconds": 30}
    assert out["assembly_labour"]["seconds_per_assembly"] == 4 * 10 + 2 * 30 + 30 + 30
    assert "exchange" in out["currency_note"]
    sla = run("estimate_assembly_cost", quantities=[5], processes=[{"part": "Cover", "process": "sla"}])
    assert _rows(sla)["Cover"]["process"] == "sla"


def test_assembly_cost_errors(run, doc):
    _fixture(run, doc)
    res = run.raw("estimate_assembly_cost", prices=[{"part": "Motor", "unit_price": 30}])
    assert res.is_error and "not parts of" in res.text and "Motor" in res.text
    res = run.raw("estimate_assembly_cost", quantities=[0])
    assert res.is_error


def test_compare_processes(run, doc):
    run("create_primitive", kind="box", length=60, width=40, height=20, label="Block")
    out = run("estimate_cost", object="Block", process="compare", quantities=[1, 100])
    assert set(out["processes"]) == {"fdm", "sla", "cnc", "injection_molding"} and "usual material" in out["note"]
    assert out["processes"]["injection_molding"]["material"]["name"].startswith("ABS")
    assert out["processes"]["sla"]["material"]["name"] == "standard resin"
    assert out["processes"]["cnc"]["material"]["name"].startswith("Aluminium 6061")
    for c in out["comparison"]:
        prices = [x["per_part"] for x in c["ranking"]]
        assert prices == sorted(prices) and c["cheapest"] == c["ranking"][0]["process"]
        for x in c["ranking"]:
            batch = [b for b in out["processes"][x["process"]]["batches"] if b["quantity"] == c["quantity"]][0]
            assert x["per_part"] == batch["per_part"]
    assert {s["process"] for s in out["skipped"]} == {"sheet_metal", "cnc_turning", "metal_printing"}
    # a metal part: milled, not printed
    run("set_material", objects=["Block"], material="stainless steel 304")
    metal = run("estimate_cost", object="Block", process="compare")
    assert set(metal["processes"]) == {"cnc", "metal_printing"} and "note" not in metal
    assert {s["process"] for s in metal["skipped"]} == {"fdm", "sla", "sheet_metal", "injection_molding",
                                                        "cnc_turning"}
    assert "molding_break_even" not in metal
    # sheet metal: laser and press brake against milling from a block
    sm = run("sheet_metal", thickness=2, width=40, length=80, material="steel S235",
             flanges=[{"edge": "front", "height": 20}])
    both = run("estimate_cost", object=sm["created"]["name"], process="compare", quantities=[10])
    assert set(both["processes"]) == {"cnc", "sheet_metal", "metal_printing"}
    assert both["comparison"][0]["cheapest"] == "sheet_metal"


def test_compare_errors(run, doc):
    run("create_primitive", kind="box", length=60, width=40, height=20, label="Block")
    res = run.raw("estimate_cost", object="Block", process="compare", price_per_kg=10)
    assert res.is_error and "material" in res.text
    plastic = run("estimate_cost", object="Block", process="compare", material="POM", price_per_kg=10)
    assert plastic["processes"]["cnc"]["material"]["price_per_kg"] == 10
    assert "price_per_kg" not in plastic["processes"]["sla"]["material"]


def test_quote_sheets_and_costed_bom(run, doc, tmp_path):
    import csv

    run.ctx.file_root = str(tmp_path)
    _fixture(run, doc)
    # one part
    out = run("estimate_cost", object="Cover", path="cover.md")
    text = (tmp_path / "cover.md").read_text(encoding="utf-8")
    assert out["written"].endswith("cover.md") and text.startswith("# Cost estimate: Cover, FDM printing")
    assert "not a quote" in text
    res = run.raw("estimate_cost", object="Cover", path="cover.md")
    assert res.is_error and "overwrite" in res.text
    run("estimate_cost", object="Cover", path="cover.md", overwrite=True, process="compare", quantities=[1, 1000])
    text = (tmp_path / "cover.md").read_text(encoding="utf-8")
    assert text.startswith("# Cost comparison: Cover") and "Injection moulding break-even" in text
    res = run.raw("estimate_cost", object="Cover", path="cover.txt")
    assert res.is_error and ".md or .csv" in res.text
    # the assembly
    asm = run("estimate_assembly_cost", quantities=[1, 10], path="quotes/fixture.csv")
    rows = list(csv.reader((tmp_path / "quotes" / "fixture.csv").open(encoding="utf-8")))
    assert rows[0][0] == "item" and rows[-1][1] == "total per assembly"
    assert [float(x) for x in rows[-1][7:9]] == [b["per_assembly"] for b in asm["batches"]]
    assert {r[1] for r in rows[1:-2]} == {p["label"] for p in asm["parts"]}
    # the bill of materials with costs
    bom = run("bill_of_materials", cost_batch=10, path="bom.md")
    rows = {row["label"]: row for row in bom["rows"]}
    screw = rows["ISO 4762 M5x16"]
    assert screw["unit_cost"] == costing.bought_price({"type": "socket_head_cap_screw", "diameter": 5, "length": 16})
    assert screw["line_cost"] == approx(4 * screw["unit_cost"], abs=0.01)
    assert bom["cost"]["batch"] == 10 and bom["cost"]["per_assembly"] == asm["batches"][1]["per_assembly"]
    parts = sum(row["line_cost"] for row in bom["rows"])
    assert bom["totals"]["parts_cost"] == approx(parts, abs=0.01)
    assert bom["cost"]["per_assembly"] == approx(parts + bom["cost"]["assembly_labour_per_assembly"], abs=0.05)
    text = (tmp_path / "bom.md").read_text(encoding="utf-8")
    assert "| Unit cost | Cost |" in text and "Costs in EUR per assembly, in a batch of 10" in text
    plain = run("bill_of_materials")
    assert "cost" not in plain and all("unit_cost" not in row for row in plain["rows"])
    res = run.raw("bill_of_materials", cost_batch=10, flatten=False)
    assert res.is_error and "flatten" in res.text


def test_sheet_metal_parts_are_nested_together(run, doc):
    a = run("sheet_metal", thickness=2, width=50, length=40, material="steel S235",
            flanges=[{"edge": "front", "height": 20}])["created"]["name"]
    b = run("sheet_metal", thickness=2, width=80, length=60, material="steel S235")["created"]["name"]
    run("create_assembly", label="Box")
    run("add_part", source=a)
    run("add_part", source=a, position=[0, 100, 0])
    run("add_part", source=b, position=[200, 0, 0])
    out = run("estimate_assembly_cost", quantities=[1, 100])
    assert len(out["nesting"]) == 1
    nest = out["nesting"][0]
    assert nest["thickness_mm"] == approx(2) and nest["sheet_mm"] == [1250, 2500] and len(nest["parts"]) == 2
    one, many = nest["batches"]
    assert one["sheets"] == 1 and many["assemblies"] == 100 and many["utilisation"] > one["utilisation"]
    # a hundred sets fill the sheet better than each part's own rectangle plus 20 % scrap
    assert many["sheet_cost"] < many["instead_of"]
    for i, b in enumerate(out["batches"]):
        parts = sum(p["cost"][i]["per_assembly"] for p in out["parts"])
        labour = out["assembly_labour"]["seconds_per_assembly"] / 3600.0 * 40
        assert b["per_assembly"] == approx(parts + labour, abs=0.05)
    assert out["rates"]["sheet_width"] == 1250
    small = run.raw("estimate_assembly_cost", rates={"sheet_width": 30, "sheet_length": 30})
    assert small.is_error and "does not fit" in small.text


def test_markup_on_parts_and_assemblies(run, doc):
    _fixture(run, doc)
    cost = run("estimate_assembly_cost", quantities=[10])
    priced = run("estimate_assembly_cost", quantities=[10], rates={"markup_percent": 30})
    assert priced["batches"][0]["total"] == approx(cost["batches"][0]["total"] * 1.3, abs=0.05)
    assert priced["markup_percent"] == 30 and "parts' costs do not" in priced["note_markup"]
    assert _rows(priced)["Cover"]["cost"] == _rows(cost)["Cover"]["cost"]  # the parts stay at cost
    part = run("estimate_cost", object="Cover", rates={"markup_percent": 30}, quantities=[10])
    plain = run("estimate_cost", object="Cover", quantities=[10])
    assert part["batches"][0]["total"] == approx(plain["batches"][0]["total"] * 1.3, abs=0.05)
