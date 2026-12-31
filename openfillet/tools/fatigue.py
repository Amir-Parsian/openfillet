"""``fatigue_check``: will a metal part survive a load that repeats, by the stress-life method.

Pure arithmetic; FreeCAD is only touched to read a stored analyze_stress result. The user guide is
docs/engineering.md ("Fatigue"). The method is the one of Shigley's Mechanical Engineering Design (9th
edition, chapters 6 and 7) with the non-ferrous estimates of Norton's Machine Design (chapter 6):

* the specimen's endurance limit Se' from the tensile strength Rm: 0.5 Rm up to 700 MPa for steels, 0.4 Rm
  up to 160 MPa for cast irons; aluminium and copper alloys have no endurance limit, their fatigue
  strength at 5e8 cycles is 0.4 Rm up to 130 and 100 MPa. Measured values replace the estimate for the
  alloys in PUBLISHED;
* the part's endurance limit Se = ka kb ke Se' (Marin): surface ka = a Rm^b (Shigley table 6-2), size
  kb = 1.24 d^-0.107 up to 51 mm and 1.51 d^-0.157 up to 254 mm (eq. 6-20; 0.37 d for a round bar that
  bends without rotating), reliability ke (table 6-5);
* notches: the fatigue factor Kf = 1 + q (Kt - 1), with Neuber's notch sensitivity q = 1 / (1 + sqrt(a / r))
  for steels (eq. 6-35) and Peterson's q = 1 / (1 + 0.51 mm / r) for aluminium alloys. Kt of a shoulder
  fillet comes from curve fits to Peterson's charts, Kt = A (r/d)^b for each D/d (Norton, appendix C);
  keyways and retaining ring grooves use Shigley's table 7-1;
* combined loads as von Mises stresses of the alternating and the mean parts, each stress with its own
  fatigue factor, the alternating axial stress divided by 0.85 (eq. 6-55 and 6-56);
* mean stress by the modified Goodman line (or Gerber, Soderberg, ASME elliptic), and a check against
  yielding on the first cycle (Langer);
* life from the S-N line through f Rm at 1e3 cycles and Se at the knee (eq. 6-14 to 6-16), f = 0.9 up to
  Rm = 483 MPa and 1.06 - 2.8e-3 Rm + 6.9e-6 Rm^2 (Rm in kpsi) above;
* loads of several sizes by Miner's rule: the damage is the sum of cycles over life for each block.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import materials as mat
from .fc import r
from .registry import ToolError, ToolRegistry, array, boolean, enum, num, object_schema, string

KPSI = 6.894757  # MPa
INCH = 25.4  # mm

# --------------------------------------------------------------------------------------------
# materials
# --------------------------------------------------------------------------------------------

# material category: (Se' / Rm, the most Se' is in MPa, the cycles it is for, a true endurance limit, in words)
ENDURANCE_RULES: Dict[str, Tuple[float, Optional[float], float, bool, str]] = {
    "steel": (0.5, 700.0, 1e6, True, "0.5 Rm, at most 700 MPa (steels)"),
    "stainless steel": (0.5, 700.0, 1e6, True, "0.5 Rm, at most 700 MPa (steels)"),
    "cast iron": (0.4, 160.0, 1e6, True, "0.4 Rm, at most 160 MPa (cast irons)"),
    "titanium": (0.5, None, 1e7, True, "0.5 Rm (titanium alloys)"),
    "aluminium": (0.4, 130.0, 5e8, False, "0.4 Rm, at most 130 MPa (aluminium alloys)"),
    "copper alloy": (0.4, 100.0, 5e8, False, "0.4 Rm, at most 100 MPa (copper alloys)"),
}
# measured fatigue strengths of the material library's alloys, used instead of the estimate:
# key: (fully reversed strength of a polished specimen in MPa, where it is from, the cycles it is for or
# None for a fatigue limit, which has no cycle count)
PUBLISHED: Dict[str, Tuple[float, str, Optional[float]]] = {
    m.key: (float(m.fatigue_strength_mpa), m.fatigue_basis or "the material library", m.fatigue_cycles)
    for m in mat.MATERIALS if m.fatigue_strength_mpa}
KINDS_OF_METAL = "steel, stainless steel, cast iron, aluminium, titanium, brass or copper"
RULE_FAMILIES = "steels, cast irons, titanium, aluminium and copper alloys"


def fatigue_material(name: Optional[str] = None, tensile: Optional[float] = None, yield_: Optional[float] = None,
                     endurance: Optional[float] = None) -> Dict[str, Any]:
    """Rm, yield and the polished specimen's endurance limit Se' (all MPa) of a material, with where Se' is
    from, the cycles it holds for (``knee``) and whether the S-N line is flat beyond them (``limit``)."""
    for value, what in ((tensile, "tensile_strength_mpa"), (yield_, "yield_mpa"), (endurance, "endurance_limit_mpa")):
        if value is not None and float(value) <= 0:
            raise ToolError("%s must be positive" % what)
    try:
        found = mat.find_material(name or "steel", library=None)
    except ToolError:
        raise ToolError("%s is not in the material table. Name the kind of metal (%s) and give its "
                        "tensile_strength_mpa and yield_mpa" % (name, KINDS_OF_METAL))
    m = found.material
    key, category = (m.key, m.category) if m is not None else ("", "")
    rm = float(tensile) if tensile else (m.tensile_strength_mpa if m is not None else None)
    if not rm:
        raise ToolError("no tensile strength for %s here; give tensile_strength_mpa" % found.name)
    if yield_:
        sy: Optional[float] = float(yield_)
    else:  # the table's yield belongs to the table's tensile strength
        sy = m.yield_strength_mpa if m is not None and not tensile else None
    rule = ENDURANCE_RULES.get(category)
    label = "%s with a tensile strength of %g MPa" % (category or found.name, rm) if tensile else found.name
    out: Dict[str, Any] = {"name": label, "category": category, "tensile": rm, "yield": sy,
                           "knee": rule[2] if rule else 1e6, "limit": rule[3] if rule else True}
    if endurance:
        out["specimen"], out["basis"] = float(endurance), "given"
    elif key in PUBLISHED and not tensile:
        out["specimen"], out["basis"], cycles = PUBLISHED[key]
        if cycles:
            out["knee"] = cycles
        if not rule:  # a non-ferrous metal without a rule: its strength keeps falling with the cycles
            out["limit"] = False
    elif rule:
        out["specimen"] = min(rule[0] * rm, rule[1]) if rule[1] else rule[0] * rm
        out["basis"] = rule[4]
    else:
        plastics = (" The fatigue of plastics depends on the frequency, the temperature and, for printed parts, "
                    "the layers.") if category in ("plastic", "elastomer", "composite") else ""
        raise ToolError(
            "there is no endurance limit estimate for %s (%s): the rules here are for %s.%s With a measured "
            "value, give endurance_limit_mpa" % (found.name, category or "unknown kind", RULE_FAMILIES, plastics))
    if out["specimen"] >= rm:
        raise ToolError("the endurance limit must be below the tensile strength (%s MPa)" % r(rm, 1))
    notes = [] if tensile else [n for n in (found.assumption, m.note if m is not None else None) if n]
    if tensile and not yield_:
        notes.append("no yield strength for this tensile strength: give yield_mpa for the first-cycle yield check")
    if notes:
        out["notes"] = notes
    return out


# --------------------------------------------------------------------------------------------
# endurance limit of the part (Marin factors)
# --------------------------------------------------------------------------------------------

# surface finish: ka = a Rm^b, Rm in MPa (Shigley table 6-2)
SURFACES: Dict[str, Optional[Tuple[float, float]]] = {
    "polished": None, "ground": (1.58, -0.085), "machined": (4.51, -0.265), "hot_rolled": (57.7, -0.718),
    "forged": (272.0, -0.995),
}
RELIABILITY = {"50": 1.0, "90": 0.897, "95": 0.868, "99": 0.814, "99.9": 0.753, "99.99": 0.702}  # table 6-5
METALS_WITH_SURFACE_DATA = ("steel", "stainless steel", "titanium", "aluminium", "copper alloy")
NOT_ROTATING = 0.370  # equivalent diameter of a round bar that bends without rotating (eq. 6-24)


def surface_factor(surface: str, tensile: float, category: str = "steel") -> float:
    if surface not in SURFACES:
        raise ToolError("surface is one of %s" % ", ".join(SURFACES))
    ab = SURFACES[surface]
    if ab is None or category not in METALS_WITH_SURFACE_DATA:
        return 1.0  # cast iron's own flaws outweigh its surface; no data for other materials
    return min(1.0, ab[0] * tensile ** ab[1])


def size_factor(diameter: Optional[float]) -> float:
    """kb for bending and torsion of a round section ``diameter`` mm across (1 for axial loads)."""
    if not diameter or diameter <= 2.79:
        return 1.0
    if diameter <= 51.0:
        return 1.24 * diameter ** -0.107
    if diameter <= 254.0:
        return 1.51 * diameter ** -0.157
    return 0.6


def life_fraction(tensile: float, category: str = "steel") -> float:
    """f: the fatigue strength at 1000 cycles as a fraction of Rm (Shigley figure 6-18)."""
    s = min(tensile / KPSI, 200.0)
    if s <= 70.0 or category not in ("steel", "stainless steel"):
        return 0.9
    return 1.06 - 2.8e-3 * s + 6.9e-6 * s * s


# --------------------------------------------------------------------------------------------
# notches
# --------------------------------------------------------------------------------------------

# Stepped round bar with a shoulder fillet: Kt = A (r/d)^b for each D/d (Norton appendix C, fits to
# Peterson's charts). Rows are (D/d, A, b), by rising D/d.
SHOULDER_KT: Dict[str, Tuple[Tuple[float, float, float], ...]] = {
    "bending": ((1.01, 0.91938, -0.17032), (1.02, 0.96048, -0.17711), (1.03, 0.98061, -0.18381),
                (1.05, 0.98137, -0.19653), (1.07, 0.97527, -0.20958), (1.10, 0.95120, -0.23757),
                (1.20, 0.97098, -0.21796), (1.50, 0.93836, -0.25759), (2.00, 0.90879, -0.28598),
                (3.00, 0.89334, -0.30860), (6.00, 0.87868, -0.33243)),
    "torsion": ((1.09, 0.90337, -0.12692), (1.20, 0.83425, -0.21649), (1.33, 0.84897, -0.23161),
                (2.00, 0.86331, -0.23865)),
    "axial": ((1.01, 0.98413, -0.10474), (1.02, 1.01220, -0.12474), (1.05, 1.00480, -0.17076),
              (1.07, 0.98498, -0.19548), (1.10, 0.98450, -0.20818), (1.15, 0.98084, -0.22485),
              (1.20, 0.96272, -0.25527), (1.30, 0.99682, -0.25751), (1.50, 0.99957, -0.28221),
              (2.00, 1.01470, -0.30035)),
}
SHOULDER_R_D = (0.01, 0.3)  # the charts' range of r/d
# (Kt bending, Kts torsion, Kt axial), Shigley table 7-1
NOTCH_KT = {"keyway": (2.14, 3.0, 2.14), "retaining_ring_groove": (5.0, 3.0, 5.0)}
KEYWAY_R_D = 0.02  # the end-milled keyseat of table 7-1 has r/d = 0.02
NOTCHES = ("shoulder", "keyway", "retaining_ring_groove")
PETERSON_ALUMINIUM = 0.51  # mm, Peterson's material constant of aluminium alloys
CAST_IRON_Q = 0.2  # Shigley: for every grade of cast iron


def shoulder_kt(load: str, small_diameter: float, large_diameter: float, radius: float) -> float:
    """Kt of a shoulder fillet of ``radius`` between two diameters of a round bar, on the small diameter's
    nominal stress; ``load`` is bending, torsion or axial."""
    d, D, rad = float(small_diameter), float(large_diameter), float(radius)
    if not D > d > 0 or rad <= 0:
        raise ToolError("a shoulder needs shoulder_diameter larger than diameter, and a notch_radius")
    if rad > (D - d) / 2.0 + 1e-9:
        raise ToolError("a fillet of %s mm does not fit a shoulder %s mm high" % (r(rad, 3), r((D - d) / 2.0, 3)))
    rows = SHOULDER_KT[load]
    rd = min(max(rad / d, SHOULDER_R_D[0]), SHOULDER_R_D[1])
    ratio = D / d
    kts = [max(1.0, a * rd ** b) for _, a, b in rows]
    if ratio <= rows[0][0]:  # towards a plain bar
        return 1.0 + (kts[0] - 1.0) * (ratio - 1.0) / (rows[0][0] - 1.0)
    for i in range(1, len(rows)):
        if ratio <= rows[i][0]:
            t = (ratio - rows[i - 1][0]) / (rows[i][0] - rows[i - 1][0])
            return kts[i - 1] + t * (kts[i] - kts[i - 1])
    return kts[-1]


def notch_sensitivity(radius: Optional[float], tensile: float, category: str, torsion: bool = False) -> float:
    """q of a notch with root ``radius`` (mm); 1 (the full Kt) where nothing better is known."""
    if category == "cast iron":
        return CAST_IRON_Q
    if not radius or radius <= 0:
        return 1.0
    if category in ("steel", "stainless steel"):
        s = min(max(tensile / KPSI, 50.0), 220.0 if torsion else 250.0)
        if torsion:
            root_a = 0.190 - 2.51e-3 * s + 1.35e-5 * s * s - 2.67e-8 * s ** 3
        else:
            root_a = 0.246 - 3.08e-3 * s + 1.51e-5 * s * s - 2.67e-8 * s ** 3
        return 1.0 / (1.0 + max(root_a, 0.0) * math.sqrt(INCH) / math.sqrt(radius))
    if category == "aluminium":
        return 1.0 / (1.0 + PETERSON_ALUMINIUM / radius)
    return 1.0


def notch_factors(category: str, tensile: float, notch: Optional[str] = None, diameter: Optional[float] = None,
                  shoulder_diameter: Optional[float] = None, radius: Optional[float] = None,
                  kt: Optional[float] = None, kts: Optional[float] = None) -> Dict[str, Any]:
    """Kt and the fatigue factor Kf for bending, axial load and torsion, from a named notch or given values."""
    if notch and notch not in NOTCHES:
        raise ToolError("notch is one of %s; for others give kt (and kts for torsion)" % ", ".join(NOTCHES))
    for value, what in ((kt, "kt"), (kts, "kts")):
        if value is not None and float(value) < 1:
            raise ToolError("%s is 1 or more (1: no notch)" % what)
    theory = {"bending": 1.0, "axial": 1.0, "torsion": 1.0}
    rad = float(radius) if radius else None
    out: Dict[str, Any] = {}
    if notch:
        if not diameter:
            raise ToolError("a %s is a notch in a round shaft: give diameter" % notch)
        out["kind"] = notch
        if notch == "shoulder":
            if not shoulder_diameter or not rad:
                raise ToolError("a shoulder needs shoulder_diameter (the larger one) and notch_radius (its fillet)")
            theory = {k: shoulder_kt(k, diameter, shoulder_diameter, rad) for k in theory}
            if not SHOULDER_R_D[0] <= rad / diameter <= SHOULDER_R_D[1]:
                out["note"] = ("the charts cover fillet radii of %g to %g of the diameter; Kt is taken at that limit"
                               % SHOULDER_R_D)
        else:
            theory = dict(zip(("bending", "torsion", "axial"), NOTCH_KT[notch]))
            if notch == "keyway" and not rad:
                rad = KEYWAY_R_D * diameter
            elif not rad:
                out["note"] = "no notch_radius: the full Kt is used (notch sensitivity 1)"
    if kt is not None:
        theory["bending"] = theory["axial"] = float(kt)
        if kts is None and not notch:
            theory["torsion"] = float(kt)
    if kts is not None:
        theory["torsion"] = float(kts)
    q = notch_sensitivity(rad, tensile, category)
    qs = notch_sensitivity(rad, tensile, category, torsion=True)
    out.update({"kt": theory, "q": q, "q_torsion": qs,
                "kf": {k: 1.0 + (qs if k == "torsion" else q) * (v - 1.0) for k, v in theory.items()}})
    if rad:
        out["radius"] = rad
    return out


# --------------------------------------------------------------------------------------------
# mean stress, life and damage
# --------------------------------------------------------------------------------------------

CRITERIA = ("goodman", "gerber", "soderberg", "asme_elliptic")
LOW_CYCLE = 1e3


def safety_factor(alt: float, mean: float, strength: float, tensile: float, yield_: Optional[float],
                  criterion: str = "goodman") -> float:
    """Fatigue safety factor of an alternating and a mean stress against a fatigue ``strength`` (the
    endurance limit, or the strength at some number of cycles). A compressive mean stress counts as none."""
    mean = max(mean, 0.0)
    if alt <= 0 and mean <= 0:
        return math.inf
    if criterion in ("soderberg", "asme_elliptic") and not yield_:
        raise ToolError("the %s criterion needs a yield strength: give yield_mpa" % criterion)
    if criterion == "goodman":
        return 1.0 / (alt / strength + mean / tensile)
    if criterion == "soderberg":
        return 1.0 / (alt / strength + mean / yield_)
    if criterion == "asme_elliptic":
        return 1.0 / math.sqrt((alt / strength) ** 2 + (mean / yield_) ** 2)
    if criterion == "gerber":
        if mean <= 0:
            return strength / alt
        if alt <= 0:
            return tensile / mean
        return 0.5 * (tensile / mean) ** 2 * (alt / strength) * (
            -1.0 + math.sqrt(1.0 + (2.0 * mean * strength / (tensile * alt)) ** 2))
    raise ToolError("criterion is one of %s" % ", ".join(CRITERIA))


def reversed_stress(alt: float, mean: float, tensile: float, yield_: Optional[float],
                    criterion: str = "goodman") -> float:
    """The fully reversed stress that does the same damage as ``alt`` on top of ``mean`` (infinite when the
    mean stress alone breaks or yields the part)."""
    mean = max(mean, 0.0)
    if criterion in ("soderberg", "asme_elliptic") and not yield_:
        raise ToolError("the %s criterion needs a yield strength: give yield_mpa" % criterion)
    x = mean / (tensile if criterion in ("goodman", "gerber") else yield_)  # type: ignore[operator]
    if x >= 1.0:
        return math.inf
    if criterion == "goodman" or criterion == "soderberg":
        return alt / (1.0 - x)
    if criterion == "gerber":
        return alt / (1.0 - x * x)
    if criterion == "asme_elliptic":
        return alt / math.sqrt(1.0 - x * x)
    raise ToolError("criterion is one of %s" % ", ".join(CRITERIA))


class SNLine:
    """S = a N^b through f Rm at 1000 cycles and the endurance limit Se at ``knee`` cycles; flat beyond the
    knee when the material has a true endurance ``limit``."""

    def __init__(self, tensile: float, endurance: float, knee: float, limit: bool, f: float = 0.9) -> None:
        self.top, self.endurance, self.knee, self.limit = f * tensile, endurance, knee, limit
        if endurance >= self.top:
            raise ToolError("the endurance limit (%s MPa) must be below the strength at 1000 cycles (%s MPa)"
                            % (r(endurance, 1), r(self.top, 1)))
        self.b = math.log10(endurance / self.top) / math.log10(knee / LOW_CYCLE)
        self.a = self.top / LOW_CYCLE ** self.b

    def strength(self, cycles: float) -> float:
        """Fatigue strength (MPa) at a number of cycles."""
        if cycles <= LOW_CYCLE:
            return self.top
        if cycles >= self.knee and self.limit:
            return self.endurance
        return self.a * cycles ** self.b

    def life(self, stress: float) -> float:
        """Cycles to failure under a fully reversed stress (infinite at or below a true endurance limit)."""
        if stress <= 0 or (self.limit and stress <= self.endurance):
            return math.inf
        if math.isinf(stress):
            return 0.0
        return (stress / self.a) ** (1.0 / self.b)


def miner(blocks: Sequence[Dict[str, Any]], alt: float, mean: float, line: SNLine, tensile: float,
          yield_: Optional[float], criterion: str) -> Dict[str, Any]:
    """Miner's rule over blocks of {"factor": on every load, "cycles": how many}."""
    if not blocks:
        raise ToolError("give the blocks of the load spectrum")
    rows: List[Dict[str, Any]] = []
    total = 0.0
    for i, block in enumerate(blocks):
        factor, n = float(block.get("factor", 1.0)), float(block.get("cycles") or 0.0)
        if factor < 0 or n <= 0:
            raise ToolError("block %d: factor must not be negative and cycles must be positive" % (i + 1))
        life = line.life(reversed_stress(factor * alt, factor * mean, tensile, yield_, criterion))
        share = math.inf if life <= 0 else n / life
        total += share
        rows.append({"factor": factor, "cycles": n, "life_cycles": _cycles(life), "damage": _damage(share)})
    out: Dict[str, Any] = {"blocks": rows, "damage": _damage(total), "ok": total <= 1.0, "rule": "Miner"}
    if 0 < total < math.inf:
        out["repeats_to_failure"] = _sig(1.0 / total)
    return out


def _sig(x: float, digits: int = 3) -> float:
    if x == 0 or math.isinf(x):
        return x
    return float("%.*g" % (digits, x))


def _cycles(n: float) -> Optional[float]:
    """Cycles for a result: None for an infinite life."""
    return None if math.isinf(n) else _sig(n)


def _damage(x: float) -> Any:
    return "fails" if math.isinf(x) else _sig(x)


# --------------------------------------------------------------------------------------------
# the check
# --------------------------------------------------------------------------------------------

AXIAL = 0.85  # load factor of axial loads, applied to the alternating axial stress
LOAD_TYPES = ("bending", "axial")
STRESS_RATIO_HELP = ("stress_ratio is the smallest stress of the cycle over the largest: 0 when the load is applied "
                     "and removed, -1 when it reverses fully, 0.5 when it varies between half and full")


def _pair(a: Dict[str, Any], mean_key: str, alt_key: str) -> Tuple[float, float]:
    return float(a.get(mean_key) or 0.0), abs(float(a.get(alt_key) or 0.0))


def _section(d: float, di: float) -> Tuple[float, float]:
    """(section modulus mm^3, area mm^2) of a round bar."""
    return math.pi * (d ** 4 - di ** 4) / (32.0 * d), math.pi * (d * d - di * di) / 4.0


def _shaft_stresses(d: float, di: float, loads: Dict[str, Tuple[float, float]]) -> Dict[str, Tuple[float, float]]:
    """Nominal (mean, alternating) stresses in MPa from (mean, alternating) loads in N·m and N."""
    z, area = _section(d, di)
    return {"bending": tuple(1000.0 * m / z for m in loads["bending"]),  # type: ignore[dict-item]
            "torsion": tuple(1000.0 * t / (2.0 * z) for t in loads["torsion"]),  # type: ignore[dict-item]
            "axial": tuple(f / area for f in loads["axial"])}  # type: ignore[dict-item]


def _combine(stresses: Dict[str, Tuple[float, float]], kf: Dict[str, float],
             axial: float = AXIAL) -> Tuple[float, float]:
    """Von Mises (alternating, mean) stress with the fatigue factors, the alternating axial stress divided by
    ``axial``; the mean is negative when it is purely compressive."""
    (bm, ba), (tm, ta), (am, aa) = stresses["bending"], stresses["torsion"], stresses["axial"]
    alt = math.sqrt((kf["bending"] * ba + kf["axial"] * aa / axial) ** 2 + 3.0 * (kf["torsion"] * ta) ** 2)
    normal = kf["bending"] * bm + kf["axial"] * am
    mean = math.sqrt(normal ** 2 + 3.0 * (kf["torsion"] * tm) ** 2)
    if normal < 0 and tm == 0:
        mean = normal
    return alt, mean


def _yields(stresses: Dict[str, Tuple[float, float]], kf: Dict[str, float], yield_: float) -> float:
    """Safety factor against yielding on the first cycle (Langer): yield over the largest von Mises stress,
    taken as the sum of the alternating and the mean one."""
    alt, mean = _combine(stresses, kf, 1.0)
    return yield_ / (alt + abs(mean))


def fatigue_check(a: Dict[str, Any], fea: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The whole check from the tool's arguments; ``fea`` is a stored analyze_stress result to take the
    largest stress from."""
    criterion = a.get("criterion") or "goodman"
    if criterion not in CRITERIA:
        raise ToolError("criterion is one of %s" % ", ".join(CRITERIA))
    reliability = str(a.get("reliability") or "90")
    if reliability not in RELIABILITY:
        raise ToolError("reliability is one of %s percent" % ", ".join(RELIABILITY))
    surface = a.get("surface") or "machined"
    required = float(a.get("required_safety") or 1.5)
    load_type = a.get("load_type") or "bending"
    if load_type not in LOAD_TYPES:
        raise ToolError("load_type is one of %s" % ", ".join(LOAD_TYPES))
    target = a.get("cycles")
    if target is not None and float(target) <= 0:
        raise ToolError("cycles must be positive")
    d = float(a["diameter"]) if a.get("diameter") else None
    di = float(a.get("bore") or 0.0)
    if d is not None and not d > di >= 0:
        raise ToolError("the diameter must be larger than the bore")
    warnings: List[str] = []
    notes: List[str] = []

    shaft_keys = ("bending_nm", "bending_alt_nm", "torque_nm", "torque_alt_nm", "axial_n", "axial_alt_n")
    stress_keys = ("stress_alt_mpa", "stress_mean_mpa", "stress_max_mpa", "shear_alt_mpa", "shear_mean_mpa")
    by_loads = any(a.get(k) for k in shaft_keys)
    by_stress = any(a.get(k) is not None for k in stress_keys)
    if sum((by_loads, by_stress, fea is not None)) > 1:
        raise ToolError("give the loads on a round shaft (diameter with bending_nm, torque_nm, axial_n), or the "
                        "stresses (stress_alt_mpa, stress_max_mpa, shear_alt_mpa), or object: not several of these")

    material_name, yield_ = a.get("material"), a.get("yield_mpa")
    if fea is not None:
        material_name = material_name or (fea.get("material") or {}).get("name")
        if yield_ is None and not a.get("material") and not a.get("tensile_strength_mpa"):
            yield_ = (fea.get("safety") or {}).get("yield_strength_mpa")
    m = fatigue_material(material_name, a.get("tensile_strength_mpa"), yield_, a.get("endurance_limit_mpa"))
    rm, sy, category = m["tensile"], m["yield"], m["category"]
    notes.extend(m.get("notes", []))

    # grey iron hardly feels a notch (q = 0.2); ductile iron, the cast iron with a yield strength, is not
    # covered by that rule and gets the full Kt
    notch = notch_factors("ductile iron" if category == "cast iron" and sy else category, rm, a.get("notch"), d,
                          a.get("shoulder_diameter"), a.get("notch_radius"), a.get("kt"), a.get("kts"))
    kf = notch["kf"]
    out: Dict[str, Any] = {"material": m["name"], "tensile_strength_mpa": r(rm, 1)}
    if sy:
        out["yield_strength_mpa"] = r(sy, 1)

    # --- the alternating and mean stress -----------------------------------------------------------
    loads: Optional[Dict[str, Tuple[float, float]]] = None
    rotating = False
    size: Optional[float] = d
    if by_loads:
        if d is None:
            raise ToolError("loads need the shaft's diameter; for another section give the stresses instead")
        rotating = a.get("rotating", True) is not False
        bm, ba = _pair(a, "bending_nm", "bending_alt_nm")
        if rotating:  # a moment fixed in space reverses in the shaft on every turn
            bm, ba = 0.0, abs(bm) + ba
        tm, ta = _pair(a, "torque_nm", "torque_alt_nm")
        loads = {"bending": (abs(bm), ba), "torsion": (abs(tm), ta), "axial": _pair(a, "axial_n", "axial_alt_n")}
        nominal = _shaft_stresses(d, di, loads)
        out["rotating"] = rotating
        if not (loads["bending"][1] or loads["torsion"][1]):
            size = None  # axial load only: no size effect
        elif not rotating and loads["bending"][1]:
            size = NOT_ROTATING * d
    else:
        if fea is not None:
            if (fea.get("plasticity") or {}).get("yielded"):
                # the stored stress is that of the yielded part, capped near the yield strength
                raise ToolError("the part's stress analysis let the material yield (plasticity), so its stress "
                                "says nothing about a load that repeats: a part that yields under its load is "
                                "outside a stress-life check. Run analyze_stress without plasticity for the "
                                "fatigue check, or make the part stronger first")
            stress = fea.get("stress") or {}
            peak = stress.get("max_von_mises_mpa")
            if not peak:
                raise ToolError("the object has no static stress analysis; run analyze_stress with its loads first")
            a = dict(a, stress_max_mpa=peak)
            out["from_analysis"] = {"max_von_mises_mpa": peak}
            for key in ("faces", "nearest_faces", "location_mm"):
                if stress.get(key):
                    out["from_analysis"][key] = stress[key]
            if stress.get("at_support") and stress.get("away_from_supports"):
                away = stress["away_from_supports"]["max_von_mises_mpa"]
                notes.append("the largest stress is at a fixed face, often an artefact of the ideal clamp; away from "
                             "the supports it is %s MPa (to check that instead, pass it as stress_max_mpa)" % away)
            if fea.get("stale"):
                warnings.append("the part has changed since the stress analysis; run analyze_stress again")
            if stress.get("mostly") == "compression":
                notes.append("the largest stress is mostly compressive; it is counted as tension here, which is safe")
            notes.append("the analysis already has the part's stress concentrations in its mesh: no kt is needed, "
                         "but a coarse mesh underestimates the peak at a notch")
        if a.get("stress_max_mpa") is not None:
            if a.get("stress_alt_mpa") is not None or a.get("stress_mean_mpa") is not None:
                raise ToolError("give stress_max_mpa with stress_ratio, or stress_alt_mpa with stress_mean_mpa")
            if a.get("stress_ratio") is None:
                raise ToolError("give stress_ratio with %s: %s" % ("object" if fea is not None else "stress_max_mpa",
                                                                   STRESS_RATIO_HELP))
            top, ratio = float(a["stress_max_mpa"]), float(a["stress_ratio"])
            if top <= 0 or not -1.0 <= ratio <= 1.0:
                raise ToolError("stress_max_mpa is the largest tensile stress of the cycle (positive), and "
                                "stress_ratio is between -1 and 1. %s" % STRESS_RATIO_HELP)
            pair = ((1.0 + ratio) / 2.0 * top, (1.0 - ratio) / 2.0 * top)
            out["stress_ratio"] = ratio
        else:
            pair = _pair(a, "stress_mean_mpa", "stress_alt_mpa")
        zero = (0.0, 0.0)
        shear = _pair(a, "shear_mean_mpa", "shear_alt_mpa")
        nominal = {"bending": zero if load_type == "axial" else pair, "axial": pair if load_type == "axial" else zero,
                   "torsion": (abs(shear[0]), shear[1])}
        if load_type == "axial" and not shear[1]:
            size = None
    alt, mean = _combine(nominal, kf)
    if alt <= 0 and mean == 0:
        raise ToolError("give the loads on a round shaft (diameter with bending_nm, torque_nm, axial_n), the "
                        "stresses (stress_alt_mpa, or stress_max_mpa with stress_ratio), or an object that "
                        "analyze_stress has analysed")
    if alt <= 0:
        warnings.append("nothing alternates: this is a static load, so fatigue does not decide; check it against "
                        "yield (shaft_check, beam_calc or analyze_stress)")

    # --- the endurance limit of the part -----------------------------------------------------------
    ka, kb, ke = surface_factor(surface, rm, category), size_factor(size), RELIABILITY[reliability]
    se = ka * kb * ke * m["specimen"]
    line = SNLine(rm, se, m["knee"], m["limit"], life_fraction(rm, category))
    factors: Dict[str, Any] = {"surface": r(ka, 3), "size": r(kb, 3), "reliability": ke}
    endurance: Dict[str, Any] = {
        "specimen_mpa": r(m["specimen"], 1), "from": m["basis"], "surface": surface,
        "reliability_percent": float(reliability), "factors": factors, "part_mpa": r(se, 1),
    }
    if not m["limit"]:
        endurance["at_cycles"] = m["knee"]
        notes.append("%s has no endurance limit: its fatigue strength keeps falling, so every load has a finite "
                     "life. The strength here is the one at %g cycles" % (m["name"], m["knee"]))
    if size is None and d is None and load_type != "axial":
        notes.append("no diameter: no size effect is counted (size factor 1); parts over 8 mm across are weaker")
    elif size and size > 254.0:
        notes.append("over 254 mm the size factor is taken as 0.6")
    if nominal["axial"][1]:
        factors["axial_load"] = AXIAL
    if surface != "polished" and category not in METALS_WITH_SURFACE_DATA:
        notes.append("no surface factor for %s (the data are for wrought metals)" % (category or "this material"))
    out["endurance_limit"] = endurance

    if any(v > 1.0 for v in notch["kt"].values()):
        shown = [k for k in ("bending", "axial", "torsion") if nominal[k] != (0.0, 0.0)] or ["bending"]
        rep: Dict[str, Any] = {"kt": {k: r(notch["kt"][k], 3) for k in shown}}
        if shown != ["torsion"]:
            rep["notch_sensitivity"] = r(notch["q"], 3)
        if "torsion" in shown:
            rep["notch_sensitivity_torsion"] = r(notch["q_torsion"], 3)
        rep["kf"] = {k: r(kf[k], 3) for k in shown}
        for key in ("kind", "radius", "note"):
            if key in notch:
                rep[key] = r(notch[key], 4) if key == "radius" else notch[key]
        out["notch"] = rep

    out["nominal_stress_mpa"] = {k: {"mean": r(v[0], 2), "alternating": r(v[1], 2)}
                                 for k, v in nominal.items() if v != (0.0, 0.0)}
    out["alternating_stress_mpa"], out["mean_stress_mpa"] = r(alt, 2), r(mean, 2)
    if mean < 0:
        notes.append("the mean stress is compressive: it is counted as zero (it does not shorten the life)")

    # --- safety factor, life, damage ---------------------------------------------------------------
    out["criterion"] = criterion
    if target is not None:
        strength, at = line.strength(float(target)), float(target)
    else:
        strength, at = se, None if m["limit"] else m["knee"]
    n = safety_factor(alt, mean, strength, rm, sy, criterion)
    out["fatigue_strength_mpa"] = r(strength, 1)
    out["for_life"] = "infinite" if at is None else "%g cycles" % at
    out["safety_factor"] = None if math.isinf(n) else r(n, 2)
    ok = n >= required
    yields = bool(sy) and _yields(nominal, kf, sy) < 1.0
    if sy:
        out["yield_safety_factor"] = r(_yields(nominal, kf, sy), 2)
        if yields:
            ok = False
            warnings.append("the largest stress of the cycle is above yield: the part yields on the first load")
    rev = reversed_stress(alt, mean, rm, sy, criterion)
    life = line.life(rev)
    out["equivalent_reversed_stress_mpa"] = None if math.isinf(rev) else r(rev, 2)
    out["life_cycles"] = _cycles(life)
    out["infinite_life"] = math.isinf(life)
    if life < LOW_CYCLE:
        warnings.append("under 1000 cycles the part yields on every cycle: the stress-life method does not hold "
                        "there, and the life is only a sign that the load is far too high")
    if target is not None:
        out["required_cycles"] = float(target)
        out["life_ok"] = life >= float(target)
    out["required_safety"] = required
    if a.get("blocks"):
        damage = miner(a["blocks"], alt, mean, line, rm, sy, criterion)
        out["damage"] = damage
        ok = damage["ok"] and not yields
        if m["limit"]:
            notes.append("Miner's rule counts no damage for blocks below the endurance limit; after overloads "
                         "they do some, so keep the damage well under 1")
    out["ok"] = ok

    if loads is not None and di == 0 and not a.get("blocks") and alt > 0:
        need = _min_diameter(loads, kf, m, surface, ke, rotating, target, criterion, required)
        if need is not None:
            out["min_solid_diameter"] = need
            if any(v > 1.0 for v in kf.values()):
                notes.append("min_solid_diameter keeps the notch's fatigue factors; check again at the new size")
    out["method"] = "stress-life (Shigley ch. 6): Marin factors, notch sensitivity, %s mean stress line" % (
        criterion.replace("_", " "))
    if category == "cast iron" and not sy:
        notes.append("cast iron is brittle: the estimate is rough, keep a larger safety factor")
    if warnings:
        out["warnings"] = warnings
    if notes:
        out["notes"] = notes
    return out


def _min_diameter(loads: Dict[str, Tuple[float, float]], kf: Dict[str, float], m: Dict[str, Any], surface: str,
                  ke: float, rotating: bool, target: Optional[float], criterion: str,
                  required: float) -> Optional[float]:
    """Smallest solid diameter (mm) whose fatigue safety factor reaches ``required`` without yielding."""
    rm, sy, category = m["tensile"], m["yield"], m["category"]
    ka, f = surface_factor(surface, rm, category), life_fraction(rm, category)

    def enough(d: float) -> bool:
        stresses = _shaft_stresses(d, 0.0, loads)
        alt, mean = _combine(stresses, kf)
        size: Optional[float] = d
        if not (loads["bending"][1] or loads["torsion"][1]):
            size = None
        elif not rotating and loads["bending"][1]:
            size = NOT_ROTATING * d
        se = ka * size_factor(size) * ke * m["specimen"]
        strength = SNLine(rm, se, m["knee"], m["limit"], f).strength(float(target)) if target else se
        if sy and _yields(stresses, kf, sy) < 1.0:
            return False
        return safety_factor(alt, mean, strength, rm, sy, criterion) >= required

    lo, hi = 0.1, 1000.0
    if not enough(hi):
        return None
    for _ in range(80):
        mid = (lo + hi) / 2.0
        if enough(mid):
            hi = mid
        else:
            lo = mid
    return r(hi, 2)


# --------------------------------------------------------------------------------------------
# tool
# --------------------------------------------------------------------------------------------

def register(reg: ToolRegistry) -> None:
    block = object_schema({
        "factor": num("Multiplier on every load or stress in this block (1: as given).", default=1.0, minimum=0),
        "cycles": num("Cycles at it.", exclusiveMinimum=0),
    }, ["cycles"])

    @reg.tool(
        "fatigue_check",
        """
        Fatigue of a metal part under a load that repeats (stress-life method): the endurance limit of the part
        (from the tensile strength, surface, size and reliability), the fatigue notch factor, the safety factor
        against fatigue with the mean stress (Goodman by default), the life in cycles, and whether it yields on
        the first cycle. Give ONE of:
        - a round shaft: diameter with the steady loads bending_nm, torque_nm, axial_n (and the *_alt_* amplitudes
          of loads that vary). With rotating (the default) the steady bending moment reverses on every turn;
        - stresses: stress_alt_mpa and stress_mean_mpa, or stress_max_mpa with stress_ratio (min/max of the cycle:
          0 load applied and removed, -1 fully reversed);
        - object: the largest von Mises stress of its last analyze_stress result, with stress_ratio.
        Notches: notch (shoulder with shoulder_diameter and notch_radius; keyway; retaining_ring_groove) or kt.
        cycles checks a finite life; blocks adds up loads of several sizes (Miner). An estimate from typical
        material data: for a part whose failure would hurt someone, test it.
        """,
        {
            "material": string("Material (default steel S235). For a grade that is not in the table, name the kind "
                               "of metal and give tensile_strength_mpa."),
            "tensile_strength_mpa": num("Tensile strength Rm, instead of the material's (MPa)."),
            "yield_mpa": num("Yield strength, instead of the material's (MPa)."),
            "endurance_limit_mpa": num("Measured endurance limit of a polished specimen, instead of the estimate "
                                       "from Rm (MPa)."),
            "diameter": num("Shaft diameter at the place checked (the smaller one at a shoulder), mm; also the "
                            "section's size for the size factor."),
            "bore": num("Bore of a hollow shaft (mm)."),
            "bending_nm": num("Steady bending moment (N·m)."),
            "bending_alt_nm": num("Amplitude of a varying bending moment (N·m)."),
            "torque_nm": num("Steady torque (N·m)."),
            "torque_alt_nm": num("Amplitude of a varying torque (N·m)."),
            "axial_n": num("Steady axial force, tension positive (N)."),
            "axial_alt_n": num("Amplitude of a varying axial force (N)."),
            "rotating": boolean("The shaft turns under a bending moment fixed in space (default true)."),
            "stress_alt_mpa": num("Alternating stress amplitude (MPa)."),
            "stress_mean_mpa": num("Mean stress, tension positive (MPa)."),
            "stress_max_mpa": num("Or: the largest stress of the cycle (MPa), with stress_ratio."),
            "stress_ratio": num("Smallest over largest stress of the cycle, -1 to 1.", minimum=-1, maximum=1),
            "shear_alt_mpa": num("Alternating shear stress amplitude (MPa)."),
            "shear_mean_mpa": num("Mean shear stress (MPa)."),
            "load_type": enum("What the given stress is: bending (or a von Mises stress), or axial (uniform over "
                              "the section: 0.85 on the strength, no size effect).", list(LOAD_TYPES),
                              default="bending"),
            "object": string("Take the largest stress from this object's last analyze_stress result."),
            "surface": enum("Surface finish.", list(SURFACES), default="machined"),
            "reliability": enum("Reliability in percent (50: the mean of the test data).", list(RELIABILITY),
                                default="90"),
            "notch": enum("Stress raiser on the shaft.", list(NOTCHES)),
            "shoulder_diameter": num("Shoulder: the larger diameter (mm)."),
            "notch_radius": num("Fillet or notch root radius (mm), for the notch sensitivity."),
            "kt": num("Stress concentration factor, instead of or without notch.", minimum=1),
            "kts": num("The same for torsion (default kt).", minimum=1),
            "criterion": enum("Mean stress criterion.", list(CRITERIA), default="goodman"),
            "cycles": num("Life to reach (cycles); without it the check is for infinite life.", exclusiveMinimum=0),
            "blocks": array(block, "Load spectrum for Miner's rule: each block scales the loads given.", minItems=1),
            "required_safety": num("Fatigue safety factor to meet (default 1.5).", default=1.5),
        },
        category="inspect",
    )
    def fatigue_check_tool(ctx, a: Dict[str, Any]):
        fea = None
        if a.get("object"):
            from . import fem_tools

            fea = fem_tools.stored_result(ctx, ctx.get(a["object"]))
        return fatigue_check(a, fea)
