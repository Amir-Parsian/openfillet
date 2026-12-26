"""Unfolding bent solids that were not made with sheet_metal (``unfold_sheet_metal``): parts built with
the sheet_metal tool, written to STEP and read back as plain solids, must unfold to the same flat
pattern; solids that are not sheet metal are refused."""

import math

import pytest

from openfillet.drawing2d import read_drawing


def refused(run, name, **args):
    res = run.raw(name, **args)
    assert res.is_error, res.text
    return res.text


def imported(App, doc, run, tmp_path, name, **desc):
    """A sheet_metal part written to STEP and read back as a plain solid, and its sheet_metal result."""
    import Part

    res = run("sheet_metal", **desc)
    part = doc.getObject(res["created"]["name"])
    path = str(tmp_path / (name + ".step"))
    part.Shape.exportStep(path)
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.read(path)
    doc.recompute()
    return obj, res


def flat_shape(doc, res):
    return doc.getObject(res["flat_pattern"]["object"]).Shape


def sizes(shape):
    return sorted([shape.BoundBox.XLength, shape.BoundBox.YLength])


PARTS = {
    "l_bracket": dict(thickness=2, bend_radius=3, k_factor=0.4, width=50, length=40,
                      flanges=[{"edge": "front", "height": 30}]),
    "box": dict(thickness=1.5, k_factor=0.42, width=100, length=60,
                flanges=[{"edge": e, "height": 25} for e in ("front", "right", "back", "left")],
                cutouts=[{"face": "F1", "center": [50, 12], "diameter": 6},
                         {"face": "F2", "shape": "slot", "center": [30, 14], "length": 12, "width": 4},
                         {"face": "base", "center": [30, 30], "diameter": 8}]),
    "channel_hem_jog": dict(thickness=1, k_factor=0.44, width=60, length=40,
                            flanges=[{"edge": "left", "height": 30}, {"edge": "F1", "height": 10},
                                     {"edge": "back", "type": "hem", "height": 8},
                                     {"edge": "right", "type": "jog", "offset": 6, "height": 15}]),
    "angled": dict(thickness=2, k_factor=0.33, outline=[[0, 0], [60, 0], [80, 20], [60, 40], [0, 40]],
                   flanges=[{"edge": "E2", "height": 20, "angle": 45, "direction": "down"},
                            {"edge": "E4", "height": 15, "angle": 120}]),
}


@pytest.mark.parametrize("name", sorted(PARTS))
def test_imported_parts_unfold_to_the_sheet_metal_flat_pattern(App, doc, run, tmp_path, name):
    desc = PARTS[name]
    obj, made = imported(App, doc, run, tmp_path, name, **desc)
    res = run("unfold_sheet_metal", object=obj.Name, k_factor=desc["k_factor"])
    flat = flat_shape(doc, res)
    want = flat_shape(doc, made)
    assert res["thickness"] == pytest.approx(desc["thickness"], abs=1e-6)
    assert flat.Area == pytest.approx(want.Area, rel=1e-7)
    assert sizes(flat) == pytest.approx(sizes(want), abs=1e-5)
    assert len(flat.Edges) == len(want.Edges)
    assert res["volume"] == pytest.approx(res["sheet_volume"], rel=1e-6)
    # the same bends, with the same allowances
    got = sorted((b["angle"], b["inside_radius"], b["bend_allowance"]) for b in res["bends"])
    exp = sorted((b["angle"], b["inside_radius"], b["bend_allowance"]) for b in made["bends"])
    assert [x for row in got for x in row] == pytest.approx([x for row in exp for x in row], abs=1e-3)
    assert all(b["k_source"] == "given" for b in res["bends"])
    assert not doc.getObject(res["flat_pattern"]["object"]).Visibility


def test_unfolded_dxf_has_the_holes_and_bend_lines(App, doc, run, tmp_path):
    obj, made = imported(App, doc, run, tmp_path, "box", **PARTS["box"])
    run("unfold_sheet_metal", object=obj.Name, k_factor=0.42)
    mine = run("export_flat_pattern", object=made["created"]["name"], path=str(tmp_path / "made.dxf"))
    out = run("export_flat_pattern", object=obj.Name, path=str(tmp_path / "unfolded.dxf"))
    assert sorted(out["size"]) == pytest.approx(sorted(mine["size"]), abs=1e-4)
    assert out["circles"] == mine["circles"] and out["contours"] == mine["contours"]
    assert len(out["bends"]) == 4 and all(b["note"].endswith("UP 90\u00b0 R1.5") for b in out["bends"])
    drawing = read_drawing(str(tmp_path / "unfolded.dxf"))
    assert drawing.layers["BEND"] == 4 and drawing.skipped["text (TEXT)"] == 4
    # the bend lines are as long as the bends are wide

    def lengths(rows):
        return sorted(math.hypot(b["line"][1][0] - b["line"][0][0], b["line"][1][1] - b["line"][0][1]) for b in rows)

    assert lengths(out["bends"]) == pytest.approx(lengths(mine["bends"]), abs=1e-4)
    # the flat pattern object exports too
    flat = run("export_flat_pattern", object=obj.Name + "_Flat", path=str(tmp_path / "f.svg"))
    assert flat["area"] == pytest.approx(out["area"])


def test_drilled_sheet_metal_part_unfolds_with_its_holes(App, doc, run, tmp_path):
    import Part

    res = run("sheet_metal", thickness=2, width=50, length=40, material="mild steel",
              flanges=[{"edge": "front", "height": 30}])
    part = doc.getObject(res["created"]["name"])
    tool = doc.addObject("Part::Feature", "Drill")
    tool.Shape = Part.makeCylinder(3, 10, App.Vector(25, -2, 18), App.Vector(0, 1, 0))
    cut = doc.addObject("Part::Cut", "Drilled")
    cut.Base, cut.Tool = part, tool
    doc.recompute()
    assert "unfold_sheet_metal first" in refused(run, "export_flat_pattern", object=cut.Name,
                                                 path=str(tmp_path / "x.dxf"))
    out = run("unfold_sheet_metal", object=cut.Name)
    # the K-factor follows the sheet_metal part it was made from (mild steel, R = t: 0.38)
    assert out["bends"][0]["k_factor"] == 0.38 and out["bends"][0]["k_source"].startswith("chart (medium")
    want = flat_shape(doc, res).Area - math.pi * 9
    assert out["flat_pattern"]["area"] == pytest.approx(want, abs=1e-3)
    dxf = run("export_flat_pattern", object=cut.Name, path=str(tmp_path / "drilled.dxf"))
    assert len(dxf["circles"]) == 1 and dxf["contours"]["closed"] == 2
    # the sheet_metal part itself already has its flat pattern
    assert "has its flat pattern already" in refused(run, "unfold_sheet_metal", object=part.Name)
    # unfolding again replaces the flat pattern object, with another K-factor
    again = run("unfold_sheet_metal", object=cut.Name, k_factor=0.5)
    assert again["flat_pattern"]["object"] == out["flat_pattern"]["object"]
    assert again["flat_pattern"]["area"] > out["flat_pattern"]["area"]


def test_material_sets_the_k_factor(App, doc, run, tmp_path):
    obj, _made = imported(App, doc, run, tmp_path, "l", thickness=2, width=50, length=40,
                          flanges=[{"edge": "front", "height": 30}])
    soft = run("unfold_sheet_metal", object=obj.Name, material="aluminium 5052")
    assert soft["bends"][0]["k_factor"] == 0.33
    hard = run("unfold_sheet_metal", object=obj.Name, material="stainless 304")
    assert hard["bends"][0]["k_factor"] == 0.4
    table = run("unfold_sheet_metal", object=obj.Name, bend_table=[[2, 2, 0.41]])
    assert table["bends"][0]["k_factor"] == 0.41 and table["bends"][0]["k_source"] == "bend table"
    plain = run("unfold_sheet_metal", object=obj.Name)
    assert plain["bends"][0]["k_factor"] == 0.38 and "generic medium" in plain["notes"][0]


def test_solids_that_are_not_sheet_metal_are_refused(App, doc, run):
    import Part

    def add(name, shape):
        o = doc.addObject("Part::Feature", name)
        o.Shape = shape
        return o.Name

    cases = {
        add("LBlock", Part.makeBox(30, 20, 10).fuse(Part.makeBox(10, 20, 40)).removeSplitter()): "constant thickness",
        add("Cone", Part.makeCone(10, 5, 10)): "constant thickness",
        add("Ball", Part.makeSphere(10)): "no flat faces",
        add("Two", Part.makeCompound([Part.makeBox(1, 1, 1), Part.makeBox(1, 1, 1, App.Vector(5, 0, 0))])): "2 solids",
    }
    for name, words in cases.items():
        text = refused(run, "unfold_sheet_metal", object=name)
        assert words in text, (name, text)
    assert not [o for o in doc.Objects if o.Name.endswith("_Flat")]
    # a flat plate is a sheet without bends
    plate = add("Plate", Part.makeBox(40, 30, 3).cut(Part.makeCylinder(4, 3, App.Vector(20, 15, 0))))
    res = run("unfold_sheet_metal", object=plate)
    assert res["thickness"] == 3 and res["bends"] == [] and res["flat_pattern"]["area"] == pytest.approx(
        1200 - math.pi * 16)


def test_a_flange_on_a_flanges_side_edge_made_elsewhere_unfolds(App, doc, run, tmp_path):
    """A part sheet_metal cannot make (a tab on the side edge of a flange), built with booleans."""
    import Part

    t, R = 1.0, 1.0
    base = Part.makeBox(40, 30, t)
    # a 90 deg up flange on the front edge: bend about the x axis at y = R + t, z = R + t
    bend = Part.makeCylinder(R + t, 40, App.Vector(0, R + t, R + t), App.Vector(1, 0, 0)).cut(
        Part.makeCylinder(R, 40, App.Vector(0, R + t, R + t), App.Vector(1, 0, 0))).common(
        Part.makeBox(40, R + t, R + t))
    flange = Part.makeBox(40, t, 20, App.Vector(0, 0, R + t))
    # a tab bent inward (+y) from the flange's right side edge (x = 40)... is a flange on a side edge:
    tab_bend = Part.makeCylinder(R + t, 20, App.Vector(40 - R - t, R + t, R + t), App.Vector(0, 0, 1)).cut(
        Part.makeCylinder(R, 20, App.Vector(40 - R - t, R + t, R + t), App.Vector(0, 0, 1))).common(
        Part.makeBox(R + t, R + t, 20, App.Vector(40 - R - t, 0, R + t)))
    tab = Part.makeBox(t, 12, 20, App.Vector(40 - t, R + t, R + t))
    flange = flange.cut(Part.makeBox(R + t, t, 20, App.Vector(40 - R - t, 0, R + t)))
    solid = base.cut(Part.makeBox(40, R + t, t)).fuse([bend, flange, tab_bend, tab]).removeSplitter()
    assert len(solid.Solids) == 1
    o = doc.addObject("Part::Feature", "SideTab")
    o.Shape = solid
    res = run("unfold_sheet_metal", object=o.Name, k_factor=0.5)
    assert len(res["bends"]) == 2 and res["thickness"] == pytest.approx(t)
    # K = 0.5: the flat pattern's area times the thickness is the volume
    assert res["flat_pattern"]["area"] * t == pytest.approx(solid.Volume, rel=1e-6)


def test_unfolded_part_setup_sheet(App, doc, run, tmp_path):
    import csv

    obj, made = imported(App, doc, run, tmp_path, "box", **PARTS["box"])
    run("unfold_sheet_metal", object=obj.Name, k_factor=0.42)
    out = run("export_flat_pattern", object=obj.Name, path=str(tmp_path / "setup.csv"))
    assert out["bends"] == 4 and [o["step"] for o in out["bend_order"]] == [1, 2, 3, 4]
    with open(str(tmp_path / "setup.csv"), encoding="utf-8") as fh:
        rows = list(csv.reader(fh))[1:]
    assert len(rows) == 4 and all(float(r[4]) > 90 and float(r[11]) > 0 for r in rows)
