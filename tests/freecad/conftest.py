"""Fixtures for tests that need a real FreeCAD (skipped when it is not importable).

Run with FreeCAD's Python, e.g. in a conda env with FreeCAD installed:

    python -m pytest tests/freecad

or point FREECAD_LIB at the directory containing FreeCAD.so / FreeCAD.pyd.
"""

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _import_freecad():
    try:
        import FreeCAD  # noqa: F401

        return True
    except ImportError:
        pass
    candidates = [os.environ.get("FREECAD_LIB", "")]
    prefix = os.environ.get("CONDA_PREFIX")
    if prefix:
        candidates += [os.path.join(prefix, "lib"), os.path.join(prefix, "Library", "bin")]
    from openfillet.cli import find_freecad

    for c in candidates:
        if c and os.path.isdir(c) and c not in sys.path:
            sys.path.append(c)
    return find_freecad()


HAVE_FREECAD = _import_freecad()
if not HAVE_FREECAD:
    collect_ignore_glob = ["test_*.py"]


@pytest.fixture(scope="session", autouse=True)
def _qt_application():
    """One offscreen QApplication for the panel tests, made before any test runs. FreeCAD 1.0's TechDraw
    makes a plain QCoreApplication when it works without the GUI, and Qt cannot make widgets in a process
    that has one, so the drawing tests would otherwise break the panel tests that run after them."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from openfillet.gui.qt import QtWidgets
    except ImportError:  # a FreeCAD without PySide: the panel tests skip themselves
        yield None
        return
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def App():
    import FreeCAD

    return FreeCAD


@pytest.fixture
def doc(App):
    d = App.newDocument("CopilotTest")
    d.UndoMode = 1
    App.setActiveDocument(d.Name)
    yield d
    App.closeDocument(d.Name)


@pytest.fixture
def ctx(doc):
    from openfillet.tools.fc import FreeCADContext

    return FreeCADContext(gui=False)


@pytest.fixture
def reg():
    from openfillet.tools import build_registry

    return build_registry()


class Runner:
    def __init__(self, reg, ctx):
        self.reg, self.ctx, self.n = reg, ctx, 0

    def __call__(self, name, /, **args):
        """Run a tool; return parsed JSON, failing the test on tool errors."""
        res = self.raw(name, **args)
        assert not res.is_error, res.text
        try:
            return json.loads(res.text)
        except ValueError:
            return res.text

    def raw(self, name, /, **args):
        from openfillet.llm.types import ToolCall

        self.n += 1
        return self.reg.execute(ToolCall("t%d" % self.n, name, args), self.ctx)


@pytest.fixture
def run(reg, ctx):
    return Runner(reg, ctx)
