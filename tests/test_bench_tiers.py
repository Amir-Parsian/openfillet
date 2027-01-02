"""Benchmark tiers, the publishable pass-rate table and the CADGenBench adapter (no FreeCAD needed)."""

import json
import os
import zipfile

import pytest

from openfillet.bench import cadgenbench as CGB
from openfillet.bench.report import (
    TABLE_END,
    TABLE_START,
    finish_results,
    load_results,
    render_markdown,
    render_table,
    table_rows,
    update_marked,
)
from openfillet.bench.runner import BenchOptions, ProfileRef, run_bench
from openfillet.bench.tasks import TaskError, load_suite, validate_task

from test_bench import FakeBackend, SequenceHttp, factory_with, fake_run, make_config, oa_text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CGB_DATA = os.path.join(ROOT, "tests", "data", "cadgenbench")


# ----------------------------------------------------------------------
# tasks: tiers, difficulty, images, export
# ----------------------------------------------------------------------

def test_advanced_tier_is_complete():
    suite = load_suite()  # the built-in suite, inside the package
    basic, advanced = suite.select(tiers=["basic"]), suite.select(tiers=["advanced"])
    assert len(basic) == 34 and 17 <= len(advanced) <= 22
    assert {t.tier for t in suite.tasks} == {"basic", "advanced"}
    for t in advanced:
        assert t.difficulty in (2, 3) or t.id == "heatsink-fins", t.id
        assert os.path.isfile(suite.solution_path(t)), t.id
        kinds = [c["type"] for c in t.checks]
        assert kinds[:2] == ["solids", "valid"] and "volume" in kinds, t.id
        assert len(t.checks) >= 5, "%s needs strong checks" % t.id  # several features checked, not just size
    cats = {t.category for t in advanced}
    assert {"edit", "assembly", "sheet-metal", "tolerances", "multi-turn", "parametric", "gears", "fasteners", "threads",
            "text"} <= cats
    assert any(len(t.turns) == 3 for t in advanced) and sum(1 for t in advanced if t.start) >= 2
    assert all(t.tier == "basic" and t.difficulty is None for t in basic)  # unchanged task files
    assert [t.id for t in suite.select(["*flange*"], tiers=["advanced"])] == ["flange-bolt-circle", "param-flange"]


def _task(**over):
    data = {"id": "t1", "category": "c", "turns": ["make it"], "checks": [{"type": "valid"}]}
    data.update(over)
    return data


def test_task_tier_difficulty_images_export_validation(tmp_path):
    t = validate_task(_task())
    assert (t.tier, t.difficulty, t.images, t.export) == ("basic", None, [], None)
    t = validate_task(_task(tier="advanced", difficulty=3, export="output.step"))
    assert (t.tier, t.difficulty, t.export) == ("advanced", 3, "output.step")
    with pytest.raises(TaskError) as exc:
        validate_task(_task(tier="Hard Ones", difficulty=7, images=["../x.png", "a.txt"], export="out.docx"),
                      fixtures_dir=str(tmp_path))
    msg = str(exc.value)
    for part in ("'tier' must be", "'difficulty' must be 1", "'images' must be a list", "'export' must be"):
        assert part in msg, part
    with pytest.raises(TaskError) as exc:
        validate_task(_task(images=["a.txt", "drawing.png"]), fixtures_dir=str(tmp_path))
    assert "image a.txt must be one of" in str(exc.value) and "image drawing.png not found" in str(exc.value)
    (tmp_path / "drawing.png").write_bytes(b"\x89PNG")
    assert validate_task(_task(images=["drawing.png"]), fixtures_dir=str(tmp_path)).images == ["drawing.png"]
    with pytest.raises(TaskError):
        validate_task(_task(difficulty=True))


class ExportingBackend(FakeBackend):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.exports = []

    def export_result(self, ctx, path):
        self.exports.append(os.path.basename(path))
        with open(path, "w") as fh:
            fh.write("ISO-10303-21;")
        return 13


def test_runs_send_images_with_the_first_turn_and_export_the_result(tmp_path):
    folder = tmp_path / "suite" / "tasks"
    folder.mkdir(parents=True)
    (tmp_path / "suite" / "fixtures").mkdir()
    (tmp_path / "suite" / "fixtures" / "drawing.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    task = {"id": "draw", "category": "generation", "tier": "cadgenbench", "images": ["drawing.png"],
            "export": "output.step", "turns": ["Build the part in the drawing.", "Now make it nicer."],
            "checks": [{"type": "solids", "equals": 1}]}
    (folder / "draw.json").write_text(json.dumps(task))
    suite = load_suite(str(folder))
    http = SequenceHttp([oa_text("Built it."), oa_text("Nicer.")])
    backend = ExportingBackend()
    results = run_bench(suite, suite.tasks, [ProfileRef.parse("Local")],
                        BenchOptions(out_dir=str(tmp_path / "out"), isolate=False, config=make_config(tmp_path)),
                        log=lambda s: None, backend=backend, agent_factory=factory_with(http))
    run = results["runs"][0]
    assert run["passed"] and run["tier"] == "cadgenbench" and backend.exports == ["output.step"]
    assert run["export"] == "runs/Local/draw-1/files/output.step"
    assert (tmp_path / "out" / "runs" / "Local" / "draw-1" / "files" / "output.step").exists()
    first, second = [r["body"]["messages"] for r in http.requests]
    images = [p for p in first[-1]["content"] if isinstance(p, dict) and p.get("type") == "image_url"]
    assert len(images) == 1 and images[0]["image_url"]["url"].startswith("data:image/png;base64,")
    later = [m for m in second if m["role"] == "user"][-1]
    assert not any(isinstance(p, dict) and p.get("type") == "image_url" for p in later["content"])
    assert results["tasks"][0]["tier"] == "cadgenbench"
    assert results["summary"]["tiers"] == {"cadgenbench": {"Local": {"runs": 1, "passed": 1, "pass_rate": 1.0}}}


def test_models_without_vision_get_a_warning(tmp_path):
    folder = tmp_path / "suite" / "tasks"
    folder.mkdir(parents=True)
    (tmp_path / "suite" / "fixtures").mkdir()
    (tmp_path / "suite" / "fixtures" / "d.png").write_bytes(b"\x89PNG")
    (folder / "d.json").write_text(json.dumps({"id": "d", "category": "c", "images": ["d.png"], "turns": ["go"],
                                               "checks": [{"type": "solids", "equals": 1}]}))
    suite = load_suite(str(folder))
    config = make_config(tmp_path)
    data = json.loads(open(config).read())
    data["profiles"][0]["options"]["vision"] = False
    with open(config, "w") as fh:
        json.dump(data, fh)
    http = SequenceHttp([oa_text("ok")])
    results = run_bench(suite, suite.tasks, [ProfileRef.parse("Local")],
                        BenchOptions(out_dir=str(tmp_path / "out"), isolate=False, config=config),
                        log=lambda s: None, backend=FakeBackend(), agent_factory=factory_with(http))
    assert "does not accept images" in results["runs"][0]["warning"]
    assert "image_url" not in json.dumps(http.requests[0]["body"])


# ----------------------------------------------------------------------
# reports: tiers and the publishable table
# ----------------------------------------------------------------------

def tier_results(label="A", model="model-a", mode="live", prices=True, started="2026-12-01T10:00:00"):
    runs = [fake_run(label, "plate", tier="basic"), fake_run(label, "plate", 2, tier="basic"),
            fake_run(label, "gear", category="gears", tier="advanced", passed=False, steps=10, seconds=100.0),
            fake_run(label, "gear", 2, category="gears", tier="advanced")]
    for r in runs:
        r["model"] = model
    profile = {"label": label, "name": label, "kind": "anthropic", "model": model}
    if prices:
        profile["prices"] = {"price_in_per_mtok": 3, "price_out_per_mtok": 15, "price_cached_per_mtok": 0.3}
    return {"started": started, "finished": started, "mode": mode, "freecad": "1.0.2", "openfillet": "0.9.0",
            "options": {"repeat": 2, "python": "allow"}, "profiles": [profile],
            "tasks": [{"id": "plate", "category": "holes", "tier": "basic", "difficulty": None},
                      {"id": "gear", "category": "gears", "tier": "advanced", "difficulty": 3}],
            "runs": runs}


def test_report_has_a_tier_section():
    results = finish_results(tier_results())
    assert results["summary"]["tiers"]["advanced"]["A"] == {"runs": 2, "passed": 1, "pass_rate": 0.5}
    md = render_markdown(results)
    assert "## Pass rate by tier" in md and "| advanced | 1 | 50% (1/2) |" in md and "| basic | 1 | 100% (2/2) |" in md
    old = tier_results()  # results written before runs carried a tier: the task list decides, else basic
    for r in old["runs"]:
        r.pop("tier")
    old["tasks"][1].pop("tier")
    assert set(finish_results(old)["summary"]["tiers"]) == {"basic"}


def test_publishable_table_by_model_and_tier(tmp_path):
    a = tier_results()
    b = tier_results("openai", "gpt-x", prices=False, started="2026-12-02T09:00:00")
    for r in b["runs"]:
        r["passed"] = r["task"] == "plate"
    table = render_table([a, b])
    lines = table.splitlines()
    assert lines[0].startswith("| Model | Tier | Pass rate | Passed / runs | Tasks | Steps |")
    assert "| model-a | advanced | 50% | 1 / 2 | 1 | 7.0 | 10.5k / 300 | $0.0117 | 56 s |" in table
    assert "| model-a | **all** | **75%** | 3 / 4 | 2 | 5.5 |" in table
    assert "| gpt-x | advanced | 0% | 0 / 2 | 1 |" in table
    assert table.index("model-a") < table.index("gpt-x")  # best overall pass rate first
    cost_a = [ln for ln in lines if ln.startswith("| model-a | **all**")][0]
    assert "$0.0117" in cost_a and "| - |" in [ln for ln in lines if ln.startswith("| gpt-x | **all**")][0]
    assert "2026-12-01: live, FreeCAD 1.0.2, openfillet 0.9.0, 2 task(s) x 2 repeat(s), run_python allowed" in table

    rows = table_rows([a], by="category")
    assert [(r["group"], r["passed"], r["runs"]) for r in rows] == [("gears", 1, 2), ("holes", 2, 2), ("all", 3, 4)]
    rows = table_rows([a], by="difficulty")
    assert [r["group"] for r in rows] == ["3 hard", "unrated", "all"]
    replay = tier_results(mode="replay")
    assert "| model-a (replayed cassettes) | **all** |" in render_table([replay])
    no_python = tier_results("A-nopython")  # one model under two profiles: the label tells them apart
    both = render_table([tier_results(), no_python])
    assert "| model-a (A) | **all** |" in both and "| model-a (A-nopython) | **all** |" in both
    with pytest.raises(ValueError):
        table_rows([a], by="colour")

    # results.json on disk, then --update between the markers of a page
    folder = tmp_path / "res"
    folder.mkdir()
    (folder / "results.json").write_text(json.dumps(a))
    assert load_results(str(folder))["mode"] == "live"
    page = tmp_path / "results.md"
    page.write_text("# Results\n\nIntro.\n\n%s\nold table\n%s\n\nAfter.\n" % (TABLE_START, TABLE_END))
    assert update_marked(str(page), render_table([load_results(str(folder))]))
    text = page.read_text()
    assert "old table" not in text and "| model-a | **all** |" in text and text.endswith("After.\n")
    assert text.count(TABLE_START) == 1 and text.count(TABLE_END) == 1
    (tmp_path / "plain.md").write_text("no markers")
    assert not update_marked(str(tmp_path / "plain.md"), "x")


def test_cli_table(tmp_path, capsys):
    from openfillet import cli

    folder = tmp_path / "res"
    folder.mkdir()
    (folder / "results.json").write_text(json.dumps(tier_results()))
    assert cli.main(["bench", "--table", str(folder)]) == 0
    assert "| model-a | advanced | 50% |" in capsys.readouterr().out
    out = tmp_path / "table.md"
    assert cli.main(["bench", "--table", str(folder / "results.json"), "--by", "category",
                     "--table-out", str(out)]) == 0
    assert "| Model | Category |" in out.read_text()
    page = tmp_path / "page.md"
    page.write_text("%s\n%s\n" % (TABLE_START, TABLE_END))
    assert cli.main(["bench", "--table", str(folder), "--update", str(page)]) == 0
    assert "model-a" in page.read_text()
    assert cli.main(["bench", "--table", str(folder), "--update", str(out)]) == 2  # no markers
    assert cli.main(["bench", "--table", str(tmp_path / "missing")]) == 2
    assert "Cannot read results" in capsys.readouterr().err
    assert cli.main(["bench", "--list", "--tier", "advanced"]) == 0
    listing = capsys.readouterr().out
    assert "spur-gear" in listing and "advanced" in listing and "box-basic" not in listing


def test_results_page_has_markers_and_says_nothing_is_published():
    text = open(os.path.join(ROOT, "docs", "results.md"), encoding="utf-8").read()
    assert TABLE_START in text and TABLE_END in text
    assert "No results are published yet" in text and "--update docs/results.md" in text


# ----------------------------------------------------------------------
# CADGenBench
# ----------------------------------------------------------------------

def test_simple_yaml_parser():
    text = ("description: >\n  For each of the four pockets,\n  bring the walls inward by 6mm.\n\n  Second paragraph.\n\n"
            "task_type: editing\ninput_files:\n  - input.step\n  - 'renders/iso.png'\n\n# a comment\n"
            "input_type: text+step\nscale: 2.5\ncount: 3\nok: true\nnothing:\nlist: [a, b]\nnote: |\n  line 1\n  line 2\n")
    data = CGB.parse_simple_yaml(text)
    assert data["description"] == "For each of the four pockets, bring the walls inward by 6mm.\nSecond paragraph.\n"
    assert data["task_type"] == "editing" and data["input_files"] == ["input.step", "renders/iso.png"]
    assert (data["input_type"], data["scale"], data["count"], data["ok"], data["nothing"]) == ("text+step", 2.5, 3, True, None)
    assert data["list"] == ["a", "b"] and data["note"] == "line 1\nline 2\n"
    with pytest.raises(CGB.CADGenBenchError):
        CGB.parse_simple_yaml("just text without a key\n")


def test_load_samples_and_prompts():
    samples = CGB.load_samples(CGB_DATA)
    assert [(s.name, s.task_type, s.images, s.step) for s in samples] == [
        ("101", "generation", ["input.png"], None), ("201", "editing", [], "input.step")]
    gen, edit = samples
    assert gen.description == "Reproduce the geometry as accurately as possible from the drawing."
    assert "engineering drawing" in CGB.sample_prompt(gen) and "longest extent along X" in CGB.sample_prompt(gen)
    assert CGB.sample_prompt(edit).startswith("Round the four vertical edges of the block with a 6 mm radius.")
    assert "already imported" in CGB.sample_prompt(edit)
    with pytest.raises(CGB.CADGenBenchError, match="download"):
        CGB.load_samples(os.path.join(CGB_DATA, "nope"))


def test_bad_samples_are_reported(tmp_path):
    (tmp_path / "301").mkdir()
    (tmp_path / "301" / "description.yaml").write_text("description: >\n  Make it.\ninput_files:\n  - input.png\n")
    (tmp_path / "302").mkdir()
    (tmp_path / "302" / "description.yaml").write_text("task_type: editing\n")
    with pytest.raises(CGB.CADGenBenchError) as exc:
        CGB.load_samples(str(tmp_path))
    assert "301: missing input file(s) input.png" in str(exc.value) and "302: no description" in str(exc.value)
    (tmp_path / "302" / "edit_description.txt").write_text("Drill it.")
    (tmp_path / "301" / "input.png").write_bytes(b"\x89PNG")
    assert [s.description for s in CGB.load_samples(str(tmp_path))] == ["Make it.", "Drill it."]


def test_prepare_suite_makes_ordinary_tasks(tmp_path):
    samples = CGB.load_samples(CGB_DATA)
    suite = CGB.prepare_suite(samples, str(tmp_path / "suite"))
    gen, edit = suite.get("101"), suite.get("201")
    assert (gen.tier, gen.category, gen.images, gen.start, gen.export) == (
        "cadgenbench", "generation", ["101-input.png"], None, "output.step")
    assert (edit.category, edit.images, edit.start) == ("editing", [], "201-input.step")
    assert os.path.isfile(suite.fixture_path(edit)) and os.path.isfile(suite.image_path(gen.images[0]))
    assert [c["type"] for c in gen.checks] == ["solids", "valid", "file_exported"]
    assert gen.timeout == CGB.DEFAULT_TIMEOUT and gen.max_steps == CGB.DEFAULT_MAX_STEPS
    assert json.loads((tmp_path / "suite" / "samples.json").read_text()) == {"101": "101", "201": "201"}
    CGB.prepare_suite(samples[:1], str(tmp_path / "suite"))  # prepared again: old tasks are gone
    assert [t.id for t in load_suite(str(tmp_path / "suite" / "tasks")).tasks] == ["101"]


def test_package_writes_the_submission_layout(tmp_path):
    samples = CGB.load_samples(CGB_DATA)
    out = tmp_path / "out"
    run_dir = out / "runs" / "Claude" / "101-1" / "files"
    run_dir.mkdir(parents=True)
    (run_dir / "output.step").write_text("ISO-10303-21; candidate")
    runs = [dict(fake_run("Claude", "101", category="generation", tier="cadgenbench"), dir="runs/Claude/101-1",
                 model="claude-x", cost=0.12),
            dict(fake_run("Claude", "201", category="editing", tier="cadgenbench", passed=False),
                 dir="runs/Claude/201-1", export_error="ToolError: nothing to export")]
    results = {"profiles": [{"label": "Claude", "model": "claude-x"}], "runs": runs, "openfillet": "0.9",
               "freecad": "1.0", "started": "2026-12-11T10:00:00"}
    meta = CGB.submission_meta("Tester", None, None, "notes", agree=False)
    summary = CGB.package(results, str(out), samples, meta)
    assert (summary["with_candidate"], summary["locally_valid"], summary["samples"]) == (1, 1, 2)
    assert summary["by_task_type"] == {"generation": {"samples": 1, "with_candidate": 1, "locally_valid": 1},
                                       "editing": {"samples": 1, "with_candidate": 0, "locally_valid": 0}}
    folder = out / "cadgenbench" / "Claude"
    written = json.loads((folder / "meta.json").read_text())
    assert written == {"submitter_name": "Tester", "submission_name": "OpenFillet (claude-x)",
                       "agent_url": CGB.AGENT_URL, "notes": "notes", "agree_to_publish": False}
    assert (folder / "101" / "output.step").read_text() == "ISO-10303-21; candidate"
    assert (folder / "201").is_dir() and not (folder / "201" / "output.step").exists()
    with zipfile.ZipFile(summary["zip"]) as zf:
        assert sorted(zf.namelist()) == ["101/", "101/output.step", "201/", "meta.json"]
    meta_runs = json.loads((out / "cadgenbench" / "Claude.runs.json").read_text())
    assert meta_runs["per_sample"]["201"] == dict(meta_runs["per_sample"]["201"], status="missing",
                                                  export_error="ToolError: nothing to export")
    assert meta_runs["per_sample"]["101"]["cost"] == 0.12 and meta_runs["leaderboard"] == CGB.LEADERBOARD
    assert CGB.submission_meta("x", agree=True)["agree_to_publish"] is True


def test_cli_cadgenbench(tmp_path, capsys, monkeypatch):
    from openfillet import cli
    from openfillet.bench import runner as R

    assert cli.main(["bench", "--cadgenbench", CGB_DATA, "--list"]) == 0
    out = capsys.readouterr().out
    assert "101      generation" in out and "201      editing" in out and "2 sample(s)" in out
    assert cli.main(["bench", "--cadgenbench", str(tmp_path / "none"), "--list"]) == 2
    assert cli.main(["bench", "--cadgenbench", CGB_DATA, "--category", "editing", "--task", "101", "--list"]) == 2
    assert cli.main(["bench", "--cadgenbench", CGB_DATA, "--solutions"]) == 2
    assert "no reference solutions" in capsys.readouterr().err

    config = make_config(tmp_path)
    monkeypatch.setattr(cli, "find_freecad", lambda: True)
    seen = {}

    def fake_run_bench(suite, tasks, profiles, options):
        seen.update(tasks=[t.id for t in tasks], options=options)
        return {"profiles": [{"label": "Local", "model": "m-1"}], "runs": [], "summary": {}}

    monkeypatch.setattr(R, "run_bench", fake_run_bench)
    args = ["--config", config, "bench", "--cadgenbench", CGB_DATA, "--profile", "Local", "--out", str(tmp_path / "o"),
            "--category", "generation", "--submitter", "Me"]
    assert cli.main(args) == 0
    assert seen["tasks"] == ["101"] and seen["options"].mode == "live"
    err = capsys.readouterr().err
    assert "agree_to_publish is not true" in err and "1 sample(s) of the dataset have no folder (201)" in err
    meta = json.loads((tmp_path / "o" / "cadgenbench" / "Local" / "meta.json").read_text())
    assert meta["submitter_name"] == "Me" and meta["agree_to_publish"] is False
    assert os.path.isdir(tmp_path / "o" / "cadgenbench" / "Local" / "101")
    assert cli.main(args + ["--agree-to-publish", "--submission-name", "Mine"]) == 0
    meta = json.loads((tmp_path / "o" / "cadgenbench" / "Local" / "meta.json").read_text())
    assert meta["agree_to_publish"] is True and meta["submission_name"] == "Mine"
    assert cli.main(["--config", config, "bench", "--cadgenbench", CGB_DATA, "--profile", "Nope"]) == 2
