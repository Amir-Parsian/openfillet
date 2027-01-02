"""The Requirements panel of the web app: its endpoint, its commands, and the page in Chromium
(tests/js/requirements_browser.js), with a stand-in engine that keeps the requirements but solves nothing."""

import json
import os
import subprocess

import pytest

from openfillet.tools import build_registry
from openfillet.tools import requirements as rq
from openfillet.tools import requirements_check as rc
from openfillet.tools import requirements_tools as rt
from openfillet.tools import studies
from openfillet.tools.registry import boolean

from test_simulation_app import BLOCK, SimBackend, project, sim_registry
from test_simulation_app import sim as sim  # noqa: F401 - the fixture, made with what is patched below
from test_web_viewer import JS, NODE, have_playwright, node_env


class Backend(SimBackend):
    def requirements(self, ctx):
        return rt.panel(ctx)


def registry(disabled=()):
    reg = sim_registry(disabled)
    reg._tools["design_requirements"] = build_registry().get("design_requirements")  # with the real load schema

    @reg.tool("check_requirements", "stand-in: the margins follow the load", {"assumed_cases": boolean("")}, mutates=True)
    def check_requirements(ctx, a):
        store = rc.load(ctx)
        rows = [rq.limit_row("max_mass_g", "Mass", "max", store["limits"]["max_mass_g"], 40.0, "g", "yours", "requirements")]
        for c in store["cases"]:
            force = c["setup"]["loads"][0]["force"]
            rows.append(rq.limit_row(c["id"] + ".min_safety_factor", "Safety factor, " + c["name"], "min",
                                     rq.case_limit(store, c, "min_safety_factor"), 300.0 / force, "", rq.ORIGIN[c["status"]],
                                     "assumptions" if c["status"] == rq.PROPOSED else "requirements", case=c["id"]))
        store["last"] = {"at": "today", "rows": rows, "requirements": rq.verdict(rows, "requirements"),
                         "assumed_cases": rq.verdict(rows, "assumptions"), "signature": rc.signature(store),
                         "fingerprint": studies.fingerprint(ctx, store["object"])}
        rc.save(ctx, store)
        return {"summary": rq.summary("Block", rows)}

    return reg


@pytest.fixture(autouse=True)
def stand_ins(monkeypatch):
    """The block has six faces that stay as they are; nothing here needs FreeCAD."""
    import test_simulation_app as app

    from test_requirements import block

    monkeypatch.setattr(app, "SimBackend", Backend)
    monkeypatch.setattr(app.SimCtx, "get", lambda self, ref: self.active_doc().getObject(ref), raising=False)
    monkeypatch.setattr(app, "sim_registry", registry)
    faces, box = block(40.0, 30.0, 10.0)
    monkeypatch.setattr(rc, "faces_of", lambda shape: faces)
    monkeypatch.setattr(rc, "box_of", lambda shape: box)
    monkeypatch.setattr(rc, "drop_faces", lambda shape: {})
    monkeypatch.setattr(rc, "dimension_cells", lambda doc: (None, {}))
    monkeypatch.setattr(rc, "part_of", lambda ctx, store: ctx.active_doc().getObject(store["object"]))
    monkeypatch.setattr(rt.fem_tools, "solid_of", lambda obj: obj)
    monkeypatch.setattr(rt, "_is_plastic", lambda ctx, obj: False)


CASE = {"name": "Shelf load", "from_user": True, "fixed_faces": ["Face1"],
        "loads": [{"faces": ["Face2"], "force": 100, "direction": [0, 0, -1]}]}


def run(sim, pid, tool, **args):
    return sim.client.json("POST", "/api/projects/%s/command" % pid, {"tool": tool, "args": args})


def read(sim, pid):
    status, data = sim.client.json("GET", "/api/projects/%s/requirements" % pid)
    assert status == 200
    return data["requirements"]


def start(sim, pid):
    status, data = run(sim, pid, "design_requirements", action="set", object=BLOCK, use="a shelf bracket", cases=[CASE],
                       limits={"min_safety_factor": 2, "max_mass_g": 50})
    assert status == 200, data
    return data


def test_the_panel_reads_and_changes_the_requirements(sim):  # noqa: F811
    pid = project(sim)
    assert read(sim, pid) == {}
    start(sim, pid)
    shown = read(sim, pid)
    assert shown["cases"][0]["loads"][0]["force"] == 100 and "last_check" not in shown
    assert run(sim, pid, "check_requirements")[0] == 200
    assert read(sim, pid)["last_check"]["requirements"] == "pass" and not read(sim, pid)["last_check"]["stale"]
    # a weaker requirement needs the user's word here too: the page sends it with the user's click
    loads = [{"faces": ["Face2"], "force": 50, "direction": [0, 0, -1]}]
    weaker = {"action": "set", "cases": [{"id": "L1", "from_user": True, "loads": loads}]}
    assert run(sim, pid, "design_requirements", **weaker)[0] == 422
    assert run(sim, pid, "design_requirements", user_confirmed=True, **weaker)[0] == 200
    after = read(sim, pid)
    assert after["cases"][0]["loads"][0]["force"] == 50 and after["last_check"]["stale"] and after["relaxed"]


def test_the_page_runs_only_the_two_tools(sim):  # noqa: F811
    from openfillet.web.service import COMMAND_TOOLS

    page = sim.client.request("GET", "/")[2].decode()
    assert page.index("/static/requirements.js") < page.index("/static/app.js") and 'id="reqs"' in page
    body = sim.client.request("GET", "/static/requirements.js")[2]
    assert {"design_requirements", "check_requirements"} <= set(COMMAND_TOOLS) and "improve_design" not in COMMAND_TOOLS
    assert b"innerHTML" not in body and b"eval(" not in body and b"http" not in body


@pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")
def test_the_panel_in_the_browser(sim, tmp_path):  # noqa: F811
    pid = project(sim)
    start(sim, pid)
    proc = subprocess.run([NODE, os.path.join(JS, "requirements_browser.js"), sim.base, pid, str(tmp_path)],
                          env=node_env(), capture_output=True, text=True, timeout=300)
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
    assert lines, "no report:\n%s\n%s" % (proc.stdout[-2000:], proc.stderr[-2000:])
    r = json.loads(lines[-1])
    if "skip" in r:
        pytest.skip(r["skip"])
    assert not r["errors"], r["errors"]
    assert r["first"]["what"] == "not checked" and r["first"]["assumed"] == 0
    assert r["proposed"]["assumed"] >= 4 and "not your requirements" in r["proposed"]["text"]
    assert r["checked"]["what"] == "met" and "Safety factor: 3 (at least 2, +50 %)" in r["checked"]["text"]
    assert r["accepted"]["assumed"] == r["proposed"]["assumed"] - 2  # one accepted, one rejected
    assert r["changed"]["what"] == "out of date" and "250 N" in r["changed"]["text"]
    assert r["rechecked"]["what"] == "not met"
    kept = read(sim, pid)
    assert kept["cases"][0]["loads"][0]["force"] == 250 and kept["cases"][1]["status"] == "accepted"
