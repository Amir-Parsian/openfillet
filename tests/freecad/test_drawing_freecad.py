"""2D drawings (TechDraw) against a real FreeCAD, headless: pages, dimensions, sections and exports."""

import re
import xml.etree.ElementTree as ET

import pytest

from openfillet.tools.drawing_geometry import dxf_entity_counts


def approx(x, rel=1e-6):
    return pytest.approx(x, rel=rel, abs=1e-6)


@pytest.fixture
def bracket(doc, App):
    """An L bracket: 80 x 50 x 8 base with four counterbored holes, a 40 mm wall with two holes,
    and two rounded corners (arcs in the top view)."""
    import Part

    base = Part.makeBox(80, 50, 8)
    wall = Part.makeBox(80, 8, 40, App.Vector(0, 42, 0))
    shape = base.fuse(wall).removeSplitter()
    corners = [e for e in shape.Edges if len(e.Vertexes) == 2
               and abs(e.Vertexes[0].Point.z - e.Vertexes[1].Point.z) > 7
               and all(abs(v.Point.y) < 1e-6 for v in e.Vertexes) and abs(e.Vertexes[0].Point.x) in (0, 80)]
    shape = shape.makeFillet(5, corners)
    for x, y in ((12, 10), (68, 10), (12, 32), (68, 32)):
        shape = shape.cut(Part.makeCylinder(3.3, 8, App.Vector(x, y, 0)))
        shape = shape.cut(Part.makeCylinder(5.5, 4, App.Vector(x, y, 4)))
    for x in (25, 55):
        shape = shape.cut(Part.makeCylinder(2.75, 8, App.Vector(x, 42, 28), App.Vector(0, 1, 0)))
    obj = doc.addObject("Part::Feature", "Bracket")
    obj.Shape = shape
    doc.recompute()
    return obj


def make_drawing(run, **kw):
    args = dict(sheet="A3", views=["front", "top", "right", "iso"],
                title_block={"author": "J. Doe", "drawing_number": "BR-001", "material": "AlMg3", "revision": "A"})
    args.update(kw)
    return run("create_drawing", **args)


def test_drawing_dimensions_and_exports(run, doc, bracket, tmp_path):
    page = make_drawing(run)
    assert page["fits"] and page["sheet"] == "A3 landscape" and page["scale"] == "1:1"
    assert [v["role"] for v in page["views"]] == ["front", "top", "right", "iso"]
    tb = page["title_block"]
    assert tb["title"] == "Bracket" and tb["material"] == "AlMg3" and tb["author"] == "J. Doe"
    assert tb["drawing_number"] == "BR-001" and tb["revision"] == "A" and tb["scale"] == "1:1" and tb["date"]
    front = next(v for v in page["views"] if v["role"] == "front")
    assert front["size_on_sheet"] == [80.0, 40.0] and front["hidden_edges"] > 0

    dims = run("add_dimensions", page=page["page"])
    by_role = {d["role"]: d for d in dims["added"]}
    assert by_role["overall:X"]["value"] == approx(80)
    assert by_role["overall:Y"]["value"] == approx(50)
    assert by_role["overall:Z"]["value"] == approx(40)
    callouts = {g["callout"]: g for g in dims["hole_groups"]}
    assert set(callouts) == {"4× Ø6.6 THRU ⌴ Ø11 ↧4", "2× Ø5.5 THRU"}
    assert all(g["status"] == "dimensioned" for g in dims["hole_groups"])
    positions = sorted(d["value"] for d in dims["added"] if d["role"].startswith("holepos:"))
    assert positions == [approx(v) for v in (10, 12, 25, 28, 32, 55, 68)]
    assert "layout_problems" not in dims
    again = run("add_dimensions")
    assert again["added"] == [] and again["total_dimensions"] == len(dims["added"])

    dxf = run("export_drawing", path=str(tmp_path / "bracket.dxf"))
    for entity in ("LINE", "ARC", "CIRCLE", "DIMENSION"):
        assert dxf["entities"].get(entity), dxf["entities"]
    with open(dxf["exported"], encoding="utf-8", errors="replace") as fh:
        assert dxf_entity_counts(fh.read())["DIMENSION"] == len(dims["added"])
    svg = run("export_drawing", path=str(tmp_path / "bracket.svg"))
    assert svg["renderer"] == "built-in" and svg["bytes"] > 10000
    root = ET.parse(svg["exported"]).getroot()
    assert root.get("viewBox") == "0 0 420 297"
    texts = " ".join(t.text or "" for t in root.iter("{http://www.w3.org/2000/svg}text"))
    for expected in ("Bracket", "BR-001", "AlMg3", "80", "50", "40", "Ø6.6 THRU", "Ø11"):
        assert expected in texts, expected
    pdf = run("export_drawing", path=str(tmp_path / "bracket.pdf"))
    with open(pdf["exported"], "rb") as fh:
        data = fh.read()
    assert data.startswith(b"%PDF-") and data.rstrip().endswith(b"%%EOF")
    assert run.raw("export_drawing", path=str(tmp_path / "bracket.pdf")).is_error  # no overwrite by default


def test_holes_are_found_on_models_with_cones_and_spheres(run, doc, App):
    """A cone's apex and a sphere's poles are degenerated edges without a curve (FreeCAD raises when
    asked for it): the hole search skips them instead of failing the whole dimensioning."""
    import Part

    shape = Part.makeBox(60, 40, 20).cut(Part.makeCylinder(4, 20, App.Vector(30, 20, 0)))
    shape = shape.fuse(Part.makeCone(8, 0, 12, App.Vector(12, 12, 20)))
    shape = shape.fuse(Part.makeSphere(6, App.Vector(48, 28, 22)))
    degenerated = 0
    for e in shape.Edges:
        try:
            e.Curve
        except Exception:
            degenerated += 1
    assert degenerated  # what the test is about
    obj = doc.addObject("Part::Feature", "Plate")
    obj.Shape = shape
    doc.recompute()
    page = run("create_drawing", sheet="A3", views=["front", "top"])
    dims = run("add_dimensions", page=page["page"])
    assert [g["callout"] for g in dims["hole_groups"]] == ["Ø8 THRU"]
    assert {d["role"] for d in dims["added"]} >= {"overall:X", "overall:Y", "overall:Z"}


def test_section_explicit_dimensions_and_info(run, doc, bracket, tmp_path):
    make_drawing(run, views=["front", "top"], scale="1:1")
    sec = run("add_section_view", base_view="top", normal=[1, 0, 0], point=[12, 25, 4])
    assert sec["symbol"] == "A" and sec["created"]["role"] == "section"
    assert sec["created"]["size_on_sheet"] == [40.0, 50.0]  # z and y extent of the cut part
    bad = run.raw("add_section_view", base_view="top", normal=[0, 0, 1])
    assert bad.is_error and "plane of" in bad.text

    info = run("get_drawing_info", view="top")
    edges = info["view"]["edges"]
    arcs = [e for e in edges if e["kind"] == "arc"]
    assert arcs and arcs[0]["radius"] == approx(5)
    bottom = min((e for e in edges if e["kind"] == "line" and not e.get("hidden")
                  and abs(e["start"][1] - e["end"][1]) < 1e-6), key=lambda e: e["start"][1])
    r = run("add_dimensions", mode="explicit", type="radius", view="top", references=[arcs[0]["name"]])
    assert r["added"][0]["value"] == approx(5) and r["added"][0]["text"] == "R5"
    d = run("add_dimensions", mode="explicit", type="distanceX", view="Top", references=[bottom["name"]],
            text="70 (between radii)")
    assert d["added"][0]["value"] == approx(70) and d["added"][0]["text"] == "70 (between radii)"
    zero = run.raw("add_dimensions", mode="explicit", type="distanceY", view="top", references=[bottom["name"]])
    assert zero.is_error and "distanceX" in zero.text
    missing = run.raw("add_dimensions", mode="explicit", type="radius", view="top", references=["Edge9999"])
    assert missing.is_error and "get_drawing_info" in missing.text

    svg = run("export_drawing", path=str(tmp_path / "section.svg"))
    texts = " ".join(t.text or "" for t in ET.parse(svg["exported"]).getroot().iter("{http://www.w3.org/2000/svg}text"))
    assert "SECTION A-A" in texts and "R5" in texts
    info = run("get_drawing_info")
    assert {v["role"] for v in info["views"]} == {"front", "top", "section"} and len(info["dimensions"]) == 2


def test_fixed_scale_that_does_not_fit_is_rolled_back(run, doc, bracket):
    res = run.raw("create_drawing", sheet="A4", scale="5:1")
    assert res.is_error and "do not fit" in res.text
    assert not [o for o in doc.Objects if o.TypeId.startswith("TechDraw::")]
    small = make_drawing(run, sheet="A4", orientation="portrait", views=["front", "top", "right"], scale="auto",
                         projection="third_angle")
    assert small["fits"] and small["scale"] in ("1:1", "1:2") and small["projection"] == "third angle"
    roles = {v["role"]: v["center"] for v in small["views"]}
    assert roles["top"][1] > roles["front"][1] and roles["right"][0] > roles["front"][0]  # third angle


def test_partdesign_tapped_holes_get_thread_callouts(run, doc, App):
    import Part

    body = doc.addObject("PartDesign::Body", "Body")
    sk = body.newObject("Sketcher::SketchObject", "Sketch")
    sk.AttachmentSupport = [(body.Origin.OriginFeatures[3], "")]
    sk.MapMode = "FlatFace"
    pts = [App.Vector(0, 0, 0), App.Vector(60, 0, 0), App.Vector(60, 40, 0), App.Vector(0, 40, 0)]
    for i in range(4):
        sk.addGeometry(Part.LineSegment(pts[i], pts[(i + 1) % 4]))
    doc.recompute()
    pad = body.newObject("PartDesign::Pad", "Pad")
    pad.Profile = sk
    pad.Length = 10
    doc.recompute()
    top = [i + 1 for i, f in enumerate(pad.Shape.Faces) if abs(f.CenterOfMass.z - 10) < 1e-6][0]
    hs = body.newObject("Sketcher::SketchObject", "HoleSketch")
    hs.AttachmentSupport = [(pad, "Face%d" % top)]
    hs.MapMode = "FlatFace"
    for x in (10, 50):
        hs.addGeometry(Part.Circle(App.Vector(x, 10, 0), App.Vector(0, 0, 1), 2.5))
    doc.recompute()
    hole = body.newObject("PartDesign::Hole", "Hole")
    hole.Profile = hs
    hole.ThreadType = "ISOMetricProfile"
    hole.ThreadSize = [s for s in hole.getEnumerationsOfProperty("ThreadSize") if s == "M5" or s.startswith("M5x")][0]
    hole.Threaded = True
    hole.DepthType = "Dimension"
    hole.Depth = 8
    doc.recompute()
    run("create_drawing", objects=["Body"], views=["front", "top"])
    dims = run("add_dimensions")
    assert [g["callout"] for g in dims["hole_groups"]] == ["2× M5 ↧8"]


def test_drawing_in_context_and_document_info(run, doc, bracket, ctx):
    from openfillet.agent.context import document_context

    page = make_drawing(run, views=["front", "top"])
    run("add_dimensions")
    text = document_context(ctx)
    assert "TechDraw::DrawPage" in text and re.search(r"A3 sheet, \d+:\d+, 2 views, \d+ dimensions", text)
    assert "DrawViewDimension" not in text and "ProjItem" not in text
    info = run("get_document_info")
    names = [o["name"] for o in info["objects"]]
    assert page["page"] in names and not any(n.startswith("Dimension") for n in names)


@pytest.mark.parametrize("workflow", ["PartDesign", "Part"])
def test_callouts_for_holes_from_the_hole_tool(run, doc, workflow):
    """Thread sizes come from the hole tool's design intent (PartDesign::Hole or CopilotHoles)."""
    if workflow == "PartDesign":
        obj = run("create_body", label="Plate")["created"]["name"]
        sk = run("create_sketch", body=obj, plane="XY",
                 geometry=[{"type": "rectangle", "corner": [0, 0], "width": 60, "height": 40}])
        run("extrude", profile=sk["created"], length=20)
    else:
        obj = run("create_primitive", kind="box", length=60, width=40, height=20, label="Plate")["created"]["name"]
    top = run("get_topology", object=obj, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    corners = [[5, 5, 20], [55, 5, 20], [5, 35, 20], [55, 35, 20]]
    run("hole", object=obj, face=top, positions=corners, size="M3", head="counterbore", through_all=True)
    target = obj if workflow == "PartDesign" else "Holes"
    top = run("get_topology", object=target, kind="faces", aligned="+z", at="max_z")["elements"][0]["name"]
    run("hole", object=target, face=top, positions=[[20, 20, 20], [40, 20, 20]], size="M5", kind="tapped", depth=10)
    run("create_drawing", views=["front", "top"])
    dims = run("add_dimensions")
    assert sorted(g["callout"] for g in dims["hole_groups"]) == ["2× M5 ↧10", "4× Ø3.4 THRU ⌴ Ø6.5 ↧3.3"]
    assert all(g["status"] == "dimensioned" for g in dims["hole_groups"])


def test_title_block_takes_the_assigned_material(run, doc, bracket):
    run("set_material", objects=["Bracket"], material="S355")
    page = run("create_drawing", views=["front", "top"])
    assert "S355" in page["title_block"]["material"]
    other = run("create_drawing", views=["front"], title_block={"material": "AlMg3"}, label="Second")
    assert other["title_block"]["material"] == "AlMg3"  # an explicit value wins


def test_assembly_is_drawn_with_every_part_in_place(run, doc, App):
    import Part

    plate = doc.addObject("Part::Feature", "Plate")
    plate.Shape = Part.makeBox(40, 30, 10)
    pin = doc.addObject("Part::Feature", "Pin")
    pin.Shape = Part.makeCylinder(3, 20)
    doc.recompute()
    run("create_assembly", label="Fixture")
    run("add_part", source="Plate")
    run("add_part", source="Pin", position=[10, 15, 10])
    run("add_part", source="Pin", position=[30, 15, 10])
    page = run("create_drawing", views=["front", "top"], scale="1:1")  # default objects: the assembly
    sizes = {v["role"]: v["size_on_sheet"] for v in page["views"]}
    assert sizes == {"front": [40.0, 30.0], "top": [40.0, 30.0]}  # the pins stand 20 mm above the plate
    dims = run("add_dimensions", holes=False)
    overall = {d["role"]: d["value"] for d in dims["added"] if d["role"].startswith("overall:")}
    assert overall == {"overall:X": approx(40), "overall:Y": approx(30), "overall:Z": approx(30)}


def test_external_thread_callout_and_iso_6410_lines(run, doc, App, ctx, tmp_path):
    """A shaft threaded M8 at its top end by the thread tool: the side view gets a callout across the shaft,
    the exported drawing thin lines at the minor diameter, the thread limit and a 3/4 circle seen end-on."""
    from openfillet.tools import drawing_sheet as sheet
    from openfillet.tools.drawing_pages import render_page

    shaft = run("create_primitive", kind="cylinder", radius=4, height=40, label="Shaft")["created"]["name"]
    face = run("get_topology", object=shaft, kind="faces", type_filter="Cylinder")["elements"][0]["name"]
    top = run("get_topology", object=shaft, kind="faces", at="max_z")["elements"][0]["name"]
    rec = run("thread", object=shaft, face=face, size="M8", length=15, start_face=top)
    minor = rec["minor_diameter"]
    page = run("create_drawing", sheet="A4", views=["front", "top"])
    dims = run("add_dimensions", page=page["page"])
    groups = {g["callout"]: g for g in dims["hole_groups"]}
    assert groups["M8-6g × 15"]["status"] == "dimensioned"
    front = next(v for v in page["views"] if v["role"] == "front")
    assert groups["M8-6g × 15"]["view"] == front["name"]
    thread_dims = [d for d in dims["added"] if d["role"].startswith("threads:")]
    assert len(thread_dims) == 1 and thread_dims[0]["value"] == approx(8)

    canvas = render_page(ctx, doc.getObject(page["page"]))
    s = float(dims["scale"].split(":")[0]) / float(dims["scale"].split(":")[1])
    lines, arcs = [], []
    for it in canvas.items:
        if it.get("layer") != "ANNOTATION" or it.get("kind") != "path":
            continue
        if "arc" in it:
            arcs.append(it)
        elif len(it["segs"]) == 2:
            (_, x1, y1), (_, x2, y2) = it["segs"]
            lines.append((x1, y1, x2, y2, it["width"]))
    roots = [ln for ln in lines if ln[4] == sheet.THIN and abs(ln[0] - ln[2]) < 1e-6
             and abs(abs(ln[1] - ln[3]) - 15 * s) < 1e-6]
    assert len(roots) == 2 and abs(abs(roots[0][0] - roots[1][0]) - minor * s) < 1e-6
    limits = [ln for ln in lines if ln[4] == sheet.THICK and abs(ln[1] - ln[3]) < 1e-6
              and abs(abs(ln[0] - ln[2]) - 8 * s) < 1e-6]
    assert len(limits) == 1
    three_quarter = [a for a in arcs if abs(a["arc"][2] - minor / 2 * s) < 1e-6 and abs(a["arc"][4] - 270) < 1e-6]
    assert len(three_quarter) == 1  # in the top view, which looks at the threaded end

    svg = run("export_drawing", path=str(tmp_path / "shaft.svg"))
    texts = " ".join(t.text or "" for t in ET.parse(svg["exported"]).getroot().iter("{http://www.w3.org/2000/svg}text"))
    assert "M8-6g × 15" in texts
