"""Engineering hand calculations: ISO 286 fits and press fits, tolerance stack-ups, rolling bearing life, shaft
strength, parallel keys (with the keyway cut into a shaft or hub), beams and timing belt drives. Fatigue is in
fatigue.py.

The calculations are plain functions (no FreeCAD); only cutting a keyway needs FreeCAD, imported lazily.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import standards as st
from .fc import FreeCADContext, document_shape, parse_subelements, r
from .registry import ToolError, ToolRegistry, array, enum, num, object_schema, string

# --------------------------------------------------------------------------------------------
# materials
# --------------------------------------------------------------------------------------------


def material_props(name: Optional[str], default: str = "steel") -> Dict[str, Any]:
    """E (MPa), Poisson's ratio, yield (MPa) and thermal expansion (1/K) of a material from the built-in table."""
    from . import materials as mat

    res = mat.find_material(name or default, library=None)
    m = res.material
    if m is None or not m.youngs_modulus_gpa:
        raise ToolError("no elastic properties for %s; pick a metal or plastic from the material table" % res.name)
    return {"name": res.name, "E": m.youngs_modulus_gpa * 1000.0, "nu": m.poisson_ratio or 0.3,
            "yield": m.yield_strength_mpa, "alpha": (m.thermal_expansion_um_m_k or 0.0) * 1e-6}


# --------------------------------------------------------------------------------------------
# ISO 286 fits and press fits
# --------------------------------------------------------------------------------------------

# Preferred fits of ISO 286-2 (hole basis) and what they are for.
FIT_USES = {
    "H11/c11": "loose running: wide clearance, for dirty or hot conditions",
    "H9/d9": "free running: large temperature changes, high speeds or heavy journal pressure",
    "H8/f7": "close running: accurate location at moderate speeds",
    "H7/g6": "sliding: not to run freely, but to move and turn accurately (spigots, sliding gears)",
    "H7/h6": "locational clearance: parts assembled by hand that are located accurately",
    "H7/k6": "locational transition: accurate location, a compromise between clearance and interference",
    "H7/n6": "locational transition: more accurate location where more interference is allowed",
    "H7/p6": "locational interference: rigid alignment, pressed in (bushes, bearing outer rings in housings)",
    "H7/s6": "medium drive: shrink fits on steel, the tightest fit usable with cast iron",
    "H7/u6": "force fit: highly stressed parts, shrink fit",
}


def parse_fit_pair(text: str) -> Tuple[str, str]:
    """'H7/g6', 'H7-g6' or 'H7 g6' -> ('H7', 'g6')."""
    parts = [p for p in text.replace("/", " ").replace("-", " ").split() if p]
    if len(parts) != 2:
        raise ToolError("write the fit as hole/shaft, for example 'H7/g6'")
    hole, shaft = parts
    if not hole[0].isupper() or not shaft[0].islower():
        raise ToolError("a fit is a hole class (upper case, e.g. H7) and a shaft class (lower case, e.g. g6)")
    return hole, shaft


def fit_limits(size: float, fit: str) -> Dict[str, Any]:
    """Limits, clearances and kind of an ISO 286 fit such as H7/g6 at a nominal size (mm)."""
    hole, shaft = parse_fit_pair(fit)
    if not 0 < size <= 500:
        raise ToolError("ISO 286 covers sizes up to 500 mm")
    try:
        hu, hl = st.fit_deviations(size, hole)
        su, sl = st.fit_deviations(size, shaft)
    except ValueError as exc:
        raise ToolError(str(exc))
    max_cl, min_cl = hu - sl, hl - su
    kind = "clearance" if min_cl >= 0 else "interference" if max_cl <= 0 else "transition"
    out: Dict[str, Any] = {
        "fit": "%s/%s" % (hole, shaft), "size": size, "kind": kind, "standard": "ISO 286",
        "hole": {"class": hole, "upper_deviation": r(hu, 4), "lower_deviation": r(hl, 4),
                 "max": r(size + hu, 4), "min": r(size + hl, 4)},
        "shaft": {"class": shaft, "upper_deviation": r(su, 4), "lower_deviation": r(sl, 4),
                  "max": r(size + su, 4), "min": r(size + sl, 4)},
        "max_clearance": r(max_cl, 4), "min_clearance": r(min_cl, 4),
    }
    if kind != "clearance":
        out["max_interference"] = r(-min_cl, 4)
        out["min_interference"] = r(max(-max_cl, 0.0), 4)
    use = FIT_USES.get(out["fit"])
    if use:
        out["use"] = use
    return out


ROUGHNESS_LOSS = 0.8  # DIN 7190: the interference lost by smoothing is 0.8 (Rz_hub + Rz_shaft)
ASSEMBLY_CLEARANCE = 0.001  # shrink fits: heat the hub until it has a clearance of d/1000 to slide on


def press_fit(diameter: float, interference_min: float, interference_max: float, hub_outer_diameter: float,
              length: float, shaft_bore: float = 0.0, hub_material: Optional[str] = None,
              shaft_material: Optional[str] = None, friction: float = 0.12, rz_um: float = 0.0,
              room_temperature: float = 20.0) -> Dict[str, Any]:
    """Thick-walled cylinder (Lamé) press fit: contact pressure, holding force and torque, stresses, the press
    force and the temperature to shrink the hub on (DIN 7190 simplified, elastic, same length hub and shaft)."""
    d, D, di, L = float(diameter), float(hub_outer_diameter), float(shaft_bore), float(length)
    if not D > d > di >= 0 or L <= 0:
        raise ToolError("need hub_outer_diameter > diameter > shaft_bore >= 0 and a positive length")
    if interference_max <= 0:
        raise ToolError("the fit has no interference; a press fit needs one")
    hub, shaft = material_props(hub_material), material_props(shaft_material)
    loss = ROUGHNESS_LOSS * 2 * rz_um / 1000.0
    k_hub = ((D * D + d * d) / (D * D - d * d) + hub["nu"]) / hub["E"]
    k_shaft = ((d * d + di * di) / (d * d - di * di) - shaft["nu"]) / shaft["E"]

    def at(delta: float) -> Dict[str, Any]:
        eff = max(delta - loss, 0.0)
        p = eff / (d * (k_hub + k_shaft))
        hoop = p * (D * D + d * d) / (D * D - d * d)
        hub_vm = math.sqrt(hoop * hoop + hoop * p + p * p)  # sigma_t = hoop, sigma_r = -p
        shaft_t = -p * (d * d + di * di) / (d * d - di * di) if di else -p
        shaft_vm = math.sqrt(shaft_t * shaft_t - shaft_t * (-p) + p * p) if di else p
        force = friction * p * math.pi * d * L
        return {"interference": r(delta, 4), "effective_interference": r(eff, 4), "pressure_mpa": r(p, 2),
                "axial_force_n": r(force, 0), "torque_nm": r(force * d / 2000.0, 1),
                "hub_hoop_stress_mpa": r(hoop, 1), "hub_von_mises_mpa": r(hub_vm, 1),
                "shaft_von_mises_mpa": r(shaft_vm, 1)}

    lo, hi = at(interference_min), at(interference_max)
    out: Dict[str, Any] = {
        "hub_material": hub["name"], "shaft_material": shaft["name"], "friction": friction,
        "at_min_interference": lo, "at_max_interference": hi,
        "holding_torque_nm": lo["torque_nm"], "holding_axial_force_n": lo["axial_force_n"],
        "press_force_n": hi["axial_force_n"],
        "method": "Lamé thick-walled cylinders (DIN 7190 simplified, elastic)",
    }
    warnings: List[str] = []
    if hub["yield"]:
        out["hub_safety_factor"] = r(hub["yield"] / hi["hub_von_mises_mpa"], 2) if hi["hub_von_mises_mpa"] else None
        if hi["hub_von_mises_mpa"] > hub["yield"]:
            warnings.append("at the maximum interference the hub yields (%s MPa over its %s MPa yield)"
                            % (hi["hub_von_mises_mpa"], hub["yield"]))
    if shaft["yield"] and hi["shaft_von_mises_mpa"] > shaft["yield"]:
        warnings.append("at the maximum interference the shaft yields")
    if hub["alpha"]:
        dT = (interference_max + ASSEMBLY_CLEARANCE * d) / (hub["alpha"] * d)
        out["shrink_temperature_c"] = r(room_temperature + dT, 0)
        if room_temperature + dT > 250:
            warnings.append("heating the hub above 250 °C can temper hardened steel; cool the shaft instead "
                            "or press it in")
    if lo["pressure_mpa"] == 0:
        warnings.append("at the minimum interference the roughness takes up all of it: no holding force")
    if warnings:
        out["warnings"] = warnings
    return out


# --------------------------------------------------------------------------------------------
# tolerance stack-up
# --------------------------------------------------------------------------------------------

def _dimension(i: int, dim: Dict[str, Any]) -> Dict[str, Any]:
    name = dim.get("name") or "D%d" % (i + 1)
    if "nominal" not in dim:
        raise ToolError("%s: give its nominal size" % name)
    nom = float(dim["nominal"])
    if dim.get("class"):
        try:
            up, lo = st.fit_deviations(abs(nom), dim["class"])
        except ValueError as exc:
            raise ToolError("%s: %s" % (name, exc))
    elif dim.get("tolerance") is not None:
        up, lo = abs(float(dim["tolerance"])), -abs(float(dim["tolerance"]))
    else:
        up, lo = float(dim.get("upper", 0.0)), float(dim.get("lower", 0.0))
    if up < lo:
        raise ToolError("%s: the upper deviation is below the lower one" % name)
    sign = dim.get("direction", "+")
    if sign not in ("+", "-"):
        raise ToolError("%s: direction is '+' (adds to the gap) or '-' (takes from it)" % name)
    s = 1.0 if sign == "+" else -1.0
    return {"name": name, "nominal": nom, "upper": up, "lower": lo, "sign": s,
            "mean": nom + (up + lo) / 2.0, "half": (up - lo) / 2.0}


def _normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def tolerance_stack(dimensions: Sequence[Dict[str, Any]], required_min: Optional[float] = None,
                    required_max: Optional[float] = None) -> Dict[str, Any]:
    """One-dimensional stack-up: worst case and root sum square (each tolerance taken as ±3σ, normal)."""
    if not dimensions:
        raise ToolError("give the chain of dimensions")
    dims = [_dimension(i, d) for i, d in enumerate(dimensions)]
    nominal = sum(d["sign"] * d["nominal"] for d in dims)
    mean = sum(d["sign"] * d["mean"] for d in dims)
    wc = sum(d["half"] for d in dims)
    rss = math.sqrt(sum(d["half"] ** 2 for d in dims))
    sq = sum(d["half"] ** 2 for d in dims) or 1.0
    total = wc or 1.0
    out: Dict[str, Any] = {
        "nominal": r(nominal, 4), "mean": r(mean, 4),
        "worst_case": {"min": r(mean - wc, 4), "max": r(mean + wc, 4), "tolerance": r(wc, 4)},
        "rss": {"min": r(mean - rss, 4), "max": r(mean + rss, 4), "tolerance": r(rss, 4)},
        "contributions": [{"name": d["name"], "direction": "+" if d["sign"] > 0 else "-",
                           "tolerance": r(d["half"], 4), "worst_case_percent": r(100.0 * d["half"] / total, 1),
                           "rss_percent": r(100.0 * d["half"] ** 2 / sq, 1)} for d in dims],
    }
    if required_min is not None or required_max is not None:
        lo = -math.inf if required_min is None else float(required_min)
        hi = math.inf if required_max is None else float(required_max)
        sigma = rss / 3.0
        if sigma > 0:
            inside = _normal_cdf((hi - mean) / sigma) - _normal_cdf((lo - mean) / sigma)
        else:
            inside = 1.0 if lo <= mean <= hi else 0.0
        out["requirement"] = {"min": required_min, "max": required_max,
                              "worst_case_ok": lo <= mean - wc and mean + wc <= hi,
                              "rss_ok": lo <= mean - rss and mean + rss <= hi,
                              "expected_out_of_spec_percent": r(100.0 * (1.0 - inside), 4)}
    return out


# --------------------------------------------------------------------------------------------
# rolling bearing life (ISO 281)
# --------------------------------------------------------------------------------------------

# Deep-groove ball bearings, X = 0.56 when Fa/Fr > e (ISO 281, as in Shigley table 11-1)
BALL_FA_C0 = (0.014, 0.021, 0.028, 0.042, 0.056, 0.070, 0.084, 0.110, 0.17, 0.28, 0.42, 0.56)
BALL_E = (0.19, 0.21, 0.22, 0.24, 0.26, 0.27, 0.28, 0.30, 0.34, 0.38, 0.42, 0.44)
BALL_Y = (2.30, 2.15, 1.99, 1.85, 1.71, 1.63, 1.55, 1.45, 1.31, 1.15, 1.04, 1.00)
RELIABILITY_A1 = {90: 1.0, 95: 0.64, 96: 0.55, 97: 0.47, 98: 0.37, 99: 0.25}  # ISO 281:2007


def _interp(x: float, xs: Sequence[float], ys: Sequence[float]) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    for i in range(1, len(xs)):
        if x <= xs[i]:
            t = (x - xs[i - 1]) / (xs[i] - xs[i - 1])
            return ys[i - 1] + t * (ys[i] - ys[i - 1])
    return ys[-1]


def bearing_life(radial_load: float, axial_load: float, rpm: float, dynamic_load_rating: float,
                 static_load_rating: Optional[float] = None, kind: str = "ball", reliability: int = 90,
                 load_factor: float = 1.0, required_hours: Optional[float] = None) -> Dict[str, Any]:
    """Basic rating life of a deep-groove ball or cylindrical roller bearing (ISO 281). Loads and ratings in N."""
    Fr, Fa, n, C = float(radial_load), float(axial_load or 0.0), float(rpm), float(dynamic_load_rating)
    if Fr < 0 or Fa < 0 or n <= 0 or C <= 0:
        raise ToolError("loads must not be negative; rpm and the dynamic load rating must be positive")
    if reliability not in RELIABILITY_A1:
        raise ToolError("reliability is one of %s percent" % ", ".join(str(k) for k in RELIABILITY_A1))
    if kind not in ("ball", "roller"):
        raise ToolError("kind is ball (deep groove) or roller (cylindrical)")
    warnings: List[str] = []
    X, Y = 1.0, 0.0
    if kind == "ball" and Fa > 0:
        if not static_load_rating:
            raise ToolError("with an axial load, give the static load rating C0 too (from the catalogue)")
        ratio = Fa / float(static_load_rating)
        e = _interp(ratio, BALL_FA_C0, BALL_E)
        if Fr == 0 or Fa / Fr > e:
            X, Y = 0.56, _interp(ratio, BALL_FA_C0, BALL_Y)
        if ratio > 0.5:
            warnings.append("the axial load is over half the static rating; a deep-groove bearing is the wrong choice")
    elif kind == "roller" and Fa > 0:
        warnings.append("a cylindrical roller bearing takes no steady axial load; the axial load is ignored")
    P = load_factor * (X * Fr + Y * Fa)
    if P <= 0:
        raise ToolError("the equivalent load is zero")
    p_exp = 3.0 if kind == "ball" else 10.0 / 3.0
    L10 = (C / P) ** p_exp  # million revolutions
    hours = L10 * 1e6 / (60.0 * n)
    a1 = RELIABILITY_A1[reliability]
    out: Dict[str, Any] = {
        "equivalent_load_n": r(P, 1), "X": X, "Y": r(Y, 3), "life_exponent": r(p_exp, 3),
        "l10_million_revolutions": r(L10, 2), "l10_hours": r(hours, 0),
        "reliability_percent": reliability, "a1": a1, "life_hours": r(a1 * hours, 0),
        "load_ratio_c_over_p": r(C / P, 2), "standard": "ISO 281 basic rating life",
    }
    if required_hours:
        out["required_hours"] = required_hours
        out["ok"] = a1 * hours >= float(required_hours)
        out["required_dynamic_load_rating_n"] = r(P * (float(required_hours) * 60 * n / 1e6 / a1) ** (1 / p_exp), 0)
    if P > 0.5 * C:
        warnings.append("P is over half of C: the life formula is not reliable at such heavy loads")
    if warnings:
        out["warnings"] = warnings
    return out


# --------------------------------------------------------------------------------------------
# shafts
# --------------------------------------------------------------------------------------------

def _shaft_stress(d: float, di: float, T: float, M: float, F: float) -> Tuple[float, float, float, float]:
    I = math.pi * (d ** 4 - di ** 4) / 64.0
    A = math.pi * (d * d - di * di) / 4.0
    sigma = M * 1000.0 * (d / 2.0) / I + F / A
    tau = T * 1000.0 * (d / 2.0) / (2.0 * I)
    return sigma, tau, math.sqrt(sigma * sigma + 3.0 * tau * tau), I


def shaft_check(diameter: float, torque_nm: float = 0.0, bending_nm: float = 0.0, axial_n: float = 0.0,
                bore: float = 0.0, material: Optional[str] = None, yield_mpa: Optional[float] = None,
                length: Optional[float] = None, required_safety: float = 2.0) -> Dict[str, Any]:
    """Static strength of a round shaft under torque, bending and axial load (von Mises), its twist, and the
    smallest solid diameter for the required safety factor."""
    d, di = float(diameter), float(bore or 0.0)
    if not d > di >= 0:
        raise ToolError("the diameter must be larger than the bore")
    if not (torque_nm or bending_nm or axial_n):
        raise ToolError("give a torque, bending moment or axial force")
    m = material_props(material)
    sy = float(yield_mpa) if yield_mpa else m["yield"]
    if not sy:
        raise ToolError("no yield strength for %s; give yield_mpa" % m["name"])
    sigma, tau, vm, I = _shaft_stress(d, di, abs(torque_nm), abs(bending_nm), abs(axial_n))
    G = m["E"] / (2.0 * (1.0 + m["nu"]))
    out: Dict[str, Any] = {
        "material": m["name"], "yield_strength_mpa": r(sy, 0), "bending_stress_mpa": r(sigma, 2),
        "shear_stress_mpa": r(tau, 2), "von_mises_mpa": r(vm, 2), "safety_factor": r(sy / vm, 2),
        "ok": sy / vm >= required_safety, "required_safety": required_safety,
    }
    if torque_nm:
        rate = abs(torque_nm) * 1000.0 / (G * 2.0 * I) * 180.0 / math.pi * 1000.0  # degrees per metre
        out["twist_deg_per_m"] = r(rate, 3)
        if length:
            out["twist_deg"] = r(rate * float(length) / 1000.0, 3)
        if rate > 0.25:
            out["note"] = "more than 0.25°/m of twist: stiff enough for most machine shafts only up to about 1°/m"
    lo, hi = 0.1, 1000.0
    if _shaft_stress(hi, 0, abs(torque_nm), abs(bending_nm), abs(axial_n))[2] * required_safety <= sy:
        for _ in range(80):
            mid = (lo + hi) / 2.0
            if _shaft_stress(mid, 0, abs(torque_nm), abs(bending_nm), abs(axial_n))[2] * required_safety > sy:
                lo = mid
            else:
                hi = mid
        out["min_solid_diameter"] = r(hi, 2)
    return out


# --------------------------------------------------------------------------------------------
# parallel keys (DIN 6885-1, ISO 773)
# --------------------------------------------------------------------------------------------

# shaft diameter range (over, up to) -> b, h, t1 (shaft groove depth), t2 (hub groove depth)
KEYS = (
    (6, 8, 2, 2, 1.2, 1.0), (8, 10, 3, 3, 1.8, 1.4), (10, 12, 4, 4, 2.5, 1.8), (12, 17, 5, 5, 3.0, 2.3),
    (17, 22, 6, 6, 3.5, 2.8), (22, 30, 8, 7, 4.0, 3.3), (30, 38, 10, 8, 5.0, 3.3), (38, 44, 12, 8, 5.0, 3.3),
    (44, 50, 14, 9, 5.5, 3.8), (50, 58, 16, 10, 6.0, 4.3), (58, 65, 18, 11, 7.0, 4.4), (65, 75, 20, 12, 7.5, 4.9),
    (75, 85, 22, 14, 9.0, 5.4), (85, 95, 25, 14, 9.0, 5.4), (95, 110, 28, 16, 10.0, 6.4),
    (110, 130, 32, 18, 11.0, 7.4),
)
# typical allowable surface pressure on the hub for steady loads (MPa)
KEY_PRESSURE = {"steel": 100.0, "cast_iron": 70.0, "aluminium": 40.0}
KEY_YIELD = 330.0  # bright key steel (C45 class), assumed; the shear allowable is 0.5 · 0.577 · Re


def key_size(diameter: float) -> Dict[str, Any]:
    d = float(diameter)
    for lo, hi, b, h, t1, t2 in KEYS:
        if lo < d <= hi:
            return {"b": b, "h": h, "t1": t1, "t2": t2, "shaft_range": [lo, hi]}
    raise ToolError("DIN 6885 keys here cover shafts over 6 up to 130 mm")


def key_check(diameter: float, torque_nm: float, length: Optional[float] = None, hub: str = "steel",
              allowable_pressure: Optional[float] = None, form: str = "A") -> Dict[str, Any]:
    """Parallel key for a shaft: size, groove depths, and the hub pressure and key shear for a torque."""
    d, T = float(diameter), abs(float(torque_nm))
    k = key_size(d)
    if form not in ("A", "B"):
        raise ToolError("form is A (round ends) or B (square ends)")
    if hub not in KEY_PRESSURE and allowable_pressure is None:
        raise ToolError("hub is one of %s, or give allowable_pressure" % ", ".join(KEY_PRESSURE))
    p_allow = float(allowable_pressure) if allowable_pressure else KEY_PRESSURE[hub]
    L = float(length) if length else round(1.5 * d)
    bearing = k["h"] - k["t1"]
    l_eff = L - k["b"] if form == "A" else L
    if l_eff <= 0:
        raise ToolError("a form A key %s mm long has no straight part; make it longer than %s mm" % (r(L, 3), k["b"]))
    p = 2000.0 * T / (d * bearing * l_eff)
    tau = 2000.0 * T / (d * k["b"] * l_eff)
    tau_allow = 0.5 * 0.577 * KEY_YIELD
    need = 2000.0 * T / (d * bearing * p_allow) + (k["b"] if form == "A" else 0.0)
    out: Dict[str, Any] = {
        "key": "DIN 6885 %s %dx%dx%g" % (form, k["b"], k["h"], r(L, 3)),
        "width": k["b"], "height": k["h"], "shaft_groove_depth": k["t1"], "hub_groove_depth": k["t2"],
        "length": r(L, 3), "effective_length": r(l_eff, 3), "pressure_mpa": r(p, 1),
        "allowable_pressure_mpa": r(p_allow, 1), "shear_stress_mpa": r(tau, 1),
        "allowable_shear_mpa": r(tau_allow, 1), "ok": p <= p_allow and tau <= tau_allow,
        "min_length": r(need, 1), "standard": "DIN 6885-1 dimensions; pressure on the hub side (h - t1)",
    }
    if L > 2.5 * d:
        out["note"] = "a key longer than about 2.5 d carries its load unevenly; use two keys or a spline"
    return out


def keyway_solid(App, Part, radius: float, width: float, depth: float, length: float, z0: float,
                 inner: bool, round_ends: bool):
    """A keyway cutter in a frame with the axis along Z and the keyway on +X, from z0 to z0 + length."""
    margin = 1.0
    x0, x1 = (radius - depth, radius + margin) if not inner else (radius - margin, radius + depth)
    w = width / 2.0
    if not round_ends:
        return Part.makeBox(x1 - x0, width, length, App.Vector(x0, -w, z0))
    core = Part.makeBox(x1 - x0, width, length - width, App.Vector(x0, -w, z0 + w))
    for zc in (z0 + w, z0 + length - w):
        core = core.fuse(Part.makeCylinder(w, x1 - x0, App.Vector(x0, 0, zc), App.Vector(1, 0, 0)))
    return core.removeSplitter()


# --------------------------------------------------------------------------------------------
# beams
# --------------------------------------------------------------------------------------------

BEAM_CASES = ("cantilever_point", "cantilever_uniform", "simple_point", "simple_uniform", "fixed_point",
              "fixed_uniform")
SECTIONS = ("rectangle", "round", "tube", "rect_tube")


def section_props(section: str, width: Optional[float] = None, height: Optional[float] = None,
                  diameter: Optional[float] = None, inner_diameter: Optional[float] = None,
                  wall: Optional[float] = None) -> Tuple[float, float, float]:
    """(second moment of area I mm^4, distance to the outer fibre c mm, area mm^2), bending about the axis across
    the height (the load acts along the height)."""
    if section == "rectangle":
        if not width or not height:
            raise ToolError("a rectangle needs width and height")
        return width * height ** 3 / 12.0, height / 2.0, width * height
    if section in ("round", "tube"):
        if not diameter:
            raise ToolError("a round section needs diameter")
        di = float(inner_diameter or 0.0) if section == "tube" else 0.0
        if section == "tube" and not 0 < di < diameter:
            raise ToolError("a tube needs inner_diameter smaller than diameter")
        return math.pi * (diameter ** 4 - di ** 4) / 64.0, diameter / 2.0, math.pi * (diameter ** 2 - di ** 2) / 4.0
    if section == "rect_tube":
        if not width or not height or not wall or 2 * wall >= min(width, height):
            raise ToolError("a rectangular tube needs width, height and a wall thinner than half of each")
        wi, hi = width - 2 * wall, height - 2 * wall
        return (width * height ** 3 - wi * hi ** 3) / 12.0, height / 2.0, width * height - wi * hi
    raise ToolError("section is one of %s" % ", ".join(SECTIONS))


def beam(case: str, length: float, load: float, I: float, c: float, E: float,
         position: Optional[float] = None) -> Dict[str, float]:
    """Maximum bending moment (N·mm) and deflection (mm) of a classic beam case. Uniform loads are given as the
    total load in N."""
    L, F = float(length), float(load)
    if L <= 0 or F == 0:
        raise ToolError("length must be positive and the load not zero")
    if case not in BEAM_CASES:
        raise ToolError("case is one of %s" % ", ".join(BEAM_CASES))
    EI = E * I
    a = float(position) if position is not None else (L if case.startswith("cantilever") else L / 2.0)
    if case.endswith("point") and not 0 < a <= L:
        raise ToolError("position is along the beam, 0 to the length")
    if case == "cantilever_point":
        M, dmax = F * a, F * a * a * (3 * L - a) / (6 * EI)
    elif case == "cantilever_uniform":
        M, dmax = F * L / 2.0, F * L ** 3 / (8 * EI)
    elif case == "simple_point":
        b = L - a
        M = F * a * b / L
        s = min(a, b)
        dmax = F * s * (L * L - s * s) ** 1.5 / (9 * math.sqrt(3) * L * EI)
    elif case == "simple_uniform":
        M, dmax = F * L / 8.0, 5 * F * L ** 3 / (384 * EI)
    elif case == "fixed_point":
        if abs(a - L / 2.0) > 1e-9:
            raise ToolError("a beam fixed at both ends is calculated with the load in the middle only")
        M, dmax = F * L / 8.0, F * L ** 3 / (192 * EI)
    else:
        M, dmax = F * L / 12.0, F * L ** 3 / (384 * EI)
    return {"max_moment_nmm": M, "max_deflection": dmax, "max_stress": M * c / I}


# --------------------------------------------------------------------------------------------
# timing belts
# --------------------------------------------------------------------------------------------

# profile: (pitch mm, typical smallest pulley teeth)
BELTS = {"GT2": (2.0, 12), "GT3": (3.0, 12), "HTD3M": (3.0, 10), "HTD5M": (5.0, 14), "HTD8M": (8.0, 22),
         "T2.5": (2.5, 10), "T5": (5.0, 10), "T10": (10.0, 12), "MXL": (2.032, 10), "XL": (5.08, 10),
         "L": (9.525, 10)}
MIN_TEETH_IN_MESH = 6


def _belt_length(C: float, D1: float, D2: float) -> Tuple[float, float]:
    """Pitch length of an open belt on two pulleys, and the half-angle phi (radians)."""
    phi = math.asin((D2 - D1) / (2.0 * C))
    return 2 * C * math.cos(phi) + math.pi * (D1 + D2) / 2.0 + phi * (D2 - D1), phi


def belt_drive(profile: str, teeth1: int, teeth2: int, center_distance: Optional[float] = None,
               belt_teeth: Optional[int] = None, rpm: Optional[float] = None) -> Dict[str, Any]:
    """Two-pulley timing belt drive: pitch diameters, belt length (nearest whole number of teeth), the exact
    centre distance for it, teeth in mesh and speeds."""
    if profile not in BELTS:
        raise ToolError("profile is one of %s" % ", ".join(BELTS))
    if teeth1 < 6 or teeth2 < 6:
        raise ToolError("pulleys have at least 6 teeth")
    if (center_distance is None) == (belt_teeth is None):
        raise ToolError("give center_distance or belt_teeth")
    p, min_teeth = BELTS[profile]
    z1, z2 = sorted((int(teeth1), int(teeth2)))
    D1, D2 = z1 * p / math.pi, z2 * p / math.pi
    if belt_teeth is None:
        length, _ = _belt_length(float(center_distance), D1, D2)
        nb = max(int(round(length / p)), 1)
    else:
        nb = int(belt_teeth)
    target = nb * p
    lo, hi = (D2 - D1) / 2.0 + 1e-6, target / 2.0
    lo = max(lo, (D1 + D2) / 2.0 * 0.5)
    if _belt_length(lo, D1, D2)[0] > target:
        raise ToolError("a %d-tooth belt is too short for these pulleys" % nb)
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if _belt_length(mid, D1, D2)[0] < target:
            lo = mid
        else:
            hi = mid
    C = (lo + hi) / 2.0
    _, phi = _belt_length(C, D1, D2)
    wrap = math.pi - 2 * phi
    mesh = z1 * wrap / (2 * math.pi)
    out: Dict[str, Any] = {
        "profile": profile, "pitch": p, "pitch_diameters": [r(D1, 3), r(D2, 3)], "ratio": r(z2 / float(z1), 4),
        "belt_teeth": nb, "belt_length": r(target, 3), "center_distance": r(C, 3),
        "wrap_angle_small_deg": r(math.degrees(wrap), 2), "teeth_in_mesh_small": r(mesh, 2),
    }
    if center_distance is not None:
        out["requested_center_distance"] = center_distance
    if rpm:
        out["belt_speed_m_s"] = r(math.pi * D1 * float(rpm) / 60000.0, 3)
        out["output_rpm"] = r(float(rpm) * z1 / z2, 2)
        out["note"] = "rpm is the small pulley's"
    warnings: List[str] = []
    if mesh < MIN_TEETH_IN_MESH:
        warnings.append("fewer than %d teeth in mesh on the small pulley: the belt can skip" % MIN_TEETH_IN_MESH)
    if z1 < min_teeth:
        warnings.append("%s belts usually need at least %d teeth on the small pulley" % (profile, min_teeth))
    if C < D2:
        warnings.append("the centre distance is less than the large pulley's diameter: little wrap on the small one")
    if warnings:
        out["warnings"] = warnings
    return out


# --------------------------------------------------------------------------------------------
# tools
# --------------------------------------------------------------------------------------------

def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "fit_calc",
        """
        ISO 286 fit of a hole and a shaft, e.g. H7/g6 at 20 mm: the limits of both, the largest and smallest
        clearance (or interference), the kind of fit and what it is for. For an interference fit, add
        hub_outer_diameter and length for the press fit (Lamé): contact pressure, holding torque and axial force,
        hub stresses, the force to press it in and the temperature to shrink the hub on.
        """,
        {
            "fit": string("Hole/shaft classes, e.g. 'H7/g6', 'H7/p6'."),
            "size": num("Nominal diameter (mm)."),
            "hub_outer_diameter": num("Press fit: outside diameter of the hub (mm)."),
            "length": num("Press fit: length of the joint (mm)."),
            "shaft_bore": num("Press fit: bore of a hollow shaft (mm, default solid)."),
            "hub_material": string("Press fit: hub material (default steel)."),
            "shaft_material": string("Press fit: shaft material (default steel)."),
            "friction": num("Press fit: friction coefficient (default 0.12, steel on steel, dry).", default=0.12),
            "rz_um": num("Press fit: surface roughness Rz of each surface in µm (smoothing takes 0.8 (Rz+Rz)).",
                         default=0.0),
        },
        required=["fit", "size"],
        category="inspect",
    )
    def fit_calc(ctx, a: Dict[str, Any]):
        out = fit_limits(float(a["size"]), a["fit"])
        if a.get("hub_outer_diameter") or a.get("length"):
            if not (a.get("hub_outer_diameter") and a.get("length")):
                raise ToolError("a press fit needs both hub_outer_diameter and length")
            if out["kind"] == "clearance":
                raise ToolError("%s is a clearance fit; a press fit needs an interference fit such as H7/p6"
                                % out["fit"])
            out["press_fit"] = press_fit(float(a["size"]), out.get("min_interference", 0.0), out["max_interference"],
                                         a["hub_outer_diameter"], a["length"], a.get("shaft_bore") or 0.0,
                                         a.get("hub_material"), a.get("shaft_material"), a["friction"], a["rz_um"])
        return out

    dim_item = object_schema({
        "name": string("Name, e.g. 'housing depth'."),
        "nominal": num("Nominal size (mm)."),
        "tolerance": num("Symmetric tolerance ±t."),
        "upper": num("Upper deviation, e.g. 0.1."),
        "lower": num("Lower deviation, e.g. -0.05."),
        "class": string("Or an ISO 286 class, e.g. 'h7'."),
        "direction": enum("'+' adds to the gap, '-' takes from it.", ["+", "-"], default="+"),
    }, ["nominal"])

    @reg.tool(
        "tolerance_stack",
        """
        One-dimensional tolerance stack-up of a chain of dimensions to a gap: worst case and statistical (root sum
        square, each tolerance taken as ±3 sigma), each dimension's share, and with required_min/max whether the
        gap stays in spec and how many assemblies would not.
        """,
        {
            "dimensions": array(dim_item, "The chain, each with its direction.", minItems=1),
            "required_min": num("Smallest acceptable gap (mm)."),
            "required_max": num("Largest acceptable gap (mm)."),
        },
        required=["dimensions"],
        category="inspect",
    )
    def tolerance_stack_tool(ctx, a: Dict[str, Any]):
        return tolerance_stack(a["dimensions"], a.get("required_min"), a.get("required_max"))

    @reg.tool(
        "bearing_life",
        """
        Basic rating life of a deep-groove ball or cylindrical roller bearing (ISO 281): equivalent load, L10 in
        revolutions and hours, the life at a higher reliability, and the dynamic load rating needed for a
        required life. Take C and C0 from the bearing maker's catalogue.
        """,
        {
            "radial_load": num("Radial load (N)."),
            "axial_load": num("Axial load (N).", default=0.0),
            "rpm": num("Speed (rpm)."),
            "dynamic_load_rating": num("C from the catalogue (N)."),
            "static_load_rating": num("C0 from the catalogue (N); needed with an axial load on a ball bearing."),
            "kind": enum("ball (deep groove) or roller (cylindrical).", ["ball", "roller"], default="ball"),
            "reliability": enum("Reliability in percent.", ["90", "95", "96", "97", "98", "99"], default="90"),
            "load_factor": num("Application factor on the loads (1 smooth, 1.2-1.5 moderate shocks).", default=1.0),
            "required_hours": num("Life the bearing must reach (hours)."),
        },
        required=["radial_load", "rpm", "dynamic_load_rating"],
        category="inspect",
    )
    def bearing_life_tool(ctx, a: Dict[str, Any]):
        return bearing_life(a["radial_load"], a["axial_load"], a["rpm"], a["dynamic_load_rating"],
                            a.get("static_load_rating"), a["kind"], int(a["reliability"]), a["load_factor"],
                            a.get("required_hours"))

    @reg.tool(
        "shaft_check",
        """
        Static strength of a round shaft under torque, bending moment and axial force: stresses, von Mises
        equivalent, safety factor against yield, twist per metre, and the smallest solid diameter for the
        required safety factor. Static only, without stress concentrations: for a shaft that rotates or whose
        load varies, use fatigue_check.
        """,
        {
            "diameter": num("Shaft diameter (mm)."),
            "bore": num("Bore of a hollow shaft (mm)."),
            "torque_nm": num("Torque (N·m)."),
            "bending_nm": num("Bending moment (N·m)."),
            "axial_n": num("Axial force (N)."),
            "material": string("Material (default steel S235)."),
            "yield_mpa": num("Yield strength, instead of the material's (MPa)."),
            "length": num("Length for the twist angle (mm)."),
            "required_safety": num("Safety factor to meet (default 2).", default=2.0),
        },
        required=["diameter"],
        category="inspect",
    )
    def shaft_check_tool(ctx, a: Dict[str, Any]):
        return shaft_check(a["diameter"], a.get("torque_nm") or 0.0, a.get("bending_nm") or 0.0,
                           a.get("axial_n") or 0.0, a.get("bore") or 0.0, a.get("material"), a.get("yield_mpa"),
                           a.get("length"), a["required_safety"])

    @reg.tool(
        "key_check",
        """
        Parallel key (DIN 6885-1) for a shaft: its size and groove depths, the hub pressure and key shear for a
        torque, and the length needed. With object and face (the shaft's outside, or the hub's bore) it also cuts
        the keyway: depth t1 into a shaft, t2 into a hub bore.
        """,
        {
            "diameter": num("Shaft diameter (mm); read from the face if omitted."),
            "torque_nm": num("Torque to transmit (N·m)."),
            "length": num("Key length (mm, default 1.5 d; a hub keyway runs the bore's length)."),
            "hub": enum("Hub material, for the allowable pressure.", list(KEY_PRESSURE), default="steel"),
            "allowable_pressure": num("Allowable hub pressure, instead (MPa)."),
            "form": enum("A: round ends, B: square ends.", ["A", "B"], default="A"),
            "object": string("Cut the keyway into this shaft or hub."),
            "face": string("Its cylindrical face: the shaft's outside or the hub's bore."),
            "offset": num("Distance of the keyway from the face's lower end (mm, default centred)."),
            "angle": num("Angle around the axis, as for radial holes (degrees).", default=0.0),
            "label": string("Label of the keyway feature."),
        },
        required=["torque_nm"],
        mutates=True,
        category="modify",
    )
    def key_check_tool(ctx: FreeCADContext, a: Dict[str, Any]):
        if a.get("object") and not a.get("face"):
            raise ToolError("give the face to cut the keyway into")
        geo = _keyway_geometry(ctx, a) if a.get("object") else None
        d = float(a["diameter"]) if a.get("diameter") else (geo["diameter"] if geo else None)
        if not d:
            raise ToolError("give the shaft diameter (or object and face)")
        length = a.get("length")
        if geo and geo["inner"] and not length:
            length = geo["face_length"]
        out = key_check(d, a["torque_nm"], length, a["hub"], a.get("allowable_pressure"), a["form"])
        if geo:
            out["keyway"] = _cut_keyway(ctx, a, geo, out)
        return out

    sec = {
        "section": enum("Cross-section.", list(SECTIONS)),
        "width": num("rectangle / rect_tube width (mm)."),
        "height": num("rectangle / rect_tube height, along the load (mm)."),
        "diameter": num("round / tube outside diameter (mm)."),
        "inner_diameter": num("tube inside diameter (mm)."),
        "wall": num("rect_tube wall (mm)."),
    }

    @reg.tool(
        "beam_calc",
        """
        Bending of a straight beam in a classic case: cantilever, simply supported or fixed at both ends, with a
        point load or a uniform load (give the total). Gives the largest moment, stress, deflection and the safety
        factor against yield, for a rectangle, round bar, tube or rectangular tube.
        """,
        dict(sec, **{
            "case": enum("Supports and load.", list(BEAM_CASES)),
            "length": num("Span (mm)."),
            "load": num("Point load, or the total uniform load (N)."),
            "position": num("Point load position from the fixed end (cantilever) or the left support (mm)."),
            "material": string("Material (default steel S235)."),
        }),
        required=["case", "length", "load", "section"],
        category="inspect",
    )
    def beam_calc(ctx, a: Dict[str, Any]):
        I, c, A = section_props(a["section"], a.get("width"), a.get("height"), a.get("diameter"),
                                a.get("inner_diameter"), a.get("wall"))
        m = material_props(a.get("material"))
        res = beam(a["case"], a["length"], a["load"], I, c, m["E"], a.get("position"))
        out = {"case": a["case"], "material": m["name"], "second_moment_mm4": r(I, 1), "area_mm2": r(A, 2),
               "max_moment_nm": r(res["max_moment_nmm"] / 1000.0, 3), "max_stress_mpa": r(res["max_stress"], 2),
               "max_deflection": r(res["max_deflection"], 4),
               "deflection_ratio": "L/%d" % int(round(float(a["length"]) / res["max_deflection"]))
               if res["max_deflection"] else None}
        if m["yield"]:
            out["safety_factor"] = r(m["yield"] / abs(res["max_stress"]), 2)
        return out

    @reg.tool(
        "belt_drive",
        """
        Timing belt drive on two pulleys (GT2, HTD, T, MXL, XL, L): pitch diameters, ratio, the belt with a whole
        number of teeth closest to the centre distance and the exact centre distance for it (or the centre
        distance for a given belt), teeth in mesh on the small pulley, wrap angle and speeds.
        """,
        {
            "profile": enum("Belt profile.", list(BELTS)),
            "teeth1": num("Teeth of one pulley."),
            "teeth2": num("Teeth of the other."),
            "center_distance": num("Wanted centre distance (mm)."),
            "belt_teeth": num("Or: teeth of the belt."),
            "rpm": num("Speed of the small pulley (rpm)."),
        },
        required=["profile", "teeth1", "teeth2"],
        category="inspect",
    )
    def belt_drive_tool(ctx, a: Dict[str, Any]):
        bt = a.get("belt_teeth")
        return belt_drive(a["profile"], int(a["teeth1"]), int(a["teeth2"]), a.get("center_distance"),
                          int(bt) if bt else None, a.get("rpm"))


# --------------------------------------------------------------------------------------------
# keyway geometry (FreeCAD)
# --------------------------------------------------------------------------------------------

def _keyway_geometry(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    from .hole_tools import _cylinder_info

    obj = ctx.get_shape_obj(a["object"])
    shape = document_shape(obj)
    name = parse_subelements([a["face"]], "Face")[0]
    idx = int(name[4:])
    if idx > len(shape.Faces):
        raise ToolError("%s has only %d faces" % (obj.Name, len(shape.Faces)))
    face = shape.Faces[idx - 1]
    if face.Surface.__class__.__name__ != "Cylinder":
        raise ToolError("%s of %s is not cylindrical" % (name, obj.Name))
    cyl = _cylinder_info(ctx, obj, face, name, allow_inside=True)
    return {"object": obj, "cyl": cyl, "radius": cyl["radius"], "diameter": 2 * cyl["radius"],
            "inner": cyl["inside"], "face_length": cyl["t1"] - cyl["t0"]}


def _cut_keyway(ctx: FreeCADContext, a: Dict[str, Any], geo: Dict[str, Any], key: Dict[str, Any]) -> Dict[str, Any]:
    import Part  # type: ignore

    from .print_pockets import _cut

    App = ctx.App
    length = float(key["length"])
    if length > geo["face_length"] + 1e-6:
        raise ToolError("the %s mm keyway is longer than the %s mm face" % (r(length, 3), r(geo["face_length"], 3)))
    offset = a.get("offset")
    z0 = float(offset) if offset is not None else (geo["face_length"] - length) / 2.0
    if z0 < -1e-6 or z0 + length > geo["face_length"] + 1e-6:
        raise ToolError("the keyway runs off the face: offset 0 to %s mm" % r(geo["face_length"] - length, 3))
    depth = key["hub_groove_depth"] if geo["inner"] else key["shaft_groove_depth"]
    # a hub keyway runs through (square ends); a shaft keyway has the key's form
    solid = keyway_solid(App, Part, geo["radius"], key["width"], depth, length, 0.0, geo["inner"],
                         round_ends=not geo["inner"] and a["form"] == "A")
    # frame: Z along the axis from the face's lower end, X towards the angle (as radial holes)
    cyl = geo["cyl"]
    x = cyl["direction"](float(a["angle"]))
    y = cyl["axis"].cross(x)
    z = cyl["axis"]
    m = App.Matrix(x.x, y.x, z.x, 0, x.y, y.y, z.y, 0, x.z, y.z, z.z, 0, 0, 0, 0, 1)
    solid.Placement = App.Placement(cyl["center"] + z * (cyl["t0"] + z0), App.Placement(m).Rotation)
    feat, before, workflow = _cut(ctx, geo["object"], solid, "keyway", a.get("label"))
    removed = before.Volume - feat.Shape.Volume
    return {"created": ctx.describe(feat, detail=True), "workflow": workflow, "depth": depth, "width": key["width"],
            "length": r(length, 3), "in": "hub bore" if geo["inner"] else "shaft", "removed_volume": r(removed, 3)}
