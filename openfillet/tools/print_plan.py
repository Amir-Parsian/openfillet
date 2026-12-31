"""Plan how to print a part efficiently: which way up, with which slicer settings, and which changes
to the design would save material, time or a failed print.

``check_printability`` says what is wrong with a part as it stands. This module answers the next
question, "how do I print it well?", on the same :class:`~openfillet.tools.dfm.Model` and with the
standard library only, so it is unit tested without FreeCAD:

* every candidate orientation gets a print time and filament estimate
  (``slicing.results.rough_estimate``), a measure of how its layers lie to the load and of how much
  surface shows steps or support scars, and the orientation is chosen for the goal: ``balanced``
  (least support, as ``check_printability`` suggests), ``fast``, ``strong`` or ``fine``;
* the slicer settings for that goal come from :mod:`print_guide`, with supports and a brim decided
  from the part (what overhangs, where its supports would stand, how it sits on the bed, how much its
  material warps);
* the design changes name the faces and edges and say what each saves: undersides that need support
  (a ceiling, a bridge that is too long, a horizontal hole, a slope), fillets on the bed, thin pins
  printed upright, sharp corners of a footprint that will warp, a part with no flat face to stand on.

The numbers are rough (the estimate's ±30 % on material and ±50 % on time), and good for comparing
one way of printing a part with another. ``docs/print-design.md`` describes each step and its limits.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..slicing import printers, results
from . import dfm, print_guide

GOALS = print_guide.GOALS
MAX_SUPPORT_CHANGES = 6  # undersides listed one by one; the rest are counted
MAX_NAMES = 12  # faces or edges named in one design change
NOTE = ("A plan from the geometry and rough estimates (about ±30 % on material, ±50 % on time): good for "
        "comparing ways to print the part, not a promise that it prints. Slice it for real numbers.")


# ----------------------------------------------------------------------
# measures of a part and of an orientation
# ----------------------------------------------------------------------

def mesh_volume(mesh: dfm.TriMesh) -> float:
    """Volume enclosed by a closed mesh, mm³."""
    vol = 0.0
    for a, b, c in mesh.tris:
        vol += dfm.dot(mesh.points[a], dfm.cross(mesh.points[b], mesh.points[c]))
    return abs(vol) / 6.0


def flat_contact(model: dfm.Model, u: Sequence[float]) -> float:
    """Area of the flat faces that lie on the bed with ``u`` up, mm². Where a round surface only
    touches the bed, its triangles leave a level sliver there; that is nothing to stand on, so only
    planar faces count (and every triangle of a mesh, which has no face types)."""
    m = model.mesh
    hts = m.heights(u)
    if not hts:
        return 0.0
    top = min(hts) + dfm.bed_tolerance(model)
    level = -math.sin(math.radians(88.0))
    total = 0.0
    for ti, (a, b, c) in enumerate(m.tris):
        if dfm.dot(m.normal[ti], u) > level or max(hts[a], hts[b], hts[c]) > top:
            continue
        if model.is_mesh or model.face_type(m.face_of[ti]) in ("Plane", ""):
            total += m.area[ti]
    return total


def stair_area(model: dfm.Model, u: Sequence[float]) -> float:
    """Area of top surfaces that slope gently (3 to 30 degrees from level), where the layers show as
    steps."""
    m = model.mesh
    lo, hi = math.cos(math.radians(30.0)), math.cos(math.radians(3.0))
    return sum(m.area[t] for t in range(len(m.tris)) if lo <= dfm.dot(m.normal[t], u) <= hi)


def layer_weakness(model: dfm.Model, u: Sequence[float], load: Optional[Sequence[float]] = None) -> float:
    """How badly the layers lie to the load when printing with ``u`` up: 0 when the load runs along
    them, 1 when it pulls them apart. Without a ``load`` direction, a long part is taken to bend along
    its length, so it should not stand on end."""
    if load is not None:
        return abs(dfm.dot(dfm.unit(load), u))
    lo, hi = model.mesh.bbox
    dims = sorted(((hi[k] - lo[k], k) for k in range(3)), reverse=True)
    if dims[1][0] <= 0 or dims[0][0] < 1.5 * dims[1][0]:
        return 0.0
    axis = [0.0, 0.0, 0.0]
    axis[dims[0][1]] = 1.0
    return abs(dfm.dot(axis, u))


def standing_pins(model: dfm.Model, u: Sequence[float], sturdy: float) -> List[Dict[str, Any]]:
    """Round pins and posts thinner than ``sturdy`` that would print upright: their layers are discs
    stacked along the pin, so they snap at the root."""
    out = []
    for g in dfm.group_cylinders(model.cylinders):
        if g["concave"] or not g["full"] or abs(dfm.dot(g["axis"], u)) < 0.9:
            continue
        dia = 2.0 * g["radius"]
        if dia < sturdy and g["length"] >= 2.5 * dia:
            out.append(g)
    return out


def bed_corners(model: dfm.Model, u: Sequence[float], zmin: float, tol: float) -> List[Dict[str, Any]]:
    """Sharp outside corners of the footprint: straight edges that rise from the bed between two
    walls. Warping starts there."""
    out = []
    for e in model.edges:
        if not e.get("line") or e.get("concave") is not False or len(e.get("normals") or ()) != 2:
            continue
        if abs(dfm.dot(e["direction"], u)) < 0.99:
            continue
        na, nb = e["normals"]
        if abs(dfm.dot(na, u)) > 0.1 or abs(dfm.dot(nb, u)) > 0.1 or dfm.dot(na, nb) > 0.5:
            continue  # not between two walls, or a gentle corner (under 60 degrees)
        if min(dfm.dot(p, u) for p in e["points"]) <= zmin + tol:
            out.append(e)
    return out


def support_by_face(model: dfm.Model, u: Sequence[float], params: Dict[str, Any], stats: Dict[str, Any],
                    ray_budget: int = 600) -> Dict[int, Dict[str, Any]]:
    """What each overhanging face costs in support when printing with ``u`` up: {face: {volume (mm³
    under it, down to the part or the bed), area (seen from above), height (tallest column),
    on_part (the support stands on the part, not on the bed)}}."""
    m = model.mesh
    hts = m.heights(u)
    zmin, tol, eps = stats["zmin"], dfm.bed_tolerance(model), model.eps
    max_angle = float(params["max_overhang_angle"]) + dfm.ANGLE_TOLERANCE
    down = dfm.scale(u, -1.0)
    tris_of: Dict[int, List[int]] = {}
    total = 0
    for f in stats["overhangs"]:
        mine = []
        for ti in m.faces.get(f, ()):
            if m.area[ti] <= 0:
                continue
            ang = dfm.overhang_angle(m.normal[ti], u)
            if ang <= max_angle:
                continue
            a, b, c = m.tris[ti]
            if ang > 88 and max(hts[a], hts[b], hts[c]) <= zmin + tol:
                continue  # lies on the bed
            mine.append(ti)
        tris_of[f] = mine
        total += len(mine)
    step = max(1, int(math.ceil(total / float(max(ray_budget, 1)))))
    out: Dict[int, Dict[str, Any]] = {}
    for f, mine in tris_of.items():
        vol = area = top = 0.0
        on_part = False
        for k in range(0, len(mine), step):
            group = mine[k:k + step]
            proj = sum(m.area[t] * -dfm.dot(m.normal[t], u) for t in group)
            c = m.centroid[group[0]]
            hit = m.ray(dfm.add(c, dfm.scale(down, eps)), down, eps)
            if hit is not None:
                h = hit[0]
                on_part = True
            else:
                h = dfm.dot(c, u) - zmin
            vol += proj * h
            area += proj
            top = max(top, h)
        out[f] = {"volume": vol, "area": area, "height": top, "on_part": on_part}
    return out


# ----------------------------------------------------------------------
# estimates
# ----------------------------------------------------------------------

def estimate(volume: float, area: float, height: float, support_volume: float, s: Dict[str, Any],
             nozzle: float, fil: printers.Filament) -> Dict[str, Any]:
    """Time, filament and cost of one way to print the part (the slicing module's rough model)."""
    est = results.rough_estimate(volume, area, height, layer_height=s["layer_height"], infill=s["infill"],
                                 perimeters=s["walls"], nozzle=nozzle,
                                 top_bottom=s["top_bottom_layers"] * s["layer_height"],
                                 support_volume=support_volume, density=fil.density, price_per_kg=fil.price)
    out = {k: est[k] for k in ("print_time", "print_time_s", "filament_g", "cost", "layers") if k in est}
    out["support_g"] = round(est["breakdown_cm3"]["support"] * fil.density, 1)
    return out


def _support_saving(volume: float, s: Dict[str, Any], nozzle: float, fil: printers.Filament) -> Dict[str, Any]:
    plastic = volume * results.SUPPORT_DENSITY
    flow = results.flow_rates(s["layer_height"], nozzle)[2]
    return {"filament_g": round(plastic / 1000.0 * fil.density, 1), "time_min": int(round(plastic / flow / 60.0))}


def _percent(before: float, after: float) -> int:
    return int(round(100.0 * (before - after) / before)) if before > 0 else 0


# ----------------------------------------------------------------------
# orientation
# ----------------------------------------------------------------------

def _floating(r: Dict[str, Any]) -> bool:
    return r["support_volume"] > 0 and r["bed_contact_area"] < 1e-6


def order_for_goal(rows: List[Dict[str, Any]], goal: str, total_area: float) -> List[Dict[str, Any]]:
    """``rows`` (in check_printability's order: least support first) in the order of a goal."""
    index = {id(r): i for i, r in enumerate(rows)}
    if goal == "fast":
        grain = max(60.0, 0.03 * min(r["print_time_s"] for r in rows))  # times this close are a tie

        def key(r: Dict[str, Any]) -> Tuple:
            return (not r["fits"], _floating(r), int(round(r["print_time_s"] / grain)), index[id(r)])
    elif goal == "strong":
        def key(r: Dict[str, Any]) -> Tuple:
            return (not r["fits"], _floating(r), int(round(r["layer_weakness"] * 10)), r["standing_pins"],
                    index[id(r)])
    elif goal == "fine":
        grain = max(1.0, 0.01 * total_area)

        def key(r: Dict[str, Any]) -> Tuple:
            return (not r["fits"], _floating(r), int(round((r["overhang_area"] + 0.5 * r["stair_area"]) / grain)),
                    index[id(r)])
    else:
        def key(r: Dict[str, Any]) -> Tuple:
            return (not r["fits"], _floating(r), index[id(r)])
    return sorted(rows, key=key)


def _how(r: Dict[str, Any]) -> str:
    return "with %s on the bed" % r["face_down"] if r.get("face_down") else "with %s up" % r["build_direction"]


def _orientation_reasons(best: Dict[str, Any], current: Optional[Dict[str, Any]], goal: str) -> List[str]:
    if current is None or current is best:
        return []
    out = []
    if best["fits"] and not current["fits"]:
        out.append("it fits the build volume")
    if best["support_volume"] < current["support_volume"] * 0.8 - 1:
        was = dfm._num(dfm.rnd(current["support_volume"], 0))
        out.append("no support instead of about %s mm³" % was if best["support_volume"] < 1 else
                   "support about %s mm³ instead of %s mm³" % (dfm._num(dfm.rnd(best["support_volume"], 0)), was))
    if "print_time" in best and best["print_time_s"] < current["print_time_s"] * 0.95:
        out.append("about %s instead of %s" % (best["print_time"], current["print_time"]))
    elif "print_time" not in best and best["height"] < current["height"] * 0.95:
        out.append("%s mm high instead of %s mm, so fewer layers" % (dfm._num(best["height"]),
                                                                    dfm._num(current["height"])))
    if best["layer_weakness"] < current["layer_weakness"] - 0.05:
        out.append("the load runs along the layers")
    if best["standing_pins"] < current["standing_pins"]:
        out.append("thin pins lie along the layers")
    if goal == "fine" and best["overhang_area"] + 0.5 * best["stair_area"] < \
            (current["overhang_area"] + 0.5 * current["stair_area"]) * 0.9:
        out.append("less surface shows layer steps or support marks")
    if best["bed_contact_area"] > current["bed_contact_area"] * 1.2 + 1:
        out.append("more of it lies on the bed")
    return out


# ----------------------------------------------------------------------
# design changes
# ----------------------------------------------------------------------

def _names(indices: Sequence[int], namer) -> List[str]:
    return [namer(i) for i in sorted(set(indices))[:MAX_NAMES]]


def _change(kind: str, priority: str, message: str, change: str, faces: Sequence[int] = (),
            edges: Sequence[int] = (), tool: str = "", saves: Optional[Dict[str, Any]] = None,
            **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"kind": kind, "priority": priority, "message": message, "change": change}
    if faces:
        out["faces"] = _names(faces, dfm.face_name)
    if edges:
        out["edges"] = _names(edges, dfm.edge_name)
    if tool:
        out["tool"] = tool
    if saves and any(saves.values()):
        out["saves"] = saves
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


def _priority(saves: Dict[str, Any], whole: Dict[str, Any]) -> str:
    share = max(saves.get("filament_g", 0.0) / max(whole.get("filament_g") or 1.0, 1e-9),
                saves.get("time_min", 0) * 60.0 / max(whole.get("print_time_s") or 1.0, 1e-9))
    return "high" if share >= 0.1 else "medium" if share >= 0.03 else "low"


def support_changes(model: dfm.Model, u: Sequence[float], stats: Dict[str, Any], sup: Dict[int, Dict[str, Any]],
                    params: Dict[str, Any], s: Dict[str, Any], nozzle: float, fil: printers.Filament,
                    whole: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], float, bool, List[int]]:
    """The undersides that need support, as design changes with what each saves. Returns (changes,
    support volume in mm³, whether any support would stand on the part, faces rounded on the bed)."""
    limit = float(params["max_overhang_angle"])
    max_bridge = float(params.get("max_bridge") or 0.0)
    small = max(0.5, 1e-4 * model.mesh.total_area())
    tol = dfm.bed_tolerance(model)
    cyl_of = {f: g for g in dfm.group_cylinders(model.cylinders) for f in g["faces"]}
    bridge_of = {b["face"]: b for b in stats.get("bridges", [])}
    found: List[Tuple[float, Dict[str, Any]]] = []
    rounded: List[int] = []
    volume = 0.0
    on_part = False
    seen_groups = set()
    for f, rec in stats["overhangs"].items():
        cost = sup.get(f)
        if cost is None or rec["area"] < small:
            continue
        kind = model.face_type(f)
        cyl = cyl_of.get(f)
        if not model.is_mesh and kind not in ("Plane", "") and rec["low"] <= tol + 0.05 and not (
                cyl and (cyl["concave"] or cyl["full"])):
            rounded.append(f)  # a fillet or round standing on the bed: no support, but rough first layers
            continue
        volume += cost["volume"]
        on_part = on_part or cost["on_part"]
        saves = _support_saving(cost["volume"], s, nozzle, fil)
        name = dfm.face_name(f)
        angle = dfm._num(dfm.rnd(rec["max_angle"], 0))
        if model.is_mesh:
            continue  # a mesh has no faces to name: one change for all of it, below
        if cyl is not None and cyl["concave"] and abs(dfm.dot(cyl["axis"], u)) < 0.1:
            key = tuple(sorted(cyl["faces"]))
            if key in seen_groups:
                for _, ch in found:  # the other half of the same hole: one change, both savings
                    if ch.get("_group") == key:
                        ch["_saves"]["filament_g"] = round(ch["_saves"]["filament_g"] + saves["filament_g"], 1)
                        ch["_saves"]["time_min"] += saves["time_min"]
                continue
            seen_groups.add(key)
            dia, r = 2.0 * cyl["radius"], cyl["radius"]
            if cyl["full"]:
                msg = "Horizontal hole ⌀%s mm (%s): its top hangs level" % (dfm._num(dfm.rnd(dia, 2)), name)
                fix = ("Give it a teardrop top: two flats at 45° that meet %s mm above the hole's axis. Or turn "
                       "the part so the hole's axis is vertical." % dfm._num(dfm.rnd(r * math.sqrt(2.0), 2)))
            else:
                msg = "Arch of radius %s mm (%s): its crown hangs level" % (dfm._num(dfm.rnd(r, 2)), name)
                fix = "Make it a pointed arch (two 45° flats), or keep the span under %s mm." % dfm._num(max_bridge)
            ch = _change("horizontal_hole", "low", msg, fix, cyl["faces"], tool="pocket", _group=key, _saves=saves)
        elif f in bridge_of and bridge_of[f]["kind"] == "bridge":
            span = bridge_of[f]["span"]
            ch = _change("bridge", "low", "%s bridges %s mm between its walls, more than %s mm prints cleanly"
                         % (name, dfm._num(dfm.rnd(span, 1)), dfm._num(max_bridge)),
                         "Add a rib or post under the middle so no span is over %s mm, or shape the ceiling as "
                         "an arch or a 45° gable." % dfm._num(max_bridge), [f], bridge_of[f].get("held") or (),
                         _saves=saves)
        elif kind == "Plane" and rec["max_angle"] > 89:
            ch = _change("ceiling", "low", "%s hangs level over %s mm² with nothing under it"
                         % (name, dfm._num(dfm.rnd(rec["area"], 0))),
                         "Carry it with a %s° chamfer or gusset from the wall below, or turn or split the part "
                         "so this face lies on the bed." % dfm._num(limit), [f], tool="chamfer", _saves=saves)
        elif kind == "Plane":
            ch = _change("slope", "low", "%s leans out %s° from vertical, more than %s° prints without support"
                         % (name, angle, dfm._num(limit)),
                         "Steepen it to %s° from vertical or less." % dfm._num(limit), [f], _saves=saves)
        else:
            ch = _change("curved_underside", "low", "%s curves under, up to %s° from vertical" % (name, angle),
                         "Flatten the underside into faces of %s° or less from vertical, or turn the part."
                         % dfm._num(limit), [f], _saves=saves)
        found.append((-cost["volume"], ch))
    found.sort(key=lambda x: x[0])
    changes = []
    for _, ch in found:
        saves = ch.pop("_saves")
        ch.pop("_group", None)
        ch["priority"] = _priority(saves, whole)
        if saves["filament_g"] or saves["time_min"]:
            ch["saves"] = saves
        changes.append(ch)
    if model.is_mesh and volume > 0:
        saves = _support_saving(volume, s, nozzle, fil)
        changes = [_change("support", _priority(saves, whole),
                           "About %s mm² of the mesh hangs over more than %s° from vertical"
                           % (dfm._num(dfm.rnd(stats["overhang_area"], 0)), dfm._num(limit)),
                           "It needs supports as it is. To change the shape, convert it to a solid first "
                           "(mesh_to_solid).", saves=saves)]
    if len(changes) > MAX_SUPPORT_CHANGES:
        rest = changes[MAX_SUPPORT_CHANGES:]
        changes = changes[:MAX_SUPPORT_CHANGES]
        changes.append(_change("support", "low", "%d more faces need support" % len(rest),
                               "check_printability lists every overhanging face.",
                               saves={"filament_g": round(sum(c.get("saves", {}).get("filament_g", 0) for c in rest), 1),
                                      "time_min": sum(c.get("saves", {}).get("time_min", 0) for c in rest)}))
    return changes, volume, on_part, rounded


def warp_risk(traits: Optional[print_guide.Traits], longest: float) -> str:
    """How likely the footprint lifts from the bed: 'low', 'medium' or 'high', from how much the
    material shrinks and how long the footprint is."""
    warp = traits.warp if traits is not None else 1
    if warp >= 3:
        return "high" if longest >= 120 else "medium" if longest >= 60 else "low"
    if warp >= 1:
        return "medium" if longest >= 150 else "low"
    return "low"


# ----------------------------------------------------------------------
# the plan
# ----------------------------------------------------------------------

def _row(r: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("build_direction", "fits", "height", "bed_contact_area", "support_volume", "print_time", "filament_g")
    out = {k: r[k] for k in keep if r.get(k) is not None}
    if r.get("layer_weakness"):
        out["layer_weakness"] = r["layer_weakness"]
    return out


def plan(model: dfm.Model, opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The print plan of a part. ``opts``: process ('FDM' or 'SLA'), goal (see :data:`GOALS`), material,
    nozzle_diameter, build_volume [x, y, z], build_direction ('auto' or an axis to keep), load_direction
    (an axis, or a vector)."""
    opts = dict(opts or {})
    process = opts.get("process") or "FDM"
    goal = opts.get("goal") or "balanced"
    if process not in print_guide.PROCESSES:
        raise ValueError("unknown process %r" % process)
    if goal not in GOALS:
        raise ValueError("unknown goal %r; goals: %s" % (goal, ", ".join(GOALS)))
    fdm = process == "FDM"
    nozzle = float(opts.get("nozzle_diameter") or print_guide.DEFAULT_NOZZLE)
    nums = print_guide.numbers(process, nozzle)
    traits = (print_guide.material(opts.get("material")) or print_guide.material(print_guide.DEFAULT_MATERIAL)) \
        if fdm else None
    fil = printers.find_filament(traits.key) if traits is not None else printers.FILAMENTS[0]
    assert fil is not None

    params: Dict[str, Any] = dict(dfm.PRINT_DEFAULTS[process], process=process)
    if opts.get("build_volume"):
        params["build_volume"] = [float(v) for v in opts["build_volume"]]
    if fdm:
        params["nozzle_diameter"] = nozzle
        params["min_wall"] = 2 * nozzle
    load = opts.get("load_direction")
    if isinstance(load, str):
        load = dfm.AXES.get(load)

    mesh = model.mesh
    volume, area = mesh_volume(mesh), mesh.total_area()
    s = print_guide.settings(process, goal, nozzle, traits)
    why = [s.pop("why")] if "why" in s else []
    standard = print_guide.settings(process, "balanced", nozzle, traits)
    standard.pop("why", None)

    # -- every candidate orientation, with what it costs
    ranked = dfm.rank_orientations(model, params)
    rows: List[Dict[str, Any]] = []
    for r in ranked:
        row = dict(r)
        u = tuple(r["up"])
        row["bed_contact_area"] = dfm.rnd(flat_contact(model, u), 1)
        row["layer_weakness"] = round(layer_weakness(model, u, load), 2) if fdm else 0.0
        row["standing_pins"] = len(standing_pins(model, u, nums["sturdy_pin"])) if fdm else 0
        row["stair_area"] = round(stair_area(model, u), 1)
        if fdm:
            row.update(estimate(volume, area, r["height"], r["support_volume"], s, nozzle, fil))
        else:
            row["print_time_s"] = r["height"]  # resin: the time follows the height
        rows.append(row)
    as_modelled = next((r for r in rows if r["build_direction"] == "+Z"), rows[0])
    wanted = opts.get("build_direction") or "auto"
    if wanted != "auto":
        if wanted not in dfm.AXES:
            raise ValueError("build_direction must be 'auto' or one of %s" % ", ".join(dfm.AXIS_NAMES))
        best = next(r for r in rows if r["build_direction"] == wanted)
        reasons = ["kept as asked"]
    else:
        best = order_for_goal(rows, goal, area)[0]
        reasons = _orientation_reasons(best, as_modelled, goal)
        if best is not as_modelled and not reasons and (not as_modelled["fits"], _floating(as_modelled)) <= (
                not best["fits"], _floating(best)):
            best = as_modelled  # nothing speaks for turning it
    u = tuple(best["up"])
    stats = dfm.orientation_stats(model, u, params)
    sup = support_by_face(model, u, params, stats)
    width, depth = best["footprint"]
    longest, shortest = max(width, depth), min(width, depth)

    # -- design changes
    whole = dict(best) if fdm else {}
    changes, support_volume, on_part, rounded = support_changes(model, u, stats, sup, params, s if fdm else
                                                                dict(standard, walls=2, infill=0, top_bottom_layers=0),
                                                                nozzle, fil, whole)
    if not fdm:
        for ch in changes:
            ch.pop("saves", None)
            ch["priority"] = "medium"
    if not best["fits"]:
        vol = params["build_volume"]
        changes.insert(0, _change(
            "split", "high", "The part does not fit the build volume (%s × %s × %s mm) whichever way it lies"
            % tuple(dfm._num(v) for v in vol),
            "Split it into pieces that fit (split), each with a flat face for the bed, and join them with pins, "
            "a dovetail, screws or glue. Or scale it down.", tool="split"))
    # places that start in mid-air and are not one of the undersides above
    named = {f for ch in changes for f in ch.get("faces", ())}
    islands = stats["islands"]
    loose = [i for i in islands if not i["faces"] or not {dfm.face_name(f) for f in i["faces"]} <= named]
    if loose and not model.is_mesh:
        faces = sorted({f for i in loose for f in i["faces"][:6]})
        changes.append(_change(
            "island", "medium", "%d place%s start%s in mid-air, %s mm above the bed"
            % (len(loose), "" if len(loose) == 1 else "s", "s" if len(loose) == 1 else "",
               dfm._num(dfm.rnd(min(i["height"] for i in loose), 1))),
            "Let each grow from the part below with a %s° cone or chamfer, or give it a support."
            % dfm._num(params["max_overhang_angle"]), faces))
    tips: List[str] = []
    brim = 0.0
    brim_why = ""
    risk = "low"
    if fdm:
        assert traits is not None
        if rounded and best["bed_contact_area"] < 1e-6:
            support_volume += sum(sup[f]["volume"] for f in rounded)  # it rests on a round surface
        elif rounded:
            cyl_of = {f: g for g in dfm.group_cylinders(model.cylinders) for f in g["faces"]}
            radii = sorted({round(cyl_of[f]["radius"], 2) for f in rounded if f in cyl_of})
            what = "a fillet of R%s mm" % dfm._num(radii[0]) if len(radii) == 1 else "rounded edges"
            changes.append(_change(
                "bed_fillet", "medium" if goal == "fine" else "low",
                "The bottom edge is %s where it meets the bed: its first layers are almost level overhangs and "
                "print rough" % what,
                "Use a 45° chamfer there instead of the fillet (the same size), or put another face on the bed.",
                rounded, tool="chamfer"))
        pins = standing_pins(model, u, nums["sturdy_pin"])
        if pins:
            faces = [f for g in pins for f in g["faces"]]
            thin = min(pins, key=lambda g: g["radius"])
            changes.append(_change(
                "standing_pin", "medium", "%d pin%s print%s upright (the thinnest ⌀%s × %s mm): the layers are "
                "discs stacked along it, so it snaps at the root"
                % (len(pins), "" if len(pins) == 1 else "s", "s" if len(pins) == 1 else "",
                   dfm._num(dfm.rnd(2 * thin["radius"], 2)), dfm._num(dfm.rnd(thin["length"], 1))),
                "Make it ⌀%s mm or more with a fillet at the root, replace it with a metal pin or screw in a "
                "hole, or print the part with the pin lying down (goal 'strong')." % dfm._num(nums["sturdy_pin"]),
                faces, tool="fillet"))
        # how the part sits on the bed
        risk = warp_risk(traits, longest)
        slender = best["height"] / shortest if shortest > 0 else 0.0
        contact = best["bed_contact_area"]
        if contact < 1e-6:
            changes.append(_change(
                "no_flat_base", "high", "No flat face lies on the bed this way up, so the first layer is a line "
                "or a point",
                "Cut a flat on the underside (a few mm wide is enough), or print it on a raft with supports."))
            brim, brim_why = traits.brim or 5.0, "there is no flat face on the bed"
        elif slender >= 4.0:
            brim, brim_why = traits.brim or 5.0, "the part is %s times as tall as its footprint is wide" % dfm._num(
                dfm.rnd(slender, 1))
        elif contact < 0.1 * width * depth or contact < 150.0:
            brim, brim_why = traits.brim or 5.0, "only %s mm² lies on the bed" % dfm._num(dfm.rnd(contact, 0))
        if risk != "low" and traits.brim:
            brim = max(brim, traits.brim)
            brim_why = brim_why or "%s shrinks and a footprint %s mm long lifts at the corners" % (
                traits.key, dfm._num(dfm.rnd(longest, 0)))
            corners = bed_corners(model, u, stats["zmin"], dfm.bed_tolerance(model))
            if corners:
                changes.append(_change(
                    "sharp_corner", "high" if risk == "high" else "medium",
                    "%d sharp corner%s of the footprint: %s parts this size lift there first"
                    % (len(corners), "" if len(corners) == 1 else "s", traits.key),
                    "Round them with a radius of %s mm or more." % dfm._num(nums["corner_radius"]),
                    edges=[e["index"] for e in corners], tool="fillet"))
        if traits.key == "TPU":
            brim = 0.0 if contact >= 1e-6 else brim
        # tips for features the part has
        groups = dfm.group_cylinders(model.cylinders)
        upright = [g for g in groups if g["concave"] and g["full"] and abs(dfm.dot(g["axis"], u)) > 0.9]
        level = [g for g in groups if g["concave"] and g["full"] and abs(dfm.dot(g["axis"], u)) < 0.1]
        if upright:
            tips.append("%d vertical hole%s: they print 0.1 to 0.3 mm small. Where a pin or shaft must fit, model "
                        "the hole %s mm larger or drill it after printing (screw clearance holes from the hole "
                        "tool already leave room)." % (len(upright), "" if len(upright) == 1 else "s",
                                                       dfm._num(nums["hole_oversize"])))
        if level:
            tips.append("%d horizontal hole%s: they print slightly oval with a rough top. For a bearing or shaft "
                        "fit, ream them or choose an orientation with the axis vertical."
                        % (len(level), "" if len(level) == 1 else "s"))
        if contact >= 1e-6:
            tips.append("Where the bottom edge must fit or look clean, chamfer it by %s mm: the first layers "
                        "bulge outwards." % dfm._num(nums["bottom_chamfer"]))
        if best["layer_weakness"] >= 0.5 and goal != "strong":
            tips.append("Printed this way the part is weakest along its length (the layers stack along it). If it "
                        "carries load, plan it with goal 'strong'%s."
                        % ("" if load is not None else " and the load_direction"))
        if traits.enclosure:
            tips.append("%s needs an enclosed printer and little part cooling, or it warps and splits between "
                        "layers." % traits.key)
        if traits.dry.startswith("always"):
            tips.append("Dry the %s before printing: %s." % (traits.key, traits.dry))
        if best["stair_area"] > 0.05 * area and goal not in ("fine",):
            tips.append("About %s mm² of the top slopes gently and will show layer steps: use variable layer "
                        "height there, or plan with goal 'fine'." % dfm._num(dfm.rnd(best["stair_area"], 0)))
    else:
        thick = sorted(dfm.walls_only(dfm.wall_thickness(model, 800)))
        median = thick[len(thick) // 2] if thick else 0.0
        shell = area * nums["hollow_wall"]
        if median >= 3 * nums["hollow_wall"] and volume > 5000.0 and shell < 0.7 * volume:
            changes.append(_change(
                "hollow", "high", "The part is solid and about %s mm thick: %s ml of resin"
                % (dfm._num(dfm.rnd(median, 1)), dfm._num(dfm.rnd(volume / 1000.0, 1))),
                "Hollow it to %s mm walls (shell) and add two drain holes of ⌀%s mm at its lowest points as "
                "printed." % (dfm._num(nums["hollow_wall"]), dfm._num(nums["drain_hole"])), tool="shell",
                saves={"resin_ml": round((volume - shell) / 1000.0, 1)}))
        tips.append("Tilt flat faces 30 to 45° in the slicer instead of printing them level: smaller layers "
                    "peel more gently and need fewer supports. Only the six axis directions and the largest "
                    "flat faces were compared here.")
        tips.append("Put supports on faces nobody sees, and a support under every lowest point.")

    # -- what stops the print as it is
    issues, checks, _extra = dfm.check_printability(model, dict(params, build_direction=u), ranked=ranked)
    report = dfm.report("printability", "", "", process, {}, issues, checks)
    problems = []
    for i in report["issues"]:
        if i.get("more") or i["severity"] == "info" or i["check"] in ("overhang", "bridge", "island", "build_volume"):
            continue  # undersides and the build volume are in the design changes
        problems.append({k: i[k] for k in ("check", "severity", "message", "faces", "edges", "fix")
                         if i.get(k) not in (None, [], "")})
    if model.is_mesh:
        for p in problems:
            p.pop("faces", None)
            p.pop("edges", None)
    errors = sum(1 for p in problems if p["severity"] == "error") + (0 if best["fits"] else 1)

    # -- settings
    needs_support = support_volume > 0 or bool(islands)
    supports = "none" if not needs_support else "auto" if on_part or islands else "build_plate"
    out_settings: Dict[str, Any] = dict(s)
    out_settings["supports"] = supports
    if needs_support:
        why.append("Supports %s: %s." % (
            "wherever they are needed" if supports == "auto" else "standing on the bed only",
            "some undersides are above other parts of the model" if supports == "auto" else
            "every underside that needs one is above the bed"))
    if fdm:
        out_settings["brim"] = brim
        if brim:
            why.append("A brim of %s mm: %s." % (dfm._num(brim), brim_why))
        out_settings["warping_risk"] = risk
    elif needs_support is False:
        out_settings["supports"] = "auto"  # resin parts print on supports

    # -- estimates
    est: Dict[str, Any] = {}
    slice_orientation = best["build_direction"] if best["build_direction"] in dfm.AXES else \
        "auto" if best is rows[0] else None
    if slice_orientation == "+Z":
        slice_orientation = "as_modelled"
    if fdm:
        planned_support = support_volume if needs_support else 0.0
        # as modelled: +Z up with the standard profile; its supports as measured above when that is the plan
        before = estimate(volume, area, as_modelled["height"],
                          planned_support if best is as_modelled else as_modelled["support_volume"], standard,
                          nozzle, fil)
        planned = estimate(volume, area, best["height"], planned_support, s, nozzle, fil)
        est = {"rough": True, "as_modelled": dict(before, settings="%s mm layers, %d walls, %d %% infill, supports "
                                                  "where needed" % (dfm._num(standard["layer_height"]),
                                                                    standard["walls"], standard["infill"])),
               "planned": planned,
               "saving": {"time_percent": _percent(before["print_time_s"], planned["print_time_s"]),
                          "filament_percent": _percent(before["filament_g"], planned["filament_g"])}}
        if support_volume > 0:
            est["after_design_changes"] = estimate(volume, area, best["height"], 0.0, s, nozzle, fil)
        shell, core, supp = _shares(volume, area, support_volume if needs_support else 0.0, s, nozzle)
        est["filament_goes_to"] = {"walls_and_skins_percent": shell, "infill_percent": core, "support_percent": supp}
        if shell >= 70 and goal != "strong" and s["walls"] > 2:
            tips.append("Most of the filament is in the walls: fewer walls would save more than less infill.")
    else:
        est = {"resin_ml": round(volume / 1000.0, 1), "note": "the part alone, without supports"}

    slice_args: Dict[str, Any] = {}
    if fdm:
        slice_args = {"material": traits.key, "layer_height": s["layer_height"], "infill": s["infill"],
                      "walls": s["walls"], "supports": supports, "brim": brim}
        if abs(nozzle - print_guide.DEFAULT_NOZZLE) > 1e-9:
            slice_args["nozzle"] = nozzle
        if slice_orientation is not None:
            slice_args["orientation"] = slice_orientation

    orientation: Dict[str, Any] = {
        "build_direction": best["build_direction"], "face_down": best.get("face_down"),
        "rotation": best["rotation"], "height": best["height"], "footprint": best["footprint"],
        "bed_contact_area": best["bed_contact_area"], "support_volume": dfm.rnd(support_volume, 0),
        "fits": best["fits"], "changed": best is not as_modelled, "why": reasons,
    }
    if fdm and slice_orientation is None:
        orientation["note"] = ("slice_for_print has no name for this orientation: turn the part first "
                               "(transform_object, rotation as given), then slice it as_modelled.")
    orientation = {k: v for k, v in orientation.items() if v is not None}

    verdict = "fail" if errors else "warn" if (changes or problems or needs_support) else "pass"
    out: Dict[str, Any] = {
        "plan": "print", "process": process, "goal": goal, "verdict": verdict,
        "summary": _summary(verdict, best, as_modelled, out_settings, est, changes, errors, fdm,
                            traits.key if traits is not None else "resin"),
        "orientation": orientation, "settings": out_settings, "why": why,
    }
    if traits is not None:
        info = print_guide.material_info(traits)
        out["material"] = {k: info[k] for k in ("material", "nozzle_temperature_c", "bed_temperature_c", "enclosure",
                                                "warping", "part_cooling")}
        if print_guide.material(opts.get("material")) is None:
            out["material"]["assumed"] = True  # none given, or one this module does not know
    if slice_args:
        out["slice_arguments"] = slice_args
    out["estimate"] = est
    for n, ch in enumerate(changes):
        ch["id"] = n + 1
    out["design_changes"] = changes
    out["problems"] = problems
    out["tips"] = tips
    ordered = order_for_goal(rows, goal, area)
    if wanted == "auto":
        ordered = [best] + [r for r in ordered if r is not best]
    out["orientations"] = [_row(r) for r in ordered]
    out["note"] = NOTE
    return out


def _shares(volume: float, area: float, support_volume: float, s: Dict[str, Any], nozzle: float) -> Tuple[int, int, int]:
    b = results.rough_estimate(volume, area, 1.0, layer_height=s["layer_height"], infill=s["infill"],
                               perimeters=s["walls"], nozzle=nozzle,
                               top_bottom=s["top_bottom_layers"] * s["layer_height"],
                               support_volume=support_volume)["breakdown_cm3"]
    total = sum(b.values()) or 1.0
    shell = int(round(100.0 * b["shell"] / total))
    supp = int(round(100.0 * b["support"] / total))
    return shell, max(0, 100 - shell - supp), supp


def _summary(verdict: str, best: Dict[str, Any], current: Dict[str, Any], s: Dict[str, Any], est: Dict[str, Any],
             changes: List[Dict[str, Any]], errors: int, fdm: bool, material: str) -> str:
    how = _how(best) if best is not current else "as modelled (+Z up)"
    if not fdm:
        text = "Print it %s at %s mm layers: about %s ml of resin." % (how, dfm._num(s["layer_height"]),
                                                                    dfm._num(est.get("resin_ml", 0.0)))
    else:
        p, b = est["planned"], est["as_modelled"]
        extras = [{"none": "no supports", "auto": "supports where needed",
                   "build_plate": "supports on the bed only"}[s["supports"]]]
        if s.get("brim"):
            extras.append("a brim of %s mm" % dfm._num(s["brim"]))
        text = "Print it %s at %s mm layers with %d walls and %d %% infill, %s: about %s and %s g of %s" % (
            how, dfm._num(s["layer_height"]), s["walls"], s["infill"], " and ".join(extras),
            p["print_time"], dfm._num(p["filament_g"]), material)
        if abs(p["print_time_s"] - b["print_time_s"]) > 0.02 * b["print_time_s"] or \
                abs(p["filament_g"] - b["filament_g"]) > 0.02 * b["filament_g"]:
            text += ", against %s and %s g %s" % (
                b["print_time"], dfm._num(b["filament_g"]),
                "with the standard settings" if best is current else "as modelled with the standard settings")
        text += "."
    saving = [c for c in changes if c.get("saves")] if fdm else []
    if saving:
        after = est.get("after_design_changes")
        text += " %d design change%s would remove the supports%s." % (
            len(saving), "" if len(saving) == 1 else "s",
            " (then about %s and %s g)" % (after["print_time"], dfm._num(after["filament_g"])) if after else "")
    elif changes:
        text += " %d design change%s would make it print better." % (len(changes), "" if len(changes) == 1 else "s")
    if errors:
        text = "Not printable yet: %d problem%s to fix first. %s" % (errors, "" if errors == 1 else "s", text)
    return text
