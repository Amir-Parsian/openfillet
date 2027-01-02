"""Checks a benchmark result under load: does the part hold, also in load cases the request never named?

A task of the ``hidden-loads`` tier states one load and what the part has to meet. Its checks solve that load
and others that are likely in use (from the side, off centre, reversed, too much) with the same engines the
product uses, Gmsh and CalculiX, on a copy of the result. The hidden cases stand only in the task's
``checks``, which the model never sees.

Faces are named by where the request puts them, so any design that follows it can be checked::

    {"plane": "-x", "at": 0}                       every flat face that looks along -X at x = 0
    {"plane": "+z", "at": 80, "near": [110, 30]}   of those, the one nearest to this x, y (, z)
    {"hole": 4, "axis": "z", "near": [10, 20, 0]}  a bore of this radius, without "near" all of them
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Sequence, Tuple

AXES = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}


def pick_faces(faces: Dict[str, Dict[str, Any]], where: Dict[str, Any], tol: float = 0.05) -> List[str]:
    """The names of the faces a selector means, from their descriptions (requirements_check.faces_of)."""
    found = []
    for name, face in faces.items():
        if "plane" in where:
            sign, axis = (-1.0 if where["plane"][0] == "-" else 1.0), where["plane"][-1]
            k = "xyz".index(axis)
            if face.get("normal") and face["normal"][k] * sign > 0.9999 and abs(face["center"][k] - where["at"]) <= tol:
                found.append(name)
        elif face.get("surface") == "Cylinder" and abs(face.get("radius", 0.0) - where["hole"]) <= tol and face.get("hole"):
            if abs(sum(a * b for a, b in zip(face["axis"], AXES[where.get("axis", "z")]))) > 0.9999:
                found.append(name)
    near = where.get("near")
    if near is not None and found:
        def away(name: str) -> float:
            # to the face's box, not its middle: a point on the face is at no distance from it
            low, high = faces[name]["low"], faces[name]["high"]
            return math.sqrt(sum(max(lo - p, 0.0, p - hi) ** 2 for p, lo, hi in zip(near, low, high)))

        found = [min(found, key=lambda n: (away(n), n))]
    return found


def holds(env: Any, material: str, fixed: Sequence[Dict[str, Any]], cases: Sequence[Dict[str, Any]], mesh: str = "coarse"
          ) -> Tuple[bool, str]:
    """Every case holds. A case: {"name", "on": selector, "force", "direction", "point"?, "min_safety_factor"?,
    "max_deflection_mm"?}; ``fixed``: selectors of the faces that are held. Returns (ok, what was found)."""
    from ..tools import fem_tools
    from ..tools import requirements_check as rc
    from ..tools.fc import FreeCADContext
    from ..tools.registry import ToolError

    if env.shape is None or len(env.shape.Solids) != 1:
        return False, "the result is not one solid, so its strength cannot be checked"
    App, back = env.App, env.App.ActiveDocument
    doc = App.newDocument("BenchLoads", hidden=True)
    try:
        App.setActiveDocument(doc.Name)
        part = doc.addObject("Part::Feature", "Part")
        part.Shape = env.shape.Solids[0]
        doc.recompute()
        ctx = FreeCADContext(gui=False)
        try:
            fem_tools.find_programs(App)
        except ToolError as exc:
            return False, "cannot be checked here: %s" % exc
        faces = rc.faces_of(part.Shape)
        held = [n for where in fixed for n in pick_faces(faces, where)]
        if not held:
            return False, "no face where the part is to be held (%s)" % ", ".join(map(str, fixed))
        lines, ok = [], True
        for case in cases:
            on = pick_faces(faces, case["on"])
            if not on:
                return False, "%s: no face where the load acts (%s)" % (case["name"], case["on"])
            load = {"faces": on, "force": case["force"], "direction": case["direction"]}
            if case.get("point"):
                load["point"] = case["point"]
            try:
                out = fem_tools.analyze(ctx, {"object": "Part", "material": material, "fixed_faces": held, "loads": [load],
                                              "mesh": mesh, "plot": "none"}).data
            except ToolError as exc:
                return False, "%s: %s" % (case["name"], exc)
            sf, sag = rc.value_of("min_safety_factor", out)[0], rc.value_of("max_deflection_mm", out)[0]
            good = sf is not None and sf >= case.get("min_safety_factor", 1.0) and (
                case.get("max_deflection_mm") is None or sag <= case["max_deflection_mm"])
            ok = ok and good
            lines.append("%s: safety factor %.3g (at least %g), %.3g mm%s%s" % (
                case["name"], sf or 0.0, case.get("min_safety_factor", 1.0), sag,
                " (at most %g)" % case["max_deflection_mm"] if case.get("max_deflection_mm") is not None else "",
                "" if good else " FAILS"))
        return ok, "; ".join(lines)
    finally:
        App.closeDocument(doc.Name)
        if back is not None:
            App.setActiveDocument(back.Name)


def weighs(env: Any, density: float, at_most: float) -> Tuple[bool, str]:
    """The result's mass in g, at ``density`` in kg/m³, is at most ``at_most``."""
    if env.shape is None:
        return False, "no geometry"
    mass = env.shape.Volume * density * 1e-6
    return mass <= at_most, "%.4g g (at most %g g)" % (mass, at_most)
