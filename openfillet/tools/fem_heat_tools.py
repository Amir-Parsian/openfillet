"""The analyze_heat tool: how hot a part gets (steady state) and how fast (over time).

The part is meshed and solved like analyze_stress does it (BREP, Gmsh, CalculiX; see
:mod:`openfillet.tools.fem_tools`), with heat sources, convection, radiation and faces held at
temperatures in place of forces and supports. What is solved and how the result is read lives in
:mod:`openfillet.tools.fem_heat`, without FreeCAD. With supports, the steady analysis gives the thermal
stress as well. The summary is stored on the object (``CopilotHeat``) for stress_results. See
docs/fem.md.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

from . import fem
from . import fem_heat
from . import fem_tools as ft
from . import materials as mat
from .fc import FreeCADContext
from .registry import ToolError, ToolOutput, ToolRegistry, array, enum, num, object_schema, string

TRANSIENT_TIME_FACTOR = 4.0  # a transient may take this many times a steady solve's time limit


def thermal_material(ctx: FreeCADContext, obj: Any, a: Dict[str, Any],
                     transient: bool) -> Tuple[fem_heat.ThermalMaterial, Dict[str, Any]]:
    """The material's thermal conductivity, density and specific heat and where they come from."""
    name: Optional[str] = None
    density: Optional[float] = None
    builtin: Optional[mat.Material] = None
    library: Any = None
    source = "given"
    notes: List[str] = []
    if a.get("material"):
        res = mat.find_material(a["material"])
        name, density, builtin = res.name, res.density, res.material
        if res.assumption:
            notes.append(res.assumption)
        if builtin is None:
            library = ft._library_material(res.freecad_uuid)
    else:
        assigned = mat.object_material(obj)
        if assigned is not None:
            name, density, source = assigned.name, assigned.density, "assigned"
            builtin = mat.BY_NAME.get(assigned.name)
            if builtin is None and assigned.stored_in == "ShapeMaterial":
                library = ft._library_material(ft._shape_material_uuid(obj.Document, assigned.owner))
    k = cp = None
    if builtin is not None:  # the material library's row
        k, cp = builtin.thermal_conductivity_w_m_k, builtin.specific_heat_j_kg_k
        if builtin.category == "plastic" and k:
            notes.append("thermal values of plastics vary by grade and with temperature (about 20 %); a printed "
                         "part with infill conducts less than the solid material")
        if builtin.category == "wood" and k:
            notes.append("wood conducts heat about twice as well along the grain as across it; the library's "
                         "value is across the grain")
    elif library is not None:
        k = ft._quantity(library, "ThermalConductivity", "W/m/K")
        cp = ft._quantity(library, "SpecificHeat", "J/kg/K")
    if a.get("conductivity_w_m_k") is not None:
        k = float(a["conductivity_w_m_k"])
    if a.get("specific_heat_j_kg_k") is not None:
        cp = float(a["specific_heat_j_kg_k"])
    if a.get("density_kg_m3") is not None:
        density = float(a["density_kg_m3"])
    label = name or "Custom"
    if not k or k <= 0:
        if name is None:
            raise ToolError("%s has no material. Assign one with set_material (e.g. 'aluminium 6061', 'S235', "
                            "'PLA'), pass material here, or conductivity_w_m_k for a custom one" % obj.Label)
        raise ToolError("the thermal conductivity of %s is not known. Pass conductivity_w_m_k (W/(m K): about 0.2 "
                        "for plastics, 15 for stainless steel, 50 for steel, 170 for aluminium, 390 for copper)"
                        % label)
    if transient:
        if not cp or cp <= 0:
            raise ToolError("the specific heat of %s is not known, and warming up over time depends on it. Pass "
                            "specific_heat_j_kg_k (J/(kg K): about 450 for steel, 900 for aluminium, 385 for "
                            "copper, 1200 to 2000 for plastics)" % label)
        if not density or density <= 0:
            raise ToolError("warming up over time needs the material's density: assign a material with "
                            "set_material, or pass density_kg_m3")
    info: Dict[str, Any] = {"name": label, "source": source, "conductivity_w_m_k": fem.sig(k)}
    if transient:
        info["specific_heat_j_kg_k"] = fem.sig(cp or 0.0)
        info["density_kg_m3"] = fem.sig(density or 0.0)
    if notes:
        info["notes"] = notes
    return fem_heat.ThermalMaterial(label, k, density, cp), info


def _number(item: Dict[str, Any], key: str, where: str, what: str) -> float:
    try:
        return float(item[key])
    except (KeyError, TypeError, ValueError):
        raise ToolError("%s: give %s" % (where, what))


def parse_sources(a: Dict[str, Any], faces: int) -> List[fem_heat.HeatSource]:
    out: List[fem_heat.HeatSource] = []
    for k, item in enumerate(a.get("heat") or [], 1):
        where = "heat[%d]" % k
        nums = ft.face_numbers(item.get("faces") or [], faces, where)
        out.append(fem_heat.HeatSource(nums, _number(item, "power_w", where, "power_w, the heat in watts")))
    return out


def parse_exchange(items: Any, faces: int, free: List[int], held: List[int], ambient: float, name: str,
                   key: str, what: str, top: Optional[float]) -> List[Tuple[List[int], float, float]]:
    """convection or radiation items as (faces, value, ambient); an item without faces takes all the
    ``free`` faces (those with no heat source, held temperature or insulation)."""
    out: List[Tuple[List[int], float, float]] = []
    seen: set = set()
    for k, item in enumerate(items or [], 1):
        where = "%s[%d]" % (name, k)
        value = _number(item, key, where, "%s, %s" % (key, what))
        if value <= 0 or (top is not None and value > top):
            raise ToolError("%s: %s must be above 0%s" % (where, key, " and at most %g" % top if top else ""))
        if item.get("faces"):
            nums = ft.face_numbers(item["faces"], faces, where)
            for f in nums:
                if f in held:
                    raise ToolError("%s: Face%d is held at a temperature, so %s there changes nothing; leave it "
                                    "out" % (where, f, name))
        else:
            nums = [f for f in free if f not in seen]
            if not nums:
                raise ToolError("%s: no faces are left for it; name its faces" % where)
        if seen & set(nums):
            raise ToolError("%s: Face%d is in two %s entries" % (where, sorted(seen & set(nums))[0], name))
        seen.update(nums)
        out.append((nums, value, float(item["ambient_c"]) if item.get("ambient_c") is not None else ambient))
    return out


def analyze(ctx: FreeCADContext, a: Dict[str, Any]) -> ToolOutput:
    started = time.monotonic()
    obj = ctx.get(a["object"])
    shape = ft.solid_of(obj)
    nfaces = len(shape.Faces)
    ambient = float(a["ambient_c"]) if a.get("ambient_c") is not None else fem_heat.DEFAULT_TEMPERATURE
    initial = float(a["initial_c"]) if a.get("initial_c") is not None else ambient
    duration = float(a["duration_s"]) if a.get("duration_s") is not None else None
    stress = any(a.get(key) for key in ("fixed_faces", "supports", "symmetry_faces"))
    if stress and duration is not None:
        raise ToolError("the thermal stress is given for the steady state: leave out duration_s, or the supports")
    supports = ft.parse_supports(a, nfaces) if stress else []
    sources = parse_sources(a, nfaces)
    held = [fem_heat.HeldTemperature(t.faces, t.temperature) for t in ft.parse_temperatures(a, nfaces)]
    held_faces = [f for h in held for f in h.faces]
    insulated = ft.face_numbers(a["insulated_faces"], nfaces, "insulated_faces") if a.get("insulated_faces") else []
    insulated += [f for sup in supports if sup.kind == "symmetry" for f in sup.faces]
    taken = set(held_faces) | set(insulated) | {f for s in sources for f in s.faces}
    free = [f for f in range(1, nfaces + 1) if f not in taken]
    convections = [fem_heat.Convection(*c) for c in parse_exchange(
        a.get("convection"), nfaces, free, held_faces, ambient, "convection", "coefficient",
        "the film coefficient in W/(m^2 K)", None)]
    radiations = [fem_heat.Radiation(*r) for r in parse_exchange(
        a.get("radiation"), nfaces, free, held_faces, ambient, "radiation", "emissivity",
        "0 to 1 (about 0.9 for paint, plastics and anodised aluminium, 0.1 for bare polished metal)", 1.0)]
    case = fem_heat.HeatCase(sources, convections, radiations, held, float(a.get("heat_generation_w") or 0.0),
                             initial, duration)
    case.check(stress)
    target = float(a["target_c"]) if a.get("target_c") is not None else None
    if target is not None and duration is None:
        raise ToolError("target_c asks when a temperature is reached: give duration_s, the time to follow")
    plot = a.get("plot") or "temperature"
    if plot == "stress" and not stress:
        raise ToolError("plot='stress' needs supports (fixed_faces, supports or symmetry_faces): the thermal "
                        "stress comes from what stops the part expanding")
    tmat, mat_info = thermal_material(ctx, obj, a, duration is not None)
    elastic = None
    if stress:
        elastic, elastic_info = ft.elastic_material(ctx, obj, a)
        if not elastic.expansion_per_k:
            raise ToolError("thermal stress needs the material's thermal expansion: assign a material that has "
                            "one, or pass expansion_um_m_k (e.g. 23 for aluminium, 12 for steel)")
        for key in ("youngs_modulus_gpa", "poisson_ratio", "yield_strength_mpa", "tensile_strength_mpa"):
            if key in elastic_info:
                mat_info[key] = elastic_info[key]
        mat_info["thermal_expansion_um_m_k"] = fem.sig(elastic.expansion_per_k * 1e6)
        for note in elastic_info.get("notes") or []:
            if note not in mat_info.setdefault("notes", []):
                mat_info["notes"].append(note)
    report_faces = ft.face_numbers(a["report_faces"], nfaces, "report_faces") if a.get("report_faces") else []
    fineness = fem.FINENESS[a.get("mesh") or fem.DEFAULT_FINENESS]
    limits = fineness if duration is None else dataclasses.replace(
        fineness, solve_timeout=fineness.solve_timeout * TRANSIENT_TIME_FACTOR)
    gmsh, ccx = ft.find_programs(ctx.App)

    bb = shape.BoundBox
    diagonal = float(bb.DiagonalLength)
    size = fem.element_size(fineness, diagonal, abs(float(shape.Volume)), float(shape.Area))
    deadline = started + limits.mesh_timeout + limits.solve_timeout
    workdir = tempfile.mkdtemp(prefix="openfillet_fem_")
    try:
        brep = os.path.join(workdir, "part.brep")
        shape.exportBrep(brep)
        mesh, size, mesh_time = ft._mesh(gmsh, workdir, brep, nfaces, size, limits, deadline)
        fem.check_face_numbers(mesh, [(float(f.Area), ft._xyz(f.CenterOfMass)) for f in shape.Faces], diagonal)
        on_mesh = set(mesh.tri_face)
        for group in convections + radiations:  # of many faces, one too small for the mesh is left out
            group.faces = [f for f in group.faces if f in on_mesh] or group.faces
        missing = [f for f in [f for s in sources for f in s.faces] + held_faces
                   + [f for sup in supports for f in sup.faces]
                   + [f for group in convections + radiations for f in group.faces] if f not in on_mesh]
        if missing:
            raise ToolError("the mesh has no elements on Face%d (a face too small for the mesh?). Pick a larger "
                            "face, or use a finer mesh" % missing[0])
        for sup in supports:
            if sup.kind == "symmetry":
                dof = fem.symmetry_dof(mesh, sup.faces)
                if dof:
                    sup.values = {dof: 0.0}
                else:
                    sup.normal = fem.symmetry_normal(mesh, sup.faces)
        deck = fem_heat.heat_deck(mesh, tmat, case, elastic, supports)
        _out, solve_time = ft._solve(ccx, workdir, deck, limits, deadline, fem.default_threads())
        blocks = fem.read_frd_blocks(ft._read(workdir, "job.frd"))
        totals = fem_heat.read_heat_totals(ft._read(workdir, "job.dat"))
    finally:
        if not os.environ.get("OPENFILLET_FEM_KEEP"):
            shutil.rmtree(workdir, ignore_errors=True)

    stages = [(name, value, data) for name, value, data in blocks if name == "NDTEMP"]
    if not stages:
        raise ToolError("CalculiX wrote no temperatures; check that the part is one valid solid (check_geometry)")
    used = set(mesh.used_nodes())
    temps = {n: v[0] for n, v in stages[-1][2].items() if v and n in used}
    held_mw = [(totals.get(name) or [(0.0, None)])[-1][1] for name in fem_heat.held_names(case)]

    result: Dict[str, Any] = {"object": obj.Name}
    if obj.Label != obj.Name:
        result["label"] = obj.Label
    result["analysis"] = "heat"
    result["state"] = "steady" if duration is None else "transient"
    result["summary"] = ""
    result["temperature"] = fem_heat.extremes(mesh, temps, size, diagonal)
    flow = fem_heat.flows(mesh, case, temps, held_mw)
    notes: List[str] = []
    if duration is None:
        if not fem_heat.balanced(flow):
            notes.append("the heat going in (%g W) and out (%g W) do not agree within %g %%: use a finer mesh"
                         % (flow["in_w"], flow["out_w"], fem_heat.BALANCE_TOLERANCE * 100.0))
    else:
        flow["stored_w"] = fem.sig(flow["in_w"] - flow["out_w"])
        result["duration_s"] = duration
        rows = fem_heat.history(mesh, case, blocks, report_faces)
        result["settling"] = fem_heat.settling(rows)
        if target is not None:
            result["target"] = fem_heat.target_report(rows, target)
        result["history"] = fem_heat.thin(rows)
        notes.append("the temperatures over time are good to about 2 % of the change (48 time steps, short at "
                     "the start); heat_flow is that at the end, and stored_w what still warms (or cools) the part")
    result["heat_flow"] = flow
    if report_faces:
        result["faces"] = fem_heat.face_rows(mesh, temps, report_faces)
    sol = None
    if stress:
        frd = {name: data for name, _value, data in blocks}
        sol = fem.solution(mesh, frd, None)
        clamp = [f for sup in supports if sup.kind == "fixed" for f in sup.faces]
        summary = fem.summarize(sol, elastic, clamp, [0.0, 0.0, 0.0], size, diagonal,
                                min(bb.XLength, bb.YLength, bb.ZLength), report_faces=report_faces)
        for key in ("stress", "displacement", "safety", "warnings"):
            if key in summary:
                result[key] = summary[key]
        for row, extra in zip(result.get("faces") or [], summary.get("faces") or []):
            row.update({k: v for k, v in extra.items() if k != "face"})
        result["supports"] = [sup.describe() for sup in supports]
        notes.append("thermal stress: the part is free of stress at %g °C all over (initial_c), and stressed "
                     "where the supports or its own uneven temperature stop it expanding" % initial)
    result["summary"] = fem_heat.summary_line(obj.Label, result)
    result["material"] = mat_info
    result["heat"] = case.describe()
    if case.radiations:
        notes.append("radiation goes from each face to the surroundings only: faces that see each other (inside "
                     "a cavity, between fins) do not exchange heat here, so deep gaps are cooled a little too well")
    if notes:
        result["notes"] = notes
    result["mesh"] = {"fineness": fineness.name, "element_size_mm": fem.sig(size, 3),
                      "nodes": len(mesh.used_nodes()), "elements": len(mesh.tets),
                      "element_type": "10-node tetrahedra (C3D10)"}
    result["time_s"] = {"mesh": round(mesh_time, 2), "solve": round(solve_time, 2)}

    images = []
    view = a.get("view") or "iso"
    t = result["temperature"]
    if plot == "stress" and sol is not None:
        values = dict(sol.von_mises)
        low = 0.0
        peak = result["stress"]["max_von_mises_mpa"]
        title, unit, peak_text = "THERMAL STRESS (VON MISES)", "MPa", "MAX %s MPa" % ft.fem_label(peak)
        lines = ["TEMPERATURE %s TO %s C" % (ft.fem_label(t["min_c"]), ft.fem_label(t["max_c"]))]
        view_info = ("Thermal stress (von Mises)", "MPa", "max %s MPa" % ft.fem_label(peak))
    else:
        values, low = temps, t["min_c"]
        title, unit, peak_text = "TEMPERATURE", "C", "MAX %s C" % ft.fem_label(t["max_c"])
        lines = ["MIN %s C  MAX %s C  MEAN %s C" % (ft.fem_label(t["min_c"]), ft.fem_label(t["max_c"]),
                                                   ft.fem_label(t["mean_c"]))]
        if duration is not None:
            lines.append("AFTER %s S" % ft.fem_label(duration))
        view_info = ("Temperature" + (" after %s s" % ft.fem_label(duration) if duration is not None else ""),
                     "°C", "max %s °C" % ft.fem_label(t["max_c"]))
    if plot != "none":
        t0 = time.monotonic()
        data, note = ft._render(mesh, values, view, title, unit, peak_text, lines, low=low)
        result["time_s"]["plot"] = round(time.monotonic() - t0, 2)
        if data:
            from ..llm.types import ImageBlock

            images.append(ImageBlock(data, "image/png"))
            result["plot"] = "%s plot, %s view, in the attached image" % (
                "stress" if plot == "stress" else "temperature", view)
        elif note:
            result["plot"] = note
    if ctx.state.get("browser_view") and values:
        ft.keep_for_view(ctx, obj, mesh, values, *view_info, low=low)
    result["time_s"]["total"] = round(time.monotonic() - started, 2)
    ft.store_result(obj, shape, result)
    return ToolOutput(result, images)


def register(reg: ToolRegistry) -> None:
    faces = array({"type": "string"}, "Faces, e.g. ['Face3'].")
    heat_item = object_schema({
        "faces": array({"type": "string"}, "Faces the heat goes into, e.g. ['Face3'] (a chip's footprint, a "
                       "heater, a rubbing surface)."),
        "power_w": num("Heat in watts, spread evenly over the faces (negative takes heat away)."),
    }, required=["faces", "power_w"])
    convection_item = object_schema({
        "faces": array({"type": "string"}, "Faces the air or liquid flows over. Leave out for every face that "
                       "has no heat source, held temperature or insulation."),
        "coefficient": num("Film coefficient in W/(m^2 K): about 5 to 10 in still air, 25 to 100 with a fan, "
                           "500 to 5000 in flowing water.", minimum=0.0001),
        "ambient_c": num("Temperature of the air or liquid in °C (default ambient_c)."),
    }, required=["coefficient"])
    radiation_item = object_schema({
        "faces": array({"type": "string"}, "Faces that radiate. Leave out for every face that has no heat "
                       "source, held temperature or insulation."),
        "emissivity": num("0 to 1: about 0.9 for paint, plastics and anodised aluminium, 0.3 for oxidised "
                          "steel, 0.05 to 0.1 for bare polished metal.", minimum=0.001, maximum=1.0),
        "ambient_c": num("Temperature of the surroundings in °C (default ambient_c)."),
    }, required=["emissivity"])
    support_item = object_schema({
        "faces": faces,
        "fix": array(enum("Direction held.", ["x", "y", "z"]), "Directions held; the others are free."),
    }, required=["faces", "fix"])

    @reg.tool(
        "analyze_heat",
        """
        Heat transfer analysis (FEA) of one solid: how hot does it get, and how fast? Give what heats it
        (heat: watts into faces; heat_generation_w: watts made inside the part) and what cools it
        (convection: air or liquid over faces; radiation; temperatures: faces held at a temperature, such
        as a cooled base). Without duration_s it solves the steady state: the temperatures once nothing
        changes any more, the hottest and coldest places, the heat through each boundary (in and out must
        agree) and a colour plot. With duration_s it follows the part over that time from initial_c: a
        history of the lowest, highest and mean temperature, whether it has settled, and with target_c
        when that temperature is reached (how long until the heat sink is at 60 °C, how long a casting
        takes to cool). With fixed_faces, supports or symmetry_faces the steady state also gives the
        thermal stress and the safety factor: the part is free of stress at initial_c.
        A face with nothing on it is insulated. In still air give both convection (about 5 to 10
        W/(m^2 K)) and radiation: at these temperatures they carry similar amounts. The film coefficient
        decides the result and is only known roughly: state the value you assumed, and offer a second run
        with another. Meshes with Gmsh and solves with CalculiX, using the assigned material
        (set_material) or the one given; conductivity and specific heat are known for the built-in metals
        and plastics. The result is stored: stress_results returns it later under "heat".
        Constant material values, no flow simulation (the film coefficient stands for the air or liquid)
        and no radiation between faces of the part: a design check, not a certification.
        """,
        {
            "object": string("Object name or label of the solid to analyse."),
            "heat": array(heat_item, "Heat sources on faces."),
            "heat_generation_w": num("Heat in watts generated evenly inside the whole part (a current, "
                                     "absorbed radiation)."),
            "convection": array(convection_item, "Faces cooled (or warmed) by air or a liquid."),
            "radiation": array(radiation_item, "Faces that exchange heat with the surroundings by radiation."),
            "temperatures": array(object_schema({
                "faces": array({"type": "string"}, "Faces held at this temperature."),
                "temperature": num("°C."),
            }, required=["faces", "temperature"]), "Faces held at a temperature (a cooled plate, a boiling "
                                                 "liquid, a part clamped to something much larger)."),
            "insulated_faces": array({"type": "string"}, "Faces that exchange no heat (a symmetry cut, "
                                     "insulation): left out where convection or radiation name no faces."),
            "ambient_c": num("Temperature of the surroundings in °C (default %g)." % fem_heat.DEFAULT_TEMPERATURE),
            "initial_c": num("Temperature of the part at the start of a transient, and the temperature at which "
                             "it is free of thermal stress, in °C (default ambient_c)."),
            "duration_s": num("Follow the temperatures over this many seconds (transient). Leave out for the "
                              "steady state.", minimum=1e-6),
            "target_c": num("Transient: report when the part reaches this temperature in °C."),
            "fixed_faces": array({"type": "string"}, "Thermal stress: faces held fixed."),
            "supports": array(support_item, "Thermal stress: faces held in some directions only."),
            "symmetry_faces": array({"type": "string"}, "Faces on a symmetry plane: no heat crosses them, and "
                                    "for the thermal stress they are held normal to the face."),
            "report_faces": array({"type": "string"}, "Faces to report the mean, lowest and highest temperature "
                                  "on (and over time in a transient), e.g. where a sensor or a chip sits."),
            "material": string("Optional material for this analysis instead of the assigned one, e.g. 'copper'."),
            "conductivity_w_m_k": num("Optional thermal conductivity in W/(m K).", minimum=1e-6),
            "specific_heat_j_kg_k": num("Optional specific heat in J/(kg K) (transient).", minimum=1e-6),
            "density_kg_m3": num("Optional density in kg/m^3 (transient, for a material without one).",
                                 minimum=1e-6),
            "expansion_um_m_k": num("Optional thermal expansion in µm/(m·K), for the thermal stress.", minimum=0),
            "youngs_modulus_gpa": num("Optional Young's modulus in GPa, for the thermal stress.", minimum=0.0001),
            "poisson_ratio": num("Optional Poisson's ratio.", minimum=-0.99, maximum=0.499),
            "yield_strength_mpa": num("Optional yield strength in MPa, for the safety factor.", minimum=0.001),
            "mesh": enum("Mesh fineness: coarse (fast), medium (default) or fine.", list(fem.FINENESS),
                         default=fem.DEFAULT_FINENESS),
            "plot": enum("Picture to return: temperature (default), stress (the thermal stress, with supports) "
                         "or none.", ["temperature", "stress", "none"], default="temperature"),
            "view": enum("Camera direction of the plot.", ft.VIEWS, default="iso"),
        },
        required=["object"],
        mutates=True,
        category="inspect",
    )
    def analyze_heat(ctx: FreeCADContext, a: Dict[str, Any]):
        return analyze(ctx, a)
