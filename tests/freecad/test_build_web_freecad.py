"""Building by hand in the web app, in a browser with a real FreeCAD behind it: shapes, joining, moving
with the handles, an assembly and its mates (tests/js/build_browser.js acts, this asserts).

OPENFILLET_SHOTS=<folder> keeps the screenshots; OPENFILLET_SCHEME=dark and OPENFILLET_SCALE=2 change them.
"""

import json
import os
import shutil
import subprocess
import sys
import threading

import pytest

from openfillet.config import Profile, Settings
from openfillet.web.server import make_server
from openfillet.web.service import FreeCADBackend, FreeCADWorker, ProjectService
from openfillet.web.store import ProjectStore

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_web_viewer import have_playwright, node_env  # noqa: E402

pytestmark = pytest.mark.skipif(not have_playwright(), reason="Playwright for node is not installed")


def _run(App, tmp_path, scenario, prepare=None):
    """What the browser script saw in ``scenario``; ``prepare(service, pid)`` may put something in the model first."""
    from openfillet.tools import assembly_api

    worker = FreeCADWorker()
    worker.bind()
    settings = Settings(profiles=[Profile.from_preset("ollama")])
    settings.active_profile = settings.profiles[0].id
    service = ProjectService(ProjectStore(str(tmp_path / "projects")), FreeCADBackend(), worker,
                             settings_loader=lambda: settings)
    httpd = make_server(service, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    pid = service.create_project("By hand")["id"]
    if prepare:
        prepare(service, pid)
    out = os.environ.get("OPENFILLET_SHOTS") or str(tmp_path)
    proc = subprocess.Popen([shutil.which("node"), os.path.join(ROOT, "tests", "js", "build_browser.js"),
                             "http://127.0.0.1:%d" % httpd.server_address[1], pid, out,
                             os.environ.get("OPENFILLET_SCHEME", "light"), os.environ.get("OPENFILLET_SCALE", "1"), scenario],
                            env=node_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        worker.run(until=lambda: proc.poll() is not None)  # FreeCAD answers the page from this thread
        stdout, stderr = proc.communicate(timeout=60)
        rt = service._rt(pid)
        doc = App.getDocument(rt.doc_name)
        if not assembly_api.solver_available(doc):
            pytest.skip("this FreeCAD has no Assembly workbench")
    finally:
        if proc.poll() is None:
            proc.kill()
        httpd.shutdown()
        httpd.server_close()
        for rt in service._runtimes.values():
            if rt.doc_name in App.listDocuments():
                App.closeDocument(rt.doc_name)
    lines = [ln for ln in stdout.splitlines() if ln.startswith("{")]
    assert lines, stdout[-3000:] + stderr[-3000:]
    r = json.loads(lines[-1])
    print(json.dumps(r, indent=1, ensure_ascii=False))
    if "skip" in r:
        pytest.skip(r["skip"])
    assert not r["errors"], "\n".join(r["errors"])
    return r


def test_build_by_hand_in_the_browser(tmp_path, App):
    r = _run(App, tmp_path, "build")
    # shapes: previewed without a version, then one version each; "2 in" is a length
    assert r["versionsPreviewed"] == r["versions0"] and r["versionsBox"] == r["versions0"] + 1
    assert r["boxPreview"]["box"]["max"] == pytest.approx([50.8, 40, 10], abs=1e-3)
    assert r["box"]["max"] == pytest.approx([50.8, 40, 10], abs=1e-3)
    assert r["kept"] == ["6", "25", "face"]  # picking a face keeps what was typed
    assert r["cylinderTop"][2] == pytest.approx(35)
    assert "smaller than the outer" in r["tubeSays"]
    assert sorted(r["joinPreview"]["hidden"]) == ["Box", "Cylinder"] and len(r["afterJoin"]) == 1

    # moved with an arrow (a whole step), a ring and numbers, as one version
    step = float(r["dragged"])
    assert step > 0 and step == int(step)
    assert r["ringHot"] == ["turn", 2] and abs(abs(float(r["ringTurn"])) - 90) <= 5
    assert r["moveVersions"] == 1
    assert r["pinBox"][0::3] == pytest.approx([90 + step - 15, 90 + step + 15], abs=0.05)
    assert r["pinBox"][2::3] == pytest.approx([15 + 25.4 - 8, 15 + 25.4 + 8], abs=0.05)

    # the mate: said what is missing, previewed, flipped, limited; then the part says what holds it
    plate, pin = r["parts"]
    assert "each of two parts" in r["mateSays"] and "other part" in r["mateSaysOne"]
    assert r["matePreview"]["posed"] == [pin] and not r["matePreview"]["hidden"]
    assert r["flippedTo"] in ("aligned", "opposed") and "mm" in r["limitsSay"] and r["mateVersions"] == 1
    assert "is held by" in r["blocked"] and "Hands-on" in r["blocked"]
    assert r["editing"] == {"type": "cylindrical", "max": "40"}
    assert "other part" in r["repickSays"] and "other part" not in r["repickDone"]
    assert r["repicked"] == [True, True, "revolute", 5]
    assert r["jointGroups"][0] == "Joint" and "Part" not in r["jointGroups"]
    assert r["left"] == [plate, pin]  # deleting the joint leaves the parts and their assembly

    assert r["patternPreview"]["objects"] and r["patternVersions"] == 1 and r["undone"] == r["beforePattern"]
    assert r["fromPalette"] == "Sphere"


def test_the_other_shapes_and_joints_in_the_browser(tmp_path, App):
    def body(service, pid):
        rt = service._rt(pid)
        service.in_project(rt, lambda: App.ActiveDocument.addObject("PartDesign::Body", "Body"))
        service.run_command(pid, "create_primitive", {"kind": "box", "body": "Body", "length": 40, "width": 40, "height": 10})

    r = _run(App, tmp_path, "more", body)
    assert r["bodyPreview"]["hidden"] == ["Body"] and r["bodyFaces"] == [["Body", 8]]  # a blind round hole
    cut, common = r["booleans"]["cut"], r["booleans"]["common"]
    assert cut["versions"] == common["versions"] == 1
    assert cut["box"] == pytest.approx([60, 0, 0, 90, 30, 20], abs=1e-3)
    assert common["box"] == pytest.approx([63, 3, 8, 87, 27, 20], abs=0.3)
    assert r["undone"] == ["Body", "Box001", "Sphere"]  # (the Body holds a Box)
    assert r["mirror"]["max"] == pytest.approx([120, 30, 20], abs=1e-3)
    assert r["circular"]["min"][1] == pytest.approx(-46, abs=0.1) and r["circular"]["max"][0] == pytest.approx(46, abs=0.1)
    plate, tube = r["assembly"]
    for mate in r["mates"].values():
        assert not mate["error"] and mate["posed"] == [tube], r["mates"]
    assert [(j["type"], j["offset"]) for j in r["distance"]] == [("distance", 60)]
    assert r["suppressed"][0]["suppressed"] and r["escaped"] == 0
    assert r["grounded"] == [plate, tube] and r["patterned"] == 4 and r["added"] == 5
