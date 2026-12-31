"""A drawing follows later changes of its model: the views are projected again, TechDraw's dimensions are
measured again, and the hole dimensions stay on their holes (FreeCAD 1.0 lost them when a change hid the
holes). The tests run with a Qt application, so TechDraw projects in the background as it does in the GUI."""

import pytest


@pytest.fixture
def plate(doc, App):
    """A Part Design plate, 100 x 50 x 6, with four Ø5 holes 10 mm from its edges. The holes are cut 6 mm
    deep from the bottom, so they go through until the plate gets thicker. ``Params.width`` drives the width;
    the right and the upper holes keep their distance from the right and the upper edge."""
    import Part
    import Sketcher

    V = App.Vector
    params = doc.addObject("Spreadsheet::Sheet", "Params")
    params.set("A1", "Parameter")
    params.set("B1", "Value")
    params.set("A2", "width")
    params.set("B2", "=100 mm")
    params.setAlias("B2", "width")
    doc.recompute()
    body = doc.addObject("PartDesign::Body", "Plate")
    xy = next(o for o in body.Origin.OriginFeatures if o.Role == "XY_Plane")

    def sketch(name):
        sk = body.newObject("Sketcher::SketchObject", name)
        setattr(sk, "AttachmentSupport" if "AttachmentSupport" in sk.PropertiesList else "Support", [(xy, "")])
        sk.MapMode = "FlatFace"
        return sk

    sk = sketch("PlateSketch")
    corners = [V(0, 0, 0), V(100, 0, 0), V(100, 50, 0), V(0, 50, 0)]
    for i in range(4):
        sk.addGeometry(Part.LineSegment(corners[i], corners[(i + 1) % 4]), False)
    for i in range(4):
        sk.addConstraint(Sketcher.Constraint("Coincident", i, 2, (i + 1) % 4, 1))
    for kind, i in (("Horizontal", 0), ("Horizontal", 2), ("Vertical", 1), ("Vertical", 3)):
        sk.addConstraint(Sketcher.Constraint(kind, i))
    sk.addConstraint(Sketcher.Constraint("Coincident", 0, 1, -1, 1))
    sk.renameConstraint(sk.addConstraint(Sketcher.Constraint("DistanceX", 0, 1, 0, 2, 100.0)), "width")
    sk.renameConstraint(sk.addConstraint(Sketcher.Constraint("DistanceY", 1, 1, 1, 2, 50.0)), "height")
    sk.setExpression("Constraints.width", "Params.width")
    doc.recompute()
    pad = body.newObject("PartDesign::Pad", "Pad")
    pad.Profile = sk
    pad.Length = 6.0
    doc.recompute()

    hs = sketch("HoleSketch")
    names = [("x_left", "y_bottom"), ("x_right", "y_bottom2"), ("x_right2", "y_top"), ("x_left2", "y_top2")]
    for i, (x, y) in enumerate([(10, 10), (90, 10), (90, 40), (10, 40)]):
        hs.addGeometry(Part.Circle(V(x, y, 0), V(0, 0, 1), 2.5), False)
        hs.addConstraint(Sketcher.Constraint("Diameter", i, 5.0))
        hs.renameConstraint(hs.addConstraint(Sketcher.Constraint("DistanceX", -1, 1, i, 3, float(x))), names[i][0])
        hs.renameConstraint(hs.addConstraint(Sketcher.Constraint("DistanceY", -1, 1, i, 3, float(y))), names[i][1])
    for name in ("x_right", "x_right2"):
        hs.setExpression("Constraints." + name, "Params.width - 10 mm")
    for name in ("y_top", "y_top2"):
        hs.setExpression("Constraints." + name, "PlateSketch.Constraints.height - 10 mm")
    doc.recompute()
    holes = body.newObject("PartDesign::Pocket", "Holes")
    holes.Profile = hs
    holes.Length = 6.0
    holes.Reversed = True
    doc.recompute()
    assert body.Shape.isValid() and len(body.Shape.Faces) == 10  # the four holes go through
    return body


def draw(run):
    run("create_drawing", objects=["Plate"], sheet="A4", views=["top", "front"])
    added = run("add_dimensions", mode="auto")
    assert "not_dimensioned" not in added
    return added


def dimensions(run):
    return run("get_drawing_info")["dimensions"]


def texts(run):
    """The dimension texts in the order they were added: width, depth, thickness, the hole callout and the
    hole positions (two along x, two along y)."""
    dims = dimensions(run)
    assert [d for d in dims if "problem" in d] == []
    return [d["text"] for d in dims]


def test_dimensions_follow_each_change(run, plate):
    draw(run)
    assert texts(run) == ["100", "50", "6", "4× Ø5 THRU", "10", "90", "10", "40"]
    # a thicker plate: its 6 mm deep holes no longer reach the top, so the top view shows them hidden
    run("set_property", object="Pad", property="Length", value="8 mm")
    assert texts(run) == ["100", "50", "8", "4× Ø5 ↧6", "10", "90", "10", "40"]
    run("set_property", object="PlateSketch", property="Constraints.height", value="60 mm")
    assert texts(run) == ["100", "60", "8", "4× Ø5 ↧6", "10", "90", "10", "50"]
    # the roles follow too, so adding the dimensions again finds them all in place
    roles = sorted(d["role"] for d in dimensions(run) if d["role"].startswith("holepos:"))
    assert [r.split(":")[2:] for r in roles] == [["x", "10"], ["x", "90"], ["y", "10"], ["y", "50"]]
    again = run("add_dimensions", mode="auto")
    assert again["added"] == [] and "replaced" not in again and again["total_dimensions"] == 8
    # back to holes that go through: their centres are ordinary view vertices again
    run("set_property", object="Pad", property="Length", value="6 mm")
    assert texts(run) == ["100", "60", "6", "4× Ø5 THRU", "10", "90", "10", "50"]


def test_dimensions_follow_changes_made_in_a_row(run, plate, tmp_path):
    draw(run)
    run("set_property", object="Pad", property="Length", value="8 mm")
    run("set_property", object="PlateSketch", property="Constraints.height", value="60 mm")
    run("set_parameters", parameters=[{"name": "width", "value": "120 mm"}])
    assert texts(run) == ["120", "60", "8", "4× Ø5 ↧6", "10", "110", "10", "50"]
    info = run("get_drawing_info")
    top = next(v for v in info["views"] if v["role"] == "top")
    assert top["size_on_sheet"][0] == pytest.approx(2 * top["size_on_sheet"][1])  # 120 x 60
    out = run("export_drawing", path=str(tmp_path / "plate.svg"))
    assert out["dimensions"] == 8 and (tmp_path / "plate.svg").stat().st_size > 0
    svg = (tmp_path / "plate.svg").read_text(encoding="utf-8")
    assert ">120<" in svg and ">110<" in svg and ">100<" not in svg and ">90<" not in svg


def test_moved_holes_and_width_parameter(run, plate):
    draw(run)
    # the overall size and the hole positions are measured after the same change, not one change apart
    run("set_parameters", parameters=[{"name": "width", "value": "120 mm"}])
    assert texts(run) == ["120", "50", "6", "4× Ø5 THRU", "10", "110", "10", "40"]
    # holes moved inside an outline that keeps its size
    run("set_property", object="HoleSketch", property="Constraints.x_left", value="20 mm")
    run("set_property", object="HoleSketch", property="Constraints.x_left2", value="20 mm")
    assert texts(run) == ["120", "50", "6", "4× Ø5 THRU", "20", "110", "10", "40"]
    # the dimension is known by where its hole is now
    tol = run("set_tolerance", dimensions=["holepos:%s:x:20" % dimensions(run)[4]["view"]],
              tolerance={"kind": "symmetric", "value": 0.1})
    assert [d["value"] for d in tol["dimensions"]] == [pytest.approx(20.0)]


def test_lost_reference_is_reported_and_placed_again(run, plate, doc):
    draw(run)
    first = dimensions(run)
    width = next(d for d in first if d["role"] == "overall:X")
    obj = doc.getObject(width["name"])
    view = obj.References2D[0][0]
    obj.References2D = [(view, "Vertex900"), (view, "Vertex901")]  # what a lost vertex leaves behind
    doc.recompute()
    lost = next(d for d in dimensions(run) if d["name"] == width["name"])
    assert "value" not in lost and "text" not in lost
    assert "Vertex900" in lost["problem"] and "add_dimensions" in lost["problem"]
    again = run("add_dimensions", mode="auto")
    assert again["replaced"] == [width["name"]]
    assert [(d["role"], d["text"]) for d in again["added"]] == [("overall:X", "100")]
    assert sorted(texts(run)) == sorted(d["text"] for d in first)


def test_change_is_kept_when_a_callout_loses_its_circle(run, reg, plate, doc, App):
    """Thinner again and longer in one step: the hole circles are visible once more and have moved, so
    TechDraw cannot find the callout's circle, and the edge with its number is now a line. TechDraw calls
    the dimension invalid for that. The tool that changed the model must not be rolled back for it."""
    from openfillet.tools.drawing_geometry import settle

    @reg.tool("thin_and_long", "Test: change the plate, and return once the views show it.", {}, mutates=True)
    def thin_and_long(ctx, a):
        doc.getObject("Pad").Length = 6.0
        doc.getObject("PlateSketch").setDatum("height", App.Units.Quantity("70 mm"))
        doc.recompute()
        settle(ctx, [o for o in doc.Objects if o.isDerivedFrom("TechDraw::DrawViewPart")])
        return {}

    draw(run)
    run("set_property", object="Pad", property="Length", value="8 mm")
    assert texts(run) == ["100", "50", "8", "4× Ø5 ↧6", "10", "90", "10", "40"]
    run("thin_and_long")
    assert doc.getObject("Pad").Length.Value == 6.0
    assert texts(run) == ["100", "70", "6", "4× Ø5 THRU", "10", "90", "10", "60"]
    assert [o.Name for o in doc.Objects if "Invalid" in o.State] == []
