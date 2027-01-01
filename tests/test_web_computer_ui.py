"""Settings > This computer in a real browser: the AI apps list, adding OpenFillet to one, and Uninstall,
through the desktop app's control address (openfillet/desktop/computer.py, web/static/computer.js).
Needs node with Playwright and its Chromium; skipped otherwise. Screenshots go to $OPENFILLET_SCREENSHOTS
(default: the test's temporary folder)."""

import json
import os
import subprocess

import pytest

import test_web_settings
from test_web_cost_ui import node_env

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "browser", "computer_tab.js")


def test_this_computer_tab(tmp_path, monkeypatch):
    node, env = node_env()
    if node is None:
        pytest.skip("node with Playwright is not available")
    from openfillet import installation
    from openfillet.desktop.computer import ComputerActions
    from openfillet.desktop.engine import EngineControl

    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    monkeypatch.setattr(os.path, "expanduser", lambda p: p.replace("~", str(home), 1) if p.startswith("~") else p)
    real = installation.detect  # the copy under test counts as a source folder: nothing real is removed
    monkeypatch.setattr(installation, "detect", lambda record=None, package_root=None, environ=None:
                        real(record or {}, os.path.dirname(HERE), environ or {}))
    web = test_web_settings.start(tmp_path, monkeypatch, desktop=True)
    projects = tmp_path / "projects"
    (projects / "bracket").mkdir(parents=True)
    quits = []
    control = EngineControl("k")
    actions = ComputerActions(web.path, str(projects), lambda: quits.append(1))
    control.query_handlers.update(actions.handlers())
    web.app.control = {"url": control.url, "key": "k"}
    web.app.csp = web.app.csp.replace("connect-src 'self'", "connect-src 'self' " + control.url)
    shots = os.environ.get("OPENFILLET_SCREENSHOTS") or str(tmp_path)
    os.makedirs(shots, exist_ok=True)
    try:
        proc = subprocess.run([node, SCRIPT, web.client.base, shots], env=env, capture_output=True, text=True,
                              timeout=180)
    finally:
        control.close()
        web.httpd.shutdown()
        web.httpd.server_close()
        web.worker.stop()
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["errors"] == [], out["errors"]
    assert "installed with a source folder" in out["about"]
    assert any(c.startswith("Cursor") for c in out["clients"])
    assert out["root"].endswith("OpenFillet") and "(1 project in" in out["projects"]
    assert out["freecadShown"] is False
    assert "Added OpenFillet to Cursor" in out["added"] and "added" in out["afterAdd"]
    assert json.loads((home / ".cursor" / "mcp.json").read_text())["mcpServers"]["openfillet"]["args"][-3] == "mcp"
    assert "cannot be undone" in out["confirm"] and out["overlay"] == "Uninstalling OpenFillet…"
    assert quits == [1] and actions.requested == {"remove_data": True, "remove_freecad": False}
