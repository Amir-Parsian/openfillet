"""Projects in FreeCAD: the desktop app's projects, opened as FreeCAD documents with their conversation.

A project (see :mod:`openfillet.web.store`) is a folder with ``model.FCStd``, ``conversation.json``
and its files. The panel lists the desktop app's projects (the same folder:
:func:`openfillet.config.data_dir` with ``standalone=True``, or ``$OPENFILLET_DATA``), opens a
project's model as a FreeCAD document, and shows that project's conversation while its document is
the active one. Other documents share one conversation, as before. After every copilot turn and
ribbon command the project's document and conversation are saved, as the desktop app does, so the
project opens in either program where the other left it.

While FreeCAD has a project open it holds the project's lock (:mod:`openfillet.web.project_lock`):
the desktop app refuses to open it meanwhile, and FreeCAD warns before opening a project the
desktop app has open.
"""

from __future__ import annotations

import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..config import data_dir
from ..web import project_lock
from ..web.store import NotFound, Project, ProjectStore, StoreError
from .qt import QtCore, QtGui, QtWidgets, exec_dialog

MAX_COMMAND_NOTES = 20


def projects_folder() -> str:
    """The desktop app's projects folder."""
    return data_dir(standalone=True)


def entries_from_conversation(text: Optional[str]) -> List[Dict[str, Any]]:
    """A saved conversation as the panel's transcript entries."""
    if not text:
        return []
    from ..agent.session import messages_from_json
    from ..web.service import transcript_entries

    try:
        entries = transcript_entries(messages_from_json(text))
    except (ValueError, KeyError, TypeError):
        return [{"kind": "error", "text": "The saved conversation could not be read."}]
    for e in entries:
        if e["kind"] == "tool":
            e["expanded"] = False
    return entries


class Conversation:
    """A conversation the panel is not showing: the agent's messages and the transcript."""

    __slots__ = ("json", "entries", "images", "auto_approve")

    def __init__(self, json_text: Optional[str] = None, entries: Optional[List[Dict[str, Any]]] = None,
                 images: Optional[Dict[str, Any]] = None, auto_approve: bool = False) -> None:
        self.json = json_text
        self.entries = entries or []
        self.images = images or {}
        self.auto_approve = auto_approve


class ProjectSession(QtCore.QObject):
    """Which FreeCAD documents are projects, and which conversation the panel shows.

    ``poll()`` runs a few times a second (see :class:`openfillet.gui.workspace.Workspace`): it notices
    the active document changing, project documents closing and turns ending."""

    changed = QtCore.Signal()  # the project shown, or the list of open projects, changed

    def __init__(self, panel: Any, folder: Optional[str] = None, app: Any = None) -> None:
        super().__init__(panel)
        self.panel = panel
        self.folder = folder or projects_folder()
        self._store: Optional[ProjectStore] = None
        self._app = app
        self.bound: Dict[str, str] = {}  # FreeCAD document name -> project id
        self.key = ""  # the conversation shown: a project id, or "" for documents outside projects
        self.kept: Dict[str, Conversation] = {}  # conversations not shown
        self.pending: Optional[str] = None  # the shown conversation, for an agent not created yet
        self.commands: List[str] = []  # ribbon changes since the copilot's last turn
        self.warned: set = set()  # project documents opened elsewhere that we warned about
        self._busy = False

    # ------------------------------------------------------------------
    # plumbing
    # ------------------------------------------------------------------
    @property
    def App(self) -> Any:  # noqa: N802 - FreeCAD's name
        if self._app is None:
            import FreeCAD  # type: ignore

            self._app = FreeCAD
        return self._app

    @property
    def store(self) -> ProjectStore:
        if self._store is None:
            self._store = ProjectStore(self.folder)
        return self._store

    def list_projects(self) -> List[Project]:
        if not os.path.isdir(self.folder):
            return []
        return self.store.list()

    def project_dir(self, pid: str) -> str:
        return self.store.project_dir(pid)

    @property
    def current(self) -> Optional[Project]:
        """The project whose conversation is shown."""
        if not self.key:
            return None
        try:
            return self.store.get(self.key)
        except (StoreError, OSError, ValueError):
            return None

    def document_of(self, pid: str) -> Any:
        for name, p in self.bound.items():
            if p == pid and name in self.App.listDocuments():
                return self.App.getDocument(name)
        return None

    def status(self, pid: str) -> str:
        """"open here", "open in the desktop app", "" for the projects dialog."""
        if self.document_of(pid) is not None:
            return "open here"
        try:
            lock = project_lock.holder(self.project_dir(pid))
        except NotFound:
            return ""
        if lock is not None:
            return "open in %s" % ("the desktop app" if lock.get("app") == "desktop" else
                                   "the web server" if lock.get("app") == "web" else "another FreeCAD")
        return ""

    # ------------------------------------------------------------------
    # the agent
    # ------------------------------------------------------------------
    def agent_created(self, agent: Any) -> None:
        """The panel made its agent: continue the shown conversation in it, and tell the copilot about
        the project and the ribbon's changes in every turn's context."""
        if self.pending:
            self._load_into(agent, self.pending)
        self.pending = None
        base = agent.context_builder
        if base is not None and not getattr(base, "openfillet_projects", False):
            def build() -> str:
                return self.add_context(base())

            build.openfillet_projects = True  # type: ignore[attr-defined]
            agent.context_builder = build

    def _load_into(self, agent: Any, text: str) -> None:
        from ..agent.session import load_agent

        agent.reset()
        try:
            load_agent(agent, text)
        except (ValueError, KeyError, TypeError):
            pass  # unreadable history: start afresh

    def add_context(self, text: str) -> str:
        """The copilot's <freecad_context> plus the project and the ribbon's changes (told once)."""
        from ..web.service import COMMANDS_PREFIX

        lines = []
        p = self.current
        if p is not None:
            lines.append("OpenFillet project: %s. The active document is its model; it is saved with this "
                         "conversation after every turn. The project's files folder (exports the user should "
                         "find in the desktop app go here): %s" % (p.name, self.store.files_dir(p.id)))
        if self.commands:
            lines.append(COMMANDS_PREFIX + "; ".join(self.commands))
            self.commands = []
        if not lines:
            return text
        extra = "\n".join(lines)
        if "</freecad_context>" in text:
            return text.replace("</freecad_context>", extra + "\n</freecad_context>")
        return text + "\n" + extra

    def command_done(self, note: Optional[str]) -> None:
        """A ribbon command changed the model: the copilot hears of it, a project is saved."""
        if note:
            self.commands.append(note)
            del self.commands[:-MAX_COMMAND_NOTES]
        self.save_current(conversation=False)

    # ------------------------------------------------------------------
    # switching conversations
    # ------------------------------------------------------------------
    def _snapshot(self) -> Conversation:
        from ..agent.session import agent_to_json

        panel = self.panel
        agent = panel.agent
        if agent is not None:
            text = agent_to_json(agent, meta={"project": self.key}) if agent.messages else None
        else:
            text = self.pending
        return Conversation(text, list(panel.entries), dict(panel.view.images), panel.session_auto_approve)

    def _show(self, conv: Conversation) -> None:
        panel = self.panel
        if panel.agent is not None:
            if conv.json:
                self._load_into(panel.agent, conv.json)
            else:
                panel.agent.reset()
            self.pending = None
        else:
            self.pending = conv.json
        panel.entries = list(conv.entries)
        panel.view.images.clear()
        panel.view.images.update(conv.images)
        panel.session_auto_approve = conv.auto_approve
        panel.status.setText("")
        panel._render()

    def _load(self, key: str) -> Conversation:
        if key in self.kept:
            return self.kept.pop(key)
        if not key:
            return Conversation()
        try:
            text = self.store.load_conversation(key)
            name = self.store.get(key).name
        except (StoreError, OSError, ValueError):
            return Conversation(entries=[{"kind": "error", "text": "The project's conversation could not be read."}])
        entries = entries_from_conversation(text)
        entries.append({"kind": "info", "text": "Project %s%s" % (name, ": its conversation so far." if entries else
                                                                    ". Its conversation starts here.")})
        return Conversation(text, entries)

    def switch(self, key: str) -> None:
        """Show the conversation of project ``key`` ("" for documents outside projects)."""
        if key == self.key:
            return
        old = self._snapshot()
        if self.key:
            self._persist(self.key, old.json)
        if not self.key or self.key in self.bound.values():
            self.kept[self.key] = old  # (a project whose document closed is read from disk next time)
        self.key = key
        self._show(self._load(key))
        self.commands = []
        self.changed.emit()

    def _persist(self, pid: str, text: Optional[str]) -> None:
        try:
            self.store.save_conversation(pid, text)
        except (StoreError, OSError) as exc:
            self._info("Could not save the project's conversation: %s" % exc, "error")

    def save_current(self, conversation: bool = True) -> bool:
        """Save the shown project's document (and conversation). False if no project is shown."""
        pid = self.key
        if not pid:
            return False
        doc = self.document_of(pid)
        try:
            if doc is not None:
                doc.save()
            if conversation:
                self._persist(pid, self._snapshot().json)
            self.store.update(pid, lambda p: None)  # bumps 'updated'
        except Exception as exc:  # e.g. a read-only folder
            self._info("Could not save the project: %s" % exc, "error")
            return False
        return True

    def _info(self, text: str, kind: str = "info") -> None:
        self.panel._add_entry(kind, text=text)

    # ------------------------------------------------------------------
    # documents
    # ------------------------------------------------------------------
    def poll(self) -> None:
        """Follow FreeCAD: closed project documents, the active document, the end of a turn."""
        busy = bool(self.panel.busy)
        if self._busy and not busy:
            self.save_current()  # the turn ended: save like the desktop app
        self._busy = busy
        try:
            open_docs = set(self.App.listDocuments())
        except Exception:  # FreeCAD is closing
            return
        for name, pid in list(self.bound.items()):
            if name not in open_docs:
                self._closed(name, pid)
        self.warned &= open_docs
        self._bind_opened(open_docs)
        if busy:
            return  # the conversation changes between turns only
        doc = self.App.ActiveDocument
        key = self.bound.get(doc.Name, "") if doc is not None else ""
        self.switch(key)

    def _closed(self, name: str, pid: str) -> None:
        del self.bound[name]
        if pid == self.key:
            self._persist(pid, self._snapshot().json)
        else:
            conv = self.kept.pop(pid, None)
            if conv is not None:
                self._persist(pid, conv.json)
        try:
            project_lock.release(self.project_dir(pid))
        except NotFound:
            pass
        self.changed.emit()

    def _bind_opened(self, open_docs: Any) -> None:
        """A project's model opened another way (File > Open, recent files) is bound to its project."""
        root = os.path.normcase(os.path.abspath(self.folder))
        for name in open_docs:
            if name in self.bound or name in self.warned:
                continue
            try:
                path = self.App.getDocument(name).FileName
            except Exception:
                continue
            pid = self._project_of(path, root)
            if pid is None:
                continue
            if self.document_of(pid) is not None:
                continue
            try:
                project_lock.acquire(self.project_dir(pid), "freecad")
            except project_lock.ProjectLocked as exc:
                self.warned.add(name)
                self._info("%s is a project's model, but %s. Changes made here and there would overwrite each "
                           "other: close it in one of them. Its conversation is not shown here."
                           % (self._name(pid), str(exc).replace("This project is open in ", "it is also open in ")
                              .replace(" Close it there first.", "")), "error")
                continue
            self.bound[name] = pid
            self.changed.emit()

    def _project_of(self, path: str, root: str) -> Optional[str]:
        if not path:
            return None
        from ..web.store import MODEL_FILE

        folder, base = os.path.split(os.path.abspath(path))
        if base != MODEL_FILE or os.path.normcase(os.path.dirname(folder)) != root:
            return None
        pid = os.path.basename(folder)
        try:
            self.store.get(pid)
        except (StoreError, OSError, ValueError):
            return None
        return pid

    def _name(self, pid: str) -> str:
        try:
            return self.store.get(pid).name
        except (StoreError, OSError, ValueError):
            return pid

    def _activate(self, doc: Any) -> None:
        """Make ``doc`` the active document, in FreeCAD and in its window."""
        self.App.setActiveDocument(doc.Name)
        try:
            import FreeCADGui  # type: ignore

            area = FreeCADGui.getMainWindow().findChild(QtWidgets.QMdiArea)
            gdoc = FreeCADGui.getDocument(doc.Name)
            for sub in area.subWindowList() if area is not None and gdoc is not None else []:
                title = sub.windowTitle()
                if title == doc.Label or title.startswith(doc.Label + " : "):
                    area.setActiveSubWindow(sub)
                    break
        except Exception:  # pragma: no cover - cosmetic
            pass

    def open_project(self, pid: str, confirm: Optional[Callable[[str], bool]] = None) -> Any:
        """Open the project's model as a FreeCAD document (or go to it) and show its conversation.

        ``confirm(message)`` is asked when another program has the project open (False: do not open).
        Returns the document, or None."""
        if self.panel.busy:
            raise StoreError("Wait until the copilot has finished.")
        project = self.store.get(pid)
        doc = self.document_of(pid)
        if doc is None:
            folder = self.project_dir(pid)
            try:
                project_lock.acquire(folder, "freecad")
            except project_lock.ProjectLocked as exc:
                message = ("%s is open in %s.\n\nIf both programs change it, the one that saves last overwrites "
                           "the other's work. Close it there first, or open it here anyway (for example when "
                           "the desktop app stopped without closing it)." % (project.name, project_lock.describe(exc.holder)))
                if confirm is None or not confirm(message):
                    return None
                project_lock.acquire(folder, "freecad", force=True)
            try:
                doc = self._open_model(self.store.model_path(pid), project.name)
            except Exception:
                project_lock.release(folder)
                raise
            self.bound[doc.Name] = pid
            self.warned.discard(doc.Name)
        self._activate(doc)
        self.switch(pid)
        self.changed.emit()
        return doc

    def _open_model(self, path: str, label: str) -> Any:
        from ..tools.fc import FreeCADContext

        target = os.path.normcase(os.path.abspath(path))
        for name in self.App.listDocuments():
            d = self.App.getDocument(name)
            if d.FileName and os.path.normcase(os.path.abspath(d.FileName)) == target:
                return d
        if os.path.isfile(path):
            doc = self.App.openDocument(path)
        else:  # a project with no model yet
            doc = self.App.newDocument("Project")
            doc.saveAs(path)
        FreeCADContext.ensure_undo(doc)
        if doc.Label != label:
            doc.Label = label
        return doc

    def create_from_active(self, name: str, description: str = "") -> Project:
        """A new project from the active document: the document is saved into it (like Save As; the
        file it came from stays as it was) and the conversation shown goes with it."""
        if self.panel.busy:
            raise StoreError("Wait until the copilot has finished.")
        doc = self.App.ActiveDocument
        if doc is None:
            raise StoreError("Open or create a FreeCAD document first.")
        if doc.Name in self.bound:
            raise StoreError("This document is already the model of project %s." % self._name(self.bound[doc.Name]))
        project = self.store.create(name, description)
        folder = self.project_dir(project.id)
        project_lock.acquire(folder, "freecad")
        try:
            doc.saveAs(self.store.model_path(project.id))
            if doc.Label != project.name:
                doc.Label = project.name
                doc.save()
        except Exception:
            project_lock.release(folder)
            self.store.delete(project.id)
            raise
        conv = self._snapshot()
        self.bound[doc.Name] = project.id
        # the conversation shown is the project's from now on; documents outside projects start afresh
        self._persist(project.id, conv.json)
        self.kept[""] = Conversation()
        self.key = project.id
        self.panel._add_entry("info", text="Project %s created from %s; this conversation is saved with it."
                              % (project.name, os.path.basename(doc.FileName)))
        self.changed.emit()
        return project

    # ------------------------------------------------------------------
    # a whole project in one file (.ofproj, see web/archive.py)
    # ------------------------------------------------------------------
    def history_size(self, pid: str) -> int:
        """Bytes of the project's version history (what an export without it leaves out)."""
        from ..web.archive import HISTORY_DIR

        total = 0
        for folder, _dirs, names in os.walk(os.path.join(self.project_dir(pid), HISTORY_DIR)):
            for n in names:
                try:
                    total += os.path.getsize(os.path.join(folder, n))
                except OSError:
                    pass
        return total

    def export_project(self, pid: str, path: str, include_history: bool = True) -> Dict[str, Any]:
        """Write the project to the ``.ofproj`` file ``path``. A project open here is saved first, so the
        file holds its model and conversation as they are now. Returns export_project's summary, with
        ``elsewhere``: the program that has the project open instead, if any (the file then holds what
        that program last saved)."""
        from ..web import archive

        if self.panel.busy:
            raise StoreError("Wait until the copilot has finished.")
        self.store.get(pid)
        doc = self.document_of(pid)
        if pid == self.key:
            if not self.save_current():
                raise StoreError("The project could not be saved, so it was not exported.")
        elif doc is not None:
            doc.save()
            conv = self.kept.get(pid)
            if conv is not None:
                self._persist(pid, conv.json)
        result = archive.export_project(self.store, pid, path, include_history=include_history)
        holder = project_lock.holder(self.project_dir(pid)) if doc is None else None
        result["elsewhere"] = project_lock.describe(holder) if holder is not None else ""
        return result

    def import_project(self, path: str, name: str = "") -> Tuple[Project, List[str]]:
        """Add the ``.ofproj`` file ``path`` as a new project (it is not opened). Returns (the project,
        notes for the user)."""
        from ..web import archive

        project, notes = archive.import_project(self.store, path, name)
        settings = getattr(self.panel, "settings", None)
        if project.profile and settings is not None and settings.get_profile(project.profile) is None:
            project = self.store.update(project.id, lambda p: setattr(p, "profile", ""))
            notes.append("The model profile the project used is not set up here, so it uses your default model.")
        self.changed.emit()
        return project, notes

    def close_all(self) -> None:
        """FreeCAD is closing: save the conversations and give the projects back."""
        for name, pid in list(self.bound.items()):
            self._closed(name, pid)


# ----------------------------------------------------------------------
# dialogs
# ----------------------------------------------------------------------

def _ago(t: float) -> str:
    if not t:
        return ""
    s = time.time() - t
    if s < 60:
        return "just now"
    if s < 3600:
        return "%d min ago" % (s // 60)
    if s < 86400:
        return "%d h ago" % (s // 3600)
    return time.strftime("%Y-%m-%d", time.localtime(t))


class ProjectsDialog(QtWidgets.QDialog):
    """The desktop app's projects: open one, or make one from the active document."""

    def __init__(self, session: ProjectSession, parent=None) -> None:
        super().__init__(parent)
        self.session = session
        self.chosen: Optional[str] = None
        self.create = False
        self.action = ""  # "import" or "export" (of ``chosen``) when one of those buttons closed it
        self.setWindowTitle("OpenFillet - projects")
        self.resize(560, 420)
        lay = QtWidgets.QVBoxLayout(self)
        intro = QtWidgets.QLabel("Projects of the OpenFillet desktop app. A project is a model with its "
                                 "conversation and files; open one to continue it here.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self.filter = QtWidgets.QLineEdit()
        self.filter.setPlaceholderText("Filter projects")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._fill)
        lay.addWidget(self.filter)
        self.list = QtWidgets.QTreeWidget()
        self.list.setHeaderLabels(["Project", "Changed", ""])
        self.list.setRootIsDecorated(False)
        self.list.setAlternatingRowColors(True)
        self.list.itemDoubleClicked.connect(lambda *_: self._open())
        self.list.currentItemChanged.connect(self._selected)
        lay.addWidget(self.list, 1)
        self.detail = QtWidgets.QLabel("")
        self.detail.setWordWrap(True)
        lay.addWidget(self.detail)
        folder = QtWidgets.QLabel('Folder: <a href="%s">%s</a>' % (
            QtCore.QUrl.fromLocalFile(session.folder).toString(), _escape(session.folder)))
        folder.setOpenExternalLinks(True)
        folder.setWordWrap(True)
        folder.setTextInteractionFlags(QtCore.Qt.TextBrowserInteraction)
        lay.addWidget(folder)
        buttons = QtWidgets.QHBoxLayout()
        self.new_btn = QtWidgets.QPushButton("New from this document...")
        self.new_btn.setToolTip("Save the active FreeCAD document as a new project, with the current conversation")
        self.new_btn.clicked.connect(self._new)
        self.new_btn.setEnabled(session.App.ActiveDocument is not None)
        buttons.addWidget(self.new_btn)
        self.import_btn = QtWidgets.QPushButton("Import...")
        self.import_btn.setToolTip("Add a project exported from OpenFillet (.ofproj) as a new project")
        self.import_btn.clicked.connect(lambda: self._finish("import"))
        buttons.addWidget(self.import_btn)
        self.export_btn = QtWidgets.QPushButton("Export...")
        self.export_btn.setToolTip("Write the selected project into one .ofproj file: its model, files, "
                                   "conversations and version history")
        self.export_btn.clicked.connect(lambda: self._finish("export"))
        buttons.addWidget(self.export_btn)
        buttons.addStretch(1)
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(self.reject)
        buttons.addWidget(close)
        self.open_btn = QtWidgets.QPushButton("Open")
        self.open_btn.setDefault(True)
        self.open_btn.clicked.connect(self._open)
        buttons.addWidget(self.open_btn)
        lay.addLayout(buttons)
        self.projects = session.list_projects()
        self._fill()

    def _fill(self) -> None:
        from ..web.search import match

        query = self.filter.text().strip()
        self.list.clear()
        for p in self.projects:
            if query and not match({"title": p.name, "detail": p.description}, query):
                continue
            item = QtWidgets.QTreeWidgetItem([p.name, _ago(p.updated), self.session.status(p.id)])
            item.setData(0, QtCore.Qt.UserRole, p.id)
            item.setToolTip(0, p.description or p.name)
            self.list.addTopLevelItem(item)
        for i in range(3):
            self.list.resizeColumnToContents(i)
        if self.list.topLevelItemCount():
            self.list.setCurrentItem(self.list.topLevelItem(0))
        else:
            self.detail.setText("No projects yet. Make one from the active document." if not self.projects
                                else "No project matches.")
        self.open_btn.setEnabled(self.list.topLevelItemCount() > 0)
        self.export_btn.setEnabled(self.list.topLevelItemCount() > 0)

    def _selected(self, item, _old=None) -> None:
        if item is None:
            return
        pid = item.data(0, QtCore.Qt.UserRole)
        p = next((x for x in self.projects if x.id == pid), None)
        if p is not None:
            files = len(p.files)
            self.detail.setText("%s%s" % (p.description or "No description.",
                                          "  (%d file%s)" % (files, "" if files == 1 else "s") if files else ""))

    def _open(self) -> None:
        item = self.list.currentItem()
        if item is not None:
            self.chosen = item.data(0, QtCore.Qt.UserRole)
            self.accept()

    def _new(self) -> None:
        self.create = True
        self.accept()

    def _finish(self, action: str) -> None:
        item = self.list.currentItem()
        if action == "export":
            if item is None:
                return
            self.chosen = item.data(0, QtCore.Qt.UserRole)
        self.action = action
        self.accept()


class NewProjectDialog(QtWidgets.QDialog):
    def __init__(self, document_label: str, file_name: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("OpenFillet - new project")
        self.resize(440, 260)
        lay = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        self.name = QtWidgets.QLineEdit(document_label)
        self.name.setMaxLength(120)
        form.addRow("Name", self.name)
        self.description = QtWidgets.QPlainTextEdit()
        self.description.setPlaceholderText("Optional: what the part is for")
        self.description.setFixedHeight(70)
        form.addRow("Description", self.description)
        lay.addLayout(form)
        where = ("%s stays where it is; from now on the document is the project's model." % file_name
                 if file_name else "The document is saved into the project.")
        note = QtWidgets.QLabel("The document is saved into a new project of the desktop app (like Save As), with "
                                "the current conversation. %s" % where)
        note.setWordWrap(True)
        lay.addWidget(note)
        self.error = QtWidgets.QLabel("")
        self.error.setStyleSheet("color: #c0392b;")
        self.error.hide()
        lay.addWidget(self.error)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.button(QtWidgets.QDialogButtonBox.Ok).setText("Create project")
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _ok(self) -> None:
        if not self.name.text().strip():
            self.error.setText("The project needs a name.")
            self.error.show()
            return
        self.accept()

    def values(self):
        return self.name.text().strip(), self.description.toPlainText().strip()


def _escape(text: str) -> str:
    import html

    return html.escape(text)


class ProjectBar(QtWidgets.QWidget):
    """The panel's project line: the project shown (or none) and the projects menu."""

    def __init__(self, session: ProjectSession, parent=None) -> None:
        super().__init__(parent)
        self.session = session
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.label = QtWidgets.QLabel("")
        self.label.setTextFormat(QtCore.Qt.RichText)
        lay.addWidget(self.label, 1)
        self.button = QtWidgets.QToolButton()
        self.button.setText("Projects")
        self.button.setToolTip("Open a project of the desktop app, or make one from this document")
        self.button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        menu = QtWidgets.QMenu(self.button)
        menu.addAction("Open a project...", self.open_dialog)
        self.new_action = menu.addAction("New project from this document...", self.new_project)
        self.save_action = menu.addAction("Save project", self.save)
        menu.addSeparator()
        self.export_action = menu.addAction("Export project...", self.export_project)
        menu.addAction("Import a project...", self.import_project)
        menu.aboutToShow.connect(self._update_menu)
        self.button.setMenu(menu)
        lay.addWidget(self.button)
        session.changed.connect(self.update)
        self.update()

    def _panel(self):
        return self.session.panel

    def _update_menu(self) -> None:
        doc = self.session.App.ActiveDocument
        self.new_action.setEnabled(doc is not None and doc.Name not in self.session.bound)
        self.save_action.setEnabled(bool(self.session.key))
        self.export_action.setEnabled(bool(self.session.key) and not self._panel().busy)

    def update(self) -> None:  # noqa: D401 - also QWidget.update
        p = self.session.current
        muted = self.palette().color(QtGui.QPalette.PlaceholderText).name() if hasattr(QtGui.QPalette, "PlaceholderText") \
            else "#888"
        if p is not None:
            self.label.setText("Project: <b>%s</b>" % _escape(p.name))
            self.label.setToolTip("The active document is this project's model; the conversation below is the "
                                  "project's. Both are saved after every turn.\n%s" % self.session.project_dir(p.id))
        else:
            self.label.setText('<span style="color:%s;">No project</span>' % muted)
            self.label.setToolTip("The active document is not an OpenFillet project")
        super().update()

    def open_dialog(self) -> None:
        if self._panel().busy:
            return
        dlg = ProjectsDialog(self.session, self)
        if not exec_dialog(dlg):
            return
        if dlg.create:
            self.new_project()
        elif dlg.action == "import":
            self.import_project()
        elif dlg.action == "export":
            self.export_project(dlg.chosen)
        elif dlg.chosen:
            self.open(dlg.chosen)

    def open(self, pid: str) -> None:
        def confirm(message: str) -> bool:
            box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "OpenFillet - project in use", message,
                                        QtWidgets.QMessageBox.Cancel, self)
            anyway = box.addButton("Open anyway", QtWidgets.QMessageBox.AcceptRole)
            box.setDefaultButton(QtWidgets.QMessageBox.Cancel)
            exec_dialog(box)
            return box.clickedButton() is anyway

        try:
            self.session.open_project(pid, confirm)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "OpenFillet", "Could not open the project: %s" % exc)

    def new_project(self) -> None:
        doc = self.session.App.ActiveDocument
        if doc is None:
            QtWidgets.QMessageBox.information(self, "OpenFillet", "Open or create a FreeCAD document first.")
            return
        dlg = NewProjectDialog(doc.Label, os.path.basename(doc.FileName or ""), self)
        if not exec_dialog(dlg):
            return
        name, description = dlg.values()
        try:
            self.session.create_from_active(name, description)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "OpenFillet", "Could not create the project: %s" % exc)

    def save(self) -> None:
        if self.session.save_current():
            self._panel().status.setText("Project saved.")

    def export_project(self, pid: Optional[str] = None) -> Optional[str]:
        """Ask where, and write the project (the one shown, without ``pid``) into one .ofproj file.
        Returns the file written, or None."""
        from ..web import archive

        pid = pid or self.session.key
        if not pid:
            QtWidgets.QMessageBox.information(self, "OpenFillet", "The active document is not a project. Choose "
                                              "one under Projects > Open a project..., then Export.")
            return None
        if self._panel().busy:
            QtWidgets.QMessageBox.information(self, "OpenFillet", "Wait until the copilot has finished.")
            return None
        try:
            project = self.session.store.get(pid)
            history = self.session.history_size(pid)
        except (StoreError, OSError) as exc:
            QtWidgets.QMessageBox.warning(self, "OpenFillet", "Could not export the project: %s" % exc)
            return None
        include = True
        if history:
            box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Question, "OpenFillet - export project",
                                        "Include the version history of %s? It holds every earlier version of the "
                                        "model (%.1f MB). Without it, the file holds the current model, the files "
                                        "and the conversations." % (project.name, history / 1048576.0),
                                        QtWidgets.QMessageBox.Cancel, self)
            with_btn = box.addButton("With history", QtWidgets.QMessageBox.AcceptRole)
            without_btn = box.addButton("Without history", QtWidgets.QMessageBox.AcceptRole)
            box.setDefaultButton(with_btn)
            exec_dialog(box)
            if box.clickedButton() not in (with_btn, without_btn):
                return None
            include = box.clickedButton() is with_btn
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export project", os.path.join(os.path.expanduser("~"), archive.archive_name(project)),
            "OpenFillet project (*%s)" % archive.EXTENSION)
        if not path:
            return None
        if not path.lower().endswith(archive.EXTENSION):
            path += archive.EXTENSION
        try:
            result = self.session.export_project(pid, path, include_history=include)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "OpenFillet", "Could not export the project: %s" % exc)
            return None
        self._panel().status.setText("Exported %s to %s." % (project.name, os.path.basename(result["path"])))
        if result["elsewhere"]:
            QtWidgets.QMessageBox.information(self, "OpenFillet", "%s is open in %s, so the file holds what it "
                                              "last saved." % (project.name, result["elsewhere"]))
        return result["path"]

    def import_project(self, path: Optional[str] = None) -> Optional[str]:
        """Ask for an .ofproj file (unless ``path``), add it as a new project and offer to open it.
        Returns the new project's id, or None."""
        from ..web import archive

        if not path:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Import project", os.path.expanduser("~"),
                                                            "OpenFillet project (*%s)" % archive.EXTENSION)
        if not path:
            return None
        try:
            project, notes = self.session.import_project(path)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "OpenFillet", "Could not import %s: %s" % (os.path.basename(path), exc))
            return None
        text = "Imported %s as a new project." % project.name
        if notes:
            text += "\n\n" + "\n".join(notes)
        if self._panel().busy:
            QtWidgets.QMessageBox.information(self, "OpenFillet", text + "\n\nOpen it under Projects when the "
                                              "copilot has finished.")
            return project.id
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Information, "OpenFillet - project imported",
                                    text + "\n\nOpen it now?", QtWidgets.QMessageBox.Open | QtWidgets.QMessageBox.Close,
                                    self)
        box.setDefaultButton(QtWidgets.QMessageBox.Open)
        exec_dialog(box)
        if box.clickedButton() is box.button(QtWidgets.QMessageBox.Open):
            self.open(project.id)
        return project.id
