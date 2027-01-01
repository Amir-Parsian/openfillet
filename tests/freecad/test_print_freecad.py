"""Printing on real FreeCAD parts: the print-ready 3MF (export_file), check_printability's printer
table, and slice_for_print with no slicer (rough estimate) and with a real one when installed."""

import json
import os
import zipfile

import pytest

from openfillet.slicing import finder, threemf

PRUSA = [s for s in finder.candidates() if s.id == "prusaslicer" and s.profiles]
needs_prusa = pytest.mark.skipif(not PRUSA, reason="PrusaSlicer is not installed")


@pytest.fixture
def Part():
    import Part

    return Part


@pytest.fixture
def root(run, tmp_path):
    run.ctx.file_root = str(tmp_path)
    return tmp_path


def part(doc, name, shape, color=None):
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    if color is not None and getattr(obj, "ViewObject", None) is not None:
        obj.ViewObject.ShapeColor = color
    doc.recompute()
    return obj


def test_3mf_export_keeps_names_and_assemblies(run, doc, root, Part, App):
    part(doc, "Bracket", Part.makeBox(30, 20, 5))
    body = part(doc, "Body", Part.makeBox(20, 20, 10))
    lid = part(doc, "Lid", Part.makeBox(20, 20, 2, App.Vector(0, 0, 10)))
    group = doc.addObject("App::Part", "Box")
    group.addObject(body)
    group.addObject(lid)
    doc.recompute()
    run("export_file", path="plate.3mf", objects=["Bracket", "Box"])
    got = threemf.read_3mf_objects(str(root / "plate.3mf"))
    assert [(g["name"], g["parts"]) for g in got] == [("Bracket", ["Bracket"]), ("Box", ["Body", "Lid"])]
    assert all(g["unit"] == "millimeter" for g in got)
    with zipfile.ZipFile(str(root / "plate.3mf")) as zf:
        assert "Metadata/Slic3r_PE_model.config" in zf.namelist()


def test_check_printability_knows_printers(run, doc, Part):
    part(doc, "Long", Part.makeBox(300, 20, 10))
    res = run("check_printability", object="Long", printer="Prusa MK4")
    assert res["parameters"]["printer"] == "Prusa MK4 / MK4S"
    assert any(i["check"] == "build_volume" for i in res["issues"])
    res = run("check_printability", object="Long", printer="Neptune 4 Max")
    assert not any(i["check"] == "build_volume" for i in res["issues"])
    bad = run.raw("check_printability", object="Long", printer="Makerbot Replicator")
    assert bad.is_error and "Prusa MK4" in bad.text


def test_rough_estimate_without_a_slicer(run, doc, root, Part):
    part(doc, "Cube", Part.makeBox(20, 20, 20))
    res = run("slice_for_print", objects=["Cube"], slicer="none", material="PETG", printer="Prusa MK4")
    assert res["slicer"] is None and res["estimate"]["rough"] is True and "rough" in res["note"].lower()
    assert 2.5 < res["estimate"]["filament_cm3"] < 4 and res["estimate"]["filament"] == "PETG"
    assert res["files"] == ["Cube.3mf"] and os.path.isfile(str(root / "Cube.3mf"))
    assert res["bed"]["fits"] is True and res["bed"]["build_volume_mm"] == [250, 210, 220]
    again = run.raw("slice_for_print", objects=["Cube"], slicer="none")
    assert again.is_error and "overwrite" in again.text


def test_too_big_for_the_bed_and_auto_orientation(run, doc, root, Part):
    part(doc, "Rail", Part.makeBox(20, 20, 240))  # taller than a MK4 (220 mm), fits lying down
    bad = run.raw("slice_for_print", objects=["Rail"], slicer="none", printer="Prusa MK4")
    assert bad.is_error and "does not fit" in bad.text
    res = run("slice_for_print", objects=["Rail"], slicer="none", printer="Prusa MK4", orientation="+X")
    assert res["bed"]["fits"] and max(res["bed"]["sizes_mm"]["Rail"][:2]) == pytest.approx(240, abs=0.5)
    res = run("slice_for_print", objects=["Rail"], slicer="none", printer="Prusa MK4", orientation="auto",
              overwrite=True)
    assert res["bed"]["fits"] and res["bed"]["sizes_mm"]["Rail"][2] == pytest.approx(20, abs=0.5)


@needs_prusa
def test_slicing_with_prusaslicer(run, doc, root, Part, monkeypatch):
    monkeypatch.setenv(finder.ENV_VAR, PRUSA[0].command[0])
    part(doc, "Cube", Part.makeBox(20, 20, 20))
    res = run("slice_for_print", objects=["Cube"], printer="Prusa MK4", material="PLA", copies=2)
    assert res["slicer"]["slicer"] == "PrusaSlicer" and res["presets"]["printer"].startswith("Original Prusa MK4")
    assert res["files"] == ["Cube.bgcode", "Cube.3mf"] and os.path.getsize(str(root / "Cube.bgcode")) > 1000
    est = res["estimate"]
    assert 4 < est["filament_cm3"] < 10 and est["print_time_s"] > 15 * 60 and est["cost"] > 0
    json.dumps(res)
    # estimate_cost uses the slice, per copy
    cost = run("estimate_cost", object="Cube", process="fdm", material="PLA")
    assert cost["details"]["print_time_h"] == pytest.approx(est["print_time_s"] / 3600.0 / 2, abs=0.01)
    assert cost["details"]["basis"].startswith("slicer")


@needs_prusa
def test_pause_and_filament_change_with_prusaslicer(run, doc, root, Part, monkeypatch):
    from openfillet.slicing import gcode

    monkeypatch.setenv(finder.ENV_VAR, PRUSA[0].command[0])
    part(doc, "Box", Part.makeBox(20, 20, 10))
    res = run("slice_for_print", objects=["Box"], printer="Prusa MK4", material="PLA", layer_height=0.2,
              pause_at=[4.0], color_change_at=[8.0])
    # text G-code instead of the MK4's binary, so the stops can go in
    assert res["files"] == ["Box.gcode", "Box.3mf"]
    stops = res["stops"]
    assert [(s["kind"], s["command"].split("\\n")[0], s["after_layer_z"]) for s in stops] == [
        ("pause", "M601", 4.0), ("color_change", "M600", 8.0)]
    with open(str(root / "Box.gcode"), encoding="utf-8") as fh:
        info = gcode.analyze(fh)
    assert [(p["command"], p["z"]) for p in info["pauses"]] == [("M601", 4.0), ("M600", 8.0)]
    out = run("inspect_gcode", path="Box.gcode", printer="Prusa MK4")
    assert out["slicer"].startswith("PrusaSlicer") and out["layers"] == 50 and out["bed"]["fits"]
    assert out["size_mm"][2] == 10.0 and out["print_time_s"] > 60
