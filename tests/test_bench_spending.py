"""The benchmark's spending limit, runs that don't count, cost estimates and the workflow (no model is called)."""

import json
import os
import re
import sys
import time
import types

import pytest
from test_bench import (TASK, FakeBackend, SequenceHttp, factory_with, fake_run, make_config, make_suite, oa_text,
                        oa_tool_call)

from openfillet.agent.usage import Budget, CostMeter, Tally
from openfillet.bench import estimate as E
from openfillet.bench import runner as R
from openfillet.bench import spending
from openfillet.bench.report import finish_results, render_markdown, render_table
from openfillet.bench.runner import BenchOptions, ProfileRef, run_bench
from openfillet.llm.http import HTTPStatusError
from openfillet.llm.pricing import price_for
from openfillet.llm.types import Usage

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOX = oa_tool_call("create_primitive", {"kind": "box", "length": 40, "width": 30, "height": 20})
ANSWER = oa_text("The box volume is 24,000 mm³.")


def _meter(folder, name, budget, model="claude-opus-5-6"):
    return CostMeter(price_for(model), Budget(project_usd=budget), spending.SharedSpend(str(folder / name)), model)


# ----------------------------------------------------------------------
# one limit for every run
# ----------------------------------------------------------------------

def test_parallel_runs_share_one_limit(tmp_path):
    folder = tmp_path / "spending"
    spending.start(str(folder))
    a, b = _meter(folder, "0.json", 1.0), _meter(folder, "1.json", 1.0)
    for m in (a, b):
        m.begin_turn()
        assert m.check()[1] is None
    a.add(Usage(output_tokens=30000))  # $0.60 each: neither reaches the limit alone
    assert b.check()[1] is None
    b.add(Usage(output_tokens=30000))
    assert a.check()[1]["scope"] == b.check()[1]["scope"] == "project"
    assert a.ledger.conversation.cost == pytest.approx(0.6)  # a run's own cost stays its own
    assert spending.total_spent(str(folder)) == pytest.approx(1.2)
    spending.start(str(folder))  # the next benchmark starts from zero
    assert spending.total_spent(str(folder)) == 0


def test_the_limit_outlives_midnight_and_counts_long_prompts(tmp_path):
    ledger = spending.SharedSpend(str(tmp_path / "0.json"))
    for day in ("2027-01-01", "2027-01-02"):
        ledger.record(Tally(calls=1, cost=0.6), day)
    assert ledger.total.cost == pytest.approx(1.2)
    # this model costs five times as much above 100k prompt tokens
    meter = _meter(tmp_path, "1.json", 5.0, "claude-haiku-5-5")
    meter.begin_turn()
    meter.add(Usage(input_tokens=200000))
    assert spending.spent_in(str(tmp_path / "1.json")) == pytest.approx(0.1)


def test_the_limit_fails_closed(tmp_path):
    (tmp_path / "0.json").write_text("{broken")
    assert spending.total_spent(str(tmp_path)) == float("inf")
    assert spending.total_spent(str(tmp_path / "gone")) == float("inf")
    meter = _meter(tmp_path / "gone", "0.json", 1.0)  # it can't write what it spends
    meter.begin_turn()
    meter.add(Usage(output_tokens=1))
    assert meter.check()[1] is not None


def test_parallel_workers_get_the_whole_limit_and_one_folder(tmp_path, monkeypatch):
    code = ("import json, os, sys; spec = json.load(open(os.environ['OPENFILLET_BENCH_SPEC'])); "
            "json.dump({'cost': 0.6}, open(spec['spending'], 'w')); "
            "json.dump({'profile': 'Local', 'task': spec['task']['id'], 'repeat': spec['repeat'], 'passed': True, "
            "'status': 'done', 'category': 'c', 'spent': 0.6, 'budget': spec['budget']}, "
            "open(os.path.join(spec['run_dir'], 'result.json'), 'w'))")
    monkeypatch.setattr(R, "worker_command", lambda: [sys.executable, "-c", code])
    suite = make_suite(tmp_path, [TASK])
    config = make_config(tmp_path, {"price_in_per_mtok": 1, "price_out_per_mtok": 1})
    results = run_bench(suite, suite.tasks, [ProfileRef.parse("Local")],
                        BenchOptions(out_dir=str(tmp_path / "out"), repeat=8, jobs=2, config=config, budget=1.0),
                        log=lambda s: None)
    # two at a time: the second one can start before the first is paid for, a fourth can't
    assert 2 <= len(results["runs"]) <= 3 and results["spent"] == pytest.approx(0.6 * len(results["runs"]))
    assert all(r["budget"] == 1.0 for r in results["runs"])
    assert {u["reason"] for u in results["unfinished"]} == {"budget"}


def test_ctrl_c_ends_every_parallel_worker_and_starts_no_more(tmp_path, monkeypatch):
    code = "import time; time.sleep(60)"
    monkeypatch.setattr(R, "worker_command", lambda: [sys.executable, "-c", code])
    started = []
    popen = R.subprocess.Popen

    def spy(*args, **kwargs):
        started.append(popen(*args, **kwargs))
        return started[-1]

    def interrupted(waiting, timeout=None):
        until = time.time() + 20
        while len(started) < 2 and time.time() < until:
            time.sleep(0.02)
        raise KeyboardInterrupt

    monkeypatch.setattr(R.subprocess, "Popen", spy)
    monkeypatch.setattr(R, "wait", interrupted)
    suite = make_suite(tmp_path, [TASK])
    before = time.time()
    results = run_bench(suite, suite.tasks, [], BenchOptions(out_dir=str(tmp_path / "out"), mode="solutions", repeat=6,
                                                             jobs=2), log=lambda s: None)
    assert results["interrupted"] and time.time() - before < 30
    assert len(started) == 2 and all(p.poll() is not None for p in started)
    assert [u["reason"] for u in results["unfinished"]] == ["interrupted"] * 6


# ----------------------------------------------------------------------
# a failing service is not a failing model
# ----------------------------------------------------------------------

class FailingHttp(SequenceHttp):
    def __init__(self, status):
        super().__init__([])
        self.status = status

    def _next(self, *args, **kwargs):
        self.requests.append(args)
        raise HTTPStatusError(self.status, '{"error": {"message": "no"}}', {})

    post_json = stream_sse = stream_json_sse = _next


@pytest.mark.parametrize("status, calls", [(401, 1), (402, 1), (400, 3)])
def test_service_errors_are_not_the_models_failures(tmp_path, monkeypatch, status, calls):
    suite = make_suite(tmp_path, [dict(TASK, id=i) for i in "abcde"])
    http = FailingHttp(status)
    lines = []
    results = run_bench(suite, suite.tasks, [ProfileRef.parse("Local")],
                        BenchOptions(out_dir=str(tmp_path / "out"), isolate=False, config=make_config(tmp_path)),
                        log=lines.append, backend=FakeBackend(), agent_factory=factory_with(http))
    assert results["runs"] == [] and len(http.requests) == calls  # then the service gets no more runs
    assert [u["reason"] for u in results["unfinished"]] == ["service"] * 5
    assert results["summary"]["overall"]["pass_rate"] is None
    assert "no more runs" in "\n".join(lines) and "service failed" in render_markdown(results)


def test_another_model_never_answers_for_the_benchmarked_one(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"profiles": [{"id": "a", "name": "A", "kind": "anthropic", "model": "claude-opus-5-6",
                                                "options": {"fallbacks": "default", "effort": "high"}}]}))
    spec = types.SimpleNamespace(config=str(config), profile_ref=lambda: ProfileRef.parse("A"), profile={})
    options = R.resolve_profile(spec).options
    assert not options["fallbacks"] and options["effort"] == "high"


def test_the_published_table_says_what_is_missing():
    results = {"profiles": [{"label": "M", "model": "m"}], "runs": [fake_run("M", "a", spent=0.25)],
               "tasks": [{"id": "a"}], "options": {"budget": 1.0, "repeat": 1}, "started": "2027-01-02T10:00:00",
               "unfinished": [{"profile": "M", "task": "b", "repeat": 1, "cost": 0.0, "reason": "budget"},
                              {"profile": "M", "task": "c", "repeat": 1, "cost": 0.0, "reason": "interrupted"}]}
    finish_results(results)
    assert results["runs"][0]["cost"] == 0.25  # what the calls cost, not the tokens' sum
    table = render_table([results])
    assert "**Incomplete:**" in table and "2 run(s) were not finished" in table and "the budget of $1.00" in table
    results.pop("unfinished")
    assert "Incomplete" not in render_table([results])


def test_a_benchmark_without_any_result_fails(tmp_path, monkeypatch, capsys):
    from openfillet import cli

    monkeypatch.setattr(cli, "find_freecad", lambda: True)
    monkeypatch.setattr(R, "run_bench", lambda *a: {"runs": [], "unfinished": [{}],
                                                    "summary": {"overall": {"runs": 0, "passed": 0, "pass_rate": None}}})
    assert cli.main(["--config", make_config(tmp_path), "bench", "--task", "box-basic", "--allow-remote",
                     "--out", str(tmp_path / "o")]) == 1


# ----------------------------------------------------------------------
# estimates
# ----------------------------------------------------------------------

def test_estimate_adds_up_every_call():
    price = price_for("claude-opus-5-6")
    one = E.run_estimate(price, "basic", 1, 0, 80000, 0)  # 3 calls of 20,000, 20,700 and 21,400 tokens
    by_hand = (20000 * 5 + 700 * 5 * 2 + (20000 + 20700) * 0.2 + 3 * 400 * 20) / 1e6
    assert one == pytest.approx(by_hand)
    assert E.run_estimate(price, "basic", 2, 0, 80000, 0) > 1.2 * one
    assert E.run_estimate(price, "basic", 1, 0, 80000, 2, max_steps=1) < E.run_estimate(price, "basic", 1, 0, 80000, 2)
    haiku = price_for("claude-haiku-5-5")  # a long prompt costs more there
    assert E.run_estimate(haiku, "basic", 1, 0, 500000, 0) > 4 * 125000 * haiku.input / 1e6


def test_cli_estimate_calls_nothing_and_needs_no_key(tmp_path, monkeypatch, capsys):
    from openfillet import cli

    def never(*args, **kwargs):
        raise AssertionError("an estimate must not get here")

    monkeypatch.setattr(R, "run_bench", never)
    monkeypatch.setattr(cli, "without_freecad", never)
    config = ["--config", str(tmp_path / "none.json"), "bench", "--estimate", "--profile"]
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert cli.main(config + ["anthropic=claude-sonnet-5-6", "--profile", "openai", "--task", "box-basic", "--repeat",
                              "3", "--budget", "10"]) == 0
    out = capsys.readouterr().out
    low, mid, high = [float(x) for x in re.search(r"claude-sonnet-5-6 \| 3 \| \$(\S+) \| \$(\S+) \| \$(\S+) \|", out).groups()]
    assert 0 < low < mid < high and "**Total**" in out and "guesses" in out and "$10.00" in out
    assert cli.main(config + ["anthropic=a-new-model", "--task", "box-basic"]) == 0
    assert "price unknown" in capsys.readouterr().out
    assert cli.main(config + ["nobody"]) == 2


def test_estimate_from_a_trial(tmp_path, capsys):
    from openfillet import cli

    runs = [fake_run("x", "a", tier="basic", model="claude-opus-5-6", spent=c) for c in (0.1, 0.3)]
    (tmp_path / "results.json").write_text(json.dumps({"runs": runs, "profiles": [{"label": "x"}], "mode": "live"}))
    base = ["--config", str(tmp_path / "none.json"), "bench", "--estimate", "--profile", "anthropic=claude-opus-5-6",
            "--from", str(tmp_path), "--repeat", "5", "--task"]
    assert cli.main(base + ["box-basic"]) == 0
    assert "| 5 | $1.00 |" in capsys.readouterr().out
    assert cli.main(base + ["spur-gear"]) == 0
    assert "no measured advanced runs" in capsys.readouterr().out
    assert E.measured_means([{"mode": "replay", "runs": runs}]) == {}


# ----------------------------------------------------------------------
# CADGenBench: what the leaderboard takes
# ----------------------------------------------------------------------

def test_submission_problems(tmp_path):
    import zipfile

    from openfillet.bench import cadgenbench as CGB

    names = [str(n) for n in range(101, 101 + CGB.SAMPLES)]

    def pack(meta, folders):
        path = str(tmp_path / "s.zip")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("meta.json", json.dumps(meta))
            for f in folders:
                zf.writestr(f + "/", "")
        return path

    good = CGB.submission_meta("Me", "Run", None, "two\nlines", True)
    assert good["notes"] == "two lines"
    assert CGB.submission_problems(pack(good, names), names) == []
    assert "agree_to_publish" in CGB.submission_problems(pack(dict(good, agree_to_publish="yes"), names), names)[0]
    assert "submitter_name" in CGB.submission_problems(pack(dict(good, submitter_name=" "), names), names)[0]
    assert "1 sample(s)" in CGB.submission_problems(pack(good, names[1:]), names)[0]
    assert "not samples" in CGB.submission_problems(pack(good, names + ["x"]), names)[0]
    assert "data folder has 80" in CGB.submission_problems(pack(good, names[1:]), names[1:])[0]
    (tmp_path / "bad.zip").write_text("no")
    assert "cannot be read" in CGB.submission_problems(str(tmp_path / "bad.zip"), names)[0]


def test_cadgenbench_live_runs_need_consent_and_packaging_again_runs_nothing(tmp_path, monkeypatch, capsys):
    from openfillet import cli
    from openfillet.llm import consent

    data = os.path.join(ROOT, "tests", "data", "cadgenbench")
    monkeypatch.setattr(cli, "find_freecad", lambda: True)
    monkeypatch.setattr(consent, "allowed", lambda url: False)
    monkeypatch.setattr(consent, "profile_needs_consent", lambda profile: True)

    def never(*args):
        raise AssertionError("nothing may run")

    monkeypatch.setattr(R, "run_bench", never)
    out = str(tmp_path / "o")
    args = ["--config", make_config(tmp_path), "bench", "--cadgenbench", data, "--out", out]
    assert cli.main(args) == 2
    assert "needs your permission" in capsys.readouterr().err
    assert cli.main(args + ["--estimate"]) == 0
    assert cli.main(args + ["--package-only"]) == 2
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "results.json"), "w") as fh:
        json.dump({"profiles": [{"label": "Local", "model": "m"}], "runs": []}, fh)
    assert cli.main(args + ["--package-only", "--agree-to-publish", "--submitter", "Me"]) == 0
    with open(os.path.join(out, "cadgenbench", "Local", "meta.json")) as fh:
        assert json.load(fh)["agree_to_publish"] is True


# ----------------------------------------------------------------------
# the workflow
# ----------------------------------------------------------------------

def test_the_workflow_has_a_limit_and_checks_the_keys_first():
    with open(os.path.join(ROOT, ".github", "workflows", "bench.yml"), encoding="utf-8") as fh:
        text = fh.read()
    assert "workflow_dispatch:" in text and not re.search(r"^  (push|pull_request|schedule):", text, re.M)
    assert re.search(r"budget:\n\s+description: .*\n\s+default: \"\d+\"\n\s+required: true", text)
    assert '--budget "$BUDGET"' in text and "set -f" in text
    keys, run = text.index("has no model API key"), text.index("name: Run the benchmark")
    assert keys < text.index("--estimate") < text.index("setup-micromamba") < run
    limit = int(re.search(r"timeout --signal=INT --kill-after=10m (\d+)m", text).group(1))
    assert limit + 15 < int(re.search(r"timeout-minutes: (\d+)", text).group(1))
