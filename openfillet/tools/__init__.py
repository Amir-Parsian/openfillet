"""CAD tools exposed to the model."""

from __future__ import annotations

from .registry import Tool, ToolContext, ToolError, ToolOutput, ToolRegistry

_MODULES = (
    "document_tools",
    "sketch_tools",
    "sketch_edit_tools",
    "feature_tools",
    "modeling_tools",
    "hole_tools",
    "thread_tools",
    "standard_parts",
    "print_pockets",
    "text_tools",
    "sheet_metal_tools",
    "recognition_tools",
    "variant_tools",
    "inspect_tools",
    "dfm_tools",
    "material_tools",
    "view_tools",
    "render_tools",
    "io_tools",
    "mesh_tools",
    "drawing_tools",
    "drawing_gdt_tools",
    "drawing_break_tools",
    "assembly_tools",
    "assembly_motion",
    "assembly_import",
    "assembly_more",
    "dynamics_tools",
    "python_tools",
    "print_tools",
    "print_prep",
    "fem_tools",
    "vibration_tools",
    "heat_tools",
    "fem_assembly_tools",
    "topology_tools",
    "cfd_tools",
    "cam_tools",
    "cnc_machine_tools",
    "cost_tools",
    "bolt_calc",
    "modeling_extra",
    "engineering_calc",
    "fatigue",
    "studies",
    "requirements_tools",
    "redesign_tools",
)


def build_registry(disabled=()) -> ToolRegistry:
    """Registry with every built-in FreeCAD tool (FreeCAD is only imported when a tool runs)."""
    import importlib

    reg = ToolRegistry()
    for name in _MODULES:
        importlib.import_module("%s.%s" % (__name__, name)).register(reg)
    for name in disabled:
        reg.remove(name)
    return reg


__all__ = ["Tool", "ToolContext", "ToolError", "ToolOutput", "ToolRegistry", "build_registry"]
