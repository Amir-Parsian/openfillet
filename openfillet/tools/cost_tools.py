"""``estimate_cost``: a rough price per part and per batch for 3D printing (FDM, SLA), CNC milling and
laser-cut, bent sheet metal. This module measures the part in FreeCAD (volume, area, size, the axis
directions a cutter reaches, the flat pattern's cut length and bends) and :mod:`costing` does the
arithmetic. The user guide is docs/part-cost.md.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from . import costing
from . import materials as mat
from .fc import FreeCADContext, r
from .registry import ToolError, ToolRegistry, array, enum, num, string

DEFAULT_MATERIAL = {"fdm": "PLA", "sla": None, "cnc": "aluminium 6061", "sheet_metal": "steel S235"}
METALS = ("aluminium", "steel", "stainless steel", "copper alloy", "titanium", "cast iron")


def _is_mesh(obj: Any) -> bool:
    return obj.TypeId.startswith("Mesh::") or (hasattr(obj, "Mesh") and not hasattr(obj, "Shape"))


def _geometry(ctx: FreeCADContext, obj) -> Dict[str, Any]:
    """Volume (mm^3), area (mm^2) and bounding box size of the part, as it is placed."""
    if _is_mesh(obj):
        m = obj.Mesh
        bb = m.BoundBox
        vol = abs(m.Volume) if m.isSolid() else 0.0
        if vol <= 0:
            raise ToolError("%s is an open mesh with no volume; repair it (repair_mesh) first" % obj.Label)
        return {"volume": vol, "area": m.Area, "bbox": [bb.XLength, bb.YLength, bb.ZLength], "mesh": True}
    shape = ctx.shape_of(obj)
    if shape is None or shape.isNull() or not shape.Solids:
        raise ToolError("%s has no solid to estimate" % obj.Label)
    bb = shape.BoundBox
    try:
        ob = shape.optimalBoundingBox()
        size = [ob.XLength, ob.YLength, ob.ZLength]
    except Exception:  # pragma: no cover - older OCC
        size = [bb.XLength, bb.YLength, bb.ZLength]
    return {"volume": shape.Volume, "area": shape.Area, "bbox": size, "mesh": False}


def _flat(ctx: FreeCADContext, obj) -> Optional[Tuple[Any, Any, float, List[Dict[str, Any]]]]:
    """(part, flat shape, thickness, bends) when ``obj`` is sheet metal with a flat pattern, else None."""
    from . import sheet_metal as sm
    from .sheet_metal_tools import flat_object, flat_source, stored_description

    try:
        part, unfolded = flat_source(ctx, obj.Name)
    except ToolError:
        return None
    if unfolded is None:
        p = sm.plan(sm.normalize(stored_description(part)))
        flat = flat_object(ctx, part)
        shape = flat.Shape if flat is not None else None
        if shape is None or shape.isNull():
            from .sheet_metal_tools import build

            shape = build(ctx, p).flat
        return part, shape, p.t, [{"angle": b.angle} for b in p.bends]
    from .sheet_metal_unfold import stored

    data = stored(unfolded) or {}
    return part, unfolded.Shape, float(data.get("thickness") or 0.0), list(data.get("bends") or [])


def _material(ctx: FreeCADContext, obj, process: str, a: Dict[str, Any]):
    """(name, density kg/m^3, category, price key, where it came from)."""
    name = a.get("material")
    source = "given"
    density = None
    if not name:
        assigned = mat.object_material(obj)
        if assigned is not None:
            name, density, source = assigned.name, assigned.density, "assigned"
    if not name:
        name = DEFAULT_MATERIAL.get(process)
        source = "assumed"
        if name is None:
            return "standard resin", costing.RESIN_DENSITY, "plastic", None, source
    try:
        res = mat.find_material(name)
    except ToolError:
        if density is None:
            raise
        res = None
    material = res.material if res is not None else None
    if density is None:
        density = res.density
    category = material.category if material is not None else None
    key = material.key if material is not None else None
    return (res.name if res is not None and source != "assigned" else name), density, category, key, source


def _setups(ctx: FreeCADContext, obj) -> Dict[str, Any]:
    from . import dfm
    from .dfm_tools import build_model

    model = build_model(ctx, obj)
    reach = dfm.reachability(model, dfm.AXIS_NAMES)
    stock = model.stock_faces()
    reach = [x for x in reach if x[1] not in stock]  # faces of the raw block need no setup of their own
    if not reach:
        return costing.setup_summary(["+Z"], 0.0)
    chosen = dfm.greedy_cover(reach, dfm.AXIS_NAMES)
    unreachable = sum(1 for x in reach if not x[2]) / float(len(reach))
    return costing.setup_summary(chosen, unreachable)


def _auto_process(ctx: FreeCADContext, obj, a: Dict[str, Any]) -> Tuple[str, str]:
    if _flat(ctx, obj) is not None:
        return "sheet_metal", "it is sheet metal with a flat pattern"
    name = a.get("material")
    category = None
    if name:
        try:
            m = mat.find_material(name).material
            category = m.category if m is not None else None
        except ToolError:
            category = None
    else:
        assigned = mat.object_material(obj)
        if assigned is not None:
            try:
                m = mat.find_material(assigned.name).material
                category = m.category if m is not None else None
            except ToolError:
                category = None
    if category in METALS:
        return "cnc", "its material (%s) is a metal" % category
    return "fdm", "it is not sheet metal and not a metal part"


def estimate(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    obj = ctx.get(a["object"])
    try:
        qs = costing.quantities(a.get("quantities"))
        used = costing.rates(a.get("rates"))
    except ValueError as exc:
        raise ToolError(str(exc))
    currency = (a.get("currency") or "EUR").strip() or "EUR"
    process = a.get("process") or "auto"
    why = None
    if process == "auto":
        process, why = _auto_process(ctx, obj, a)
    name, density, category, key, msource = _material(ctx, obj, process, a)
    price = a.get("price_per_kg")
    if price is None and process != "sla":
        price = costing.price_per_kg(key, category)
        if price is None:
            raise ToolError("no price for %s; give price_per_kg (%s per kg)" % (name, currency))
    if currency != "EUR" and a.get("price_per_kg") is None:
        note_currency = ("the default prices and rates are in EUR; with currency %s give price_per_kg and the rates "
                         "in %s (no exchange rates are applied)" % (currency, currency))
    else:
        note_currency = None

    if process in ("fdm", "sla"):
        g = _geometry(ctx, obj)
        height = g["bbox"][2]
        if process == "fdm":
            out = costing.fdm(g["volume"], g["area"], height, density, float(price), used, qs, currency,
                              a.get("print_time_h"), a.get("filament_g"))
        else:
            if a.get("price_per_kg") is not None:
                used["resin_price"] = float(a["price_per_kg"])
            out = costing.sla(g["volume"], height, used, qs, currency)
        out["details"]["height_mm"] = r(height)
        out["notes"].append("printed as modelled (height %s mm along Z); orientation changes time and supports"
                            % r(height))
    elif process == "cnc":
        g = _geometry(ctx, obj)
        if g["mesh"]:
            raise ToolError("%s is a mesh; convert it to a solid (mesh_to_solid) to estimate milling" % obj.Label)
        mclass = costing.machining_class(category, name)
        out = costing.cnc(g["volume"], g["area"], g["bbox"], density, float(price), mclass, _setups(ctx, obj), used,
                          qs, currency, a.get("machining_time_min"))
    else:
        found = _flat(ctx, obj)
        if found is None:
            raise ToolError("%s has no flat pattern: make it with sheet_metal, or unfold a bent solid with "
                            "unfold_sheet_metal first" % obj.Label)
        part, flat, t, bends = found
        if t <= 0:
            raise ToolError("the flat pattern of %s has no recorded thickness; unfold it again" % part.Label)
        edges = flat.Edges
        wires = sum(len(f.Wires) for f in flat.Faces) or len(flat.Wires)
        cut = sum(e.Length for e in edges)
        bb = flat.BoundBox
        box = sorted([bb.XLength, bb.YLength, bb.ZLength], reverse=True)[:2]
        angles = {round(float(b.get("angle") or 90.0)) for b in bends}
        mclass = costing.machining_class(category, name)
        out = costing.sheet_metal(cut, wires, len(bends), len(angles), box, t, density, float(price), mclass, used, qs,
                                  currency)
        out["details"]["flat_size_mm"] = [r(box[0]), r(box[1])]
    out["object"] = obj.Name
    out["material"] = {"name": name, "density_kg_m3": round(density, 1), "source": msource}
    if price is not None and process != "sla":
        out["material"]["price_per_kg"] = float(price)
        out["material"]["price_source"] = "given" if a.get("price_per_kg") is not None else "table (late 2025)"
    if why:
        out["process_chosen"] = why
    if msource == "assumed":
        out["notes"].append("no material given or assigned: %s assumed" % name)
    if note_currency:
        out["notes"].append(note_currency)
    if not out["notes"]:
        out.pop("notes")
    return out


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "estimate_cost",
        """
        Rough manufacturing cost of a part, per part and per batch (quantities 1, 10, 100 by default),
        with the breakdown: fdm / sla printing (material from volume, supports, machine time; or the
        print time and filament slice_for_print reported), cnc milling (stock = bounding box +
        allowance, removal and finishing time by material, setups from the directions a cutter
        reaches), sheet_metal (laser cut length and pierces from the flat pattern, bends, sheet area).
        auto picks sheet_metal for sheet metal parts, cnc for metal, else fdm. Every rate can be
        changed in 'rates'; the result lists those used. An estimate, not a quote.
        """,
        {
            "object": string("Part to estimate (solid, Body, sheet metal part or mesh for printing)."),
            "process": enum("Manufacturing process.", ["auto"] + costing.PROCESSES, default="auto"),
            "quantities": array({"type": "integer", "minimum": 1}, "Batch sizes (default [1, 10, 100])."),
            "material": string("Material (default: the part's, else PLA / aluminium 6061 / steel S235)."),
            "price_per_kg": num("Material price per kg (default from the table; SLA: resin).", minimum=0),
            "currency": string("Currency label for the numbers (default EUR; no conversion)."),
            "print_time_h": num("FDM: print time in hours from slice_for_print.", minimum=0),
            "filament_g": num("FDM: filament in grams from slice_for_print.", minimum=0),
            "machining_time_min": num("CNC: cutting time in minutes from generate_toolpaths (time_s / 60), "
                                      "replacing the rough removal-rate time.", minimum=0),
            "rates": {"type": "object", "description": "Rates to change (see the result's rates, docs/part-cost.md).",
                      "properties": {k: {"type": "number", "minimum": 0} for k in costing.RATES}},
        },
        required=["object"],
        category="inspect",
    )
    def estimate_cost(ctx: FreeCADContext, a: Dict[str, Any]):
        return estimate(ctx, a)
