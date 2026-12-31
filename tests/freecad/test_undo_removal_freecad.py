"""Undo and redo of tools that remove linked objects (the links of an exploded view and of a board
layout, an assembly part and its joints, a link deleted with delete_objects).

FreeCAD 1.0 cannot redo the removal of an object whose link properties are set: the redo stopped half
way, a freed object stayed in the document and closing the document crashed. Those tools therefore
unlink in an undo step of their own before they remove (FreeCADContext.link_removal_step). A crash
would take pytest with it, so the scenarios run in a subprocess and the test reads its exit code.
"""

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SCENARIOS = ["collapse", "explode_again", "collapse_board", "board_again", "edit_part", "delete_objects"]
WAYS = ["steps", "tool", "turn"]  # FreeCAD's own undo and redo, the undo tool, undo_turn and redo_turn

SCRIPT = r'''
import os, sys
sys.path[:] = sys.argv[1].split(os.pathsep)  # as in the test process, which has found FreeCAD
import FreeCAD as App
import json, sys  # after FreeCAD: FreeCAD 26 takes some names out of __main__ while it is imported
import Part
from openfillet.llm.types import ToolCall
from openfillet.tools import build_registry
from openfillet.tools.fc import FreeCADContext, linked_properties


def target(value):
    """A link property's value as names: 'Pin', or ['Pin', ['Face1', ...]] with sub-elements."""
    if isinstance(value, (tuple, list)):
        return [value[0].Name, list(value[1])]
    return value.Name


def case(scenario, way):
    doc = App.newDocument("Fixture")
    doc.UndoMode = 1
    App.setActiveDocument(doc.Name)
    for name, shape in (("Plate", Part.makeBox(40, 30, 10)), ("Pin", Part.makeCylinder(3, 20))):
        doc.addObject("Part::Feature", name).Shape = shape
    doc.recompute()
    reg, ctx = build_registry(), FreeCADContext(gui=False)

    def run(name, **args):
        res = reg.execute(ToolCall("t", name, args), ctx)
        assert not res.is_error, res.text
        return json.loads(res.text)

    def state():
        """Where each object's links point; a freed object has no name."""
        out = {}
        for o in doc.Objects:
            if getattr(o, "Name", None) is None:
                out["<freed>"] = None
            else:
                out[o.Name] = {p: target(getattr(o, p)) for p in linked_properties(o)}
        return out

    asm = run("create_assembly", label="Fixture")["created"]
    plate = run("add_part", source="Plate")["added"]["name"]
    pin = run("add_part", source="Pin", position=[10, 15, 10])["added"]["name"]
    run("add_joint", type="fixed", a=plate + ":Face6", b=pin + ":Face3")
    if scenario == "collapse":
        run("explode_assembly")
        change = lambda: run("explode_assembly", collapse=True)
    elif scenario == "explode_again":  # the exploded copy loses the link of a part that left the assembly
        run("explode_assembly")
        run("edit_part", part=pin, remove=True)
        change = lambda: run("explode_assembly")
    elif scenario == "collapse_board":  # the parts on a board: its links and the plate under them
        run("explode_assembly", layout="board")
        run("explode_assembly")
        change = lambda: run("explode_assembly", collapse=True)
    elif scenario == "board_again":  # the board loses the link of a part that left the assembly
        run("explode_assembly", layout="board")
        run("edit_part", part=pin, remove=True)
        change = lambda: run("explode_assembly", layout="board")
    elif scenario == "edit_part":
        change = lambda: run("edit_part", part=pin, remove=True)
    else:  # a link the user made, as Std_LinkMake does
        doc.openTransaction("Make link")
        doc.addObject("App::Link", "UserLink").LinkedObject = doc.getObject("Plate")
        doc.commitTransaction()
        doc.recompute()
        change = lambda: run("delete_objects", objects=["UserLink"])

    ctx.begin_turn()
    before = state()
    change()
    after = state()
    steps = [name for _doc, name in ctx.turn_transactions]
    out = {"split": ctx.split_link_steps, "steps": steps, "before": before, "after": after, "assembly": asm,
           "undone": [], "redone": []}
    for _ in range(2):  # there and back, twice
        if way == "steps":  # as Edit > Undo does: one step at a time, each state in between recomputed
            for _step in steps:
                doc.undo()
                doc.recompute()
        elif way == "tool":
            run("undo")
        else:
            assert ctx.undo_turn() == len(steps)
        out["undone"].append(state())
        if way == "steps":
            for _step in steps:
                doc.redo()
                doc.recompute()
        elif way == "tool":
            run("undo", redo=True)
        else:
            assert ctx.redo_turn() == len(steps)
        doc.recompute()
        out["redone"].append(state())
    out["errors"] = ctx.invalid_objects(doc)
    out["shown"] = [o.Name for o in doc.Objects if o.Visibility]
    App.closeDocument(doc.Name)
    return out


for scenario in sys.argv[2].split(","):
    for way in sys.argv[3].split(","):
        print("CASE " + scenario + " " + way, flush=True)
        print("DONE " + json.dumps(case(scenario, way)), flush=True)
'''


@pytest.fixture(scope="module")
def cases():
    """Every scenario undone and redone in each way, in one subprocess: {(scenario, way): report}."""
    paths = os.pathsep.join([ROOT] + [p for p in sys.path if p and p != ROOT])
    proc = subprocess.run([sys.executable, "-c", SCRIPT, paths, ",".join(SCENARIOS), ",".join(WAYS)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=600)
    lines = [line for line in proc.stdout.splitlines() if line.startswith(("CASE ", "DONE "))]
    started = [tuple(line.split()[1:]) for line in lines if line.startswith("CASE ")]
    reports = [json.loads(line[5:]) for line in lines if line.startswith("DONE ")]
    assert proc.returncode == 0 and len(reports) == len(SCENARIOS) * len(WAYS), (
        "exit code %s in %s\n%s" % (proc.returncode, started[-1] if started else "the setup", proc.stderr[-3000:]))
    return dict(zip(started, reports))


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_removing_linked_objects_can_be_undone_and_redone(cases, scenario, way):
    out = cases[(scenario, way)]
    tool = scenario if scenario in ("edit_part", "delete_objects") else "explode_assembly"
    main = "Copilot: " + tool
    assert out["steps"] == ([main + " (prepare)", main] if out["split"] else [main])
    before, after = out["before"], out["after"]
    removed = sorted(set(before) - set(after))
    assert removed and any(before[name] for name in removed)  # objects whose links were set
    assert "<freed>" not in after and out["errors"] == {}
    # undo brings the objects back with their links, and redo removes them again
    assert out["undone"] == [before, before]
    assert out["redone"] == [after, after]


def test_collapse_redone_shows_the_assembly(cases):
    """The reported case: explode, collapse, undo, redo. The copies are gone and the assembly is shown."""
    for way in WAYS:
        out = cases[("collapse", way)]
        assert out["before"]["Exploded_Pin_1"] == {"LinkedObject": "Pin"}
        assert not [name for name in out["redone"][-1] if name.startswith("Exploded")]
        assert out["assembly"] in out["shown"]
        # the same with the parts on a board: the exploded view, the board and its plate are gone
        out = cases[("collapse_board", way)]
        assert out["before"]["Board_Pin_1"] == {"LinkedObject": "Pin"} and "BoardPlate" in out["before"]
        assert not [name for name in out["redone"][-1] if name.startswith(("Exploded", "Board"))]
        assert out["assembly"] in out["shown"]
        assert not [name for name in out["undone"][-1] if name.startswith("Board") and name in out["shown"]]
