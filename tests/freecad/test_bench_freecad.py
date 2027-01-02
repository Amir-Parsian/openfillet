"""Benchmark harness against a real FreeCAD: reference solutions, measuring, record and replay."""

import json
import os
import sys

import pytest

from openfillet.bench.checks import evaluate
from openfillet.bench.runner import BenchOptions, FreeCADBackend, ProfileRef, run_bench
from openfillet.bench.tasks import default_tasks_dir, load_suite

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TASKS = default_tasks_dir()
CASSETTES = os.path.join(ROOT, "bench", "cassettes")


def _failures(results):
    lines = []
    for r in results["runs"]:
        if not r["passed"]:
            bad = ["%s: %s" % (c["type"], c["detail"]) for c in r["checks"] if not c["ok"]]
            lines.append("%s [%s] %s %s" % (r["task"], r["status"], r.get("error") or "", "; ".join(bad)))
    return "\n".join(lines)


def test_every_reference_solution_passes_its_checks(tmp_path):
    from test_requirements_freecad import HAVE_SOLVER

    suite = load_suite(TASKS)
    tasks = [t for t in suite.tasks if HAVE_SOLVER or t.tier != "hidden-loads"]  # those are solved with CalculiX
    results = run_bench(suite, tasks, [], BenchOptions(out_dir=str(tmp_path), mode="solutions", isolate=False),
                        log=lambda s: None)
    assert len(results["runs"]) == len(tasks) >= 25
    assert results["summary"]["overall"]["passed"] == len(tasks), _failures(results)


def test_isolated_worker_process(tmp_path):
    suite = load_suite(TASKS)
    tasks = suite.select(["plate-4-holes", "edit-step-pocket"])
    results = run_bench(suite, tasks, [], BenchOptions(out_dir=str(tmp_path), mode="solutions", jobs=2),
                        log=lambda s: None)
    assert results["summary"]["overall"]["passed"] == 2, _failures(results)
    run_dir = tmp_path / "runs" / "reference" / "plate-4-holes-1"
    assert (run_dir / "model.FCStd").stat().st_size > 0 and (run_dir / "worker.log").exists()
    assert results["freecad"]


def test_checks_catch_wrong_geometry(App, ctx):
    """A plausible but wrong model fails the right checks (blind holes, parameter not driving the part)."""
    import Part

    from openfillet.bench.measure import measure

    suite = load_suite(TASKS)
    doc = App.ActiveDocument
    plate = Part.makeBox(80, 50, 6)
    for x, y in ((8, 8), (72, 8), (8, 42), (72, 42)):
        plate = plate.cut(Part.makeCylinder(2.5, 5, App.Vector(x, y, 1)))  # 5 mm deep: not through
    doc.addObject("Part::Feature", "Plate").Shape = plate
    doc.recompute()
    task = suite.get("plate-4-holes")
    results = {c["type"]: c for c in evaluate(task.checks, measure(ctx, task.checks, None, "", suite.checks_file))}
    assert results["solids"]["ok"] and results["bbox"]["ok"] and results["python"]["ok"]
    assert not results["volume"]["ok"] and not results["cyl_faces"]["ok"]
    assert "0 cylinders r=2.5 through" in results["cyl_faces"]["detail"]

    for o in list(doc.Objects):
        doc.removeObject(o.Name)
    sheet = doc.addObject("Spreadsheet::Sheet", "Params")
    sheet.set("B1", "=8 mm")
    sheet.setAlias("B1", "thickness")
    box = doc.addObject("Part::Box", "Plate")
    box.Length, box.Width, box.Height = 100, 60, 8  # the right size, but not bound to the parameter
    doc.recompute()
    task = suite.get("param-plate")
    desc = measure(ctx, task.checks, None, "", suite.checks_file)
    results = {c["type"]: c for c in evaluate(task.checks, desc)}
    assert results["parameter"]["ok"] and results["bbox"]["ok"]
    assert not results["expression_drives"]["ok"]
    assert "with thickness = 12: bbox: size 100 x 60 x 8 (expected 100 x 60 x 12" in results["expression_drives"]["detail"]
    assert sheet.getContents("B1") == "=8 mm"  # the probe restored the parameter


def test_shape_description_flags_bad_results(App, ctx):
    import Part

    from openfillet.bench.measure import describe_result

    doc = App.ActiveDocument
    assert describe_result(ctx)["solids"] == 0
    doc.addObject("Part::Feature", "A").Shape = Part.makeBox(10, 10, 10)
    doc.addObject("Part::Feature", "B").Shape = Part.makeBox(10, 10, 10, App.Vector(20, 0, 0))
    face = Part.makeBox(5, 5, 5).Faces[0]
    doc.addObject("Part::Feature", "Sheet").Shape = face  # surface only: ignored while solids exist
    doc.recompute()
    desc = describe_result(ctx)
    assert desc["solids"] == 2 and desc["volume"] == pytest.approx(2000)
    assert desc["bbox"]["size"] == [30, 10, 10] and [o["name"] for o in desc["objects"]] == ["A", "B"]
    doc.getObject("B").Visibility = False
    assert describe_result(ctx)["solids"] == 1


def test_record_and_replay_with_the_scripted_model(tmp_path):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from scripted_model import ScriptedModelServer

    suite = load_suite(TASKS)
    tasks = suite.select(["plate-4-holes", "followup-taller", "measure-volume"])
    with ScriptedModelServer() as server:
        config = server.write_config(str(tmp_path / "config.json"))
        recorded = run_bench(suite, tasks, [ProfileRef.parse("scripted")],
                             BenchOptions(out_dir=str(tmp_path / "rec"), mode="record", isolate=False, config=config,
                                          cassette_dir=str(tmp_path / "cass")), log=lambda s: None)
    assert recorded["summary"]["overall"]["passed"] == 3, _failures(recorded)
    replayed = run_bench(suite, tasks, [], BenchOptions(out_dir=str(tmp_path / "rep"), mode="replay", isolate=False,
                                                        cassette_dir=str(tmp_path / "cass")), log=lambda s: None)
    assert replayed["summary"]["overall"]["passed"] == 3, _failures(replayed)
    for a, b in zip(recorded["runs"], replayed["runs"]):
        assert (a["task"], a["steps"], a["tool_calls"], a["tokens"]) == (b["task"], b["steps"], b["tool_calls"], b["tokens"])
        assert [c["detail"] for c in a["checks"]] == [c["detail"] for c in b["checks"]]
    transcript = json.loads((tmp_path / "rep" / "runs" / "scripted" / "followup-taller-1" / "transcript.json").read_text())
    assert sum(1 for m in transcript["messages"] if m["role"] == "assistant") == 5


def test_the_scripted_model_records_when_run_as_a_program(tmp_path):
    """``python tests/scripted_model.py --record DIR``, the command in bench/cassettes/README.md. FreeCAD 26's
    start-up deletes the modules that the main program imported before FreeCAD (json, re, ...), so the
    script must not need its own globals after FreeCAD is loaded."""
    import subprocess

    import FreeCAD

    env = dict(os.environ, FREECAD_LIB=os.path.dirname(FreeCAD.__file__))
    proc = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "scripted_model.py"), "--record",
                           str(tmp_path / "cass"), "--out", str(tmp_path / "out")], env=env, cwd=str(tmp_path),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=300)
    assert proc.returncode == 0, proc.stdout[-3000:]  # the script asks for a pass rate of 1
    runs = json.loads((tmp_path / "out" / "results.json").read_text())["runs"]
    assert runs and all(r["passed"] for r in runs), proc.stdout[-3000:]
    assert sorted(os.listdir(str(tmp_path / "cass" / "scripted"))) == sorted("%s-1.json" % r["task"] for r in runs)


@pytest.mark.skipif(not os.path.isdir(CASSETTES), reason="no committed cassettes")
def test_committed_cassettes_replay(tmp_path):
    suite = load_suite(TASKS)
    results = run_bench(suite, suite.tasks, [], BenchOptions(out_dir=str(tmp_path), mode="replay", isolate=False,
                                                             cassette_dir=CASSETTES), log=lambda s: None)
    assert results["runs"] and results["summary"]["overall"]["passed"] == len(results["runs"]), _failures(results)


def test_backend_imports_fixtures(tmp_path):
    suite = load_suite(TASKS)
    backend = FreeCADBackend()
    ctx = backend.setup(suite.fixture_path(suite.get("edit-step-fillet")), str(tmp_path))
    try:
        objs = [o for o in ctx.App.ActiveDocument.Objects if hasattr(o, "Shape")]
        assert [o.Label for o in objs] == ["block"] and objs[0].Shape.Volume == pytest.approx(60000)
        assert ctx.file_root == str(tmp_path)
    finally:
        backend.teardown()
