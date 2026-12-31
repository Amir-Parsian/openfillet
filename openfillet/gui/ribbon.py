"""The panel's command ribbon: what you can do with FreeCAD's selection, as the web app's ribbon offers it.

The commands, their parameters and their checks come from :mod:`openfillet.scene.ribbon` (shared with
the web page): Fillet and Chamfer for edges, Hole and Shell for faces, Extrude and Pocket for sketches,
Material, Colour, Mass and Delete for the parts, Explode, Board and Assemble for an assembly, Measure, and
requests for the copilot about the selection. A command with parameters opens a small dialog that stays
open while you pick more edges;
every change is one undo step ("Copilot: fillet", FreeCAD's Undo reverts it, and so does "Undo turn"),
and the copilot hears of it in its next turn.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence

from ..scene import ribbon as rb
from ..tools.registry import ToolError
from .qt import QtCore, QtGui, QtWidgets

PARAMS = "User parameter:BaseApp/Preferences/Mod/OpenFillet"
_ELEMENT = re.compile(r"^(Face|Edge|Vertex)[1-9][0-9]*$")
_ICONS: Optional[Dict[str, str]] = None


def icon_paths() -> Dict[str, str]:
    """The ribbon's 16 x 16 stroke icons, read from the web ribbon (one set for both)."""
    global _ICONS
    if _ICONS is None:
        _ICONS = {}
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "static", "ribbon.js")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
            block = text[text.index("const ICONS = {"):]
            block = block[:block.index("};")]
            _ICONS.update(re.findall(r"^\s+(\w+): '([^']*)',", block, re.M))
        except (OSError, ValueError):
            pass
    return _ICONS


SEARCH_ICON = '<circle cx="6.8" cy="6.8" r="4.8"/><path d="M10.4 10.4 14.4 14.4"/>'


def make_icon(name: str, color: Any, paths: str = "") -> Any:
    """A QIcon drawn from the web ribbon's SVG ``name`` (or the SVG ``paths``) in ``color`` (a QColor),
    or an empty icon."""
    paths = paths or icon_paths().get(name, "")
    if not paths:
        return QtGui.QIcon()
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" width="32" height="32" fill="none" '
           'stroke="%s" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round">%s</svg>'
           % (color.name(), paths))
    pix = QtGui.QPixmap()
    if not pix.loadFromData(QtCore.QByteArray(svg.encode("utf-8")), "SVG"):
        return QtGui.QIcon()
    return QtGui.QIcon(pix)


# ----------------------------------------------------------------------
# FreeCAD's selection
# ----------------------------------------------------------------------

def freecad_selection() -> List[Dict[str, Any]]:
    """The selection in the active document as the ribbon's items (see scene/ribbon.py)."""
    import FreeCAD  # type: ignore
    import FreeCADGui  # type: ignore

    doc = FreeCAD.ActiveDocument
    if doc is None:
        return []
    items = []
    for s in FreeCADGui.Selection.getSelectionEx(doc.Name):
        obj = s.Object
        if obj is None:
            continue
        elements: List[str] = []
        points: Dict[str, List[float]] = {}
        picked = list(getattr(s, "PickedPoints", []) or [])
        for i, sub in enumerate(s.SubElementNames):
            name = sub.rsplit(".", 1)[-1]
            if not _ELEMENT.match(name):
                continue
            if name not in elements:
                elements.append(name)
            if i < len(picked) and name.startswith("Face"):
                p = [float(picked[i][0]), float(picked[i][1]), float(picked[i][2])]
                if any(p):  # picked in the 3D view (selections made elsewhere have no point)
                    points[name] = p
        items.append({"object": obj.Name, "label": obj.Label, "elements": elements, "points": points})
    return items


def _active_object(name: str) -> Any:
    import FreeCAD  # type: ignore

    doc = FreeCAD.ActiveDocument
    return doc.getObject(name) if doc is not None else None


def _active_objects() -> Sequence[Any]:
    import FreeCAD  # type: ignore

    doc = FreeCAD.ActiveDocument
    return doc.Objects if doc is not None else []


def _fit_view() -> None:
    """Fit FreeCAD's 3D view to what is shown (after an assembly was exploded, laid out or put back)."""
    try:
        import FreeCADGui  # type: ignore

        FreeCADGui.SendMsgToActiveView("ViewFit")
    except Exception:
        pass


class SelectionObserver:
    """Calls ``changed()`` when FreeCAD's selection changes (FreeCAD's observer interface)."""

    def __init__(self, changed: Callable[[], None]) -> None:
        self.changed = changed

    def addSelection(self, doc, obj, sub, pnt):  # noqa: N802 - FreeCAD API
        self.changed()

    def removeSelection(self, doc, obj, sub):  # noqa: N802
        self.changed()

    def setSelection(self, doc):  # noqa: N802
        self.changed()

    def clearSelection(self, doc):  # noqa: N802
        self.changed()


def load_params(key: str, default: Any) -> Any:
    try:
        import FreeCAD  # type: ignore

        text = FreeCAD.ParamGet(PARAMS).GetString(key, "")
        return json.loads(text) if text else default
    except Exception:
        return default


def save_params(key: str, value: Any) -> None:
    try:
        import FreeCAD  # type: ignore

        FreeCAD.ParamGet(PARAMS).SetString(key, json.dumps(value))
    except Exception:
        pass


# ----------------------------------------------------------------------
# layout
# ----------------------------------------------------------------------

class FlowLayout(QtWidgets.QLayout):
    """Lays widgets out in rows that wrap, like words (the dock is narrow)."""

    def __init__(self, parent=None, spacing: int = 3) -> None:
        super().__init__(parent)
        self._items: List[Any] = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802 - Qt override
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, i):  # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):  # noqa: N802
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return QtCore.Qt.Orientations(0) if hasattr(QtCore.Qt, "Orientations") else QtCore.Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._layout(QtCore.QRect(0, 0, width, 0), True)

    def setGeometry(self, rect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._layout(rect, False)

    def sizeHint(self):  # noqa: N802
        return self.minimumSize()

    def minimumSize(self):  # noqa: N802
        size = QtCore.QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _layout(self, rect, test: bool) -> int:
        x, y, line = rect.x(), rect.y(), 0
        for item in self._items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            hint = item.sizeHint()
            gap = self._spacing + (8 if item.widget() is not None and item.widget().property("groupStart") else 0)
            if x > rect.x() and x + gap + hint.width() > rect.right() + 1:
                x, y, line = rect.x(), y + line + self._spacing, 0
            elif x > rect.x():
                x += gap
            if not test:
                item.setGeometry(QtCore.QRect(QtCore.QPoint(x, y), hint))
            x += hint.width()
            line = max(line, hint.height())
        return y + line - rect.y()


# ----------------------------------------------------------------------
# dialogs
# ----------------------------------------------------------------------

class ParamDialog(QtWidgets.QDialog):
    """A command's parameters (rb.Form). It stays open while the selection changes; Apply runs the
    command for the selection as it is then."""

    def __init__(self, bar: "RibbonBar", command: rb.Command) -> None:
        super().__init__(bar.window())
        self.bar = bar
        self.command_id = command.id
        self.form = command.form
        self.setWindowTitle("OpenFillet - %s" % self.form.title)
        self.setModal(False)
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
        lay = QtWidgets.QVBoxLayout(self)
        self.subtitle = QtWidgets.QLabel(self.form.subtitle)
        self.subtitle.setWordWrap(True)
        self.subtitle.setStyleSheet("color: palette(placeholder-text);")
        lay.addWidget(self.subtitle)
        grid = QtWidgets.QGridLayout()
        self.rows: Dict[str, List[Any]] = {}
        self.read: Dict[str, Callable[[], Any]] = {}
        for i, f in enumerate(self.form.fields):
            widgets = self._field(f, grid, i)
            self.rows[f.name] = widgets
        lay.addLayout(grid)
        if self.form.note:
            note = QtWidgets.QLabel(self.form.note)
            note.setWordWrap(True)
            lay.addWidget(note)
        self.error = QtWidgets.QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #c0392b;")
        self.error.hide()
        lay.addWidget(self.error)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Cancel)
        self.apply_btn = buttons.addButton("Apply", QtWidgets.QDialogButtonBox.AcceptRole)
        self.apply_btn.setDefault(True)
        buttons.accepted.connect(self.apply)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self._show_when()

    # -- fields ---------------------------------------------------------
    def _spin(self, value: float, positive: bool, unit: str) -> Any:
        box = QtWidgets.QDoubleSpinBox()
        box.setDecimals(3)
        box.setRange(0.0 if positive else -1e7, 1e7)
        box.setValue(float(value))
        if unit:
            box.setSuffix(" " + unit)
        box.setKeyboardTracking(False)
        return box

    def _field(self, f: rb.Field, grid: Any, row: int) -> List[Any]:
        label = QtWidgets.QLabel(f.label)
        if f.type == "number":
            # a field whose unit another field chooses (mm or in) shows no suffix; an optional one may be
            # left at 0, shown as "(none)", which reads as empty
            empty = f.value is None or f.value == ""
            box = self._spin(0.0 if empty else f.value, f.positive, "" if f.unit_field else f.unit)
            if f.optional:
                box.setSpecialValueText("(none)")
                self.read[f.name] = lambda b=box: None if b.value() == b.minimum() else b.value()
            else:
                self.read[f.name] = box.value
            control: Any = box
        elif f.type == "check":
            box = QtWidgets.QCheckBox(f.label)
            box.setChecked(bool(f.value))
            box.toggled.connect(self._show_when)
            self.read[f.name] = box.isChecked
            grid.addWidget(box, row, 0, 1, 2)
            return [box]
        elif f.type == "select":
            box = QtWidgets.QComboBox()
            for value, text in f.options:
                box.addItem(text, value)
            index = box.findData(f.value)
            box.setCurrentIndex(max(0, index))
            box.currentIndexChanged.connect(self._show_when)
            self.read[f.name] = lambda b=box: b.currentData()
            control = box
        elif f.type == "text":
            box = QtWidgets.QLineEdit(str(f.value or ""))
            box.setPlaceholderText(f.placeholder)
            box.setMaxLength(200)
            if f.choices:
                completer = QtWidgets.QCompleter(list(f.choices), box)
                completer.setCaseSensitivity(QtCore.Qt.CaseInsensitive)
                completer.setFilterMode(QtCore.Qt.MatchContains)
                box.setCompleter(completer)
            self.read[f.name] = box.text
            control = box
        elif f.type == "point":
            control = QtWidgets.QWidget()
            h = QtWidgets.QHBoxLayout(control)
            h.setContentsMargins(0, 0, 0, 0)
            spins = []
            for axis, value in zip("XYZ", f.value):
                spin = self._spin(value, False, "")
                spin.setPrefix(axis + " ")
                spin.setToolTip("%s %s (mm)" % (f.label, axis))
                spins.append(spin)
                h.addWidget(spin)
            if f.reset:
                button = QtWidgets.QPushButton("Face centre")
                button.clicked.connect(lambda _=False, s=spins, v=f.reset: [x.setValue(c) for x, c in zip(s, v)])
                h.addWidget(button)
            self.read[f.name] = lambda s=spins: [x.value() for x in s]
        elif f.type == "colour":
            control = QtWidgets.QWidget()
            h = FlowLayout(control)
            current = {"value": list(f.value)}
            for name, rgb in rb.COLOURS:
                swatch = QtWidgets.QToolButton()
                swatch.setToolTip(name)
                swatch.setAccessibleName(name)
                swatch.setFixedSize(22, 22)
                swatch.setStyleSheet("background-color: rgb(%d, %d, %d); border: 1px solid palette(mid);"
                                     % tuple(int(round(c * 255)) for c in rgb))
                swatch.clicked.connect(lambda _=False, c=rgb: (current.update(value=list(c)), self.apply()))
                h.addWidget(swatch)
            custom = QtWidgets.QPushButton("Other...")

            def pick() -> None:
                c = current["value"]
                chosen = QtWidgets.QColorDialog.getColor(QtGui.QColor.fromRgbF(*c), self, "Colour")
                if chosen.isValid():
                    current["value"] = [round(chosen.redF(), 3), round(chosen.greenF(), 3), round(chosen.blueF(), 3)]
                    self.apply()

            custom.clicked.connect(pick)
            h.addWidget(custom)
            self.read[f.name] = lambda: current["value"]
        else:  # pragma: no cover - a new field type
            control = QtWidgets.QLabel(str(f.value))
            self.read[f.name] = lambda v=f.value: v
        grid.addWidget(label, row, 0)
        grid.addWidget(control, row, 1)
        out = [label, control]
        if f.note:
            label.setToolTip(f.note)
            control.setToolTip(f.note)
        return out

    def values(self) -> Dict[str, Any]:
        return {name: read() for name, read in self.read.items()}

    def _show_when(self, *_: Any) -> None:
        values = self.values()
        for f in self.form.fields:
            for w in self.rows[f.name]:
                w.setVisible(rb.field_shown(f, values))
        self.adjustSize()

    def set_subtitle(self, text: str) -> None:
        self.subtitle.setText(text)

    def fail(self, message: str) -> None:
        self.error.setText(message)
        self.error.show()

    def apply(self) -> None:
        try:
            message = self.bar.run_form(self.command_id, self.values())
        except ToolError as exc:
            self.fail(str(exc))
            return
        except Exception as exc:  # FreeCAD's own errors; the change was rolled back
            self.fail("%s: %s" % (type(exc).__name__, exc))
            return
        self.bar.notify(message)
        self.accept()

    def done(self, result: int) -> None:  # noqa: D401 - Qt override
        if self.bar.dialog is self:
            self.bar.dialog = None
        super().done(result)


class ResultDialog(QtWidgets.QDialog):
    """What Measure and Mass found, as a table."""

    def __init__(self, bar: "RibbonBar", title: str, subtitle: str, rows: List[Any], error: str = "",
                 offer_material: bool = False) -> None:
        super().__init__(bar.window())
        self.setWindowTitle("OpenFillet - %s" % title)
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
        lay = QtWidgets.QVBoxLayout(self)
        head = QtWidgets.QLabel(subtitle)
        head.setWordWrap(True)
        lay.addWidget(head)
        if error:
            label = QtWidgets.QLabel(error)
            label.setWordWrap(True)
            label.setStyleSheet("color: #c0392b;")
            lay.addWidget(label)
        form = QtWidgets.QFormLayout()
        for name, value in rows:
            v = QtWidgets.QLabel(value)
            v.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            v.setWordWrap(True)
            form.addRow("<b>%s</b>" % name, v)
        lay.addLayout(form)
        if not rows and not error:
            lay.addWidget(QtWidgets.QLabel("Nothing to report."))
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        if offer_material:
            material = buttons.addButton("Set a material...", QtWidgets.QDialogButtonBox.ActionRole)
            material.clicked.connect(lambda: (self.accept(), bar.activate_id("material")))
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.rows = rows


# ----------------------------------------------------------------------
# the ribbon
# ----------------------------------------------------------------------

class RibbonBar(QtWidgets.QWidget):
    """The commands for FreeCAD's selection, under the panel's project line.

    ``selection()`` gives the selected items, ``lookup(name)`` the FreeCAD object and ``objects()`` the
    document's objects (they default to FreeCAD's active document; tests pass their own);
    ``on_change(note)`` is told about every change."""

    def __init__(self, panel: Any, selection: Optional[Callable[[], List[Dict[str, Any]]]] = None,
                 lookup: Optional[Callable[[str], Any]] = None,
                 on_change: Optional[Callable[[Optional[str]], None]] = None, parent=None,
                 objects: Optional[Callable[[], Sequence[Any]]] = None) -> None:
        super().__init__(parent)
        self.panel = panel
        self.selection = selection or freecad_selection
        self.lookup = lookup or _active_object
        self.objects = objects or _active_objects
        self.on_change = on_change
        self.remembered: Dict[str, Dict[str, Any]] = load_params("RibbonValues", {})
        if not isinstance(self.remembered, dict):
            self.remembered = {}
        self.analysis = rb.analyse([], self._describe)
        self.groups: List[rb.Group] = []
        self.buttons: Dict[str, Any] = {}
        self.dialog: Optional[ParamDialog] = None
        self._key = ""
        self._ctx = None
        self._registry = None
        self._busy = False
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.context = QtWidgets.QLabel("")
        self.context.setTextFormat(QtCore.Qt.RichText)
        self.context.setWordWrap(True)
        lay.addWidget(self.context)
        self.box = QtWidgets.QWidget()
        self.flow = FlowLayout(self.box)
        lay.addWidget(self.box)
        self.refresh()

    # -- what is selected -------------------------------------------------
    def _describe(self, name: str, label: str) -> rb.ObjectInfo:
        obj = None
        try:
            obj = self.lookup(name)
        except Exception:
            pass
        if obj is None:
            return rb.ObjectInfo(name, label, shown=False, visible=False)
        return rb.object_info(obj)

    def _face_info(self, name: str, face: str) -> Optional[Dict[str, Any]]:
        try:
            f = self.lookup(name).Shape.getElement(face)
            c = f.CenterOfMass
            return {"planar": type(f.Surface).__name__ == "Plane", "center": [c.x, c.y, c.z]}
        except Exception:
            return None

    def _assembly(self) -> Optional[rb.AssemblyInfo]:
        """The assembly the selection belongs to, or the document's only one (for the Assembly commands)."""
        try:
            return rb.assembly_of(list(self.objects()), [it["object"] for it in self.analysis.items])
        except Exception:
            return None

    def set_busy(self, busy: bool) -> None:
        if busy != self._busy:
            self._busy = busy
            self.refresh()

    def busy_reason(self) -> Optional[str]:
        if self._busy or getattr(self.panel, "busy", False):
            return "Wait until the copilot has finished"
        return None

    def refresh(self) -> None:
        try:
            items = self.selection()
        except Exception:
            items = []
        self.analysis = rb.analyse(items, self._describe)
        key = json.dumps([[it["object"], it["elements"]] for it in self.analysis.items])
        changed = key != self._key
        self._key = key
        self.groups = rb.command_groups(self.analysis, self._face_info, self.remembered, self._assembly())
        self._draw()
        d = self.dialog
        if d is not None:
            now = rb.find_command(self.groups, d.command_id)
            if now is None or now.why or (changed and now.close_on_change):
                d.close()
            elif now.form is not None:
                d.set_subtitle(now.form.subtitle)

    def _draw(self) -> None:
        while self.flow.count():
            item = self.flow.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.buttons = {}
        a = self.analysis
        what = rb.summary(a)
        muted = self.palette().color(QtGui.QPalette.Text).name()
        self.context.setText('<span style="color:%s;">Selected:</span> <b>%s</b>' % (muted, _html(what))
                             if a.items else
                             '<span style="color:%s;">Select a face, an edge or an object in the 3D view or the '
                             'model tree to see what you can do with it.</span>' % muted)
        busy = self.busy_reason()
        color = self.palette().color(QtGui.QPalette.ButtonText)
        for g in self.groups:
            for i, cmd in enumerate(g.commands):
                why = cmd.why or (busy if cmd.kind != "menu" else None)
                b = QtWidgets.QToolButton()
                b.setObjectName("ribbon_" + cmd.id)
                b.setText(cmd.label)
                b.setIcon(make_icon(cmd.icon, QtGui.QColor("#c0392b") if cmd.danger else color))
                b.setIconSize(QtCore.QSize(16, 16))
                b.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
                b.setAutoRaise(True)
                b.setToolTip("%s. %s." % (cmd.title, why) if why else cmd.title)
                b.setEnabled(not why)
                if cmd.active:  # what it shows is what is shown now
                    b.setCheckable(True)
                    b.setChecked(True)
                b.setProperty("groupStart", i == 0)
                b.setProperty("group", g.name)
                b.clicked.connect(lambda _=False, c=cmd, w=b: self.activate(c, w))
                self.flow.addWidget(b)
                self.buttons[cmd.id] = b
        self.box.updateGeometry()

    # -- running ----------------------------------------------------------
    def tool_context(self) -> Any:
        """The agent's context when it exists (so "Undo turn" reverts the last command), else our own."""
        agent = getattr(self.panel, "agent", None)
        if agent is not None:
            return agent.ctx
        if self._ctx is None:
            from ..tools.fc import FreeCADContext

            self._ctx = FreeCADContext(gui=True)
        return self._ctx

    def registry(self) -> Any:
        if self._registry is None:
            from ..tools import build_registry

            self._registry = build_registry()  # the user's own commands: every ribbon tool
        return self._registry

    def run_tool(self, tool: str, args: Dict[str, Any]) -> Any:
        """Run a ribbon tool: one undo step. Returns its result; ToolError with the tool's message."""
        why = self.busy_reason()
        if why:
            raise ToolError("%s." % why)
        t, checked = rb.prepare_command(self.registry(), tool, args)
        changed, result, note = rb.execute_command(self.tool_context(), t, checked)
        if changed and self.on_change is not None:
            self.on_change(note)
        if changed:
            QtCore.QTimer.singleShot(0, self.refresh)
        return result

    def run_form(self, command_id: str, values: Dict[str, Any]) -> str:
        """Apply a form for the selection as it is now. Returns what to tell the user."""
        cmd = rb.find_command(self.groups, command_id)
        if cmd is None:
            raise ToolError("This command does not suit the selection any more.")
        if cmd.why:
            raise ToolError("%s." % cmd.why)
        checked = rb.check_values(cmd.form, values)
        self.remembered[cmd.id] = dict(self.remembered.get(cmd.id) or {}, **rb.remembered_values(cmd.form, checked))
        save_params("RibbonValues", self.remembered)
        a = self.analysis
        labels = [o.label for o in a.objects]
        result = self.run_tool(cmd.tool, rb.command_args(cmd.id, a, checked))
        return rb.done_message(cmd, result, labels)

    def notify(self, message: str) -> None:
        status = getattr(self.panel, "status", None)
        if status is not None and message:
            status.setText(message)

    def activate_id(self, command_id: str) -> None:
        cmd = rb.find_command(self.groups, command_id)
        if cmd is not None and not cmd.why:
            self.activate(cmd, self.buttons.get(command_id))

    def activate(self, cmd: rb.Command, button: Any = None) -> None:
        if cmd.why:
            return
        if cmd.kind == "menu":
            self._menu(cmd, button)
            return
        why = self.busy_reason()
        if why:
            self.notify("%s." % why)
            return
        if cmd.kind == "form":
            if self.dialog is not None:
                self.dialog.close()
            self.dialog = ParamDialog(self, cmd)
            self.dialog.show()
            self.dialog.raise_()
        elif cmd.kind == "result":
            self._result(cmd)
        elif cmd.kind == "run":
            self.run_now(cmd)
        elif cmd.kind == "delete":
            self.delete()

    def run_now(self, cmd: rb.Command) -> str:
        """Run a command that has no parameters (Explode, Board, Assemble). Returns what it tells the user."""
        try:
            result = self.run_tool(cmd.tool, dict(cmd.args or {}))
            message = rb.done_message(cmd, result, [o.label for o in self.analysis.objects])
            if cmd.tool == "explode_assembly":
                _fit_view()  # what is shown changed size
        except Exception as exc:
            message = str(exc) if isinstance(exc, ToolError) else "%s: %s" % (type(exc).__name__, exc)
        self.notify(message)
        return message

    def _result(self, cmd: rb.Command) -> Optional[ResultDialog]:
        a = self.analysis
        title = "Mass properties" if cmd.id == "mass" else cmd.label
        subtitle = rb.summary(a) if cmd.id == "measure" else rb.names([o.label for o in a.objects])
        rows: List[Any] = []
        error = ""
        try:
            result = self.run_tool(cmd.tool, rb.command_args(cmd.id, a, {}))
            rows = rb.mass_rows(result) if cmd.id == "mass" else rb.measure_rows(result)
        except Exception as exc:
            error = str(exc) if isinstance(exc, ToolError) else "%s: %s" % (type(exc).__name__, exc)
        dlg = ResultDialog(self, title, subtitle, rows, error,
                           offer_material=cmd.id == "mass" and "material" in error.lower())
        dlg.show()
        return dlg

    def _menu(self, cmd: rb.Command, button: Any) -> Any:
        menu = QtWidgets.QMenu(self)
        for text in cmd.menu:
            menu.addAction(text, lambda t=text: self.ask(t))
        menu.addSeparator()
        menu.addAction("Write your own...", lambda: self.ask(""))
        if button is not None:
            menu.popup(button.mapToGlobal(QtCore.QPoint(0, button.height())))
        return menu

    def ask(self, text: str) -> None:
        """Put a request about the selection in the message box (the selection goes with it)."""
        box = getattr(self.panel, "input", None)
        if box is None:
            return
        box.setPlainText(text)
        box.setFocus()
        cursor = box.textCursor()
        cursor.movePosition(QtGui.QTextCursor.End)
        box.setTextCursor(cursor)

    def delete(self, confirm: Optional[Callable[[str], bool]] = None) -> Optional[str]:
        """Delete the selected objects after asking; offers to delete what uses them too."""
        interactive = confirm is None
        confirm = confirm or self._confirm
        objs = self.analysis.objects
        listed = rb.names([o.label for o in objs])
        if not confirm("Delete %s from the model? Undo (Ctrl+Z) brings %s back."
                       % (listed, "it" if len(objs) == 1 else "them")):
            return None
        args = rb.command_args("delete", self.analysis, {})
        try:
            try:
                result = self.run_tool("delete_objects", args)
            except ToolError as exc:
                users = rb.used_by(str(exc))
                if not users or not confirm("%s. Delete %s too?" % (users, "those" if "," in users else "that")):
                    raise
                result = self.run_tool("delete_objects", dict(args, with_dependents=True))
        except Exception as exc:
            message = "Could not delete %s: %s" % (listed, exc)
            if interactive:
                QtWidgets.QMessageBox.warning(self, "OpenFillet", message)
            self.notify(message)
            return message
        message = "Deleted %s." % rb.names([str(n) for n in result.get("deleted") or []])
        self.notify(message)
        return message

    def _confirm(self, text: str) -> bool:
        res = QtWidgets.QMessageBox.question(self, "OpenFillet", text,
                                             QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel,
                                             QtWidgets.QMessageBox.Cancel)
        return res == QtWidgets.QMessageBox.Yes


def _html(text: str) -> str:
    import html

    return html.escape(text)


__all__ = ["RibbonBar", "ParamDialog", "ResultDialog", "SelectionObserver", "FlowLayout", "freecad_selection"]
