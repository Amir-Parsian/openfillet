"""The document as rigid bodies for the 3D view's hands-on mode (GET .../physics).

Reads what the 3D view shows into the plain description :func:`openfillet.dynamics.handson.build`
takes: every assembly (and App::Part container) part by part with its joints, as ``simulate_dynamics``
reads it, and every other solid as a part of its own. Each part names the 3D view's objects that show
it, so the page can move them. Runs on the FreeCAD thread and changes nothing in the document.
"""

from __future__ import annotations

from typing import Any, Dict, List

from ..dynamics import handson
from ..tools.fc import document_shape
from .tessellate import _is_mesh, _parts_of


def read_document(ctx: Any, density: float = handson.DEFAULT_DENSITY) -> Dict[str, Any]:
    """{"parts", "joints", "left_out"} of everything shown; parts without a material are weighed at
    ``density`` (kg/m^3)."""
    from ..tools import assembly_api as api
    from ..tools.dynamics_tools import part_data, read_assembly
    from ..tools.io_tools import exportable_objects

    doc = ctx.active_doc()
    parts: List[Dict[str, Any]] = []
    joints: List[Dict[str, Any]] = []
    left_out: List[str] = []
    for obj in exportable_objects(ctx, mesh_format=True):
        if api.is_container(obj):
            model = read_assembly(ctx, obj, density)
            for part in model["parts"]:
                comp = doc.getObject(part["name"])
                part["objects"] = [o.Name for o in _parts_of(comp)] if comp is not None else [part["name"]]
            parts += model["parts"]
            joints += model["joints"]
            left_out += model["without_solid"]
            continue
        shape = None
        if not _is_mesh(obj):
            try:
                shape = document_shape(obj)
            except Exception:
                shape = None
        if shape is None or shape.isNull() or not shape.Solids:
            left_out.append(obj.Label)
            continue
        part = part_data(obj.Name, obj.Label, [(obj, shape)], density)
        part["objects"] = [obj.Name]
        parts.append(part)
    return {"parts": parts, "joints": joints, "left_out": left_out}


def hands_on(ctx: Any) -> Dict[str, Any]:
    """What the page simulates in hands-on mode: bodies, joints and the floor (see ``dynamics.handson``)."""
    return handson.build(read_document(ctx), handson.DEFAULT_DENSITY)
