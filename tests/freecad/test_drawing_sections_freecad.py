"""Offset (stepped) and aligned section views on a real drawing (FreeCAD, headless)."""

import xml.etree.ElementTree as ET

import pytest
from pytest import approx

SVG = "{http://www.w3.org/2000/svg}"


@pytest.fixture
def block(doc, App):
    """A 100 x 60 x 20 block with three through holes that do not lie on one line:
    Ø10 at (20, 15), Ø8 at (55, 40) and Ø6 at (85, 20)."""
    import Part

    shape = Part.makeBox(100, 60, 20)
    for (x, y), r in (((20, 15), 5.0), ((55, 40), 4.0), ((85, 20), 3.0)):
        shape = shape.cut(Part.makeCylinder(r, 20, App.Vector(x, y, 0)))
    obj = doc.addObject("Part::Feature", "Block")
    obj.Shape = shape.removeSplitter()
    doc.recompute()
    return obj


@pytest.fixture
def flange(doc, App):
    """A Ø80 x 10 flange with a Ø20 bore and Ø8 holes on a 28 mm radius at 180° and 60°."""
    import math

    import Part

    shape = Part.makeCylinder(40, 10)
    shape = shape.cut(Part.makeCylinder(10, 10))
    for deg in (180.0, 60.0):
        a = math.radians(deg)
        shape = shape.cut(Part.makeCylinder(4, 10, App.Vector(28 * math.cos(a), 28 * math.sin(a), 0)))
    obj = doc.addObject("Part::Feature", "Flange")
    obj.Shape = shape.removeSplitter()
    doc.recompute()
    return obj


OFFSET_PATH = [[-5, 15, 10], [40, 15, 10], [40, 40, 10], [70, 40, 10], [70, 20, 10], [110, 20, 10]]


def _section(doc, res):
    from openfillet.tools import drawing_pages as dp

    view = doc.getObject(res["created"]["name"])
    page = next(o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage")
    meta = dp.load_meta(page)
    return page, meta, view, meta["sections"][view.Name]


def _cut_area(rec, helper):
    from openfillet.tools import drawing_sections as sect

    return sum(f.Area for f in sect.cut_faces(helper.Shape, sect.plan_of(rec), sect.frame_of(rec)))


def test_offset_section_cuts_every_hole_and_hides_the_steps(run, doc, ctx, block, tmp_path):
    from openfillet.tools import drawing_pages as dp

    run("create_drawing", sheet="A3", views=["front", "top"], scale="1:1")
    res = run("add_section_view", base_view="top", normal=[0, -1, 0], points=OFFSET_PATH)
    assert res["kind"] == "offset" and res["symbol"] == "A"
    assert res["created"]["role"] == "section" and res["created"]["label"] == "Section A-A"
    assert "2 steps" in res["note"]
    assert res["created"]["size_on_sheet"] == [100.0, 20.0]
    assert res["created"]["hidden_edges"] == 0
    assert "layout_problems" not in res

    page, meta, view, rec = _section(doc, res)
    helper = doc.getObject(rec["helper"])
    assert helper is not None and not helper.Visibility
    # each leg cuts through its hole: (40 - 10) + (30 - 8) + (30 - 6) mm wide, 20 mm deep
    assert _cut_area(rec, helper) == approx((30 + 22 + 24) * 20, abs=0.5)

    # the steps are drawn in TechDraw's projection, but not by the writer
    g = dp.ViewGeom(view)
    seams = dp.section_seams(ctx, view, g, rec)
    assert len(seams) == 2
    on_seam = [i for i, e in enumerate(g.edges) if g.visible(i) and dp._on_seams(e, seams)]
    assert on_seam
    canvas = dp.render_page(ctx, page)
    ox, oy = dp.view_origin(view)
    s = dp.view_scale(view)
    seam_x = [ox + s * o[0] for o, _d, _t in seams]
    y_lo, y_hi = oy + s * g.bounds[2] - 0.1, oy + s * g.bounds[3] + 0.1
    for it in canvas.items:
        if it["kind"] == "path" and it.get("layer") == "VISIBLE":
            xs = [v for seg in it["segs"] for v in seg[1::2]]
            ys = [v for seg in it["segs"] for v in seg[2::2]]
            inside = xs and min(ys) >= y_lo and max(ys) <= y_hi
            if inside and abs(max(ys) - min(ys)) > 1 and max(xs) - min(xs) < 1e-6:
                assert all(abs(xs[0] - x) > 1e-3 for x in seam_x), "a step was drawn"
    assert any(it.get("layer") == "HATCH" for it in canvas.items)
    letters = [it["text"] for it in canvas.items if it["kind"] == "text" and it.get("layer") == "ANNOTATION"]
    assert letters.count("A") == 2 and "SECTION A-A" in letters

    info = run("get_drawing_info")
    assert info["cut_sections"][0]["kind"] == "offset" and info["cut_sections"][0]["symbol"] == "A"
    marks = [o for o in doc.Objects if o.TypeId == "TechDraw::DrawViewSymbol"
             and str(getattr(o, "CopilotRole", "")).startswith("section:")]
    assert len(marks) == 1 and marks[0].Symbol.startswith("<?xml")

    svg = run("export_drawing", path=str(tmp_path / "offset.svg"))
    assert "not_drawn" not in svg
    texts = [t.text or "" for t in ET.parse(svg["exported"]).getroot().iter(SVG + "text")]
    assert "SECTION A-A" in texts and texts.count("A") >= 2
    pdf = run("export_drawing", path=str(tmp_path / "offset.pdf"))
    assert "not_drawn" not in pdf
    dxf = run("export_drawing", path=str(tmp_path / "offset.dxf"))
    assert "HATCH" in dxf["layers"] and "ANNOTATION" in dxf["layers"]


def test_aligned_section_revolves_the_inclined_hole(run, doc, ctx, flange, tmp_path):
    import math

    run("create_drawing", sheet="A3", views=["front", "top"], scale="1:1")
    end = [50 * math.cos(math.radians(60)), 50 * math.sin(math.radians(60)), 5]
    res = run("add_section_view", base_view="top", normal=[0, -1, 0], points=[[-50, 0, 5], [0, 0, 5], end])
    assert res["kind"] == "aligned" and "60.0°" in res["note"]
    assert res["created"]["size_on_sheet"] == [80.0, 10.0]
    page, meta, view, rec = _section(doc, res)
    helper = doc.getObject(rec["helper"])
    # the cut runs across the whole flange, through the bore, the hole at 180° and the revolved one at 60°
    assert _cut_area(rec, helper) == approx((80 - 20 - 8 - 8) * 10, abs=0.5)
    svg = run("export_drawing", path=str(tmp_path / "aligned.svg"))
    texts = [t.text or "" for t in ET.parse(svg["exported"]).getroot().iter(SVG + "text")]
    assert "SECTION A-A" in texts


def test_section_follows_the_part_and_goes_with_its_view(run, doc, ctx, block, App, tmp_path):
    import Part

    run("create_drawing", sheet="A3", views=["front", "top"], scale="1:1")
    res = run("add_section_view", base_view="top", normal=[0, -1, 0], points=OFFSET_PATH)
    page, meta, view, rec = _section(doc, res)
    helper_name = rec["helper"]

    # the first hole grows to Ø14: the next export cuts the part again
    shape = Part.makeBox(100, 60, 20)
    for (x, y), r in (((20, 15), 7.0), ((55, 40), 4.0), ((85, 20), 3.0)):
        shape = shape.cut(Part.makeCylinder(r, 20, App.Vector(x, y, 0)))
    block.Shape = shape.removeSplitter()
    doc.recompute()
    run("export_drawing", path=str(tmp_path / "again.svg"))
    page, meta, view, rec = _section(doc, res)
    assert _cut_area(rec, doc.getObject(helper_name)) == approx((26 + 22 + 24) * 20, abs=0.5)

    # a second section gets the next letter; deleting a view removes its helper
    second = run("add_section_view", base_view="top", normal=[0, -1, 0],
                 points=[[-5, 15, 10], [40, 15, 10], [40, 40, 10], [110, 40, 10]])
    assert second["symbol"] == "B"
    doc.removeObject(view.Name)
    doc.recompute()
    run("add_dimensions")
    assert doc.getObject(helper_name) is None
    info = run("get_drawing_info")
    assert [c["symbol"] for c in info["cut_sections"]] == ["B"]


def test_bad_cutting_lines_say_what_to_do(run, doc, block):
    run("create_drawing", sheet="A3", views=["front", "top"], scale="1:1")
    slanted = run.raw("add_section_view", base_view="top", normal=[0, -1, 0],
                      points=[[-5, 15, 10], [40, 20, 10], [110, 20, 10]])
    assert slanted.is_error and "perpendicular to 'normal'" in slanted.text
    back = run.raw("add_section_view", base_view="top", normal=[0, -1, 0],
                   points=[[-5, 15, 10], [40, 15, 10], [40, 40, 10], [10, 40, 10]])
    assert back.is_error and "one way" in back.text
    miss = run.raw("add_section_view", base_view="top", normal=[0, -1, 0],
                   points=[[-5, 80, 10], [40, 80, 10], [40, 90, 10], [110, 90, 10]])
    assert miss.is_error and "nothing of the part" in miss.text
    assert not [o for o in doc.Objects if str(getattr(o, "CopilotRole", "")) == "section_cut"]
