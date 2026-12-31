"""Bonded parts that ring, buckle or are shaken: the modal, buckling and harmonic analyses of
analyze_assembly_stress.

The parts are meshed and joined exactly as for the static analysis (:mod:`openfillet.tools.fem_assembly_tools`);
CalculiX then solves a frequency or a buckling step on the joined model. The results are worked out with the
code that ``analyze_stress`` (modal, buckling) and ``analyze_vibration`` (harmonic) use for one solid, on the
combined mesh; here they are given back in terms of the parts and their own faces. All three are linear, so
the parts are bonded: a contact, which opens and closes, has no place in them. See docs/fem-assembly.md.
"""

from __future__ import annotations

import math
import os
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import fem
from . import fem_assembly as fa
from . import fem_assembly_tools as tools
from . import fem_tools
from . import vibration as vib
from . import vibration_tools as vt
from .registry import ToolError

REAL_JOINTS = tools.IDEAL_BONDS + ", so the real assembly is softer: "


def own_faces(asm: fa.Assembly, names: Sequence[str]) -> Tuple[str, List[str]]:
    """(the part, its own face names) of face names of the combined mesh, which all belong to one part."""
    part = None
    out = []
    for name in names:
        part, face = asm.part_of_face(int(name[4:]))
        out.append("Face%d" % face)
    return (part.name if part is not None else ""), out


def named_faces(asm: fa.Assembly, block: Dict[str, Any], key: str = "faces") -> None:
    """Turn a block's combined face names into the part (``object``) and its own faces."""
    if block.get(key):
        block["object"], block[key] = own_faces(asm, block[key])


def name_of(job: tools.Job) -> str:
    labels = [item.label for item in job.items]
    return " + ".join(labels) if len(labels) <= 4 else "%s + %d more" % (" + ".join(labels[:3]), len(labels) - 3)


def size_of(asm: fa.Assembly) -> Tuple[float, float]:
    """(the largest element size, the whole assembly's diagonal)."""
    low, high = fa.bounding_box(asm.mesh)
    return max(p.size for p in asm.parts), math.sqrt(sum((high[k] - low[k]) ** 2 for k in range(3)))


def no_picture(a: Dict[str, Any]) -> bool:
    return a.get("plot") == "none"


def _mode_picture(job: tools.Job, a: Dict[str, Any], result: Dict[str, Any], model: tools.Model,
                  shape: Dict[int, List[float]], mode: int, value: float, kind: str) -> List[Any]:
    images: List[Any] = []
    if no_picture(a) or not shape:
        return images
    t0 = time.monotonic()
    view = a.get("view") or "iso"
    data, note = fem_tools._plot_mode(model.asm.mesh, shape, mode, value, view, size_of(model.asm)[1], [], kind,
                                      caption=("PARTS: %s" % name_of(job).upper())[:70])
    tools.add_picture(result, images, t0, data, note, "%smode %d shape, %s view" % (
        "buckling " if kind == "buckling" else "", mode, view))
    return images


def _held_model(job: tools.Job) -> tools.Model:
    """The joined model, whose parts must be held against every rigid motion."""
    model = job.mesh()
    fa.check_rigidly_held(model.asm, job.active, model.held)
    return model


def modal(job: tools.Job, a: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Any]]:
    """The natural frequencies of the bonded parts and how they move in each."""
    model = _held_model(job)
    asm = model.asm
    count = int(a.get("modes") or fem.DEFAULT_MODES)
    took = job.solve(fa.ccx_deck(asm, job.active, model.boundary, {}, modes=count))
    freqs, masses = fem.read_eigen(job.read("job.dat"))
    shapes = [{n: u for n, u in shape.items() if n in asm.mesh.nodes}
              for shape in fem.mode_shapes(fem.read_frd_blocks(job.read("job.frd")))]
    total = sum(fem.total_mass_t(p.mesh, p.material.density_kg_m3 or 0.0) for p in asm.parts)
    size, diagonal = size_of(asm)
    summary = fem.modal_summary(asm.mesh, freqs, shapes, masses, total, size, diagonal, a.get("excitation_hz"))
    for mode in summary["modes"]:
        named_faces(asm, mode, "moves_most_at")
    line = dict(summary, modes=[dict(m, moves_most_at=["%s.%s" % (m.get("object"), f) for f in m["moves_most_at"]])
                                for m in summary["modes"]])
    result: Dict[str, Any] = {"analysis": tools.MODAL, "summary": fem_tools._modal_line(name_of(job), line)}
    warnings, notes = summary.pop("warnings", []), summary.pop("notes", [])
    result.update(summary)
    result["parts"] = tools.material_rows(job)
    result["connections"] = [fa.connection_info(asm, c) for c in job.active]
    tools.add_setup(job, result, model, loads=False)
    if job.loads or job.gravity is not None:
        notes.append("loads and gravity do not change the natural frequencies of a linear analysis; ignored")
    if job.active:
        notes.append(REAL_JOINTS + "its frequencies are lower")
    tools.finish(job, result, model, took, warnings, notes)
    shown = int((summary.get("excitation") or {}).get("nearest_mode") or 1)
    return result, _mode_picture(job, a, result, model, shapes[shown - 1], shown,
                                 summary["frequencies_hz"][shown - 1], "modal")


def buckling(job: tools.Job, a: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Any]]:
    """How many times the loads the bonded parts carry before they buckle."""
    model = _held_model(job)
    asm = model.asm
    count = int(a.get("modes") or fem.DEFAULT_BUCKLING_MODES)
    took = job.solve(fa.ccx_deck(asm, job.active, model.boundary, model.forces, buckling=count))
    factors = fem.read_buckling(job.read("job.dat"))
    shapes = fem.mode_shapes(fem.read_frd_blocks(job.read("job.frd")))
    summary = fem.buckling_summary(factors)
    result: Dict[str, Any] = {"analysis": tools.BUCKLING,
                              "summary": fem_tools._buckling_line(name_of(job), summary)}
    warnings = summary.pop("warnings", [])
    result.update(summary)
    positive = [i for i, f in enumerate(factors) if f > 0]
    shown = min(positive, key=lambda i: factors[i]) if positive else 0
    shape = {n: u for n, u in shapes[shown].items() if n in asm.mesh.nodes} if len(shapes) > shown else {}
    if shape:  # where it gives way
        mag = {n: fem.norm(u[:3]) for n, u in shape.items()}
        peak = max(mag, key=lambda n: mag[n])
        where = fem._where(asm.mesh, peak, fem.node_faces(asm.mesh), None)
        part = next(p for p in asm.parts if peak in p.mesh.nodes)
        result["moves_most"] = {"object": part.name, "location_mm": where["location_mm"]}
        if where.get("faces"):
            result["moves_most"]["faces"] = own_faces(asm, where["faces"])[1]
    result["parts"] = tools.material_rows(job)
    result["connections"] = [fa.connection_info(asm, c) for c in job.active]
    tools.add_setup(job, result, model)
    notes = [REAL_JOINTS + "it buckles earlier"] if job.active else []
    tools.finish(job, result, model, took, warnings, notes)
    return result, _mode_picture(job, a, result, model, shape, shown + 1, factors[shown], "buckling")


# ----------------------------------------------------------------------
# shaken
# ----------------------------------------------------------------------

def check_harmonic(a: Dict[str, Any]) -> None:
    """The errors of a harmonic setup, before a program runs."""
    vt.parse_base(a.get("base_acceleration"))
    vt.parse_range(a)


def _modes(job: tools.Job, model: tools.Model, count: int) -> Tuple[vib.Modes, Optional[List[float]], float]:
    """The lowest ``count`` modes with their stresses, the mass that can move along x, y, z and the seconds."""
    took = job.solve(fa.ccx_deck(model.asm, job.active, model.boundary, {}, modes=count, mode_stress=True))
    path = os.path.join(job.workdir, "job.frd")
    if not os.path.isfile(path):
        raise ToolError("CalculiX wrote no natural frequencies")
    with open(path, encoding="ascii", errors="replace") as fh:
        modes = vib.read_modes(fh)
    if modes.frequencies[0] < fem.RIGID_HZ:
        raise ToolError("the first mode is at about 0 Hz: the parts can move without bending, so the supports do not "
                        "hold them. Fix more faces, or hold them in more directions")
    return modes, vib.read_total_effective_mass(job.read("job.dat")), took


def harmonic(job: tools.Job, a: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Any]]:
    """The bonded parts under loads (or supports) that swing as sines: the worst frequency of a sweep, with
    each part's stress there."""
    base = vt.parse_base(a.get("base_acceleration"))
    span, special = vt.parse_range(a)
    damping = float(a["damping"]) if a.get("damping") is not None else vib.DEFAULT_DAMPING
    job.soft = []  # every part is held (see _held_model): no soft springs
    model = _held_model(job)
    asm = model.asm
    mesh = asm.mesh
    unit: Dict[int, List[float]] = {}  # each node's share of the mass
    mass = [0.0, 0.0, 0.0]
    for part in asm.parts:
        unit, own = fem.body_loads(part.mesh, part.material.density_kg_m3 or 0.0, (1.0, 1.0, 1.0), unit)
        mass = [mass[k] + own[k] for k in range(3)]
    if base is not None:  # in the frame that moves with the supports the parts feel -mass x acceleration
        pull = [-base[0] * c for c in base[1]]
        model.forces = {n: [w[k] * pull[k] for k in range(3)] for n, w in unit.items()}
        model.applied = [mass[k] * pull[k] for k in range(3)]

    # as many modes as cover the frequencies that matter, within the time and memory limits
    asked = a.get("modes")
    most = max(1, min(vib.MAX_MODES, int(vt.FIELD_VALUES // len(mesh.nodes))))
    count = min(most, int(asked or vib.DEFAULT_MODES))
    wanted = ([span[1]] if span else []) + special
    interest = max(wanted) if wanted else None
    solve_time = 0.0
    while True:
        modes, movable, took = _modes(job, model, count)
        solve_time += took
        got = len(modes.frequencies)
        more = min(most, 2 * count)
        if asked or vib.modes_cover(modes.frequencies[-1], interest) or got < count or count >= most \
                or time.monotonic() + 1.5 * took * more / count > job.deadline:
            break
        count = more
    run = job.static(model)
    solve_time += run.solve_time

    natural = modes.frequencies
    shapes = vib.Shapes(modes.nodes, [vib.nodal_field(modes.nodes, run.frd["DISP"], 3)] + modes.disp,
                        [vib.nodal_field(modes.nodes, run.frd["STRESS"], 6)] + modes.stress)
    reach = vib.participation(modes, unit)
    ex = vib.Excitation([2.0 * math.pi * f for f in natural], vib.modal_forces(modes, model.forces), damping, True,
                        None, reach, model.applied)
    warnings: List[str] = []
    if span is None:
        span = vib.default_range(natural)
        if special:
            span = (min(span[0], 0.8 * special[0]), max(span[1], vib.SWEEP_ABOVE * special[-1]))
    elif special:
        span = (min(span[0], special[0]), max(span[1], special[-1]))
    if not vib.modes_cover(natural[-1], span[1]):
        warnings.append(vib.coverage_warning(natural[-1], span[1], got, "the highest frequency of the sweep"))
    started = time.monotonic()
    faces_of = fem.node_faces(mesh)
    sweep = vt.harmonic_response(shapes, ex, natural, span, special, mesh, faces_of,
                                 started + vt.RESPONSE_TIME_LIMIT)
    k = sweep["worst"]
    sample, speak, dpeak = sweep["samples"][k], sweep["stress"][k], sweep["moved"][k]
    shares = sample.frozen(speak.angle)
    field = {"DISP": shapes.mixed(vib.MOTION, shares), "STRESS": shapes.mixed(vib.STRESS, shares)}
    summaries, rows, found, solutions = tools.part_rows(job, asm, field, reversing=True)  # type: ignore[arg-type]
    warnings = found + warnings
    top = fa.overall(asm.parts, summaries)
    moved = vt._moved(mesh, shapes, dpeak, sample, faces_of)
    if dpeak.node is not None:
        part = _part_of(asm, shapes.nodes[dpeak.node])
        if moved.get("faces"):
            moved["faces"] = own_faces(asm, moved["faces"])[1]
        top["displacement"] = dict({"object": part.name}, **moved)
    static = sweep["static"]
    near = min(range(got), key=lambda i: abs(natural[i] - sample.at))
    on_mode = abs(natural[near] / sample.at - 1.0) < 2.0 * max(damping, 0.01)
    what = "shaken at %g g along %s" % (fem.sig(base[0] / fem.GRAVITY_MM_S2), vt._dir_text(base[1])) \
        if base is not None else "with loads that swing"
    text = fa.summary_line(asm.parts, summaries, top, []).split(": ", 1)[1]  # without "2 parts"

    result: Dict[str, Any] = {"analysis": tools.HARMONIC}
    result["summary"] = "%s %s from %g to %g Hz with %g %% damping: worst at %g Hz%s. Amplitudes there: %s" % (
        name_of(job), what, fem.sig(span[0]), fem.sig(span[1]), fem.sig(100.0 * damping), fem.sig(sample.at),
        " (mode %d)" % (near + 1) if on_mode else "", text)
    result["frequency_hz"] = fem.sig(sample.at)
    if on_mode:
        result["mode"] = near + 1
    result.update(top)
    result["parts"] = rows
    result["static"] = {"max_von_mises_mpa": fem.sig(static[vib.STRESS]),
                        "max_displacement_mm": fem.sig(static[vib.MOTION])}
    result["amplification"] = {"stress": vt._ratio(speak.value, static[vib.STRESS]),
                               "displacement": vt._ratio(dpeak.value, static[vib.MOTION])}
    result["reaction_force_n"] = fem.sig(sweep["reaction"][k])
    for row in sweep["resonances"]:
        named_faces(asm, row)
    result["resonances"] = sweep["resonances"]
    if sweep["quiet"]:
        result["modes_not_excited"] = sweep["quiet"]
    at = []
    for j in sweep["special"]:
        row = dict(fem.resonance(natural, sweep["freqs"][j]))
        peak = sweep["stress"][j]
        row.update({"max_von_mises_mpa": fem.sig(peak.value), "max_displacement_mm": fem.sig(sweep["moved"][j].value),
                    "reaction_force_n": fem.sig(sweep["reaction"][j])})
        if peak.node is not None:
            row["object"] = _part_of(asm, shapes.nodes[peak.node]).name
        at.append(row)
    if at:
        result["at_frequencies"] = at
    result["frequency_range_hz"] = [fem.sig(span[0]), fem.sig(span[1])]
    result["response"] = vib.thin(sweep["curve"], sweep["keep"], vt.SERIES_ROWS)
    result["damping"] = fem.sig(damping)
    result["natural_frequencies_hz"] = [fem.sig(f) for f in natural]
    result["modes_used"] = got
    notes = ["stress and displacement are amplitudes: the parts swing between plus and minus them on every cycle, a "
             "fully reversed fatigue load. Check the life with fatigue_check (stress_alt_mpa = the amplitude); steady "
             "loads (weight, preload) are not part of this result"]
    if base is not None:
        notes.append("displacements are relative to the supports, which move with the base acceleration")
        along = sum((movable[i] if movable else mass[i]) * base[1][i] ** 2 for i in range(3))
        if along > 0:
            part_of_mass = sum(sum(r[i] * base[1][i] for i in range(3)) ** 2 for r in reach) / along
            result["mass_captured_percent"] = round(min(100.0, 100.0 * part_of_mass), 1)
    if a.get("damping") is None:
        notes.append(vt.ASSUMED_DAMPING % (vib.DEFAULT_DAMPING * 100.0, vt.DAMPING_MATTERS["harmonic"]))
    if job.active:
        notes.append(REAL_JOINTS + "it resonates at lower frequencies, and joints that rub add damping")
    vt._search_warning([speak, dpeak], warnings)
    if sweep["late"]:
        warnings.append("The response took longer than %d s to work out: some peaks are the largest of the points "
                        "followed over the sweep, not of all parts." % int(vt.RESPONSE_TIME_LIMIT))
    tools.moves_a_lot(asm, dpeak.value, warnings)
    result["connections"] = [fa.connection_info(asm, c) for c in job.active]
    tools.add_setup(job, result, model)
    if base is not None:
        result["loads"] = ["supports shaken: " + vt._excitation_text("harmonic", [], base, None, None)]
    tools.finish(job, result, model, solve_time, warnings, notes)
    result["time_s"]["response"] = round(time.monotonic() - started, 2)

    images: List[Any] = []
    if not no_picture(a):
        t0 = time.monotonic()
        kind = "displacement" if a.get("plot") == "displacement" else "stress"
        values: Dict[int, float] = {}
        for sol in solutions.values():
            values.update(fem_tools._plot_values(sol, kind)[0])
        view = a.get("view") or "iso"
        data, note = tools._plot(asm, values, kind, view, max(values.values()), top, job.active,
                                 " AT %s HZ" % fem_tools.fem_label(sample.at))
        tools.add_picture(result, images, t0, data, note, "%s amplitude at the worst frequency, %s view" % (kind, view))
    return result, images


def _part_of(asm: fa.Assembly, node: int) -> fa.PartMesh:
    return next(p for p in asm.parts if node in p.mesh.nodes)
