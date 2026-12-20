"""Standard catalogue parts: screws, nuts, washers, dowel pins, ball bearings, spur gears, racks and
T-slot extrusions, as plain data plus the rules that pick and size them.

No FreeCAD, standard library only, so every table and rule is unit-tested. The ``add_standard_part``
and ``fasten`` tools (``standard_parts.py``) build the solids from what this module returns. Sizes
are millimetres, angles degrees. Screw sizes use the metric coarse sizes of :mod:`standards`.

Sources (maximum head sizes, as for the counterbores and countersinks in :mod:`standards`):

* ISO 4762 hexagon socket head cap screws: head diameter dk max, head height k max, socket size s,
  socket depth t min, reference thread length b. M18 and M22 are not in ISO 4762; their values are
  DIN 912's, the same screw. Lengths: the standard's preferred lengths within each size's range.
* ISO 4017 hexagon head screws (thread to the head) and ISO 4014 hexagon head bolts (partly
  threaded): width across flats s and head height k (nominal), lengths per size. ISO 4014's thread
  length b is 2d + 6 up to 125 mm, 2d + 12 up to 200 mm and 2d + 25 above.
* ISO 10642 hexagon socket countersunk head screws: theoretical head diameter dk (also in
  :mod:`standards`, which sizes the countersinks), head height k = (dk - d) / 2 for the 90 degree
  head, socket s and depth t; the length includes the head.
* ISO 7380-1 hexagon socket button head screws: dk max, k max, s, t min.
* ISO 4032 hexagon nuts, style 1: s and height m max.
* ISO 7089 plain washers, normal series, and ISO 7090 (the same washer, chamfered, M5 and up):
  hole d1 min, outside diameter d2 max, thickness h.
* ISO 8734 parallel pins, hardened (m6): diameters 1 to 20 mm and their length ranges.
* Deep-groove ball bearings: bore d, outside diameter D and width B of ISO 15 (dimension series
  10, 02, 03, 18; the 60, 62, 63, 68 series and the miniature 62x / 60x bearings) and the edge
  chamfer r min.
* Spur gears: ISO 53 basic rack (addendum 1 m, dedendum 1.25 m), true involute flanks, ISO 54
  preferred modules.
* T-slot profiles: the outline of the common B-type aluminium extrusions (20 x 20 slot 6, 30 x 30
  slot 8, 40 x 40 slot 8): outer size, slot opening, lip thickness and core bore as published by
  the makers. The inside (cavities, webs) is simplified.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from . import standards

# --------------------------------------------------------------------------------------------
# screws
# --------------------------------------------------------------------------------------------

# Preferred nominal lengths (ISO 888 / the screw standards' length tables).
PREFERRED_LENGTHS: List[float] = [2.5, 3, 4, 5, 6, 8, 10, 12, 14, 16, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 80,
                                  90, 100, 110, 120, 130, 140, 150, 160, 180, 200, 220, 240, 260, 280, 300]

# size: (dk, k, s, t, b, lmin, lmax) - ISO 4762 (M18, M22: DIN 912)
SOCKET_HEAD_CAP: Dict[str, Tuple[float, float, float, float, float, float, float]] = {
    "M2": (3.8, 2.0, 1.5, 1.0, 16, 3, 20),
    "M2.5": (4.5, 2.5, 2.0, 1.1, 17, 4, 25),
    "M3": (5.5, 3.0, 2.5, 1.3, 18, 5, 30),
    "M4": (7.0, 4.0, 3.0, 2.0, 20, 6, 40),
    "M5": (8.5, 5.0, 4.0, 2.5, 22, 8, 50),
    "M6": (10.0, 6.0, 5.0, 3.0, 24, 10, 60),
    "M8": (13.0, 8.0, 6.0, 4.0, 28, 12, 80),
    "M10": (16.0, 10.0, 8.0, 5.0, 32, 16, 100),
    "M12": (18.0, 12.0, 10.0, 6.0, 36, 20, 120),
    "M14": (21.0, 14.0, 12.0, 7.0, 40, 25, 140),
    "M16": (24.0, 16.0, 14.0, 8.0, 44, 25, 160),
    "M18": (27.0, 18.0, 14.0, 9.0, 48, 30, 180),
    "M20": (30.0, 20.0, 17.0, 10.0, 52, 30, 200),
    "M22": (33.0, 22.0, 17.0, 11.0, 56, 35, 200),
    "M24": (36.0, 24.0, 19.0, 12.0, 60, 40, 200),
}

# size: (s, k, lmin 4017, lmax 4017, lmin 4014, lmax 4014) - ISO 4017 / ISO 4014
HEX_HEAD: Dict[str, Tuple[float, float, float, float, float, float]] = {
    "M2": (4.0, 1.4, 4, 20, 0, 0),
    "M2.5": (5.0, 1.7, 5, 25, 0, 0),
    "M3": (5.5, 2.0, 6, 30, 20, 30),
    "M4": (7.0, 2.8, 8, 40, 25, 40),
    "M5": (8.0, 3.5, 10, 50, 25, 50),
    "M6": (10.0, 4.0, 12, 60, 30, 60),
    "M8": (13.0, 5.3, 16, 80, 40, 80),
    "M10": (16.0, 6.4, 20, 100, 45, 100),
    "M12": (18.0, 7.5, 25, 120, 50, 120),
    "M14": (21.0, 8.8, 30, 140, 60, 140),
    "M16": (24.0, 10.0, 30, 200, 65, 160),
    "M18": (27.0, 11.5, 35, 200, 70, 180),
    "M20": (30.0, 12.5, 40, 200, 80, 200),
    "M22": (34.0, 14.0, 45, 200, 90, 220),
    "M24": (36.0, 15.0, 50, 200, 90, 240),
}

# size: (k, s, t, lmin, lmax) - ISO 10642 (dk: standards.COUNTERSUNK_HEAD)
COUNTERSUNK: Dict[str, Tuple[float, float, float, float, float]] = {
    "M3": (1.86, 2.0, 1.1, 8, 30),
    "M4": (2.48, 2.5, 1.5, 8, 40),
    "M5": (3.1, 3.0, 1.9, 8, 50),
    "M6": (3.72, 4.0, 2.2, 8, 60),
    "M8": (4.96, 5.0, 3.0, 10, 80),
    "M10": (6.2, 6.0, 3.6, 12, 100),
    "M12": (7.44, 8.0, 4.3, 20, 100),
    "M14": (8.4, 10.0, 4.5, 25, 100),
    "M16": (8.8, 10.0, 4.8, 30, 100),
    "M20": (10.16, 12.0, 5.6, 35, 100),
}

# size: (dk, k, s, t, lmin, lmax) - ISO 7380-1
BUTTON_HEAD: Dict[str, Tuple[float, float, float, float, float, float]] = {
    "M3": (5.7, 1.65, 2.0, 1.04, 6, 12),
    "M4": (7.6, 2.2, 2.5, 1.3, 8, 16),
    "M5": (9.5, 2.75, 3.0, 1.56, 10, 30),
    "M6": (10.5, 3.3, 4.0, 2.08, 10, 30),
    "M8": (14.0, 4.4, 5.0, 2.6, 10, 40),
    "M10": (17.5, 5.5, 6.0, 3.12, 16, 40),
    "M12": (21.0, 6.6, 8.0, 4.16, 16, 50),
    "M16": (28.0, 8.8, 10.0, 5.2, 30, 50),
}

# --------------------------------------------------------------------------------------------
# nuts, washers, pins
# --------------------------------------------------------------------------------------------

# size: (s, m) - ISO 4032
HEX_NUT: Dict[str, Tuple[float, float]] = {
    "M2": (4.0, 1.6), "M2.5": (5.0, 2.0), "M3": (5.5, 2.4), "M3.5": (6.0, 2.8), "M4": (7.0, 3.2),
    "M5": (8.0, 4.7), "M6": (10.0, 5.2), "M8": (13.0, 6.8), "M10": (16.0, 8.4), "M12": (18.0, 10.8),
    "M14": (21.0, 12.8), "M16": (24.0, 14.8), "M18": (27.0, 15.8), "M20": (30.0, 18.0), "M22": (34.0, 19.4),
    "M24": (36.0, 21.5),
}

# size: (d1, d2, h) - ISO 7089 (ISO 7090 from M5: the same sizes, chamfered)
WASHER: Dict[str, Tuple[float, float, float]] = {
    "M2": (2.2, 5.0, 0.3), "M2.5": (2.7, 6.0, 0.5), "M3": (3.2, 7.0, 0.5), "M3.5": (3.7, 8.0, 0.5),
    "M4": (4.3, 9.0, 0.8), "M5": (5.3, 10.0, 1.0), "M6": (6.4, 12.0, 1.6), "M8": (8.4, 16.0, 1.6),
    "M10": (10.5, 20.0, 2.0), "M12": (13.0, 24.0, 2.5), "M14": (15.0, 28.0, 2.5), "M16": (17.0, 30.0, 3.0),
    "M18": (19.0, 34.0, 3.0), "M20": (21.0, 37.0, 3.0), "M22": (23.0, 39.0, 3.0), "M24": (25.0, 44.0, 4.0),
}
CHAMFERED_WASHER_FROM = 5.0  # ISO 7090 starts at M5

# diameter: (lmin, lmax) - ISO 8734
DOWEL_PIN: Dict[float, Tuple[float, float]] = {
    1: (3, 10), 1.5: (4, 16), 2: (5, 20), 2.5: (6, 24), 3: (8, 30), 4: (10, 40), 5: (12, 50), 6: (14, 60),
    8: (18, 80), 10: (22, 100), 12: (26, 100), 16: (40, 100), 20: (50, 100),
}
DOWEL_LENGTHS: List[float] = [3, 4, 5, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 30, 32, 35, 40, 45, 50, 55, 60,
                              65, 70, 75, 80, 85, 90, 95, 100]

# --------------------------------------------------------------------------------------------
# part types
# --------------------------------------------------------------------------------------------

SCREWS = ["socket_head_cap_screw", "hex_head_screw", "hex_head_bolt", "countersunk_screw", "button_head_screw"]
PART_TYPES = SCREWS + ["hex_nut", "washer", "chamfered_washer", "dowel_pin", "ball_bearing", "spur_gear", "rack",
                       "tslot_profile"]

STANDARD = {
    "socket_head_cap_screw": "ISO 4762",
    "hex_head_screw": "ISO 4017",
    "hex_head_bolt": "ISO 4014",
    "countersunk_screw": "ISO 10642",
    "button_head_screw": "ISO 7380-1",
    "hex_nut": "ISO 4032",
    "washer": "ISO 7089",
    "chamfered_washer": "ISO 7090",
    "dowel_pin": "ISO 8734",
    "ball_bearing": "ISO 15",
}

DESCRIPTION = {
    "socket_head_cap_screw": "socket head cap screw",
    "hex_head_screw": "hexagon head screw",
    "hex_head_bolt": "hexagon head bolt",
    "countersunk_screw": "countersunk socket head screw",
    "button_head_screw": "button head socket screw",
    "hex_nut": "hexagon nut",
    "washer": "plain washer",
    "chamfered_washer": "plain washer, chamfered",
    "dowel_pin": "parallel pin, hardened",
    "ball_bearing": "deep groove ball bearing",
    "spur_gear": "spur gear",
    "rack": "gear rack",
    "tslot_profile": "aluminium T-slot profile",
}

DEFAULT_MATERIAL = {"tslot_profile": "aluminium"}  # everything else is steel


def default_material(part_type: str) -> str:
    return DEFAULT_MATERIAL.get(part_type, "steel")


def _fmt(x: float) -> str:
    return ("%.3f" % x).rstrip("0").rstrip(".")


def metric_size(text: Any) -> str:
    """'m5', 'M5x0.8' -> 'M5'. Inch sizes are refused: the parts library is metric."""
    try:
        size = standards.normalize_size(str(text or "").strip())
    except ValueError as exc:
        raise ValueError("%s" % exc)
    if not size.startswith("M"):
        raise ValueError("standard parts are metric only (ISO); %s is an inch size. Use a metric size such as "
                         "M5" % size)
    return size


def screw_table(part_type: str) -> Dict[str, Any]:
    return {"socket_head_cap_screw": SOCKET_HEAD_CAP, "hex_head_screw": HEX_HEAD, "hex_head_bolt": HEX_HEAD,
            "countersunk_screw": COUNTERSUNK, "button_head_screw": BUTTON_HEAD}[part_type]


def sizes_for(part_type: str) -> List[str]:
    """Sizes the standard covers for ``part_type`` (screws, nuts, washers), in order."""
    if part_type in SCREWS:
        table = screw_table(part_type)
        if part_type == "hex_head_bolt":
            return [s for s in table if table[s][4] > 0]
        return list(table)
    if part_type == "hex_nut":
        return list(HEX_NUT)
    if part_type == "washer":
        return list(WASHER)
    if part_type == "chamfered_washer":
        return [s for s in WASHER if standards.METRIC_COARSE[s][0] >= CHAMFERED_WASHER_FROM]
    raise ValueError("%s has no metric screw sizes" % part_type)


def check_size(part_type: str, size: Any) -> str:
    s = metric_size(size)
    have = sizes_for(part_type)
    if s not in have:
        raise ValueError("%s has no %s %s; sizes: %s" % (STANDARD[part_type], s, DESCRIPTION[part_type], ", ".join(have)))
    return s


def length_range(part_type: str, size: str) -> Tuple[float, float]:
    row = screw_table(part_type)[size]
    if part_type == "socket_head_cap_screw":
        return row[5], row[6]
    if part_type == "hex_head_screw":
        return row[2], row[3]
    if part_type == "hex_head_bolt":
        return row[4], row[5]
    if part_type == "countersunk_screw":
        return row[3], row[4]
    return row[4], row[5]  # button head


def screw_lengths(part_type: str, size: str) -> List[float]:
    """Preferred lengths the standard lists for this screw."""
    lo, hi = length_range(part_type, size)
    return [x for x in PREFERRED_LENGTHS if lo - 1e-9 <= x <= hi + 1e-9]


def check_screw_length(part_type: str, size: str, length: float) -> float:
    lengths = screw_lengths(part_type, size)
    for x in lengths:
        if abs(x - length) < 1e-6:
            return x
    raise ValueError("%s %s comes in lengths %s mm, not %s mm" % (STANDARD[part_type], size,
                     ", ".join(_fmt(x) for x in lengths), _fmt(length)))


def pick_length(part_type: str, size: str, needed: float, at_most: Optional[float] = None) -> float:
    """The shortest preferred length of at least ``needed`` (and at most ``at_most``). Raises ValueError."""
    lengths = screw_lengths(part_type, size)
    for x in lengths:
        if x >= needed - 1e-6:
            if at_most is not None and x > at_most + 1e-6:
                break
            return x
    limit = "" if at_most is None else " and at most %s mm" % _fmt(at_most)
    raise ValueError("no %s %s length is at least %s mm%s; it comes in %s mm" % (
        STANDARD[part_type], size, _fmt(needed), limit, ", ".join(_fmt(x) for x in lengths)))


def thread_length(part_type: str, size: str, length: float) -> float:
    """Length of the thread from the tip (b), as the standard gives it; the rest is plain shank."""
    d = standards.METRIC_COARSE[size][0]
    if part_type == "socket_head_cap_screw":
        b = SOCKET_HEAD_CAP[size][4]
        return min(length, b)
    if part_type == "hex_head_bolt":
        b = 2 * d + 6 if length <= 125 else 2 * d + 12 if length <= 200 else 2 * d + 25
        return min(length, b)
    if part_type == "countersunk_screw":
        return length - COUNTERSUNK[size][0]  # fully threaded below the head
    return length  # ISO 4017, ISO 7380: threaded to the head


def screw_head(part_type: str, size: str) -> Dict[str, Any]:
    """The head: kind (cylinder / hex / countersunk / button), diameter (across corners for hex), height,
    socket size and depth, and the bearing diameter (what sits on the part)."""
    d = standards.METRIC_COARSE[size][0]
    if part_type == "socket_head_cap_screw":
        dk, k, s, t = SOCKET_HEAD_CAP[size][:4]
        return {"kind": "cylinder", "diameter": dk, "height": k, "socket": s, "socket_depth": t, "bearing_diameter": dk}
    if part_type in ("hex_head_screw", "hex_head_bolt"):
        s, k = HEX_HEAD[size][:2]
        e = s / math.cos(math.radians(30))
        return {"kind": "hex", "across_flats": s, "diameter": e, "height": k, "bearing_diameter": s}
    if part_type == "countersunk_screw":
        k, s, t = COUNTERSUNK[size][:3]
        dk = standards.COUNTERSUNK_HEAD[size]
        return {"kind": "countersunk", "diameter": dk, "height": k, "socket": s, "socket_depth": t,
                "angle": standards.COUNTERSINK_ANGLE, "bearing_diameter": dk, "shank": d}
    dk, k, s, t = BUTTON_HEAD[size][:4]
    return {"kind": "button", "diameter": dk, "height": k, "socket": s, "socket_depth": t, "bearing_diameter": dk}


def screw_spec(part_type: str, size: Any, length: Any) -> Dict[str, Any]:
    """Everything to build and describe a screw. Raises ValueError for sizes and lengths the standard lacks."""
    s = check_size(part_type, size)
    if length is None:
        raise ValueError("give the screw's length in mm (%s %s: %s)" % (STANDARD[part_type], s, ", ".join(
            _fmt(x) for x in screw_lengths(part_type, s))))
    L = check_screw_length(part_type, s, float(length))
    d, p = standards.METRIC_COARSE[s]
    std = STANDARD[part_type]
    return {"type": part_type, "standard": std, "size": s, "length": L, "diameter": d, "pitch": p,
            "thread": "%s-6g" % s, "thread_length": thread_length(part_type, s, L),
            "head": screw_head(part_type, s), "designation": "%s %sx%s" % (std, s, _fmt(L)),
            "description": DESCRIPTION[part_type]}


def nut_spec(size: Any) -> Dict[str, Any]:
    s = check_size("hex_nut", size)
    af, m = HEX_NUT[s]
    d, p = standards.METRIC_COARSE[s]
    return {"type": "hex_nut", "standard": "ISO 4032", "size": s, "diameter": d, "pitch": p, "thread": "%s-6H" % s,
            "across_flats": af, "across_corners": af / math.cos(math.radians(30)), "height": m,
            "designation": "ISO 4032 %s" % s, "description": DESCRIPTION["hex_nut"]}


def washer_spec(size: Any, chamfered: bool = False) -> Dict[str, Any]:
    kind = "chamfered_washer" if chamfered else "washer"
    s = check_size(kind, size)
    d1, d2, h = WASHER[s]
    std = STANDARD[kind]
    return {"type": kind, "standard": std, "size": s, "inner_diameter": d1, "outer_diameter": d2, "thickness": h,
            "designation": "%s %s" % (std, s), "description": DESCRIPTION[kind]}


def dowel_spec(diameter: Any, length: Any) -> Dict[str, Any]:
    try:
        d = float(str(diameter).strip().lower().lstrip("d").lstrip("ø").lstrip("m"))
    except ValueError:
        raise ValueError("give a dowel pin diameter in mm (%s)" % ", ".join(_fmt(x) for x in DOWEL_PIN))
    match = [x for x in DOWEL_PIN if abs(x - d) < 1e-6]
    if not match:
        raise ValueError("ISO 8734 has no %s mm pin; diameters: %s mm" % (_fmt(d), ", ".join(_fmt(x) for x in DOWEL_PIN)))
    d = match[0]
    lo, hi = DOWEL_PIN[d]
    lengths = [x for x in DOWEL_LENGTHS if lo - 1e-9 <= x <= hi + 1e-9]
    if length is None or not any(abs(x - float(length)) < 1e-6 for x in lengths):
        raise ValueError("an ISO 8734 %s mm pin comes in lengths %s mm%s" % (
            _fmt(d), ", ".join(_fmt(x) for x in lengths), "" if length is None else ", not %s mm" % _fmt(float(length))))
    L = float(length)
    return {"type": "dowel_pin", "standard": "ISO 8734", "size": "%s" % _fmt(d), "diameter": d, "length": L,
            "tolerance": "m6", "chamfer": round(0.1 * d, 3), "designation": "ISO 8734 %sx%s" % (_fmt(d), _fmt(L)),
            "description": DESCRIPTION["dowel_pin"]}


# --------------------------------------------------------------------------------------------
# bearings
# --------------------------------------------------------------------------------------------

# designation: (bore d, outside D, width B, edge chamfer r min) - ISO 15
BEARINGS: Dict[str, Tuple[float, float, float, float]] = {
    # miniature and small bore
    "623": (3, 10, 4, 0.15), "624": (4, 13, 5, 0.2), "625": (5, 16, 5, 0.3), "626": (6, 19, 6, 0.3),
    "627": (7, 22, 7, 0.3), "608": (8, 22, 7, 0.3), "609": (9, 24, 7, 0.3), "629": (9, 26, 8, 0.3),
    "688": (8, 16, 5, 0.2), "698": (8, 19, 6, 0.3),
    # thin section 618 / 68 series
    "6800": (10, 19, 5, 0.3), "6801": (12, 21, 5, 0.3), "6802": (15, 24, 5, 0.3), "6803": (17, 26, 5, 0.3),
    "6804": (20, 32, 7, 0.3), "6805": (25, 37, 7, 0.3), "6806": (30, 42, 7, 0.3),
    # 60 series (dimension series 10)
    "6000": (10, 26, 8, 0.3), "6001": (12, 28, 8, 0.3), "6002": (15, 32, 9, 0.3), "6003": (17, 35, 10, 0.3),
    "6004": (20, 42, 12, 0.6), "6005": (25, 47, 12, 0.6), "6006": (30, 55, 13, 1.0), "6007": (35, 62, 14, 1.0),
    "6008": (40, 68, 15, 1.0), "6009": (45, 75, 16, 1.0), "6010": (50, 80, 16, 1.0),
    # 62 series (dimension series 02)
    "6200": (10, 30, 9, 0.6), "6201": (12, 32, 10, 0.6), "6202": (15, 35, 11, 0.6), "6203": (17, 40, 12, 0.6),
    "6204": (20, 47, 14, 1.0), "6205": (25, 52, 15, 1.0), "6206": (30, 62, 16, 1.0), "6207": (35, 72, 17, 1.1),
    "6208": (40, 80, 18, 1.1), "6209": (45, 85, 19, 1.1), "6210": (50, 90, 20, 1.1),
    # 63 series (dimension series 03)
    "6300": (10, 35, 11, 0.6), "6301": (12, 37, 12, 1.0), "6302": (15, 42, 13, 1.0), "6303": (17, 47, 14, 1.0),
    "6304": (20, 52, 15, 1.1), "6305": (25, 62, 17, 1.1), "6306": (30, 72, 19, 1.1), "6307": (35, 80, 21, 1.5),
    "6308": (40, 90, 23, 1.5), "6309": (45, 100, 25, 1.5), "6310": (50, 110, 27, 2.0),
}
BEARING_SUFFIXES = ("-2RS", "-2Z", "-ZZ", "-RS", "-Z", "2RS", "ZZ", "2Z", "RS", "Z")


def bearing_spec(designation: Any) -> Dict[str, Any]:
    text = str(designation or "").strip().upper().replace(" ", "")
    suffix = ""
    for suf in BEARING_SUFFIXES:
        if text.endswith(suf) and text[:-len(suf)].rstrip("-") in BEARINGS:
            suffix = "-" + suf.lstrip("-")
            text = text[:-len(suf)].rstrip("-")
            break
    if text not in BEARINGS:
        raise ValueError("unknown bearing %r; deep groove ball bearings: %s (with -2RS / -2Z seals if you like)"
                         % (designation, ", ".join(BEARINGS)))
    d, D, B, rs = BEARINGS[text]
    return {"type": "ball_bearing", "standard": "ISO 15", "size": text + suffix, "bore": float(d),
            "outer_diameter": float(D), "width": float(B), "chamfer": rs,
            "designation": "%s%s" % (text, suffix), "description": DESCRIPTION["ball_bearing"]}


# --------------------------------------------------------------------------------------------
# T-slot extrusions
# --------------------------------------------------------------------------------------------

# name: (outer size a, slot opening w, lip thickness t, cavity width W, cavity depth D, core bore)
TSLOT: Dict[str, Tuple[float, float, float, float, float, float]] = {
    "20x20": (20.0, 6.2, 1.8, 11.0, 5.4, 4.2),
    "30x30": (30.0, 8.2, 2.2, 16.5, 9.0, 6.8),
    "40x40": (40.0, 8.2, 4.3, 20.0, 12.2, 6.8),
}
TSLOT_SLOT = {"20x20": "B-type slot 6", "30x30": "B-type slot 8", "40x40": "B-type slot 8"}


def tslot_spec(size: Any, length: Any) -> Dict[str, Any]:
    key = str(size or "").strip().lower().replace(" ", "").replace("×", "x")
    key = {"20": "20x20", "2020": "20x20", "30": "30x30", "3030": "30x30", "40": "40x40", "4040": "40x40"}.get(key, key)
    if key not in TSLOT:
        raise ValueError("unknown T-slot profile %r; profiles: %s" % (size, ", ".join(
            "%s (%s)" % (k, TSLOT_SLOT[k]) for k in TSLOT)))
    if length is None or float(length) <= 0:
        raise ValueError("give the length to cut the profile to (mm)")
    a, w, t, W, D, bore = TSLOT[key]
    L = float(length)
    return {"type": "tslot_profile", "standard": "%s %s" % (key, TSLOT_SLOT[key]), "size": key, "length": L,
            "outer_size": a, "slot_width": w, "lip_thickness": t, "cavity_width": W, "slot_depth": D, "core_bore": bore,
            "designation": "T-slot profile %s %s, L=%s" % (key, TSLOT_SLOT[key], _fmt(L)),
            "description": DESCRIPTION["tslot_profile"]}


def tslot_outline(a: float, w: float, t: float, W: float, D: float) -> List[Tuple[float, float]]:
    """Outer outline of a T-slot profile centred on the origin, counter-clockwise: the square with one
    slot per side (opening w, lips t thick, cavity W wide narrowing at 45 degrees to the opening width at
    depth D below the face)."""
    h = a / 2.0
    k = (W - w) / 2.0
    h1 = D - t - k
    if h1 < 0:
        raise ValueError("T-slot cavity is too shallow for its width")
    # one slot on the +X face, as (depth from the face, offset along the face), walking with +y
    slot = [(0, -w / 2), (t, -w / 2), (t, -W / 2), (t + h1, -W / 2), (D, -w / 2), (D, w / 2), (t + h1, W / 2),
            (t, W / 2), (t, w / 2), (0, w / 2)]
    pts: List[Tuple[float, float]] = []
    for quarter in range(4):
        c, s = [(1, 0), (0, 1), (-1, 0), (0, -1)][quarter]
        # corner before this face's slot, then the slot (local x = h - depth, local y = offset)
        local = [(h, -h)] + [(h - dep, off) for dep, off in slot]
        for x, y in local:
            pts.append((round(c * x - s * y, 9), round(s * x + c * y, 9)))
    return pts


# --------------------------------------------------------------------------------------------
# spur gears and racks
# --------------------------------------------------------------------------------------------

# ISO 54 preferred modules, first and second choice
MODULES: List[float] = [0.3, 0.4, 0.5, 0.6, 0.7, 0.75, 0.8, 0.9, 1, 1.125, 1.25, 1.375, 1.5, 1.75, 2, 2.25, 2.5,
                        2.75, 3, 3.5, 4, 4.5, 5, 5.5, 6, 7, 8, 9, 10, 11, 12, 14, 16, 18, 20]
ADDENDUM = 1.0  # x module, ISO 53 basic rack
DEDENDUM = 1.25


def involute(alpha: float) -> float:
    return math.tan(alpha) - alpha


def gear_spec(module: Any, teeth: Any, pressure_angle: Any = 20.0, face_width: Any = None, bore: Any = None,
              hub_diameter: Any = None, hub_length: Any = None, backlash: Any = 0.0) -> Dict[str, Any]:
    if module is None or teeth is None:
        raise ValueError("a spur gear needs module and teeth")
    m, z = float(module), int(teeth)
    alpha = float(pressure_angle if pressure_angle is not None else 20.0)
    if m <= 0:
        raise ValueError("module must be positive")
    if z < 6:
        raise ValueError("a spur gear needs at least 6 teeth")
    if not 10 <= alpha <= 35:
        raise ValueError("pressure_angle must be between 10 and 35 degrees (20 is standard)")
    r = m * z / 2.0
    ra = r + ADDENDUM * m
    rf = r - DEDENDUM * m
    rb = r * math.cos(math.radians(alpha))
    bl = float(backlash or 0.0)
    if bl < 0 or bl > 0.5 * m:
        raise ValueError("backlash must be between 0 and half the module (%s mm)" % _fmt(0.5 * m))
    # half tooth angle at the base circle: pi/2z at the pitch circle (minus half the backlash), plus inv(alpha)
    half_pitch = math.pi / (2.0 * z) - bl / (4.0 * r)
    psi_b = half_pitch + involute(math.radians(alpha))
    tip_half = psi_b - involute(math.acos(rb / ra))
    if tip_half <= 0.01 / ra:
        raise ValueError("the teeth come to a point below the tip circle; use more teeth or a smaller pressure angle")
    fw = float(face_width) if face_width is not None else 10.0 * m
    if fw <= 0:
        raise ValueError("face_width must be positive")
    out: Dict[str, Any] = {
        "type": "spur_gear", "standard": "ISO 53 involute", "module": m, "teeth": z, "pressure_angle": alpha,
        "pitch_diameter": 2 * r, "tip_diameter": 2 * ra, "root_diameter": 2 * rf, "base_diameter": 2 * rb,
        "face_width": fw, "backlash": bl, "tooth_thickness": round(2 * r * half_pitch, 6),
        "designation": "Spur gear m%s z%d %sdeg" % (_fmt(m), z, _fmt(alpha)), "description": "spur gear",
        "size": "m%s z%d" % (_fmt(m), z),
    }
    if not any(abs(m - x) < 1e-9 for x in MODULES):
        out["note"] = "module %s is not an ISO 54 preferred module" % _fmt(m)
    min_teeth = 2.0 / math.sin(math.radians(alpha)) ** 2
    if z < min_teeth:
        out["undercut_warning"] = ("%d teeth is below %d, where a generated gear is undercut; this profile is not "
                                   "undercut, so check the mesh with check_interference" % (z, math.ceil(min_teeth)))
    if bore is not None and float(bore) > 0:
        if float(bore) >= 2 * rf - 2 * m:
            raise ValueError("bore %s mm leaves no rim under the teeth (root diameter %s mm)" % (_fmt(float(bore)),
                             _fmt(2 * rf)))
        out["bore"] = float(bore)
    if hub_diameter is not None or hub_length is not None:
        if hub_diameter is None or hub_length is None:
            raise ValueError("a hub needs hub_diameter and hub_length")
        hd, hl = float(hub_diameter), float(hub_length)
        if hd <= out.get("bore", 0) or hl <= 0:
            raise ValueError("hub_diameter must exceed the bore and hub_length must be positive")
        out["hub_diameter"], out["hub_length"] = hd, hl
    return out


def gear_tooth(spec: Dict[str, Any], samples: int = 12) -> Dict[str, Any]:
    """One tooth centred on +X: the lower flank's points from its root end to the tip (the upper flank is
    its mirror in the X axis), whether a radial line joins the root circle to the base circle, and the
    radii. Points are (x, y)."""
    m, z, alpha = spec["module"], spec["teeth"], math.radians(spec["pressure_angle"])
    r = m * z / 2.0
    ra, rf, rb = spec["tip_diameter"] / 2, spec["root_diameter"] / 2, spec["base_diameter"] / 2
    half_pitch = math.pi / (2.0 * z) - spec.get("backlash", 0.0) / (4.0 * r)
    psi_b = half_pitch + involute(alpha)
    r0 = max(rb, rf)
    pts = []
    for i in range(samples + 1):
        # sample evenly in the roll angle, which spaces points more evenly along the flank than the radius
        t0 = math.sqrt(max(0.0, (r0 / rb) ** 2 - 1))
        t1 = math.sqrt((ra / rb) ** 2 - 1)
        t = t0 + (t1 - t0) * i / samples
        rho = rb * math.sqrt(1 + t * t)
        phi = psi_b - involute(math.acos(min(1.0, rb / rho)))
        pts.append((rho * math.cos(-phi), rho * math.sin(-phi)))
    return {"flank": pts, "radial": rf < rb, "psi_base": psi_b, "rf": rf, "ra": ra, "rb": rb}


def mesh_placement(spec1: Dict[str, Any], spec2: Dict[str, Any], direction_deg: float) -> Tuple[float, float]:
    """Where a second gear meshes with a gear whose tooth 0 points along its local +X: the centre distance
    and the second gear's rotation (degrees, about the shared axis, in the first gear's frame) so a
    tooth of each sits in a space of the other. ``direction_deg`` is the direction of the second
    gear's centre in the first gear's frame."""
    _check_pair(spec1, spec2)
    z1, z2 = spec1["teeth"], spec2["teeth"]
    a = spec1["module"] * (z1 + z2) / 2.0
    phi = math.radians(direction_deg)
    p1, p2 = 2 * math.pi / z1, 2 * math.pi / z2
    f1 = (phi / p1) % 1.0
    theta2 = phi + math.pi - p2 * (0.5 - f1)
    return a, math.degrees(theta2) % 360.0


def rack_mesh_offset(gear: Dict[str, Any], rack: Dict[str, Any], direction_deg: float) -> Tuple[float, float]:
    """For a rack meshing with a gear: the distance of the rack's pitch line from the gear's centre and
    the rack's local x at the contact point, so a gear tooth sits in a rack space (the rack's teeth are
    centred on x = (k + 1/2) * pitch; its local x runs along the gear's direction of rotation)."""
    _check_pair(gear, rack)
    p = math.pi * rack["module"]
    z1 = gear["teeth"]
    f1 = (math.radians(direction_deg) / (2 * math.pi / z1)) % 1.0
    middle = math.floor(rack["teeth"] / 2.0)
    return gear["pitch_diameter"] / 2.0, (f1 + middle) * p


def _check_pair(a: Dict[str, Any], b: Dict[str, Any]) -> None:
    if abs(a["module"] - b["module"]) > 1e-9:
        raise ValueError("gears mesh only with the same module (%s and %s)" % (_fmt(a["module"]), _fmt(b["module"])))
    if abs(a["pressure_angle"] - b["pressure_angle"]) > 1e-9:
        raise ValueError("gears mesh only with the same pressure angle (%s and %s deg)"
                         % (_fmt(a["pressure_angle"]), _fmt(b["pressure_angle"])))


def rack_spec(module: Any, teeth: Any, pressure_angle: Any = 20.0, face_width: Any = None, height: Any = None,
              backlash: Any = 0.0) -> Dict[str, Any]:
    if module is None or teeth is None:
        raise ValueError("a rack needs module and teeth (the number of teeth sets its length: teeth x pi x module)")
    m, n = float(module), int(teeth)
    alpha = float(pressure_angle if pressure_angle is not None else 20.0)
    if m <= 0 or n < 1:
        raise ValueError("module must be positive and teeth at least 1")
    if not 10 <= alpha <= 35:
        raise ValueError("pressure_angle must be between 10 and 35 degrees (20 is standard)")
    p = math.pi * m
    bl = float(backlash or 0.0)
    if bl < 0 or bl > 0.5 * m:
        raise ValueError("backlash must be between 0 and half the module (%s mm)" % _fmt(0.5 * m))
    fw = float(face_width) if face_width is not None else 10.0 * m
    body = float(height) if height is not None else 2.0 * m + DEDENDUM * m
    if fw <= 0 or body <= DEDENDUM * m:
        raise ValueError("face_width must be positive and height more than the dedendum (%s mm)" % _fmt(DEDENDUM * m))
    return {"type": "rack", "standard": "ISO 53 basic rack", "module": m, "teeth": n, "pressure_angle": alpha,
            "pitch": p, "length": n * p, "face_width": fw, "height": body, "backlash": bl,
            "tooth_thickness": p / 2.0 - bl / 2.0, "designation": "Gear rack m%s, %d teeth" % (_fmt(m), n),
            "description": "gear rack", "size": "m%s x%d" % (_fmt(m), n)}


def rack_outline(spec: Dict[str, Any]) -> List[Tuple[float, float]]:
    """The rack's outline in its XY plane: teeth along +X from x = 0, pitch line on y = 0, tips at +m,
    bottom face at -height. Counter-clockwise."""
    m, p, n = spec["module"], spec["pitch"], spec["teeth"]
    tan_a = math.tan(math.radians(spec["pressure_angle"]))
    half = spec["tooth_thickness"] / 2.0
    ha, hf = ADDENDUM * m, DEDENDUM * m
    tip = half - ha * tan_a
    root = half + hf * tan_a
    if tip <= 0:
        raise ValueError("the rack teeth come to a point; reduce the pressure angle")
    if root >= p / 2.0:
        raise ValueError("the rack's tooth roots overlap; reduce the pressure angle")
    pts: List[Tuple[float, float]] = [(0.0, -spec["height"])]
    pts.append((n * p, -spec["height"]))
    pts.append((n * p, -hf))
    for k in range(n - 1, -1, -1):  # right to left along the top
        c = (k + 0.5) * p
        pts += [(c + root, -hf), (c + tip, ha), (c - tip, ha), (c - root, -hf)]
    pts.append((0.0, -hf))
    out: List[Tuple[float, float]] = []
    for x, y in pts:
        q = (round(x, 9), round(y, 9))
        if not out or (abs(out[-1][0] - q[0]) > 1e-9 or abs(out[-1][1] - q[1]) > 1e-9):
            out.append(q)
    return out


# --------------------------------------------------------------------------------------------
# fastening recorded holes
# --------------------------------------------------------------------------------------------

DEFAULT_ENGAGEMENT = 1.5  # x d: thread engagement in a tapped hole or a mating part (steel in aluminium)
NUT_PROTRUSION = 2  # pitches of thread beyond the nut


def screw_for_head(head: str) -> str:
    """The screw a hole's head type is made for."""
    return {"counterbore": "socket_head_cap_screw", "countersink": "countersunk_screw"}.get(head, "socket_head_cap_screw")


def seat_depth(hole: Dict[str, Any], screw: Dict[str, Any]) -> float:
    """Depth below the drilled face of the plane the screw's head bears on (counterbore floor), or, for
    a countersunk screw in a countersink, of the head's top. Raises ValueError when the screw's head does
    not fit the hole's head."""
    head = hole.get("head") or {}
    htype = head.get("type", "none")
    sh = screw["head"]
    if sh["kind"] == "countersunk":
        if htype != "countersink":
            raise ValueError("a countersunk screw needs a countersunk hole; this hole has %s" % (
                "a counterbore" if htype == "counterbore" else "no countersink"))
        angle = float(head.get("angle") or 0)
        if abs(angle - sh["angle"]) > 0.5:
            raise ValueError("the countersink is %s deg but an %s head is %s deg" % (_fmt(angle), screw["standard"],
                             _fmt(sh["angle"])))
        dc = float(head["diameter"])
        if dc < sh["diameter"] - 1e-6:
            raise ValueError("the countersink (dia %s mm) is smaller than the %s head (dia %s mm)" % (
                _fmt(dc), screw["designation"], _fmt(sh["diameter"])))
        return (dc - sh["diameter"]) / 2.0 / math.tan(math.radians(angle / 2.0))
    if htype == "countersink":
        raise ValueError("a countersunk hole needs a countersunk screw (screw='countersunk_screw')")
    if htype == "counterbore":
        dc = float(head["diameter"])
        if sh["diameter"] > dc - 1e-6:
            raise ValueError("the %s head (dia %s mm) does not fit the dia %s mm counterbore; use a socket head cap "
                             "screw" % (screw["standard"], _fmt(sh["diameter"]), _fmt(dc)))
        return float(head["depth"])
    return 0.0


def fastener_stack(hole: Dict[str, Any], part_type: str, size: str, exit_depth: Optional[float],
                   grip: Optional[float] = None, engagement: Optional[float] = None, washer: bool = False,
                   nut: bool = False, length: Optional[float] = None) -> Dict[str, Any]:
    """Choose the screw, washers and nut for one recorded hole and say where each goes.

    ``hole`` is a CopilotHoles record (kind, head, depth, thread_depth, drill_diameter). Positions are
    depths along the hole's axis from the drilled face, positive into the material. ``exit_depth`` is
    where a through hole leaves the part (measured on the geometry), None for a blind hole.

    * Clearance and plain holes: the screw clamps the part from its seat to the exit (``grip``
      overrides that thickness, e.g. to clamp a second plate below) and either holds in a nut
      (``nut``) or reaches ``engagement`` (default 1.5 d) into whatever is below.
    * Tapped holes: ``grip`` is the thickness of the parts clamped on the face (default 0), and the
      screw engages ``engagement`` (default 1.5 d, at most the thread depth of a blind hole).

    Returns depths: ``bearing`` (the head's bearing face; for countersunk screws the head's top),
    ``tip``, ``head_washer`` / ``nut_washer`` (the washer's face towards the head) and ``nut``,
    plus the chosen ``length`` and ``needed`` (the shortest length that works).
    """
    kind = hole.get("kind", "clearance")
    d, p = standards.METRIC_COARSE[size]
    probe = screw_spec(part_type, size, screw_lengths(part_type, size)[-1])
    countersunk = probe["head"]["kind"] == "countersunk"
    seat = seat_depth(hole, probe)
    htype = (hole.get("head") or {}).get("type", "none")
    notes: List[str] = []
    out: Dict[str, Any] = {"seat": round(seat, 6)}
    drill = hole.get("drill_diameter")
    if kind != "tapped" and drill is not None and float(drill) <= d + 1e-6:
        raise ValueError("the hole (dia %s mm) is too small for an %s screw; it needs a clearance hole" % (
            _fmt(float(drill)), size))
    if kind == "tapped" and hole.get("size") not in (None, "custom") and hole.get("size") != size:
        raise ValueError("the hole is tapped %s; it takes %s screws, not %s" % (hole.get("size"), hole.get("size"), size))
    wash = washer_spec(size) if washer else None
    wh = wash["thickness"] if wash else 0.0
    head_washer = wash is not None and not countersunk and (htype == "none" or kind == "tapped")
    if wash is not None and not head_washer:
        notes.append("no washer under the head: %s" % (
            "a countersunk head sits in its countersink" if countersunk else "an ISO 7089 washer does not fit the "
            "counterbore"))
    at_most: Optional[float] = None
    if kind == "tapped":
        clamp = float(grip or 0.0)
        if clamp < 0:
            raise ValueError("grip cannot be negative")
        if clamp == 0:
            notes.append("nothing is clamped (grip 0), so the head sits on the tapped part; give grip, the "
                         "thickness of the parts the screw holds down")
        bearing = seat - clamp - (wh if head_washer else 0.0)
        if head_washer:
            out["head_washer"] = bearing
        if exit_depth is None:
            usable = float(hole.get("thread_depth") or hole.get("depth") or 0.0)
            if usable <= 0:
                raise ValueError("the tapped hole's depth is not recorded")
            at_most = usable - bearing
        else:
            usable = exit_depth
        eng = min(float(engagement) if engagement is not None else DEFAULT_ENGAGEMENT * d, usable)
        if engagement is None and eng < DEFAULT_ENGAGEMENT * d - 1e-6:
            notes.append("thread engagement %s mm (the thread is only that deep)" % _fmt(eng))
        needed = eng - bearing
        out["engagement"] = round(eng, 6)
    else:
        if exit_depth is None:
            raise ValueError("the %s hole is blind, so a screw has nothing to hold in; fasten works on through "
                             "holes (with a nut or into a part below) and on tapped holes" % kind)
        clamp_end = seat + float(grip) if grip is not None else exit_depth
        if clamp_end <= seat:
            raise ValueError("grip must be positive")
        bearing = seat - (wh if head_washer else 0.0)
        if head_washer:
            out["head_washer"] = bearing
        out["grip"] = round(clamp_end - seat, 6)
        if nut:
            n = nut_spec(size)
            if wash is not None:
                out["nut_washer"] = clamp_end
            out["nut"] = clamp_end + wh
            needed = out["nut"] + n["height"] + NUT_PROTRUSION * p - bearing
        else:
            eng = float(engagement) if engagement is not None else DEFAULT_ENGAGEMENT * d
            if eng < 0:
                raise ValueError("engagement cannot be negative")
            needed = clamp_end + eng - bearing
            out["engagement"] = round(eng, 6)
            notes.append("the screw reaches %s mm past the part (thread engagement in the part below); give "
                         "engagement, nut=true or length to change that" % _fmt(eng))
    if length is not None:
        L = check_screw_length(part_type, size, float(length))
        if L < needed - 1e-6:
            notes.append("a %s mm screw is shorter than the %s mm this joint needs" % (_fmt(L), _fmt(needed)))
        if at_most is not None and L > at_most + 1e-6:
            raise ValueError("a %s mm screw is too long for the blind tapped hole (at most %s mm)" % (_fmt(L),
                             _fmt(at_most)))
    else:
        L = pick_length(part_type, size, needed, at_most)
    out.update({"bearing": round(bearing, 6), "length": L, "needed": round(needed, 4), "tip": round(bearing + L, 6),
                "countersunk": countersunk})
    out["notes"] = notes
    return out
