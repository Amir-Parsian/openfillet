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
    "drawings": ("engineering drawings: views (section, detail, broken), dimensions, tolerances, GD&T, surface "
                 "finish, title block, PDF/SVG/DXF export",
                 ("create_drawing", "add_dimensions", "add_section_view", "add_detail_view", "set_tolerance",
                  "update_drawing", "export_drawing", "get_drawing_info", "add_gdt", "break_view")),
    "assemblies": ("assemblies: parts, joints and limits, interference, bill of materials, motion studies, exploded "
                   "views, parts laid out on a board, multi-body STEP, mass properties, editing and patterning parts",
                   ("create_assembly", "add_part", "add_joint", "check_interference", "bill_of_materials",
                    "edit_joint", "motion_study", "explode_assembly", "import_assembly", "assembly_properties",
                    "edit_part", "pattern_part")),
    "cutting_files": ("1:1 DXF/SVG outlines of a face, section or projection", ("export_2d",)),
    "manufacturing_checks": ("printability (FDM/SLA) and manufacturability (CNC, sheet metal, moulding) checks",
                             ("check_printability", "check_manufacturability")),
    "threads": ("threads on shafts and in existing bores (also Tr and ACME lead screws), thread chamfers and "
                "undercuts; bolt preload, torque and thread engagement", ("thread", "bolt_joint")),
    "standard_parts": ("ISO and inch catalogue parts (screws, nuts, washers, pins, bearings, gears, pulleys, "
                       "sprockets, collars, retaining rings, splines, T-slot profiles), screws into holes (fasten), "
                       "heat-set insert, nut and magnet pockets for 3D printing",
                       ("add_standard_part", "fasten", "hardware_pocket")),
    "meshes": ("imported STL/OBJ/3MF/PLY meshes: repair, convert to a solid, scale and combine",
               ("repair_mesh", "mesh_to_solid", "edit_mesh")),
    "sketch_rework": ("re-attach, offset or trim sketches; suppress or reorder a Body's features, move its tip",
                      ("reattach_sketch", "offset_sketch", "trim_sketch", "reorder_feature", "suppress_feature",
                       "set_tip")),
    "materials": ("assign a material; mass, centre of mass and inertia; look up material properties",
                  ("set_material", "mass_properties", "list_materials")),
    "text_and_logos": ("engraved or embossed text and SVG/DXF logos, on flat faces and cylinders", ("add_text",)),
    "sheet_metal": ("bent sheet metal (flanges, hems, jogs, forms, clinch hardware), flat pattern DXF and press "
                    "brake sheet, unfolding imported bent parts",
                    ("sheet_metal", "unfold_sheet_metal", "export_flat_pattern")),
    "recognition": ("features of imported solids without history (STEP): holes and patterns, fillets, chamfers, "
                    "pockets, slots, bosses, walls, part kind, turned profile, bends, draft; recording holes for "
                    "fasten and drawings",
                    ("recognize_features", "record_recognized_holes")),
    "printing": ("3D printing: design rules, an efficient print plan (orientation, settings, design changes "
                 "with their savings), slicing with the installed slicer: G-code, print time, filament, cost",
                 ("print_guidelines", "plan_print", "slice_for_print", "prepare_print", "split_for_print",
                  "print_test_part", "inspect_gcode")),
    "cam": ("CNC milling and routing toolpaths and G-code (grbl, LinuxCNC, Mach3/4, Marlin, Fanuc, Haas) with machining "
            "time; lathe programs for turned parts; the user's own machines to post for",
            ("generate_toolpaths", "generate_lathe_program", "cnc_machine")),
    # The other analyses are groups of their own: together their definitions would not fit a 32k context
    # window next to two or three other groups (tests/freecad/test_tool_groups_freecad.py).
    "simulation": ("FEA: will a part hold (stress, deflection, safety factor, fatigue, yielding), natural "
                   "frequencies, buckling, thermal stress; heat transfer (how hot a part gets, heat sinks, warming "
                   "up and cooling down); saved studies to rerun",
                   ("analyze_stress", "analyze_heat", "stress_results", "simulation_studies")),
    "assembly_stress": ("FEA of several parts, bonded or in contact; bonded ones also frequencies, buckling, shaking",
                        ("analyze_assembly_stress",)),
    "vibration": ("a part shaken, hit by a shock or dropped", ("analyze_vibration",)),
    "topology": ("topology optimisation: where a part can lose material",
                 ("optimize_topology",)),
    "flow": ("CFD: the flow of air, water or another fluid around a part (drag, lift, wind load) or through one "
             "(pressure drop, how the flow divides), solved with OpenFOAM",
             ("analyze_flow", "flow_results")),
    "dynamics": ("simulating an assembly over time as rigid bodies: gravity, motors, springs, dampers, forces, "
                 "joint limits and friction, gears, a floor and contact; joint forces, motor torque and power, "
                 "loads on a part for a stress analysis",
                 ("simulate_dynamics",)),
    "variants": ("design variants and configurations: parameter tables and sweeps, each checked, measured and "
                 "exported; best variant, goal seek",
                 ("run_variants", "goal_seek")),
    "costing": ("rough manufacturing cost per part, batch or assembly (3D printing, CNC, sheet metal, moulding, "
                "finishes), comparing processes; the shop's own rates",
                ("estimate_cost", "estimate_assembly_cost", "shop_rates")),
    "shaping": ("loft, sweep, draft, split, offset a solid, compression springs",
                ("loft", "sweep", "draft", "split", "offset_solid", "spring")),
    "rendering": ("pictures for show: the appearance library, environments, rendering",
                  ("list_appearances", "set_environment", "render_image")),
    "engineering": ("hand calculations: ISO fits and press fits, tolerance stacks, bearing life, shafts, fatigue "
                    "under repeated loads, keys and keyways, beams, timing belts",
                    ("fit_calc", "tolerance_stack", "bearing_life", "shaft_check", "fatigue_check", "key_check",
                     "beam_calc", "belt_drive")),
}


# Groups that wait for ``load_tools`` with every tool set (see the module's docstring).
ON_REQUEST: Tuple[str, ...] = ("drawings", "assemblies", "standard_parts", "sheet_metal", "printing", "simulation",
                               "threads", "variants", "cam", "costing", "recognition", "engineering", "dynamics",
                               "assembly_stress", "vibration", "topology", "flow", "rendering")


def group_of(tool: str) -> str:
    for name, (_, tools) in GROUPS.items():
        if tool in tools:
            return name
    return ""


def left_out(groups: Iterable[str]) -> List[str]:
    """The tools of every group but ``groups``: what ``openfillet mcp --groups`` does not offer. Tools in no group
    (modelling, measuring, files) always stay."""
    wanted = set(groups)
    kept = {t for g in wanted for t in GROUPS[g][1]}
    return [t for g, (_, tools) in GROUPS.items() if g not in wanted for t in tools if t not in kept]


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
