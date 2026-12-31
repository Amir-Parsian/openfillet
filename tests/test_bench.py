"""Benchmark harness without FreeCAD: tasks, checks, reports, cassettes and the runner (with fakes)."""

import json
import os
import sys
import threading

import pytest

from openfillet.bench import checks as C
from openfillet.bench import runner as R
from openfillet.bench.cassette import (
    Cassette,
    CassetteError,
    RecordingHttp,
    ReplayHttp,
    find_cassettes,
    redact_url,
    sanitize_profile,
)
from openfillet.bench.report import finish_results, render_html, render_markdown, run_cost, write_reports
from openfillet.bench.runner import BenchOptions, ProfileRef, run_bench
from openfillet.bench.tasks import TaskError, default_tasks_dir, load_suite, validate_task
from openfillet.llm.http import CancelledError, HTTPStatusError
from openfillet.tools import ToolContext

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ----------------------------------------------------------------------
# tasks
# ----------------------------------------------------------------------

def test_bench_tasks_load_and_have_solutions():
    suite = load_suite()
    assert len(suite.tasks) >= 25
    categories = {t.category for t in suite.tasks}
    for cat in ("primitives", "sketch", "holes", "patterns", "fillets", "shell", "revolve-loft-sweep", "parametric",
                "edit", "measure", "export"):
        assert cat in categories
    for t in suite.tasks:
        assert os.path.isfile(suite.solution_path(t)), "%s has no reference solution" % t.id
        if t.start:
            assert os.path.isfile(suite.fixture_path(t))
    used = {c["type"] for t in suite.tasks for c in t.checks}
    assert used >= set(C.CHECK_SPECS) - {"area"}  # every check type is used by some task
    assert any(len(t.turns) > 1 for t in suite.tasks)
    assert suite.select(["plate-*"])[0].id == "plate-4-holes"
    assert {t.category for t in suite.select(categories=["holes"])} == {"holes"}


def test_builtin_suite_ships_inside_the_package(tmp_path, monkeypatch):
    """The default suite is found next to the installed package, not in the repository or the current folder."""
    import openfillet

    package = os.path.dirname(os.path.abspath(openfillet.__file__))
    tasks_dir = default_tasks_dir()
    assert os.path.isdir(tasks_dir)
    assert os.path.commonpath([tasks_dir, package]) == package
    monkeypatch.chdir(tmp_path)  # outside the repository: nothing to find relative to the current folder
    suite = load_suite()
    assert suite.tasks_dir == tasks_dir and len(suite.tasks) >= 25
    assert os.path.isfile(suite.checks_file)
    for t in suite.tasks:
        assert os.path.isfile(suite.solution_path(t))
        if t.start:
            assert os.path.isfile(suite.fixture_path(t))


def test_builtin_suite_ships_in_the_wheel():
    """The wheel target packages the whole ``openfillet`` folder (hatchling) and the built-in suite lies
    inside it, so wheels include it (tests/test_packaging.py checks a built wheel file by file)."""
    import re

    with open(os.path.join(ROOT, "pyproject.toml"), "r", encoding="utf-8") as fh:
        text = fh.read()
    block = re.search(r"\[tool\.hatch\.build\.targets\.wheel\](.*?)(?:\n\[|\Z)", text, re.S).group(1)
    assert re.search(r'packages\s*=\s*\[\s*"openfillet"\s*\]', block)
    suite = os.path.join(ROOT, "openfillet", "bench", "suite")
    files = [os.path.join(d, f) for d, _, names in os.walk(suite) for f in names if "__pycache__" not in d]
    assert len(files) > 90  # tasks, solutions, fixtures, checks.py, README.md


def _task(**over):
    data = {"id": "t1", "category": "c", "start": None, "turns": ["make it"], "checks": [{"type": "valid"}]}
    data.update(over)
    return data


def test_task_validation_reports_every_problem(tmp_path):
    assert validate_task(_task()).turns == ["make it"]
    bad = _task(id="Bad ID", turns=[], extra=1, timeout=-1, checks=[
        {"type": "nope"},
        {"type": "bbox"},
        {"type": "volume", "value": "big", "rel": 0.1},
        {"type": "cyl_faces", "radius": 2, "count": 4, "axis": "w"},
        {"type": "expression_drives", "parameter": "t", "value": 3, "checks": [{"type": "parameter", "name": "t"}]},
        {"type": "file_exported", "format": "dwg"},
        {"type": "python", "function": "missing"},
    ])
    with pytest.raises(TaskError) as exc:
        validate_task(bad, "bad.json", fixtures_dir=str(tmp_path), python_checks=["known"])
    msg = str(exc.value)
    for expected in ("'id' must be", "'turns' must be", "unknown key 'extra'", "'timeout' must be a positive",
                     "unknown check type 'nope'", "needs at least one of size", "'value' must be a number",
                     "'axis' must be", "only solids, valid", "'format' must be one of", "no function 'missing'"):
        assert expected in msg, expected
    # a parameter-change check may hold python checks (they run on the changed model); an export check may not
    drives = {"type": "expression_drives", "parameter": "t", "value": 3,
              "checks": [{"type": "bbox", "size": [1, 2, 3]}, {"type": "python", "function": "known"}]}
    assert validate_task(_task(checks=[drives]), python_checks=["known"]).checks == [drives]
    with pytest.raises(TaskError, match="no function 'known'"):
        validate_task(_task(checks=[drives]), python_checks=["other"])
    with pytest.raises(TaskError, match="can be nested in file_exported"):
        validate_task(_task(checks=[{"type": "file_exported", "format": "step",
                                     "checks": [{"type": "python", "function": "known"}]}]), python_checks=["known"])
    with pytest.raises(TaskError, match="fixture part.step not found"):
        validate_task(_task(start="part.step"), "t.json", fixtures_dir=str(tmp_path))
    with pytest.raises(TaskError, match="file name in the fixtures folder"):
        validate_task(_task(start="../x.step"))


def test_load_suite_checks_file_names_and_duplicates(tmp_path):
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tasks / "a.json").write_text(json.dumps(_task(id="b")))
    with pytest.raises(TaskError, match="file name must be the task id"):
        load_suite(str(tasks))
    (tasks / "a.json").write_text(json.dumps(_task(id="a", checks=[{"type": "python", "function": "f"}])))
    with pytest.raises(TaskError, match="no function 'f'"):
        load_suite(str(tasks))
    (tmp_path / "checks.py").write_text("def f(env):\n    return True\n")
    suite = load_suite(str(tasks))
    assert suite.root == str(tmp_path) and suite.get("a").checks[0]["function"] == "f"
    assert load_suite(str(tasks / "a.json")).tasks[0].id == "a"
    with pytest.raises(TaskError, match="no tasks found"):
        load_suite(str(tmp_path / "missing"))


# ----------------------------------------------------------------------
# checks against fake shape descriptions
# ----------------------------------------------------------------------

def cyl(x, y, r=2.5, hole=True, through=True, axis=(0, 0, 1), z=0.0):
    return {"radius": r, "axis": list(axis), "point": [x, y, z], "length": 6.0, "hole": hole,
            "through": through if hole else None, "faces": 1}


def plate(**over):
    d = C.empty_description()
    d.update({
        "objects": [{"name": "Body", "label": "Plate", "type": "PartDesign::Body"}],
        "solids": 1, "valid": True, "errors": [],
        "bbox": {"min": [0, 0, 0], "max": [80, 50, 6], "size": [80, 50, 6]},
        "volume": 23528.76, "area": 9437.5,
        "cylinders": [cyl(8, 8), cyl(72, 8), cyl(8, 42), cyl(72, 42), cyl(1, 1, r=1, hole=False)],
        "partdesign": {"bodies": 1, "objects": 1, "features": ["Pad", "Pocket"]},
        "parameters": {"thickness": {"value": 6.0, "sheet": "Params", "cell": "B2", "content": "=6 mm"}},
    })
    d.update(over)
    return d


def run1(check, desc=None, text="", key="0"):
    return C.run_check(check, plate() if desc is None else desc, text, key)


def test_solids_and_valid():
    assert run1({"type": "solids", "equals": 1}) == (True, "1 solid")
    ok, detail = run1({"type": "solids", "equals": 1}, plate(solids=2))
    assert not ok and detail == "2 solids (expected 1)"
    assert run1({"type": "solids", "min": 1, "max": 3}, plate(solids=2))[0]
    assert run1({"type": "valid"})[0]
    ok, detail = run1({"type": "valid"}, plate(valid=False, errors=["2 open shell(s)"]))
    assert not ok and "open shell" in detail
    assert not run1({"type": "valid"}, C.empty_description())[0]


def test_bbox():
    assert run1({"type": "bbox", "size": [80, 50, 6], "tol": 0.01}) == (True, "size 80 x 50 x 6")
    ok, detail = run1({"type": "bbox", "size": [80, 50, 8]})
    assert not ok and "expected 80 x 50 x 8" in detail
    assert not run1({"type": "bbox", "size": [6, 50, 80]})[0]
    assert run1({"type": "bbox", "size": [6, 50, 80], "any_orientation": True})[0]
    assert run1({"type": "bbox", "min": [0, 0, 0], "max": [80, 50, 6], "center": [40, 25, 3]})[0]
    assert not run1({"type": "bbox", "center": [0, 0, 3]})[0]
    assert run1({"type": "bbox", "size": [80, 50, 6]}, C.empty_description()) == (False, "no geometry")


def test_volume_and_area():
    assert run1({"type": "volume", "value": 23528.76})[0]
    assert run1({"type": "volume", "value": 23540, "rel": 0.001})[0]
    ok, detail = run1({"type": "volume", "value": 24000})
    assert not ok and "expected 24000 ±0.1%" in detail
    assert run1({"type": "volume", "value": 23530, "tol": 2})[0]
    assert not run1({"type": "volume", "value": 23530, "tol": 1})[0]
    assert run1({"type": "area", "value": 9437.5})[0]


def test_cyl_faces():
    assert run1({"type": "cyl_faces", "radius": 2.5, "count": 4, "through": True}) == (True, "4 cylinders r=2.5 through")
    assert run1({"type": "cyl_faces", "radius": 1, "count": 1, "hole": False, "axis": "z"})[0]
    assert not run1({"type": "cyl_faces", "radius": 1, "count": 1, "hole": True})[0]
    assert not run1({"type": "cyl_faces", "radius": 2.5, "count": 4, "axis": "x"})[0]
    blind = plate(cylinders=[cyl(8, 8), cyl(72, 8, through=False)])
    ok, detail = run1({"type": "cyl_faces", "radius": 2.5, "count": 4, "through": True}, blind)
    assert not ok and "1 cylinder r=2.5 through (expected 4)" in detail and "r=2.5 hole along z x1" in detail
    assert run1({"type": "cyl_faces", "radius": 2.5, "min": 2, "max": 2}, blind)[0]
    assert run1({"type": "cyl_faces", "radius": 2.505, "count": 4, "tol": 0.01})[0]


def test_uses_partdesign():
    assert run1({"type": "uses_partdesign", "features": ["Pocket"]})[0]
    ok, detail = run1({"type": "uses_partdesign", "features": ["Hole"]})
    assert not ok and "no Hole feature" in detail
    part = plate(objects=[{"name": "Cut", "label": "Cut", "type": "Part::Cut"}],
                 partdesign={"bodies": 0, "objects": 1, "features": []})
    ok, detail = run1({"type": "uses_partdesign"}, part)
    assert not ok and "Part::Cut" in detail
    assert not run1({"type": "uses_partdesign"}, plate(partdesign={"bodies": 1, "objects": 2, "features": []}))[0]


def test_parameter():
    assert run1({"type": "parameter", "name": "thickness", "value": 6}) == (True, "thickness = 6")
    assert run1({"type": "parameter", "name": ["t", "Thickness"]})[0]  # alternatives, case-insensitive
    ok, detail = run1({"type": "parameter", "name": "width"})
    assert not ok and "aliases: thickness" in detail
    assert not run1({"type": "parameter", "name": "thickness", "value": 8})[0]
    assert run1({"type": "parameter", "value": 6})[0]  # any alias with that value
    assert not run1({"type": "parameter", "value": 7})[0]
    assert C.find_parameter({"hole_d": {}}, "holeD") == "hole_d"


def test_expression_drives_reads_the_probe():
    check = {"type": "expression_drives", "parameter": "thickness", "value": 10,
             "checks": [{"type": "bbox", "size": [80, 50, 10]}, {"type": "solids", "equals": 1}]}
    changed = plate(bbox={"min": [0, 0, 0], "max": [80, 50, 10], "size": [80, 50, 10]}, parameter="thickness")
    ok, detail = run1(check, plate(probes={"3": changed}), key="3")
    assert ok and detail.startswith("with thickness = 10: size 80 x 50 x 10")
    ok, detail = run1(check, plate(probes={"3": dict(plate(), parameter="thickness")}), key="3")
    assert not ok and "expected 80 x 50 x 10" in detail
    assert run1(check, plate(probes={"3": {"error": "no spreadsheet alias thickness"}}), key="3") == (
        False, "no spreadsheet alias thickness")
    assert run1(check, plate(), key="3") == (False, "not measured")
    # a python check inside reads its result from the changed model's description, under its own index
    check["checks"].append({"type": "python", "function": "hole_positions"})
    ok, detail = run1(check, plate(probes={"3": dict(changed, python={"2": {"ok": True, "detail": "holes at (8, 8)"}})}), key="3")
    assert ok and detail.endswith("1 solid; holes at (8, 8)")
    ok, detail = run1(check, plate(probes={"3": dict(changed, python={"2": {"ok": False, "detail": "no hole at (8, 8)"}})}), key="3")
    assert not ok and detail == "with thickness = 10: python: no hole at (8, 8)"
    assert not run1(check, plate(probes={"3": changed}), key="3")[0]  # the nested check was not run


def test_file_exported():
    step = {"format": "step", "bytes": 1200, "shape": plate()}
    files = {"out/plate.step": step, "plate.stl": {"format": "stl", "bytes": 0, "shape": None}}
    d = plate(files=files)
    assert run1({"type": "file_exported", "path": "./out/plate.step"}, d)[0]
    assert run1({"type": "file_exported", "format": "step", "checks": [{"type": "volume", "value": 23528.76}]}, d)[0]
    ok, detail = run1({"type": "file_exported", "format": "step", "checks": [{"type": "solids", "equals": 2}]}, d)
    assert not ok and "out/plate.step: solids: 1 solid (expected 2)" in detail
    assert run1({"type": "file_exported", "format": "stl"}, d) == (False, "plate.stl is empty")
    ok, detail = run1({"type": "file_exported", "path": "x.iges"}, d)
    assert not ok and "files: out/plate.step, plate.stl" in detail
    broken = plate(files={"a.step": {"format": "step", "bytes": 10, "shape": None, "error": "bad header"}})
    assert run1({"type": "file_exported", "format": "step"}, broken) == (False, "a.step could not be read: bad header")
    assert C.file_format("A.STP") == "step" and C.file_format("x.3mf") == "3mf" and C.file_format("x") is None


def test_answer_number_and_number_extraction():
    assert C.extract_numbers("Volume: 23,528.76 mm³ (23.53 cm³), 4 holes, M3, -2.5e1 and −3") == [
        23528.76, 23.53, 4.0, -25.0, -3.0]
    assert C.extract_numbers("80x50 plate, 1 234.5 g") == [80.0, 1234.5]
    check = {"type": "answer_number", "value": 23528.76, "rel": 0.002}
    assert run1(check, text="The volume is about 23,530 mm³.")[0]
    ok, detail = run1(check, text="The volume is 24 cm³.")
    assert not ok and "found 24" in detail
    assert run1({"type": "answer_number", "value": [23528.76, 23.53]}, text="It is 23.5 cm³")[0]
    assert run1({"type": "answer_number", "value": 59.24, "tol": 0.05}, text="59.237 mm")[0]
    assert not run1(check, text="")[0]


def test_python_check_reads_the_recorded_result():
    d = plate(python={"5": {"ok": False, "detail": "no hole at (8, 8)"}})
    assert run1({"type": "python", "function": "f"}, d, key="5") == (False, "no hole at (8, 8)")
    assert run1({"type": "python", "function": "f"}, plate(), key="5") == (False, "not run")


def test_evaluate_keeps_order_labels_and_survives_bad_data():
    checks = [{"type": "solids", "equals": 1}, {"type": "bbox", "size": [1, 1, 1], "label": "tiny"}]
    out = C.evaluate(checks, plate())
    assert [c["ok"] for c in out] == [True, False] and out[1]["label"] == "tiny"
    out = C.evaluate([{"type": "volume", "value": 1}], {"volume": "not a number"})
    assert not out[0]["ok"] and "could not evaluate" in out[0]["detail"]


# ----------------------------------------------------------------------
# reports
# ----------------------------------------------------------------------

def fake_run(profile, task, repeat=1, passed=True, category="holes", **over):
    r = {"profile": profile, "task": task, "category": category, "repeat": repeat, "passed": passed,
         "status": "done", "error": None, "steps": 4, "tool_calls": 6, "tool_errors": 1, "run_python": 0,
         "tokens": {"input": 1000, "cached": 9000, "cache_write": 500, "output": 300}, "seconds": 12.0,
         "dir": "runs/%s/%s-%d" % (profile, task, repeat), "transcript": "runs/%s/%s-%d/transcript.md" % (profile, task, repeat),
         "checks": [{"type": "solids", "ok": True, "detail": "1 solid"}]}
    if not passed:
        r["checks"].append({"type": "cyl_faces", "ok": False, "detail": "3 cylinders <r=2.5> (expected 4)"})
    r.update(over)
    return r


def fake_results():
    return {
        "started": "2026-12-01T10:00:00", "finished": "2026-12-01T10:30:00", "mode": "live", "freecad": "1.0.0",
        "openfillet": "0.1.0", "options": {"repeat": 2, "python": "allow"},
        "profiles": [{"label": "A", "model": "model-a", "prices": {"price_in_per_mtok": 3, "price_out_per_mtok": 15,
                                                                    "price_cached_per_mtok": 0.3}},
                     {"label": "B|x", "model": "model-b"}],
        "tasks": [{"id": "plate", "category": "holes"}, {"id": "cube", "category": "primitives"}],
        "runs": [fake_run("A", "plate"), fake_run("A", "plate", 2), fake_run("A", "cube", category="primitives"),
                 fake_run("A", "cube", 2, category="primitives"),
                 fake_run("B|x", "plate", passed=False), fake_run("B|x", "plate", 2),
                 fake_run("B|x", "cube", category="primitives", passed=False, status="max_steps",
                          error="Stopped after 40 model calls (step limit)."),
                 fake_run("B|x", "cube", 2, category="primitives")],
    }


def test_run_cost():
    tokens = {"input": 1000, "cached": 9000, "cache_write": 500, "output": 300}
    prices = {"price_in_per_mtok": 3, "price_out_per_mtok": 15, "price_cached_per_mtok": 0.3}
    assert run_cost(tokens, prices) == pytest.approx((1000 * 3 + 9000 * 0.3 + 500 * 3 + 300 * 15) / 1e6)
    assert run_cost(tokens, {"price_in_per_mtok": 3}) is None
    assert run_cost(tokens, {}) is None


def test_summary_and_markdown_report(tmp_path):
    results = finish_results(fake_results())
    s = results["summary"]
    assert s["overall"] == {"runs": 8, "passed": 6, "pass_rate": 0.75}
    assert s["profiles"]["A"]["pass_rate"] == 1.0 and s["profiles"]["A"]["cost"] == pytest.approx(4 * 0.0117)
    assert s["profiles"]["B|x"]["cost"] is None and s["profiles"]["B|x"]["tasks_solved"] == 2
    assert s["profiles"]["B|x"]["statuses"] == {"done": 3, "max_steps": 1}
    assert s["categories"]["holes"]["B|x"] == {"runs": 2, "passed": 1, "pass_rate": 0.5}
    assert s["tasks"]["cube"]["B|x"] == {"runs": 2, "passed": 1}
    md = render_markdown(results)
    assert "| A | model-a | **100%** (4/4) | 2/2 |" in md
    assert "| B\\|x | model-b | **50%** (2/4) |" in md  # table cells are escaped
    assert "| holes | 1 | 100% (2/2) | 50% (1/2) |" in md
    assert "[1/2](#fail-b-x-plate-1)" in md and '<a id="fail-b-x-plate-1"></a>' in md
    assert "Stopped after 40 model calls" in md and "\\<r=2.5\\>" in md
    assert "[transcript](runs/B|x/cube-1/transcript.md)" in md
    assert "$0.0468" in md and "Run endings: A: done 4; B\\|x: done 3, max_steps 1" in md
    html = render_html(results)
    assert "&lt;r=2.5&gt;" in html and "<r=2.5>" not in html and 'id="fail-b-x-cube-1"' in html
    paths = write_reports(str(tmp_path), results)
    assert [os.path.basename(p) for p in paths] == ["results.json", "report.md", "report.html"]
    assert json.loads((tmp_path / "results.json").read_text())["summary"]["overall"]["passed"] == 6


# ----------------------------------------------------------------------
# cassettes
# ----------------------------------------------------------------------

class SequenceHttp:
    """HttpClient stand-in that serves one list of SSE events per request."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def stream_sse(self, url, headers, body, cancel=None):
        self.requests.append({"url": url, "headers": headers, "body": json.loads(json.dumps(body))})
        item = self.responses.pop(0)
        if callable(item):
            item = item(cancel)
        if isinstance(item, Exception):
            raise item
        for ev in item:
            yield None, ev if isinstance(ev, str) else json.dumps(ev)

    def post_json(self, url, headers, body, cancel=None):
        self.requests.append({"url": url, "headers": headers, "body": body})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def get_json(self, url, headers, cancel=None):
        return self.post_json(url, headers, None, cancel)


def oa_chunk(**delta):
    finish = delta.pop("finish", None)
    return {"model": "m-1", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def oa_tool_call(name, args, call_id="call_1"):
    return [oa_chunk(tool_calls=[{"index": 0, "id": call_id, "type": "function",
                                  "function": {"name": name, "arguments": json.dumps(args)}}]),
            oa_chunk(finish="tool_calls"),
            {"model": "m-1", "choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 50,
                                                      "prompt_tokens_details": {"cached_tokens": 800}}},
            "[DONE]"]


def oa_text(text):
    return [oa_chunk(content=text), oa_chunk(finish="stop"),
            {"model": "m-1", "choices": [], "usage": {"prompt_tokens": 1200, "completion_tokens": 20}}, "[DONE]"]


def test_recording_and_replay_http():
    inner = SequenceHttp([oa_text("hi"), {"ok": 1},
                          HTTPStatusError(529, '{"error": {"message": "busy"}}', {"retry-after": "1", "x-secret": "s"})])
    cassette = Cassette({"task": "t"})
    rec = RecordingHttp(inner, cassette)
    url = "https://api.example.com/v1/chat/completions?key=SECRET&alt=sse"
    events = list(rec.stream_sse(url, {"Authorization": "Bearer SECRET"}, {"messages": [{}, {}]}))
    assert len(events) == 4
    assert rec.post_json("https://x/v1/y", {}, {"contents": [{}]}) == {"ok": 1}
    with pytest.raises(HTTPStatusError):
        rec.post_json("https://x/v1/y", {}, {"messages": []})
    dumped = json.dumps(cassette.to_dict())
    assert "SECRET" not in dumped and "x-secret" not in dumped
    first = cassette.interactions[0]
    assert first["url"] == "https://api.example.com/v1/chat/completions?key=REDACTED&alt=sse" and first["messages"] == 2
    assert cassette.interactions[2]["error"]["headers"] == {"retry-after": "1"}

    replay = ReplayHttp(Cassette(None, json.loads(dumped)["interactions"]))
    assert list(replay.stream_sse(url.replace("SECRET", "OTHER"), {}, {"messages": [{}, {}]})) == events
    assert replay.post_json("https://x/v1/y", {}, {"contents": [{}]}) == {"ok": 1}
    with pytest.raises(HTTPStatusError) as exc:
        replay.post_json("https://x/v1/y", {}, {"messages": []})
    assert exc.value.status == 529 and exc.value.retryable
    with pytest.raises(CassetteError, match="no response for request 4"):
        replay.post_json("https://x/v1/y", {}, {})

    replay = ReplayHttp(Cassette(None, json.loads(dumped)["interactions"]))
    with pytest.raises(CassetteError, match="does not match"):
        list(replay.stream_sse("https://other/v1/chat/completions", {}, {"messages": [{}, {}]}))
    replay = ReplayHttp(Cassette(None, json.loads(dumped)["interactions"]))
    with pytest.raises(CassetteError, match="has 3 messages but the recording had 2"):
        list(replay.stream_sse(url, {}, {"messages": [{}, {}, {}]}))


def test_recorded_stream_errors_and_cancellation_replay():
    inner = SequenceHttp([[oa_chunk(content="par")], ConnectionError("reset")])
    cassette = Cassette()
    rec = RecordingHttp(inner, cassette)
    assert len(list(rec.stream_sse("https://x/v1/c", {}, {"messages": []}))) == 1
    with pytest.raises(ConnectionError):
        list(rec.stream_sse("https://x/v1/c", {}, {"messages": []}))
    assert cassette.interactions[1]["error"]["kind"] == "connection"
    replay = ReplayHttp(cassette)
    list(replay.stream_sse("https://x/v1/c", {}, {"messages": []}))
    with pytest.raises(ConnectionError, match="reset"):
        list(replay.stream_sse("https://x/v1/c", {}, {"messages": []}))
    cancelled = ReplayHttp(Cassette(None, [{"call": "stream_sse", "url": "u", "events": [], "error": {"kind": "cancelled"}}]))
    with pytest.raises(CancelledError):
        list(cancelled.stream_sse("u", {}, {}))


def test_cassette_files(tmp_path):
    path = str(tmp_path / "p" / "t-1.json")
    c = Cassette({"task": "t", "profile": {"name": "P", "kind": "openai", "api_key": "sk-1", "extra_headers": {"a": "b"},
                                           "base_url": "https://user:pw@host:8443/v1?api_key=k&x=1"}})
    c.interactions.append({"call": "get_json", "url": "u", "response": [1]})
    c.save(path)
    loaded = Cassette.load(path)
    assert loaded.meta["profile"] == {"name": "P", "kind": "openai", "base_url": "https://host:8443/v1?api_key=REDACTED&x=1"}
    assert loaded.interactions == [{"call": "get_json", "url": "u", "response": [1]}] and loaded.meta["recorded"]
    assert find_cassettes(str(tmp_path)) == [path]
    (tmp_path / "bad.json").write_text("{}")
    with pytest.raises(CassetteError, match="not a cassette"):
        Cassette.load(str(tmp_path / "bad.json"))
    assert redact_url("https://h/p") == "https://h/p"
    assert sanitize_profile({"api_key": "x", "model": "m"}) == {"model": "m"}


# ----------------------------------------------------------------------
# runner, with a fake FreeCAD backend and a fake HTTP transport
# ----------------------------------------------------------------------

class FakeCtx(ToolContext):
    App = None
    gui_available = False

    def __init__(self):
        super().__init__()
        self.calls = []

    def invoke(self, tool, args):
        self.calls.append((tool.name, args))
        return {"created": {"name": "Box", "volume": 24000.0}}


class FakeBackend:
    """Stands in for FreeCAD: measuring returns a fixed description."""

    def __init__(self, description=None, broken=()):
        self.description = description or plate()
        self.broken = set(broken)
        self.ctx = None
        self.fixtures = []

    def version(self):
        return "9.9.9"

    def setup(self, fixture, files_dir):
        if fixture and os.path.basename(fixture) in self.broken:
            raise RuntimeError("cannot import %s" % os.path.basename(fixture))
        self.fixtures.append(fixture)
        self.ctx = FakeCtx()
        return self.ctx

    def open(self, path):
        if os.path.basename(path) in self.broken:
            raise RuntimeError("cannot open %s" % os.path.basename(path))
        self.opened = path
        self.ctx = FakeCtx()
        return self.ctx

    def run_solution(self, path, ctx, files_dir, fixture):
        return "reference answer 42"

    def save(self, path):
        with open(path, "w") as fh:
            fh.write("fcstd")

    def measure(self, ctx, checks, files_dir, text, checks_file):
        return json.loads(json.dumps(self.description))

    def teardown(self):
        pass


def make_suite(tmp_path, tasks):
    folder = tmp_path / "suite" / "tasks"
    folder.mkdir(parents=True)
    (tmp_path / "suite" / "fixtures").mkdir()
    (tmp_path / "suite" / "fixtures" / "part.step").write_text("ISO-10303-21;")
    for t in tasks:
        (folder / ("%s.json" % t["id"])).write_text(json.dumps(t))
    return load_suite(str(folder))


def make_config(tmp_path, prices=None):
    profile = {"id": "p1", "name": "Local", "kind": "openai", "model": "m-1", "base_url": "https://api.example.com/v1",
               "preset": "custom", "api_key": "sk-test-secret", "options": dict(prices or {})}
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"profiles": [profile], "active_profile": "p1"}))
    return str(path)


def factory_with(http):
    def factory(settings, profile, **kw):
        from openfillet.copilot import create_agent

        agent = create_agent(settings, profile, **kw)
        agent.provider.http = http
        return agent

    return factory


TASK = {"id": "box", "category": "primitives", "start": None, "turns": ["Make a box."],
        "checks": [{"type": "solids", "equals": 1}, {"type": "answer_number", "value": 24000}]}


def test_record_then_replay_without_keys(tmp_path):
    suite = make_suite(tmp_path, [TASK])
    config = make_config(tmp_path, {"price_in_per_mtok": 2, "price_out_per_mtok": 10})
    http = SequenceHttp([oa_tool_call("create_primitive", {"kind": "box", "length": 40, "width": 30, "height": 20}),
                         oa_text("The box volume is 24,000 mm³.")])
    out = tmp_path / "out"
    backend = FakeBackend()
    options = BenchOptions(out_dir=str(out), mode="record", cassette_dir=str(tmp_path / "cass"), isolate=False, config=config)
    lines = []
    results = run_bench(suite, suite.tasks, [ProfileRef.parse("Local")], options, log=lines.append,
                        backend=backend, agent_factory=factory_with(http))
    run = results["runs"][0]
    assert run["passed"], run
    assert (run["status"], run["steps"], run["tool_calls"], run["tool_errors"], run["turns"]) == ("done", 2, 1, 0, 1)
    assert run["tokens"] == {"input": 200 + 1200, "cached": 800, "cache_write": 0, "output": 70}
    assert run["model"] == "m-1" and run["cost"] == pytest.approx((1400 * 2 + 800 * 2 + 70 * 10) / 1e6)
    assert backend.ctx.calls == [("create_primitive", {"kind": "box", "length": 40, "width": 30, "height": 20,
                                                       "subtractive": False})]
    assert "Headless run" in http.requests[0]["body"]["messages"][0]["content"]  # bench note in the system prompt
    assert "manage_document" not in json.dumps(http.requests[0]["body"]["tools"])
    run_dir = out / "runs" / "Local" / "box-1"
    for name in ("result.json", "transcript.json", "transcript.md", "model.FCStd", "measured.json"):
        assert (run_dir / name).exists(), name
    assert "PASS" in lines[-1] and lines[0].startswith("1 run(s): 1 task(s) x 1 profile(s), mode record")
    for name in ("results.json", "report.md", "report.html"):
        assert (out / name).exists()
    cassette = tmp_path / "cass" / "Local" / "box-1.json"
    text = cassette.read_text()
    assert "sk-test-secret" not in text and "Authorization" not in text
    meta = json.loads(text)
    assert meta["label"] == "Local" and meta["profile"]["model"] == "m-1" and len(meta["interactions"]) == 2

    # Replay: no settings file, no key, no network - the profile comes from the cassette.
    replayed = run_bench(suite, suite.tasks, [], BenchOptions(out_dir=str(tmp_path / "out2"), mode="replay",
                                                              cassette_dir=str(tmp_path / "cass"), isolate=False),
                         log=lambda s: None, backend=FakeBackend())
    again = replayed["runs"][0]
    assert again["passed"] and again["tool_calls"] == 1 and again["tokens"] == run["tokens"]
    assert replayed["profiles"][0]["prices"] == {"price_in_per_mtok": 2, "price_out_per_mtok": 10}

    # A cassette that ends early fails that run with a clear error.
    data = json.loads(text)
    data["interactions"] = data["interactions"][:1]
    cassette.write_text(json.dumps(data))
    broken = run_bench(suite, suite.tasks, [], BenchOptions(out_dir=str(tmp_path / "out3"), mode="replay",
                                                            cassette_dir=str(tmp_path / "cass"), isolate=False),
                       log=lambda s: None, backend=FakeBackend())
    run = broken["runs"][0]
    assert not run["passed"] and run["status"] == "error" and "no response for request 2" in run["error"]


def test_timeout_and_failures_do_not_stop_the_run(tmp_path):
    slow = dict(TASK, id="slow", timeout=0.3)
    edit = dict(TASK, id="edit", start="part.step")
    wrong = dict(TASK, id="wrong", checks=[{"type": "solids", "equals": 2}])
    suite = make_suite(tmp_path, [slow, edit, wrong])
    config = make_config(tmp_path)

    def hang(cancel):
        cancel.wait(10)
        return CancelledError("cancelled")

    http = SequenceHttp([hang, oa_text("done")])  # edit fails before calling the model; then slow, wrong
    results = run_bench(suite, suite.tasks, [ProfileRef.parse("Local")],
                        BenchOptions(out_dir=str(tmp_path / "out"), isolate=False, config=config),
                        log=lambda s: None, backend=FakeBackend(broken={"part.step"}), agent_factory=factory_with(http))
    by_task = {r["task"]: r for r in results["runs"]}
    assert by_task["edit"]["status"] == "error" and "cannot import part.step" in by_task["edit"]["error"]
    assert by_task["slow"]["status"] == "timeout" and "0.3 s time limit" in by_task["slow"]["error"]
    assert by_task["slow"]["seconds"] < 5
    assert by_task["wrong"]["status"] == "done" and not by_task["wrong"]["passed"]
    assert by_task["wrong"]["checks"][0]["detail"] == "1 solid (expected 2)"
    assert results["summary"]["overall"]["passed"] == 0
    assert (tmp_path / "out" / "runs" / "Local" / "edit-1" / "error.txt").exists()


def test_python_modes_and_model_override(tmp_path):
    suite = make_suite(tmp_path, [TASK])
    config = make_config(tmp_path)
    http = SequenceHttp([oa_tool_call("run_python", {"code": "print(1)"}), oa_text("ok")])
    results = run_bench(suite, suite.tasks, [ProfileRef.parse("Local=m-2")],
                        BenchOptions(out_dir=str(tmp_path / "out"), isolate=False, config=config, python="deny"),
                        log=lambda s: None, backend=FakeBackend(), agent_factory=factory_with(http))
    run = results["runs"][0]
    assert run["profile"] == "Local=m-2" and http.requests[0]["body"]["model"] == "m-2"
    assert (run["run_python"], run["run_python_declined"], run["tool_errors"]) == (1, 1, 1)
    assert results["profiles"][0]["model"] == "m-2"

    http = SequenceHttp([oa_text("ok")])
    run_bench(suite, suite.tasks, [ProfileRef.parse("Local")],
              BenchOptions(out_dir=str(tmp_path / "out2"), isolate=False, config=config, python="off"),
              log=lambda s: None, backend=FakeBackend(), agent_factory=factory_with(http))
    assert "run_python" not in json.dumps(http.requests[0]["body"]["tools"])


def test_solutions_mode_and_repeats(tmp_path):
    checks = [{"type": "solids", "equals": 1}, {"type": "answer_number", "value": 42}]
    suite = make_suite(tmp_path, [dict(TASK, checks=checks), dict(TASK, id="edit", start="part.step", checks=checks)])
    backend = FakeBackend()
    results = run_bench(suite, suite.tasks, [], BenchOptions(out_dir=str(tmp_path / "out"), mode="solutions",
                                                             isolate=False, repeat=2),
                        log=lambda s: None, backend=backend)
    assert [(r["profile"], r["task"], r["repeat"]) for r in results["runs"]] == [
        ("reference", "box", 1), ("reference", "box", 2), ("reference", "edit", 1), ("reference", "edit", 2)]
    assert all(r["passed"] for r in results["runs"]) and results["runs"][0]["final_text"] == "reference answer 42"
    assert backend.fixtures[2].endswith("part.step")


def test_profile_ref_parse():
    assert ProfileRef.parse("OpenAI") == ProfileRef(label="OpenAI", ref="OpenAI", model=None)
    ref = ProfileRef.parse("Ollama (local)=qwen3:14b")
    assert (ref.label, ref.ref, ref.model, ref.slug) == ("Ollama (local)=qwen3:14b", "Ollama (local)", "qwen3:14b",
                                                         "Ollama-local-qwen3-14b")


# ----------------------------------------------------------------------
# isolated runs: the worker process (faked, so no FreeCAD is needed)
# ----------------------------------------------------------------------

def _spec(tmp_path, timeout=5.0):
    return R.RunSpec(task=dict(TASK, path=""), suite_root=str(tmp_path), tasks_dir=str(tmp_path),
                     profile={"label": "P", "ref": "P", "model": None, "data": None}, repeat=1,
                     run_dir=str(tmp_path / "out" / "runs" / "P" / "box-1"), out_dir=str(tmp_path / "out"), timeout=timeout)


def test_worker_crash_timeout_and_result(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "worker_command", lambda: [sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"])
    res = R.spawn(_spec(tmp_path), grace=10)
    assert res["status"] == "crashed" and "code 3" in res["error"] and "boom" in res["error"]

    monkeypatch.setattr(R, "worker_command", lambda: [sys.executable, "-c", "import time; time.sleep(30)"])
    res = R.spawn(_spec(tmp_path, timeout=0.2), grace=0.3)
    assert res["status"] == "timeout" and "killed after" in res["error"] and res["seconds"] < 10

    code = ("import json, os; spec = json.load(open(os.environ['OPENFILLET_BENCH_SPEC'])); "
            "json.dump({'task': spec['task']['id'], 'passed': True, 'status': 'done'}, "
            "open(os.path.join(spec['run_dir'], 'result.json'), 'w'))")
    monkeypatch.setattr(R, "worker_command", lambda: [sys.executable, "-c", code])
    res = R.spawn(_spec(tmp_path), grace=10)
    assert res == {"task": "box", "passed": True, "status": "done"}
    spec_file = json.loads((tmp_path / "out" / "runs" / "P" / "box-1" / "spec.json").read_text())
    assert spec_file["task"]["id"] == "box" and "api_key" not in json.dumps(spec_file)


def test_parallel_isolated_runs(tmp_path, monkeypatch):
    code = ("import json, os, time; spec = json.load(open(os.environ['OPENFILLET_BENCH_SPEC'])); time.sleep(0.2); "
            "json.dump({'profile': 'reference', 'task': spec['task']['id'], 'repeat': spec['repeat'], 'passed': True, "
            "'status': 'done', 'category': 'c'}, open(os.path.join(spec['run_dir'], 'result.json'), 'w'))")
    monkeypatch.setattr(R, "worker_command", lambda: [sys.executable, "-c", code])
    suite = make_suite(tmp_path, [TASK])
    lock, seen = threading.Lock(), []

    def log(line):
        with lock:
            seen.append(line)

    results = run_bench(suite, suite.tasks, [], BenchOptions(out_dir=str(tmp_path / "out"), mode="solutions", repeat=4,
                                                             jobs=4), log=log)
    assert [r["repeat"] for r in results["runs"]] == [1, 2, 3, 4] and results["summary"]["overall"]["passed"] == 4
    assert len(seen) == 5


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------

def test_cli_bench(capsys, tmp_path, monkeypatch):
    from openfillet import cli

    assert cli.main(["bench", "--list", "--category", "holes"]) == 0
    out = capsys.readouterr().out
    assert "plate-4-holes" in out and "task(s) in" in out and "box-basic" not in out
    assert cli.main(["bench", "--list", "--task", "nothing-*"]) == 2
    bad = tmp_path / "tasks"
    bad.mkdir()
    (bad / "x.json").write_text("{")
    assert cli.main(["bench", "--tasks", str(bad)]) == 2
    assert "Invalid tasks" in capsys.readouterr().err

    config = make_config(tmp_path)
    assert cli.main(["--config", config, "bench", "--profile", "Nope"]) == 2
    assert "unknown profile 'Nope'" in capsys.readouterr().err
    monkeypatch.delitem(sys.modules, "FreeCAD", raising=False)  # as from the installed command
    monkeypatch.setattr(cli, "find_freecad", lambda: False)
    handed = []
    monkeypatch.setattr(cli, "run_in_freecad", lambda args, argv: handed.append(argv) or 7)
    assert cli.main(["--config", config, "bench", "--profile", "Local"]) == 7  # runs again inside FreeCAD
    assert handed == [["--config", config, "bench", "--profile", "Local"]]

    monkeypatch.setattr(cli, "find_freecad", lambda: True)
    seen = {}

    def fake_run_bench(suite, tasks, profiles, options):
        seen.update(tasks=[t.id for t in tasks], profiles=[p.label for p in profiles], options=options)
        return {"summary": {"overall": {"runs": 2, "passed": 1, "pass_rate": 0.5}}}

    monkeypatch.setattr(R, "run_bench", fake_run_bench)
    args = ["--config", config, "bench", "--profile", "Local", "--profile", "Local=m-2", "--task", "plate-4-holes",
            "--repeat", "3", "--jobs", "2", "--timeout", "90", "--python", "deny", "--out", str(tmp_path / "o")]
    assert cli.main(args) == 0
    assert seen["tasks"] == ["plate-4-holes"] and seen["profiles"] == ["Local", "Local=m-2"]
    o = seen["options"]
    assert (o.repeat, o.jobs, o.timeout, o.python, o.mode, o.isolate) == (3, 2, 90.0, "deny", "live", True)
    assert cli.main(args + ["--min-pass-rate", "0.9"]) == 1
    assert cli.main(["bench", "--replay", str(tmp_path / "missing")]) == 2
    assert cli.main(["bench", "--replay", str(tmp_path), "--in-process"]) == 0 and seen["options"].mode == "replay"
    assert not seen["options"].isolate

    os.environ.pop("NO_KEY_ENV_FOR_TEST", None)
    keyless = tmp_path / "keyless.json"
    keyless.write_text(json.dumps({"profiles": [{"id": "a", "name": "Cloud", "kind": "anthropic", "model": "m",
                                                 "preset": "anthropic", "api_key_env": "NO_KEY_ENV_FOR_TEST"}]}))
    assert cli.main(["--config", str(keyless), "bench"]) == 2
    assert "has no API key (set NO_KEY_ENV_FOR_TEST)" in capsys.readouterr().err
    # --config also works after the command
    assert cli.main(["bench", "--config", str(keyless)]) == 2
    assert "has no API key (set NO_KEY_ENV_FOR_TEST)" in capsys.readouterr().err
    assert cli.main(["bench", "--config", config, "--profile", "Nope"]) == 2
    assert "unknown profile 'Nope'" in capsys.readouterr().err


def test_check_file_checks_a_saved_document(tmp_path):
    """``bench --check``: a file is measured against one task; checks it has no data for are skipped."""
    suite = make_suite(tmp_path, [{"id": "t", "category": "c", "start": None, "turns": ["make it", "how far apart?"], "checks": [
        {"type": "solids", "equals": 1},
        {"type": "bbox", "label": "80 x 50 x 6 mm", "size": [80, 50, 6]},
        {"type": "answer_number", "label": "64 mm apart", "value": 64},
        {"type": "file_exported", "format": "step"},
    ]}])
    task = suite.get("t")
    res = R.check_file(suite, task, "/models/plate.FCStd", backend=FakeBackend())
    assert res["passed"] and res["freecad"] == "9.9.9" and res["error"] is None
    assert [(c["ok"], bool(c.get("skipped"))) for c in res["checks"]] == [(True, False), (True, False), (False, True), (False, True)]
    report = R.check_file_report(res).splitlines()
    assert report[0] == "t: plate.FCStd" and report[1] == "  pass  solids: 1 solid"
    assert report[2] == "  pass  80 x 50 x 6 mm: size 80 x 50 x 6"
    assert report[3].startswith("  skip  64 mm apart: not checked: give the copilot's answer with --answer")
    assert report[-1].startswith("PASS: 2 of 2 checks passed, 2 skipped (OpenFillet ") and "FreeCAD 9.9.9" in report[-1]

    res = R.check_file(suite, task, "plate.FCStd", answer="They are 64 mm apart.", backend=FakeBackend())
    assert res["passed"] and [c["ok"] for c in res["checks"]] == [True, True, True, False]
    res = R.check_file(suite, task, "plate.FCStd", answer="60 mm", backend=FakeBackend())
    assert not res["passed"] and "FAIL  64 mm apart" in R.check_file_report(res)
    assert R.check_file_report(res).splitlines()[-1].startswith("FAIL: 2 of 3 checks passed, 1 skipped")

    wrong = FakeBackend(plate(bbox={"min": [0, 0, 0], "max": [100, 50, 6], "size": [100, 50, 6]}))
    res = R.check_file(suite, task, "plate.FCStd", backend=wrong)
    assert not res["passed"] and "FAIL  80 x 50 x 6 mm: size 100 x 50 x 6 (expected" in R.check_file_report(res)
    res = R.check_file(suite, task, "plate.FCStd", backend=FakeBackend(broken={"plate.FCStd"}))
    assert not res["passed"] and R.check_file_report(res).splitlines()[-1] == "ERROR: RuntimeError: cannot open plate.FCStd"


def test_cli_bench_check(capsys, tmp_path, monkeypatch):
    from openfillet import cli

    model = tmp_path / "plate.FCStd"
    model.write_text("fcstd")
    assert cli.main(["bench", "--check", str(model)]) == 2
    assert "--check needs one task" in capsys.readouterr().err
    assert cli.main(["bench", "--task", "plate-widen", "--check", str(tmp_path / "missing.FCStd")]) == 2
    assert "no file at" in capsys.readouterr().err
    step = tmp_path / "plate.step"
    step.write_text("ISO-10303-21;")
    assert cli.main(["bench", "--task", "plate-widen", "--check", str(step)]) == 2
    assert "FreeCAD document" in capsys.readouterr().err
    assert cli.main(["bench", "--task", "plate-widen", "--answer", "80"]) == 2
    assert "--answer goes with --check" in capsys.readouterr().err

    monkeypatch.delitem(sys.modules, "FreeCAD", raising=False)  # as from the installed command
    monkeypatch.setattr(cli, "find_freecad", lambda: False)
    handed = []
    monkeypatch.setattr(cli, "run_in_freecad", lambda args, argv: handed.append(argv) or 7)
    assert cli.main(["bench", "--task", "plate-widen", "--check", str(model)]) == 7  # runs again inside FreeCAD
    assert handed == [["bench", "--task", "plate-widen", "--check", str(model)]]

    monkeypatch.setattr(cli, "find_freecad", lambda: True)
    seen = {}

    def fake_check_file(suite, task, path, answer=None):
        seen.update(task=task.id, path=path, answer=answer)
        return {"task": task.id, "file": path, "passed": seen.get("pass", True), "error": None, "freecad": "9.9.9",
                "checks": [{"type": "valid", "ok": seen.get("pass", True), "detail": "valid"}]}

    monkeypatch.setattr(R, "check_file", fake_check_file)
    assert cli.main(["bench", "--task", "plate-widen", "--check", str(model), "--answer", "80 mm"]) == 0
    assert (seen["task"], seen["path"], seen["answer"]) == ("plate-widen", str(model), "80 mm")
    assert "PASS: 1 of 1 checks passed" in capsys.readouterr().out
    seen["pass"] = False
    assert cli.main(["bench", "--task", "plate-widen", "--check", str(model)]) == 1
    assert "FAIL  valid" in capsys.readouterr().out


def test_the_plate_test_task():
    """docs/plate-test.md gives the two requests and the checks of this task to testers: keep them in step."""
    task = load_suite().get("plate-widen")
    assert len(task.turns) == 2 and task.tier == "basic"
    assert "80 mm wide" in task.turns[0] and "100 mm" in task.turns[1]
    with open(os.path.join(ROOT, "docs", "plate-test.md"), encoding="utf-8") as fh:
        page = " ".join(fh.read().replace("\n> ", "\n").split())  # the requests are block quotes
    for turn in task.turns:
        assert turn in page, "docs/plate-test.md does not quote the request: %s" % turn


def test_cli_config_before_or_after_the_command():
    from openfillet import cli

    parse = cli.build_parser().parse_args
    for command in (["bench"], ["serve"], ["chat"], ["mcp"], ["profiles"], ["config-path"], ["models"], ["app"]):
        assert parse(command).config is None
        assert parse(["--config", "a.json"] + command).config == "a.json"
        assert parse(command + ["--config", "b.json"]).config == "b.json"
        assert parse(["--config", "a.json"] + command + ["--config", "b.json"]).config == "b.json"
    args = parse(["serve", "--config", "x.json", "--data", "d"])
    assert (args.config, args.data) == ("x.json", "d")
    assert cli._default_to_app(["--config", "x.json"]) == ["--config", "x.json", "app"]


def test_cli_config_path_after_the_command(capsys, tmp_path):
    from openfillet import cli

    path = str(tmp_path / "x.json")
    assert cli.main(["config-path", "--config", path]) == 0
    assert capsys.readouterr().out.strip() == path


# ----------------------------------------------------------------------
# costs and the spending limit
# ----------------------------------------------------------------------

def test_real_runs_use_the_built_in_prices(tmp_path):
    profile = {"base_url": "https://api.anthropic.com", "options": {"effort": "high"}}
    assert R.report_prices("claude-opus-5-5", profile, "live") == {
        "price_in_per_mtok": 4.0, "price_out_per_mtok": 20.0, "price_cached_per_mtok": 0.2, "price_cache_write_per_mtok": 5.0}
    assert R.report_prices("some-new-model", profile, "live") == {}
    assert R.report_prices("claude-opus-5-5", profile, "replay") == {}  # a replay costs nothing
    own = {"price_in_per_mtok": 1, "price_out_per_mtok": 2}
    assert R.report_prices("claude-opus-5-5", {"options": own}, "live") == own


def test_budget_stops_the_benchmark_and_leaves_cut_runs_out(tmp_path):
    suite = make_suite(tmp_path, [dict(TASK, id=i) for i in ("a", "b", "c")])
    config = make_config(tmp_path, {"price_in_per_mtok": 1000, "price_out_per_mtok": 1000})
    box = oa_tool_call("create_primitive", {"kind": "box", "length": 40, "width": 30, "height": 20})
    answer = oa_text("The box volume is 24,000 mm³.")
    http = SequenceHttp([box, answer, box, answer, box, answer])
    free = run_bench(suite, suite.tasks[:1], [ProfileRef.parse("Local")],
                     BenchOptions(out_dir=str(tmp_path / "one"), isolate=False, config=config), log=lambda s: None,
                     backend=FakeBackend(), agent_factory=factory_with(SequenceHttp([box, answer])))
    one = free["runs"][0]["cost"]
    assert one > 0 and "spent" not in free

    # enough for the first run and the first model call of the second
    lines = []
    results = run_bench(suite, suite.tasks, [ProfileRef.parse("Local")],
                        BenchOptions(out_dir=str(tmp_path / "out"), isolate=False, config=config, budget=one * 1.01),
                        log=lines.append, backend=FakeBackend(), agent_factory=factory_with(http))
    assert [r["task"] for r in results["runs"]] == ["a"] and results["summary"]["overall"]["pass_rate"] == 1.0
    assert [u["task"] for u in results["unfinished"]] == ["b", "c"]
    assert len(http.requests) == 3  # the second run stopped before its second call, the third never started
    assert one < results["spent"] < 2 * one
    assert "2 run(s) were not finished" in lines[-1]
    assert "**Incomplete:**" in (tmp_path / "out" / "report.md").read_text(encoding="utf-8")


def test_budget_needs_prices(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "report_prices", lambda *a: {})
    suite = make_suite(tmp_path, [TASK])
    with pytest.raises(ValueError, match="a budget needs prices"):
        run_bench(suite, suite.tasks, [ProfileRef.parse("Local")],
                  BenchOptions(out_dir=str(tmp_path / "out"), isolate=False, config=make_config(tmp_path), budget=1.0),
                  log=lambda s: None, backend=FakeBackend())


def test_a_crashed_run_is_still_paid_for(tmp_path, monkeypatch):
    code = ("import json, os; spec = json.load(open(os.environ['OPENFILLET_BENCH_SPEC'])); "
            "json.dump({'input': 5, 'cached': 4, 'cache_write': 3, 'output': 2}, "
            "open(os.path.join(spec['run_dir'], 'tokens.json'), 'w')); os._exit(3)")
    monkeypatch.setattr(R, "worker_command", lambda: [sys.executable, "-c", code])
    result = R.spawn(_spec(tmp_path), grace=5.0)
    assert result["status"] == "crashed"
    assert result["tokens"] == {"input": 5, "cached": 4, "cache_write": 3, "output": 2}


def test_interrupting_kills_the_worker(tmp_path, monkeypatch):
    started = []

    class Proc:
        def __init__(self, *args, **kwargs):
            self.killed = False
            started.append(self)

        def wait(self, timeout=None):
            if not self.killed:
                raise KeyboardInterrupt
            return -9

        def kill(self):
            self.killed = True

    monkeypatch.setattr(R.subprocess, "Popen", Proc)
    suite = make_suite(tmp_path, [TASK])
    lines = []
    results = run_bench(suite, suite.tasks, [], BenchOptions(out_dir=str(tmp_path / "out"), mode="solutions"),
                        log=lines.append)
    assert results["interrupted"] and len(started) == 1 and started[0].killed
