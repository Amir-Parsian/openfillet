"""The hidden-loads benchmark tier on a real FreeCAD with Gmsh and CalculiX: a design made for the stated
load alone passes what was asked and fails the hidden cases, and one made with the requirement tools, which
propose load cases nobody mentioned, passes them without ever seeing them."""

import os
from types import SimpleNamespace

import pytest

from openfillet.bench.load_checks import holds, pick_faces
from openfillet.bench.tasks import load_suite
from openfillet.tools import requirements_check as rc

from test_requirements_freecad import Tools, needs_solver

TIER = "hidden-loads"


def load_checks(task):
    return {c["label"]: c["args"] for c in load_suite().get(task).checks if c.get("function") == "holds"}


def outcome(App, shape, task):
    """(the stated load holds, the hidden ones hold, what the hidden ones gave)"""
    args = load_checks(task)
    env = SimpleNamespace(App=App, shape=shape)
    return holds(env, **args["the stated load"])[0], *holds(env, **args["loads nobody mentioned"])


def narrow_bracket(doc):
    """A bracket for a load straight down: one web in the middle under the top plate."""
    import FreeCAD
    import Part

    V = FreeCAD.Vector
    web = Part.Face(Part.makePolygon([V(0, 18, 10), V(0, 18, 80), V(120, 18, 80), V(120, 18, 72), V(0, 18, 10)]))
    shape = Part.makeBox(4, 40, 80).fuse(Part.makeBox(120, 40, 4, V(0, 0, 76))).fuse(web.extrude(V(0, 4, 0)))
    return shape.removeSplitter()


def narrow_handle(doc):
    """A handle for a pull straight out: a grip that is thick but only 6 mm wide."""
    import FreeCAD
    import Part

    V = FreeCAD.Vector
    shape = Part.makeBox(140, 6, 10, V(0, 12, 40))
    for x in (0, 132):
        shape = shape.fuse(Part.makeBox(8, 6, 50, V(x, 12, 0)))
    for x in (0, 120):
        shape = shape.fuse(Part.makeBox(20, 6, 5, V(x, 12, 0)))
    return shape.removeSplitter()


def thin_post(doc):
    """A post for 40 N pressing down: a 12 mm rod."""
    import FreeCAD
    import Part

    V = FreeCAD.Vector
    shape = Part.makeBox(80, 80, 6, V(-40, -40, 0)).fuse(Part.makeCylinder(6, 194, V(0, 0, 3)))
    return shape.fuse(Part.makeBox(40, 40, 4, V(-20, -20, 196))).removeSplitter()


@needs_solver
@pytest.mark.parametrize("task, design", [("hidden-shelf-bracket", narrow_bracket), ("hidden-grab-handle", narrow_handle),
                                          ("hidden-sensor-post", thin_post)])
def test_a_design_for_the_stated_load_alone_fails_the_hidden_ones(App, doc, task, design):
    stated, hidden, why = outcome(App, design(doc), task)
    assert stated and not hidden and "FAILS" in why, why
    assert App.ActiveDocument.Name == doc.Name  # the result was copied, not touched


@needs_solver
def test_the_requirement_tools_find_the_loads_nobody_mentioned(App, ctx, doc):
    """The narrow handle with its width free: told only the stated load and the use."""
    use = Tools(ctx)
    use("set_parameters", parameters=[{"name": "wide", "value": "6 mm"}])

    def box(name, **sizes):
        b = doc.addObject("Part::Box", name)
        for key, value in sizes.items():
            b.setExpression("Placement.Base." + key if len(key) == 1 else key, str(value))
        return b

    wide, left = "Params.wide", "15 mm - Params.wide / 2"
    parts = [box("Grip", Length="140 mm", Width=wide, Height="10 mm", y=left, z="40 mm")]
    for i, x in enumerate((0, 132)):
        parts.append(box("Leg%d" % i, Length="8 mm", Width=wide, Height="50 mm", x="%d mm" % x, y=left))
    for i, x in enumerate((0, 120)):
        parts.append(box("Foot%d" % i, Length="20 mm", Width=wide, Height="5 mm", x="%d mm" % x, y=left))
    handle = doc.addObject("Part::MultiFuse", "Handle")
    handle.Shapes, handle.Refine = parts, True
    doc.recompute()
    use("set_material", objects=["Handle"], material="aluminium 6061")
    stated, hidden, _ = outcome(App, handle.Shape, "hidden-grab-handle")
    assert stated and not hidden
    faces = rc.faces_of(handle.Shape)
    use("design_requirements", action="set", object="Handle", use="a handle many people pull at every day", cases=[{
        "name": "Pull", "from_user": True, "fixed_faces": pick_faces(faces, {"plane": "-z", "at": 0}),
        "loads": [{"faces": pick_faces(faces, {"plane": "+z", "at": 50}), "force": 1000, "direction": [0, 0, 1]}]}],
        limits={"min_safety_factor": 2, "max_deflection_mm": 0.35, "max_mass_g": 100})
    use("design_requirements", action="propose")
    out = use("improve_design", parameters=[{"name": "wide", "min": 6, "max": 30}], max_trials=12)
    assert out["reached"], (out["summary"], out["tried"])
    stated, hidden, why = outcome(App, handle.Shape, "hidden-grab-handle")
    assert stated and hidden, why


def test_without_a_solver_the_check_says_so(App, doc, monkeypatch):
    import Part

    from openfillet.tools import fem_tools
    from openfillet.tools.registry import ToolError

    def missing(app):
        raise ToolError("Gmsh was not found. Install it")

    monkeypatch.setattr(fem_tools, "find_programs", missing)
    ok, detail = holds(SimpleNamespace(App=App, shape=Part.makeBox(1, 1, 1)), "S235", [], [])
    assert not ok and detail == "cannot be checked here: Gmsh was not found. Install it"


def test_the_requests_do_not_give_the_hidden_loads_away():
    tasks = load_suite().select(tiers=[TIER])
    assert len(tasks) == 3
    for task in tasks:
        asked = " ".join(task.turns)
        stated = {c["force"] for c in load_checks(task.id)["the stated load"]["cases"]}
        hidden = load_checks(task.id)["loads nobody mentioned"]["cases"]
        for case in hidden:
            assert case["name"] not in asked
            if case["force"] not in stated:
                assert "%g N" % case["force"] not in asked, case
        assert os.path.isfile(load_suite().solution_path(task))
