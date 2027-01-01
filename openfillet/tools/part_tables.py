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
* Inch fasteners (#4 to 1/2 in): ASME B18.3 hexagon socket head cap screws (head diameter A max,
  head height H max, socket J, socket depth T min, thread length LT) and flat countersunk head
  socket cap screws (82 deg; theoretical head diameter D max, socket J); ASME B18.2.2 hex nuts
  (1/4 in and up; width across flats F, thickness H) and ASME B18.6.3 machine screw hex nuts (#4 to
  #10); ASME B18.22.1 type A plain washers, narrow series ("SAE") and wide series ("USS"). Inch
  lengths are the commonly stocked ones (1/4 to 4 in); dimensions are converted to mm.
* Heat-set threaded inserts for 3D printed parts (M2 to M8): brass inserts as sold by ruthex
  (RX series) and CNC Kitchen, which share the sizes: insert length L, knurl diameter, hole
  diameter, minimum wall. Hole depth at least L + 1 mm. These are vendor values, not a standard.
* Magnets: neodymium disc magnets d x h (any size), pocket clearance by default 0.1 mm on the
  diameter per side and 0.2 mm on the depth (print tolerances, adjustable).
* ISO 10511 prevailing torque type hexagon thin nuts with non-metallic insert ("nylon lock nuts", the
  same nut as DIN 985): s and overall height h max; ISO 4035 hexagon thin nuts (jam nuts): s and m max;
  DIN 6923 hexagon nuts with flange: s, m, flange diameter dc max and flange thickness c min.
* DIN 127 B spring lock washers: d1 min, d2 max, section thickness s (free height about 2 s).
* ISO 4026 (flat point) and ISO 4029 (cup point) hexagon socket set screws: socket s, point
  diameter dp, socket depth (rounded from t min) and length ranges.
* DIN 976-1 threaded rod (studs): thread to both ends, any length.
* Fine metric threads (ISO 261 pitches, :mod:`standards`): screws and nuts keep the coarse thread's
  head and nut dimensions; ISO 8676 / ISO 8765 hexagon head screws and bolts, ISO 8673 nuts, ISO 10512
  and ISO 8675 for the lock and thin nuts.
* ASME B18.2.1 hex cap screws (1/4 to 1/2 in): width across flats F and head height H (basic);
  thread length 2D + 1/4 in up to 6 in. ASME B18.3 button head socket cap screws (#4 to 1/2 in):
  head diameter A max, height H max, socket J, socket depth T min.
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

# size: (s, h) - ISO 10511 nylon-insert lock nuts (thin type, as DIN 985)
LOCK_NUT: Dict[str, Tuple[float, float]] = {
    "M3": (5.5, 4.0), "M4": (7.0, 5.0), "M5": (8.0, 5.0), "M6": (10.0, 6.0), "M8": (13.0, 8.0), "M10": (16.0, 10.0),
    "M12": (18.0, 12.0), "M14": (21.0, 14.0), "M16": (24.0, 16.0), "M20": (30.0, 20.0), "M24": (36.0, 24.0),
}

# size: (s, m) - ISO 4035 thin nuts
THIN_NUT: Dict[str, Tuple[float, float]] = {
    "M3": (5.5, 1.8), "M4": (7.0, 2.2), "M5": (8.0, 2.7), "M6": (10.0, 3.2), "M8": (13.0, 4.0), "M10": (16.0, 5.0),
    "M12": (18.0, 6.0), "M14": (21.0, 7.0), "M16": (24.0, 8.0), "M20": (30.0, 10.0), "M24": (36.0, 12.0),
}

# size: (s, m, dc, c) - DIN 6923 flange nuts
FLANGE_NUT: Dict[str, Tuple[float, float, float, float]] = {
    "M5": (8.0, 5.0, 11.8, 1.0), "M6": (10.0, 6.0, 14.2, 1.1), "M8": (13.0, 8.0, 17.9, 1.2),
    "M10": (15.0, 10.0, 21.8, 1.5), "M12": (18.0, 12.0, 26.0, 1.8), "M14": (21.0, 14.0, 29.9, 2.1),
    "M16": (24.0, 16.0, 34.5, 2.4), "M20": (30.0, 20.0, 42.8, 3.0),
}

# size: (d1, d2, s) - DIN 127 B spring lock washers
SPRING_WASHER: Dict[str, Tuple[float, float, float]] = {
    "M3": (3.1, 6.2, 0.8), "M4": (4.1, 7.6, 0.9), "M5": (5.1, 9.2, 1.2), "M6": (6.1, 11.8, 1.6), "M8": (8.1, 14.8, 2.0),
    "M10": (10.2, 18.1, 2.2), "M12": (12.2, 21.1, 2.5), "M14": (14.2, 24.1, 3.0), "M16": (16.2, 27.4, 3.5),
    "M20": (20.2, 33.6, 4.0), "M24": (24.5, 40.0, 5.0),
}

# size: (s, t, dp flat point, dp cup point, lmin, lmax) - ISO 4026 / ISO 4029 set screws
SET_SCREW: Dict[str, Tuple[float, float, float, float, float, float]] = {
    "M3": (1.5, 1.2, 2.0, 1.4, 3, 16), "M4": (2.0, 1.5, 2.5, 2.0, 4, 20), "M5": (2.5, 2.0, 3.5, 2.5, 5, 25),
    "M6": (3.0, 2.0, 4.0, 3.0, 6, 30), "M8": (4.0, 3.0, 5.5, 5.0, 8, 40), "M10": (5.0, 4.0, 7.0, 6.0, 10, 50),
    "M12": (6.0, 4.8, 8.5, 8.0, 12, 60), "M16": (8.0, 6.4, 12.0, 10.0, 16, 60), "M20": (10.0, 8.0, 15.0, 14.0, 20, 60),
}
THREADED_ROD_LENGTH = (3.0, 3000.0)  # mm; sold in 1 m and 2 m lengths, cut to size

# --------------------------------------------------------------------------------------------
# inch fasteners (inches; converted to mm where used)
# --------------------------------------------------------------------------------------------

MM_PER_INCH = 25.4

# size: (J socket, T socket depth min, LT thread length) - ASME B18.3 socket head cap screws
# (A head diameter and H head height: standards.INCH_SOCKET_HEAD)
INCH_SHCS: Dict[str, Tuple[float, float, float]] = {
    "#4": (3 / 32.0, 0.051, 0.75), "#5": (3 / 32.0, 0.057, 0.75), "#6": (7 / 64.0, 0.064, 0.75),
    "#8": (9 / 64.0, 0.077, 0.875), "#10": (5 / 32.0, 0.090, 0.875), "1/4": (3 / 16.0, 0.120, 1.0),
    "5/16": (1 / 4.0, 0.151, 1.125), "3/8": (5 / 16.0, 0.182, 1.25), "7/16": (3 / 8.0, 0.213, 1.375),
    "1/2": (3 / 8.0, 0.245, 1.5),
}

# size: (J socket, T socket depth) - ASME B18.3 flat countersunk head socket cap screws, 82 deg
# (D head diameter: standards.INCH_FLAT_HEAD)
INCH_FLAT: Dict[str, Tuple[float, float]] = {
    "#4": (1 / 16.0, 0.044), "#5": (5 / 64.0, 0.050), "#6": (5 / 64.0, 0.055), "#8": (3 / 32.0, 0.066),
    "#10": (1 / 8.0, 0.076), "1/4": (5 / 32.0, 0.098), "5/16": (3 / 16.0, 0.124), "3/8": (7 / 32.0, 0.149),
    "7/16": (1 / 4.0, 0.148), "1/2": (5 / 16.0, 0.172),
}

# size: (F across flats, H head height) - ASME B18.2.1 hex cap screws
INCH_HEX_CAP: Dict[str, Tuple[float, float]] = {
    "1/4": (7 / 16.0, 5 / 32.0), "5/16": (0.5, 13 / 64.0), "3/8": (9 / 16.0, 15 / 64.0), "7/16": (5 / 8.0, 9 / 32.0),
    "1/2": (0.75, 5 / 16.0),
}

# size: (A head diameter, H head height, J socket, T socket depth) - ASME B18.3 button head socket cap screws
INCH_BUTTON: Dict[str, Tuple[float, float, float, float]] = {
    "#4": (0.213, 0.074, 1 / 16.0, 0.039), "#6": (0.270, 0.092, 5 / 64.0, 0.044), "#8": (0.322, 0.105, 3 / 32.0, 0.050),
    "#10": (0.373, 0.120, 1 / 8.0, 0.064), "1/4": (0.492, 0.152, 5 / 32.0, 0.077), "5/16": (0.615, 0.191, 3 / 16.0, 0.090),
    "3/8": (0.740, 0.229, 7 / 32.0, 0.112), "1/2": (0.987, 0.305, 5 / 16.0, 0.154),
}
INCH_BUTTON_MAX_LENGTH = {"#4": 1.0, "#6": 1.0, "#8": 1.0, "#10": 1.5}  # in; 1/4 and up: 2 in

# commonly stocked lengths (in) and each size's range
INCH_LENGTHS: List[float] = [0.25, 0.3125, 0.375, 0.5, 0.625, 0.75, 0.875, 1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5,
                             2.75, 3.0, 3.5, 4.0]
INCH_LENGTH_RANGE: Dict[str, Tuple[float, float]] = {
    "#4": (0.25, 1.5), "#5": (0.25, 1.5), "#6": (0.25, 2.0), "#8": (0.25, 2.0), "#10": (0.25, 3.0),
    "1/4": (0.375, 4.0), "5/16": (0.5, 4.0), "3/8": (0.5, 4.0), "7/16": (0.75, 4.0), "1/2": (0.75, 4.0),
}

# size: (F across flats, H thickness, standard) - ASME B18.6.3 machine screw nuts, ASME B18.2.2 hex nuts
INCH_HEX_NUT: Dict[str, Tuple[float, float, str]] = {
    "#4": (0.25, 3 / 32.0, "ASME B18.6.3"), "#5": (5 / 16.0, 7 / 64.0, "ASME B18.6.3"),
    "#6": (5 / 16.0, 7 / 64.0, "ASME B18.6.3"), "#8": (11 / 32.0, 1 / 8.0, "ASME B18.6.3"),
    "#10": (3 / 8.0, 1 / 8.0, "ASME B18.6.3"), "1/4": (7 / 16.0, 7 / 32.0, "ASME B18.2.2"),
    "5/16": (0.5, 17 / 64.0, "ASME B18.2.2"), "3/8": (9 / 16.0, 21 / 64.0, "ASME B18.2.2"),
    "7/16": (11 / 16.0, 3 / 8.0, "ASME B18.2.2"), "1/2": (0.75, 7 / 16.0, "ASME B18.2.2"),
}

# size: (inside diameter, outside diameter, thickness) - ASME B18.22.1 type A, narrow ("SAE") and wide ("USS")
SAE_WASHER: Dict[str, Tuple[float, float, float]] = {
    "#4": (0.125, 0.312, 0.032), "#6": (0.156, 0.375, 0.049), "#8": (0.188, 0.438, 0.049),
    "#10": (0.219, 0.500, 0.049), "1/4": (0.281, 0.625, 0.065), "5/16": (0.344, 0.688, 0.065),
    "3/8": (0.406, 0.812, 0.065), "7/16": (0.469, 0.922, 0.065), "1/2": (0.531, 1.062, 0.095),
}
USS_WASHER: Dict[str, Tuple[float, float, float]] = {
    "1/4": (0.312, 0.734, 0.065), "5/16": (0.375, 0.875, 0.083), "3/8": (0.438, 1.000, 0.083),
    "7/16": (0.500, 1.250, 0.083), "1/2": (0.562, 1.375, 0.109),
}

# --------------------------------------------------------------------------------------------
# 3D printing hardware: heat-set inserts, nut traps, magnets
# --------------------------------------------------------------------------------------------

# size: [(L, knurl diameter, hole diameter, min wall)] - ruthex RX / CNC Kitchen brass inserts, standard length
# first, then short. Vendor values (ruthex data sheet; CNC Kitchen sizes), not a standard.
HEAT_SET_INSERT: Dict[str, List[Tuple[float, float, float, float]]] = {
    "M2": [(4.0, 3.6, 3.2, 1.3)],
    "M2.5": [(5.7, 4.6, 4.0, 1.5)],
    "M3": [(5.7, 4.6, 4.0, 1.6), (3.0, 4.6, 4.0, 1.6)],
    "M4": [(8.1, 6.3, 5.6, 2.1), (4.0, 6.3, 5.6, 2.1)],
    "M5": [(9.5, 7.1, 6.4, 2.6), (5.8, 7.1, 6.4, 2.6)],
    "M6": [(12.7, 8.7, 8.0, 3.0)],
    "M8": [(12.7, 10.1, 9.7, 3.6)],
}
INSERT_EXTRA_DEPTH = 1.0  # hole at least L + 1 mm deep: room for the displaced plastic
NUT_TRAP_CLEARANCE = 0.2  # mm added to the nut's width across flats and height (print tolerance)
MAGNET_CLEARANCE = 0.1  # mm per side on the diameter
MAGNET_DEPTH_CLEARANCE = 0.2  # mm on the depth (room for glue)

# --------------------------------------------------------------------------------------------
# part types
# --------------------------------------------------------------------------------------------

SCREWS = ["socket_head_cap_screw", "hex_head_screw", "hex_head_bolt", "countersunk_screw", "button_head_screw"]
NUTS = ["hex_nut", "lock_nut", "thin_nut", "flange_nut"]
SET_SCREWS = ["set_screw", "cup_point_set_screw"]
PART_TYPES = SCREWS + ["hex_nut", "washer", "chamfered_washer", "uss_washer", "dowel_pin", "ball_bearing",
                       "spur_gear", "rack", "tslot_profile", "heat_set_insert", "magnet", "lock_nut", "thin_nut",
                       "flange_nut", "spring_washer"] + SET_SCREWS + ["threaded_rod"]
# power transmission parts, built by drive_parts
DRIVE_TYPES = ["helical_gear", "internal_gear", "timing_pulley", "sprocket", "shaft_collar",
               "external_retaining_ring", "internal_retaining_ring", "spline_shaft"]
PART_TYPES += DRIVE_TYPES
INCH_TYPES = ["socket_head_cap_screw", "countersunk_screw", "hex_head_screw", "hex_head_bolt", "button_head_screw",
              "hex_nut", "washer", "uss_washer"]
# fine metric threads (M8x1): screws and nuts whose standard has a fine-pitch version, threaded rod
FINE_TYPES = ["socket_head_cap_screw", "hex_head_screw", "hex_head_bolt", "hex_nut", "lock_nut", "thin_nut",
              "flange_nut", "threaded_rod", "washer", "chamfered_washer", "spring_washer"]
FINE_MIN_DIAMETER = 8.0  # ISO 8676, 8765, 8673 and DIN 976 fine threads start at M8x1
# the fine sizes the standards list (preferred and non-preferred), M8 to M24; ISO 261 has more pitches,
# but a screw or nut in one of those is not a catalogue part. Washers take any fine size (the washer of
# its diameter).
FINE_SCREW_SIZES = ["M8x1", "M10x1", "M10x1.25", "M12x1.25", "M12x1.5", "M14x1.5", "M16x1.5", "M18x1.5", "M20x1.5",
                    "M20x2", "M22x1.5", "M24x2"]  # ISO 8676, ISO 8765, DIN 912, DIN 976-1
FINE_NUT_SIZES = FINE_SCREW_SIZES + ["M18x2", "M22x2"]  # ISO 8673, ISO 8675, ISO 10512, DIN 6923
STANDARD_FINE = {"socket_head_cap_screw": "DIN 912", "hex_head_screw": "ISO 8676", "hex_head_bolt": "ISO 8765",
                 "hex_nut": "ISO 8673", "lock_nut": "ISO 10512", "thin_nut": "ISO 8675", "flange_nut": "DIN 6923"}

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
    "uss_washer": "ASME B18.22.1",
    "heat_set_insert": "heat-set insert",
    "magnet": "disc magnet",
    "lock_nut": "ISO 10511",
    "thin_nut": "ISO 4035",
    "flange_nut": "DIN 6923",
    "spring_washer": "DIN 127 B",
    "set_screw": "ISO 4026",
    "cup_point_set_screw": "ISO 4029",
    "threaded_rod": "DIN 976-1",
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
    "uss_washer": "plain washer, wide (USS)",
    "heat_set_insert": "brass heat-set threaded insert",
    "magnet": "neodymium disc magnet",
    "lock_nut": "hexagon lock nut, nylon insert",
    "thin_nut": "hexagon thin nut (jam nut)",
    "flange_nut": "hexagon flange nut",
    "spring_washer": "spring lock washer",
    "set_screw": "hexagon socket set screw, flat point",
    "cup_point_set_screw": "hexagon socket set screw, cup point",
    "threaded_rod": "threaded rod",
}

DEFAULT_MATERIAL = {"tslot_profile": "aluminium", "heat_set_insert": "brass", "magnet": "NdFeB"}  # others: steel


def default_material(part_type: str) -> str:
    return DEFAULT_MATERIAL.get(part_type, "steel")


def _fmt(x: float) -> str:
    return ("%.3f" % x).rstrip("0").rstrip(".")


def frac(inches: float) -> str:
    """0.75 -> '3/4', 1.25 -> '1-1/4', 2 -> '2' (64ths)."""
    n = int(round(inches * 64))
    whole, rest = divmod(n, 64)
    if not rest:
        return "%d" % whole
    den = 64
    while rest % 2 == 0:
        rest //= 2
        den //= 2
    part = "%d/%d" % (rest, den)
    return "%d-%s" % (whole, part) if whole else part


def fastener_size(text: Any) -> str:
    """'m5' -> 'M5'; '1/4-20', '1/4' -> '1/4-20 UNC'; '#10-32' -> '#10-32 UNF'. Raises ValueError."""
    return standards.normalize_size(str(text or "").strip())


def is_inch(size: str) -> bool:
    return not size.startswith("M")


def thread_dp(size: str) -> Tuple[float, float]:
    """(nominal diameter, pitch) in mm of a metric or inch size."""
    return standards.nominal_diameter(size), standards.pitch(size)


def is_fine(size: str) -> bool:
    return size in standards.METRIC_FINE


def base_size(size: str) -> str:
    """The table row of a size: 'M8x1' -> 'M8' (heads and nuts do not depend on the pitch)."""
    return standards.nominal_size(size) if is_fine(size) else size


def standard_name(part_type: str, size: str) -> str:
    """The standard a part of this type and size is made to."""
    if not is_inch(size):
        if is_fine(size):
            return STANDARD_FINE.get(part_type, STANDARD[part_type])
        return STANDARD[part_type]
    if part_type == "hex_nut":
        return INCH_HEX_NUT[standards.nominal_size(size)][2]
    if part_type in ("washer", "uss_washer"):
        return "ASME B18.22.1"
    if part_type in ("hex_head_screw", "hex_head_bolt"):
        return "ASME B18.2.1"
    return "ASME B18.3"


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


def inch_sizes_for(part_type: str) -> List[str]:
    """Inch sizes (#4 ... 1/2) of a part type."""
    table = {"socket_head_cap_screw": INCH_SHCS, "countersunk_screw": INCH_FLAT, "hex_nut": INCH_HEX_NUT,
             "washer": SAE_WASHER, "uss_washer": USS_WASHER, "hex_head_screw": INCH_HEX_CAP,
             "hex_head_bolt": INCH_HEX_CAP, "button_head_screw": INCH_BUTTON}.get(part_type)
    if table is None:
        raise ValueError("%s comes in metric sizes only; inch sizes (#4 to 1/2) are made for %s" % (
            DESCRIPTION.get(part_type, part_type), ", ".join(INCH_TYPES)))
    return list(table)


def sizes_for(part_type: str) -> List[str]:
    """Metric sizes the standard covers for ``part_type`` (screws, nuts, washers), in order."""
    if part_type == "uss_washer":
        raise ValueError("USS washers are inch only (#4 to 1/2: %s); for metric sizes use washer" %
                         ", ".join(USS_WASHER))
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
    table = {"lock_nut": LOCK_NUT, "thin_nut": THIN_NUT, "flange_nut": FLANGE_NUT, "spring_washer": SPRING_WASHER,
             "set_screw": SET_SCREW, "cup_point_set_screw": SET_SCREW}.get(part_type)
    if table is not None:
        return list(table)
    if part_type == "threaded_rod":
        return [s for s in standards.METRIC_COARSE if standards.METRIC_COARSE[s][0] >= 3.0]
    raise ValueError("%s has no metric screw sizes" % part_type)


def check_size(part_type: str, size: Any) -> str:
    """The size in canonical form ('M5', '1/4-20 UNC'); raises ValueError when the part does not come in it."""
    s = fastener_size(size)
    if is_inch(s):
        nominal = standards.nominal_size(s)
        have = inch_sizes_for(part_type)
        if nominal not in have:
            raise ValueError("there is no %s %s; inch sizes: %s" % (nominal, DESCRIPTION[part_type], ", ".join(have)))
        return s
    have = sizes_for(part_type)
    if is_fine(s):
        if part_type not in FINE_TYPES:
            raise ValueError("%s comes in coarse threads only; %s is a fine thread (use %s)" % (
                DESCRIPTION[part_type], s, base_size(s)))
        if base_size(s) not in have:
            raise ValueError("%s has no %s %s; sizes: %s" % (standard_name(part_type, s), base_size(s),
                                                              DESCRIPTION[part_type], ", ".join(have)))
        if "washer" not in part_type and standards.nominal_diameter(s) < FINE_MIN_DIAMETER - 1e-9:
            raise ValueError("fine-thread %ss start at M%s (%s); use the coarse %s" % (
                DESCRIPTION[part_type], _fmt(FINE_MIN_DIAMETER), standard_name(part_type, s), base_size(s)))
        if "washer" not in part_type:
            listed = FINE_NUT_SIZES if part_type in NUTS else FINE_SCREW_SIZES
            if s not in listed:
                same = [x for x in listed if base_size(x) == base_size(s)]
                raise ValueError("%s has no %s %s (ISO 261 has the pitch, the standard does not); %s" % (
                    standard_name(part_type, s), s, DESCRIPTION[part_type],
                    "fine sizes of %s: %s" % (base_size(s), ", ".join(same)) if same else
                    "%s comes in coarse thread only" % base_size(s)))
        return s
    if s not in have:
        raise ValueError("%s has no %s %s; sizes: %s" % (STANDARD[part_type], s, DESCRIPTION[part_type], ", ".join(have)))
    return s


def length_range(part_type: str, size: str) -> Tuple[float, float]:
    """Shortest and longest length (mm)."""
    if is_inch(size):
        n = standards.nominal_size(size)
        lo, hi = INCH_LENGTH_RANGE[n]
        if part_type == "button_head_screw":
            hi = min(hi, INCH_BUTTON_MAX_LENGTH.get(n, 2.0))
        return lo * MM_PER_INCH, hi * MM_PER_INCH
    if part_type in SET_SCREWS:
        return SET_SCREW[size][4], SET_SCREW[size][5]
    row = screw_table(part_type)[base_size(size)]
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
    if is_inch(size):
        return [round(x * MM_PER_INCH, 4) for x in INCH_LENGTHS if lo - 1e-6 <= x * MM_PER_INCH <= hi + 1e-6]
    return [x for x in PREFERRED_LENGTHS if lo - 1e-9 <= x <= hi + 1e-9]


def length_text(size: str, mm: float) -> str:
    """'20 mm', or for inch screws '3/4 in (19.05 mm)'."""
    if is_inch(size):
        return "%s in (%s mm)" % (frac(mm / MM_PER_INCH), _fmt(mm))
    return "%s mm" % _fmt(mm)


def _lengths_list(size: str, lengths: List[float]) -> str:
    if is_inch(size):
        return ", ".join(frac(x / MM_PER_INCH) for x in lengths) + " in"
    return ", ".join(_fmt(x) for x in lengths) + " mm"


def check_screw_length(part_type: str, size: str, length: float) -> float:
    """The length in mm. Inch screws take mm (19.05) or inches (0.75): no inch screw is shorter than
    1/4 in (6.35 mm), so a value of at most 4 that is a stocked inch length means inches."""
    lengths = screw_lengths(part_type, size)
    for x in lengths:
        if abs(x - length) < (0.01 if is_inch(size) else 1e-6):
            return x
        if is_inch(size) and length <= 4.0 + 1e-9 and abs(x - length * MM_PER_INCH) < 0.01:
            return x
    raise ValueError("%s %s comes in lengths %s, not %s%s" % (standard_name(part_type, size), size,
                     _lengths_list(size, lengths), _fmt(length), "" if is_inch(size) else " mm"))


def pick_length(part_type: str, size: str, needed: float, at_most: Optional[float] = None) -> float:
    """The shortest preferred length of at least ``needed`` (and at most ``at_most``). Raises ValueError."""
    lengths = screw_lengths(part_type, size)
    for x in lengths:
        if x >= needed - 1e-6:
            if at_most is not None and x > at_most + 1e-6:
                break
            return x
    limit = "" if at_most is None else " and at most %s mm" % _fmt(at_most)
    raise ValueError("no %s %s length is at least %s mm%s; it comes in %s" % (
        standard_name(part_type, size), size, _fmt(needed), limit, _lengths_list(size, lengths)))


def thread_length(part_type: str, size: str, length: float) -> float:
    """Length of the thread from the tip (b), as the standard gives it; the rest is plain shank."""
    if is_inch(size):
        if part_type == "countersunk_screw":
            return length - screw_head(part_type, size)["height"]
        if part_type in ("button_head_screw", "hex_head_screw"):
            return length  # threaded to the head
        if part_type == "hex_head_bolt":  # ASME B18.2.1: 2D + 1/4 in up to 6 in
            return min(length, 2 * standards.nominal_diameter(size) + 0.25 * MM_PER_INCH)
        return min(length, INCH_SHCS[standards.nominal_size(size)][2] * MM_PER_INCH)
    d = standards.nominal_diameter(size)
    size = base_size(size)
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
    if is_inch(size):
        return _inch_head(part_type, size)
    size = base_size(size)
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


def _inch_head(part_type: str, size: str) -> Dict[str, Any]:
    n = standards.nominal_size(size)
    d = standards.nominal_diameter(size)
    if part_type == "countersunk_screw":
        dk = standards.INCH_FLAT_HEAD[n] * MM_PER_INCH
        J, T = INCH_FLAT[n]
        angle = standards.INCH_COUNTERSINK_ANGLE
        k = (dk - d) / 2.0 / math.tan(math.radians(angle / 2.0))
        return {"kind": "countersunk", "diameter": dk, "height": k, "socket": J * MM_PER_INCH,
                "socket_depth": T * MM_PER_INCH, "angle": angle, "bearing_diameter": dk, "shank": d}
    if part_type in ("hex_head_screw", "hex_head_bolt"):
        F, H = INCH_HEX_CAP[n]
        s = F * MM_PER_INCH
        return {"kind": "hex", "across_flats": s, "diameter": s / math.cos(math.radians(30)), "height": H * MM_PER_INCH,
                "bearing_diameter": s}
    if part_type == "button_head_screw":
        A, H, J, T = INCH_BUTTON[n]
        return {"kind": "button", "diameter": A * MM_PER_INCH, "height": H * MM_PER_INCH, "socket": J * MM_PER_INCH,
                "socket_depth": T * MM_PER_INCH, "bearing_diameter": A * MM_PER_INCH}
    A, H = standards.INCH_SOCKET_HEAD[n]
    J, T, _lt = INCH_SHCS[n]
    return {"kind": "cylinder", "diameter": A * MM_PER_INCH, "height": H * MM_PER_INCH, "socket": J * MM_PER_INCH,
            "socket_depth": T * MM_PER_INCH, "bearing_diameter": A * MM_PER_INCH}


def screw_spec(part_type: str, size: Any, length: Any) -> Dict[str, Any]:
    """Everything to build and describe a screw. Raises ValueError for sizes and lengths the standard lacks."""
    s = check_size(part_type, size)
    if length is None:
        raise ValueError("give the screw's length (%s %s: %s)" % (standard_name(part_type, s), s, _lengths_list(
            s, screw_lengths(part_type, s))))
    L = check_screw_length(part_type, s, float(length))
    if is_inch(s):
        d, p = thread_dp(s)
        # a hex cap screw is threaded 2D + 1/4 in (hex_head_bolt); hex_head_screw is threaded to the head, which has
        # to be ordered as such
        kind = {"countersunk_screw": "flat head", "button_head_screw": "button head",
                "hex_head_screw": "hex cap screw", "hex_head_bolt": "hex cap screw"}.get(part_type, "SHCS")
        full = ", fully threaded" if part_type == "hex_head_screw" else ""
        std = standard_name(part_type, s)
        return {"type": part_type, "standard": std, "size": s, "length": L, "length_in": frac(L / MM_PER_INCH),
                "diameter": d, "pitch": p, "thread": "%s-2A" % s, "thread_length": thread_length(part_type, s, L),
                "head": screw_head(part_type, s), "description": DESCRIPTION[part_type],
                "designation": "%s %s %s x %s%s" % (std, kind, s, frac(L / MM_PER_INCH), full)}
    d, p = thread_dp(s)
    std = standard_name(part_type, s)
    return {"type": part_type, "standard": std, "size": s, "length": L, "diameter": d, "pitch": p,
            "thread": "%s-6g" % s, "thread_length": thread_length(part_type, s, L),
            "head": screw_head(part_type, s), "designation": "%s %sx%s" % (std, s, _fmt(L)),
            "description": DESCRIPTION[part_type]}


def nut_spec(size: Any) -> Dict[str, Any]:
    s = check_size("hex_nut", size)
    if is_inch(s):
        F, H, std = INCH_HEX_NUT[standards.nominal_size(s)]
        d, p = thread_dp(s)
        af = F * MM_PER_INCH
        return {"type": "hex_nut", "standard": std, "size": s, "diameter": d, "pitch": p, "thread": "%s-2B" % s,
                "across_flats": af, "across_corners": af / math.cos(math.radians(30)), "height": H * MM_PER_INCH,
                "designation": "%s hex nut %s" % (std, s), "description": DESCRIPTION["hex_nut"]}
    af, m = HEX_NUT[base_size(s)]
    d, p = thread_dp(s)
    std = standard_name("hex_nut", s)
    return {"type": "hex_nut", "standard": std, "size": s, "diameter": d, "pitch": p, "thread": "%s-6H" % s,
            "across_flats": af, "across_corners": af / math.cos(math.radians(30)), "height": m,
            "designation": "%s %s" % (std, s), "description": DESCRIPTION["hex_nut"]}


def any_nut_spec(part_type: str, size: Any) -> Dict[str, Any]:
    """A nut of any of the NUTS types: hex (ISO 4032), lock (ISO 10511), thin (ISO 4035), flange (DIN 6923)."""
    if part_type == "hex_nut":
        return nut_spec(size)
    if part_type not in NUTS:
        raise ValueError("unknown nut type %r; use one of %s" % (part_type, ", ".join(NUTS)))
    s = check_size(part_type, size)
    b = base_size(s)
    d, p = thread_dp(s)
    std = standard_name(part_type, s)
    out: Dict[str, Any] = {"type": part_type, "standard": std, "size": s, "diameter": d, "pitch": p,
                           "thread": "%s-6H" % s, "designation": "%s %s" % (std, s),
                           "description": DESCRIPTION[part_type]}
    if part_type == "lock_nut":
        af, h = LOCK_NUT[b]
        out.update({"across_flats": af, "height": h, "note": "the nylon insert needs at least 2 pitches of thread past "
                    "the nut; lock nuts are meant to be used once"})
    elif part_type == "thin_nut":
        af, h = THIN_NUT[b]
        out.update({"across_flats": af, "height": h, "note": "a thin (jam) nut carries less load than a full nut; "
                    "use it to lock a full nut or where space is short"})
    else:
        af, h, dc, c = FLANGE_NUT[b]
        out.update({"across_flats": af, "height": h, "flange_diameter": dc, "flange_thickness": c})
    out["across_corners"] = out["across_flats"] / math.cos(math.radians(30))
    return out


def spring_washer_spec(size: Any) -> Dict[str, Any]:
    s = check_size("spring_washer", size)
    d1, d2, t = SPRING_WASHER[base_size(s)]
    return {"type": "spring_washer", "standard": "DIN 127 B", "size": s, "inner_diameter": d1, "outer_diameter": d2,
            "thickness": t, "free_height": 2 * t, "designation": "DIN 127 B %s" % base_size(s),
            "description": DESCRIPTION["spring_washer"],
            "note": "modelled flat at its section thickness; free, it stands about twice as high (%s mm)" % _fmt(2 * t)}


def set_screw_spec(part_type: str, size: Any, length: Any) -> Dict[str, Any]:
    """ISO 4026 (flat point) or ISO 4029 (cup point) hexagon socket set screw."""
    s = check_size(part_type, size)
    if length is None:
        raise ValueError("give the set screw's length (%s %s: %s)" % (STANDARD[part_type], s, _lengths_list(
            s, screw_lengths(part_type, s))))
    L = check_screw_length(part_type, s, float(length))
    sock, t, dp_flat, dp_cup = SET_SCREW[s][:4]
    d, p = thread_dp(s)
    std = STANDARD[part_type]
    return {"type": part_type, "standard": std, "size": s, "length": L, "diameter": d, "pitch": p,
            "thread": "%s-45H" % s, "thread_length": L, "socket": sock, "socket_depth": min(t, 0.6 * L),
            "point": "cup" if part_type == "cup_point_set_screw" else "flat",
            "point_diameter": dp_cup if part_type == "cup_point_set_screw" else dp_flat,
            "designation": "%s %sx%s-45H" % (std, s, _fmt(L)), "description": DESCRIPTION[part_type]}


def threaded_rod_spec(size: Any, length: Any) -> Dict[str, Any]:
    """DIN 976-1 threaded rod, metric coarse or fine, any length."""
    s = check_size("threaded_rod", size)
    if length is None:
        raise ValueError("give the threaded rod's length in mm (%s to %s)" % tuple(_fmt(x) for x in THREADED_ROD_LENGTH))
    L = float(length)
    if not THREADED_ROD_LENGTH[0] <= L <= THREADED_ROD_LENGTH[1]:
        raise ValueError("a threaded rod's length must be between %s and %s mm" % tuple(
            _fmt(x) for x in THREADED_ROD_LENGTH))
    d, p = thread_dp(s)
    std = STANDARD["threaded_rod"]
    return {"type": "threaded_rod", "standard": std, "size": s, "length": L, "diameter": d, "pitch": p,
            "thread": "%s-6g" % s, "thread_length": L, "designation": "%s %sx%s" % (std, s, _fmt(L)),
            "description": DESCRIPTION["threaded_rod"]}


def washer_spec(size: Any, chamfered: bool = False, wide: bool = False) -> Dict[str, Any]:
    """ISO 7089 / 7090 (metric); inch sizes: ASME B18.22.1 type A, SAE (narrow) or, with ``wide``, USS."""
    kind = "chamfered_washer" if chamfered else "uss_washer" if wide else "washer"
    s = check_size(kind, size)
    if is_inch(s):
        if chamfered:
            raise ValueError("chamfered washers (ISO 7090) are metric; use washer or uss_washer")
        n = standards.nominal_size(s)
        d1, d2, h = (USS_WASHER if wide else SAE_WASHER)[n]
        series = "USS" if wide else "SAE"
        return {"type": kind, "standard": "ASME B18.22.1", "size": s, "inner_diameter": d1 * MM_PER_INCH,
                "outer_diameter": d2 * MM_PER_INCH, "thickness": h * MM_PER_INCH, "series": series,
                "designation": "ASME B18.22.1 %s %s" % (series, n),
                "description": DESCRIPTION[kind]}
    s = base_size(s)  # a washer for M8x1 is the M8 washer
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
    if htype in ("counterbore", "spotface"):
        dc = float(head["diameter"])
        if sh["diameter"] > dc - 1e-6:
            raise ValueError("the %s head (dia %s mm) does not fit the dia %s mm %s; use a socket head cap "
                             "screw" % (screw["standard"], _fmt(sh["diameter"]), _fmt(dc), htype))
        return float(head["depth"])
    return 0.0


def fastener_stack(hole: Dict[str, Any], part_type: str, size: str, exit_depth: Optional[float],
                   grip: Optional[float] = None, engagement: Optional[float] = None, washer: bool = False,
                   nut: bool = False, length: Optional[float] = None, nut_type: str = "hex_nut") -> Dict[str, Any]:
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
    d, p = thread_dp(size)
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
    if kind == "tapped" and hole.get("size") not in (None, "custom") and fastener_size(hole["size"]) != size:
        raise ValueError("the hole is tapped %s; it takes %s screws, not %s" % (hole.get("size"), hole.get("size"), size))
    wash = washer_spec(size) if washer else None
    wh = wash["thickness"] if wash else 0.0
    head_washer = wash is not None and not countersunk and (htype in ("none", "spotface") or kind == "tapped")
    if wash is not None and not head_washer:
        notes.append("no washer under the head: %s" % (
            "a countersunk head sits in its countersink" if countersunk else "a plain washer does not fit the "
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
            n = any_nut_spec(nut_type, size)
            out["nut_type"] = nut_type
            if wash is not None and nut_type == "flange_nut":
                notes.append("no washer under the flange nut: its flange is the washer face")
                wash_nut = False
            else:
                wash_nut = wash is not None
            if wash_nut:
                out["nut_washer"] = clamp_end
            out["nut"] = clamp_end + (wh if wash_nut else 0.0)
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
            notes.append("a %s screw is shorter than the %s mm this joint needs" % (length_text(size, L), _fmt(needed)))
        if at_most is not None and L > at_most + 1e-6:
            raise ValueError("a %s screw is too long for the blind tapped hole (at most %s mm)" % (length_text(size, L),
                             _fmt(at_most)))
    else:
        L = pick_length(part_type, size, needed, at_most)
    out.update({"bearing": round(bearing, 6), "length": L, "needed": round(needed, 4), "tip": round(bearing + L, 6),
                "countersunk": countersunk})
    out["notes"] = notes
    return out


# --------------------------------------------------------------------------------------------
# 3D printing hardware: heat-set inserts, nut traps, magnet pockets
# --------------------------------------------------------------------------------------------

POCKET_KINDS = ["heat_set_insert", "nut_trap", "magnet"]


def insert_spec(size: Any, length: Any = None) -> Dict[str, Any]:
    """A brass heat-set insert (ruthex RX / CNC Kitchen sizes). ``length`` picks a short insert."""
    s = fastener_size(size)
    if is_inch(s) or s not in HEAT_SET_INSERT:
        raise ValueError("heat-set inserts come in %s, not %s" % (", ".join(HEAT_SET_INSERT), s))
    rows = HEAT_SET_INSERT[s]
    row = rows[0]
    if length is not None:
        match = [x for x in rows if abs(x[0] - float(length)) < 0.05]
        if not match:
            raise ValueError("%s heat-set inserts are %s mm long, not %s mm" % (s, " or ".join(_fmt(x[0]) for x in rows),
                                                                                   _fmt(float(length))))
        row = match[0]
    L, od, hole, wall = row
    d = standards.nominal_diameter(s)
    return {"type": "heat_set_insert", "standard": "heat-set insert", "size": s, "length": L, "outer_diameter": od,
            "hole_diameter": hole, "min_wall": wall, "diameter": d, "thread": s,
            "designation": "Heat-set insert %sx%s" % (s, _fmt(L)), "description": DESCRIPTION["heat_set_insert"]}


def magnet_spec(size: Any) -> Dict[str, Any]:
    """A disc magnet from 'd x h' in mm, e.g. '6x3'."""
    text = str(size or "").strip().lower().replace(" ", "").replace("mm", "").lstrip("dø")
    parts = text.split("x")
    try:
        d, h = float(parts[0]), float(parts[1])
        if len(parts) != 2:
            raise ValueError
    except (ValueError, IndexError):
        raise ValueError("give a magnet as diameter x height in mm, e.g. '6x3' (got %r)" % size)
    if d <= 0 or h <= 0 or d > 100 or h > 100:
        raise ValueError("a magnet's diameter and height must be between 0 and 100 mm")
    name = "%sx%s" % (_fmt(d), _fmt(h))
    return {"type": "magnet", "standard": "disc magnet", "size": name, "diameter": d, "height": h,
            "designation": "Disc magnet %s" % name, "description": DESCRIPTION["magnet"]}


def pocket_spec(kind: str, size: Any, insert_length: Any = None, depth: Optional[float] = None,
                chamfer: Optional[float] = None, clearance: Optional[float] = None, nut_depth: Optional[float] = None,
                hole_depth: Optional[float] = None, screw_from: Optional[str] = None,
                slot: bool = False) -> Dict[str, Any]:
    """What to cut for a heat-set insert, a nut trap or a magnet, as recorded for ``fasten``. Depths are
    from the face along the pocket's axis. Raises ValueError."""
    notes: List[str] = []
    if kind == "heat_set_insert":
        ins = insert_spec(size, insert_length)
        L = ins["length"]
        D = float(depth) if depth is not None else L + INSERT_EXTRA_DEPTH
        if D < L - 1e-6:
            raise ValueError("the pocket (%s mm) is shallower than the %s mm insert" % (_fmt(D), _fmt(L)))
        if D < L + INSERT_EXTRA_DEPTH - 1e-6:
            notes.append("the hole is less than L + %s mm deep: the plastic the insert melts has little room" %
                         _fmt(INSERT_EXTRA_DEPTH))
        c = float(chamfer or 0.0)
        if c < 0 or c > ins["hole_diameter"] / 2.0:
            raise ValueError("chamfer must be between 0 and %s mm" % _fmt(ins["hole_diameter"] / 2.0))
        return {"kind": kind, "size": ins["size"], "insert": ins["designation"], "insert_length": L,
                "insert_diameter": ins["outer_diameter"], "drill_diameter": ins["hole_diameter"], "depth": round(D, 6),
                "chamfer": c, "min_wall": ins["min_wall"], "outer_radius": ins["hole_diameter"] / 2.0 + c,
                "notes": notes}
    if kind == "magnet":
        m = magnet_spec(size)
        c = MAGNET_CLEARANCE if clearance is None else float(clearance)
        D = float(depth) if depth is not None else m["height"] + MAGNET_DEPTH_CLEARANCE
        if D < m["height"] - 1e-6:
            raise ValueError("the pocket (%s mm) is shallower than the %s mm magnet" % (_fmt(D), _fmt(m["height"])))
        dia = m["diameter"] + 2 * c
        return {"kind": kind, "size": m["size"], "magnet": m["designation"], "magnet_diameter": m["diameter"],
                "magnet_height": m["height"], "drill_diameter": round(dia, 6), "clearance": c, "depth": round(D, 6),
                "outer_radius": dia / 2.0, "notes": notes}
    if kind != "nut_trap":
        raise ValueError("unknown pocket kind %r; use %s" % (kind, ", ".join(POCKET_KINDS)))
    n = nut_spec(size)
    s = n["size"]
    c = NUT_TRAP_CLEARANCE if clearance is None else float(clearance)
    if c < 0:
        raise ValueError("clearance cannot be negative")
    af = n["across_flats"] + c
    height = n["height"] + c
    p0 = float(nut_depth or 0.0)
    if p0 < 0:
        raise ValueError("nut_depth cannot be negative")
    if p0 > 0:
        if depth is not None:
            raise ValueError("depth is for a nut trap open at the face; a buried one (nut_depth) is the nut's height "
                             "plus clearance")
        p1 = p0 + height
        if not slot:
            notes.append("the nut is buried %s mm below the face with no slot: pause the print at that height "
                         "and drop the nut in" % _fmt(p0))
    else:
        p1 = float(depth) if depth is not None else height
        if p1 < n["height"] - 1e-6:
            raise ValueError("the pocket (%s mm) is shallower than the %s nut (%s mm)" % (_fmt(p1), s,
                             _fmt(n["height"])))
    side = screw_from or ("back" if p0 == 0 else "face")
    if side not in ("face", "back"):
        raise ValueError("screw_from is 'face' or 'back'")
    if side == "face" and p0 == 0:
        raise ValueError("a nut trap open at the face holds its nut against the pocket floor, so the screw comes from "
                         "the back (screw_from='back'); for a screw from the face, bury the nut (nut_depth)")
    if side == "back" and hole_depth is not None:
        raise ValueError("a screw from the back needs the clearance hole through the part (leave hole_depth out)")
    try:
        dc = standards.clearance(s, "normal")
    except (KeyError, ValueError):
        dc = n["diameter"] * 1.1
    if hole_depth is not None and float(hole_depth) < p1:
        raise ValueError("hole_depth must reach past the nut pocket (%s mm)" % _fmt(p1))
    return {"kind": kind, "size": s, "nut": n["designation"], "across_flats": round(af, 6),
            "nut_height": n["height"], "clearance": c, "pocket_start": round(p0, 6), "pocket_end": round(p1, 6),
            "drill_diameter": round(dc, 6), "depth": "through_all" if hole_depth is None else float(hole_depth),
            "screw_from": side, "slot": bool(slot), "outer_radius": af / math.sqrt(3.0), "notes": notes}


def pocket_stack(rec: Dict[str, Any], part_type: str, exit_depth: Optional[float], grip: Optional[float] = None,
                 engagement: Optional[float] = None, washer: bool = False,
                 length: Optional[float] = None) -> Dict[str, Any]:
    """The parts that go into a recorded pocket and where: ``pieces`` [{spec, depth, reverse, hex, allowance}],
    each at ``depth`` along the pocket's axis from the face and pointing along it (``reverse``: against
    it, for a screw from the back). ``allowance`` is the overlap with the part that is expected (an
    insert's knurl in plastic). ``exit_depth``: where a through pocket's hole leaves the part, else None.

    * magnet: the magnet sits on the pocket floor.
    * heat_set_insert: the insert flush with the face; the screw clamps ``grip`` mm of parts on the face
      and reaches through the insert (``engagement``, default the insert's length).
    * nut_trap: the nut bears on the pocket wall towards the screw's head; the screw comes from the face
      or the back as recorded, clamps ``grip`` mm of parts there and runs two pitches past the nut.
    """
    kind = rec.get("kind")
    notes: List[str] = []
    if kind == "magnet":
        m = magnet_spec(rec["size"])
        return {"pieces": [{"spec": m, "depth": float(rec["depth"]) - m["height"], "reverse": False}], "notes": notes}
    size = fastener_size(rec["size"])
    d, p = thread_dp(size)
    probe = screw_spec(part_type, size, screw_lengths(part_type, size)[-1])
    if probe["head"]["kind"] == "countersunk":
        raise ValueError("a countersunk screw needs a countersink to sit in; use socket_head_cap_screw or "
                         "button_head_screw here")
    clamp = float(grip or 0.0)
    if clamp < 0:
        raise ValueError("grip cannot be negative")
    if clamp == 0:
        notes.append("nothing is clamped (grip 0), so the head sits on the printed part; give grip, the thickness "
                     "of the parts the screw holds")
    wash = washer_spec(size) if washer else None
    wh = wash["thickness"] if wash else 0.0
    bearing = -clamp - wh  # along the screw from the face it starts at
    pieces: List[Dict[str, Any]] = []
    reverse = False
    at_most: Optional[float] = None
    if kind == "heat_set_insert":
        ins = insert_spec(size, rec.get("insert_length"))
        Lins = ins["length"]
        pieces.append({"spec": ins, "depth": 0.0, "reverse": False, "allowance": math.pi / 4.0 * (
            ins["outer_diameter"] ** 2 - ins["hole_diameter"] ** 2) * Lins})
        eng = float(engagement) if engagement is not None else Lins
        needed = eng - bearing
        fallback = min(eng, DEFAULT_ENGAGEMENT * d) - bearing
        if exit_depth is None:
            at_most = float(rec["depth"]) - bearing
        start = 0.0
    elif kind == "nut_trap":
        n = nut_spec(size)
        m = n["height"]
        p0, p1 = float(rec["pocket_start"]), float(rec["pocket_end"])
        if rec.get("screw_from", "back") == "face":
            pieces.append({"spec": n, "depth": p0, "reverse": False, "hex": True})
            needed = p0 + m + NUT_PROTRUSION * p - bearing
            if exit_depth is None:
                at_most = float(rec["depth"]) - bearing
            start = 0.0
        else:
            if exit_depth is None:
                raise ValueError("the screw comes from the back, but the hole does not go through the part")
            reverse = True
            pieces.append({"spec": n, "depth": p1, "reverse": True, "hex": True})
            needed = (exit_depth - p1) + m + NUT_PROTRUSION * p - bearing
            start = exit_depth
        fallback = needed
    else:
        raise ValueError("unknown pocket kind %r" % kind)

    if length is not None:
        L = check_screw_length(part_type, size, float(length))
        if L < needed - 1e-6:
            notes.append("a %s screw is shorter than the %s mm this joint needs" % (length_text(size, L), _fmt(needed)))
        if at_most is not None and L > at_most + 1e-6:
            raise ValueError("a %s screw is too long for the blind pocket (at most %s mm)" % (length_text(size, L),
                                                                                             _fmt(at_most)))
    else:
        try:
            L = pick_length(part_type, size, needed, at_most)
        except ValueError:
            if fallback >= needed - 1e-6:
                raise
            L = pick_length(part_type, size, fallback, at_most)
            notes.append("no stocked length reaches through the whole insert; the screw engages %s mm" % _fmt(
                L + bearing))

    def at(t: float) -> float:  # depth from the face of a point t along the screw
        return start - t if reverse else start + t

    screw = screw_spec(part_type, size, L)
    out_pieces = [{"spec": screw, "depth": at(bearing), "reverse": reverse, "screw": True}]
    if wash is not None:
        out_pieces.append({"spec": wash, "depth": at(bearing), "reverse": reverse})  # from the head, wh along
    tip = at(bearing + L)
    if reverse and tip < -1e-6:
        notes.append("the screw's tip stands %s mm out of the face" % _fmt(-tip))
    return {"pieces": out_pieces + pieces, "screw": screw, "length": L, "needed": round(needed, 4),
            "bearing": round(at(bearing), 6), "tip": round(tip, 6), "grip": clamp, "notes": notes}
