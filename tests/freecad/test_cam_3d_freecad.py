"""3D surfaces and setups on the part's sides (``generate_toolpaths``) on real FreeCAD parts. The programs are read back and
held against what the part's shape says, worked out here by hand: how near the ball comes to a dome of a known radius, how
high the ridges are that it leaves, and where a pocket in a side is once the part lies on its other side."""

import math
import os

import pytest

from openfillet.cam import gcode
from openfillet.tools import cam_surface, cam_tools

try:
    from Path.Op import PocketShape

    HAVE_CAM = PocketShape is not None
except ImportError:  # a FreeCAD built without the CAM workbench
    HAVE_CAM = False

pytestmark = pytest.mark.skipif(not HAVE_CAM, reason="FreeCAD has no CAM workbench")

CLEAN = {"area_mm2": 0.0, "deepest_mm": 0.0, "at": None}
MARGIN = 8.0


@pytest.fixture
def Part():
    import Part

    return Part


@pytest.fixture
def root(run, tmp_path):
    run.ctx.file_root = str(tmp_path)
    return tmp_path


def put(doc, name, shape):
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    doc.recompute()
    return obj


def box(Part, App, x, y, z, *at):
    return Part.makeBox(x, y, z, App.Vector(*(at or (0, 0, 0))))


def dome(Part, App):
    """A 24 x 24 x 4 mm plate with a cap of a 15 mm sphere on it, 5 mm high: its slope is 48 degrees at most."""
    ball = Part.makeSphere(15, App.Vector(12, 12, -6))
    return box(Part, App, 24, 24, 4).fuse(ball.common(box(Part, App, 24, 24, 10, 0, 0, 2))).removeSplitter()


def ramp(Part, App):
    """A 30 x 20 x 12 mm block, its top sloping from Z12 at X5 to Z4 at X30."""
    profile = [App.Vector(*p) for p in ((0, 0, 0), (30, 0, 0), (30, 0, 4), (5, 0, 12), (0, 0, 12), (0, 0, 0))]
    return Part.Face(Part.makePolygon(profile)).extrude(App.Vector(0, 20, 0))


def tray(Part, App, fillet=3.0):
    """A 30 x 24 x 12 mm block with a pocket 20 x 14 x 7 deep, its corners round and its floor filleted."""
    shape = box(Part, App, 30, 24, 12).cut(box(Part, App, 20, 14, 7, 5, 5, 5))
    shape = shape.makeFillet(4, [e for e in shape.Edges if 6.9 < e.BoundBox.ZLength < 7.1])
    return shape.makeFillet(fillet, [e for e in shape.Edges if abs(e.BoundBox.ZMax - 5) < 1e-6])


def segments(root, file, op=""):
    with open(str(root / file), encoding="utf-8") as fh:
        return [s for s in gcode.parse(fh.read()) if s.op.startswith(op)]


def feeds(segs, step=0.2):
    """The cutting moves of these segments as points."""
    out = []
    for s in segs:
        if s.kind != "feed":
            continue
        points = [s.start] + list(s.points or []) + [s.end]
        for p, q in zip(points, points[1:]):
            n = max(1, int(math.dist(p, q) / step))
            out += [tuple(p[i] + (q[i] - p[i]) * k / n for i in range(3)) for k in range(1, n + 1)]
    return out


def texts(res):
    return " | ".join(res["warnings"])


def test_a_dome_is_roughed_and_then_finished_to_its_scallop_height(run, doc, root, Part, App):
    put(doc, "Dome", dome(Part, App))
    res = run("generate_toolpaths", object="Dome", material="aluminium", tool_diameter=6, finish_tool_diameter=6,
              scallop_height=0.03, margin=MARGIN)
    names = [o["operation"] for o in res["operations"]]
    assert [n.split(" of ")[0] for n in names if n.startswith("Surface")] == ["Surface roughing", "Surface finishing"]
    assert names[-1].startswith("Profile of the outline")  # the part is cut free last
    assert any("ball" in t["tool"] for t in res["tools"])
    assert res["simulation"]["gouges"] == CLEAN and not res["simulation"].get("rapids_into_stock")
    about = res["surfaces"]
    assert about["scallop_mm"] == 0.03 and about["check"]["deepest_mm"] <= cam_surface.ALLOWED
    assert about["check"]["positions"] > 50 and about["check"]["moves_positions"] > 1000

    # the sphere's centre in the program: 15 mm of it under the part's top, which is at Z9
    center = (MARGIN + 12.0, MARGIN + 12.0, -15.0)
    finishing = [(x, y, z + 3.0) for x, y, z in feeds(segments(root, res["file"], "Surface finishing"))]  # the ball's centre
    nearest = min(math.dist(p, center) for p in finishing)
    assert nearest >= 15 + 3 - 0.02  # never into the dome
    # and the ridges: how far spots on the dome are from the nearest pass
    ridges = []
    for i in range(40):
        for turn in range(5):
            slope, a = math.radians(1 + 44 * i / 39.0), 2 * math.pi * turn / 5 + 0.3
            spot = (center[0] + 15 * math.sin(slope) * math.cos(a), center[1] + 15 * math.sin(slope) * math.sin(a),
                    center[2] + 15 * math.cos(slope))
            if spot[2] > -4.0:  # above the corner at its foot
                ridges.append(min(math.dist(p, spot) for p in finishing) - 3.0)
    assert len(ridges) > 100 and max(ridges) < 0.045 and sum(ridges) / len(ridges) < 0.03
    # roughing leaves its stock: nowhere nearer than that, with a flat mill held against the sphere
    for x, y, z in feeds(segments(root, res["file"], "Surface roughing"), 0.5):
        out = max(0.0, math.hypot(x - center[0], y - center[1]) - 3.0)
        if z > -5 + 0.01:
            assert math.hypot(out, z - center[2]) >= 15 + 0.2
    assert res["time_s"] == pytest.approx(sum(o["time_s"] for o in res["operations"]), rel=0.2)


def test_a_slope_with_a_bull_nose_mill_and_a_stepover(run, doc, root, Part, App):
    put(doc, "Ramp", ramp(Part, App))
    res = run("generate_toolpaths", object="Ramp", material="aluminium", tool_diameter=6, finish_tool_diameter=6,
              finish_corner_radius=1, finish_stepover=0.5, operations=["surface"], margin=MARGIN)
    assert res["surfaces"]["stepover_mm"] == 0.5 and "bull" in res["surfaces"]["finish_tool"]
    assert res["simulation"]["gouges"] == CLEAN and res["surfaces"]["check"]["deepest_mm"] <= cam_surface.ALLOWED
    # the slope falls 8 in 25: where a torus of 2 + 1 mm touches it, by hand
    fall = math.atan2(8.0, 25.0)
    on = [p for p in feeds(segments(root, res["file"], "Surface finishing")) if MARGIN + 9 < p[0] < MARGIN + 26
          and MARGIN < p[1] < MARGIN + 20]
    assert len(on) > 500
    for x, y, z in on:
        surface = -(x - MARGIN - 5) * math.tan(fall)
        tip = surface + 2.0 * math.tan(fall) + 1.0 / math.cos(fall) - 1.0
        assert z == pytest.approx(tip, abs=0.02)


def test_a_filleted_floor_and_a_mill_too_large_for_it(run, doc, root, Part, App):
    put(doc, "Tray", tray(Part, App))
    res = run("generate_toolpaths", object="Tray", material="aluminium", tool_diameter=6, finish_tool_diameter=5)
    names = [o["operation"] for o in res["operations"]]
    assert any(n.startswith("Pocket to Z5") for n in names) and names.index(next(
        n for n in names if n.startswith("Pocket"))) < names.index(next(n for n in names if n.startswith("Surface finishing")))
    assert res["simulation"]["gouges"] == CLEAN and "leaves material" not in texts(res)
    put(doc, "Tight", tray(Part, App, 1.5))
    res = run("generate_toolpaths", object="Tight", material="aluminium", tool_diameter=6, finish_tool_diameter=6,
              operations=["pocket", "surface"])
    assert res["simulation"]["gouges"] == CLEAN
    assert "leaves material" in texts(res) and "inside radius of 1.5 mm" in texts(res)


def test_slopes_without_a_finishing_mill_are_pointed_out(run, doc, root, Part, App):
    put(doc, "Ramp", ramp(Part, App))
    res = run("generate_toolpaths", object="Ramp", material="aluminium", tool_diameter=6)
    assert "surfaces" not in res and "not milled. Give finish_tool_diameter" in texts(res)


def test_a_path_that_cuts_into_the_part_is_refused(run, doc, root, Part, App, monkeypatch):
    put(doc, "Ramp", ramp(Part, App))
    call = dict(object="Ramp", material="aluminium", tool_diameter=6, finish_tool_diameter=6, operations=["surface"])
    right = cam_surface.surfacing.finish

    def low(*args, **kwargs):
        paths, info = right(*args, **kwargs)
        return [[(x, y, z - 0.1) for x, y, z in path] for path in paths], info

    monkeypatch.setattr(cam_surface.surfacing, "finish", low)
    res = run.raw("generate_toolpaths", **call)
    assert res.is_error and "no program written: the 3D toolpath cuts up to 0." in res.text
    assert not os.listdir(str(root))
    monkeypatch.setattr(cam_surface.surfacing, "finish", right)

    # a check that fails is not a check that passes
    def broken(*args):
        raise RuntimeError("BRep error")

    monkeypatch.setattr(cam_surface, "verify", broken)
    res = run("generate_toolpaths", **call)
    assert "could NOT be checked" in res["warnings"][0] and "BRep error" in res["warnings"][0]
    assert res["surfaces"]["check"] == {"failed": "BRep error"}


def test_surfaces_under_an_overhang_are_left(run, doc, root, Part, App):
    # a ramp in a slot that runs through the block from front to back, below a roof over half of it
    shape = ramp(Part, App).fuse(box(Part, App, 15, 20, 2, 15, 0, 14)).fuse(box(Part, App, 2, 20, 16, 30, 0, 0)).removeSplitter()
    put(doc, "Roofed", shape)
    res = run("generate_toolpaths", object="Roofed", material="aluminium", tool_diameter=4, finish_tool_diameter=4,
              operations=["surface"])
    assert "partly under an overhang; only what is open from above is milled" in texts(res)
    assert res["simulation"]["gouges"] == CLEAN


def block(Part, App):
    """40 x 30 x 20 mm with a pocket in each side, each of another size, place and depth, and closed above."""
    shape = box(Part, App, 40, 30, 20)
    for cut in (box(Part, App, 16, 5, 8, 8, 0, 6), box(Part, App, 12, 6, 9, 20, 24, 4),
                box(Part, App, 4, 10, 8, 0, 9, 7), box(Part, App, 7, 12, 10, 33, 8, 5)):
        shape = shape.cut(cut)
    return shape


# side: the pocket's X, Y and depth in the program with zero on the part's front left corner as it stands
POCKETS = {"front": ((8, 24), (6, 14), -5), "back": ((20, 32), (20 - 13, 20 - 4), -6),
           "left": ((7, 15), (9, 19), -4), "right": ((20 - 15, 20 - 5), (8, 20), -7)}


@pytest.mark.parametrize("zero", ["corner", "center"])
def test_a_pocket_in_every_side(run, doc, root, Part, App, zero):
    put(doc, "Block", block(Part, App))
    res = run("generate_toolpaths", object="Block", material="aluminium", tool_diameter=4, zero=zero,
              sides=["right", "front", "left", "back"], setup_sheet=True)
    assert res["files"] == ["Block-%s.nc" % s for s in ("top", "front", "back", "left", "right")]
    size = {"front": (40, 20, 30), "back": (40, 20, 30), "left": (20, 30, 40), "right": (20, 30, 40)}
    for setup in res["setups"][1:]:
        side = setup["setup"]
        assert setup["simulation"]["gouges"] == CLEAN  # always simulated
        assert "vise" in setup["clamping"] and "Stand it on its" in setup["zero"]
        assert "%d wide in X, %d deep in Y and %d mm high" % size[side] in setup["zero"]
        (x0, x1), (y0, y1), depth = POCKETS[side]
        if zero == "center":
            x0, x1, y0, y1 = (v - size[side][k // 2] / 2.0 for k, v in enumerate((x0, x1, y0, y1)))
        segs = segments(root, setup["file"], "Pocket")
        cut = [p for p in feeds(segs) if p[2] < 0]
        assert min(p[0] for p in cut) == pytest.approx(x0 + 2, abs=0.02)
        assert max(p[0] for p in cut) == pytest.approx(x1 - 2, abs=0.02)
        assert min(p[1] for p in cut) == pytest.approx(y0 + 2, abs=0.02)
        assert max(p[1] for p in cut) == pytest.approx(y1 - 2, abs=0.02)
        assert min(p[2] for p in cut) == pytest.approx(depth, abs=0.01)
        # from the part's surface down in passes: none deeper than the others
        levels = sorted({round(s.end[2], 2) for s in segs if s.kind == "feed"}, reverse=True)
        assert max(a - b for a, b in zip([0.0] + levels, levels)) <= 1.01 and len(levels) >= 4
    assert "overhang" not in texts(res)
    with open(str(root / res["setup_sheet"]), encoding="utf-8") as fh:
        sheet = fh.read()
    assert sheet.count("Clamping") >= 4
    with open(str(root / "Block-right.nc"), encoding="utf-8") as fh:
        head = fh.read()
    assert "right setup" in head and "on its left side" in head


def test_what_no_chosen_side_reaches_is_still_pointed_out(run, doc, root, Part, App):
    put(doc, "Block", block(Part, App))
    res = run("generate_toolpaths", object="Block", material="aluminium", tool_diameter=4, sides=["front"])
    assert "under an overhang, so not milled; this needs another setup from the side" in texts(res)


def test_holes_and_slopes_in_a_side(run, doc, root, Part, App):
    # a 30 mm cube whose right side slopes at the top: from the top it is open too, so the top setup mills it
    obj = put(doc, "Cube", box(Part, App, 30, 30, 30))
    face = next("Face%d" % n for n, f in enumerate(obj.Shape.Faces, 1) if abs(f.BoundBox.YMax) < 1e-6)
    run("hole", object="Cube", face=face, positions=[[10, 0, 12]], size="M6", kind="tapped", depth=10)
    part = doc.Objects[-1]
    res = run("generate_toolpaths", object=part.Name, material="aluminium", tool_diameter=6)
    assert "add front to sides" in texts(res)
    res = run("generate_toolpaths", object=part.Name, material="aluminium", tool_diameter=6, sides=["front"], overwrite=True)
    assert "add front to sides" not in texts(res)
    front = res["setups"][1]
    drilled = [s for s in segments(root, front["file"], "Drill") if s.kind == "feed"]
    assert {(round(s.end[0], 3), round(s.end[1], 3)) for s in drilled} == {(10.0, 12.0)}
    assert min(s.end[2] for s in drilled) <= -10 and front["simulation"]["gouges"] == CLEAN


def test_a_dome_in_a_side_pocket_with_a_ball(run, doc, root, Part, App):
    # a hollow in the front with a filleted floor: no tool from above reaches it
    shape = tray(Part, App)
    shape.rotate(App.Vector(0, 0, 0), App.Vector(1, 0, 0), 90)  # its mouth to the front, and 24 mm high
    shape = Part.makeCompound([shape]).Solids[0]
    put(doc, "Side", shape)
    res = run("generate_toolpaths", object="Side", material="aluminium", tool_diameter=6, finish_tool_diameter=5,
              sides=["front"])
    front = res["setups"][1]
    assert front["simulation"]["gouges"] == CLEAN and front["surfaces"]["check"]["deepest_mm"] <= cam_surface.ALLOWED
    assert any(n.startswith("Surface finishing") for n in front["operations"])
    assert "overhang" not in texts(res) and "surfaces" not in res["setups"][0]


def test_bottom_and_side_setups_together(run, doc, root, Part, App):
    shape = block(Part, App).cut(box(Part, App, 10, 10, 3, 14, 10, 0))  # and a pocket from below
    put(doc, "All", shape)
    res = run("generate_toolpaths", object="All", material="aluminium", tool_diameter=4, flip="x", sides=["left"])
    assert [s["setup"] for s in res["setups"]] == ["top", "bottom", "left"] or [
        s["setup"] for s in res["setups"]] == ["bottom", "left"]
    assert res["time_s"] == pytest.approx(sum(s["time_s"] for s in res["setups"]), abs=0.3)


def test_a_side_program_that_cuts_into_the_part_is_refused(run, doc, root, Part, App, monkeypatch):
    put(doc, "Block", block(Part, App))
    right = cam_tools._set_depths
    monkeypatch.setattr(cam_tools, "_set_depths", lambda op, start, final, step=None: right(op, start, final - 1.0, step))
    res = run.raw("generate_toolpaths", object="Block", material="aluminium", tool_diameter=4, sides=["front"])
    assert res.is_error and "in the front setup the tool would cut up to 1 mm into the part" in res.text
    assert not os.listdir(str(root))


def test_a_round_part_has_no_sides_for_a_vise(run, doc, root, Part, App):
    disc = Part.makeCylinder(25, 20).cut(box(Part, App, 10, 30, 8, -5, -35, 6))
    put(doc, "Disc", disc)
    res = run("generate_toolpaths", object="Disc", material="aluminium", tool_diameter=5, sides=["front"])
    assert "no two flat parallel sides" not in texts(res)  # its top and its bottom are
    assert "front setup: the part rests on no flat face" in texts(res)


def test_surfaces_with_an_air_cut_in_inches(run, doc, root, Part, App):
    put(doc, "Ramp", ramp(Part, App))
    res = run("generate_toolpaths", object="Ramp", material="aluminium", tool_diameter=6, finish_tool_diameter=6,
              operations=["surface"], air_cut=20, units="inch", zero="center", post="linuxcnc")
    assert res["surfaces"]["check"]["deepest_mm"] <= cam_surface.ALLOWED and res["simulation"]["gouges"] == CLEAN
    assert "AIR CUT" in texts(res)
    assert min(s.end[2] for s in segments(root, res["file"]) if s.kind == "feed") > 0


def test_the_saved_mill_of_that_corner(run, doc, root, Part, App):
    from openfillet.cam import machine

    table = [{"number": 1, "kind": "end mill", "diameter": 6}, {"number": 4, "kind": "bull nose mill", "diameter": 6,
                                                               "corner_radius": 1.0}]
    numbers = machine.ToolNumbers(table)
    assert numbers.take("bull nose mill", 6.0, corner=1.0) == 4
    put(doc, "Ramp", ramp(Part, App))
    res = run.raw("generate_toolpaths", object="Ramp", material="aluminium", finish_tool_diameter=4, finish_corner_radius=3)
    assert res.is_error and "finish_corner_radius" in res.text
    res = run.raw("generate_toolpaths", object="Ramp", material="aluminium", sides=["under"])
    assert res.is_error and "side" in res.text


def test_where_a_mill_comes_to_rest_agrees_with_opencamlib(doc, Part, App):
    """A second opinion, where that package is installed: FreeCAD's own 3D operations use it."""
    ocl = pytest.importorskip("opencamlib")
    from openfillet.cam.dropcutter import Cutter, DropCutter

    mesh = cam_surface.mesh_of(tray(Part, App), 0.05)
    surface = ocl.STLSurf()
    for a, b, c in mesh.triangles:
        surface.addTriangle(ocl.Triangle(*[ocl.Point(*mesh.points[i]) for i in (a, b, c)]))
    for mine, its in ((Cutter(5.0), ocl.CylCutter(5.0, 50)), (Cutter(5.0, 1.0), ocl.BullCutter(5.0, 1.0, 50)),
                      (Cutter(5.0, 2.5), ocl.BallCutter(5.0, 50))):
        drop, other = DropCutter(mesh, mine), ocl.BatchDropCutter()
        other.setSTL(surface)
        other.setCutter(its)
        spots = [(0.37 + 0.97 * i, 0.41 + 0.93 * j) for i in range(30) for j in range(24)]
        for x, y in spots:
            other.appendPoint(ocl.CLPoint(x, y, -100.0))
        other.run()
        for p in other.getCLPoints():
            assert drop.height(p.x, p.y)[0] == pytest.approx(p.z, abs=1e-5)
