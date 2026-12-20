"""The lean tool set: fewer tool definitions in every request, more on demand.

Tool definitions are the largest fixed part of each request (about 14k tokens for 50 tools, measured
before later tools were added), and every step of a tool loop sends them again. With
``AgentSettings.tool_set = "lean"`` the specialised groups below are left out until the model asks
for them with ``load_tools``; from the next step on they are in the request for the rest of the
conversation. A group whose tools already appear in the
conversation is loaded from the start. Loading a group changes the request's prefix once, so the
provider's prompt cache is rebuilt once.
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Sequence, Set, Tuple

from ..llm.types import Message, ToolCall, ToolSpec

LOAD_TOOL = "load_tools"
TOOL_SETS = ("full", "lean")

# group -> (what it is for, tool names)
GROUPS: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "drawings": ("engineering drawings on a sheet: views, dimensions, section and detail views, tolerances, "
                 "title block and notes, PDF/SVG/DXF export",
                 ("create_drawing", "add_dimensions", "add_section_view", "add_detail_view", "set_tolerance",
                  "update_drawing", "export_drawing", "get_drawing_info")),
    "assemblies": ("assemblies of several parts: parts, joints, interference checks, bill of materials",
                   ("create_assembly", "add_part", "add_joint", "check_interference", "bill_of_materials")),
    "cutting_files": ("1:1 DXF/SVG outlines of a face, section or projection (export_2d)", ("export_2d",)),
    "manufacturing_checks": ("printability (FDM/SLA) and manufacturability (CNC, sheet metal, moulding) checks",
                             ("check_printability", "check_manufacturability")),
    "sheet_metal": ("bent sheet metal parts (brackets, enclosures, covers) with flanges, hems and jogs, and their "
                    "flat pattern DXF with bend lines", ("create_sheet_metal", "edit_sheet_metal",
                                                         "export_flat_pattern")),
}


def group_of(tool: str) -> str:
    for name, (_, tools) in GROUPS.items():
        if tool in tools:
            return name
    return ""


def used_groups(messages: Iterable[Message]) -> Set[str]:
    """Groups whose tools the conversation has already called."""
    out: Set[str] = set()
    for m in messages:
        if m.role != "assistant":
            continue
        for b in m.content:
            if isinstance(b, ToolCall):
                g = group_of(b.name)
                if g:
                    out.add(g)
    return out


def load_spec(available: Sequence[str]) -> ToolSpec:
    lines = ["Make more tools available, from your next step on (for the rest of the conversation). Groups:"]
    for name in available:
        purpose, tools = GROUPS[name]
        lines.append("- %s: %s (%s)" % (name, purpose, ", ".join(tools)))
    return ToolSpec(LOAD_TOOL, "\n".join(lines), {
        "type": "object",
        "properties": {"groups": {"type": "array", "items": {"type": "string", "enum": list(available)},
                                  "description": "Groups to load."}},
        "required": ["groups"],
    })


def lean_specs(specs: List[ToolSpec], loaded: Set[str]) -> List[ToolSpec]:
    """``specs`` without the tools of groups that are not loaded, plus ``load_tools`` for those."""
    hidden = {t for g, (_, tools) in GROUPS.items() if g not in loaded for t in tools}
    names = {s.name for s in specs}
    available = [g for g, (_, tools) in GROUPS.items() if g not in loaded and names.intersection(tools)]
    out = [s for s in specs if s.name not in hidden]
    if available:
        out.append(load_spec(available))
    return out


def requested_groups(call: ToolCall) -> List[str]:
    value = call.arguments.get("groups") if isinstance(call.arguments, dict) else None
    if isinstance(value, str):
        value = [value]
    return [str(v).strip().lower() for v in value or [] if isinstance(v, (str, bytes))]
