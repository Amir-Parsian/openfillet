"""A whole review in a real browser (Chromium through Playwright for Node, skipped where either is missing):
commented in the app, sent as a file, answered in that file without a server or a network, and merged.

Screenshots go to $OPENFILLET_SHOTS when set (to look at them), else to the test's temporary folder."""

import json
import os
import subprocess

import pytest

from openfillet.llm.types import ToolCall

from review_model import snapshot_file
from test_history_ui import node_env
from test_web import new_project, web  # noqa: F401 - the fixture

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "review_ui.js")


def test_a_review_goes_out_and_comes_back(web, tmp_path):  # noqa: F811
    node, env = node_env()
    if node is None:
        pytest.skip("needs Node.js with Playwright and its Chromium")
    web.backend.snapshot = snapshot_file
    c = web.client
    pid = new_project(c)
    for name in ("pin:50:5", "plate:0:30"):
        web.provider.script = [[ToolCall("t", "add_object", {"name": name})], "Done."]
        c.chat(pid, "add " + name)
    shots = os.environ.get("OPENFILLET_SHOTS") or str(tmp_path)
    os.makedirs(shots, exist_ok=True)
    proc = subprocess.run([node, SCRIPT, c.base, pid, shots, "plate"], env=env, capture_output=True, text=True, timeout=180)
    lines = [line for line in proc.stdout.splitlines() if line.startswith("{")]
    assert lines, proc.stdout + proc.stderr
    seen = json.loads(lines[-1])
    assert proc.returncode == 0 and "failure" not in seen, seen
    assert seen["errors"] == [] and seen["requests"] == []  # the file asked nobody for anything
    assert seen["injected"] == 0  # markup in a comment is text

    assert seen["pinnedTo"] == "Plate · Face6" and seen["pins"] == [{"n": "1", "hidden": False}]
    assert seen["changes"][0] == "AddedPlateShow"
    assert "Sender: Ada" in seen["holds"] and "Message: Please look at the plate." in seen["holds"]
    assert any(line.startswith("Ada, Is this thick enough?") for line in seen["holds"])
    assert seen["packageName"] == "Bracket v3 review.html"
    assert seen["replyHolds"] == ["Grace, reply: Yes, but round the corner.", "Grace, Which material is this?",
                                  "Grace, approves: Fine for a first print"]
    assert seen["toast"] == "Added 3 entries from Grace."
    for said in ("Yes, but round the corner.", "I made it thicker.", "Which material is this?"):
        assert said in seen["threads"]
    assert seen["resolved"][0].startswith("Resolved by Ada")
    assert seen["approval"] == ["✓ v3 approved by Grace"] and "✓ Approved by Grace" in seen["badges"]
    assert seen["received"] == ["Bracketfrom Ada, v3"]
