"""run_variants on real FreeCAD geometry: variant tables, sweeps, failures, exports and restoring."""

import os

import pytest
from pytest import approx


def _box(run, doc):
    p = run("set_parameters", parameters=[{"name": "width", "value": "20 mm"}, {"name": "height", "value": "5 mm"}])
    run("create_primitive", kind="box", length=40, width=20, height=5)
    run("set_expression", object="Box", property="Width", expression="%s.width" % p["spreadsheet"])
    run("set_expression", object="Box", property="Height", expression="%s.height" % p["spreadsheet"])
    doc.recompute()
    return doc.getObject("Box")


def _cells(doc, label="Variants"):
    sheet = doc.getObjectsByLabel(label)[0]
    return sheet, lambda cell: (sheet.getContents(cell) or "").lstrip("'")


def test_variant_table_measures_each_and_restores(run, doc, tmp_path):
    box = _box(run, doc)
    out = run("run_variants", variants=[
        {"name": "S", "values": ["width=10"]},
        {"name": "M", "values": ["width=30", "height=8 mm"]},
        {"name": "L", "values": ["width=50 mm", "height=width / 5"]},
    ], export=["step", "stl"], folder=str(tmp_path / "out"))
    rows = {row["variant"]: row for row in out["variants"]}
    assert out["summary"] == "all 3 variants passed" and out["restored"] is True
    assert rows["S"]["size"] == approx([40, 10, 5])
    assert rows["M"]["size"] == approx([40, 30, 8])
    assert rows["L"]["size"] == approx([40, 50, 10])
    assert rows["M"]["volume_mm3"] == approx(40 * 30 * 8)
    assert "mass_g" not in rows["M"] and "set_material" in out["note"]
    for name in ("S", "M", "L"):
        for ext in ("step", "stl"):
            path = str(tmp_path / "out" / ("%s.%s" % (name, ext)))
            assert path in rows[name]["files"] and os.path.getsize(path) > 0
    # the original values are back
    assert box.Width.Value == approx(20) and box.Height.Value == approx(5)
    assert doc.getObject("Params").getContents("B2") == "=20 mm"
    # the table is a readable spreadsheet: variant names down column A, parameters along row 1
    _sheet, cell = _cells(doc)
    assert [cell("A1"), cell("B1"), cell("C1")] == ["Variant", "width", "height"]
    assert [cell("A2"), cell("A3"), cell("A4")] == ["S", "M", "L"]
    assert cell("B2") == "10" and cell("C2") == "" and cell("C4") == "width / 5"


def test_stored_table_reruns_extends_and_only(run, doc):
    _box(run, doc)
    run("run_variants", variants=[{"name": "A", "values": ["width=10"]}, {"name": "B", "values": ["width=12"]}],
        run=False)
    out = run("run_variants")  # the stored table runs again
    assert [row["variant"] for row in out["variants"]] == ["A", "B"]
    # a known name updates its values, a new one is appended; only this request's variants run
    out = run("run_variants", variants=[{"name": "b", "values": ["height=9"]}, {"name": "C", "values": ["width=14"]}])
    assert [row["variant"] for row in out["variants"]] == ["B", "C"]
    rows = {row["variant"]: row for row in out["variants"]}
    assert rows["B"]["size"] == approx([40, 12, 9]) and rows["B"]["values"] == {"width": "12", "height": "9"}
    out = run("run_variants", only=["c", "A"])
    assert [row["variant"] for row in out["variants"]] == ["C", "A"] and out["variants_stored"] == 3


def test_sweep_keeps_the_unit_and_names_variants(run, doc):
    box = _box(run, doc)
    out = run("run_variants", sweep={"parameter": "width", "start": 10, "stop": 20, "count": 3})
    assert [row["variant"] for row in out["variants"]] == ["width=10", "width=15", "width=20"]
    assert [row["size"][1] for row in out["variants"]] == approx([10, 15, 20])
    assert out["variants"][1]["values"] == {"width": "15 mm"}
    out = run("run_variants", sweep={"parameter": "height", "start": 2, "stop": 5, "step": 2})
    assert [row["size"][2] for row in out["variants"]] == approx([2, 4, 5])
    assert box.Width.Value == approx(20) and box.Height.Value == approx(5)


def test_failing_variant_is_reported_and_the_model_restored(run, ctx, doc, tmp_path):
    box = _box(run, doc)
    out = run("run_variants", variants=[{"name": "ok", "values": ["width=25"]},
                                        {"name": "flat", "values": ["height=0"]}],
              export=["stl"], folder=str(tmp_path))
    rows = {row["variant"]: row for row in out["variants"]}
    assert rows["ok"]["ok"] and not rows["flat"]["ok"]
    assert any("Box" in e for e in rows["flat"]["errors"]) and "files" not in rows["flat"]
    assert out["summary"] == "1 of 2 variants failed: flat"
    assert not os.path.exists(str(tmp_path / "flat.stl")) and os.path.exists(str(tmp_path / "ok.stl"))
    doc.recompute()
    assert ctx.invalid_objects(doc) == {} and box.Height.Value == approx(5)


def test_mass_with_a_material(run, doc):
    _box(run, doc)
    run("set_material", objects=["Box"], material="aluminium 6061-T6")
    out = run("run_variants", variants=[{"name": "S", "values": ["width=10"]}])
    mass = out["variants"][0]["mass_g"]
    assert mass == approx(40 * 10 * 5 * 2.70e-3, rel=0.01) and "note" not in out


def test_apply_leaves_a_variant_and_refuses_an_invalid_one(run, doc):
    box = _box(run, doc)
    out = run("run_variants", variants=[{"name": "wide", "values": ["width=33"]},
                                        {"name": "flat", "values": ["height=0"]}], run=False, apply="wide")
    assert out["applied"] == "wide" and "variants" not in out
    assert box.Width.Value == approx(33)
    res = run.raw("run_variants", apply="flat", run=False)
    assert res.is_error and "invalid" in res.text
    doc.recompute()
    assert box.Height.Value == approx(5) and box.Width.Value == approx(33)


def test_partdesign_body_and_dxf_outline(run, doc, tmp_path):
    p = run("set_parameters", parameters=[{"name": "length", "value": "30 mm"}])
    body = run("create_body", label="Plate")["created"]["name"]
    sk = run("create_sketch", body=body, plane="XY",
             geometry=[{"type": "rectangle", "corner": [0, 0], "width": 30, "height": 10}])
    pad = run("extrude", profile=sk["created"], length=4)["created"]["name"]
    run("set_expression", object=pad, property="Length", expression="%s.length" % p["spreadsheet"])
    doc.recompute()
    out = run("run_variants", variants=[{"name": "thin plate", "values": ["length=2"]}],
              objects=[body], export=["dxf"], folder=str(tmp_path))
    row = out["variants"][0]
    assert row["ok"] and row["size"] == approx([30, 10, 2])
    path = str(tmp_path / "thin_plate.dxf")
    assert row["files"] == [path] and "CIRCLE" not in open(path).read() and "LINE" in open(path).read()
    assert doc.getObject(pad).Length.Value == approx(30)


@pytest.mark.parametrize("args, message", [
    ({"variants": [{"name": "x", "values": ["depth=3"]}]}, "unknown parameter"),
    ({"variants": [{"name": "x", "values": ["width"]}]}, "name=value"),
    ({"sweep": {"parameter": "width", "start": 1, "stop": 2}}, "count"),
    ({}, "no variants"),
    ({"only": ["nope"], "variants": [{"name": "x", "values": ["width=3"]}]}, "unknown variant"),
    ({"export": ["dwg"], "variants": [{"name": "x", "values": ["width=3"]}]}, "unknown export format"),
])
def test_errors_change_nothing(run, doc, args, message):
    _box(run, doc)
    res = run.raw("run_variants", **args)
    assert res.is_error and message in res.text
    assert not doc.getObjectsByLabel("Variants")


def test_needs_a_parameter_spreadsheet(run):
    run("create_primitive", kind="box", length=1, width=1, height=1)
    res = run.raw("run_variants", variants=[{"name": "x", "values": ["a=1"]}])
    assert res.is_error and "set_parameters" in res.text
