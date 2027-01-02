"""variable_fillet on real FreeCAD models: the radii as built, points between, radii that don't fit, and
what happens when the part changes. The tests measure the result in their own way: the distance from the
old edge to the fillet, which for a right angle is r (sqrt(2) - 1)."""

import math

import pytest
from pytest import approx


def _at(shape, point):
    """The one edge through ``point``."""
    import FreeCAD
    import Part

    v = Part.Vertex(FreeCAD.Vector(*point))
    hits = ["Edge%d" % i for i, e in enumerate(shape.Edges, 1) if e.distToShape(v)[0] < 1e-6]
    assert len(hits) == 1, hits
    return hits[0]


def _radius(shape, point, inward):
    """Radius of the fillet of a right-angled edge that ran through ``point``; ``inward`` points from the
    edge into the corner between its faces (into the material, or out of it for an inside corner)."""
    import FreeCAD
    import Part

    d = FreeCAD.Vector(*inward).normalize()
    p = FreeCAD.Vector(*point)
    hits = shape.common(Part.makeLine(p - d, p + d * 60)).Vertexes or []
    return min((v.Point - p).dot(d) for v in hits if (v.Point - p).dot(d) > 1e-9) / (math.sqrt(2) - 1)


def _box(run, doc, **kw):
    run("create_primitive", kind="box", **dict(dict(length=40, width=20, height=20), **kw))
    return doc.getObject("Box")


def _named(doc, item):
    return doc.getObject(item["name"])


def test_radius_changes_along_an_edge(run, ctx, doc):
    box = _box(run, doc)
    out = run("variable_fillet", object="Box", edges=[_at(box.Shape, (20, 0, 20))], radii=[2, 6])
    feat = _named(doc, out["created"])
    assert feat.TypeId == "Part::Fillet" and feat.Shape.isValid() and not ctx.invalid_objects(doc)
    (path,) = out["paths"]
    assert path["start"] == [0, 0, 20] and path["end"] == [40, 0, 20]
    assert path["measured_radii"] == approx([2, 6], abs=0.02)
    assert [_radius(feat.Shape, (x, 0, 20), (0, 1, -1)) for x in (0.01, 20, 39.99)] == approx([2, 4, 6], abs=0.02)
    # the other way round
    res = run("variable_fillet", object=feat.Name, edges=[_at(feat.Shape, (20, 20, 20))], radii=[2, 6],
              start_point=[40, 20, 20])
    shape = _named(doc, res["created"]).Shape
    assert res["paths"][0]["start"] == [40, 20, 20]
    assert [_radius(shape, (x, 20, 20), (0, -1, -1)) for x in (0.01, 39.99)] == approx([6, 2], abs=0.02)


def test_radii_at_points_between(run, doc):
    box = _box(run, doc)
    out = run("variable_fillet", object="Box", edges=[_at(box.Shape, (20, 0, 20))], radii=[2, 6, 3], positions=[0.3])
    shape = _named(doc, out["created"]).Shape
    assert out["paths"][0]["measured_radii"] == approx([2, 6, 3], abs=0.02)
    assert [_radius(shape, (x, 0, 20), (0, 1, -1)) for x in (0.01, 12, 39.99)] == approx([2, 6, 3], abs=0.02)
    assert shape.isValid() and len(shape.Solids) == 1 and len(shape.Faces) == 8  # 6 sides and the fillet's two
    kinds = {o.TypeId for o in doc.Objects}
    assert kinds == {"Part::Box", "Part::Common", "Part::Fuse", "Part::Fillet", "Part::Refine"}
    # a longer part: the ends follow, the point between stays where it is
    box.Length = 60
    doc.recompute()
    shape = _named(doc, out["created"]).Shape
    assert [_radius(shape, (x, 0, 20), (0, 1, -1)) for x in (0.01, 12, 59.99)] == approx([2, 6, 3], abs=0.03)


def test_several_edges_and_an_inside_corner(run, doc):
    import FreeCAD
    import Part

    box = _box(run, doc)
    corners = [(0, 0), (40, 0), (40, 20), (0, 20)]
    out = run("variable_fillet", object="Box", edges=[_at(box.Shape, (x, y, 10)) for x, y in corners], radii=[1, 5, 2])
    shape = _named(doc, out["created"]).Shape
    assert len(out["paths"]) == 4
    for x, y in corners:
        inward = (1 if x == 0 else -1, 1 if y == 0 else -1, 0)
        assert [_radius(shape, (x, y, z), inward) for z in (0.01, 10, 19.99)] == approx([1, 5, 2], abs=0.02)
    bracket = doc.addObject("Part::Feature", "Bracket")
    bracket.Shape = Part.makeBox(40, 20, 5).fuse(Part.makeBox(5, 20, 30)).removeSplitter()
    volume = bracket.Shape.Volume
    out = run("variable_fillet", object="Bracket", edges=[_at(bracket.Shape, (5, 10, 5))], radii=[8, 2])
    shape = _named(doc, out["created"]).Shape
    assert shape.Volume > volume and shape.isInside(FreeCAD.Vector(6, 0.5, 6), 1e-6, True)
    assert out["paths"][0]["measured_radii"] == approx([8, 2], abs=0.02)


def test_smooth_chains_and_closed_edges(run, doc):
    import FreeCAD
    import Part

    V = FreeCAD.Vector
    outline = Part.Wire([Part.makeLine(V(0, 0, 0), V(30, 0, 0)),
                         Part.Arc(V(30, 0, 0), V(40, 10, 0), V(30, 20, 0)).toShape(),
                         Part.makeLine(V(30, 20, 0), V(0, 20, 0)), Part.makeLine(V(0, 20, 0), V(0, 0, 0))])
    plate = doc.addObject("Part::Feature", "Plate")
    plate.Shape = Part.Face(outline).extrude(V(0, 0, 10))
    chain = [_at(plate.Shape, p) for p in ((10, 0, 10), (40, 10, 10), (10, 20, 10))]
    res = run.raw("variable_fillet", object="Plate", edges=chain[:1], radii=[1, 3])
    assert res.is_error and "goes on smoothly in" in res.text and chain[2] in res.text
    out = run("variable_fillet", object="Plate", edges=chain, radii=[1, 3, 1])
    (path,) = out["paths"]
    assert path["measured_radii"] == approx([1, 3, 1], abs=0.02)
    shape = _named(doc, out["created"]).Shape
    assert _radius(shape, (40, 10, 10), (-1, 0, -1)) == approx(3, abs=0.02)
    run("create_primitive", kind="cylinder", radius=10, height=20, label="Pin")
    pin = doc.getObjectsByLabel("Pin")[0]
    rim = _at(pin.Shape, (-10, 0, 20))
    res = run.raw("variable_fillet", object="Pin", edges=[rim], radii=[1, 4])
    assert res.is_error and "closed loop" in res.text
    out = run("variable_fillet", object="Pin", edges=[rim], radii=[1, 4, 1])
    shape = _named(doc, out["created"]).Shape
    assert _radius(shape, (-10, 0, 20), (1, 0, -1)) == approx(4, abs=0.02)


def test_edges_that_meet_in_a_corner(run, doc):
    box = _box(run, doc)
    edges = [_at(box.Shape, p) for p in ((20, 0, 20), (0, 10, 20), (0, 0, 10))]
    out = run("variable_fillet", object="Box", edges=edges, radii=[2, 4])
    shape = _named(doc, out["created"]).Shape
    assert out["paths"][0]["measured_radii"][0] is None and "corner" in out["paths"][0]["note"]
    assert out["paths"][0]["measured_radii"][1] == approx(4, abs=0.02)
    assert shape.isValid() and shape.common(box.Shape).Volume == approx(shape.Volume, rel=1e-5)


@pytest.mark.parametrize("radii, largest", [([2, 25], 20.0), ([22, 25], 20.0), ([2, 25, 2], 20.0)])
def test_radii_that_do_not_fit(run, doc, radii, largest):
    """FreeCAD calls 2 to 25 on a 20 mm face valid: the face opposite just cuts the fillet off."""
    box = _box(run, doc)
    edge = _at(box.Shape, (20, 0, 20))
    res = run.raw("variable_fillet", object="Box", edges=[edge], radii=radii)
    assert res.is_error and "doesn't fit on %s:" % edge in res.text
    said = float(res.text.split("largest radius that works there is ")[1].split(" mm")[0])
    assert 0.985 * largest <= said <= largest
    assert [o.Name for o in doc.Objects] == ["Box"] and box.Visibility  # rolled back
    run("variable_fillet", object="Box", edges=[edge], radii=[min(x, said) for x in radii[:-1]] + [min(radii[-1], said)])


def test_fillets_that_meet_name_the_edges_together(run, doc):
    box = _box(run, doc)
    edges = [_at(box.Shape, (20, y, 20)) for y in (0, 20)]
    res = run.raw("variable_fillet", object="Box", edges=edges, radii=[3, 12])
    assert res.is_error and "together" in res.text and "is 9.9" in res.text


def _body(run, doc):
    """A Body: a 40 x 20 x 20 block, with a notch in the front edge and a through hole."""
    p = run("set_parameters", parameters=[{"name": "w", "value": "40 mm"}])["spreadsheet"]
    body = run("create_body", label="Block")["created"]["name"]
    sk = run("create_sketch", body=body, plane="XY", geometry=[
        {"type": "rectangle", "corner": [0, 0], "width": 40, "height": 20}],
        constraints=[{"type": "DistanceX", "args": [0, 1, 0, 2, 40], "name": "w"},
                     {"type": "Coincident", "args": [0, 1, -1, 1]}])["created"]
    run("extrude", profile=sk, length=20)
    for label, geometry in (("Notch", {"type": "rectangle", "corner": [-1, 15], "width": 6, "height": 6}),
                            ("Hole", {"type": "circle", "center": [20, 12], "radius": 3})):
        s = run("create_sketch", body=body, plane="XY", offset=20, geometry=[geometry])["created"]
        run("pocket", profile=s, through_all=True, label=label)
    run("set_expression", object=sk, property="Constraints.w", expression="%s.w" % p)
    doc.recompute()
    return doc.getObject(body)


def test_of_a_body_it_follows_the_body(run, ctx, doc):
    body = _body(run, doc)
    edge = _at(body.Shape, (20, 0, 20))
    out = run("variable_fillet", object=body.Name, edges=[edge], radii=[2, 6])
    feat = _named(doc, out["created"])
    assert feat.Base is body and "follows the Body" in out["notes"][0] and not body.Visibility
    assert body.Shape.Volume > feat.Shape.Volume

    def radii(length):
        return [_radius(feat.Shape, (x, 0, 20), (0, 1, -1)) for x in (0.01, length - 0.01)]

    assert radii(40) == approx([2, 6], abs=0.02)
    run("set_parameters", parameters=[{"name": "w", "value": "60 mm"}])
    assert radii(60) == approx([2, 6], abs=0.02)
    # features that go and come renumber the edges; the fillet stays on its edge
    run("suppress_feature", features=["Notch", "Hole"])
    assert radii(60) == approx([2, 6], abs=0.02) and not ctx.invalid_objects(doc)
    run("suppress_feature", features=["Notch", "Hole"], suppress=False)
    assert radii(60) == approx([2, 6], abs=0.02)
    # in the middle of the Body it is refused
    pad = [o for o in body.Group if o.TypeId == "PartDesign::Pad"][0]
    res = run.raw("variable_fillet", object=pad.Name, edges=["Edge1"], radii=[1, 2])
    assert res.is_error and "finished Body Block" in res.text


def test_in_a_variant_table(run, doc):
    body = _body(run, doc)
    out = run("variable_fillet", object=body.Name, edges=[_at(body.Shape, (20, 0, 20))], radii=[2, 6])
    feat = _named(doc, out["created"])
    full = feat.Shape.Volume
    out = run("run_variants", variants=[{"name": "No hole", "off": ["Hole"]}, {"name": "Full"}])
    rows = {row["variant"]: row for row in out["variants"]}
    assert rows["No hole"]["volume_mm3"] == approx(full + math.pi * 9 * 20, rel=1e-6)
    assert rows["Full"]["volume_mm3"] == approx(full) and feat.Shape.Volume == approx(full)
    # the edge of a feature that is off is gone
    rim = _at(feat.Shape, (17, 12, 20))
    run("variable_fillet", object=feat.Name, edges=[rim], radii=[1, 1.5, 1])
    out = run("run_variants", only=["No hole"])
    assert not out["variants"][0]["ok"] and "without Hole" in out["variants"][0]["errors"][0]


def test_changing_the_radii_later(run, doc):
    box = _box(run, doc)
    out = run("variable_fillet", object="Box", edges=[_at(box.Shape, (20, 0, 20))], radii=[2, 6, 3])
    result = _named(doc, out["created"])
    count = len(doc.Objects)
    out = run("variable_fillet", object=result.Name, radii=[5, 1, 4])
    assert _named(doc, out["changed"]) is result and len(doc.Objects) == count
    assert [_radius(result.Shape, (x, 0, 20), (0, 1, -1)) for x in (0.01, 20, 39.99)] == approx([5, 1, 4], abs=0.02)
    assert result.Label == "Variable fillet 5 - 1 - 4"
    for radii, message in (([2, 30, 2], "largest radius"), ([1, 2], "has 3 radii")):
        res = run.raw("variable_fillet", object=result.Name, radii=radii)
        assert res.is_error and message in res.text
    doc.recompute()
    assert _radius(result.Shape, (20, 0, 20), (0, 1, -1)) == approx(1, abs=0.02)
    doc.undo()
    doc.recompute()
    assert _radius(result.Shape, (20, 0, 20), (0, 1, -1)) == approx(6, abs=0.02)


def test_in_a_moved_part(run, doc):
    box = _box(run, doc, position=[100, 0, 0], rotation_axis=[0, 0, 1], rotation_angle=90)
    edge = _at(box.Shape, (100, 20, 20))
    out = run("variable_fillet", object="Box", edges=[edge], radii=[2, 6, 3], start_point=[100, 40, 20])
    assert out["paths"][0]["start"] == approx([100, 40, 20]) and out["paths"][0]["end"] == approx([100, 0, 20])
    shape = _named(doc, out["created"]).Shape
    assert [_radius(shape, (100, y, 20), (-1, 0, -1)) for y in (39.99, 20, 0.01)] == approx([2, 6, 3], abs=0.02)


@pytest.mark.parametrize("args, message", [
    ({"edges": ["Edge99"], "radii": [1, 2]}, "only 12 edges"), ({"radii": [1, 2]}, "give 'edges'"),
    ({"edges": ["Edge1"], "radii": [1]}, "at least two"), ({"edges": ["Edge1"], "radii": [1, -2]}, "larger than 0"),
])
def test_errors(run, doc, args, message):
    _box(run, doc)
    res = run.raw("variable_fillet", object="Box", **args)
    assert res.is_error and message in res.text and [o.Name for o in doc.Objects] == ["Box"]
