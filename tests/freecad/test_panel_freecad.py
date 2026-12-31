"""The FreeCAD panel's transcript shows screenshots (Qt without a display, in a subprocess)."""

import os
import subprocess
import sys
import textwrap

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SCRIPT = textwrap.dedent('''
    def main():
        # In a function, with its own imports: the panel imports FreeCAD where it can, and FreeCAD 26's
        # start-up then deletes the modules bound in __main__ (panel, QtWidgets, json, ...).
        import base64, json, sys
        sys.path.insert(0, %r)
        from openfillet.gui.qt import QtCore, QtGui, QtWidgets
        app = QtWidgets.QApplication([])
        from openfillet.gui import panel
        from openfillet.agent.session import messages_to_json
        from openfillet.llm.types import ImageBlock, Message, TextBlock, ToolCall, ToolResult

        img = QtGui.QImage(640, 400, QtGui.QImage.Format_RGB32)
        img.fill(QtGui.QColor("#3366cc"))
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.WriteOnly)
        img.save(buf, "PNG")
        png = base64.b64encode(bytes(buf.data())).decode()

        loaded = []
        original = panel.Transcript.loadResource
        def spy(self, rtype, url):
            result = original(self, rtype, url)
            loaded.append(isinstance(result, QtGui.QImage) and not result.isNull())
            return result
        panel.Transcript.loadResource = spy

        msgs = [Message("user", [TextBlock("look")]),
                Message("assistant", [ToolCall("a", "capture_view", {"view": "iso"})]),
                Message("user", [ToolResult("a", "capture_view", [TextBlock("{}"), ImageBlock(png)])]),
                Message("assistant", [TextBlock("3. three\\n4. four")])]
        path = sys.argv[1]
        with open(path, "w") as fh:
            fh.write(messages_to_json(msgs))

        class FakeAgent:
            messages = []
            def restore(self, messages, checkpoint=None):
                self.messages = messages

        p = panel.CopilotPanel()
        p.agent = FakeAgent()
        p._ensure_agent = lambda: True
        panel.QtWidgets.QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (path, ""))
        p.load_conversation()
        p._render()
        p.resize(420, 700)
        p.show()
        app.processEvents()
        tool = next(e for e in p.entries if e["kind"] == "tool")
        shown = []
        panel.exec_dialog = lambda d: shown.append(d.windowTitle()) or 0
        p._on_anchor(QtCore.QUrl("enlarge:" + tool["image"]))
        print(json.dumps({"loaded": loaded, "kinds": [e["kind"] for e in p.entries], "enlarged": shown,
                          "markdown": p.view.document().toMarkdown()}))


    main()
''' % ROOT)


def test_panel_shows_screenshots(tmp_path):
    try:
        from openfillet.gui import qt  # noqa: F401
    except ImportError:
        pytest.skip("no Qt binding")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run([sys.executable, "-c", SCRIPT, str(tmp_path / "conversation.json")], env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-3000:]
    import json

    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["loaded"] and all(out["loaded"])  # the image was found (was "img://0.0.0.0" before)
    assert out["kinds"] == ["user", "tool", "assistant", "info"]
    assert out["enlarged"] == ["OpenFillet screenshot"]
    assert "3.  three" in out["markdown"]
