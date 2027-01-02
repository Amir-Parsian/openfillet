"""Tapered, two-sided and up-to-face extrusions, unequal chamfers, edge selection, grid patterns, mirroring across a
face, draft, split, offset_solid and spring, in FreeCAD."""

import json
import math

import pytest

PI = math.pi
SQUARE = [{"type": "rectangle", "corner": [0, 0], "width": 10, "height": 10}]


def _sketch(run, body=None, geometry=SQUARE, offset=0.0, **kw):
    args = dict(plane="XY", geometry=geometry, offset=offset, **kw)
    args["body"] = body if body else "none"
    return run("create_sketch", **args)["created"]


def _vol(doc, out):
    return doc.getObject(out["created"]["name"]).Shape.Volume


def _bb(doc, out):
    return doc.getObject(out["created"]["name"]).Shape.BoundBox


def _body(run):
    return run("create_body", label="Body")["created"]["name"]


def _face(doc, name, normal, at=None):
    """The planar face of an object with the given outward normal (and centre coordinate along it)."""
    shape = doc.getObject(name).Shape
    for i, f in enumerate(shape.Faces, 1):
        if f.Surface.__class__.__name__ != "Plane":
            continue
        n = f.normalAt(*f.Surface.parameter(f.CenterOfMass))
        if all(abs(a - b) < 1e-6 for a, b in zip(n, normal)):
            c = f.CenterOfMass.dot(type(n)(*normal))
            if at is None or abs(c - at) < 1e-6:
                return "Face%d" % i
    raise AssertionError("no face with normal %s at %s" % (normal, at))


def _box(run, length=20, width=20, height=20, position=(0, 0, 0), label="Block"):
    return run("create_primitive", kind="box", length=length, width=width, height=height, position=list(position),
               label=label)["created"]["name"]


# 10 x 10 square, 5 long, 10 degree taper: a frustum whose top is 10 - 2·5·tan(10°) wide
TAPER_VOL = 5.0 / 3 * (100 + (10 - 10 * math.tan(math.radians(10))) ** 2 + 10 * (10 - 10 * math.tan(math.radians(10))))


@pytest.mark.parametrize("workflow", ["Part", "PartDesign"])
def test_tapered_and_two_sided_extrusions(run, doc, workflow):
    body = _body(run) if workflow == "PartDesign" else None
    out = run("extrude", profile=_sketch(run, body), length=5, taper=10)
    assert _vol(doc, out) == pytest.approx(TAPER_VOL, rel=1e-6)
    body = _body(run) if workflow == "PartDesign" else None
    wide = run("extrude", profile=_sketch(run, body), length=5, taper=-10)
    assert _vol(doc, wide) > 500
    body = _body(run) if workflow == "PartDesign" else None
    two = run("extrude", profile=_sketch(run, body), length=5, length2=3)
    bb = _bb(doc, two)
    assert _vol(doc, two) == pytest.approx(800) and (bb.ZMin, bb.ZMax) == (pytest.approx(-3), pytest.approx(5))
    res = run.raw("extrude", profile=_sketch(run), length=5, length2=3, symmetric=True)
    assert res.is_error and "symmetric" in res.text
    # symmetric: both halves narrow away from the sketch, in both workflows
    body = _body(run) if workflow == "PartDesign" else None
    sym = run("extrude", profile=_sketch(run, body), length=10, taper=10, symmetric=True)
    bb = _bb(doc, sym)
    assert _vol(doc, sym) == pytest.approx(2 * TAPER_VOL, rel=1e-6)
    assert (bb.ZMin, bb.ZMax) == (pytest.approx(-5), pytest.approx(5))


def test_extrude_and_pocket_up_to_a_face_in_part(run, doc):
    above = _box(run, 10, 10, 20, position=(50, 0, 0), label="Above")
    below = _box(run, 10, 10, 20, position=(50, 50, -30), label="Below")
    up = run("extrude", profile=_sketch(run), up_to_face=above + "." + _face(doc, above, (0, 0, 1)))
    bb = _bb(doc, up)
    assert _vol(doc, up) == pytest.approx(2000) and bb.ZMax == pytest.approx(20) and "up to" in up["notes"][0]
    down = run("extrude", profile=_sketch(run), up_to_face="%s.%s" % (below, _face(doc, below, (0, 0, 1))))
    assert _vol(doc, down) == pytest.approx(1000) and _bb(doc, down).ZMin == pytest.approx(-10)
    block = _box(run, 40, 40, 20, label="Target")
    floor = _box(run, 5, 5, 8, position=(100, 0, 0), label="Floor")
    circle = [{"type": "circle", "center": [20, 20], "radius": 5}]
    cut = run("pocket", profile=_sketch(run, geometry=circle, offset=20), target=block,
              up_to_face="%s.%s" % (floor, _face(doc, floor, (0, 0, 1))))
    assert 32000 - _vol(doc, cut) == pytest.approx(PI * 25 * 12, rel=1e-6)
    res = run.raw("extrude", profile=_sketch(run), up_to_face="%s.%s" % (above, _face(doc, above, (1, 0, 0))))
    assert res.is_error and "not parallel" in res.text
    res = run.raw("extrude", profile=_sketch(run), up_to_face="Face6")
    assert res.is_error and "Object.FaceN" in res.text
    for kw in (dict(symmetric=True), dict(reversed=True), dict(direction=[1, 0, 1])):
        res = run.raw("extrude", profile=_sketch(run), up_to_face="%s.%s" % (above, _face(doc, above, (0, 0, 1))),
                      **kw)
        assert res.is_error and "leave out %s" % list(kw)[0] in res.text
    # a pocket outside a Body reaches a face of its own target by default
    inner = run("pocket", profile=_sketch(run, geometry=circle, offset=20), target=cut["created"]["name"],
                up_to_face=_face(doc, cut["created"]["name"], (0, 0, -1)))
    assert 32000 - _vol(doc, inner) == pytest.approx(PI * 25 * 20, rel=1e-6)


def test_pad_and_pocket_up_to_a_face_in_a_body(run, doc):
    body = _body(run)
    plate = run("extrude", profile=_sketch(run, body, [{"type": "rectangle", "corner": [-20, -20], "width": 40,
                                                         "height": 40}], offset=30), length=5)
    bottom = _face(doc, plate["created"]["name"], (0, 0, -1))
    post = run("extrude", profile=_sketch(run, body, [{"type": "circle", "center": [0, 0], "radius": 5}]),
               up_to_face=bottom)
    assert _vol(doc, post) == pytest.approx(40 * 40 * 5 + PI * 25 * 30, rel=1e-6)
    body2 = _body(run)
    block = run("extrude", profile=_sketch(run, body2, [{"type": "rectangle", "corner": [0, 0], "width": 40,
                                                         "height": 40}]), length=20)
    hole = run("pocket", profile=_sketch(run, body2, [{"type": "circle", "center": [20, 20], "radius": 5}], offset=20),
               up_to_face=_face(doc, block["created"]["name"], (0, 0, -1)))
    assert _vol(doc, hole) == pytest.approx(32000 - PI * 25 * 20, rel=1e-6)


@pytest.mark.parametrize("workflow", ["Part", "PartDesign"])
def test_unequal_chamfers_and_edge_selection(run, doc, workflow):
    def block():
        if workflow == "Part":
            return _box(run)
        body = _body(run)
        run("extrude", profile=_sketch(run, body, [{"type": "rectangle", "corner": [0, 0], "width": 20,
                                                    "height": 20}]), length=20)
        return body

    def vertical(obj):
        ref = obj if workflow == "Part" else doc.getObject(obj).Tip.Name
        return [e["name"] for e in run("get_topology", object=ref, kind="edges", aligned="z")["elements"]]

    obj = block()
    two = run("chamfer", object=obj, edges=vertical(obj), size=2, size2=4)
    assert two["edges"] == 4 and 8000 - _vol(doc, two) == pytest.approx(4 * 0.5 * 2 * 4 * 20, rel=1e-6)
    obj = block()
    angled = run("chamfer", object=obj, edges=vertical(obj), size=2, angle=60)
    assert 8000 - _vol(doc, angled) == pytest.approx(4 * 0.5 * 2 * 2 * math.tan(math.radians(60)) * 20, rel=1e-6)
    obj = block()
    top = _face(doc, obj if workflow == "Part" else doc.getObject(obj).Tip.Name, (0, 0, 1))
    rim = run("fillet", object=obj, faces=[top], radius=2)
    assert rim["edges"] == 4 and _vol(doc, rim) < 8000
    res = run.raw("chamfer", object=block(), edges=["Edge1"], size=2, size2=3, angle=30)
    assert res.is_error and "not both" in res.text


def test_grid_patterns_and_mirror_across_a_face(run, doc):
    cube = _box(run, 5, 5, 5, label="Cube")
    grid = run("pattern", object=cube, kind="linear", count=3, spacing=10, direction="x", count2=2, spacing2=10,
               direction2="y")
    bb = _bb(doc, grid)
    assert _vol(doc, grid) == pytest.approx(6 * 125) and (bb.XLength, bb.YLength) == (25, 15)
    # in a Body: bosses on a plate (FreeCAD 1.0 drops pattern copies that don't touch the solid)
    body = _body(run)
    run("extrude", profile=_sketch(run, body, [{"type": "rectangle", "corner": [-2, -2], "width": 50, "height": 30}]),
        length=2)
    boss = run("extrude", profile=_sketch(run, body, [{"type": "rectangle", "corner": [0, 0], "width": 5,
                                                         "height": 5}], offset=2), length=5)
    pd_grid = run("pattern", object=boss["created"]["name"], kind="linear", count=3, spacing=20, direction="x",
                  count2=2, spacing2=10, direction2="y")
    assert doc.getObject(body).Shape.Volume == pytest.approx(50 * 30 * 2 + 6 * 125)
    assert doc.getObject(body).Tip.Name == pd_grid["created"]["name"]
    # mirror across the boss's own +X side face (x = 5): the copy stands at x 5..10
    side = _face(doc, boss["created"]["name"], (1, 0, 0), at=5)
    body2 = doc.getObject(body)
    mirrored = run("pattern", object=boss["created"]["name"], kind="mirror", mirror_face=side)
    assert mirrored["created"]["name"] == body2.Tip.Name
    cube2 = _box(run, 10, 10, 10, label="Cube2")
    m = run("pattern", object=cube2, kind="mirror", mirror_face=_face(doc, cube2, (1, 0, 0)))
    bb = _bb(doc, m)
    assert (bb.XMin, bb.XMax) == (pytest.approx(10), pytest.approx(20))
    res = run.raw("pattern", object=cube, kind="linear", count=2, spacing=5, direction="x", count2=2, spacing2=5,
                  direction2="x")
    assert res.is_error and "must differ" in res.text


FRUSTUM = 20.0 / 3 * (400 + (20 - 40 * math.tan(math.radians(5))) ** 2 + 20 * (20 - 40 * math.tan(math.radians(5))))


@pytest.mark.parametrize("workflow", ["Part", "PartDesign"])
def test_draft_side_faces(run, doc, workflow):
    if workflow == "Part":
        obj = _box(run)
        ref = obj
    else:
        obj = _body(run)
        run("extrude", profile=_sketch(run, obj, [{"type": "rectangle", "corner": [0, 0], "width": 20,
                                                   "height": 20}]), length=20)
        ref = doc.getObject(obj).Tip.Name
    sides = [_face(doc, ref, n) for n in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0))]
    out = run("draft", object=obj, faces=sides, angle=5, neutral_face=_face(doc, ref, (0, 0, -1)))
    assert "warning" not in out, out
    assert _vol(doc, out) == pytest.approx(FRUSTUM, rel=1e-4)
    assert out["volume_change"] == pytest.approx(FRUSTUM - 8000, rel=1e-3)
    if workflow == "Part":
        assert "new Body" in out["notes"][0]
    res = run.raw("draft", object=obj, faces=sides, angle=50, neutral_face="Face1")
    assert res.is_error and "between 0 and 45" in res.text


def test_split_a_box_and_a_body(run, doc):
    box = _box(run)
    out = run("split", object=box, plane="XY", point=[0, 0, 5])
    assert out["volumes"] == {"above": pytest.approx(6000), "below": pytest.approx(2000)} and len(out["created"]) == 2
    assert not doc.getObject(box).Visibility or doc.getObject(box).ViewObject is None
    body = _body(run)
    run("extrude", profile=_sketch(run, body, [{"type": "rectangle", "corner": [0, 0], "width": 20, "height": 20}]),
        length=20)
    top = _face(doc, doc.getObject(body).Tip.Name, (0, 0, 1))
    half = run("split", object=body, face=top, offset=-5, keep="above")
    assert half["volumes"] == {"above": pytest.approx(2000)} and len(half["created"]) == 1
    res = run.raw("split", object=_box(run, label="Another"), plane="XY", point=[0, 0, 50])
    assert res.is_error and "doesn't cut" in res.text


def test_offset_solid(run, doc):
    sharp = run("offset_solid", object=_box(run, 10, 10, 10), distance=1, join="intersection")
    assert _vol(doc, sharp) == pytest.approx(1728, rel=1e-6) and sharp["size"] == [12, 12, 12]
    rounded = run("offset_solid", object=_box(run, 10, 10, 10, label="B2"), distance=1)
    assert _vol(doc, rounded) == pytest.approx(1000 + 600 + 12 * PI / 4 * 10 + 4 / 3 * PI, rel=1e-4)
    smaller = run("offset_solid", object=_box(run, 10, 10, 10, label="B3"), distance=-1)
    assert _vol(doc, smaller) == pytest.approx(512, rel=1e-6)


def test_spring(run, doc):
    out = run("spring", wire_diameter=1, outer_diameter=10, free_length=30, active_coils=8, position=[10, 0, 0])
    assert out["rate_n_per_mm"] == pytest.approx(81000 / (8 * 9 ** 3 * 8), rel=1e-3)
    obj = doc.getObject(out["created"]["name"])
    shape = obj.Shape
    assert shape.isValid() and len(shape.Solids) == 1
    bb = shape.optimalBoundingBox()  # the quick BoundBox of a swept B-spline is loose
    assert bb.ZMin == pytest.approx(0, abs=1e-3) and bb.ZMax == pytest.approx(30, abs=1e-3)
    assert bb.XLength == pytest.approx(10, abs=0.1) and bb.Center.x == pytest.approx(10, abs=0.1)
    # the solid is about the wire's cross-section times its length (less the ground-off ends)
    assert out["model_volume"] == pytest.approx(PI / 4 * PI * 9 * 10, rel=0.08)
    assert json.loads(obj.CopilotSpring)["total_coils"] == 10
    left = run("spring", wire_diameter=0.8, mean_diameter=6, free_length=20, active_coils=6, ends="closed",
               left_hand=True, deflection=4)
    assert left["working"]["force_n"] == pytest.approx(left["rate_n_per_mm"] * 4, rel=1e-6)
    lshape = doc.getObject(left["created"]["name"]).Shape
    assert lshape.isValid() and lshape.optimalBoundingBox().ZLength == pytest.approx(20, abs=0.01)
    calc = run("spring", wire_diameter=1, outer_diameter=10, free_length=30, active_coils=8, model=False)
    assert "created" not in calc and len(doc.Objects) == 2
