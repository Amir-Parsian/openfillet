"""Checks on top of a static analyze_stress result, in plain Python (hooked into :mod:`fem_tools`):

- **Fracture of brittle materials** (:func:`brittle_check`): grey cast iron and the like have no yield
  point, so the von Mises safety factor does not apply. They break where the largest principal stress
  reaches the tensile strength, and carry several times more in compression: the Coulomb-Mohr criterion
  for brittle materials (Shigley's Mechanical Engineering Design, section 5-9).
- **Fatigue** (:func:`fatigue_check`): a stress-life estimate for a load that is repeated. The stress at
  every node cycles in proportion to the load, between the analysed load and ``stress_ratio`` times it.
  The endurance limit is estimated from the tensile strength, the surface finish and the reliability,
  with the material data of the fatigue_check tool (:mod:`fatigue`), so both agree on a material's
  strength. The mean stress is taken into account with the Goodman line, and a finite life comes from
  the straight line in the log-log S-N diagram between 1000 cycles and the endurance limit (Shigley,
  chapter 6). fatigue_check works on one stress by hand, with notch factors and Miner's rule; this
  works on every node of a result, with the sign of its stress.
- **Mesh convergence** (:func:`convergence`): the same analysis on a finer mesh, and by how much the
  peak stress and the displacement changed.

Units: MPa and mm.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import fatigue as hand
from .registry import ToolError

# ----------------------------------------------------------------------
# brittle materials
# ----------------------------------------------------------------------

BRITTLE_MARGIN = 3.0  # usual design factor against fracture: no yielding evens out stress peaks


def brittle_utilisation(principal: Sequence[float], tensile_mpa: float,
                        compressive_mpa: Optional[float] = None) -> float:
    """1 / safety factor of a stress state (principal stresses, largest first) against fracture.

    With a compressive strength this is the Coulomb-Mohr criterion for brittle materials: tension alone
    is measured against the tensile strength, compression alone against the compressive strength, and
    mixed states against both. Without one only tension counts (the maximum normal stress criterion)."""
    s1, s3 = principal[0], principal[-1]
    if not compressive_mpa:
        return max(s1, 0.0) / tensile_mpa
    if s3 >= 0:
        return s1 / tensile_mpa
    if s1 <= 0:
        return -s3 / compressive_mpa
    return s1 / tensile_mpa - s3 / compressive_mpa


def brittle_check(principal: Dict[int, Sequence[float]], tensile_mpa: float,
                  compressive_mpa: Optional[float] = None,
                  nodes: Optional[Iterable[int]] = None) -> Tuple[Optional[int], float]:
    """(the node nearest to fracture, its utilisation = 1 / safety factor) over ``nodes`` (default all)."""
    worst, top = None, 0.0
    for n in (principal if nodes is None else nodes):
        p = principal.get(n)
        if p is None:
            continue
        u = brittle_utilisation(p, tensile_mpa, compressive_mpa)
        if worst is None or u > top:
            worst, top = n, u
    return worst, top


def brittle_criterion(compressive_mpa: Optional[float]) -> str:
    if compressive_mpa:
        return "Coulomb-Mohr for brittle materials: principal stresses against the tensile and compressive strength"
    return ("maximum principal stress against the tensile strength (tension only: pass compressive_strength_mpa "
            "to check compression too)")


# ----------------------------------------------------------------------
# fatigue
# ----------------------------------------------------------------------

LOW_CYCLES = 1.0e3  # below this the static check governs
LOW_CYCLE_FRACTION = 0.9  # fatigue strength at 1000 cycles as a share of the tensile strength (bending)
FATIGUE_MARGIN = 1.5  # usual design factor on stress: fatigue lives scatter by a factor of ten
MAX_LIFE = 1.0e9  # lives are not extrapolated beyond this


@dataclass(frozen=True)
class FatigueRule:
    """How a family of metals is estimated: endurance limit = ``ratio`` x tensile strength (at most
    ``cap`` MPa) at ``knee`` cycles; with ``limit`` the S-N line is flat beyond the knee (a true
    endurance limit), without it the strength keeps falling."""
    ratio: float
    cap: Optional[float]
    knee: float
    limit: bool
    what: str


# The material data are those of the fatigue_check tool (fatigue.py), so that both give the same endurance
# limit for the same material: the rule per family, the measured values of the table's alloys, the surface
# and reliability factors and the strength at 1000 cycles.
FAMILIES = {"steel": "steel", "stainless steel": "stainless steel", "cast iron": "cast iron",
            "titanium": "titanium alloys", "aluminium": "aluminium alloys", "copper alloy": "copper alloys"}
FATIGUE_RULES: Dict[str, FatigueRule] = {
    category: FatigueRule(ratio, cap, knee, limit, FAMILIES.get(category, category))
    for category, (ratio, cap, knee, limit, _words) in hand.ENDURANCE_RULES.items()}
GIVEN_RULE = FatigueRule(1.0, None, 1.0e6, True, "the given endurance limit")

SURFACES: Tuple[str, ...] = tuple(hand.SURFACES)
DEFAULT_SURFACE = "machined"
RELIABILITIES: Tuple[str, ...] = tuple(hand.RELIABILITY)
DEFAULT_RELIABILITY = "90"  # percent; 50 is the mean of the test data


def surface_factor(surface: str, tensile_mpa: float, category: str = "steel") -> float:
    """Shigley's surface factor ka = a Rm^b; 1 for materials it has no data for (cast iron, plastics)."""
    return hand.surface_factor(surface, tensile_mpa, category)


@dataclass(frozen=True)
class FatigueStrength:
    """The S-N line of the part's material: ``endurance_mpa`` (fully reversed, with the surface and
    other factors) at ``knee`` cycles, ``low_mpa`` at 1000 cycles, and whether it is flat beyond."""
    endurance_mpa: float
    knee: float
    limit: bool
    tensile_mpa: Optional[float]  # None: no finite life, and the yield strength bounds the mean stress
    mean_bound_mpa: float  # the Goodman line's end on the mean stress axis
    basis: str
    low_fraction: float = LOW_CYCLE_FRACTION  # the strength at 1000 cycles as a share of the tensile strength

    @property
    def low_mpa(self) -> Optional[float]:
        if not self.tensile_mpa:
            return None
        return max(self.low_fraction * self.tensile_mpa, self.endurance_mpa)

    @property
    def exponent(self) -> Optional[float]:
        """b of S = a N^b between 1000 cycles and the knee (negative), or None for a flat line."""
        low = self.low_mpa
        if not low or low <= self.endurance_mpa:
            return None
        return -math.log10(low / self.endurance_mpa) / math.log10(self.knee / LOW_CYCLES)

    def at(self, cycles: Optional[float]) -> float:
        """The fully reversed stress amplitude the material survives for ``cycles`` (None: for good)."""
        b = self.exponent
        if cycles is None or b is None:
            return self.endurance_mpa
        if cycles <= LOW_CYCLES:
            return self.low_mpa or self.endurance_mpa
        if cycles >= self.knee and self.limit:
            return self.endurance_mpa
        return (self.low_mpa or self.endurance_mpa) * (cycles / LOW_CYCLES) ** b

    def life(self, reversed_mpa: float) -> Optional[float]:
        """Cycles to failure at a fully reversed stress amplitude: ``math.inf`` when it lasts for good (no
        cyclic stress, or below a true endurance limit), None when the line cannot say (no tensile
        strength, so no slope, and the stress is above the endurance limit)."""
        if reversed_mpa <= 0:
            return math.inf
        b = self.exponent
        if b is None:
            return math.inf if (reversed_mpa <= self.endurance_mpa and self.limit) else None
        low = self.low_mpa or self.endurance_mpa
        if reversed_mpa >= low:
            return LOW_CYCLES
        if reversed_mpa <= self.endurance_mpa and self.limit:
            return math.inf
        return LOW_CYCLES * (reversed_mpa / low) ** (1.0 / b)

    @property
    def method(self) -> str:
        if self.tensile_mpa:
            return "stress-life, Goodman mean stress line"
        return "stress-life, Soderberg mean stress line (no tensile strength: the yield strength bounds the mean)"


def fatigue_strength(category: str, tensile_mpa: Optional[float], yield_mpa: Optional[float],
                     endurance_mpa: Optional[float] = None, surface: Optional[str] = None,
                     factor: float = 1.0, reliability: Optional[str] = None, key: str = "") -> FatigueStrength:
    """The S-N line for a material: from ``endurance_mpa`` when given (the fully reversed fatigue strength
    of a polished specimen, e.g. from a data sheet), else the measured value of the material table's alloy
    ``key``, else estimated from the tensile strength by the rule for its ``category``. ``surface``,
    ``reliability`` (percent) and ``factor`` (size, temperature, corrosion, welds) reduce it."""
    if not 0 < factor <= 1:
        raise ToolError("fatigue: factor must be above 0 and at most 1 (it reduces the endurance limit)")
    if surface is not None and surface not in SURFACES:
        raise ToolError("fatigue: surface is one of %s" % ", ".join(SURFACES))
    reliability = str(reliability) if reliability is not None else DEFAULT_RELIABILITY
    if reliability not in hand.RELIABILITY:
        raise ToolError("fatigue: reliability is one of %s (percent)" % ", ".join(RELIABILITIES))
    rule = FATIGUE_RULES.get(category)
    parts: List[str] = []
    knee, limit = (rule.knee, rule.limit) if rule else (GIVEN_RULE.knee, GIVEN_RULE.limit)
    if endurance_mpa is not None:
        if endurance_mpa <= 0:
            raise ToolError("fatigue: endurance_limit_mpa must be positive")
        base = float(endurance_mpa)
        parts.append("given endurance limit %g MPa" % base)
    elif key in hand.PUBLISHED:
        base, source, cycles = hand.PUBLISHED[key]
        knee = cycles or knee
        if rule is None:  # a non-ferrous metal without a rule: its strength keeps falling with the cycles
            limit = False
        parts.append("%g MPa from %s (at %s cycles)" % (base, source, cycles_text(knee)))
    else:
        if rule is None:
            raise ToolError(
                "fatigue: OpenFillet has no endurance limit estimate for this material (%s). Pass "
                "fatigue.endurance_limit_mpa, the fully reversed fatigue strength from its data sheet. Typical: "
                "about half the tensile strength for steels and titanium, 0.4 for cast iron and for aluminium "
                "alloys (at most 130 MPa); plastics and printed parts vary too much for a rule"
                % (category or "no known family"))
        if not tensile_mpa:
            raise ToolError("fatigue: the material has no tensile strength to estimate the endurance limit "
                            "from. Pass tensile_strength_mpa, or fatigue.endurance_limit_mpa")
        base = rule.ratio * tensile_mpa
        capped = rule.cap is not None and base > rule.cap
        if capped:
            base = float(rule.cap)  # type: ignore[arg-type]
        parts.append("%g x tensile strength %g MPa%s (%s, at %s cycles)" % (
            rule.ratio, tensile_mpa, ", capped at %g MPa" % base if capped else "", rule.what, cycles_text(knee)))
    ka = 1.0
    # the surface factors come from wrought metals and grow with the tensile strength; cast iron's graphite
    # flakes are worse than any surface finish, and without a tensile strength there is nothing to scale with
    if tensile_mpa and category in hand.METALS_WITH_SURFACE_DATA:
        chosen = surface or DEFAULT_SURFACE
        ka = surface_factor(chosen, tensile_mpa, category)
        parts.append("x %s for a %s surface" % (_g3(ka), chosen.replace("_", " ")))
    elif surface and surface != "polished":
        parts.append("no surface factor for this material")
    ke = hand.RELIABILITY[reliability]
    if ke != 1.0:
        parts.append("x %s for %s %% reliability" % (_g3(ke), reliability))
    if factor != 1.0:
        parts.append("x %s (given factor)" % _g3(factor))
    endurance = base * ka * ke * factor
    bound = tensile_mpa or yield_mpa
    if not bound:
        raise ToolError("fatigue: a mean stress needs the material's tensile or yield strength. Pass "
                        "tensile_strength_mpa (or yield_strength_mpa)")
    low = hand.life_fraction(tensile_mpa, category) if tensile_mpa else LOW_CYCLE_FRACTION
    return FatigueStrength(endurance, knee, limit, tensile_mpa or None, float(bound), " ".join(parts), low)


def _g3(x: float) -> str:
    return "%.3g" % x


def cycles_text(n: float, digits: int = 3) -> str:
    """1e6 -> '1 million', 5e8 -> '500 million', 20000 -> '20,000' (rounded to ``digits`` figures)."""
    n = float("%.*g" % (digits, n))
    if n >= 1e9:
        return "%g billion" % (n / 1e9)
    if n >= 1e6:
        return "%g million" % (n / 1e6)
    return "{:,}".format(int(n))


def load_text(stress_ratio: float) -> str:
    if stress_ratio == -1:
        return "fully reversed (stress ratio -1): the load swings between the given one and its opposite"
    if stress_ratio == 0:
        return "applied and removed (stress ratio 0)"
    if stress_ratio > 0:
        return "varies between %.3g %% and 100 %% of the given load (stress ratio %g)" % (
            stress_ratio * 100.0, stress_ratio)
    return "swings between the given load and %.3g %% of it reversed (stress ratio %g)" % (
        -stress_ratio * 100.0, stress_ratio)


def cycle_of(stress: float, stress_ratio: float) -> Tuple[float, float]:
    """(amplitude, mean) of a stress that cycles between ``stress`` and ``stress_ratio`` times it."""
    return abs(stress) * (1.0 - stress_ratio) / 2.0, stress * (1.0 + stress_ratio) / 2.0


def utilisation(amplitude: float, mean: float, strength: float, mean_bound: float) -> float:
    """1 / safety factor on the Goodman line: amplitude / fatigue strength + tensile mean / tensile
    strength. A compressive mean stress does not help or hurt here (the conservative usual choice)."""
    return amplitude / strength + max(mean, 0.0) / mean_bound


def reversed_equivalent(amplitude: float, mean: float, mean_bound: float) -> float:
    """The fully reversed amplitude that does the same damage as (amplitude, mean): Goodman."""
    if mean <= 0:
        return amplitude
    if mean >= mean_bound:
        return math.inf
    return amplitude / (1.0 - mean / mean_bound)


def fatigue_point(stress: float, stress_ratio: float, line: FatigueStrength,
                  cycles: Optional[float]) -> Dict[str, Any]:
    """The fatigue numbers of one point whose signed stress is ``stress`` under the analysed load."""
    amplitude, mean = cycle_of(stress, stress_ratio)
    strength = line.at(cycles)
    u = utilisation(amplitude, mean, strength, line.mean_bound_mpa)
    out: Dict[str, Any] = {"stress_amplitude_mpa": amplitude, "mean_stress_mpa": mean,
                           "safety_factor": (1.0 / u) if u > 0 else None}
    life = line.life(reversed_equivalent(amplitude, mean, line.mean_bound_mpa))
    if life is None:
        pass  # no S-N slope to read a finite life from
    elif life == math.inf:
        out["unlimited_life"] = True
    elif life >= MAX_LIFE:
        out["life_cycles_more_than"] = MAX_LIFE
    else:
        out["life_cycles"] = life
    return out


def fatigue_check(signed: Dict[int, float], stress_ratio: float, line: FatigueStrength,
                  cycles: Optional[float] = None,
                  nodes: Optional[Iterable[int]] = None) -> Tuple[Optional[int], Dict[str, Any]]:
    """(the node that fails first, its fatigue numbers) over ``nodes`` (default all).

    ``signed`` is each node's equivalent stress under the analysed load with the sign of its largest
    principal stress: tension positive. Every node has the same stress ratio, so the first to fail is the
    one with the largest utilisation, which a tensile mean stress raises."""
    if not -1.0 <= stress_ratio < 1.0:
        raise ToolError("fatigue: stress_ratio is the smallest load of a cycle divided by the largest, from -1 "
                        "(fully reversed) through 0 (applied and removed) to just below 1; give the load at its "
                        "largest and the ratio for the other end of the cycle")
    if cycles is not None and cycles < 1:
        raise ToolError("fatigue: cycles must be at least 1")
    strength = line.at(cycles)
    worst, top = None, -1.0
    for n in (signed if nodes is None else nodes):
        s = signed.get(n)
        if s is None:
            continue
        amplitude, mean = cycle_of(s, stress_ratio)
        u = utilisation(amplitude, mean, strength, line.mean_bound_mpa)
        if u > top:
            worst, top = n, u
    if worst is None:
        return None, {}
    return worst, fatigue_point(signed[worst], stress_ratio, line, cycles)


def fatigue_verdict(point: Dict[str, Any], line: FatigueStrength, cycles: Optional[float]) -> str:
    """One sentence on a fatigue result, for the summary line."""
    n = point.get("safety_factor")
    goal = "%s cycles" % cycles_text(cycles) if cycles else (
        "an unlimited life" if line.limit else "%s cycles" % cycles_text(line.knee))
    life = point.get("life_cycles")
    # two figures: a fatigue life is known no better than that
    lasts = ("about %s cycles" % cycles_text(life, 2)) if life is not None else None
    if n is None:
        return "no cyclic stress: no fatigue"
    if n < 1.0:
        text = "does not last %s" % goal if cycles or not line.limit else "does not have an unlimited life"
        if lasts:
            text += ": it fails by fatigue after %s" % (
                "fewer than 1,000 cycles" if life <= LOW_CYCLES else lasts)
        else:
            text += ": it fails by fatigue"
        return text
    if n < FATIGUE_MARGIN:
        return ("reaches %s on paper, but with less than the usual margin of %g on stress (fatigue lives "
                "scatter by a factor of ten)" % (goal, FATIGUE_MARGIN))
    return "holds for %s with a margin of %s on stress" % (goal, _g3(n))


FATIGUE_NOTES = (
    "A stress-life estimate from typical material values, not test data: fatigue lives scatter by a factor of "
    "ten, so keep a margin of 1.5 or more on stress. Every stress is taken to cycle in step with the load; loads "
    "that vary out of step, welds, corrosion, fretting and printed layers are not covered.",
)


# ----------------------------------------------------------------------
# mesh convergence
# ----------------------------------------------------------------------

CONVERGENCE_RATIO = 1.5  # the check's mesh has elements this many times smaller
CONVERGED = 5.0  # percent: a peak that changes less is mesh-independent
NEARLY = 15.0  # percent: more than this is a singularity or a mesh far too coarse


def change_percent(coarse: float, fine: float) -> Optional[float]:
    if coarse <= 0:
        return None
    return (fine - coarse) / coarse * 100.0


def convergence(coarse_stress: float, fine_stress: float, coarse_disp: float, fine_disp: float,
                ratio: float, away: bool, place: str = "the supports") -> Dict[str, Any]:
    """Compare a result with the same analysis on a mesh with elements ``ratio`` times smaller.

    ``away`` says the stresses compared are the peaks away from the supports (the peak itself sat on a
    clamp's edge, which never converges); ``place`` names what they are away from."""
    ds = change_percent(coarse_stress, fine_stress)
    dd = change_percent(coarse_disp, fine_disp)
    out: Dict[str, Any] = {}
    if ds is not None:
        out["stress_change_percent"] = round(ds, 1) + 0.0  # + 0.0: never -0.0
    if dd is not None:
        out["displacement_change_percent"] = round(dd, 1) + 0.0
    what = "peak stress away from %s" % place if away else "peak stress"
    out["compared"] = what
    if ds is None:
        out["verdict"] = "not checked: no stress to compare"
        return out
    size = abs(ds)
    how = "%s by %.1f %%" % ("rose" if ds > 0 else "fell", size) if size >= 0.05 else "changed by less than 0.1 %"
    if size <= CONVERGED:
        out["converged"] = True
        out["verdict"] = ("converged: with elements %g times smaller the %s %s, so it does not depend on the mesh"
                          % (ratio, what, how))
    elif size <= NEARLY:
        out["converged"] = False
        out["verdict"] = ("nearly converged: with elements %g times smaller the %s %s. Refine the mesh where the "
                          "stress peaks (refine_faces) if the number decides something" % (ratio, what, how))
    else:
        out["converged"] = False
        out["verdict"] = ("not converged: with elements %g times smaller the %s %s. A peak at a sharp inside "
                          "corner or at the edge of a support changes with every refinement and never settles "
                          "(a singularity): round the corner as the real part is, or read the stress a little "
                          "away from it. Otherwise refine the mesh there (refine_faces) and check again"
                          % (ratio, what, how))
    return out


def at_sharp_corner(result: Dict[str, Any], faces: Sequence[str]) -> Dict[str, Any]:
    """A convergence result for a peak at a sharp inside corner: whatever the two meshes say, it never
    settles there, so a small change between them is a coincidence."""
    out = dict(result)
    out["converged"] = False
    change = out.get("stress_change_percent")
    out["verdict"] = ("not converged: the peak stress is at the sharp inside corner between %s, where it is "
                      "unlimited in theory and changes with every mesh%s. Model the fillet the real part has "
                      "there and check again; the displacement is not affected"
                      % (" and ".join(faces), " (by %.1f %% here)" % abs(change) if change is not None else ""))
    return out


def peaks(von_mises: Dict[int, float], displacement: Dict[int, Sequence[float]],
          near_support: Callable[[int], bool]) -> Dict[str, Any]:
    """What a convergence check compares: the peak von Mises stress, whether it is at a support, the
    peak away from the supports and the largest displacement."""
    peak = max(von_mises, key=lambda n: von_mises[n])
    away = [n for n in von_mises if not near_support(n)]
    far = max(away, key=lambda n: von_mises[n]) if away else None
    disp = max((math.sqrt(u[0] * u[0] + u[1] * u[1] + u[2] * u[2]) for u in displacement.values()), default=0.0)
    return {"stress": von_mises[peak], "at_support": near_support(peak),
            "stress_away": von_mises[far] if far is not None else None, "displacement": disp}
