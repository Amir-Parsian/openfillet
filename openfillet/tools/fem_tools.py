"""Structural analysis tools: analyze_stress and stress_results.

``analyze_stress`` runs a linear static (or, with analysis='modal', a natural frequency) finite
element analysis of one solid: the part is exported
as BREP, meshed in 10-node tetrahedra by Gmsh and solved by CalculiX (``ccx``), the mesher and
solver of FreeCAD's FEM workbench, run directly so that no analysis objects are added to the
document. Everything between the programs (mesh reading, loads, solver input, results) lives in
:mod:`openfillet.tools.fem` without FreeCAD; the plot in :mod:`openfillet.scene.fem_plot`.

The result summary is stored on the analysed object (``CopilotStress``, or ``CopilotModes`` for a
modal analysis: hidden JSON strings) so ``stress_results`` can report it later, and says when the
part has changed since. In the web app the coloured result is also kept for the 3D view
(:func:`view_result`). See docs/fem.md.
"""

from __future__ import annotations

import base64
import datetime
import json
import os
import shutil
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

from . import fem
from . import materials as mat
from .fc import FreeCADContext, document_shape, element_index, parse_subelements
from .registry import ToolError, ToolOutput, ToolRegistry, array, boolean, enum, integer, num, string, vec3

PROP_RESULT = "CopilotStress"
PROP_MODAL = "CopilotModes"
VIEWS = ["iso", "front", "back", "top", "bottom", "left", "right"]
PLOT_SIZE = (960, 640)
PLOT_TIME_LIMIT = 90.0
MAX_MESH_ATTEMPTS = 3
# Poisson's ratio assumed when a material has a Young's modulus but no Poisson's ratio.
POISSON_BY_CATEGORY = {"plastic": 0.38, "wood": 0.35}
DEFAULT_POISSON = 0.3

_PREFS = {
    "ccx": ("User parameter:BaseApp/Preferences/Mod/Fem/Ccx", "UseStandardCcxLocation", "ccxBinaryPath"),
    "gmsh": ("User parameter:BaseApp/Preferences/Mod/Fem/Gmsh", "UseStandardGmshLocation", "gmshBinaryPath"),
}


# ----------------------------------------------------------------------
# finding Gmsh and CalculiX the way FreeCAD does
# ----------------------------------------------------------------------

def preferred_path(App: Any, program: str) -> Optional[str]:
    """The path set in FreeCAD's FEM preferences, if the user chose one."""
    group, use_standard, key = _PREFS[program]
    try:
        params = App.ParamGet(group)
        if params.GetBool(use_standard, True):
            return None
        path = params.GetString(key, "")
    except Exception:
        return None
    return path or None


def search_dirs(App: Any) -> List[str]:
    """Folders FreeCAD keeps its helper programs in: its ``bin`` folder (AppImage, Windows, macOS,
    conda), the folder of its Python, and the conda environment's."""
    out: List[str] = []
    home = ""
    try:
        home = App.getHomePath()
    except Exception:
        pass
    exe_dir = os.path.dirname(sys.executable or "")
    candidates: List[str] = []
    if home:
        candidates += [os.path.join(home, "bin"), os.path.join(home, "..", "bin"), os.path.join(home, "Library", "bin"),
                       os.path.join(home, "usr", "bin")]
    if exe_dir:
        candidates += [exe_dir, os.path.join(exe_dir, "..", "bin"), os.path.join(exe_dir, "Library", "bin")]
    prefix = os.environ.get("CONDA_PREFIX")
    if prefix:
        candidates += [os.path.join(prefix, "bin"), os.path.join(prefix, "Library", "bin")]
    for d in candidates:
        d = os.path.normpath(d)
        if d not in out:
            out.append(d)
    return out


def find_programs(App: Any) -> Tuple[str, str]:
    """(gmsh, ccx) paths, or a ToolError that says how to install the missing one."""
    dirs = search_dirs(App)
    ccx = fem.find_program("ccx", preferred_path(App, "ccx"), dirs)
    gmsh = fem.find_program("gmsh", preferred_path(App, "gmsh"), dirs)
    if not ccx:
        raise ToolError(fem.INSTALL_HELP["ccx"])
    if not gmsh:
        raise ToolError(fem.INSTALL_HELP["gmsh"])
    return gmsh, ccx


# ----------------------------------------------------------------------
# material
# ----------------------------------------------------------------------

def _quantity(material: Any, name: str, unit: str) -> Optional[float]:
    try:
        if not material.hasPhysicalProperty(name):
            return None
        q = material.getPhysicalValue(name)
    except Exception:
        return None
    if q is None:
        return None
    try:
        value = float(q.getValueAs(unit)) if (unit and hasattr(q, "getValueAs")) else float(q)
    except Exception:
        try:
            value = float(q)
        except Exception:
            return None
    return value


def library_mechanics(material: Any) -> Dict[str, Optional[float]]:
    """Young's modulus (MPa), Poisson's ratio and yield strength (MPa) of a FreeCAD library material."""
    return {"e": _quantity(material, "YoungsModulus", "MPa"), "nu": _quantity(material, "PoissonRatio", ""),
            "yield": _quantity(material, "YieldStrength", "MPa")}


def _library_material(uuid: Optional[str]) -> Any:
    manager = mat.material_manager()
    if manager is None or not uuid:
        return None
    try:
        return manager.getMaterial(uuid)
    except Exception:
        return None


def _shape_material_uuid(doc: Any, owner: str) -> Optional[str]:
    try:
        return str(doc.getObject(owner).ShapeMaterial.UUID)
    except Exception:
        return None


def elastic_material(ctx: FreeCADContext, obj: Any, a: Dict[str, Any]) -> Tuple[fem.ElasticMaterial, Dict[str, Any]]:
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
            library = _library_material(res.freecad_uuid)
    else:
        assigned = mat.object_material(obj)
        if assigned is not None:
            name, density, source = assigned.name, assigned.density, "assigned"
            builtin = mat.BY_NAME.get(assigned.name)
            if builtin is None and assigned.stored_in == "ShapeMaterial":
                library = _library_material(_shape_material_uuid(obj.Document, assigned.owner))
    e = nu = yld = None
    if builtin is not None:
        e = builtin.youngs_modulus_gpa * 1000.0 if builtin.youngs_modulus_gpa else None
        nu, yld = builtin.poisson_ratio, builtin.yield_strength_mpa
        if builtin.note:
            notes.append(builtin.note)
        if builtin.category == "wood":
            notes.append("wood is much weaker and softer across the grain; this isotropic analysis uses the "
                         "properties along the grain")
        if builtin.category == "plastic":
            notes.append("3D-printed parts are weaker between layers than the solid material's values; keep a "
                         "larger safety factor, or orient the print so the layers are not pulled apart")
    elif library is not None:
        mech = library_mechanics(library)
        e, nu, yld = mech["e"], mech["nu"], mech["yield"]
    if a.get("youngs_modulus_gpa") is not None:
        e = float(a["youngs_modulus_gpa"]) * 1000.0
    if a.get("poisson_ratio") is not None:
        nu = float(a["poisson_ratio"])
    if a.get("yield_strength_mpa") is not None:
        yld = float(a["yield_strength_mpa"])
    if name is None and e is None:
        raise ToolError("%s has no material. Assign one with set_material (e.g. 'aluminium 6061', 'S235', 'PLA'), "
                        "or pass material here, or youngs_modulus_gpa and poisson_ratio for a custom one"
                        % obj.Label)
    if e is None:
        raise ToolError("the material %s has no Young's modulus in OpenFillet's table or FreeCAD's library. Pass "
                        "youngs_modulus_gpa (and poisson_ratio, yield_strength_mpa) for it" % name)
    if nu is None:
        category = builtin.category if builtin is not None else ""
        nu = POISSON_BY_CATEGORY.get(category, DEFAULT_POISSON)
        notes.append("Poisson's ratio of %s is not known; assumed %g" % (name or "the material", nu))
    fem.material_check(e, nu)
    if yld is not None and yld <= 0:
        yld = None
    label = name or "Custom"
    em = fem.ElasticMaterial(label, e, nu, density, yld)
    info: Dict[str, Any] = {"name": label, "source": source or "given", "youngs_modulus_gpa": fem.sig(e / 1000.0),
                            "poisson_ratio": nu}
    if yld:
        info["yield_strength_mpa"] = fem.sig(yld)
    if density:
        info["density_kg_m3"] = fem.sig(density)
    if notes:
        info["notes"] = notes
    return em, info


# ----------------------------------------------------------------------
# inputs
# ----------------------------------------------------------------------

def face_numbers(names: List[Any], faces: int, what: str) -> List[int]:
    out: List[int] = []
    for n in parse_subelements(names, "Face"):
        i = element_index(n)
        if not 1 <= i <= faces:
            raise ToolError("%s: %s does not exist; the part has Face1 to Face%d (get_topology lists them)"
                            % (what, n, faces))
        if i not in out:
            out.append(i)
    if not out:
        raise ToolError("%s: name at least one face" % what)
    return out


def parse_loads(items: List[Dict[str, Any]], faces: int, fixed: List[int]) -> List[fem.Load]:
    loads: List[fem.Load] = []
    for k, item in enumerate(items, 1):
        where = "loads[%d]" % k
        nums = face_numbers(item.get("faces") or [], faces, where)
        clash = [f for f in nums if f in fixed]
        if clash:
            raise ToolError("%s: Face%d is also fixed; a fixed face cannot carry a load (its nodes cannot move)"
                            % (where, clash[0]))
        force, pressure, direction = item.get("force"), item.get("pressure"), item.get("direction")
        if (force is None) == (pressure is None):
            raise ToolError("%s: give either force (N) or pressure (MPa)" % where)
        if pressure is not None:
            if direction is not None:
                raise ToolError("%s: a pressure always acts normal to the face; give force with a direction for "
                                "a load in another direction" % where)
            loads.append(fem.Load(nums, pressure=float(pressure)))
        else:
            d = None
            if direction is not None:
                d = (float(direction[0]), float(direction[1]), float(direction[2]))
                if d == (0.0, 0.0, 0.0):
                    raise ToolError("%s: direction must not be [0, 0, 0]" % where)
            loads.append(fem.Load(nums, force=float(force), direction=d))
    return loads


def solid_of(obj: Any) -> Any:
    if obj.TypeId.startswith("Mesh::") or (getattr(obj, "Shape", None) is None and hasattr(obj, "Mesh")):
        raise ToolError("%s is a mesh; stress analysis needs a solid. Convert it with mesh_to_solid first" % obj.Label)
    if getattr(obj, "Shape", None) is None:
        raise ToolError("%s has no shape to analyse" % obj.Label)
    shape = document_shape(obj)
    if shape.isNull() or not shape.Solids:
        raise ToolError("%s is not a solid (check_geometry shows why); stress analysis needs a closed solid"
                        % obj.Label)
    if len(shape.Solids) > 1:
        raise ToolError("%s has %d separate solids. Fuse them into one solid first (boolean union), or analyse "
                        "them one at a time: parts that only touch are not connected in the analysis"
                        % (obj.Label, len(shape.Solids)))
    return shape


def _xyz(v: Any) -> Tuple[float, float, float]:
    return (float(v.x), float(v.y), float(v.z))


def fingerprint(shape: Any) -> List[float]:
    bb = shape.BoundBox
    return [round(float(shape.Volume), 3), round(float(shape.Area), 3), len(shape.Faces),
            round(bb.XLength, 3), round(bb.YLength, 3), round(bb.ZLength, 3)]


# ----------------------------------------------------------------------
# the analysis
# ----------------------------------------------------------------------

def _mesh(gmsh: str, workdir: str, brep: str, faces: int, size: float, fineness: fem.Fineness,
          deadline: float) -> Tuple[fem.Mesh, float, float]:
    """Mesh, coarsening when the node limit is exceeded. Returns (mesh, element size, seconds)."""
    took = 0.0
    for attempt in range(MAX_MESH_ATTEMPTS):
        geo = os.path.join(workdir, "part.geo")
        msh = os.path.join(workdir, "part.msh")
        with open(geo, "w") as fh:
            fh.write(fem.gmsh_script(brep, faces, size))
        timeout = max(5.0, min(fineness.mesh_timeout, deadline - time.monotonic()))
        # one thread: Gmsh meshes faces in parallel otherwise, and the mesh (and the result) changes a
        # little from run to run
        out, t = fem.run_program([gmsh, geo, "-3", "-o", msh, "-nt", "1"], workdir, timeout, "Gmsh")
        took += t
        fem.check_gmsh_output(out)
        if not os.path.isfile(msh):
            raise ToolError("Gmsh wrote no mesh: %s" % "\n".join(out.strip().splitlines()[-4:]))
        with open(msh) as fh:
            mesh = fem.read_msh(fh.read())
        nodes = len(mesh.used_nodes())
        if nodes <= fineness.max_nodes:
            return mesh, size, took
        if attempt == MAX_MESH_ATTEMPTS - 1:
            break
        size *= (nodes / float(fineness.max_nodes)) ** (1.0 / 3.0) * 1.1
    raise ToolError("the part needs more than %d nodes even with a coarser mesh. Use mesh='coarse', or "
                    "simplify the part (remove small fillets, text and holes that do not carry load)"
                    % fineness.max_nodes)


def _peak(mesh: fem.Mesh, values: Dict[int, float]) -> Tuple[float, Optional[int]]:
    """The largest value on the boundary and its node."""
    surface = {n for t in mesh.tris for n in t if n in values}
    if not surface:
        return 0.0, None
    node = max(surface, key=lambda n: values[n])
    return values[node], node


def _render(mesh: fem.Mesh, values: Dict[int, float], view: str, title: str, unit: str, peak_text: str,
            lines: List[str], displacement: Optional[Dict[int, List[float]]] = None,
            scale: float = 0.0) -> Tuple[Optional[str], Optional[str]]:
    """(base64 PNG, note): ``values`` on the mesh boundary, optionally on the deformed shape."""
    from ..scene.fem_plot import plot_scene, render_plot
    from ..scene.raster import Camera, RenderTimeout

    hi, peak_node = _peak(mesh, values)
    scene = plot_scene(mesh.nodes, mesh.tris, mesh.tri_face, values, 0.0, hi, displacement, scale)
    peak = None
    if peak_node is not None:
        p, u = mesh.nodes[peak_node], (displacement or {}).get(peak_node) or (0.0, 0.0, 0.0)
        peak = tuple(p[k] + scale * u[k] for k in range(3))
    try:
        png = render_plot(scene, Camera.standard(view), PLOT_SIZE[0], PLOT_SIZE[1], title, unit, 0.0, hi,
                          peak, peak_text, lines, time_limit=PLOT_TIME_LIMIT)
    except RenderTimeout:
        return None, "the plot took too long to draw and was left out"
    return base64.b64encode(png).decode("ascii"), None


def _plot_values(sol: fem.Solution, kind: str) -> Tuple[Dict[int, float], str, str]:
    """(nodal values, title, unit) of a static result plot."""
    if kind == "displacement":
        return {n: fem.norm(u[:3]) for n, u in sol.displacement.items()}, "DISPLACEMENT", "mm"
    return dict(sol.von_mises), "VON MISES STRESS", "MPa"


def _plot(sol: fem.Solution, kind: str, view: str, summary: Dict[str, Any], material: fem.ElasticMaterial,
          fixed: List[int], loads: List[fem.Load]) -> Tuple[Optional[str], Optional[str]]:
    """(base64 PNG, note): the stress or displacement plot."""
    values, title, unit = _plot_values(sol, kind)
    if kind == "displacement":
        peak_text = "MAX %s mm" % fem_label(summary["displacement"]["max_displacement_mm"])
    else:
        peak_text = "MAX %s MPa" % fem_label(summary["stress"]["max_von_mises_mpa"])
    lines = ["FIXED: %s" % " ".join("FACE%d" % f for f in fixed)[:70],
             "LOADS: %s" % " ".join("FACE%d" % f for ld in loads for f in ld.faces)[:70]]
    sf = summary.get("safety", {}).get("safety_factor")
    if sf is not None and kind != "displacement":
        lines.append("YIELD %s MPa  SAFETY FACTOR %s" % (fem_label(material.yield_strength_mpa or 0), fem_label(sf)))
    return _render(sol.mesh, values, view, title, unit, peak_text, lines)


def mode_values(shape: Dict[int, List[float]]) -> Dict[int, float]:
    """A mode shape's motion at each node as a share of its largest (0 to 1): a mode has no amplitude
    of its own, only a shape."""
    mag = {n: fem.norm(u[:3]) for n, u in shape.items()}
    top = max(mag.values()) if mag else 0.0
    return {n: (v / top if top > 0 else 0.0) for n, v in mag.items()}


def _plot_mode(mesh: fem.Mesh, shape: Dict[int, List[float]], mode: int, freq: float, view: str,
               diagonal: float, fixed: List[int]) -> Tuple[Optional[str], Optional[str]]:
    """(base64 PNG, note): a mode shape, drawn deformed (largest motion 8 % of the part's size)."""
    values = mode_values(shape)
    top = max((fem.norm(u[:3]) for u in shape.values()), default=0.0)
    scale = 0.08 * diagonal / top if top > 0 else 0.0
    lines = ["FIXED: %s" % " ".join("FACE%d" % f for f in fixed)[:70],
             "SHAPE EXAGGERATED; NO REAL AMPLITUDE"]
    return _render(mesh, values, view, "MODE %d  %s HZ" % (mode, fem_label(freq)), "OF MAX", "MOVES MOST",
                   lines, shape, scale)


def fem_label(x: float) -> str:
    from ..scene.fem_plot import label

    return label(float(x))


def _summary_line(label: str, out: Dict[str, Any]) -> str:
    s, d, sf = out["stress"], out["displacement"], out["safety"]
    where = ", ".join(s.get("faces") or s.get("nearest_faces") or [])
    text = "%s: max von Mises stress %g MPa%s" % (label, s["max_von_mises_mpa"], " at %s" % where if where else "")
    if s.get("at_support"):
        text += " (at a fixed face"
        away = s.get("away_from_supports")
        text += "; %g MPa away from the supports)" % away["max_von_mises_mpa"] if away else ")"
    text += ", max displacement %g mm" % d["max_displacement_mm"]
    if sf.get("safety_factor") is not None:
        text += ", safety factor %g against yield (%g MPa)" % (sf["safety_factor"], sf["yield_strength_mpa"])
        if sf["safety_factor"] < 1:
            text += ": the part yields"
    return text + "."


def _modal_line(label: str, out: Dict[str, Any]) -> str:
    first = out["modes"][0]
    text = "%s: natural frequencies %s Hz; the first, %g Hz, moves most along %s%s" % (
        label, ", ".join("%g" % f for f in out["frequencies_hz"]), first["frequency_hz"],
        first["moves_most_along"], " at %s" % ", ".join(first["moves_most_at"]) if first["moves_most_at"] else "")
    exc = out.get("excitation")
    if exc and "nearest_mode" in exc:
        text += ". Against %g Hz: %s (nearest mode %d at %g Hz, %gx)" % (
            exc["frequency_hz"], exc["verdict"], exc["nearest_mode"], exc["nearest_frequency_hz"], exc["ratio"])
    return text + "."


def _solve(ccx: str, workdir: str, deck: str, fineness: fem.Fineness, deadline: float,
           threads: int) -> Tuple[str, float]:
    """Run CalculiX on ``deck``; (its output, seconds)."""
    with open(os.path.join(workdir, "job.inp"), "w") as fh:
        fh.write(deck)
    timeout = max(10.0, min(fineness.solve_timeout, deadline - time.monotonic() + 30.0))
    out, took = fem.run_program([ccx, "-i", "job"], workdir, timeout, "CalculiX", env=fem.solver_env(threads))
    fem.check_ccx_output(out)
    return out, took


def _read(workdir: str, name: str) -> str:
    path = os.path.join(workdir, name)
    if not os.path.isfile(path):
        return ""
    with open(path) as fh:
        return fh.read()


def analyze(ctx: FreeCADContext, a: Dict[str, Any]) -> ToolOutput:
    started = time.monotonic()
    modal = a.get("analysis") == "modal"
    obj = ctx.get(a["object"])
    shape = solid_of(obj)
    nfaces = len(shape.Faces)
    fixed = face_numbers(a.get("fixed_faces") or [], nfaces, "fixed_faces")
    loads = [] if modal else parse_loads(a.get("loads") or [], nfaces, fixed)
    gravity = (0.0, 0.0, -fem.GRAVITY_MM_S2) if a.get("gravity") and not modal else None
    if not modal and not loads and gravity is None:
        raise ToolError("no loads: give loads (force in N or pressure in MPa on faces) or gravity=true")
    modes = int(a.get("modes") or fem.DEFAULT_MODES)
    excitation = a.get("excitation_hz")
    material, mat_info = elastic_material(ctx, obj, a)
    if (gravity is not None or modal) and not material.density_kg_m3:
        raise ToolError("%s needs a density: assign a material with set_material or pass material"
                        % ("a modal analysis" if modal else "gravity"))
    fineness = fem.FINENESS[a.get("mesh") or fem.DEFAULT_FINENESS]
    gmsh, ccx = find_programs(ctx.App)

    bb = shape.BoundBox
    diagonal = float(bb.DiagonalLength)
    size = fem.element_size(fineness, diagonal, abs(float(shape.Volume)), float(shape.Area))
    threads = fem.default_threads()
    deadline = started + fineness.mesh_timeout + fineness.solve_timeout
    workdir = tempfile.mkdtemp(prefix="openfillet_fem_")
    keep = bool(os.environ.get("OPENFILLET_FEM_KEEP"))
    try:
        brep = os.path.join(workdir, "part.brep")
        shape.exportBrep(brep)
        mesh, size, mesh_time = _mesh(gmsh, workdir, brep, nfaces, size, fineness, deadline)
        fem.check_face_numbers(mesh, [(float(f.Area), _xyz(f.CenterOfMass)) for f in shape.Faces], diagonal)
        missing = [f for f in fixed + [f for ld in loads for f in ld.faces] if f not in set(mesh.tri_face)]
        if missing:
            raise ToolError("the mesh has no elements on Face%d (a face too small for the mesh?). Pick a larger "
                            "face, or use a finer mesh" % missing[0])
        fixed_nodes = mesh.face_nodes(fixed)
        solve_time = 0.0
        if modal:
            _out, solve_time = _solve(ccx, workdir, fem.ccx_input(mesh, material, fixed_nodes, {}, modes),
                                      fineness, deadline, threads)
            freqs, masses = fem.read_eigen(_read(workdir, "job.dat"))
            shapes = fem.mode_shapes(fem.read_frd_blocks(_read(workdir, "job.frd")))
        else:
            forces, applied = fem.nodal_loads(mesh, loads)
            if gravity is not None:
                forces, weight = fem.body_loads(mesh, material.density_kg_m3 or 0.0, gravity, forces)
                applied = [applied[k] + weight[k] for k in range(3)]
            deck = fem.ccx_input(mesh, material, fixed_nodes, forces)
            for attempt in range(2):
                _out, took = _solve(ccx, workdir, deck, fineness, deadline, threads)
                solve_time += took
                frd = fem.read_frd(_read(workdir, "job.frd"))
                dat = _read(workdir, "job.dat")
                reaction = fem.support_reaction(fem.read_reaction_totals(dat), forces, fixed_nodes) if dat else None
                if fem.balanced(reaction, applied):
                    break
                if attempt == 1:
                    raise ToolError("the solver's result does not balance the loads (support reaction %s N for "
                                    "loads of %s N), so it cannot be trusted. Try mesh='coarse' or 'fine' "
                                    "(another mesh), and check that the part is one valid solid (check_geometry)"
                                    % ([fem.sig(c) for c in reaction or []], [fem.sig(c) for c in applied]))
    finally:
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)

    result: Dict[str, Any] = {"object": obj.Name}
    if obj.Label != obj.Name:
        result["label"] = obj.Label
    view = a.get("view") or "iso"
    plot = a.get("plot") or "stress"
    if modal:
        summary = fem.modal_summary(mesh, freqs, shapes, masses, fem.total_mass_t(mesh, material.density_kg_m3 or 0),
                                    size, diagonal, excitation)
        result["analysis"] = "modal"
        result["summary"] = _modal_line(obj.Label, summary)
        result.update(summary)
        exc = summary.get("excitation") or {}
        shown = int(exc.get("nearest_mode") or 1)  # the mode the plot and the 3D view show
        freq = summary["frequencies_hz"][shown - 1]
        view_values = mode_values(shapes[shown - 1])
        view_info = ("Mode %d: %s Hz (relative motion)" % (shown, fem_label(freq)), "of max", "moves most")
    else:
        sol = fem.solution(mesh, frd, reaction)
        min_dim = min(bb.XLength, bb.YLength, bb.ZLength)
        summary = fem.summarize(sol, material, fixed, applied, size, diagonal, min_dim)
        result["summary"] = _summary_line(obj.Label, summary)
        result.update(summary)
        kind = "displacement" if plot == "displacement" else "stress"
        view_values = _plot_values(sol, kind)[0]
        view_info = (("Displacement", "mm", "max %s mm" % fem_label(summary["displacement"]["max_displacement_mm"]))
                     if kind == "displacement" else
                     ("Von Mises stress", "MPa", "max %s MPa" % fem_label(summary["stress"]["max_von_mises_mpa"])))
    result["material"] = mat_info
    result["supports"] = ["Face%d (fixed)" % f for f in fixed]
    if modal:
        if a.get("loads") or a.get("gravity"):
            result["note"] = "loads and gravity do not change the natural frequencies of a linear analysis; ignored"
    else:
        result["loads"] = [ld.describe() for ld in loads] + (["gravity (self-weight), -Z"] if gravity else [])
    result["mesh"] = {"fineness": fineness.name, "element_size_mm": fem.sig(size, 3),
                      "nodes": len(mesh.used_nodes()), "elements": len(mesh.tets),
                      "element_type": "10-node tetrahedra (C3D10)"}
    result["time_s"] = {"mesh": round(mesh_time, 2), "solve": round(solve_time, 2)}

    images = []
    if plot != "none":
        t0 = time.monotonic()
        if modal:
            data, note = _plot_mode(mesh, shapes[shown - 1], shown, freq, view, diagonal, fixed)
            what = "mode %d shape" % shown
        else:
            data, note = _plot(sol, kind, view, summary, material, fixed, loads)
            what = "%s plot" % kind
        result["time_s"]["plot"] = round(time.monotonic() - t0, 2)
        if data:
            from ..llm.types import ImageBlock

            images.append(ImageBlock(data, "image/png"))
            result["plot"] = "%s, %s view, in the attached image" % (what, view)
        elif note:
            result["plot"] = note
    if ctx.state.get("browser_view"):
        keep_for_view(ctx, obj, mesh, view_values, *view_info)
    result["time_s"]["total"] = round(time.monotonic() - started, 2)
    store_result(obj, shape, result)
    return ToolOutput(result, images)


# ----------------------------------------------------------------------
# the result in the web app's 3D view
# ----------------------------------------------------------------------

VIEW_STATE = "fem_view"


def keep_for_view(ctx: FreeCADContext, obj: Any, mesh: fem.Mesh, values: Dict[int, float], title: str, unit: str,
                  peak_label: str) -> None:
    """Keep the result coloured on the mesh boundary for the browser's 3D view (see view_result)."""
    from ..scene.fem_plot import view_payload
    from ..scene.tessellate import geometry_key

    hi, peak = _peak(mesh, values)
    payload = view_payload(mesh.nodes, mesh.tris, mesh.tri_face, values, 0.0, hi)
    previous = ctx.state.get(VIEW_STATE) or {}
    # a new id for every result (and after a restart of the app): the browser shows it again when it changes
    rid = max(int(time.time() * 1000), int(previous.get("payload", {}).get("id", 0)) + 1)
    payload.update({"id": rid, "object": obj.Name,
                    "label": obj.Label, "title": title, "unit": unit, "peak_label": peak_label,
                    "peak": [round(c, 4) for c in mesh.nodes[peak][:3]] if peak is not None else None})
    ctx.state[VIEW_STATE] = {"object": obj.Name, "geometry_key": geometry_key(obj, exact=False), "payload": payload}


def view_result(ctx: FreeCADContext) -> Optional[Dict[str, Any]]:
    """The last analysis result for the 3D view, or None when there is none or its part has changed."""
    from ..scene.tessellate import geometry_key

    kept = ctx.state.get(VIEW_STATE)
    if not kept:
        return None
    doc = ctx.App.ActiveDocument
    obj = doc.getObject(kept["object"]) if doc is not None else None
    if obj is None or geometry_key(obj, exact=False) != kept["geometry_key"]:
        return None
    return kept["payload"]


def _prop(result: Dict[str, Any]) -> str:
    return PROP_MODAL if result.get("analysis") == "modal" else PROP_RESULT


def store_result(obj: Any, shape: Any, result: Dict[str, Any]) -> None:
    """Keep the summary on the object (a hidden property, saved in the file) for stress_results: the
    last static analysis in CopilotStress, the last modal one in CopilotModes."""
    prop = _prop(result)
    stored = dict(result)
    stored.pop("time_s", None)
    stored.pop("plot", None)
    stored["analysed_at"] = datetime.datetime.now().replace(microsecond=0).isoformat()
    stored["fingerprint"] = fingerprint(shape)
    if prop not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", prop, mat.PROP_GROUP,
                        "Last %s analysis (JSON, set by OpenFillet)" % ("modal" if prop == PROP_MODAL else "stress"))
        try:
            obj.setPropertyStatus(prop, ["Hidden"])
        except Exception:  # pragma: no cover - older FreeCAD
            pass
    setattr(obj, prop, json.dumps(stored, sort_keys=True))


def _stored(obj: Any, prop: str, now: Optional[List[float]]) -> Optional[Dict[str, Any]]:
    if prop not in obj.PropertiesList or not getattr(obj, prop):
        return None
    try:
        data = json.loads(getattr(obj, prop))
    except ValueError:
        return {"error": "the stored analysis cannot be read; run analyze_stress again"}
    old = data.pop("fingerprint", None)
    data["stale"] = bool(old is not None and now is not None and old != now)
    if data["stale"]:
        data["note"] = ("the part has changed since this analysis (%s); run analyze_stress again for current "
                        "results" % data.get("analysed_at", "earlier"))
    return data


def stored_result(ctx: FreeCADContext, obj: Any) -> Dict[str, Any]:
    """The last static analysis, with the last modal one under "modal" (or the modal one alone)."""
    try:
        now: Optional[List[float]] = fingerprint(document_shape(obj))
    except Exception:
        now = None
    static, modal = _stored(obj, PROP_RESULT, now), _stored(obj, PROP_MODAL, now)
    if static is None and modal is None:
        raise ToolError("%s has no stress or modal analysis yet; run analyze_stress" % obj.Label)
    if static is None:
        return modal  # type: ignore[return-value]
    if "error" in static and modal is None:
        raise ToolError("the stored stress analysis of %s cannot be read; run analyze_stress again" % obj.Label)
    if modal is not None:
        static["modal"] = modal
    return static


def register(reg: ToolRegistry) -> None:
    load_item = {
        "type": "object",
        "properties": {
            "faces": array({"type": "string"}, "Faces the load acts on, e.g. ['Face6']."),
            "force": num("Total force in N, spread evenly over the faces."),
            "direction": vec3("Direction of the force in global axes, e.g. [0, 0, -1] for down. Omit to push "
                              "into the faces (normal to them)"),
            "pressure": num("Pressure in MPa (N/mm^2) pushing into the faces; negative pulls. 1 bar = 0.1 MPa."),
        },
        "required": ["faces"],
    }

    @reg.tool(
        "analyze_stress",
        """
        Linear static stress analysis (FEA) of one solid: will it hold? Fix the faces that are bolted,
        clamped or resting on supports, apply forces (N) or pressures (MPa) on faces and optionally the
        part's own weight. Meshes with Gmsh in 10-node tetrahedra and solves with CalculiX, using the
        assigned material (set_material) or the one given. Returns the maximum von Mises stress and the
        maximum displacement with their location and faces, the safety factor against yield, the
        support reaction (should balance the loads), mesh size and time, warnings, and a colour plot
        of the stress (or displacement) to look at. analysis='modal' instead finds the lowest natural
        frequencies and mode shapes (no loads needed) and, with excitation_hz, whether a mode is near
        that frequency or its double (will it resonate at the motor's speed?). Linear elastic, small
        deformation, no contact: a design check, not a certification.
        """,
        {
            "object": string("Object name or label of the solid to analyse."),
            "fixed_faces": array({"type": "string"}, "Faces held fixed (no movement at all), e.g. ['Face1']: "
                                 "faces bolted, clamped, welded or resting on the support."),
            "loads": array(load_item, "Loads on faces: force (N, with an optional direction) or pressure (MPa)."),
            "gravity": boolean("Add the part's own weight (gravity along -Z; needs a density).", default=False),
            "material": string("Optional material for this analysis instead of the assigned one, e.g. 'S355'."),
            "youngs_modulus_gpa": num("Optional Young's modulus in GPa (for materials without one).", minimum=0.0001),
            "poisson_ratio": num("Optional Poisson's ratio.", minimum=-0.99, maximum=0.499),
            "yield_strength_mpa": num("Optional yield strength in MPa, for the safety factor.", minimum=0.001),
            "mesh": enum("Mesh fineness: coarse (fast check, seconds), medium (default), fine (closer stresses "
                         "at fillets and holes, minutes).", list(fem.FINENESS), default=fem.DEFAULT_FINENESS),
            "plot": enum("Picture to return: von Mises stress (default), displacement, or none.",
                         ["stress", "displacement", "none"], default="stress"),
            "view": enum("Camera direction of the plot.", VIEWS, default="iso"),
            "analysis": enum("static (stresses under the loads, default) or modal (natural frequencies).",
                             ["static", "modal"], default="static"),
            "modes": integer("Modal: how many natural frequencies, lowest first.", minimum=1, maximum=fem.MAX_MODES,
                             default=fem.DEFAULT_MODES),
            "excitation_hz": num("Modal: a frequency the part is shaken at (motor speed in rev/s, mains 50 or "
                                 "60 Hz), to check for resonance.", minimum=0.001),
        },
        required=["object", "fixed_faces"],
        mutates=True,
        category="inspect",
    )
    def analyze_stress(ctx: FreeCADContext, a: Dict[str, Any]):
        return analyze(ctx, a)

    @reg.tool(
        "stress_results",
        """
        The last analyze_stress result stored on an object (saved in the document): stresses,
        displacement, safety factor, supports, loads, material and mesh (and the last modal analysis
        under "modal"), with stale=true when the part has changed since. Use it to answer follow-up questions without solving again.
        """,
        {"object": string("Object name or label.")},
        required=["object"],
        category="inspect",
    )
    def stress_results(ctx: FreeCADContext, a: Dict[str, Any]):
        return stored_result(ctx, ctx.get(a["object"]))
