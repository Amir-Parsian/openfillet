"""Structural analysis tools: analyze_stress and stress_results.

``analyze_stress`` runs a static (or, with analysis='modal', a natural frequency, or with
analysis='buckling' a linear buckling) finite element analysis of one solid: the part is exported
as BREP, meshed in 10-node tetrahedra by Gmsh and solved by CalculiX (``ccx``), the mesher and
solver of FreeCAD's FEM workbench, run directly so that no analysis objects are added to the
document. Everything between the programs (mesh reading, loads, solver input, results) lives in
:mod:`openfillet.tools.fem` without FreeCAD; the plot in :mod:`openfillet.scene.fem_plot`.

The result summary is stored on the analysed object (``CopilotStress``, or ``CopilotModes`` for a
modal analysis: hidden JSON strings) so ``stress_results`` can report it later, and says when the
part has changed since. In the web app the coloured result is also kept for the 3D view
(:func:`view_result`). A static analysis can add a fatigue check, a fracture check for brittle
materials and a mesh-convergence check (:mod:`openfillet.tools.fem_checks`), and can include large
deflections, yielding (:mod:`openfillet.tools.fem_plastic`) and, for a part that is free to move,
inertia relief (:mod:`openfillet.tools.fem_relief`). See docs/fem.md.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime
import json
import os
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from . import fem
from . import fem_checks
from . import fem_more
from . import fem_plastic
from . import fem_relief
from . import heat
from . import materials as mat
from .fc import FreeCADContext, document_shape, element_index, parse_subelements
from .registry import (
    ToolError, ToolOutput, ToolRegistry, array, boolean, enum, integer, num, object_schema, string, vec3,
)

PROP_RESULT = "CopilotStress"
PROP_MODAL = "CopilotModes"
PROP_BUCKLING = "CopilotBuckling"
PROP_VIBRATION = "CopilotVibration"  # the last analyze_vibration result (vibration_tools.py)
PROP_HEAT = "CopilotHeat"  # the last analyze_heat (heat_tools)
VIEWS = ["iso", "front", "back", "top", "bottom", "left", "right"]
PLOT_SIZE = (960, 640)
PLOT_TIME_LIMIT = 90.0
MAX_MESH_ATTEMPTS = 3
# Poisson's ratio assumed when a material has a Young's modulus but no Poisson's ratio.
POISSON_BY_CATEGORY = {"plastic": 0.38, "wood": 0.35, "elastomer": 0.49}
DEFAULT_POISSON = 0.3
# Materials whose library strengths this linear, isotropic analysis must not turn into a safety factor.
NO_STRENGTH_CHECK = {
    "elastomer": "rubber stretches far beyond what a linear analysis describes: the result shows the stiffness at "
                 "small strains, and no safety factor is computed",
    "composite": "a laminate is far weaker across its thickness and between its plies than in its plane: this "
                 "isotropic analysis computes no safety factor. Compare the stresses with the laminate's "
                 "strengths, or pass tensile_strength_mpa for a check against one value",
}
LOW_ELONGATION = 5.0  # percent at break: below it a material with a yield point has little reserve beyond it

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
    """Young's modulus (MPa), Poisson's ratio, the yield, tensile and compressive strengths (MPa) and the
    elongation at break (percent) of a FreeCAD library material."""
    return {"e": _quantity(material, "YoungsModulus", "MPa"), "nu": _quantity(material, "PoissonRatio", ""),
            "yield": _quantity(material, "YieldStrength", "MPa"),
            "tensile": _quantity(material, "UltimateTensileStrength", "MPa"),
            "compressive": _quantity(material, "CompressiveStrength", "MPa"),
            "elongation": _quantity(material, "UltimateStrain", "")}  # percent in FreeCAD's library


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
    e = nu = yld = alpha = uts = ucs = elong = None
    if builtin is not None:
        elong = builtin.elongation_percent
        alpha = builtin.thermal_expansion_um_m_k * 1e-6 if builtin.thermal_expansion_um_m_k else None
        e = builtin.youngs_modulus_gpa * 1000.0 if builtin.youngs_modulus_gpa else None
        nu, yld = builtin.poisson_ratio, builtin.yield_strength_mpa
        uts, ucs = builtin.tensile_strength_mpa, builtin.compressive_strength_mpa
        if builtin.note:
            notes.append(builtin.note)
        if builtin.category in NO_STRENGTH_CHECK:
            yld = uts = ucs = None
            notes.append(NO_STRENGTH_CHECK[builtin.category])
        elongation = builtin.elongation_percent
        if yld and elongation is not None and elongation < LOW_ELONGATION:
            notes.append("%s breaks at about %g %% elongation: it has little reserve beyond its yield strength, so "
                         "keep a larger safety factor where the stress peaks" % (builtin.name, elongation))
        if builtin.category == "wood":
            notes.append("wood is much weaker and softer across the grain; this isotropic analysis uses the "
                         "properties along the grain")
        if builtin.category == "plastic" and yld:
            # A plastic that yields is checked against its yield strength. Its tensile strength would only
            # feed the fatigue check's S-N line, which is the metals': without it that check bounds the mean
            # stress by the yield strength and estimates no finite life.
            uts = None
        if builtin.category == "plastic":
            notes.append("3D-printed parts are weaker between layers than the solid material's values; keep a "
                         "larger safety factor, or orient the print so the layers are not pulled apart")
    elif library is not None:
        mech = library_mechanics(library)
        e, nu, yld = mech["e"], mech["nu"], mech["yield"]
        uts, ucs = mech.get("tensile"), mech.get("compressive")
        elong = mech.get("elongation")
    if a.get("elongation_percent") is not None:
        elong = float(a["elongation_percent"])
    if a.get("youngs_modulus_gpa") is not None:
        e = float(a["youngs_modulus_gpa"]) * 1000.0
    if a.get("poisson_ratio") is not None:
        nu = float(a["poisson_ratio"])
    if a.get("yield_strength_mpa") is not None:
        yld = float(a["yield_strength_mpa"])
    if a.get("tensile_strength_mpa") is not None:
        uts = float(a["tensile_strength_mpa"])
    if a.get("compressive_strength_mpa") is not None:
        ucs = float(a["compressive_strength_mpa"])
    if a.get("expansion_um_m_k") is not None:
        alpha = float(a["expansion_um_m_k"]) * 1e-6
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
    uts = uts if uts and uts > 0 else None
    ucs = ucs if ucs and ucs > 0 else None
    elong = elong if elong and elong > 0 else None
    if yld and uts and uts < yld:
        raise ToolError("the tensile strength (%g MPa) is below the yield strength (%g MPa); check the values"
                        % (uts, yld))
    label = name or "Custom"
    # measured fatigue data belong to the table's own strength, not to a given one
    own = builtin is not None and a.get("tensile_strength_mpa") is None
    em = fem.ElasticMaterial(label, e, nu, density, yld, alpha, uts, ucs,
                             builtin.category if builtin is not None else "", builtin.key if own else "",
                             elongation_percent=elong)
    info: Dict[str, Any] = {"name": label, "source": source or "given", "youngs_modulus_gpa": fem.sig(e / 1000.0),
                            "poisson_ratio": nu}
    if yld:
        info["yield_strength_mpa"] = fem.sig(yld)
    if uts and (not yld or a.get("fatigue") is not None or a.get("plasticity")):
        info["tensile_strength_mpa"] = fem.sig(uts)  # only where it is used: brittle fracture, fatigue, hardening
    if elong and a.get("plasticity"):
        info["elongation_percent"] = fem.sig(elong)
    if density:
        info["density_kg_m3"] = fem.sig(density)
    if alpha and a.get("temperature_change"):
        info["thermal_expansion_um_m_k"] = fem.sig(alpha * 1e6)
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


def edge_numbers(names: List[Any], edges: int) -> List[int]:
    out: List[int] = []
    for n in parse_subelements(names, "Edge"):
        i = element_index(n)
        if not 1 <= i <= edges:
            raise ToolError("refine_edges: %s does not exist; the part has Edge1 to Edge%d" % (n, edges))
        if i not in out:
            out.append(i)
    return out


def _vec(value: Any, what: str) -> Tuple[float, float, float]:
    try:
        v = (float(value[0]), float(value[1]), float(value[2]))
    except (TypeError, ValueError, IndexError):
        raise ToolError("%s must be three numbers [x, y, z], got %r" % (what, value))
    return v


def parse_loads(items: List[Dict[str, Any]], faces: int, fixed: List[int]) -> List[fem.Load]:
    loads: List[fem.Load] = []
    for k, item in enumerate(items, 1):
        where = "loads[%d]" % k
        nums = face_numbers(item.get("faces") or [], faces, where)
        clash = [f for f in nums if f in fixed]
        if clash:
            raise ToolError("%s: Face%d is also a support; a supported face cannot carry a load (its nodes are held)"
                            % (where, clash[0]))
        force, pressure, direction = item.get("force"), item.get("pressure"), item.get("direction")
        torque = item.get("torque")
        if item.get("moment") is not None:
            if force is not None or pressure is not None or torque is not None:
                raise ToolError("%s: give a moment on its own; put a force on the same faces as a separate load, "
                                "or give force, direction and point for a force acting away from the faces" % where)
            m = _vec(item["moment"], "%s: moment" % where)
            if m == (0.0, 0.0, 0.0):
                raise ToolError("%s: moment must not be [0, 0, 0]" % where)
            loads.append(fem.Load(nums, moment=(m[0] * 1000.0, m[1] * 1000.0, m[2] * 1000.0)))
            continue
        if torque is not None:
            if force is not None or pressure is not None:
                raise ToolError("%s: give a torque on its own; put a force or pressure on the same faces as a "
                                "separate load" % where)
            axis = item.get("axis") if item.get("axis") is not None else direction
            if axis is None:
                raise ToolError("%s: a torque needs its axis, e.g. axis [0, 0, 1] (right-hand rule: the thumb along "
                                "the axis, the fingers turn the way the torque does)" % where)
            ax = _vec(axis, "%s: axis" % where)
            if ax == (0.0, 0.0, 0.0):
                raise ToolError("%s: axis must not be [0, 0, 0]" % where)
            point = _vec(item["point"], "%s: point" % where) if item.get("point") is not None else None
            loads.append(fem.Load(nums, torque=float(torque) * 1000.0, direction=ax, point=point))
            continue
        if (force is None) == (pressure is None):
            raise ToolError("%s: give either force (N), pressure (MPa) or torque (N*m)" % where)
        if item.get("bearing"):
            if force is None or direction is None:
                raise ToolError("%s: a bearing load needs force (N) and the direction the pin or shaft pushes"
                                % where)
            d = _vec(direction, "%s: direction" % where)
            if d == (0.0, 0.0, 0.0):
                raise ToolError("%s: direction must not be [0, 0, 0]" % where)
            loads.append(fem.Load(nums, force=float(force), direction=d, bearing=True))
            continue
        if item.get("point") is not None and force is not None:
            if direction is None:
                raise ToolError("%s: a force at a point (a remote load) needs its direction" % where)
            d = _vec(direction, "%s: direction" % where)
            if d == (0.0, 0.0, 0.0):
                raise ToolError("%s: direction must not be [0, 0, 0]" % where)
            loads.append(fem.Load(nums, force=float(force), direction=d, point=_vec(item["point"], "%s: point"
                                                                                       % where), remote=True))
            continue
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


def parse_supports(a: Dict[str, Any], faces: int) -> List[fem.Support]:
    """fixed_faces, supports (sliding: some directions held), symmetry_faces and displacements as supports.
    Symmetry faces get their direction once the mesh is known (values filled in by the caller)."""
    out: List[fem.Support] = []
    if a.get("fixed_faces"):
        out.append(fem.Support(face_numbers(a["fixed_faces"], faces, "fixed_faces"), {1: 0.0, 2: 0.0, 3: 0.0}))
    for k, item in enumerate(a.get("supports") or [], 1):
        where = "supports[%d]" % k
        nums = face_numbers(item.get("faces") or [], faces, where)
        held = item.get("fix") or []
        if isinstance(held, str):
            held = [c for c in held.replace(",", " ").split() if c] if " " in held or "," in held else list(held)
        dofs = {}
        for c in held:
            key = str(c).strip().lower()
            if key not in fem.DOFS:
                raise ToolError("%s: fix lists the directions held: x, y and/or z, got %r" % (where, c))
            dofs[fem.DOFS[key]] = 0.0
        if not dofs:
            raise ToolError("%s: say which directions are held, e.g. fix ['z'] for a face resting on a floor "
                            "that it can slide along" % where)
        out.append(fem.Support(nums, dofs, "fixed" if len(dofs) == 3 else "sliding"))
    if a.get("symmetry_faces"):
        for f in face_numbers(a["symmetry_faces"], faces, "symmetry_faces"):
            out.append(fem.Support([f], {}, "symmetry"))
    for k, item in enumerate(a.get("displacements") or [], 1):
        where = "displacements[%d]" % k
        nums = face_numbers(item.get("faces") or [], faces, where)
        values = {}
        for axis, dof in fem.DOFS.items():
            if item.get(axis) is not None:
                values[dof] = float(item[axis])
        if not values:
            raise ToolError("%s: give how far the faces move in mm along x, y and/or z (0 holds them there; "
                            "a direction left out is free)" % where)
        out.append(fem.Support(nums, values, "displacement"))
    if not out and not a.get("springs"):
        raise ToolError("no supports: give fixed_faces (held completely), supports (held in some directions), "
                        "symmetry_faces, displacements or springs")
    seen: Dict[int, str] = {}
    for sup in out:
        for f in sup.faces:
            if f in seen and (seen[f] != sup.kind or sup.kind in ("symmetry", "displacement")):
                raise ToolError("Face%d is in two supports (%s and %s); give each face one support"
                                % (f, seen[f], sup.kind))
            seen[f] = sup.kind
    return out


def parse_springs(a: Dict[str, Any], faces: int, fixed_faces: List[int]) -> List[fem_more.Spring]:
    """Elastic supports. A spring may share faces with supports that hold some directions (a face that
    slides on a soft floor), not with fixed faces, where it would carry nothing."""
    out: List[fem_more.Spring] = []
    seen = set(fixed_faces)
    for k, item in enumerate(a.get("springs") or [], 1):
        where = "springs[%d]" % k
        nums = face_numbers(item.get("faces") or [], faces, where)
        clash = [f for f in nums if f in seen]
        if clash:
            raise ToolError("Face%d is fixed or on another spring; a spring on it would carry nothing" % clash[0])
        seen.update(nums)
        stiffness, modulus = item.get("stiffness"), item.get("modulus")
        if (stiffness is None) == (modulus is None):
            raise ToolError("%s: give stiffness (N/mm, for all the faces together) or modulus (N/mm^3, a foundation's "
                            "stiffness per unit area)" % where)
        value = float(stiffness if stiffness is not None else modulus)
        if not value > 0:
            raise ToolError("%s: the stiffness must be positive" % where)
        dirs = item.get("direction") or "normal"
        dirs = [dirs] if isinstance(dirs, str) else list(dirs)
        dirs = [str(d).strip().lower() for d in dirs]
        bad = [d for d in dirs if d not in fem_more.SPRING_DIRECTIONS]
        if bad or ("normal" in dirs and len(dirs) > 1):
            raise ToolError("%s: direction is normal (default), or x, y and/or z" % where)
        out.append(fem_more.Spring(nums, stiffness=float(stiffness) if stiffness is not None else None,
                                   modulus=float(modulus) if modulus is not None else None, directions=dirs))
    return out


def parse_temperatures(a: Dict[str, Any], faces: int) -> List[fem_more.FaceTemperature]:
    out: List[fem_more.FaceTemperature] = []
    seen: set = set()
    for k, item in enumerate(a.get("temperatures") or [], 1):
        where = "temperatures[%d]" % k
        nums = face_numbers(item.get("faces") or [], faces, where)
        if seen & set(nums):
            raise ToolError("%s: Face%d has two temperatures" % (where, sorted(seen & set(nums))[0]))
        seen.update(nums)
        try:
            t = float(item.get("temperature"))
        except (TypeError, ValueError):
            raise ToolError("%s: give the faces' temperature in °C" % where)
        out.append(fem_more.FaceTemperature(nums, t))
    return out


def parse_rotation(item: Dict[str, Any]) -> Tuple[float, Tuple[float, float, float], Tuple[float, float, float]]:
    rpm = item.get("rpm")
    try:
        rpm = float(rpm)
    except (TypeError, ValueError):
        raise ToolError("rotation needs rpm, the speed in revolutions per minute")
    if not rpm > 0:
        raise ToolError("rotation: rpm must be positive")
    axis = _vec(item.get("axis") or [0, 0, 1], "rotation: axis")
    if axis == (0.0, 0.0, 0.0):
        raise ToolError("rotation: axis must not be [0, 0, 0]")
    point = _vec(item.get("point") or [0, 0, 0], "rotation: point")
    return rpm, axis, point


def parse_fatigue(item: Any, material: fem.ElasticMaterial) -> Optional[Dict[str, Any]]:
    """The fatigue check's inputs, checked against the material before anything is meshed."""
    if item is None:
        return None
    if item.get("stress_ratio") is None:
        raise ToolError("fatigue: give stress_ratio, the smallest load of a cycle divided by the largest: -1 when "
                        "the load reverses fully (a rotating shaft, vibration), 0 when it is applied and removed, "
                        "0.5 when it varies between half and all of the given load")
    spec: Dict[str, Any] = {"stress_ratio": float(item["stress_ratio"])}
    if not -1.0 <= spec["stress_ratio"] < 1.0:
        raise ToolError("fatigue: stress_ratio must be from -1 (fully reversed) to below 1; give the loads at "
                        "their largest and the ratio for the other end of the cycle")
    if item.get("cycles") is not None:
        spec["cycles"] = float(item["cycles"])
        if spec["cycles"] < 1:
            raise ToolError("fatigue: cycles must be at least 1")
    for key in ("surface", "reliability", "endurance_limit_mpa", "factor"):
        if item.get(key) is not None:
            spec[key] = item[key]
    # raises when the material cannot be estimated, with what to pass instead
    fem_checks.fatigue_strength(material.category, material.tensile_strength_mpa, material.yield_strength_mpa,
                                spec.get("endurance_limit_mpa"), spec.get("surface"),
                                float(spec.get("factor") or 1.0), spec.get("reliability"), material.key)
    return spec


def check_limits(fineness: fem.Fineness) -> fem.Fineness:
    """Node and time limits for a convergence check's finer mesh: those of the next finer setting."""
    names = list(fem.FINENESS)
    nxt = fem.FINENESS[names[min(names.index(fineness.name) + 1, len(names) - 1)]]
    return dataclasses.replace(fineness, max_nodes=nxt.max_nodes, mesh_timeout=nxt.mesh_timeout,
                               solve_timeout=nxt.solve_timeout)


def solid_of(obj: Any, what: str = "stress analysis") -> Any:
    if obj.TypeId.startswith("Mesh::") or (getattr(obj, "Shape", None) is None and hasattr(obj, "Mesh")):
        raise ToolError("%s is a mesh; %s needs a solid. Convert it with mesh_to_solid first" % (obj.Label, what))
    if getattr(obj, "Shape", None) is None:
        raise ToolError("%s has no shape to analyse" % obj.Label)
    shape = document_shape(obj)
    if shape.isNull() or not shape.Solids:
        raise ToolError("%s is not a solid (check_geometry shows why); %s needs a closed solid"
                        % (obj.Label, what))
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
          deadline: float, refine: Optional[Tuple[List[int], float]] = None, refine_edges: List[int] = (),
          refine_points: List[Tuple[float, float, float]] = ()) -> Tuple[fem.Mesh, float, float]:
    """Mesh, coarsening when the node limit is exceeded. Returns (mesh, element size, seconds)."""
    took = 0.0
    for attempt in range(MAX_MESH_ATTEMPTS):
        geo = os.path.join(workdir, "part.geo")
        msh = os.path.join(workdir, "part.msh")
        with open(geo, "w") as fh:
            fh.write(fem.gmsh_script(brep, faces, size,
                                     refine=(refine[0], size / refine[1]) if refine else None,
                                     refine_edges=refine_edges, refine_points=refine_points))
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
            scale: float = 0.0, low: float = 0.0) -> Tuple[Optional[str], Optional[str]]:
    """(base64 PNG, note): ``values`` on the mesh boundary, optionally on the deformed shape."""
    from ..scene.fem_plot import plot_scene, render_plot
    from ..scene.raster import Camera, RenderTimeout

    hi, peak_node = _peak(mesh, values)
    scene = plot_scene(mesh.nodes, mesh.tris, mesh.tri_face, values, low, hi, displacement, scale)
    peak = None
    if peak_node is not None:
        p, u = mesh.nodes[peak_node], (displacement or {}).get(peak_node) or (0.0, 0.0, 0.0)
        peak = tuple(p[k] + scale * u[k] for k in range(3))
    try:
        png = render_plot(scene, Camera.standard(view), PLOT_SIZE[0], PLOT_SIZE[1], title, unit, low, hi,
                          peak, peak_text, lines, time_limit=PLOT_TIME_LIMIT)
    except RenderTimeout:
        return None, "the plot took too long to draw and was left out"
    return base64.b64encode(png).decode("ascii"), None


def _plot_values(sol: fem.Solution, kind: str) -> Tuple[Dict[int, float], str, str]:
    """(nodal values, title, unit) of a static result plot."""
    if kind == "temperature":
        return dict(getattr(sol, "temperature", None) or {}), "TEMPERATURE", "C"
    if kind == "displacement":
        return {n: fem.norm(u[:3]) for n, u in sol.displacement.items()}, "DISPLACEMENT", "mm"
    if kind == "plastic_strain":  # in percent; zero everywhere when nothing has yielded
        strain = getattr(sol, "plastic_strain", None) or {}
        return {n: 100.0 * strain.get(n, 0.0) for n in sol.von_mises}, "EQUIVALENT PLASTIC STRAIN", "PERCENT"
    return dict(sol.von_mises), "VON MISES STRESS", "MPa"


def _plot(sol: fem.Solution, kind: str, view: str, summary: Dict[str, Any], material: fem.ElasticMaterial,
          fixed: List[int], loads: List[fem.Load]) -> Tuple[Optional[str], Optional[str]]:
    """(base64 PNG, note): the stress or displacement plot."""
    values, title, unit = _plot_values(sol, kind)
    if kind == "temperature":
        lo = min(values.values()) if values else 0.0
        hi = max(values.values()) if values else 0.0
        return _render(sol.mesh, values, view, title, unit, "MAX %s C" % fem_label(hi),
                       ["MIN %s C  MAX %s C" % (fem_label(lo), fem_label(hi))], low=lo)
    plasticity = summary.get("plasticity") or {}
    if kind == "displacement":
        peak_text = "MAX %s mm" % fem_label(summary["displacement"]["max_displacement_mm"])
    elif kind == "plastic_strain":
        peak_text = "MAX %s PERCENT" % fem_label(plasticity.get("max_plastic_strain_percent") or 0.0)
    else:
        peak_text = "MAX %s MPa" % fem_label(summary["stress"]["max_von_mises_mpa"])
    lines = ["FREE PART: INERTIA RELIEF" if summary.get("inertia_relief") else
             "FIXED: %s" % " ".join("FACE%d" % f for f in fixed)[:70],
             "LOADS: %s" % " ".join("FACE%d" % f for ld in loads for f in ld.faces)[:70]]
    if plasticity.get("yielded"):
        lines.append("YIELDED: %s PERCENT OF THE VOLUME" % fem_label(plasticity["yielded_volume_percent"]))
    elif plasticity:
        lines.append("NO YIELDING")
    sf = summary.get("safety", {}).get("safety_factor")
    if sf is not None and kind != "displacement":
        if material.yield_strength_mpa:
            lines.append("YIELD %s MPa  SAFETY FACTOR %s" % (fem_label(material.yield_strength_mpa), fem_label(sf)))
        else:
            lines.append("TENSILE STRENGTH %s MPa  SAFETY FACTOR %s" % (
                fem_label(material.tensile_strength_mpa or 0), fem_label(sf)))
    return _render(sol.mesh, values, view, title, unit, peak_text, lines)


def mode_values(shape: Dict[int, List[float]]) -> Dict[int, float]:
    """A mode shape's motion at each node as a share of its largest (0 to 1): a mode has no amplitude
    of its own, only a shape."""
    mag = {n: fem.norm(u[:3]) for n, u in shape.items()}
    top = max(mag.values()) if mag else 0.0
    return {n: (v / top if top > 0 else 0.0) for n, v in mag.items()}


def _plot_mode(mesh: fem.Mesh, shape: Dict[int, List[float]], mode: int, freq: float, view: str,
               diagonal: float, fixed: List[int], kind: str = "modal",
               caption: str = "") -> Tuple[Optional[str], Optional[str]]:
    """(base64 PNG, note): a mode shape, drawn deformed (largest motion 8 % of the part's size).
    ``caption`` replaces the line that lists the fixed faces."""
    values = mode_values(shape)
    top = max((fem.norm(u[:3]) for u in shape.values()), default=0.0)
    scale = 0.08 * diagonal / top if top > 0 else 0.0
    lines = [caption or "FIXED: %s" % " ".join("FACE%d" % f for f in fixed)[:70],
             "SHAPE EXAGGERATED; NO REAL AMPLITUDE"]
    title = ("BUCKLING MODE %d  FACTOR %s" if kind == "buckling" else "MODE %d  %s HZ") % (mode, fem_label(freq))
    return _render(mesh, values, view, title, "OF MAX", "MOVES MOST", lines, shape, scale)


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
    if s.get("at_sharp_corner") or (s.get("away_from_supports") or {}).get("at_sharp_corner"):
        text += " (at a sharp inside corner: the value depends on the mesh)"
    text += ", max displacement %g mm" % d["max_displacement_mm"]
    if sf.get("safety_factor") is not None and "yield_strength_mpa" in sf:
        text += ", safety factor %g against yield (%g MPa)" % (sf["safety_factor"], sf["yield_strength_mpa"])
        if sf["safety_factor"] < 1:
            text += ": the part yields"
    elif sf.get("safety_factor") is not None:
        text += ", safety factor %g against fracture (brittle; tensile strength %g MPa)" % (
            sf["safety_factor"], sf["tensile_strength_mpa"])
        if sf["safety_factor"] < 1:
            text += ": the part cracks"
    text += "."
    if out.get("large_deflection"):
        text += " Large deflections included."
    plasticity = out.get("plasticity")
    if plasticity:
        text += " Plastic analysis: %s" % plasticity["verdict"]
        if plasticity.get("yielded"):
            text += " (largest plastic strain %g %%)" % plasticity["max_plastic_strain_percent"]
        text += "."
        left = plasticity.get("permanent")
        if left and plasticity.get("yielded"):
            text += " After unloading %g mm of deformation stays, with residual stress up to %g MPa." % (
                left["max_displacement_mm"], left["max_residual_stress_mpa"])
        elif left:
            text += " After unloading nothing stays."
    relief = out.get("inertia_relief")
    if relief:
        text += (" Free part (inertia relief): the loads accelerate it at %g m/s^2 and %g rad/s^2, and its "
                 "inertia balances them." % (fem.sig(fem.norm(relief["acceleration_m_s2"])),
                                             fem.sig(fem.norm(relief["angular_acceleration_rad_s2"]))))
    fatigue = out.get("fatigue")
    if fatigue:
        text += " Fatigue: %s" % fatigue["verdict"]
        away = fatigue.get("away_from_supports")
        if away:
            text += " (at a fixed face; away from the supports it %s)" % away["verdict"]
        text += "."
    conv = out.get("convergence")
    if conv:
        text += " Mesh: %s." % conv["verdict"].split(":")[0]
    return text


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


def _buckling_line(label: str, out: Dict[str, Any]) -> str:
    low = out.get("lowest_buckling_factor")
    if low is None:
        return "%s: no positive buckling factor (factors %s): it does not buckle under these loads as given." % (
            label, ", ".join("%g" % f for f in out["buckling_factors"]))
    return "%s: lowest buckling factor %g (the loads x %g would buckle it); it %s." % (label, low, low, out["verdict"])


def _solve(ccx: str, workdir: str, deck: str, fineness: fem.Fineness, deadline: float,
           threads: int) -> Tuple[str, float]:
    """Run CalculiX on ``deck``; (its output, seconds)."""
    for old in ("job.frd", "job.dat"):  # never read an earlier run's results
        if os.path.isfile(os.path.join(workdir, old)):
            os.remove(os.path.join(workdir, old))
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
    kind_of_analysis = a.get("analysis") or "static"
    modal = kind_of_analysis == "modal"
    buckling = kind_of_analysis == "buckling"
    obj = ctx.get(a["object"])
    shape = solid_of(obj)
    nfaces = len(shape.Faces)
    relief = bool(a.get("inertia_relief"))
    if relief:
        held = [key for key in ("fixed_faces", "supports", "symmetry_faces", "displacements", "springs") if a.get(key)]
        if held:
            raise ToolError("inertia_relief analyses a part that is free to move, with its own inertia balancing "
                            "the loads, so nothing holds it: leave out %s (or leave out inertia_relief to analyse "
                            "the part as held there)" % ", ".join(held))
    supports = [] if relief else parse_supports(a, nfaces)
    support_faces = [f for sup in supports for f in sup.faces]
    springs = parse_springs(a, nfaces, [f for sup in supports if sup.kind == "fixed" for f in sup.faces])
    face_temps = [] if modal else parse_temperatures(a, nfaces)
    if a.get("plot") == "temperature" and not face_temps and not a.get("heat_analysis"):
        raise ToolError("plot='temperature' needs temperatures (faces held at temperatures) or heat_analysis in a "
                        "static analysis")
    clamp_faces = [f for sup in supports if sup.kind in ("fixed", "displacement") for f in sup.faces]
    loads = [] if modal else parse_loads(a.get("loads") or [], nfaces, support_faces)
    gravity = (0.0, 0.0, -fem.GRAVITY_MM_S2) if a.get("gravity") and not modal else None
    gravity_text = "gravity (self-weight), -Z"
    if a.get("gravity_direction") is not None and not modal:  # gravity along another direction of the document
        down = _vec(a["gravity_direction"], "gravity_direction")
        if not fem.norm(down) > 0:
            raise ToolError("gravity_direction must not be [0, 0, 0]: give the direction gravity pulls in, e.g. "
                            "[0, 0, -1] for down along Z, or leave it and gravity out for no weight")
        gravity = (fem.GRAVITY_MM_S2 * down[0] / fem.norm(down), fem.GRAVITY_MM_S2 * down[1] / fem.norm(down),
                   fem.GRAVITY_MM_S2 * down[2] / fem.norm(down))
        if gravity != (0.0, 0.0, -fem.GRAVITY_MM_S2):
            gravity_text = "gravity (self-weight) along [%s]" % ", ".join("%g" % fem.sig(c / fem.GRAVITY_MM_S2)
                                                                         for c in gravity)
    rotation = parse_rotation(a["rotation"]) if a.get("rotation") and not modal else None
    dtemp = float(a["temperature_change"]) if a.get("temperature_change") and not modal else None
    moved = any(sup.kind == "displacement" and any(v for v in sup.values.values()) for sup in supports)
    heat_case: Optional[heat.HeatCase] = None
    heat_k, heat_at = 0.0, ""
    if a.get("heat_analysis"):
        if modal or buckling:
            raise ToolError("heat_analysis belongs to a static analysis; leave it out of a %s analysis"
                            % kind_of_analysis)
        if face_temps or dtemp is not None:
            raise ToolError("heat_analysis already gives the temperatures (those of the last analyze_heat); leave "
                            "out temperatures and temperature_change")
        heat_case, heat_k, stored_heat = stored_heat_case(obj, shape)
        heat_at = str(stored_heat.get("analysed_at") or "")
    if not modal and not loads and gravity is None and rotation is None and dtemp is None and not moved \
            and not face_temps and heat_case is None:
        raise ToolError("no loads: give loads (force in N, pressure in MPa, torque or moment in N*m on faces), "
                        "gravity=true, rotation, temperature_change, temperatures, heat_analysis or displacements "
                        "that move faces")
    if buckling and (dtemp is not None or moved or face_temps):
        raise ToolError("a buckling analysis takes forces, pressures, torques, gravity and rotation; leave out "
                        "temperature_change, temperatures and moved faces")
    if face_temps and dtemp is not None:
        raise ToolError("give either temperature_change (the whole part) or temperatures (faces held at "
                        "temperatures), not both")
    modes = int(a.get("modes") or (fem.DEFAULT_BUCKLING_MODES if buckling else fem.DEFAULT_MODES))
    excitation = a.get("excitation_hz")
    nonlinear = bool(a.get("large_deflection"))
    converge = bool(a.get("check_convergence"))
    plastic, unload = bool(a.get("plasticity")), bool(a.get("unload"))
    for given, option in ((nonlinear, "large_deflection"), (converge, "check_convergence"),
                          (a.get("fatigue") is not None, "fatigue"), (plastic, "plasticity"), (unload, "unload"),
                          (relief, "inertia_relief")):
        if given and (modal or buckling):
            raise ToolError("%s belongs to a static analysis; leave it out of a %s analysis"
                            % (option, kind_of_analysis))
    if unload and not plastic:
        raise ToolError("unload belongs to a plastic analysis (an elastic part springs back completely): set "
                        "plasticity=true with it, or leave it out")
    for option in ("hardening_curve", "tangent_modulus_gpa"):
        if a.get(option) is not None and not plastic:
            raise ToolError("%s says how the material goes on past its yield strength: set plasticity=true with it, "
                            "or leave it out" % option)
    if a.get("plot") == "plastic_strain" and not plastic:
        raise ToolError("plot='plastic_strain' needs plasticity=true")
    if plastic:
        for given, why in (
                (a.get("fatigue") is not None, "fatigue: the stress-life check needs elastic stresses, and a part "
                 "that yields under its repeated load is not a fatigue design. Run the two separately"),
                (converge, "check_convergence: it would solve the plastic analysis twice. Check the mesh with a "
                 "linear analysis first, then run plasticity on the mesh that converged"),
                (dtemp is not None or bool(face_temps), "temperature_change and temperatures: yielding under "
                 "thermal stress is not supported. Leave one out"),
                (heat_case is not None, "heat_analysis: yielding under thermal stress is not supported. Leave one "
                 "out"),
                (relief, "inertia_relief: yielding of a free part is not supported. Leave one out"),
                (unload and moved, "unload with displacements: unload takes forces away, and a moved face stays "
                 "moved. Give the force instead (support_reactions_n of a run with displacements reports it)")):
            if given:
                raise ToolError("plasticity does not go with %s" % why)
    if relief:
        if nonlinear:
            raise ToolError("inertia_relief does not go with large_deflection: a free part's large movement is its "
                            "rigid-body motion, which simulate_dynamics follows. Leave one out")
        if dtemp is not None or face_temps or heat_case is not None:
            raise ToolError("inertia_relief does not go with temperature_change, temperatures or heat_analysis. "
                            "Leave one out")
    if nonlinear and (face_temps or heat_case is not None):
        raise ToolError("large_deflection does not go with temperatures (faces held at temperatures) or "
                        "heat_analysis; use temperature_change for the whole part, or leave large_deflection out")
    material, mat_info = elastic_material(ctx, obj, a)
    fatigue = parse_fatigue(a.get("fatigue"), material)
    if (gravity is not None or rotation is not None or modal or relief) and not material.density_kg_m3:
        raise ToolError("%s needs a density: assign a material with set_material or pass material"
                        % ("a modal analysis" if modal else "inertia relief (the part's mass balances the loads)"
                           if relief else "gravity" if gravity else "rotation"))
    hardening = fem_plastic.hardening(a, material, large_strain=nonlinear) if plastic else None
    if hardening is not None and a.get("hardening_curve") is not None:
        # the test's own yield strength counts, for the safety factor too
        start = hardening.points[0][0]
        if material.yield_strength_mpa and abs(start / material.yield_strength_mpa - 1.0) > 0.001:
            mat_info.setdefault("notes", []).append(
                "the yield strength is the hardening curve's first point (%g MPa), not the material's %g MPa"
                % (fem.sig(start), fem.sig(material.yield_strength_mpa)))
        material = dataclasses.replace(material, yield_strength_mpa=start)
        mat_info["yield_strength_mpa"] = fem.sig(start)
    if (dtemp is not None or face_temps or heat_case is not None) and not material.expansion_per_k:
        raise ToolError("a temperature change needs the material's thermal expansion: assign a material that has "
                        "one, or pass expansion_um_m_k (e.g. 23 for aluminium, 12 for steel)")
    fineness = fem.FINENESS[a.get("mesh") or fem.DEFAULT_FINENESS]
    refine = None
    refine_edges = edge_numbers(a["refine_edges"], len(shape.Edges)) if a.get("refine_edges") else []
    refine_points = [_vec(p, "refine_points[%d]" % (k + 1)) for k, p in enumerate(a.get("refine_points") or [])]
    if a.get("refine_faces") or refine_edges or refine_points:
        refine = (face_numbers(a["refine_faces"], nfaces, "refine_faces") if a.get("refine_faces") else [],
                  float(a.get("refine_factor") or fem.REFINE_FACTOR))
    report_faces = face_numbers(a["report_faces"], nfaces, "report_faces") if a.get("report_faces") else []
    gmsh, ccx = find_programs(ctx.App)

    bb = shape.BoundBox
    diagonal = float(bb.DiagonalLength)
    size = fem.element_size(fineness, diagonal, abs(float(shape.Volume)), float(shape.Area))
    threads = fem.default_threads()
    deadline = started + fineness.mesh_timeout + fineness.solve_timeout
    workdir = tempfile.mkdtemp(prefix="openfillet_fem_")
    keep = bool(os.environ.get("OPENFILLET_FEM_KEEP"))
    temperature = (fem.REFERENCE_TEMPERATURE, fem.REFERENCE_TEMPERATURE + dtemp) if dtemp is not None else None
    brep = os.path.join(workdir, "part.brep")

    def solve_on(size: float, limits: fem.Fineness, deadline: float) -> SimpleNamespace:
        """Mesh with elements of ``size`` and solve; everything the result is made from."""
        r = SimpleNamespace(reactions=[], reaction=None, frd={}, solve_time=0.0, applied=[0.0, 0.0, 0.0],
                            scale=None, freqs=[], masses={}, shapes=[], factors=[], plastic=None, body=None,
                            relief=None)
        r.mesh, r.size, r.mesh_time = _mesh(gmsh, workdir, brep, nfaces, size, limits, deadline, refine,
                                            refine_edges, refine_points)
        mesh = r.mesh
        fem.check_face_numbers(mesh, [(float(f.Area), _xyz(f.CenterOfMass)) for f in shape.Faces], diagonal)
        missing = [f for f in support_faces + [f for ld in loads for f in ld.faces] +
                   [f for sp in springs for f in sp.faces] + [f for ft in face_temps for f in ft.faces] +
                   (heat_case.faces() if heat_case is not None else [])
                   if f not in set(mesh.tri_face)]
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
        r.inclined = any(sup.normal is not None for sup in supports)
        r.spring_deck = None
        if springs:
            r.spring_deck = fem_more.spring_deck(
                mesh.nodes, lambda fs: [t for t, f in zip(mesh.tris, mesh.tri_face) if f in set(fs)],
                lambda t: fem.tri_area_normal(mesh, t), springs, max(mesh.nodes) + 1, len(mesh.tets) + 1)
        plain = all(sup.kind == "fixed" for sup in supports) and len(supports) == 1
        fixed_nodes = fem.support_nodes(mesh, supports)
        general = None if plain and temperature is None and not buckling and not springs and not face_temps \
            and heat_case is None else supports
        thermal = heat.Coupled(heat.Boundary(mesh), heat_case, heat_k) if heat_case is not None else None
        if modal:
            _out, r.solve_time = _solve(ccx, workdir, fem.ccx_input(mesh, material, fixed_nodes, {}, modes,
                                                                    supports=general, springs=r.spring_deck),
                                        limits, deadline, threads)
            r.freqs, r.masses = fem.read_eigen(_read(workdir, "job.dat"))
            r.shapes = fem.mode_shapes(fem.read_frd_blocks(_read(workdir, "job.frd")))
            return r
        forces, applied = fem.nodal_loads(mesh, loads)
        if gravity is not None:
            forces, weight = fem.body_loads(mesh, material.density_kg_m3 or 0.0, gravity, forces)
            applied = [applied[k] + weight[k] for k in range(3)]
        if rotation is not None and not relief:
            forces, spin = fem.centrifugal_loads(mesh, material.density_kg_m3 or 0.0, rotation[0], rotation[1],
                                                 rotation[2], forces)
            applied = [applied[k] + spin[k] for k in range(3)]
        restraint: List[Tuple[int, int]] = []
        given = 0.0
        if relief:
            # a free part spins about its centre of mass, and its inertia takes the loads: add the inertia
            # forces, and hold six directions that then carry nothing
            r.body = fem_relief.rigid_body(mesh, material.density_kg_m3 or 0.0)
            if rotation is not None:
                forces = fem_relief.spin_loads(r.body, rotation[0], rotation[1], forces)
            given = fem.load_scale(forces, applied)  # the size of the loads before they are balanced
            forces, r.relief = fem_relief.balance(mesh, r.body, forces)
            applied = list(r.relief["residual_force"])
            restraint = fem_relief.restraint(mesh, r.body)
            fixed_nodes = sorted({n for n, _dof in restraint})
        r.applied, r.scale = applied, max(given, fem.load_scale(forces, applied))
        r.forces = forces
        # the nodes of each support and spring, for their own reactions (see fem.support_owners)
        r.holder_nodes = fem.support_owners(mesh, supports) + (
            list(r.spring_deck.per_spring) if r.spring_deck is not None else [])
        deck = fem.ccx_input(mesh, material, fixed_nodes, forces, supports=general, temperature=temperature,
                             buckling=modes if buckling else 0, springs=r.spring_deck,
                             face_temperatures=face_temps, nonlinear=nonlinear, restraint=restraint,
                             thermal=thermal)
        if buckling:
            _out, r.solve_time = _solve(ccx, workdir, deck, limits, deadline, threads)
            r.factors = fem.read_buckling(_read(workdir, "job.dat"))
            r.shapes = fem.mode_shapes(fem.read_frd_blocks(_read(workdir, "job.frd")))
            return r
        for attempt in range(2):
            _out, took = _solve(ccx, workdir, deck, limits, deadline, threads)
            r.solve_time += took
            frd = fem.read_frd(_read(workdir, "job.frd"))
            if r.spring_deck is not None:  # the springs' ground nodes are not part of the solid
                frd = {k: {n: v for n, v in d.items() if n not in r.spring_deck.ground} for k, d in frd.items()}
            r.frd = frd
            dat = _read(workdir, "job.dat")
            r.reactions = fem.read_reaction_list(dat) if dat else []
            r.reaction = fem.support_reaction(r.reactions[-1] if r.reactions else None, forces,
                                              fixed_nodes) if dat else None
            if moved or r.inclined or fem.balanced(r.reaction, applied, scale=r.scale):
                break  # moved faces: the supports take whatever force moving them needs
            if attempt == 1:
                raise ToolError("the solver's result does not balance the loads (support reaction %s N for "
                                "loads of %s N), so it cannot be trusted. Try mesh='coarse' or 'fine' "
                                "(another mesh), and check that the part is one valid solid "
                                "(check_geometry)" % ([fem.sig(c) for c in r.reaction or []],
                                                      [fem.sig(c) for c in applied]))
        if relief:
            held = fem_relief.restraint_reactions(fem_relief.read_node_forces(dat), forces, restraint)
            r.relief["reactions"] = held
            if held is not None and max(abs(c) for c in held) > fem_relief.REACTION_TOLERANCE * (r.scale or 0.0):
                raise ToolError("inertia relief: the nodes that stop the part drifting carry force (up to %s N "
                                "for loads of about %s N), so the loads and the inertia forces are not in "
                                "balance and the result cannot be trusted. Try mesh='coarse' or 'fine' (another "
                                "mesh)" % (fem.sig(max(abs(c) for c in held), 3), fem.sig(r.scale or 0.0, 3)))
            r.frd["DISP"], r.relief["shift"], r.relief["turn"] = fem_relief.mean_axes(mesh, r.body, r.frd["DISP"])
        if hardening is not None:
            # the elastic solution above says whether anything yields and how much an elastic part gives
            elastic = fem.solution(mesh, r.frd, r.reaction)
            held_before = list(r.reactions)
            r.plastic = SimpleNamespace(
                solved=False, linear_peak=max(elastic.von_mises.values()), ratio=None, strain={}, elements={},
                moved=False,
                linear_displacement=max(fem.norm(u[:3]) for u in elastic.displacement.values()), unloaded=None)
            if r.plastic.linear_peak > fem_plastic.NO_YIELD_MARGIN * (material.yield_strength_mpa or 0.0):
                more = limits.solve_timeout * (fem_plastic.TIME_FACTOR - 1.0)
                slow = dataclasses.replace(limits, solve_timeout=limits.solve_timeout * fem_plastic.TIME_FACTOR)
                deck = fem.ccx_input(mesh, material, fixed_nodes, forces, supports=general, springs=r.spring_deck,
                                     nonlinear=nonlinear, plastic=hardening.points, unload=unload)
                try:
                    _out, took = _solve(ccx, workdir, deck, slow, deadline + more, threads)
                except fem.ProgramError as exc:
                    if "did not converge" in str(exc):
                        raise fem_plastic.collapse_error(_read(workdir, "job.sta"), nonlinear)
                    if "took longer than" in str(exc):
                        raise fem.ProgramError(
                            "the plastic solution took longer than %d seconds and was stopped: it solves the part "
                            "many times over as the yielding spreads. Use mesh='coarse' with refine_faces where "
                            "the stress peaks, or analyse half the part with symmetry_faces"
                            % int(slow.solve_timeout))
                    raise
                r.solve_time += took
                steps = fem_plastic.split_steps(fem.read_frd_blocks(_read(workdir, "job.frd")))
                if r.spring_deck is not None:
                    steps = [{k: {n: v for n, v in d.items() if n not in r.spring_deck.ground} for k, d in st.items()}
                             for st in steps]
                if not steps or not steps[0].get("DISP") or not steps[0].get("STRESS"):
                    raise ToolError("CalculiX wrote no results for the plastic solution")
                dat = _read(workdir, "job.dat")
                printed = fem.read_reaction_list(dat)
                r.reactions = printed[:len(printed) // 2] if unload else printed  # those under load
                r.reaction = fem.support_reaction(r.reactions[-1] if r.reactions else None, forces, fixed_nodes)
                loaded = steps[0]
                r.plastic.strain = fem_plastic.nodal_strain(loaded)
                loaded["STRESS"] = fem_plastic.clamp(loaded["STRESS"], r.plastic.strain, hardening)
                strains = fem_plastic.read_element_strains(dat)
                r.plastic.elements = strains[0] if strains else {}
                given = fem_plastic.load_work(forces, elastic.displacement)
                if given > 0 and not moved:
                    r.plastic.ratio = fem_plastic.load_work(forces, loaded["DISP"]) / given
                elif moved and not any(any(f) for f in forces.values()):
                    # moved faces alone: the force they meet, elastic over plastic (the same secant stiffness)
                    count = len(supports) + len(springs)
                    before = fem_plastic.moved_work(supports, held_before, count)
                    after = fem_plastic.moved_work(supports, r.reactions, count)
                    if before > 0 and after > 0:
                        r.plastic.ratio, r.plastic.moved = before / after, True
                if unload and len(steps) > 1 and steps[1].get("DISP") and steps[1].get("STRESS"):
                    after = steps[1]
                    after["STRESS"] = fem_plastic.clamp(after["STRESS"], fem_plastic.nodal_strain(after), hardening)
                    r.plastic.unloaded = after
                r.frd, r.plastic.solved = loaded, True
        return r

    convergence: Optional[Dict[str, Any]] = None
    try:
        shape.exportBrep(brep)
        run = solve_on(size, fineness, deadline)
        if converge:
            # the same analysis with smaller elements: the finer result is the one reported
            first = run
            sol1 = fem.solution(first.mesh, first.frd, first.reaction)
            before = fem_checks.peaks(sol1.von_mises, sol1.displacement,
                                      fem.near_supports(first.mesh, clamp_faces, first.size, diagonal))
            limits = check_limits(fineness)
            try:
                run = solve_on(first.size / fem_checks.CONVERGENCE_RATIO, limits,
                               time.monotonic() + limits.mesh_timeout + limits.solve_timeout)
            except ToolError as exc:
                run = first
                convergence = {"verdict": "not checked: the finer mesh could not be solved (%s)"
                                          % str(exc).split(". ")[0]}
            else:
                run.mesh_time += first.mesh_time
                run.solve_time += first.solve_time
                ratio = first.size / run.size
                if ratio < 1.15:  # the node limit made the second mesh no finer than the first
                    convergence = {"verdict": "not checked: a finer mesh would need more than %d nodes. Use "
                                              "refine_faces where the stress peaks instead" % limits.max_nodes}
                else:
                    sol2 = fem.solution(run.mesh, run.frd, run.reaction)
                    # the same band around the supports for both meshes, so the same region is compared
                    after = fem_checks.peaks(sol2.von_mises, sol2.displacement,
                                             fem.near_supports(run.mesh, clamp_faces, first.size, diagonal))
                    away = bool((before["at_support"] or after["at_support"])
                                and before["stress_away"] is not None and after["stress_away"] is not None)
                    key = "stress_away" if away else "stress"
                    convergence = fem_checks.convergence(before[key], after[key], before["displacement"],
                                                         after["displacement"], fem.sig(ratio, 2), away)
                    # the stresses compared: away from the supports they are taken outside the coarser
                    # mesh's band on both meshes, so they can differ a little from the result's own
                    convergence["compared_stress_mpa"] = fem.sig(after[key])
                    convergence["coarser_mesh"] = {
                        "element_size_mm": fem.sig(first.size, 3), "nodes": len(first.mesh.used_nodes()),
                        "compared_stress_mpa": fem.sig(before[key]),
                        "max_displacement_mm": fem.sig(before["displacement"])}
    finally:
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)
    mesh, size, mesh_time, solve_time = run.mesh, run.size, run.mesh_time, run.solve_time
    freqs, masses, shapes, factors = run.freqs, run.masses, run.shapes, run.factors
    frd, reaction, reactions, applied, scale = run.frd, run.reaction, run.reactions, run.applied, run.scale
    spring_deck, inclined = run.spring_deck, run.inclined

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
    elif buckling:
        summary = fem.buckling_summary(factors)
        result["analysis"] = "buckling"
        result["summary"] = _buckling_line(obj.Label, summary)
        result.update(summary)
        positive = [i for i, f in enumerate(factors) if f > 0]
        shown = (min(positive, key=lambda i: factors[i]) if positive else 0) + 1
        freq = factors[shown - 1]
        view_values = mode_values(shapes[shown - 1]) if len(shapes) >= shown else {}
        view_info = ("Buckling mode %d: factor %s (relative motion)" % (shown, fem_label(freq)), "of max",
                     "moves most")
    else:
        sol = fem.solution(mesh, frd, reaction)
        min_dim = min(bb.XLength, bb.YLength, bb.ZLength)
        plasticity: Optional[Dict[str, Any]] = None
        if run.plastic is not None and run.plastic.solved:
            plasticity = fem_plastic.summarize(
                mesh, hardening, run.plastic.strain, run.plastic.elements, run.plastic.ratio,
                material.yield_strength_mpa or 0.0, run.plastic.linear_peak, run.plastic.linear_displacement, size,
                diagonal, moved=run.plastic.moved)
            sol.plastic_strain = run.plastic.strain
        elif run.plastic is not None:
            plasticity = fem_plastic.no_yielding(material.yield_strength_mpa or 0.0, run.plastic.linear_peak, False)
            plasticity["hardening"] = hardening.hardening
        summary = fem.summarize(sol, material, clamp_faces, applied, size, diagonal, min_dim, scale=scale,
                                report_faces=report_faces, nonlinear=nonlinear,
                                plastic=bool(plasticity and plasticity["yielded"]), moved=moved or run.inclined)
        if plasticity is not None:
            if unload:
                left = run.plastic.unloaded
                if plasticity["yielded"] and left is not None:
                    plasticity["permanent"] = fem_plastic.permanent(
                        mesh, left["DISP"], {n: fem.von_mises(st) for n, st in left["STRESS"].items()}, size,
                        diagonal)
                else:
                    plasticity["permanent"] = fem_plastic.no_yielding(1.0, 1.0, True)["permanent"]
            summary["plasticity"] = plasticity
            if plasticity["yielded"]:
                fem_plastic.face_rows(mesh, run.plastic.strain, summary.get("faces") or [])
                summary.setdefault("notes", []).append(
                    "plastic analysis: stress and displacement are those under the full loads with the material "
                    "yielding (von Mises, isotropic hardening); the loads go on once, in one direction")
        if relief:
            summary["inertia_relief"] = fem_relief.summary(run.body, run.relief, run.relief.get("reactions"),
                                                           scale or 0.0)
            if rotation is not None and fem.norm(fem._sub(rotation[2], run.body.centre)) > 1e-6 * diagonal \
                    and a["rotation"].get("point") is not None:
                summary.setdefault("notes", []).append(
                    "a free part spins about its centre of mass: the rotation's point is not used (a force that "
                    "holds it on another axis belongs in loads)")
        if nonlinear:
            summary["large_deflection"] = True
            summary.setdefault("notes", []).append(
                "large deflections: equilibrium is found on the deformed shape. The loads keep their direction "
                "(a pressure does not turn with the surface), and a part that buckles may not show it here: "
                "run analysis='buckling' for slender or thin parts in compression")
        if fatigue:
            summary["fatigue"] = fem.fatigue_summary(
                sol, material, fatigue, fem.near_supports(mesh, clamp_faces, size, diagonal), size, diagonal)
            if nonlinear:
                summary["fatigue"]["notes"].append("with large deflections the stress does not grow in exact "
                                                   "proportion to the load, as the stress ratio assumes")
        if convergence is not None:
            corner = summary["stress"].get("at_sharp_corner") or (
                summary["stress"].get("away_from_supports") or {}).get("at_sharp_corner")
            if corner and "converged" in convergence:
                convergence = fem_checks.at_sharp_corner(convergence, corner)
            summary["convergence"] = convergence
        result["summary"] = _summary_line(obj.Label, summary)
        result.update(summary)
        holders = [sup.describe() for sup in supports] + [sp.describe() for sp in springs]
        if len(holders) > 1 or moved or springs:
            # a large-deflection step prints them for every load increment: the last ones count
            per = reactions[-(len(holders) + 1):-1] if len(reactions) > len(holders) else []
            if len(per) == len(holders):
                # like the total: the loads applied to a support's own nodes go straight into it
                per = [fem.support_reaction(list(r), run.forces, ns) for r, ns in zip(per, run.holder_nodes)]
                rows = [{"support": name, "force_n": [fem.sig(c) for c in r]} for name, r in zip(holders, per)]
                rows = [row for row, sup in zip(rows, list(supports) + [None] * len(springs))
                        if sup is None or sup.normal is None]  # inclined planes' reactions are not in RF
                summary["support_reactions_n"] = rows
                result["support_reactions_n"] = rows
        if spring_deck is not None:
            result["springs"] = [{"springs": sp.describe(), "stiffness_n_mm": fem.sig(k), "nodes": len(ns)}
                                 for sp, k, ns in zip(springs, spring_deck.totals, spring_deck.per_spring)]
        if face_temps or heat_case is not None:
            result["temperature"] = fem_more.temperature_summary(frd.get("NDTEMP") or {}, mesh.used_nodes())
        if heat_case is not None:
            result.setdefault("notes", []).append(
                "thermal stress of the temperatures of the heat analysis%s, solved again on this mesh; the part "
                "is stress-free at %g °C" % (" of %s" % heat_at if heat_at else "", fem.REFERENCE_TEMPERATURE))
        if inclined:
            result.setdefault("notes", []).append(
                "a symmetry plane at an angle holds its faces by equations, whose forces are not in the support "
                "reaction: the equilibrium check was skipped")
        kind = plot if plot in ("displacement", "plastic_strain") else "stress"
        if plot == "temperature":
            kind = "temperature"
            sol.temperature = {n: v[0] for n, v in (frd.get("NDTEMP") or {}).items() if v}
        view_values = _plot_values(sol, kind)[0]
        view_info = (("Displacement", "mm", "max %s mm" % fem_label(summary["displacement"]["max_displacement_mm"]))
                     if kind == "displacement" else
                     ("Equivalent plastic strain", "%", "max %s %%" % fem_label(
                         summary["plasticity"]["max_plastic_strain_percent"]))
                     if kind == "plastic_strain" else
                     ("Temperature", "°C", "max %s °C" % fem_label(result["temperature"]["max_c"]))
                     if kind == "temperature" else
                     ("Von Mises stress", "MPa", "max %s MPa" % fem_label(summary["stress"]["max_von_mises_mpa"])))
    result["material"] = mat_info
    result["supports"] = [sup.describe() for sup in supports] + [sp.describe() for sp in springs]
    if relief:
        result["supports"] = ["none: a free part, its inertia balances the loads (inertia relief)"]
    if any(sup.kind == "symmetry" for sup in supports):
        result.setdefault("notes", []).append(
            "symmetry faces model the half (or quarter) of a symmetric part and load: give the loads on the part "
            "modelled; the reactions are those of that part")
    if modal:
        if a.get("loads") or a.get("gravity"):
            result["note"] = "loads and gravity do not change the natural frequencies of a linear analysis; ignored"
    else:
        result["loads"] = [ld.describe() for ld in loads] + ([gravity_text] if gravity else [])
        if rotation is not None:
            result["loads"].append("rotation %g rpm about [%s] through [%s]" % (
                rotation[0], ", ".join("%g" % c for c in rotation[1]),
                ", ".join("%g" % fem.sig(c) for c in (run.body.centre if relief else rotation[2]))))
        if dtemp is not None:
            result["loads"].append("temperature change %+g K (whole part)" % dtemp)
        for ft in face_temps:
            result["loads"].append("temperature: " + ft.describe())
        if heat_case is not None:
            result["loads"] += ["heat analysis: " + line for line in heat_case.describe()]
    result["mesh"] = {"fineness": fineness.name, "element_size_mm": fem.sig(size, 3),
                      "nodes": len(mesh.used_nodes()), "elements": len(mesh.tets),
                      "element_type": "10-node tetrahedra (C3D10)"}
    if refine:
        if refine[0]:
            result["mesh"]["refined_faces"] = ["Face%d" % f for f in refine[0]]
        if refine_edges:
            result["mesh"]["refined_edges"] = ["Edge%d" % e for e in refine_edges]
        if refine_points:
            result["mesh"]["refined_points"] = [list(p) for p in refine_points]
        result["mesh"]["refined_element_size_mm"] = fem.sig(size / refine[1], 3)
    result["time_s"] = {"mesh": round(mesh_time, 2), "solve": round(solve_time, 2)}

    images = []
    fixed = clamp_faces or support_faces
    if plot != "none":
        t0 = time.monotonic()
        if modal or buckling:
            if view_values:
                data, note = _plot_mode(mesh, shapes[shown - 1], shown, freq, view, diagonal, fixed,
                                        "buckling" if buckling else "modal")
            else:
                data, note = None, "no mode shape to plot"
            what = ("buckling mode %d shape" if buckling else "mode %d shape") % shown
        else:
            data, note = _plot(sol, kind, view, summary, material, fixed, loads)
            what = "%s plot" % kind.replace("_", " ")
        result["time_s"]["plot"] = round(time.monotonic() - t0, 2)
        if data:
            from ..llm.types import ImageBlock

            images.append(ImageBlock(data, "image/png"))
            result["plot"] = "%s, %s view, in the attached image" % (what, view)
        elif note:
            result["plot"] = note
    if ctx.state.get("browser_view") and view_values:
        # temperatures are coloured from the coldest, everything else from zero
        low = min(view_values.values()) if not (modal or buckling) and kind == "temperature" else 0.0
        keep_for_view(ctx, obj, mesh, view_values, *view_info, low=low)
    result["time_s"]["total"] = round(time.monotonic() - started, 2)
    store_result(obj, shape, result)
    return ToolOutput(result, images)


# ----------------------------------------------------------------------
# the result in the web app's 3D view
# ----------------------------------------------------------------------

VIEW_STATE = "fem_view"


def keep_for_view(ctx: FreeCADContext, obj: Any, mesh: fem.Mesh, values: Dict[int, float], title: str, unit: str,
                  peak_label: str, low: float = 0.0) -> None:
    """Keep the result coloured on the mesh boundary for the browser's 3D view (see view_result).
    The colours run from ``low`` (0 for stresses; the lowest temperature) to the highest value."""
    from ..scene.fem_plot import view_payload
    from ..scene.tessellate import geometry_key

    hi, peak = _peak(mesh, values)
    payload = view_payload(mesh.nodes, mesh.tris, mesh.tri_face, values, low, hi)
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
    return {"modal": PROP_MODAL, "buckling": PROP_BUCKLING}.get(result.get("analysis") or "", PROP_RESULT)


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
                        "Last %s analysis (JSON, set by OpenFillet)" % (
                            {PROP_MODAL: "modal", PROP_BUCKLING: "buckling"}.get(prop, "stress")))
        try:
            obj.setPropertyStatus(prop, ["Hidden"])
        except Exception:  # pragma: no cover - older FreeCAD
            pass
    setattr(obj, prop, json.dumps(stored, sort_keys=True))


def _stored(obj: Any, prop: str, now: Optional[List[float]], tool: str = "analyze_stress") -> Optional[Dict[str, Any]]:
    if prop not in obj.PropertiesList or not getattr(obj, prop):
        return None
    try:
        data = json.loads(getattr(obj, prop))
    except ValueError:
        return {"error": "the stored analysis cannot be read; run %s again" % tool}
    old = data.pop("fingerprint", None)
    data["stale"] = bool(old is not None and now is not None and old != now)
    if data["stale"]:
        data["note"] = ("the part has changed since this analysis (%s); run %s again for current "
                        "results" % (data.get("analysed_at", "earlier"), tool))
    return data


def stored_result(ctx: FreeCADContext, obj: Any, several: bool = False) -> Dict[str, Any]:
    """The last static analysis, with the last modal, buckling, vibration and heat ones under "modal",
    "buckling", "vibration" and "heat" (or the first of those there is, with the others under their names).
    With ``several`` also the last analyses of several parts that had this one among them, under "assembly",
    "assembly_modal", ...: their peak may be in another part, so only a caller that shows them asks."""
    from . import studies

    try:
        now: Optional[List[float]] = fingerprint(document_shape(obj))
    except Exception:
        now = None
    heat_result = _stored(obj, PROP_HEAT, now, "analyze_heat")
    if heat_result is not None:
        heat_result.pop("inputs", None)  # for analyze_stress's heat_analysis, not for reading
    found = [("", _stored(obj, PROP_RESULT, now)), ("modal", _stored(obj, PROP_MODAL, now)),
             ("buckling", _stored(obj, PROP_BUCKLING, now)),
             ("vibration", _stored(obj, PROP_VIBRATION, now, "analyze_vibration")), ("heat", heat_result)]
    joint = studies.last_results(ctx, obj.Name) if several else {}
    found += [("assembly" if kind == "static" else "assembly_" + kind, joint[kind])
              for kind in sorted(joint, key=lambda k: (k != "static", k))]
    present = [(key, data) for key, data in found if data is not None]
    if not present:
        raise ToolError("%s has no stress, modal, buckling, vibration or heat analysis yet; run analyze_stress, "
                        "analyze_vibration or analyze_heat (analyze_assembly_stress for several parts)" % obj.Label)
    first, result = present[0]
    if "error" in result and len(present) == 1:
        raise ToolError("the stored %s analysis of %s cannot be read; run %s again"
                        % (first or "stress", obj.Label, {"heat": "analyze_heat", "vibration": "analyze_vibration"}
                           .get(first, "analyze_stress")))
    for key, data in present[1:]:
        result[key] = data
    return result


def stored_heat_case(obj: Any, shape: Any) -> Tuple[heat.HeatCase, float, Dict[str, Any]]:
    """(heat conditions, conductivity in W/(m K), stored result) of the part's last steady analyze_heat,
    for the thermal stress of its temperatures. A ToolError when there is none or the part has changed."""
    data = _stored(obj, PROP_HEAT, fingerprint(shape), "analyze_heat")
    if data is None:
        raise ToolError("%s has no heat analysis yet: run analyze_heat (steady) first, then analyze_stress with "
                        "heat_analysis=true" % obj.Label)
    if "error" in data or not isinstance(data.get("inputs"), dict):
        raise ToolError("the stored heat analysis of %s cannot be read; run analyze_heat again" % obj.Label)
    if data.get("stale"):
        raise ToolError("%s has changed since its heat analysis (%s): the face numbers may no longer be the "
                        "same. Run analyze_heat again first" % (obj.Label, data.get("analysed_at", "earlier")))
    if data.get("analysis") != "steady":
        raise ToolError("heat_analysis needs a steady heat analysis; the last analyze_heat of %s was transient. "
                        "Run analyze_heat with analysis='steady' first" % obj.Label)
    inputs = data["inputs"]
    try:
        conductivity = float(inputs["conductivity_w_m_k"])
    except (KeyError, TypeError, ValueError):
        raise ToolError("the stored heat analysis of %s cannot be read; run analyze_heat again" % obj.Label)
    return heat.case_from_json(inputs), conductivity, data


def register(reg: ToolRegistry) -> None:
    load_item = {
        "type": "object",
        "properties": {
            "faces": array({"type": "string"}, "Faces the load acts on, e.g. ['Face6']."),
            "force": num("Total force in N, spread evenly over the faces."),
            "direction": vec3("Direction of the force in global axes, e.g. [0, 0, -1] for down. Omit to push "
                              "into the faces (normal to them)"),
            "pressure": num("Pressure in MPa (N/mm^2) pushing into the faces; negative pulls. 1 bar = 0.1 MPa."),
            "torque": num("Or: a torque in N*m about 'axis' (right-hand rule), spread over the faces as a shaft "
                          "carries it (a shaft end, a hub's bore)."),
            "axis": vec3("Torque: its axis direction, e.g. [0, 0, 1]"),
            "point": vec3("Torque: a point on its axis (default: the faces' centre). With force and direction: "
                          "the force acts here, through a rigid bracket on the faces (a remote load)"),
            "moment": vec3("Or: a moment vector in N*m (bending or twisting), carried by the faces as by a rigid "
                           "bracket"),
            "bearing": boolean("With force and direction: spread like a pin or shaft bearing on a hole or journal "
                               "(cosine pressure on the half pushed against) instead of evenly."),
        },
        "required": ["faces"],
    }
    support_item = object_schema({
        "faces": array({"type": "string"}, "Faces the support holds, e.g. ['Face1']."),
        "fix": array(enum("Direction held.", ["x", "y", "z"]), "Directions held; the others are free to slide, "
                     "e.g. ['z'] for a face resting on a floor."),
    }, required=["faces", "fix"])
    move_item = object_schema({
        "faces": array({"type": "string"}, "Faces moved, e.g. ['Face4']."),
        "x": num("Movement along x in mm (0 holds it; leave out to let it move freely)."),
        "y": num("Movement along y in mm."),
        "z": num("Movement along z in mm."),
    }, required=["faces"])
    rotation_item = object_schema({
        "rpm": num("Speed in revolutions per minute.", minimum=0.001),
        "axis": vec3("Rotation axis direction (default [0, 0, 1])"),
        "point": vec3("A point on the axis (default the origin)"),
    }, required=["rpm"])
    fatigue_item = dict(object_schema({
        "stress_ratio": num("Smallest load of a cycle divided by the largest: -1 fully reversed (a rotating shaft, "
                            "vibration), 0 applied and removed, 0.5 between half and all of the given loads.",
                            minimum=-1.0, maximum=0.99),
        "cycles": num("Load cycles the part must survive; leave out for an unlimited life.", minimum=1),
        "surface": enum("Surface finish where the stress is highest (default %s)." % fem_checks.DEFAULT_SURFACE,
                        list(fem_checks.SURFACES)),
        "reliability": enum("Reliability in percent (default %s; 50: the mean of the test data)."
                            % fem_checks.DEFAULT_RELIABILITY, list(fem_checks.RELIABILITIES)),
        "endurance_limit_mpa": num("The material's fully reversed fatigue strength from a data sheet, instead of "
                                   "the estimate from its tensile strength (needed for plastics).", minimum=0.001),
        "factor": num("Further reduction of the endurance limit for size, temperature, corrosion or welds "
                      "(default 1).", minimum=0.01, maximum=1.0),
    }, required=["stress_ratio"]), description="Static: also check fatigue under the loads repeated as cycles.")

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
        that frequency or its double (will it resonate at the motor's speed?); analysis='buckling' finds
        the factors by which the loads would make slender or thin parts buckle. Supports: fixed_faces,
        supports held in some directions (sliding), symmetry_faces (at any angle), displacements (faces
        moved by a given amount, e.g. a snap-fit's deflection: the result gives the force needed), springs
        (elastic supports). Loads: force, pressure, torque, moment, remote (a force at a point) or
        bearing loads on faces, gravity, rotation (rpm), temperature_change, temperatures (faces held hot
        or cold), heat_analysis (the temperatures analyze_heat found).
        Hold only what the real support stops, put each load on the faces it acts on (get_topology;
        1 bar = 0.1 MPa) and state assumptions about unclear supports or loads. A peak at a fixed face
        is often an artefact of the ideal clamp: use the value away from it, and say so. To strengthen a
        part, change the geometry where the stress is high (thicker section, larger fillet, rib) and run
        again until the safety factor reaches the target (2 if none is given; more for printed plastics
        and uncertain loads); iterate with mesh 'coarse', confirm with 'medium' or 'fine'. Excitation
        in Hz is rpm / 60; to fix a resonance, stiffen or lighten the part to move the first natural
        frequency well above it. Run buckling too for slender or thin parts in compression (factor at
        least 3). A brittle material (grey cast iron: a tensile strength, no yield point) gets its
        safety factor against fracture from the principal stresses. For a load that repeats, fatigue
        adds a stress-life check: the safety factor for the wanted cycles and the estimated life.
        check_convergence solves again on a finer mesh and says whether the peak stress is
        mesh-independent or a singularity: use it before a number decides something.
        large_deflection solves thin or slender parts that bend a lot (the result warns when a linear
        analysis is not enough). plasticity lets a ductile material yield where the linear stress
        exceeds its yield strength: the result says whether nothing yields, it yields locally (a
        notch), through a section, or tears, and with unload what stays bent after the loads are
        taken away; use it to judge an overload, not to size a part that should stay elastic.
        inertia_relief analyses a part that is free to move (a link of a mechanism, with the joint
        forces from simulate_dynamics as loads): no supports, its own inertia balances the loads.
        The result is stored: stress_results answers follow-up questions without solving again.
        No contact, creep or cyclic plasticity: a design check, not a certification.
        """,
        {
            "object": string("Object name or label of the solid to analyse."),
            "fixed_faces": array({"type": "string"}, "Faces held fixed (no movement at all), e.g. ['Face1']: "
                                 "faces bolted, clamped, welded or resting on the support."),
            "supports": array(support_item, "Faces held in some directions only, free to slide in the others."),
            "symmetry_faces": array({"type": "string"}, "Flat faces on a symmetry plane facing x, y or z (analyse "
                                    "half the part): held normal to the face, free along it."),
            "displacements": array(move_item, "Faces moved by a given amount (mm); the result reports the force it "
                                   "takes (support_reactions_n)."),
            "rotation": rotation_item,
            "temperature_change": num("Heat (+) or cool (-) the whole part by this many kelvin from 20 °C: thermal "
                                      "stress where the supports stop it expanding."),
            "expansion_um_m_k": num("Optional thermal expansion in µm/(m·K) (1e-6/K), for materials without one.",
                                    minimum=0),
            "refine_faces": array({"type": "string"}, "Faces to mesh finer (fillets, hole edges where the stress "
                                  "peaks), for closer stresses there without a fine mesh everywhere."),
            "refine_factor": num("How many times smaller the elements on refine_faces are (default %g)."
                                 % fem.REFINE_FACTOR, minimum=1.0, maximum=20.0),
            "report_faces": array({"type": "string"}, "Faces to report the highest stress (and safety factor) on, "
                                  "e.g. a weld or a bolt seat."),
            "loads": array(load_item, "Loads on faces: force (N, with an optional direction) or pressure (MPa)."),
            "springs": array({"type": "object", "properties": {
                "faces": array({"type": "string"}, "Faces on the elastic support."),
                "stiffness": num("Total stiffness in N/mm, shared over the faces.", minimum=0),
                "modulus": num("Or a foundation modulus in N/mm^3 (stiffness per mm^2 of face).", minimum=0),
                "direction": array(enum("normal (default), or x, y, z.", fem_more.SPRING_DIRECTIONS), "Directions."),
            }, "required": ["faces"]}, "Elastic supports (rubber mounts, a soft floor, a bolted flange's give)."),
            "temperatures": array({"type": "object", "properties": {
                "faces": array({"type": "string"}, "Faces held at this temperature."),
                "temperature": num("°C."),
            }, "required": ["faces", "temperature"]}, "Faces held at temperatures: the part conducts between them "
                                                      "(steady state) and the thermal stress follows."),
            "heat_analysis": boolean("Static: the thermal stress of the temperatures of this part's last steady "
                                     "analyze_heat (stress-free at 20 °C).", default=False),
            "refine_edges": array({"type": "string"}, "Edges to mesh finer (a sharp inside corner, a weld toe)."),
            "refine_points": array(vec3("[x, y, z] mm"), "Points to mesh finer around."),
            "gravity": boolean("Add the part's own weight (gravity along -Z; needs a density).", default=False),
            "gravity_direction": vec3("Direction gravity pulls in, in the document's axes, when it is not -Z, e.g. "
                                      "[0, -1, 0]; giving it adds the weight (9.81 m/s^2) like gravity=true"),
            "inertia_relief": boolean("Static: the part is free to move and its inertia balances the loads; give "
                                      "no supports. Needs a density. With rotation it spins about its centre of "
                                      "mass.", default=False),
            "plasticity": boolean("Static: let the material yield (needs a yield strength; hardening from the "
                                  "tensile strength and elongation). Much slower: use mesh 'coarse' with "
                                  "refine_faces.", default=False),
            "unload": boolean("With plasticity: take the loads away again and report the permanent deformation "
                              "and residual stress.", default=False),
            "hardening_curve": array(array({"type": "number"}, "[MPa, strain]", minItems=2, maxItems=2),
                                     "With plasticity: a tensile test's points [true stress in MPa, plastic strain "
                                     "as a fraction] from [yield, 0] on, instead of the line to the tensile "
                                     "strength, e.g. [[235, 0], [400, 0.15]]."),
            "tangent_modulus_gpa": num("With plasticity: or the slope after yield in GPa (0: no hardening, the "
                                       "cautious choice).", minimum=0),
            "elongation_percent": num("Optional elongation at break in percent, for plasticity.", minimum=0.01),
            "material": string("Optional material for this analysis instead of the assigned one, e.g. 'S355'."),
            "youngs_modulus_gpa": num("Optional Young's modulus in GPa (for materials without one).", minimum=0.0001),
            "poisson_ratio": num("Optional Poisson's ratio.", minimum=-0.99, maximum=0.499),
            "yield_strength_mpa": num("Optional yield strength in MPa, for the safety factor.", minimum=0.001),
            "tensile_strength_mpa": num("Optional tensile strength in MPa: for fatigue, and for the safety factor "
                                        "of a brittle material (one without a yield strength).", minimum=0.001),
            "compressive_strength_mpa": num("Optional compressive strength in MPa of a brittle material.",
                                            minimum=0.001),
            "fatigue": fatigue_item,
            "check_convergence": boolean("Static: solve again with elements %g times smaller and report how much "
                                         "the peak stress and the displacement change. Slower."
                                         % fem_checks.CONVERGENCE_RATIO, default=False),
            "large_deflection": boolean("Static: include large deflections (geometric nonlinearity). Slower.",
                                        default=False),
            "mesh": enum("Mesh fineness: coarse (fast check, seconds), medium (default), fine (closer stresses "
                         "at fillets and holes, minutes).", list(fem.FINENESS), default=fem.DEFAULT_FINENESS),
            "plot": enum("Picture to return: von Mises stress (default), displacement, temperature (with "
                         "temperatures), plastic_strain (with plasticity), or none.",
                         ["stress", "displacement", "temperature", "plastic_strain", "none"], default="stress"),
            "view": enum("Camera direction of the plot.", VIEWS, default="iso"),
            "analysis": enum("static (stresses under the loads, default), modal (natural frequencies) or "
                             "buckling (how many times the loads would buckle it).",
                             ["static", "modal", "buckling"], default="static"),
            "modes": integer("Modal and buckling: how many modes, lowest first (default %d, %d for buckling)."
                             % (fem.DEFAULT_MODES, fem.DEFAULT_BUCKLING_MODES), minimum=1, maximum=fem.MAX_MODES),
            "excitation_hz": num("Modal: a frequency the part is shaken at (motor speed in rev/s, mains 50 or "
                                 "60 Hz), to check for resonance.", minimum=0.001),
        },
        required=["object"],
        mutates=True,
        category="inspect",
    )
    def analyze_stress(ctx: FreeCADContext, a: Dict[str, Any]):
        return analyze(ctx, a)

    @reg.tool(
        "stress_results",
        """
        The last analyze_stress result stored on an object (saved in the document): stresses,
        displacement, safety factor, fatigue, convergence, plasticity and inertia-relief results, supports,
        loads, material and mesh (and the last modal, buckling, analyze_vibration and analyze_heat results
        under "modal", "buckling", "vibration" and "heat", analyze_assembly_stress ones with this part under
        "assembly", "assembly_modal"...; one of those alone when there is no stress analysis), with
        stale=true when the part (or another of its assembly) has changed since. Use it to answer follow-up questions
        without solving again.
        """,
        {"object": string("Object name or label.")},
        required=["object"],
        category="inspect",
    )
    def stress_results(ctx: FreeCADContext, a: Dict[str, Any]):
        return stored_result(ctx, ctx.get(a["object"]), several=True)
