"""The sketch editor without FreeCAD: a sketch in words (tools/sketch_words.py), the sessions behind the
page (web/sketches.py) on a stand-in engine, and the page that loads the editor. The solver itself is in
tests/freecad/test_sketch_editor_freecad.py, the editor in a browser in test_sketch_editor_browser.py there,
and the geometry under the pointer in tests/js/sketchmath.test.js."""

import math
import re

import pytest

from openfillet.tools import sketch_words as words
from openfillet.tools.registry import ToolError
from openfillet.web.sketches import MAX_SESSIONS

from test_web import new_project, web  # noqa: F401  (the fixture)

KINDS = ["line", "line", "circle", "arc", "point"]
NO = words.NOBODY


def told(kind, *g, **more):
    return words.constraint_words(dict({"type": kind, "g": (list(g) + [NO, 0] * 3)[:6]}, **more), KINDS)


# ----------------------------------------------------------------------
# words
# ----------------------------------------------------------------------

def test_constraints_read_as_sentences():
    assert told("Coincident", 0, 2, 1, 1) == "The end of Line 1 is on the start of Line 2"
    assert told("Coincident", 2, 3, -1, 1) == "The centre of Circle 3 is on the origin"
    assert told("PointOnObject", 4, 1, -2, 0) == "Point 5 lies on the Y axis"
    assert told("Horizontal", 0, 0) == "Line 1 is horizontal"
    assert told("Parallel", 0, 0, -3, 0) == "Line 1 is parallel to reference 1"
    assert told("Tangent", 0, 2, 3, 1) == "Line 1 is tangent to Arc 4 at its end"
    assert told("Symmetric", 0, 1, 0, 2, -2, 0) == "The start of Line 1 and the end of Line 1 are symmetric about the Y axis"
    assert told("Distance", 0, 0, value=40.0) == "Length of Line 1 = 40 mm"
    assert told("DistanceX", 0, 1, 2, 3, value=-12.5) == "Horizontal distance from the start of Line 1 to the centre of Circle 3 = 12.5 mm"
    assert told("Angle", 0, 0, 1, 0, value=30) == "Angle between Line 1 and Line 2 = 30°"
    assert told("Diameter", 2, 0, value=8, driving=False) == "Diameter of Circle 3 = 8 mm (reference, measured)"
    assert told("SnellsLaw", 0, 1, 1, 1).startswith("SnellsLaw constraint on")  # anything FreeCAD has gets words


def test_what_is_free_in_words():
    eps = 0.01
    assert words.direction_words([(0, 0), (0, 0)], eps) == ""
    assert words.direction_words([(eps, 0), (0, eps)], eps) == "any way"
    assert words.direction_words([(eps, 0), (0, 0)], eps) == "left and right"
    assert words.direction_words([(0, 0), (0, -eps)], eps) == "up and down"
    assert words.direction_words([(eps / 2, eps / 2), (eps / 2, eps / 2)], eps) == "along one direction (45°)"
    assert words.freedom_words([{"g": 2, "pos": 0, "how": "size"}, {"g": 0, "pos": 1, "how": "up and down"}], KINDS) == [
        "The size of Circle 3 is free", "The start of Line 1 can move up and down"]


def line(i, *p, **more):
    return dict({"i": i, "kind": "line", "p": list(p)}, **more)


def test_open_and_closed_outlines():
    square = [line(0, 0, 0, 9, 0), line(1, 9, 0, 9, 9), line(2, 9, 9, 0, 9), line(3, 0, 9, 0, 0)]
    hole = {"i": 4, "kind": "circle", "p": [4, 4, 1]}
    assert words.outlines(square + [hole]) == {"closed": 2, "open": 0, "open_ends": []}
    broken = words.outlines(square[:3] + [hole])
    assert (broken["closed"], broken["open"]) == (1, 1)
    assert sorted(broken["open_ends"]) == [[0, 0], [0, 9]]
    across = line(5, 0, 0, 9, 9)  # two corners where three lines meet
    assert words.outlines(square + [across])["closed"] == 0
    assert words.outlines(square + [dict(across, x=1)])["closed"] == 1  # construction geometry does not count
    half = [line(0, -5, 0, 5, 0), {"i": 1, "kind": "arc", "p": [0, 0, 5, 0, math.pi]}]
    assert words.outlines(half)["closed"] == 1
    assert words.summary(square + [hole, dict(across, x=1)]) == "4 lines, 1 circle and 1 construction line"


# ----------------------------------------------------------------------
# the page's requests
# ----------------------------------------------------------------------

class FakeSession:
    """A "sketch" that counts its steps."""
    made = 0

    def __init__(self, backend, target):
        if target.get("plane") == "AB":
            raise ToolError("the plane is XY, XZ or YZ")
        FakeSession.made += 1
        self.backend, self.target = backend, target
        self.id, self.rev, self.closed = "s%d" % FakeSession.made, 0, False

    def state(self):
        return {"session": self.id, "rev": self.rev}

    def scene(self):
        return {"refs": [], "lines": [], "axes": ["X", "Y"]}

    def do(self, ctx, op, args):
        if op == "bad":
            raise ToolError("not done: the solver found no position")
        self.rev += 1
        return self.state()

    def drag(self, args):
        return dict(self.state(), geometry=[args["to"]])

    def finish(self, ctx, replace):
        if self.target.get("sketch") and not replace:
            raise type("SketchChanged", (ToolError,), {})("the sketch was changed in the model")
        self.backend.docs[self.backend.active]["objects"].append("Sketch")
        return {"sketch": "Sketch", "label": "Sketch", "new": True, "body": None}, "the user drew the sketch Sketch"

    def close(self):
        self.closed = True


@pytest.fixture
def editor(web, monkeypatch):  # noqa: F811
    sessions = []

    def start(ctx, target):
        sessions.append(FakeSession(web.backend, target))
        return sessions[-1]

    web.backend.sketch_session = start
    pid = new_project(web.client)

    def post(**body):
        return web.client.json("POST", "/api/projects/%s/sketch" % pid, body)

    post.sessions, post.pid = sessions, pid
    return post


def versions(web, pid):  # noqa: F811
    return web.client.json("GET", "/api/projects/%s/history" % pid)[1]["versions"]


def test_a_sketch_is_one_version_and_steps_are_none(web, editor):  # noqa: F811
    before = len(versions(web, editor.pid))
    status, st = editor(action="start", target={"plane": "XY"})
    assert status == 200 and st["scene"]["axes"] == ["X", "Y"]
    sid = st["session"]
    assert editor(action="do", session=sid, rev=0, op="add", args={})[1]["rev"] == 1
    assert editor(action="drag", session=sid, rev=1, geometry=0, to=[1, 2])[1]["geometry"] == [[1, 2]]
    status, err = editor(action="do", session=sid, rev=0, op="add")  # made for a sketch that is not there any more
    assert status == 412 and "changed meanwhile" in err["error"]
    status, err = editor(action="do", session=sid, rev=1, op="bad")
    assert status == 422 and "no position" in err["error"]
    assert editor(action="state", session=sid)[1]["rev"] == 1  # what a page that was reloaded asks for
    assert len(versions(web, editor.pid)) == before
    status, made = editor(action="finish", session=sid, rev=1)
    assert status == 200 and made["sketch"] == "Sketch"
    assert editor.sessions[0].closed
    now = versions(web, editor.pid)
    assert len(now) == before + 1 and "Drew Sketch in the sketch editor" in str(now[0])
    assert editor(action="state", session=sid)[0] == 404


def test_cancel_errors_and_overwriting(web, editor):  # noqa: F811
    status, st = editor(action="start", target={"sketch": "Sketch"})
    sid = st["session"]
    status, err = editor(action="finish", session=sid, rev=0)
    assert status == 409 and "changed in the model" in err["error"]
    assert not editor.sessions[0].closed, "what was drawn is kept"
    assert editor(action="finish", session=sid, rev=0, replace=True)[0] == 200
    sid = editor(action="start", target={"plane": "XY"})[1]["session"]
    assert editor(action="cancel", session=sid) == (200, {"cancelled": True})
    assert editor.sessions[1].closed and editor(action="do", session=sid, rev=0, op="add")[0] == 404
    assert editor(action="start", target={"plane": "AB"})[0] == 422
    assert editor(action="start", target="XY")[0] == 400
    assert editor(action="shred")[0] == 400
    assert web.client.json("POST", "/api/projects/%s/sketch" % editor.pid, {"action": "start", "target": {}}, csrf=False)[0] == 403


def test_forgotten_sessions_are_closed(web, editor):  # noqa: F811
    for _ in range(MAX_SESSIONS + 1):
        assert editor(action="start", target={"plane": "XY"})[0] == 200
    assert [s.closed for s in editor.sessions] == [True] + [False] * MAX_SESSIONS
    assert web.client.json("DELETE", "/api/projects/%s" % editor.pid)[0] == 200
    assert all(s.closed for s in editor.sessions)


def test_finish_waits_for_the_copilot(web, editor):  # noqa: F811
    sid = editor(action="start", target={"plane": "XY"})[1]["session"]
    rt = web.service._rt(editor.pid)
    busy, rt.turn = rt.turn, type("Turn", (), {"done": False, "id": "t1"})()
    try:
        assert rt.busy
        status, err = editor(action="finish", session=sid, rev=0)
        assert status == 409 and "Your sketch is kept" in err["error"]
    finally:
        rt.turn = busy
    assert editor(action="finish", session=sid, rev=0)[0] == 200


# ----------------------------------------------------------------------
# the page
# ----------------------------------------------------------------------

def test_the_page_loads_the_editor(web):  # noqa: F811
    status, _, body = web.client.request("GET", "/")
    page = body.decode()
    assert status == 200 and 'href="/static/sketch.css"' in page
    assert page.index("/static/ribbon.js") < page.index("/static/sketchmath.js") < page.index("/static/sketch.js") < page.index("/static/app.js")
    for name, marker in (("sketchmath.js", "CopilotSketchMath"), ("sketch.js", "window.CopilotSketch"), ("sketch.css", ".sk-canvas")):
        status, _, body = web.client.request("GET", "/static/" + name)
        text = body.decode().replace("http://www.w3.org/2000/svg", "")
        assert status == 200 and marker in text
        assert "http://" not in text and "https://" not in text and "eval(" not in text
    # markup only ever comes from the constant icons, never from a name in the model
    js = web.client.request("GET", "/static/sketch.js")[2].decode()
    assert set(re.findall(r"innerHTML = ([^;]+);", js)) == {'ICONS[name] || ""', "ICONS[c.type]"}
    ribbon = web.client.request("GET", "/static/ribbon.js")[2].decode()
    assert "CopilotSketch.commands(a)" in ribbon


def test_the_page_and_the_engine_agree(web):  # noqa: F811
    """The steps and shapes the page asks for are ones the session has."""
    from openfillet.tools import sketch_session as engine

    js = web.client.request("GET", "/static/sketch.js")[2].decode()
    steps = set(re.findall(r'\bstep\("(\w+)"', js)) | {"undo", "redo"}
    assert steps == {n[3:] for n in dir(engine.SketchSession) if n.startswith("op_")}
    shapes = set(re.findall(r'(?:items = |push\(|geometry: )\[?\{ type: "([a-z]+)"', js))
    assert {"line", "circle", "arc", "slot", "point"} == shapes < set(engine.GEOMETRY_KINDS)
