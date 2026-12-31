"""Search in the panel (Ctrl+K): commands, the ribbon's commands for the selection, what the copilot can
do, projects, and the objects in the document.

The same catalogue as the web app's search: the copilot's capabilities come from
:mod:`openfillet.web.features`, and matching and ranking from :mod:`openfillet.web.search` (the
port of ``static/search.js``), so the same words find the same things, typos and initials included.
Picking a capability writes a starter request into the message box; nothing is sent until you press
Enter there.
"""

from __future__ import annotations

import html
from typing import Any, Callable, Dict, List, Optional

from ..web.search import rank
from .qt import QtCore, QtGui, QtWidgets
from .ribbon import load_params, save_params

RECENT_MAX = 6


def marked(text: str, ranges: Optional[List[List[int]]], mark: str) -> str:
    """``text`` as HTML with the matched ranges (code point indexes) highlighted."""
    out = []
    at = 0
    for a, b in ranges or []:
        if a > at:
            out.append(html.escape(text[at:a]))
        out.append('<span style="background-color:%s;">%s</span>' % (mark, html.escape(text[a:b])))
        at = b
    out.append(html.escape(text[at:]))
    return "".join(out)


def search_items(ws: Any) -> List[Dict[str, Any]]:
    """What can be found, for the workspace ``ws`` (see workspace.py). Each item has a ``run(query)``."""
    panel = ws.panel
    items: List[Dict[str, Any]] = []
    busy = bool(panel.busy)
    projects = ws.projects

    def cmd(cid: str, title: str, run: Callable[..., Any], **more: Any) -> None:
        items.append(dict({"id": "cmd:" + cid, "group": "Commands", "title": title, "run": lambda q: run()}, **more))

    # -- commands ------------------------------------------------------------------------------
    cmd("message", "Write to the copilot", lambda: panel.input.setFocus(), detail="Go to the message box",
        keywords=["chat", "ask", "message", "prompt", "type", "input"])
    cmd("new-chat", "New conversation", panel.new_chat, detail="Start the chat over; the model stays",
        keywords=["reset", "clear", "chat", "start over", "fresh"], disabled="The copilot is working" if busy else "")
    cmd("undo", "Undo the copilot's last turn", panel.undo_turn, detail="Every change from its last reply, in one step",
        keywords=["undo", "revert", "back", "rollback"], disabled="The copilot is working" if busy else "")
    cmd("stop", "Stop the copilot", panel.stop, detail="Cancel its reply", keywords=["cancel", "halt", "abort"],
        disabled="" if busy else "The copilot is not working")
    cmd("compact", "Compact the conversation", panel.compact_conversation,
        detail="Summarize older turns for the model; the conversation here stays complete",
        keywords=["summarize", "context", "tokens", "shorten", "long"], disabled="The copilot is working" if busy else "")
    cmd("attach-view", "Attach the 3D view to the next message" if not panel.attach_view.isChecked()
        else "Stop attaching the 3D view", lambda: panel.attach_view.setChecked(not panel.attach_view.isChecked()),
        detail="A screenshot goes with your message (models that read images)",
        keywords=["screenshot", "image", "picture", "vision", "view"])
    cmd("properties", "Hide the properties" if ws.properties.expanded else "Show the properties",
        lambda: ws.properties.header.setChecked(not ws.properties.expanded),
        detail="Of the selected object, face or edge", keywords=["panel", "inspect", "details", "toggle"])
    cmd("open-project", "Open a project...", ws.project_bar.open_dialog,
        detail="A project of the desktop app: its model with its conversation",
        keywords=["project", "open", "switch", "desktop"], disabled="The copilot is working" if busy else "")
    doc = projects.App.ActiveDocument
    cmd("new-project", "New project from this document...", ws.project_bar.new_project,
        detail="Save the document as a project of the desktop app, with this conversation",
        keywords=["create", "project", "save as", "desktop"],
        disabled="The copilot is working" if busy else "Open a document first" if doc is None
        else "This document is already a project" if doc.Name in projects.bound else "")
    cmd("save-project", "Save the project", ws.project_bar.save, detail="Its model and conversation",
        keywords=["save", "project", "store"], disabled="" if projects.key else "The document is not a project")
    cmd("export-project", "Export the project...", lambda: ws.project_bar.export_project(),
        detail="The whole project in one .ofproj file: model, files, conversations and versions",
        keywords=["export", "backup", "archive", "share", "move", "ofproj", "zip", "project"],
        disabled="The copilot is working" if busy else "" if projects.key else "The document is not a project")
    cmd("import-project", "Import a project...", lambda: ws.project_bar.import_project(),
        detail="Add a project exported from OpenFillet (.ofproj) as a new project",
        keywords=["import", "open", "restore", "backup", "archive", "load", "ofproj", "project"])
    cmd("settings", "Settings", panel.open_settings, detail="Models, API keys and how the copilot behaves",
        keywords=["preferences", "options", "configure", "model", "api key", "provider"])
    cmd("mcp", "MCP server...", panel.open_mcp, detail="Let MCP clients model in this FreeCAD window",
        keywords=["claude desktop", "claude code", "cursor", "server", "connect"])
    cmd("export-md", "Export the transcript (Markdown)...", lambda: panel.export("md"),
        keywords=["save", "markdown", "transcript", "export", "md"])
    cmd("save-json", "Save the conversation (JSON)...", lambda: panel.export("json"),
        keywords=["save", "json", "conversation", "export"])
    cmd("load-json", "Load a conversation (JSON)...", panel.load_conversation,
        keywords=["open", "json", "conversation", "import", "load"])

    # -- the ribbon's commands for the selection -----------------------------------------------
    ribbon = ws.ribbon
    for group in ribbon.groups:
        for c in group.commands:
            if c.kind == "menu":
                continue
            items.append({"id": "ribbon:" + c.id, "group": "For the selection", "title": c.label, "detail": c.title,
                          "keywords": ["selection", "selected", group.name.lower()], "hint": group.name,
                          "disabled": c.why or ribbon.busy_reason() or "",
                          "run": lambda q, c=c: ribbon.activate(c, ribbon.buttons.get(c.id))})

    # -- what the copilot can do: picking one writes a starter request ------------------------
    for f in ws.features():
        items.append({
            "id": "feature:" + f["id"], "group": "Ask the copilot to…", "title": f["title"], "detail": f["summary"],
            "keywords": list(f["keywords"]) + [f["category"]], "hint": f["category"] if f["enabled"] else "Off in Settings",
            "run": (lambda q, p=f["prompt"]: ribbon.ask(p)) if f["enabled"] else (lambda q: panel.open_settings()),
        })

    # -- projects ------------------------------------------------------------------------------
    try:
        listed = projects.list_projects()
    except Exception:
        listed = []
    for p in listed:
        items.append({"id": "project:" + p.id, "group": "Projects", "title": p.name, "detail": p.description,
                      "keywords": ["project", "open", "switch"], "hint": projects.status(p.id),
                      "disabled": "The copilot is working" if busy else "",
                      "run": lambda q, pid=p.id: ws.project_bar.open(pid)})

    # -- the document's objects: only when searching -------------------------------------------
    if doc is not None:
        for o in doc.Objects:
            label = o.Label
            items.append({"id": "object:%s:%s" % (doc.Name, o.Name), "group": "Objects in the document",
                          "title": label, "detail": o.TypeId + (" · %s" % o.Name if label != o.Name else ""),
                          "keywords": [o.Name], "searchOnly": True,
                          "run": lambda q, n=o.Name, d=doc.Name: select_object(d, n)})

    # -- anything else: ask in words -----------------------------------------------------------
    items.append({"id": "ask", "group": "", "always": True, "title": lambda q: "Ask the copilot: “%s”" % q.strip(),
                  "detail": "Puts it in the message box; nothing is sent yet",
                  "run": lambda q: ribbon.ask(q.strip())})
    return items


def select_object(doc_name: str, name: str) -> None:
    """Select an object in FreeCAD and show it in the 3D view."""
    import FreeCADGui  # type: ignore

    FreeCADGui.Selection.clearSelection()
    FreeCADGui.Selection.addSelection(doc_name, name)
    try:
        FreeCADGui.SendMsgToActiveView("ViewSelection")
    except Exception:
        pass


class _Input(QtWidgets.QLineEdit):
    """Arrow keys and Enter move in and choose from the list while typing."""

    moved = QtCore.Signal(int)
    chosen = QtCore.Signal()

    def keyPressEvent(self, event):  # noqa: N802 - Qt override
        key = event.key()
        if key == QtCore.Qt.Key_Down:
            self.moved.emit(1)
        elif key == QtCore.Qt.Key_Up:
            self.moved.emit(-1)
        elif key == QtCore.Qt.Key_PageDown:
            self.moved.emit(8)
        elif key == QtCore.Qt.Key_PageUp:
            self.moved.emit(-8)
        elif key in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            self.chosen.emit()
        else:
            super().keyPressEvent(event)


class SearchDialog(QtWidgets.QDialog):
    """The search box and its results, grouped, with the matched letters highlighted."""

    def __init__(self, items: Callable[[], List[Dict[str, Any]]], parent=None, query: str = "") -> None:
        super().__init__(parent)
        self.items = items
        self.setWindowTitle("OpenFillet - search")
        self.setObjectName("OpenFilletSearch")
        self.resize(520, 440)
        lay = QtWidgets.QVBoxLayout(self)
        self.input = _Input()
        self.input.setPlaceholderText("Search commands, what the copilot can do, projects and objects")
        self.input.setClearButtonEnabled(True)
        self.input.textChanged.connect(self.render)
        self.input.moved.connect(self.move_by)
        self.input.chosen.connect(self.choose)
        lay.addWidget(self.input)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("search_results")
        self.list.setUniformItemSizes(False)
        self.list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.list.itemActivated.connect(lambda item: self.choose())
        self.list.itemClicked.connect(lambda item: self.choose())
        lay.addWidget(self.list, 1)
        self.status = QtWidgets.QLabel("")
        lay.addWidget(self.status)
        self.rows: List[Optional[Dict[str, Any]]] = []  # per list row: the item, or None for a group label
        self.input.setText(query)
        self.render()

    def recent(self) -> List[str]:
        ids = load_params("SearchRecent", [])
        return [x for x in ids if isinstance(x, str)] if isinstance(ids, list) else []

    def render(self, *_: Any) -> None:
        query = self.input.text()
        pal = self.palette()
        mark = pal.color(QtGui.QPalette.Highlight)
        mark.setAlpha(90)
        mark_css = "rgba(%d,%d,%d,0.35)" % (mark.red(), mark.green(), mark.blue())
        muted = pal.color(QtGui.QPalette.PlaceholderText).name() if hasattr(QtGui.QPalette, "PlaceholderText") \
            else "#888"
        groups = rank(self.items(), query, self.recent())
        self.list.clear()
        self.rows = []
        count = 0
        for g in groups:
            if not g["items"]:
                continue
            if g["group"]:
                label = QtWidgets.QListWidgetItem(g["group"])
                font = label.font()
                font.setBold(True)
                font.setPointSizeF(font.pointSizeF() * 0.9)
                label.setFont(font)
                label.setFlags(QtCore.Qt.NoItemFlags)
                self.list.addItem(label)
                self.rows.append(None)
            for entry in g["items"]:
                item, m = entry["item"], entry["match"]
                title = item["title"](query) if callable(item["title"]) else item["title"]
                detail = item.get("detail") or ""
                text = marked(title, m and m["title"], mark_css)
                if detail:
                    text += '<br><span style="color:%s; font-size:small;">%s</span>' % (
                        muted, marked(detail, m and m["detail"], mark_css))
                hint = item.get("disabled") or item.get("hint") or ""
                row = QtWidgets.QListWidgetItem()
                widget = QtWidgets.QWidget()
                h = QtWidgets.QHBoxLayout(widget)
                h.setContentsMargins(6, 3, 6, 3)
                label = QtWidgets.QLabel(text)
                label.setTextFormat(QtCore.Qt.RichText)
                label.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
                h.addWidget(label, 1)
                if hint:
                    side = QtWidgets.QLabel('<span style="color:%s;">%s</span>' % (muted, html.escape(hint)))
                    side.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
                    h.addWidget(side)
                widget.setEnabled(not item.get("disabled"))
                row.setSizeHint(QtCore.QSize(10, widget.sizeHint().height()))
                row.setToolTip(item.get("disabled") or detail)
                self.list.addItem(row)
                self.list.setItemWidget(row, widget)
                self.rows.append(item)
                if not item.get("always"):
                    count += 1
        if not count and query.strip() and not any(self.rows):
            self.list.addItem(QtWidgets.QListWidgetItem('Nothing found for "%s".' % query.strip()))
            self.rows.append(None)
        self.status.setText(("%s result%s" % (count or "No", "" if count == 1 else "s")) if query.strip() else "")
        first = next((i for i, it in enumerate(self.rows) if it is not None and not it.get("disabled")), None)
        if first is None:
            first = next((i for i, it in enumerate(self.rows) if it is not None), None)
        if first is not None:
            self.list.setCurrentRow(first)

    def move_by(self, step: int) -> None:
        rows = [i for i, it in enumerate(self.rows) if it is not None]
        if not rows:
            return
        current = self.list.currentRow()
        if current not in rows:
            target = rows[0]
        else:
            k = rows.index(current) + step
            target = rows[k % len(rows)] if abs(step) == 1 else rows[max(0, min(len(rows) - 1, k))]
        self.list.setCurrentRow(target)
        self.list.scrollToItem(self.list.item(target))

    def choose(self) -> None:
        row = self.list.currentRow()
        item = self.rows[row] if 0 <= row < len(self.rows) else None
        if item is None or item.get("disabled"):
            return
        query = self.input.text()
        if not item.get("always"):
            ids = [item["id"]] + [x for x in self.recent() if x != item["id"]]
            save_params("SearchRecent", ids[:RECENT_MAX])
        self.accept()
        item["run"](query)
