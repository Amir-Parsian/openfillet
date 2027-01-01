"""Shop-floor numbers for sheet metal parts: gauges, springback, press brake force and die, a bend
order, grain direction, the blank and how many fit on a stock sheet. Pure Python (no FreeCAD).

The formulas are the usual press brake rules of thumb; each result says so, and a fabricator's own
numbers (their bend table, their tonnage chart) are better.

Sources:

- Gauges: Manufacturers' Standard Gauge for steel sheet, galvanized steel and stainless steel (as
  published in steel supplier tables); aluminium, copper and brass in Brown & Sharpe (AWG) gauge,
  d = 0.005 in x 92^((36 - n) / 39).
- Springback: Ri / Rf = 4 (Ri Y / (E t))^3 - 3 (Ri Y / (E t)) + 1, with the bend angle scaled by
  (Ri + t / 2) / (Rf + t / 2) (Kalpakjian & Schmid, Manufacturing Engineering and Technology, 16.5).
- Air bending force: F [kN] = 1.42 x Rm [MPa] x t^2 [mm^2] x L [m] / V [mm], the press brake makers'
  formula (for example Trumpf's and Amada's bending charts); V die about 8 x t (6 x t for thin, 10-12 x t
  for thick sheet), inside radius in air bending about V / 6, smallest flange about 0.7 x V.
"""

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .registry import ToolError

INCH = 25.4

# Manufacturers' Standard Gauge, inches
STEEL_GAUGE = {3: 0.2391, 4: 0.2242, 5: 0.2092, 6: 0.1943, 7: 0.1793, 8: 0.1644, 9: 0.1495, 10: 0.1345,
               11: 0.1196, 12: 0.1046, 13: 0.0897, 14: 0.0747, 15: 0.0673, 16: 0.0598, 17: 0.0538, 18: 0.0478,
               19: 0.0418, 20: 0.0359, 21: 0.0329, 22: 0.0299, 23: 0.0269, 24: 0.0239, 25: 0.0209, 26: 0.0179,
               28: 0.0149, 30: 0.0120}
GALVANIZED_GAUGE = {8: 0.1681, 9: 0.1532, 10: 0.1382, 11: 0.1233, 12: 0.1084, 13: 0.0934, 14: 0.0785,
                    15: 0.0710, 16: 0.0635, 17: 0.0575, 18: 0.0516, 19: 0.0456, 20: 0.0396, 22: 0.0336,
                    24: 0.0276, 26: 0.0217, 28: 0.0187, 30: 0.0157}
STAINLESS_GAUGE = {7: 0.1875, 8: 0.1719, 9: 0.1563, 10: 0.1406, 11: 0.1250, 12: 0.1094, 13: 0.0940,
                   14: 0.0781, 15: 0.0700, 16: 0.0625, 17: 0.0560, 18: 0.0500, 19: 0.0440, 20: 0.0375,
                   22: 0.0312, 24: 0.0250, 26: 0.0187, 28: 0.0150, 30: 0.0125}
GAUGE_SYSTEMS = ["steel", "galvanized", "stainless", "aluminium"]
AWG_RANGE = (0, 30)

# Typical sheet grades for each K-factor class, when the material table has no better numbers:
# soft = aluminium 5052-H32, medium = cold-rolled mild steel (DC01 / 1008), hard = stainless 304 annealed.
CLASS_PROPERTIES = {
    "soft": {"name": "aluminium 5052-H32", "youngs_modulus_gpa": 70.3, "yield_strength_mpa": 193.0,
             "tensile_strength_mpa": 228.0, "density": 2680.0},
    "medium": {"name": "cold-rolled mild steel", "youngs_modulus_gpa": 205.0, "yield_strength_mpa": 240.0,
               "tensile_strength_mpa": 380.0, "density": 7850.0},
    "hard": {"name": "stainless steel 304", "youngs_modulus_gpa": 193.0, "yield_strength_mpa": 215.0,
             "tensile_strength_mpa": 515.0, "density": 8000.0},
}

V_DIES = (4.0, 6.0, 8.0, 10.0, 12.0, 16.0, 20.0, 25.0, 32.0, 40.0, 50.0, 63.0, 80.0, 100.0, 125.0, 160.0, 200.0)
FORCE_FACTOR = 1.42
MIN_FLANGE_PER_V = 0.7
AIR_RADIUS_PER_V = 1.0 / 6.0

DEFAULT_STOCK_SHEET = (2500.0, 1250.0)  # mm, the common 2.5 x 1.25 m sheet
DEFAULT_SHEET_MARGIN = 10.0  # mm unused along the sheet's edges (clamps, edge trim)
DEFAULT_PART_SPACING = 5.0  # mm between blanks (kerf and web)

GRAIN = ["x", "y"]
ALONG_GRAIN_DEG = 30.0  # a bend line within this of the rolling direction is "along the grain"
GRAIN_RISK_RATIO = 2.0  # inside radius below this x thickness: tight


def _fmt(x: float) -> str:
    s = ("%.3f" % x).rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _r(x: float, nd: int = 3) -> float:
    v = round(x, nd)
    return 0.0 if v == 0 else v


# ----------------------------------------------------------------------------------------------
# gauges
# ----------------------------------------------------------------------------------------------

def gauge_system(material: Optional[str], material_class: Optional[str] = None) -> str:
    """Which gauge table a material uses: stainless, galvanized, aluminium (B&S, also copper and brass) or steel."""
    text = (material or "").lower()
    if "stainless" in text or "inox" in text or text.startswith("ss") or material_class == "hard":
        return "stainless"
    if "galv" in text or "zinc" in text:
        return "galvanized"
    if any(w in text for w in ("alumin", "copper", "brass", "bronze")) or material_class == "soft":
        return "aluminium"
    return "steel"


def gauge_thickness(gauge: Any, system: str) -> float:
    """Sheet thickness in mm for a gauge number in a gauge system."""
    try:
        n = float(gauge)
    except (TypeError, ValueError):
        raise ToolError("gauge must be a gauge number such as 16, got %r" % (gauge,))
    if n != int(n):
        raise ToolError("gauge must be a whole number, got %s" % _fmt(n))
    n = int(n)
    if system == "aluminium":
        if not AWG_RANGE[0] <= n <= AWG_RANGE[1]:
            raise ToolError("aluminium (Brown & Sharpe) gauges go from %d to %d, not %d" % (AWG_RANGE + (n,)))
        return round(0.005 * 92 ** ((36 - n) / 39.0) * INCH, 3)
    table = {"steel": STEEL_GAUGE, "galvanized": GALVANIZED_GAUGE, "stainless": STAINLESS_GAUGE}.get(system)
    if table is None:
        raise ToolError("gauge system must be one of %s" % ", ".join(GAUGE_SYSTEMS))
    if n not in table:
        raise ToolError("%s sheet has no gauge %d; gauges in the table: %s" % (
            system, n, ", ".join(str(k) for k in sorted(table))))
    return round(table[n] * INCH, 3)


# ----------------------------------------------------------------------------------------------
# bend table interpolation
# ----------------------------------------------------------------------------------------------

def interpolate_k(rows: Sequence[Dict[str, Any]], t: float, radius: float, k_of) -> Optional[Tuple[float, str]]:
    """K-factor between two bend table rows: rows of the same thickness by radius, else all rows by
    R / t. ``k_of(row)`` gives a row's K-factor. None when the bend is outside the table's range."""
    same = [row for row in rows if abs(row["thickness"] - t) <= 1e-6]
    tries = []
    if len(same) >= 2:
        tries.append((sorted((row["radius"], k_of(row)) for row in same), radius, "radius"))
    # outside the rows of its thickness (or with fewer than two of them): by R/t over all rows
    tries.append((sorted((row["radius"] / row["thickness"], k_of(row)) for row in rows), radius / t, "R/t"))
    for pts, x, unit in tries:
        for (x0, k0), (x1, k1) in zip(pts, pts[1:]):
            if x0 - 1e-9 <= x <= x1 + 1e-9 and x1 > x0 + 1e-12:
                k = k0 + (k1 - k0) * (x - x0) / (x1 - x0)
                return k, "bend table, interpolated by %s between %s and %s" % (unit, _fmt(x0), _fmt(x1))
    return None


# ----------------------------------------------------------------------------------------------
# material numbers
# ----------------------------------------------------------------------------------------------

def bending_properties(material_class: str, table_material: Any = None,
                       tensile_strength_mpa: Optional[float] = None) -> Dict[str, Any]:
    """E, yield and tensile strength and density for springback, force and mass: the table material's
    where it has them, else the typical sheet grade for the K-factor class."""
    base = CLASS_PROPERTIES.get(material_class, CLASS_PROPERTIES["medium"])
    out = dict(base)
    out["source"] = "typical %s (%s class)" % (base["name"], material_class)
    if table_material is not None:
        took = []
        for key in ("youngs_modulus_gpa", "yield_strength_mpa", "tensile_strength_mpa"):
            value = getattr(table_material, key, None)
            if value:
                out[key] = float(value)
                took.append(key)
        if getattr(table_material, "density", None):
            out["density"] = float(table_material.density)
        if "tensile_strength_mpa" in took:
            out["source"] = table_material.name
        elif took:
            out["source"] = "%s (E and yield); tensile strength of typical %s" % (table_material.name, base["name"])
    if tensile_strength_mpa:
        out["tensile_strength_mpa"] = float(tensile_strength_mpa)
        out["source"] += "; tensile strength given"
    return out


# ----------------------------------------------------------------------------------------------
# springback
# ----------------------------------------------------------------------------------------------

def springback(angle: float, radius: float, t: float, e_gpa: float, yield_mpa: float) -> Dict[str, float]:
    """How far a bend of ``angle`` degrees and inside ``radius`` opens after the tool lifts, and the
    angle and radius to bend to so that it ends up at ``angle`` and ``radius``. ``air_bendable`` is False
    when that angle is past 180 degrees: the radius is so large for the sheet that the bend springs back
    too far to air bend it (it is bottomed, coined or rolled instead)."""
    e = e_gpa * 1000.0
    # the formula gives the radius after springback (Rf) from the radius under load (Ri): solve for Ri
    target = radius

    def released(ri: float) -> float:
        x = ri * yield_mpa / (e * t)
        ratio = 4 * x ** 3 - 3 * x + 1
        return ri / ratio if ratio > 1e-6 else float("inf")

    # released() grows with ri up to the elastic limit (ri Y / (E t) = 1/2, where it is infinite): a radius
    # under load beyond that leaves no permanent bend, so the search stays below it
    lo, hi = 1e-6, min(target, 0.5 * e * t / yield_mpa)
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if released(mid) < target:
            lo = mid
        else:
            hi = mid
    ri = 0.5 * (lo + hi)
    ks = (ri + t / 2.0) / (radius + t / 2.0)  # final angle / angle under load
    bend_to = angle / ks
    return {"factor": ks, "bend_to": bend_to, "springback": bend_to - angle, "radius_under_load": ri,
            "air_bendable": bend_to <= 180.0 + 1e-9}


# ----------------------------------------------------------------------------------------------
# press brake: die, force, smallest flange
# ----------------------------------------------------------------------------------------------

def v_die(t: float) -> float:
    """The usual V die opening for sheet ``t``: 6 x t up to 1 mm... 8 x t up to 3 mm... 10 x t to 8 mm, 12 x t above,
    rounded to the nearest standard die."""
    ideal = t * (6.0 if t < 1.0 else 8.0 if t <= 3.0 else 10.0 if t <= 8.0 else 12.0)
    return min(V_DIES, key=lambda v: (abs(v - ideal), v))


def bend_force_kn(t: float, length: float, v: float, tensile_mpa: float) -> float:
    """Air bending force in kN for a bend ``length`` mm long."""
    return FORCE_FACTOR * tensile_mpa * t * t * (length / 1000.0) / v


def press_brake(bends: Sequence[Any], t: float, props: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Per bend: angle to bend to, springback, V die, force; and a summary for the part."""
    v = v_die(t)
    rows = []
    for b in bends:
        sb = springback(b.angle if b.kind != "hem" else 180.0, b.radius, t, props["youngs_modulus_gpa"],
                        props["yield_strength_mpa"])
        row: Dict[str, Any] = {"id": b.id, "springback_deg": _r(sb["springback"], 2),
                               "force_kn": _r(bend_force_kn(t, b.span, v, props["tensile_strength_mpa"]), 2)}
        if b.kind == "hem":
            row["bend_to_deg"] = None
            row["press_note"] = "hem: pre-bend to about 30-45 degrees, then flatten"
        elif not sb["air_bendable"]:
            row["bend_to_deg"] = None
            row["press_note"] = ("springs back too far to air bend (it would need %s degrees): inside radius %s mm is "
                                 "large for %s mm sheet; bottom or roll it, or use a smaller radius" % (
                                     _fmt(round(sb["bend_to"])), _fmt(b.radius), _fmt(t)))
        else:
            row["bend_to_deg"] = _r(sb["bend_to"], 2)
        rows.append(row)
    summary: Dict[str, Any] = {
        "v_die_mm": v, "air_bend_radius_mm": _r(v * AIR_RADIUS_PER_V, 2),
        "min_flange_mm": _r(v * MIN_FLANGE_PER_V, 2),
        "max_force_kn": _r(max([row["force_kn"] for row in rows] or [0.0]), 2),
        "force_per_metre_kn": _r(bend_force_kn(t, 1000.0, v, props["tensile_strength_mpa"]), 1),
        "material": props["source"],
        "note": "rules of thumb for air bending (V die about 8 x t, F = 1.42 Rm t^2 L / V); check with your press brake "
                "and tooling charts",
    }
    return rows, summary


# ----------------------------------------------------------------------------------------------
# bend order
# ----------------------------------------------------------------------------------------------

def bend_order(bends: Sequence[Any], flanges: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A suggested order: bends on flanges (lips, hems on a flange) before the bends that carry them,
    so each is made while its flange is still flat; at each depth, short bends before long ones and
    opposite edges one after the other; hems closed last."""
    by_id = {b.id: b for b in bends}

    def depth(b) -> int:
        d, cur = 0, b
        while cur.parent != "base" and cur.parent in by_id and d < 50:
            d += 1
            cur = by_id[cur.parent]
        return d

    order = sorted(bends, key=lambda b: (-depth(b), b.span, b.id))
    out = []
    for i, b in enumerate(order, 1):
        d = depth(b)
        f = flanges.get(b.id) or {}
        if b.kind == "hem":
            why = "hem: pre-bend now, close it after the other bends on its face"
        elif d > 0:
            why = "on flange %s: bend it while %s is still flat" % (b.parent, b.parent)
        else:
            why = "on the base edge %s" % b.edge
        item = {"step": i, "bend": b.id, "why": why}
        if f.get("jog_of"):
            item["why"] = "second bend of jog %s" % f["jog_of"]
        out.append(item)
    return out


# ----------------------------------------------------------------------------------------------
# grain direction
# ----------------------------------------------------------------------------------------------

def angle_to_grain(line: Tuple[Tuple[float, float], Tuple[float, float]], grain: str) -> float:
    """Angle in degrees (0..90) between a bend line in the flat pattern and the rolling direction."""
    (x0, y0), (x1, y1) = line
    ang = math.degrees(math.atan2(y1 - y0, x1 - x0))
    ref = 0.0 if grain == "x" else 90.0
    d = abs((ang - ref) % 180.0)
    return min(d, 180.0 - d)


def grain_relation(angle: float) -> str:
    if angle <= ALONG_GRAIN_DEG + 1e-9:
        return "along the grain"
    if angle >= 90.0 - ALONG_GRAIN_DEG - 1e-9:
        return "across the grain"
    return "at %s degrees to the grain" % _fmt(round(angle))


# ----------------------------------------------------------------------------------------------
# blank and nesting
# ----------------------------------------------------------------------------------------------

def nest(blank: Tuple[float, float], sheet: Tuple[float, float], spacing: float = DEFAULT_PART_SPACING,
         margin: float = DEFAULT_SHEET_MARGIN, turned: Optional[bool] = None) -> Dict[str, Any]:
    """How many rectangular blanks fit on a sheet in a grid, the blank turned the better way, or only
    as ``turned`` says (to keep the grain)."""
    usable = (sheet[0] - 2 * margin, sheet[1] - 2 * margin)
    best = None
    options = [(o, t) for o, t in ((blank, False), ((blank[1], blank[0]), True)) if turned is None or t == turned]
    for (w, h), turned in options:
        if w <= 0 or h <= 0:
            continue
        nx = int(math.floor((usable[0] + spacing) / (w + spacing) + 1e-9)) if usable[0] >= w else 0
        ny = int(math.floor((usable[1] + spacing) / (h + spacing) + 1e-9)) if usable[1] >= h else 0
        if best is None or nx * ny > best[0]:
            best = (nx * ny, nx, ny, turned)
    count, nx, ny, turned = best or (0, 0, 0, False)
    return {"per_sheet": count, "grid": [nx, ny], "turned": turned}


def blank_summary(size: Tuple[float, float], area: float, t: float, density: float,
                  sheet: Optional[Sequence[float]] = None, grain: Optional[str] = None) -> Dict[str, Any]:
    """The blank's size, area and mass, and how many fit on a stock sheet with how much scrap."""
    stock = (float(sheet[0]), float(sheet[1])) if sheet else DEFAULT_STOCK_SHEET
    # rolled sheet has its grain along its length (the stock sheet's first size): the blank's grain goes there
    n = nest(size, stock, turned=None if not grain else grain == "y")
    out: Dict[str, Any] = {
        "size_mm": [_r(size[0], 2), _r(size[1], 2)], "area_mm2": _r(area, 1),
        "mass_kg": _r(area * t * density * 1e-9, 4), "bounding_rectangle_mass_kg": _r(size[0] * size[1] * t * density * 1e-9, 4),
        "stock_sheet_mm": [_r(stock[0], 1), _r(stock[1], 1)], "per_sheet": n["per_sheet"], "grid": n["grid"],
        "turned_on_sheet": n["turned"],
    }
    if n["per_sheet"]:
        out["material_used_percent"] = _r(100.0 * n["per_sheet"] * area / (stock[0] * stock[1]), 1)
        out["sheet_mass_per_part_kg"] = _r(stock[0] * stock[1] * t * density * 1e-9 / n["per_sheet"], 4)
    else:
        out["warning"] = "the blank does not fit on the %s x %s mm sheet" % (_fmt(stock[0]), _fmt(stock[1]))
    out["note"] = ("rectangular grid nesting, %s mm between blanks and %s mm along the sheet's edges%s; nesting software "
                   "fits more" % (_fmt(DEFAULT_PART_SPACING), _fmt(DEFAULT_SHEET_MARGIN),
                                  ", the blank's grain (%s) along the sheet's length (the rolling direction)" % grain
                                  if grain else ""))
    return out


# ----------------------------------------------------------------------------------------------
# setup sheet (CSV)
# ----------------------------------------------------------------------------------------------

SETUP_COLUMNS = ["step", "bend", "direction", "angle_deg", "bend_to_deg", "springback_deg", "inside_radius_mm",
                 "k_factor", "bend_allowance_mm", "bend_deduction_mm", "length_mm", "force_kn", "to_grain", "note"]


def setup_rows(bends: Sequence[Dict[str, Any]], order: Sequence[Dict[str, Any]]) -> List[List[str]]:
    """The press brake setup sheet's rows, in the bend order."""
    by_id = {b["id"]: b for b in bends}
    steps = [o["bend"] for o in order] or [b["id"] for b in bends]
    out = []
    for i, bid in enumerate(steps, 1):
        b = by_id.get(bid)
        if b is None:
            continue
        cells = {"step": i, "bend": bid, "direction": (b.get("direction") or "").upper(),
                 "angle_deg": b.get("angle"), "bend_to_deg": b.get("bend_to_deg"),
                 "springback_deg": b.get("springback_deg"), "inside_radius_mm": b.get("inside_radius"),
                 "k_factor": b.get("k_factor"), "bend_allowance_mm": b.get("bend_allowance"),
                 "bend_deduction_mm": b.get("bend_deduction"), "length_mm": b.get("width", b.get("length")),
                 "force_kn": b.get("force_kn"), "to_grain": b.get("to_grain"),
                 "note": b.get("press_note") or b.get("note")}
        out.append(["" if cells[c] is None else (_fmt(cells[c]) if isinstance(cells[c], float) else
                                                 _text_cell(cells[c])) for c in SETUP_COLUMNS])
    return out


def _text_cell(value: Any) -> str:
    """A CSV cell that a spreadsheet shows as text: one starting like a formula (=, +, -, @, tab or
    carriage return) gets a leading apostrophe, so Excel or LibreOffice does not run it."""
    text = str(value)
    if isinstance(value, str) and text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text
