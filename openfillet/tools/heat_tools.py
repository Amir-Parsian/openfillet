"""Heat transfer tool: analyze_heat.

``analyze_heat`` finds the temperatures of one solid: in the steady state, or over time (transient).
The part is meshed and solved like ``analyze_stress`` (:mod:`openfillet.tools.fem_tools`: BREP export,
Gmsh, CalculiX, no analysis objects in the document); the heat boundary conditions, the solver input
and the results are in :mod:`openfillet.tools.heat`, without FreeCAD.

The result is stored on the object (``CopilotHeat``, a hidden JSON string) with the inputs it was
solved for, so ``stress_results`` reports it later and ``analyze_stress`` (``heat_analysis``) can find
the thermal stress of the same temperatures. See docs/heat.md.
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
from .registry import ToolError, ToolOutput, ToolRegistry, array, enum, num, object_schema, string

PROP_HEAT = fem_tools.PROP_HEAT
OTHERS = ("others", "other", "rest", "the rest", "remaining", "other faces", "all other faces", "all others")
TRANSIENT_FINENESS = "coarse"  # temperatures are smooth: a coarse mesh is close, and a transient solves it many times
TRANSIENT_TIME = 3.0  # a transient may take this many times the mesh setting's solve time
PLOTS = ["temperature", "heat_flux", "none"]


# ----------------------------------------------------------------------
# material
# ----------------------------------------------------------------------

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
        if builtin.category == "plastic":
            notes.append("thermal properties of plastics are typical values of the solid material: they vary "
                         "with the grade, and printed parts with infill conduct less")
        if not builtin.isotropic and k is not None:
            notes.append("%s conducts heat differently along and across its grain or layers; this analysis uses "
                         "one conductivity in every direction, the library's%s" % (
                             builtin.name, " (across the grain)" if builtin.category == "wood" else ""))
    elif library is not None:
        k = fem_tools._quantity(library, "ThermalConductivity", "W/m/K")
        c = fem_tools._quantity(library, "SpecificHeat", "J/kg/K")
    if a.get("conductivity_w_m_k") is not None:
        k = float(a["conductivity_w_m_k"])
    if a.get("specific_heat_j_kg_k") is not None:
        c = float(a["specific_heat_j_kg_k"])
    if a.get("density_kg_m3") is not None:
        density = float(a["density_kg_m3"])
    if name is None and k is None:
        raise ToolError("%s has no material. Assign one with set_material (e.g. 'aluminium 6061', 'copper', "
                        "'PLA'), or pass material here, or conductivity_w_m_k for a custom one" % obj.Label)
    if k is None:
        raise ToolError("the material %s has no thermal conductivity in OpenFillet's material library or "
                        "FreeCAD's. Pass conductivity_w_m_k from its data sheet, in W/(m·K)" % name)
    if k <= 0:
        raise ToolError("the thermal conductivity must be positive, got %g W/(m·K)" % k)
    if transient:
        if c is None or c <= 0:
            raise ToolError("a transient analysis needs the specific heat of %s, which is not in OpenFillet's "
                            "material library or FreeCAD's. Pass specific_heat_j_kg_k from its data sheet, in "
                            "J/(kg·K)" % (name or "the material"))
        if density is None or density <= 0:
            raise ToolError("a transient analysis needs the material's density: assign a material with "
                            "set_material, or pass density_kg_m3")
    label = name or "Custom"
    material = heat.ThermalMaterial(label, k, density, c)
    info: Dict[str, Any] = {"name": label, "source": source or "given", "conductivity_w_m_k": fem.sig(k)}
    if transient:
        info["specific_heat_j_kg_k"] = fem.sig(c or 0.0)
        info["density_kg_m3"] = fem.sig(density or 0.0)
    if notes:
        info["notes"] = notes
    return material, info


# ----------------------------------------------------------------------
# inputs
# ----------------------------------------------------------------------

def _number(item: Dict[str, Any], key: str, where: str, what: str) -> float:
    try:
        return float(item[key])
    except (KeyError, TypeError, ValueError):
        raise ToolError("%s: give %s" % (where, what))


def _is_others(names: Any) -> bool:
    if isinstance(names, str):
        names = [names]
    return bool(names) and all(str(n).strip().lower() in OTHERS for n in names)


def parse_case(a: Dict[str, Any], faces: int) -> heat.HeatCase:
    """The heat boundary conditions from the tool's arguments. ``faces: ['others']`` in a heat,
    convection or radiation item stands for every face that is not held at a temperature, not
    insulated_faces and not named in another item of the same kind (nor, for convection and radiation,
    a face a heat load enters through)."""
    case = heat.HeatCase(temperatures=fem_tools.parse_temperatures(a, faces))
    fixed = {f for t in case.temperatures for f in t.faces}
    insulated = set(fem_tools.face_numbers(a["insulated_faces"], faces, "insulated_faces")) \
        if a.get("insulated_faces") else set()

    def groups(key: str, taken: set) -> List[Tuple[Dict[str, Any], List[int], bool, str]]:
        items = a.get(key) or []
        named: List[Optional[List[int]]] = []
        for k, item in enumerate(items, 1):
            where = "%s[%d]" % (key, k)
            if not isinstance(item, dict):
                raise ToolError("%s must be an object with faces" % where)
            named.append(None if _is_others(item.get("faces"))
                         else fem_tools.face_numbers(item.get("faces") or [], faces, where))
        if sum(1 for n in named if n is None) > 1:
            raise ToolError("%s: only one item can take the other faces" % key)
        explicit = {f for n in named if n for f in n}
        out = []
        for k, (item, nums) in enumerate(zip(items, named), 1):
            where = "%s[%d]" % (key, k)
            if nums is None:
                rest = [f for f in range(1, faces + 1) if f not in explicit and f not in taken]
                if not rest:
                    raise ToolError("%s: no faces are left for 'others'" % where)
                out.append((item, rest, len(rest) < faces, where))
            else:
                out.append((item, nums, False, where))
        return out

    for item, nums, others, where in groups("heat", fixed | insulated):
        power, flux = item.get("power"), item.get("flux")
        if (power is None) == (flux is None):
            raise ToolError("%s: give either power (W in total) or flux (W/m²)" % where)
        case.loads.append(heat.HeatLoad(nums, _number(item, "power", where, "power in W") if power is not None else None,
                                        _number(item, "flux", where, "flux in W/m²") if flux is not None else None,
                                        others))
    loaded = {f for ld in case.loads for f in ld.faces}
    for item, nums, others, where in groups("convection", fixed | insulated | loaded):
        h = _number(item, "coefficient", where, "coefficient in W/(m²·K): about 5 to 10 in still air, 25 to 100 "
                                                "with a fan, 500 to 10000 in water")
        if h <= 0:
            raise ToolError("%s: the coefficient must be positive" % where)
        case.convection.append(heat.Convection(nums, h, _number(item, "ambient", where, "ambient, the fluid's "
                                                                                       "temperature in °C"), others))
    for item, nums, others, where in groups("radiation", fixed | insulated | loaded):
        eps = _number(item, "emissivity", where, "emissivity (0 to 1): about 0.9 for paint, anodising and "
                                                 "plastics, 0.05 to 0.1 for bare polished metal")
        if not 0 < eps <= 1:
            raise ToolError("%s: the emissivity must be above 0 and at most 1" % where)
        ambient = _number(item, "ambient", where, "ambient, the surroundings' temperature in °C")
        if ambient <= heat.ABSOLUTE_ZERO:
            raise ToolError("%s: ambient is below absolute zero" % where)
        case.radiation.append(heat.Radiation(nums, eps, ambient, others))
    if a.get("internal_heat") is not None:
        try:
            case.internal_heat_w = float(a["internal_heat"])
        except (TypeError, ValueError):
            raise ToolError("internal_heat: give the power generated inside the part in W")
    return case


def initial_temperature(a: Dict[str, Any], case: heat.HeatCase) -> float:
    """Where a transient starts: the given temperature, else the surroundings' when they are all at
    one temperature, else 20 degrees C."""
    if a.get("initial_temperature") is not None:
        return float(a["initial_temperature"])
    ambients = [c.ambient_c for c in case.convection] + [r.ambient_c for r in case.radiation]
    if ambients and max(ambients) - min(ambients) < 1e-9:
        return ambients[0]
    return fem.REFERENCE_TEMPERATURE


# ----------------------------------------------------------------------
# the analysis
# ----------------------------------------------------------------------

def _run(ccx: str, workdir: str, deck: str, timeout: float, threads: int) -> float:
    """Run CalculiX on ``deck``; seconds taken. A ToolError when it failed."""
    for old in ("job.frd", "job.dat"):  # never read an earlier run's results
        if os.path.isfile(os.path.join(workdir, old)):
            os.remove(os.path.join(workdir, old))
    with open(os.path.join(workdir, "job.inp"), "w") as fh:
        fh.write(deck)
    out, took = fem.run_program([ccx, "-i", "job"], workdir, timeout, "CalculiX", env=fem.solver_env(threads))
    heat.check_output(out)
    return took


def solve(ccx: str, workdir: str, mesh: fem.Mesh, boundary: heat.Boundary, material: heat.ThermalMaterial,
          case: heat.HeatCase, transient: Optional[heat.Transient], start_c: float, solve_timeout: float,
          deadline: float, threads: int) -> Dict[str, Any]:
    """Solve the temperatures: {"steps": [(time, {node: °C})], "blocks", "rows", "balance", "time"}.

    CalculiX's iterative equation solver is tried first (several times faster on large meshes). A
    steady result must balance heat in and out; when it does not, or the solver fails, the direct
    solver is used, and a result that still does not balance is refused."""
    took = 0.0
    for direct in (False, True):
        deck = heat.heat_deck(mesh, boundary, material, case, transient, start_c, direct)
        timeout = max(10.0, min(solve_timeout, deadline - time.monotonic() + 30.0))
        try:
            took += _run(ccx, workdir, deck, timeout, threads)
        except fem.ProgramError as exc:
            if direct or "took longer" in str(exc) or "could not start" in str(exc):
                raise
            continue
        blocks = fem.read_frd_blocks(fem_tools._read(workdir, "job.frd"))
        steps = heat.temperature_blocks(blocks)
        if not steps:
            if direct:
                raise ToolError("CalculiX wrote no temperatures")
            continue
        totals = heat.read_heat_totals(fem_tools._read(workdir, "job.dat"))
        rows, balance = heat.heat_flows(boundary, case, steps[-1][1], totals)
        if transient is not None or balance is None or balance["ok"]:
            return {"steps": steps, "blocks": blocks, "rows": rows,
                    "balance": balance if transient is None else None, "time": took}
        if direct:
            raise ToolError("the solver's temperatures do not balance the heat (%g W in, %g W out), so they "
                            "cannot be trusted. Try mesh='coarse' or 'fine' (another mesh), and check that the "
                            "part is one valid solid (check_geometry)" % (balance["heat_in_w"], balance["heat_out_w"]))
    raise ToolError("CalculiX did not solve the temperatures")  # pragma: no cover - the loop returns or raises


def _where_text(at: Dict[str, Any]) -> str:
    faces = at.get("faces") or []
    if faces:
        return " at %s" % ", ".join(faces[:3])
    near = at.get("nearest_faces") or []
    return " inside the part%s" % (" (near %s)" % ", ".join(near[:2]) if near else "")


def _summary_line(label: str, out: Dict[str, Any]) -> str:
    t = out["temperature"]
    if out["analysis"] == "transient":
        text = "%s: after %g s the temperature is %g to %g °C (mean %g °C; it started at %g °C), hottest%s" % (
            label, out["duration_s"], t["min_c"], t["max_c"], t["mean_c"], out["initial_temperature_c"],
            _where_text(t["max_at"]))
        reach = out.get("reaches")
        if reach:
            hit = reach.get("hottest_point_s")
            text += ". The hottest point %s %g °C" % (
                "reaches" if hit is not None else "does not reach", reach["temperature_c"])
            if hit is not None:
                text += " after %g s" % hit
            else:
                text += " within the duration"
    else:
        text = "%s: steady temperature %g to %g °C (mean %g °C), hottest%s" % (
            label, t["min_c"], t["max_c"], t["mean_c"], _where_text(t["max_at"]))
        bal = out.get("balance")
        if bal:
            text += "; %g W flows through the part" % bal["heat_in_w"]
        res = out.get("thermal_resistance")
        if res:
            text += "; thermal resistance %g K/W from the hottest point to %g °C" % (res["k_per_w"], res["to_c"])
    limit = out.get("limit")
    if limit:
        text += ". Limit %g °C: %s" % (limit["max_temperature_c"], limit["verdict"])
    return text + "."


def _plot_lines(out: Dict[str, Any], case: heat.HeatCase) -> List[str]:
    t = out["temperature"]
    lines = ["MIN %s C  MAX %s C  MEAN %s C" % (fem_tools.fem_label(t["min_c"]), fem_tools.fem_label(t["max_c"]),
                                                fem_tools.fem_label(t["mean_c"]))]
    bal = out.get("balance")
    if bal:
        line = "HEAT THROUGH THE PART %s W" % fem_tools.fem_label(bal["heat_in_w"])
        res = out.get("thermal_resistance")
        if res:
            line += "  RESISTANCE %s K/W" % fem_tools.fem_label(res["k_per_w"])
        lines.append(line)
    held = [f for ft in case.temperatures for f in ft.faces]
    if held:
        lines.append(("HELD: %s" % " ".join("FACE%d" % f for f in held))[:70])
    heated = [f for ld in case.loads for f in ld.faces]
    if heated:
        lines.append(("HEAT: %s" % " ".join("FACE%d" % f for f in heated))[:70])
    return lines


def analyze(ctx: FreeCADContext, a: Dict[str, Any]) -> ToolOutput:
    started = time.monotonic()
    kind = a.get("analysis") or "steady"
    transient_run = kind == "transient"
    obj = ctx.get(a["object"])
    shape = fem_tools.solid_of(obj, "heat analysis")
    nfaces = len(shape.Faces)
    case = parse_case(a, nfaces)
    transient: Optional[heat.Transient] = None
    if transient_run:
        if a.get("duration") is None or float(a["duration"]) <= 0:
            raise ToolError("a transient analysis needs duration: how many seconds to follow the part for")
        transient = heat.Transient(float(a["duration"]), initial_temperature(a, case))
        if transient.initial_c <= heat.ABSOLUTE_ZERO:
            raise ToolError("initial_temperature is below absolute zero")
    else:
        for given, option in ((a.get("duration"), "duration"), (a.get("initial_temperature"), "initial_temperature"),
                              (a.get("target_temperature"), "target_temperature")):
            if given is not None:
                raise ToolError("%s belongs to analysis='transient'; a steady analysis has no time" % option)
    heat.check_case(case, transient_run, transient.initial_c if transient else None)
    plot = a.get("plot") or "temperature"
    if plot == "heat_flux" and transient_run:
        raise ToolError("plot='heat_flux' is for a steady analysis; a transient one plots the temperature at "
                        "the end")
    material, mat_info = thermal_material(ctx, obj, a, transient_run)
    fineness = fem.FINENESS[a.get("mesh") or (TRANSIENT_FINENESS if transient_run else fem.DEFAULT_FINENESS)]
    refine = None
    if a.get("refine_faces"):
        refine = (fem_tools.face_numbers(a["refine_faces"], nfaces, "refine_faces"),
                  float(a.get("refine_factor") or fem.REFINE_FACTOR))
    report_faces = fem_tools.face_numbers(a["report_faces"], nfaces, "report_faces") if a.get("report_faces") else []
    gmsh, ccx = fem_tools.find_programs(ctx.App)

    bb = shape.BoundBox
    diagonal = float(bb.DiagonalLength)
    size = fem.element_size(fineness, diagonal, abs(float(shape.Volume)), float(shape.Area))
    solve_timeout = fineness.solve_timeout * (TRANSIENT_TIME if transient_run else 1.0)
    deadline = started + fineness.mesh_timeout + solve_timeout
    sinks = case.sink_temperatures()
    start_c = sum(sinks) / len(sinks) if sinks else fem.REFERENCE_TEMPERATURE
    workdir = tempfile.mkdtemp(prefix="openfillet_heat_")
    keep = bool(os.environ.get("OPENFILLET_FEM_KEEP"))
    brep = os.path.join(workdir, "part.brep")
    try:
        shape.exportBrep(brep)
        mesh, size, mesh_time = fem_tools._mesh(gmsh, workdir, brep, nfaces, size, fineness, deadline, refine)
        fem.check_face_numbers(mesh, [(float(f.Area), fem_tools._xyz(f.CenterOfMass)) for f in shape.Faces], diagonal)
        meshed = set(mesh.tri_face)
        missing = [f for f in case.faces() + report_faces if f not in meshed]
        if missing:
            raise ToolError("the mesh has no elements on Face%d (a face too small for the mesh?). Pick a larger "
                            "face, or use a finer mesh" % missing[0])
        boundary = heat.Boundary(mesh)
        run = solve(ccx, workdir, mesh, boundary, material, case, transient, start_c, solve_timeout, deadline,
                    fem.default_threads())
    finally:
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)

    steps, rows, balance = run["steps"], run["rows"], run["balance"]
    temps = steps[-1][1]
    shares = heat.nodal_volume(mesh)
    result: Dict[str, Any] = {"object": obj.Name}
    if obj.Label != obj.Name:
        result["label"] = obj.Label
    result["analysis"] = kind
    result["summary"] = ""
    notes: List[str] = []
    if transient is not None:
        result["duration_s"] = transient.duration_s
        result["initial_temperature_c"] = transient.initial_c
        if a.get("initial_temperature") is None:
            notes.append("initial_temperature was not given: the part starts at %g °C" % transient.initial_c)
    result["temperature"] = heat.field_summary(mesh, temps, shares, size)
    result["heat_flow"] = rows
    if balance is not None:
        result["balance"] = balance
        res = heat.resistance(case, rows, result["temperature"]["max_c"])
        if res:
            result["thermal_resistance"] = res
    flux: Dict[int, float] = {}
    if transient is None:
        flux = heat.flux_magnitudes(run["blocks"])
        if flux:
            top, node = fem_tools._peak(mesh, flux)
            if node is not None:
                result["heat_flux"] = dict({"max_w_m2": fem.sig(top)},
                                           **fem._where(mesh, node, fem.node_faces(mesh), None))
    if report_faces:
        result["faces"] = dict({"faces": ["Face%d" % f for f in report_faces]},
                               **heat._surface(boundary, report_faces, temps))
    if transient is not None:
        table = heat.history(steps, shares, transient.initial_c,
                             boundary.nodal_area(report_faces) if report_faces else None)
        result["history"] = table
        result["heat_stored_j"] = fem.sig(heat.stored_energy_j(material, abs(float(shape.Volume)),
                                                               result["temperature"]["mean_c"], transient.initial_c))
        if a.get("target_temperature") is not None:
            result["reaches"] = heat.crossings(table, float(a["target_temperature"]))
        if len(table) > 2:
            total = abs(table[-1]["mean_c"] - table[0]["mean_c"])
            if total > 0 and abs(table[1]["mean_c"] - table[0]["mean_c"]) > 0.6 * total:
                notes.append("most of the change happens before the first time in the history: a shorter "
                             "duration shows it in more detail")
    if a.get("max_temperature") is not None:
        limit = float(a["max_temperature"])
        top = max(row["max_c"] for row in result["history"]) if transient is not None else result["temperature"]["max_c"]
        margin = round(limit - top, 2)
        result["limit"] = {"max_temperature_c": limit, "highest_c": top, "margin_k": margin, "ok": bool(margin >= 0),
                           "verdict": ("the part stays %g K below it" % margin) if margin >= 0
                           else ("the part is %g K above it" % -margin)}
    if case.radiation:
        notes.append("radiation: every face is taken to see only the surroundings; faces that face each other "
                     "(between fins, inside a cavity) give off less than this")
    result["material"] = mat_info
    result["conditions"] = case.describe()
    insulated = [f for f in range(1, nfaces + 1) if f not in set(case.faces())]
    if insulated:
        result["insulated_faces"] = "%d of %d faces have no condition and pass no heat" % (len(insulated), nfaces) \
            if len(insulated) > 12 else ["Face%d" % f for f in insulated]
    result["mesh"] = {"fineness": fineness.name, "element_size_mm": fem.sig(size, 3),
                      "nodes": len(mesh.used_nodes()), "elements": len(mesh.tets),
                      "element_type": "10-node tetrahedra (C3D10)"}
    if refine:
        result["mesh"]["refined_faces"] = ["Face%d" % f for f in refine[0]]
        result["mesh"]["refined_element_size_mm"] = fem.sig(size / refine[1], 3)
    if notes:
        result["notes"] = notes
    result["summary"] = _summary_line(obj.Label, result)
    result["time_s"] = {"mesh": round(mesh_time, 2), "solve": round(run["time"], 2)}

    view = a.get("view") or "iso"
    if plot == "heat_flux" and flux:
        values, low, title, unit = flux, 0.0, "HEAT FLUX", "W/M2"
        peak_text = "MAX %s W/M2" % fem_tools.fem_label(result["heat_flux"]["max_w_m2"])
        view_info = ("Heat flux", "W/m²", "max %s W/m²" % fem_tools.fem_label(result["heat_flux"]["max_w_m2"]))
    else:
        values, low = temps, result["temperature"]["min_c"]
        title = "TEMPERATURE" + (" AFTER %s S" % fem_tools.fem_label(transient.duration_s) if transient else "")
        unit = "C"
        peak_text = "MAX %s C" % fem_tools.fem_label(result["temperature"]["max_c"])
        view_info = ("Temperature" + (" after %g s" % transient.duration_s if transient else ""), "°C",
                     "max %s °C" % fem_tools.fem_label(result["temperature"]["max_c"]))
    images = []
    if plot != "none":
        t0 = time.monotonic()
        data, note = fem_tools._render(mesh, values, view, title, unit, peak_text, _plot_lines(result, case), low=low)
        result["time_s"]["plot"] = round(time.monotonic() - t0, 2)
        if data:
            from ..llm.types import ImageBlock

            images.append(ImageBlock(data, "image/png"))
            result["plot"] = "%s plot, %s view, in the attached image" % (
                "heat flux" if values is flux else "temperature", view)
        elif note:
            result["plot"] = note
    if ctx.state.get("browser_view"):
        fem_tools.keep_for_view(ctx, obj, mesh, values, *view_info, low=low)
    result["time_s"]["total"] = round(time.monotonic() - started, 2)
    store_result(obj, shape, result, case, material)
    return ToolOutput(result, images)


def store_result(obj: Any, shape: Any, result: Dict[str, Any], case: heat.HeatCase,
                 material: heat.ThermalMaterial) -> None:
    """Keep the summary on the object (a hidden property, saved in the file) for stress_results, with
    the inputs (face numbers, powers, coefficients, conductivity) for analyze_stress's heat_analysis."""
    stored = dict(result)
    stored.pop("time_s", None)
    stored.pop("plot", None)
    stored["analysed_at"] = datetime.datetime.now().replace(microsecond=0).isoformat()
    stored["fingerprint"] = fem_tools.fingerprint(shape)
    stored["inputs"] = dict(case.to_json(), conductivity_w_m_k=material.conductivity_w_m_k)
    if PROP_HEAT not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", PROP_HEAT, mat.PROP_GROUP,
                        "Last heat analysis (JSON, set by OpenFillet)")
        try:
            obj.setPropertyStatus(PROP_HEAT, ["Hidden"])
        except Exception:  # pragma: no cover - older FreeCAD
            pass
    setattr(obj, PROP_HEAT, json.dumps(stored, sort_keys=True))


def register(reg: ToolRegistry) -> None:
    faces_or_others = array({"type": "string"}, "Faces, e.g. ['Face3'], or ['others'] for all faces not held at a "
                            "temperature, heated or insulated.")
    heat_item = object_schema({
        "faces": array({"type": "string"}, "Faces the heat enters through, e.g. the face a chip sits on."),
        "power": num("Total power in W over the faces; negative takes heat out."),
        "flux": num("Or a heat flux in W/m² (sunlight is up to about 1000)."),
    }, required=["faces"])
    convection_item = object_schema({
        "faces": faces_or_others,
        "coefficient": num("Heat transfer coefficient in W/(m²·K): about 5-10 in still air, 25-100 with a fan, "
                           "500-10000 in water.", minimum=1e-9),
        "ambient": num("Temperature of the air or liquid in °C."),
    }, required=["faces", "coefficient", "ambient"])
    radiation_item = object_schema({
        "faces": faces_or_others,
        "emissivity": num("0 to 1: about 0.9 for paint, anodising and plastics, 0.05-0.1 for bare polished "
                          "metal.", minimum=0.001, maximum=1.0),
        "ambient": num("Temperature of the surroundings in °C."),
    }, required=["faces", "emissivity", "ambient"])

    @reg.tool(
        "analyze_heat",
        """
        Heat transfer analysis (FEA) of one solid: how hot does it get, where, and how fast? Give what
        heats and cools it: heat (power in W or flux in W/m² into faces, e.g. a chip, a heater, a motor
        mount), temperatures (faces held at a temperature: a cooled plate, a hot fluid's wall),
        convection (to air or liquid) and radiation (to the surroundings) on faces, and internal_heat
        (W generated in the volume). Faces with no condition are insulated. Solves with CalculiX on the
        analyze_stress mesh, using the assigned material's conductivity (set_material) or the one
        given. Returns the highest, lowest and mean temperature with their location, the heat through
        every condition with the temperature of its faces, the balance of heat in and out, the thermal
        resistance (K/W) of a heat sink, the largest heat flux, and a colour plot of the temperature.
        analysis='transient' follows the temperatures over duration seconds from initial_temperature
        (warming up, cooling down): a history, the heat stored, and with target_temperature the time
        to reach it. max_temperature checks a limit (PLA softens near 55 °C, PETG 75, ABS 95;
        electronics are usually rated to 85 to 125 °C at the case).
        A steady state needs somewhere for the heat to go (a held temperature, convection or
        radiation). The convection coefficient decides most results and is an estimate: say which value
        you assumed, and in still air add radiation with the surface's emissivity (it carries about as
        much as natural convection). To cool a part, add area where the air moves (fins), shorten and
        thicken the path from the source, or pick a material that conducts better, and run again. The
        result is stored: stress_results reports it, and analyze_stress with heat_analysis=true finds
        the thermal stress of these temperatures.
        One material with constant properties, no contact resistance and no air flow simulation: a
        design check.
        """,
        {
            "object": string("Object name or label of the solid to analyse."),
            "heat": array(heat_item, "Heat entering (or leaving) through faces: power (W) or flux (W/m²)."),
            "temperatures": array(object_schema({
                "faces": array({"type": "string"}, "Faces held at this temperature."),
                "temperature": num("°C."),
            }, required=["faces", "temperature"]), "Faces held at a temperature."),
            "convection": array(convection_item, "Convection: faces that give heat to (or take it from) air or "
                                "a liquid at 'ambient' °C."),
            "radiation": array(radiation_item, "Thermal radiation from faces to surroundings at 'ambient' °C."),
            "internal_heat": num("Power in W generated evenly inside the part (a resistor, a coil, a current)."),
            "insulated_faces": array({"type": "string"}, "Faces kept out of ['others'] (they pass no heat)."),
            "analysis": enum("steady (the final temperatures, default) or transient (temperatures over time).",
                             ["steady", "transient"], default="steady"),
            "duration": num("Transient: seconds to follow.", minimum=1e-6),
            "initial_temperature": num("Transient: the part's temperature at the start in °C (default: the "
                                       "ambient)."),
            "target_temperature": num("Transient: report when the part reaches this temperature, °C."),
            "max_temperature": num("A temperature the part must stay below, °C: the result says by how much."),
            "report_faces": array({"type": "string"}, "Faces to report the temperature of (mean, highest, "
                                  "lowest; over time in a transient), e.g. where a sensor or a seal sits."),
            "material": string("Optional material for this analysis instead of the assigned one, e.g. 'copper'."),
            "conductivity_w_m_k": num("Optional thermal conductivity in W/(m·K), for materials without one.",
                                      minimum=1e-6),
            "specific_heat_j_kg_k": num("Optional specific heat in J/(kg·K) (transient).", minimum=1e-6),
            "density_kg_m3": num("Optional density in kg/m³ (transient).", minimum=1e-6),
            "mesh": enum("Mesh fineness (default medium; coarse for a transient, which is close for "
                         "temperatures and much faster).", list(fem.FINENESS)),
            "refine_faces": array({"type": "string"}, "Faces to mesh finer (a small heat source)."),
            "refine_factor": num("How many times smaller the elements on refine_faces are (default %g)."
                                 % fem.REFINE_FACTOR, minimum=1.0, maximum=20.0),
            "plot": enum("Picture to return: temperature (default), heat_flux (steady: where the heat squeezes "
                         "through) or none.", PLOTS, default="temperature"),
            "view": enum("Camera direction of the plot.", fem_tools.VIEWS, default="iso"),
        },
        required=["object"],
        mutates=True,
        category="inspect",
    )
    def analyze_heat(ctx: FreeCADContext, a: Dict[str, Any]):
        return analyze(ctx, a)

