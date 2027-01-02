"""``bolt_joint``: how hard to tighten a metric bolt, and how deep it must engage a tapped hole.

Pure arithmetic, no FreeCAD. The user guide is docs/holes.md ("Bolt preload, torque and engagement").

Preload and torque follow VDI 2230-1 (2015), section 5.5, for a fully threaded shank:

* stress cross-section A_s = pi/4 * ((d2 + d3) / 2)^2, d2 = d - 0.649519 P, d3 = d - 1.226869 P;
* the assembly preload that uses ``utilization`` (default 0.9) of the yield strength R_p0.2 under the
  combined tension and thread torsion of tightening:
  F_M = nu R_p0.2 A_s / sqrt(1 + 3 (3/2 d2/d_0 (P / (pi d2) + 1.155 mu_G))^2), with d_0 = (d2 + d3) / 2;
* the tightening torque M_A = F_M (0.16 P + 0.58 d2 mu_G + mu_K D_Km / 2), D_Km = (d_w + d_h) / 2 (the
  head's bearing face diameter d_w min of ISO 4017 / ISO 4762, and the ISO 273 medium clearance hole).
  For M8 8.8, mu = 0.12, hex head this gives 18.6 kN and 24.6 N m, as VDI 2230 table A1.

Thread engagement: the internal thread of the tapped part strips in shear at the bolt's major diameter
over A = pi d m (P/2 + (d - D2) tan 30 deg) / P = 0.875 pi d m (basic profile). Its strength is
C tau_B A, with tau_B = (shear ratio) R_m of the tapped material (0.6 steels, stainless, copper alloys and
titanium; 0.7 aluminium; 0.9 grey cast iron; 0.6 plastics) and C = 0.75 for thread bending and the hole's
dilation. The engagement asked for is the one at which the internal thread holds the bolt's breaking
load R_m A_s, so the bolt breaks before the thread strips.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional, Tuple

from . import materials as mat
from . import part_tables as pt
from . import standards
from .registry import ToolError, ToolRegistry, enum, num, string

# property class: (R_p0.2 for d <= 16, for d > 16, R_m for d <= 16, for d > 16) in MPa; ISO 898-1, ISO 3506-1
PROPERTY_CLASSES: Dict[str, Tuple[float, float, float, float]] = {
    "4.6": (240, 240, 400, 400), "5.6": (300, 300, 500, 500), "8.8": (640, 660, 800, 830),
    "10.9": (940, 940, 1040, 1040), "12.9": (1100, 1100, 1220, 1220),
    "A2-70": (450, 450, 700, 700), "A4-70": (450, 450, 700, 700), "A4-80": (600, 600, 800, 800),
}
HEADS = ["socket", "hex"]
# bearing face diameter d_w min (mm): ISO 4017 / 4014 hex heads, ISO 4762 socket heads
BEARING_DW: Dict[str, Dict[str, float]] = {
    "hex": {"M3": 4.57, "M4": 5.88, "M5": 6.88, "M6": 8.88, "M8": 11.63, "M10": 14.63, "M12": 16.63, "M14": 19.64,
            "M16": 22.49, "M20": 28.19, "M24": 33.61},
    "socket": {"M3": 5.07, "M4": 6.53, "M5": 8.03, "M6": 9.38, "M8": 12.33, "M10": 15.33, "M12": 17.23, "M14": 20.17,
               "M16": 23.17, "M20": 28.87, "M24": 34.81},
}
FRICTION = 0.12  # oiled, zinc-plated or black-oxide screws (VDI 2230 table A5: 0.10 to 0.16)
UTILIZATION = 0.9
STRIP_FACTOR = 0.75  # C: thread bending and the tapped hole's dilation
SHEAR_RATIO = {"aluminium": 0.7, "cast iron": 0.9}  # tau_B / R_m; others 0.6
# tensile strength R_m (MPa) of the material library's entries, for the tapped part
TENSILE: Dict[str, float] = {m.key: float(m.tensile_strength_mpa) for m in mat.MATERIALS if m.tensile_strength_mpa}
# what a thread cannot be cut in, or where this metal-thread rule says nothing
NO_THREAD = {"elastomer": "rubber does not hold a thread", "ceramic": "glass and ceramics are not tapped",
             "magnet": "sintered magnets are brittle and are not tapped",
             "concrete": "concrete takes anchors, not tapped threads", "wood": "wood takes wood screws; their "
             "holding power depends on the grain", "composite": "a laminate's thread strips between its plies; "
             "use an insert"}


def _r(x: float, n: int = 2) -> float:
    return round(x, n)


def thread_geometry(size: str) -> Dict[str, float]:
    s = standards.normalize_size(size)
    if standards.thread_family(s) not in ("metric", "metric_fine"):
        raise ToolError("bolt_joint covers metric screw threads (M3 to M24, coarse or fine), not %s" % s)
    d, P = standards.nominal_diameter(s), standards.pitch(s)
    d2, d3 = d - 0.649519 * P, d - 1.226869 * P
    d0 = (d2 + d3) / 2.0
    return {"d": d, "pitch": P, "d2": d2, "d3": d3, "d0": d0, "stress_area": math.pi / 4.0 * d0 * d0}


def preload(size: str, property_class: str = "8.8", friction: float = FRICTION, head_friction: Optional[float] = None,
            utilization: float = UTILIZATION, head: str = "socket", torque: Optional[float] = None) -> Dict[str, Any]:
    """Assembly preload and tightening torque (VDI 2230, see the module docstring). With ``torque`` (N m) the
    preload that torque gives, and the share of the yield strength it uses."""
    if property_class not in PROPERTY_CLASSES:
        raise ToolError("unknown property class %r; use one of %s" % (property_class, ", ".join(PROPERTY_CLASSES)))
    if not 0.04 <= friction <= 0.3:
        raise ToolError("friction must be between 0.04 and 0.3 (0.12 for oiled screws)")
    mu_k = friction if head_friction is None else float(head_friction)
    if not 0.04 <= mu_k <= 0.3:
        raise ToolError("head_friction must be between 0.04 and 0.3")
    if not 0.1 <= utilization <= 1.0:
        raise ToolError("utilization must be between 0.1 and 1 (VDI 2230 uses 0.9)")
    if head not in HEADS:
        raise ToolError("head must be one of %s" % ", ".join(HEADS))
    g = thread_geometry(size)
    s = standards.normalize_size(size)
    base = standards.nominal_size(s)
    d, P, d2, d0, As = g["d"], g["pitch"], g["d2"], g["d0"], g["stress_area"]
    big = d > 16
    rp, rm = PROPERTY_CLASSES[property_class][1 if big else 0], PROPERTY_CLASSES[property_class][3 if big else 2]
    k = 1.5 * d2 / d0 * (P / (math.pi * d2) + 1.155 * friction)
    fm = utilization * rp * As / math.sqrt(1.0 + 3.0 * k * k)
    dw = BEARING_DW[head].get(base)
    if dw is None:  # sizes between the table's rows: 90% of the head's outside
        kind = "socket_head_cap_screw" if head == "socket" else "hex_head_screw"
        try:
            dw = 0.9 * pt.screw_head(kind, base)["bearing_diameter"]
        except (KeyError, ValueError):
            raise ToolError("there is no %s head table for %s" % (head, base))
    dh = standards.clearance(s, "normal")
    dkm = (dw + dh) / 2.0
    pitch_part, thread_part, head_part = 0.16 * P, 0.58 * d2 * friction, mu_k * dkm / 2.0
    if torque is not None:
        if torque <= 0:
            raise ToolError("torque must be positive (N m)")
        fm = torque * 1000.0 / (pitch_part + thread_part + head_part)
        utilization = _r(fm / As * math.sqrt(1.0 + 3.0 * k * k) / rp, 3)
    ma = fm * (pitch_part + thread_part + head_part) / 1000.0
    tension = fm / As
    torsion = fm * (d2 / 2.0) * (P / (math.pi * d2) + 1.155 * friction) / (math.pi / 16.0 * d0 ** 3)
    equivalent = tension * math.sqrt(1.0 + 3.0 * k * k)  # VDI 2230: torsion counted as the yielding thread carries it
    return {
        "size": s, "property_class": property_class, "standard": "VDI 2230-1",
        "stress_area_mm2": _r(As), "yield_strength_mpa": rp, "tensile_strength_mpa": rm,
        "friction": {"thread": friction, "head": mu_k}, "utilization": utilization,
        "preload_kn": _r(fm / 1000.0), "tightening_torque_nm": _r(ma, 1),
        "torque_split": {"pitch": _r(pitch_part / (pitch_part + thread_part + head_part), 3),
                         "thread_friction": _r(thread_part / (pitch_part + thread_part + head_part), 3),
                         "head_friction": _r(head_part / (pitch_part + thread_part + head_part), 3)},
        "stresses_mpa": {"tension": _r(tension, 1), "torsion": _r(torsion, 1), "equivalent": _r(equivalent, 1)},
        "bearing_diameter_mm": _r(dw), "hole_diameter_mm": _r(dh),
        "breaking_load_kn": _r(rm * As / 1000.0),
    }


def tensile_of(material: str) -> Tuple[str, str, float]:
    """(name, category, typical R_m in MPa) of a material from the library."""
    found = mat.find_material(material, library=None)
    m = found.material
    if m is not None and m.category in NO_THREAD:
        raise ToolError("no thread engagement for %s: %s" % (m.name, NO_THREAD[m.category]))
    if m is None or m.key not in TENSILE:
        raise ToolError("no tensile strength for %s here; give tensile_strength_mpa" % found.name)
    return m.name, m.category, TENSILE[m.key]


def engagement(size: str, property_class: str, tapped_rm: float, category: str = "",
               length: Optional[float] = None) -> Dict[str, Any]:
    """The engagement the tapped part's thread needs to outlast the bolt, and (given ``length``) how a given
    engagement compares (see the module docstring)."""
    if tapped_rm <= 0:
        raise ToolError("tensile_strength_mpa must be positive")
    g = thread_geometry(size)
    d = g["d"]
    big = d > 16
    rm_bolt = PROPERTY_CLASSES[property_class][3 if big else 2]
    bolt = rm_bolt * g["stress_area"]
    ratio = SHEAR_RATIO.get(category, 0.6)
    per_mm = STRIP_FACTOR * ratio * tapped_rm * 0.875 * math.pi * d  # N per mm of engagement
    need = bolt / per_mm
    out: Dict[str, Any] = {"tapped_tensile_strength_mpa": tapped_rm, "shear_ratio": ratio,
                           "bolt_breaking_load_kn": _r(bolt / 1000.0),
                           "minimum_engagement_mm": _r(need, 1), "minimum_engagement_d": _r(need / d),
                           "stripping_kn_per_mm": _r(per_mm / 1000.0, 3)}
    if need < 0.8 * d:
        out["note"] = ("the tapped material is strong enough that a standard nut height (0.8 d) would do; use at "
                       "least 1 d in a tapped hole")
    if length is not None:
        if length <= 0:
            raise ToolError("engagement must be positive")
        strip = per_mm * length
        out.update({"engagement_mm": _r(length, 2), "stripping_load_kn": _r(strip / 1000.0),
                    "strength_ratio": _r(strip / bolt), "bolt_breaks_first": strip >= bolt})
    return out


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "bolt_joint",
        """
        Bolt calculations for metric screws (no model needed): the assembly preload and tightening torque
        (VDI 2230: property class 8.8 / 10.9 / 12.9 / A2-70 / A4-80, thread and head friction, using 90% of
        the yield strength), the stresses while tightening, and with tapped_material (or
        tensile_strength_mpa) the thread engagement a tapped hole needs so the bolt breaks before the
        thread strips; give engagement to check a depth you have.
        """,
        {
            "size": string("Metric screw size, M3 to M24, coarse or fine: 'M8', 'M10x1.25'."),
            "property_class": enum("Screw property class (ISO 898-1, ISO 3506-1 for A2 / A4 stainless).",
                                   list(PROPERTY_CLASSES), default="8.8"),
            "friction": num("Thread friction coefficient mu_G: 0.12 oiled (default), 0.08 to 0.10 with MoS2 paste, "
                            "0.14 to 0.18 dry or stainless.", minimum=0),
            "head_friction": num("Head bearing friction mu_K (default: as friction).", minimum=0),
            "utilization": num("Fraction of the yield strength used when tightening (default 0.9).", minimum=0),
            "torque": num("A tightening torque in N*m: the preload it gives, instead of the one for utilization.",
                          minimum=0),
            "head": enum("Head whose bearing face sets the friction radius.", HEADS, default="socket"),
            "tapped_material": string("Material of the part the screw is tapped into, e.g. 'aluminium 6061', "
                                      "'S235', 'grey cast iron', 'PA12'."),
            "tensile_strength_mpa": num("Tensile strength of the tapped material, instead of tapped_material's "
                                        "typical value.", minimum=0),
            "engagement": num("Thread engagement to check, mm.", minimum=0),
        },
        required=["size"],
        mutates=False,
        category="inspect",
    )
    def bolt_joint(ctx: Any, a: Dict[str, Any]):
        try:
            out = preload(a["size"], a.get("property_class") or "8.8", float(a.get("friction") or FRICTION),
                          a.get("head_friction"), float(a.get("utilization") or UTILIZATION), a.get("head") or "socket",
                          float(a["torque"]) if a.get("torque") is not None else None)
        except ValueError as exc:
            raise ToolError(str(exc))
        name, category, rm = None, "", a.get("tensile_strength_mpa")
        if a.get("tapped_material"):
            name, category, typical = tensile_of(a["tapped_material"])
            rm = rm if rm is not None else typical
        if rm is not None:
            e = engagement(out["size"], out["property_class"], float(rm), category,
                           float(a["engagement"]) if a.get("engagement") is not None else None)
            if name:
                e["tapped_material"] = name
            out["engagement"] = e
        elif a.get("engagement") is not None:
            raise ToolError("to check an engagement, give tapped_material or tensile_strength_mpa")
        out["notes"] = ["tightening torque scatters with friction: a torque wrench gives about +-20% preload",
                        "values for a fully threaded shank at room temperature; check the joint's clamped parts "
                        "for surface pressure under the head"]
        return out
