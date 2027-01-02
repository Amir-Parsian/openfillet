"""Every tool is wired the same way: tool group, search entry, MCP annotations, ribbon, system prompt.
And the packages that compute stay on the user's machine: no network, no model.

Feature branches each add tools and wire them in several places; these checks catch the seams between
them. A new tool fails here until it is classified on purpose.
"""

import ast
import os
import re

from openfillet.agent.prompts import SYSTEM_PROMPT
from openfillet.agent.toolsets import GROUPS, ON_REQUEST
from openfillet.mcp.server import CHANGES_STATE, DESTRUCTIVE, RUNS_PROGRAMS, McpServer
from openfillet.scene.ribbon import COMMAND_TOOLS, NO_UNDO_COMMANDS
from openfillet.tools import build_registry
from openfillet.web.features import BACKGROUND_TOOLS, FEATURES

REG = build_registry()
TOOLS = set(REG.names())

# Tools without an undo transaction that only read: the MCP server marks them readOnlyHint.
READ_ONLY = {
    "get_document_info", "get_object_details", "get_topology", "get_selection", "measure", "check_geometry",
    "check_printability", "check_manufacturability", "mass_properties", "list_materials", "capture_view",
    "get_drawing_info",
    "check_interference", "inspect_api", "stress_results", "flow_results",
    "fit_calc", "tolerance_stack", "bearing_life", "shaft_check", "beam_calc", "belt_drive", "fatigue_check",
    "recognize_features",
    "plan_print", "print_guidelines", "inspect_gcode",
    "bolt_joint",
    "assembly_properties",
    "list_appearances",
}
# Tools without an undo transaction that still write files or change the document or view.
NOT_UNDONE_WRITERS = {
    "manage_document", "set_appearance", "set_view", "undo", "recompute", "export_file", "export_2d",
    "export_drawing", "export_flat_pattern", "bill_of_materials", "motion_study", "slice_for_print",
    "estimate_cost", "estimate_assembly_cost",
    "generate_toolpaths",
    "shop_rates", "cnc_machine",
    "simulate_dynamics",
    "analyze_assembly_stress",  # its run is kept in the document as a simulation study
    "set_environment", "render_image", "design_requirements",
}
# Tools that reach beyond the document and local files (run code or another program).
OPEN_WORLD = {"run_python", "slice_for_print", "analyze_stress", "analyze_vibration", "analyze_heat",
              "analyze_assembly_stress", "optimize_topology", "analyze_flow", "simulation_studies",
              "check_requirements", "improve_design"}


def test_every_tool_is_in_at_most_one_group_and_groups_name_real_tools():
    seen = {}
    for group, (purpose, tools) in GROUPS.items():
        assert purpose and tools, group
        for t in tools:
            assert t in TOOLS, "%s lists unknown tool %s" % (group, t)
            assert t not in seen, "%s is in groups %s and %s" % (t, seen[t], group)
            seen[t] = group
    assert set(ON_REQUEST) <= set(GROUPS) and len(set(ON_REQUEST)) == len(ON_REQUEST)


def test_every_non_undoable_tool_is_classified():
    no_undo = {t.name for t in REG if not t.mutates}
    assert READ_ONLY | NOT_UNDONE_WRITERS == no_undo, (
        "classify in this test: new %s, gone %s"
        % (sorted(no_undo - READ_ONLY - NOT_UNDONE_WRITERS), sorted((READ_ONLY | NOT_UNDONE_WRITERS) - no_undo)))
    assert not READ_ONLY & NOT_UNDONE_WRITERS


def test_mcp_annotations():
    assert CHANGES_STATE | DESTRUCTIVE | RUNS_PROGRAMS <= TOOLS
    for tool in REG:
        hints = McpServer.tool_entry(tool)["annotations"]
        assert hints["readOnlyHint"] is (tool.name in READ_ONLY), tool.name
        assert hints["openWorldHint"] is (tool.name in OPEN_WORLD), tool.name
        writes = "overwrite" in tool.parameters["properties"]
        if writes or tool.name in DESTRUCTIVE or tool.risky:
            assert hints["destructiveHint"] is True, tool.name
        elif not hints["readOnlyHint"]:
            assert hints["destructiveHint"] is False, tool.name


def test_search_ribbon_and_background_tools_exist():
    named = {t for f in FEATURES for t in f.tools}
    assert named <= TOOLS, sorted(named - TOOLS)
    assert BACKGROUND_TOOLS <= TOOLS and not named & BACKGROUND_TOOLS
    assert TOOLS - named - BACKGROUND_TOOLS == set(), sorted(TOOLS - named - BACKGROUND_TOOLS)
    assert set(COMMAND_TOOLS) <= TOOLS and set(NO_UNDO_COMMANDS) <= set(COMMAND_TOOLS)
    assert len({f.id for f in FEATURES}) == len(FEATURES)


def test_prompt_names_real_groups_and_every_on_request_group():
    named = set(re.findall(r"load_tools,? ?\(?group (\w+)", SYSTEM_PROMPT))
    named |= set(re.findall(r"\((\w+) group of load_tools", SYSTEM_PROMPT))
    named |= set(re.findall(r"load_tools \(group (\w+)", SYSTEM_PROMPT))
    assert named <= set(GROUPS), sorted(named - set(GROUPS))
    # the model learns from the prompt which group to load for which work
    assert set(ON_REQUEST) <= named, sorted(set(ON_REQUEST) - named)


def test_prompt_names_only_real_tools():
    words = set(re.findall(r"\b([a-z]+(?:_[a-z0-9]+)+)\b", SYSTEM_PROMPT))
    params = {k for t in REG for k in t.parameters["properties"]}
    groups = set(GROUPS)
    other = {"load_tools", "freecad_context", "not_dimensioned", "layout_problems", "suggested_orientation"}
    unknown = words - TOOLS - params - groups - other
    assert not unknown, sorted(unknown)


# ----------------------------------------------------------------------
# the model decides, engines compute (docs/architecture.md): analyses run on the user's machine, offline
# ----------------------------------------------------------------------

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "openfillet")
# The packages that compute: geometry, analyses, drawings, toolpaths, slicing, rendering.
COMPUTE_PACKAGES = ["tools", "dynamics", "cfd", "cam", "slicing", "drawing2d", "scene"]
# What opens a network connection.
NETWORK_MODULES = {"socket", "ssl", "http.client", "urllib.request", "ftplib", "smtplib", "xmlrpc.client"}
# All of the model layer these packages may use: the neutral message types.
MODEL_LAYER, MESSAGE_TYPES = "openfillet.llm", "openfillet.llm.types"


def imported_names(source, package):
    """Every module a source file imports, anywhere in it, as absolute dotted names. ``from a import b``
    gives both ``a`` and ``a.b``, because ``b`` may be a module."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parts = package.split(".")
            base = parts[:len(parts) - node.level + 1] if node.level else []
            module = ".".join(base + ([node.module] if node.module else []))
            names.add(module)
            names.update(module + "." + alias.name for alias in node.names)
    return names


def within(name, module):
    return name == module or name.startswith(module + ".")


def off_machine(names):
    """The imports that reach a network or the model."""
    found = {n for n in names if any(within(n, m) for m in NETWORK_MODULES)}
    found |= {n for n in names if within(n, MODEL_LAYER) and n != MODEL_LAYER and not within(n, MESSAGE_TYPES)}
    return found


def test_the_import_check_sees_every_way_to_import():
    source = ("import http.client\nfrom urllib import request, parse\n"
              "def lazy():\n    from ..llm import http\n    from ..llm.types import ToolCall\n    from . import fem\n")
    assert off_machine(imported_names(source, "openfillet.tools")) == {
        "http.client", "urllib.request", "openfillet.llm.http"}


def test_computation_needs_no_network_and_no_model():
    found = []
    for package in COMPUTE_PACKAGES:
        for folder, _, files in os.walk(os.path.join(ROOT, package)):
            for name in sorted(f for f in files if f.endswith(".py")):
                path = os.path.join(folder, name)
                dotted = ".".join(["openfillet"] + os.path.relpath(folder, ROOT).split(os.sep))
                with open(path, encoding="utf-8") as fh:
                    bad = off_machine(imported_names(fh.read(), dotted))
                found += ["%s imports %s" % (os.path.relpath(path, ROOT), n) for n in sorted(bad)]
    assert not found, found
