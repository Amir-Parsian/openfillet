"""Undo and redo of a tool that makes an exploded copy: create_drawing with exploded=true on an assembly
that has none yet, and explode_assembly in a document that was just opened.

The copy's links are created in a step of their own on FreeCAD 1.0 (FreeCADContext.link_creation_step).
That step and the tool's main step must carry the running tool's name and be all the tool leaves on the
undo stack. Two things broke that for the drawing: the copy was made under explode_assembly's name, and
FreeCAD 1.0 recorded the shape cache it adds to an assembly whose shape is read for the first time, as a
step before the two. Undo turn then left the page and the copy in place.

FreeCAD 1.0 can crash on an undo or redo that goes wrong, and a crash would take pytest with it, so the
scenarios run in a subprocess and the test reads its exit code.
"""

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SCENARIOS = ["drawing", "reopened"]
WAYS = ["turn", "tool", "steps"]  # undo_turn and redo_turn, the undo tool, FreeCAD's own undo and redo
TOOLS = {"drawing": "create_drawing", "reopened": "explode_assembly"}

SCRIPT = r'''
import os, sys
sys.path[:] = sys.argv[1].split(os.pathsep)  # as in the test process, which has found FreeCAD
import FreeCAD as App
import json, sys  # after FreeCAD: FreeCAD 26 takes some names out of __main__ while it is imported
import Part
from openfillet.llm.types import ToolCall
from openfillet.tools import build_registry
from openfillet.tools.fc import FreeCADContext


def case(scenario, way, folder):
    doc = App.newDocument("Fixture")
    doc.UndoMode = 1
    App.setActiveDocument(doc.Name)
    for name, shape in (("Plate", Part.makeBox(40, 30, 10)), ("Pin", Part.makeCylinder(3, 20)),
                        ("Cap", Part.makeCylinder(5, 4))):
        doc.addObject("Part::Feature", name).Shape = shape
    doc.recompute()
    reg = build_registry()
    session = {"doc": doc, "ctx": FreeCADContext(gui=False)}

    def run(name, **args):
        res = reg.execute(ToolCall("t", name, args), session["ctx"])
        assert not res.is_error, res.text
        return json.loads(res.text)

    def state():
        """Each object's type, and for a link the object it shows; a freed object has no name."""
        out = {}
        for o in session["doc"].Objects:
            if getattr(o, "Name", None) is None:
                out["<freed>"] = None
            elif o.TypeId == "App::Link":
                out[o.Name] = getattr(o.LinkedObject, "Name", None)
            else:
                out[o.Name] = o.TypeId
        return out

    if scenario == "drawing":
        asm = run("create_assembly", label="Fixture")["created"]
        run("add_part", source="Plate")
        run("add_part", source="Pin", position=[10, 15, 10])
        change = lambda: run("create_drawing", exploded=True, centerlines=False)
    else:  # an assembly with a sub-assembly, in a document that was saved, closed and opened again
        sub = run("create_assembly", label="Pin with cap")["created"]
        run("add_part", source="Pin", assembly=sub)
        run("add_part", source="Cap", assembly=sub, position=[0, 0, 20])
        asm = run("create_assembly", label="Fixture")["created"]
        run("add_part", source="Plate", assembly=asm)
        run("add_part", source=sub, assembly=asm, position=[10, 15, 10])
        path = os.path.join(folder, "%s_%s.FCStd" % (scenario, way))
        doc.saveAs(path)
        App.closeDocument(doc.Name)
        doc = session["doc"] = App.openDocument(path)
        doc.UndoMode = 1
        App.setActiveDocument(doc.Name)
        session["ctx"] = FreeCADContext(gui=False)
        change = lambda: run("explode_assembly", assembly=asm)

    ctx = session["ctx"]
    ctx.begin_turn()
    before, stack = state(), list(doc.UndoNames)
    result = change()
    after = state()
    steps = [name for _doc, name in ctx.turn_transactions]
    copy = result["exploded"]["copy"] if scenario == "drawing" else result["exploded"]
    out = {"split": ctx.split_link_steps, "steps": steps, "before": before, "after": after, "copy": copy,
           "page": result.get("page"), "assembly": asm, "undone": [], "redone": [],
           # the tool's steps, newest first, and what was on the stack before it
           "stack": list(doc.UndoNames)[:len(doc.UndoNames) - len(stack)],
           "stack_kept": list(doc.UndoNames)[len(doc.UndoNames) - len(stack):] == stack}
    for _ in range(2):  # there and back, twice
        if way == "steps":  # as Edit > Undo does: one step at a time, each state in between recomputed
            for _step in steps:
                doc.undo()
                doc.recompute()
        elif way == "tool":
            assert run("undo")["undone"] == steps[::-1]
        else:
            assert ctx.undo_turn() == len(steps)
        out["undone"].append(state())
        out["shown_undone"] = doc.getObject(asm).Visibility
        if way == "steps":
            for _step in steps:
                doc.redo()
                doc.recompute()
        elif way == "tool":
            assert run("undo", redo=True)["redone"] == steps
        else:
            assert ctx.redo_turn() == len(steps)
        doc.recompute()
        out["redone"].append(state())
    out["errors"] = ctx.invalid_objects(doc)
    out["shown"] = [o.Name for o in doc.Objects if o.Visibility and o.Name in (asm, copy)]
    if scenario == "drawing":
        view = doc.getObject(result["exploded"]["view"])
        out["view_source"] = [o.Name for o in view.Source]
    App.closeDocument(doc.Name)
    return out


for scenario in sys.argv[2].split(","):
    for way in sys.argv[3].split(","):
        print("CASE " + scenario + " " + way, flush=True)
        print("DONE " + json.dumps(case(scenario, way, sys.argv[4])), flush=True)
'''


@pytest.fixture(scope="module")
def cases(tmp_path_factory):
    """Every scenario undone and redone in each way, in one subprocess: {(scenario, way): report}."""
    paths = os.pathsep.join([ROOT] + [p for p in sys.path if p and p != ROOT])
    folder = str(tmp_path_factory.mktemp("exploded_undo"))
    proc = subprocess.run([sys.executable, "-c", SCRIPT, paths, ",".join(SCENARIOS), ",".join(WAYS), folder],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=600)
    lines = [line for line in proc.stdout.splitlines() if line.startswith(("CASE ", "DONE "))]
    started = [tuple(line.split()[1:]) for line in lines if line.startswith("CASE ")]
    reports = [json.loads(line[5:]) for line in lines if line.startswith("DONE ")]
    assert proc.returncode == 0 and len(reports) == len(SCENARIOS) * len(WAYS), (
        "exit code %s in %s\n%s" % (proc.returncode, started[-1] if started else "the setup", proc.stderr[-3000:]))
    return dict(zip(started, reports))


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_the_exploded_copy_is_made_in_the_tools_own_steps(cases, scenario, way):
    out = cases[(scenario, way)]
    main = "Copilot: " + TOOLS[scenario]
    # one step, or two where creating links needs a step of its own, under the running tool's name ...
    assert out["steps"] == ([main + " (prepare)", main] if out["split"] else [main])
    # ... and they are all the tool put on the undo stack, on top of what was there
    assert out["stack"] == out["steps"][::-1] and out["stack_kept"]
    before, after = out["before"], out["after"]
    copy = out["copy"]
    made = sorted(set(after) - set(before))
    links = [name for name in made if name.startswith("Exploded_")]
    assert copy in made and len(links) == 2 and all(after[name] for name in links)  # links that show a part
    # undo takes everything back, redo brings it back with the links set; nothing is left freed or broken
    assert out["undone"] == [before, before] and out["shown_undone"]
    assert out["redone"] == [after, after]
    assert "<freed>" not in after and out["errors"] == {}


@pytest.mark.parametrize("way", WAYS)
def test_undoing_an_exploded_drawing_removes_the_page_and_the_copy(cases, way):
    """The reported case: create_drawing with exploded=true on an assembly without an exploded copy.
    Undo turn takes the page and the copy back, and Redo turn brings both back."""
    out = cases[("drawing", way)]
    page, copy = out["page"], out["copy"]
    assert page in out["after"] and page not in out["before"]
    for undone, redone in zip(out["undone"], out["redone"]):
        assert page not in undone and copy not in undone
        assert not [name for name in undone if name.startswith(("Exploded", "Page", "View", "Balloon"))]
        assert redone[page] == "TechDraw::DrawPage" and redone[copy] == "App::Part"
    # redone, the isometric view shows the copy again, which stays hidden behind the assembly
    assert out["view_source"] == [copy] and out["shown"] == [out["assembly"]]
