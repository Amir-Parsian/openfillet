"""Yielding in analyze_stress, without FreeCAD: an elastic-plastic material, the loading and unloading
steps, the load-deflection curve that shows a plastic collapse, and the summary.

A linear analysis says where the stress passes the yield strength, not what happens then. With
``plasticity`` the material yields (von Mises, isotropic hardening: CalculiX's ``*PLASTIC``), the load
goes on in increments and the analysis answers three questions:

* **Does it hold?** The loaded faces' deflection is followed while the load grows. When it runs away
  (the part gets less than 2 % as stiff as it was, or the solver finds no equilibrium any more) the
  part has formed a plastic mechanism: it collapses, and the load at which it did is the result.
* **How much does it yield?** The largest equivalent plastic strain and where it is, and the share of
  the part that has yielded.
* **What stays?** A second step takes the loads away: what is left is the permanent set (how far the
  part stays bent) and the residual stress.

The hardening curve is elastic-plastic with a nominal slope (E / 10 000, so the solver stays stable:
EN 1993-1-5 annex C.6 b), a linear slope (``tangent_modulus_gpa``; E / 100 is annex C.6 c for
structural steel) or points from a data sheet (``curve``: true stress against plastic strain).

Units: mm, N, MPa; strains as fractions here and in percent in the summary.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .registry import ToolError

NOMINAL_SLOPE = 1.0e-4  # tangent modulus / Young's modulus of the nominal plateau
FLAT_STRAIN = 1.0  # the curve is given up to this plastic strain (100 %); CalculiX keeps it flat beyond
FIRST_INCREMENT = 0.05  # of the load; elastic unless the part is far beyond yield
MAX_INCREMENT = 0.1  # at most this share of the load per increment, so the curve has at least 10 points
MIN_INCREMENT = 1.0e-5
INCREMENTS = 400
ONLY_LAST = 1000000  # *NODE FILE, FREQUENCY=...: results of a step's last increment only
COLLAPSE_STIFFNESS = 0.02  # collapsed when the part is less stiff than this share of its elastic stiffness
# (without strain hardening; see hardening_limit for a material that hardens)
STRAIN_LIMIT = 0.05  # plastic strain from which a ductile metal is likely to tear (EN 1993-1-5 C.8: 5 %)
SMALL_STRAIN = 0.002  # plastic strain below which yielding is called local (0.2 %: the proof strain)
YIELD_EPS = 1.0e-6  # plastic strain below this is rounding, not yielding


@dataclass(frozen=True)
class PlasticModel:
    """The hardening curve: (true stress in MPa, equivalent plastic strain), from yield on."""

    points: Tuple[Tuple[float, float], ...]
    description: str
    collapse_stiffness: float = COLLAPSE_STIFFNESS  # collapsed when less than this share of the stiffness is left

    @property
    def yield_mpa(self) -> float:
        return self.points[0][0]

    def lines(self) -> List[str]:
        return ["*PLASTIC"] + ["%.9g,%.9g" % (s, e) for s, e in self.points]

    def flow_stress(self, strain: float) -> float:
        """The von Mises stress the material carries at this plastic strain (flat beyond the curve)."""
        pts = self.points
        if strain <= 0:
            return pts[0][0]
        for (s0, e0), (s1, e1) in zip(pts, pts[1:]):
            if strain <= e1:
                return s0 + (s1 - s0) * (strain - e0) / (e1 - e0)
        return pts[-1][0]

    def limit(self, von_mises: Dict[int, float], peeq: Dict[int, float]) -> Dict[int, float]:
        """Nodal von Mises stresses kept on the hardening curve. CalculiX extrapolates them from inside the
        elements, which overshoots where the stress changes fast: by tens of percent at a plastic hinge."""
        return {n: min(v, self.flow_stress(peeq.get(n, 0.0))) for n, v in von_mises.items()}


def plastic_model(spec: Any, youngs_mpa: float, yield_mpa: Optional[float],
                  tensile_mpa: Optional[float] = None) -> PlasticModel:
    """The hardening curve for ``spec``: an empty dict (a nominal plateau), or one with
    ``tangent_modulus_gpa`` (linear hardening) or ``curve`` ([[stress MPa, plastic strain], ...])."""
    spec = spec if isinstance(spec, dict) else {}
    if spec.get("curve") is not None:
        if spec.get("tangent_modulus_gpa") is not None:
            raise ToolError("plasticity: give either hardening_curve or tangent_modulus_gpa, not both")
        return _curve_model(spec["curve"], youngs_mpa)
    if not yield_mpa or yield_mpa <= 0:
        raise ToolError("plasticity needs the material's yield strength: assign a material that has one, pass "
                        "yield_strength_mpa, or give a hardening_curve. A brittle material (no yield point) "
                        "cracks instead of yielding; its fracture check is in the linear analysis")
    tangent = spec.get("tangent_modulus_gpa")
    if tangent is None:
        slope, what = youngs_mpa * NOMINAL_SLOPE, "no strain hardening (a nominal slope of E / 10 000)"
    else:
        slope = float(tangent) * 1000.0
        if not 0 <= slope < youngs_mpa:
            raise ToolError("plasticity: tangent_modulus_gpa must be from 0 to below Young's modulus (%g GPa); "
                            "it is the slope of the stress-strain curve after yield (about 1 %% of Young's "
                            "modulus for structural steel)" % (youngs_mpa / 1000.0))
        slope = max(slope, youngs_mpa * NOMINAL_SLOPE)
        what = "linear hardening with a tangent modulus of %g GPa" % (slope / 1000.0)
    hardening = youngs_mpa * slope / (youngs_mpa - slope)  # d stress / d plastic strain
    points = [(float(yield_mpa), 0.0)]
    top = yield_mpa + hardening * FLAT_STRAIN
    if tangent is not None and tensile_mpa and tensile_mpa > yield_mpa and top > tensile_mpa:
        points.append((float(tensile_mpa), (tensile_mpa - yield_mpa) / hardening))
        what += ", flat from the tensile strength %g MPa on" % tensile_mpa
    else:
        points.append((top, FLAT_STRAIN))
    return PlasticModel(tuple(points), "elastic-plastic, yield %g MPa, %s" % (yield_mpa, what),
                        COLLAPSE_STIFFNESS if tangent is None else hardening_limit(points[:2], youngs_mpa))


def hardening_limit(points: Sequence[Tuple[float, float]], youngs_mpa: float) -> float:
    """The share of its stiffness below which a part of a hardening material has collapsed. A bar that
    yields right through is as stiff as its tangent modulus allows (1 % of its elastic stiffness with a
    tangent modulus of E / 100) and still carries more, so the limit is a fifth of the softest part of
    the hardening curve: the deflection only runs away beyond the curve's end, where it is flat."""
    softest = min((s1 - s0) / (e1 - e0) for (s0, e0), (s1, e1) in zip(points, points[1:]))
    tangent = softest * youngs_mpa / (softest + youngs_mpa)  # slope against the total strain
    return min(COLLAPSE_STIFFNESS, 0.2 * tangent / youngs_mpa)


def _curve_model(raw: Any, youngs_mpa: float) -> PlasticModel:
    try:
        pts = [(float(p[0]), float(p[1])) for p in raw]
    except (TypeError, ValueError, IndexError):
        raise ToolError("plasticity: hardening_curve is a list of [stress in MPa, plastic strain] pairs, e.g. "
                        "[[235, 0], [360, 0.15]]")
    if len(pts) < 2:
        raise ToolError("plasticity: hardening_curve needs at least two points, the first at the yield strength with a "
                        "plastic strain of 0")
    if abs(pts[0][1]) > 1e-12:
        raise ToolError("plasticity: the curve's first point is the yield strength at a plastic strain of 0 "
                        "(plastic strain = total strain - stress / Young's modulus)")
    if pts[0][0] <= 0:
        raise ToolError("plasticity: the curve's stresses must be positive")
    for (s0, e0), (s1, e1) in zip(pts, pts[1:]):
        if e1 <= e0:
            raise ToolError("plasticity: the curve's plastic strains must increase (as fractions: 0.15 for 15 %)")
        if s1 < s0:
            raise ToolError("plasticity: the curve's stress must not fall (give true stress; the falling part "
                            "of an engineering curve after necking is not material behaviour)")
    if pts[-1][1] > 5.0:
        raise ToolError("plasticity: plastic strains are fractions (0.15 for 15 %), not percent")
    rising = [p for p, q in zip(pts, pts[1:]) if q[0] > p[0]] + [pts[-1]]
    limit = hardening_limit(rising, youngs_mpa) if len(rising) == len(pts) else COLLAPSE_STIFFNESS
    for k in range(1, len(pts)):  # a flat part: keep the solver stable with the nominal slope
        if pts[k][0] <= pts[k - 1][0]:
            pts[k] = (pts[k - 1][0] + youngs_mpa * NOMINAL_SLOPE * (pts[k][1] - pts[k - 1][1]), pts[k][1])
    return PlasticModel(tuple(pts), "elastic-plastic, yield %g MPa, hardening curve with %d points up to "
                        "%g MPa at %g %% plastic strain" % (pts[0][0], len(pts), pts[-1][0], pts[-1][1] * 100.0),
                        limit)


# ----------------------------------------------------------------------
# the solver steps
# ----------------------------------------------------------------------

@dataclass
class PlasticStep:
    """What a plastic analysis adds to the CalculiX deck."""

    model: PlasticModel
    unload: bool = True  # a second step that takes the loads away


def loading_lines(nonlinear: bool) -> List[str]:
    """The loading step's opening lines: small increments, so that the load-deflection curve is known."""
    return ["*STEP%s, INC=%d" % (", NLGEOM" if nonlinear else "", INCREMENTS), "*STATIC",
            "%g,1.,%g,%g" % (FIRST_INCREMENT, MIN_INCREMENT, MAX_INCREMENT)]


def output_lines() -> List[str]:
    """Displacement, stress and plastic strain of the step's last increment only (CalculiX would write
    every increment otherwise)."""
    return ["*NODE FILE, FREQUENCY=%d" % ONLY_LAST, "U", "*EL FILE, FREQUENCY=%d" % ONLY_LAST, "S,PEEQ"]


def unloading_lines(nonlinear: bool, boundary: Sequence[str]) -> List[str]:
    """A step that takes the forces away and lets moved faces go (``boundary``: the lines of the supports
    that stay). What remains is the permanent set and the residual stress."""
    return ["*STEP%s, INC=%d" % (", NLGEOM" if nonlinear else "", INCREMENTS), "*STATIC",
            "0.25,1.,%g,0.5" % MIN_INCREMENT, "*BOUNDARY, OP=NEW"] + list(boundary) + \
        ["*CLOAD, OP=NEW"] + output_lines() + ["*END STEP"]


# ----------------------------------------------------------------------
# reading the run
# ----------------------------------------------------------------------

def read_sta(text: str) -> List[Tuple[int, int, bool, float, float]]:
    """A ``.sta`` file's attempts: (step, increment, converged, total time, step time). CalculiX marks an
    attempt that did not converge with a U after its number."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 7 or not parts[0].isdigit():
            continue
        try:
            out.append((int(parts[0]), int(parts[1]), not parts[2].upper().endswith("U"),
                        float(parts[4]), float(parts[5])))
        except ValueError:
            continue
    return out


_STEP_TWO = re.compile(r"S\s*T\s*E\s*P\s+2\b")


def loading_part(dat: str) -> str:
    """The part of a ``.dat`` file that belongs to the loading step: the unloading step prints the
    supports' reactions again, which are then those of the residual stress."""
    m = _STEP_TWO.search(dat)
    return dat[:m.start()] if m else dat


_NUMBER = r"([-+]?[0-9.]+(?:[eEdD][-+]?[0-9]+)?)"
_ATTEMPT = re.compile(r"^\s*increment\s+\d+\s+attempt\s+\d+", re.IGNORECASE)
_TOTAL_TIME = re.compile(r"^\s*actual total time=\s*" + _NUMBER, re.IGNORECASE)
_DISP_INCREMENT = re.compile(r"^\s*largest increment of disp=\s*" + _NUMBER, re.IGNORECASE)


class LoadCurve:
    """The load-deflection curve of the loading step, read from what CalculiX prints while it solves.

    ``feed`` takes its output line by line and returns True once the part has collapsed, so the solver
    can be stopped there: what it computes afterwards (a part that deflects without limit) is slow and
    means nothing. A point is (load factor, deflection) after a converged increment; the deflection is
    the largest change of a displacement in each increment, added up, which for a load that grows in
    proportion is the largest deflection."""

    def __init__(self, collapse_stiffness: float = COLLAPSE_STIFFNESS) -> None:
        self.collapse_stiffness = collapse_stiffness
        self.points: List[Tuple[float, float]] = []
        self.collapsed_at: Optional[float] = None  # the last load factor the part carried
        self._time: Optional[float] = None
        self._step: Optional[float] = None
        self._stiffest = math.inf  # the smallest deflection per unit of load seen: the elastic part

    def feed(self, line: str) -> bool:
        if _ATTEMPT.match(line):
            self._time = self._step = None
            return False
        m = _TOTAL_TIME.match(line)
        if m:
            self._time = _number(m.group(1))
            return False
        m = _DISP_INCREMENT.match(line)
        if m:
            self._step = abs(_number(m.group(1)))
            return False
        if not line.strip().lower().startswith("convergence") or self._time is None or self._step is None:
            return False
        time, step = self._time, self._step
        self._time = self._step = None
        if time > 1.0 + 1e-9 or self.collapsed_at is not None:
            return False  # the unloading step runs from 1 to 2
        before = self.points[-1] if self.points else (0.0, 0.0)
        if time <= before[0]:
            return False
        slope = step / (time - before[0])
        if slope > 0:
            if slope * self.collapse_stiffness > self._stiffest:
                self.collapsed_at = before[0]
                return True
            self._stiffest = min(self._stiffest, slope)
        self.points.append((time, before[1] + step))
        return False


def _number(text: str) -> float:
    return float(text.replace("D", "E").replace("d", "e"))


def load_curve(output: str, collapse_stiffness: float = COLLAPSE_STIFFNESS) -> LoadCurve:
    curve = LoadCurve(collapse_stiffness)
    for line in output.splitlines():
        if curve.feed(line):
            break
    return curve


@dataclass
class Outcome:
    """How the loading went: ``carried`` is the share of the loads the part took (1 when it took them all)
    and ``collapsed`` says that it gave way there."""

    carried: float = 1.0
    collapsed: bool = False
    reason: str = ""
    curve: List[Tuple[float, float]] = field(default_factory=list)


def assess(curve: LoadCurve, sta: Sequence[Tuple[int, int, bool, float, float]], finished: bool) -> Outcome:
    """Whether the part carried the loads. It has collapsed where its deflection starts to run away (it
    gets less stiff than COLLAPSE_STIFFNESS of what it was), or where the solver finds no equilibrium
    any more."""
    out = Outcome(curve=list(curve.points))
    if curve.collapsed_at is not None:
        out.carried, out.collapsed = curve.collapsed_at, True
        out.reason = "the deflection runs away: the part has less than %g %% of its stiffness left" % (
            _sig(curve.collapse_stiffness * 100.0, 2))
        return out
    reached = max([t for step, _inc, ok, t, _st in sta if ok and step == 1] + [p[0] for p in curve.points] + [0.0])
    if reached < 1.0 - 1e-6 and not finished:
        out.carried, out.collapsed = min(reached, 1.0), True
        out.reason = "the solver finds no equilibrium beyond this load"
    return out


def safe_factor(carried: float) -> float:
    """The share of the loads to solve again at, to show the part just before it collapses."""
    return carried * 0.98


# ----------------------------------------------------------------------
# the summary
# ----------------------------------------------------------------------

def percent(strain: float) -> float:
    """A strain as a percentage with three significant figures."""
    v = strain * 100.0
    if v == 0:
        return 0.0
    return round(v, 2 - int(math.floor(math.log10(abs(v)))))


def yielded_share(peeq: Dict[int, float], volumes: Dict[int, float]) -> float:
    """The share of the volume that has yielded: each node's share of the elements around it."""
    total = sum(volumes.values())
    if total <= 0:
        return 0.0
    return sum(v for n, v in volumes.items() if peeq.get(n, 0.0) > YIELD_EPS) / total


def summary(model: PlasticModel, outcome: Outcome, peeq: Dict[int, float], where: Dict[str, Any],
            yielded: float, residual_displacement: Optional[float], residual_where: Optional[Dict[str, Any]],
            residual_stress: Optional[float], unload_note: str = "") -> Dict[str, Any]:
    """What the model reports about yielding. ``where``: the place of the largest plastic strain."""
    peak = max(peeq.values()) if peeq else 0.0
    out: Dict[str, Any] = {"material_model": model.description}
    if outcome.collapsed:
        out["collapses"] = True
        out["collapse_load_percent"] = round(outcome.carried * 100.0, 1)
        out["collapse_sign"] = outcome.reason
        out["shown_at_load_percent"] = round(safe_factor(outcome.carried) * 100.0, 1)
    out["yields"] = peak > YIELD_EPS
    out["max_plastic_strain_percent"] = percent(peak) if peak > YIELD_EPS else 0.0
    if peak > YIELD_EPS:
        out.update(where)
        out["yielded_volume_percent"] = round(yielded * 100.0, 2 if yielded < 0.1 else 1)
    if residual_displacement is not None:
        out["permanent_set_mm"] = _sig(residual_displacement)
        if residual_where and residual_displacement > 0:
            out["permanent_set_at"] = residual_where
    if residual_stress is not None:
        out["residual_stress_mpa"] = _sig(residual_stress)
    if unload_note:
        out["unloading"] = unload_note
    out["verdict"] = verdict(outcome, peak, residual_displacement)
    notes = ["Once the material yields its von Mises stress stays on the hardening curve, so the stress no "
             "longer says how hard the part is loaded: the plastic strain does."]
    if peak > STRAIN_LIMIT and not outcome.collapsed:
        notes.append("The plastic strain is above %g %%, the limit EN 1993-1-5 recommends for steel in "
                     "tension: a ductile metal may tear there. Small-strain theory and a simple hardening "
                     "curve are not accurate that far." % (STRAIN_LIMIT * 100.0))
    out["notes"] = notes
    return out


def verdict(outcome: Outcome, peak: float, residual: Optional[float]) -> str:
    if outcome.collapsed:
        return ("collapses plastically at about %.0f %% of the loads: it yields through and cannot carry more"
                % (outcome.carried * 100.0))
    if peak <= YIELD_EPS:
        return "stays elastic under these loads: nothing yields"
    size = "locally" if peak < SMALL_STRAIN else "noticeably" if peak < STRAIN_LIMIT else "heavily"
    text = "holds the loads but yields %s (plastic strain up to %g %%)" % (size, percent(peak))
    if residual is not None:
        text += " and stays bent by %g mm after unloading" % _sig(residual)
    return text


def _sig(x: float, digits: int = 4) -> float:
    x = float(x)
    if x == 0 or not math.isfinite(x):
        return 0.0 if x == 0 else x
    v = round(x, digits - 1 - int(math.floor(math.log10(abs(x)))))
    return 0.0 if v == 0 else v
