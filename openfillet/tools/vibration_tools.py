"""Vibration response tool: analyze_vibration.

How much does a part move, and how high does its stress get, when it is shaken (a frequency sweep),
hit by a shock pulse, or dropped? ``analyze_stress`` with analysis='modal' only says where the natural
frequencies are; this adds damping and amplitudes, by modal superposition.

The part is exported, meshed by Gmsh and solved by CalculiX exactly as ``analyze_stress`` does it (the
helpers of :mod:`openfillet.tools.fem_tools` are reused): one static step with the excitation at full
size and one frequency step that writes every mode's shape and stresses. The response itself is mixed
from those shapes in plain Python (:mod:`openfillet.tools.vibration`). Nothing is added to the
document; the summary is stored on the object (``CopilotVibration``, a hidden JSON string) and
``stress_results`` returns it under "vibration". See docs/vibration.md.
"""

from __future__ import annotations

import bisect
import datetime
import json
import math
import os
import shutil
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import fem
from . import fem_tools
from . import materials as mat
from . import vibration as vib
from .fc import FreeCADContext
from .registry import (
    ToolError, ToolOutput, ToolRegistry, array, boolean, enum, integer, num, object_schema, string, vec3,
)

ANALYSES = ["harmonic", "shock", "drop"]
SERIES_ROWS = 24  # rows of the response curve or time history in the result (the csv has them all)
MAX_RESONANCES = 12
MAX_SPECIAL = 8
TRACKED = 3  # nodes followed over a sweep for every shape: where it is largest
RESPONSE_TIME_LIMIT = 30.0  # seconds for each search of a peak (stress, displacement)
FIELD_VALUES = 2.0e6  # nodes x modes at most: 9 numbers each in memory, about 160 bytes each in the result file
DROP_MODES = 20
MASS_GAIN = 0.05  # a drop: twice the modes must add this share of the mass, or no more are asked for
# options that belong to one kind of analysis
OPTIONS = {
    "harmonic": ("frequency_range_hz", "frequencies_hz"),
    "shock": ("shape", "duration_ms"),
    "drop": ("impact_faces", "height_mm", "velocity_m_s", "direction"),
}
ASSUMED_DAMPING = ("damping was not given: %g %% of critical was assumed for every mode (typical: 1-2 %% for welded "
                   "or bolted steel and aluminium, 2-5 %% for plastics, less than 1 %% for a part machined from one "
                   "piece). %s")
DAMPING_MATTERS = {
    "harmonic": "At a resonance the response is in inverse proportion to it",
    "shock": "It changes the first peak of a shock little, and decides how fast the ringing dies away",
    "drop": "It changes the first peak of an impact little, and decides how fast the ringing dies away",
}


# ----------------------------------------------------------------------
# inputs
# ----------------------------------------------------------------------

def _unit(value: Any, what: str) -> Tuple[float, float, float]:
    v = fem_tools._vec(value, what)
    length = fem.norm(v)
    if length <= 0:
        raise ToolError("%s must not be [0, 0, 0]" % what)
    return (v[0] / length, v[1] / length, v[2] / length)


def _dir_text(d: Sequence[float]) -> str:
    return "[%s]" % ", ".join("%g" % fem.sig(c, 3) for c in d)


def parse_base(item: Optional[Dict[str, Any]]) -> Optional[Tuple[float, Tuple[float, float, float]]]:
    """base_acceleration as (size in mm/s^2, unit direction)."""
    if not item:
        return None
    g, si = item.get("g"), item.get("m_s2")
    if (g is None) == (si is None):
        raise ToolError("base_acceleration: give its size as g (multiples of 9.81 m/s^2) or as m_s2, not both")
    size = float(g) * fem.GRAVITY_MM_S2 if g is not None else float(si) * 1000.0
    if not size > 0:
        raise ToolError("base_acceleration: the size must be positive")
    if item.get("direction") is None:
        raise ToolError("base_acceleration needs the direction the supports are shaken in, e.g. [0, 0, 1]")
    return size, _unit(item["direction"], "base_acceleration: direction")


def check_options(kind: str, a: Dict[str, Any]) -> None:
    for other, names in OPTIONS.items():
        if other == kind:
            continue
        for name in names:
            if a.get(name) is not None:
                raise ToolError("%s belongs to a %s analysis; leave it out of a %s analysis" % (name, other, kind))
    if kind == "drop":
        for name in ("fixed_faces", "supports", "loads", "base_acceleration"):
            if a.get(name):
                raise ToolError("a drop is held by its impact_faces only and has no loads; leave out %s" % name)


def parse_range(a: Dict[str, Any]) -> Tuple[Optional[Tuple[float, float]], List[float]]:
    span = None
    if a.get("frequency_range_hz") is not None:
        low, high = float(a["frequency_range_hz"][0]), float(a["frequency_range_hz"][1])
        if not 0.0 < low < high:
            raise ToolError("frequency_range_hz is [from, to] in Hz with 0 < from < to, e.g. [10, 2000]")
        span = (low, high)
    special = sorted({float(f) for f in a.get("frequencies_hz") or []})
    if any(f <= 0 for f in special):
        raise ToolError("frequencies_hz must be positive")
    if len(special) > MAX_SPECIAL:
        raise ToolError("frequencies_hz takes at most %d frequencies; the sweep covers the rest" % MAX_SPECIAL)
    return span, special


def _excitation_text(kind: str, loads: List[fem.Load], base: Optional[Tuple[float, Tuple[float, float, float]]],
                     shape: Optional[str], duration: Optional[float]) -> str:
    if base is not None:
        what = "base acceleration %g g (%g m/s^2) along %s" % (
            fem.sig(base[0] / fem.GRAVITY_MM_S2), fem.sig(base[0] / 1000.0), _dir_text(base[1]))
    else:
        what = "; ".join(ld.describe() for ld in loads)
    if kind == "harmonic":
        return what + (", as amplitudes of a sine" if base is None else ", the amplitude of a sine")
    if shape == "step":
        return what + ", applied suddenly and held"
    return "%s, as the peak of a %s pulse of %g ms" % (what, shape.replace("_", " "), fem.sig(duration * 1000.0))


def _ms(seconds: float) -> float:
    return fem.sig(seconds * 1000.0)


# ----------------------------------------------------------------------
# the solver runs
# ----------------------------------------------------------------------

class _Runs:
    """The mesh and the two CalculiX runs of one analysis, and their times."""

    def __init__(self, ctx: FreeCADContext, shape: Any, fineness: fem.Fineness, started: float) -> None:
        self.shape, self.fineness = shape, fineness
        self.gmsh, self.ccx = fem_tools.find_programs(ctx.App)
        self.workdir = tempfile.mkdtemp(prefix="openfillet_vib_")
        self.threads = fem.default_threads()
        # one mesh and two solver runs (static, modes)
        self.deadline = started + fineness.mesh_timeout + 2.0 * fineness.solve_timeout
        self.mesh_time = self.solve_time = 0.0
        self.last_modal = 0.0

    def close(self) -> None:
        if not os.environ.get("OPENFILLET_FEM_KEEP"):
            shutil.rmtree(self.workdir, ignore_errors=True)

    def mesh(self, faces_used: Sequence[int]) -> Tuple[fem.Mesh, float, float]:
        shape = self.shape
        brep = os.path.join(self.workdir, "part.brep")
        shape.exportBrep(brep)
        diagonal = float(shape.BoundBox.DiagonalLength)
        size = fem.element_size(self.fineness, diagonal, abs(float(shape.Volume)), float(shape.Area))
        mesh, size, self.mesh_time = fem_tools._mesh(self.gmsh, self.workdir, brep, len(shape.Faces), size,
                                                     self.fineness, self.deadline)
        fem.check_face_numbers(mesh, [(float(f.Area), fem_tools._xyz(f.CenterOfMass)) for f in shape.Faces], diagonal)
        missing = [f for f in faces_used if f not in set(mesh.tri_face)]
        if missing:
            raise ToolError("the mesh has no elements on Face%d (a face too small for the mesh?). Pick a larger "
                            "face, or use a finer mesh" % missing[0])
        return mesh, size, diagonal

    def static(self, mesh: fem.Mesh, material: fem.ElasticMaterial, fixed_nodes: List[int],
               supports: Optional[List[fem.Support]], forces: Dict[int, List[float]],
               applied: Sequence[float]) -> Dict[str, Dict[int, List[float]]]:
        """The static response to the nodal ``forces``: displacements and stresses."""
        deck = fem.ccx_input(mesh, material, fixed_nodes, forces, supports=supports)
        scale = fem.load_scale(forces, applied)
        for attempt in range(2):
            _out, took = fem_tools._solve(self.ccx, self.workdir, deck, self.fineness, self.deadline, self.threads)
            self.solve_time += took
            frd = fem.read_frd(fem_tools._read(self.workdir, "job.frd"))
            dat = fem_tools._read(self.workdir, "job.dat")
            reaction = fem.support_reaction(fem.read_reaction_totals(dat), forces, fixed_nodes) if dat else None
            if fem.balanced(reaction, applied, scale=scale):
                break
            if attempt == 1:
                raise ToolError("the solver's static result does not balance the loads (support reaction %s N for "
                                "loads of %s N), so it cannot be trusted. Check that the supports hold the part in "
                                "every direction and that it is one valid solid (check_geometry), or try another "
                                "mesh fineness"
                                % ([fem.sig(c) for c in reaction or []], [fem.sig(c) for c in applied]))
        if not frd.get("DISP") or not frd.get("STRESS"):
            raise ToolError("CalculiX wrote no displacement or stress results")
        return frd

    def modes(self, mesh: fem.Mesh, material: fem.ElasticMaterial, fixed_nodes: List[int],
              supports: Optional[List[fem.Support]], count: int) -> Tuple[vib.Modes, Optional[List[float]]]:
        """The lowest ``count`` modes with their stresses, and the mass that can move along x, y, z."""
        deck = vib.frequency_deck(mesh, material, fixed_nodes, count, supports=supports)
        _out, took = fem_tools._solve(self.ccx, self.workdir, deck, self.fineness, self.deadline, self.threads)
        self.solve_time += took
        self.last_modal = took
        path = os.path.join(self.workdir, "job.frd")
        if not os.path.isfile(path):
            raise ToolError("CalculiX wrote no natural frequencies")
        with open(path, encoding="ascii", errors="replace") as fh:
            modes = vib.read_modes(fh)
        if modes.frequencies[0] < fem.RIGID_HZ:
            raise ToolError("the first mode is at about 0 Hz: the part (or a piece of it) can move without "
                            "bending, so the supports do not hold it. Fix more faces, or hold them in more "
                            "directions")
        return modes, vib.read_total_effective_mass(fem_tools._read(self.workdir, "job.dat"))

    def time_for(self, count: int, was: int) -> bool:
        """True when solving for ``count`` modes (after ``was``) still fits in the time limit."""
        need = self.last_modal * count / float(max(was, 1)) * 1.5
        return time.monotonic() + need < self.deadline and need < self.fineness.solve_timeout


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------

def _moment(mesh: fem.Mesh, shapes: vib.Shapes, shares: Sequence[float], material: fem.ElasticMaterial,
            clamp_faces: List[int], size: float, diagonal: float, min_dim: float,
            reversing: bool) -> Tuple[fem.Solution, Dict[str, Any]]:
    """The part at one instant (each shape with its share) as a static result, and analyze_stress's
    summary of it: the peak with its place, the peak away from the supports, the safety factor."""
    disp = shapes.mixed(vib.MOTION, shares)
    stress = shapes.mixed(vib.STRESS, shares)
    sol = fem.Solution(mesh, disp, stress, {n: fem.von_mises(s) for n, s in stress.items()}, None)  # type: ignore
    # nonlinear=True: no advice to run analyze_stress's large_deflection, which this tool does not have
    summary = fem.summarize(sol, material, clamp_faces, [0.0, 0.0, 0.0], size, diagonal, min_dim, nonlinear=True)
    if reversing:
        _reversing(sol, summary, material, lambda flipped: fem.summarize(
            flipped, material, clamp_faces, [0.0, 0.0, 0.0], size, diagonal, min_dim, nonlinear=True))
    return sol, summary


def _reversing(sol: fem.Solution, summary: Dict[str, Any], material: fem.ElasticMaterial,
               summarize: Callable[[fem.Solution], Dict[str, Any]]) -> None:
    """Correct the ``summary`` of one instant of a sine: half a cycle later every stress has the other sign,
    so tension and compression swap, and a brittle material is rated by the worse of the two."""
    for key in ("principal_at_max_mpa", "mostly"):
        summary["stress"].pop(key, None)
    if material.yield_strength_mpa or not material.tensile_strength_mpa:
        return
    flipped = fem.Solution(sol.mesh, sol.displacement, {n: tuple(-x for x in s) for n, s in sol.stress.items()},  # type: ignore
                           sol.von_mises, None)
    other = summarize(flipped)["safety"]
    if (other.get("safety_factor") or math.inf) < (summary["safety"].get("safety_factor") or math.inf):
        summary["safety"] = other


def _moved(mesh: fem.Mesh, shapes: vib.Shapes, peak: vib.Peak, sample: vib.Sample,
           faces_of: Dict[int, List[int]]) -> Dict[str, Any]:
    """The largest displacement and where it is."""
    out: Dict[str, Any] = {"max_displacement_mm": fem.sig(peak.value)}
    if peak.node is None:
        return out
    nid = shapes.nodes[peak.node]
    out.update(fem._where(mesh, nid, faces_of, None))
    comps = shapes.rows(vib.MOTION, peak.node)[0]
    shares = sample.frozen(peak.angle)
    out["vector_mm"] = [fem.sig(sum(c * x for c, x in zip(shares, row))) for row in comps]
    return out


def _faces(block: Dict[str, Any]) -> List[str]:
    return block.get("faces") or block.get("nearest_faces") or []


def _safety_text(sf: Dict[str, Any]) -> str:
    if sf.get("safety_factor") is None:
        return ""
    if "yield_strength_mpa" in sf:
        text = "; safety factor %g against yield (%g MPa)" % (sf["safety_factor"], sf["yield_strength_mpa"])
        return text + (": the part yields" if sf["safety_factor"] < 1 else "")
    text = "; safety factor %g against fracture (brittle; tensile strength %g MPa)" % (
        sf["safety_factor"], sf["tensile_strength_mpa"])
    return text + (": the part cracks" if sf["safety_factor"] < 1 else "")


def _stress_text(stress: Dict[str, Any]) -> str:
    where = ", ".join(_faces(stress))
    text = "%g MPa%s" % (stress["max_von_mises_mpa"], " at %s" % where if where else "")
    if stress.get("at_support"):
        away = stress.get("away_from_supports")
        text += " (at a fixed face%s)" % ("; %g MPa away from the supports" % away["max_von_mises_mpa"]
                                          if away else "")
    return text


def _ratio(value: float, reference: float) -> Optional[float]:
    return fem.sig(value / reference, 3) if reference > 0 else None


def _search_warning(peaks: Sequence[vib.Peak], warnings: List[str]) -> None:
    if any(not p.complete for p in peaks):
        warnings.append("Many modes take part: the search for the peak was cut short after the %d points that "
                        "could be highest (it is given %d s). A point elsewhere could be a little higher; a "
                        "coarser mesh or fewer modes lets the search finish."
                        % (max(p.visited for p in peaks), int(RESPONSE_TIME_LIMIT)))


def _large(peak_mm: float, diagonal: float, min_dim: float, warnings: List[str]) -> None:
    if peak_mm > 0.05 * diagonal or (min_dim > 0 and peak_mm > 0.5 * min_dim):
        warnings.append("The part moves a lot (%.3g mm): this linear, small-deformation analysis is only "
                        "approximate here, and the part may yield or hit its neighbours first." % peak_mm)


def harmonic_response(shapes: vib.Shapes, ex: vib.Excitation, natural: List[float], span: Tuple[float, float],
                      special: List[float], mesh: fem.Mesh, faces_of: Dict[int, List[int]],
                      deadline: float) -> Dict[str, Any]:
    """The sweep: the response curve, the resonance peaks and the frequencies of special interest."""
    freqs = vib.sweep_frequencies(span[0], span[1], natural, ex.damping, special)
    samples = [vib.harmonic_sample(f, ex) for f in freqs]
    tracked = {kind: shapes.leaders(kind, TRACKED) for kind in (vib.STRESS, vib.MOTION)}
    stress = [shapes.peak_at(vib.STRESS, s, tracked[vib.STRESS]) for s in samples]
    moved = [shapes.peak_at(vib.MOTION, s, tracked[vib.MOTION]) for s in samples]

    def index_of(f: float) -> int:
        k = bisect.bisect_left(freqs, f)
        if k >= len(freqs) or (k > 0 and f - freqs[k - 1] < freqs[k] - f):
            k -= 1
        return k

    def exact(k: int) -> None:
        """The peak over every node, not only the tracked ones, at sample k."""
        if k in done:
            return
        if time.monotonic() > deadline:
            late.append(k)
            return
        done.add(k)
        for kind, peaks in ((vib.STRESS, stress), (vib.MOTION, moved)):
            peak = shapes.peak_at(kind, samples[k])
            if peak.value >= peaks[k].value:
                peaks[k] = peak

    done: set = set()
    late: List[int] = []
    inside = [(i, f) for i, f in enumerate(natural) if span[0] <= f <= span[1]]
    for _i, f in inside:
        exact(index_of(f))
    for f in special:
        exact(index_of(f))
    exact(0)
    exact(len(freqs) - 1)
    for _again in range(4):  # the worst frequency itself, wherever it is
        worst = max(range(len(freqs)), key=lambda k: stress[k].value)
        if worst in done:
            break
        exact(worst)
    worst = max(range(len(freqs)), key=lambda k: stress[k].value)

    static = {vib.STRESS: shapes.top[vib.STRESS][0], vib.MOTION: shapes.top[vib.MOTION][0]}
    found: List[Tuple[float, Dict[str, Any]]] = []
    quiet: List[int] = []
    half = 2.0 * ex.damping
    for i, f in inside:
        k = index_of(f)
        sides = [index_of(f * (1.0 - half)), index_of(f * (1.0 + half))]
        sides = [j for j in sides if j != k]
        is_peak = any(all(peaks[k].value > 1.02 * peaks[j].value for j in sides) for peaks in (stress, moved))
        if not sides or not is_peak:
            quiet.append(i + 1)
            continue
        row: Dict[str, Any] = {"mode": i + 1, "frequency_hz": fem.sig(freqs[k]),
                               "max_von_mises_mpa": fem.sig(stress[k].value),
                               "max_displacement_mm": fem.sig(moved[k].value),
                               "stress_amplification": _ratio(stress[k].value, static[vib.STRESS]),
                               "displacement_amplification": _ratio(moved[k].value, static[vib.MOTION])}
        if stress[k].node is not None:
            where = fem._where(mesh, shapes.nodes[stress[k].node], faces_of, None)
            row["faces"] = where.get("faces") or []
        found.append((stress[k].value, row))
    found.sort(key=lambda item: -item[0])
    rows = sorted((row for _v, row in found[:MAX_RESONANCES]), key=lambda r: r["mode"])
    reaction = [vib.harmonic_reaction(f, ex) for f in freqs]
    curve = [{"frequency_hz": fem.sig(f, 5), "max_displacement_mm": fem.sig(moved[k].value),
              "max_von_mises_mpa": fem.sig(stress[k].value), "reaction_force_n": fem.sig(reaction[k])}
             for k, f in enumerate(freqs)]
    keep = [index_of(f) for _i, f in inside] + [index_of(f) for f in special] + [worst]
    return {"freqs": freqs, "samples": samples, "stress": stress, "moved": moved, "worst": worst,
            "static": static, "resonances": rows, "quiet": quiet, "curve": curve, "keep": keep,
            "special": [index_of(f) for f in special], "reaction": reaction, "late": bool(late)}


def analyze(ctx: FreeCADContext, a: Dict[str, Any]) -> ToolOutput:
    from .dynamics_tools import _target, _write

    started = time.monotonic()
    kind = a.get("analysis") or "harmonic"
    check_options(kind, a)
    obj = ctx.get(a["object"])
    shape = fem_tools.solid_of(obj)
    nfaces = len(shape.Faces)
    damping = float(a["damping"]) if a.get("damping") is not None else vib.DEFAULT_DAMPING
    loads: List[fem.Load] = []
    base = None
    pulse: Optional[str] = None
    duration: Optional[float] = None
    span: Optional[Tuple[float, float]] = None
    special: List[float] = []
    speed = height = 0.0
    if kind == "drop":
        if not a.get("impact_faces"):
            raise ToolError("a drop needs impact_faces: the faces that hit the floor and stop")
        supports = [fem.Support(fem_tools.face_numbers(a["impact_faces"], nfaces, "impact_faces"),
                                {1: 0.0, 2: 0.0, 3: 0.0})]
        if (a.get("height_mm") is None) == (a.get("velocity_m_s") is None):
            raise ToolError("a drop needs height_mm (the height it falls from) or velocity_m_s (the speed it hits "
                            "with), not both")
        if a.get("height_mm") is not None:
            height = float(a["height_mm"])
            speed = math.sqrt(2.0 * fem.GRAVITY_MM_S2 * height)  # mm/s
        else:
            speed = float(a["velocity_m_s"]) * 1000.0
        if not speed > 0:
            raise ToolError("the drop height or the impact speed must be positive")
    else:
        if not a.get("fixed_faces") and not a.get("supports"):
            raise ToolError("no supports: give fixed_faces (held completely) or supports (held in some directions)")
        supports = fem_tools.parse_supports({"fixed_faces": a.get("fixed_faces"), "supports": a.get("supports")},
                                            nfaces)
        loads = fem_tools.parse_loads(a.get("loads") or [], nfaces, [f for sup in supports for f in sup.faces])
        base = parse_base(a.get("base_acceleration"))
        if bool(loads) == (base is not None):
            raise ToolError("give what shakes the part: either loads (forces, pressures or torques on faces) or "
                            "base_acceleration (the supports are shaken), not both")
        if kind == "shock":
            pulse = a.get("shape") or "half_sine"
            if pulse == "step":
                if a.get("duration_ms") is not None:
                    raise ToolError("a step is applied suddenly and held: leave out duration_ms, or pick a pulse shape")
            elif a.get("duration_ms") is None:
                raise ToolError("a %s pulse needs duration_ms, how long it lasts" % pulse.replace("_", " "))
            else:
                duration = float(a["duration_ms"]) / 1000.0
        else:
            span, special = parse_range(a)
    support_faces = [f for sup in supports for f in sup.faces]
    clamp_faces = [f for sup in supports if sup.kind == "fixed" for f in sup.faces]
    material, mat_info = fem_tools.elastic_material(ctx, obj, a)
    if not material.density_kg_m3:
        raise ToolError("a vibration analysis needs a density: assign a material with set_material or pass material")
    fineness = fem.FINENESS[a.get("mesh") or fem.DEFAULT_FINENESS]
    csv_path = _target(ctx, a.get("csv"), ".csv", "the table", bool(a.get("overwrite")))
    runs = _Runs(ctx, shape, fineness, started)
    bb = shape.BoundBox
    min_dim = min(bb.XLength, bb.YLength, bb.ZLength)
    warnings: List[str] = []
    notes: List[str] = []
    try:
        mesh, size, diagonal = runs.mesh(support_faces + [f for ld in loads for f in ld.faces])
        fixed_nodes = fem.support_nodes(mesh, supports)
        plain = len(supports) == 1 and supports[0].kind == "fixed"
        general = None if plain else supports
        unit, mass = fem.body_loads(mesh, material.density_kg_m3, (1.0, 1.0, 1.0))  # each node's share of the mass
        mass_t = mass[0]
        direction: Optional[Tuple[float, float, float]] = None
        if kind == "drop":
            if a.get("direction") is not None:
                direction = _unit(a["direction"], "direction")
            else:
                try:
                    direction = fem.symmetry_normal(mesh, support_faces)
                except ToolError:
                    raise ToolError("the impact faces point in every direction: give direction, the way the part "
                                    "travels when it hits")
            pull = [fem.GRAVITY_MM_S2 * c for c in direction]  # its own weight along the fall
            forces = {n: [w[k] * pull[k] for k in range(3)] for n, w in unit.items()}
            applied = [mass_t * c for c in pull]
        elif base is not None:
            direction = base[1]
            # in the frame that moves with the supports the part feels -mass x acceleration
            pull = [-base[0] * c for c in direction]
            forces = {n: [w[k] * pull[k] for k in range(3)] for n, w in unit.items()}
            applied = [mass_t * c for c in pull]
        else:
            forces, applied = fem.nodal_loads(mesh, loads)
        # the modes first (a part that is not held shows there, as a mode at 0 Hz): as many as cover the
        # frequencies that matter, within the time and memory limits
        nodes = len(mesh.used_nodes())
        most = max(1, min(vib.MAX_MODES, int(FIELD_VALUES // nodes)))
        asked = a.get("modes")
        count = min(most, int(asked) if asked else (DROP_MODES if kind == "drop" else vib.DEFAULT_MODES))
        interest: Optional[float] = None
        if kind == "harmonic":
            wanted = ([span[1]] if span else []) + special
            interest = max(wanted) if wanted else None
        elif pulse in vib.PULSE_BAND:
            interest = vib.PULSE_BAND[pulse] / duration  # type: ignore[operator]
        stopped = ""
        before: Optional[float] = None
        no_gain = False
        while True:
            modes, movable = runs.modes(mesh, material, fixed_nodes, general, count)
            reach = vib.participation(modes, unit)
            got = len(modes.frequencies)
            captured = None
            if direction is not None:
                along = sum((movable[k] if movable else mass_t) * direction[k] ** 2 for k in range(3))
                captured = sum(sum(r[k] * direction[k] for k in range(3)) ** 2 for r in reach) / along
            enough = vib.modes_cover(modes.frequencies[-1], interest) and (
                kind != "drop" or captured is None or captured >= vib.MASS_SHARE)
            if enough or asked or got < count or count >= most:
                break
            if kind == "drop" and before is not None and captured is not None and captured - before < MASS_GAIN:
                no_gain = True  # the mass that is left sits at the impact faces, beyond any number of modes
                break
            before = captured
            more = min(most, 2 * count)
            if not runs.time_for(more, count):
                stopped = "; more modes would not fit in the time limit of this mesh fineness"
                break
            count = more
        frd = runs.static(mesh, material, fixed_nodes, general, forces, applied)
        natural = modes.frequencies
        omegas = [2.0 * math.pi * f for f in natural]
        with_static = not (kind == "drop" and not height)
        static_disp = vib.nodal_field(modes.nodes, frd["DISP"], 3)
        static_stress = vib.nodal_field(modes.nodes, frd["STRESS"], 6)
        if with_static:
            shapes = vib.Shapes(modes.nodes, [static_disp] + modes.disp, [static_stress] + modes.stress)
        else:
            shapes = vib.Shapes(modes.nodes, modes.disp, modes.stress)
        ex = vib.Excitation(omegas, vib.modal_forces(modes, forces), damping, with_static, None, reach, applied)
        if kind == "drop":
            ex.velocities = [speed * sum(r[k] * direction[k] for k in range(3)) for r in reach]  # type: ignore
            if not with_static:
                ex.forces = [0.0] * got
    finally:
        runs.close()

    result: Dict[str, Any] = {"object": obj.Name}
    if obj.Label != obj.Name:
        result["label"] = obj.Label
    result["analysis"] = kind
    result["summary"] = ""  # first in the result; written below
    response_started = time.monotonic()
    deadline = response_started + RESPONSE_TIME_LIMIT
    table: List[Dict[str, Any]] = []
    columns: List[str] = []
    top = natural[-1]
    faces_of = fem.node_faces(mesh)
    if kind == "harmonic":
        if span is None:
            span = vib.default_range(natural)
            if special:
                span = (min(span[0], 0.8 * special[0]), max(span[1], vib.SWEEP_ABOVE * special[-1]))
        elif special:
            span = (min(span[0], special[0]), max(span[1], special[-1]))
        if not vib.modes_cover(top, span[1]):
            warnings.append(vib.coverage_warning(top, span[1], got, "the highest frequency of the sweep") + stopped)
        sweep = harmonic_response(shapes, ex, natural, span, special, mesh, faces_of, deadline)
        k = sweep["worst"]
        sample, speak, dpeak = sweep["samples"][k], sweep["stress"][k], sweep["moved"][k]
        sol, summary = _moment(mesh, shapes, sample.frozen(speak.angle), material, clamp_faces, size, diagonal,
                               min_dim, True)
        peak_stress = max(sol.von_mises.values())
        summary["displacement"] = _moved(mesh, shapes, dpeak, sample, faces_of)
        static = sweep["static"]
        near = min(range(got), key=lambda i: abs(natural[i] - sample.at))
        on_mode = abs(natural[near] / sample.at - 1.0) < 2.0 * max(damping, 0.01)
        result["summary"] = (
            "%s, %s from %g to %g Hz with %g %% damping: worst at %g Hz%s, von Mises stress amplitude %s, "
            "displacement amplitude %g mm%s%s."
            % (obj.Label, "shaken at %g g along %s" % (fem.sig(base[0] / fem.GRAVITY_MM_S2), _dir_text(base[1]))
               if base is not None else "its loads vibrating", fem.sig(span[0]), fem.sig(span[1]),
               fem.sig(damping * 100.0), fem.sig(sample.at), " (mode %d)" % (near + 1) if on_mode else "",
               _stress_text(summary["stress"]), summary["displacement"]["max_displacement_mm"],
               ", %g times the stress of the same %s applied slowly"
               % (_ratio(peak_stress, static[vib.STRESS]), "acceleration" if base is not None else "load")
               if static[vib.STRESS] > 0 else "", _safety_text(summary["safety"])))
        result["frequency_hz"] = fem.sig(sample.at)
        if on_mode:
            result["mode"] = near + 1
        result.update(summary)
        result["static"] = {"max_von_mises_mpa": fem.sig(static[vib.STRESS]),
                            "max_displacement_mm": fem.sig(static[vib.MOTION])}
        result["amplification"] = {"stress": _ratio(peak_stress, static[vib.STRESS]),
                                   "displacement": _ratio(dpeak.value, static[vib.MOTION])}
        result["reaction_force_n"] = fem.sig(sweep["reaction"][k])
        result["resonances"] = sweep["resonances"]
        if sweep["quiet"]:
            result["modes_not_excited"] = sweep["quiet"]
        rows = []
        for j in sweep["special"]:
            row = dict(fem.resonance(natural, sweep["freqs"][j]))
            row.update({"max_von_mises_mpa": fem.sig(sweep["stress"][j].value),
                        "max_displacement_mm": fem.sig(sweep["moved"][j].value),
                        "reaction_force_n": fem.sig(sweep["reaction"][j])})
            if material.yield_strength_mpa and sweep["stress"][j].value > 0:
                row["safety_factor"] = fem.sig(material.yield_strength_mpa / sweep["stress"][j].value, 3)
            rows.append(row)
        if rows:
            result["at_frequencies"] = rows
        result["frequency_range_hz"] = [fem.sig(span[0]), fem.sig(span[1])]
        table = sweep["curve"]
        columns = ["frequency_hz", "max_displacement_mm", "max_von_mises_mpa", "reaction_force_n"]
        result["response"] = vib.thin(table, sweep["keep"], SERIES_ROWS)
        _search_warning([speak, dpeak], warnings)
        if sweep["late"]:
            warnings.append("The response took longer than %d s to work out: some peaks are the largest of the "
                            "points followed over the sweep, not of the whole part." % int(RESPONSE_TIME_LIMIT))
        notes.append("the stress is an amplitude: the part swings between plus and minus it on every cycle, a "
                     "fully reversed fatigue load (stress ratio -1). Check its life with fatigue_check "
                     "(stress_alt_mpa = this amplitude, stress_mean_mpa = the stress of the steady loads), or "
                     "with analyze_stress and fatigue for a static load of the same size; the steady loads "
                     "(weight, preload) are not part of this result")
        view_title = "Von Mises stress amplitude at %s Hz" % fem_tools.fem_label(sample.at)
        plot_title = "AT %s HZ" % fem_tools.fem_label(sample.at)
    else:
        if kind == "drop":
            tr = vib.transient(ex, "step" if with_static else None, None, shapes)
        else:
            tr = vib.transient(ex, pulse, duration, shapes, with_reaction=base is not None)
            if interest is not None and not vib.modes_cover(top, interest):
                warnings.append(vib.coverage_warning(top, interest, got, "the pulse's frequency content") + stopped)
        speak = shapes.peak_over(vib.STRESS, tr.samples, deadline=deadline)
        dpeak = shapes.peak_over(vib.MOTION, tr.samples, deadline=time.monotonic() + RESPONSE_TIME_LIMIT)
        if speak.node is None or speak.sample is None or dpeak.sample is None:
            raise ToolError("the excitation does not stress the part: check the loads, their direction and the "
                            "supports")
        sample = tr.samples[speak.sample]
        sol, summary = _moment(mesh, shapes, sample.a, material, clamp_faces, size, diagonal, min_dim, False)
        peak_stress = max(sol.von_mises.values())
        summary["displacement"] = _moved(mesh, shapes, dpeak, tr.samples[dpeak.sample], faces_of)
        summary["displacement"]["time_ms"] = _ms(tr.samples[dpeak.sample].at)
        static = {vib.STRESS: max(fem.von_mises(s) for s in frd["STRESS"].values()),
                  vib.MOTION: max(fem.norm(u[:3]) for u in frd["DISP"].values())}
        result["peak_time_ms"] = _ms(sample.at)
        result.update(summary)
        if kind == "drop":
            height_text = "dropped from %g mm (%g m/s)" % (fem.sig(height), fem.sig(speed / 1000.0)) if height \
                else "hitting at %g m/s" % fem.sig(speed / 1000.0)
            g_load = _ratio(peak_stress, static[vib.STRESS])
            # the stress of the wave a face sends into the part when it stops dead: density x wave speed x speed
            wave = speed * math.sqrt(material.youngs_modulus_mpa * material.density_kg_m3 * fem.KG_M3_TO_T_MM3)
            missing = captured is not None and captured < vib.MASS_SHARE
            sf = summary["safety"]
            by_wave = bool(missing and wave > peak_stress and sf.get("yield_strength_mpa"))
            if by_wave:
                # the modes do not hold the mass at the impact faces: the wave there is the higher stress
                sf["safety_factor"] = fem.sig(sf["yield_strength_mpa"] / wave, 3)
                sf.pop("safety_factor_away_from_supports", None)
                sf["governed_by"] = "the stress wave at the impact faces (wave_stress_mpa), not the peak of the modes"
            result["summary"] = (
                "%s, %s on %s along %s: peak von Mises stress %s %g ms after the impact, peak displacement %g mm%s%s%s."
                % (obj.Label, height_text, ", ".join("Face%d" % f for f in support_faces), _dir_text(direction),
                   _stress_text(summary["stress"]), result["peak_time_ms"],
                   summary["displacement"]["max_displacement_mm"],
                   ", like a steady %g g" % g_load if g_load else "",
                   "; the stress wave at the impact faces is higher, about %g MPa" % fem.sig(wave, 3) if by_wave else "",
                   _safety_text(sf)))
            result["impact_velocity_m_s"] = fem.sig(speed / 1000.0)
            result["drop_height_mm"] = fem.sig(height if height else speed * speed / (2.0 * fem.GRAVITY_MM_S2))
            result["wave_stress_mpa"] = fem.sig(wave)
            result["direction"] = [fem.sig(c, 3) for c in direction]  # type: ignore[union-attr]
            result["static_1g"] = {"max_von_mises_mpa": fem.sig(static[vib.STRESS]),
                                   "max_displacement_mm": fem.sig(static[vib.MOTION])}
            result["equivalent_static_g"] = g_load
            if captured is not None:
                result["mass_captured_percent"] = round(min(100.0, 100.0 * captured), 1)
                if missing:
                    warnings.append("The %d computed modes carry only %.0f %% of the mass along the drop (%.0f %% "
                                    "wanted). The rest is material close to the impact faces, which stops with "
                                    "them faster than these modes can follow: its stress is not in the peak "
                                    "found (it is about the wave stress, %g MPa, at the impact faces%s), and the "
                                    "peak elsewhere may be too low%s%s."
                                    % (got, 100.0 * captured, 100.0 * vib.MASS_SHARE, fem.sig(wave, 3),
                                       ", which sets the safety factor here" if by_wave else "",
                                       ". More modes (up to %d) get closer" % most
                                       if got < most and not no_gain else "", stopped))
            notes += [
                "the impact faces stop dead on a rigid surface and stay there (no bounce, no sliding, no give in "
                "the floor, no local crushing): an upper estimate. A softer floor, a corner that dents or a part "
                "that lands at an angle gives lower stresses",
                "wave_stress_mpa is the stress a flat face takes at the instant it stops dead (density x speed "
                "of sound x impact speed), whatever the part's shape; the result adds how the part's shape "
                "reflects and concentrates that wave. A sum of modes overshoots the wave's sharp front by up to "
                "18 % (27 % with one mode)",
                "the force of the impact on the floor is not reported: its mode sum does not settle"]
            if height:
                notes.append("the part's weight acts during the impact, along the fall")
        else:
            ratio = _ratio(peak_stress, static[vib.STRESS])
            result["summary"] = (
                "%s, %s: peak von Mises stress %s at %g ms, peak displacement %g mm%s%s."
                % (obj.Label, _excitation_text(kind, loads, base, pulse, duration), _stress_text(summary["stress"]),
                   result["peak_time_ms"], summary["displacement"]["max_displacement_mm"],
                   ", %g times the stress of the same %s applied slowly"
                   % (ratio, "acceleration" if base is not None else "load") if ratio else "",
                   _safety_text(summary["safety"])))
            result["static"] = {"max_von_mises_mpa": fem.sig(static[vib.STRESS]),
                                "max_displacement_mm": fem.sig(static[vib.MOTION])}
            result["amplification"] = {"stress": ratio, "displacement": _ratio(dpeak.value, static[vib.MOTION])}
            if base is not None and tr.reaction:
                j = max(range(len(tr.reaction)), key=tr.reaction.__getitem__)
                result["peak_reaction_force_n"] = fem.sig(tr.reaction[j])
                result["peak_reaction_time_ms"] = _ms(tr.samples[j].at)
            else:
                notes.append("the force on the supports is reported for a base acceleration only: for a load "
                             "pulse its mode sum settles too slowly")
            if pulse not in vib.PULSE_BAND:
                notes.append("a load that jumps (a %s) shakes every mode, also those that were not computed: "
                             "the stress right where the load acts gets closer with more modes"
                             % ("step" if pulse == "step" else "%s pulse" % pulse.replace("_", " ")))  # type: ignore
        stress_history = shapes.history(vib.STRESS, speak.node, tr.samples)
        moved_history = shapes.history(vib.MOTION, dpeak.node, tr.samples)  # type: ignore[arg-type]
        factor = "acceleration_g" if base is not None else "load_factor"
        scale = base[0] / fem.GRAVITY_MM_S2 if base is not None else 1.0
        columns = ["time_ms"] + ([factor] if kind == "shock" else []) + ["von_mises_mpa", "displacement_mm"] + (
            ["reaction_force_n"] if tr.reaction else [])
        for j, s in enumerate(tr.samples):
            row = {"time_ms": fem.sig(s.at * 1000.0, 5), factor: fem.sig(s.load * scale),
                   "von_mises_mpa": fem.sig(stress_history[j]), "displacement_mm": fem.sig(moved_history[j])}
            if tr.reaction:
                row["reaction_force_n"] = fem.sig(tr.reaction[j])
            table.append({c: row[c] for c in columns})
        result["history"] = vib.thin(table, [speak.sample, dpeak.sample], SERIES_ROWS)
        result["history_of"] = "the stress at the point where it peaks and the displacement of the point that " \
                               "moves most"
        result["simulated_ms"] = _ms(tr.times[-1])
        result["time_step_ms"] = _ms(tr.step)
        fastest = 2.0 * math.pi / max(omegas)
        if tr.step > fastest / 4.0:
            notes.append("the event is long against the part's fastest computed modes: they are followed "
                         "without delay between the instants looked at (every %g ms)" % _ms(tr.step))
        _search_warning([speak, dpeak], warnings)
        view_title = "Von Mises stress at %s ms" % fem_tools.fem_label(sample.at * 1000.0)
        plot_title = "AT %s MS" % fem_tools.fem_label(sample.at * 1000.0)
    _large(summary["displacement"]["max_displacement_mm"], diagonal, min_dim, warnings)
    response_time = time.monotonic() - response_started

    if kind == "drop":
        result["excitation"] = "%s on %s" % (height_text, ", ".join("Face%d" % f for f in support_faces))
    else:
        result["excitation"] = _excitation_text(kind, loads, base, pulse, duration)
    result["damping"] = fem.sig(damping)
    if a.get("damping") is None:
        notes.append(ASSUMED_DAMPING % (vib.DEFAULT_DAMPING * 100.0, DAMPING_MATTERS[kind]))
    result["natural_frequencies_hz"] = [fem.sig(f) for f in natural]
    result["modes_used"] = got
    if base is not None:
        notes.append("displacements are relative to the supports, which move with the base acceleration")
        if captured is not None:
            result["mass_captured_percent"] = round(min(100.0, 100.0 * captured), 1)
    result["material"] = mat_info
    result["supports"] = [sup.describe() for sup in supports] if kind != "drop" else [
        "%s (stopped dead)" % ", ".join("Face%d" % f for f in support_faces)]
    all_warnings = (result.pop("warnings", None) or []) + warnings
    if all_warnings:
        result["warnings"] = all_warnings
    if notes:
        result["notes"] = notes
    result["mesh"] = {"fineness": fineness.name, "element_size_mm": fem.sig(size, 3), "nodes": nodes,
                      "elements": len(mesh.tets), "element_type": "10-node tetrahedra (C3D10)"}
    result["time_s"] = {"mesh": round(runs.mesh_time, 2), "solve": round(runs.solve_time, 2),
                        "response": round(response_time, 2)}
    if csv_path:
        _write(csv_path, vib.csv_text(columns, table).encode("utf-8"))
        result["csv"] = csv_path

    plot = a.get("plot") or "stress"
    view = a.get("view") or "iso"
    values = dict(sol.von_mises) if plot != "displacement" else {n: fem.norm(u[:3])
                                                                 for n, u in sol.displacement.items()}
    images = []
    if plot != "none":
        t0 = time.monotonic()
        shown = max((fem.norm(u[:3]) for u in sol.displacement.values()), default=0.0)
        bent = 0.08 * diagonal / shown if shown > 0 else 0.0
        hi = max(values.values()) if values else 0.0
        lines = ["%s: %s" % ("IMPACT" if kind == "drop" else "HELD",
                             " ".join("FACE%d" % f for f in support_faces)[:70]), "SHAPE EXAGGERATED"]
        sf = summary["safety"].get("safety_factor")
        if sf is not None and plot != "displacement" and material.yield_strength_mpa:
            lines.append("YIELD %s MPa  SAFETY FACTOR %s" % (fem_tools.fem_label(material.yield_strength_mpa),
                                                              fem_tools.fem_label(sf)))
        data, note = fem_tools._render(
            mesh, values, view, ("DISPLACEMENT " if plot == "displacement" else "VON MISES STRESS ") + plot_title,
            "mm" if plot == "displacement" else "MPa",
            "MAX %s %s" % (fem_tools.fem_label(hi), "mm" if plot == "displacement" else "MPa"), lines,
            sol.displacement, bent)
        result["time_s"]["plot"] = round(time.monotonic() - t0, 2)
        if data:
            from ..llm.types import ImageBlock

            images.append(ImageBlock(data, "image/png"))
            result["plot"] = "%s at the worst %s, %s view, in the attached image" % (
                "displacement" if plot == "displacement" else "von Mises stress",
                "frequency" if kind == "harmonic" else "moment", view)
        elif note:
            result["plot"] = note
    if ctx.state.get("browser_view") and values:
        if plot == "displacement":
            fem_tools.keep_for_view(ctx, obj, mesh, values, view_title.replace("Von Mises stress", "Displacement"),
                                    "mm", "max %s mm" % fem_tools.fem_label(max(values.values())))
        else:
            fem_tools.keep_for_view(ctx, obj, mesh, values, view_title, "MPa",
                                    "max %s MPa" % fem_tools.fem_label(max(values.values())))
    result["time_s"]["total"] = round(time.monotonic() - started, 2)
    store_result(obj, shape, result)
    return ToolOutput(result, images)


def store_result(obj: Any, shape: Any, result: Dict[str, Any]) -> None:
    """Keep the summary on the object (a hidden property, saved in the file) for stress_results."""
    prop = fem_tools.PROP_VIBRATION
    stored = dict(result)
    for key in ("time_s", "plot", "csv"):
        stored.pop(key, None)
    stored["analysed_at"] = datetime.datetime.now().replace(microsecond=0).isoformat()
    stored["fingerprint"] = fem_tools.fingerprint(shape)
    if prop not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", prop, mat.PROP_GROUP, "Last vibration analysis (JSON, set by OpenFillet)")
        try:
            obj.setPropertyStatus(prop, ["Hidden"])
        except Exception:  # pragma: no cover - older FreeCAD
            pass
    setattr(obj, prop, json.dumps(stored, sort_keys=True))


def register(reg: ToolRegistry) -> None:
    load_item = {
        "type": "object",
        "properties": {
            "faces": array({"type": "string"}, "Faces the load acts on, e.g. ['Face6']."),
            "force": num("Total force in N (the sine's amplitude, or the pulse's peak), spread over the faces."),
            "direction": vec3("Direction of the force, e.g. [0, 0, -1]. Omit to push into the faces"),
            "pressure": num("Or: pressure in MPa pushing into the faces."),
            "torque": num("Or: a torque in N*m about 'axis'."),
            "axis": vec3("Torque: its axis direction"),
            "point": vec3("Torque: a point on its axis. With force and direction: the force acts here, through a "
                          "rigid bracket on the faces"),
            "moment": vec3("Or: a moment vector in N*m"),
            "bearing": boolean("With force and direction: spread like a pin bearing on a hole."),
        },
        "required": ["faces"],
    }
    support_item = object_schema({
        "faces": array({"type": "string"}, "Faces the support holds."),
        "fix": array(enum("Direction held.", ["x", "y", "z"]), "Directions held; the others are free to slide."),
    }, required=["faces", "fix"])
    base_item = dict(object_schema({
        "g": num("Size in g (9.81 m/s^2): the sine's amplitude, or the pulse's peak.", minimum=0),
        "m_s2": num("Or the size in m/s^2.", minimum=0),
        "direction": vec3("Direction the supports are shaken in, e.g. [0, 0, 1]"),
    }, required=["direction"]), description="The supports are shaken with this acceleration (a shaker table, a "
                                            "vehicle, a machine frame) instead of loads on faces.")

    @reg.tool(
        "analyze_vibration",
        """
        How much does one solid move, and how high does its stress get, when it is shaken, hit or
        dropped? (analyze_stress analysis='modal' only finds the natural frequencies.) Uses the same
        mesher and solver as analyze_stress and mixes the response from the part's modes with damping.
        analysis='harmonic': a frequency sweep. Either loads on faces vibrate as sines of the given
        size, or the supports are shaken (base_acceleration: g and a direction). Returns the worst
        frequency with the stress and displacement amplitudes there, where they are, the safety
        factor against yield, each resonance peak with its amplification over the same load applied
        slowly, the force on the supports, the response curve, and the same at frequencies_hz (a
        motor's speed: Hz = rpm / 60). The stress is a fully reversed fatigue load: check the life
        with fatigue_check.
        analysis='shock': a pulse (shape half_sine, rectangular or sawtooth with duration_ms; or
        step, applied suddenly and held) as base_acceleration (peak in g) or as loads. Returns the
        peak stress with its time and place, the peak displacement, the safety factor, the
        amplification over the same load applied slowly and a time history.
        analysis='drop': the part falls from height_mm (or hits at velocity_m_s) and its impact_faces
        stop dead on a rigid floor: an upper estimate of the stress, with the equivalent static g.
        Hold the part as it is mounted (fixed_faces, supports). damping is a share of critical
        damping: 0.02 by default, 0.01-0.02 for welded or bolted metal, 0.02-0.05 for plastics; at
        resonance the response is in inverse proportion to it, so say which value was assumed. A
        colour plot shows the stress at the worst frequency or moment; csv writes the whole curve.
        Linear and elastic, one solid, the same damping for every mode; displacements under a base
        acceleration are relative to the supports. A design check, not a certification.
        """,
        {
            "object": string("Object name or label of the solid."),
            "analysis": enum("harmonic (frequency sweep, default), shock (a pulse or a sudden load) or drop.",
                             ANALYSES, default="harmonic"),
            "fixed_faces": array({"type": "string"}, "Faces held fixed, e.g. ['Face1']: bolted, clamped or welded."),
            "supports": array(support_item, "Faces held in some directions only."),
            "loads": array(load_item, "Harmonic and shock: loads on faces, as in analyze_stress (force in N, "
                                      "pressure in MPa, torque or moment in N*m)."),
            "base_acceleration": base_item,
            "frequency_range_hz": array({"type": "number"}, "Harmonic: sweep [from, to] in Hz. Default: from below "
                                        "the first natural frequency to above the last one the modes cover.",
                                        minItems=2, maxItems=2),
            "frequencies_hz": array({"type": "number"}, "Harmonic: frequencies to report on their own (a motor's "
                                                        "speed, mains hum)."),
            "shape": enum("Shock: the pulse (default half_sine), or step for a load applied suddenly and held.",
                          list(vib.SHAPES)),
            "duration_ms": num("Shock: how long the pulse lasts, in ms (e.g. 11 for a 11 ms half sine).",
                               minimum=0.0001),
            "impact_faces": array({"type": "string"}, "Drop: the faces that hit the floor."),
            "height_mm": num("Drop: the height the part falls from.", minimum=0.0001),
            "velocity_m_s": num("Drop: or the speed it hits with (no weight during the impact).", minimum=0.0001),
            "direction": vec3("Drop: the way the part travels when it hits (default: square onto the impact faces)"),
            "damping": num("Share of critical damping of every mode (default %g)." % vib.DEFAULT_DAMPING,
                           minimum=0.001, maximum=0.5),
            "modes": integer("Modes mixed into the response. Default: enough to reach %g times the highest "
                             "frequency of the sweep or pulse (from %d up)." % (vib.MODE_MARGIN, vib.DEFAULT_MODES),
                             minimum=1, maximum=vib.MAX_MODES),
            "material": string("Optional material for this analysis instead of the assigned one."),
            "youngs_modulus_gpa": num("Optional Young's modulus in GPa.", minimum=0.0001),
            "poisson_ratio": num("Optional Poisson's ratio.", minimum=-0.99, maximum=0.499),
            "yield_strength_mpa": num("Optional yield strength in MPa, for the safety factor.", minimum=0.001),
            "mesh": enum("Mesh fineness: coarse, medium (default) or fine.", list(fem.FINENESS),
                         default=fem.DEFAULT_FINENESS),
            "plot": enum("Picture of the worst frequency or moment: von Mises stress (default), displacement, or "
                         "none.", ["stress", "displacement", "none"], default="stress"),
            "view": enum("Camera direction of the plot.", fem_tools.VIEWS, default="iso"),
            "csv": string("Write the whole response curve or time history to this .csv file."),
            "overwrite": boolean("Replace an existing csv file.", default=False),
        },
        required=["object"],
        mutates=True,
        category="inspect",
    )
    def analyze_vibration(ctx: FreeCADContext, a: Dict[str, Any]):
        return analyze(ctx, a)
