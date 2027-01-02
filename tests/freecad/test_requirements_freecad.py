"""Design requirements and improve_design on real FreeCAD parts, solved with Gmsh and CalculiX."""

import json
import os

import pytest

from openfillet.llm.types import ToolCall
from openfillet.tools import build_registry, fem_tools
from openfillet.tools import requirements_check as rc


def _have_solver():
    import FreeCAD

    try:
        fem_tools.find_programs(FreeCAD)
        return True
    except Exception:
        return False


HAVE_SOLVER = _have_solver()
if not HAVE_SOLVER and os.environ.get("OPENFILLET_REQUIRE_FEM"):
    raise RuntimeError("OPENFILLET_REQUIRE_FEM is set but gmsh or ccx was not found")
needs_solver = pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
DOWN = [0, 0, -1]


class Tools:
    def __init__(self, ctx):
        self.ctx, self.reg = ctx, build_registry()

    def raw(self, tool, **args):
        return self.reg.execute(ToolCall("x", tool, args), self.ctx)

    def __call__(self, tool, **args):
        res = self.raw(tool, **args)
        assert not res.is_error, res.text
        return json.loads(res.text)

    def fails(self, tool, **args):
        res = self.raw(tool, **args)
        assert res.is_error, res.text
        return res.text


@pytest.fixture
def use(ctx):
    return Tools(ctx)


@pytest.fixture
def arm(use, doc):
    """A flat bar, held at one end: thickness and width in the parameter sheet, the length not."""
    use("set_parameters", parameters=[{"name": "thickness", "value": "4 mm"}, {"name": "width", "value": "25 mm"},
                                      {"name": "reach", "value": "80 mm"}])
    bar = doc.addObject("Part::Box", "Arm")
    bar.setExpression("Height", "Params.thickness")
    bar.setExpression("Width", "Params.width")
    bar.setExpression("Length", "Params.reach")
    doc.recompute()
    use("set_material", objects=["Arm"], material="aluminium 6061")
    return bar


def load(force=60, **more):
    return dict({"name": "Shelf load", "from_user": True, "fixed_faces": ["Face1"],
                 "loads": [{"faces": ["Face2"], "force": force, "direction": DOWN}]}, **more)


def rows(result):
    return {r["requirement"]: r for r in result["rows"]}


def test_requirements_stay_with_the_document_and_outside_undo(use, arm, doc, tmp_path):
    use("design_requirements", action="set", object="Arm", use="a shelf bracket", cases=[load()],
        limits={"min_safety_factor": 2, "max_mass_g": 60})
    use("set_parameters", parameters=[{"name": "thickness", "value": "5 mm"}])
    doc.undo()
    shown = use("design_requirements")
    assert shown["cases"][0]["load"] == "60 N on Face2 along [0, 0, -1]; held at Face1"
    path = str(tmp_path / "arm.FCStd")
    doc.saveCopy(path)
    again = use.ctx.App.openDocument(path)
    try:
        use.ctx.App.setActiveDocument(again.Name)
        assert use("design_requirements")["cases"] == shown["cases"]
    finally:
        use.ctx.App.closeDocument(again.Name)
        use.ctx.App.setActiveDocument(doc.Name)


def test_only_the_user_can_ask_for_less(use, arm):
    use("design_requirements", action="set", object="Arm", cases=[load()], limits={"min_safety_factor": 2})
    for change in (dict(action="set", limits={"min_safety_factor": 1.2}),
                   dict(action="set", cases=[{"id": "L1", "from_user": True, "loads": [
                       {"faces": ["Face2"], "force": 10, "direction": DOWN}]}]),
                   dict(action="remove", items=["L1"])):
        assert "Only the user can decide" in use.fails("design_requirements", **change)
    kept = use("design_requirements")
    assert kept["limits"][0]["value"] == 2 and "60 N" in kept["cases"][0]["load"]
    out = use("design_requirements", action="set", limits={"min_safety_factor": 1.5}, user_confirmed=True, reason="a prototype")
    assert out["relaxed_now"] == ["safety factor: 2 → 1.5"] and out["relaxed"][0]["why"] == "a prototype"


def test_proposed_cases_are_assumptions_until_the_user_says_so(use, arm):
    use("design_requirements", action="set", object="Arm", use="a shelf bracket", cases=[load()])
    out = use("design_requirements", action="propose")
    new = [c for c in out["cases"] if c["status"] == "proposed"]
    assert len(new) >= 5 and all(c["origin"] == "assumption, not confirmed" and c["why"] for c in new)
    assert "only the user can accept" in use.fails("design_requirements", action="accept", items=["L2"])
    out = use("design_requirements", action="accept", items=["L2"], user_confirmed=True)
    assert out["cases"][1]["origin"] == "assumption you accepted"
    use("design_requirements", action="reject", items=["L3"], user_confirmed=True)
    again = use("design_requirements", action="propose")  # the accepted one stays, the rejected one does not come back
    names = [c["name"] for c in again["cases"]]
    assert new[1]["name"] not in names and names.count(new[0]["name"]) == 1
    # another use would make other (and weaker) cases likely: that is for the user to say
    assert "Another use" in use.fails("design_requirements", action="propose", use="a paperweight")
    assert use("design_requirements")["use"] == "a shelf bracket"


def test_a_face_or_support_that_is_not_there_is_refused(use, arm):
    assert "no Face99" in use.fails("design_requirements", action="set", object="Arm", cases=[
        load(loads=[{"faces": ["Face99"], "force": 1, "direction": DOWN}])])
    assert "how the part is held" in use.fails("design_requirements", action="set", object="Arm", cases=[load(fixed_faces=[])])
    assert use("design_requirements")["cases"] == []


@needs_solver
def test_the_check_reports_every_requirement_with_its_margin(use, arm, doc):
    use("design_requirements", action="set", object="Arm", use="a shelf bracket", cases=[load()],
        limits={"min_safety_factor": 2, "max_deflection_mm": 1, "max_mass_g": 60, "min_frequency_hz": 100, "max_cost": 50},
        other_limits=["size_x<=100"], process={"process": "cnc_milling"}, cost={"quantity": 10})
    use("design_requirements", action="propose")
    out = use("check_requirements", mesh="coarse")
    table = rows(out)
    # F L^3 / (3 E I): 60 * 80^3 * 12 / (3 * 68900 * 25 * 4^3) = 1.11 mm
    sag = table["Deflection, Shelf load"]
    assert sag["status"] == "fail" and float(sag["found"].split()[0]) == pytest.approx(1.1, rel=0.05)
    assert table["Mass"]["found"] == "21.6 g" and table["Mass"]["margin_percent"] == 64
    for name in ("Lowest natural frequency", "Cost per part", "Can be made", "Size along X", "Safety factor, Shelf load"):
        assert table[name]["status"] == "pass", table[name]
    assert out["requirements"] == "fail" and any("fatigue" in t for t in out["not_checked"])
    weak = table["Safety factor, Overload on a weak, thin part"]
    assert "thickness -0.1 mm" in weak["note"] and "reach +0.3 mm" in weak["note"]
    plain = table["Safety factor, 2 times the load"]
    assert float(weak["found"]) < 0.9 * float(plain["found"])
    # the part is as it was, and its stored stress result is the user's own case
    assert (arm.Height.Value, arm.Length.Value, doc.Params.getContents("B2")) == (4.0, 80.0, doc.Params.getContents("B2"))
    assert use("stress_results", object="Arm")["loads"] == ["60 N along [0, 0, -1] on Face2"]
    # kept with the document, out of date as soon as the part changes
    assert use("design_requirements")["last_check"]["stale"] is False
    use("set_parameters", parameters=[{"name": "thickness", "value": "5 mm"}])
    assert use("design_requirements")["last_check"]["stale"] is True
    from openfillet.agent.context import document_context

    assert "OUT OF DATE" in document_context(use.ctx)


@needs_solver
def test_what_cannot_be_checked_is_said_and_never_passes(use, doc):
    bar = doc.addObject("Part::Box", "Plain")
    bar.Length, bar.Width, bar.Height = 50, 10, 5
    doc.recompute()
    use("design_requirements", action="set", object="Plain", cases=[load()], limits={"max_mass_g": 60})
    out = use("check_requirements", mesh="coarse")
    assert out["requirements"] == "incomplete"
    assert rows(out)["Mass"]["status"] == "not checked"
    text = use.fails("improve_design", parameters=[{"name": "Plain.Height", "max": 10}])
    assert "not every requirement can be checked" in text and bar.Height.Value == 5


def test_without_a_solver_the_answer_says_what_to_install(use, arm, monkeypatch):
    from openfillet.tools.registry import ToolError

    def missing(App):
        raise ToolError("Gmsh was not found. Install it with ...")

    monkeypatch.setattr(fem_tools, "find_programs", missing)
    use("design_requirements", action="set", object="Arm", cases=[load()], limits={"max_mass_g": 60})
    out = use("check_requirements")
    assert out["requirements"] == "incomplete" and "Install" in out["install"] and rows(out)["Mass"]["status"] == "pass"


@needs_solver
def test_improve_design_until_it_passes_and_back(use, arm, doc):
    use("design_requirements", action="set", object="Arm", use="a shelf bracket", cases=[load(200)],
        limits={"min_safety_factor": 2, "max_deflection_mm": 1, "max_mass_g": 60})
    before = json.loads(getattr(doc, rc.PROPERTY))
    use.ctx.begin_turn()
    out = use("improve_design", parameters=[{"name": "thickness", "min": 3, "max": 12}])
    assert out["reached"] and out["requirements"] == "pass" and out["mesh"] == "medium"
    needed = (4 * 200 * 80 ** 3 / (68900.0 * 25)) ** (1 / 3.0)
    assert 0.97 * needed < arm.Height.Value < 1.08 * needed
    after = json.loads(getattr(doc, rc.PROPERTY))
    for store in (before, after):
        store.pop("last")
    assert before == after  # the requirements were not touched
    assert out["undo_steps"] >= 1 and out["tried"][0]["what"] == "as it was"
    assert any("improve_design (step 1)" in n for n in doc.UndoNames)
    # one step back is the design before the last improvement; the whole turn back is the part as it was
    assert use.ctx.undo_turn() == out["undo_steps"] + 1
    assert arm.Height.Value == 4
    use.ctx.redo_turn()
    assert arm.Height.Value == pytest.approx(out["tried"][-1]["values"]["thickness"])


@needs_solver
def test_it_does_not_pass_by_shortening_the_arm(use, arm):
    use("design_requirements", action="set", object="Arm", cases=[load(100)], limits={"max_deflection_mm": 1})
    out = use("improve_design", parameters=[{"name": "reach", "min": 30, "max": 90}], max_trials=8)
    assert not out["reached"] and arm.Length.Value > 76
    assert any("makes the job easier" in t["result"] for t in out["tried"])
    assert "does not meet everything" in out["summary"] and out["in_the_way"]


@needs_solver
def test_a_crash_half_way_leaves_the_part_as_it_was(use, arm, doc, monkeypatch):
    from openfillet.tools import redesign_tools

    use("design_requirements", action="set", object="Arm", cases=[load(200)], limits={"max_deflection_mm": 1})
    steps = list(doc.UndoNames)
    monkeypatch.setattr(redesign_tools.Redesign, "_report", lambda self, out: 1 / 0)
    use.fails("improve_design", parameters=[{"name": "thickness", "min": 3, "max": 12}])
    assert arm.Height.Value == 4 and list(doc.UndoNames) == steps


@needs_solver
def test_stop_keeps_the_best_so_far(use, arm):
    class Token:
        cancelled = False

    use("design_requirements", action="set", object="Arm", cases=[load(200)], limits={"max_deflection_mm": 1})
    token, calls = Token(), []
    use.ctx.state["cancel"] = token
    solve = fem_tools.analyze

    def counted(ctx, args):
        calls.append(1)
        token.cancelled = len(calls) >= 3
        return solve(ctx, args)

    tool = use.reg.get("analyze_stress")
    tool.func = counted
    out = use("improve_design", parameters=[{"name": "thickness", "min": 3, "max": 12}])
    assert not out["reached"] and "You stopped it" in out["summary"]
    assert arm.Height.Value == pytest.approx(4.4, abs=2)


@needs_solver
def test_faces_are_found_again_and_a_suppressed_rib_is_switched_on(use, doc):
    import FreeCAD
    import Part

    V = FreeCAD.Vector
    use("set_parameters", parameters=[{"name": "plate", "value": "4 mm"}])
    body = doc.addObject("PartDesign::Body", "Bracket")

    def pad(name, points, offset, length):
        sketch = body.newObject("Sketcher::SketchObject", name + "Sketch")
        sketch.Placement = FreeCAD.Placement(V(0, offset, 0), FreeCAD.Rotation(V(1, 0, 0), 90))  # XZ, along -Y
        for a, b in zip(points, points[1:] + points[:1]):
            sketch.addGeometry(Part.LineSegment(V(a[0], a[1], 0), V(b[0], b[1], 0)))
        feature = body.newObject("PartDesign::Pad", name)
        feature.Profile, feature.Length = sketch, length
        return feature

    pad("Arm", [(0, 0), (70, 0), (70, 4), (0, 4)], 30, 30)
    pad("Wall", [(-5, -40), (0, -40), (0, 4), (-5, 4)], 30, 30)
    rib = pad("Rib", [(0, 0), (0, -35), (55, 0)], 18, 6)
    doc.recompute()
    use("set_material", objects=["Bracket"], material="aluminium 6061")
    faces = rc.faces_of(body.Shape)
    wall = next(n for n, f in faces.items() if f["normal"] and f["normal"][0] < -0.99)
    tip = next(n for n, f in faces.items() if f["normal"] and f["normal"][0] > 0.99 and f["center"][0] > 69)
    use("design_requirements", action="set", object="Bracket", cases=[
        load(150, fixed_faces=[wall], loads=[{"faces": [tip], "force": 150, "direction": DOWN}])],
        limits={"max_deflection_mm": 0.5})
    use("suppress_feature", features=["Rib"], suppress=True)
    out = use("improve_design", switch_on=["Rib"])
    assert out["reached"] and out["changes"] == ["Rib switched on"] and not rib.Suppressed
    use.ctx.undo_turn()


@needs_solver
def test_a_drop_is_checked_for_a_part_that_is_carried(use, arm):
    use("design_requirements", action="set", object="Arm", use="a handheld tool", cases=[load()])
    use("design_requirements", action="propose")
    drop = [c for c in use("design_requirements")["cases"] if c["load"].startswith("falls")][0]
    out = use("check_requirements", mesh="coarse", only=[drop["id"]])
    row = rows(out)["Safety factor, %s" % drop["name"]]
    assert row["status"] in ("pass", "fail") and row["origin"] == "assumption, not confirmed"


@needs_solver
def test_a_fillet_made_from_the_part_takes_its_place(use, arm):
    use("design_requirements", action="set", object="Arm", cases=[load()], limits={"min_safety_factor": 2})
    made = use("fillet", object="Arm", edges=["Edge1"], radius=1)["created"]["name"]
    out = use("check_requirements", mesh="coarse")
    assert out["object"] == made and out["requirements"] == "pass"
    # the faces are shown under the names they have now, and that is no change of the requirements
    shown = use("design_requirements")
    assert shown["last_check"]["stale"] is False and "problem" not in shown["cases"][0]
    use("design_requirements", action="set", cases=[{"id": "L1", "from_user": True, "name": "Load"}])
    assert use("design_requirements")["cases"][0]["name"] == "Load"


@needs_solver
def test_a_print_is_checked_against_its_process(use, arm):
    use("set_material", objects=["Arm"], material="PLA")
    use("design_requirements", action="set", object="Arm", cases=[load(10)], process={"process": "FDM", "nozzle_diameter": 0.4})
    made = rows(use("check_requirements", mesh="coarse"))["Can be made"]
    assert made["needed"] == "no problems for FDM (nozzle diameter 0.4)" and made["status"] in ("pass", "fail")
