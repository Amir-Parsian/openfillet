"""Calling OpenFillet's own tools from a reference solution.

Most reference solutions are plain FreeCAD Python. Tasks about the copilot's catalogue features (standard parts,
fasteners, text, sheet metal) are solved with the same tools a model would call, so the reference result is the
geometry those tools make::

    from openfillet.bench.solution_tools import tools
    run = tools()
    plate = run("create_primitive", kind="box", length=80, width=60, height=10)["created"]["name"]
"""

import json
from typing import Any, Callable


class ToolFailed(RuntimeError):
    """A tool call of a reference solution returned an error."""


def tools(gui: bool = False) -> Callable[..., Any]:
    """A function ``run(name, **args)`` that executes a tool on the active document and returns its parsed JSON
    result (or text); a tool error raises :class:`ToolFailed`."""
    from ..llm.types import ToolCall
    from ..tools import build_registry
    from ..tools.fc import FreeCADContext

    registry = build_registry()
    ctx = FreeCADContext(gui=gui)
    counter = [0]

    def run(name: str, **args: Any) -> Any:
        counter[0] += 1
        res = registry.execute(ToolCall("solution%d" % counter[0], name, args), ctx)
        if res.is_error:
            raise ToolFailed("%s: %s" % (name, res.text))
        try:
            return json.loads(res.text)
        except ValueError:
            return res.text

    return run
