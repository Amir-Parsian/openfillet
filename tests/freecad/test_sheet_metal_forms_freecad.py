"""Forms and self-clinching hardware on sheet metal parts in a real FreeCAD: the raised shapes in the
folded solid, the holes in the flat pattern, the FORM layer of the DXF, edits, checks and cost."""

import math
import os

import pytest

from openfillet.drawing2d import read_drawing
from openfillet.tools import sheet_metal_forms as smf


def solid_of(doc, res):
    return doc.getObject(res["created"]["name"]).Shape


def flat_of(doc, res):
    return doc.getObject(res["flat_pattern"]["object"]).Shape


def inside(shape, App, *p):
    return shape.isInside(App.Vector(*p), 1e-7, True)


def test_emboss_rib_and_louvre_are_raised_from_the_base(run, doc, App):
    t = 1.5
    res = run("sheet_metal", thickness=t, width=120, length=80, material="mild steel", forms=[
        {"id": "E1", "center": [30, 40], "diameter": 20, "height": 2},
        {"id": "R1", "type": "rib", "start": [60, 15], "end": [60, 65], "width": 10, "height": 2},
        {"id": "L1", "type": "louvre", "center": [95, 40], "length": 30, "width": 8, "height": 3},
    ])
    solid, flat = solid_of(doc, res), flat_of(doc, res)
    assert res["created"]["valid"] and res["created"]["solids"] == 1
    assert res["size"][2] == pytest.approx(t + 3)  # the louvre is the highest form
    # the emboss: material on top at its centre, hollow underneath
    assert inside(solid, App, 30, 40, t + 2 - 0.1)
    assert not inside(solid, App, 30, 40, 0.5)
    assert not inside(solid, App, 30, 40, t + 2 + 0.1)
    # the rib is a raised strip along its centre line
    assert inside(solid, App, 60, 40, t + 2 - 0.1) and not inside(solid, App, 60, 40, 0.5)
    # the louvre: a hood with its left side (toward +y for a louvre along x) open
    assert inside(solid, App, 95, 38, t + 3 - 0.1)
    assert not inside(solid, App, 95, 40 + 3.9, t + 1.0)  # in the opening
    # forms are formed from the blank: the flat pattern stays a plain rectangle
    assert flat.Area == pytest.approx(120 * 80, rel=1e-9)
    kinds = {f["id"]: f for f in res["forms"]}
    assert kinds["E1"]["footprint"] == "diameter 20" and kinds["R1"]["footprint"] == "60 x 10"


def test_forms_on_a_flange_and_downward(run, doc, App):
    t = 1.0
    res = run("sheet_metal", thickness=t, width=60, length=40, bend_radius=1,
              flanges=[{"id": "F1", "edge": "front", "height": 30}],
              forms=[{"id": "E1", "face": "F1", "center": [30, 18], "diameter": 12, "height": 1.5},
                     {"id": "E2", "center": [30, 25], "shape": "rect", "width": 20, "length": 10, "height": 1.5,
                      "side": "down"}])
    solid = solid_of(doc, res)
    assert res["created"]["valid"] and res["created"]["solids"] == 1
    # E2 hangs below the base
    assert solid.BoundBox.ZMin == pytest.approx(-1.5, abs=1e-6)
    assert inside(solid, App, 30, 25, -1.5 + 0.1) and not inside(solid, App, 30, 25, t - 0.1)
    # E1 on the front flange (standing at y = 0 to t, v measured up from the virtual sharp): raised toward
    # the part's inside (+y), the side of the base's top face
    assert solid.BoundBox.YMin == pytest.approx(0.0, abs=1e-6)
    assert inside(solid, App, 30, t + 1.5 - 0.1, 18) and not inside(solid, App, 30, 0.5, 18)


def test_extruded_hole_has_a_collar_and_a_pilot_hole_in_the_blank(run, doc, App):
    t = 1.5
    res = run("sheet_metal", thickness=t, width=40, length=40,
              forms=[{"id": "X1", "type": "extruded_hole", "center": [20, 20], "thread": "M4"}])
    solid, flat = solid_of(doc, res), flat_of(doc, res)
    row = res["forms"][0]
    h = row["collar_height"]
    assert row["thread"] == "M4" and row["bore"] == pytest.approx(3.3) and t < h <= 2 * t
    pilot = row["pilot_hole"]
    assert pilot == pytest.approx(3.3 / 2, abs=2e-3)  # the default height leaves a pilot of half the bore
    # the blank has the pilot hole
    circles = [e for e in flat.Edges if type(e.Curve).__name__ == "Circle"]
    assert [round(2 * e.Curve.Radius, 3) for e in circles] == [round(pilot, 3)]
    # the folded part: a 3.3 mm bore through a collar standing h from the bottom face
    assert solid.BoundBox.ZMax == pytest.approx(h)
    assert not inside(solid, App, 20, 20, 0.5)
    assert inside(solid, App, 20 + 1.65 + 0.3, 20, h - 0.2)
    # the collar holds the metal of the pilot hole (constant volume)
    collar = math.pi / 4 * ((3.3 + 1.2) ** 2 - 3.3 ** 2) * (h - t)
    disc = math.pi / 4 * (3.3 ** 2 - pilot ** 2) * t
    assert collar == pytest.approx(disc, rel=1e-3)  # pilot_hole is rounded to 0.001 mm


def test_self_clinching_hardware_cuts_mounting_holes_and_adds_a_hardware_object(run, doc, App):
    res = run("sheet_metal", thickness=1.5, width=80, length=50, material="aluminium 5052",
              hardware=[{"id": "P1", "type": "nut", "thread": "M4", "center": [15, 25]},
                        {"id": "P2", "type": "stud", "thread": "M5", "center": [40, 25], "length": 12},
                        {"id": "P3", "type": "standoff", "thread": "M3", "center": [65, 25], "side": "down"}])
    solid, flat = solid_of(doc, res), flat_of(doc, res)
    holes = sorted(round(2 * e.Curve.Radius, 3) for e in flat.Edges if type(e.Curve).__name__ == "Circle")
    assert holes == sorted([smf.NUTS["M4"][0], smf.STUDS["M5"][0], smf.STANDOFFS["M3"][0]])
    assert not inside(solid, App, 15, 25, 0.75)  # the mounting hole
    hw = doc.getObject(res["hardware_object"])
    assert hw is not None and len(hw.Shape.Solids) == 3
    bb = hw.Shape.BoundBox
    assert bb.ZMax == pytest.approx(1.5 + 12)  # the stud
    assert bb.ZMin == pytest.approx(-smf.DEFAULT_LENGTH["standoff"])  # the standoff, below
    assert res["hardware"][0]["min_edge_distance"] == smf.NUTS["M4"][2]
    # the part's own volume is the sheet's: the fasteners are a separate object
    assert solid.Volume == pytest.approx(flat.Area * 1.5, rel=1e-9)
    # removing all hardware removes the object
    run("sheet_metal", object=res["created"]["name"], remove=["P1", "P2", "P3"])
    assert doc.getObject(res["hardware_object"]) is None


def test_edit_forms_by_id_and_remove_them_with_their_flange(run, doc):
    res = run("sheet_metal", thickness=1, width=60, length=40,
              flanges=[{"id": "F1", "edge": "back", "height": 25}],
              forms=[{"id": "E1", "center": [20, 20], "diameter": 10, "height": 1.5},
                     {"id": "E2", "face": "F1", "center": [30, 14], "diameter": 8, "height": 1}])
    name = res["created"]["name"]
    out = run("sheet_metal", object=name, forms=[{"id": "E1", "height": 2.5}])
    assert "form E1: height" in out["changed"]
    assert [f["height"] for f in out["forms"] if f["id"] == "E1"] == [2.5]
    out = run("sheet_metal", object=name, remove=["F1"])
    assert any("E2" in c for c in out["changed"])
    assert [f["id"] for f in out["forms"]] == ["E1"]


def test_errors_for_forms_on_bends_and_impossible_forms(run, doc):
    base = dict(thickness=1.5, width=60, length=40, flanges=[{"id": "F1", "edge": "front", "height": 20}])
    err = run.raw("sheet_metal", forms=[{"center": [30, 1], "diameter": 10, "height": 1}], **base)
    assert err.is_error and "bend" in err.text
    err = run.raw("sheet_metal", forms=[{"center": [30, 20], "diameter": 4, "height": 3}], **base)
    assert err.is_error and "too narrow" in err.text
    err = run.raw("sheet_metal", hardware=[{"thread": "M12", "center": [30, 20]}], **base)
    assert err.is_error and "M8" in err.text


def test_flat_pattern_dxf_has_the_form_layer(run, doc, tmp_path):
    res = run("sheet_metal", thickness=1.5, width=120, length=80, forms=[
        {"id": "E1", "center": [30, 40], "diameter": 20, "height": 2},
        {"id": "R1", "type": "rib", "start": [60, 15], "end": [60, 65], "width": 10, "height": 2},
        {"id": "X1", "type": "extruded_hole", "center": [95, 40], "thread": "M5"}])
    path = os.path.join(str(tmp_path), "flat.dxf")
    out = run("export_flat_pattern", object=res["created"]["name"], path=path)
    assert "FORM" in out["layers"]
    drawing = read_drawing(path)
    form = [e for e in drawing.entities if e.layer == "FORM"]
    kinds = sorted(type(e).__name__ for e in form)
    # emboss circle + its cross, rib: two lines, two arcs + its cross, collar circle
    assert kinds.count("Circle") == 2 and kinds.count("Arc") == 2 and kinds.count("Line") == 6
    svg = run("export_flat_pattern", object=res["created"]["name"], path=os.path.join(str(tmp_path), "flat.svg"))
    assert "FORM" in svg["layers"]


def test_design_checks_and_cost_include_forms_and_hardware(run, doc):
    res = run("sheet_metal", thickness=1.0, width=80, length=50, material="stainless 304",
              flanges=[{"id": "F1", "edge": "front", "height": 20}],
              forms=[{"id": "E1", "center": [40, 9], "diameter": 8, "height": 1.2},
                     {"id": "R1", "type": "rib", "start": [10, 30], "end": [60, 30], "width": 8, "height": 3.5}],
              hardware=[{"id": "P1", "type": "nut", "thread": "M6", "center": [70, 42]}])
    name = res["created"]["name"]
    dfm = run("check_manufacturability", object=name, process="sheet_metal")
    found = {(i["check"], i.get("feature")) for i in dfm["issues"]}
    assert ("form_bend_distance", "E1") in found
    assert ("form_height", "R1") in found
    assert ("hardware_edge_distance", "P1") in found
    assert ("hardware_sheet", "P1") in found  # M6 nut needs 1.4 mm
    assert any(i["check"] == "hardware_sheet" and "stainless" in i["message"] for i in dfm["issues"])
    cost = run("estimate_cost", object=name, process="sheet_metal", quantities=[10])
    assert cost["per_part_costs"]["forming"] == pytest.approx(2 * 0.3)
    assert cost["per_part_costs"]["hardware"] == pytest.approx(0.25)
    assert cost["per_batch_costs"]["form_setup"] == pytest.approx(2 * 25.0)
    assert cost["details"]["forms"] == 2 and cost["details"]["hardware"] == 1
