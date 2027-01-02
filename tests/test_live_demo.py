"""The live demo's recorder: what it takes from a recording, and that a scripted one always says so."""

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture()
def live():
    path = os.path.join(ROOT, "tools", "demo")
    sys.path.insert(0, path)
    try:
        import make_live
    finally:
        sys.path.remove(path)
    return make_live


def stress(factor, load=588.6, material="Aluminium 6061-T6"):
    return ("analyze_stress", {"safety": {"safety_factor": factor}, "applied_force_n": [0.0, -load, 0.0],
                               "material": {"name": material}})


STORY = [stress(0.8), ("extrude", {"created": "Web"}), stress(1.7), ("fillet", {"created": "F"}), stress(3.1),
         ("estimate_cost", {"currency": "EUR", "batches": [{"quantity": 1, "per_part": 125.85}]}),
         ("generate_toolpaths", {"time": "4m 27s"})]


def project(folder, results, files=("bracket.pdf", "bracket.nc"), words="I made everything and it all passed."):
    os.makedirs(str(folder / "files"))
    messages = []
    for i, (name, data) in enumerate(results):
        messages += [
            {"role": "assistant", "content": [{"type": "tool_call", "id": "c%d" % i, "name": name, "arguments": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_call_id": "c%d" % i, "name": name,
                                          "is_error": data is None,
                                          "content": [{"type": "text", "text": json.dumps(data)}]}]}]
    messages.append({"role": "assistant", "content": [{"type": "text", "text": words}]})
    (folder / "conversation.json").write_text(json.dumps({"messages": messages}))
    (folder / "usage.json").write_text(json.dumps({"total": {"cost": 1.25, "calls": 9}}))
    for f in files:
        (folder / "files" / f).write_text("x")
    return str(folder)


def test_facts_come_from_the_tools(live, tmp_path):
    f = live.facts(project(tmp_path / "p", STORY))
    assert f["safety_factors"] == [0.8, 1.7, 3.1] and f["design_changes"] == 2 and f["prices"] == [(1, 125.85)]
    assert f["model_cost"] == 1.25 and live.missing(f) == []


@pytest.mark.parametrize("results, files, says", [
    ([], (), "no stress analysis ran"),  # whatever the model said
    ([stress(2.4)] + STORY[1:], ("a.pdf", "a.nc"), "the first analysis passed"),
    (STORY[:3] + STORY[5:], ("a.pdf", "a.nc"), "still fails"),
    ([STORY[0], ("get_topology", {}), stress(2.5)] + STORY[5:], ("a.pdf", "a.nc"), "was not changed"),
    (STORY[:4] + [stress(3.1, load=100.0)] + STORY[5:], ("a.pdf", "a.nc"), "different loads"),
    (STORY[:4] + [stress(3.1, material="Steel")] + STORY[5:], ("a.pdf", "a.nc"), "different loads or materials"),
    (STORY, ("a.nc",), "no drawing PDF"),
    (STORY, ("a.pdf",), "no G-code"),
    (STORY[:5] + [("estimate_cost", None)], ("a.pdf", "a.nc"), "no price"),
])
def test_a_take_without_the_whole_story_is_not_filmed(live, tmp_path, monkeypatch, results, files, says):
    take = tmp_path / "take-1"
    os.makedirs(str(take))
    project(take / "projects" / "p", results, files)
    (take / "take.json").write_text(json.dumps({"scripted": False, "take": 1, "model": "m", "started": "2027-01-02"}))
    assert any(says in gap for gap in live.judge(str(take))[2])
    assert live.compose(str(take), str(tmp_path / "out")) is None and not os.path.exists(str(tmp_path / "out"))


def test_scripted_films_say_so_everywhere_and_live_ones_name_the_model(live, tmp_path):
    f = live.facts(project(tmp_path / "p", STORY))
    timeline = {"scenes": [{"name": n, "t": i} for i, n in enumerate(
        ("project", "ask1", "done1", "ask2", "done2", "ask3", "done3", "end"))]}
    scripted = {"scripted": True, "take": 4, "model": "scripted-model", "started": "2027-01-02T10:00:00"}
    lines = live.captions(f, scripted, timeline)
    assert len(lines) == 7 and all(c["text"].startswith("Scripted rehearsal") for c in lines)
    for card in live.cards(scripted, f, 12):
        text = " ".join(line[3] for line in card)
        assert "cripted rehearsal" in text and "Unscripted" not in text
    real = dict(scripted, scripted=False, model="some-model", take=3)
    lines = live.captions(f, real, timeline)
    assert not any("cripted" in c["text"] for c in lines) and "0.80, it fails. Passed with 3.10" in lines[2]["text"]
    intro = " ".join(line[3] for line in live.cards(real, f, 12)[0])
    assert "Unscripted, with some-model" in intro and "Take 3" in intro and "12 times" in intro


def test_a_live_take_needs_consent_a_key_and_a_price(live, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(live.subprocess, "run", lambda *a, **k: pytest.fail("nothing may start"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    config = ["--config", str(tmp_path / "config.json"), "--keep", str(tmp_path / "takes")]
    from openfillet.llm import consent

    monkeypatch.setattr(consent, "profile_needs_consent", lambda profile: True)
    with pytest.raises(SystemExit) as stop:
        live.main(config + ["--profile", "anthropic"])
    assert stop.value.code == 2 and "needs your permission" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        live.main(config + ["--profile", "anthropic", "--allow-remote"])
    assert "has no API key" in capsys.readouterr().err
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-not-a-key")
    with pytest.raises(SystemExit, match="price of a-new-model is unknown"):
        live.main(config + ["--profile", "anthropic=a-new-model", "--allow-remote"])
    args = live.parser().parse_args(config + ["--profile", "anthropic", "--allow-remote", "--budget", "3"])
    settings, used, key = live.live_settings(args)
    assert key == "sk-not-a-key" and settings.budget_project_usd == 3 and not used.options["fallbacks"]
    assert "sk-not-a-key" not in json.dumps(settings.to_dict() if hasattr(settings, "to_dict") else str(settings))
    assert not os.path.exists(str(tmp_path / "takes"))
