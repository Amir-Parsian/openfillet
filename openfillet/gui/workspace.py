"""What the panel has besides the chat: projects, the command ribbon, properties and search.

The panel (panel.py) creates a :class:`Workspace` once its widgets exist; the workspace adds its own
under the panel's top row (the project line, the ribbon and the Properties section), a search button
and Ctrl+K, and the projects in the panel's menu. It follows FreeCAD with a selection observer and a
short timer (the active document, documents closing, the copilot's turns ending).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .projects import ProjectBar, ProjectSession
from .properties_view import PropertiesView
from .qt import QtCore, QtGui, QtWidgets, exec_dialog
from .ribbon import SEARCH_ICON, RibbonBar, SelectionObserver, make_icon

POLL_MS = 400
SEARCH_KEYS = "Ctrl+K"


class Workspace(QtCore.QObject):
    def __init__(self, panel: Any, folder: Optional[str] = None, app: Any = None, selection: Any = None,
                 lookup: Any = None, observe: bool = True) -> None:
        """``folder`` (the projects), ``app`` (FreeCAD), ``selection`` and ``lookup`` (see RibbonBar)
        default to the real ones; ``observe`` False leaves FreeCAD's selection and timers alone (tests)."""
        super().__init__(panel)
        self.panel = panel
        self.projects = ProjectSession(panel, folder, app)
        self.project_bar = ProjectBar(self.projects)
        self.ribbon = RibbonBar(panel, selection, lookup, on_change=self._changed)
        self.ribbon.setObjectName("OpenFilletRibbon")
        self.properties = PropertiesView(selection, lookup)
        self.properties.setObjectName("OpenFilletProperties")
        self._features: Optional[List[Dict[str, Any]]] = None
        self._observer: Optional[SelectionObserver] = None
        self._pending = False
        self.search_dialog = None
        self._install()
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self.poll)
        if observe:
            self._observer = SelectionObserver(self.selection_changed)
            try:
                import FreeCADGui  # type: ignore

                FreeCADGui.Selection.addObserver(self._observer)
            except Exception:  # pragma: no cover - outside FreeCAD
                self._observer = None
            self.timer.start()
            app_instance = QtWidgets.QApplication.instance()
            if app_instance is not None:
                app_instance.aboutToQuit.connect(self.shutdown)
        panel.destroyed.connect(self.shutdown)

    # ------------------------------------------------------------------
    def _install(self) -> None:
        panel = self.panel
        lay = panel.layout()
        index = lay.indexOf(panel.view)
        if index < 0:
            index = 1
        for i, w in enumerate((self.project_bar, self.ribbon, self.properties)):
            lay.insertWidget(index + i, w)
        # a search button in the top row, next to the menu
        self.search_btn = QtWidgets.QToolButton()
        self.search_btn.setObjectName("search_button")
        self.search_btn.setText("Search")
        self.search_btn.setIcon(make_icon("", self.search_btn.palette().color(QtGui.QPalette.ButtonText), SEARCH_ICON))
        self.search_btn.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
        self.search_btn.setToolTip("Search commands, what the copilot can do, projects and objects (%s)" % SEARCH_KEYS)
        self.search_btn.clicked.connect(lambda: self.open_search())
        top = lay.itemAt(0).layout() if lay.itemAt(0) is not None else None
        if top is not None:
            at = top.indexOf(panel.menu_btn)
            top.insertWidget(at if at >= 0 else top.count(), self.search_btn)
        # Ctrl+K anywhere in FreeCAD (FreeCAD has no Ctrl+K of its own); as an application shortcut it also
        # works while the panel floats in a window of its own
        cls = getattr(QtWidgets, "QShortcut", None) or getattr(QtGui, "QShortcut")
        self.shortcut = cls(QtGui.QKeySequence(SEARCH_KEYS), _main_window() or panel)
        self.shortcut.setContext(QtCore.Qt.ApplicationShortcut)
        self.shortcut.activated.connect(self._shortcut)
        menu = panel.menu_btn.menu()
        if menu is not None:
            menu.addSeparator()
            menu.addAction("Search... (%s)" % SEARCH_KEYS, lambda: self.open_search())
            menu.addAction("Open a project...", self.project_bar.open_dialog)
            menu.addAction("New project from this document...", self.project_bar.new_project)
            menu.addAction("Save project", self.project_bar.save)
            menu.addAction("Export project...", lambda: self.project_bar.export_project())
            menu.addAction("Import a project...", lambda: self.project_bar.import_project())

    # ------------------------------------------------------------------
    def agent_created(self, agent: Any) -> None:
        """Called by the panel when it makes its agent."""
        self.projects.agent_created(agent)

    def _changed(self, note: Optional[str]) -> None:
        self.projects.command_done(note)
        self.properties.refresh()

    def selection_changed(self) -> None:
        if not self._pending:  # one refresh for a burst of changes (box selection)
            self._pending = True
            QtCore.QTimer.singleShot(60, self._refresh)

    def _refresh(self) -> None:
        self._pending = False
        self.ribbon.refresh()
        self.properties.refresh()

    def poll(self) -> None:
        try:
            self.projects.poll()
            self.ribbon.set_busy(bool(self.panel.busy))
        except Exception as exc:  # pragma: no cover - keep FreeCAD going
            try:
                import FreeCAD  # type: ignore

                FreeCAD.Console.PrintWarning("OpenFillet: %s\n" % exc)
            except Exception:
                pass

    def features(self) -> List[Dict[str, Any]]:
        """The copilot's capabilities for the search (web/features.py), with the user's Settings."""
        from ..tools import build_registry
        from ..web.features import features_public

        if self._features is None:
            self._features = [t.name for t in build_registry()]
        return features_public(self._features, self.panel.settings.disabled_tools)

    def _shortcut(self) -> None:
        modal = QtWidgets.QApplication.activeModalWidget()
        if modal is not None and modal is not self.search_dialog:
            return  # not over another dialog
        self.open_search()

    def open_search(self, query: str = "") -> Any:
        from .search import SearchDialog, search_items

        if self.search_dialog is not None and self.search_dialog.isVisible():
            self.search_dialog.close()
            return None
        self.ribbon.refresh()
        dlg = SearchDialog(lambda: search_items(self), self.panel.window(), query)
        self.search_dialog = dlg
        exec_dialog(dlg)
        self.search_dialog = None
        return dlg

    def shutdown(self) -> None:
        if self._observer is not None:
            try:
                import FreeCADGui  # type: ignore

                FreeCADGui.Selection.removeObserver(self._observer)
            except Exception:
                pass
            self._observer = None
        try:
            self.timer.stop()
        except RuntimeError:  # already deleted with the panel
            pass
        try:
            self.projects.close_all()
        except Exception:
            pass


def _main_window() -> Any:
    try:
        import FreeCADGui  # type: ignore

        return FreeCADGui.getMainWindow()
    except Exception:  # outside FreeCAD
        return None
