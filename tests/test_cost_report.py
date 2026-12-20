"""Quote sheets of cost estimates (cost_report): Markdown and CSV for one process, a comparison and an
assembly, built from the cost model's own results."""

from __future__ import annotations

import csv
import io

from openfillet.tools import cost_report, costing


def _cnc():
    r = costing.rates()
    return costing.cnc(40000.0, 8000.0, [60, 40, 20], 2700.0, 7.0, "aluminium", costing.setup_summary(["+Z"], 0.0),
                       r, [1, 10, 100])


def _rows(text):
    return list(csv.reader(io.StringIO(text)))


def test_part_markdown_and_csv():
    res = _cnc()
    res["material"] = {"name": "Aluminium 6061-T6", "source": "assumed", "price_per_kg": 7.0,
                       "price_source": "table (late 2025)"}
    md = cost_report.render(res, "markdown", "Bracket")
    assert md.startswith("# Cost estimate: Bracket, CNC milling\n")
    assert "not a quote" in md and "Material: Aluminium 6061-T6 (assumed), 7.00 EUR per kg" in md
    first = res["batches"][0]
    assert "| 1 | %.2f | %.2f |" % (first["per_part"], first["total"]) in md
    assert "| each batch | programming | 60.00 |" in md and "| each part | machine time |" in md
    assert "## Rates used" in md and "| machine_rate | 60 |" in md and "| stock mm | 66 x 46 x 26 |" in md
    rows = _rows(cost_report.render(res, "csv", "Bracket"))
    assert rows[0][:4] == ["process", "quantity", "per_part", "total"]
    assert "part: material" in rows[0] and "batch: setups" in rows[0] and rows[0][-1] == "currency"
    assert [r[1] for r in rows[1:]] == ["1", "10", "100"]
    assert rows[3][2] == "%.2f" % res["batches"][2]["per_part"] and rows[3][-1] == "EUR"


def test_molding_repeat_batches_in_markdown():
    r = costing.rates()
    res = costing.molding(20000.0, 4000.0, (80.0, 50.0), 11, 2.0, 0, 1050.0, 2.6, r, [100, 1000])
    md = cost_report.render(res, "markdown", "Cup")
    assert "Injection moulding" in md and "Repeat batches, without the mould" in md
    assert "| each batch | mould | %.2f |" % res["per_batch_costs"]["mould"] in md


def test_compare_markdown_and_csv():
    r = costing.rates()
    results = {
        "fdm": costing.fdm(20000.0, 6000.0, 20.0, 1240.0, 22.0, r, [1, 1000], "EUR"),
        "injection_molding": costing.molding(20000.0, 4000.0, (80.0, 50.0), 11, 2.0, 0, 1050.0, 2.6, r, [1, 1000]),
    }
    res = {"estimate_only": costing.DISCLAIMER, "object": "Cup", "currency": "EUR",
           "comparison": costing.rank(results, [1, 1000]),
           "processes": {p: {"material": {"name": "PLA" if p == "fdm" else "ABS", "price_per_kg": 22.0}, **x}
                         for p, x in results.items()},
           "molding_break_even": costing.break_even(results), "skipped": [{"process": "cnc", "reason": "test"}]}
    res["processes"]["injection_molding"]["mould_cost"] = results["injection_molding"]["details"]["mould_cost"]
    assert cost_report.kind(res) == "compare"
    md = cost_report.render(res, "markdown", "Cup")
    assert md.startswith("# Cost comparison: Cup\n")
    assert "| Quantity | FDM printing | Injection moulding | Cheapest |" in md
    cheap = res["comparison"][0]["cheapest"]
    assert "**%.2f**" % [x for x in res["comparison"][0]["ranking"] if x["process"] == cheap][0]["per_part"] in md
    assert "## Injection moulding break-even" in md and "The mould costs about" in md
    assert "- CNC milling: test" in md
    rows = _rows(cost_report.render(res, "csv", "Cup"))
    assert rows[0] == ["quantity", "fdm per_part", "injection_molding per_part", "cheapest", "currency"]
    assert rows[2][3] == res["comparison"][1]["cheapest"]


def test_assembly_markdown_and_csv():
    r = costing.rates()
    res = {"estimate_only": costing.DISCLAIMER, "assembly": "Asm", "label": "Fixture", "currency": "EUR",
           "batches": costing.assembly_batches([{"quantity": 1, "totals": {1: 100.0, 10: 200.0}},
                                                {"quantity": 4, "unit_price": 0.14}], 140.0, r, [1, 10]),
           "parts": [{"item": 1, "label": "Plate", "quantity": 1, "kind": "made", "process": "cnc",
                      "material": "Aluminium 6082-T6", "cost": [{"assemblies": 1, "per_assembly": 100.0},
                                                                 {"assemblies": 10, "per_assembly": 20.0}],
                      "notes": ["no material given or assigned: PLA assumed"]},
                     {"item": 2, "label": "ISO 4762 M5x16", "quantity": 4, "kind": "bought", "unit_price": 0.14,
                      "cost": [{"assemblies": 1, "per_assembly": 0.56}, {"assemblies": 10, "per_assembly": 0.56}]}],
           "assembly_labour": {"seconds_per_assembly": 140, "rate": 40.0},
           "not_estimated": [{"label": "Motor", "reason": "no solid"}]}
    assert cost_report.kind(res) == "assembly"
    md = cost_report.render(res, "markdown", "Fixture")
    assert md.startswith("# Cost estimate: Fixture (assembly)\n")
    assert "| 1 | Plate | 1 | CNC milling, Aluminium 6082-T6 | 100.00 | 20.00 |" in md
    assert "| 2 | ISO 4762 M5x16 | 4 | bought at 0.14 EUR each | 0.56 | 0.56 |" in md
    assert "Assembly labour: 140 s per assembly at 40 EUR per hour." in md
    assert "- Motor: no solid" in md and "PLA assumed" in md
    rows = _rows(cost_report.render(res, "csv", "Fixture"))
    assert rows[0][-3:] == ["cost_per_assembly_at_1", "cost_per_assembly_at_10", "currency"]
    assert rows[-1][1] == "total per assembly" and rows[-1][7] == "%.2f" % res["batches"][0]["per_assembly"]
    assert rows[-2][1] == "assembly labour" and float(rows[-2][7]) == round(140 / 3600 * 40, 2)
