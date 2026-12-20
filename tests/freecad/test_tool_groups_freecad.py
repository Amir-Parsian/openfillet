"""The on-request tool groups end to end, after the feature branches were merged.

One conversation in the web app loads standard_parts, sheet_metal, simulation and variants with
load_tools in turn and calls a tool of each the step after; the MCP server, which has no load_tools,
lists those tools from the start and runs the same calls.
"""

import json
import sys

import pytest

from openfillet.agent.toolsets import GROUPS, ON_REQUEST
from openfillet.config import Profile, Settings
from openfillet.llm import ChatResponse, Message, ProviderConfig
from openfillet.llm.base import Provider
from openfillet.llm.types import STOP_END, STOP_TOOL_USE, TextBlock, ToolCall
from openfillet.web.service import FreeCADBackend, FreeCADWorker, ProjectService
from openfillet.web.store import ProjectStore

from test_mcp_freecad import Client, freecad_env, initialize

ORDER = ("standard_parts", "sheet_metal", "simulation", "variants")

# (group, a call of one of its tools) - all in the project folder, on a 60 x 40 x 6 mm plate
CALLS = {
    "standard_parts": ("add_standard_part", {"type": "washer", "size": "M6", "position": [80, 0, 0]}),
    "sheet_metal": ("sheet_metal", {"thickness": 1.5, "width": 30, "length": 20,
                                    "label": "Bracket"}),
    "simulation": ("analyze_stress", {"object": "Plate", "fixed_faces": ["Face1"], "mesh": "coarse",
                                      "loads": [{"faces": ["Face2"], "force": 100}], "material": "S355",
                                      "plot": "none"}),
    "variants": ("run_variants", {"sweep": {"parameter": "thickness", "start": 4, "stop": 8, "count": 3},
                                  "objects": ["Plate"]}),
}
SETUP = [
    ("set_parameters", {"parameters": [{"name": "thickness", "value": "6 mm"}]}),
    ("create_primitive", {"kind": "box", "length": 60, "width": 40, "height": 6, "label": "Plate"}),
    ("set_expression", {"object": "Box", "property": "Height", "expression": "Params.thickness"}),
]


def check_result(group, ok, text):
    """Each call either works or, for the stress analysis without CalculiX, says how to install it."""
    if group == "simulation" and not ok:
        assert "CalculiX" in text or "Gmsh" in text, text
        return
    assert ok, "%s: %s" % (group, text)
    data = json.loads(text)
    if group == "variants":
        assert [row["size"][2] for row in data["variants"]] == pytest.approx([4, 6, 8])
        assert data["restored"] is True
    if group == "sheet_metal":
        assert "Bracket" in text


def test_groups_are_wired():
    for group in ORDER:
        assert group in ON_REQUEST and CALLS[group][0] in GROUPS[group][1]


class Recording(Provider):
    kind = "fake"

    def __init__(self, script):
        super().__init__(ProviderConfig(kind="fake", model="fake"))
        self.script = list(script)
        self.tools = []  # the tool names of each request

    def generate(self, request, on_event=None, cancel=None):
        self.tools.append({t.name for t in request.tools})
        step = self.script.pop(0)
        if isinstance(step, str):
            return ChatResponse(Message("assistant", [TextBlock(step)]), STOP_END)
        return ChatResponse(Message("assistant", list(step)), STOP_TOOL_USE)


def test_web_conversation_loads_each_group_then_uses_it(tmp_path, App):
    n = iter(range(100))

    def tc(name, args):
        return ToolCall("c%d" % next(n), name, args)

    script = [[tc(name, args) for name, args in SETUP] + [tc("load_tools", {"groups": [ORDER[0]]})]]
    for i, group in enumerate(ORDER):
        step = [tc(*CALLS[group])]
        if i + 1 < len(ORDER):
            step.append(tc("load_tools", {"groups": [ORDER[i + 1]]}))
        script.append(step)
    script.append("Done.")
    provider = Recording(script)

    worker = FreeCADWorker()
    worker.bind()
    settings = Settings(profiles=[Profile.from_preset("ollama")])
    settings.active_profile = settings.profiles[0].id
    svc = ProjectService(ProjectStore(str(tmp_path / "projects")), FreeCADBackend(), worker,
                         settings_loader=lambda: settings, provider_factory=lambda profile: provider)
    pid = svc.create_project("Groups")["id"]
    try:
        turn = svc.turn(pid, svc.start_turn(pid, "Try the specialised tools on a plate"))
        worker.run(until=lambda: turn.done)
        events = turn.events
    finally:
        for rt in svc._runtimes.values():
            if rt.doc_name in App.listDocuments():
                App.closeDocument(rt.doc_name)

    assert events[-1]["kind"] == "done" and events[-1]["status"] == "done", events[-1]
    # every group waits for load_tools, and its tools come with the next request
    for i, group in enumerate(ORDER):
        tool = CALLS[group][0]
        assert tool not in provider.tools[i] and "load_tools" in provider.tools[i], group
        assert tool in provider.tools[i + 1], group
    ends = {e["name"]: e for e in events if e["kind"] == "tool_end"}
    for group in ORDER:
        end = ends[CALLS[group][0]]
        check_result(group, end["state"] == "ok", end["result"])
    for name in ("set_parameters", "create_primitive", "set_expression", "load_tools"):
        assert ends[name]["state"] == "ok", ends[name]["result"]


def test_mcp_server_runs_the_same_tools(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    client = Client([sys.executable, "-m", "openfillet", "mcp", "--root", str(root)], freecad_env(tmp_path),
                    str(tmp_path))
    try:
        initialize(client)
        listed = {t["name"]: t for t in client.request("tools/list")["result"]["tools"]}
        assert "load_tools" not in listed
        for group in ORDER:
            assert set(GROUPS[group][1]) <= set(listed), group
        assert listed["analyze_stress"]["annotations"]["openWorldHint"] is True
        assert listed["run_variants"]["annotations"]["destructiveHint"] is True
        for name, args in SETUP:
            err, text = client.call(name, **args)
            assert not err, text
        for group in ORDER:
            name, args = CALLS[group]
            err, text = client.call(name, **args)
            check_result(group, not err, text)
    finally:
        code = client.close()
    assert code == 0, "".join(client.stderr)
