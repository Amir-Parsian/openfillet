"""Lathe programs for real FreeCAD solids (``generate_lathe_program``): the profile read from the part, the threads
recorded on it, second setups, and what is refused. The cuts themselves are tested in tests/test_lathe.py."""

import math
import os

import pytest

from openfillet.cam import lathe
from openfillet.tools import lathe_tools


@pytest.fixture
def Part():
    import Part

    return Part


@pytest.fixture
def root(run, tmp_path):
    run.ctx.file_root = str(tmp_path)
    return tmp_path


def revolve(doc, Part, App, points, axis="z", name="Shaft", arcs=()):
    """A solid from its (r, z) profile turned about an axis of the model; ``arcs`` are {index: middle point} of the
    edges that are arcs."""
    V = App.Vector
    pts = [V(r, 0, z) for r, z in points]
    edges = []
    for i, p in enumerate(pts):
        q = pts[(i + 1) % len(pts)]
        mid = dict(arcs).get(i)
        edges.append(Part.Arc(p, V(mid[0], 0, mid[1]), q).toShape() if mid else Part.makeLine(p, q))
    solid = Part.Face(Part.Wire(edges)).revolve(V(0, 0, 0), V(0, 0, 1), 360)
    if axis == "x":
        solid.rotate(V(0, 0, 0), V(0, 1, 0), 90)
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = solid
    doc.recompute()
    return obj


def refused(run, why, tool="generate_lathe_program", **args):
    res = run.raw(tool, **args)
    assert res.is_error and why in res.text, res.text


STEPPED = [(0, 0), (11, 0), (12, -1), (12, -30), (17.5, -30), (17.5, -55), (0, -55)]


def text(root, res, i=0):
    return (root / res["setups"][i]["file"]).read_text(encoding="utf-8")


def ops(res, i=0):
    return [o["operation"] for o in res["setups"][i]["operations"]]


def test_a_shaft_from_bar(run, doc, root, Part, App):
    obj = revolve(doc, Part, App, STEPPED, axis="x")
    res = run("generate_lathe_program", object=obj.Name, material="steel", post="fanuc", preview=True, setup_sheet=True)
    assert res["warnings"] == [] and res["checked"].startswith("the program was read back")
    assert res["back"] == "part_off" and res["stock"]["diameter_mm"] == 38
    assert ops(res) == ["Face", "Rough the outside", "Finish the outside", "Part off at Z-55"]
    assert res["setups"][0]["front"] == "the end that faces +X, at X 0"
    program = text(root, res)
    assert "G71 P10 Q20" in program and "G70 P10 Q20" in program and "G1 X24. Z-1." in program
    assert (root / res["setups"][0]["preview"]).read_text(encoding="utf-8").startswith("<svg")
    sheet = (root / res["setup_sheet"]).read_text(encoding="utf-8")
    assert "T2 R0.4, tip direction 3" in sheet and "Part off at Z-55" in sheet
    refused(run, "already exists", object=obj.Name, material="steel", post="fanuc")


def test_profile_of_arcs_bore_and_either_end(run, doc, root, Part, App):
    k = math.sqrt(0.5)
    pts = [(8, 0), (15, 0), (15, -20), (19, -24), (22, -24), (22, -40), (8, -40)]
    obj = revolve(doc, Part, App, pts, arcs={2: (19 - 4 * k, -20 - 4 * k)}.items(), name="Flange")
    part, place, found = lathe_tools.read_profile(run.ctx, obj)
    assert part.through and part.length == pytest.approx(40) and found["not_turned"] == pytest.approx(0, abs=1)
    arc = [e for e in part.outer.elems if e.centre]
    assert len(arc) == 1 and arc[0].cw and arc[0].centre == pytest.approx((-20, 19), abs=1e-6)
    assert [(e.z, e.u) for e in part.bore.elems] == [(pytest.approx(-40), pytest.approx(8))]
    res = run("generate_lathe_program", object=obj.Name, material="aluminium", post="haas")
    assert res["warnings"] == [] and "G2 X38. Z-24. R4." in text(root, res)
    other = run("generate_lathe_program", object=obj.Name, material="aluminium", post="haas", other_end=True, path="b.nc")
    assert "faces -Z" in other["setups"][0]["front"] and other["back"] == "second_setup"
    assert len(other["setups"]) == 2 and "faces +Z" in other["setups"][1]["front"]


def test_keyway_and_cross_hole_are_left_for_the_mill(run, doc, root, Part, App):
    obj = revolve(doc, Part, App, STEPPED)
    cut = obj.Shape.cut(Part.makeBox(20, 6, 20, App.Vector(8, -3, -25)))
    cut = cut.cut(Part.makeCylinder(3, 60, App.Vector(-30, 0, -45), App.Vector(1, 0, 0)))
    obj.Shape = cut
    part, _, found = lathe_tools.read_profile(run.ctx, obj)
    assert [round(e.u, 3) for e in part.outer.elems] == [12, 12, 17.5, 17.5]
    assert found["not_turned"] > 1000
    res = run("generate_lathe_program", object=obj.Name, material="steel", post="fanuc")
    assert len(res["warnings"]) == 1 and res["warnings"][0].startswith("2 features the lathe does not make")


def test_thread_recorded_on_the_part_and_asked_for(run, doc, root, Part, App):
    pts = [(0, 0), (10.5, 0), (12, -1.5), (12, -25), (9.5, -25), (9.5, -30), (16, -30), (16, -45), (0, -45)]
    obj = revolve(doc, Part, App, pts, name="Bolt")
    face = next("Face%d" % (i + 1) for i, f in enumerate(obj.Shape.Faces)
                if f.Surface.__class__.__name__ == "Cylinder" and abs(f.Surface.Radius - 12) < 1e-6)
    run("thread", object=obj.Name, face=face, size="M24x2")
    res = run("generate_lathe_program", object=obj.Name, material="steel", post="fanuc")
    assert res["threads"] == ["M24x2"] and "Thread M24x2" in ops(res)
    assert "G76 X21.546 Z-27.5 P1227 " in text(root, res)
    assert not [w for w in res["warnings"] if w.startswith("check of")]
    plain = revolve(doc, Part, App, pts, name="Imported")
    res = run("generate_lathe_program", object=plain.Name, material="steel", post="linuxcnc", threads=[{"size": "M24x2"}])
    assert "G33 Z-27.5 K2" in text(root, res)
    for size, why in (("M30", "no cylinder takes the thread M30"), ("R1/2", "a taper thread"), ("M30x9", "as M30x1.5")):
        refused(run, why, object=plain.Name, material="steel", post="haas", threads=[{"size": size}])
    res = run("generate_lathe_program", object=plain.Name, material="steel", post="haas", threads=[
        {"size": "M32x1.5", "length": 8}], path="c.nc", back="second_setup")
    assert any(o.startswith("Thread M32x1.5") for i in (0, 1) for o in ops(res, i))


def test_blind_bores_from_both_ends(run, doc, root, Part, App):
    pts = [(12, 0), (20, 0), (20, -60), (11, -60), (11, -45), (0, -45), (0, -25), (12, -25)]
    obj = revolve(doc, Part, App, pts, name="Coupling")
    part, _, _ = lathe_tools.read_profile(run.ctx, obj)
    assert not part.through and part.bore.start == pytest.approx((0, 12)) and part.back_bore.start == pytest.approx((0, 11))
    assert part.back_bore.elems[0].z == pytest.approx(-15)
    res = run("generate_lathe_program", object=obj.Name, material="steel", post="fanuc", stock_diameter=45)
    assert res["back"] == "second_setup"
    assert [[o for o in ops(res, i) if "bore" in o] for i in (0, 1)] == [["Rough the bore", "Finish the bore"]] * 2
    assert not [w for w in res["warnings"] if w.startswith("check of")], res["warnings"]


def test_what_is_refused(run, doc, root, Part, App):
    box = doc.addObject("Part::Feature", "Block")
    box.Shape = Part.makeBox(40, 30, 20).cut(Part.makeCylinder(5, 20, App.Vector(20, 15, 0)))
    hollow = doc.addObject("Part::Feature", "Hollow")
    hollow.Shape = Part.makeCylinder(20, 50).cut(Part.makeCylinder(10, 30, App.Vector(0, 0, 10)))
    lobed = doc.addObject("Part::Feature", "Lobed")
    lobed.Shape = Part.makeCylinder(20, 50).fuse(Part.makeBox(4, 4, 10, App.Vector(18, 5, 0)))
    for obj, why in ((box, "not a turned part"), (hollow, "closed cavity")):
        refused(run, why, object=obj.Name, material="steel", post="fanuc")
    # a lug on a round part is inside the stock the lathe leaves, so the profile goes round its tip
    part, _, found = lathe_tools.read_profile(run.ctx, lobed)
    assert max(e.u for e in part.outer.elems) == pytest.approx(math.hypot(22, 9), abs=0.01)
    shaft = revolve(doc, Part, App, STEPPED)
    for args, why in (({"material": "steel"}, "which controller"), ({"post": "fanuc"}, "what the stock is made of"),
                      ({"material": "plywood", "post": "fanuc"}, "no turning speeds"),
                      ({"material": "steel", "post": "fanuc", "stock_diameter": 30}, "larger than the D30 stock"),
                      ({"material": "steel", "post": "fanuc", "machine": "Lathe 9"}, "no lathe 'Lathe 9'")):
        refused(run, why, object=shaft.Name, **args)
    assert os.listdir(str(root)) == []


def test_a_saved_lathe(run, doc, root, Part, App):
    run("cnc_machine", name="Mill", controller="grbl")
    res = run("cnc_machine", name="Lathe 1", type="lathe", controller="fanuc", max_rpm=2500, catcher_out=73, catcher_in=74,
              tools=[{"number": 1, "kind": "rough turning"}, {"number": 3, "kind": "finish turning", "nose_radius": 0.2},
                     {"number": 5, "kind": "parting", "width": 3, "reach": 21}])
    assert res["default"] == "Mill" and res["default_lathe"] == "Lathe 1"
    obj = revolve(doc, Part, App, STEPPED)
    res = run("generate_lathe_program", object=obj.Name, material="steel")
    program = text(root, res)
    assert res["machine"] == "Lathe 1" and "T0505" in program and "G50 S2500" in program
    assert program.index("M73") < program.index("X-0.4") < program.index("M74")
    assert res["tool_offsets"] == "T1 R0.8, tip direction 3; T3 R0.2, tip direction 3"
    assert res["warnings"] == []
    refused(run, "is a lathe", "generate_toolpaths", object=obj.Name, material="steel", machine="Lathe 1")
    cost = run("estimate_cost", object=obj.Name, process="cnc_turning", material="steel")
    assert cost["details"]["turning_minutes"] == pytest.approx(res["time_s"] / 60, abs=0.06)
    assert any("generate_lathe_program" in n for n in cost["notes"])
    moves = lathe.parse(program)
    assert max(m.cap for m in moves if m.css) == 2500
