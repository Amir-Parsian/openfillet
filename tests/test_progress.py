"""What the page hears while FreeCAD works (GET /progress), Stop for a toolbar command, and the line that
shows it. The recompute itself: tests/freecad/test_responsive_freecad.py."""

import json
import subprocess
import threading
import time

import pytest

from openfillet.llm.http import CancelToken
from openfillet.tools.recompute import Activity, Stopped
from openfillet.tools.registry import array, string

from test_web import make_registry
from test_web_viewer import JS, NODE, ShapesBackend, have_playwright, new_project, node_env, shapes  # noqa: F401


def test_activity():
    a = Activity()
    assert a.snapshot() == {"running": False} and not a.stop()
    token = CancelToken()
    with a.doing("Changing the model", token):
        a.expect(3)
        a.computing("Pad")
        a.computed()
        p = a.snapshot()
        assert (p["what"], p["feature"], p["done"], p["total"]) == ("Changing the model", "Pad", 1, 3)
        assert p["running"] and p["can_stop"] and not p["stopping"]
        a.check()
        with a.doing("something inside"):  # belongs to what runs
            assert a.snapshot()["what"] == "Changing the model" and a.can_stop
        assert a.stop() and a.snapshot()["stopping"]
        with pytest.raises(Stopped):
            a.check()
        a.stage("Saving the change", can_stop=False)
        assert not a.stop() and not a.snapshot()["can_stop"] and a.snapshot()["feature"] == ""
        a.check()  # too late
    assert a.snapshot() == {"running": False}
    with pytest.raises(ValueError):
        with a.doing("x"):
            raise ValueError
    assert a.snapshot() == {"running": False}


class SlowBackend(ShapesBackend):
    @staticmethod
    def registry(disabled=()):
        """The test registry with a delete command that takes 10 seconds, feature by feature."""
        reg = make_registry(disabled)

        @reg.tool("delete_objects", "slow", {"objects": array(string("o"), "o")}, mutates=True)
        def delete_objects(ctx, a):
            ctx.activity.expect(50)
            for i in range(50):
                ctx.activity.check()
                ctx.activity.computing("Pad%03d" % i)
                time.sleep(0.2)
                ctx.activity.computed()
            return {"deleted": a["objects"]}

        return reg


@pytest.mark.parametrize("shapes", [SlowBackend], indirect=True)
def test_progress_and_stop_of_a_command(shapes):  # noqa: F811
    base, c = shapes
    pid = new_project(c, "Slow")
    c.upload(pid, "block.step", b"STEP")
    url = "/api/projects/%s/" % pid
    assert c.json("GET", url + "progress") == (200, {"running": False})
    answer = []
    thread = threading.Thread(target=lambda: answer.append(c.json("POST", url + "command", {
        "tool": "delete_objects", "args": {"objects": ["block.step"]}})))
    thread.start()
    limit = time.time() + 10
    while time.time() < limit:
        status, p = c.json("GET", url + "progress")
        if p.get("done", 0) >= 2:
            break
        time.sleep(0.05)
    assert p["total"] == 50 and p["can_stop"] and p["feature"].startswith("Pad"), p
    assert c.json("POST", url + "stop") == (200, {"stopping": True})
    thread.join(10)
    status, body = answer[0]
    assert status == 422 and "stopped" in body["error"]
    assert c.json("GET", url + "progress") == (200, {"running": False})
    assert c.json("POST", url + "stop") == (200, {"stopping": False})
    assert c.json("GET", "/api/projects/0000000000/progress")[0] == 404


@pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")
@pytest.mark.parametrize("shapes", [SlowBackend], indirect=True)
def test_the_page_says_what_is_computed_and_stops_it(shapes, tmp_path):  # noqa: F811
    base, c = shapes
    pid = new_project(c, "Slow")
    c.upload(pid, "block.step", b"STEP")
    proc = subprocess.run([NODE, "%s/progress_browser.js" % JS, base, pid, str(tmp_path / "progress.png")], env=node_env(), capture_output=True,
                          text=True, timeout=120)
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
    assert lines, proc.stdout[-2000:] + proc.stderr[-3000:]
    r = json.loads(lines[-1])
    if "skip" in r:
        pytest.skip(r["skip"])
    assert not r["errors"], r
    assert not r["idle"] and r["inside"], r
    assert r["text"].startswith("Computing Pad0") and " of 50" in r["text"], r
    assert r["clicked"].startswith("Stopping") and "stopped" in r["toast"] and not r["after"], r
