"""Sheet metal parts in a real FreeCAD: the folded solid, the flat pattern and its DXF, edits and the
manufacturability checks (``sheet_metal`` and ``export_flat_pattern``)."""

import math
import os

import pytest

from openfillet.drawing2d import read_drawing
from openfillet.tools import sheet_metal as sm


def bend_deduction(angle, radius, k, t):
    return 2 * (radius + t) * math.tan(math.radians(angle) / 2) - math.radians(angle) * (radius + k * t)


def solid_of(doc, res):
    return doc.getObject(res["created"]["name"]).Shape


def flat_of(doc, res):
    return doc.getObject(res["flat_pattern"]["object"]).Shape


def inside(shape, App, *p):
    return shape.isInside(App.Vector(*p), 1e-7, True)


# ----------------------------------------------------------------------------------------------
# the folded part and the flat pattern
# ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("k", [0.33, 0.4, 0.5])
def test_l_bracket_flat_length_is_the_developed_length(run, doc, k):
    t, R, A, B, W = 2.0, 3.0, 40.0, 30.0, 50.0
    res = run("sheet_metal", thickness=t, bend_radius=R, k_factor=k, width=W, length=A,
              flanges=[{"edge": "front", "height": B}])
    solid, flat = solid_of(doc, res), flat_of(doc, res)
    assert res["created"]["valid"] and res["created"]["solids"] == 1
    assert res["size"] == pytest.approx([W, A, B])  # outside dimensions
    developed = A + B - bend_deduction(90, R, k, t)
    assert flat.BoundBox.YLength == pytest.approx(developed, abs=1e-6)
    assert flat.BoundBox.XLength == pytest.approx(W, abs=1e-9)
    assert flat.Area == pytest.approx(W * developed, rel=1e-9)
    bend = res["bends"][0]
    assert bend["k_factor"] == k and bend["bend_deduction"] == pytest.approx(bend_deduction(90, R, k, t), abs=1e-4)
    # one bend: an inner and an outer cylinder of the inside radius and inside radius + t
    radii = sorted(round(f.Surface.Radius, 6) for f in solid.Faces if type(f.Surface).__name__ == "Cylinder")
    assert radii == [R, R + t]
    # folded volume = flat area x thickness, plus what the neutral fibre's offset from the middle adds
    extra = math.pi / 2 * t * W * (0.5 - k) * t
    assert solid.Volume == pytest.approx(flat.Area * t + extra, rel=1e-9)
    if k == 0.5:
        assert solid.Volume == pytest.approx(flat.Area * t, rel=1e-9)


def test_k_factor_from_the_material_chart_and_a_bend_table(run, doc):
    res = run("sheet_metal", thickness=1.5, width=60, length=30, material="aluminium 6061",
              flanges=[{"edge": "back", "height": 20}])
    assert res["material_class"] == "soft" and res["bends"][0]["k_factor"] == 0.33  # R = t: first row
    assert res["created"]["material"] == "Aluminium 6061-T6"  # also assigned for mass_properties
    res = run("sheet_metal", thickness=2, bend_radius=7, width=60, length=30, material="stainless 304",
              flanges=[{"edge": "back", "height": 20}])
    assert res["bends"][0]["k_factor"] == 0.5  # R/t > 3
    res = run("sheet_metal", thickness=2, bend_radius=2, width=60, length=30, bend_table=[[2, 2, 0.41]],
              flanges=[{"edge": "back", "height": 20}])
    assert res["bends"][0]["k_factor"] == 0.41 and res["bends"][0]["k_source"] == "bend table"


def test_box_closes_without_overlaps(run, doc, App):
    t, W, L, H, R = 1.5, 100.0, 60.0, 25.0, 1.5
    res = run("sheet_metal", thickness=t, width=W, length=L, k_factor=0.5,
              flanges=[{"edge": e, "height": H} for e in ("front", "right", "back", "left")])
    solid, flat = solid_of(doc, res), flat_of(doc, res)
    assert res["created"]["valid"] and res["created"]["solids"] == 1 and solid.isValid()
    assert res["size"] == pytest.approx([W, L, H])
    # no overlap anywhere: the solid's volume is exactly its plates and bends (each counted once), and with
    # K = 0.5 the flat blank holds the same material
    assert solid.Volume == pytest.approx(flat.Area * t, rel=1e-9)
    ends = {f["face"]: f["ends"] for f in res["faces"] if f["face"] != "base"}
    assert ends["F1"] == ends["F3"] == {"start": "overlap", "end": "overlap"}  # the long sides cover the corners
    assert ends["F2"] == ends["F4"] == {"start": "butt", "end": "butt"}
    # the corner is closed above the bends: the front flange runs to the corner, the side stops 0.2 mm short
    sb = R + t
    for x in (W - 0.01, W - t / 2, 0.01):
        assert inside(solid, App, x, t / 2, H - 1)  # front flange, out to the corner
    assert inside(solid, App, W - t / 2, t + 0.2 + 0.05, H - 1)  # side flange begins just past the gap
    assert not inside(solid, App, W - t / 2, t + 0.1, H - 1)  # the 0.2 mm gap
    assert not inside(solid, App, W - sb / 2, sb / 2, sb / 2)  # corner relief below the flat parts
    # the flat pattern: one face with the four corner relief notches
    assert len(flat.Faces) == 1 and len(flat.Wires) == 1


def test_c_channel_hem_and_jog(run, doc, App):
    t = 2.0
    res = run("sheet_metal", thickness=t, width=50, length=60, flanges=[
        {"edge": "left", "height": 30}, {"edge": "right", "height": 30},
        {"edge": "F1", "height": 10}, {"edge": "F2", "height": 10}])
    solid = solid_of(doc, res)
    assert res["size"] == pytest.approx([50, 60, 30]) and res["created"]["valid"]
    assert inside(solid, App, 9, 30, 30 - t / 2)  # the left lip reaches 10 mm in from the outside
    assert not inside(solid, App, 11, 30, 30 - t / 2)
    assert len(res["bends"]) == 4

    res = run("sheet_metal", thickness=1, width=60, length=40, flanges=[
        {"edge": "back", "type": "hem", "height": 8}, {"edge": "right", "type": "jog", "offset": 6, "height": 15}])
    solid = solid_of(doc, res)
    assert res["created"]["valid"] and res["created"]["solids"] == 1
    # the hem folds back over the top face, 8 mm from the edge, with a 1 mm gap (default: t)
    assert inside(solid, App, 30, 40 - 7, 1 + 1 + 0.5) and not inside(solid, App, 30, 40 - 7, 1.5)
    assert not inside(solid, App, 30, 40 - 8.5, 2.5)
    # the jog steps the sheet up by 6 mm (bottom to bottom) and reaches 15 mm past the edge
    assert res["size"][0] == pytest.approx(75) and inside(solid, App, 74.5, 20, 6.5)
    assert not inside(solid, App, 74.5, 20, 0.5)
    jog = next(f for f in res["faces"] if f["face"] == "J1")
    assert jog["jog_offset"] == 6


def test_angled_flange_and_outline_base(run, doc, App):
    # a pentagon base with a 45 deg flange bent down on its slanted edge (135 and 90 deg corners)
    res = run("sheet_metal", thickness=2, outline=[[0, 0], [60, 0], [80, 20], [60, 40], [0, 40]],
              flanges=[{"edge": "E2", "height": 20, "angle": 45, "direction": "down"}])
    assert res["created"]["valid"] and res["created"]["solids"] == 1
    bend = res["bends"][0]
    assert bend["angle"] == 45 and bend["direction"] == "down" and bend["on"] == "E2"
    flat = flat_of(doc, res)
    developed = 20 - bend_deduction(45, 2, bend["k_factor"], 2)
    edge_len = math.hypot(20, 20)
    base_area = 60 * 40 + 20 * 40 / 2.0
    # the flange adds a strip as wide as the edge; the base loses its setback strip
    assert flat.Area == pytest.approx(base_area + edge_len * developed, rel=1e-9)
    # from the top face down to the far corner of the flange's end (its inside face, below the outside)
    assert res["size"][2] == pytest.approx(20 * math.sin(math.radians(45)) + 2 * math.cos(math.radians(45)), abs=1e-4)
    # at an acute corner the bend stops where its inside meets the other edge, inside the outline
    res = run("sheet_metal", thickness=2, outline=[[0, 0], [80, 0], [60, 40], [0, 40]],
              flanges=[{"edge": "E2", "height": 20}])
    bend = res["bends"][0]
    sb = 4.0  # R + t
    angle = math.atan2(40, 20)  # the corner at (80, 0)
    assert bend["width"] == pytest.approx(math.hypot(20, 40) - sb / math.tan(angle), abs=1e-4)
    assert flat_of(doc, res).BoundBox.YMin == pytest.approx(0, abs=1e-9)


# ----------------------------------------------------------------------------------------------
# cutouts and the DXF
# ----------------------------------------------------------------------------------------------

def test_flange_holes_are_in_place_in_the_flat_dxf(run, doc, App, tmp_path):
    t, R, k = 2.0, 2.0, 0.4
    res = run("sheet_metal", thickness=t, bend_radius=R, k_factor=k, width=80, length=50, flanges=[
        {"edge": "front", "height": 30}, {"edge": "right", "height": 25}], cutouts=[
        {"face": "F1", "center": [20, 18], "diameter": 6},
        {"face": "F2", "center": [30, 15], "diameter": 4},
        {"face": "base", "center": [40, 25], "diameter": 10},
        {"face": "base", "shape": "rect", "center": [40, 40], "width": 20, "height": 6, "radius": 2}])
    solid = solid_of(doc, res)
    bd = bend_deduction(90, R, k, t)
    # in 3D: the front flange's hole at x = u, z = v, through y = 0..t; the right one at y = u, z = v
    assert not inside(solid, App, 20, t / 2, 18) and inside(solid, App, 20, t / 2, 18 + 3.5)
    assert not inside(solid, App, 80 - t / 2, 30, 15) and inside(solid, App, 80 - t / 2, 30, 15 + 2.5)
    out = run("export_flat_pattern", object=res["created"]["name"], path=str(tmp_path / "flat.dxf"),
              move_to_origin=False)
    drawing = read_drawing(out["exported"])
    circles = sorted((round(e.center[0], 6), round(e.center[1], 6), round(e.radius, 6))
                     for e in drawing.entities if type(e).__name__ == "Circle")
    # flat pattern = the base's x, y; the front flange unfolds to -y, the right one to +x
    assert circles == sorted([(20.0, round(-(18 - bd), 6), 3.0), (round(80 + 15 - bd, 6), 30.0, 2.0),
                              (40.0, 25.0, 5.0)])
    assert drawing.layers.get("BEND") == 2 and drawing.skipped.get("text (TEXT)") == 2
    with open(out["exported"]) as fh:
        text = fh.read()
    assert "F1 UP 90%%d R2" in text and "BEND_NOTES" in text and "DASHED" in text
    bend_y = (R + t) - math.pi / 2 * (R + k * t) / 2  # the front bend's centre line
    assert out["bends"][0]["line"][0][1] == pytest.approx(bend_y, abs=1e-4)
    assert out["contours"]["open"] == 0 and out["size"][1] == pytest.approx(50 + 30 - bd, abs=1e-4)
    # move_to_origin (the default) shifts the blank; the result says where the base's origin went
    moved = run("export_flat_pattern", object=res["flat_pattern"]["object"], path=str(tmp_path / "flat.svg"))
    assert moved["base_origin_in_file"] == pytest.approx([0, 30 - bd], abs=1e-4)
    assert os.path.getsize(moved["exported"]) > 0
    err = run.raw("export_flat_pattern", object=res["created"]["name"], path=str(tmp_path / "flat.dxf"))
    assert err.is_error and "overwrite" in err.text


def test_reliefs_where_a_flange_ends_inside_its_edge(run, doc, App):
    t = 1.0
    res = run("sheet_metal", thickness=t, width=60, length=40, flanges=[
        {"edge": "front", "height": 15, "offset_start": 10, "offset_end": 10}])
    solid = solid_of(doc, res)
    face = next(f for f in res["faces"] if f["face"] == "F1")
    assert face["ends"] == {"start": "interior", "end": "interior"} and face["relief"] == "rect"
    # a t wide slot beside each end of the bend, t past the bend's start
    sb = 2 * t
    assert not inside(solid, App, 10 - t / 2, sb + t / 2, t / 2)
    assert inside(solid, App, 10 - t / 2, sb + t + 0.1, t / 2)
    assert inside(solid, App, 10 - t - 0.1, 0.1, t / 2)  # the base goes on to its edge beside the relief


# ----------------------------------------------------------------------------------------------
# changes, errors, checks
# ----------------------------------------------------------------------------------------------

def test_edit_regenerates_the_part_and_the_flat_pattern(run, doc, App):
    res = run("sheet_metal", thickness=2, width=50, length=40, k_factor=0.5,
              flanges=[{"edge": "left", "height": 30}, {"edge": "right", "height": 30}],
              cutouts=[{"face": "base", "center": [25, 20], "diameter": 8}])
    name = res["created"]["name"]
    part = doc.getObject(name)
    part.Placement.Base = App.Vector(100, 0, 0)  # moved by the user
    cut = doc.addObject("Part::Cut", "Notch")  # a later feature on the part
    cut.Base = part
    cut.Tool = doc.addObject("Part::Box", "Cutter")
    cut.Tool.Placement.Base = App.Vector(95, 10, 10)  # through the left flange
    doc.recompute()
    out = run("sheet_metal", object=name, thickness=1.5, flanges=[{"id": "F2", "height": 20}])
    assert out["changed"] == ["thickness", "flange F2: height"]
    assert out["created"]["name"] == name and out["size"] == pytest.approx([50, 40, 30])
    assert doc.getObject(name).Placement.Base == App.Vector(100, 0, 0)
    solid, flat = doc.getObject(name).Shape, flat_of(doc, out)
    assert solid.Volume == pytest.approx(flat.Area * 1.5, rel=1e-9)
    assert flat.BoundBox.XLength == pytest.approx(50 + 30 + 20 - 2 * bend_deduction(90, 1.5, 0.5, 1.5), abs=1e-6)
    doc.recompute()
    assert cut.Shape.isValid() and cut.Shape.Volume < solid.Volume
    stored = sm.normalize(__import__("json").loads(getattr(doc.getObject(name), sm.DESCRIPTION_PROPERTY)))
    assert stored["thickness"] == 1.5 and "bend_radius" not in stored  # still follows the thickness
    assert out["inside_radius"] == 1.5
    # remove a flange and add a hem; the cutout stays
    out = run("sheet_metal", object=res["flat_pattern"]["object"], remove=["F1"],
              flanges=[{"edge": "front", "type": "hem", "height": 6}])
    assert [b["id"] for b in out["bends"]] == ["F2", "H1"] and out["size"][0] == pytest.approx(50 - 0)
    nothing = run.raw("sheet_metal", object=name)
    assert nothing.is_error and "nothing to change" in nothing.text


def test_impossible_parts_are_refused_and_rolled_back(run, doc):
    before = len(doc.Objects)
    cases = [
        (dict(flanges=[{"edge": "front", "height": 30}],
              cutouts=[{"face": "F1", "center": [25, 2], "diameter": 3}]), "crosses the bend F1 zone"),
        (dict(flanges=[{"edge": "front", "height": 2.5}]), "shorter than its bend"),
        (dict(flanges=[{"edge": "front", "height": 30, "offset_end": 20}, {"edge": "front", "height": 30,
                                                                             "offset_start": 20}]), "overlap"),
        (dict(width=60, flanges=[{"edge": "left", "height": 40, "angle": 150}, {"edge": "right", "height": 40,
                                                                                "angle": 150}]), "collide"),
        (dict(flanges=[{"edge": "top", "height": 10}]), "unknown edge"),
        (dict(cutouts=[{"face": "base", "center": [500, 500], "diameter": 3}]), "removes nothing"),
    ]
    for extra, message in cases:
        args = dict(thickness=2, width=50, length=40)
        args.update(extra)
        res = run.raw("sheet_metal", **args)
        assert res.is_error and message in res.text, (extra, res.text)
    assert len(doc.Objects) == before
    # an L-shaped base with flanges on both edges of its inside corner unfolds onto itself
    res = run.raw("sheet_metal", thickness=1, outline=[[0, 0], [60, 0], [60, 20], [20, 20], [20, 50], [0, 50]],
                  flanges=[{"edge": "E3", "height": 15}, {"edge": "E4", "height": 15}])
    assert res.is_error and "overlaps itself" in res.text
    res = run("sheet_metal", thickness=1, outline=[[0, 0], [60, 0], [60, 20], [20, 20], [20, 50], [0, 50]],
              flanges=[{"edge": "E3", "height": 15}])
    face = next(f for f in res["faces"] if f["face"] == "F1")
    assert face["ends"]["end"] == "interior" and face["relief"] == "rect"  # the base goes on past the inside corner


def test_manufacturability_reads_the_description(run, doc):
    res = run("sheet_metal", thickness=2, width=60, length=40, flanges=[
        {"edge": "front", "height": 6}, {"edge": "back", "height": 25, "offset_start": 10, "relief": "none"}],
        cutouts=[{"face": "base", "shape": "rect", "center": [30, 10], "width": 10, "height": 4}])
    rep = run("check_manufacturability", object=res["created"]["name"], process="sheet_metal")
    assert rep["parameters"]["sheet_thickness"] == 2 and rep["sheet_metal"]["flanges"] == 2
    checks = {c["check"]: c["status"] for c in rep["checks"]}
    assert checks["flange_length"] == "warn" and checks["bend_relief"] == "warn"
    assert checks["cutout_bend_distance"] == "warn" and checks["bend_radius"] == "pass"
    found = {i["check"]: i for i in rep["issues"]}
    assert found["flange_length"]["value"] == 6 and found["flange_length"]["limit"] == 8
    assert "F2" in found["bend_relief"]["message"]
    assert found["cutout_bend_distance"]["value"] == pytest.approx(10 - 2 - 4, abs=1e-6)  # to the bend's start
    good = run("sheet_metal", thickness=2, width=60, length=40, flanges=[{"edge": "front", "height": 20}])
    rep = run("check_manufacturability", object=good["created"]["name"], process="sheet_metal")
    assert rep["verdict"] == "pass", rep["issues"]


# ----------------------------------------------------------------------------------------------
# shop-floor numbers: gauge, press brake, bend order, blank, setup sheet, bend layers, grain
# ----------------------------------------------------------------------------------------------

def test_gauge_press_brake_bend_order_and_blank(run, doc):
    res = run("sheet_metal", gauge=16, material="stainless 304", width=50, length=100, grain="y",
              flanges=[{"edge": "left", "height": 30}, {"edge": "right", "height": 30},
                       {"edge": "F1", "height": 10}, {"edge": "F2", "height": 10}])
    t = 0.0625 * 25.4
    assert res["thickness"] == pytest.approx(t, abs=1e-3) and res["gauge"].startswith("16 gauge stainless")
    assert res["material_class"] == "hard" and res["grain"] == "y"
    pb = res["press_brake"]
    assert pb["v_die_mm"] == 12 and "Stainless steel 304" in pb["material"]
    f1 = next(b for b in res["bends"] if b["id"] == "F1")
    assert f1["bend_to_deg"] > 90 and f1["springback_deg"] > 0 and f1["to_grain"] == "along the grain"
    assert f1["force_kn"] == pytest.approx(1.42 * 505 * t * t * 0.1 / 12, rel=0.01)  # 100 mm bend, 304's own Rm
    assert [o["bend"] for o in res["bend_order"]][:2] in (["F3", "F4"], ["F4", "F3"])
    flat = flat_of(doc, res)
    blank = res["blank"]
    assert blank["size_mm"] == pytest.approx([flat.BoundBox.XLength, flat.BoundBox.YLength], abs=0.01)
    assert blank["mass_kg"] == pytest.approx(flat.Area * t * 8000e-9, rel=1e-3)
    assert blank["per_sheet"] > 0 and blank["turned_on_sheet"] is True  # grain y: along the sheet's length
    # the grain check flags the bends along the rolling direction
    rep = run("check_manufacturability", object=res["created"]["name"], process="sheet_metal")
    grain = [i for i in rep["issues"] if i["check"] == "grain_direction"]
    assert sorted(i["feature"] for i in grain) == ["F1", "F2", "F3", "F4"]
    # an edit to the thickness replaces the gauge
    thick = run("sheet_metal", object=res["created"]["name"], thickness=2)
    assert thick["thickness"] == 2 and "gauge" not in thick


def test_setup_sheet_and_bend_layers(run, doc, tmp_path):
    import csv

    res = run("sheet_metal", thickness=2, width=60, length=40, material="S235",
              flanges=[{"edge": "front", "height": 20}, {"edge": "back", "height": 20, "direction": "down"}])
    name = res["created"]["name"]
    sheet = run("export_flat_pattern", object=name, path=str(tmp_path / "setup.csv"))
    assert sheet["bends"] == 2 and sheet["press_brake"]["v_die_mm"] == 16
    with open(str(tmp_path / "setup.csv"), encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0][:4] == ["step", "bend", "direction", "angle_deg"]
    assert sorted(r[2] for r in rows[1:]) == ["DOWN", "UP"] and all(float(r[4]) > 90 for r in rows[1:])
    out = run("export_flat_pattern", object=name, path=str(tmp_path / "split.dxf"), bend_layers="by_direction")
    drawing = read_drawing(str(tmp_path / "split.dxf"))
    assert drawing.layers["BEND_UP"] == 1 and drawing.layers["BEND_DOWN"] == 1 and "BEND" not in drawing.layers
    assert set(out["layers"]) >= {"OUTLINE", "BEND_UP", "BEND_DOWN"} and out["bend_order"]
    plain = run("export_flat_pattern", object=name, path=str(tmp_path / "plain.dxf"))
    assert read_drawing(str(tmp_path / "plain.dxf")).layers["BEND"] == 2 and plain["bends"][0]["bend_to_deg"] > 90
    bad = run.raw("export_flat_pattern", object=name, path=str(tmp_path / "x.txt"))
    assert bad.is_error and ".csv" in bad.text
