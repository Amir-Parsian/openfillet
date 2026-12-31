"""The panel's projects, ribbon, Properties and search, with FreeCAD headless and Qt offscreen.

The real panel (gui/panel.py) is built without FreeCAD's GUI: the selection comes from the test, and
documents are FreeCAD's own. ``tests/freecad/gui_smoke.py`` runs the same in the FreeCAD GUI.
"""

import json
import os
import socket
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from openfillet.gui.qt import QtWidgets
except ImportError:  # pragma: no cover - a FreeCAD without PySide
    pytest.skip("needs PySide", allow_module_level=True)


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class Selection:
    """Stands in for FreeCAD's selection (Gui.Selection needs the GUI)."""

    def __init__(self, App):
        self.App = App
        self.items = []

    def __call__(self):
        return list(self.items)

    def lookup(self, name):
        doc = self.App.ActiveDocument
        return doc.getObject(name) if doc is not None else None


class FakeAgent:
    """What ProjectSession uses of an Agent: messages, reset/restore, the context builder."""

    def __init__(self, ctx):
        from openfillet.agent.compaction import Checkpoint

        self.ctx = ctx
        self.messages = []
        self.checkpoint = Checkpoint()
        self.context_builder = lambda: "<freecad_context>\nDocument: x\n</freecad_context>"

    def reset(self):
        from openfillet.agent.compaction import Checkpoint

        self.messages, self.checkpoint = [], Checkpoint()

    def restore(self, messages, checkpoint=None):
        self.messages = list(messages)


@pytest.fixture
def panel(qapp, App, tmp_path, monkeypatch):
    from openfillet.gui import properties_view, ribbon

    monkeypatch.setenv("OPENFILLET_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("OPENFILLET_DATA", str(tmp_path / "projects"))
    sel = Selection(App)
    for module in (ribbon, properties_view):
        monkeypatch.setattr(module, "freecad_selection", sel)
        monkeypatch.setattr(module, "_active_object", sel.lookup)
    from openfillet.gui.panel import CopilotPanel

    p = CopilotPanel()
    p.resize(460, 900)
    p.workspace.timer.stop()  # the test calls poll() itself
    p.selection = sel
    yield p
    p.workspace.shutdown()
    for name in list(App.listDocuments()):
        App.closeDocument(name)
    p.deleteLater()


def make_box(App, name="Part"):
    doc = App.newDocument(name)
    App.setActiveDocument(doc.Name)
    box = doc.addObject("Part::Box", "Box")
    box.Length, box.Width, box.Height = 40, 30, 20
    box.Label = "Block"
    doc.recompute()
    return doc


def test_panel_has_the_workspace(panel):
    ws = panel.workspace
    lay = panel.layout()
    assert [lay.indexOf(w) for w in (ws.project_bar, ws.ribbon, ws.properties, panel.view)] == [1, 2, 3, 4]
    actions = [a.text() for a in panel.menu_btn.menu().actions()]
    assert "Open a project..." in actions and "Save project" in actions and any(a.startswith("Search") for a in actions)
    assert "Export project..." in actions and "Import a project..." in actions
    assert not [e for e in panel.entries if e["kind"] == "error"]


def test_ribbon_runs_commands_in_one_undo_step(panel, App):
    from openfillet.tools.registry import ToolError

    doc = make_box(App)
    ws = panel.workspace
    panel.selection.items = [{"object": "Box", "label": "Block", "elements": ["Edge1", "Edge3"]}]
    ws.ribbon.refresh()
    assert ws.ribbon.buttons["fillet"].isEnabled() and "hole" not in ws.ribbon.buttons
    with pytest.raises(ToolError, match="^Enter a positive number for radius.$"):
        ws.ribbon.run_form("fillet", {"radius": -1})
    undo = len(doc.UndoNames)
    message = ws.ribbon.run_form("fillet", {"radius": 2})
    assert message.startswith("Fillet added: ") and len(doc.UndoNames) == undo + 1
    assert doc.UndoNames[0] == "Copilot: fillet"
    assert ws.projects.commands == ['fillet(object=Box, edges=["Edge1", "Edge3"], radius=2) -> created Fillet']
    # the copilot hears of it once, in its next turn's context
    agent = FakeAgent(ws.ribbon.tool_context())
    ws.agent_created(agent)
    assert "Changes the user made with the toolbar since your last turn: fillet(" in agent.context_builder()
    assert "toolbar" not in agent.context_builder()
    # a failing command changes nothing
    panel.selection.items = [{"object": "Box", "label": "Block", "elements": ["Edge1"]}]
    ws.ribbon.refresh()
    with pytest.raises(ToolError):
        ws.ribbon.run_form("fillet", {"radius": 50})
    assert len(doc.UndoNames) == undo + 1


def test_ribbon_shows_an_assembly_exploded_on_a_board_and_assembled(panel, App):
    """Explode, Board and Assemble: offered for the document's assembly with nothing selected, one click
    and one undo step each, and the one that is shown is drawn pressed."""
    import Part

    from openfillet.tools import build_registry
    from openfillet.tools.assembly_api import is_container
    from openfillet.tools.fc import FreeCADContext

    doc = App.newDocument("Fixture")
    App.setActiveDocument(doc.Name)
    for name, shape in (("Plate", Part.makeBox(40, 30, 10)), ("Pin", Part.makeCylinder(3, 20))):
        doc.addObject("Part::Feature", name).Shape = shape
    doc.recompute()
    from conftest import Runner

    run = Runner(build_registry(), FreeCADContext(gui=False))
    run("create_assembly", label="Fixture")
    run("add_part", source="Plate")
    pin = run("add_part", source="Pin", position=[10, 15, 10])["added"]["name"]
    asm = [o for o in doc.Objects if is_container(o)][0]
    ws = panel.workspace
    rib = ws.ribbon

    def state():
        return {k: (rib.buttons[k].isEnabled(), rib.buttons[k].isChecked()) for k in ("explode", "board", "assemble")}

    rib.refresh()  # nothing selected: only the assembly's commands
    assert list(rib.buttons) == ["explode", "board", "assemble"]
    assert state() == {"explode": (True, False), "board": (True, False), "assemble": (False, False)}
    assert "Fixture" in rib.buttons["board"].toolTip() and "It is shown assembled" in rib.buttons["assemble"].toolTip()

    rib.activate_id("board")
    assert panel.status.text() == "2 parts laid out on a board. Assemble puts them back."
    assert doc.UndoNames[0] == "Copilot: explode_assembly"
    board = [o for o in doc.Objects if getattr(o, "ExplodedLayout", "") == "board"][0]
    assert board.Visibility and not asm.Visibility and doc.getObject("BoardPlate").Visibility
    assert ws.projects.commands[-1].startswith("explode_assembly(assembly=%s, layout=board" % asm.Name)
    rib.refresh()
    assert state() == {"explode": (True, False), "board": (True, True), "assemble": (True, False)}

    rib.activate_id("explode")
    assert panel.status.text() == "Exploded view shown. Assemble puts the parts back."
    rib.refresh()
    assert state() == {"explode": (True, True), "board": (True, False), "assemble": (True, False)}
    assert not board.Visibility and not doc.getObject("BoardPlate").Visibility

    # with a part of it selected the commands stay, among the part's own
    panel.selection.items = [{"object": pin, "label": "Pin", "elements": []}]
    rib.refresh()
    assert {"explode", "board", "assemble", "material", "delete"} <= set(rib.buttons)
    rib.activate_id("assemble")
    assert panel.status.text() == "Shown assembled again."
    assert asm.Visibility and not [o for o in doc.Objects if getattr(o, "ExplodedFrom", "") or getattr(o, "BoardFor", "")]
    rib.refresh()
    assert state()["assemble"] == (False, False)
    # one undo step each: the last one brings the exploded view back
    assert rib.tool_context().undo_turn() >= 1
    back = {getattr(o, "ExplodedLayout", "") or "exploded": o.Visibility for o in doc.Objects
            if getattr(o, "ExplodedFrom", "")}
    assert back == {"exploded": True, "board": False} and not asm.Visibility
    assert rib.tool_context().redo_turn() >= 1 and asm.Visibility  # (FreeCAD 1.0 could not redo this)
    assert not [o for o in doc.Objects if getattr(o, "ExplodedFrom", "") or getattr(o, "BoardFor", "")]

    # two assemblies and nothing selected: nothing says which one, so the commands are not offered
    run("create_assembly", label="Second")
    panel.selection.items = []
    rib.refresh()
    assert list(rib.buttons) == []


def test_dialogs(panel, App):
    doc = make_box(App)
    ws = panel.workspace
    panel.selection.items = [{"object": "Box", "label": "Block", "elements": ["Face6"], "points": {"Face6": [5, 5, 20]}}]
    ws.ribbon.refresh()
    ws.ribbon.activate_id("hole")
    dlg = ws.ribbon.dialog
    assert dlg is not None and dlg.values()["position"] == [5.0, 5.0, 20.0]
    rows = {f.name: dlg.rows[f.name][-1] for f in dlg.form.fields}
    assert rows["fit"].isVisibleTo(dlg) and not rows["diameter"].isVisibleTo(dlg)
    kind = rows["kind"]
    kind.setCurrentIndex(kind.findData("plain"))
    assert rows["diameter"].isVisibleTo(dlg) and not rows["fit"].isVisibleTo(dlg)
    dlg.apply()
    assert ws.ribbon.dialog is None and any("Hole" in o.Label for o in doc.Objects), dlg.error.text()
    # a new selection closes the hole's dialog (it is about the face picked)
    ws.ribbon.activate_id("shell")
    assert ws.ribbon.dialog is not None
    panel.selection.items = [{"object": "Box", "label": "Block", "elements": ["Edge1"]}]
    ws.ribbon.refresh()
    assert ws.ribbon.dialog is None  # shell does not suit edges


def test_properties_follow_the_selection(panel, App):
    make_box(App)
    view = panel.workspace.properties
    view.header.setChecked(True)
    panel.selection.items = [{"object": "Box", "label": "Block", "elements": ["Face6"]}]
    view.refresh()
    tops = [view.tree.topLevelItem(i).text(0) for i in range(view.tree.topLevelItemCount())]
    assert tops[:3] == ["Block", "Face 6", "Geometry"] and view.header.text() == "Properties: Block · Face6"
    face = view.tree.topLevelItem(1)
    assert {face.child(i).text(0): face.child(i).text(1) for i in range(face.childCount())}["Area"] == "1200 mm²"
    view.header.setChecked(False)
    assert view.header.text() == "Properties" and not view.tree.isVisibleTo(view)


def test_search(panel, App):
    from openfillet.gui.search import SearchDialog, search_items

    make_box(App)
    ws = panel.workspace
    panel.selection.items = [{"object": "Box", "label": "Block", "elements": ["Edge1"]}]
    ws.ribbon.refresh()
    dlg = SearchDialog(lambda: search_items(ws), panel)
    dlg.input.setText("chamfre")
    ids = [r["id"] for r in dlg.rows if r is not None]
    assert ids[:2] == ["ribbon:chamfer", "feature:chamfer"] and ids[-1] == "ask"
    dlg.input.setText("block")
    assert [r["id"] for r in dlg.rows if r is not None][0].startswith("object:")
    dlg.input.setText("make it blue")
    dlg.move_by(1)
    dlg.list.setCurrentRow(next(i for i, r in enumerate(dlg.rows) if r is not None and r["id"] == "ask"))
    dlg.choose()
    assert panel.input.toPlainText() == "make it blue"


def test_projects(panel, App, tmp_path):
    from openfillet.agent.session import messages_from_json
    from openfillet.llm.types import Message
    from openfillet.web import project_lock

    ws = panel.workspace
    session = ws.projects
    doc = make_box(App, "Draft")
    other = App.newDocument("Other")
    App.setActiveDocument(doc.Name)
    agent = FakeAgent(None)
    panel.agent = agent
    ws.agent_created(agent)
    agent.messages = [Message.user("make a block"), Message.assistant("Done.")]
    panel._add_entry("user", text="make a block")
    project = session.create_from_active("Bracket", "test")
    model = session.store.model_path(project.id)
    assert doc.FileName == model and doc.Label == "Bracket" and session.key == project.id
    assert project_lock.read(session.project_dir(project.id))["app"] == "freecad"
    assert len(messages_from_json(session.store.load_conversation(project.id))) == 2
    assert "OpenFillet project: Bracket." in agent.context_builder()
    # another document: the other conversation (empty: the chat went with the project)
    App.setActiveDocument(other.Name)
    session.poll()
    assert session.key == "" and agent.messages == [] and panel.entries == []
    panel._add_entry("user", text="unrelated")
    App.setActiveDocument(doc.Name)
    session.poll()
    assert session.key == project.id and len(agent.messages) == 2 and panel.entries[0]["text"] == "make a block"
    # a turn ends: the project is saved
    agent.messages.append(Message.user("and a hole"))
    session._busy = True
    session.poll()
    assert len(messages_from_json(session.store.load_conversation(project.id))) == 3
    # the document closes: its conversation stays on disk, the project is free again
    App.closeDocument(doc.Name)
    session.poll()
    assert not session.bound and session.key == "" and project_lock.read(session.project_dir(project.id)) is None
    assert panel.entries[0]["text"] == "unrelated"
    # open it from the projects list: its model and its conversation
    doc = session.open_project(project.id)
    assert doc.getObject("Box") is not None and session.key == project.id
    assert [e.get("text") for e in panel.entries if e["kind"] == "user"] == ["make a block", "and a hole"]
    assert len(agent.messages) == 3
    App.closeDocument(doc.Name)
    session.poll()
    # opened with File > Open: still the project's
    doc = App.openDocument(model)
    App.setActiveDocument(doc.Name)
    session.poll()
    assert session.bound == {doc.Name: project.id} and session.key == project.id
    App.closeDocument(doc.Name)
    session.poll()


def test_project_open_in_the_desktop_app(panel, App):
    from openfillet.web import project_lock

    session = panel.workspace.projects
    p = session.store.create("Shared")
    folder = session.project_dir(p.id)
    with open(project_lock.lock_path(folder), "w") as fh:
        json.dump({"pid": os.getppid(), "host": socket.gethostname(), "app": "desktop", "since": time.time()}, fh)
    asked = []
    assert session.open_project(p.id, confirm=lambda m: asked.append(m) or False) is None
    assert "the OpenFillet desktop app" in asked[0] and not session.bound
    assert project_lock.read(folder)["app"] == "desktop"
    # File > Open of its model: warned in the chat, not bound (nothing is saved into it)
    doc = App.newDocument("Shared")
    doc.saveAs(session.store.model_path(p.id))
    session.poll()
    assert not session.bound and "also open in the OpenFillet desktop app" in panel.entries[-1]["text"]
    App.closeDocument(doc.Name)
    # the user insists
    doc = session.open_project(p.id, confirm=lambda m: True)
    assert doc is not None and project_lock.read(folder)["pid"] == os.getpid()


def test_export_and_import_a_project(panel, App, tmp_path, monkeypatch):
    import zipfile

    from openfillet.agent.session import messages_from_json
    from openfillet.gui import projects as gui_projects
    from openfillet.llm.types import Message

    ws = panel.workspace
    session, bar = ws.projects, ws.project_bar
    doc = make_box(App, "Draft")
    agent = FakeAgent(None)
    panel.agent = agent
    ws.agent_created(agent)
    project = session.create_from_active("Bracket", "test")
    # changed since the last save: the export saves the model and the conversation first
    doc.getObject("Box").Length = 55
    doc.recompute()
    agent.messages = [Message.user("make it longer"), Message.assistant("Done.")]
    out = str(tmp_path / "out" / "Bracket.ofproj")
    os.makedirs(os.path.dirname(out))
    monkeypatch.setattr(gui_projects.QtWidgets.QFileDialog, "getSaveFileName", lambda *a, **k: (out[:-7], ""))
    assert bar.export_project() == out  # the extension is added
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        assert "model.FCStd" in names and "conversation.json" in names and ".lock.json" not in names
        assert len(messages_from_json(z.read("conversation.json").decode())) == 2
    assert "Exported Bracket" in panel.status.text()

    # import it as a new project and open it: the longer box and the conversation
    answers = []

    def exec_dialog(box):
        answers.append(box.text())
        box.button(gui_projects.QtWidgets.QMessageBox.Open).click()

    monkeypatch.setattr(gui_projects, "exec_dialog", exec_dialog)
    monkeypatch.setattr(gui_projects.QtWidgets.QFileDialog, "getOpenFileName", lambda *a, **k: (out, ""))
    pid = bar.import_project()
    assert pid and pid != project.id and "Imported Bracket (2)" in answers[0]
    assert session.key == pid and session.current.name == "Bracket (2)"
    copy = session.document_of(pid)
    assert copy is not None and copy.Name != doc.Name and copy.getObject("Box").Length.Value == 55
    assert [e.get("text") for e in panel.entries if e["kind"] == "user"] == ["make it longer"]

    # refused files are reported, nothing is added
    bad = tmp_path / "bad.ofproj"
    bad.write_text("not a zip")
    warned = []
    monkeypatch.setattr(gui_projects.QtWidgets.QMessageBox, "warning", lambda *a: warned.append(a[2]))
    assert bar.import_project(str(bad)) is None
    assert "not an OpenFillet project archive" in warned[0]
    assert len(session.list_projects()) == 2

    # a project with a version history: asked whether to include it
    history = os.path.join(session.project_dir(project.id), "history")
    os.makedirs(history)
    with open(os.path.join(history, "versions.json"), "w") as fh:
        fh.write("{}")
    App.setActiveDocument(doc.Name)
    session.poll()
    asked = []

    def without(box):
        asked.append(box.text())
        next(b for b in box.buttons() if b.text() == "Without history").click()

    monkeypatch.setattr(gui_projects, "exec_dialog", without)
    assert bar.export_project(project.id) == out
    assert "Include the version history of Bracket" in asked[0]
    with zipfile.ZipFile(out) as z:
        assert not [n for n in z.namelist() if n.startswith("history/")]
