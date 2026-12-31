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

from openfillet.dynamics import handson
from openfillet.scene import appearance_library, environment as environments
from openfillet.scene.model import Scene, SceneObject
from openfillet.scene.png import encode_png
from openfillet.scene.raster import Camera
from openfillet.scene.render import render
from openfillet.tools.registry import object_schema, string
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


class LooksBackend(ShapesBackend):
    """The stand-in engine with appearances and an environment: an oak block, a chrome pin on it and a red
    see-through cover over a corner."""

    env = environments.PLAIN

    @staticmethod
    def look(obj, name, color=None):
        entry = appearance_library.find_appearance(name)
        obj.surface = appearance_library.resolve({"name": entry.name}, color or entry.color)
        obj.color, obj.opacity = obj.surface.color, entry.opacity
        return obj

    def looks(self):
        scene = Scene(key=hashlib.sha1(self.env.key().encode()).hexdigest()[:16], max_triangles=100000)
        scene.objects.append(self.look(box_object("block.step", "Block", (40.0, 30.0, 10.0)), "Oak"))
        scene.objects.append(self.look(cylinder_object("pin.step", "Pin", (60.0, 15.0, 0.0), 5.0, 10.0), "Chrome"))
        scene.objects.append(self.look(box_object("cover.step", "Cover", (14.0, 14.0, 20.0), (13.0, 8.0, 10.0)),
                                       "Tinted glass", (0.85, 0.1, 0.1)))
        scene.environment = self.env
        return scene

    def scene(self, ctx):
        self.record()
        return self.looks()

    @staticmethod
    def registry(disabled=()):
        """The test registry with a set_environment that keeps the environment on the engine."""
        reg = make_registry(disabled)

        @reg.tool("set_environment", "environment", {"preset": string("p"), "name": string("n"),
                                                     "ground": object_schema({"appearance": string("a")})})
        def set_environment(ctx, a):
            ctx.backend.env = environments.build(a, ctx.backend.env)
            return {"environment": ctx.backend.env.describe()}

        return reg


class HandsOnBackend(ShapesBackend):
    """The stand-in engine that also weighs its parts, for hands-on mode: the block (12 g) is grounded,
    "lever.step" is a 40 x 10 x 4 bar (1.6 g) lying on it and hinged to it at its end (it lifts up to 60°),
    and the pin is loose and of steel (6.17 g)."""

    def scene(self, ctx):
        scene = super().scene(ctx)
        for i, o in enumerate(scene.objects):
            if o.name == "lever.step":
                scene.objects[i] = box_object(o.name, "Lever", (40.0, 10.0, 4.0), (0.0, 10.0, 10.0))
        return scene

    def physics(self, ctx):
        self.record()

        def box(name, label, size, origin, **more):
            mass = size[0] * size[1] * size[2] * 1e-6  # 1 g/cm^3
            a, b, c = size
            points = [(origin[0] + i * a, origin[1] + j * b, origin[2] + k * c) for i in (0, 1) for j in (0, 1) for k in (0, 1)]
            return dict({"name": name, "label": label, "static": False, "mass": mass,
                         "cog": [origin[0] + a / 2, origin[1] + b / 2, origin[2] + c / 2],
                         "inertia": [[mass * (b * b + c * c) / 12, 0, 0], [0, mass * (a * a + c * c) / 12, 0],
                                     [0, 0, mass * (a * a + b * b) / 12]],
                         "shapes": [{"points": points}]}, **more)

        parts, joints = [], []
        objects = self.docs[self.active]["objects"]
        for name in objects:
            if name == "pin.step":
                mass, r, h = 7.85e-6 * math.pi * 25.0 * 10.0, 5.0, 10.0
                ring = [(60.0 + r * math.cos(2 * math.pi * k / 24), 15.0 + r * math.sin(2 * math.pi * k / 24)) for k in range(24)]
                parts.append({"name": name, "label": "Pin", "static": False, "mass": mass, "cog": [60.0, 15.0, 5.0],
                              "inertia": [[mass * (3 * r * r + h * h) / 12, 0, 0], [0, mass * (3 * r * r + h * h) / 12, 0],
                                          [0, 0, mass * r * r / 2]],
                              "shapes": [{"points": [(x, y, z) for z in (0.0, h) for x, y in ring],
                                          "rims": [([60.0, 15.0, 0.0], [0, 0, 1], r), ([60.0, 15.0, h], [0, 0, 1], r)]}]})
            elif name == "lever.step":
                parts.append(box(name, "Lever", (40.0, 10.0, 4.0), (0.0, 10.0, 10.0)))
                joints.append({"name": "Joint", "label": "Hinge", "type": "Revolute", "a": "block.step", "b": name,
                               "point": [0.0, 15.0, 12.0], "axis": [0, 1, 0], "angle": 0.0,
                               "limits": {"min_angle": -60.0, "max_angle": 0.0}, "active": True})
            else:
                parts.append(box(name, "Block", (40.0, 30.0, 10.0), (0.0, 0.0, 0.0), static="lever.step" in objects))
        return handson.build({"parts": parts, "joints": joints})


class HandsOnLooksBackend(HandsOnBackend):
    """Hands-on mode's parts in an environment: an oak block and lever and a chrome pin in the studio."""

    def scene(self, ctx):
        scene = super().scene(ctx)
        for o in scene.objects:
            LooksBackend.look(o, "Chrome" if o.name == "pin.step" else "Oak")
        scene.environment = environments.PRESETS["studio"]
        return scene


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
                             provider_factory=lambda profile: Scripted(),
                             registry_factory=getattr(backend, "registry", measuring_registry))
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


def _same_picture(backend, env, shot, out, name):
    """Compare what the 3D view showed (the colours at a lattice of points) with what scene/render.py draws
    for the same camera: the share of points that agree, and the reference picture's size."""
    backend.env = env
    cam = shot["camera"]
    width, height = shot["size"]
    stats = {}
    rgb = render(backend.looks(), Camera(tuple(cam["direction"]), tuple(cam["up"]), tuple(cam["center"]), cam["height"]),
                 width, height, env, stats=stats)
    with open(os.path.join(str(out), "%s-reference.png" % name), "wb") as fh:
        fh.write(encode_png(width, height, rgb))
    agree = total = 0
    for (x, y), seen in zip(shot["points"], shot["colours"]):
        if x > width - 150 and (y < 160 or y > height - 90):
            continue  # the view cube and the axes are drawn over the picture
        want = [0, 0, 0]
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                i = ((int(round(y)) + dy) * width + int(round(x)) + dx) * 3
                for k in range(3):
                    want[k] += rgb[i + k]
        total += 1
        agree += all(abs(seen[k] - want[k] / 9.0) <= 14 for k in range(3))
    return agree / total, stats


@pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")
@pytest.mark.parametrize("shapes", [LooksBackend], indirect=True)
def test_appearances_and_environments_in_the_browser(shapes, tmp_path):
    """The 3D view draws appearances and environments as scene/render.py does, and its Environment menu
    sets one of the ready-made environments or starts a request for one's own."""
    base, c = shapes
    pid = new_project(c, "Looks")
    c.upload(pid, "block.step", b"STEP")
    out = tmp_path / "shots"
    out.mkdir()
    r = run_browser(base, pid, out, "looks")
    assert not r["errors"], r["errors"]

    # plain: the grid and the edges, no floor or shadows; the objects have their surfaces
    assert r["plain"] == {"env": "plain", "floor": False, "shadow": False, "grid": True,
                          "surfaces": ["Oak", "Chrome", "Tinted glass"], "gl": 0}
    assert r["plainButtons"]["edges"] is False and r["plainButtons"]["grid"] is False

    # the menu: Plain (the one in use), the ten ready-made environments, and "describe your own"
    names = [m["text"].replace("✓", "").strip() for m in r["menu"]]
    assert names == ["Plain"] + [e.name for e in environments.PRESETS.values()] + ["Describe your own…"]
    assert [m["text"] for m in r["menu"] if m["checked"] == "true"] == ["Plain ✓"] and len(names) == 12

    # Studio: a floor with shadows instead of the grid and the edge lines
    assert r["studio"] == dict(r["plain"], env="studio", floor=True, shadow=True, grid=False)
    assert r["studioButtons"]["edges"] and r["studioButtons"]["grid"] and "Studio" in r["studioButtons"]["title"]
    assert r["menuStudio"] == ["Studio ✓"]
    backend = LooksBackend()
    share, stats = _same_picture(backend, environments.PRESETS["studio"], r["studioPicture"], out, "studio")
    assert stats["shadows"] and stats["floor"] and share > 0.93, share
    named = r["studioPicture"]["named"]
    red, green, blue = named["block"]
    assert red > green + 20 > blue + 40, named  # oak
    assert max(named["pin"]) - min(named["pin"]) < 40 and min(named["pin"]) > 120, named  # chrome: the sky in it
    assert named["cover"][0] > named["cover"][1] + 40, named  # the red cover

    # Dark showroom: a dark floor that mirrors the model
    assert r["showroom"]["env"] == "showroom" and r["showroom"]["shadow"]
    share, stats = _same_picture(backend, environments.PRESETS["showroom"], r["showroomPicture"], out, "showroom")
    assert stats["reflections"] and share > 0.93, share
    assert r["perspective"]["gl"] == 0 and r["perspective"]["env"] == "showroom"

    assert r["describe"] == {"text": "Set up the environment: ", "focused": True, "menu": True}
    assert r["back"] == r["plain"] and r["backButtons"]["grid"] is False


@pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")
@pytest.mark.parametrize("shapes", [HandsOnBackend], indirect=True)
def test_hands_on_mode_in_the_browser(shapes, tmp_path):
    """Hands-on mode: parts are lifted and fall back, a lever turns on its hinge up to its stop, the base can
    be let go of; and nothing of it reaches the model."""
    base, c = shapes
    pid = new_project(c, "Block, lever and pin")
    for name in ("block.step", "lever.step", "pin.step"):
        c.upload(pid, name, b"STEP")
    etag = c.gzip_json("/api/projects/%s/mesh" % pid)[1]["ETag"]
    out = tmp_path / "shots"
    out.mkdir()
    r = run_browser(base, pid, out, "handson")
    assert not r["errors"], r["errors"]

    before, entered = r["before"], r["entered"]
    assert (before["on"], before["pressed"], before["panel"], before["poses"], before["floor"]) == (False, "false", False, None, None)
    assert (entered["on"], entered["pressed"], entered["panel"], entered["floor"]) == (True, "true", True, 0)
    assert entered["projection"] == "perspective" and entered["poses"] == 3 and entered["hint"].startswith("Hands-on:")
    # everything lies where the model has it, at rest; the grounded block is held
    assert entered["asleep"] and "3 parts, 19.8 g in all; 1 is held in place." in entered["status"]
    assert entered["bodies"] == {"Block": {"at": [20, 15, 5], "moves": False}, "Lever": {"at": [20, 15, 12], "moves": True},
                                 "Pin": {"at": [60, 15, 5], "moves": True}}
    assert entered["joints"] == {"Hinge": {"value": 0, "mode": "free", "stop": 1}} and entered["rows"] == ["Hinge 0.0°"]
    assert r["hoverBase"] == {"label": "Block · 12 g · held in place", "cursor": ""}
    assert r["hoverPin"] == {"label": "Pin · 6.17 g · drag to move it", "cursor": "grab"}

    # the pin in the hand: up in the air, drawn there, and the hand pulls with its weight (6.17 g: 60.5 mN)
    lifted = r["lifted"]
    assert lifted["bodies"]["Pin"]["at"][2] > 12 and r["liftedPose"] > 7, lifted
    assert lifted["newtons"] == pytest.approx(0.00617 * 9.80665, rel=0.04), lifted
    assert lifted["status"].startswith("In your hand: Pin · 6.17 g · pulling ") and "(like 6." in lifted["pull"], lifted
    dropped = r["dropped"]
    assert dropped["asleep"] and dropped["pull"] is None and min(dropped["bodies"]["Pin"]["at"][2], 5.0) == pytest.approx(5.0, abs=0.2)
    assert dropped["bodies"]["Block"]["at"] == [20, 15, 5]

    # the lever goes as far as its stop (60°) and no further, and falls back
    up = r["leverUp"]
    assert up["joints"]["Hinge"]["value"] == pytest.approx(-60, abs=0.5) and up["joints"]["Hinge"]["stop"] == -1, up
    assert up["bodies"]["Lever"]["at"][2] > 25 and up["bodies"]["Block"]["at"] == [20, 15, 5], up
    assert r["leverDown"]["asleep"] and r["leverDown"]["joints"]["Hinge"]["value"] == pytest.approx(0, abs=0.5), r["leverDown"]
    # with friction it stays up; "Put back" lays everything where the model has it
    stays = r["leverStays"]
    assert stays["asleep"] and stays["joints"]["Hinge"]["mode"] == "hold" and stays["joints"]["Hinge"]["value"] < -50, stays
    back = r["putBack"]
    assert back["bodies"]["Lever"]["at"] == pytest.approx([20, 15, 12], abs=0.2), back
    assert back["bodies"]["Pin"]["at"] == pytest.approx([60, 15, 5], abs=0.2), back

    # without the hold on the base, the block is lifted and the lever on it comes along
    free = r["baseFree"]
    assert free["bodies"]["Block"]["moves"] and free["asleep"] and "held in place" not in free["status"], free
    block_up = r["blockUp"]
    assert block_up["bodies"]["Block"]["at"][2] > 15, block_up
    # (the block hangs from where it was taken, so not level; the lever is still on its pin, 7 to 21 mm away)
    assert block_up["bodies"]["Lever"]["at"][2] > 15, block_up
    assert 6.9 < math.dist(block_up["bodies"]["Lever"]["at"], block_up["bodies"]["Block"]["at"]) < 21.5, block_up
    # the hand carries the block and the lever: 13.6 g
    assert block_up["newtons"] == pytest.approx(0.0136 * 9.80665, rel=0.04), block_up
    assert block_up["status"].startswith("In your hand: Block · 12 g"), block_up
    assert r["blockDown"]["asleep"] and r["blockDown"]["bodies"]["Block"]["at"][2] < 16, r["blockDown"]

    # leaving: the view is as it was, and so is the model
    left = r["left"]
    assert (left["on"], left["pressed"], left["panel"], left["poses"], left["floor"]) == (False, "false", False, None, None)
    assert left["projection"] == before["projection"] and left["hint"] == before["hint"] and left["selection"] == 0
    assert left["camera"] == before["camera"]  # the mode had stepped back from the model, for room to lift things
    assert entered["camera"][6] == pytest.approx(1.5 * before["camera"][6], rel=0.2) and entered["camera"][:3] == before["camera"][:3]
    assert r["pickBefore"] == r["pickAfter"] and r["pickBefore"].startswith("block.step:face")
    assert r["keyOn"]["on"] and r["keyOn"]["bodies"]["Block"]["at"] == [20, 15, 5]  # read afresh: where the model has it
    assert not r["keyOff"]["on"] and r["keyOff"]["poses"] is None
    assert c.gzip_json("/api/projects/%s/mesh" % pid)[1]["ETag"] == etag


@pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")
def test_hands_on_mode_needs_an_engine_that_weighs_the_parts(shapes, tmp_path):
    base, c = shapes  # this stand-in engine has no physics()
    pid = new_project(c, "Block")
    c.upload(pid, "block.step", b"STEP")
    r = run_browser(base, pid, tmp_path, "nohandson")
    assert not r["errors"], r["errors"]
    assert len(r["toast"]) == 1 and r["toast"][0].startswith("Hands-on mode could not start: "), r["toast"]
    assert (r["state"]["on"], r["state"]["pressed"], r["state"]["panel"], r["state"]["poses"]) == (False, "false", False, None)
    assert r["state"]["projection"] == "orthographic"


@pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")
@pytest.mark.parametrize("shapes", [HandsOnLooksBackend], indirect=True)
def test_hands_on_mode_in_an_environment(shapes, tmp_path):
    """Hands-on mode in an environment: the environment's floor is the floor the parts lie on (no grid), and a
    part that is lifted casts the environment's shadow from where it is."""
    base, c = shapes
    pid = new_project(c, "Block, lever and pin in the studio")
    for name in ("block.step", "lever.step", "pin.step"):
        c.upload(pid, name, b"STEP")
    out = tmp_path / "shots"
    out.mkdir()
    r = run_browser(base, pid, out, "handson-looks")
    assert r["errors"] == [], r["errors"]
    assert os.path.getsize(str(out / "handson-looks.png")) > 2000

    # the studio as it is: its own floor under the model, with the shadows of the first light
    assert r["before"] == {"env": "studio", "on": False, "floor": None, "env_floor": True, "own_box": False,
                           "grid": False, "shadow": True, "cached": True, "gl": 0}
    # hands-on mode: its floor is the studio's, which stays where it is while the parts are moved over it
    assert r["entered"] == {"env": "studio", "on": True, "floor": 0, "env_floor": True, "own_box": True,
                            "grid": False, "shadow": True, "cached": False, "gl": 0}
    assert r["floor_z"] == 0
    # the pin is in the hand above the floor: the first light sees the parts where they are now
    assert r["lifted"]["bodies"]["Pin"]["at"][2] > 12 and r["lifted_view"] == r["entered"]
    assert r["pin_pose"] > 2 and r["shadow_moved"] is True
    # the picture is not the one before the pin was lifted, around where it stood and where it is held
    assert r["changed"] > 100, r["changed"]
    # and back: everything as before
    assert r["left"] == r["before"]
