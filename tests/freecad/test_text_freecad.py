"""add_text on real geometry: engraved and embossed text, single-stroke text, text wrapped
around cylinders and logos, in the Part and PartDesign workflows."""

import json
import math

import pytest

BOX = 60.0 * 30.0 * 10.0


def _box(run, label="Plate"):
    run("create_primitive", kind="box", length=60, width=30, height=10, label=label)


def _body_box(App, doc):
    body = doc.addObject("PartDesign::Body", "Body")
    box = body.newObject("PartDesign::AdditiveBox", "Box")
    box.Length, box.Width, box.Height = 60, 30, 10
    doc.recompute()
    return body


def _top(run, obj):
    out = run("get_topology", object=obj, kind="faces", aligned="+z", at="max_z")
    assert out["count"] >= 1
    return max(out["elements"], key=lambda e: e.get("area", 0))["name"]  # not the islands inside letters


def _front(run, obj):
    out = run("get_topology", object=obj, kind="faces", aligned="-y", at="min_y")
    return out["elements"][0]["name"]


def _shape(doc, name):
    return doc.getObject(name).Shape


def test_engrave_part_reduces_volume_and_stays_inside_the_face(run, doc):
    _box(run)
    face = _top(run, "Plate")
    out = run("add_text", object="Plate", face=face, text="OPENFILLET", height=5, depth=1)
    assert out["workflow"] == "Part" and out["font"] == "osifont"
    feat = doc.getObject(out["created"]["name"])
    assert feat.TypeId == "Part::Cut"
    vol = feat.Shape.Volume
    assert vol < BOX and out["removed_volume"] == pytest.approx(BOX - vol, rel=1e-3)
    assert feat.Shape.isValid() and len(feat.Shape.Solids) == 1
    # the engraving is 1 mm deep and lies inside the top face, centred
    tool = _shape(doc, out["tool_object"])
    bb = tool.BoundBox
    assert bb.ZMin == pytest.approx(9.0, abs=1e-6) and bb.ZMax == pytest.approx(10.0, abs=1e-6)
    assert 0 < bb.XMin and bb.XMax < 60 and 0 < bb.YMin and bb.YMax < 30
    assert (bb.XMin + bb.XMax) / 2 == pytest.approx(30, abs=0.05)
    # cap height 5: the capitals span 5 mm in y
    assert bb.YLength == pytest.approx(5.0, abs=0.05)
    assert out["text_size"][1] == pytest.approx(5.0, abs=0.05)
    intent = json.loads(feat.CopilotText)
    assert intent["text"] == "OPENFILLET" and intent["mode"] == "engrave"


def test_emboss_part_increases_volume(run, doc):
    _box(run)
    out = run("add_text", object="Plate", face=_top(run, "Plate"), text="v2.1", mode="emboss", height=6, depth=0.8)
    feat = doc.getObject(out["created"]["name"])
    assert feat.TypeId == "Part::Fuse"
    assert feat.Shape.Volume > BOX and out["added_volume"] == pytest.approx(feat.Shape.Volume - BOX, rel=1e-3)
    assert feat.Shape.BoundBox.ZMax == pytest.approx(10.8, abs=1e-6)
    assert len(feat.Shape.Solids) == 1


def test_text_is_editable_with_set_property(run, doc):
    _box(run)
    out = run("add_text", object="Plate", face=_top(run, "Plate"), text="A1", height=5, depth=0.5)
    ss = out["edit_with_set_property"]["text"].split(".")[0]
    before = out["removed_volume"]
    run("set_property", object=ss, property="String", value="A1-REV-B")
    feat = doc.getObject(out["created"]["name"])
    removed = BOX - feat.Shape.Volume
    assert removed > 2 * before
    # still centred on the face
    bb = _shape(doc, out["tool_object"]).BoundBox
    assert (bb.XMin + bb.XMax) / 2 == pytest.approx(30, abs=0.05)


def test_partdesign_pocket_and_pad(App, run, doc):
    body = _body_box(App, doc)
    out = run("add_text", object="Body", face=_top(run, "Body"), text="PN-1234", height=4, depth=0.6)
    assert out["workflow"] == "PartDesign"
    feat = doc.getObject(out["created"]["name"])
    assert feat.TypeId == "PartDesign::Pocket" and body.Tip == feat
    assert feat.Profile[0].Name == out["profile"]
    assert feat.Shape.Volume < BOX
    out2 = run("add_text", object="Body", face=_front(run, "Body"), text="TOP", mode="emboss", height=4, depth=1)
    pad = doc.getObject(out2["created"]["name"])
    assert pad.TypeId == "PartDesign::Pad" and body.Tip == pad
    assert pad.Shape.Volume > feat.Shape.Volume
    # the raised text sits on the front face (y = 0) and reads upright: up is +Z
    assert pad.Shape.BoundBox.YMin == pytest.approx(-1.0, abs=1e-6)
    assert out2["placement"]["up"] == [0, 0, 1]
    run("set_property", object=out["profile"], property="String", value="PN-5678")
    assert doc.getObject(out["created"]["name"]).Shape.isValid()


def test_single_stroke_needs_no_font_file(run, doc, monkeypatch):
    from openfillet.tools import fonts

    monkeypatch.setattr(fonts, "default_font", lambda resource: None)  # as if FreeCAD had no osifont
    _box(run)
    out = run("add_text", object="Plate", face=_top(run, "Plate"), text="SN 0042", height=6, depth=0.4)
    assert out["font"].startswith("single-stroke")
    assert any("osifont" in n for n in out["notes"])
    assert out["stroke_width"] == pytest.approx(0.72)
    feat = doc.getObject(out["created"]["name"])
    assert BOX - feat.Shape.Volume == pytest.approx(out["removed_volume"], rel=1e-3) and out["removed_volume"] > 5
    bb = _shape(doc, out["tool_object"]).BoundBox
    assert bb.ZMin == pytest.approx(9.6, abs=1e-6)
    assert 0 < bb.XMin and bb.XMax < 60


def test_single_stroke_explicit_and_thin_warning(run, doc):
    _box(run)
    out = run("add_text", object="Plate", face=_top(run, "Plate"), text="CNC", font="single-stroke", height=3,
              stroke_width=0.3, depth=0.3, min_feature=0.4)
    assert any("stroke_width 0.4" in w for w in out["warnings"])
    out = run("add_text", object="Engraving", face=_top(run, "Engraving"), text="ok", height=2, depth=0.3,
              align="bottom-left", margin=1)
    assert any("min_feature" in w for w in out["warnings"]), out
    assert out["stroke_width_estimate"] < 0.4


def test_face_from_the_selection(run, ctx, doc):
    _box(run)
    ctx.state["selection"] = [{"object": "Box", "label": "Plate", "elements": [_top(run, "Plate")]}]
    out = run("add_text", text="SEL", height=4)
    assert out["placement"]["normal"] == [0, 0, 1] and out["removed_volume"] > 0
    ctx.state["selection"] = []
    res = run.raw("add_text", text="SEL")
    assert res.is_error and "select a face" in res.text


def test_text_that_does_not_fit_is_refused(run, doc):
    _box(run)
    n = len(doc.Objects)
    res = run.raw("add_text", object="Plate", face=_top(run, "Plate"), text="THIS IS FAR TOO LONG", height=8)
    assert res.is_error and "does not fit" in res.text and "would fit" in res.text
    assert len(doc.Objects) == n  # rolled back


def test_alignment_rotation_and_position(run, doc):
    _box(run)
    top = _top(run, "Plate")
    out = run("add_text", object="Plate", face=top, text="L", height=4, align="left", margin=2)
    bb = _shape(doc, out["tool_object"]).BoundBox
    assert bb.XMin == pytest.approx(2.0, abs=0.3)
    out = run("add_text", object="Engraving", face=_top(run, "Engraving"), text="R", height=4, align="top-right",
              margin=2)
    bb = _shape(doc, out["tool_object"]).BoundBox
    assert bb.XMax == pytest.approx(58.0, abs=0.3) and bb.YMax == pytest.approx(28.0, abs=0.05)
    out = run("add_text", object="Engraving001", face=_top(run, "Engraving001"), text="UP", height=4, rotation=90,
              position=[50, 15, 10])
    bb = _shape(doc, out["tool_object"]).BoundBox
    assert bb.YLength > bb.XLength  # reads bottom to top
    assert (bb.YMin + bb.YMax) / 2 == pytest.approx(15, abs=0.05)
    res = run.raw("add_text", object="Engraving002", face=_top(run, "Engraving002"), text="X", position=[5, 5, 3])
    assert res.is_error and "not on that face" in res.text


def _cylinder(run):
    run("create_primitive", kind="cylinder", radius=15, height=20, label="Knob")
    out = run("get_topology", object="Knob", kind="faces", type_filter="Cylinder")
    return out["elements"][0]["name"]


def test_wrap_around_cylinder_engrave_and_emboss(run, doc):
    face = _cylinder(run)
    vol = math.pi * 15 ** 2 * 20
    out = run("add_text", object="Knob", face=face, text="MAX 20", height=5, depth=0.5)
    feat = doc.getObject(out["created"]["name"])
    shape = feat.Shape
    assert shape.isValid() and len(shape.Solids) == 1 and shape.Volume < vol
    tool = _shape(doc, out["tool_object"])
    # the engraving goes from just outside the surface to r = 14.5: grooves of uniform depth
    for v in tool.Vertexes:
        rad = math.hypot(v.Point.x, v.Point.y)
        assert 14.5 - 1e-4 <= rad <= 15.2 + 1e-4
    bottoms = [f for f in shape.Faces if type(f.Surface).__name__ == "Cylinder" and abs(f.Surface.Radius - 14.5) < 1e-6]
    assert len(bottoms) == 5  # one groove bottom per letter of "MAX20"
    assert max(math.hypot(v.Point.x, v.Point.y) for v in shape.Vertexes) == pytest.approx(15.0, abs=1e-6)
    assert 7.5 - 2.5 - 1e-3 <= tool.BoundBox.ZMin and tool.BoundBox.ZMax <= 12.5 + 1e-3
    # faces the front (-Y) by default
    assert tool.BoundBox.YMax < 0
    assert "edit" in out
    out2 = run("add_text", object=feat.Name, face=_cyl_face(run, feat.Name, 15), text="ON", mode="emboss", height=4,
               depth=0.6, position=[0, 15, 10])
    emb = doc.getObject(out2["created"]["name"]).Shape
    assert emb.isValid() and len(emb.Solids) == 1 and emb.Volume > shape.Volume
    tops = [f for f in emb.Faces if type(f.Surface).__name__ == "Cylinder" and abs(f.Surface.Radius - 15.6) < 1e-6]
    assert len(tops) == 2  # the raised letters' outer surfaces, 0.6 mm above r = 15
    assert all(f.CenterOfMass.y > 0 for f in tops)  # at the position given, on the +Y side


def _cyl_face(run, obj, radius):
    out = run("get_topology", object=obj, kind="faces", type_filter="Cylinder")
    for e in out["elements"]:
        if abs(e.get("radius", 0) - radius) < 1e-6:
            return e["name"]
    raise AssertionError(out)


def test_wrap_along_and_partdesign_cylinder(App, run, doc):
    body = doc.addObject("PartDesign::Body", "Body")
    cyl = body.newObject("PartDesign::AdditiveCylinder", "Pipe")
    cyl.Radius, cyl.Height = 10, 80
    doc.recompute()
    face = _cyl_face(run, "Body", 10)
    out = run("add_text", object="Body", face=face, text="WATER IN", font="single-stroke", height=6, depth=0.5,
              wrap="along")
    feat = doc.getObject(out["created"]["name"])
    assert feat.TypeId == "PartDesign::Boolean" and body.Tip == feat
    assert feat.Shape.isValid() and feat.Shape.Volume < math.pi * 100 * 80
    bb = _shape(doc, out["tool_object"]).BoundBox
    assert bb.ZLength > 30  # runs along the axis


def test_moved_body_and_cylinder_errors(App, run, doc):
    body = _body_box(App, doc)
    body.Placement.Base = App.Vector(100, 0, 0)
    doc.recompute()
    out = run("add_text", object="Body", face=_top(run, "Body"), text="X1", font="single-stroke", height=5)
    feat = doc.getObject(out["created"]["name"])
    assert out["removed_volume"] > 1 and feat.Shape.isValid()
    face = _cylinder(run)
    res = run.raw("add_text", object="Knob", face=face, text="X", rotation=30)
    assert res.is_error and "wrap" in res.text
    res = run.raw("add_text", object="Knob", face=face, text="A" * 60, height=5)
    assert res.is_error and "circumference" in res.text


def test_inside_of_a_bore_is_refused(run, doc):
    _box(run)
    run("create_primitive", kind="cylinder", radius=8, height=10, position=[30, 15, 0], label="Bore")
    run("boolean", operation="cut", base="Plate", tools=["Bore"], label="Ring")
    face = _cyl_face(run, "Ring", 8)
    res = run.raw("add_text", object="Ring", face=face, text="IN")
    assert res.is_error and "inside of a bore" in res.text


def test_solid_in_a_moved_app_part(App, run, doc):
    part = doc.addObject("App::Part", "Part")
    part.Placement.Base = App.Vector(0, 0, 50)
    _box(run)
    part.addObject(doc.getObject("Box"))
    doc.recompute()
    top = _top(run, "Plate")
    out = run("add_text", object="Plate", face=top, text="P1", height=5, depth=1)
    feat = doc.getObject(out["created"]["name"])
    assert feat.getParentGeoFeatureGroup() == part
    assert out["placement"]["anchor"] == [30, 15, 60]
    assert BOX - feat.Shape.Volume == pytest.approx(out["removed_volume"], rel=1e-3) and out["removed_volume"] > 5


def test_missing_glyph_and_unknown_font(run, doc):
    _box(run)
    top = _top(run, "Plate")
    res = run.raw("add_text", object="Plate", face=top, text="\u4e2d")
    assert res.is_error and "no glyph" in res.text
    res = run.raw("add_text", object="Plate", face=top, text="A", font="No Such Font Family 123")
    assert res.is_error and "no font named" in res.text


def test_engrave_through_is_refused(run, doc):
    run("create_primitive", kind="box", length=40, width=20, height=1, label="Thin")
    res = run.raw("add_text", object="Thin", face=_top(run, "Thin"), text="O", height=10, depth=2)
    assert res.is_error and "cuts through" in res.text


def test_logo_svg_part_and_partdesign(App, run, doc, tmp_path):
    svg = tmp_path / "logo.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="20mm" viewBox="0 0 40 20">'
                   '<path d="M0 0 H40 V20 H0 Z M5 5 H35 V15 H5 Z"/><circle cx="20" cy="10" r="3"/></svg>')
    _box(run)
    out = run("add_text", object="Plate", face=_top(run, "Plate"), logo=str(svg), width=20, depth=0.5)
    assert out["logo_size"] == [pytest.approx(20), pytest.approx(10)]
    feat = doc.getObject(out["created"]["name"])
    # frame 20x10 minus 15x5 window plus a circle of radius 1.5: area 125 + 7.07
    area = 20 * 10 - 15 * 5 + math.pi * 1.5 ** 2
    assert out["removed_volume"] == pytest.approx(area * 0.5, rel=1e-3)
    assert BOX - feat.Shape.Volume == pytest.approx(area * 0.5, rel=1e-3)
    body = _body_box(App, doc)
    body.Placement.Base = App.Vector(0, 50, 0)
    doc.recompute()
    out = run("add_text", object="Body", face=_top(run, "Body"), logo=str(svg), height=8, mode="emboss", depth=1)
    pad = doc.getObject(out["created"]["name"])
    assert pad.TypeId == "PartDesign::Pad"
    assert pad.Shape.Volume - BOX == pytest.approx((16 * 8 - 12 * 4 + math.pi * 1.2 ** 2) * 1.0, rel=1e-3)
    res = run.raw("add_text", object="Engraving", face=_top(run, "Engraving"), logo=str(svg), width=80)
    assert res.is_error and "does not fit" in res.text


def test_logo_open_contour_is_reported(run, doc, tmp_path):
    svg = tmp_path / "open.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" viewBox="0 0 10 10">'
                   '<path d="M0 0 L10 0 L10 10" fill="none"/></svg>')
    _box(run)
    res = run.raw("add_text", object="Plate", face=_top(run, "Plate"), logo=str(svg), width=5)
    assert res.is_error and "open contour" in res.text


def test_printability_check_still_runs(run, doc):
    _box(run)
    out = run("add_text", object="Plate", face=_top(run, "Plate"), text="PLA", height=6, depth=0.6)
    rep = run("check_printability", object=out["created"]["name"])
    assert rep["verdict"] in ("pass", "warn", "fail")
