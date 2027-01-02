"""Building by hand: the routes behind the ribbon's forms and handles, and the page's files.

The commands themselves run against FreeCAD in tests/freecad/test_direct_freecad.py and, in a browser,
tests/freecad/test_build_web_freecad.py; the move tool's geometry is in tests/js/movemath.test.js.
"""

import os
import re

from openfillet.scene.direct import MATE_TYPES, PREVIEW_TOOLS
from openfillet.scene.ribbon import COMMAND_TOOLS
from openfillet.tools import build_registry
from openfillet.tools.registry import ToolError
from openfillet.web import service

from test_web import command_registry, new_project, web  # noqa: F401 (web is a fixture)

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "openfillet", "web", "static")


def _static(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
        return fh.read()


def test_previewed_tools_are_commands_that_change_the_model():
    assert set(PREVIEW_TOOLS) <= set(COMMAND_TOOLS)
    tools = {t.name: t for t in build_registry()}
    assert all(tools[name].mutates for name in PREVIEW_TOOLS)


def test_page_uses_the_tools_it_may_run():
    script = _static("build.js")
    used = set(re.findall(r'tool: "(\w+)"', script)) | set(re.findall(r'simple\("\w+", "(\w+)"', script))
    assert {"create_primitive", "boolean", "pattern", "transform_object", "add_joint", "edit_joint"} <= used <= set(COMMAND_TOOLS)
    assert set(re.findall(r'live\("(\w+)"', script)) <= set(PREVIEW_TOOLS)
    offered = re.search(r"const TYPES = \[(.*?)\];", script, re.S).group(1)
    assert set(re.findall(r'\["(\w+)",', offered)) == set(MATE_TYPES)


def test_page_loads_the_files_in_order():
    page = _static("index.html")
    order = ["viewer.js", "preview.js", "movemath.js", "movetool.js", "build.js", "ribbon.js", "app.js"]
    at = [page.index("/static/%s" % name) for name in order]
    assert at == sorted(at) and "/static/build.css" in page


def test_preview_route(web, monkeypatch):  # noqa: F811
    c = web.client
    pid = new_project(c)
    web.service.registry_factory = command_registry
    monkeypatch.setattr(service, "PREVIEW_TOOLS", ("fillet",))  # the stand-in registry's
    url = "/api/projects/%s/preview" % pid
    args = {"object": "Box", "edges": ["Edge1"], "radius": "2"}
    assert c.json("POST", url, {"tool": "fillet", "args": args})[0] == 501  # an engine without previews

    seen = []

    def preview(ctx, tool, checked):
        web.backend.record()
        seen.append((tool.name, checked))
        if checked.get("radius") == 9:
            raise ToolError("the radius is too large for these edges")
        return {"result": {"ok": True}, "scene": None, "moved": [], "hidden": []}

    web.backend.preview = preview
    before = c.json("GET", "/api/projects/%s/history" % pid)
    status, res = c.json("POST", url, {"tool": "fillet", "args": args})
    assert status == 200 and res == {"tool": "fillet", "result": {"ok": True}, "scene": None, "moved": [], "hidden": []}
    assert seen[0][1]["radius"] == 2  # coerced, as for the command
    assert web.backend.threads == {"openfillet-freecad"}
    assert c.json("GET", "/api/projects/%s/history" % pid) == before and web.service._runtimes[pid].commands == []

    assert c.json("POST", url, {"tool": "fillet", "args": dict(args, radius=9)}) == (
        422, {"error": "the radius is too large for these edges"})
    assert c.json("POST", url, {"tool": "delete_objects", "args": {"objects": ["Box"]}})[0] == 400  # no preview
    assert c.json("POST", url, {"tool": "run_python", "args": {"code": "1"}})[0] == 400
    count = len(seen)
    with monkeypatch.context() as m:
        m.setattr(type(web.service._runtimes[pid]), "busy", property(lambda self: True))
        assert c.json("POST", url, {"tool": "fillet", "args": args})[0] == 409  # while the copilot works
    assert len(seen) == count


def test_placement_and_joints_routes(web):  # noqa: F811
    c = web.client
    pid = new_project(c)
    url = "/api/projects/%s/" % pid
    assert c.json("GET", url + "joints") == (200, {"assemblies": []})
    assert c.json("GET", url + "placement?object=Box")[0] == 501

    def placement(ctx, name):
        if name != "Box 1":
            raise ToolError("no object named %r" % name)
        return {"movable": True, "name": name}

    web.backend.placement = placement
    web.backend.joints = lambda ctx: {"assemblies": [{"name": "Assembly", "joints": []}]}
    assert c.json("GET", url + "placement?object=Box%201") == (200, {"movable": True, "name": "Box 1"})
    assert c.json("GET", url + "placement?object=Nope")[0] == 404
    assert c.json("GET", url + "placement")[0] == 400
    assert c.json("GET", url + "joints")[1]["assemblies"][0]["name"] == "Assembly"
