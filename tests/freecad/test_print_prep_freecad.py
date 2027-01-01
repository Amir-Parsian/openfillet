"""prepare_print, split_for_print, print_test_part and inspect_gcode on real FreeCAD geometry."""

import math

import pytest


def approx(x, rel=1e-6):
    return pytest.approx(x, rel=rel, abs=1e-6)


@pytest.fixture
def block(doc, App):
    """A 60 x 40 x 20 block: two vertical ⌀4 holes, one vertical ⌀10 hole and a horizontal ⌀8 hole along X."""
    import Part

    shape = Part.makeBox(60, 40, 20)
    for x in (10, 50):
        shape = shape.cut(Part.makeCylinder(2, 20, App.Vector(x, 10, 0)))
    shape = shape.cut(Part.makeCylinder(5, 20, App.Vector(30, 30, 0)))
    shape = shape.cut(Part.makeCylinder(4, 60, App.Vector(0, 20, 10), App.Vector(1, 0, 0)))
    obj = doc.addObject("Part::Feature", "Block")
    obj.Shape = shape
    doc.recompute()
    return obj


def test_holes_teardrops_chamfer_and_ears(run, doc, block, ctx):
    v0 = block.Shape.Volume
    out = run("prepare_print", object="Block", operations=["teardrops", "holes", "elephant_foot", "mouse_ears"])
    done = out["done"]
    # holes: ⌀4 holes get 0.2 + 0.1, the ⌀10 one 0.2 (print_guidelines' oversize for a 0.4 nozzle)
    assert sorted((h["diameter"], h["now"]) for h in done["holes"]["holes"]) == [(4, 4.3), (4, 4.3), (10, 10.2)]
    assert [t["diameter"] for t in done["teardrops"]["teardrops"]] == [8]
    assert done["teardrops"]["teardrops"][0]["top"] == approx(4 * math.sqrt(2), 1e-3)
    assert done["elephant_foot"]["chamfer"] == 0.4 and done["elephant_foot"]["edges"] >= 4
    ears = done["mouse_ears"]["ears"]
    # on the chamfered footprint, 0.4 mm in from the block's corners
    assert sorted((e["at"][0], e["at"][1]) for e in ears) == [(0.4, 0.4), (0.4, 39.6), (59.6, 0.4), (59.6, 39.6)]
    assert all(e["corner_angle"] == 90 for e in ears)
    final = doc.getObject(out["object"])
    shape = final.Shape
    assert shape.isValid() and len(shape.Solids) == 1
    # teardrop: material gone right above the horizontal hole's top, up to 4√2
    import FreeCAD as App
    assert not shape.isInside(App.Vector(5, 20, 10 + 5.4), 1e-6, True)
    assert shape.isInside(App.Vector(5, 20, 10 + 5.8), 1e-6, True)
    # the enlarged hole and the ear
    assert not shape.isInside(App.Vector(10 + 2.12, 10, 15), 1e-6, True)
    assert shape.isInside(App.Vector(-4, -1, 0.2), 1e-6, True) and not shape.isInside(App.Vector(-4, -1, 0.6), 1e-6, True)
    assert out["volume_change"] != 0 and final.Shape.Volume != v0
    assert [done[k]["feature"].rstrip("0123456789") for k in ("holes", "teardrops", "elephant_foot", "mouse_ears")] \
        == ["HoleCompensation", "Teardrops", "BottomChamfer", "MouseEars"]
    bad = run.raw("prepare_print", object=out["object"], operations=["holes"], build_direction="+X")
    assert bad.is_error and "no vertical holes" in bad.text


def test_hollow_resin_part(run, doc, App):
    import Part

    obj = doc.addObject("Part::Feature", "Figure")
    obj.Shape = Part.makeBox(40, 30, 25)
    doc.recompute()
    out = run("prepare_print", object="Figure", operations=["hollow"])
    h = out["done"]["hollow"]
    assert h["wall"] == 2 and len(h["drain_holes"]) == 2
    assert h["cavity_volume"] == approx(36 * 26 * 21, 1e-3)
    shape = doc.getObject(out["object"]).Shape
    assert not shape.isInside(App.Vector(20, 15, 12), 1e-6, True)  # hollow inside
    x, y, z = h["drain_holes"][0]
    assert z == 0 and not shape.isInside(App.Vector(x, y, 1.0), 1e-6, True)  # drain hole through the floor


def test_partdesign_body_gets_features(run, doc, App):
    name = run("create_body", label="Body")["created"]["name"]
    sk = run("create_sketch", body=name, plane="XY",
             geometry=[{"type": "rectangle", "corner": [0, 0], "width": 30, "height": 20}])
    run("extrude", profile=sk["created"], length=10)
    out = run("prepare_print", object=name, operations=["elephant_foot"])
    assert out["workflow"] == "PartDesign"
    feat = doc.getObject(out["done"]["elephant_foot"]["feature"])
    assert feat.TypeId == "PartDesign::Boolean"
    body = doc.getObject(name)
    assert body.Shape.Volume == approx(30 * 20 * 10 - 0.5 * 0.4 * 0.4 * (2 * 30 + 2 * 20), 1e-3)


def test_split_with_pin_holes(run, doc, App):
    import Part

    obj = doc.addObject("Part::Feature", "Rail")
    obj.Shape = Part.makeBox(500, 30, 20)
    doc.recompute()
    out = run("split_for_print", object="Rail", printer="Prusa MK4")
    assert out["split_along"] == "X" and len(out["pieces"]) == 3 and all(p["fits"] for p in out["pieces"])
    assert out["cuts_at"] == [approx(500 / 3, 1e-3), approx(1000 / 3, 1e-3)]
    assert out["pins"]["count"] == 4 and out["pins"]["hole_diameter"] == 1.95
    total = sum(doc.getObject(p["object"]).Shape.Volume for p in out["pieces"])
    assert total < 500 * 30 * 20 and total > 500 * 30 * 20 - 4 * math.pi * 0.975 ** 2 * 10 - 1
    small = run("split_for_print", object=out["pieces"][0]["object"], build_volume=[250, 210, 220])
    assert small["pieces"] == [] and "fits" in small["note"]


def test_test_parts(run, doc):
    for kind in ("clearance", "holes", "overhang", "bridge"):
        out = run("print_test_part", kind=kind)
        shape = doc.getObject(out["created"]["name"]).Shape
        assert shape.isValid() and shape.Volume > 0, kind
        assert out["read"]
    out = run("print_test_part", kind="clearance", values=[0.1, 0.2], diameter=8)
    assert [h["hole_diameter"] for h in out["holes"]] == [8.2, 8.4]


def test_inspect_gcode(run, tmp_path):
    lines = ["; generated by PrusaSlicer 2.7.1+linux", "M140 S60", "M104 S215", "G90", "M83", "G28"]
    for k in range(1, 6):
        z = 0.2 * k
        lines += [";LAYER_CHANGE", ";Z:%.1f" % z, "G1 Z%.1f" % z, "G1 X50 Y50", "G1 X100 Y50 E2", "G1 X100 Y80 E1.2",
                  "G1 X50 Y80 E2", "G1 X50 Y50 E1.2"]
        if k == 3:
            lines.append("M600")
    lines += ["; estimated printing time (normal mode) = 12m 30s", "; filament used [mm] = 320.5"]
    path = tmp_path / "part.gcode"
    path.write_text("\n".join(lines))
    out = run("inspect_gcode", path=str(path), printer="Prusa MK4")
    assert out["slicer"].startswith("PrusaSlicer 2.7.1") and out["layers"] == 5
    assert out["layer_height_mm"] == 0.2 and out["height_mm"] == 1.0
    assert out["size_mm"] == [50, 30, 1.0] and out["extents_mm"]["x"] == [50, 100]
    assert out["nozzle_c"]["first"] == 215 and out["bed_c"]["first"] == 60
    assert out["pauses"] == [{"command": "M600", "z": 0.6}] and out["print_time_s"] == 750
    assert out["filament_m"] == 0.32 and out["bed"]["fits"]
