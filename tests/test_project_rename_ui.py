"""Renaming a project in the sidebar list (double-click its name, or F2) in a real browser: Chromium through
Playwright for Node, skipped where either is missing, against the web app with the fake CAD backend of
test_web.

Screenshots go to $OPENFILLET_SHOTS when set (to look at them), else to the test's temporary folder."""

import json
import os
import subprocess

import pytest

from test_history_ui import node_env
from test_web import new_project, web  # noqa: F401 - the fixture

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "project_rename.js")


def test_rename_projects_in_the_sidebar(web, tmp_path):  # noqa: F811
    node, env = node_env()
    if node is None:
        pytest.skip("needs Node.js with Playwright and its Chromium")
    c = web.client
    other, opened = new_project(c, "Beta"), new_project(c, "Alpha")

    shots = os.environ.get("OPENFILLET_SHOTS") or str(tmp_path)
    os.makedirs(shots, exist_ok=True)
    proc = subprocess.run([node, SCRIPT, c.base, opened, other, shots], env=env, capture_output=True, text=True,
                          timeout=180)
    lines = [line for line in proc.stdout.splitlines() if line.startswith("{")]
    assert lines, proc.stdout + proc.stderr
    seen = json.loads(lines[-1])
    assert proc.returncode == 0 and "failure" not in seen, seen
    assert seen["errors"] == []

    assert seen["fieldValue"] == "Alpha"
    assert seen["header"] == "Lamp housing" and seen["title"].startswith("Lamp housing")
    assert seen["otherHeader"] == "Turbine blade"
    assert seen["names"] == ["Lamp housing", "Turbine blade"]
    # the server has the names, each on its own project
    stored = {p["id"]: p["name"] for p in c.json("GET", "/api/projects")[1]["projects"]}
    assert stored == {opened: "Lamp housing", other: "Turbine blade"}
