"""CNC toolpaths on real FreeCAD parts (``generate_toolpaths``): a pocketed plate with drilled holes and a
cut-out, milled from the top. The G-code is read back to check that the tool stays inside the stock and
cuts every floor to its depth."""

import math
import os

import pytest

from openfillet.cam import gcode

try:
    from Path.Op import PocketShape

    HAVE_CAM = PocketShape is not None
except ImportError:  # a FreeCAD built without the CAM workbench
    HAVE_CAM = False

pytestmark = pytest.mark.skipif(not HAVE_CAM, reason="FreeCAD has no CAM workbench")


@pytest.fixture
def Part():
    import Part

    return Part


@pytest.fixture
def root(run, tmp_path):
    run.ctx.file_root = str(tmp_path)
    return tmp_path


def plate(doc, Part, App, name="Plate"):
    """80 x 60 x 10 mm with a 30 x 20 x 5 deep pocket and a 20 x 15 through cut-out."""
    shape = Part.makeBox(80, 60, 10).cut(Part.makeBox(30, 20, 5, App.Vector(10, 10, 5)))
    shape = shape.cut(Part.makeBox(20, 15, 10, App.Vector(50, 35, 0)))
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    doc.recompute()
    return obj


def top_face(obj):
    return next("Face%d" % (i + 1) for i, f in enumerate(obj.Shape.Faces)
                if abs(f.BoundBox.ZMin - obj.Shape.BoundBox.ZMax) < 1e-6 and f.normalAt(0, 0).z > 0.9)


def read(root, res):
    with open(str(root / res["file"]), encoding="utf-8") as fh:
        return fh.read()


def ops(res):
    return {o["operation"]: o for o in res["operations"]}


def tabs(root, res, height=2.0):
    """The holding tabs of the outline as the program cuts them: for each time the tool, at the outline's
    bottom, climbs no higher than a tab and comes back down to the bottom, where it does (X, Y on the
    stock) and how high."""
    moves = [s for s in gcode.parse(read(root, res)) if s.op.startswith("Profile of the outline")]
    low = min(s.end[2] for s in moves)
    found, up = [], None  # up: where the tool has been since it left the bottom
    for s in moves:
        if s.end[2] <= low + 1e-6:
            if up and max(p[2] for p in up) <= low + height + 1e-6:
                found.append((sum(p[0] for p in up) / len(up), sum(p[1] for p in up) / len(up),
                              max(p[2] for p in up) - low))
            up = []
        elif up is not None:
            up.append(s.end)
    return found


def test_pocketed_plate(run, doc, root, Part, App):
    plate(doc, Part, App)
    before = [o.Name for o in doc.Objects]
    res = run("generate_toolpaths", object="Plate", material="aluminium", tool_diameter=6, stock_top=1, margin=8)
    assert res["file"] == "Plate.nc" and res["post"] == "grbl" and res["material"] == "Aluminium alloys"
    assert [o.Name for o in doc.Objects] == before  # the CAM job lived in a scratch document
    import FreeCAD

    assert FreeCAD.ActiveDocument.Name == doc.Name and "OpenFilletCAM" not in FreeCAD.listDocuments()
    names = list(ops(res))
    assert names[0] == "Facing to Z10" and names[-1].startswith("Profile of the outline, 4 tabs")
    assert any(n.startswith("Pocket to Z5") for n in names) and "Profile of the cut-outs" in names
    # Z0 is the stock's top, 1 mm above the part: the pocket floor is 6 mm down, the part's bottom 11
    by = ops(res)
    assert by["Facing to Z10"]["min_z"] == pytest.approx(-1)
    assert next(o for n, o in by.items() if n.startswith("Pocket"))["min_z"] == pytest.approx(-6)
    assert by["Profile of the cut-outs"]["min_z"] == pytest.approx(-11.2)  # 0.2 mm into the spoilboard
    text = read(root, res)
    a = gcode.analyze(text, top=0, acceleration=300)
    assert a["time_s"] == pytest.approx(res["time_s"]) and res["time_s"] > 60
    # every cut stays over the 96 x 76 mm stock, and no deeper than the breakthrough
    assert res["stock"]["size_mm"] == [96, 76, 11]
    lo, hi = a["cut_box"]["min"], a["cut_box"]["max"]
    assert lo[0] >= 0 and lo[1] >= 0 and hi[0] <= 96 and hi[1] <= 76 and lo[2] == pytest.approx(-11.2)
    # the outline runs a tool radius outside the part: X 8 - 3 = 5 to 88 + 3 = 91
    outline = [s for s in gcode.parse(text) if s.op.startswith("Profile of the outline") and s.kind == "feed"]
    xs = [p[0] for s in outline for p in [s.end] + s.points if p[2] < -1.01]
    assert min(xs) == pytest.approx(5, abs=0.01) and max(xs) == pytest.approx(91, abs=0.01)
    # the pocket is cut inside its 30 x 20 outline (X 18..48, Y 18..38 on the stock), a tool radius in
    pocket = [s for s in gcode.parse(text) if s.op.startswith("Pocket") and s.kind == "feed" and s.end[2] < -1.01]
    assert pocket and all(18 + 3 - 0.01 <= s.end[0] <= 48 - 3 + 0.01 and 18 + 3 - 0.01 <= s.end[1] <= 38 - 3 + 0.01
                          for s in pocket)
    # tabs: the tool rides 2 mm above the outline's bottom in places
    assert any(abs(s.end[2] - (-9.2)) < 1e-6 for s in outline)
    assert "corner" in " ".join(res["warnings"])  # check_manufacturability: sharp pocket corners
    assert text.startswith("(Plate, made by OpenFillet)") and "G21 G90 G17 G94" in text


def test_recorded_holes_are_drilled(run, doc, root, Part, App):
    obj = plate(doc, Part, App)
    run("hole", object="Plate", face=top_face(obj), positions=[[60, 15, 10], [70, 25, 10]], size="M5",
        kind="clearance", through_all=True)
    part = doc.Objects[-1]
    run("hole", object=part.Name, face=top_face(part), positions=[[20, 45, 10]], size="M4", kind="tapped", depth=6)
    part = doc.Objects[-1]
    res = run("generate_toolpaths", object=part.Name, material="steel", tool_diameter=4, post="linuxcnc",
              operations=["drill", "pocket"])
    assert res["file"].endswith(".ngc")
    by = ops(res)
    assert list(by)[:2] == ["Drill 1 hole, 3.3 mm", "Drill 2 holes, 5.5 mm"]
    assert by["Drill 1 hole, 3.3 mm"]["min_z"] == pytest.approx(-6)  # flat bottom: to its depth
    assert by["Drill 2 holes, 5.5 mm"]["min_z"] == pytest.approx(-10 - 0.2 - 0.3 * 5.5)  # through, point and all
    assert [t["number"] for t in res["tools"]] == [1, 2, 3] and res["tools"][1]["tool"] == "3.3 mm HSS drill"
    text = read(root, res)
    assert "T2 M6" in text and "G81 X" in text and "G80" in text
    assert any("flat bottom" in w for w in res["warnings"])
    assert not any(o.startswith("Profile") for o in by)  # only the operations asked for


def test_adaptive_clearing_and_marlin(run, doc, root, Part, App):
    plate(doc, Part, App)
    res = run("generate_toolpaths", object="Plate", material="mdf", tool_diameter=3.175, post="marlin",
              strategy="adaptive", operations=["pocket"])
    assert res["file"] == "Plate.gcode"
    text = read(root, res)
    assert "(" not in text and text.startswith("; Plate, made by OpenFillet")
    assert ops(res)[next(iter(ops(res)))]["min_z"] == pytest.approx(-5)


def test_refusals(run, doc, root, Part, App):
    plate(doc, Part, App)
    no_material = run.raw("generate_toolpaths", object="Plate")
    assert no_material.is_error and "what the stock is made of" in no_material.text
    run("generate_toolpaths", object="Plate", material="brass", operations=["pocket"])
    again = run.raw("generate_toolpaths", object="Plate", material="brass", operations=["pocket"])
    assert again.is_error and "overwrite" in again.text
    tight = run.raw("generate_toolpaths", object="Plate", material="brass", margin=3, path="b.nc")
    assert tight.is_error and "margin" in tight.text
    escape = run.raw("generate_toolpaths", object="Plate", material="brass", path="../outside.nc")
    assert escape.is_error and not os.path.exists(str(root.parent / "outside.nc"))


def test_material_from_the_part(run, doc, root, Part, App):
    plate(doc, Part, App)
    run("set_material", objects=["Plate"], material="Acetal POM-C (copolymer)")
    res = run("generate_toolpaths", object="Plate", operations=["pocket"], tool_diameter=6)
    assert res["material"].startswith("Plastics")


def test_cut_outs_only_when_there_are_some(run, doc, root, Part, App):
    plain = doc.addObject("Part::Feature", "Plain")
    plain.Shape = Part.makeBox(60, 40, 6)
    holed = doc.addObject("Part::Feature", "Holed")  # a round 12 mm hole the hole tool did not make
    holed.Shape = Part.makeBox(60, 40, 6).cut(Part.makeCylinder(6, 6, App.Vector(30, 20, 0)))
    tiny = doc.addObject("Part::Feature", "Tiny")  # and one too small for the tool
    tiny.Shape = Part.makeBox(60, 40, 6).cut(Part.makeCylinder(1.5, 6, App.Vector(30, 20, 0)))
    doc.recompute()
    names = lambda res: [o["operation"] for o in res["operations"]]  # noqa: E731
    assert names(run("generate_toolpaths", object="Plain", material="mdf", tabs=0)) == ["Profile of the outline"]
    res = run("generate_toolpaths", object="Holed", material="mdf", tool_diameter=6)
    assert names(res)[0] == "Profile of the cut-outs"
    hole = [s for s in gcode.parse(read(root, res)) if s.op == "Profile of the cut-outs" and s.kind == "feed"]
    # the tool runs a radius inside the 12 mm hole, which is at X 30 + margin 8 on the stock
    xs = [p[0] for s in hole for p in [s.end] + s.points if p[2] < -0.01]
    assert min(xs) == pytest.approx(38 - 3, abs=0.01) and max(xs) == pytest.approx(38 + 3, abs=0.01)
    small = run("generate_toolpaths", object="Tiny", material="mdf", tool_diameter=6)
    assert names(small) == ["Profile of the outline, 4 tabs 2 mm high"]
    assert any("too small for the 6 mm tool" in w for w in small["warnings"])


def test_as_many_tabs_as_asked_for(run, doc, root, Part, App):
    """The tool says where the tabs go and counts them in the toolpath. FreeCAD's own generator takes
    their number as a hint. Of the cases here, with it 26.3 made 5 tabs for 4 and 9 for 8 round the
    plate, none for 1 round the disc, 1 for 2 round the slot and 4 for 3 round the strip; 1.0 made 2 for
    3 round the oval, none for the part in two pieces, and none for 1 round the plate with the document's
    origin on its edge, which the operation's name still called 1."""
    slot = Part.makeBox(60, 30, 6, App.Vector(0, -15, 0)).fuse(Part.makeCylinder(15, 6))
    oval = Part.Face(Part.Wire(Part.Ellipse(App.Vector(0, 0, 0), 50, 30).toShape()))
    shapes = {"Plate": Part.makeBox(80, 60, 6), "Disc": Part.makeCylinder(40, 6), "Strip": Part.makeBox(200, 20, 6),
              "Slot": slot.fuse(Part.makeCylinder(15, 6, App.Vector(60, 0, 0))).removeSplitter(),
              "Oval": oval.extrude(App.Vector(0, 0, 6)), "Centred": Part.makeBox(80, 60, 6, App.Vector(-40, 0, 0)),
              "Pair": Part.makeCompound([Part.makeBox(40, 30, 6), Part.makeBox(40, 30, 6, App.Vector(70, 0, 0))])}
    for name, shape in shapes.items():
        doc.addObject("Part::Feature", name).Shape = shape
    doc.recompute()

    def cut(name, asked, pieces=1):
        res = run("generate_toolpaths", object=name, material="mdf", tool_diameter=6, operations=["profile"],
                  tabs=asked, overwrite=True)
        each = ", %d round each of its %d pieces" % (asked, pieces) if pieces > 1 else ""
        assert [o["operation"] for o in res["operations"]] == [
            "Profile of the outline, %d tabs 2 mm high%s" % (asked * pieces, each)]
        assert not any("tabs" in w for w in res["warnings"])
        found = tabs(root, res)
        assert len(found) == asked * pieces and all(h == pytest.approx(2) for _, _, h in found)
        return found

    for asked in (1, 2, 3, 5, 8):
        cut("Plate", asked)
    # one in the middle of each side: the plate is at X 8..88, Y 8..68 on the stock, the tool 3 mm outside it
    assert sorted((round(x), round(y)) for x, y, _ in cut("Plate", 4)) == [(5, 38), (48, 5), (48, 71), (91, 38)]
    for name, asked in (("Disc", 1), ("Disc", 3), ("Slot", 2), ("Strip", 3), ("Oval", 3)):
        cut(name, asked)
    # the document's origin, where FreeCAD's path sets out from, is in the middle of this plate's front
    # edge (X48 Y8 on the stock), and FreeCAD leaves out a tab that covers it: no tab is in the middle there
    for asked in (1, 4):
        assert all(math.hypot(x - 48, y - 8) > 9 for x, y, _ in cut("Centred", asked))
    # a part in separate pieces: that many round each piece, or one of them would come loose
    assert sorted(x < 63 for x, _, _ in cut("Pair", 2, pieces=2)) == [False, False, True, True]


def test_tabs_that_do_not_fit_are_reported(run, doc, root, Part, App):
    small = doc.addObject("Part::Feature", "Small")  # 20 tabs of 12 mm round an outline of 119 mm
    small.Shape = Part.makeBox(30, 20, 6)
    doc.recompute()
    res = run("generate_toolpaths", object="Small", material="mdf", tool_diameter=6, operations=["profile"], tabs=20)
    assert [o["operation"] for o in res["operations"]] == ["Profile of the outline, 4 tabs 2 mm high"]  # one a side
    assert len(tabs(root, res)) == 4
    assert any("has 4 of the 20 holding tabs asked for: it has no room for more that are 12 mm wide" in w
               for w in res["warnings"])


def two_sided(doc, Part, App, run, name="TwoSided"):
    """The plate with a 20 x 10 x 4 deep pocket from below (X 50..70, Y 10..20) and an M4 tapped hole
    drilled 6 deep from below at X20 Y45."""
    obj = plate(doc, Part, App, name)
    obj.Shape = obj.Shape.cut(Part.makeBox(20, 10, 4, App.Vector(50, 10, 0)))
    doc.recompute()
    bottom = next("Face%d" % (i + 1) for i, f in enumerate(obj.Shape.Faces)
                  if abs(f.BoundBox.ZMax) < 1e-6 and f.normalAt(0, 0).z < -0.9)
    run("hole", object=name, face=bottom, positions=[[20, 45, 0]], size="M4", kind="tapped", depth=6)
    return doc.Objects[-1]


def test_one_setup_points_at_the_bottom_features(run, doc, root, Part, App):
    part = two_sided(doc, Part, App, run)
    res = run("generate_toolpaths", object=part.Name, material="aluminium", tool_diameter=6, margin=8)
    text = " ".join(res["warnings"])
    assert "1 flat floor faces down" in text and "drilled from the bottom" in text and "set flip" in text
    names = [o["operation"] for o in res["operations"]]
    assert not any(n.startswith("Drill") for n in names)
    # the bottom pocket's mouth is not a cut-out: only the 20 x 15 opening (X 58..78 on the stock) is cut
    cut = [s for s in gcode.parse(read(root, res)) if s.op == "Profile of the cut-outs" and s.kind == "feed"]
    xs = [p[0] for s in cut for p in [s.end] + s.points if p[2] < -0.01]
    assert min(xs) == pytest.approx(58 + 3, abs=0.01) and max(xs) == pytest.approx(78 - 3, abs=0.01)


@pytest.mark.parametrize("axis", ["y", "x"])
def test_flip_mills_the_bottom_in_a_second_setup(run, doc, root, Part, App, axis):
    part = two_sided(doc, Part, App, run)
    res = run("generate_toolpaths", object=part.Name, material="aluminium", tool_diameter=6, margin=8, flip=axis,
              post="linuxcnc", simulate=True)
    stem = part.Label
    for setup in res["setups"]:  # each setup checked for gouges on its own; leftovers only for one setup
        assert setup["simulation"]["gouges"]["area_mm2"] == 0 and "left_on_part" not in setup["simulation"]
    assert not any(w.startswith("simulation") for w in res["warnings"])
    assert res["files"] == [stem + "-top.ngc", stem + "-bottom.ngc"]
    top, bottom = res["setups"]
    assert top["setup"] == "top" and bottom["setup"] == "bottom"
    assert top["operations"] == [n for n in top["operations"] if not n.startswith("Profile of the outline")]
    assert any(n.startswith("Pocket to Z5") for n in top["operations"]) and "Profile of the cut-outs" in top["operations"]
    assert bottom["operations"][0] == "Drill 1 hole, 3.3 mm"
    assert any(n.startswith("Pocket to Z6") for n in bottom["operations"])  # the 4 mm deep pocket, turned over
    assert bottom["operations"][-1].startswith("Profile of the outline, 4 tabs")  # cut last
    assert res["time_s"] == pytest.approx(top["time_s"] + bottom["time_s"], abs=0.2)
    assert not any("set flip" in w or "faces down" in w for w in res["warnings"])
    by = {(o["setup"], o["operation"]): o for o in res["operations"]}
    assert by[("bottom", "Drill 1 hole, 3.3 mm")]["min_z"] == pytest.approx(-6)
    assert next(o for k, o in by.items() if k[0] == "bottom" and k[1].startswith("Pocket"))["min_z"] == pytest.approx(-4)
    assert next(o for k, o in by.items() if k[1].startswith("Profile of the outline"))["min_z"] == pytest.approx(-10.2)

    text = (root / res["files"][1]).read_text()
    turned = "left to right" if axis == "y" else "front to back"
    assert "Setup 2 of 2, bottom: Turn the stock over %s" % turned in text and "Zero Z on the new top" in text
    assert turned in bottom["zero"]
    # positions are on the turned-over stock (96 x 76): the hole at X20 Y45 and the pocket X 50..70, Y 10..20
    if axis == "y":
        hole, pocket_x, pocket_y = (96 - 28, 53), (96 - 78, 96 - 58), (18, 28)
    else:
        hole, pocket_x, pocket_y = (28, 76 - 53), (58, 78), (76 - 28, 76 - 18)
    drill = [s for s in gcode.parse(text) if s.op.startswith("Drill") and s.kind == "feed"]
    assert {(round(s.end[0], 3), round(s.end[1], 3)) for s in drill} == {hole}
    pocket = [s for s in gcode.parse(text) if s.op.startswith("Pocket") and s.kind == "feed" and s.end[2] < -0.01]
    assert pocket and all(pocket_x[0] + 3 - 0.01 <= s.end[0] <= pocket_x[1] - 3 + 0.01 and
                          pocket_y[0] + 3 - 0.01 <= s.end[1] <= pocket_y[1] - 3 + 0.01 for s in pocket)
    for setup in res["setups"]:
        box = setup["cut_box_mm"]
        assert box["min"][0] >= 0 and box["min"][1] >= 0 and box["max"][0] <= 96 and box["max"][1] <= 76


def test_flip_zero_on_the_centre_and_refusals(run, doc, root, Part, App):
    part = two_sided(doc, Part, App, run)
    res = run("generate_toolpaths", object=part.Name, material="aluminium", tool_diameter=6, margin=8, flip="y",
              zero="center", operations=["drill"], path="c.nc")
    assert res["files"] == ["c-bottom.nc"] and any("nothing to machine in the top setup" in w for w in res["warnings"])
    text = (root / "c-bottom.nc").read_text()
    drill = [s for s in gcode.parse(text) if s.op.startswith("Drill") and s.kind == "feed"]
    assert {(round(s.end[0], 3), round(s.end[1], 3)) for s in drill} == {(68 - 48, 53 - 38)}
    assert "centre" in res["setups"][-1]["zero"] and "stock's size" in res["setups"][-1]["zero"]
    again = run.raw("generate_toolpaths", object=part.Name, material="aluminium", flip="y", operations=["drill"],
                    path="c.nc")
    assert again.is_error and "overwrite" in again.text
    unfaced = run.raw("generate_toolpaths", object=part.Name, material="aluminium", flip="y", stock_top=1,
                      operations=["pocket"], path="d.nc")
    assert unfaced.is_error and "face" in unfaced.text


def test_flip_warns_when_the_part_has_little_to_rest_on(run, doc, root, Part, App):
    boss = doc.addObject("Part::Feature", "Boss")  # a 60 x 40 x 4 plate with a 10 mm boss 6 mm high
    boss.Shape = Part.makeBox(60, 40, 4).fuse(Part.makeCylinder(5, 6, App.Vector(30, 20, 4))).removeSplitter()
    doc.recompute()
    res = run("generate_toolpaths", object="Boss", material="mdf", tool_diameter=6, flip="x", tabs=0)
    assert any("rests on its flat top, 3 %" in w for w in res["warnings"])
    assert res["setups"][-1]["operations"] == ["Profile of the outline"]


def test_inch_coolant_probe_and_air_cut(run, doc, root, Part, App):
    plate(doc, Part, App)
    mm = run("generate_toolpaths", object="Plate", material="aluminium", operations=["pocket"], path="mm.nc")
    res = run("generate_toolpaths", object="Plate", material="aluminium", operations=["pocket"], units="inch",
              coolant="mist", probe_plate=12.7, path="in.nc")
    text = read(root, res)
    assert "G20 G90" in text and "M7" in text and "M9" in text and "G38.2 Z-0.9843" in text and "G92 Z0.5" in text
    assert res["units"].startswith("inch")
    pocket = next(iter(ops(res).values()))
    assert pocket["min_z"] == pytest.approx(-5, abs=0.01)  # reported in mm
    assert res["time_s"] == pytest.approx(mm["time_s"], rel=0.02)
    assert mm["time_at_full_feed_s"] < mm["time_s"]  # speeding up, slowing down and corners take time
    flat = run("generate_toolpaths", object="Plate", material="aluminium", operations=["pocket"], acceleration=0,
               path="flat.nc")
    assert flat["time_s"] == pytest.approx(mm["time_at_full_feed_s"]) and "time_at_full_feed_s" not in flat
    dry = run("generate_toolpaths", object="Plate", material="aluminium", operations=["pocket"], air_cut=15,
              path="dry.nc")
    assert next(iter(ops(dry).values()))["min_z"] == pytest.approx(10)
    assert "AIR CUT" in read(root, dry) and any("AIR CUT" in w for w in dry["warnings"])
    marlin = run("generate_toolpaths", object="Plate", material="aluminium", operations=["pocket"], post="marlin",
                 probe_plate=10)
    assert any("G38_PROBE_TARGET" in w for w in marlin["warnings"])


def test_preview_and_setup_sheet(run, doc, root, Part, App):
    from xml.etree import ElementTree

    plate(doc, Part, App)
    res = run("generate_toolpaths", object="Plate", material="aluminium", preview=True, setup_sheet=True)
    assert res["previews"] == ["Plate.svg"] and res["setup_sheet"] == "Plate-setup.md"
    svg = ElementTree.parse(str(root / "Plate.svg")).getroot()
    assert len(svg.findall("{http://www.w3.org/2000/svg}polyline")) > 3
    sheet = (root / "Plate-setup.md").read_text(encoding="utf-8")
    assert "# Setup sheet: Plate" in sheet and "`Plate.nc`" in sheet and "Profile of the outline" in sheet
    again = run.raw("generate_toolpaths", object="Plate", material="aluminium", preview=True, path="other.nc")
    assert not again.is_error  # its own names
    blocked = run.raw("generate_toolpaths", object="Plate", material="aluminium", setup_sheet=True, path="x.nc")
    assert not blocked.is_error and (root / "x-setup.md").is_file()
    (root / "y.svg").write_text("keep", encoding="utf-8")
    kept = run.raw("generate_toolpaths", object="Plate", material="aluminium", preview=True, path="y.nc")
    assert kept.is_error and "overwrite" in kept.text and (root / "y.svg").read_text(encoding="utf-8") == "keep"
    two = run("generate_toolpaths", object="Plate", material="aluminium", flip="y", preview=True, setup_sheet=True,
              path="two.nc")
    assert two["previews"] == ["two-top.svg", "two-bottom.svg"] and two["setup_sheet"] == "two-setup.md"
    assert "Setup 2 of 2: bottom" in (root / "two-setup.md").read_text(encoding="utf-8")


def test_thread_milling(run, doc, root, Part, App):
    obj = plate(doc, Part, App)
    run("hole", object="Plate", face=top_face(obj), positions=[[20, 45, 10]], size="M6", kind="tapped", depth=8,
        thread_depth=6)
    part = doc.Objects[-1]
    plain = run("generate_toolpaths", object=part.Name, material="aluminium", tool_diameter=4,
                operations=["drill"], path="plain.nc")
    assert any("give thread_mill_diameter" in w for w in plain["warnings"])
    res = run("generate_toolpaths", object=part.Name, material="aluminium", tool_diameter=4, operations=["drill"],
              thread_mill_diameter=3.5, post="linuxcnc", path="thread.ngc", setup_sheet=True, simulate=True)
    assert res["simulation"]["gouges"]["area_mm2"] == 0  # the drill's point fits the hole's; threads are left out
    by = ops(res)
    assert list(by) == ["Drill 1 hole, 5 mm", "Thread mill 1 hole, M6-6H"]
    assert by["Thread mill 1 hole, M6-6H"]["min_z"] == pytest.approx(-6)  # the thread's depth, not the drill's
    assert res["tools"][-1]["tool"] == "3.5 mm carbide thread mill" and res["tools"][-1]["number"] == 3
    text = read(root, res)
    assert "T3 M6" in text and "G3 X" in text and " Z" in text.split("G3 X", 1)[1].splitlines()[0]
    big = run("generate_toolpaths", object=part.Name, material="aluminium", tool_diameter=4, operations=["drill"],
              thread_mill_diameter=5, path="big.nc")
    assert any("does not fit" in w for w in big["warnings"]) and "Thread mill 1 hole, M6-6H" not in ops(big)


def test_chamfers_with_a_v_bit(run, doc, root, Part, App):
    box = Part.makeBox(60, 40, 10)
    top_edges = [e for e in box.Edges if abs(e.BoundBox.ZMin - 10) < 1e-6 and abs(e.BoundBox.ZMax - 10) < 1e-6]
    shape = box.makeChamfer(1.5, top_edges)
    hole = Part.makeCylinder(5, 10, App.Vector(30, 20, 0))
    shape = shape.cut(hole)
    ring = [e for e in shape.Edges if e.Curve.__class__.__name__ == "Circle" and abs(e.BoundBox.ZMax - 10) < 1e-6]
    # FreeCAD 1.0's Profile operation crashes on this part when the hole's rim is chamfered too
    rim = tuple(int(v) for v in App.Version()[:2]) >= (1, 1)
    if rim:
        shape = shape.makeChamfer(1.0, ring)
    obj = doc.addObject("Part::Feature", "Chamfered")
    obj.Shape = shape
    doc.recompute()
    res = run("generate_toolpaths", object="Chamfered", material="aluminium", chamfer_tool_diameter=6,
              operations=["profile"], tabs=0, simulate=True)
    sim = res["simulation"]
    assert sim["gouges"]["area_mm2"] == 0 and "rapids_into_stock" not in sim  # the V-bit's cone lies on the chamfers
    by = ops(res)
    name = next(n for n in by if n.startswith("Chamfer"))
    assert name == ("Chamfer 5 edges with the V-bit" if rim else "Chamfer 4 edges with the V-bit")
    names = list(by)
    assert names.index(name) < names.index(next(n for n in names if n.startswith("Profile of the outline")))
    assert by[name]["min_z"] == pytest.approx(-1.5, abs=1e-3)  # the tip on the outer chamfers' lower edge
    assert any(t["tool"] == "6 mm 90 degree carbide v-bit" for t in res["tools"])
    small = run("generate_toolpaths", object="Chamfered", material="aluminium", chamfer_tool_diameter=3,
                operations=["profile"], tabs=0, path="small.nc")
    assert any("larger than the 3 mm V-bit" in w for w in small["warnings"])
    if rim:
        assert "Chamfer 1 edge with the V-bit" in ops(small)  # only the 1 mm rim fits


def test_simulation(run, doc, root, Part, App):
    import time

    plate(doc, Part, App)
    t0 = time.time()
    res = run("generate_toolpaths", object="Plate", material="aluminium", tool_diameter=6, stock_top=1, margin=8,
              simulate=True)
    took = time.time() - t0
    sim = res["simulation"]
    assert sim["gouges"]["area_mm2"] == 0 and "rapids_into_stock" not in sim
    left = sim["left_on_part"]
    # the pocket's four inside corners keep the 3 mm radius: about 4 x 9 x (1 - pi/4) = 7.7 mm2, 5 mm high
    # (FreeCAD 1.0's pocket leaves a little more round the corners)
    assert 2 < left["area_mm2"] < 80 and left["highest_mm"] == pytest.approx(5, abs=0.1)
    assert not any(w.startswith("simulation") for w in res["warnings"]) and took < 60
    # a program that stops short of the pocket's floor leaves it all
    shallow = run("generate_toolpaths", object="Plate", material="aluminium", tool_diameter=6, operations=["pocket"],
                  simulate=True, path="shallow.nc", depth_per_pass=1)
    assert shallow["simulation"]["left_on_part"]["area_mm2"] > 0


def test_a_saved_machine(run, doc, root, Part, App):
    """The program follows the project's machine: its controller, tool numbers, limits and travel."""
    obj = plate(doc, Part, App)
    run("hole", object="Plate", face=top_face(obj), positions=[[60, 15, 10], [70, 25, 10]], size="M5",
        kind="clearance", through_all=True)
    part = doc.Objects[-1]
    part.Label = "Drilled"
    drill = next(iter(run("generate_toolpaths", object=part.Name, material="aluminium", operations=["drill"],
                          path="plain.nc")["tools"][1:]))
    dia = float(drill["tool"].split(" mm")[0])
    run("cnc_machine", name="VMC", controller="haas", travel=[762, 406, 508], max_rpm=8000, max_feed=500,
        coolant="flood", program_number=20, tools=[{"number": 7, "kind": "drill", "diameter": dia},
                                                   {"number": 1, "kind": "end mill", "diameter": 12}])
    res = run("generate_toolpaths", object=part.Name, material="aluminium", simulate=True, setup_sheet=True)
    text = read(root, res)
    assert res["machine"] == "VMC" and res["post"] == "haas" and res["file"] == "Drilled.nc"
    assert text.startswith("%\nO00020 (DRILLED)\n") and "(MACHINE: VMC)" in text and "M8" in text
    assert "T7 M6" in text and "G43 H7" in text and "T2 M6" in text and "T1 M6" not in text
    assert "not in VMC's tool list: T2 6 mm end mill. Load it" in res["warnings"][0]
    assert res["tools"][0]["number"] == 2 and res["tools"][0]["feed_mm_min"] == 500 and res["tools"][0]["rpm"] < 8000
    assert "H2, H7" in res["at_the_machine"] and "G54" in res["at_the_machine"]
    assert "Machine: VMC" in (root / "Drilled-setup.md").read_text(encoding="utf-8")
    # the names of the operations as on every other controller, and the same cuts
    plain = run("generate_toolpaths", object=part.Name, material="aluminium", machine="none", path="grbl.nc",
                simulate=True)
    assert plain["post"] == "grbl" and "machine" not in plain and "at_the_machine" not in plain
    assert [(o["operation"], o["min_z"]) for o in res["operations"]] == [
        (o["operation"], o["min_z"]) for o in plain["operations"]]
    assert res["cut_box_mm"] == plain["cut_box_mm"] and res["simulation"]["gouges"] == plain["simulation"]["gouges"]
    assert not any("simulation" in w for w in res["warnings"])
    # a second setup is the next program; the call's own arguments win; too small a machine is said first
    run("cnc_machine", name="VMC", travel=[50, 406, 508])
    two = run("generate_toolpaths", object=part.Name, material="aluminium", flip="y", coolant="none", path="two.nc")
    top, bottom = [(root / f).read_text(encoding="utf-8") for f in two["files"]]
    assert "O00020 (" in top and "O00021 (" in bottom and "M8" not in top
    assert any("does not fit the machine's travel" in w for w in two["warnings"][:3])
    refused = run.raw("generate_toolpaths", object=part.Name, material="aluminium", probe_plate=10, path="p.nc")
    assert refused.is_error and "touch plate" in refused.text


def milled(run, doc, shape, name, **args):
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    doc.recompute()
    return run("generate_toolpaths", object=name, **dict(
        dict(material="aluminium", tool_diameter=10, simulate=True), **args))


def test_facing_clears_the_corners_of_the_stock(run, doc, root, Part):
    res = milled(run, doc, Part.makeBox(100, 80, 29.5), "Block", stock_top=0.5, margin=0, zero="center",
                 operations=["face"])
    assert res["simulation"]["left_on_part"]["area_mm2"] == 0 and res["warnings"] == []
    assert res["cut_box_mm"]["min"] == pytest.approx([-50, -40, -0.5]) and res["cut_box_mm"]["max"] == pytest.approx(
        [50, 40, -0.5])


@pytest.mark.parametrize("margin", [0, 12])
def test_open_floors_are_milled_from_outside(run, doc, root, Part, App, margin):
    """Steps narrower than the tool, two of them on one height, stairs, and the floor round a boss."""
    block, at = Part.makeBox(60, 40, 20), App.Vector
    shapes = {
        "Narrow": block.cut(Part.makeBox(60, 5, 6, at(0, 0, 14))),
        "Two": block.cut(Part.makeBox(60, 6, 6, at(0, 0, 14))).cut(Part.makeBox(60, 6, 6, at(0, 34, 14))),
        "Stairs": block.cut(Part.makeBox(60, 16, 4, at(0, 0, 16))).cut(Part.makeBox(60, 8, 10, at(0, 0, 10))),
        "Boss": Part.makeBox(60, 40, 10).fuse(Part.makeCylinder(12, 10, at(30, 20, 10))),
    }
    for name, shape in shapes.items():
        res = milled(run, doc, shape, name, margin=margin, operations=["pocket"])
        assert res["simulation"]["left_on_part"]["area_mm2"] == 0, name
        assert res["simulation"]["gouges"]["area_mm2"] == 0 and res["warnings"] == [], name


def test_slots_and_walled_pockets(run, doc, root, Part, App):
    block, at = Part.makeBox(60, 40, 20), App.Vector
    slot = milled(run, doc, block.cut(Part.makeBox(30, 14, 6, at(0, 13, 14))), "Slot", operations=["pocket"])
    assert slot["simulation"]["left_on_part"]["area_mm2"] < 12  # its two inside corners
    assert slot["simulation"]["gouges"]["area_mm2"] == 0
    walled = milled(run, doc, block.cut(Part.makeBox(40, 20, 6, at(2, 10, 14))), "Walled", operations=["pocket"])
    assert walled["simulation"]["left_on_part"]["area_mm2"] < 25 and walled["simulation"]["gouges"]["area_mm2"] == 0
    # a slot exactly as wide as the tool is not half cut from its ends without a word
    tight = run.raw("generate_toolpaths", object=milled_tight(doc, block, Part, at), material="aluminium",
                    tool_diameter=10, operations=["pocket"])
    assert tight.is_error and "too big" in tight.content[0].text


def milled_tight(doc, block, Part, at):
    obj = doc.addObject("Part::Feature", "Tight")
    obj.Shape = block.cut(Part.makeBox(60, 10, 6, at(0, 15, 14)))
    doc.recompute()
    return obj.Name


def test_adaptive_falls_back_on_a_narrow_step(run, doc, root, Part, App):
    step = Part.makeBox(60, 40, 20).cut(Part.makeBox(60, 5, 6, App.Vector(0, 0, 14)))
    res = milled(run, doc, step, "Step", strategy="adaptive", operations=["pocket"])
    assert res["simulation"]["left_on_part"]["area_mm2"] == 0
    assert len(res["warnings"]) == 1 and "too narrow for adaptive clearing" in res["warnings"][0]


def test_clearance_height(run, doc, root, Part, App):
    """Moves across the stock stay above the clamps, from the call or the machine; cuts stay the same."""
    obj = plate(doc, Part, App)
    run("hole", object="Plate", face=top_face(obj), positions=[[60, 15, 10], [70, 25, 10]], size="M5",
        kind="clearance", through_all=True)
    part = doc.Objects[-1].Name

    def made(path, **args):
        res = run("generate_toolpaths", object=part, material="aluminium", stock_top=1, path=path, **args)
        rapids = [s for s in gcode.parse(read(root, res)) if s.kind == "rapid"
                  and math.hypot(s.end[0] - s.start[0], s.end[1] - s.start[1]) > 1e-3]
        return res, min(min(s.start[2], s.end[2]) for s in rapids[1:])

    usual, low = made("usual.nc")
    assert low == pytest.approx(5)
    high, low = made("high.nc", clearance=30)
    assert low == pytest.approx(30) and high["cut_box_mm"] == usual["cut_box_mm"]
    assert made("low.nc", clearance=1.5)[1] == pytest.approx(1.5)
    run("cnc_machine", name="Router", controller="grbl", clearance=20)
    assert made("machine.nc")[1] == pytest.approx(20)
    assert made("call.nc", clearance=8)[1] == pytest.approx(8)


@pytest.mark.parametrize("args", [{}, {"strategy": "adaptive"}, {"smaller_tools": [2]}], ids=["offset", "adaptive", "rest"])
def test_clearance_height_between_features(run, doc, root, Part, App, args):
    """From one pocket or cut-out to the next the tool crosses stock that stays, and whatever clamps it."""
    shape = Part.makeBox(120, 80, 12)
    for x in (10, 90):
        shape = shape.cut(Part.makeBox(20, 20, 5, App.Vector(x, 10, 7))).cut(Part.makeBox(20, 20, 12, App.Vector(x, 50, 0)))
    obj = doc.addObject("Part::Feature", "Pair")
    obj.Shape = shape
    doc.recompute()
    res = run("generate_toolpaths", object="Pair", material="aluminium", tool_diameter=6, stock_top=1, clearance=30, **args)
    across = {}  # by operation: the lowest rapid that goes further than the 20 mm a pocket or cut-out is wide
    for s in gcode.parse(read(root, res))[3:]:
        if s.kind == "rapid" and math.hypot(s.end[0] - s.start[0], s.end[1] - s.start[1]) > 30:
            across[s.op] = min(across.get(s.op, math.inf), s.start[2], s.end[2])
    assert any(op.startswith("Pocket to Z7") for op in across) and "Profile of the cut-outs" in across
    assert across == {op: pytest.approx(30) for op in across}


@pytest.mark.parametrize("strategy", ["offset", "adaptive"])
def test_floors_under_an_overhang_are_left(run, doc, root, Part, App, strategy):
    """The tool never cuts through the overhang: only what is open from above is milled."""
    block, at = Part.makeBox(60, 40, 20), App.Vector

    def made(name, shape, **args):
        # one face per floor, also where only a part of it is covered
        res = milled(run, doc, shape.removeSplitter(), name, strategy=strategy, **args)
        assert res["simulation"]["gouges"]["area_mm2"] == 0, name
        return res, [o for o in ops(res) if "Pocket" in o], " ".join(res["warnings"])

    res, pockets, said = made("Window", block.cut(Part.makeBox(60, 16, 6, at(0, 12, 8))))
    assert not pockets and "at Z8: under an overhang, so not milled" in said and "flip" not in said
    slope = Part.Face(Part.makePolygon([at(0, 0, 10), at(0, 14, 10), at(0, 0, 16), at(0, 0, 10)]))
    _, pockets, said = made("Slope", block.cut(slope.extrude(at(60, 0, 0))))
    assert not pockets and "under an overhang" in said

    half = block.cut(Part.makeBox(60, 24, 6, at(0, 0, 8))).cut(Part.makeBox(60, 12, 12, at(0, 0, 8)))
    res, pockets, said = made("Half", half)
    assert len(pockets) == 1 and "about 720 of its 1440 mm2" in said
    assert res["simulation"]["left_on_part"]["area_mm2"] == 0
    tee = block.cut(Part.makeBox(60, 24, 6, at(0, 8, 6)))
    res, pockets, said = made("Tee", tee.cut(Part.makeBox(60, 14, 14, at(0, 13, 6))))
    assert len(pockets) == 1 and "about 840 of its 1440 mm2" in said
    assert res["simulation"]["left_on_part"]["area_mm2"] == 0
    _, pockets, said = made("Narrow", tee.cut(Part.makeBox(60, 6, 14, at(0, 17, 6))))
    assert not pockets and "too narrow for the 10 mm tool" in said


def test_a_pocket_from_below_under_an_overhang(run, doc, root, Part, App):
    """Turned over, the bottom's floors are looked at in the same way."""
    shape = Part.makeBox(60, 40, 20).cut(Part.makeBox(60, 24, 6, App.Vector(0, 0, 6))).cut(
        Part.makeBox(60, 12, 6, App.Vector(0, 0, 0))).removeSplitter()
    res = milled(run, doc, shape, "Below", flip="x")
    said = " ".join(res["warnings"])
    assert "of its 1440 mm2" in said and "cuts up to" not in said


def test_rigid_tapping_with_a_spot_drill(run, doc, root, Part, App):
    """Spot, drill and tap: blind, through and left-hand threads, one of them in a pocket."""
    obj = plate(doc, Part, App)  # 10 mm thick, a 5 mm deep pocket over X 10 to 40, Y 10 to 30
    run("hole", object="Plate", face=top_face(obj), positions=[[20, 45, 10], [35, 45, 10]], size="M6", kind="tapped",
        through_all=True)
    top = doc.Objects[-1]
    run("hole", object=top.Name, face=top_face(top), positions=[[60, 15, 10]], size="M4", kind="tapped", depth=9,
        thread_depth=4, left_hand=True)
    last = doc.Objects[-1]
    floor = next("Face%d" % (i + 1) for i, f in enumerate(last.Shape.Faces)
                 if abs(f.BoundBox.ZMin - 5) < 1e-6 and abs(f.BoundBox.ZMax - 5) < 1e-6)
    run("hole", object=last.Name, face=floor, positions=[[25, 20, 5]], size="M6", kind="tapped", through_all=True)
    part = doc.Objects[-1].Name
    args = dict(object=part, material="aluminium", tap=True, spot_drill_diameter=10)
    res = run("generate_toolpaths", post="haas", path="haas.nc", simulate=True, setup_sheet=True, **args)
    names = list(ops(res))
    assert names[:3] == ["Spot drill 4 holes, 3 chamfered", "Drill 1 hole, 3.3 mm", "Drill 3 holes, 5 mm"]
    taps = [n for n in names if n.startswith("Tap")]
    assert len(taps) == 2 and "Tap 3 holes, M6-6H" in taps
    assert max(i for i, n in enumerate(names) if n.startswith("Pocket")) < names.index(taps[0])
    assert names.index(taps[-1]) < min(i for i, n in enumerate(names) if n.startswith("Profile"))
    assert res["simulation"]["gouges"]["area_mm2"] == 0 and "rapids_into_stock" not in res["simulation"]
    assert ops(res)["Tap 3 holes, M6-6H"]["min_z"] == pytest.approx(-13)  # 10 mm and the lead's three threads
    assert ops(res)["Drill 3 holes, 5 mm"]["min_z"] < -14  # the drill's full diameter is out of the tap's way
    text = read(root, res)
    assert text.count("\nG84 ") == 3 and text.count("\nG74 ") == 1
    said = " ".join(res["warnings"])
    assert "rigid tapping option" in res["warnings"][0] and "below the part in 3 through holes" in res["warnings"][1]
    assert "stock's bottom" not in said and "tap them" not in said
    assert "overrides at 100 %" in res["at_the_machine"]
    tap = next(t for t in res["tools"] if t["tool"] == "M6-6H HSS tap")
    assert tap["feed_mm_min"] == tap["rpm"] * tap["pitch_mm"] and "M6-6H HSS tap" in (root / "haas-setup.md").read_text(
        encoding="utf-8")
    lcnc = run("generate_toolpaths", post="linuxcnc", path="l.ngc", **args)
    assert read(root, lcnc).count("G33.1 Z") == 4 and " M4\n" in read(root, lcnc)

    # a machine with the option is not asked about it again; one without is refused, and so is Grbl
    run("cnc_machine", name="VMC", controller="fanuc", rigid_tapping=True,
        tools=[{"number": 9, "kind": "tap", "diameter": 6, "pitch": 1.0}])
    own = run("generate_toolpaths", path="own.nc", **args)
    assert not any("rigid tapping needs" in w for w in own["warnings"]) and "T9 M6" in read(root, own)

    # the point of a tap: nobody said, saved with the tap, or given for all
    assert "the depth for M4-6H-LH, M6-6H is for a tap with a flat end" in said
    run("cnc_machine", name="VMC", tools=[{"number": 9, "kind": "tap", "diameter": 6, "pitch": 1.0, "point": 2.5}])
    own = run("generate_toolpaths", path="point.nc", **args)
    assert "the depth for M4-6H-LH is for" in " ".join(own["warnings"])
    assert ops(own)["Tap 3 holes, M6-6H"]["min_z"] == pytest.approx(-15.5)
    assert ops(own)["Drill 3 holes, 5 mm"]["min_z"] < -16.5
    own = run("generate_toolpaths", path="flat.nc", tap_point=0, **args)
    assert not any("flat end" in w for w in own["warnings"])
    assert ops(own)["Tap 3 holes, M6-6H"]["min_z"] == pytest.approx(-13)

    run("cnc_machine", name="VMC", rigid_tapping=False)
    for more, why in (({}, "without rigid tapping"), ({"machine": "none", "post": "grbl"}, "no rigid tapping on Grbl"),
                      ({"machine": "none", "post": "haas", "thread_mill_diameter": 2}, "not both")):
        bad = run.raw("generate_toolpaths", path="no.nc", **dict(args, **more))
        assert bad.is_error and why in bad.content[0].text


def test_passes_are_a_stepover_apart(run, doc, root, Part, App):
    """FreeCAD takes only whole percentages: with its own stepover, 1.0 left islands between a pocket's passes."""
    plate(doc, Part, App)
    res = run("generate_toolpaths", object="Plate", material="aluminium", tool_diameter=6, operations=["pocket"],
              simulate=True)
    rings = sorted({round(min(s.start[0], s.end[0]), 2) for s in gcode.parse(read(root, res))
                    if s.kind == "feed" and s.end[2] < -4.9 and abs(s.end[1] - s.start[1]) > 1 and s.start[0] < 30})
    assert len(rings) > 2 and all(b - a <= 0.4 * 6 + 0.01 for a, b in zip(rings, rings[1:]))
    # only the tool's radius in the pocket's four corners is left
    assert res["simulation"]["left_on_part"]["area_mm2"] < 1.2 * 4 * (1 - math.pi / 4) * 3 ** 2


@pytest.mark.parametrize("tool_d", [3, 4.2, 6])
def test_round_steps(run, doc, root, Part, App, tool_d):
    """A step with a round wall: FreeCAD 26.3 fails on some outlines with small arcs, and made no toolpath."""
    shape = Part.makeBox(60, 40, 10).cut(Part.makeCylinder(7, 5, App.Vector(5, 5, 5)))
    res = run("generate_toolpaths", object=made(doc, "Round", shape), material="aluminium", tool_diameter=tool_d,
              operations=["pocket"], simulate=True)
    assert res["simulation"]["gouges"]["area_mm2"] == 0 and res["simulation"]["left_on_part"]["area_mm2"] < 1


def many(Part, App):
    """A plate with work for more than one end mill: a pocket (30 x 20), a walled slot 4 mm wide, a slot 4.5 mm wide
    that is open at the back, a cut-out, a round opening 5 mm across, and a notch 5 mm wide in the outline."""
    def box(x, y, z, *at):
        return Part.makeBox(x, y, z, App.Vector(*at))

    shape = Part.makeBox(90, 60, 10)
    for hollow in (box(30, 20, 5, 10, 10, 5), box(25, 4, 4, 50, 15, 6), box(4.5, 15, 3, 70, 45, 7),
                   box(20, 15, 10, 10, 38, 0), Part.makeCylinder(2.5, 10, App.Vector(45, 45, 0)), box(8, 5, 10, 82, 25, 0)):
        shape = shape.cut(hollow)
    return shape


def made(doc, name, shape):
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    doc.recompute()
    return name


def test_smaller_tools_mill_what_the_first_leaves(run, doc, root, Part, App):
    name = made(doc, "Many", many(Part, App))
    args = dict(object=name, material="aluminium", tool_diameter=6, post="linuxcnc", simulate=True)
    alone = run("generate_toolpaths", path="alone.ngc", **args)
    assert sum("made no toolpath" in w for w in alone["warnings"]) == 2  # the slots
    res = run("generate_toolpaths", path="both.ngc", smaller_tools=[3], **args)
    names = [o["operation"] for o in res["operations"]]
    rest = [n for n in names if n.startswith("Rest milling")]
    assert len(rest) == 5 and all(n.endswith(", 3 mm tool") for n in rest)
    assert [n.split(" on ")[0] for n in rest[:3]] == ["Rest milling to Z7", "Rest milling to Z6", "Rest milling to Z5"]
    assert rest[3:] == ["Rest milling of the cut-outs, 3 mm tool", "Rest milling of the outline, 3 mm tool"]
    # the first tool clears, the smaller one follows, and the first comes back to cut the part out
    text = read(root, res)
    assert [l.split()[0] for l in text.splitlines() if l.endswith(" M6")] == ["T1", "T2", "T1"]
    assert names[0].startswith("Pocket") and names[-1].startswith("Profile of the outline")
    before, after = (r["simulation"] for r in (alone, res))
    assert after["gouges"]["area_mm2"] == 0 and "rapids_into_stock" not in after
    # left: the 3 mm tool's radius in the pocket's and the slots' corners
    assert before["left_on_part"]["area_mm2"] > 140 and after["left_on_part"]["area_mm2"] < 12
    assert not any("too big" in w or "too small" in w or "does not fit" in w for w in res["warnings"])
    assert any("leaves a radius of 1.5 mm" in w for w in res["warnings"])  # the corners' check is the smallest tool's
    assert [t["tool"] for t in res["tools"]] == ["6 mm 2-flute carbide end mill", "3 mm 2-flute carbide end mill"]
    # the openings are cut all the way through: the small one whole, the notch to its end
    cuts = [s for s in gcode.parse(text) if s.tool == 2 and s.kind == "feed" and s.end[2] < -10.1]
    x0, y0 = 8, 8  # the margin
    assert any(math.hypot(s.end[0] - x0 - 45, s.end[1] - y0 - 45) < 1.1 for s in cuts)
    assert min(s.end[0] - x0 for s in cuts if 25 < s.end[1] - y0 < 30 and s.end[0] - x0 > 70) == pytest.approx(83.5, abs=0.02)


def test_three_mills_and_a_face_mill(run, doc, root, Part, App):
    name = made(doc, "Many", many(Part, App))
    args = dict(object=name, material="aluminium", tool_diameter=10, smaller_tools=[2, 4.2], stock_top=3, simulate=True)
    run("cnc_machine", name="Mill", controller="haas", tools=[
        {"number": 7, "kind": "face mill", "diameter": 50}, {"number": 3, "kind": "end mill", "diameter": 10}])
    res = run("generate_toolpaths", face_tool_diameter=50, setup_sheet=True, **args)
    assert {t["tool"]: t["number"] for t in res["tools"]} == {
        "10 mm 2-flute carbide end mill": 3, "4.2 mm 2-flute carbide end mill": 1, "2 mm 2-flute carbide end mill": 2,
        "50 mm 4-flute carbide face mill": 7}
    sim = res["simulation"]
    assert sim["gouges"]["area_mm2"] == 0 and "rapids_into_stock" not in sim and sim["left_on_part"]["area_mm2"] < 6
    assert "on_top" not in sim["left_on_part"]
    # the order of the sizes does not matter: the larger of the two comes first
    tools = [n.rsplit(", ", 1)[1] for n in ops(res) if n.startswith("Rest")]
    assert tools == sorted(tools, key=lambda t: -float(t.split()[0])) and len(set(tools)) == 2
    # the face mill goes down and turns beside the stock (114 x 84), and takes 3 mm in two passes
    face = [s for s in gcode.parse(read(root, res)) if s.tool == 7]
    downs = [s for s in face if s.kind == "feed" and s.end[2] < s.start[2] - 1e-6]
    assert len(downs) == 2 and all(s.end[0] < -25 or s.end[0] > 114 + 25 for s in downs)
    assert ops(res)["Facing to Z10"]["min_z"] == pytest.approx(-3)
    said = " ".join(res["warnings"])
    assert "52 mm past the stock" in said and "leaves the stock" not in said


def test_smaller_tools_on_a_round_part(run, doc, root, Part, App):
    """OpenCascade 7.8 (FreeCAD 1.0) crashed, and FreeCAD with it, when the outline of a disc with a notch was moved."""
    shape = Part.makeCylinder(38, 12, App.Vector(45, 30, 0))
    for hollow in (Part.makeBox(17, 4, 14, App.Vector(-1, 20, -1)), Part.makeBox(18, 14, 9, App.Vector(30, 20, 4))):
        shape = shape.cut(hollow)
    args = dict(object=made(doc, "Round", shape), material="aluminium", tool_diameter=8, simulate=True)
    one = run("generate_toolpaths", path="one.nc", **args)["simulation"]
    res = run("generate_toolpaths", path="two.nc", smaller_tools=[3], **args)
    assert any(o["operation"] == "Rest milling of the outline, 3 mm tool" for o in res["operations"])
    assert res["simulation"]["gouges"]["area_mm2"] == 0 and "rapids_into_stock" not in res["simulation"]
    assert res["simulation"]["left_on_part"]["area_mm2"] < 2 < one["left_on_part"]["area_mm2"]


def test_smaller_tools_with_nothing_to_do(run, doc, root, Part, App):
    name = made(doc, "Disc", Part.makeCylinder(20, 8))
    res = run("generate_toolpaths", object=name, material="brass", smaller_tools=[3], face_tool_diameter=40, path="d.nc")
    said = " ".join(res["warnings"])
    assert "nothing for the 3 mm end mill to do" in said and "nothing to face" in said
    assert len(res["tools"]) == 1 and [n.split(",")[0] for n in ops(res)] == ["Profile of the outline"]
    for sizes in ([6], [8], [3, 3]):
        bad = run.raw("generate_toolpaths", object=name, material="brass", smaller_tools=sizes, path="e.nc")
        assert bad.is_error and "smaller than the 6 mm one" in bad.content[0].text


def test_smaller_tools_in_both_setups(run, doc, root, Part, App):
    """A narrow slot from below, and one on top under an overhang that only the smaller tool fits."""
    shape = Part.makeBox(60, 40, 12).cut(Part.makeBox(30, 4, 4, App.Vector(15, 18, 0)))
    shape = shape.cut(Part.makeBox(40, 10, 4, App.Vector(10, 5, 5))).cut(Part.makeBox(40, 4.5, 3, App.Vector(10, 5, 9)))
    name = made(doc, "Both", shape)
    res = run("generate_toolpaths", object=name, material="aluminium", smaller_tools=[3], flip="y", simulate=True)
    by = {(o["setup"], o["operation"].split(" on ")[0].split(",")[0]) for o in res["operations"]}
    assert ("top", "Rest milling to Z5") in by and ("bottom", "Rest milling to Z8") in by
    assert all(s["simulation"]["gouges"]["area_mm2"] == 0 and "rapids_into_stock" not in s["simulation"]
               for s in res["setups"])
