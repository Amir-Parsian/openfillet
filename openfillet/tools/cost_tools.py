"""``estimate_cost``: a rough price per part and per batch for 3D printing (FDM, SLA), CNC milling and
turning, laser-cut, bent sheet metal and injection moulding. This module measures the part in FreeCAD
(volume, area, size, the axis directions a cutter reaches, the turning axis, the flat pattern's cut
length and bends) and :mod:`costing` does the arithmetic. The user guide is docs/part-cost.md.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from . import costing
from . import materials as mat
from .fc import FreeCADContext, r
from .registry import ToolError, ToolRegistry, array, boolean, enum, num, string

DEFAULT_MATERIAL = {"fdm": "PLA", "sla": None, "metal_printing": "stainless steel 316", "cnc": "aluminium 6061",
                    "cnc_turning": "aluminium 6061", "sheet_metal": "steel S235", "injection_molding": "ABS"}
METALS = costing.METAL_CATEGORIES


def _is_mesh(obj: Any) -> bool:
    return obj.TypeId.startswith("Mesh::") or (hasattr(obj, "Mesh") and not hasattr(obj, "Shape"))


def _fingerprint(ctx: FreeCADContext, obj) -> Tuple:
    if _is_mesh(obj):
        m = obj.Mesh
        return ("mesh", round(m.Volume, 3), round(m.Area, 3), m.CountFacets)
    s = ctx.shape_of(obj)
    bb = s.BoundBox
    return ("shape", round(s.Volume, 3), round(s.Area, 3), len(s.Faces),
            tuple(round(x, 3) for x in (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)))


def remember(ctx: FreeCADContext, obj, **values: Any) -> None:
    """Keep a process result for the part (slice_for_print's print time and filament, generate_toolpaths'
    and generate_lathe_program's cutting time) for this session, so estimate_cost uses it while the part's shape is unchanged."""
    try:
        fp = _fingerprint(ctx, obj)
        key = (obj.Document.Name, obj.Name)
        store = ctx.__dict__.setdefault("_cost_inputs", {})
    except Exception:  # a part with no shape or document: nothing to key on
        return
    entry = store.get(key) or {}
    if entry.get("_fp") != fp:
        entry = {"_fp": fp}
    entry.update(values)
    store[key] = entry


def recall(ctx: FreeCADContext, obj) -> Dict[str, Any]:
    """What :func:`remember` kept for the part, if its shape is still the same."""
    try:
        entry = ctx.__dict__.get("_cost_inputs", {}).get((obj.Document.Name, obj.Name))
    except Exception:
        return {}
    if not entry:
        return {}
    try:
        same = entry.get("_fp") == _fingerprint(ctx, obj)
    except Exception:  # pragma: no cover
        same = False
    return {k: v for k, v in entry.items() if k != "_fp"} if same else {}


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
    if part.Document is not obj.Document:  # a part linked from another document: a namesake was found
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


def _sheet_description(part) -> Optional[Dict[str, Any]]:
    from .sheet_metal_tools import stored_description

    return stored_description(part)


PLATE_MAX_T = 25.0  # mm: thicker plates are sawn, waterjet cut or milled, not laser cut
PLATE_RATIO = 0.25  # thickness at most this share of the plate's shorter side: else it is a block


def _plate(ctx: FreeCADContext, obj) -> Optional[Tuple[Any, float]]:
    """(face, thickness) when the part is a flat plate a laser cuts from plate without a flat pattern: one
    solid of constant thickness, every face either flat across the thickness or running straight through
    it (outline and holes cut square), at most PLATE_MAX_T thick and PLATE_RATIO of its shorter side.
    None otherwise."""
    if _is_mesh(obj):
        return None
    shape = ctx.shape_of(obj)
    if shape is None or shape.isNull() or len(shape.Solids) != 1:
        return None
    planes = [f for f in shape.Faces if type(f.Surface).__name__ == "Plane"]
    if not planes:
        return None
    top = max(planes, key=lambda f: f.Area)
    n = top.Surface.Axis
    n.normalize()
    heights = [v.Point.dot(n) for v in shape.Vertexes]
    if not heights:
        return None
    t = max(heights) - min(heights)
    if t <= 0 or abs(shape.Volume - top.Area * t) > 1e-3 * shape.Volume + 1e-6:
        return None
    try:
        bb = top.optimalBoundingBox()
    except Exception:  # pragma: no cover - older OCC
        bb = top.BoundBox
    side = sorted([bb.XLength, bb.YLength, bb.ZLength], reverse=True)[1]
    if t > PLATE_MAX_T or t > PLATE_RATIO * side:
        return None
    for f in shape.Faces:
        u0, u1, v0, v1 = f.ParameterRange
        for fu, fv in ((0.5, 0.5), (0.1, 0.9), (0.9, 0.1)):
            try:
                c = abs(f.normalAt(u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)).dot(n))
            except Exception:
                return None
            if 1e-6 < c < 1 - 1e-6:  # slanted: a chamfer, countersink or draft is not cut square
                return None
    return top, t


def _material(ctx: FreeCADContext, obj, process: str, a: Dict[str, Any]):
    """(name, density kg/m^3, category, price key, where it came from)."""
    if process == "sla":  # always resin; its price is resin_price (or price_per_kg)
        return "standard resin", costing.RESIN_DENSITY, "plastic", None, "assumed"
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


def _vec(v) -> Tuple[float, float, float]:
    return (float(v.x), float(v.y), float(v.z))


def _face_info(face) -> Dict[str, Any]:
    """A face as :func:`turning.analyse` reads it."""
    s = face.Surface
    name = type(s).__name__
    info: Dict[str, Any] = {"area": face.Area, "kind": "other", "edges": [e.hashCode() for e in face.Edges]}
    if name in ("Cylinder", "Cone", "Toroid"):
        info.update(kind={"Cylinder": "cylinder", "Cone": "cone", "Toroid": "torus"}[name], axis=_vec(s.Axis),
                    center=_vec(s.Center))
    elif name == "SurfaceOfRevolution":
        info.update(kind="revolution", axis=_vec(s.Direction), center=_vec(s.Location))
    elif name == "Sphere":
        info.update(kind="sphere", center=_vec(s.Center))
    elif name == "Plane":
        circles = []
        other = False
        for e in face.OuterWire.Edges:  # holes inside a faced end are features of their own
            c = e.Curve
            if type(c).__name__ == "Circle":
                circles.append((_vec(c.Center), _vec(c.Axis)))
            else:
                other = True
        info.update(kind="plane", axis=_vec(s.Axis), circles=circles, other_edges=other)
    return info


def _turned(ctx: FreeCADContext, obj) -> Optional[Dict[str, Any]]:
    """The part's best turning axis (:func:`turning.analyse`), with its length along the axis and its
    largest diameter about it; None for a mesh or a part with no solid."""
    from . import turning

    if _is_mesh(obj):
        return None
    shape = ctx.shape_of(obj)
    if shape is None or shape.isNull() or not shape.Solids:
        return None
    tol = max(1e-4, 1e-5 * shape.BoundBox.DiagonalLength)
    out = turning.analyse([_face_info(f) for f in shape.Faces], tol)
    if "direction" not in out:
        return out
    App = ctx.App
    p, d = out["point"], out["direction"]
    m = App.Placement(App.Vector(), App.Rotation(App.Vector(*d), App.Vector(0, 0, 1))).multiply(
        App.Placement(App.Vector(-p[0], -p[1], -p[2]), App.Rotation()))
    local = shape.copy()
    local.transformShape(m.toMatrix())
    try:
        bb = local.optimalBoundingBox()
    except Exception:  # pragma: no cover - older OCC
        bb = local.BoundBox
    radius = max(-bb.XMin, bb.XMax, -bb.YMin, bb.YMax,
                 max([(v.Point.x ** 2 + v.Point.y ** 2) ** 0.5 for v in local.Vertexes] or [0.0]))
    out["length"] = bb.ZLength
    out["diameter"] = 2.0 * radius
    return out


def _holes(ctx: FreeCADContext, obj, mclass: str, used: Dict[str, float]) -> Optional[Dict[str, Any]]:
    """Drilling and tapping time from the holes recognize_features finds, the threads from the hole and
    thread tools' records; None when the part has no holes or cannot be read."""
    from .drawing_geometry import hole_metadata
    from .recognition_tools import recognize

    shape = ctx.shape_of(obj)
    try:
        found = recognize(ctx.App, shape, assume_tapped=False)
    except Exception:  # several solids, too many faces: no drilling time, the rates' average applies
        return None
    groups = []
    for row in found.get("holes") or []:
        hs = row.get("_holes") or []
        depth = row.get("depth") if not row["through"] else (hs[0].length if hs else None)
        if not depth:
            continue
        groups.append({"count": row["count"], "diameter": row["diameter"], "depth": float(depth),
                       "head": bool(row.get("head"))})
    if not groups:
        return None
    try:
        tapped = sum(len(e["positions"]) for e in hole_metadata(ctx, [obj]) if e.get("kind") == "tapped")
    except Exception:
        tapped = 0
    return costing.drilling(groups, tapped, mclass, used)


def _area(ctx: FreeCADContext, obj) -> float:
    """The surface to finish, mm^2: the solid's area (a flat pattern: both sides)."""
    if _is_mesh(obj):
        return obj.Mesh.Area
    shape = ctx.shape_of(obj)
    return shape.Area if shape.Solids else 2.0 * shape.Area


def _not_turned(obj, t: Optional[Dict[str, Any]]) -> str:
    from . import turning

    share = int(100 * (t or {}).get("share", 0.0))
    return ("%s is not a turned part: %d %% of its surface is turned about one axis (a lathe part has %d %% or "
            "more); estimate it as cnc" % (obj.Label, share, int(100 * turning.TURNED_SHARE)))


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
        plate = _plate(ctx, obj)
        if plate is not None:
            return "sheet_metal", ("its material (%s) is a metal and it is a flat plate %s mm thick, laser cut"
                                   % (category, costing._fmt(plate[1])))
        t = _turned(ctx, obj)
        if t and t["turned"]:
            return "cnc_turning", ("its material (%s) is a metal and %d %% of its surface is turned about one axis"
                                   % (category, int(100 * t["share"])))
        return "cnc", "its material (%s) is a metal" % category
    return "fdm", "it is not sheet metal and not a metal part"


def _category(ctx: FreeCADContext, obj, a: Dict[str, Any]) -> Optional[str]:
    """The material category of the given or assigned material, None if there is none."""
    name = a.get("material")
    if not name:
        assigned = mat.object_material(obj)
        name = assigned.name if assigned is not None else None
    if not name:
        return None
    try:
        m = mat.find_material(name).material
    except ToolError:
        if a.get("material"):
            raise
        return None
    return m.category if m is not None else None


def compare(ctx: FreeCADContext, obj, a: Dict[str, Any]) -> Dict[str, Any]:
    """Every process that suits the part's material, ranked by the price per part at each quantity."""
    category = _category(ctx, obj, a)
    named = bool(a.get("material")) or mat.object_material(obj) is not None
    if a.get("price_per_kg") is not None and not named:
        raise ToolError("with process compare, give the material that price_per_kg is for (each process "
                        "otherwise uses its usual material)")
    plate = _plate(ctx, obj)
    flat = _flat(ctx, obj) is not None or plate is not None
    procs, skipped = costing.compare_plan(category if named else None, flat)
    if not a.get("quantities") and "injection_molding" in procs:
        a = dict(a, quantities=costing.COMPARE_QUANTITIES)
    results: Dict[str, Dict[str, Any]] = {}
    for proc in procs:
        b = dict(a, process=proc)
        if proc == "sla":
            b.pop("price_per_kg", None)
        try:
            results[proc] = estimate(ctx, b, obj)
        except ToolError as exc:
            skipped.append({"process": proc, "reason": str(exc)})
    if not results:
        raise ToolError("no process could be estimated for %s: %s"
                        % (obj.Label, "; ".join("%s: %s" % (s["process"], s["reason"]) for s in skipped)))
    any_result = next(iter(results.values()))
    qs = [b["quantity"] for b in any_result["batches"]]
    out: Dict[str, Any] = {
        "estimate_only": costing.DISCLAIMER, "object": obj.Name, "currency": any_result["currency"],
        "comparison": costing.rank(results, qs),
        "processes": {proc: {k: res[k] for k in ("material", "per_part_costs", "per_batch_costs", "batches", "notes")
                             if k in res} for proc, res in results.items()},
    }
    if "injection_molding" in results:
        out["molding_break_even"] = costing.break_even(results)
        out["processes"]["injection_molding"]["mould_cost"] = results["injection_molding"]["details"]["mould_cost"]
    if skipped:
        out["skipped"] = skipped
    if not named:
        out["note"] = ("no material given or assigned: each process uses its usual material (PLA, standard resin, "
                       "aluminium 6061, steel S235, ABS), so this compares processes and materials together")
    return out


def _molding_geometry(ctx: FreeCADContext, obj, pull: str) -> Dict[str, Any]:
    """What the mould and the cycle depend on: projected area and footprint along ``pull``, the face count,
    the nominal wall, and the side actions undercuts need."""
    from . import dfm
    from .dfm_tools import build_model

    model = build_model(ctx, obj)
    m = model.mesh
    u = dfm.AXES[pull]
    opp = ("-" if pull[0] == "+" else "+") + pull[1]
    projected = 0.0
    for tris in m.faces.values():
        for t in tris:
            c = dfm.dot(m.normal[t], u)
            if c > 0:
                projected += m.area[t] * c
    w, d, _ = dfm.footprint(model, u)
    walls = sorted(dfm.walls_only(dfm.wall_thickness(model)))
    if walls:
        wall = walls[len(walls) // 2]  # the nominal wall; check_manufacturability reports uneven walls
    else:
        lo, hi = m.bbox
        wall = min(hi[i] - lo[i] for i in range(3)) / 2.0
    # undercuts: faces the two mould halves do not reach (5 % of a face or more, as check_manufacturability)
    reach = dfm.reachability(model, dfm.AXIS_NAMES)
    per_face: Dict[int, List[Any]] = {}
    count: Dict[int, int] = {}
    for p, f, dirs in reach:
        count[f] = count.get(f, 0) + 1
        if pull not in dirs and opp not in dirs:
            per_face.setdefault(f, []).append((p, f, [x for x in dirs if x not in (pull, opp)]))
    under = [x for f, xs in per_face.items() if len(xs) >= 0.05 * count[f] for x in xs]
    sideways = [x for x in under if x[2]]
    sides = len(dfm.greedy_cover(sideways, [x for x in dfm.AXIS_NAMES if x not in (pull, opp)])) if sideways else 0
    faces = len(model.faces) or len(m.faces)
    return {"projected": projected, "footprint": (w, d), "faces": faces, "wall": wall,
            "side_actions": sides, "internal": len(sideways) < len(under), "mesh": model.is_mesh}


def load_shop(ctx: FreeCADContext) -> Dict[str, Any]:
    """The project's shop rates file (costing.SHOP_FILE), checked; {} when there is none."""
    import json
    import os

    from .io_tools import resolve_path

    try:
        path = resolve_path(ctx, costing.SHOP_FILE)
    except ToolError:
        return {}
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = costing.shop(json.load(fh))
    except (ValueError, OSError) as exc:
        raise ToolError("%s: %s; fix it with shop_rates, or remove the file" % (costing.SHOP_FILE, exc))
    data["path"] = path
    return data


def _shop_price(shop: Dict[str, Any], name: str, key: Optional[str]) -> Optional[float]:
    for given, price in (shop.get("prices_per_kg") or {}).items():
        if given.lower() == (name or "").lower():
            return price
        try:
            m = mat.find_material(given).material
        except ToolError:
            continue
        if m is not None and key and m.key == key:
            return price
    return None


def _setup(ctx: FreeCADContext, a: Dict[str, Any]) -> Tuple[Dict[str, Any], List[int], Dict[str, float], str]:
    """(shop file, quantities, rates, currency): the call's values over the shop's over the defaults."""
    shop = load_shop(ctx)
    merged = dict(shop.get("rates") or {})
    merged.update(a.get("rates") or {})
    try:
        qs = costing.quantities(a.get("quantities"))
        used = costing.rates(merged)
    except ValueError as exc:
        raise ToolError(str(exc))
    currency = (a.get("currency") or shop.get("currency") or "EUR").strip() or "EUR"
    return shop, qs, used, currency


def estimate(ctx: FreeCADContext, a: Dict[str, Any], obj=None) -> Dict[str, Any]:
    obj = obj if obj is not None else ctx.get(a["object"])
    shop, qs, used, currency = _setup(ctx, a)
    process = a.get("process") or "auto"
    if process == "compare":
        return compare(ctx, obj, a)
    if process == "injection_molding" and not a.get("quantities"):
        qs = list(costing.MOLDING_QUANTITIES)
    why = None
    if process == "auto":
        process, why = _auto_process(ctx, obj, a)
    name, density, category, key, msource = _material(ctx, obj, process, a)
    price = a.get("price_per_kg")
    price_source = "given" if price is not None else "table (late 2025)"
    if price is None and process != "sla":
        price = _shop_price(shop, name, key)
        if price is not None:
            price_source = costing.SHOP_FILE
    if process == "injection_molding" and (category or "plastic") != "plastic":
        raise ToolError("injection moulding is for plastics, and %s is %s (die casting is not modelled)"
                        % (name, category))
    typical = None
    if price is None and process == "injection_molding":
        price = costing.pellet_price(key)
        if key and key not in costing.PELLET_PRICE_PER_KG:  # a library plastic without a pellet price
            price_source = "table, typical moulding plastic (late 2025)"
            typical = ("no pellet price for %s in the table: the price of a commodity moulding plastic was used "
                       "(%s %s per kg). Give price_per_kg for a better estimate"
                       % (name, costing._fmt(price), currency))
    if process == "metal_printing":
        if category not in METALS:
            raise ToolError("metal printing is for metals, and %s is %s" % (name, category or "not a metal"))
        if price is None:
            price = costing.powder_price(key, category)
    if process in ("cnc", "cnc_turning") and category in costing.NOT_MACHINED:
        raise ToolError("%s cannot be estimated as %s: %s" % (name, process, costing.NOT_MACHINED[category]))
    if price is None and process != "sla":
        price = costing.price_per_kg(key, category)
        if price is None:
            raise ToolError("no price for %s; give price_per_kg (%s per kg)" % (name, currency))
        if category and key not in costing.PRICE_PER_KG:
            price_source = "table, typical for %s (late 2025)" % category
            typical = ("no price for %s in the table: the typical price of %s was used (%s %s per kg). Give "
                       "price_per_kg for a better estimate" % (name, category, costing._fmt(price), currency))
    if currency != "EUR" and price_source.startswith("table"):
        note_currency = ("the default prices and rates are in EUR; with currency %s give price_per_kg and the rates "
                         "in %s (no exchange rates are applied)" % (currency, currency))
    else:
        note_currency = None

    if process in ("fdm", "sla"):
        g = _geometry(ctx, obj)
        height = g["bbox"][2]
        if process == "fdm":
            pt, fg = a.get("print_time_h"), a.get("filament_g")
            kept = recall(ctx, obj) if pt is None and fg is None else {}
            if kept.get("print_time_h") is not None:
                pt, fg = kept["print_time_h"], kept.get("filament_g")
            out = costing.fdm(g["volume"], g["area"], height, density, float(price), used, qs, currency, pt, fg)
            if kept.get("print_time_h") is not None:
                out["details"]["basis"] = "slicer (the last slice_for_print of this shape)"
                out["notes"].append("print time and filament from the last slice_for_print of this part (%s); "
                                    "slice again after changing the settings" % kept.get("sliced_with", "slicer"))
        else:
            if a.get("price_per_kg") is not None:
                used["resin_price"] = float(a["price_per_kg"])
            out = costing.sla(g["volume"], height, used, qs, currency)
        out["details"]["height_mm"] = r(height)
        out["notes"].append("printed as modelled (height %s mm along Z); orientation changes time and supports"
                            % r(height))
    elif process == "metal_printing":
        g = _geometry(ctx, obj)
        out = costing.metal_print(g["volume"], g["bbox"][2], density, float(price), used, qs, currency)
        out["details"]["height_mm"] = r(g["bbox"][2])
        out["notes"].append("printed as modelled (height %s mm along Z)" % r(g["bbox"][2]))
    elif process == "injection_molding":
        pull = a.get("pull_direction") or "+Z"
        g = _geometry(ctx, obj)
        mg = _molding_geometry(ctx, obj, pull)
        out = costing.molding(g["volume"], mg["projected"], mg["footprint"], mg["faces"], mg["wall"],
                              mg["side_actions"], density, float(price), used, qs, currency, mg["internal"])
        out["details"]["pull_direction"] = pull
        if mg["mesh"]:
            out["notes"].append("a mesh has no faces to count, so the mould's complexity is a guess; use a solid")
    elif process == "cnc":
        g = _geometry(ctx, obj)
        if g["mesh"]:
            raise ToolError("%s is a mesh; convert it to a solid (mesh_to_solid) to estimate milling" % obj.Label)
        mclass = costing.machining_class(category, name)
        mt = a.get("machining_time_min")
        kept = recall(ctx, obj) if mt is None else {}
        if kept.get("machining_time_min") is not None:
            mt = kept["machining_time_min"]
        out = costing.cnc(g["volume"], g["area"], g["bbox"], density, float(price), mclass, _setups(ctx, obj), used,
                          qs, currency, mt, _holes(ctx, obj, mclass, used))
        if kept.get("machining_time_min") is not None:
            out["notes"].append("cutting time from the last generate_toolpaths of this part")
    elif process == "cnc_turning":
        g = _geometry(ctx, obj)
        if g["mesh"]:
            raise ToolError("%s is a mesh; convert it to a solid (mesh_to_solid) to estimate turning" % obj.Label)
        t = _turned(ctx, obj)
        if not t or not t["turned"]:
            raise ToolError(_not_turned(obj, t))
        mclass = costing.machining_class(category, name)
        kept = recall(ctx, obj)
        out = costing.turning(g["volume"], t["length"], t["diameter"], t["turned_area"], t["other_area"],
                              t["features"], density, float(price), mclass, used, qs, currency, t["share"],
                              kept.get("turning_time_min"))
        if kept.get("turning_time_min") is not None:
            out["notes"].append("turning time from the last generate_lathe_program of this part")
        out["details"]["axis"] = [r(x) for x in t["direction"]]
    else:
        found = _flat(ctx, obj)
        plate = _plate(ctx, obj) if found is None else None
        if found is None and plate is None:
            raise ToolError("%s has no flat pattern and is not a flat plate (constant thickness, cut square, at "
                            "most %s mm thick): make it with sheet_metal, unfold a bent solid with unfold_sheet_metal "
                            "first, or mill it (cnc)" % (obj.Label, costing._fmt(PLATE_MAX_T)))
        if found is None:
            found = (obj, plate[0], plate[1], [])
        part, flat, t, bends = found
        if t <= 0:
            raise ToolError("the flat pattern of %s has no recorded thickness; unfold it again" % part.Label)
        edges = flat.Edges
        wires = sum(len(f.Wires) for f in flat.Faces) or len(flat.Wires)
        cut = sum(e.Length for e in edges)
        try:
            bb = flat.optimalBoundingBox()
        except Exception:  # pragma: no cover - older OCC
            bb = flat.BoundBox
        box = sorted([bb.XLength, bb.YLength, bb.ZLength], reverse=True)[:2]
        angles = {round(float(b.get("angle") or 90.0)) for b in bends}
        mclass = costing.machining_class(category, name)
        out = costing.sheet_metal(cut, wires, len(bends), len(angles), box, t, density, float(price), mclass, used, qs,
                                  currency)
        out["details"]["flat_size_mm"] = [r(box[0]), r(box[1])]
        desc = _sheet_description(part)
        if desc:
            from .sheet_metal_forms import counts

            costing.sheet_extras(out, *counts(desc), r=used, qs=qs)
        if plate is not None:
            out["details"]["cut_from"] = "plate"
            out["notes"].append("a flat plate %s mm thick, laser cut from plate (no flat pattern needed); holes are "
                                "cut, not drilled or tapped" % costing._fmt(t))
    if a.get("finish") and a["finish"] != "none":
        try:
            costing.finish(out, a["finish"], _area(ctx, obj), category or ("plastic" if process == "sla" else None),
                           qs, a.get("finish_price_per_dm2"), a.get("finish_setup"))
        except ValueError as exc:
            raise ToolError(str(exc))
    costing.markup(out, used["markup_percent"], qs)
    out["object"] = obj.Name
    out["material"] = {"name": name, "density_kg_m3": round(density, 1), "source": msource}
    if price is not None and process != "sla":
        out["material"]["price_per_kg"] = float(price)
        out["material"]["price_source"] = price_source
    if shop:
        out["shop_rates"] = costing.SHOP_FILE
    if why:
        out["process_chosen"] = why
    if msource == "assumed":
        out["notes"].append("no material given or assigned: %s assumed" % name)
    if typical:
        out["notes"].append(typical)
    if note_currency:
        out["notes"].append(note_currency)
    if not out["notes"]:
        out.pop("notes")
    return out


def _lookup(table: Dict[str, Any], keys: List[Optional[str]]) -> Any:
    for k in keys:
        if k and k in table:
            return table[k]
    return None


def _nest_sheets(lines: List[Dict[str, Any]], used: Dict[str, float], qs: List[int]) -> List[Dict[str, Any]]:
    """Nest the sheet metal parts of the same material and thickness together on stock sheets, for each batch
    of assemblies, and charge the sheet that takes instead of each part's own rectangle plus scrap: the
    difference goes to the parts' batch totals, shared by their flat area."""
    groups: Dict[Tuple[str, float], List[Dict[str, Any]]] = {}
    for line in lines:
        sheet = line.pop("_sheet", None)
        if sheet:
            line["_nest"] = sheet
            groups.setdefault((line["material"], sheet["t"]), []).append(line)
    out = []
    for (material, t), group in groups.items():
        per_mm2 = group[0]["_nest"]["per_mm2"] / (1 + used["nesting_scrap_percent"] / 100.0)  # the bare sheet
        rows = []
        for n in qs:
            rects = []
            for line in group:
                rects += [tuple(line["_nest"]["box"])] * (line["quantity"] * n)
            try:
                nested = costing.nest(rects, used["sheet_width"], used["sheet_length"], used["nest_gap"])
            except ValueError as exc:
                raise ToolError(str(exc))
            charged = nested["charged_mm2"] * per_mm2
            before = sum(line["_nest"]["material"] * line["quantity"] * n for line in group)
            areas = [line["_nest"]["box"][0] * line["_nest"]["box"][1] * line["quantity"] for line in group]
            for line, area in zip(group, areas):
                line["totals"][n * line["quantity"]] += (charged - before) * area / sum(areas)
            rows.append(dict(nested, assemblies=n, sheet_cost=round(charged, 2),
                             instead_of=round(before, 2)))
        out.append({"material": material, "thickness_mm": t, "parts": [line["label"] for line in group],
                    "sheet_mm": [used["sheet_width"], used["sheet_length"]], "batches": rows})
    for line in lines:
        line.pop("_nest", None)
    return out


def estimate_assembly(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    """Every part of an assembly: made parts by estimate (at quantity x the batch of assemblies), standard
    parts bought at a unit price, plus the labour to fit them."""
    from . import standard_parts
    from .assembly_tools import bom_rows, find_assembly

    asm = find_assembly(ctx, a.get("assembly"))
    shop, qs, used, currency = _setup(ctx, a)
    processes = {x["part"]: x["process"] for x in a.get("processes") or []}
    prices = {x["part"]: float(x["unit_price"]) for x in a.get("prices") or []}
    known = set()
    targets: List[Any] = []
    rows = bom_rows(asm, True, targets)
    lines: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    labour = 0.0
    for row, obj in zip(rows, targets):
        keys = [row["label"], row["name"], row.get("designation")]
        known.update(k for k in keys if k)
        q = int(row["quantity"])
        line: Dict[str, Any] = {"item": row["item"], "label": row["label"], "quantity": q}
        if row.get("type") == "assembly":
            skipped.append({"label": row["label"], "reason": "a sub-assembly that could not be opened up"})
            continue
        spec = standard_parts.stored_spec(obj)
        kind = spec.get("type") if spec else None
        price = _lookup(prices, keys)
        if price is not None or spec:
            unit = price if price is not None else costing.bought_price(spec, row.get("material", ""))
            if unit is None:
                skipped.append({"label": row["label"], "reason": "no price rule for this standard part; give its "
                                                                 "unit price in prices"})
                continue
            line.update({"kind": "bought", "unit_price": unit,
                         "price_source": "given" if price is not None else "rule (docs/part-cost.md)"})
            if price is None:  # rule prices fall with the quantity bought; a given price is taken as it is
                line["unit_prices"] = {n: round(unit * costing.price_break(kind, n * q), 4) for n in qs}
            if row.get("designation"):
                line["designation"] = row["designation"]
        else:
            b: Dict[str, Any] = {"process": _lookup(processes, keys) or "auto",
                                 "rates": dict(a.get("rates") or {}, markup_percent=0),  # on the totals below
                                 "currency": currency, "quantities": sorted({n * q for n in qs})}
            if row.get("material"):
                b["material"] = row["material"]
            if b["process"] == "compare":
                raise ToolError("processes: give one process per part (compare a part with estimate_cost)")
            try:
                res = estimate(ctx, b, obj)
            except ToolError as exc:
                skipped.append({"label": row["label"], "reason": str(exc)})
                continue
            line.update({"kind": "made", "process": res["process"], "material": res["material"]["name"],
                         "per_part_costs": res["per_part_costs"], "per_batch_costs": res["per_batch_costs"],
                         "totals": {x["quantity"]: x["total"] for x in res["batches"]}})
            if res.get("notes"):
                line["notes"] = res["notes"]
            d = res.get("details") or {}
            if res["process"] == "sheet_metal" and d.get("sheet_area_mm2"):
                line["_sheet"] = {"box": d["flat_size_mm"], "t": d["thickness_mm"],
                                  "per_mm2": res["per_part_costs"]["material"] / d["sheet_area_mm2"],
                                  "material": res["per_part_costs"]["material"]}
        labour += costing.fit_seconds(used, kind) * q
        lines.append(line)
    unused = sorted(k for k in list(processes) + list(prices) if k not in known)
    if unused:
        raise ToolError("not parts of %s: %s. Parts: %s" % (asm.Label, ", ".join(unused),
                                                            ", ".join(row["label"] for row in rows)))
    if not lines:
        raise ToolError("nothing in %s could be estimated: %s" % (asm.Label, "; ".join(
            "%s: %s" % (s["label"], s["reason"]) for s in skipped) or "it has no parts"))
    nesting = _nest_sheets(lines, used, qs)
    batches = costing.assembly_markup(costing.assembly_batches(lines, labour, used, qs), used["markup_percent"])
    for line in lines:
        costs = []
        for n in qs:
            if line["kind"] == "made":
                cost = line["totals"][n * line["quantity"]] / n
            else:
                cost = line.get("unit_prices", {}).get(n, line["unit_price"]) * line["quantity"]
            costs.append({"assemblies": n, "per_assembly": round(cost, 2)})
        line["cost"] = costs
        line.pop("totals", None)
        if "unit_prices" in line:
            line["unit_prices"] = [{"assemblies": n, "unit_price": line["unit_prices"][n]} for n in qs]
    first = sorted(lines, key=lambda x: -x["cost"][0]["per_assembly"])
    out: Dict[str, Any] = {
        "estimate_only": costing.DISCLAIMER, "assembly": asm.Name, "label": asm.Label, "currency": currency,
        "batches": batches, "parts": lines,
        "largest_costs": [{"label": x["label"], "per_assembly": x["cost"][0]["per_assembly"]} for x in first[:5]],
        "assembly_labour": {"seconds_per_assembly": round(labour), "rate": used["assembly_rate"]},
        "rates": {k: used[k] for k in ("assembly_rate", "fit_seconds")},
    }
    if used["markup_percent"] > 0:
        out["markup_percent"] = used["markup_percent"]
        out["note_markup"] = ("batch totals include a markup of %s %%; the parts' costs do not"
                              % costing._fmt(used["markup_percent"]))
    if nesting:
        out["nesting"] = nesting
        out["rates"].update({k: used[k] for k in ("sheet_width", "sheet_length", "nest_gap")})
    if skipped:
        out["not_estimated"] = skipped
        out["note"] = "%d part(s) are left out of the totals (not_estimated)" % len(skipped)
    if shop:
        out["shop_rates"] = costing.SHOP_FILE
    if currency != "EUR" and not shop.get("currency"):
        out["currency_note"] = ("the default prices and rates are in EUR; with currency %s give the prices and "
                                "rates in %s (no exchange rates are applied)" % (currency, currency))
    return out


def write_report(ctx: FreeCADContext, a: Dict[str, Any], result: Dict[str, Any], title: str) -> Dict[str, Any]:
    """Write the result as a quote sheet to a['path'] (.md or .csv) when it is given."""
    import os

    from . import cost_report
    from .io_tools import resolve_path

    if not a.get("path"):
        return result
    path = resolve_path(ctx, a["path"])
    fmt = cost_report.FORMATS.get(os.path.splitext(path)[1].lower())
    if fmt is None:
        raise ToolError("write the cost estimate to a .md or .csv file")
    if os.path.exists(path) and not a.get("overwrite"):
        raise ToolError("%s already exists; set overwrite=true to replace it" % path)
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(cost_report.render(result, fmt, title))
    result["written"] = path
    return result


def shop_rates(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    """Show, change or clear the project's shop rates file."""
    import json
    import os

    from .io_tools import resolve_path

    path = resolve_path(ctx, costing.SHOP_FILE)
    current = {} if a.get("clear") else {k: v for k, v in load_shop(ctx).items() if k != "path"}
    data: Dict[str, Any] = {"currency": current.get("currency"), "rates": dict(current.get("rates") or {}),
                            "prices_per_kg": dict(current.get("prices_per_kg") or {})}
    if current.get("note"):
        data["note"] = current["note"]
    changed = bool(a.get("clear"))
    if a.get("currency"):
        data["currency"] = a["currency"]
        changed = True
    for k, v in (a.get("rates") or {}).items():
        data["rates"][k] = v
        changed = True
    for k in a.get("reset_rates") or []:
        data["rates"].pop(k, None)
        changed = True
    for x in a.get("prices_per_kg") or []:
        name = mat.find_material(x["material"]).name  # a material the estimates know, by its full name
        for old in [n for n in data["prices_per_kg"] if n.lower() == name.lower()]:
            data["prices_per_kg"].pop(old)
        if x.get("price") is None:
            continue
        data["prices_per_kg"][name] = x["price"]
        changed = True
    if data["currency"] is None:
        data.pop("currency")
    try:
        checked = costing.shop(data)
    except ValueError as exc:
        raise ToolError(str(exc))
    if changed:
        if a.get("clear") and not (checked.get("rates") or checked.get("prices_per_kg") or checked.get("currency")):
            if os.path.exists(path):
                os.remove(path)
        else:
            folder = os.path.dirname(path)
            if folder and not os.path.isdir(folder):
                os.makedirs(folder, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(checked, fh, indent=2, sort_keys=True)
                fh.write("\n")
    out: Dict[str, Any] = {"file": costing.SHOP_FILE, "exists": os.path.exists(path), "changed": changed}
    out.update(checked)
    out["defaults"] = "every other rate and price is the default (docs/part-cost.md); a call's own rates, " \
                      "price_per_kg and currency override the file"
    return out


REPORT_PARAMS = {
    "path": string("Also write the estimate as a quote sheet to this .md or .csv file in the project folder."),
    "overwrite": boolean("Replace an existing file.", default=False),
}


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "estimate_cost",
        """
        Rough manufacturing cost of a part, per part and per batch (quantities 1, 10, 100 by default),
        with the breakdown: fdm / sla printing (material from volume, supports, machine time; or the
        print time and filament slice_for_print reported), metal_printing (laser powder bed fusion:
        powder, melting and recoating time, build setup, post-processing), cnc milling (stock = bounding box +
        allowance, removal and finishing time by material, setups from the directions a cutter
        reaches), cnc_turning (round bar of the next size, turning time from the removed volume and
        turned surface, features that are not turned milled in a second setup), sheet_metal (laser
        cut length and pierces from the flat pattern, bends, sheet area).
        injection_molding (a mould made for the part: its cost from size, complexity and side actions
        for undercuts; cycle time from the wall; pellets; default quantities 100, 1000, 10000).
        auto picks sheet_metal for sheet metal parts, cnc_turning for round metal parts, cnc for
        other metal parts, else fdm; compare ranks the
        processes that suit the material at each quantity, with moulding's break-even. finish adds
        anodising, powder coat, paint, plating, passivation or bead blasting by surface area. Every
        rate can be changed in 'rates'; the result lists those used. An estimate, not a quote.
        """,
        {
            "object": string("Part to estimate (solid, Body, sheet metal part or mesh for printing)."),
            "process": enum("Manufacturing process; compare ranks every process that suits the material.",
                            ["auto", "compare"] + costing.PROCESSES, default="auto"),
            "quantities": array({"type": "integer", "minimum": 1}, "Batch sizes (default [1, 10, 100])."),
            "material": string("Material (default: the part's, else PLA / aluminium 6061 / steel S235)."),
            "price_per_kg": num("Material price per kg (default from the table; SLA: resin).", minimum=0),
            "currency": string("Currency label for the numbers (default EUR; no conversion)."),
            "print_time_h": num("FDM: print time in hours from slice_for_print.", minimum=0),
            "filament_g": num("FDM: filament in grams from slice_for_print.", minimum=0),
            "pull_direction": enum("Injection moulding: the direction the mould opens.",
                                   ["+Z", "-Z", "+X", "-X", "+Y", "-Y"], default="+Z"),
            "finish": enum("Surface finish over the whole part (docs/part-cost.md has the prices).",
                           ["none"] + list(costing.FINISHES), default="none"),
            "finish_price_per_dm2": num("Finish: your shop's price per dm² of surface (default from the table).",
                                        minimum=0),
            "finish_setup": num("Finish: your shop's set-up or lot charge per batch (default from the table).",
                                minimum=0),
            "machining_time_min": num("CNC: cutting time in minutes from generate_toolpaths (time_s / 60), "
                                      "replacing the rough removal-rate time.", minimum=0),
            "rates": {"type": "object", "description": "Rates to change (see the result's rates, docs/part-cost.md).",
                      "properties": {k: {"type": "number", "minimum": 0} for k in costing.RATES}},
            **REPORT_PARAMS,
        },
        required=["object"],
        category="inspect",
    )
    def estimate_cost(ctx: FreeCADContext, a: Dict[str, Any]):
        obj = ctx.get(a["object"])
        return write_report(ctx, a, estimate(ctx, a, obj), obj.Label)

    @reg.tool(
        "estimate_assembly_cost",
        """
        Rough cost of an assembly per unit and per batch of assemblies (1, 10, 100 by default): every
        made part estimated like estimate_cost (its process chosen automatically, or set in
        'processes'), at its quantity per assembly x the batch; standard parts (add_standard_part,
        fasten, print pockets) bought at a unit price from simple size rules, or the price given in
        'prices' (which also marks any other part as bought); plus the labour to fit each part. Lists
        each part's cost and the largest costs. An estimate, not a quote.
        """,
        {
            "assembly": string("Assembly name (default: the document's only assembly)."),
            "quantities": array({"type": "integer", "minimum": 1}, "Batches of assemblies (default [1, 10, 100])."),
            "processes": array({"type": "object", "properties": {
                "part": string("Part label or name."),
                "process": enum("Process for that part.", ["auto"] + costing.PROCESSES)},
                "required": ["part", "process"]}, "Process per part, e.g. [{part: 'Cover', process: 'sla'}]."),
            "prices": array({"type": "object", "properties": {
                "part": string("Part label, name or designation."),
                "unit_price": num("Price of one, bought.", minimum=0)},
                "required": ["part", "unit_price"]}, "Bought parts' unit prices, e.g. a motor or a real quote."),
            "currency": string("Currency label for the numbers (default EUR; no conversion)."),
            "rates": {"type": "object", "description": "Rates to change (see docs/part-cost.md).",
                      "properties": {k: {"type": "number", "minimum": 0} for k in costing.RATES}},
            **REPORT_PARAMS,
        },
        category="inspect",
    )
    def estimate_assembly_cost(ctx: FreeCADContext, a: Dict[str, Any]):
        out = estimate_assembly(ctx, a)
        return write_report(ctx, a, out, out["label"])

    @reg.tool(
        "shop_rates",
        """
        Your shop's own rates, material prices and currency for every cost estimate in this project,
        kept in shop-rates.json in the project folder (shareable, under version control): estimate_cost
        and estimate_assembly_cost use them instead of the defaults, and a call's own rates,
        price_per_kg and currency still win. With no arguments, shows what is set. Rate names are
        those of estimate_cost's rates (docs/part-cost.md).
        """,
        {
            "rates": {"type": "object", "description": "Rates to set, e.g. {machine_rate: 85, setup_cost: 60}.",
                      "properties": {k: {"type": "number", "minimum": 0} for k in costing.RATES}},
            "reset_rates": array({"type": "string", "enum": list(costing.RATES)}, "Rates to set back to the default."),
            "prices_per_kg": array({"type": "object", "properties": {
                "material": string("Material, e.g. 'aluminium 6082'."),
                "price": num("Price per kg in the shop's currency; leave out to remove the material's price.",
                             minimum=0)},
                "required": ["material"]}, "Material prices per kg."),
            "currency": string("Currency label for the shop's prices and rates, e.g. CHF (no conversion)."),
            "clear": boolean("Start again from the defaults (with the other arguments, set only those).",
                             default=False),
        },
        category="inspect",
    )
    def _shop_rates(ctx: FreeCADContext, a: Dict[str, Any]):
        return shop_rates(ctx, a)
