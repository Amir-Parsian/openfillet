"""Simulation in the web app: the endpoints for the dynamics run and the saved studies, the Simulations
panel's commands, and the page's timeline, chart and list in Chromium (tests/js/simulation_browser.js).

A stand-in CAD engine (no FreeCAD): "block.step" is a 40 x 30 x 10 block that the stand-in analyze_stress
"analyses", "arm.step" a 200 mm arm hinged at the origin about Y that the stand-in simulate_dynamics lets
fall onto a stop with the real dynamics engine, so the page plays a real run. The stand-in set_property
changes what the studies ran on. The browser test is skipped when node, Playwright or Chromium is missing.
"""

import hashlib
import json
import os
import subprocess
import threading
from array import array
from types import SimpleNamespace

import pytest

from openfillet.config import Profile, Settings
from openfillet.dynamics import handson
from openfillet.dynamics.scenario import Scenario
from openfillet.llm.types import ToolCall
from openfillet.scene.model import Scene, b64
from openfillet.tools import ToolError, fem_tools, simulation_view as sv, studies
from openfillet.tools.registry import boolean, integer, num, string
from openfillet.web.server import make_server
from openfillet.web.service import FreeCADWorker, ProjectService
from openfillet.web.store import ProjectStore

from test_dynamics import swing_arm
from test_web import Client, FakeCtx, Scripted, make_registry, new_project
from test_web_viewer import JS, NODE, ShapesBackend, box_object, have_playwright, node_env

BLOCK, ARM = "block.step", "arm.step"


class SimDoc:
    """What the studies need of a document: hidden properties that are kept, and objects by name."""

    def __init__(self, backend, name):
        self.backend, self.Name = backend, name
        self.PropertiesList = []
        self.status = {}

    def addProperty(self, kind, name, group, doc):
        assert kind == "App::PropertyString"
        self.PropertiesList.append(name)
        setattr(self, name, "")

    def setPropertyStatus(self, name, status):
        self.status[name] = status

    def getObject(self, name):
        if name not in self.backend.docs[self.Name]["objects"]:
            return None
        return SimpleNamespace(Name=name, Label={BLOCK: "Block", ARM: "Swing arm"}.get(name, name))


class SimCtx(FakeCtx):
    """Records the runs of study tools as FreeCADContext.invoke does."""

    def active_doc(self, create=False):
        return self.backend.document()

    @property
    def App(self):
        return SimpleNamespace(ActiveDocument=self.backend.document())

    def invoke(self, tool, args):
        result = tool.func(self, args)
        studies.record_run(self, tool, args, result)
        return result


class SimBackend(ShapesBackend):
    def __init__(self):
        super().__init__()
        self.documents = {}
        self.sizes = {}  # document -> object -> {property: value}: what set_property changed
        self.runs = []  # the study tools that ran, in order

    def document(self):
        return self.documents.setdefault(self.active, SimDoc(self, self.active))

    def size(self, obj, prop, default):
        return self.sizes.get(self.active, {}).get(obj, {}).get(prop, default)

    def fingerprint(self, target):
        if target not in self.docs[self.active]["objects"]:
            return studies.MISSING
        return hashlib.sha1(json.dumps(self.sizes.get(self.active, {}).get(target, {}), sort_keys=True).encode()).hexdigest()[:16]

    def tool_context(self, root):
        return SimCtx(self, root)

    def scene(self, ctx):
        self.record()
        objs = self.docs[self.active]["objects"]
        scene = Scene(key=hashlib.sha1(repr(objs).encode()).hexdigest()[:16], max_triangles=100000)
        for name in objs:
            if name == ARM:  # as the dynamics model has it: along X from the hinge at the origin
                scene.objects.append(box_object(name, "Swing arm", (200.0, 20.0, 20.0), (0.0, -10.0, -10.0)))
            elif name == BLOCK:
                scene.objects.append(box_object(name, "Block", (40.0, 30.0, 10.0), (0.0, 60.0, 0.0)))
        return scene

    def results(self, ctx):
        kept = ctx.state.get("fem_view")
        if not kept or kept["fingerprint"] != self.fingerprint(kept["object"]):
            return None
        return kept["payload"]

    def simulation(self, ctx):
        return sv.view_run(ctx)

    def simulation_csv(self, ctx):
        return sv.view_csv(ctx)

    def studies(self, ctx):
        return studies.list_studies(ctx)

    def physics(self, ctx):
        """The two boxes as loose bodies of 1 g/cm^3, for hands-on mode."""
        boxes = {ARM: ("Swing arm", (200.0, 20.0, 20.0), (0.0, -10.0, -10.0)), BLOCK: ("Block", (40.0, 30.0, 10.0), (0.0, 60.0, 0.0))}
        parts = []
        for name in self.docs[self.active]["objects"]:
            if name not in boxes:
                continue
            label, (a, b, c), origin = boxes[name]
            mass = a * b * c * 1e-6
            parts.append({"name": name, "label": label, "static": False, "mass": mass,
                          "cog": [origin[0] + a / 2, origin[1] + b / 2, origin[2] + c / 2],
                          "inertia": [[mass * (b * b + c * c) / 12, 0, 0], [0, mass * (a * a + c * c) / 12, 0],
                                      [0, 0, mass * (a * a + b * b) / 12]],
                          "shapes": [{"points": [(origin[0] + i * a, origin[1] + j * b, origin[2] + k * c)
                                                 for i in (0, 1) for j in (0, 1) for k in (0, 1)]}]})
        return handson.build({"parts": parts, "joints": []})


def sim_registry(disabled=()):
    reg = make_registry(disabled)
    studies.register(reg)

    @reg.tool("analyze_stress", "stand-in", {"object": string("o"), "force": num("N", default=1000.0)},
              required=["object"], mutates=True)
    def analyze_stress(ctx, a):
        b = ctx.backend
        if a["object"] not in b.docs[b.active]["objects"]:
            raise ToolError("there is no %s" % a["object"])
        length = b.size(a["object"], "Length", 40.0)
        stress = round(6.0 * a["force"] * length / (30.0 * 10.0 ** 2), 3)  # a cantilever's bending stress
        b.runs.append("analyze_stress")
        o = box_object(a["object"], "Block", (40.0, 30.0, 10.0), (0.0, 60.0, 0.0))
        from openfillet.scene.fem_plot import BANDS

        payload = {"id": len(b.runs), "object": a["object"], "label": "Block", "title": "Von Mises stress", "unit": "MPa",
                   "lo": 0.0, "hi": stress, "bands": [list(c) for c in BANDS], "peak": [0.0, 60.0, 10.0],
                   "peak_label": "max %g MPa" % stress, "positions": b64(o.positions), "indices": b64(o.indices),
                   "values": b64(array("f", [stress * (1 - x / 40.0) for x in o.positions[0::3]])), "triangles": o.triangles}
        ctx.state["fem_view"] = {"object": a["object"], "fingerprint": b.fingerprint(a["object"]), "payload": payload}
        return {"object": a["object"], "summary": "Block: max von Mises stress %g MPa, safety factor %g." % (
                    stress, round(235.0 / stress, 2)),
                "stress": {"max_von_mises_mpa": stress}, "safety": {"safety_factor": round(235.0 / stress, 2)},
                "time_s": {"total": 0.1}}

    @reg.tool("simulate_dynamics", "stand-in", {"assembly": string("a"), "duration": num("s", default=1.0),
                                                "steps": integer("n", default=50), "csv": string("file"),
                                                "overwrite": boolean("replace", default=False)}, required=["assembly"])
    def simulate_dynamics(ctx, a):
        b = ctx.backend
        if a["assembly"] not in b.docs[b.active]["objects"]:
            raise ToolError("there is no %s" % a["assembly"])
        stop = b.size(a["assembly"], "Stop", 60.0)
        scenario = Scenario(swing_arm(limits={"max_angle": stop}), {"duration": a["duration"], "steps": a["steps"]})
        rec = scenario.run()
        report = scenario.report(rec)
        b.runs.append("simulate_dynamics")
        payload = sv.build_payload(scenario, rec, report, [{"name": "Arm", "label": "Arm", "objects": [a["assembly"]]}])
        payload.update({"id": len(b.runs), "assembly": a["assembly"], "label": "Swing arm"})
        ctx.state[sv.VIEW_STATE] = {"object": a["assembly"], "fingerprint": b.fingerprint(a["assembly"]),
                                    "payload": payload, "csv": scenario.csv(rec)}
        return dict(report, assembly=a["assembly"])

    @reg.tool("set_property", "stand-in: changes what the studies ran on", {
        "object": string("o"), "property": string("p"), "value": num("v")}, required=["object", "property", "value"],
              mutates=True)
    def set_property(ctx, a):
        b = ctx.backend
        b.sizes.setdefault(b.active, {}).setdefault(a["object"], {})[a["property"]] = a["value"]
        return {"object": a["object"], "set": {a["property"]: a["value"]}}

    return reg


@pytest.fixture
def sim(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    backend = SimBackend()
    # what a study ran on, and whether its picture is still good, come from the stand-in engine
    monkeypatch.setattr(studies, "fingerprint", lambda ctx, target: backend.fingerprint(target) if target else None)
    monkeypatch.setattr(fem_tools, "view_result", backend.results)
    worker = FreeCADWorker()
    worker.start()
    provider = Scripted()
    settings = Settings(profiles=[Profile.from_preset("ollama")])
    settings.active_profile = settings.profiles[0].id
    service = ProjectService(ProjectStore(str(tmp_path / "projects")), backend, worker, settings_loader=lambda: settings,
                             provider_factory=lambda profile: provider, registry_factory=sim_registry)
    httpd = make_server(service, "127.0.0.1", 0, max_upload=64 * 1024)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    yield SimpleNamespace(base=base, client=Client(base), backend=backend, provider=provider, service=service)
    service.shutdown()
    httpd.shutdown()
    httpd.server_close()
    worker.stop()


def project(sim):
    c = sim.client
    pid = new_project(c, "Swing arm")
    c.upload(pid, BLOCK, b"STEP")
    c.upload(pid, ARM, b"STEP")
    return pid


def tools(sim, pid, *calls):
    """A copilot turn that makes these tool calls, one per step. Returns their results."""
    sim.service.reset_chat(pid)  # a new conversation: long results of earlier turns would be compacted first
    sim.provider.script = [[ToolCall("t%d" % i, name, args)] for i, (name, args) in enumerate(calls)] + ["Done."]
    events = sim.client.chat(pid, "go")
    ended = [e for e in events if e["kind"] == "tool_end"]
    assert [e["state"] for e in ended] == ["ok"] * len(calls), events
    return [json.loads(e["result"]) for e in ended]


def command(sim, pid, **args):
    return sim.client.json("POST", "/api/projects/%s/command" % pid, {"tool": "simulation_studies", "args": args})


# ----------------------------------------------------------------------
# the endpoints
# ----------------------------------------------------------------------

def test_a_project_without_runs_has_no_simulation_and_no_studies(sim):
    c = sim.client
    pid = project(sim)
    status, headers, data = c.gzip_json("/api/projects/%s/simulation" % pid)
    assert status == 200 and data == {"simulation": None} and headers["ETag"] == '"none"'
    assert "Content-Encoding" not in headers and headers["Cache-Control"] == "no-cache"
    status, headers, raw = c.request("GET", "/api/projects/%s/simulation" % pid, headers={"If-None-Match": '"none"'})
    assert status == 304 and raw == b""
    assert c.json("GET", "/api/projects/%s/studies" % pid) == (200, {"studies": []})
    status, data = c.json("GET", "/api/projects/%s/simulation.csv" % pid)
    assert status == 404 and "no dynamics run" in data["error"]
    for path in ("simulation", "simulation.csv", "studies"):
        assert c.json("GET", "/api/projects/000000000000/%s" % path)[0] == 404


def test_the_run_is_served_with_its_series_and_goes_when_the_model_changes(sim):
    c = sim.client
    pid = project(sim)
    result, = tools(sim, pid, ("simulate_dynamics", {"assembly": ARM, "csv": "run.csv", "overwrite": True}))
    assert result["joints"][0]["angle"]["end"] == pytest.approx(60.0, abs=1e-3)

    status, headers, data = c.gzip_json("/api/projects/%s/simulation" % pid)
    run = data["simulation"]
    assert status == 200 and headers["Content-Encoding"] == "gzip" and "Accept-Encoding" in headers["Vary"]
    assert headers["ETag"] == '"s%d-s1"' % run["id"] and run["study"] == "s1" and run["csv"] is True
    assert (run["assembly"], run["label"], run["duration_s"], run["samples"]) == (ARM, "Swing arm", 1.0, 50)
    part, = run["motion"]["parts"]
    assert part["objects"] == [ARM] and part["origin"] == [100.0, 0.0, 0.0] and len(part["positions"]) == 3 * 51
    assert part["positions"][-3:] == pytest.approx([50.0, 0.0, -86.6025], abs=1e-2)  # the centre of gravity at 60°
    series = {s["name"]: s for s in run["chart"]["series"]}
    assert series["Hinge_deg"]["default"] and series["Hinge_deg"]["values"][-1] == pytest.approx(60.0, abs=1e-3)
    assert {"Hinge_deg_s", "kinetic_J", "potential_J", "total_J"} <= set(series)
    assert run["events"] and "upper limit" in run["events"][0]["text"]
    # nothing changed: not sent again; without gzip it is plain JSON
    status, _, raw = c.request("GET", "/api/projects/%s/simulation" % pid, headers={"If-None-Match": headers["ETag"]})
    assert status == 304 and raw == b""
    status, plain, raw = c.request("GET", "/api/projects/%s/simulation" % pid)
    assert status == 200 and "Content-Encoding" not in plain and json.loads(raw)["simulation"]["id"] == run["id"]

    # every sample as a download that a browser saves and does not show
    status, headers, raw = c.request("GET", "/api/projects/%s/simulation.csv" % pid)
    text = raw.decode()
    assert status == 200 and headers["Content-Type"].startswith("text/csv")
    assert headers["Content-Disposition"].startswith("attachment") and "Swing arm-dynamics.csv" in headers["Content-Disposition"]
    assert "sandbox" in headers["Content-Security-Policy"] and headers["X-Content-Type-Options"] == "nosniff"
    lines = text.strip().splitlines()
    assert lines[0].startswith('"t_s","Hinge_deg","Hinge_deg_s"') and len(lines) == 52
    assert float(lines[-1].split(",")[1]) == pytest.approx(60.0, abs=1e-3)

    # the study: one, of the run without its output file; the page is told its playback is there
    status, data = c.json("GET", "/api/projects/%s/studies" % pid)
    study, = data["studies"]
    assert (study["id"], study["name"], study["tool"], study["target"]) == ("s1", "Dynamics: Swing arm", "simulate_dynamics", ARM)
    assert study["stale"] is False and study["view"] == "playback" and study["runs"] == 1
    assert {"name": "Hinge end", "unit": "deg", "value": pytest.approx(60.0, abs=1e-3)} in study["numbers"]

    # the model changes: the playback goes, the study is stale
    tools(sim, pid, ("set_property", {"object": ARM, "property": "Stop", "value": 30}))
    status, headers, data = c.gzip_json("/api/projects/%s/simulation" % pid)
    assert data == {"simulation": None} and headers["ETag"] == '"none"'
    assert c.json("GET", "/api/projects/%s/simulation.csv" % pid)[0] == 404
    study, = c.json("GET", "/api/projects/%s/studies" % pid)[1]["studies"]
    assert study["stale"] is True and "view" not in study and "rerun" in study["note"]


def test_the_panels_commands_rerun_rename_and_delete(sim):
    c = sim.client
    pid = project(sim)
    tools(sim, pid, ("analyze_stress", {"object": BLOCK}), ("simulate_dynamics", {"assembly": ARM}))
    listed = c.json("GET", "/api/projects/%s/studies" % pid)[1]["studies"]
    assert [(s["id"], s["name"], s.get("view")) for s in listed] == [
        ("s2", "Dynamics: Swing arm", "playback"), ("s1", "Stress: Block", "results")]
    assert listed[1]["summary"] == "Block: max von Mises stress 80 MPa, safety factor 2.94."

    # nothing is stale yet
    status, data = command(sim, pid, action="rerun", study="stale")
    assert status == 200 and data["result"]["reran"] == [] and "No study is stale" in data["result"]["summary"]
    assert sim.backend.runs == ["analyze_stress", "simulate_dynamics"]

    tools(sim, pid, ("set_property", {"object": BLOCK, "property": "Length", "value": 60}),
          ("set_property", {"object": ARM, "property": "Stop", "value": 30}))
    assert [s["stale"] for s in c.json("GET", "/api/projects/%s/studies" % pid)[1]["studies"]] == [True, True]
    versions = len(c.json("GET", "/api/projects/%s/history" % pid)[1]["versions"])

    status, data = command(sim, pid, action="rerun", study="stale")
    result = data["result"]
    assert status == 200 and data["changed"] is True and data["tool"] == "simulation_studies"
    assert sim.backend.runs[2:] == ["analyze_stress", "simulate_dynamics"]  # in the order they first ran
    assert [(r["id"], r["changes"]) for r in result["reran"]] == [
        ("s1", "max von Mises stress 80 → 120 MPa, safety factor 2.94 → 1.96"),
        ("s2", result["reran"][1]["changes"])]
    assert "Hinge end 60 → 30 deg" in result["reran"][1]["changes"]
    assert result["summary"].startswith("Reran 2 studies. Stress: Block: max von Mises stress 80 → 120 MPa")
    assert [(s["stale"], s["runs"]) for s in result["studies"]] == [(False, 2), (False, 2)]
    # the new run is there to play, and it is this study's
    run = c.gzip_json("/api/projects/%s/simulation" % pid)[2]["simulation"]
    assert run["study"] == "s2" and run["motion"]["parts"][0]["positions"][-3:] == pytest.approx([86.6025, 0.0, -50.0], abs=1e-2)
    assert len(c.json("GET", "/api/projects/%s/history" % pid)[1]["versions"]) >= versions  # a command like any other

    status, data = command(sim, pid, action="rename", study="s1", name="  Bracket   under load ")
    assert status == 200 and data["result"]["renamed"] == {"id": "s1", "name": "Bracket under load"}
    status, data = command(sim, pid, action="rename", study="s1", name="Dynamics: Swing arm")
    assert status == 422 and "already called" in data["error"]
    status, data = command(sim, pid, action="rerun", study="Bracket under load")
    assert status == 200 and data["result"]["reran"][0]["changes"] == "max von Mises stress 120 MPa (unchanged), safety factor 1.96 (unchanged)"
    status, data = command(sim, pid, action="delete", study="s2")
    assert status == 200 and data["result"]["deleted"]["id"] == "s2"
    assert [s["name"] for s in c.json("GET", "/api/projects/%s/studies" % pid)[1]["studies"]] == ["Bracket under load"]
    # mistakes are told, not run
    assert command(sim, pid, action="rerun", study="s9")[0] == 422
    assert command(sim, pid, action="rerun")[0] == 422
    assert command(sim, pid, action="shred", study="s1")[0] == 400
    status, data = c.json("POST", "/api/projects/%s/command" % pid, {"tool": "simulation_studies", "args": {"action": "list"}},
                          csrf=False)
    assert status == 403


def test_the_page_loads_the_simulation_scripts(sim):
    c = sim.client
    status, headers, body = c.request("GET", "/")
    page = body.decode()
    assert status == 200 and 'href="/static/simulation.css"' in page and 'id="studies"' in page
    # the arithmetic before the panel, both before the app that starts them
    assert page.index("/static/simmath.js") < page.index("/static/simulation.js") < page.index("/static/app.js")
    assert page.index('id="project-list"') < page.index('id="studies"') < page.index('id="props"')  # tree, simulations, properties
    for name, marker in (("simmath.js", "CopilotSimMath"), ("simulation.js", "window.CopilotSimulation"), ("simulation.css", ".sim-dock")):
        status, headers, body = c.request("GET", "/static/" + name)
        text = body.decode()
        assert status == 200 and marker in text
        assert "http://" not in text.replace("http://www.w3.org/2000/svg", "") and "https://" not in text  # nothing remote
    # the panel runs only the studies tool, which the server lets the page run
    from openfillet.web.service import COMMAND_TOOLS

    status, headers, body = c.request("GET", "/static/simulation.js")
    assert "simulation_studies" in COMMAND_TOOLS and body.count(b'tool: "simulation_studies"') == 1
    assert b"innerHTML" not in body and b"eval(" not in body


# ----------------------------------------------------------------------
# the page, in a browser
# ----------------------------------------------------------------------

@pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")
def test_playback_chart_and_studies_in_the_browser(sim, tmp_path):
    pid = project(sim)
    tools(sim, pid, ("analyze_stress", {"object": BLOCK}), ("simulate_dynamics", {"assembly": ARM}))
    # the copilot's answer to the message the script sends: it changes the arm's stop
    sim.service.reset_chat(pid)
    sim.provider.script = [[ToolCall("c1", "set_property", {"object": ARM, "property": "Stop", "value": 30})], "Changed."]
    out = tmp_path / "shots"
    out.mkdir()
    proc = subprocess.run([NODE, os.path.join(JS, "simulation_browser.js"), sim.base, pid, str(out)],
                          env=node_env(), capture_output=True, text=True, timeout=600)
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
    assert lines, "no report from the browser script:\n%s\n%s" % (proc.stdout[-3000:], proc.stderr[-3000:])
    r = json.loads(lines[-1])
    if "skip" in r:
        pytest.skip(r["skip"])
    assert not r["errors"], r["errors"]

    # a run is there: its timeline opens, paused at the start, with the parts where the model has them
    o = r["opened"]
    assert o["dock"] and o["time"] == "0.00 / 1.00 s" and o["play"] == "Play" and o["t"] == 0 and not o["playing"]
    assert "Dynamics run of Swing arm: 1.00 s, 50 steps" in o["title"]
    assert o["tip"] == pytest.approx([200, 0, 0], abs=1e-3)
    assert o["speeds"] == ["1×", "0.5×", "0.25×", "0.1×"]

    # playing moves the arm; at the end it stops on its stop at 60°
    p = r["played"]
    assert p["playing"] and 0 < p["t"] < 1 and p["label"] == "Pause"
    assert p["tip"][2] < -1 and p["tip"][0] < 200  # falling
    e = r["ended"]
    assert not e["playing"] and e["t"] == pytest.approx(1.0) and e["time"] == "1.00 / 1.00 s"
    assert e["tip"] == pytest.approx([100.0, 0.0, -173.205], abs=0.05)
    assert e["scrub"] == "1000"
    # the picture: where the tip was there is no arm any more, where it is now there is
    px = r["pixels"]
    assert px["tipBefore"] != px["background"] and px["tipWhileMoved"] == px["background"], px
    assert px["movedTip"] != px["movedBackground"], px

    # scrubbing: the middle of the bar is the middle of the run; the keyboard moves it too
    s = r["scrubbed"]
    assert s["t"] == pytest.approx(0.5, abs=0.01) and s["time"].endswith(" / 1.00 s") and not s["playing"]
    assert s["tip"][2] < -100
    assert r["keyed"]["home"] == 0 and r["keyed"]["end"] == pytest.approx(1.0)
    assert 0 < r["keyed"]["right"] <= 0.011
    # Space plays while the timeline has the focus, and types a space in the message box
    k = r["space"]
    assert k["onScrubber"] is True and k["again"] is False
    assert k["inMessage"] == {"playing": False, "text": "a b"}
    assert k["onLoopButton"] == {"playing": False, "loop": True}  # a button keeps its own Space

    # speed and loop
    # at 0.25× the run's time passes at a quarter of the clock's (less on a machine too busy to draw)
    assert r["speed"]["value"] == 0.25 and 0.02 < r["speed"]["rate"] < 0.45 and r["speed"]["playing"] is False
    assert r["loop"]["pressed"] == "true" and r["loop"]["wrapped"] is True

    # events are ticks on the bar: hover text, and a click goes there
    t = r["ticks"]
    assert t["count"] >= 1 and "Hinge reached its upper limit (60 deg)" in t["title"]
    assert t["after"] == pytest.approx(t["t"], abs=1e-6) and 0.1 < t["t"] < 0.5

    # the chart: the joint's angle at first, with its value at the cursor, which follows the timeline
    ch = r["chart"]
    assert ch["legend"] == ["Hinge"] and ch["lines"] == 1 and len(ch["path"]) > 200
    assert ch["valueAtEnd"] == "60 deg" and ch["valueAtStart"] == "0 deg"
    assert ch["cursorAtStart"] == pytest.approx(ch["plot"]["x0"], abs=0.2) and ch["cursorAtEnd"] == pytest.approx(ch["plot"]["x1"], abs=0.2)
    assert ch["width"] == pytest.approx(ch["svgWidth"], abs=2) and ch["unitLabels"][:1] == ["deg"]
    # dragging the cursor moves through the run (and the arm with it)
    d = r["drag"]
    assert d["t"] == pytest.approx(0.75, abs=0.01) and d["time"].startswith("0.75") and d["tip"][2] < -100
    # more quantities: a second unit gets the right-hand axis, a third fills the height
    m = r["more"]
    assert m["groups"] == ["Speeds", "Forces and torques", "Positions", "Energy"] and "Hinge speed (deg/s)" in m["options"]
    assert m["legend"] == ["Hinge", "Hinge speed", "kinetic energy", "total energy"] and m["lines"] == 4
    assert m["addDisabled"] is True and m["units"] == ["deg", "deg/s"] and "J: scaled to fit" in m["note"]
    assert m["afterRemove"] == ["Hinge", "kinetic energy", "total energy"]
    assert len(set(m["colours"])) == 4  # each line its own colour
    # light and dark
    assert r["theme"]["light"] != r["theme"]["dark"]
    # a narrow panel: the chart fits it
    n = r["narrow"]
    assert n["svg"] <= n["pane"] and n["svg"] >= 180 and n["overflow"] is False and n["lines"] == 3

    # the CSV: every sample
    csv = r["csv"]
    assert csv["href"].endswith("/api/projects/%s/simulation.csv" % pid) and csv["lines"] == 52 and csv["hasDownload"]
    assert csv["head"].startswith('"t_s","Hinge_deg"') and "attachment" in csv["disposition"]

    # selecting and hiding go on while a run is shown: the arm is picked where it is shown
    sel = r["select"]
    assert sel["picked"] == [ARM] and sel["face"].startswith("Face") and sel["chips"] == 1
    # the clicked point is kept where the model has it (the arm's front face), not where it is shown
    assert sel["point"] == pytest.approx([150.0, -10.0, 0.0], abs=0.6)
    assert sel["tree"] == [ARM] and sel["hidden"] is True and sel["shownAgain"] is True

    # measuring shows the model as the document has it, and says so
    ms = r["measure"]
    assert ms["posed"] is False and "Measuring shows the model where the document has it" in ms["note"]
    assert ms["after"] is True and ms["noteAfter"] == ""

    # closing puts everything back
    cl = r["closed"]
    assert cl["dock"] is False and cl["poses"] == 0 and cl["tip"] == pytest.approx([200, 0, 0])
    assert cl["pixel"] == px["tipBefore"]

    # the Simulations list
    st = r["studies"]
    assert st["title"] == "Simulations" and st["names"] == ["Dynamics: Swing arm", "Stress: Block"]
    assert "safety factor 2.94" in st["summaries"][1] and st["stale"] == [False, False] and st["rerunStale"] is False
    assert st["buttons"] == ["Show", "Rerun", "Rename", "Delete"]
    # Show brings the run back without running it again, and the result's colours
    sh = r["show"]
    assert sh["dock"] is True and sh["badge"] == "playing" and sh["results"] is True
    assert sim.backend.runs[:2] == ["analyze_stress", "simulate_dynamics"]

    # the copilot changes the arm: the playback closes, the study is stale
    stale = r["stale"]
    assert stale["dock"] is False and stale["badges"] == ["stale", ""] and stale["rerunStale"] == "Rerun stale (1)"
    assert "model changed" in stale["toast"] and stale["what"] == "2 · 1 stale"
    # Show on the stale study runs it again, and says so
    rr = r["rerun"]
    assert "not kept any more" in rr["toast"] and rr["badges"] == ["playing", ""] and rr["dock"] is True
    assert "Hinge end 60 → 30 deg" in rr["changes"] and rr["endTip"] == pytest.approx([173.205, 0.0, -100.0], abs=0.05)
    assert sim.backend.runs[2:4] == ["simulate_dynamics", "analyze_stress"]  # then Rerun on the stress study
    assert "(unchanged)" in r["rerunOne"]["changes"] and r["rerunOne"]["runs"] == "run 2 times"

    # rename in place (the study run last is listed first), delete after asking
    rn = r["rename"]
    assert rn["names"] == ["Stress: Block", "Arm on its stop"] and rn["escaped"] == rn["names"]
    de = r["delete"]
    assert "Delete the study “Stress: Block”" in de["asked"] and de["kept"] == rn["names"] and de["names"] == ["Arm on its stop"]

    # folded away, and found with Ctrl+K
    assert r["folded"] == {"body": False, "what": "1", "expanded": "false"}
    se = r["search"]
    assert "Play the dynamics run" in se["play"] and "Rerun the stale simulations" in se["stale"]
    assert se["ran"] is True

    # hands-on mode and the playback both move the parts in the view: starting one ends the other
    ho = r["handsOn"]
    assert ho["before"] == {"open": True, "posed": True} and ho["started"] is True
    assert ho["during"] == {"open": False, "dock": False, "pressed": "true"}
    assert ho["after"] == {"open": True, "on": False, "floor": None, "pressed": "false", "posed": True}
