"""Hands-on mode against a real FreeCAD (Assembly workbench, 1.0+): the document as bodies and joints for the
page's physics, the mode in a browser with FreeCAD behind the web app, and the document left as it was."""

import json
import math
import os
import shutil
import subprocess
import sys
import threading

import pytest

from test_assembly_freecad import feature, has_solver

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_web_viewer import have_playwright, node_env  # noqa: E402

NODE = shutil.which("node")


def cylinder_face(obj, radius):
    for i, face in enumerate(obj.Shape.Faces):
        if face.Surface.__class__.__name__ == "Cylinder" and abs(face.Surface.Radius - radius) < 1e-6:
            return "Face%d" % (i + 1)
    raise AssertionError("no cylinder of radius %s on %s" % (radius, obj.Name))


def build_press(App, doc, run):
    """A press: a grounded base (aluminium) with two ears, a lever (aluminium) on a pin through them that
    lifts up to 50 degrees, a button that slides 6 mm down into the base, and next to it a ball, a steel
    brick, and a cube that lies in the base's outline. Returns the names of the assembly's parts."""
    import Part

    V = App.Vector
    along_y = V(0, 1, 0)
    base = Part.makeBox(110, 60, 20)
    for y in (8, 44):
        base = base.fuse(Part.makeBox(12, 8, 30, V(14, y, 20)))
    base = base.cut(Part.makeCylinder(3, 60, V(20, 0, 40), along_y))
    base = base.cut(Part.makeCylinder(6, 12, V(82, 30, 8)))
    feature(doc, "Base", base.removeSplitter())
    lever = Part.makeBox(96, 22, 8, V(12, 19, 36))
    lever = lever.fuse(Part.makeCylinder(7, 30, V(104, 15, 40), along_y))
    feature(doc, "Lever", lever.cut(Part.makeCylinder(3, 60, V(20, 0, 40), along_y)).removeSplitter())
    feature(doc, "Button", Part.makeCylinder(6, 16, V(82, 30, 10)))
    doc.recompute()
    run("create_assembly", label="Press")
    b = run("add_part", source="Base")["added"]["name"]
    lv = run("add_part", source="Lever")["added"]["name"]
    k = run("add_part", source="Button")["added"]["name"]
    run("add_joint", type="grounded", a=b)
    holes = ["%s:%s" % (name, cylinder_face(doc.getObject(name), 3)) for name in (b, lv)]
    run("add_joint", type="revolute", a=holes[0], b=holes[1], label="Hinge", min_angle=-50, max_angle=0, offset=18)
    doc.recompute()
    box = doc.getObject(lv).Shape.BoundBox
    if abs((box.YMin + box.YMax) / 2 - 30) > 1:  # the hole's face looks the other way in this FreeCAD
        run("edit_joint", joint="Hinge", offset=-18)
        doc.recompute()
    bores = ["%s:%s" % (name, cylinder_face(doc.getObject(name), 6)) for name in (b, k)]
    run("add_joint", type="slider", a=bores[0], b=bores[1], label="Button travel", min_length=-6, max_length=0)
    feature(doc, "Ball", Part.makeSphere(10, V(150, 20, 10)))
    feature(doc, "Brick", Part.makeBox(30, 20, 15, V(-60, 0, 0)))
    feature(doc, "Cube", Part.makeBox(12, 12, 12, V(50, 4, 20)))
    doc.recompute()
    run("set_material", objects=["Brick"], material="steel")
    run("set_material", objects=[b, lv], material="aluminium")
    doc.recompute()
    return {"base": b, "lever": lv, "button": k}


def snapshot(App, doc):
    return [(o.Name, o.TypeId, App.Placement(o.Placement) if hasattr(o, "Placement") else None) for o in doc.Objects]


def same(before, after):
    return len(before) == len(after) and all(
        a[:2] == b[:2] and (a[2] is None or a[2].isSame(b[2], 1e-12)) for a, b in zip(before, after))


def test_the_document_as_bodies_and_joints(App, doc, ctx, run):
    from openfillet.scene.handson import hands_on
    from openfillet.scene.tessellate import get_scene

    if not has_solver(App):
        pytest.skip("this FreeCAD has no Assembly workbench")
    names = build_press(App, doc, run)
    lever_box = doc.getObject(names["lever"]).Shape.BoundBox
    assert (lever_box.YMin, lever_box.YMax) == pytest.approx((15, 45), abs=1e-6)  # between the ears
    before = snapshot(App, doc)
    undo = doc.UndoCount

    r = hands_on(ctx)
    json.dumps(r)
    bodies = {b["name"]: b for b in r["bodies"]}
    assert list(bodies) == [names["base"], names["lever"], names["button"], "Ball", "Brick"]
    base, lever, button, ball, brick = r["bodies"]
    # the grounded base is held; the cube lies within its outline and has no joint, so it goes with it
    assert base["held"] and not any(b["held"] for b in r["bodies"][1:])
    assert base["parts"] == [doc.getObject(names["base"]).Label, "Cube"] and "Cube" in base["objects"]
    # weights: aluminium, steel, and 1 g/cm3 for what has no material
    volume = doc.getObject(names["lever"]).Shape.Volume
    assert lever["mass"] == pytest.approx(volume * 2.7e-6, rel=0.02)
    assert lever["cog"] == pytest.approx(list(doc.getObject(names["lever"]).Shape.Solids[0].CenterOfMass), abs=1e-3)
    assert brick["mass"] == pytest.approx(30 * 20 * 15 * 7.85e-6, rel=0.02)
    assert ball["mass"] == pytest.approx(4 / 3 * math.pi * 1000 * 1e-6, rel=1e-3)
    assert button["mass"] == pytest.approx(math.pi * 36 * 16 * 1e-6, rel=1e-3)
    assert brick["inertia"][2][2] == pytest.approx(brick["mass"] * (30 ** 2 + 20 ** 2) / 12, rel=1e-3)
    # outlines: a ball is a ball, a turned part rolls on its round edges, a block has corners
    assert ball["shapes"] == [{"sphere": [[150.0, 20.0, 10.0], 10.0]}]
    assert sum(1 for s in button["shapes"] if "rim" in s) == 2 and sum(1 for s in button["shapes"] if "points" in s) == 1
    assert len(brick["shapes"]) == 1 and len(brick["shapes"][0]["points"]) == 8 and len(brick["shapes"][0]["planes"]) == 6
    assert r["floor"] == 0.0
    # the joints, with their limits, between the bodies
    hinge, travel = r["joints"]
    assert (hinge["label"], hinge["kind"], hinge["a"], hinge["b"]) == ("Hinge", "revolute", 0, 1)
    assert (hinge["point"][0], hinge["point"][2]) == pytest.approx((20, 40), abs=1e-6)
    assert abs(hinge["axis"][1]) == pytest.approx(1, abs=1e-6)
    assert (hinge["angle"], hinge["min_angle"], hinge["max_angle"]) == pytest.approx((0, -50, 0), abs=1e-6)
    assert (travel["label"], travel["kind"], travel["a"], travel["b"]) == ("Button travel", "slider", 0, 2)
    assert abs(travel["axis"][2]) == pytest.approx(1, abs=1e-6)
    assert (travel["min_length"], travel["max_length"]) == (-6.0, 0.0) and -6.0 <= travel["length"] <= 0.0
    notes = " ".join(r["notes"])
    assert "No material, so weighed at 1 g/cm³: " in notes and "Ball" in notes and "Brick" not in notes.split("Set a material")[0]
    assert "move with that part" in notes
    # every body is drawn: its objects are the 3D view's
    shown = {o.name for o in get_scene(ctx).objects}
    for body in r["bodies"]:
        assert body["objects"] and set(body["objects"]) <= shown, (body["name"], body["objects"], shown)
    # and nothing in the document changed
    assert same(before, snapshot(App, doc)) and doc.UndoCount == undo


def test_single_parts_without_an_assembly(App, doc, ctx):
    import Part

    from openfillet.scene.handson import hands_on

    feature(doc, "Plate", Part.makeBox(80, 50, 4, App.Vector(0, 0, 10)))
    feature(doc, "Peg", Part.makeCylinder(4, 30, App.Vector(120, 0, 0)))
    import Mesh

    scan = doc.addObject("Mesh::Feature", "Scan")  # a mesh (an STL, say) is shown, but there is nothing to weigh
    scan.Mesh = Mesh.createBox(10, 10, 10)
    doc.recompute()
    r = hands_on(ctx)
    assert [(b["name"], b["held"]) for b in r["bodies"]] == [("Plate", False), ("Peg", False)]
    assert r["bodies"][0]["mass"] == pytest.approx(80 * 50 * 4 * 1e-6) and r["joints"] == []
    assert r["floor"] == 0.0  # the peg stands on it; the plate will fall 10 mm
    assert any("Not a solid" in n and "Scan" in n for n in r["notes"]), r["notes"]


@pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")
def test_hands_on_mode_in_the_browser_with_freecad(App, tmp_path):
    from openfillet.config import Profile, Settings
    from openfillet.tools import build_registry
    from openfillet.web.server import make_server
    from openfillet.web.service import FreeCADBackend, FreeCADWorker, ProjectService
    from openfillet.web.store import ProjectStore

    from conftest import Runner

    worker = FreeCADWorker()
    worker.bind()
    settings = Settings(profiles=[Profile.from_preset("ollama")])
    settings.active_profile = settings.profiles[0].id
    service = ProjectService(ProjectStore(str(tmp_path / "projects")), FreeCADBackend(), worker,
                             settings_loader=lambda: settings)
    httpd = make_server(service, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        pid = service.create_project("Press")["id"]
        rt = service._rt(pid)

        def build():
            if not has_solver(App):
                return None
            return build_press(App, App.ActiveDocument, Runner(build_registry(), rt.ctx)), snapshot(App, App.ActiveDocument)

        built = service.in_project(rt, build)
        if built is None:
            pytest.skip("this FreeCAD has no Assembly workbench")
        names, before = built
        out = tmp_path / "shots"
        out.mkdir()
        proc = subprocess.Popen([NODE, os.path.join(ROOT, "tests", "js", "viewer_browser.js"),
                                 "http://127.0.0.1:%d" % httpd.server_address[1], pid, str(out), "handson-freecad"],
                                env=node_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            worker.run(until=lambda: proc.poll() is not None)  # FreeCAD answers the page from this thread
            stdout, stderr = proc.communicate(timeout=60)
        finally:
            if proc.poll() is None:
                proc.kill()
        after = service.in_project(rt, lambda: snapshot(App, App.ActiveDocument))
    finally:
        httpd.shutdown()
        httpd.server_close()
        for runtime in service._runtimes.values():
            if runtime.doc_name in App.listDocuments():
                App.closeDocument(runtime.doc_name)
    lines = [ln for ln in stdout.splitlines() if ln.startswith("{")]
    assert lines, stdout[-3000:] + stderr[-3000:]
    r = json.loads(lines[-1])
    if "skip" in r:
        pytest.skip(r["skip"])
    assert not r["errors"], r["errors"]

    entered = r["entered"]
    doc_label = {key: "%s_1" % key.capitalize() for key in names}  # the labels of the assembly's parts
    assert entered["on"] and entered["asleep"] and entered["floor"] == 0, entered
    assert {k: v["moves"] for k, v in entered["bodies"].items()} == {
        doc_label["base"]: False, doc_label["lever"]: True, doc_label["button"]: True, "Ball": True, "Brick": True}, entered
    assert "5 parts" in entered["status"] and "1 is held in place" in entered["status"]
    # at rest: the lever on its stop, the button down on its own, the ball and the brick where they lie
    assert entered["joints"]["Hinge"] == {"value": 0, "mode": "free", "stop": 1}
    assert entered["joints"]["Button travel"]["value"] == pytest.approx(-6, abs=0.05)
    assert entered["bodies"]["Ball"]["at"] == pytest.approx([150, 20, 10], abs=0.1)
    assert entered["bodies"]["Brick"]["at"] == pytest.approx([-45, 10, 7.5], abs=0.1)
    # pressed down, the lever does not give; lifted, it turns as far as its other stop
    pressed = r["pressed"]
    assert pressed["joints"]["Hinge"]["value"] == pytest.approx(0, abs=0.1) and pressed["newtons"] > 5, pressed
    assert pressed["status"].startswith("In your hand: %s" % doc_label["lever"]) or "does not give" in pressed["status"], pressed
    lifted = r["lifted"]
    assert lifted["joints"]["Hinge"] == {"value": pytest.approx(-50, abs=0.3), "mode": "free", "stop": -1}, lifted
    assert lifted["bodies"][doc_label["lever"]]["at"][2] > 60 and not lifted["bodies"][doc_label["base"]]["moves"], lifted
    released = r["released"]
    assert released["asleep"] and released["joints"]["Hinge"]["value"] == pytest.approx(0, abs=0.1), released
    assert (r["left"]["on"], r["left"]["poses"], r["left"]["floor"]) == (False, None, None)
    # the model is as it was
    assert same(before, after)
