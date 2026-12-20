"""The 3D view's tools: view cube, grid, perspective, section plane, measuring, and the page layout.

* tests/js/*.test.js are unit tests of the view's geometry (viewmath.js), run with node.
* The browser test drives Chromium through Playwright for node (tests/js/viewer_browser.js) against the
  web app with a stand-in CAD engine whose model is a 40 x 30 x 10 box and a cylinder r5 x 10.

Both are skipped when node (or Playwright and its Chromium) is not installed.
"""

import glob
import hashlib
import json
import math
import os
import shutil
import subprocess
import threading

import pytest

from openfillet.scene.model import Scene, SceneObject
from openfillet.tools.registry import string
from openfillet.config import Profile, Settings
from openfillet.web.server import make_server
from openfillet.web.service import FreeCADWorker, ProjectService
from openfillet.web.store import ProjectStore

from test_web import Client, FakeBackend, Scripted, make_registry, new_project

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = os.path.join(ROOT, "tests", "js")
NODE = shutil.which("node")


def node_env():
    """NODE_PATH with the global node modules, where Playwright usually is."""
    env = dict(os.environ)
    paths = [p for p in env.get("NODE_PATH", "").split(os.pathsep) if p]
    npm = shutil.which("npm")
    if npm:
        try:
            paths.append(subprocess.run([npm, "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    paths.append("/opt/node-tools/node_modules")
    env["NODE_PATH"] = os.pathsep.join(p for p in paths if p and os.path.isdir(p))
    return env


def have_playwright():
    if not NODE:
        return False
    try:
        return subprocess.run([NODE, "-e", "require.resolve('playwright')"], env=node_env(), capture_output=True,
                              timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def run_browser(base, pid, out, scenario):
    """Run tests/js/viewer_browser.js and return what it reports (skips the test when it cannot run)."""
    proc = subprocess.run([NODE, os.path.join(JS, "viewer_browser.js"), base, pid, str(out), scenario],
                          env=node_env(), capture_output=True, text=True, timeout=600)
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
    assert lines, "no report from the browser script:\n%s\n%s" % (proc.stdout[-3000:], proc.stderr[-3000:])
    report = json.loads(lines[-1])
    if "skip" in report:
        pytest.skip(report["skip"])
    return report


# ----------------------------------------------------------------------
# JavaScript unit tests
# ----------------------------------------------------------------------

@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_viewmath_unit_tests():
    files = sorted(glob.glob(os.path.join(JS, "*.test.js")))
    assert files
    proc = subprocess.run([NODE, "--test"] + files, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-2000:]


def test_page_loads_the_view_tools(tmp_path):
    with open(os.path.join(ROOT, "openfillet", "web", "static", "index.html")) as fh:
        page = fh.read()
    # viewmath.js before viewer.js, layout.js before app.js
    assert page.index("/static/viewmath.js") < page.index("/static/viewer.js")
    assert page.index("/static/layout.js") < page.index("/static/app.js")
    for ident in ("grid-btn", "persp-btn", "section-btn", "measure-btn", "workspace-split", "sidebar-collapse",
                  "sidebar-expand"):
        assert 'id="%s"' % ident in page
    # the splitter sits between the conversation and the 3D view, as a keyboard-usable separator
    assert page.index('class="chat"') < page.index('id="workspace-split"') < page.index('id="viewer-pane"')
    assert 'role="separator"' in page and 'tabindex="0"' in page


# ----------------------------------------------------------------------
# the browser test
# ----------------------------------------------------------------------

def box_object(name, label, size, origin=(0.0, 0.0, 0.0)):
    """A closed box with FreeCAD-like faces (Face1 bottom, Face2 top, Face3 front, Face4 back, Face5 left,
    Face6 right; each wound outwards) and 12 straight edges."""
    (sx, sy, sz), (ox, oy, oz) = size, origin
    corner = lambda i, j, k: (ox + i * sx, oy + j * sy, oz + k * sz)  # noqa: E731
    faces = [
        [corner(0, 0, 0), corner(0, 1, 0), corner(1, 1, 0), corner(1, 0, 0)],  # bottom, seen from below
        [corner(0, 0, 1), corner(1, 0, 1), corner(1, 1, 1), corner(0, 1, 1)],  # top
        [corner(0, 0, 0), corner(1, 0, 0), corner(1, 0, 1), corner(0, 0, 1)],  # front (y = 0)
        [corner(1, 1, 0), corner(0, 1, 0), corner(0, 1, 1), corner(1, 1, 1)],  # back
        [corner(0, 1, 0), corner(0, 0, 0), corner(0, 0, 1), corner(0, 1, 1)],  # left (x = 0)
        [corner(1, 0, 0), corner(1, 1, 0), corner(1, 1, 1), corner(1, 0, 1)],  # right
    ]
    o = SceneObject(name, label, "Part::Feature", key=name, closed=True, color=(0.62, 0.68, 0.78))
    o.face_tris.append(0)
    o.face_verts.append(0)
    for quad in faces:
        base = len(o.positions) // 3
        for p in quad:
            o.positions.extend(p)
        o.indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])
        o.face_tris.append(len(o.indices) // 3)
        o.face_verts.append(len(o.positions) // 3)
    edges = []
    for k in (0, 1):
        edges += [(corner(0, 0, k), corner(1, 0, k)), (corner(1, 0, k), corner(1, 1, k)),
                  (corner(1, 1, k), corner(0, 1, k)), (corner(0, 1, k), corner(0, 0, k))]
    edges += [(corner(i, j, 0), corner(i, j, 1)) for i, j in ((0, 0), (1, 0), (1, 1), (0, 1))]
    o.edge_verts.append(0)
    for a, b in edges:
        o.edge_positions.extend(a + b)
        o.edge_verts.append(len(o.edge_positions) // 3)
    return o


def cylinder_object(name, label, center, radius, height, n=48):
    """A closed cylinder: Face1 side, Face2 top, Face3 bottom; Edge1 top circle, Edge2 bottom circle, Edge3 seam."""
    cx, cy, cz = center
    ring = [(cx + radius * math.cos(2 * math.pi * i / n), cy + radius * math.sin(2 * math.pi * i / n)) for i in range(n)]
    o = SceneObject(name, label, "Part::Feature", key=name, closed=True, color=(0.85, 0.6, 0.3))
    o.face_tris.append(0)
    o.face_verts.append(0)
    # side
    for x, y in ring:
        o.positions.extend([x, y, cz, x, y, cz + height])
    for i in range(n):
        a, b = 2 * i, 2 * ((i + 1) % n)
        o.indices.extend([a, b, b + 1, a, b + 1, a + 1])
    o.face_tris.append(len(o.indices) // 3)
    o.face_verts.append(len(o.positions) // 3)
    for z, up in ((cz + height, True), (cz, False)):  # top, bottom: fans around the centre
        base = len(o.positions) // 3
        o.positions.extend([cx, cy, z])
        for x, y in ring:
            o.positions.extend([x, y, z])
        for i in range(n):
            a, b = base + 1 + i, base + 1 + (i + 1) % n
            o.indices.extend([base, a, b] if up else [base, b, a])
        o.face_tris.append(len(o.indices) // 3)
        o.face_verts.append(len(o.positions) // 3)
    o.edge_verts.append(0)
    for z in (cz + height, cz):
        for x, y in ring + ring[:1]:
            o.edge_positions.extend([x, y, z])
        o.edge_verts.append(len(o.edge_positions) // 3)
    o.edge_positions.extend([ring[0][0], ring[0][1], cz, ring[0][0], ring[0][1], cz + height])
    o.edge_verts.append(len(o.edge_positions) // 3)
    return o


class ShapesBackend(FakeBackend):
    """The stand-in engine with real shapes: "block.step" is a 40 x 30 x 10 box, "pin.step" a cylinder r5 x 10
    standing at (60, 15)."""

    def scene(self, ctx):
        self.record()
        objs = self.docs[self.active]["objects"]
        scene = Scene(key=hashlib.sha1(repr(objs).encode()).hexdigest()[:16], max_triangles=100000)
        for name in objs:
            if name == "pin.step":
                scene.objects.append(cylinder_object(name, "Pin", (60.0, 15.0, 0.0), 5.0, 10.0))
            else:
                scene.objects.append(box_object(name, "Block", (40.0, 30.0, 10.0)))
        return scene


class ResultsBackend(ShapesBackend):
    """The stand-in engine with an analysis result on the block: a value growing with x (0 to 40)."""

    def results(self, ctx):
        from array import array

        from openfillet.scene.fem_plot import BANDS
        from openfillet.scene.model import b64

        if "block.step" not in self.docs[self.active]["objects"]:
            return None
        o = box_object("block.step", "Block", (40.0, 30.0, 10.0))
        return {"id": 7, "object": "block.step", "label": "Block", "title": "Von Mises stress", "unit": "MPa",
                "lo": 0.0, "hi": 40.0, "bands": [list(c) for c in BANDS], "peak": [40.0, 0.0, 10.0],
                "peak_label": "max 40 MPa", "positions": b64(o.positions), "indices": b64(o.indices),
                "values": b64(array("f", o.positions[0::3])), "triangles": o.triangles}


def measuring_registry(disabled=()):
    """The test registry with a stand-in for FreeCAD's measure tool (the values a real FreeCAD gives)."""
    reg = make_registry(disabled)

    @reg.tool("measure", "measure", {"a": string("a"), "b": string("b")}, required=["a"])
    def measure(ctx, a):
        if a.get("b"):
            return {"a": a["a"], "b": a["b"], "min_distance": 0.0, "angle_deg": 90.0, "angle_between_lines_deg": 90.0}
        if a["a"] == "pin.step:Edge1":
            return {"reference": a["a"], "type": "Circle", "length": 31.415927, "radius": 5.0}
        return {"reference": a["a"]}

    return reg


@pytest.fixture
def shapes(tmp_path, monkeypatch, request):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    backend = getattr(request, "param", ShapesBackend)()
    worker = FreeCADWorker()
    worker.start()
    settings = Settings(profiles=[Profile.from_preset("ollama")])
    settings.active_profile = settings.profiles[0].id
    service = ProjectService(ProjectStore(str(tmp_path / "projects")), backend, worker, settings_loader=lambda: settings,
                             provider_factory=lambda profile: Scripted(), registry_factory=measuring_registry)
    httpd = make_server(service, "127.0.0.1", 0, max_upload=64 * 1024)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    yield base, Client(base)
    service.shutdown()
    httpd.shutdown()
    httpd.server_close()
    worker.stop()


@pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")
def test_view_tools_in_the_browser(shapes, tmp_path):
    base, c = shapes
    pid = new_project(c, "Block and pin")
    c.upload(pid, "block.step", b"STEP")
    c.upload(pid, "pin.step", b"STEP")
    out = tmp_path / "shots"
    out.mkdir()
    r = run_browser(base, pid, out, "fake")
    assert not r["errors"], r["errors"]

    # the layout: the 3D view gets most of the window; nothing overflows
    for size, share in (("1440", 0.55), ("1920", 0.55), ("1280", 0.5)):
        lay = r["layout" + size]
        assert lay["viewer"]["width"] >= share * lay["window"][0], (size, lay)
        assert lay["chat"]["width"] >= 260 and not lay["overflow"], (size, lay)
    assert r["layout1440"]["files"] is None  # folded away on a first visit below 1800 px
    assert r["layout1920"]["files"] is not None

    # the view cube
    assert r["cubeLabels"] == ["Front", "Right", "Top"]
    assert r["cubeTop"] == [0, 0, 1] and r["cubeTopUp"] == [0, 1, 0]  # as the Top button and key 2
    assert r["cubeEdge"] == [0, -0.707, 0.707]
    assert r["cubeCorner"] == [0.577, -0.577, 0.577]  # iso
    assert r["key1"] == [0, -1, 0]

    # the grid, labelled in mm, and its key
    assert r["grid"]["pressed"] == "true" and r["grid"]["label"].startswith("Grid ") and r["grid"]["label"].endswith(" mm")
    assert r["gridOff"] == {"hidden": True, "pressed": "false"}

    # picking works in both projections; zooming keeps the model point under the pointer
    for picked in (r["pickOrtho"], r["pickPersp"]):
        assert [(s["object"], s["elements"]) for s in picked] == [("block.step", ["Face2"])], picked
    assert r["persp"] == {"projection": "perspective", "pressed": "true"} and r["ortho"] == "orthographic"
    for zoom in (r["zoomPersp"], r["zoomOrtho"]):
        assert zoom["after"] < zoom["before"] and zoom["drift"] < 3, zoom

    # the section plane: across X through the middle by default, then Z at 5 mm caps the cut
    assert r["section1"]["on"] and r["section1"]["mode"] == "x" and r["section1"]["offset"] == pytest.approx(32.5)  # x runs 0 .. 65
    assert r["sectionPressed"] == "true"
    assert r["section2"]["mode"] == "z" and r["section2"]["offset"] == 5
    assert r["pickBefore"] == "block.step:face2"
    assert r["pickCut"] is None  # the top is cut away; the cap hides the inside, and picks nothing
    assert r["pickFlip"] == "block.step:face2"  # the other side kept: the top is back
    off, cut = r["capColor"]["off"], r["capColor"]["cut"]
    assert sum(cut) < sum(off) - 60, (off, cut)  # the hatched cap is darker than the lit top face
    assert r["sectionOff"] == {"on": False, "pressed": "false", "hidden": True}

    # measuring
    assert r["measureOn"]["on"] and r["measureOn"]["pressed"] == "true" and "Click a vertex" in r["measureOn"]["hint"]
    assert r["snapLabel"] == "Vertex" and r["centreSnap"] == "Centre"
    vv = r["vertexVertex"]
    assert "Distance\t30 mm" in vv["panel"] and "ΔY\t30 mm" in vv["panel"] and "ΔX\t0 mm" in vv["panel"], vv
    assert "From the model's vertex positions." in vv["panel"] and vv["dim"] == "30 mm"
    assert "Click a vertex" in r["afterEsc"]["panel"] and r["afterEsc"]["on"] and r["afterEsc"]["dimHidden"]
    assert "Centre → Block · Face2" in r["centreFace"] and "Distance\t0 mm" in r["centreFace"]  # the pin stands on z = 0
    edge = r["edge"]
    assert "Length\t31.416 mm" in edge["panel"] and "Radius\t5 mm" in edge["panel"] and "Diameter\t10 mm" in edge["panel"]
    assert "Exact values from FreeCAD." in edge["panel"] and edge["dim"] == "R 5 mm", edge
    assert "Angle\t90°" in r["faces"] and "Exact values from FreeCAD." in r["faces"], r["faces"]
    assert r["escElsewhere"] == 0
    assert r["measureOff"] == {"on": False, "pressed": "false"} and r["selectionAfterMeasure"] == 0

    # the splitter: dragged, kept across a reload, moved with the keyboard, reset with Enter
    s = r["split"]
    assert s["dragged"] == pytest.approx(s["before"] + 150, abs=3) and s["reloaded"] == s["dragged"]
    assert s["keyed"] == s["reloaded"] - 20 and s["reset"] == s["before"]
    assert s["aria"]["role"] == "separator" and s["aria"]["now"] and "3D view" in s["aria"]["text"]
    # the sidebar folds into a slim bar, stays folded after a reload, and unfolds
    sb = r["sidebar"]
    assert sb["folded"]["width"] <= 40 and sb["reloaded"]["width"] <= 40 and sb["unfolded"]["width"] >= 200
    assert sb["viewer"]["width"] > r["layout1440"]["viewer"]["width"] + 150
    assert sb["focus"] == "sidebar-collapse"


@pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")
@pytest.mark.parametrize("shapes", [ResultsBackend], indirect=True)
def test_stress_result_colours_in_the_browser(shapes, tmp_path):
    """An analysis result colours its part in bands with a legend and a marker at the maximum, and can be
    turned off (and on again)."""
    base, c = shapes
    pid = new_project(c, "Block")
    c.upload(pid, "block.step", b"STEP")
    out = tmp_path / "shots"
    out.mkdir()
    r = run_browser(base, pid, out, "results")
    assert not r["errors"], r["errors"]
    assert r["result"] == {"object": "block.step", "on": True}
    assert r["legend"].startswith("Von Mises stress") and "Block: max 40 MPa" in r["legend"]
    assert "36.7 – 40" in r["legend"] and "0 – 3.33" in r["legend"] and r["legend"].rstrip().endswith("MPa")
    assert r["peak"] == "max 40 MPa"
    # the top face near x = 40 is in the top band (dark red), near x = 0 in the lowest (dark blue)
    hot, cold = r["colors"]["hot"], r["colors"]["cold"]
    assert hot[0] > 100 and hot[0] > 3 * hot[2], r["colors"]
    assert cold[2] > cold[0] and cold[1] < 80, r["colors"]
    # turned off: the part's own grey-blue, a button to show the result again, no marker
    off = r["colors"]["off"]
    assert abs(off[0] - off[1]) < 40 and off[2] > off[0], r["colors"]
    assert r["off"] == {"panel": False, "show": "Show Von Mises stress", "peak": False}
    assert r["colors"]["again"] == hot and r["again"] is True
