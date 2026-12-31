"""Running a flow analysis: the case on disk, the mesher, the solver, and the numbers of the result.

The solver runs in batches of :data:`BATCH` iterations. After each batch the fields are read and
the numbers that matter (the drag of a part, the pressure at an inlet) are taken; the run ends when
they have stopped changing, at the fineness's iteration limit, or when the time allowed runs out.
A flow that never settles (most bluff bodies shed vortices) is reported as the average over the
second half of the run, with how much it varied.

Every program is started through ``runner`` (:func:`openfoam.run` by default), so the tests drive
the whole sequence with a stand-in that writes what OpenFOAM would. Nothing here imports FreeCAD.
"""

from __future__ import annotations

import math
import os
import shutil
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import openfoam, results
from .case import AROUND, OUTSIDE, PART, WALL, Fineness, Setup, case_files, control_dict
from .geometry import Frame, Tri, dot, emesh_text, feature_edges, length, out_of, stl_text

BATCH = 50  # solver iterations between two looks at the result
MIN_ITERATIONS = 150  # no result is called settled before this many
FIELDS = ("p", "U", "phi", "nut")
MARKER = "openfillet-case.txt"
DIVERGED = 1e9  # a monitored number this many times its scale means the solution blew up

Runner = Callable[..., Tuple[str, float]]


class AnalysisError(Exception):
    """The analysis cannot give a result: the mesh leaked, an opening got no cells, the solution
    diverged. The message says what to change."""


def sig(x: float, digits: int = 4) -> float:
    """``x`` rounded to ``digits`` significant digits."""
    if x == 0 or not math.isfinite(x):
        return 0.0 if x == 0 else x
    return round(x, digits - 1 - int(math.floor(math.log10(abs(x)))))


# ----------------------------------------------------------------------
# the case folder
# ----------------------------------------------------------------------

def _write(folder: str, name: str, text: str) -> None:
    path = os.path.join(folder, *name.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def write_case(folder: str, setup: Setup, surface: Dict[str, Sequence[Tri]], end: int = BATCH) -> None:
    """Write the whole case: the dictionaries, the surface (one STL solid per region, in metres, in
    the coordinates the flow is solved in) and its sharp edges."""
    for name, text in case_files(setup, end).items():
        _write(folder, name, text)
    triangles: List[Tri] = []
    groups: List[int] = []
    for number, tris in enumerate(surface.values()):
        triangles.extend(tris)
        groups.extend([number] * len(tris))
    _write(folder, "constant/triSurface/%s.stl" % PART, stl_text(surface))
    points, edges = feature_edges(triangles, groups=groups)
    _write(folder, "constant/triSurface/%s.eMesh" % PART, emesh_text(points, edges, PART + ".eMesh"))
    _write(folder, MARKER, "An OpenFOAM case written by OpenFillet's analyze_flow (%s the part).\n"
                           "Run it again by hand with: blockMesh; snappyHexMesh -overwrite; simpleFoam\n"
                           "Lengths are metres and pressures are divided by the density (m^2/s^2).\n"
           % ("flow around" if setup.mode == AROUND else "flow through"))


def check_patches(setup: Setup, patches: Dict[str, results.Patch]) -> None:
    """AnalysisError when the mesh does not have what the analysis needs."""
    def faces(name: str) -> int:
        patch = patches.get(name)
        return patch.size if patch is not None else 0

    if setup.mode == AROUND:
        if not faces(PART):
            raise AnalysisError("the mesher found no surface of the part: the mesh's cells are larger than it. "
                                "Use a finer mesh")
        return
    if faces(OUTSIDE):
        raise AnalysisError("the fluid volume is not closed: the mesh leaked out of it (through a gap between "
                            "faces, or because the solid is not the fluid's volume). check_geometry shows "
                            "whether the solid is valid")
    if not faces(WALL):
        raise AnalysisError("the mesher found no walls: the fluid volume is thinner than the mesh's cells. "
                            "Use a finer mesh")
    for o in setup.openings:
        if not faces(o.name):
            raise AnalysisError("%s (%s) got no cells: the opening is too small for this mesh. Use a finer mesh"
                                % (o.name, ", ".join("Face%d" % f for f in o.faces)))


def build_mesh(install: openfoam.Install, folder: str, setup: Setup, timeout: float,
               cancelled: Optional[Callable[[], bool]] = None,
               runner: Runner = openfoam.run) -> Tuple[Dict[str, Any], str]:
    """Run blockMesh, snappyHexMesh and checkMesh on a written case. Returns (what checkMesh said,
    the OpenFOAM release)."""
    started = time.monotonic()

    def step(program: str, args: List[str]) -> str:
        left = timeout - (time.monotonic() - started)
        if left <= 1.0:
            raise openfoam.FoamError("meshing took longer than %d seconds and was stopped. Use a coarser mesh"
                                     % int(timeout))
        return runner(openfoam.command(install, program, args, folder), folder, program, left, cancelled,
                      env=openfoam.environment(install))[0]

    try:
        out = step("blockMesh", [])
    except openfoam.Stopped:
        raise
    except openfoam.FoamError:
        openfoam.check_release(openfoam.head(folder, "blockMesh"))  # the wrong OpenFOAM is the likelier reason
        raise
    version = openfoam.check_release(openfoam.head(folder, "blockMesh") or out)
    step("snappyHexMesh", ["-overwrite"])
    check = results.mesh_check(step("checkMesh", []))
    try:
        with open(os.path.join(folder, "constant", "polyMesh", "boundary"), "r", encoding="utf-8",
                  errors="replace") as fh:
            boundary = fh.read()
    except OSError:
        raise AnalysisError("the mesher wrote no mesh")
    check_patches(setup, {p.name: p for p in results.read_boundary(boundary)})
    return check, version


# ----------------------------------------------------------------------
# the solver
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class Monitor:
    """A number of the result that has to stop changing before the flow counts as settled."""

    key: str  # of the batch's sample: "fx", "p:inlet_1", "q:outlet_2"
    scale: float  # changes are measured against the number itself, or this when it is near zero


@dataclass
class Outcome:
    mesh: results.Mesh
    fields: Dict[str, results.Field]  # of the last iteration
    loads: results.WallLoads  # on the walls, of the last iteration
    openings: Dict[str, results.OpeningFlow]  # of the last iteration
    samples: List[Dict[str, float]]  # one per batch
    mean: Dict[str, float]  # the samples' mean over the last ``averaged`` batches
    iterations: int
    settled: bool
    spread: float  # the largest change of a monitored number over those batches, as a share
    averaged: int
    stopped: str  # "" settled; "iterations" or "time": why the run ended without settling
    max_speed: float
    residuals: Dict[str, float] = field(default_factory=dict)
    seconds: float = 0.0


def monitors(setup: Setup, frontal_area: float = 0.0) -> List[Monitor]:
    """What has to settle: the drag of a part in a stream; in a passage each inlet's pressure and,
    with several outlets, how the flow divides."""
    rho = setup.fluid.density
    if setup.mode == AROUND:
        return [Monitor("fx", 0.5 * rho * setup.speed ** 2 * max(frontal_area, 1e-12))]
    out: List[Monitor] = []
    inlets = [o for o in setup.openings if o.kind == "inlet"]
    outlets = [o for o in setup.openings if o.kind == "outlet"]
    total = sum(abs(o.flow_rate or 0.0) for o in inlets)
    for o in inlets:
        speed = abs(o.flow_rate or 0.0) / o.area if o.area > 0 else 0.0
        out.append(Monitor("p:" + o.name, 0.1 * 0.5 * rho * speed ** 2))
    if len(outlets) > 1:
        out += [Monitor("q:" + o.name, total) for o in outlets]
    return out


def take_sample(setup: Setup, mesh: results.Mesh, fields: Dict[str, results.Field],
                centres: Optional[Dict[int, Any]] = None
                ) -> Tuple[Dict[str, float], results.WallLoads, Dict[str, results.OpeningFlow]]:
    """The numbers of one look at the solution: the force on the walls (f: total, p: the pressure's
    part, m: moment, in N and N m in the solver's axes), y+, and each opening's flow (q, m^3/s out
    of the fluid), pressure (p, Pa) and backflow."""
    fluid = setup.fluid
    loads = results.wall_loads(mesh, fields, setup.walls, fluid.density, fluid.viscosity, setup.moment_point,
                               centres)
    total = loads.total
    sample = {"fx": total[0], "fy": total[1], "fz": total[2],
              "px": loads.pressure[0], "py": loads.pressure[1], "pz": loads.pressure[2],
              "mx": loads.moment[0], "my": loads.moment[1], "mz": loads.moment[2],
              "y_plus_mean": loads.y_plus_mean, "y_plus_max": loads.y_plus_max}
    flows: Dict[str, results.OpeningFlow] = {}
    for o in setup.openings:
        flow = flows[o.name] = results.opening_flow(mesh, fields, o.name, fluid.density)
        sample["q:" + o.name] = flow.flow
        sample["p:" + o.name] = flow.pressure
        sample["back:" + o.name] = flow.backflow
    return sample, loads, flows


def _steady(samples: List[Dict[str, float]], watch: Sequence[Monitor], window: int) -> Tuple[bool, float]:
    """(whether every monitored number is steady over the last ``window`` samples, the largest spread)."""
    steady, spread = True, 0.0
    for m in watch:
        state = results.steadiness([s[m.key] for s in samples], m.scale, window=window)
        steady = steady and state["steady"]
        spread = max(spread, state["spread"])
    return steady, spread


def _tail(folder: str, name: str, chars: int = 6000) -> str:
    try:
        with open(os.path.join(folder, name), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - chars))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


DIVERGED_HELP = ("the solution diverged (the solver's numbers grew without bound) %s. Usual reasons: an opening "
                 "much too small for its flow rate, a speed that needs a compressible analysis, or a mesh with "
                 "bad cells at thin gaps; a finer mesh, or turbulence='k-omega-sst', often helps")


def solve(install: openfoam.Install, folder: str, setup: Setup, fineness: Fineness, deadline: float,
          watch: Sequence[Monitor], cancelled: Optional[Callable[[], bool]] = None,
          runner: Runner = openfoam.run, clock: Callable[[], float] = time.monotonic) -> Outcome:
    """Run the solver on a meshed case until the monitored numbers settle (see the module's text).
    ``deadline`` is a time of ``clock`` after which no new batch is started."""
    started = clock()
    mesh = results.read_mesh(folder)
    centres = results.cell_centres(mesh, {mesh.owner[f] for f in mesh.patch_faces(setup.walls)})
    samples: List[Dict[str, float]] = []
    fields: Dict[str, results.Field] = {}
    loads: Optional[results.WallLoads] = None
    flows: Dict[str, results.OpeningFlow] = {}
    done, settled, stopped, batch_seconds, output = 0, False, "", 0.0, ""
    while done < fineness.iterations:
        now = clock()
        if samples and now + 1.3 * batch_seconds > deadline:
            stopped = "time"
            break
        end = min(done + BATCH, fineness.iterations)
        _write(folder, "system/controlDict", control_dict(end))
        try:
            output, batch_seconds = runner(openfoam.command(install, openfoam.SOLVER, [], folder), folder,
                                           openfoam.SOLVER, max(20.0, deadline - now), cancelled,
                                           env=openfoam.environment(install))
        except openfoam.Stopped:
            raise
        except openfoam.FoamError as exc:
            text = _tail(folder, "log." + openfoam.SOLVER) + str(exc)
            if "sigFpe" in text or "Floating point" in text or "floating point" in text:
                raise AnalysisError(DIVERGED_HELP % ("between iterations %d and %d" % (done, end)))
            if "took longer" in str(exc) and not samples:
                raise AnalysisError("the solver did not get through its first %d iterations in the time allowed "
                                    "for this mesh setting; use a coarser mesh" % BATCH)
            raise
        times = results.time_folders(folder)
        if not times or times[-1][0] <= 0:
            raise AnalysisError("the solver wrote no result")
        latest = times[-1]
        fields = results.read_time(folder, latest[1], FIELDS)
        if "p" not in fields or "U" not in fields or "phi" not in fields:
            raise AnalysisError("the solver's result is incomplete (no p, U or phi at iteration %s)" % latest[1])
        sample, loads, flows = take_sample(setup, mesh, fields, centres)
        for m in watch:
            value = sample.get(m.key, 0.0)
            if not math.isfinite(value) or abs(value) > DIVERGED * max(m.scale, 1e-30):
                raise AnalysisError(DIVERGED_HELP % ("by iteration %s" % latest[1]))
        samples.append(sample)
        for _t, name in times[:-1]:  # only the newest fields are needed to go on
            if name != "0":
                shutil.rmtree(os.path.join(folder, name), ignore_errors=True)
        reached = int(round(latest[0]))
        ended_itself = reached < end  # the solver's own residual limits were met
        done = max(reached, done + 1) if ended_itself else end
        if ended_itself or (done >= MIN_ITERATIONS and _steady(samples, watch, results.STEADY_WINDOW)[0]):
            settled = True
            break
    if loads is None:
        raise AnalysisError("the solver ran no iterations")
    if not settled and not stopped:
        stopped = "iterations"
    averaged = min(len(samples), results.STEADY_WINDOW if settled else max(results.STEADY_WINDOW, len(samples) // 2))
    last = samples[-averaged:]
    mean = {k: sum(s[k] for s in last) / len(last) for k in last[0]}
    spread = _steady(samples, watch, averaged)[1] if averaged > 1 else 0.0
    return Outcome(mesh, fields, loads, flows, samples, mean, done, settled, spread, averaged, stopped,
                   results.speed_range(fields["U"])[0], results.residuals(output), clock() - started)


# ----------------------------------------------------------------------
# the numbers of the result
# ----------------------------------------------------------------------

def around_numbers(setup: Setup, outcome: Outcome, frame: Frame, frontal_area: float,
                   reference_area: Optional[float] = None) -> Dict[str, Any]:
    """Forces on a part in a stream. Drag is along the stream, lift along the frame's up direction,
    the side force along the third axis; ``force_n`` and ``moment_nm`` are in document axes.
    Coefficients are on ``reference_area`` (m^2), the frontal area unless another is given."""
    m = outcome.mean
    rho, speed = setup.fluid.density, setup.speed
    q = 0.5 * rho * speed * speed
    area = reference_area if reference_area else frontal_area
    drag, side, lift = m["fx"], m["fy"], m["fz"]
    out: Dict[str, Any] = {
        "drag_n": sig(drag), "lift_n": sig(lift), "side_force_n": sig(side),
        "force_n": [sig(c) for c in out_of(frame, (drag, side, lift))],
        "moment_nm": [sig(c) for c in out_of(frame, (m["mx"], m["my"], m["mz"]))],
        "dynamic_pressure_pa": sig(q),
        "drag_power_w": sig(drag * speed),
    }
    if q > 0 and area > 0:
        out["drag_coefficient"] = sig(drag / (q * area), 3)
        out["lift_coefficient"] = sig(lift / (q * area), 3)
    if abs(drag) > 0:
        out["pressure_share_of_drag"] = round(m["px"] / drag, 2)
    return out


def through_numbers(setup: Setup, outcome: Outcome, frame: Frame) -> Dict[str, Any]:
    """Flow and pressure at each opening of a passage, and across it: the pressure drop (static,
    inlets minus outlets, weighted by flow), the loss of total pressure, the loss coefficient on
    the main inlet's dynamic pressure, and the power the loss takes."""
    m = outcome.mean
    rho = setup.fluid.density
    inlets: List[Dict[str, Any]] = []
    outlets: List[Dict[str, Any]] = []
    sums = {"inlet": [0.0, 0.0, 0.0], "outlet": [0.0, 0.0, 0.0]}  # flow, flow x static, flow x total
    main_speed, main_flow = 0.0, -1.0
    leaving = sum(max(m["q:" + o.name], 0.0) for o in setup.openings if o.kind == "outlet")
    for o in setup.openings:
        flow = m["q:" + o.name]  # out of the fluid
        patch = outcome.openings[o.name]
        speed = abs(flow) / patch.area if patch.area > 0 else 0.0
        static = m["p:" + o.name]
        total = static + 0.5 * rho * speed * speed
        entry: Dict[str, Any] = {
            "name": o.name, "faces": ["Face%d" % f for f in o.faces], "area_mm2": sig(o.area * 1e6),
            "flow_l_min": sig(abs(flow) * 60000.0), "mean_speed_m_s": sig(speed),
            "pressure_pa": sig(static), "total_pressure_pa": sig(total)}
        if o.kind == "inlet":
            inlets.append(entry)
            if abs(flow) > main_flow:
                main_flow, main_speed = abs(flow), speed
        else:
            if leaving > 0:
                entry["share_of_flow"] = round(max(flow, 0.0) / leaving, 3)
            if flow < 0:
                entry["note"] = "fluid enters here instead of leaving"
            back = m.get("back:" + o.name, 0.0)
            if flow > 0 and back > 0.05 * flow:
                entry["backflow_share"] = round(back / flow, 2)
            outlets.append(entry)
        acc = sums[o.kind]
        acc[0] += abs(flow)
        acc[1] += abs(flow) * static
        acc[2] += abs(flow) * total
    out: Dict[str, Any] = {"inlets": inlets, "outlets": outlets}
    q_in, q_out = sums["inlet"][0], sums["outlet"][0]
    if q_in > 0 and q_out > 0:
        drop = sums["inlet"][1] / q_in - sums["outlet"][1] / q_out
        loss = sums["inlet"][2] / q_in - sums["outlet"][2] / q_out
        out["pressure_drop_pa"] = sig(drop)
        out["total_pressure_loss_pa"] = sig(loss)
        if main_speed > 0:
            out["loss_coefficient"] = sig(loss / (0.5 * rho * main_speed ** 2), 3)
        out["power_lost_w"] = sig(loss * q_in)
        out["flow_imbalance_percent"] = round(100.0 * (q_in - q_out) / q_in, 2) + 0.0  # no "-0.0"
    out["force_on_walls_n"] = [sig(c) for c in out_of(frame, (m["fx"], m["fy"], m["fz"]))]
    return out


# ----------------------------------------------------------------------
# what the plots show
# ----------------------------------------------------------------------

def cut_values(mesh: results.Mesh, fields: Dict[str, results.Field], origin: Sequence[float],
               normal: Sequence[float], right: Optional[Sequence[float]], kind: str, density: float
               ) -> Tuple[List[Tuple[results.Polygon, float]], List[Tuple[float, float]]]:
    """A cut through the flow for :func:`openfillet.scene.flow_plot.render_slice`: (each cut cell's
    polygon and its speed in m/s or, for kind "pressure", its pressure in Pa; each cell's velocity
    within the plane)."""
    u_axis, v_axis, _n = results.plane_axes(normal, right)
    velocity, pressure = fields["U"], fields["p"]
    cells: List[Tuple[results.Polygon, float]] = []
    arrows: List[Tuple[float, float]] = []
    for c, polygon in results.slice_cells(mesh, origin, normal, right):
        v = velocity.cell(c)
        arrows.append((dot(v, u_axis), dot(v, v_axis)))
        cells.append((polygon, density * pressure.cell(c) if kind == "pressure" else length(v)))
    return cells, arrows


def value_range(values: Sequence[float], trim: float = 0.0) -> Tuple[float, float]:
    """(lowest, highest) of the values, leaving out the share ``trim`` at each end (a few cells at a
    sharp corner would otherwise take the whole colour scale)."""
    if not values:
        return 0.0, 1.0
    ordered = sorted(values)
    skip = min(int(len(ordered) * trim), (len(ordered) - 1) // 2)
    lo, hi = ordered[skip], ordered[len(ordered) - 1 - skip]
    if hi <= lo:
        hi = lo + max(abs(lo) * 1e-6, 1e-12)
    return lo, hi
