"""GD&T and surface texture symbols on a real drawing (FreeCAD, headless): placement, listing, exports."""

import re
import subprocess
import xml.etree.ElementTree as ET
import zlib

import pytest

SVG = "{http://www.w3.org/2000/svg}"


@pytest.fixture
def plate(doc, App):
    """A 80 x 50 x 10 plate with four Ø6.6 through holes and a Ø20 x 15 boss on top."""
    import Part

    shape = Part.makeBox(80, 50, 10)
    for x, y in ((10, 10), (70, 10), (10, 40), (70, 40)):
        shape = shape.cut(Part.makeCylinder(3.3, 10, App.Vector(x, y, 0)))
    shape = shape.fuse(Part.makeCylinder(10, 15, App.Vector(40, 25, 10))).removeSplitter()
    obj = doc.addObject("Part::Feature", "Plate")
    obj.Shape = shape
    doc.recompute()
    return obj


def drawing(run):
    page = run("create_drawing", sheet="A3", views=["front", "top", "right"], scale="1:1")
    run("add_dimensions", page=page["page"])
    return page


def test_datums_frames_and_surfaces_in_one_call(run, doc, plate, tmp_path):
    page = drawing(run)
    res = run("add_gdt",
              datums=[{"letter": "A", "face": "bottom"}, {"letter": "B", "face": "left"}],
              frames=[{"characteristic": "position", "tolerance": 0.1, "modifier": "M", "datums": ["A", "B"],
                       "dimension": "holes"},
                      {"characteristic": "flatness", "tolerance": 0.05, "face": "top"},
                      {"characteristic": "perpendicularity", "tolerance": 0.02, "datums": ["A"], "face": "right"}],
              surfaces=[{"value": "Ra 1.6", "face": "top", "lay": "="}])
    added = {a["id"]: a for a in res["added"]}
    assert set(added) == {"datum:A", "datum:B", "frame:1", "frame:2", "frame:3", "surface:1"}
    assert added["frame:1"]["text"] == "|⌖|Ø0.1 Ⓜ|A|B|" and added["frame:1"]["dimension"]
    assert "Ø6.6" in added["frame:1"]["on"]
    assert added["frame:2"]["text"] == "|⏥|0.05|" and added["frame:2"]["view"]
    assert "(bottom)" in added["datum:A"]["on"] and "(left)" in added["datum:B"]["on"]
    assert added["surface:1"]["text"] == "√ machined, Ra 1.6, lay ="
    assert not any("problem" in a for a in res["gdt"])
    assert "layout_problems" not in res
    assert any("basic" in n for n in res.get("notes", []))  # position wants basic hole positions

    info = run("get_drawing_info", page=page["page"])
    assert {g["id"] for g in info["gdt"]} == set(added)
    assert info["fits"]
    symbols = [o for o in doc.Objects if o.TypeId == "TechDraw::DrawViewSymbol"
               and str(getattr(o, "CopilotRole", "")).startswith("gdt:")]
    assert len(symbols) == 6  # five on surfaces, and one stack under the hole callout
    assert all(s.Symbol.startswith("<?xml") for s in symbols)

    # set_tolerance keeps working and the symbols stay
    tol = run("set_tolerance", dimensions=[[d for d in info["dimensions"]
                                            if d.get("role", "").startswith("holepos:")][0]["name"]],
              tolerance={"kind": "basic"})
    assert tol["dimensions"][0]["tolerance"]["kind"] == "basic"
    assert len(run("get_drawing_info")["gdt"]) == 6

    svg = run("export_drawing", path=str(tmp_path / "plate.svg"))
    assert "not_drawn" not in svg
    texts = [t.text or "" for t in ET.parse(svg["exported"]).getroot().iter(SVG + "text")]
    for expected in ("Ø0.1", "0.05", "0.02", "Ra 1.6"):
        assert expected in texts, expected
    assert texts.count("A") >= 3 and texts.count("B") >= 2  # datum frames and references

    pdf = run("export_drawing", path=str(tmp_path / "plate.pdf"))
    with open(pdf["exported"], "rb") as fh:
        data = fh.read()
    stream = zlib.decompress(re.search(rb"stream\n(.*?)\nendstream", data, re.S).group(1)).decode("latin-1")
    assert "(\xd80.1) Tj" in stream and "(Ra 1.6) Tj" in stream

    dxf = run("export_drawing", path=str(tmp_path / "plate.dxf"))
    assert "GDT" in dxf["layers"] and "SURFACE" in dxf["layers"]
    with open(dxf["exported"], encoding="cp1252") as fh:
        text = fh.read()
    assert "%%c0.1" in text and "Ra 1.6" in text
    try:  # a look at the page, when poppler is installed
        subprocess.run(["pdftoppm", "-png", "-r", "60", pdf["exported"], str(tmp_path / "plate")], check=True,
                       timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


def test_symbols_keep_clear_of_views_and_dimensions(run, doc, plate):
    page = drawing(run)
    run("add_gdt", datums=[{"letter": "A", "face": "bottom"}],
        frames=[{"characteristic": "flatness", "tolerance": 0.05, "face": "top"}])
    after = run("get_drawing_info")
    assert after["fits"] and "layout_problems" not in after
    from openfillet.tools import drawing_gdt as g
    from openfillet.tools.drawing_pages import gdt_drawings, load_meta, page_dimensions, part_views
    from openfillet.tools.drawing_geometry import ViewGeom, view_origin, view_scale

    pg = doc.getObject(page["page"])
    meta = load_meta(pg)
    drawn = {rec["id"]: g.items_box(items) for rec, _layer, items in gdt_drawings(pg, meta)}
    assert set(drawn) == {"datum:A", "frame:1"}
    outlines = []
    for v in part_views(pg):
        geom, (ox, oy), s = ViewGeom(v), view_origin(v), view_scale(v)
        x0, x1, y0, y1 = geom.bounds
        outlines.append(g.Rect(ox + s * x0, oy + s * y0, ox + s * x1, oy + s * y1))
    for key, box in drawn.items():
        body = box.expanded(-1.0)  # the leader and triangle touch the outline
        assert not any(body.overlaps(o) for o in outlines), key
    # no dimension text inside a symbol
    for d in page_dimensions(pg):
        view = d.References2D[0][0]
        ox, oy = view_origin(view)
        p = (ox + float(d.X), oy + float(d.Y))
        for key, box in drawn.items():
            assert not box.overlaps(g.Rect(p[0] - 1, p[1] - 1, p[0] + 1, p[1] + 1)), (key, d.Name)


def test_errors_tell_the_model_what_to_do(run, doc, plate):
    drawing(run)
    bad = run.raw("add_gdt", frames=[{"characteristic": "position", "tolerance": 0.1, "modifier": "M",
                                      "datums": ["A"], "face": "top"}])
    assert bad.is_error and "features of size" in bad.text
    bad = run.raw("add_gdt", frames=[{"characteristic": "flatness", "tolerance": 0.05, "datums": ["A"],
                                      "face": "top"}])
    assert bad.is_error and "no datum" in bad.text
    bad = run.raw("add_gdt", datums=[{"letter": "A", "dimension": "nothing like it"}])
    assert bad.is_error and "Dimensions:" in bad.text
    bad = run.raw("add_gdt", datums=[{"letter": "A", "face": "bottom", "view": "top"}])
    assert bad.is_error and "edge-on" in bad.text
    bad = run.raw("add_gdt", surfaces=[{"value": "Ra 3.2", "dimension": "holes"}])
    assert bad.is_error
    bad = run.raw("add_gdt", datums=[{"letter": "A", "face": "Face999"}])
    assert bad.is_error and "faces" in bad.text
    assert "gdt" not in run("get_drawing_info")  # nothing was left behind


def test_replace_and_remove(run, doc, plate):
    drawing(run)
    run("add_gdt", datums=[{"letter": "A", "face": "bottom"}], frames=[
        {"characteristic": "perpendicularity", "tolerance": 0.05, "datums": "A", "face": "left"}])
    res = run("add_gdt", datums=[{"letter": "A", "face": "back"}])
    assert [g["id"] for g in res["gdt"]].count("datum:A") == 1 and "moved" in " ".join(res["notes"])
    res = run("add_gdt", remove=["frame:1"])
    assert res["removed"] == ["frame:1"] and [g["id"] for g in res["gdt"]] == ["datum:A"]
    res = run("add_gdt", remove=["all"])
    assert res["gdt"] == []
    symbols = [o for o in doc.Objects if str(getattr(o, "CopilotRole", "")).startswith("gdt:")]
    assert not symbols


def test_cylinder_surfaces_and_view_edges(run, doc, plate):
    drawing(run)
    boss = next(i for i, f in enumerate(plate.Shape.Faces, 1) if type(f.Surface).__name__ == "Cylinder"
                and abs(f.Surface.Radius - 10) < 1e-6)
    res = run("add_gdt", frames=[{"characteristic": "cylindricity", "tolerance": 0.01, "face": "Face%d" % boss}])
    assert res["added"][0]["view"] and "layout_problems" not in res
    hole = next(i for i, f in enumerate(plate.Shape.Faces, 1) if type(f.Surface).__name__ == "Cylinder"
                and abs(f.Surface.Radius - 3.3) < 1e-6)
    bad = run.raw("add_gdt", datums=[{"letter": "C", "face": "Face%d" % hole}])
    assert bad.is_error and "hole callout" in bad.text
    info = run("get_drawing_info", view="front")
    edge = next(e for e in info["view"]["edges"] if e["kind"] == "line" and not e.get("hidden"))
    res = run("add_gdt", surfaces=[{"value": 3.2, "view": "front", "element": edge["name"]}])
    assert res["added"][0]["text"].endswith("Ra 3.2")


def test_projected_composite_all_around_and_between(run, doc, plate, tmp_path):
    page = drawing(run)
    res = run("add_gdt", datums=[{"letter": "A", "face": "bottom"}, {"letter": "B", "face": "left"}],
              frames=[{"characteristic": "position", "tolerance": 0.4, "modifier": "M", "datums": ["A", "B"],
                       "composite": {"tolerance": 0.1, "datums": ["A"]}, "dimension": "holes"},
                      {"characteristic": "perpendicularity", "tolerance": 0.05, "datums": ["A"],
                       "projected_height": 12, "dimension": "holes"},
                      {"characteristic": "profile_surface", "tolerance": 0.3, "datums": ["A"], "all_around": True,
                       "face": "top"},
                      {"characteristic": "profile_line", "tolerance": 0.2, "between": ["J", "K"], "face": "right"}])
    texts = {a["id"]: a["text"] for a in res["added"]}
    assert texts["frame:1"] == "|⌖|Ø0.4 Ⓜ|A|B| over |Ø0.1 Ⓜ|A|"
    assert texts["frame:2"] == "|⊥|Ø0.05 Ⓟ 12|A|"
    assert texts["frame:3"] == "|⌓|0.3|A|, all around"
    assert texts["frame:4"] == "|⌒|0.2| J ↔ K"
    assert "layout_problems" not in res and run("get_drawing_info")["fits"]
    bad = run.raw("add_gdt", frames=[{"characteristic": "position", "tolerance": 0.1, "datums": ["A"],
                                      "composite": {"tolerance": 0.2}, "dimension": "holes"}])
    assert bad.is_error and "smaller" in bad.text
    svg = run("export_drawing", path=str(tmp_path / "plate.svg"))
    found = [t.text or "" for t in ET.parse(svg["exported"]).getroot().iter(SVG + "text")]
    for expected in ("Ø0.4", "Ø0.1", "12", "0.3", "J", "K"):
        assert expected in found, expected
    dxf = run("export_drawing", path=str(tmp_path / "plate.dxf"))
    assert dxf["exported"].endswith(".dxf")


def test_surface_second_requirement_allowance_and_all_around(run, doc, plate, tmp_path):
    drawing(run)
    res = run("add_gdt", surfaces=[{"value": "Ra 0.8", "second": "Rz 4", "allowance": 0.3, "face": "top"},
                                   {"value": "Ra 6.3", "process": "removal_prohibited", "all_around": True,
                                    "face": "left"}])
    texts = sorted(a["text"] for a in res["added"])
    assert texts == ["√ machined, Ra 0.8, Rz 4, allowance 0.3 mm", "√ no material removal, Ra 6.3, all around"]
    assert "layout_problems" not in res
    svg = run("export_drawing", path=str(tmp_path / "plate.svg"))
    found = [t.text or "" for t in ET.parse(svg["exported"]).getroot().iter(SVG + "text")]
    for expected in ("Ra 0.8", "Rz 4", "0.3", "Ra 6.3"):
        assert expected in found, expected


def test_datum_targets(run, doc, plate, tmp_path):
    drawing(run)
    res = run("add_gdt", targets=[{"label": "A1", "face": "bottom", "at": 0.2},
                                  {"label": "A2", "face": "bottom", "at": 0.8, "kind": "area", "size": 8}],
              frames=[{"characteristic": "flatness", "tolerance": 0.05, "face": "top"},
                      {"characteristic": "perpendicularity", "tolerance": 0.05, "datums": ["A"], "face": "left"}])
    texts = {a["id"]: a["text"] for a in res["added"]}
    assert texts["target:A1"] == "datum target A1 (point)" and texts["target:A2"] == "datum target A2 (area Ø8)"
    assert not any("referenced but not" in n for n in res.get("notes", []))  # the targets establish datum A
    assert "layout_problems" not in res
    moved = run("add_gdt", targets=[{"label": "A1", "face": "bottom", "at": 0.3}])
    assert any("moved" in n for n in moved["notes"])
    svg = run("export_drawing", path=str(tmp_path / "plate.svg"))
    found = [t.text or "" for t in ET.parse(svg["exported"]).getroot().iter(SVG + "text")]
    assert "A1" in found and "A2" in found and "Ø8" in found
    gone = run("add_gdt", remove=["target:A2"])
    assert gone["removed"] == ["target:A2"]


def test_unequal_profile_and_common_zone(run, doc, plate, tmp_path):
    drawing(run)
    res = run("add_gdt", frames=[{"characteristic": "profile_surface", "tolerance": 0.4, "unequal": 0.3,
                                  "datums": ["A"], "face": "right"},
                                 {"characteristic": "flatness", "tolerance": 0.02, "common_zone": True,
                                  "face": "top"}])
    assert sorted(a["text"] for a in res["added"]) == ["|⌓|0.4 Ⓤ 0.3|A|", "|⏥|0.02 CZ|"]
    svg = run("export_drawing", path=str(tmp_path / "plate.svg"))
    found = [t.text or "" for t in ET.parse(svg["exported"]).getroot().iter(SVG + "text")]
    assert "CZ" in found and "U" in found and "0.3" in found
