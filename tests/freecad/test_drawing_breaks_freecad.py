"""Broken views of a long part on a real drawing (FreeCAD, headless)."""

import xml.etree.ElementTree as ET

import pytest
from pytest import approx

SVG = "{http://www.w3.org/2000/svg}"


def _shaft_shape(App, length=400.0, square=False):
    """A Ø20 shaft along X (or a 20 x 20 bar) with a Ø6 cross hole at x = 30 and a Ø30 x 20 collar (30 x 30
    block) 30 mm from the far end."""
    import Part

    if square:
        shape = Part.makeBox(length, 20, 20, App.Vector(0, -10, -10))
        shape = shape.fuse(Part.makeBox(20, 30, 30, App.Vector(length - 50, -15, -15)))
    else:
        shape = Part.makeCylinder(10, length, App.Vector(0, 0, 0), App.Vector(1, 0, 0))
        shape = shape.fuse(Part.makeCylinder(15, 20, App.Vector(length - 50, 0, 0), App.Vector(1, 0, 0)))
    shape = shape.cut(Part.makeCylinder(3, 40, App.Vector(30, 0, -20), App.Vector(0, 0, 1)))
    return shape.removeSplitter()


@pytest.fixture
def bar(doc, App):
    """The square version: the cross hole is a circle with a centre point in the top view, so its
    position is dimensioned (on a round shaft the hole's outline is a saddle curve without one)."""
    obj = doc.addObject("Part::Feature", "Bar")
    obj.Shape = _shaft_shape(App, square=True)
    doc.recompute()
    return obj


@pytest.fixture
def shaft(doc, App):
    obj = doc.addObject("Part::Feature", "Shaft")
    obj.Shape = _shaft_shape(App)
    doc.recompute()
    return obj


def _view(doc, res, role):
    name = next(v["name"] for v in res["views"] if v["role"] == role)
    return doc.getObject(name)


def test_break_shortens_the_views_and_keeps_true_lengths(run, doc, ctx, bar, tmp_path):
    from openfillet.tools import drawing_pages as dp

    # a 400 mm bar at 1:1 does not fit A3 whole: drawn broken in one call it does
    whole = run.raw("create_drawing", sheet="A3", views=["front", "top", "right"], scale="1:1")
    assert whole.is_error and "do not fit" in whole.text
    res = run("create_drawing", sheet="A3", views=["front", "top", "right"], scale="1:1", **{"break": True})
    assert res["fits"] and res["scale"] == "1:1"
    assert res["break"]["axis"] == "X" and len(res["break"]["breaks"]) == 1
    br = res["break"]["breaks"][0]
    # the longest constant stretch is between the hole (x 33) and the collar (x 350): its middle goes
    assert br["from"] == approx(33 + 0.2 * 317, abs=0.01) and br["to"] == approx(350 - 0.2 * 317, abs=0.01)
    removed = br["to"] - br["from"]
    shown = 400 - removed + 0.03 * (400 - removed)
    front = next(v for v in res["views"] if v["role"] == "front")
    assert front["size_on_sheet"][0] == approx(shown, abs=0.2)
    helper = doc.getObject(front["name"]).Source[0]
    assert str(helper.CopilotRole) == "break_part" and not helper.Visibility

    bad = run.raw("break_view", ranges=[[20, 100]])
    assert bad.is_error and "constant cross-section" in bad.text  # the cross hole is in the way
    assert helper.Shape.BoundBox.XLength == approx(shown, abs=1e-6)  # the refused break changed nothing

    dims = run("add_dimensions")
    by_role = {d["role"]: d for d in dims["added"]}
    assert by_role["overall:X"]["value"] == approx(400) and by_role["overall:X"]["text"] == "400"
    assert any(g["callout"].startswith("Ø6") for g in dims["hole_groups"])
    xs = [d for d in dims["added"] if d["role"].startswith("holepos:") and d["type"] == "DistanceX"]
    assert xs and xs[0]["value"] == approx(30)  # on the first piece: not lengthened

    # FreeCAD's own dimension measures the shortened view: its text is set to the true value
    overall = doc.getObject(by_role["overall:X"]["name"])
    assert overall.Arbitrary and overall.FormatSpec == "400" and overall.CopilotBreakText == "400"
    tol = run("set_tolerance", dimensions=[overall.Name], tolerance={"kind": "symmetric", "value": 0.2})
    assert tol["dimensions"][0]["value"] == approx(400) and tol["dimensions"][0]["text"] == "400 ±0.2"

    info = run("get_drawing_info")
    assert info["break"]["axis"] == "X" and len(info["break"]["broken_views"]) == 3
    assert next(d for d in info["dimensions"] if d["name"] == overall.Name)["value"] == approx(400)

    page = next(o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage")
    for role, lines in (("front", 2), ("top", 2)):
        v = _view(doc, res, role)
        geo = dp.break_geometry(dp.ViewGeom(v))
        assert geo is not None and len(geo["lines"]) == lines
    assert dp.break_geometry(dp.ViewGeom(_view(doc, res, "right"))) is None  # the end view is whole
    canvas = dp.render_page(ctx, page)
    assert any(it.get("layer") == "ANNOTATION" and it["kind"] == "path" for it in canvas.items)

    svg = run("export_drawing", path=str(tmp_path / "shaft.svg"))
    assert "not_drawn" not in svg
    texts = [t.text or "" for t in ET.parse(svg["exported"]).getroot().iter(SVG + "text")]
    assert any(t.startswith("400") for t in texts)
    pdf = run("export_drawing", path=str(tmp_path / "shaft.pdf"))
    assert "not_drawn" not in pdf
    dxf = run("export_drawing", path=str(tmp_path / "shaft.dxf"))
    assert dxf["entities"].get("DIMENSION", 0) >= 1


def test_break_follows_the_part_and_can_be_removed(run, doc, ctx, shaft, App, tmp_path):
    run("create_drawing", sheet="A2", views=["front", "top"], scale="1:1")
    res = run("break_view", axis="X", ranges=[[100, 250]])
    assert res["breaks"] == [{"from": 100, "to": 250, "removed": 150, "line": "S-break"}]
    front = doc.getObject(next(v["name"] for v in res["views"] if v["role"] == "front"))
    helper = front.Source[0]
    shown = helper.Shape.BoundBox.XLength
    assert shown == approx(res["shown_length"], abs=1e-6)

    shaft.Shape = _shaft_shape(App, 500.0)  # longer: the break stays, the shown part grows
    doc.recompute()
    run("export_drawing", path=str(tmp_path / "again.svg"))
    # the same stretch is taken out; the gap is 3 % of what is left
    assert shown == approx(400 - 150 + 0.03 * 250, abs=1e-6)
    assert helper.Shape.BoundBox.XLength == approx(500 - 150 + 0.03 * 350, abs=1e-6)

    # a round bar's end circles, seen edge-on, are replaced by break lines in the front and top views
    from openfillet.tools import drawing_pages as dp

    for role in ("front", "top"):
        geo = dp.break_geometry(dp.ViewGeom(_view(doc, res, role)))
        assert geo is not None and len(geo["lines"]) == 2
        g = dp.ViewGeom(_view(doc, res, role))
        assert any(dp._on_break(e, geo) for e in g.edges)

    helper_name = helper.Name
    gone = run("break_view", remove=True)
    assert gone["removed"]
    assert doc.getObject(helper_name) is None
    assert [o.Name for o in front.Source] == [shaft.Name]
    front_info = next(v for v in gone["views"] if v["role"] == "front")
    assert front_info["size_on_sheet"][0] == approx(500, abs=0.2)
    again = run.raw("break_view", remove=True)
    assert again.is_error and "whole part already" in again.text


def test_break_clears_dimensions_and_refuses_sections(run, doc, shaft):
    run("create_drawing", sheet="A2", views=["front", "top"], scale="1:1")
    run("add_dimensions")
    res = run("break_view")
    assert "add_dimensions again" in res["cleared"]
    assert not [o for o in doc.Objects if o.isDerivedFrom("TechDraw::DrawViewDimension")]
    run("break_view", remove=True)
    run("add_section_view", base_view="front", normal=[1, 0, 0], point=[200, 0, 0])
    refused = run.raw("break_view")
    assert refused.is_error and "before section and detail views" in refused.text


def test_round_bars_get_s_breaks_and_square_bars_zigzags(run, doc, ctx, shaft, App, tmp_path):
    from openfillet.tools import drawing_pages as dp

    run("create_drawing", sheet="A2", views=["front", "top"], scale="1:1")
    res = run("break_view", axis="X", ranges=[[100, 250]])
    assert res["breaks"][0]["line"] == "S-break"
    geo = dp.break_geometry(dp.ViewGeom(_view(doc, res, "front")))
    assert [ln[2] for ln in geo["lines"]] == ["s", "s"]
    assert geo["lines"][0][3] == approx((1.0, 0.0)) and geo["lines"][1][3] == approx((-1.0, 0.0))
    svg = run("export_drawing", path=str(tmp_path / "s.svg"))
    assert svg["exported"].endswith(".svg")
    zig = run("break_view", axis="X", ranges=[[100, 250]], style="zigzag")
    assert zig["breaks"][0]["line"] == "zigzag"
    # the style is kept when the part changes and the break is made again
    shaft.Shape = _shaft_shape(App, 450.0)
    doc.recompute()
    run("export_drawing", path=str(tmp_path / "again.svg"))
    assert run("get_drawing_info")["break"]["breaks"][0]["line"] == "zigzag"


def test_s_break_is_refused_on_a_square_bar(run, doc, bar):
    run("create_drawing", sheet="A2", views=["front", "top"], scale="1:1")
    refused = run.raw("break_view", axis="X", ranges=[[100, 250]], style="s")
    assert refused.is_error and "round bars" in refused.text
    res = run("break_view", axis="X", ranges=[[100, 250]])
    assert res["breaks"][0]["line"] == "zigzag"
