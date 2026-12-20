"""Ctrl+K in a real browser finds the features of every merged tool group (web app with the real tool
registry and a stand-in FreeCAD). Skipped when node, Playwright or Chromium are missing."""

import json
import os
import subprocess
import threading

import pytest

from openfillet.config import Profile, Settings
from openfillet.web.features import FEATURES
from openfillet.web.server import make_server
from openfillet.web.service import FreeCADWorker, ProjectService
from openfillet.web.store import ProjectStore

from test_web import Client, FakeBackend, Scripted, new_project
from test_web_viewer import JS, NODE, have_playwright, node_env

# query -> the feature that must come first
QUERIES = {
    "variants": "Design variants",
    "sheet metal": "Sheet metal part (bent bracket, enclosure)",
    "flat pattern": "Flat pattern DXF with bend lines",
    "heat-set insert": "Heat-set inserts, nut traps and magnet pockets",
    "stress": "Stress analysis (FEA)",
    "natural frequency": "Stress analysis (FEA)",
    "slice": "Slice for printing",
    "thread": "Thread a shaft or bore",
    "gd&t": "GD&T and surface finish symbols",
    "engrave": "Engrave or emboss text",
    "washer": "Screws, nuts, bearings, gears and other standard parts",
    "explode": "Exploded view",
}


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    worker = FreeCADWorker()
    worker.start()
    settings = Settings(profiles=[Profile.from_preset("ollama")])
    settings.active_profile = settings.profiles[0].id
    service = ProjectService(ProjectStore(str(tmp_path / "projects")), FakeBackend(), worker,
                             settings_loader=lambda: settings, provider_factory=lambda profile: Scripted())
    httpd = make_server(service, "127.0.0.1", 0, max_upload=64 * 1024)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    yield base, Client(base)
    service.shutdown()
    httpd.shutdown()
    httpd.server_close()
    worker.stop()


@pytest.mark.skipif(not NODE or not have_playwright(), reason="node or Playwright for node is not installed")
def test_ctrl_k_finds_the_merged_features(server):
    base, c = server
    pid = new_project(c, "Search")
    proc = subprocess.run([NODE, os.path.join(JS, "search_browser.js"), base, pid] + list(QUERIES),
                          env=node_env(), capture_output=True, text=True, timeout=300)
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
    assert lines, proc.stdout[-2000:] + proc.stderr[-2000:]
    report = json.loads(lines[-1])
    if "skip" in report:
        pytest.skip(report["skip"])
    assert not report["errors"], report["errors"]
    titles = {f.title for f in FEATURES}
    for query, want in QUERIES.items():
        assert want in titles, want
        assert report["results"][query][:1] == [want], (query, report["results"][query])
