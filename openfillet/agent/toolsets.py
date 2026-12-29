"""The lean tool set: fewer tool definitions in every request, more on demand.

Tool definitions are the largest fixed part of each request (about 14k tokens for 50 tools, measured
before later tools were added), and every step of a tool loop sends them again. With
``AgentSettings.tool_set = "lean"`` the specialised groups below are left out until the model asks
for them with ``load_tools``; from the next step on they are in the request for the rest of the
conversation. The groups in ``ON_REQUEST`` are left out that way with the full tool set too: work that
most conversations never need, so that their definitions do not cost every request. A group whose tools already appear in the
conversation is loaded from the start. Loading a group changes the request's prefix once, so the
provider's prompt cache is rebuilt once.
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ..llm.types import Message, ToolCall, ToolSpec

LOAD_TOOL = "load_tools"
TOOL_SETS = ("full", "lean")

# group -> (what it is for, tool names)
GROUPS: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "drawings": ("engineering drawings on a sheet: views, dimensions, section, detail and broken views, tolerances, "
                 "GD&T and surface finish symbols, title block and notes, PDF/SVG/DXF export",
                 ("create_drawing", "add_dimensions", "add_section_view", "add_detail_view", "set_tolerance",
                  "update_drawing", "export_drawing", "get_drawing_info", "add_gdt", "break_view")),
    "assemblies": ("assemblies of several parts: parts, joints and their limits, interference checks, bill of "
                   "materials, motion studies, exploded views, multi-body STEP files as assemblies, mass and inertia, "
                   "editing, replacing and patterning parts",
                   ("create_assembly", "add_part", "add_joint", "check_interference", "bill_of_materials",
                    "edit_joint", "motion_study", "explode_assembly", "import_assembly", "assembly_properties",
                    "edit_part", "pattern_part")),
    "cutting_files": ("1:1 DXF/SVG outlines of a face, section or projection (export_2d)", ("export_2d",)),
    "manufacturing_checks": ("printability (FDM/SLA) and manufacturability (CNC, sheet metal, moulding) checks",
                             ("check_printability", "check_manufacturability")),
    "threads": ("external threads on shafts and pipe ends (also Tr and ACME lead screws), threading an existing "
                "bore (cosmetic or modeled), start chamfers and DIN 76 undercuts; bolt preload, tightening torque "
                "and thread engagement", ("thread", "bolt_joint")),
    "standard_parts": ("catalogue parts from ISO tables (screws, nuts, washers, dowel pins, ball bearings, spur gears, "
                       "racks, T-slot profiles; inch screws, nuts, washers), screws put into drilled holes (fasten) "
                       "and 3D printing pockets for heat-set inserts, nut traps and magnets",
                       ("add_standard_part", "fasten", "hardware_pocket")),
    "meshes": ("imported STL/OBJ/3MF/PLY meshes: repair, convert to an editable solid, scale and combine",
               ("repair_mesh", "mesh_to_solid", "edit_mesh")),
    "sketch_rework": ("rework existing sketches and features: re-attach a sketch to another face, offset or trim "
                      "sketch geometry, reorder a Body's features", ("reattach_sketch", "offset_sketch", "trim_sketch",
                                                                     "reorder_feature")),
    "text_and_logos": ("engraved or embossed text (part numbers, labels; flat faces and cylinders) and logos "
                       "from SVG/DXF files", ("add_text",)),
    "sheet_metal": ("bent sheet metal parts (brackets, enclosures, covers) with flanges, hems and jogs, their flat "
                    "pattern DXF with bend lines, and unfolding imported bent parts",
                    ("sheet_metal", "unfold_sheet_metal", "export_flat_pattern")),
    "recognition": ("features of imported solids without history (STEP): holes with standard sizes and patterns, "
                    "fillets, chamfers, pockets, slots, bosses, thin walls, part kind and stock, turned profile, "
                    "sheet metal bends, draft and undercuts, mating holes; recording the holes for fasten and drawings",
                    ("recognize_features", "record_recognized_holes")),
    "printing": ("slice for a 3D printer with the installed slicer: G-code, print time, filament and cost",
                 ("slice_for_print",)),
    "cam": ("CNC milling and routing toolpaths: facing, pockets, drilling, profiles with tabs, G-code for "
            "grbl, LinuxCNC, Mach3/4 or Marlin, with machining time", ("generate_toolpaths",)),
    "simulation": ("structural FEA: will a part hold under loads (stress, deflection, safety factor)",
                   ("analyze_stress", "stress_results")),
    "variants": ("design variants / configurations: run a table of parameter sets or a sweep, check, measure "
                 "and export each, stored in the document; limits, best variant, goal seek",
                 ("run_variants", "goal_seek")),
    "costing": ("rough manufacturing cost per part and per batch (3D printing in plastic or metal, CNC milling and "
                "turning, sheet metal and plate, injection moulding, finishes), with the breakdown; compare "
                "processes; cost a whole assembly with its bought parts; the shop's own rates and prices",
                ("estimate_cost", "estimate_assembly_cost", "shop_rates")),
    "shaping": ("draft, split, offset a solid, compression springs",
                ("draft", "split", "offset_solid", "spring")),
    "engineering": ("hand calculations: ISO fits and press fits, tolerance stacks, bearing life, shafts, keys and "
                    "keyways, beams, timing belts",
                    ("fit_calc", "tolerance_stack", "bearing_life", "shaft_check", "key_check", "beam_calc",
                     "belt_drive")),
}


# Groups that wait for ``load_tools`` with every tool set (see the module's docstring).
ON_REQUEST: Tuple[str, ...] = ("drawings", "assemblies", "standard_parts", "sheet_metal", "printing", "simulation",
                               "threads", "variants", "cam", "costing", "recognition", "engineering")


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


def lean_specs(specs: List[ToolSpec], loaded: Set[str], groups: Optional[Iterable[str]] = None) -> List[ToolSpec]:
    """``specs`` without the tools of groups that are not loaded, plus ``load_tools`` for those.
    ``groups`` limits that to some groups (``ON_REQUEST`` with the full tool set); all by default."""
    deferred = [g for g in (GROUPS if groups is None else groups) if g in GROUPS and g not in loaded]
    hidden = {t for g in deferred for t in GROUPS[g][1]}
    names = {s.name for s in specs}
    available = [g for g in deferred if names.intersection(GROUPS[g][1])]
    out = [s for s in specs if s.name not in hidden]
    if available:
        out.append(load_spec(available))
    return out


def requested_groups(call: ToolCall) -> List[str]:
    value = call.arguments.get("groups") if isinstance(call.arguments, dict) else None
    if isinstance(value, str):
        value = [value]
    return [str(v).strip().lower() for v in value or [] if isinstance(v, (str, bytes))]
