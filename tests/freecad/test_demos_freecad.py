"""The welcome screen's recorded demos and template samples with a real FreeCAD.

A demo replays recorded model replies through the web app's real agent, tools and engine, so these tests
show that every shipped demo still builds what its replies say, without an API key. When one fails after a
tool changed, re-record the demos (``tests/demo_scripts.py --record openfillet/resources/demos``).
"""

import json
import os
import sys

import pytest

from openfillet.config import Profile, Settings
from openfillet.web import demos
from openfillet.web.service import FreeCADBackend, FreeCADWorker, ProjectService
from openfillet.web.store import ProjectStore

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def web(tmp_path, App):
    worker = FreeCADWorker()
    worker.bind()
    # no model is usable: the default profile needs a key that is not there
    settings = Settings(profiles=[Profile.from_preset("anthropic")])
    settings.profiles[0].api_key_env = "OPENFILLET_TEST_NO_SUCH_KEY"
    store = ProjectStore(str(tmp_path / "projects"))
    svc = ProjectService(store, FreeCADBackend(), worker, settings_loader=lambda: settings)
    svc.demo_pace = 0
    yield svc, worker
    for rt in svc._runtimes.values():
        if rt.doc_name in App.listDocuments():
            App.closeDocument(rt.doc_name)


def play(svc, worker, demo_id):
    started = svc.start_demo(demo_id)
    pid = started["project"]["id"]
    turn = svc.turn(pid, started["turn"])
    worker.run(until=lambda: turn.done)
    return pid, turn.events


def solid_of(svc, pid, App):
    """The last visible solid of the project's model."""
    rt = svc._runtimes[pid]
    doc = App.getDocument(rt.doc_name)
    shown = [o for o in doc.Objects if getattr(o, "Visibility", True) and hasattr(o, "Shape")
             and not o.Shape.isNull() and o.Shape.Solids]
    return shown[-1]


@pytest.mark.parametrize("demo_id", [d.id for d in demos.list_demos()])
def test_every_demo_replays_cleanly(web, demo_id):
    svc, worker = web
    pid, events = play(svc, worker, demo_id)
    demo = demos.find_demo(demo_id)
    ends = [e for e in events if e["kind"] == "tool_end"]
    assert ends and all(e["state"] == "ok" for e in ends), [(e["name"], e["result"][:300]) for e in ends]
    assert not [e for e in events if e["kind"] == "error"]
    assert [e["status"] for e in events if e["kind"] == "turn_end"] == ["done"] * len(demo.prompts)
    assert [e["text"] for e in events if e["kind"] == "user"] == demo.prompts
    assert events[-1]["kind"] == "done" and events[-1]["status"] == "done"
    # every recorded reply was used, and the project remembers it is a demo
    assert svc._runtimes[pid].agent.provider.http.remaining == 0
    project = svc.project(pid)
    assert project["demo"] == demo_id and project["turn"] is None
    assert [e["kind"] for e in project["transcript"]].count("user") == len(demo.prompts)


def test_the_recorder_records_every_demo_when_run_as_a_program(tmp_path):
    """``python tests/demo_scripts.py --record DIR``, the command in docs/first-run.md.

    The web service wants the user's consent for the profile's model service before a turn. These tests
    have it for every service (tests/conftest.py), a program has it for none, so the recorder runs as a
    process of its own here, with a settings folder in which no service is allowed. Its scripted "service"
    is never contacted, and the recorder has to allow it for itself, for the recording only."""
    import subprocess

    import FreeCAD

    settings = tmp_path / "settings"  # where this process would keep consent.json
    env = dict(os.environ, FREECAD_LIB=os.path.dirname(FreeCAD.__file__),
               OPENFILLET_CONFIG=str(settings / "config.json"))
    env.pop("OPENFILLET_ALLOW_REMOTE", None)
    out = tmp_path / "demos"
    proc = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "demo_scripts.py"), "--record", str(out)],
                          env=env, cwd=str(tmp_path), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, timeout=600)
    assert proc.returncode == 0, proc.stdout[-3000:]  # 1: a tool call or a turn failed, or it could not start
    shipped = demos.list_demos()
    assert sorted(os.listdir(str(out))) == sorted("%s.json" % d.id for d in shipped), proc.stdout[-3000:]
    recorded = demos.list_demos(str(out))  # read as the app reads them
    assert [(d.id, d.label, d.prompts) for d in recorded] == [(d.id, d.label, d.prompts) for d in shipped]
    assert all(d.label == "scripted" and d.cassette.interactions for d in recorded)
    assert not settings.exists()  # the permission was the recording's own: nothing was kept


def test_sample_project_builds_the_enclosure(web, App):
    """The sample project ("Open sample project"): real, valid geometry that matches what the replies say."""
    svc, worker = web
    pid, events = play(svc, worker, "enclosure")
    final = [e["text"] for e in events if e["kind"] == "assistant_message" and e["text"]]
    obj = solid_of(svc, pid, App)
    shape = obj.Shape
    assert shape.isValid() and len(shape.Solids) == 1
    bb = shape.BoundBox
    assert (round(bb.XLength, 3), round(bb.YLength, 3), round(bb.ZLength, 3)) == (80, 60, 30)
    # a 2 mm shell of an 80 x 60 x 30 block with rounded corners, open at the top, minus four holes
    assert 20000 < shape.Volume < 26000
    holes = [f for f in shape.Faces if f.Surface.__class__.__name__ == "Cylinder" and abs(f.Surface.Radius - 1.7) < 0.01]
    assert len(holes) == 4  # M3 clearance, normal fit: 3.4 mm
    # the reported mass is the model's: PETG, 1270 kg/m^3
    assert obj.CopilotMaterial == "PETG"
    mass = shape.Volume * 1270 * 1e-6
    assert any(("about **%.0f g**" % mass) in text for text in final), final

    # the second turn's drawing is in the project's files, and the model downloads
    files = {f["name"] for f in svc.project(pid)["files"]}
    assert {"drawings/enclosure.pdf", "drawings/enclosure.svg"} <= files
    with open(svc.file_path(pid, "drawings/enclosure.pdf"), "rb") as fh:
        assert fh.read(5) == b"%PDF-"
    path, name, omitted = svc.export_model(pid, "step")
    assert name == "Demo-electronics-enclosure.step" and os.path.getsize(path) > 1000

    # after the demo the user owns an ordinary project: the toolbar works without a model ...
    res = svc.run_command(pid, "measure", {"a": obj.Name})
    assert res["changed"] is False and abs(res["result"]["volume"] - shape.Volume) < 1
    # ... and chatting asks for a model instead of failing obscurely
    with pytest.raises(Exception) as err:
        svc.start_turn(pid, "Make the walls 3 mm")
    assert "API key" in str(err.value)

    # reopening the project (a new service, as after a restart) shows the demo's conversation
    svc2 = ProjectService(svc.store, FreeCADBackend(), worker, settings_loader=svc.load_settings)
    p = svc2.project(pid)
    assert p["demo"] == "enclosure" and p["transcript"][0]["text"].startswith("Make an 80 × 60 × 30 mm")


def test_edit_step_demo_changes_the_uploaded_file(web, App):
    svc, worker = web
    pid, events = play(svc, worker, "edit-step")
    project = svc.project(pid)
    assert project["primary_file"] == "l-bracket.step" and project["default_format"] == "step"
    shape = solid_of(svc, pid, App).Shape
    assert shape.isValid()
    holes = [f for f in shape.Faces if f.Surface.__class__.__name__ == "Cylinder" and abs(f.Surface.Radius - 2.75) < 0.01]
    assert len(holes) == 4  # M5 clearance, normal fit: 5.5 mm
    path, name, omitted = svc.export_model(pid, "step")
    assert name == "l-bracket.step"


def test_template_with_its_sample_file(web):
    svc, worker = web
    out = svc.start_template("laser-plate", sample=True)
    pid = out["project"]["id"]
    assert out["upload"] == "" and "DXF" in out["prompt"]
    files = {f["name"]: f for f in svc.project(pid)["files"]}
    assert files["plate.dxf"]["imported"] is True
    tree = svc.tree(pid)
    assert any(o["type"].startswith("Sketcher::") for o in tree["objects"]), json.dumps(tree)[:500]


def test_flange_demo_has_its_bolt_circle(web, App):
    svc, worker = web
    pid, events = play(svc, worker, "flange")
    obj = solid_of(svc, pid, App)
    shape = obj.Shape
    assert shape.isValid() and round(shape.BoundBox.XLength, 3) == 120 and round(shape.BoundBox.ZLength, 3) == 12
    bolts = [f for f in shape.Faces if f.Surface.__class__.__name__ == "Cylinder" and abs(f.Surface.Radius - 5.5) < 0.01]
    assert len(bolts) == 6  # M10 clearance, normal fit: 11 mm
    for face in bolts:
        c = face.Surface.Center
        assert abs((c.x ** 2 + c.y ** 2) ** 0.5 - 45) < 1e-3  # on the 90 mm bolt circle
    text = "".join(e["text"] for e in events if e["kind"] == "assistant_message")
    assert "about **%.2f kg**" % (shape.Volume * 7850 * 1e-9) in text
