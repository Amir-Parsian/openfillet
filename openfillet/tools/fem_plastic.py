"""Plasticity for analyze_stress: what happens beyond yield.

A linear analysis lets the stress grow without limit; a ductile material yields instead, the stress
levels off at the yield strength and the load moves to the material around it. With ``plasticity`` the
static step is solved in increments with CalculiX's ``*PLASTIC`` (von Mises yielding with isotropic
hardening), and the result says how far the yielding goes: nowhere, at a notch only, or through a
section, and with ``unload`` what stays bent once the loads are taken away.

The hardening curve (:func:`curve`) is made from three data-sheet numbers: it runs straight from the
yield strength at zero plastic strain to the tensile strength at the elongation at break, and is flat
beyond. A straight line lies below a real curve (which rises quickly at first), so it yields a little
more than the real material. In a small-strain analysis the engineering values are used as they are;
with large deflections CalculiX works with true stress and logarithmic strain, and the end point
becomes ``tensile x (1 + A)`` at ``ln(1 + A)``, which makes a bar's largest load ``tensile x area`` in
both. Without a tensile strength or an elongation the curve is nearly flat: a nominal slope of E/10000
(EN 1993-1-5 Annex C.6) that only keeps the equations solvable. Better data replace that line
(:func:`hardening`): the points of a tensile test (:func:`given_curve`) or the slope after yield
(:func:`tangent_curve`).

CalculiX gives the equivalent plastic strain at the integration points (``.dat``, read by
:func:`read_element_strains`: the share of the volume that has yielded) and extrapolated to the nodes
(``.frd``: the peak and the plot). Extrapolation overshoots next to a steep gradient: nodal plastic
strains can come out slightly negative and nodal stresses above the yield surface. The first are
clipped at zero, the second brought back onto the hardening curve (:func:`clamp`), as the solver did at
its integration points.

Nothing here imports FreeCAD.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import fem
from .registry import ToolError

FALLBACK_SLOPE = 1e-4  # of Young's modulus: the nominal plateau slope of EN 1993-1-5 Annex C.6
YIELDED = 1e-7  # equivalent plastic strain above which an integration point counts as yielded
NO_YIELD_MARGIN = 0.95  # a linear peak below this share of the yield strength needs no plastic solution
LARGE_STRAIN_STEP = 0.05  # largest load increment with large deflections (larger ones lose accuracy)
TIME_FACTOR = 3.0  # a plastic solution may take this many times the linear solver's time limit
SPREAD_RATIO = 1.1  # deforming this many times the elastic amount: the yielding is no longer local
GROSS_RATIO = 2.0  # twice the elastic amount: yielded through (the twice-elastic-slope limit of ASME VIII-2)
LOCAL_SHARE = 0.1  # without that comparison: yielding in less than this share of the volume counts as local
MAX_POINTS = 100  # points of a given hardening curve (CalculiX takes 200)
UNJUDGED = ("the part is loaded by forces and moved faces together, so there is no single load to compare with an "
            "elastic part: how far the yielding has spread is judged by the yielded volume alone (below 10 %: local)")

NO_YIELD_STRENGTH = ("plasticity needs a yield strength, and this material has none (brittle or unknown): a brittle "
                     "material cracks instead of yielding, so leave plasticity out and use the safety factor against "
                     "fracture; for a ductile material pass yield_strength_mpa")


@dataclass
class Curve:
    """Flow stress (MPa) against equivalent plastic strain, piecewise linear and flat after the last point."""

    points: List[Tuple[float, float]]
    hardening: str
    break_strain: Optional[float] = None  # plastic strain at which the material tears
    elongation_percent: Optional[float] = None
    notes: List[str] = field(default_factory=list)

    def flow_stress(self, strain: float) -> float:
        pts = self.points
        if strain <= pts[0][1]:
            return pts[0][0]
        for (s0, e0), (s1, e1) in zip(pts, pts[1:]):
            if strain <= e1:
                return s0 + (s1 - s0) * (strain - e0) / (e1 - e0)
        return pts[-1][0]


def curve(yield_mpa: Optional[float], tensile_mpa: Optional[float], elongation_percent: Optional[float],
          youngs_mpa: float, large_strain: bool = False) -> Curve:
    """The hardening curve of a ductile material from its yield strength, tensile strength and elongation at
    break (see the module text). ``large_strain``: true stress and logarithmic strain."""
    if not yield_mpa or yield_mpa <= 0:
        raise ToolError(NO_YIELD_STRENGTH)
    a = elongation_percent / 100.0 if elongation_percent and elongation_percent > 0 else None
    brk = _break_strain(elongation_percent, large_strain)
    if tensile_mpa and a and tensile_mpa > yield_mpa:
        top = tensile_mpa * (1.0 + a) if large_strain else tensile_mpa
        strain = (math.log(1.0 + a) if large_strain else a) - top / youngs_mpa
        if strain > 0:
            text = ("rises in a straight line from the yield strength (%g MPa) to the tensile strength (%g MPa) at "
                    "the elongation at break (%g %%), flat beyond" % (yield_mpa, tensile_mpa, elongation_percent))
            if large_strain:
                text += "; as true stress (%g MPa) and logarithmic strain" % fem.sig(top)
            return Curve([(float(yield_mpa), 0.0), (float(top), strain)], text, brk, elongation_percent)
    slope = FALLBACK_SLOPE * youngs_mpa
    missing = [name for name, have in (("tensile_strength_mpa", tensile_mpa and tensile_mpa > yield_mpa),
                                       ("elongation_percent", a)) if not have]
    note = ("no hardening: beyond the yield strength (%g MPa) the stress stays almost level (a nominal slope of "
            "E/10000)" % yield_mpa)
    notes = ["the material's %s %s not known, so it is taken as not hardening at all (on the safe side: a real "
             "material carries more). Pass %s for a hardening curve"
             % (" and ".join(missing), "are" if len(missing) > 1 else "is", " and ".join(missing))] if missing else []
    return Curve([(float(yield_mpa), 0.0), (float(yield_mpa) + slope, 1.0)], note, brk,
                 elongation_percent if a else None, notes)


def given_curve(raw: Any, youngs_mpa: float, elongation_percent: Optional[float] = None,
                large_strain: bool = False) -> Curve:
    """The hardening curve from the points of a tensile test: [stress in MPa, plastic strain as a fraction]
    pairs from the yield strength at no plastic strain on; flat beyond the last. They are used as given (a
    flat piece gets the nominal slope that keeps the equations solvable)."""
    try:
        pts = [(float(p[0]), float(p[1])) for p in raw]
        if any(len(p) != 2 for p in raw):
            raise ValueError
    except (TypeError, ValueError, IndexError, KeyError):
        raise ToolError("hardening_curve is a list of [stress in MPa, plastic strain] pairs, e.g. [[235, 0], "
                        "[360, 0.15]]")
    if not 2 <= len(pts) <= MAX_POINTS:
        raise ToolError("hardening_curve needs 2 to %d points, the first at the yield strength with a plastic strain "
                        "of 0" % MAX_POINTS)
    if not all(math.isfinite(v) for p in pts for v in p):
        raise ToolError("hardening_curve: every stress and strain must be a number")
    if abs(pts[0][1]) > 1e-12:
        raise ToolError("hardening_curve: the first point is the yield strength at a plastic strain of 0 (plastic "
                        "strain = total strain - stress / Young's modulus)")
    if pts[0][0] <= 0:
        raise ToolError("hardening_curve: the stresses must be positive")
    for (s0, e0), (s1, e1) in zip(pts, pts[1:]):
        if e1 <= e0:
            raise ToolError("hardening_curve: the plastic strains must increase from point to point")
        if s1 < s0:
            raise ToolError("hardening_curve: the stress must not fall. Give true stress: the falling end of an "
                            "engineering curve is the bar necking, not the material getting weaker")
    if pts[-1][1] > 2.0:
        raise ToolError("hardening_curve: plastic strains are fractions (0.15 for 15 %), not percent")
    text = "the given curve: %d points from %g MPa to %g MPa at %g %% plastic strain, flat beyond" % (
        len(pts), pts[0][0], pts[-1][0], fem.sig(100.0 * pts[-1][1]))
    for k in range(1, len(pts)):
        least = pts[k - 1][0] + FALLBACK_SLOPE * youngs_mpa * (pts[k][1] - pts[k - 1][1])
        pts[k] = (max(pts[k][0], least), pts[k][1])
    return Curve(pts, text, _break_strain(elongation_percent, large_strain), elongation_percent)


def tangent_curve(tangent_mpa: float, yield_mpa: Optional[float], tensile_mpa: Optional[float],
                  elongation_percent: Optional[float], youngs_mpa: float, large_strain: bool = False) -> Curve:
    """Linear hardening: past the yield strength the stress rises with the tangent modulus, the slope of the
    stress against the total strain, up to the tensile strength (when it is known) and is flat beyond."""
    if not yield_mpa or yield_mpa <= 0:
        raise ToolError(NO_YIELD_STRENGTH)
    if not 0 <= tangent_mpa < youngs_mpa:
        raise ToolError("tangent_modulus_gpa must be from 0 to below Young's modulus (%g GPa): it is the slope of "
                        "the stress-strain curve after yield, about 1 %% of Young's modulus for structural steel"
                        % fem.sig(youngs_mpa / 1000.0))
    tangent = max(tangent_mpa, FALLBACK_SLOPE * youngs_mpa)
    slope = youngs_mpa * tangent / (youngs_mpa - tangent)  # against the plastic strain
    text = "rises from the yield strength (%g MPa) with a tangent modulus of %g GPa" % (
        yield_mpa, fem.sig(tangent / 1000.0))
    points = [(float(yield_mpa), 0.0)]
    a = elongation_percent / 100.0 if elongation_percent and elongation_percent > 0 else 0.0
    top = tensile_mpa * (1.0 + a) if tensile_mpa and large_strain else tensile_mpa
    if tangent_mpa > 0 and top and top > yield_mpa and (top - yield_mpa) / slope < 1.0:
        points.append((float(top), (top - yield_mpa) / slope))
        text += " to the tensile strength (%g MPa%s), flat beyond" % (
            tensile_mpa, ", %g MPa as true stress" % fem.sig(top) if top != tensile_mpa else "")
    else:
        points.append((float(yield_mpa) + slope, 1.0))
    return Curve(points, text, _break_strain(elongation_percent, large_strain), elongation_percent)


def hardening(a: Dict[str, Any], material: fem.ElasticMaterial, large_strain: bool = False) -> Curve:
    """The hardening curve an analysis asked for: ``hardening_curve`` or ``tangent_modulus_gpa`` when one of
    them is given, otherwise the straight line from the data sheet's strengths and elongation."""
    points, tangent = a.get("hardening_curve"), a.get("tangent_modulus_gpa")
    if points is not None and tangent is not None:
        raise ToolError("give either hardening_curve or tangent_modulus_gpa, not both")
    if points is not None:
        return given_curve(points, material.youngs_modulus_mpa, material.elongation_percent, large_strain)
    if tangent is not None:
        return tangent_curve(float(tangent) * 1000.0, material.yield_strength_mpa, material.tensile_strength_mpa,
                             material.elongation_percent, material.youngs_modulus_mpa, large_strain)
    return curve(material.yield_strength_mpa, material.tensile_strength_mpa, material.elongation_percent,
                 material.youngs_modulus_mpa, large_strain)


def _break_strain(elongation_percent: Optional[float], large_strain: bool) -> Optional[float]:
    a = elongation_percent / 100.0 if elongation_percent and elongation_percent > 0 else None
    return (math.log(1.0 + a) if large_strain else a) if a else None


# ----------------------------------------------------------------------
# reading the solver's files
# ----------------------------------------------------------------------

def read_sta(text: str) -> List[Tuple[int, int, float]]:
    """The increments that converged in a CalculiX ``.sta`` file: (step, increment, step time 0 to 1).
    Attempts that failed (marked ``U``) are left out."""
    out: List[Tuple[int, int, float]] = []
    for line in text.splitlines():
        vals = line.split()
        if len(vals) < 7 or not vals[0].isdigit():
            continue
        if "U" in vals[2].upper():
            continue
        try:
            out.append((int(vals[0]), int(vals[1]), float(vals[5])))
        except ValueError:
            continue
    return out


def last_converged(text: str, step: int = 1) -> Optional[float]:
    """The share of a step's load (0 to 1) at its last converged increment, or None when none converged."""
    times = [t for s, _inc, t in read_sta(text) if s == step]
    return max(times) if times else None


def read_element_strains(text: str) -> List[Dict[int, List[float]]]:
    """The equivalent plastic strain at the integration points from a ``.dat`` file (``*EL PRINT`` of PEEQ):
    one {element: [strain at each integration point]} for every time it was printed, in order."""
    out: List[Dict[int, List[float]]] = []
    current: Optional[Dict[int, List[float]]] = None
    for line in text.splitlines():
        low = line.strip().lower()
        if low.startswith("equivalent plastic strain"):
            current = {}
            out.append(current)
            continue
        if current is None or not low:
            continue
        vals = low.split()
        try:
            elem, value = int(vals[0]), float(vals[2])
            int(vals[1])  # the integration point's number
        except (ValueError, IndexError):
            current = None  # another table begins
            continue
        if len(vals) != 3:
            current = None
            continue
        current.setdefault(elem, []).append(value)
    return out


def split_steps(blocks: Sequence[Tuple[str, float, Dict[int, List[float]]]]
                ) -> List[Dict[str, Dict[int, List[float]]]]:
    """The nodal result blocks of a ``.frd`` file grouped by the times they were written: a new group starts
    when a block's name comes round again (results are written once at the end of each step)."""
    out: List[Dict[str, Dict[int, List[float]]]] = []
    for name, _value, data in blocks:
        if not out or name in out[-1]:
            out.append({})
        out[-1][name] = data
    return out


def nodal_strain(frd: Dict[str, Dict[int, List[float]]]) -> Dict[int, float]:
    """The equivalent plastic strain at the nodes (block ``PE``), with the negative values that
    extrapolation makes next to a yielded zone clipped at zero."""
    return {n: max(0.0, v[0]) for n, v in (frd.get("PE") or {}).items() if v}


def clamp(stress: Dict[int, List[float]], strain: Dict[int, float], hardening: Curve) -> Dict[int, List[float]]:
    """Nodal stresses brought back onto the yield surface where extrapolation put them outside it: the
    deviator is scaled so that the von Mises stress is the flow stress at the node's plastic strain; the
    mean stress stays."""
    out: Dict[int, List[float]] = {}
    for n, s in stress.items():
        limit = hardening.flow_stress(strain.get(n, 0.0))
        vm = fem.von_mises(s)
        if vm <= limit or vm <= 0:
            out[n] = s
            continue
        mean = (s[0] + s[1] + s[2]) / 3.0
        k = limit / vm
        out[n] = [mean + k * (s[0] - mean), mean + k * (s[1] - mean), mean + k * (s[2] - mean),
                  k * s[3], k * s[4], k * s[5]] + list(s[6:])
    return out


def yielded_share(mesh: fem.Mesh, strains: Dict[int, List[float]]) -> Tuple[float, float]:
    """(the share of the volume that has yielded, 0 to 1; the largest integration-point plastic strain).
    Elements are numbered from 1 in the order of ``mesh.tets``; each integration point stands for an equal
    part of its element."""
    total = yielded = 0.0
    peak = 0.0
    for i, t in enumerate(mesh.tets, 1):
        v = fem.tet_volume(mesh, t)
        total += v
        vals = strains.get(i)
        if vals:
            yielded += v * sum(1 for x in vals if x > YIELDED) / float(len(vals))
            peak = max(peak, max(vals))
    return (yielded / total if total > 0 else 0.0), peak


def load_work(forces: Dict[int, List[float]], displacement: Dict[int, List[float]]) -> float:
    """The loads times the displacements of their own nodes (N mm): how far the part gives under them."""
    total = 0.0
    for n, f in forces.items():
        u = displacement.get(n)
        if u:
            total += f[0] * u[0] + f[1] * u[1] + f[2] * u[2]
    return total


# ----------------------------------------------------------------------
# the result
# ----------------------------------------------------------------------

def moved_work(supports: Sequence[Any], printed: Sequence[Sequence[float]], count: int) -> float:
    """The work of the forces on moved faces over their set displacements (N mm). ``printed``: the reaction
    totals CalculiX printed, one per support and spring (``count`` of them, the supports first) and one for
    all of them; a step in increments prints them again each time, and the last set counts."""
    per = printed[-(count + 1):-1] if len(printed) > count else []
    if len(per) != count:
        return 0.0
    return sum(force[d - 1] * v for sup, force in zip(supports, per) if sup.kind == "displacement"
               for d, v in sup.values.items())


def first_yield(yield_mpa: float, linear_peak_mpa: float) -> Optional[float]:
    """The share of the loads at which yielding starts, by the linear analysis."""
    return fem.sig(yield_mpa / linear_peak_mpa, 3) if linear_peak_mpa > 0 else None


def no_yielding(yield_mpa: float, linear_peak_mpa: float, unload: bool) -> Dict[str, Any]:
    """The plasticity result of a part that stays elastic."""
    out: Dict[str, Any] = {
        "yielded": False, "state": "none",
        "verdict": "no yielding: the stress stays below the yield strength everywhere, so the linear result stands",
        "max_plastic_strain_percent": 0.0, "yielded_volume_percent": 0.0,
        "first_yield_load_factor": first_yield(yield_mpa, linear_peak_mpa)}
    if unload:
        out["permanent"] = {"max_displacement_mm": 0.0, "max_residual_stress_mpa": 0.0,
                            "note": "nothing yields: the part springs back completely"}
    return out


def summarize(mesh: fem.Mesh, hardening: Curve, strain: Dict[int, float], element_strains: Dict[int, List[float]],
              ratio: Optional[float], yield_mpa: float, linear_peak_mpa: float, linear_displacement_mm: float,
              size: float, diagonal: float, moved: bool = False) -> Dict[str, Any]:
    """The plasticity part of the result: where and how much the part yields, and the verdict in plain
    words. ``strain``: nodal plastic strains under load; ``element_strains``: at the integration points;
    ``ratio``: how many times softer the part is than an elastic one: the plastic solution's give under the
    loads (:func:`load_work`) over the elastic one or, with ``moved`` (loaded by moved faces alone), the
    elastic part's force on them over the plastic one's (:func:`moved_work`). None: not known."""
    sig = fem.sig
    faces_of = fem.node_faces(mesh)
    grid = fem.NodeGrid({n: mesh.nodes[n] for n in faces_of}, max(size, diagonal / 200.0))
    share, ip_peak = yielded_share(mesh, element_strains)
    peak_node = max(strain, key=lambda n: strain[n]) if strain else None
    peak = strain[peak_node] if peak_node is not None else ip_peak
    yielded = (ip_peak if element_strains else peak) > YIELDED
    if not yielded:
        out = no_yielding(yield_mpa, linear_peak_mpa, False)
        out["hardening"] = hardening.hardening
        return out
    out: Dict[str, Any] = {"yielded": True, "max_plastic_strain_percent": sig(100.0 * peak, 3)}
    where_text = ""
    if peak_node is not None:
        where = fem._where(mesh, peak_node, faces_of, grid)
        out.update(where)
        where_text = ", ".join(where.get("faces") or where.get("nearest_faces") or [])
    at = " at %s" % where_text if where_text else ""
    out["yielded_volume_percent"] = sig(100.0 * share, 3)
    out["first_yield_load_factor"] = first_yield(yield_mpa, linear_peak_mpa)
    if ratio is not None and moved:
        out["force_ratio"] = sig(1.0 / ratio, 3)
    elif ratio is not None:
        out["deflection_ratio"] = sig(ratio, 3)
    if hardening.elongation_percent:
        out["elongation_at_break_percent"] = sig(hardening.elongation_percent)
    notes = list(hardening.notes)
    brk = hardening.break_strain
    if brk and peak > brk:
        out["state"] = "tears"
        out["verdict"] = ("tears: the plastic strain%s (%.3g %%) is beyond the material's elongation at break "
                          "(%g %%), so it tears or breaks there" % (at, 100.0 * peak, hardening.elongation_percent))
    elif ratio is not None and ratio >= GROSS_RATIO and moved:
        out["state"] = "through"
        out["verdict"] = ("yields through a section: the moved faces meet only %.3g %% of the force an elastic part "
                          "would push back with, so the part is at or past its plastic limit and deforms "
                          "permanently as a whole (only strain hardening still adds force)" % (100.0 / ratio))
    elif ratio is not None and ratio >= GROSS_RATIO:
        out["state"] = "through"
        out["verdict"] = ("yields through a section: the part gives %.3g times as much as an elastic one, so it is "
                          "at or past its plastic limit and deforms permanently as a whole (only strain hardening "
                          "still carries load); it is not fit for this load" % ratio)
    elif ratio is not None and ratio >= SPREAD_RATIO and moved:
        out["state"] = "spread"
        out["verdict"] = ("the yielding has spread: %.3g %% of the volume has yielded and the moved faces meet %.3g %% "
                          "of the force an elastic part would push back with; a clear permanent deformation stays"
                          % (100.0 * share, 100.0 / ratio))
    elif ratio is not None and ratio >= SPREAD_RATIO:
        out["state"] = "spread"
        out["verdict"] = ("the yielding has spread: %.3g %% of the volume has yielded and the part gives %.3g times "
                          "as much as an elastic one; it still carries the load, with a clear permanent deformation"
                          % (100.0 * share, ratio))
    elif ratio is None and share >= LOCAL_SHARE:
        out["state"] = "spread"
        out["verdict"] = ("the yielding has spread: %.3g %% of the volume has yielded; whether a whole section has "
                          "yielded is not judged for this loading" % (100.0 * share))
        notes.append(UNJUDGED)
    else:
        out["state"] = "local"
        out["verdict"] = ("local yielding%s: %.3g %% of the volume has yielded, held by the elastic material around "
                          "it; the part carries the load with a small permanent deformation there"
                          % (at, 100.0 * share))
        if ratio is None:
            notes.append(UNJUDGED)
    corners = fem.sharp_inside_edges(mesh)
    if corners and peak_node is not None:
        corner_grid = fem.NodeGrid({n: mesh.nodes[n] for n in corners}, max(size, diagonal / 200.0))
        hit = corner_grid.nearest(mesh.nodes[peak_node])
        if hit is not None and fem._dist2(mesh.nodes[hit], mesh.nodes[peak_node]) <= (1.5 * size) ** 2:
            pair = ["Face%d" % f for f in corners[hit]]
            out["at_sharp_corner"] = pair
            notes.append("the largest plastic strain is at the sharp inside corner between %s and %s, where it "
                         "grows with every finer mesh: model the fillet the real part has there before trusting "
                         "its value" % (pair[0], pair[1]))
    out["hardening"] = hardening.hardening
    out["linear"] = {"max_von_mises_mpa": sig(linear_peak_mpa), "max_displacement_mm": sig(linear_displacement_mm)}
    if notes:
        out["notes"] = notes
    return out


def face_rows(mesh: fem.Mesh, strain: Dict[int, float], rows: Sequence[Dict[str, Any]]) -> None:
    """Make the rows of ``report_faces`` those of a part that yields: each face's largest plastic strain
    in place of its safety factor against yield (which the yielding has made meaningless)."""
    for row in rows:
        name = str(row.get("face", ""))
        if not name.startswith("Face") or "max_von_mises_mpa" not in row:
            continue
        row.pop("safety_factor", None)
        nodes = mesh.face_nodes([int(name[4:])])
        row["max_plastic_strain_percent"] = fem.sig(100.0 * max([strain.get(n, 0.0) for n in nodes] or [0.0]), 3)


def permanent(mesh: fem.Mesh, displacement: Dict[int, List[float]], von_mises: Dict[int, float], size: float,
              diagonal: float) -> Dict[str, Any]:
    """What stays once the loads are taken away: the largest remaining displacement and the peak residual
    stress, with where they are."""
    faces_of = fem.node_faces(mesh)
    grid = fem.NodeGrid({n: mesh.nodes[n] for n in faces_of}, max(size, diagonal / 200.0))
    mag = {n: fem.norm(u[:3]) for n, u in displacement.items()}
    out: Dict[str, Any] = {"max_displacement_mm": 0.0, "max_residual_stress_mpa": 0.0}
    if mag:
        node = max(mag, key=lambda n: mag[n])
        out["max_displacement_mm"] = fem.sig(mag[node])
        out.update(fem._where(mesh, node, faces_of, grid))
        out["vector_mm"] = [fem.sig(c) for c in displacement[node][:3]]
    if von_mises:
        node = max(von_mises, key=lambda n: von_mises[n])
        out["max_residual_stress_mpa"] = fem.sig(von_mises[node])
        out["residual_stress_at"] = fem._where(mesh, node, faces_of, grid)
    return out


def collapse_error(sta_text: str, nonlinear: bool) -> ToolError:
    """The error for a plastic solution that stopped converging, with the share of the loads it reached."""
    reached = last_converged(sta_text, 1)
    also = " (or it buckles: analysis='buckling' tells)" if nonlinear else ""
    if reached is None or reached <= 0:
        return fem.ProgramError(
            "the plastic solution did not converge even for a small part of the loads: the part cannot carry "
            "them%s. Check the loads' size and units (N, MPa), reduce them, or strengthen the part" % also)
    if reached >= 1.0:
        return fem.ProgramError(
            "the plastic solution carried the loads but did not converge while they were taken away again. "
            "Run it without unload")
    return fem.ProgramError(
        "plastic collapse: the solution stopped converging at %.3g %% of the loads, where the part gives way%s. "
        "A section has yielded through and the material cannot carry more, so about %.3g times the given loads "
        "is its estimated collapse load (the last load the solver could balance, for this mesh and hardening "
        "curve). Reduce the loads below that with a margin, or strengthen the part where the linear analysis "
        "shows the highest stress" % (100.0 * reached, also, fem.sig(reached, 3)))
