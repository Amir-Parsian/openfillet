"""Heat transfer tools: analyze_heat and heat_results.

``analyze_heat`` finds the temperatures of one solid in the steady state, or how they change over
time (analysis='transient'), under thermal conditions on its faces: held temperatures, convection,
heat flux, radiation and heat generated in the solid. The part is meshed and solved like
``analyze_stress`` (:mod:`openfillet.tools.fem_tools`: BREP, Gmsh, CalculiX run directly, no
analysis objects in the document); the thermal conditions, the solver input, the heat flows and
their balance live in :mod:`openfillet.tools.heat` without FreeCAD.

The result summary is stored on the analysed object (``CopilotHeat``, a hidden JSON string) so
``heat_results`` can report it later, and says when the part has changed since. In the web app the
temperature field is also kept for the 3D view. See docs/thermal.md.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

from . import fem
from . import fem_tools
from . import heat
from . import materials as mat
from .fc import FreeCADContext
from .registry import (
    ToolError, ToolOutput, ToolRegistry, array, enum, integer, num, object_schema, string, vec3,
)

PROP_HEAT = "CopilotHeat"
SECOND_RUN_FACTOR = 2.3  # the transient run with half the time step takes about twice as long as the first


# ----------------------------------------------------------------------
# material
# ----------------------------------------------------------------------

def library_thermal(material: Any) -> Dict[str, Optional[float]]:
    """Thermal conductivity (W/(m K)) and specific heat (J/(kg K)) of a FreeCAD library material; None
    where the card has no value (FreeCAD gives not-a-number for a property that is listed but empty)."""
    def value(name: str, unit: str) -> Optional[float]:
        x = fem_tools._quantity(material, name, unit)
        return x if x is not None and x == x and x > 0 else None

    return {"conductivity": value("ThermalConductivity", "W/m/K"), "specific_heat": value("SpecificHeat", "J/kg/K")}


def thermal_material(ctx: FreeCADContext, obj: Any, a: Dict[str, Any],
                     transient: bool) -> Tuple[heat.ThermalMaterial, Dict[str, Any]]:
    """The material for the analysis and how it was found (for the result)."""
    name: Optional[str] = None
    density: Optional[float] = None
    builtin: Optional[mat.Material] = None
    library: Any = None
    source = ""
    notes: List[str] = []
    if a.get("material"):
        res = mat.find_material(a["material"])
        name, density, builtin, source = res.name, res.density, res.material, "given"
        if res.assumption:
            notes.append(res.assumption)
        if builtin is None:
            library = fem_tools._library_material(res.freecad_uuid)
    else:
        assigned = mat.object_material(obj)
        if assigned is not None:
            name, density, source = assigned.name, assigned.density, "assigned"
            builtin = mat.BY_NAME.get(assigned.name)
            if builtin is None and assigned.stored_in == "ShapeMaterial":
                library = fem_tools._library_material(fem_tools._shape_material_uuid(obj.Document, assigned.owner))
    k = c = None
    if builtin is not None:
        k, c = builtin.thermal_conductivity_w_m_k, builtin.specific_heat_j_kg_k
        if builtin.category == "wood":
            notes.append("wood conducts about 1.8 times better along the grain than across it; this isotropic "
                         "analysis uses the value across the grain, at 12 % moisture")
        if builtin.category == "plastic":
            notes.append("values of the solid plastic: a 3D-printed part with infill conducts less and stores "
                         "less heat; pass conductivity_w_m_k and density_kg_m3 of the print where it matters")
    elif library is not None:
        thermal = library_thermal(library)
        k, c = thermal["conductivity"], thermal["specific_heat"]
    if a.get("conductivity_w_m_k") is not None:
        k = float(a["conductivity_w_m_k"])
    if a.get("specific_heat_j_kg_k") is not None:
        c = float(a["specific_heat_j_kg_k"])
    if a.get("density_kg_m3") is not None:
        density = float(a["density_kg_m3"])
    if name is None and k is None:
        raise ToolError("%s has no material. Assign one with set_material (e.g. 'aluminium 6061', 'S235', 'PLA'), "
                        "or pass material here, or conductivity_w_m_k for a custom one%s"
                        % (obj.Label, " (with specific_heat_j_kg_k and density_kg_m3)" if transient else ""))
    label = name or "Custom"
    if not k or k <= 0:
        raise ToolError("the material %s has no thermal conductivity in OpenFillet's table or FreeCAD's library. "
                        "Pass conductivity_w_m_k for it (W/(m·K): aluminium about 170, steel 50, stainless steel "
                        "16, plastics 0.2)" % label)
    if transient:
        if not c or c <= 0:
            raise ToolError("a transient analysis needs the specific heat of %s: pass specific_heat_j_kg_k "
                            "(J/(kg·K): aluminium about 900, steel 450-500, plastics 1200-2000)" % label)
        if not density or density <= 0:
            raise ToolError("a transient analysis needs the density of %s: assign a material with set_material, "
                            "or pass density_kg_m3" % label)
    material = heat.ThermalMaterial(label, float(k), float(c) if c and c > 0 else None,
                                    float(density) if density and density > 0 else None)
    info: Dict[str, Any] = {"name": label, "source": source or "given", "conductivity_w_m_k": fem.sig(k)}
    if transient:
        info["specific_heat_j_kg_k"] = fem.sig(material.specific_heat_j_kg_k or 0.0)
        info["density_kg_m3"] = fem.sig(material.density_kg_m3 or 0.0)
    if notes:
        info["notes"] = notes
    return material, info


# ----------------------------------------------------------------------
# inputs
# ----------------------------------------------------------------------

def _is_others(names: List[Any]) -> bool:
    return any(str(n).strip().lower() == heat.OTHERS for n in names)


def parse_conditions(a: Dict[str, Any], nfaces: int) -> Tuple[heat.Conditions, List[int]]:
    """The thermal conditions of the tool's arguments, and the faces named as insulated."""
    cond = heat.Conditions()
    insulated = fem_tools.face_numbers(a["insulated_faces"], nfaces, "insulated_faces") \
        if a.get("insulated_faces") else []

    def faces_of(item: Dict[str, Any], what: str, others_allowed: bool) -> Optional[List[int]]:
        names = item.get("faces") or []
        if _is_others(names):
            if not others_allowed:
                raise ToolError("%s: 'others' is for convection and radiation; name the faces here" % what)
            if len(names) > 1:
                raise ToolError("%s: give either face names or ['others'], not both" % what)
            return None
        return fem_tools.face_numbers(names, nfaces, what)

    for k, item in enumerate(a.get("temperatures") or [], 1):
        what = "temperatures[%d]" % k
        if item.get("temperature") is None:
            raise ToolError("%s needs a temperature in °C" % what)
        t = float(item["temperature"])
        if t < heat.ABSOLUTE_ZERO_C:
            raise ToolError("%s: %g °C is below absolute zero" % (what, t))
        cond.temperatures.append(heat.FixedTemperature(faces_of(item, what, False) or [], t))
    for k, item in enumerate(a.get("heat_flux") or [], 1):
        what = "heat_flux[%d]" % k
        power, flux = item.get("power"), item.get("flux")
        if (power is None) == (flux is None):
            raise ToolError("%s needs either power (W in total over the faces) or flux (W/m²)" % what)
        cond.heat_flux.append(heat.HeatFlux(faces_of(item, what, False) or [],
                                            float(power) if power is not None else None,
                                            float(flux) if flux is not None else None))
    pending: List[Tuple[str, Any]] = []
    for k, item in enumerate(a.get("convection") or [], 1):
        what = "convection[%d]" % k
        if item.get("coefficient") is None or not float(item["coefficient"]) > 0:
            raise ToolError("%s needs a coefficient above 0 in W/(m²·K): about 5-10 for still air, 25-250 for "
                            "forced air, 500-10000 for water" % what)
        faces = faces_of(item, what, True)
        c = heat.Convection(faces or [], float(item["coefficient"]),
                            float(item["ambient"]) if item.get("ambient") is not None else heat.DEFAULT_AMBIENT)
        cond.convection.append(c)
        if faces is None:
            pending.append(("convection", c))
    for k, item in enumerate(a.get("radiation") or [], 1):
        what = "radiation[%d]" % k
        e = item.get("emissivity")
        if e is None or not 0.0 < float(e) <= 1.0:
            raise ToolError("%s needs an emissivity above 0 and at most 1 (about 0.9 for paint, anodised "
                            "aluminium, plastics and wood; 0.05-0.1 for polished metal)" % what)
        faces = faces_of(item, what, True)
        r = heat.Radiation(faces or [], float(e),
                           float(item["ambient"]) if item.get("ambient") is not None else heat.DEFAULT_AMBIENT)
        if r.ambient < heat.ABSOLUTE_ZERO_C:
            raise ToolError("%s: %g °C is below absolute zero" % (what, r.ambient))
        cond.radiation.append(r)
        if faces is None:
            pending.append(("radiation", r))
    # 'others': every face without a temperature, a heat flux or an entry of the same kind, and not insulated
    taken = {f for item in list(cond.temperatures) + list(cond.heat_flux) for f in item.faces} | set(insulated)
    for kind in ("convection", "radiation"):
        mine = [c for name, c in pending if name == kind]
        if len(mine) > 1:
            raise ToolError("%s: only one entry can take ['others']" % kind)
        if mine:
            named = {f for c in getattr(cond, kind) for f in c.faces}
            mine[0].faces = [f for f in range(1, nfaces + 1) if f not in taken and f not in named]
            if not mine[0].faces:
                raise ToolError("%s: no faces are left for ['others']: every face has a condition already" % kind)
    for f in insulated:
        if f in cond.faces():
            raise ToolError("insulated_faces: Face%d also has a thermal condition; give it one or the other" % f)
    if a.get("heat_source") is not None:
        cond.heat_source_w = float(a["heat_source"])
    return cond, insulated


def solid_of(obj: Any) -> Any:
    try:
        return fem_tools.solid_of(obj)
    except ToolError as exc:
        raise ToolError(str(exc).replace("stress analysis", "heat analysis"))


def _solve(ccx: str, workdir: str, deck: str, fineness: fem.Fineness, deadline: float, threads: int,
           transient: bool) -> float:
    """Run CalculiX on ``deck``; seconds. Its errors are reworded for a heat analysis."""
    try:
        _out, took = fem_tools._solve(ccx, workdir, deck, fineness, deadline, threads)
    except fem.ProgramError as exc:
        raise ToolError(heat.solver_error(str(exc), transient))
    return took


def _results(workdir: str) -> Tuple[List[int], List[Tuple[float, Any]], Dict[str, List[Tuple[float, float]]]]:
    """(node numbers, temperature blocks, heat totals of the held faces) of the run just finished."""
    path = os.path.join(workdir, "job.frd")
    if not os.path.isfile(path):
        raise ToolError("CalculiX wrote no results; try another mesh setting")
    with open(path) as fh:
        nodes, blocks = heat.read_temperatures(fh)
    if not blocks:
        raise ToolError("CalculiX wrote no temperatures; try another mesh setting")
    return nodes, blocks, heat.read_heat_totals(fem_tools._read(workdir, "job.dat"))


# ----------------------------------------------------------------------
# the analysis
# ----------------------------------------------------------------------

def analyze(ctx: FreeCADContext, a: Dict[str, Any]) -> ToolOutput:
    started = time.monotonic()
    transient = (a.get("analysis") or "steady") == "transient"
    obj = ctx.get(a["object"])
    shape = solid_of(obj)
    nfaces = len(shape.Faces)
    cond, insulated_given = parse_conditions(a, nfaces)
    heat.check_conditions(cond, transient)
    duration = float(a["duration"]) if a.get("duration") is not None else None
    target = float(a["until_temperature"]) if a.get("until_temperature") is not None else None
    until_probe = int(a["until_probe"]) if a.get("until_probe") is not None else None
    points = [fem_tools._vec(p, "probes[%d]" % (k + 1)) for k, p in enumerate(a.get("probes") or [])]
    if len(points) > heat.MAX_PROBES:
        raise ToolError("at most %d probes" % heat.MAX_PROBES)
    initial = float(a["initial_temperature"]) if a.get("initial_temperature") is not None else heat.DEFAULT_INITIAL
    if transient:
        if duration is None or not duration > 0:
            raise ToolError("a transient analysis needs duration: how many seconds to follow the part")
        if initial < heat.ABSOLUTE_ZERO_C:
            raise ToolError("initial_temperature: %g °C is below absolute zero" % initial)
        if until_probe is not None and not 1 <= until_probe <= len(points):
            raise ToolError("until_probe %d: give probes (points [x, y, z]) and the number of one of them, from 1"
                            % until_probe)
        if until_probe is not None and target is None:
            raise ToolError("until_probe goes with until_temperature (the temperature to wait for at that probe)")
    else:
        for given, option in ((duration, "duration"), (target, "until_temperature"), (until_probe, "until_probe"),
                              (a.get("initial_temperature"), "initial_temperature"), (a.get("steps"), "steps")):
            if given is not None:
                raise ToolError("%s belongs to analysis='transient' (how the temperatures change over time); "
                                "leave it out of a steady analysis, or set analysis='transient'" % option)
    material, mat_info = thermal_material(ctx, obj, a, transient)
    fineness = fem.FINENESS[a.get("mesh") or fem.DEFAULT_FINENESS]
    gmsh, ccx = fem_tools.find_programs(ctx.App)

    bb = shape.BoundBox
    diagonal = float(bb.DiagonalLength)
    size = fem.element_size(fineness, diagonal, abs(float(shape.Volume)), float(shape.Area))
    threads = fem.default_threads()
    deadline = started + fineness.mesh_timeout + fineness.solve_timeout
    workdir = tempfile.mkdtemp(prefix="openfillet_heat_")
    keep = bool(os.environ.get("OPENFILLET_FEM_KEEP"))
    brep = os.path.join(workdir, "part.brep")
    warnings: List[str] = heat.coefficient_warnings(cond)
    notes: List[str] = []
    time_steps: Optional[Dict[str, Any]] = None
    blocks: List[Tuple[float, Any]] = []
    solve_time = 0.0
    try:
        shape.exportBrep(brep)
        mesh, size, mesh_time = fem_tools._mesh(gmsh, workdir, brep, nfaces, size, fineness, deadline)
        fem.check_face_numbers(mesh, [(float(f.Area), fem_tools._xyz(f.CenterOfMass)) for f in shape.Faces],
                               diagonal)
        meshed = set(mesh.tri_face)
        missing = [f for f in cond.faces() if f not in meshed]
        if missing:
            raise ToolError("the mesh has no elements on Face%d (a face too small for the mesh?). Pick a larger "
                            "face, or use a finer mesh" % missing[0])
        surf = heat.surface(mesh, cond.faces())
        elements = heat.element_faces(mesh)
        solid = heat.body(mesh)
        probes = heat.locate_probes(mesh, points, size) if points else []
        names = [name for name, _t, _ns in heat.temperature_sets(mesh, cond)]
        if not transient:
            # the starting point of the iterations a radiating part needs: a level between the surroundings
            levels = [ft.temperature for ft in cond.temperatures] + [c.ambient for c in cond.convection] \
                + [r.ambient for r in cond.radiation]
            deck = heat.ccx_input(mesh, material, cond, surf, elements, solid.volume,
                                  sum(levels) / len(levels) if levels else heat.DEFAULT_INITIAL)
            solve_time = _solve(ccx, workdir, deck, fineness, deadline, threads, False)
            nodes, found, totals = _results(workdir)
            blocks = [found[-1]]
            supplied = {name: totals[name][-1][1] for name in names if totals.get(name)}
        else:
            nnodes = len(mesh.used_nodes())
            wanted = int(a.get("steps") or heat.DEFAULT_STEPS)
            steps, samples, increments, every = heat.time_plan(wanted, nnodes)
            if steps < min(wanted, heat.MAX_STEPS):
                notes.append("%d steps are reported instead of %d: more would not fit the memory for a mesh of %d "
                             "nodes" % (steps, wanted, nnodes))

            def run(factor: int, iterative: bool) -> Tuple[List[int], List[Tuple[float, Any]], Dict[str, Any]]:
                deck = heat.ccx_input(mesh, material, cond, surf, elements, solid.volume, initial,
                                      (duration, factor * increments, factor * every), iterative)
                took = _solve(ccx, workdir, deck, fineness, deadline, threads, True)
                nodes, found, totals = _results(workdir)
                series = {name: heat.at_times(totals.get(name) or [], duration, samples) for name in names}
                return nodes, heat.at_times(found, duration, samples), dict(series, _time=took)

            iterative = True
            try:
                nodes, coarse, flows1 = run(1, True)
            except ToolError as exc:
                if "took longer" in str(exc) or time.monotonic() > deadline:
                    raise
                # the iterative equation solver did not get there: the direct one is slower but always does
                iterative = False
                nodes, coarse, flows1 = run(1, False)
            solve_time = flows1["_time"]
            blocks = coarse
            supplied = {name: flows1[name][-1][1] for name in names}
            fine: Optional[List[Tuple[float, Any]]] = None
            why = "The time limit left no room for the second run with half the time step"
            if deadline - time.monotonic() >= SECOND_RUN_FACTOR * solve_time:
                try:
                    nodes2, fine, flows2 = run(2, iterative)
                except ToolError as exc:  # the first run stands, first-order in time
                    why = "The second run with half the time step did not finish (%s)" % str(exc).split(". ")[0]
            if fine is None:
                warnings.append(
                    "%s, so the times are first-order accurate: with %d time steps the part appears to change a "
                    "little slower than it does. Use mesh='coarse' or fewer steps for the two-run check."
                    % (why, increments))
                time_steps = {"increments": [increments],
                              "method": "solved with %d time steps (backward Euler)" % increments}
            else:
                solve_time += flows2["_time"]
                if nodes2 != nodes:
                    raise ToolError("the two transient runs do not list the same nodes; run the analysis again")
                blocks, diffs = heat.extrapolate(coarse, fine, duration or 0.0)
                supplied = {name: 2.0 * flows2[name][-1][1] - flows1[name][-1][1] for name in names}
                time_steps, more = heat.time_step_check(blocks, diffs, initial, increments,
                                                        (duration or 0.0) / steps)
                warnings += more
    finally:
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)

    final = blocks[-1][1]
    temps = dict(zip(nodes, final))
    coolest = min(temps[n] for t in mesh.tris for n in t)  # on the surface: the lower end of the plot's colours
    rows = heat.heat_flows(mesh, cond, surf, temps, supplied, solid)
    bal = heat.balance(rows, cond, surf, temps)
    if not transient and not bal.pop("balanced"):
        raise ToolError("the solver's result does not balance: %g W flow into the part and %g W out of it, which "
                        "cannot be in a steady state, so it cannot be trusted. Try mesh='coarse' or 'fine' "
                        "(another mesh), and check that the part is one valid solid (check_geometry)"
                        % (bal["heat_in_w"], bal["heat_out_w"]))
    bal.pop("balanced", None)

    result: Dict[str, Any] = {"object": obj.Name}
    if obj.Label != obj.Name:
        result["label"] = obj.Label
    result["analysis"] = "transient" if transient else "steady"
    result["summary"] = ""
    result.update(heat.extremes(mesh, temps, size, diagonal))
    result["mean_c"] = round(heat.volume_mean(solid, nodes, final), 3)
    lowest, highest = result["min_c"], result["max_c"]
    if transient:
        result["duration_s"] = duration
        result["initial_temperature_c"] = initial
        all_rows = heat.series(nodes, blocks, initial, probes)
        lowest = min(r["min_c"] for r in all_rows)
        highest = max(r["max_c"] for r in all_rows)
        stored = heat.stored_heat_j(material, solid, result["mean_c"], initial)
        if stored is not None:
            result["stored_heat_j"] = fem.sig(stored)
        bal.pop("error_percent", None)
        bal["note"] = "at the end; the difference between heat in and out is what the part still stores or gives off"
        result["steady_state"] = heat.steady_state(blocks, initial, duration or 0.0)
        if target is not None:
            result["until"] = heat.until(all_rows, target, until_probe, cond)
        result["series"] = all_rows[::max(1, samples // steps)]
        result["time_steps"] = time_steps
    result["heat_flows"] = heat.public_rows(rows)
    result["heat_flow_sign"] = "heat_flow_w is positive for heat going into the part, negative for heat leaving it"
    result["balance"] = bal
    if probes:
        result["probes"] = []
        for k, p in enumerate(probes, 1):
            row: Dict[str, Any] = {"probe": k, "point_mm": [fem.sig(c, 6) for c in p.point],
                                   "temperature_c": round(p.value(temps), 3)}
            if p.note:
                row["note"] = p.note
            result["probes"].append(row)
    result["conditions"] = cond.describe()
    free = [f for f in range(1, nfaces + 1) if f not in set(cond.faces())]
    if free:
        result["insulated"] = ("%d of the %d faces have no condition and are insulated (no heat passes through "
                               "them): %s" % (len(free), nfaces, heat.face_names(free, 12)))
    else:
        result["insulated"] = "every face has a condition; none is insulated"
    result["material"] = mat_info
    warnings += heat.range_warnings(lowest, highest, heat.expected_range(cond, initial if transient else None),
                                    transient)
    if warnings:
        result["warnings"] = warnings
    if notes:
        result["notes"] = notes
    result["summary"] = heat.summary_line(obj.Label, result)
    result["mesh"] = {"fineness": fineness.name, "element_size_mm": fem.sig(size, 3),
                      "nodes": len(mesh.used_nodes()), "elements": len(mesh.tets),
                      "element_type": "10-node tetrahedra (C3D10)"}
    result["time_s"] = {"mesh": round(mesh_time, 2), "solve": round(solve_time, 2)}

    images = []
    plot = a.get("plot") or "temperature"
    view = a.get("view") or "iso"
    title = "TEMPERATURE AFTER %s S" % fem_tools.fem_label(duration or 0.0) if transient else "TEMPERATURE"
    if plot != "none":
        t0 = time.monotonic()
        lines = ["MIN %s C  MAX %s C  MEAN %s C" % (fem_tools.fem_label(result["min_c"]),
                                                   fem_tools.fem_label(result["max_c"]),
                                                   fem_tools.fem_label(result["mean_c"])),
                 "HEAT IN %s W  OUT %s W" % (fem_tools.fem_label(bal["heat_in_w"]),
                                            fem_tools.fem_label(bal["heat_out_w"]))]
        data, note = fem_tools._render(mesh, temps, view, title, "C", "MAX %s C" % fem_tools.fem_label(
            result["max_c"]), lines, low=coolest)
        result["time_s"]["plot"] = round(time.monotonic() - t0, 2)
        if data:
            from ..llm.types import ImageBlock

            images.append(ImageBlock(data, "image/png"))
            result["plot"] = "temperature plot%s, %s view, in the attached image" % (
                " at the end" if transient else "", view)
        elif note:
            result["plot"] = note
    if ctx.state.get("browser_view"):
        fem_tools.keep_for_view(ctx, obj, mesh, temps, "Temperature after %g s" % duration if transient
                                else "Temperature", "°C", "max %s °C" % fem_tools.fem_label(result["max_c"]),
                                low=coolest)
    result["time_s"]["total"] = round(time.monotonic() - started, 2)
    store_result(obj, shape, result)
    return ToolOutput(result, images)


# ----------------------------------------------------------------------
# the stored result
# ----------------------------------------------------------------------

def store_result(obj: Any, shape: Any, result: Dict[str, Any]) -> None:
    """Keep the summary on the object (a hidden property, saved in the file) for heat_results."""
    stored = dict(result)
    stored.pop("time_s", None)
    stored.pop("plot", None)
    stored["analysed_at"] = datetime.datetime.now().replace(microsecond=0).isoformat()
    stored["fingerprint"] = fem_tools.fingerprint(shape)
    if PROP_HEAT not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", PROP_HEAT, mat.PROP_GROUP,
                        "Last heat analysis (JSON, set by OpenFillet)")
        try:
            obj.setPropertyStatus(PROP_HEAT, ["Hidden"])
        except Exception:  # pragma: no cover - older FreeCAD
            pass
    setattr(obj, PROP_HEAT, json.dumps(stored, sort_keys=True))


def stored_result(ctx: FreeCADContext, obj: Any) -> Dict[str, Any]:
    """The last heat analysis of ``obj``, with ``stale`` when the part has changed since."""
    if PROP_HEAT not in obj.PropertiesList or not getattr(obj, PROP_HEAT):
        raise ToolError("%s has no heat analysis yet; run analyze_heat" % obj.Label)
    try:
        data = json.loads(getattr(obj, PROP_HEAT))
    except ValueError:
        raise ToolError("the stored heat analysis of %s cannot be read; run analyze_heat again" % obj.Label)
    try:
        now: Optional[List[float]] = fem_tools.fingerprint(fem_tools.document_shape(obj))
    except Exception:
        now = None
    old = data.pop("fingerprint", None)
    data["stale"] = bool(old is not None and now is not None and old != now)
    if data["stale"]:
        data["note"] = ("the part has changed since this analysis (%s); run analyze_heat again for current "
                        "results" % data.get("analysed_at", "earlier"))
    return data


def register(reg: ToolRegistry) -> None:
    faces = array({"type": "string"}, "Faces, e.g. ['Face3'].")
    others = array({"type": "string"}, "Faces, e.g. ['Face3'], or ['others'] for every face that has no "
                                       "temperature, heat flux or entry of this kind and is not in insulated_faces.")
    temperature_item = object_schema({
        "faces": faces,
        "temperature": num("°C."),
    }, required=["faces", "temperature"])
    convection_item = object_schema({
        "faces": others,
        "coefficient": num("Heat transfer coefficient in W/(m²·K): about 5-10 for still air (natural convection), "
                           "25-250 for forced air (a fan), 500-10000 for water.", minimum=0),
        "ambient": num("Temperature of the air or liquid in °C (default %g)." % heat.DEFAULT_AMBIENT),
    }, required=["faces", "coefficient"])
    flux_item = object_schema({
        "faces": faces,
        "power": num("Heat into the faces in W, in total, spread evenly (negative: taken out)."),
        "flux": num("Or the heat flux in W/m² (1 W/cm² = 10000 W/m²)."),
    }, required=["faces"])
    radiation_item = object_schema({
        "faces": others,
        "emissivity": num("0 to 1: about 0.9 for paint, anodised aluminium, plastics and wood, 0.05-0.1 for "
                          "polished metal.", minimum=0, maximum=1),
        "ambient": num("Temperature of the surroundings in °C (default %g)." % heat.DEFAULT_AMBIENT),
    }, required=["faces", "emissivity"])

    @reg.tool(
        "analyze_heat",
        """
        Heat transfer analysis (FEA) of one solid: how hot does it get, where, and how fast? Give the
        thermal conditions on its faces: temperatures (faces held at a temperature), convection (faces
        in air or liquid: coefficient in W/(m²·K), about 5-10 for still air, 25-250 for forced air,
        500-10000 for water, and the ambient temperature), heat_flux (a power in W or a flux in W/m²
        into faces: a heater, a chip, sunlight), radiation (emissivity and surroundings temperature)
        and heat_source (W generated in the whole solid). Faces without a condition are insulated.
        analysis='steady' (default) finds the final temperatures; it needs something that takes the
        heat away (convection, radiation or a held temperature). analysis='transient' follows the part
        from initial_temperature for duration seconds and reports a time series (lowest, highest and
        the temperatures at probes), the time until_temperature is first reached, and whether the end
        is close to the steady state. Meshes with Gmsh and solves with CalculiX, using the thermal
        conductivity (and for transient the specific heat and density) of the assigned material
        (set_material) or the one given. Returns the lowest and highest temperature with location and
        faces, the mean temperature, per condition the faces' mean temperature and the heat flow
        through them in W (positive into the part), the heat balance, warnings, and a colour plot of
        the temperature. State the assumed coefficients and ambient temperature in the answer: they
        decide the result more than the mesh does. To cool a part, add area (fins), a better conductor,
        a thicker path to the cold side or more air flow, and run again. The result is stored:
        heat_results answers follow-up questions without solving again. Constant material properties,
        no contact resistance between parts and no radiation between faces: a design check. For the
        thermal stress, pass the face temperatures found here to analyze_stress (temperatures).
        """,
        {
            "object": string("Object name or label of the solid to analyse."),
            "analysis": enum("steady (final temperatures, default) or transient (over time).",
                             ["steady", "transient"], default="steady"),
            "temperatures": array(temperature_item, "Faces held at a temperature: a face bolted to something that "
                                                    "stays at that temperature, a heater or a cooled plate."),
            "convection": array(convection_item, "Faces cooled or heated by air or a liquid."),
            "heat_flux": array(flux_item, "Heat into faces: power (W in total) or flux (W/m²)."),
            "radiation": array(radiation_item, "Faces that radiate to (and receive from) their surroundings."),
            "heat_source": num("Heat generated evenly in the whole solid, in W (a resistor, a motor winding)."),
            "insulated_faces": array({"type": "string"}, "Faces to leave insulated when ['others'] is used (a "
                                     "symmetry plane, a face against insulation)."),
            "duration": num("Transient: how long to follow the part, in s.", minimum=0),
            "initial_temperature": num("Transient: the temperature of the whole part at the start in °C "
                                       "(default %g)." % heat.DEFAULT_INITIAL),
            "steps": integer("Transient: how many equally spaced times to report (default %d)." % heat.DEFAULT_STEPS,
                             minimum=2, maximum=heat.MAX_STEPS),
            "probes": array(vec3("[x, y, z] mm"), "Points in or on the part to report the temperature at (global "
                                                  "coordinates, mm); in a transient analysis over time."),
            "until_temperature": num("Transient: report when this temperature (°C) is first reached, anywhere in "
                                     "the part or at until_probe."),
            "until_probe": integer("Transient: the probe (1 = first of probes) until_temperature is watched at.",
                                   minimum=1),
            "material": string("Optional material for this analysis instead of the assigned one, e.g. 'S355'."),
            "conductivity_w_m_k": num("Optional thermal conductivity in W/(m·K), for materials without one.",
                                      minimum=0),
            "specific_heat_j_kg_k": num("Optional specific heat in J/(kg·K) (transient).", minimum=0),
            "density_kg_m3": num("Optional density in kg/m³ (transient).", minimum=0),
            "mesh": enum("Mesh fineness: coarse (fast), medium (default), fine.", list(fem.FINENESS),
                         default=fem.DEFAULT_FINENESS),
            "plot": enum("Picture to return: temperature (default) or none.", ["temperature", "none"],
                         default="temperature"),
            "view": enum("Camera direction of the plot.", fem_tools.VIEWS, default="iso"),
        },
        required=["object"],
        mutates=True,
        category="inspect",
    )
    def analyze_heat(ctx: FreeCADContext, a: Dict[str, Any]):
        return analyze(ctx, a)

    @reg.tool(
        "heat_results",
        """
        The last analyze_heat result stored on an object (saved in the document): temperatures, heat
        flows per condition, balance, conditions, material and mesh, for a transient analysis the time
        series too, with stale=true when the part has changed since. Use it to answer follow-up
        questions without solving again.
        """,
        {"object": string("Object name or label.")},
        required=["object"],
        category="inspect",
    )
    def heat_results(ctx: FreeCADContext, a: Dict[str, Any]):
        return stored_result(ctx, ctx.get(a["object"]))
