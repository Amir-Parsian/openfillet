"""The optimize_topology tool: where can material go from a part without losing its stiffness?

The solid is the design space. Gmsh meshes it once; CalculiX then solves the load case again and again
while :mod:`openfillet.tools.topology` moves the material to where it carries load (SIMP with a
sensitivity filter and the optimality-criteria update). The solves of the loop use 4-node tetrahedra,
which are fast; the stiffness and the stress that the result reports come from two solves with the
10-node tetrahedra of ``analyze_stress``: the whole design space, and the elements that were kept.
The kept material comes back as a mesh object next to the (hidden) design space, to remodel from.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

from . import fem, fem_more, topology
from .fc import FreeCADContext
from .fem_tools import (VIEWS, _mesh, _read, _render, _solve, _xyz, elastic_material, face_numbers, fem_label,
                        find_programs, keep_for_view, parse_loads, parse_supports, solid_of)
from .io_tools import resolve_path
from .registry import (ToolError, ToolOutput, ToolRegistry, array, boolean, enum, integer, num, object_schema,
                       string, vec3)

# Mesh fineness: the number of elements aimed at. The time goes with it, a little faster than in proportion.
MESHES = {"coarse": 6000, "medium": 15000, "fine": 36000}
DEFAULT_MESH = "medium"
NODES_PER_ELEMENT = 4.0  # 10-node-mesh nodes allowed per element aimed at, before Gmsh is asked for a coarser mesh
MESH_TIMEOUT = 120.0

DEFAULT_KEEP = 50.0
KEEP_RANGE = (10.0, 90.0)  # percent of the design space
DEFAULT_ITERATIONS = 60
ITERATION_RANGE = (10, 200)
DEFAULT_TIME_LIMIT = 300.0
USEFUL_ITERATIONS = 10  # fewer than this is not a result
LATE, LATE_GAIN = 10, 0.02  # stopped by a limit, but the compliance fell less than this over the last iterations
MEMBER_SIZES = 2.5  # default min_member_mm, in element sizes
SMALLEST_MEMBER_SIZES = 2.0  # below this the filter joins too few elements to do its work
DEPTH_SIZES = 1.5  # default keep_depth_mm, in element sizes
BAR_SIZES = 3.0  # a design space fewer elements across than this in two directions is a bar: nothing to lay out
SHEET_SIZES = 1.5  # ... and one thinner than this in one direction is one element thick
STIFF_REFUSE = 0.5  # 4-node elements at least this much too stiff for the load case: the mesh is too coarse
STIFF_WARN = 0.8
THIN_SPOTS = 0.02  # this share of the surface's nodes where two sides of a wall meet is worth a note
SHARE_MISS = 0.02  # a kept share further than this from keep_percent is reported
SMOOTHING = 10  # Taubin iterations on the result's surface
SUFFIX = "_optimized"
PROP_SOURCE = "CopilotOptimizedFrom"
PLOTS = ["result", "density", "none"]


# ----------------------------------------------------------------------
# inputs
# ----------------------------------------------------------------------

def keep_share(value: Any) -> float:
    """keep_percent as a share (0 to 1)."""
    percent = DEFAULT_KEEP if value is None else float(value)
    if not KEEP_RANGE[0] <= percent <= KEEP_RANGE[1]:
        raise ToolError("keep_percent is the share of the design space to keep, from %g to %g (got %g). Below %g %% "
                        "too little is left to join supports and loads with members the mesh can show; above "
                        "%g %% there is nothing to decide. For a mass target give 100 x target mass / the design "
                        "space's mass" % (KEEP_RANGE[0], KEEP_RANGE[1], percent, KEEP_RANGE[0], KEEP_RANGE[1]))
    return percent / 100.0


def iteration_limit(value: Any) -> int:
    n = DEFAULT_ITERATIONS if value is None else int(value)
    if not ITERATION_RANGE[0] <= n <= ITERATION_RANGE[1]:
        raise ToolError("max_iterations must be from %d to %d (default %d): the layout needs some tens of solves "
                        "to settle" % (ITERATION_RANGE[0], ITERATION_RANGE[1], DEFAULT_ITERATIONS))
    return n


def export_target(ctx: FreeCADContext, path: Optional[str], overwrite: bool) -> Optional[str]:
    if not path:
        return None
    full = resolve_path(ctx, path)
    if os.path.splitext(full)[1].lower() != ".stl":
        raise ToolError("export writes the optimized shape as an STL file: give a path that ends in .stl")
    if os.path.exists(full) and not overwrite:
        raise ToolError("%s already exists; set overwrite=true to replace it" % full)
    return full


def estimate_s(elements: int, nodes: int) -> Tuple[float, float]:
    """Rough seconds for (a solve of the whole design space in 10-node elements, one iteration of the
    loop), from timings of CalculiX 2.24 on one core of a desktop processor. Only for refusing a mesh
    that cannot fit the time limit before any time is spent on it."""
    return 1.2 * (nodes / 7500.0) ** 1.85, 3.5e-5 * elements * max(1.0, elements / 15000.0) ** 0.45


# ----------------------------------------------------------------------
# the solves
# ----------------------------------------------------------------------

def _work(forces: Dict[int, List[float]], displacement: Dict[int, List[float]]) -> float:
    """The loads' work on the displacements, f . u in N*mm: the compliance (twice the strain energy)."""
    total = 0.0
    for n, f in forces.items():
        u = displacement.get(n)
        if u:
            total += f[0] * u[0] + f[1] * u[1] + f[2] * u[2]
    return total


def _percentile(values: List[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))] if ordered else 0.0


def _stress_report(sol: fem.Solution, near_support: Any, yield_mpa: Optional[float]) -> Dict[str, Any]:
    """Peak von Mises stress (with the peak away from the supports when the highest is at one), the
    stress 99 % of the nodes stay below, the largest displacement and the safety factor against yield."""
    vm = sol.von_mises
    peak = max(vm, key=lambda n: vm[n])
    out: Dict[str, Any] = {"max_von_mises_mpa": fem.sig(vm[peak]),
                           "at_mm": [fem.sig(c) for c in sol.mesh.nodes[peak][:3]]}
    governing = vm[peak]
    if near_support(peak):
        away = [n for n in vm if not near_support(n)]
        if away:
            governing = max(vm[n] for n in away)
            out["at_support"] = True
            out["away_from_supports_mpa"] = fem.sig(governing)
    out["von_mises_99_percent_below_mpa"] = fem.sig(_percentile(list(vm.values()), 0.99))
    out["max_displacement_mm"] = fem.sig(max(fem.norm(u[:3]) for u in sol.displacement.values()))
    if yield_mpa:
        out["safety_factor"] = fem.sig(yield_mpa / governing, 3) if governing > 0 else None
    return out


# ----------------------------------------------------------------------
# the tool
# ----------------------------------------------------------------------

def optimize(ctx: FreeCADContext, a: Dict[str, Any]) -> ToolOutput:
    started = time.monotonic()
    obj = ctx.get(a["object"])
    shape = solid_of(obj)
    nfaces = len(shape.Faces)
    share = keep_share(a.get("keep_percent"))
    max_iterations = iteration_limit(a.get("max_iterations"))
    time_limit = DEFAULT_TIME_LIMIT if a.get("time_limit_s") is None else float(a["time_limit_s"])
    if time_limit <= 0:
        raise ToolError("time_limit_s must be positive (default %g)" % DEFAULT_TIME_LIMIT)
    if not (a.get("fixed_faces") or a.get("supports") or a.get("symmetry_faces")):
        raise ToolError("no supports: give fixed_faces (faces held completely, e.g. where the part is bolted "
                        "down), supports (faces held in some directions) or symmetry_faces. The optimisation "
                        "joins the loads to the supports, so it needs both")
    supports = parse_supports({k: a.get(k) for k in ("fixed_faces", "supports", "symmetry_faces")}, nfaces)
    support_faces = [f for sup in supports for f in sup.faces]
    held_faces = [f for sup in supports if sup.kind != "symmetry" for f in sup.faces]
    loads = parse_loads(a.get("loads") or [], nfaces, support_faces)
    if not loads:
        raise ToolError("no loads: give loads (force in N, pressure in MPa, torque or moment in N*m on faces). "
                        "The optimisation keeps the material that carries them to the supports; without a load "
                        "nothing is worth keeping")
    load_faces = sorted({f for ld in loads for f in ld.faces})
    keep_faces = face_numbers(a["keep_faces"], nfaces, "keep_faces") if a.get("keep_faces") else []
    mirror_axes = sorted({"xyz".index(str(c).lower()) for c in a.get("symmetry") or []})
    material, mat_info = elastic_material(ctx, obj, a)
    mesh_name = a.get("mesh") or DEFAULT_MESH
    plot, view = a.get("plot") or "result", a.get("view") or "iso"
    target_path = export_target(ctx, a.get("export"), bool(a.get("overwrite")))
    gmsh, ccx = find_programs(ctx.App)

    volume, area = abs(float(shape.Volume)), float(shape.Area)
    diagonal = float(shape.BoundBox.DiagonalLength)
    limits = fem.Fineness(mesh_name, 0.0, 0.0, int(NODES_PER_ELEMENT * MESHES[mesh_name]), MESH_TIMEOUT, time_limit)
    deadline = started + time_limit
    threads = fem.default_threads()
    times = {"mesh": 0.0, "solve": 0.0}
    warnings: List[str] = []
    notes: List[str] = []
    workdir = tempfile.mkdtemp(prefix="openfillet_topology_")
    try:
        brep = os.path.join(workdir, "part.brep")
        shape.exportBrep(brep)
        mesh, size, times["mesh"] = _mesh(gmsh, workdir, brep, nfaces, topology.size_for(volume, area, MESHES[mesh_name]),
                                          limits, deadline)
        fem.check_face_numbers(mesh, [(float(f.Area), _xyz(f.CenterOfMass)) for f in shape.Faces], diagonal)
        meshed = set(mesh.tri_face)
        missing = [f for f in support_faces + load_faces + keep_faces if f not in meshed]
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

        tets = mesh.tets
        count = len(tets)
        volumes, centroids = topology.tet_measures(mesh.nodes, tets)
        total_volume = sum(volumes)
        across = topology.face_adjacency(tets)
        corners = {n for t in tets for n in t[:4]}
        extents = topology.principal_extents(mesh.nodes, tets, volumes, centroids)
        if extents[1] < BAR_SIZES * size:
            raise ToolError("the design space is a bar about %.3g x %.3g mm across, %.2g element(s) of %.3g mm: "
                            "one element thick, with no room to move material. Use a finer mesh (mesh='fine'), "
                            "or give a larger design space: the block the part may fill, not the part itself"
                            % (extents[1], extents[2], extents[1] / size, size))
        reference_s, iteration_s = estimate_s(count, len(mesh.used_nodes()))
        needed = 1.4 * reference_s + USEFUL_ITERATIONS * iteration_s + 5.0
        if time.monotonic() + needed > deadline:
            raise ToolError("the mesh (%d elements) is too large for the time limit: the two check solves and the "
                            "first %d iterations take about %d s, and time_limit_s is %g. Use mesh='coarse'%s, or "
                            "raise time_limit_s" % (count, USEFUL_ITERATIONS, round(needed), time_limit,
                                                    "" if mesh_name != "coarse" else " and a simpler design space"))

        # what stays solid whatever happens: the elements at supports, loads and keep_faces
        depth = DEPTH_SIZES * size if a.get("keep_depth_mm") is None else max(0.0, float(a["keep_depth_mm"]))
        solid_faces = sorted(set(held_faces + load_faces + keep_faces))
        anchors = topology.elements_on(tets, across, mesh.tris, mesh.tri_face, held_faces + load_faces)
        frozen = set(topology.elements_on(tets, across, mesh.tris, mesh.tri_face, solid_faces))
        frozen.update(topology.elements_near(centroids, [mesh.nodes[n] for n in mesh.face_nodes(solid_faces)], depth))
        frozen_share = sum(volumes[e] for e in frozen) / total_volume
        topology.start_density(volumes, frozen, share)  # refuses when the frozen material leaves nothing to place

        member = MEMBER_SIZES * size if a.get("min_member_mm") is None else float(a["min_member_mm"])
        if member < SMALLEST_MEMBER_SIZES * size:
            notes.append("min_member_mm %.3g is below two elements of this mesh (%.3g mm), which the mesh cannot "
                         "show: %.3g mm was used. A finer mesh allows thinner members"
                         % (member, size, SMALLEST_MEMBER_SIZES * size))
            member = SMALLEST_MEMBER_SIZES * size
        filt = topology.Filter(centroids, member / 2.0)
        lo = [min(mesh.nodes[n][k] for n in corners) for k in range(3)]
        hi = [max(mesh.nodes[n][k] for n in corners) for k in range(3)]
        mirrors = [topology.mirror_map(centroids, k, 0.5 * (lo[k] + hi[k]), 1.5 * size) for k in mirror_axes]

        forces10, applied = fem.nodal_loads(mesh, loads)
        load_total = sum(fem.norm(f) for f in forces10.values())
        if load_total <= 0:
            raise ToolError("the loads add up to nothing on every node; give a force, pressure, torque or moment "
                            "that is not zero")
        clamp_faces = held_faces or support_faces

        def solve10(part: fem.Mesh, balance: bool) -> Tuple[fem.Solution, float]:
            """A static solve in 10-node elements: (the solution, the compliance in N*mm)."""
            deck = fem.ccx_input(part, material, [], forces10, supports=supports)
            _out, took = _solve(ccx, workdir, deck, limits, deadline, threads)
            times["solve"] += took
            frd = fem.read_frd(_read(workdir, "job.frd"))
            reactions = fem.read_reaction_list(_read(workdir, "job.dat"))
            reaction = fem.support_reaction(reactions[-1] if reactions else None, forces10,
                                            fem.support_nodes(part, supports))
            inclined = any(sup.normal is not None for sup in supports)
            if balance and not inclined and not fem.balanced(reaction, applied,
                                                             scale=fem.load_scale(forces10, applied)):
                raise ToolError("the solver's result does not balance the loads (support reaction %s N for loads "
                                "of %s N), so it cannot be trusted. Try another mesh setting, and check that the "
                                "part is one valid solid (check_geometry)"
                                % ([fem.sig(c) for c in reaction or []], [fem.sig(c) for c in applied]))
            sol = fem.solution(part, frd, reaction)
            return sol, _work(forces10, sol.displacement)

        # the whole design space in 10-node elements: what the result is compared with
        t0 = time.monotonic()
        full, full_compliance = solve10(mesh, True)
        reference_s = time.monotonic() - t0
        if full_compliance <= 0:
            raise ToolError("the loads do no work on the part (they act where it is held, or cancel out), so "
                            "there is no stiffness to optimise. Check the loads and supports")
        full_report = _stress_report(full, fem.near_supports(mesh, clamp_faces, size, diagonal),
                                     material.yield_strength_mpa)

        # the loop's model: the same mesh in 4-node elements, one material per density level
        taken: Dict[int, set] = {}
        sets = [(name, dof, value, [n for n in ns if n in corners]) for name, dof, value, ns in
                fem.support_sets(mesh, [sup for sup in supports if sup.normal is None], taken)]
        equations: List[Any] = []
        for sup in supports:
            if sup.normal is not None:
                equations += fem_more.plane_equations([n for n in mesh.face_nodes(sup.faces) if n in corners],
                                                      sup.normal, taken)
        deck = topology.LevelDeck(mesh.nodes, tets, material.youngs_modulus_mpa, material.poisson_ratio,
                                  [s for s in sets if s[3]], topology.corner_forces(tets, forces10),
                                  fem_more.equation_lines(equations))
        scale = topology.level_stiffness()

        def solve(level_of: List[int]) -> List[float]:
            _out, took = _solve(ccx, workdir, deck.text(level_of, scale), limits, deadline, threads)
            times["solve"] += took
            return topology.read_element_energies(_read(workdir, "job.dat"), count)

        linear_compliance = 2.0 * sum(solve([topology.LEVELS - 1] * count))
        stiff = linear_compliance / full_compliance  # below 1: the 4-node elements are too stiff
        thin = extents[2] / size
        if stiff < STIFF_REFUSE:
            raise ToolError("the mesh is too coarse to optimise this part: it is about %.2g element(s) thick "
                            "(%.3g mm against elements of %.3g mm) where the loads bend it, and elements that "
                            "coarse are %.2g times too stiff there, so they would put the material in the wrong "
                            "place. %s" % (thin, extents[2], size, 1.0 / stiff,
                                           "Use a finer mesh (mesh='fine'), or a thicker design space"
                                           if mesh_name != "fine" else
                                           "The mesh is 'fine' already: give a thicker design space, or optimise "
                                           "a smaller part of it"))
        if stiff < STIFF_WARN:
            warnings.append("The optimisation's elements are %.2g times too stiff for this load case (the design "
                            "space is about %.2g elements thick where it bends), so the layout is less certain "
                            "than usual; mesh='fine' gives a closer one. The reported stiffness and stress do not "
                            "have this error: they come from 10-node elements." % (1.0 / stiff, thin))
        elif thin < SHEET_SIZES:
            notes.append("the design space is a sheet one element thick (%.3g mm): the result is a pattern cut "
                         "through the sheet" % extents[2])

        loop_deadline = deadline - (0.5 * reference_s + 8.0)  # leaves time for the check of the result
        t0 = time.monotonic()
        outcome = topology.optimize(volumes, share, solve, filt, frozen, max_iterations=max_iterations,
                                    mirror=mirrors, deadline=loop_deadline)
        times["optimize"] = time.monotonic() - t0
        if outcome.stopped == "time" and outcome.iterations < USEFUL_ITERATIONS:
            per = times["optimize"] / max(1, outcome.iterations)
            raise ToolError("the mesh (%d elements) is too large for the time limit: time_limit_s=%g allowed only "
                            "%d iterations (one takes %.1f s), too few for a usable layout. Use mesh='coarse', or "
                            "raise time_limit_s to about %d" % (count, time_limit, outcome.iterations, per,
                                                                round(time_limit + 30 * per)))

        # from densities to a shape
        field = topology.smoothed(filt, outcome.density, volumes)
        for images in mirrors:
            field = [0.5 * (f + field[m]) for f, m in zip(field, images)]
        keep, cleanup = topology.solidify(field, volumes, frozen, share, mesh.nodes, tets, across)
        kept_volume = sum(v for v, k in zip(volumes, keep) if k)
        if abs(kept_volume / total_volume - share) > SHARE_MISS:
            warnings.append("The shape keeps %.1f %% of the design space, not the %g %% asked for: its walls are "
                            "about one element thick, and making a solid of them changed the volume. %s, or give "
                            "a keep_percent near what was kept."
                            % (100.0 * kept_volume / total_volume, 100.0 * share,
                               "Use a finer mesh" if mesh_name != "fine" else "Use a smaller design space"))
        groups = topology.components(across, keep)
        group_of = {e: g for g, members in enumerate(groups) for e in members}
        one_piece = len(groups) == 1 and len({group_of[e] for e in anchors}) == 1
        voids = topology.enclosed_voids(across, keep)
        raw_tris, source = topology.boundary_triangles(mesh.nodes, tets, across, keep)
        # where a wall is one element thick its two sides meet in a node: each side gets its own point
        tris, copies = topology.split_pinches(raw_tris, max(mesh.nodes) + 1)
        positions = mesh.nodes
        if copies:
            positions = dict(mesh.nodes)
            positions.update((copy, mesh.nodes[n]) for copy, n in copies.items())
        fixed_nodes, slide = topology.surface_constraints(positions, tris, source)
        smooth = topology.taubin(positions, tris, SMOOTHING, fixed=fixed_nodes, slide=slide)
        if len(copies) > THIN_SPOTS * len({n for t in raw_tris for n in t}):
            notes.append("parts of the shape are walls one element thick (their two sides meet in %d points); a "
                         "finer mesh gives them a thickness" % len(copies))

        # the kept elements in 10-node elements: the result's stiffness and stress
        owner = topology.boundary_owners(tets, across)
        face_of = {tuple(sorted(t[:3])): f for t, f in zip(mesh.tris, mesh.tri_face)}
        kept_tris = [(t, f) for t, f in zip(mesh.tris, mesh.tri_face) if keep[owner[tuple(sorted(t[:3]))]]]
        part = fem.Mesh(nodes=mesh.nodes, tets=[t for t, k in zip(tets, keep) if k],
                        tris=[t for t, _f in kept_tris], tri_face=[f for _t, f in kept_tris])
        result_sol: Optional[fem.Solution] = None
        result_compliance: Optional[float] = None
        check: Dict[str, Any] = {}
        if not one_piece:
            warnings.append("The kept material is in %d separate pieces: not all supports, loads and keep_faces "
                            "are joined, so it cannot carry the loads and was not checked. Keep more "
                            "(keep_percent %g is too little for this design space), or lower min_member_mm."
                            % (len(groups), 100.0 * share))
        else:
            try:
                result_sol, result_compliance = solve10(part, False)
            except fem.ProgramError as exc:
                warnings.append("The check of the result could not be solved (%s), so its stiffness and stress "
                                "are not known. Verify the remodelled part with analyze_stress."
                                % str(exc).split(". ")[0])
            else:
                check = _stress_report(result_sol, fem.near_supports(part, clamp_faces, size, diagonal),
                                       material.yield_strength_mpa)
    finally:
        if not os.environ.get("OPENFILLET_FEM_KEEP"):
            shutil.rmtree(workdir, ignore_errors=True)

    # the result in the document: a mesh object of the kept material; the design space is hidden
    doc = obj.Document
    import Mesh  # FreeCAD's mesh module

    V = ctx.App.Vector
    points = {n: V(p[0], p[1], p[2]) for n, p in smooth.items()}
    shell = Mesh.Mesh()
    shell.addFacets([[points[i], points[j], points[k]] for i, j, k in tris])
    shell.removeDuplicatedPoints()
    feat = doc.addObject("Mesh::Feature", obj.Name + SUFFIX)
    feat.Mesh = shell
    feat.Label = "%s optimized" % obj.Label
    feat.addProperty("App::PropertyString", PROP_SOURCE, "Copilot", "The design space this shape was optimized from")
    setattr(feat, PROP_SOURCE, obj.Name)
    from .mesh_tools import _copy_material

    _copy_material(obj, feat)
    ctx.hide(obj, ctx.body_of(obj), *[o for o in doc.Objects
                                      if o is not feat and getattr(o, PROP_SOURCE, None) == obj.Name])
    watertight = bool(shell.isSolid()) and not shell.hasNonManifolds()
    if not watertight:
        warnings.append("The mesh of the result is not a closed solid (the kept elements touch at edges or points "
                        "that could not be filled); repair_mesh may close it. It still shows where the material "
                        "belongs.")

    # numbers
    kept_share = kept_volume / total_volume
    density = material.density_kg_m3
    history = outcome.history
    stopped = {"converged": "converged", "iterations": "iteration limit", "time": "time limit"}[outcome.stopped]
    label = obj.Label
    result: Dict[str, Any] = {"summary": ""}
    result["optimized"] = {"object": feat.Name, "label": feat.Label, "triangles": len(tris), "watertight": watertight,
                           "volume_mm3": fem.sig(topology.enclosed_volume(smooth, tris)),
                           "design_space": "%s (hidden)" % obj.Name}
    result["kept_percent"] = fem.sig(100.0 * kept_share, 3)
    result["volume_mm3"] = {"design_space": fem.sig(total_volume), "optimized": fem.sig(kept_volume)}
    if density:
        to_kg = density * 1e-9
        result["mass_kg"] = {"design_space": fem.sig(total_volume * to_kg), "optimized": fem.sig(kept_volume * to_kg),
                             "saved": fem.sig((total_volume - kept_volume) * to_kg)}
    stiffness: Dict[str, Any] = {"design_space_compliance_n_mm": fem.sig(full_compliance),
                                 "design_space_displacement_at_loads_mm": fem.sig(full_compliance / load_total)}
    if result_compliance:
        stiffness["optimized_compliance_n_mm"] = fem.sig(result_compliance)
        stiffness["optimized_displacement_at_loads_mm"] = fem.sig(result_compliance / load_total)
        stiffness["compliance_ratio"] = fem.sig(result_compliance / full_compliance, 3)
        stiffness["stiffness_percent_of_design_space"] = fem.sig(100.0 * full_compliance / result_compliance, 3)
    result["stiffness"] = stiffness
    result["iterations"] = outcome.iterations
    result["converged"] = outcome.converged
    result["stopped"] = stopped
    step = max(1, (len(history) + 29) // 30)
    shown = sorted(set(list(range(0, len(history), step)) + [len(history) - 1]))
    result["history"] = {"iteration": [i + 1 for i in shown],
                         "compliance_n_mm": [fem.sig(history[i][0]) for i in shown],
                         "largest_density_change": [fem.sig(history[i][1], 2) for i in shown],
                         "note": "compliance of the loop's model, with material of intermediate density; it "
                                 "falls as the material moves to where it carries load"}
    result["one_piece"] = one_piece
    if len(groups) > 1:
        result["pieces"] = len(groups)
    if voids:
        result["enclosed_voids"] = voids
        notes.append("%d pocket(s) of removed material are closed in on all sides: fine for 3D printing with a "
                     "drain hole or casting with a core, not for machining" % voids)
    if check:
        if material.yield_strength_mpa:
            check["yield_strength_mpa"] = fem.sig(material.yield_strength_mpa)
        else:
            check["safety_factor"] = None
            check["safety_note"] = "the material has no yield strength; pass yield_strength_mpa for a safety factor"
        check["design_space"] = {k: full_report[k] for k in ("max_von_mises_mpa", "away_from_supports_mpa",
                                                              "max_displacement_mm", "safety_factor")
                                 if k in full_report}
        check["note"] = ("a solve of the kept elements as they are. Their stepped surface makes local stress peaks "
                         "that a remodelled part with smooth faces and fillets will not have, so the peak is on "
                         "the high side; von_mises_99_percent_below_mpa is closer to the stress in the members")
        result["check"] = check
        sf = check.get("safety_factor")
        if sf is not None and sf < 1:
            warnings.append("The check's peak stress exceeds the yield strength. Part of that is the stepped "
                            "surface, but the members are highly stressed: keep more (raise keep_percent) or "
                            "use a stronger material, and verify the remodelled part with analyze_stress.")
    result["kept_solid"] = {"faces": ["Face%d" % f for f in solid_faces], "depth_mm": fem.sig(depth, 3),
                            "percent_of_design_space": fem.sig(100.0 * frozen_share, 3)}
    result["min_member_mm"] = fem.sig(member, 3)
    if mirror_axes:
        result["symmetry"] = ["xyz"[k] for k in mirror_axes]
    result["supports"] = [sup.describe() for sup in supports]
    result["loads"] = {"faces": ["Face%d" % f for f in load_faces], "applied_force_n": [fem.sig(c) for c in applied]}
    result["material"] = mat_info
    result["mesh"] = {"fineness": mesh_name, "elements": count, "element_size_mm": fem.sig(size, 3),
                      "nodes": len(corners), "check_nodes": len(mesh.used_nodes()),
                      "loop_elements_too_stiff_by": fem.sig(1.0 / stiff, 3)}
    if cleanup["dropped"] or cleanup["repaired"]:
        result["cleanup"] = {"loose_elements_removed": cleanup["dropped"],
                             "elements_changed_at_edge_contacts": cleanup["repaired"]}
    if not outcome.converged:
        more = "Raise time_limit_s, or use mesh='coarse'" if outcome.stopped == "time" else "Raise max_iterations"
        late = (history[-1 - LATE][0] - history[-1][0]) / history[-1][0] if len(history) > LATE else None
        if late is not None and abs(late) < LATE_GAIN:
            notes.append("the %s stopped the loop after %d iterations while the layout was still changing in "
                         "detail; the compliance fell by only %.1f %% over the last %d, so more iterations "
                         "would gain little" % (stopped, outcome.iterations, 100.0 * late, LATE))
        else:
            warnings.append("The layout had not settled when the %s stopped it after %d iterations: the shape is "
                            "usable but not the best for this mass. %s." % (stopped, outcome.iterations, more))

    if target_path:
        data = topology.stl_bytes(smooth, tris, feat.Label)
        folder = os.path.dirname(target_path)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder, exist_ok=True)
        with open(target_path, "wb") as fh:
            fh.write(data)
        result["export"] = {"path": target_path, "format": "STL (binary, mm)", "triangles": len(tris),
                            "bytes": len(data)}

    # pictures: the kept shape coloured by the check's stress, or the densities on the design space
    surface = fem.Mesh(nodes=dict(smooth))
    for (e, other), tri in zip(source, raw_tris):
        six = topology.six_node_triangle(tets[e], tri)
        for k, (i, j) in enumerate(((0, 1), (1, 2), (2, 0))):
            p, q = smooth[six[i]], smooth[six[j]]
            surface.nodes[six[3 + k]] = (0.5 * (p[0] + q[0]), 0.5 * (p[1] + q[1]), 0.5 * (p[2] + q[2]))
        surface.tris.append(six)
        surface.tri_face.append(face_of.get(tuple(sorted(tri)), 0) if other < 0 else 0)
    stress_values = dict(result_sol.von_mises) if result_sol is not None else {}
    images = []
    if plot != "none":
        t0 = time.monotonic()
        lines = ["KEPT %s PERCENT OF %s" % (fem_label(100.0 * kept_share), label.upper()[:40])]
        if result_compliance:
            lines.append("STIFFNESS %s PERCENT OF THE DESIGN SPACE"
                         % fem_label(100.0 * full_compliance / result_compliance))
        if not one_piece:
            lines.append("NOT ONE PIECE: KEEP MORE")
        if plot == "density":
            sums: Dict[int, List[float]] = {}
            for t, v, x in zip(tets, volumes, outcome.density):
                for n in t:
                    acc = sums.setdefault(n, [0.0, 0.0])
                    acc[0] += v * x
                    acc[1] += v
            data64, note = _render(mesh, {n: s[0] / s[1] for n, s in sums.items()}, view, "DENSITY", "",
                                   "SOLID", lines + ["1 = KEPT  0 = REMOVED (BEFORE THE CUT-OFF)"])
            what = "density on the design space"
        elif stress_values:
            data64, note = _render(surface, stress_values, view, "VON MISES STRESS", "MPa",
                                   "MAX %s MPa" % fem_label(max(stress_values.values())), lines)
            what = "the optimized shape coloured by the check's von Mises stress"
        else:
            data64, note = _render(surface, {}, view, "KEPT MATERIAL", "", "", lines)
            what = "the optimized shape"
        times["plot"] = time.monotonic() - t0
        if data64:
            from ..llm.types import ImageBlock

            images.append(ImageBlock(data64, "image/png"))
            result["plot"] = "%s, %s view, in the attached image" % (what, view)
        elif note:
            result["plot"] = note
    if ctx.state.get("browser_view") and stress_values:
        keep_for_view(ctx, feat, surface, stress_values, "Von Mises stress of the optimized shape", "MPa",
                      "max %s MPa" % fem_label(max(stress_values.values())))

    if warnings:
        result["warnings"] = warnings
    if notes:
        result["notes"] = notes
    result["next"] = ("This is a mesh to look at and remodel from, not the finished part. Remodel it with ordinary "
                      "features: keep %s as the envelope and cut pockets and holes where the result is empty (or "
                      "build ribs and bars where it is solid), with fillets at the joints; then run analyze_stress "
                      "on the remodelled solid with the same supports and loads to verify stress and deflection. "
                      "set_appearance (visible) shows the design space again." % label)
    result["summary"] = _summary(label, feat.Label, result, material, stopped)
    result["time_s"] = dict({k: round(v, 2) for k, v in times.items()}, total=round(time.monotonic() - started, 2))
    return ToolOutput(result, images)


def _summary(label: str, new_label: str, r: Dict[str, Any], material: fem.ElasticMaterial, stopped: str) -> str:
    text = "%s: kept %g %% of the design space" % (label, r["kept_percent"])
    mass = r.get("mass_kg")
    if mass:
        text += " (%g kg of %g kg, %g kg saved)" % (mass["optimized"], mass["design_space"], mass["saved"])
    text += " after %d iterations (%s)." % (r["iterations"], stopped)
    s = r["stiffness"]
    if "compliance_ratio" in s:
        text += (" The optimized shape has %g %% of the full design space's stiffness: the loaded faces move "
                 "%g mm against %g mm (compliance x %g)."
                 % (s["stiffness_percent_of_design_space"], s["optimized_displacement_at_loads_mm"],
                    s["design_space_displacement_at_loads_mm"], s["compliance_ratio"]))
    check = r.get("check")
    if check:
        peak = check.get("away_from_supports_mpa", check["max_von_mises_mpa"])
        text += " Peak von Mises stress %g MPa%s" % (peak, " away from the supports" if "away_from_supports_mpa"
                                                     in check else "")
        if check.get("safety_factor") is not None:
            text += ", safety factor %g against yield" % check["safety_factor"]
        text += " (the stepped surface exaggerates peaks)."
    text += (" The kept material is one piece that joins all supports and loads." if r["one_piece"] else
             " The kept material is NOT one piece: keep more.")
    text += " Added as mesh object '%s'; the design space is hidden." % new_label
    return text


def register(reg: ToolRegistry) -> None:
    load_item = {
        "type": "object",
        "properties": {
            "faces": array({"type": "string"}, "Faces the load acts on, e.g. ['Face6']."),
            "force": num("Total force in N, spread evenly over the faces."),
            "direction": vec3("Direction of the force, e.g. [0, 0, -1] for down. Omit to push into the faces"),
            "pressure": num("Pressure in MPa pushing into the faces; negative pulls."),
            "torque": num("Or: a torque in N*m about 'axis' (right-hand rule)."),
            "axis": vec3("Torque: its axis direction"),
            "point": vec3("Torque: a point on its axis. With force and direction: the force acts here, through "
                          "a rigid bracket on the faces (a remote load)"),
            "moment": vec3("Or: a moment vector in N*m"),
            "bearing": boolean("With force and direction: spread like a pin bearing on a hole."),
        },
        "required": ["faces"],
    }
    support_item = object_schema({
        "faces": array({"type": "string"}, "Faces the support holds."),
        "fix": array(enum("Direction held.", ["x", "y", "z"]), "Directions held; the others are free to slide."),
    }, required=["faces", "fix"])

    @reg.tool(
        "optimize_topology",
        """
        Topology optimisation: where can material be removed from a part and keep it stiff? The solid is
        the design space (model the block the part may fill, with its mounting faces and holes); supports
        and loads are given as in analyze_stress. Finds the layout of keep_percent of the material that
        deflects least under the loads (SIMP, with Gmsh and CalculiX in a loop; one load case) and adds
        it to the document as a mesh object named after the part, hiding the design space (one undo
        step). Returns how much was kept and saved (mass), the stiffness against the full design space
        (compliance ratio, displacement at the loads), the iterations and whether they converged,
        whether the kept material is one piece joining all supports and loads, a check analysis of the
        kept material (peak von Mises stress, safety factor against yield; its stepped surface
        exaggerates peaks) and a picture. Material at supports, loads and keep_faces always stays.
        The result is a mesh to look at and remodel from with ordinary features (pockets and holes where
        it is empty, ribs where it is solid, fillets at joints); verify the remodelled solid with
        analyze_stress. Lower keep_percent saves more and deflects more; if the result is not one piece
        or too highly stressed, keep more. Stiffness is the only goal: no stress or buckling limit, no
        manufacturing constraints, and no loads that depend on the layout (own weight, rotation,
        temperature). Takes about a minute with the default mesh.
        """,
        {
            "object": string("Object name or label of the solid that is the design space."),
            "fixed_faces": array({"type": "string"}, "Faces held fixed, e.g. ['Face1']."),
            "supports": array(support_item, "Faces held in some directions only."),
            "symmetry_faces": array({"type": "string"}, "Flat faces on a symmetry plane, when only a half or "
                                    "quarter of the part is modelled."),
            "loads": array(load_item, "Loads on faces: force, pressure, torque, moment, remote or bearing load."),
            "keep_percent": num("Share of the design space's volume (mass) to keep, %g to %g (default %g)."
                                % (KEEP_RANGE[0], KEEP_RANGE[1], DEFAULT_KEEP), default=DEFAULT_KEEP),
            "keep_faces": array({"type": "string"}, "More faces whose material must stay (sealing faces, bearing "
                                "seats, the rim of a hole). Faces with supports and loads stay anyway."),
            "keep_depth_mm": num("How deep the material behind those faces stays solid (default %g elements)."
                                 % DEPTH_SIZES, minimum=0),
            "min_member_mm": num("Smallest thickness of the members that form (default %g elements; at least "
                                 "%g). Larger gives a simpler layout with fewer, thicker members."
                                 % (MEMBER_SIZES, SMALLEST_MEMBER_SIZES), minimum=0.001),
            "symmetry": array(enum("Axis the mirror plane is normal to.", ["x", "y", "z"]),
                              "Make the result mirror symmetric about planes through the middle of the design "
                              "space, e.g. ['y'], also when the loads are not."),
            "material": string("Optional material instead of the assigned one, e.g. 'aluminium 6061'."),
            "youngs_modulus_gpa": num("Optional Young's modulus in GPa.", minimum=0.0001),
            "poisson_ratio": num("Optional Poisson's ratio.", minimum=-0.99, maximum=0.499),
            "yield_strength_mpa": num("Optional yield strength in MPa, for the safety factor.", minimum=0.001),
            "mesh": enum("Mesh fineness: coarse (about %d elements, fast), medium (%d, default), fine (%d: thinner "
                         "members, several minutes)." % (MESHES["coarse"], MESHES["medium"], MESHES["fine"]),
                         list(MESHES), default=DEFAULT_MESH),
            "max_iterations": integer("Most solves of the loop (default %d)." % DEFAULT_ITERATIONS,
                                      default=DEFAULT_ITERATIONS),
            "time_limit_s": num("Stop iterating in time to finish within this many seconds (default %g); the "
                                "result says when that happened." % DEFAULT_TIME_LIMIT, default=DEFAULT_TIME_LIMIT),
            "export": string("Optional path of an STL file of the optimized shape to write."),
            "overwrite": boolean("Replace an existing export file.", default=False),
            "plot": enum("Picture to return: result (the optimized shape coloured by stress, default), density "
                         "(where material goes, on the design space) or none.", PLOTS, default="result"),
            "view": enum("Camera direction of the picture.", VIEWS, default="iso"),
        },
        required=["object"],
        mutates=True,
        category="inspect",
    )
    def optimize_topology(ctx: FreeCADContext, a: Dict[str, Any]):
        return optimize(ctx, a)
