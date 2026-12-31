"""The Model field of the web app's Settings dialog in a real browser: "Fetch models" must offer every
model of the endpoint, also when the field already holds a name that is not one of them (the preset's).
Needs node with Playwright and its Chromium; skipped otherwise. Screenshots go to $OPENFILLET_SCREENSHOTS
(default: the test's temporary folder)."""

import json
import os
import subprocess

import pytest

import test_web_settings
from test_web_cost_ui import node_env

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "browser", "model_picker.js")
MODELS = ["deepseek-r1:32b", "gemma3:27b", "llama3.3:70b", "mistral-small3.2:24b", "qwen2.5-coder:32b", "qwen3.5:9b",
          "qwen3.5:30b", "qwen3.8:9b"]

web = test_web_settings.web  # the web app with the settings service: an Ollama profile, a fake "Fetch models"


def test_fetched_models_are_all_offered(web, tmp_path):
    node, env = node_env()
    if node is None:
        pytest.skip("node with Playwright is not available")
    web.probe.list_models = lambda: list(MODELS)
    shots = os.environ.get("OPENFILLET_SCREENSHOTS") or str(tmp_path)
    os.makedirs(shots, exist_ok=True)
    proc = subprocess.run([node, SCRIPT, web.client.base, shots], env=env, capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["errors"] == [], out["errors"]

    preset = out["preset"]
    assert preset and preset not in MODELS and not out["toggleBefore"]  # the case: a model the machine does not have
    # every fetched model is listed, and the note says the field's model is not among them
    assert out["afterFetch"] == MODELS and out["expanded"] == "true"
    assert out["result"] == "8 models available; “%s” is not one of them. Pick one from the list." % preset
    assert "warn" in out["resultClass"]
    assert out["afterEscape"] == {"list": False, "dialog": True}
    assert out["afterToggle"] == MODELS
    assert out["picked"] == "llama3.3:70b"
    assert out["afterPick"] == {"list": False, "result": "", "side": "llama3.3:70b"}
    # typing narrows; the keyboard picks without saving the dialog
    assert out["typed"] == ["qwen2.5-coder:32b", "qwen3.5:9b", "qwen3.5:30b", "qwen3.8:9b"]
    assert out["active"] == "qwen3.5:9b"
    assert out["keyboard"] == {"value": "qwen3.5:9b", "list": False, "dialog": True}
    # any other name is still allowed
    assert "None of the 8 models here contains “my-own-model”." in out["noMatch"]
    assert out["custom"] == {"value": "my-own-model", "list": False}
    assert out["toggleAfterUrl"] is False
