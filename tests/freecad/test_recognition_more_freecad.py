"""recognize_features on real solids: part kind and stock, turned profiles with grooves, sheet metal bends,
draft and undercuts, walls around holes, mating parts, datums, face lookup, only and the report."""

import csv

import pytest

import test_recognition_freecad as base
from test_recognition_freecad import roundtrip, top_face

plate = base.plate  # the drilled plate fixture


def _feature(doc, name, shape):
    o = doc.addObject("Part::Feature", name)
    o.Shape = shape
    doc.recompute()
    return o.Name


def test_turned_shaft_profile_groove_and_bar(App, doc, run):
    import Part

    s = Part.makeCylinder(10, 30).fuse(Part.makeCylinder(15, 20, App.Vector(0, 0, 30))).removeSplitter()
    s = s.cut(Part.makeCylinder(10, 1.5, App.Vector(0, 0, 10)).cut(Part.makeCylinder(9, 1.5, App.Vector(0, 0, 10))))
    s = s.makeChamfer(1, [e for e in s.Edges if type(e.Curve).__name__ == "Circle" and abs(e.Curve.Radius - 10) < 1e-9
                          and abs(e.Vertexes[0].Point.z) < 1e-9])
    name = _feature(doc, "Shaft", s)
    res = run("recognize_features", object=name)
    part = res["part"]
    assert part["kind"] == "turned" and part["axis"] == [0, 0, 1]
    prof = part["turned"]
    assert prof["length"] == 50
    assert [(d["diameter"], d["from"], d["length"]) for d in prof["diameters"]] == [(20, 1, 9), (20, 11.5, 18.5),
                                                                                   (30, 30, 20)]
    (groove,) = prof["grooves"]
    assert groove["width"] == 1.5 and groove["depth"] == 1 and groove["diameter"] == 18
    assert prof["chamfers"][0]["size"] == 1
    assert part["stock"] == {"form": "round bar", "diameter": 32, "length": 53, "text": "round bar 32 x 53"}
    assert res["summary"][-1].startswith("turned 50 long")


def test_sheet_metal_bracket_thickness_and_bends(App, doc, run):
    import Part

    y = App.Vector(0, 1, 0)
    bend = Part.makeCylinder(4, 30, App.Vector(0, 0, 4), y).cut(Part.makeCylinder(2, 30, App.Vector(0, 0, 4), y))
    bend = bend.common(Part.makeBox(4, 30, 4, App.Vector(-4, 0, 0)))
    s = Part.makeBox(40, 30, 2).fuse([bend, Part.makeBox(2, 30, 36, App.Vector(-4, 0, 4))]).removeSplitter()
    res = run("recognize_features", object=_feature(doc, "Bracket", s), only=["part"])
    part = res["part"]
    assert part["kind"] == "sheet_metal" and part["thickness"] == 2
    assert part["bends"] == [{"radius": 2, "angle": 90, "count": 1}]
    assert part["stock"]["form"] == "sheet" and part["stock"]["thickness"] == 2
    assert "holes" not in res and "fillets" not in res
    flat = run("recognize_features", object=_feature(doc, "Flat", Part.makeBox(100, 60, 5)), only=["part"])["part"]
    assert flat["kind"] == "plate" and flat["stock"]["text"] == "plate 5 thick, 106 x 66"
    block = run("recognize_features", object=_feature(doc, "Block", Part.makeBox(50, 40, 30)), only=["part"])["part"]
    assert block["kind"] == "prismatic" and block["stock"]["size"] == [56, 46, 36]


def test_draft_and_undercuts(App, doc, run):
    import Part

    cone = _feature(doc, "Drafted", Part.makeCone(20, 18, 20))
    ok = run("recognize_features", object=cone, only=["part"], pull=[0, 0, 1])["draft"]
    assert ok["ok"] and ok["no_draft"] == [] and ok["undercuts"] == []
    low = run("recognize_features", object=cone, only=["part"], pull=[0, 0, 1], min_draft=10)["draft"]
    assert [round(f["angle"], 1) for f in low["low_draft"]] == [5.7]
    s = Part.makeBox(40, 40, 20).cut(Part.makeCylinder(4, 40, App.Vector(0, 20, 10), App.Vector(1, 0, 0)))
    res = run("recognize_features", object=_feature(doc, "Moulded", s), pull=[0, 0, 1])
    d = res["draft"]
    assert not d["ok"] and len(d["no_draft"]) >= 4 and len(d["undercuts"]) >= 1
    assert "undercut" in res["summary"][-1]


def test_hole_walls_datum_face_lookup_and_report(App, doc, run, tmp_path, plate):
    obj = roundtrip(doc, tmp_path, plate)
    report = tmp_path / "features.csv"
    res = run("recognize_features", object=obj, datum="corner", face="Face1", report=str(report))
    holes = {h.get("standard") or "%g mm" % h["diameter"]: h for h in res["holes"]}
    tap = holes["M8 tap drill"]
    assert tap["wall"]["min"] == pytest.approx(3, abs=1e-3)  # 3 mm under the 12 deep holes
    cs = holes["M5 clearance (normal)"]
    assert cs["from_datum"] == [[110, 10, 15]] and res["datum"] == [0, 0, 0]
    assert "face" in res and res["summary"][0].startswith("Face1: ")
    hole_face = tap["faces"][0]
    look = run("recognize_features", object=obj, face=hole_face, only=["holes"])["face"]
    assert look["features"][0]["feature"] == "hole" and look["features"][0]["id"] == tap["id"]
    with open(str(report), newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["Feature", "Id", "Count", "Size", "Details", "Faces"]
    assert any(r[0] == "hole" and r[3] == "M8 tap drill" for r in rows) and rows[-1][0] == "part"
    md = run("recognize_features", object=obj, only=["holes"], report=str(tmp_path / "f.md"))
    assert open(md["report"], encoding="utf-8").read().startswith("# Features of")


def test_mating_parts_holes_line_up(App, doc, run):
    pos = [[10, 10, 10], [50, 10, 10], [10, 30, 10], [50, 30, 10]]
    top = run("create_primitive", kind="box", length=60, width=40, height=10, label="Lid")["created"]["name"]
    top = run("hole", object=top, face=top_face(run, top, 10), size="M5", through_all=True,
              positions=pos)["created"]["name"]
    base = run("create_primitive", kind="box", length=60, width=40, height=20, label="Base")["created"]["name"]
    doc.getObject(base).Placement.Base = App.Vector(0, 0, -20)
    doc.recompute()
    moved = [[10, 10, 0], [50, 10, 0], [10, 30, 0], [50.3, 30, 0]]
    base = run("hole", object=base, face=top_face(run, base, 0), size="M5", kind="tapped", depth=10,
               positions=moved)["created"]["name"]
    out = run("recognize_features", object=top, mate=base, only=["holes"])["mate"]
    (pair,) = out["pairs"]
    assert pair["count"] == 3 and pair["fits"] and "M5 screw" in pair["fit"]
    assert [m["off_by"] for m in out["misaligned"]] == [0.3]
    assert out["unmatched"] == [] and out["mate_unmatched"] == []
    bad = run.raw("recognize_features", object=top, mate=top)
    assert bad.is_error and "another part" in bad.text
    bad = run.raw("recognize_features", object=top, only=["gears"])
    assert bad.is_error and "must be one of" in bad.text
