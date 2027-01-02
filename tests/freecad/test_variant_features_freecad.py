"""Features switched on or off per variant (run_variants 'off' and 'on') on real FreeCAD models."""

import csv
import math

import pytest
from pytest import approx

HOLE = math.pi * 2 ** 2 * 10  # one hole of the plate


@pytest.fixture
def plate(run, doc):
    """A 60 x 20 x 10 plate with a row of three holes and a boss; 'length' drives the plate."""
    p = run("set_parameters", parameters=[{"name": "length", "value": "60 mm"}])
    body = run("create_body", label="Plate")["created"]["name"]

    def sketch(geometry, offset=0.0):
        return run("create_sketch", body=body, plane="XY", offset=offset, geometry=geometry)["created"]

    base = run("create_sketch", body=body, plane="XY", geometry=[
        {"type": "rectangle", "corner": [0, 0], "width": 60, "height": 20}],
        constraints=[{"type": "DistanceX", "args": [0, 1, 0, 2, 60], "name": "length"}])["created"]
    run("extrude", profile=base, length=10, label="Slab")
    run("pocket", profile=sketch([{"type": "circle", "center": [10, 10], "radius": 2}], 10), through_all=True,
        label="Side hole")
    run("pattern", object="Side hole", kind="linear", count=3, spacing=10, direction="x", label="Hole row")
    run("extrude", profile=sketch([{"type": "circle", "center": [50, 10], "radius": 5}], 10), length=5, label="Boss")
    run("set_expression", object=base, property="Constraints.length", expression="%s.length" % p["spreadsheet"])
    doc.recompute()
    return doc.getObject(body)


FULL = 60 * 20 * 10 - 3 * HOLE + math.pi * 25 * 5
PLAIN = {"name": "Plain", "off": ["Side hole", "Hole row"]}


def _feature(doc, label):
    return doc.getObjectsByLabel(label)[0]


def _off(doc):
    return sorted(o.Label for o in doc.Objects if getattr(o, "Suppressed", False))


def test_variants_switch_features_and_values(run, doc, plate, tmp_path):
    assert plate.Shape.Volume == approx(FULL)
    report = tmp_path / "out.csv"
    out = run("run_variants", variants=[
        PLAIN, {"name": "Flat", "off": ["Boss"]}, {"name": "Long", "values": ["length=80"]},
        {"name": "Long plain", "values": ["length=80"], "off": PLAIN["off"] + ["Boss"]},
    ], export=["step"], folder=str(tmp_path), report=str(report), best="volume_mm3", limits=["size_z>=12"])
    rows = {row["variant"]: row for row in out["variants"]}
    assert out["summary"] == "all 4 variants passed" and out["restored"] is True
    assert rows["Plain"]["volume_mm3"] == approx(FULL + 3 * HOLE)
    assert rows["Flat"]["volume_mm3"] == approx(FULL - math.pi * 125) and rows["Flat"]["size"][2] == approx(10)
    assert rows["Long"]["volume_mm3"] == approx(FULL + 20 * 20 * 10)
    assert rows["Long plain"]["volume_mm3"] == approx(80 * 20 * 10)
    # the values stay values; the switches are listed by label, for every variant
    assert rows["Plain"]["values"] == {} and rows["Long"]["values"] == {"length": "80"}
    assert rows["Plain"]["features"] == {"Side hole": "off", "Hole row": "off", "Boss": "on"}
    assert set(rows["Long"]["features"].values()) == {"on"}
    assert rows["Flat"]["within_limits"] is False and out["best"]["variant"] == "Plain"
    assert out["best"]["features"]["Side hole"] == "off"
    # the exported files hold the variant's shape
    import Part

    assert Part.read(str(tmp_path / "Plain.step")).Volume == approx(FULL + 3 * HOLE, rel=1e-6)
    table = list(csv.reader(report.open()))
    assert table[0][:5] == ["Variant", "length", "Side hole", "Hole row", "Boss"]
    assert table[1][:5] == ["Plain", "", "off", "off", "on"]
    # the model is as it was
    assert _off(doc) == [] and plate.Shape.Volume == approx(FULL)


def test_the_table_is_explicit_and_applying_switches_back(run, doc, plate):
    run("run_variants", variants=[PLAIN, {"name": "Standard", "values": ["length=60"]}], run=False)
    sheet = doc.getObjectsByLabel("Variants")[0]
    pocket = _feature(doc, "Side hole").Name
    head = {(sheet.getContents("%s1" % c) or "").lstrip("'"): c for c in "BCD"}
    column = head["feature:" + pocket]
    assert [sheet.getContents("%s%d" % (column, i)).lstrip("'") for i in (2, 3)] == ["off", "on"]
    out = run("run_variants", apply="Plain", run=False)
    assert out["applied"] == "Plain" and _off(doc) == ["Hole row", "Side hole"]
    assert plate.Shape.Volume == approx(FULL + 3 * HOLE)
    # running the others from there ends where it began, and Standard has its holes again
    out = run("run_variants", only=["Standard"])
    assert out["variants"][0]["volume_mm3"] == approx(FULL) and _off(doc) == ["Hole row", "Side hole"]
    run("run_variants", apply="Standard", run=False)
    assert _off(doc) == [] and plate.Shape.Volume == approx(FULL)


def test_undo_and_redo_of_an_applied_variant(run, doc, plate):
    run("run_variants", variants=[dict(PLAIN, values=["length=80"])], run=False)
    run("run_variants", apply="Plain", run=False)
    assert plate.Shape.Volume == approx(80 * 200 + math.pi * 125)
    doc.undo()
    doc.recompute()
    assert _off(doc) == [] and plate.Shape.Volume == approx(FULL)
    doc.redo()
    doc.recompute()
    assert _off(doc) == ["Hole row", "Side hole"] and plate.Shape.Volume == approx(80 * 200 + math.pi * 125)


def test_a_pattern_of_a_feature_that_is_off(run, doc, plate):
    """FreeCAD would keep all three holes without an error."""
    out = run("run_variants", variants=[{"name": "x", "off": ["Side hole"]}, {"name": "y", "off": ["Hole row"]}])
    bad, good = out["variants"]
    assert not bad["ok"] and "Hole row repeats Side hole" in bad["errors"][0] and "volume_mm3" not in bad
    assert good["ok"] and good["volume_mm3"] == approx(FULL + 2 * HOLE)
    res = run.raw("run_variants", apply="x", run=False)
    assert res.is_error and "switch Hole row off too" in res.text
    assert _off(doc) == [] and plate.Shape.Volume == approx(FULL)


def _edge(shape, point):
    import FreeCAD
    import Part

    v = Part.Vertex(FreeCAD.Vector(*point))
    return ["Edge%d" % i for i, e in enumerate(shape.Edges, 1) if e.distToShape(v)[0] < 1e-6][0]


def test_features_that_lost_their_edge_or_face(run, ctx, doc, plate):
    rim = _edge(plate.Shape, (45, 10, 15))  # the boss's top edge
    run("fillet", object=plate.Name, edges=[rim], radius=1, label="Boss rim")
    out = run("run_variants", variants=[{"name": "x", "off": ["Boss"]}, {"name": "y", "off": ["Boss", "Boss rim"]}])
    bad, good = out["variants"]
    assert not bad["ok"] and "Boss rim works on an edge or face that is gone without Boss" in bad["errors"][0]
    assert "volume_mm3" not in bad  # the Body still shows its old shape
    assert good["ok"] and good["volume_mm3"] == approx(FULL - math.pi * 125)
    assert ctx.invalid_objects(doc) == {}
    res = run.raw("run_variants", apply="x", run=False)
    assert res.is_error and "switch Boss rim off too" in res.text and _off(doc) == []
    # a sketch on the boss's top face
    top = [i for i, f in enumerate(_feature(doc, "Boss").Shape.Faces, 1) if f.CenterOfMass.z > 14.99][0]
    boss = _feature(doc, "Boss").Name
    sk = run("create_sketch", body=plate.Name, attach_object=boss, attach_face="Face%d" % top,
             geometry=[{"type": "circle", "center": [0, 0], "radius": 1}])["created"]
    out = run("run_variants", only=["y"])
    assert not out["variants"][0]["ok"] and "reattach_sketch" in out["variants"][0]["errors"][0]
    assert doc.getObject(sk).Label in out["variants"][0]["errors"][0] and ctx.invalid_objects(doc) == {}


def test_without_a_spreadsheet_and_from_a_csv_file(run, doc, tmp_path):
    body = run("create_body")["created"]["name"]
    for label, x in (("A", 0), ("B", 10)):
        sk = run("create_sketch", body=body, plane="XY",
                 geometry=[{"type": "rectangle", "corner": [x, 0], "width": 10, "height": 10}])["created"]
        run("extrude", profile=sk, length=5 if label == "A" else 8, label=label)
    path = tmp_path / "v.csv"
    path.write_text("name,feature:B\nboth,yes\nhalf,No\n")
    out = run("run_variants", table_file=str(path))
    assert [row["volume_mm3"] for row in out["variants"]] == approx([1300, 500]) and "spreadsheet" not in out
    # everything off
    out = run("run_variants", variants=[{"name": "none", "off": ["A", "B"]}])
    assert "no solid left" in out["variants"][0]["errors"][0]
    # a deleted feature leaves the table
    run("delete_objects", objects=["B"])
    out = run("run_variants", variants=[{"name": "again"}, {"name": "half", "on": ["A"]}])
    assert "B" not in doc.getObjectsByLabel("Variants")[0].getContents("C1") and out["dropped"]


@pytest.mark.parametrize("variant, message", [
    ({"name": "x", "off": ["Nope"]}, "Nope"),
    ({"name": "x", "off": ["Boss"], "on": ["Boss"]}, "both on and off"),
    ({"name": "x", "off": ["Plate"]}, "only PartDesign features"),
])
def test_switches_that_do_not_work(run, doc, plate, variant, message):
    res = run.raw("run_variants", variants=[variant])
    assert res.is_error and message in res.text and not doc.getObjectsByLabel("Variants")


def test_suppress_feature_warns_about_a_pattern(run, doc, plate):
    out = run("suppress_feature", features=["Side hole"])
    assert "Hole row repeats Side hole" in out["warnings"][0]
    assert "warnings" not in run("suppress_feature", features=["Hole row"])


def test_the_properties_panel_lists_the_variants(run, doc, plate):
    from openfillet.scene.properties import object_properties

    run("run_variants", variants=[dict(PLAIN, values=["length=80"]), {"name": "Standard"}], run=False)
    data = object_properties(doc.getObjectsByLabel("Variants")[0])
    section = [s for s in data["sections"] if s["id"] == "variants"][0]
    assert [(row["name"], row["value"]) for row in section["rows"]] == [
        ("Plain", "length = 80; without Side hole, Hole row"), ("Standard", "as the model is")]
    assert section["rows"][1]["detail"] == "Has Side hole, Hole row"
