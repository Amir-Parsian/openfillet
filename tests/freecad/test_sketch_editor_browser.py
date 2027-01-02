"""The sketch editor in a real browser (Chromium via Playwright for Node), with the app served by
``openfillet serve`` on a real FreeCAD: drawing, sizes, constraints, conflicts, dragging, undo, a sketch on a
face, Finish with Extrude and Pocket, Cancel, and opening a sketch from the design tree.

Skipped when node or its playwright package is missing. Screenshots go to $OPENFILLET_SHOTS (or the
test's temporary folder)."""

import os
import subprocess
import sys
import time

from test_web_edit_browser import HERE, ROOT, TOKEN, _call, pytestmark  # noqa: F401  (skips without playwright)


def test_draw_sketches_in_the_page(tmp_path):
    env = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""), OPENFILLET_TOKEN=TOKEN)
    server = subprocess.Popen(
        [sys.executable, "-m", "openfillet", "--config", str(tmp_path / "config.json"), "serve", "--port", "0",
         "--data", str(tmp_path / "data")],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        login, lines, deadline = None, [], time.time() + 120
        while time.time() < deadline:
            line = server.stdout.readline()
            lines.append(line)
            if line.startswith("Open http"):
                login = line.split()[1]  # http://localhost:PORT/login?token=...
            if login or not line:
                break
        assert login, "".join(lines)
        base = login.split("/login?")[0]
        pid = _call(base, "POST", "/api/projects", {"name": "Plate"})["id"]
        out = os.environ.get("OPENFILLET_SHOTS") or str(tmp_path / "shots")
        os.makedirs(out, exist_ok=True)
        run = subprocess.run(["node", os.path.join(HERE, "browser_sketch.js")], cwd=HERE, capture_output=True, text=True,
                             timeout=300, env=dict(os.environ, URL=base + "/", LOGIN=login, PID=pid, OUT=out))
        print(run.stdout, run.stderr)
        assert run.returncode == 0 and run.stdout.rstrip().endswith("done"), run.stdout + run.stderr

        # what the page left in the model: the edited plate, with the hole cut from its face
        rows = _call(base, "GET", "/api/projects/%s/properties?object=Body" % pid)
        text = str(rows)
        assert "44 × 20 × 10 mm" in text, text
    finally:
        server.terminate()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:  # pragma: no cover
            server.kill()
