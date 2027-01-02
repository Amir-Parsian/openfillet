"""Rough manufacturing cost estimates: 3D printing (FDM, SLA), CNC milling and turning, laser-cut, bent
sheet metal and injection moulding. Plain data and arithmetic, no FreeCAD, so every rule is unit-tested;
``cost_tools`` measures the part and calls these.

Every rate is a parameter with a default below. The defaults are typical of a small European job shop
or print service in 2025 and are meant to give the order of magnitude and the split between material,
machine time and setup, not a price: real quotes depend on the shop, the tolerances, finishes,
inspection and the market. Results always say so.

Sources and basis of the defaults:

* Material prices (``PRICE_PER_KG``): indicative small-quantity prices, late 2025, as published in
  the public price lists of European metal and plastics stockholders (bar and plate, cut to size) and
  filament makers (1 kg spools). They move with the market (aluminium and copper especially).
* Metal removal rates (``REMOVAL``): conservative roughing rates for a 3-axis machining centre with
  solid carbide end mills, from the cutting data of tooling catalogues (chip load x spindle speed x
  width x depth), lowered for small parts and averaged with finishing passes.
* Turning rates (``TURNING``): conservative roughing and finishing rates for a 2-axis CNC lathe with
  carbide inserts, from the cutting data of insert makers (cutting speed x feed x depth of cut),
  lowered for small diameters, interrupted cuts and finishing passes. Bar sizes (``BAR_SIZES``): the
  common diameters of drawn and peeled round bar in stockholders' lists.
* Laser cutting speeds (``LASER_SPEED``): fibre laser (3 to 6 kW) cutting speeds as published by
  laser makers, for nitrogen (stainless, aluminium) and oxygen (mild steel) cutting, rounded down.
* Printing: the slicer module's rough model (``slicing.results.rough_estimate``: shell, infill,
  supports, flow rates) for FDM; SLA from the layer count and a typical layer time.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

PROCESSES = ["fdm", "sla", "metal_printing", "cnc", "cnc_turning", "sheet_metal", "injection_molding"]
DEFAULT_QUANTITIES = [1, 10, 100]
MOLDING_QUANTITIES = [100, 1000, 10000]  # injection moulding's default batches
COMPARE_QUANTITIES = [1, 10, 100, 1000, 10000]  # process compare when moulding is one of them
DISCLAIMER = ("A rough estimate from the geometry and the rates listed, not a quote: real prices depend on the "
              "shop, tolerances, finishes, inspection and the market. Ask a supplier for a quote.")

# material key (materials.MATERIALS): price per kg, EUR (stock for metals, wood, POM, PEEK; filament for the
# printing plastics)
PRICE_PER_KG: Dict[str, float] = {
    "al-6061-t6": 7.0, "al-6082-t6": 6.0, "al-7075-t6": 14.0,
    "steel-s235": 1.6, "steel-s355": 1.9, "steel-1018": 2.2,
    "ss-304": 6.0, "ss-316": 8.0,
    "brass-c36000": 9.5, "copper-c11000": 12.0,
    "ti-6al-4v": 45.0, "cast-iron-gjl-250": 2.5,
    "pla": 22.0, "petg": 24.0, "abs": 22.0, "asa": 30.0, "pa12": 60.0, "pc": 35.0,
    "pom-c": 12.0, "peek": 160.0,
    "oak-white": 4.0, "pine-scots": 1.2, "mdf": 0.8,
    "ndfeb": 60.0,
}
# by material category, when the material is not in the table above. The other categories of the material
# library (nickel alloys, magnesium, zinc, lead and tungsten, rubber, laminates, glass and ceramics,
# concrete) have no typical price: an estimate for them needs price_per_kg.
PRICE_BY_CATEGORY: Dict[str, float] = {"aluminium": 7.0, "steel": 1.8, "stainless steel": 7.0, "copper alloy": 10.0,
                                       "titanium": 45.0, "cast iron": 2.5, "plastic": 25.0, "wood": 2.0,
                                       "magnet": 60.0}
RESIN_PRICE_PER_KG = 60.0  # standard SLA resin, 1 kg bottles
RESIN_DENSITY = 1150.0  # kg/m^3

# injection moulding grades (pellets in 25 kg bags), EUR per kg: indicative European prices, late 2025
PELLET_PRICE_PER_KG: Dict[str, float] = {
    "abs": 2.6, "pla": 3.0, "petg": 3.0, "asa": 3.5, "pa12": 9.0, "pc": 4.0, "pom-c": 3.0, "peek": 95.0,
}
PELLET_PRICE_DEFAULT = 3.5  # other plastics

# metal powder for laser powder bed fusion, EUR per kg (gas-atomised, 15-45 um, indicative, late 2025)
POWDER_PRICE_PER_KG: Dict[str, float] = {"al-6061-t6": 70.0, "al-6082-t6": 70.0, "al-7075-t6": 90.0, "ss-304": 50.0,
                                         "ss-316": 50.0, "ti-6al-4v": 300.0, "copper-c11000": 90.0}
POWDER_BY_CATEGORY: Dict[str, float] = {"aluminium": 70.0, "stainless steel": 50.0, "steel": 60.0,
                                        "titanium": 300.0, "copper alloy": 90.0}

# machining class: (roughing removal rate cm^3/min, finishing rate cm^2/min)
REMOVAL: Dict[str, Tuple[float, float]] = {
    "aluminium": (25.0, 30.0), "copper alloy": (15.0, 25.0), "plastic": (30.0, 40.0), "wood": (60.0, 60.0),
    "steel": (8.0, 15.0), "cast iron": (8.0, 15.0), "stainless steel": (4.0, 10.0), "titanium": (2.0, 6.0),
}

# material categories without rates of their own: the class whose rates are nearest (nickel superalloys cut
# no faster than titanium; magnesium and zinc castings cut at least as fast as aluminium; tungsten heavy
# alloy about like steel; laminates are routed like plastics, with carbide or diamond tools)
CLASS_OF_CATEGORY: Dict[str, str] = {"nickel alloy": "titanium", "magnesium": "aluminium", "zinc": "aluminium",
                                     "metal": "steel", "composite": "plastic"}
# what is not shaped on a mill or a lathe
NOT_MACHINED: Dict[str, str] = {"ceramic": "glass and ceramics are ground, not milled or turned",
                                "concrete": "concrete is cast",
                                "elastomer": "rubber is moulded or cut from sheet, not milled or turned"}

# drilling feed along the hole, mm/min, by machining class (solid carbide or HSS drills, small holes)
DRILL_FEED: Dict[str, float] = {
    "aluminium": 400.0, "copper alloy": 300.0, "plastic": 400.0, "wood": 600.0,
    "steel": 150.0, "cast iron": 150.0, "stainless steel": 80.0, "titanium": 50.0,
}

# turning, by machining class: (roughing removal rate cm^3/min, finishing rate cm^2/min)
TURNING: Dict[str, Tuple[float, float]] = {
    "aluminium": (60.0, 60.0), "copper alloy": (40.0, 50.0), "plastic": (50.0, 60.0), "wood": (60.0, 60.0),
    "steel": (20.0, 30.0), "cast iron": (20.0, 30.0), "stainless steel": (10.0, 20.0), "titanium": (4.0, 10.0),
}
# round bar diameters stocked, mm; above the last, sawn blanks in steps of 10 mm
BAR_SIZES = [3, 4, 5, 6, 8, 10, 12, 14, 15, 16, 18, 20, 22, 25, 28, 30, 32, 35, 38, 40, 45, 50, 55, 60, 65, 70,
             75, 80, 90, 100, 110, 120, 130, 140, 150, 160, 180, 200]

# laser: thickness mm -> cutting speed mm/min, mild steel; other classes scale it
LASER_SPEED: List[Tuple[float, float]] = [(0.5, 20000.0), (1.0, 12000.0), (2.0, 6000.0), (3.0, 4000.0),
                                          (4.0, 3000.0), (5.0, 2400.0), (6.0, 2000.0), (8.0, 1400.0),
                                          (10.0, 1000.0), (12.0, 800.0), (15.0, 600.0), (20.0, 400.0)]
LASER_FACTOR: Dict[str, float] = {"steel": 1.0, "stainless steel": 0.8, "aluminium": 0.9, "copper alloy": 0.5,
                                  "titanium": 0.5}

# every rate a caller may change, with its default and meaning (also the docs' table)
RATES: Dict[str, Tuple[float, str]] = {
    # printing
    "printer_rate": (3.0, "FDM printer time, per hour (machine, power, wear)"),
    "sla_printer_rate": (5.0, "SLA printer time, per hour"),
    "infill_percent": (15.0, "FDM infill density, %"),
    "layer_height": (0.2, "FDM layer height, mm"),
    "support_percent": (10.0, "support allowance: FDM support volume / SLA extra resin, % of the part's volume"),
    "sla_layer_height": (0.05, "SLA layer height, mm"),
    "sla_seconds_per_layer": (10.0, "SLA time per layer, s"),
    "resin_price": (RESIN_PRICE_PER_KG, "SLA resin, per kg"),
    "print_setup": (10.0, "printing: preparing the job and taking parts off, per batch"),
    "print_post": (1.0, "printing: removing supports and cleaning, per part (SLA: washing and curing too)"),
    # metal printing (laser powder bed fusion)
    "metal_printer_rate": (80.0, "metal printer time, per hour (machine, gas, operator share)"),
    "metal_build_rate": (12.0, "metal printing: melting rate, cm^3 of part and supports per hour"),
    "metal_layer_height": (0.04, "metal printing layer height, mm"),
    "metal_recoat_seconds": (8.0, "metal printing: spreading one layer of powder, s"),
    "metal_support_percent": (30.0, "metal printing: supports, % of the part's volume"),
    "metal_build_setup": (150.0, "metal printing: preparing the build, powder handling and stress relief, per batch"),
    "metal_post": (25.0, "metal printing: cutting off the plate, removing supports, blasting, per part"),
    # milling
    "stock_allowance": (3.0, "CNC: stock added to each side of the bounding box, mm"),
    "machine_rate": (60.0, "CNC machine time, per hour, with the operator"),
    "setup_cost": (40.0, "CNC: one setup (fixturing, zeroing, first-off check), per setup per batch"),
    "programming": (60.0, "CNC: CAM programming, per batch"),
    "handling_minutes": (2.0, "CNC: loading and unloading, per part per setup, minutes"),
    "hole_seconds": (15.0, "CNC: one hole's positioning, spot drilling and retracts, s (and again for a counterbore "
                           "or countersink)"),
    "tap_seconds": (20.0, "CNC: tapping one threaded hole, s"),
    # turning
    "lathe_rate": (55.0, "CNC lathe time, per hour, with the operator"),
    "turning_setup": (35.0, "turning: one lathe setup (jaws or collet, tools, first-off check), per batch"),
    "turning_programming": (30.0, "turning: programming, per batch"),
    "bar_allowance": (1.0, "turning: added to the largest diameter before rounding up to a bar size, mm"),
    "part_off_mm": (3.0, "turning: bar length per part for facing and parting off, mm"),
    "bar_minutes": (0.5, "turning: feeding the bar, parting off and unloading, per part, minutes"),
    "feature_minutes": (1.0, "turning: milling or drilling one feature that is not turned (a flat, cross or "
                             "off-axis hole, keyway), per part, minutes, besides its surface"),
    # sheet metal
    "laser_rate": (90.0, "laser cutter time, per hour"),
    "pierce_seconds": (1.0, "laser: time to pierce each contour, s"),
    "laser_setup": (20.0, "laser: loading the program and the sheet, per batch"),
    "bend_cost": (0.5, "press brake: one bend on one part"),
    "bend_setup": (30.0, "press brake: tooling and the first bend of each angle, per batch"),
    "form_cost": (0.3, "forming: one form (emboss, rib, louvre, extruded hole) on one part"),
    "form_setup": (25.0, "forming: setting up the form tool for each kind of form, per batch"),
    "hardware_cost": (0.25, "hardware: buying and pressing in one self-clinching fastener"),
    "nesting_scrap_percent": (20.0, "sheet: material lost around the parts when nesting, %"),
    "sheet_width": (1250.0, "sheet: stock sheet width, mm (assemblies nest their sheet metal parts on it)"),
    "sheet_length": (2500.0, "sheet: stock sheet length, mm"),
    "nest_gap": (5.0, "sheet: gap between nested parts and to the sheet's edge, mm"),
    # injection moulding
    "mould_base": (2000.0, "mould: base (plates, ejectors, sprue bushing), per mould"),
    "mould_plate_rate": (0.06, "mould: added per mm^2 of mould plate (the part's footprint + 75 mm each side)"),
    "toolmaker_rate": (70.0, "mould: toolmaker time, per hour"),
    "cavity_hours": (30.0, "mould: hours to machine, spark-erode and polish a simple cavity"),
    "hours_per_face": (0.8, "mould: hours added per face of the part (its complexity)"),
    "side_action_cost": (1500.0, "mould: one slide or lifter for an undercut, per cavity"),
    "cavities": (1.0, "mould: cavities, parts per shot (a whole number)"),
    "molding_setup": (150.0, "moulding: mounting the mould, purging and first-off check, per batch"),
    "runner_percent": (10.0, "moulding: sprue and runner material, % of the part (cold runner)"),
    "cooling_factor": (2.0, "moulding: cooling time, s per mm^2 of wall thickness squared"),
    "cycle_overhead_s": (6.0, "moulding: injecting, opening and ejecting, s per shot"),
    "clamp_t_per_cm2": (0.5, "moulding: clamp force per cm^2 of projected area, tonnes"),
    "press_rate": (30.0, "moulding: press rate with the operator share, per hour, before tonnage"),
    "press_rate_per_t": (0.12, "moulding: press rate added per tonne of clamp force, per hour"),
    # price
    "markup_percent": (0.0, "your margin on top of every cost, % (0: the estimate is a cost, not a selling price)"),
    # assemblies (estimate_assembly_cost)
    "assembly_rate": (40.0, "assembly: fitting labour, per hour"),
    "fit_seconds": (60.0, "assembly: time to fit one part, s (a screw, nut, washer, pin or insert: a third of it)"),
}


def rates(overrides: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    """The defaults with ``overrides`` applied. Raises ValueError for unknown names or negative values."""
    out = {k: v[0] for k, v in RATES.items()}
    for key, value in (overrides or {}).items():
        if key not in RATES:
            raise ValueError("unknown rate %r; rates: %s" % (key, ", ".join(sorted(RATES))))
        try:
            x = float(value)
        except (TypeError, ValueError):
            raise ValueError("rate %s must be a number" % key)
        if x < 0 or math.isnan(x):
            raise ValueError("rate %s cannot be negative" % key)
        out[key] = x
    if out["cavities"] < 1 or out["cavities"] != int(out["cavities"]):
        raise ValueError("cavities is a whole number, 1 or more")
    return out


def quantities(values: Optional[Sequence[Any]]) -> List[int]:
    qs = list(values) if values else list(DEFAULT_QUANTITIES)
    out = []
    for q in qs:
        n = int(q)
        if n < 1 or n != float(q):
            raise ValueError("quantities are whole numbers of parts, 1 or more")
        if n not in out:
            out.append(n)
    return sorted(out)


def price_per_kg(key: Optional[str], category: Optional[str]) -> Optional[float]:
    if key and key in PRICE_PER_KG:
        return PRICE_PER_KG[key]
    if category and category.lower() in PRICE_BY_CATEGORY:
        return PRICE_BY_CATEGORY[category.lower()]
    return None


def machining_class(category: Optional[str], name: str = "") -> str:
    """The removal-rate class of a material: a REMOVAL key (aluminium by default)."""
    c = (category or "").lower()
    if c in REMOVAL:
        return c
    if c in CLASS_OF_CATEGORY:
        return CLASS_OF_CATEGORY[c]
    text = ("%s %s" % (c, name)).lower()
    for word, cls in (("stainless", "stainless steel"), ("titan", "titanium"), ("alumin", "aluminium"),
                      ("brass", "copper alloy"), ("copper", "copper alloy"), ("bronze", "copper alloy"),
                      ("cast iron", "cast iron"), ("steel", "steel"), ("wood", "wood"), ("mdf", "wood"),
                      ("plastic", "plastic"), ("pom", "plastic"), ("peek", "plastic"), ("nylon", "plastic")):
        if word in text:
            return cls
    return "aluminium"


def _money(x: float) -> float:
    return round(x, 2)


def batches(fixed: float, per_part: float, qs: Sequence[int]) -> List[Dict[str, Any]]:
    """Per batch: total = fixed + quantity x per_part; and the price of one part in that batch."""
    out = []
    for q in qs:
        total = fixed + q * per_part
        out.append({"quantity": q, "per_part": _money(total / q), "total": _money(total),
                    "setup_share_per_part": _money(fixed / q)})
    return out


def _result(process: str, currency: str, part_items: Dict[str, float], batch_items: Dict[str, float],
            qs: Sequence[int], details: Dict[str, Any], used: Dict[str, float], notes: List[str]) -> Dict[str, Any]:
    per_part = sum(part_items.values())
    fixed = sum(batch_items.values())
    return {
        "estimate_only": DISCLAIMER, "process": process, "currency": currency,
        "per_part_costs": {k: _money(v) for k, v in part_items.items()},
        "per_batch_costs": {k: _money(v) for k, v in batch_items.items()},
        "batches": batches(fixed, per_part, qs),
        "details": details, "rates": used, "notes": notes,
    }


# --------------------------------------------------------------------------------------------
# 3D printing
# --------------------------------------------------------------------------------------------

def fdm(volume: float, area: float, height: float, density: float, price: float, r: Dict[str, float],
        qs: Sequence[int], currency: str = "EUR", print_time_h: Optional[float] = None,
        filament_g: Optional[float] = None) -> Dict[str, Any]:
    """FDM: filament from the slicer's rough model (shell, infill, supports) or the slicer's own numbers.
    ``volume`` mm^3, ``area`` mm^2, ``height`` mm (as printed), ``density`` kg/m^3, ``price`` per kg."""
    from ..slicing import results

    notes: List[str] = []
    est = results.rough_estimate(volume, area, height, layer_height=r["layer_height"] or 0.2,
                                 infill=r["infill_percent"], support_volume=volume * r["support_percent"] / 100.0,
                                 density=density / 1000.0, price_per_kg=price)
    grams = est.get("filament_g") or 0.0
    hours = (est.get("print_time_s") or 0) / 3600.0
    source = "rough model (shell, %s%% infill, supports)" % _fmt(r["infill_percent"])
    if filament_g is not None or print_time_h is not None:
        source = "slicer"
        if filament_g is not None:
            grams = float(filament_g)
        if print_time_h is not None:
            hours = float(print_time_h)
        if filament_g is None or print_time_h is None:
            source = "slicer and rough model"
    else:
        notes.append("material and time are from a rough model (about +-30 % material, +-50 % time); slice the part "
                     "with slice_for_print and pass its print time and filament for better numbers")
    part = {"material": grams / 1000.0 * price, "machine_time": hours * r["printer_rate"],
            "post_processing": r["print_post"]}
    details = {"filament_g": round(grams, 1), "print_time_h": round(hours, 2), "price_per_kg": price,
               "basis": source}
    if "breakdown_cm3" in est and source != "slicer":
        details["filament_cm3"] = est["breakdown_cm3"]
    return _result("fdm", currency, part, {"setup": r["print_setup"]}, qs, details,
                   _pick(r, ("printer_rate", "infill_percent", "layer_height", "support_percent", "print_setup",
                             "print_post")), notes)


def sla(volume: float, height: float, r: Dict[str, float], qs: Sequence[int], currency: str = "EUR",
        density: float = RESIN_DENSITY) -> Dict[str, Any]:
    """SLA: resin = volume plus the support allowance; time = layers x seconds per layer, one part per build."""
    resin_g = volume * (1 + r["support_percent"] / 100.0) * density * 1e-6
    layers = int(math.ceil(height / r["sla_layer_height"])) if r["sla_layer_height"] > 0 else 0
    hours = layers * r["sla_seconds_per_layer"] / 3600.0
    part = {"material": resin_g / 1000.0 * r["resin_price"], "machine_time": hours * r["sla_printer_rate"],
            "post_processing": r["print_post"]}
    notes = ["time is for one part per build; an SLA printer prints a full plate in about the same time, so "
             "batches that share a build cost less machine time per part"]
    details = {"resin_g": round(resin_g, 1), "layers": layers, "print_time_h": round(hours, 2),
               "resin_price_per_kg": r["resin_price"]}
    return _result("sla", currency, part, {"setup": r["print_setup"]}, qs, details,
                   _pick(r, ("sla_printer_rate", "sla_layer_height", "sla_seconds_per_layer", "support_percent",
                             "resin_price", "print_setup", "print_post")), notes)


def powder_price(key: Optional[str], category: Optional[str]) -> Optional[float]:
    if key and key in POWDER_PRICE_PER_KG:
        return POWDER_PRICE_PER_KG[key]
    return POWDER_BY_CATEGORY.get((category or "").lower())


def metal_print(volume: float, height: float, density: float, price: float, r: Dict[str, float], qs: Sequence[int],
                currency: str = "EUR") -> Dict[str, Any]:
    """Laser powder bed fusion, one part per build: melting time = (volume + supports) / metal_build_rate,
    recoating = layers x metal_recoat_seconds, at metal_printer_rate; powder for the part and supports."""
    melted = volume * (1 + r["metal_support_percent"] / 100.0)
    kg = melted * density * 1e-9
    layers = int(math.ceil(height / r["metal_layer_height"])) if r["metal_layer_height"] > 0 else 0
    melt_h = melted / 1000.0 / r["metal_build_rate"] if r["metal_build_rate"] > 0 else 0.0
    recoat_h = layers * r["metal_recoat_seconds"] / 3600.0
    part = {"material": kg * price, "machine_time": (melt_h + recoat_h) * r["metal_printer_rate"],
            "post_processing": r["metal_post"]}
    notes = ["one part per build; parts that share a build share its recoating time, so batches cost less per "
             "part than shown", "as printed: surfaces that fit or seal need machining afterwards, not counted"]
    details = {"powder_kg": round(kg, 3), "layers": layers, "melting_h": round(melt_h, 2),
               "recoating_h": round(recoat_h, 2), "print_time_h": round(melt_h + recoat_h, 2), "price_per_kg": price}
    return _result("metal_printing", currency, part, {"setup": r["metal_build_setup"]}, qs, details,
                   _pick(r, ("metal_printer_rate", "metal_build_rate", "metal_layer_height", "metal_recoat_seconds",
                             "metal_support_percent", "metal_build_setup", "metal_post")), notes)


# --------------------------------------------------------------------------------------------
# CNC milling
# --------------------------------------------------------------------------------------------

ANGLED_SHARE = 0.02  # share of the surface no axis reaches before an angled setup is counted


def setup_summary(directions: Sequence[str], unreachable_share: float) -> Dict[str, Any]:
    """Setups from the axis directions that reach the machined surface (dfm.greedy_cover over ray-cast
    samples) and the share of the surface no axis direction reaches (one more, angled setup when it
    is more than ANGLED_SHARE)."""
    angled = unreachable_share > ANGLED_SHARE
    return {"directions": list(directions), "angled": angled, "unreachable_share": round(unreachable_share, 3),
            "count": max(1, len(directions) + (1 if angled else 0))}


def cnc(volume: float, area: float, bbox: Sequence[float], density: float, price: float, mclass: str,
        setup_info: Dict[str, Any], r: Dict[str, float], qs: Sequence[int], currency: str = "EUR",
        machining_time_min: Optional[float] = None, holes: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Milling from a block: stock = bounding box + allowance per side; roughing time = removed volume /
    removal rate; finishing time = surface area / finishing rate; setups from the faces' directions;
    drilling and tapping (``holes``, from :func:`drilling`) added to the rough time.
    ``machining_time_min`` (e.g. generate_toolpaths' time) replaces the rough cutting time."""
    a = r["stock_allowance"]
    stock_dims = [x + 2 * a for x in bbox]
    stock = stock_dims[0] * stock_dims[1] * stock_dims[2]
    removed = max(0.0, stock - volume)
    mrr, finish = REMOVAL.get(mclass, REMOVAL["aluminium"])
    n_setups = int(setup_info["count"])
    rough_minutes = removed / 1000.0 / mrr + area / 100.0 / finish
    if holes and holes.get("holes"):
        rough_minutes += holes["minutes"]
    minutes = rough_minutes if machining_time_min is None else float(machining_time_min)
    handling = r["handling_minutes"] * n_setups
    part = {"material": stock * density * 1e-9 * price,
            "machine_time": (minutes + handling) / 60.0 * r["machine_rate"]}
    batch = {"programming": r["programming"], "setups": n_setups * r["setup_cost"]}
    notes = []
    if machining_time_min is not None:
        notes.append("cutting time %s min from the toolpaths (the rough model gives %s min); it counts only the "
                     "machined setups, without acceleration" % (_fmt(round(minutes, 1)), _fmt(round(rough_minutes, 1))))
    if setup_info.get("angled"):
        notes.append("%d %% of the surface is not reachable along an axis: one more setup is counted (a 4/5-axis "
                     "machine or an angled fixture); check_manufacturability shows where" % int(round(
                         100 * setup_info["unreachable_share"])))
    if removed > 0.8 * stock:
        notes.append("%d %% of the stock is cut away: a casting, a weldment or a part made from plate and "
                     "profiles might cost less" % int(round(100 * removed / stock)))
    if holes and holes.get("holes") and machining_time_min is not None:
        notes.append("the toolpaths' time replaces the drilling and tapping time as well; add it if they do not "
                     "drill the holes")
    details = {"stock_mm": [round(x, 1) for x in stock_dims], "stock_kg": round(stock * density * 1e-9, 3),
               "removed_cm3": round(removed / 1000.0, 1), "machining_class": mclass,
               "removal_rate_cm3_min": mrr, "finishing_rate_cm2_min": finish,
               "cutting_minutes": round(minutes, 1),
               "cutting_basis": "toolpaths" if machining_time_min is not None else "removal and finishing rates",
               "setups": n_setups,
               "setup_directions": setup_info["directions"], "price_per_kg": price}
    keys = ["stock_allowance", "machine_rate", "setup_cost", "programming", "handling_minutes"]
    if holes and holes.get("holes"):
        details["drilling"] = {k: holes[k] for k in ("holes", "tapped", "minutes")}
        keys += ["hole_seconds", "tap_seconds"]
    return _result("cnc", currency, part, batch, qs, details, _pick(r, keys), notes)


def drilling(holes: Sequence[Dict[str, Any]], tapped: int, mclass: str, r: Dict[str, float]) -> Dict[str, Any]:
    """Drilling and tapping time. ``holes``: groups {count, diameter, depth, head (bool)} as recognize_features
    finds them (depth: the length drilled); ``tapped``: how many are threaded (recorded by the hole or thread
    tool). Per hole: hole_seconds (again with a head) + depth / the drilling feed; per thread: tap_seconds."""
    feed = DRILL_FEED.get(mclass, DRILL_FEED["aluminium"])
    seconds = 0.0
    count = 0
    for h in holes:
        n = int(h["count"])
        count += n
        per = r["hole_seconds"] * (2 if h.get("head") else 1) + float(h["depth"]) / feed * 60.0
        seconds += n * per
    tapped = min(int(tapped), count)
    seconds += tapped * r["tap_seconds"]
    return {"holes": count, "tapped": tapped, "minutes": round(seconds / 60.0, 2), "feed_mm_min": feed}


# --------------------------------------------------------------------------------------------
# CNC turning
# --------------------------------------------------------------------------------------------

def bar_size(diameter: float) -> float:
    """The smallest stocked bar at least ``diameter`` mm across (above 200 mm: the next 10 mm)."""
    for d in BAR_SIZES:
        if d >= diameter - 1e-9:
            return float(d)
    return float(10 * int(math.ceil(diameter / 10.0 - 1e-9)))


def turning(volume: float, length: float, diameter: float, turned_area: float, other_area: float,
            features: int, density: float, price: float, mclass: str, r: Dict[str, float], qs: Sequence[int],
            currency: str = "EUR", turned_share: Optional[float] = None,
            minutes: Optional[float] = None) -> Dict[str, Any]:
    """Turning from round bar on a CNC lathe, with the features that are not turned (flats, cross and
    off-axis holes, keyways) milled in a second setup. ``volume`` mm^3; ``length`` along the axis and
    ``diameter`` the largest, mm; ``turned_area`` and ``other_area`` mm^2 (the surface turned about the
    axis and the rest); ``features`` the groups of faces that are not turned.

    Bar = the next bar size from diameter + bar_allowance, length + part_off_mm long. Turning time =
    removed volume / roughing rate + turned area / finishing rate (or ``minutes``, of the part's program), plus
    bar_minutes, at lathe_rate. Each
    feature: the other area / the milling finishing rate + feature_minutes, plus handling_minutes, at
    machine_rate, in one more setup."""
    bar_d = bar_size(diameter + r["bar_allowance"])
    bar_len = length + r["part_off_mm"]
    stock = math.pi / 4.0 * bar_d * bar_d * bar_len
    removed = max(0.0, stock - volume)
    mrr, finish = TURNING.get(mclass, TURNING["aluminium"])
    turn_min = removed / 1000.0 / mrr + turned_area / 100.0 / finish if minutes is None else minutes
    part = {"material": stock * density * 1e-9 * price,
            "lathe_time": (turn_min + r["bar_minutes"]) / 60.0 * r["lathe_rate"]}
    batch = {"programming": r["turning_programming"], "lathe_setup": r["turning_setup"]}
    mill_min = 0.0
    notes: List[str] = []
    if features:
        mill_min = other_area / 100.0 / REMOVAL.get(mclass, REMOVAL["aluminium"])[1] + features * r["feature_minutes"]
        part["milling"] = (mill_min + r["handling_minutes"]) / 60.0 * r["machine_rate"]
        batch["milling_setup"] = r["setup_cost"]
        notes.append("%d feature(s) that are not turned (flats, cross or off-axis holes, keyways) are milled in a "
                     "second setup; a lathe with live tooling makes them in the same setup, for less" % features)
    if bar_d > BAR_SIZES[-1]:
        notes.append("a %s mm bar is large: a sawn blank, a forging or a ring might cost less" % _fmt(bar_d))
    if removed > 0.8 * stock:
        notes.append("%d %% of the bar is turned away: a tube, a forging or a casting might cost less"
                     % int(round(100 * removed / stock)))
    details: Dict[str, Any] = {
        "bar_diameter_mm": bar_d, "bar_length_mm": round(bar_len, 1), "largest_diameter_mm": round(diameter, 2),
        "length_mm": round(length, 2), "stock_kg": round(stock * density * 1e-9, 3),
        "removed_cm3": round(removed / 1000.0, 1), "machining_class": mclass, "removal_rate_cm3_min": mrr,
        "finishing_rate_cm2_min": finish, "turning_minutes": round(turn_min, 1), "features": features,
        "milling_minutes": round(mill_min, 1), "price_per_kg": price}
    if turned_share is not None:
        details["turned_share"] = round(turned_share, 3)
    keys = ["lathe_rate", "turning_setup", "turning_programming", "bar_allowance", "part_off_mm", "bar_minutes"]
    if features:
        keys += ["feature_minutes", "machine_rate", "setup_cost", "handling_minutes"]
    return _result("cnc_turning", currency, part, batch, qs, details, _pick(r, keys), notes)


# --------------------------------------------------------------------------------------------
# sheet metal
# --------------------------------------------------------------------------------------------

def laser_speed(thickness: float, mclass: str) -> float:
    """Cutting speed in mm/min, interpolated in thickness."""
    pts = LASER_SPEED
    if thickness <= pts[0][0]:
        v = pts[0][1]
    elif thickness >= pts[-1][0]:
        v = pts[-1][1] * pts[-1][0] / thickness
    else:
        v = pts[-1][1]
        for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
            if t0 <= thickness <= t1:
                v = v0 + (v1 - v0) * (thickness - t0) / (t1 - t0)
                break
    return v * LASER_FACTOR.get(mclass, 1.0)


def sheet_metal(cut_length: float, contours: int, bends: int, bend_angles: int, flat_box: Sequence[float],
                thickness: float, density: float, price: float, mclass: str, r: Dict[str, float],
                qs: Sequence[int], currency: str = "EUR") -> Dict[str, Any]:
    """Laser cut and bent: cut time = cut length / speed + a pierce per contour; bends x cost per bend;
    sheet = the flat pattern's bounding rectangle plus nesting scrap x thickness x density x price."""
    speed = laser_speed(thickness, mclass)
    minutes = cut_length / speed + contours * r["pierce_seconds"] / 60.0
    sheet_area = flat_box[0] * flat_box[1] * (1 + r["nesting_scrap_percent"] / 100.0)
    kg = sheet_area * thickness * density * 1e-9
    part = {"material": kg * price, "laser_time": minutes / 60.0 * r["laser_rate"], "bending": bends * r["bend_cost"]}
    batch = {"laser_setup": r["laser_setup"]}
    if bends:
        batch["bend_setup"] = r["bend_setup"] * max(1, bend_angles)
    details = {"cut_length_mm": round(cut_length, 1), "contours": contours, "laser_speed_mm_min": round(speed),
               "cutting_minutes": round(minutes, 2), "bends": bends, "thickness_mm": round(thickness, 3),
               "sheet_area_mm2": round(sheet_area, 1), "sheet_kg": round(kg, 3), "price_per_kg": price,
               "laser_class": mclass}
    notes = []
    if mclass not in LASER_FACTOR:
        notes.append("no laser speed for %s; mild steel speeds were used" % mclass)
    return _result("sheet_metal", currency, part, batch, qs, details,
                   _pick(r, ("laser_rate", "pierce_seconds", "laser_setup", "bend_cost", "bend_setup",
                             "nesting_scrap_percent")), notes)


def sheet_extras(out: Dict[str, Any], forms: int, form_kinds: int, hardware: int, r: Dict[str, float],
                 qs: Sequence[int]) -> None:
    """Add forming (forms x form_cost, a tool setup per kind of form) and self-clinching hardware
    (fasteners x hardware_cost) to a sheet metal estimate."""
    if not forms and not hardware:
        return
    part = dict(out["per_part_costs"])
    batch = dict(out["per_batch_costs"])
    if forms:
        part["forming"] = forms * r["form_cost"]
        batch["form_setup"] = form_kinds * r["form_setup"]
        out["details"]["forms"] = forms
        out["rates"].update(_pick(r, ("form_cost", "form_setup")))
    if hardware:
        part["hardware"] = hardware * r["hardware_cost"]
        out["details"]["hardware"] = hardware
        out["rates"].update(_pick(r, ("hardware_cost",)))
    out["per_part_costs"] = {k: _money(v) for k, v in part.items()}
    out["per_batch_costs"] = {k: _money(v) for k, v in batch.items()}
    out["batches"] = batches(sum(batch.values()), sum(part.values()), qs)


def _pick(r: Dict[str, float], keys: Sequence[str]) -> Dict[str, float]:
    return {k: r[k] for k in keys}


def _fmt(x: float) -> str:
    return ("%.2f" % x).rstrip("0").rstrip(".")


# --------------------------------------------------------------------------------------------
# comparing processes
# --------------------------------------------------------------------------------------------

METAL_CATEGORIES = ("aluminium", "steel", "stainless steel", "copper alloy", "titanium", "cast iron",
                    "nickel alloy", "magnesium", "zinc", "metal")


def compare_plan(category: Optional[str], flat: bool) -> Tuple[List[str], List[Dict[str, str]]]:
    """The processes worth comparing for a part of this material category (None: no material given or
    assigned, each process then uses its own default material), and those skipped with the reason."""
    c = (category or "").lower()
    skipped = []
    if c in METAL_CATEGORIES:
        procs = ["metal_printing", "cnc", "cnc_turning"]
        why = "a metal part: printed in metal (metal_printing), not in plastic"
        skipped += [{"process": "fdm", "reason": why}, {"process": "sla", "reason": why},
                    {"process": "injection_molding", "reason": "a metal part: die casting is not modelled"}]
    elif c in ("ceramic", "concrete"):
        procs = []
        why = "%s; none of the processes here makes such a part" % NOT_MACHINED[c]
        skipped += [{"process": p, "reason": why} for p in PROCESSES if p != "sheet_metal"]
    elif c == "wood":
        procs = ["cnc", "cnc_turning"]
        skipped += [{"process": "metal_printing", "reason": "wood is not printed"}, {"process": "fdm", "reason": "wood is not printed"},
                    {"process": "sla", "reason": "wood is not printed"},
                    {"process": "injection_molding", "reason": "wood is not moulded"}]
    else:
        procs = ["fdm", "sla", "cnc", "cnc_turning", "injection_molding"]
        skipped.append({"process": "metal_printing", "reason": "metal printing is for metal parts"})
    if flat and (not c or c in METAL_CATEGORIES):
        procs.append("sheet_metal")
    elif flat:
        skipped.append({"process": "sheet_metal", "reason": "sheet metal parts are metal"})
    else:
        skipped.append({"process": "sheet_metal", "reason": "no flat pattern (make it with sheet_metal, or "
                                                            "unfold_sheet_metal)"})
    return procs, skipped


def rank(results: Dict[str, Dict[str, Any]], qs: Sequence[int]) -> List[Dict[str, Any]]:
    """For each quantity, the processes from the cheapest per part."""
    out = []
    for q in qs:
        row = []
        for proc, res in results.items():
            b = [x for x in res["batches"] if x["quantity"] == q][0]
            row.append({"process": proc, "per_part": b["per_part"], "total": b["total"]})
        row.sort(key=lambda x: (x["per_part"], x["process"]))
        out.append({"quantity": q, "cheapest": row[0]["process"] if row else None, "ranking": row})
    return out


# --------------------------------------------------------------------------------------------
# bought parts and assemblies
# --------------------------------------------------------------------------------------------

FASTENERS = ("socket_head_cap_screw", "hex_head_screw", "hex_head_bolt", "countersunk_screw", "button_head_screw",
             "hex_nut", "washer", "chamfered_washer", "uss_washer", "dowel_pin", "heat_set_insert", "lock_nut",
             "thin_nut", "flange_nut", "spring_washer", "set_screw", "cup_point_set_screw", "threaded_rod")
STAINLESS_FACTOR = 2.5  # A2/A4 stainless fasteners against zinc-plated steel
TSLOT_PER_M = {"20x20": 8.0, "30x30": 14.0, "40x40": 20.0}  # EUR per metre, cut to length
TSLOT_CUT = 1.5  # EUR per cut
STEEL_G_MM3 = 7.85e-3

# the unit price rules (EUR, small packs from European distributors, late 2025), also the docs' table
BOUGHT_RULES = [
    ("screws (d, L in mm)", "0.04 + 0.0012 x d x L"),
    ("hex nuts and thin nuts", "0.02 + 0.0015 x d^2"),
    ("nylon lock nuts", "0.03 + 0.0025 x d^2"),
    ("flange nuts", "0.03 + 0.002 x d^2"),
    ("set screws (d, L in mm)", "0.04 + 0.0012 x d x L"),
    ("threaded rod (d, L in mm)", "0.3 + 0.00002 x d^2 x L"),
    ("washers (inner diameter d)", "0.01 + 0.0006 x d^2"),
    ("spring lock washers (inner diameter d)", "0.01 + 0.0008 x d^2"),
    ("dowel pins", "0.05 + 0.0015 x d x L"),
    ("heat-set inserts (outer diameter D)", "0.05 + 0.02 x D"),
    ("disc magnets (NdFeB, d x h)", "0.05 + 0.0008 x d^2 x h"),
    ("deep groove ball bearings (outer diameter D)", "1.0 + 0.0025 x D^2"),
    ("spur gears (steel, stock)", "4 + 0.04 x mass in g"),
    ("gear racks (steel, stock)", "5 + 0.03 x mass in g"),
    ("T-slot profiles", "per metre (20x20: 8, 30x30: 14, 40x40: 20) + 1.5 per cut"),
    ("stainless fasteners", "x 2.5"),
]


def bought_price(spec: Dict[str, Any], material: str = "") -> Optional[float]:
    """Unit price (EUR) of a standard part from its add_standard_part data; None if there is no rule."""
    t = spec.get("type", "")

    def g(key: str) -> float:
        try:
            return float(spec.get(key) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    if t in FASTENERS[:5] or t in ("set_screw", "cup_point_set_screw"):
        p = 0.04 + 0.0012 * g("diameter") * g("length")
    elif t in ("hex_nut", "thin_nut"):
        p = 0.02 + 0.0015 * g("diameter") ** 2
    elif t == "lock_nut":
        p = 0.03 + 0.0025 * g("diameter") ** 2
    elif t == "flange_nut":
        p = 0.03 + 0.002 * g("diameter") ** 2
    elif t == "spring_washer":
        p = 0.01 + 0.0008 * g("inner_diameter") ** 2
    elif t == "threaded_rod":
        p = 0.3 + 0.00002 * g("diameter") ** 2 * g("length")
    elif t in ("washer", "chamfered_washer", "uss_washer"):
        p = 0.01 + 0.0006 * g("inner_diameter") ** 2
    elif t == "dowel_pin":
        p = 0.05 + 0.0015 * g("diameter") * g("length")
    elif t == "heat_set_insert":
        p = 0.05 + 0.02 * g("outer_diameter")
    elif t == "magnet":
        p = 0.05 + 0.0008 * g("diameter") ** 2 * g("height")
    elif t == "ball_bearing":
        p = 1.0 + 0.0025 * g("outer_diameter") ** 2
    elif t == "spur_gear":
        p = 4.0 + 0.04 * math.pi * (g("pitch_diameter") / 2.0) ** 2 * g("face_width") * STEEL_G_MM3
    elif t == "rack":
        p = 5.0 + 0.03 * g("length") * g("face_width") * g("height") * STEEL_G_MM3
    elif t == "helical_gear":  # spur gear price, half again for the helical hobbing
        p = 1.5 * (4.0 + 0.04 * math.pi * (g("pitch_diameter") / 2.0) ** 2 * g("face_width") * STEEL_G_MM3)
    elif t == "internal_gear":
        ring = math.pi / 4.0 * (g("outer_diameter") ** 2 - g("pitch_diameter") ** 2) * g("face_width")
        p = 10.0 + 0.06 * ring * STEEL_G_MM3
    elif t == "timing_pulley":
        p = 3.0 + 0.08 * g("pitch_diameter")
    elif t == "sprocket":
        p = 3.0 + 0.02 * math.pi * (g("pitch_diameter") / 2.0) ** 2 * g("face_width") * STEEL_G_MM3
    elif t == "shaft_collar":
        p = 0.8 + 0.002 * g("outer_diameter") ** 2
    elif t in ("external_retaining_ring", "internal_retaining_ring"):
        p = 0.03 + 0.0004 * g("outer_diameter") ** 2
    elif t == "spline_shaft":
        p = 8.0 + 0.03 * math.pi / 4.0 * g("outer_diameter") ** 2 * g("length") * STEEL_G_MM3
    elif t == "tslot_profile":
        per_m = TSLOT_PER_M.get(str(spec.get("size")))
        if per_m is None:
            return None
        p = per_m * g("length") / 1000.0 + TSLOT_CUT
    else:
        return None
    if t in FASTENERS and "stainless" in (material or "").lower():
        p *= STAINLESS_FACTOR
    return _money(p)


# quantity price breaks for bought parts priced by the rules: (from this many bought at once, factor on the
# unit price). Distributors' pack and reel prices, late 2025: fasteners and small parts fall furthest.
SMALL_PART_BREAKS = [(1, 1.0), (100, 0.7), (1000, 0.45), (10000, 0.3)]
OTHER_BREAKS = [(1, 1.0), (10, 0.9), (100, 0.8), (1000, 0.7)]


def price_break(kind: Optional[str], quantity: int) -> float:
    """The factor on a rule price when ``quantity`` are bought at once."""
    small = kind in FASTENERS or kind == "magnet"
    factor = 1.0
    for n, f in SMALL_PART_BREAKS if small else OTHER_BREAKS:
        if quantity >= n:
            factor = f
    return factor


def fit_seconds(r: Dict[str, float], kind: Optional[str]) -> float:
    """Time to fit one part: a third for small fasteners."""
    return r["fit_seconds"] / 3.0 if kind in FASTENERS else r["fit_seconds"]


def assembly_batches(lines: List[Dict[str, Any]], labour_seconds: float, r: Dict[str, float],
                     qs: Sequence[int]) -> List[Dict[str, Any]]:
    """Per batch of assemblies. ``lines``: made parts {"quantity": q, "totals": {N*q: batch total}} and bought
    parts {"quantity": q, "unit_price": p} (or "unit_prices": {N: price when buying for N assemblies});
    labour = seconds per assembly x assembly_rate."""
    out = []
    labour = labour_seconds / 3600.0 * r["assembly_rate"]
    for n in qs:
        made = sum(line["totals"][n * line["quantity"]] for line in lines if "totals" in line)
        bought = sum(line.get("unit_prices", {}).get(n, line.get("unit_price", 0.0)) * line["quantity"] * n
                     for line in lines if "unit_price" in line)
        total = made + bought + labour * n
        out.append({"assemblies": n, "per_assembly": _money(total / n), "total": _money(total),
                    "made_parts": _money(made), "bought_parts": _money(bought), "assembly_labour": _money(labour * n)})
    return out


# --------------------------------------------------------------------------------------------
# injection moulding
# --------------------------------------------------------------------------------------------

def pellet_price(key: Optional[str]) -> float:
    return PELLET_PRICE_PER_KG.get(key or "", PELLET_PRICE_DEFAULT)


def molding(volume: float, projected: float, footprint: Sequence[float], faces: int, wall: float,
            side_actions: int, density: float, price: float, r: Dict[str, float], qs: Sequence[int],
            currency: str = "EUR", internal_undercuts: bool = False) -> Dict[str, Any]:
    """Injection moulding with a mould made for the part. ``volume`` mm^3, ``projected`` mm^2 (the part's
    area seen along the pull direction), ``footprint`` (width, depth) mm across it, ``faces`` the part's
    face count, ``wall`` the nominal wall thickness mm, ``side_actions`` slides or lifters needed,
    ``density`` kg/m^3, ``price`` per kg of pellets.

    Mould = mould_base + plate area x mould_plate_rate + toolmaker hours (cavity_hours + hours_per_face x
    faces) x toolmaker_rate + side actions x side_action_cost, the plate and cavity work scaled for more
    cavities. Cycle = cycle_overhead_s + cooling_factor x wall^2; the press rate grows with the clamp
    force, projected area x cavities x clamp_t_per_cm2."""
    c = int(r["cavities"])
    w, d = footprint
    plate = (w + 150.0) * (d + 150.0)
    hours = r["cavity_hours"] + r["hours_per_face"] * faces
    mould = (r["mould_base"] + r["mould_plate_rate"] * plate * (1 + 0.6 * (c - 1))
             + r["toolmaker_rate"] * hours * (1 + 0.7 * (c - 1)) + r["side_action_cost"] * side_actions * c)
    cooling = r["cooling_factor"] * wall * wall
    cycle = r["cycle_overhead_s"] + cooling
    tonnes = projected / 100.0 * c * r["clamp_t_per_cm2"]
    rate = r["press_rate"] + r["press_rate_per_t"] * tonnes
    shot_g = volume * 1e-3 * density / 1000.0 * (1 + r["runner_percent"] / 100.0)
    part = {"material": shot_g / 1000.0 * price, "machine_time": cycle / c / 3600.0 * rate}
    batch = {"mould": mould, "setup": r["molding_setup"]}
    notes = ["the mould is a one-off cost: it is in the first batch; for repeat batches leave it out "
             "(repeat_batches)"]
    if wall > 4.0:
        notes.append("walls about %s mm thick cool slowly (%s s a shot) and sink: core the part out to an even "
                     "2 to 3 mm wall" % (_fmt(round(wall, 1)), _fmt(round(cooling))))
    if side_actions:
        notes.append("%d side action(s) (slides or lifters) for undercuts across the pull direction; "
                     "check_manufacturability (injection_molding) shows them" % side_actions)
    if internal_undercuts:
        notes.append("some undercuts are not reachable from any side (internal): they need collapsible cores or "
                     "hand-loaded inserts, which are not counted")
    details = {"mould_cost": _money(mould), "mould_plate_mm": [round(w + 150.0), round(d + 150.0)],
               "toolmaker_hours": round(hours * (1 + 0.7 * (c - 1)), 1), "faces": faces,
               "side_actions": side_actions, "cavities": c, "wall_mm": round(wall, 2),
               "cooling_s": round(cooling, 1), "cycle_s": round(cycle, 1), "projected_area_cm2": round(projected / 100.0, 1),
               "clamp_t": round(tonnes, 1), "press_rate": round(rate, 2), "shot_g": round(shot_g * c, 1),
               "price_per_kg": price}
    out = _result("injection_molding", currency, part, batch, qs, details,
                  _pick(r, ("mould_base", "mould_plate_rate", "toolmaker_rate", "cavity_hours", "hours_per_face",
                            "side_action_cost", "cavities", "molding_setup", "runner_percent", "cooling_factor",
                            "cycle_overhead_s", "clamp_t_per_cm2", "press_rate", "press_rate_per_t")), notes)
    out["repeat_batches"] = batches(r["molding_setup"], sum(part.values()), qs)
    return out


def break_even(results: Dict[str, Dict[str, Any]], process: str = "injection_molding") -> List[Dict[str, Any]]:
    """The batch size from which ``process`` costs less per part than each other process (None: never)."""
    if process not in results:
        return []

    def split(res: Dict[str, Any]) -> Tuple[float, float]:
        return sum(res["per_batch_costs"].values()), sum(res["per_part_costs"].values())

    fm, vm = split(results[process])
    out = []
    for proc, res in results.items():
        if proc == process:
            continue
        fo, vo = split(res)
        if vm >= vo:
            q = None if fm > fo else 1
        else:
            q = max(1, int(math.ceil((fm - fo) / (vo - vm) - 1e-9)))
        out.append({"against": proc, "from_quantity": q})
    return out


# --------------------------------------------------------------------------------------------
# surface finishes
# --------------------------------------------------------------------------------------------

# finish: (EUR per dm^2 of surface, set-up charge per batch EUR, material categories it suits (None: any),
# label). Indicative prices of European finishing shops, late 2025, for small batches on racks or in barrels.
FINISHES: Dict[str, Tuple[float, float, Optional[Tuple[str, ...]], str]] = {
    "anodize": (0.6, 60.0, ("aluminium",), "anodising (sulphuric acid, Type II, clear or dyed)"),
    "hard_anodize": (1.5, 100.0, ("aluminium",), "hard anodising (Type III)"),
    "powder_coat": (0.5, 50.0, METAL_CATEGORIES, "powder coating"),
    "paint": (0.6, 40.0, None, "wet spray paint, primer and top coat"),
    "zinc_plate": (0.3, 40.0, ("steel", "cast iron"), "zinc plating (electroplated, passivated)"),
    "nickel_plate": (0.8, 60.0, ("steel", "copper alloy", "aluminium"), "electroless nickel plating"),
    "passivate": (0.2, 40.0, ("stainless steel",), "passivation"),
    "bead_blast": (0.3, 30.0, METAL_CATEGORIES, "bead blasting"),
}


def finish(out: Dict[str, Any], name: str, area: float, category: Optional[str], qs: Sequence[int],
           price_per_dm2: Optional[float] = None, setup: Optional[float] = None) -> Dict[str, Any]:
    """Add a surface finish to an estimate: per part the surface ``area`` (mm^2) x the price per dm^2,
    per batch the shop's set-up charge. Raises ValueError when the finish does not suit the material."""
    if name not in FINISHES:
        raise ValueError("unknown finish %r; finishes: %s" % (name, ", ".join(FINISHES)))
    per_dm2, lot, suits, label = FINISHES[name]
    c = (category or "").lower()
    if suits is not None and c not in suits:
        raise ValueError("%s is for %s, not %s" % (label, ", ".join(suits), c or "a material with no category"))
    per_dm2 = per_dm2 if price_per_dm2 is None else float(price_per_dm2)
    lot = lot if setup is None else float(setup)
    out["per_part_costs"]["finish"] = _money(area / 1e4 * per_dm2)
    out["per_batch_costs"]["finish_setup"] = _money(lot)
    part = sum(out["per_part_costs"].values())
    out["batches"] = batches(sum(out["per_batch_costs"].values()), part, qs)
    if "repeat_batches" in out:  # moulding: the mould stays out of repeat batches
        fixed = sum(v for k, v in out["per_batch_costs"].items() if k != "mould")
        out["repeat_batches"] = batches(fixed, part, qs)
    out["details"]["finish"] = {"name": name, "label": label, "area_dm2": round(area / 1e4, 2),
                                "price_per_dm2": per_dm2, "setup": lot}
    out.setdefault("notes", []).append("finish: %s over the whole surface (%s dm²); masking, threads kept clean and "
                                       "racking marks are not counted" % (label, _fmt(round(area / 1e4, 2))))
    return out


# --------------------------------------------------------------------------------------------
# the shop's own rates and prices (shop-rates.json in the project folder)
# --------------------------------------------------------------------------------------------

SHOP_FILE = "shop-rates.json"


def shop(data: Any) -> Dict[str, Any]:
    """The checked contents of a shop rates file: {"currency": str, "rates": {rate: number},
    "prices_per_kg": {material name: number}}. Raises ValueError with what is wrong."""
    if not isinstance(data, dict):
        raise ValueError("a shop rates file holds a JSON object")
    unknown = sorted(set(data) - {"currency", "rates", "prices_per_kg", "note"})
    if unknown:
        raise ValueError("unknown entries %s; a shop rates file has currency, rates, prices_per_kg and note"
                         % ", ".join(unknown))
    out: Dict[str, Any] = {"rates": {}, "prices_per_kg": {}}
    if data.get("currency") is not None:
        if not isinstance(data["currency"], str) or not data["currency"].strip():
            raise ValueError("currency is a label such as EUR or CHF")
        out["currency"] = data["currency"].strip()
    if data.get("note"):
        out["note"] = str(data["note"])
    given = data.get("rates") or {}
    if not isinstance(given, dict):
        raise ValueError("rates is an object of rate names and numbers")
    rates(given)  # raises for unknown names and bad values
    out["rates"] = {k: float(v) for k, v in given.items()}
    prices = data.get("prices_per_kg") or {}
    if not isinstance(prices, dict):
        raise ValueError("prices_per_kg is an object of material names and prices")
    for name, value in prices.items():
        try:
            x = float(value)
        except (TypeError, ValueError):
            raise ValueError("the price of %s must be a number" % name)
        if x < 0 or math.isnan(x):
            raise ValueError("the price of %s cannot be negative" % name)
        out["prices_per_kg"][str(name)] = x
    return out


# --------------------------------------------------------------------------------------------
# nesting sheet metal parts (assemblies)
# --------------------------------------------------------------------------------------------

def nest(rects: Sequence[Tuple[float, float]], width: float, length: float, gap: float) -> Dict[str, Any]:
    """Shelf nesting of rectangles (flat pattern boxes, mm) on sheets ``width`` x ``length``: rows across
    the width, tallest first, each part turned to lie low; rows fill a sheet along its length, then the
    next sheet. Charged: the full sheets plus the length used of the last one, across its whole width.
    Raises ValueError for a part that fits no sheet."""
    usable_w = width - 2 * gap
    items = []
    for a, b in rects:
        lo, hi = sorted((float(a), float(b)))
        if hi <= usable_w:
            items.append((hi, lo))  # long side across the sheet, short side along it
        elif lo <= usable_w and hi <= length - 2 * gap:
            items.append((lo, hi))
        else:
            raise ValueError("a %s x %s mm flat part does not fit a %s x %s mm sheet; set sheet_width and "
                             "sheet_length" % (_fmt(hi), _fmt(lo), _fmt(width), _fmt(length)))
    items.sort(key=lambda x: (-x[1], -x[0]))
    sheets = 1
    y = gap  # along the length of the current sheet
    row_x, row_h = gap, 0.0
    for w, h in items:
        if row_h and row_x + w > width - gap:  # row full: start the next one
            y += row_h + gap
            row_x, row_h = gap, 0.0
        if y + h > length - gap:  # sheet full
            sheets += 1
            y, row_x, row_h = gap, gap, 0.0
        row_x += w + gap
        row_h = max(row_h, h)
    used = y + row_h + gap
    area = (sheets - 1) * width * length + width * min(used, length)
    parts = sum(float(a) * float(b) for a, b in rects)
    return {"sheets": sheets, "last_sheet_used_mm": round(min(used, length), 1), "charged_mm2": round(area, 1),
            "parts_mm2": round(parts, 1), "utilisation": round(parts / area, 3) if area else 0.0}


# --------------------------------------------------------------------------------------------
# markup
# --------------------------------------------------------------------------------------------

def markup(out: Dict[str, Any], percent: float, qs: Sequence[int]) -> Dict[str, Any]:
    """Add the shop's margin, ``percent`` of every per-part and per-batch cost, as a cost item of each."""
    if percent <= 0:
        return out
    f = percent / 100.0
    part_m = _money(sum(out["per_part_costs"].values()) * f)
    mould = out["per_batch_costs"].get("mould", 0.0)
    batch_m = _money(sum(out["per_batch_costs"].values()) * f)
    out["per_part_costs"]["markup"] = part_m
    out["per_batch_costs"]["markup"] = batch_m
    part = sum(out["per_part_costs"].values())
    out["batches"] = batches(sum(out["per_batch_costs"].values()), part, qs)
    if "repeat_batches" in out:  # the mould and its markup stay out of repeat batches
        fixed = sum(v for k, v in out["per_batch_costs"].items() if k != "mould") - mould * f
        out["repeat_batches"] = batches(fixed, part, qs)
    out.setdefault("notes", []).append("includes a markup of %s %% on every cost (markup_percent)" % _fmt(percent))
    return out


def assembly_markup(rows: List[Dict[str, Any]], percent: float) -> List[Dict[str, Any]]:
    """The same margin on an assembly's batches (made and bought parts and labour)."""
    if percent <= 0:
        return rows
    for b in rows:
        m = _money(b["total"] * percent / 100.0)
        b["markup"] = m
        b["total"] = _money(b["total"] + m)
        b["per_assembly"] = _money(b["total"] / b["assemblies"])
    return rows
