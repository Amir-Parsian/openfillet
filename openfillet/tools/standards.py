"""Standard sizes for metric and inch screws and the holes made for them, ISO 286 fits and ISO
2768 general tolerances.

Pure data plus small lookup helpers: no FreeCAD, standard library only, so the tables can be unit
tested and shared (the ``hole`` tool, drawing callouts and the page's Hole dialog).

The lookup functions return millimetres (FreeCAD's unit) for every size, angles in degrees. Metric
sizes are ISO coarse threads M1.6 to M24 (ISO 261 first and second choice) and ISO fine threads M3x0.35
to M24x2; inch sizes are Unified threads #0 to 2 in, UNC, UNF, UNEF and 8-UN (ASME B1.1), whose tables
below are kept in inches as published. Pipe threads (BSP G, Rp, Rc and R; NPT) have their own section.

Metric sources:

* Coarse pitch: ISO 261 / ISO 262.
* Tap drill: ISO 2306 for the 6H tolerance class, which for coarse threads is the workshop rule
  "nominal diameter minus pitch" rounded to a stock drill size (M5 -> 4.2, M8 -> 6.8). FreeCAD's
  PartDesign Hole uses the same values.
* Clearance holes: ISO 273, series fine / medium / coarse, called ``close`` / ``normal`` / ``loose``
  here (the names most CAD tools use).
* Counterbores: for socket head cap screws ISO 4762 (M18 and M22: DIN 912, the same head). Diameter
  from DIN 974-1; depth is the maximum head height k (= d for ISO 4762) plus an allowance so the
  head sits just below the surface (0.3 mm up to M3, 0.4 mm M4-M6, 0.6 mm M8-M12, 0.8 mm above).
* Countersinks: for countersunk socket head screws ISO 10642 (90 degrees, M3 to M20). Diameter is
  the theoretical maximum head diameter dk plus 0.2 mm, rounded up to 0.1 mm, so the head sits
  flush or just below the surface.

The second half holds the ISO 286 limits and fits (tolerance classes such as H7 / g6 on drawings) and
the ISO 2768-1 general tolerances, with their sources next to the tables.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from .units import MM_PER_INCH


def _fmt_tpi(tpi: float) -> str:
    return "%g" % tpi


# size: (nominal diameter d, coarse pitch P) - ISO 261 / ISO 262
METRIC_COARSE: Dict[str, Tuple[float, float]] = {
    "M1.6": (1.6, 0.35),
    "M2": (2.0, 0.4),
    "M2.5": (2.5, 0.45),
    "M3": (3.0, 0.5),
    "M3.5": (3.5, 0.6),
    "M4": (4.0, 0.7),
    "M5": (5.0, 0.8),
    "M6": (6.0, 1.0),
    "M8": (8.0, 1.25),
    "M10": (10.0, 1.5),
    "M12": (12.0, 1.75),
    "M14": (14.0, 2.0),
    "M16": (16.0, 2.0),
    "M18": (18.0, 2.5),
    "M20": (20.0, 2.5),
    "M22": (22.0, 2.5),
    "M24": (24.0, 3.0),
}

SIZES: List[str] = list(METRIC_COARSE)

# size: tap drill diameter - ISO 2306 (6H), about d - P rounded to a stock drill
TAP_DRILL: Dict[str, float] = {
    "M1.6": 1.25,
    "M2": 1.6,
    "M2.5": 2.05,
    "M3": 2.5,
    "M3.5": 2.9,
    "M4": 3.3,
    "M5": 4.2,
    "M6": 5.0,
    "M8": 6.8,
    "M10": 8.5,
    "M12": 10.2,
    "M14": 12.0,
    "M16": 14.0,
    "M18": 15.5,
    "M20": 17.5,
    "M22": 19.5,
    "M24": 21.0,
}

FITS: List[str] = ["close", "normal", "loose"]

# size: (close, normal, loose) clearance hole diameter - ISO 273 (fine, medium, coarse)
CLEARANCE: Dict[str, Tuple[float, float, float]] = {
    "M1.6": (1.7, 1.8, 2.0),
    "M2": (2.2, 2.4, 2.6),
    "M2.5": (2.7, 2.9, 3.1),
    "M3": (3.2, 3.4, 3.6),
    "M3.5": (3.7, 3.9, 4.2),
    "M4": (4.3, 4.5, 4.8),
    "M5": (5.3, 5.5, 5.8),
    "M6": (6.4, 6.6, 7.0),
    "M8": (8.4, 9.0, 10.0),
    "M10": (10.5, 11.0, 12.0),
    "M12": (13.0, 13.5, 14.5),
    "M14": (15.0, 15.5, 16.5),
    "M16": (17.0, 17.5, 18.5),
    "M18": (19.0, 20.0, 21.0),
    "M20": (21.0, 22.0, 24.0),
    "M22": (23.0, 24.0, 26.0),
    "M24": (25.0, 26.0, 28.0),
}

# size: (head diameter dk max, head height k max) - ISO 4762 socket head cap screws (M18, M22: DIN 912)
SOCKET_HEAD: Dict[str, Tuple[float, float]] = {
    "M1.6": (3.0, 1.6),
    "M2": (3.8, 2.0),
    "M2.5": (4.5, 2.5),
    "M3": (5.5, 3.0),
    "M4": (7.0, 4.0),
    "M5": (8.5, 5.0),
    "M6": (10.0, 6.0),
    "M8": (13.0, 8.0),
    "M10": (16.0, 10.0),
    "M12": (18.0, 12.0),
    "M14": (21.0, 14.0),
    "M16": (24.0, 16.0),
    "M18": (27.0, 18.0),
    "M20": (30.0, 20.0),
    "M22": (33.0, 22.0),
    "M24": (36.0, 24.0),
}

COUNTERBORE_STANDARD = "ISO 4762"

# size: (counterbore diameter, counterbore depth) for ISO 4762 screws - DIN 974-1, depth = k + allowance
COUNTERBORE: Dict[str, Tuple[float, float]] = {
    "M1.6": (3.5, 1.9),
    "M2": (4.4, 2.3),
    "M2.5": (5.5, 2.8),
    "M3": (6.5, 3.3),
    "M4": (8.0, 4.4),
    "M5": (10.0, 5.4),
    "M6": (11.0, 6.4),
    "M8": (15.0, 8.6),
    "M10": (18.0, 10.6),
    "M12": (20.0, 12.6),
    "M14": (24.0, 14.8),
    "M16": (26.0, 16.8),
    "M18": (30.0, 18.8),
    "M20": (33.0, 20.8),
    "M22": (36.0, 22.8),
    "M24": (40.0, 24.8),
}

# Spotfaces (a shallow counterbore that gives a screw head or washer a flat, square seat on a cast, forged or
# sawn surface): the ISO 7089 washer's outside diameter plus 1 mm, so a washer under a hex head fits; depth
# just enough to clean the surface up.
SPOTFACE_STANDARD = "washer seat (ISO 7089 + 1 mm)"
SPOTFACE: Dict[str, float] = {"M3": 8.0, "M4": 10.0, "M5": 11.0, "M6": 13.0, "M8": 17.0, "M10": 21.0, "M12": 25.0,
                              "M14": 29.0, "M16": 31.0, "M20": 38.0, "M24": 45.0}
SPOTFACE_DEPTH = 0.5  # mm


def spotface(size: str) -> Optional[float]:
    """The spotface diameter in mm for a metric screw size, or None (inch sizes, M1.6 to M2.5)."""
    s = normalize_size(size)
    if thread_family(s) not in ("metric", "metric_fine"):
        return None
    return SPOTFACE.get(_metric_base(s))


COUNTERSINK_STANDARD = "ISO 10642"
COUNTERSINK_ANGLE = 90.0

# size: theoretical maximum head diameter dk - ISO 10642 countersunk socket head screws
COUNTERSUNK_HEAD: Dict[str, float] = {
    "M3": 6.72,
    "M4": 8.96,
    "M5": 11.2,
    "M6": 13.44,
    "M8": 17.92,
    "M10": 22.4,
    "M12": 26.88,
    "M14": 30.8,
    "M16": 33.6,
    "M20": 40.32,
}

# size: countersink diameter at the surface for ISO 10642 screws (dk + 0.2, rounded up to 0.1)
COUNTERSINK: Dict[str, float] = {
    "M3": 7.0,
    "M4": 9.2,
    "M5": 11.4,
    "M6": 13.7,
    "M8": 18.2,
    "M10": 22.6,
    "M12": 27.1,
    "M14": 31.0,
    "M16": 33.8,
    "M20": 40.6,
}

INTERNAL_THREAD_CLASS = "6H"  # ISO 965-1 default tolerance class for nuts and tapped holes

DRILL_POINT_ANGLE = 118.0  # standard twist drill point angle

# --------------------------------------------------------------------------
# ISO metric fine threads.
#
# Sources:
#
# * Fine pitches: ISO 261 (the general plan), M3 to M24 with the fine pitches ISO 261 lists for the
#   first- and second-choice diameters of the coarse table (M8x1, M10x1.25, M12x1.5 ... are also the
#   ISO 262 selection for screws and nuts).
# * Tap drills: ISO 2306 for the 6H class, about d - P rounded to a stock drill (M10x1.25 -> 8.8,
#   M6x0.75 -> 5.2). Every tap drill lies within the 6H minor diameter tolerance below.
# * Minor diameter of the internal thread: ISO 965-1 / ISO 724, D1 = D - 1.082532 P (basic, the 6H
#   minimum) plus the tolerance TD1 of grade 6 (ISO 965-1, Table 3, by pitch). External threads (bolts)
#   have the minor diameter d3 = d - 1.226869 P (ISO 965-1, root of the basic profile with H/6 rounding).
# * Clearance holes and screw heads do not depend on the pitch: an M8x1 screw uses the M8 values.
# --------------------------------------------------------------------------

# size: (nominal diameter d, fine pitch P) - ISO 261
METRIC_FINE: Dict[str, Tuple[float, float]] = {
    "M3x0.35": (3.0, 0.35), "M4x0.5": (4.0, 0.5), "M5x0.5": (5.0, 0.5), "M6x0.75": (6.0, 0.75),
    "M8x0.75": (8.0, 0.75), "M8x1": (8.0, 1.0), "M10x0.75": (10.0, 0.75), "M10x1": (10.0, 1.0),
    "M10x1.25": (10.0, 1.25), "M12x1": (12.0, 1.0), "M12x1.25": (12.0, 1.25), "M12x1.5": (12.0, 1.5),
    "M14x1": (14.0, 1.0), "M14x1.25": (14.0, 1.25), "M14x1.5": (14.0, 1.5), "M16x1": (16.0, 1.0),
    "M16x1.5": (16.0, 1.5), "M18x1": (18.0, 1.0), "M18x1.5": (18.0, 1.5), "M18x2": (18.0, 2.0),
    "M20x1": (20.0, 1.0), "M20x1.5": (20.0, 1.5), "M20x2": (20.0, 2.0), "M22x1": (22.0, 1.0),
    "M22x1.5": (22.0, 1.5), "M22x2": (22.0, 2.0), "M24x1": (24.0, 1.0), "M24x1.5": (24.0, 1.5),
    "M24x2": (24.0, 2.0),
}

FINE_SIZES: List[str] = list(METRIC_FINE)

# size: tap drill diameter - ISO 2306 (6H)
FINE_TAP_DRILL: Dict[str, float] = {
    "M3x0.35": 2.65, "M4x0.5": 3.5, "M5x0.5": 4.5, "M6x0.75": 5.2, "M8x0.75": 7.2, "M8x1": 7.0,
    "M10x0.75": 9.2, "M10x1": 9.0, "M10x1.25": 8.8, "M12x1": 11.0, "M12x1.25": 10.8, "M12x1.5": 10.5,
    "M14x1": 13.0, "M14x1.25": 12.8, "M14x1.5": 12.5, "M16x1": 15.0, "M16x1.5": 14.5, "M18x1": 17.0,
    "M18x1.5": 16.5, "M18x2": 16.0, "M20x1": 19.0, "M20x1.5": 18.5, "M20x2": 18.0, "M22x1": 21.0,
    "M22x1.5": 20.5, "M22x2": 20.0, "M24x1": 23.0, "M24x1.5": 22.5, "M24x2": 22.0,
}

# pitch: tolerance TD1 of the internal minor diameter, grade 6 (6H), in mm - ISO 965-1
METRIC_TD1_6: Dict[float, float] = {
    0.35: 0.100, 0.4: 0.112, 0.45: 0.125, 0.5: 0.140, 0.6: 0.160, 0.7: 0.180, 0.75: 0.190, 0.8: 0.200,
    1.0: 0.236, 1.25: 0.265, 1.5: 0.300, 1.75: 0.335, 2.0: 0.375, 2.5: 0.450, 3.0: 0.500,
}

EXTERNAL_THREAD_CLASS = "6g"  # ISO 965-1 default tolerance class for bolts and screws
INCH_EXTERNAL_THREAD_CLASS = "2A"


# --------------------------------------------------------------------------
# Inch (Unified) screws. Values in inches, as published; the lookups below return millimetres.
#
# Sources:
#
# * Threads: ASME B1.1 (Unified Inch Screw Threads), coarse UNC, fine UNF and extra-fine UNEF series,
#   #0 to 2 in, and the 8-thread series 8-UN from 1 1/8 to 2 in (at 1 in, 1-8 UN is the same thread as
#   1-8 UNC). Internal threads get class 2B (the general-purpose class). 2-4.5 UNC is the only thread
#   with a fractional pitch.
# * Tap drills: the stock drill for about 75 % thread engagement, as tabulated in Machinery's
#   Handbook ("Tap drill sizes for Unified threads"); about major diameter minus 1/TPI.
# * Clearance holes: ASME B18.2.8-1999 (R2017), Table 1, close / normal / loose fit (the drill sizes
#   the table names). ASME B18.2.8 has no #12; sizes over 1 in have no clearance or head data here.
# * Counterbores: for hexagon socket head cap screws, ASME B18.3 (head diameter A max, head height
#   H max). Counterbore diameter from the drill and counterbore table for socket head cap screws in
#   Machinery's Handbook; depth is H max plus an allowance so the head sits just below the surface
#   (.010 in up to #10, 1/64 in 1/4 to 1/2, 1/32 in above).
# * Countersinks: for flat countersunk head socket cap screws, ASME B18.3, 82 degrees. Diameter is the
#   theoretical sharp head diameter D max plus .010 in, so the head sits flush or just below.
# --------------------------------------------------------------------------

INCH_STANDARD_THREADS = "ASME B1.1"
INCH_THREAD_CLASS = "2B"
INCH_SERIES: List[str] = ["UNC", "UNF", "UNEF", "UN"]  # "UN": the 8-UN series

# size: nominal (major) diameter in inches
INCH_NOMINAL: Dict[str, float] = {
    "#0": 0.060, "#1": 0.073, "#2": 0.086, "#3": 0.099, "#4": 0.112, "#5": 0.125, "#6": 0.138, "#8": 0.164,
    "#10": 0.190, "#12": 0.216, "1/4": 0.250, "5/16": 0.3125, "3/8": 0.375, "7/16": 0.4375, "1/2": 0.500,
    "9/16": 0.5625, "5/8": 0.625, "3/4": 0.750, "7/8": 0.875, "1": 1.000,
    "1 1/8": 1.125, "1 1/4": 1.250, "1 3/8": 1.375, "1 1/2": 1.500, "1 5/8": 1.625, "1 3/4": 1.750,
    "1 7/8": 1.875, "2": 2.000,
}

# series: {size: threads per inch} - ASME B1.1 (2-4.5 UNC has 4.5 threads per inch)
INCH_TPI: Dict[str, Dict[str, float]] = {
    "UNC": {"#1": 64, "#2": 56, "#3": 48, "#4": 40, "#5": 40, "#6": 32, "#8": 32, "#10": 24, "#12": 24, "1/4": 20,
            "5/16": 18, "3/8": 16, "7/16": 14, "1/2": 13, "9/16": 12, "5/8": 11, "3/4": 10, "7/8": 9, "1": 8,
            "1 1/8": 7, "1 1/4": 7, "1 3/8": 6, "1 1/2": 6, "1 3/4": 5, "2": 4.5},
    "UNF": {"#0": 80, "#1": 72, "#2": 64, "#3": 56, "#4": 48, "#5": 44, "#6": 40, "#8": 36, "#10": 32, "#12": 28,
            "1/4": 28, "5/16": 24, "3/8": 24, "7/16": 20, "1/2": 20, "9/16": 18, "5/8": 18, "3/4": 16, "7/8": 14,
            "1": 12, "1 1/8": 12, "1 1/4": 12, "1 3/8": 12, "1 1/2": 12},
    "UNEF": {"#12": 32, "1/4": 32, "5/16": 32, "3/8": 32, "7/16": 28, "1/2": 28, "9/16": 24, "5/8": 24, "3/4": 20,
             "7/8": 20, "1": 20, "1 1/8": 18, "1 1/4": 18, "1 3/8": 18, "1 1/2": 18, "1 5/8": 18},
    "UN": {"1 1/8": 8, "1 1/4": 8, "1 3/8": 8, "1 1/2": 8, "1 5/8": 8, "1 3/4": 8, "1 7/8": 8, "2": 8},
}

# designation: (drill, diameter in inches) - 75 % thread tap drills (Machinery's Handbook)
INCH_TAP_DRILL: Dict[str, Tuple[str, float]] = {
    "#1-64 UNC": ("#53", 0.0595), "#2-56 UNC": ("#50", 0.0700), "#3-48 UNC": ("#47", 0.0785),
    "#4-40 UNC": ("#43", 0.0890), "#5-40 UNC": ("#38", 0.1015), "#6-32 UNC": ("#36", 0.1065),
    "#8-32 UNC": ("#29", 0.1360), "#10-24 UNC": ("#25", 0.1495), "#12-24 UNC": ("#16", 0.1770),
    "1/4-20 UNC": ("#7", 0.2010), "5/16-18 UNC": ("F", 0.2570), "3/8-16 UNC": ("5/16", 0.3125),
    "7/16-14 UNC": ("U", 0.3680), "1/2-13 UNC": ("27/64", 0.4219), "9/16-12 UNC": ("31/64", 0.4844),
    "5/8-11 UNC": ("17/32", 0.5312), "3/4-10 UNC": ("21/32", 0.6562), "7/8-9 UNC": ("49/64", 0.7656),
    "1-8 UNC": ("7/8", 0.8750),
    "#0-80 UNF": ("3/64", 0.0469), "#1-72 UNF": ("#53", 0.0595), "#2-64 UNF": ("#50", 0.0700),
    "#3-56 UNF": ("#45", 0.0820), "#4-48 UNF": ("#42", 0.0935), "#5-44 UNF": ("#37", 0.1040),
    "#6-40 UNF": ("#33", 0.1130), "#8-36 UNF": ("#29", 0.1360), "#10-32 UNF": ("#21", 0.1590),
    "#12-28 UNF": ("#14", 0.1820), "1/4-28 UNF": ("#3", 0.2130), "5/16-24 UNF": ("I", 0.2720),
    "3/8-24 UNF": ("Q", 0.3320), "7/16-20 UNF": ("25/64", 0.3906), "1/2-20 UNF": ("29/64", 0.4531),
    "9/16-18 UNF": ("33/64", 0.5156), "5/8-18 UNF": ("37/64", 0.5781), "3/4-16 UNF": ("11/16", 0.6875),
    "7/8-14 UNF": ("13/16", 0.8125), "1-12 UNF": ("59/64", 0.9219),
    "#12-32 UNEF": ("#13", 0.1850), "1/4-32 UNEF": ("7/32", 0.2188), "5/16-32 UNEF": ("9/32", 0.2812),
    "3/8-32 UNEF": ("11/32", 0.3438), "7/16-28 UNEF": ("13/32", 0.4062), "1/2-28 UNEF": ("15/32", 0.4688),
    "9/16-24 UNEF": ("33/64", 0.5156), "5/8-24 UNEF": ("37/64", 0.5781), "3/4-20 UNEF": ("45/64", 0.7031),
    "7/8-20 UNEF": ("53/64", 0.8281), "1-20 UNEF": ("61/64", 0.9531),
    "1 1/8-7 UNC": ("63/64", 0.9844), "1 1/4-7 UNC": ("1-7/64", 1.1094), "1 3/8-6 UNC": ("1-7/32", 1.2188),
    "1 1/2-6 UNC": ("1-11/32", 1.3438), "1 3/4-5 UNC": ("1-9/16", 1.5625), "2-4.5 UNC": ("1-25/32", 1.7812),
    "1 1/8-12 UNF": ("1-3/64", 1.0469), "1 1/4-12 UNF": ("1-11/64", 1.1719), "1 3/8-12 UNF": ("1-19/64", 1.2969),
    "1 1/2-12 UNF": ("1-27/64", 1.4219),
    "1 1/8-18 UNEF": ("1-5/64", 1.0781), "1 1/4-18 UNEF": ("1-3/16", 1.1875), "1 3/8-18 UNEF": ("1-5/16", 1.3125),
    "1 1/2-18 UNEF": ("1-7/16", 1.4375), "1 5/8-18 UNEF": ("1-9/16", 1.5625),
    "1 1/8-8 UN": ("1", 1.0000), "1 1/4-8 UN": ("1-1/8", 1.1250), "1 3/8-8 UN": ("1-1/4", 1.2500),
    "1 1/2-8 UN": ("1-3/8", 1.3750), "1 5/8-8 UN": ("1-1/2", 1.5000), "1 3/4-8 UN": ("1-5/8", 1.6250),
    "1 7/8-8 UN": ("1-3/4", 1.7500), "2-8 UN": ("1-7/8", 1.8750),
}

# size: ((drill, dia) close, normal, loose) in inches - ASME B18.2.8 Table 1
INCH_CLEARANCE: Dict[str, Tuple[Tuple[str, float], Tuple[str, float], Tuple[str, float]]] = {
    "#0": (("#51", 0.067), ("#48", 0.076), ("3/32", 0.094)),
    "#1": (("#46", 0.081), ("#43", 0.089), ("#37", 0.104)),
    "#2": (("3/32", 0.094), ("#38", 0.102), ("#32", 0.116)),
    "#3": (("#36", 0.106), ("#32", 0.116), ("#30", 0.128)),
    "#4": (("#31", 0.120), ("#30", 0.128), ("#27", 0.144)),
    "#5": (("9/64", 0.141), ("5/32", 0.156), ("11/64", 0.172)),
    "#6": (("#23", 0.154), ("#18", 0.170), ("#13", 0.185)),
    "#8": (("#15", 0.180), ("#9", 0.196), ("#3", 0.213)),
    "#10": (("#5", 0.206), ("#2", 0.221), ("B", 0.238)),
    "1/4": (("17/64", 0.266), ("9/32", 0.281), ("19/64", 0.297)),
    "5/16": (("21/64", 0.328), ("11/32", 0.344), ("23/64", 0.359)),
    "3/8": (("25/64", 0.391), ("13/32", 0.406), ("27/64", 0.422)),
    "7/16": (("29/64", 0.453), ("15/32", 0.469), ("31/64", 0.484)),
    "1/2": (("17/32", 0.531), ("9/16", 0.562), ("39/64", 0.609)),
    "5/8": (("21/32", 0.656), ("11/16", 0.688), ("47/64", 0.734)),
    "3/4": (("25/32", 0.781), ("13/16", 0.812), ("29/32", 0.906)),
    "7/8": (("29/32", 0.906), ("15/16", 0.938), ("1-1/32", 1.031)),
    "1": (("1-1/32", 1.031), ("1-3/32", 1.094), ("1-5/32", 1.156)),
}

INCH_COUNTERBORE_STANDARD = "ASME B18.3 socket head cap screw"
INCH_COUNTERSINK_STANDARD = "ASME B18.3 flat head socket cap screw"
INCH_COUNTERSINK_ANGLE = 82.0

# size: (head diameter A max, head height H max) in inches - ASME B18.3 socket head cap screws
INCH_SOCKET_HEAD: Dict[str, Tuple[float, float]] = {
    "#0": (0.096, 0.060), "#1": (0.118, 0.073), "#2": (0.140, 0.086), "#3": (0.161, 0.099), "#4": (0.183, 0.112),
    "#5": (0.205, 0.125), "#6": (0.226, 0.138), "#8": (0.270, 0.164), "#10": (0.312, 0.190), "1/4": (0.375, 0.250),
    "5/16": (0.469, 0.312), "3/8": (0.562, 0.375), "7/16": (0.656, 0.438), "1/2": (0.750, 0.500),
    "5/8": (0.938, 0.625), "3/4": (1.125, 0.750), "7/8": (1.312, 0.875), "1": (1.500, 1.000),
}

# size: (counterbore diameter, counterbore depth) in inches for ASME B18.3 socket head cap screws
INCH_COUNTERBORE: Dict[str, Tuple[float, float]] = {
    "#0": (0.125, 0.070), "#1": (0.156, 0.083), "#2": (0.188, 0.096), "#3": (0.219, 0.109), "#4": (0.219, 0.122),
    "#5": (0.250, 0.135), "#6": (0.281, 0.148), "#8": (0.312, 0.174), "#10": (0.375, 0.200), "1/4": (0.438, 0.266),
    "5/16": (0.531, 0.328), "3/8": (0.625, 0.391), "7/16": (0.719, 0.454), "1/2": (0.812, 0.516),
    "5/8": (1.000, 0.656), "3/4": (1.188, 0.781), "7/8": (1.375, 0.906), "1": (1.625, 1.031),
}

# size: theoretical sharp head diameter D max in inches - ASME B18.3 flat countersunk head cap screws (82 deg)
INCH_FLAT_HEAD: Dict[str, float] = {
    "#0": 0.138, "#1": 0.168, "#2": 0.197, "#3": 0.226, "#4": 0.255, "#5": 0.281, "#6": 0.307, "#8": 0.359,
    "#10": 0.411, "1/4": 0.531, "5/16": 0.656, "3/8": 0.781, "7/16": 0.844, "1/2": 0.938, "5/8": 1.188,
    "3/4": 1.438, "7/8": 1.688, "1": 1.938,
}

# size: countersink diameter at the surface in inches (D max + .010)
INCH_COUNTERSINK: Dict[str, float] = {s: round(d + 0.010, 3) for s, d in INCH_FLAT_HEAD.items()}

# --------------------------------------------------------------------------
# Pipe threads, 1/16 to 2 in.
#
# Sources:
#
# * BSP (Whitworth form, 55 degrees): ISO 228-1 (G, parallel, not pressure-tight on the threads) and
#   ISO 7-1 (Rp parallel internal, Rc taper internal, R taper external; pressure-tight). Both share the
#   basic sizes: threads per inch, major and minor diameter (at the gauge plane for taper threads). The
#   minor diameter is D - 1.280654 P. ISO 228-1 also has 5/8, 7/8, 1 1/8 and 1 3/4, which ISO 7-1 does
#   not.
# * Minor diameter tolerance of G internal threads (ISO 228-1, Table 1): 0.282 mm (28 TPI), 0.445 (19),
#   0.541 (14), 0.640 (11), above the basic minor diameter.
# * Gauge length (ISO 7-1, Table 1, basic): the distance from the gauge plane to the small end of an R
#   thread. Internal taper threads have their gauge plane at the face of the part.
# * Taper: 1 in 16 on the diameter (half angle 1.7899 degrees) for Rc, R and NPT.
# * Tap drills: G and Rp, workshop values inside the ISO 228-1 minor diameter tolerance; Rc, the drill
#   for taper tapping without a taper reamer, between the minor diameter at the face and at the end of
#   the useful thread length.
# * NPT: ASME B1.20.1. Values in inches: pipe outside diameter D, pitch diameter E0 at the small end
#   of the external thread (E0 = D - (0.05 D + 1.1) / n), hand-tight engagement L1, effective thread
#   length L2 (= (0.8 D + 6.8) / n). The gauge plane is L1 from the small end; internal threads have
#   it at the face. Thread height h = 0.8 / n. Tap drills: Machinery's Handbook, "Tap drill sizes for
#   pipe threads", without reaming.
# --------------------------------------------------------------------------

BSP_STANDARD = "ISO 228-1"
BSP_TAPER_STANDARD = "ISO 7-1"
NPT_STANDARD = "ASME B1.20.1"
PIPE_TAPER = 1.0 / 16.0  # change of diameter per unit of length

# size: (threads per inch, major diameter mm, minor diameter mm) - ISO 228-1 / ISO 7-1 basic sizes
BSP: Dict[str, Tuple[int, float, float]] = {
    "1/16": (28, 7.723, 6.561), "1/8": (28, 9.728, 8.566), "1/4": (19, 13.157, 11.445),
    "3/8": (19, 16.662, 14.950), "1/2": (14, 20.955, 18.631), "5/8": (14, 22.911, 20.587),
    "3/4": (14, 26.441, 24.117), "7/8": (14, 30.201, 27.877), "1": (11, 33.249, 30.291),
    "1 1/8": (11, 37.897, 34.939), "1 1/4": (11, 41.910, 38.952), "1 1/2": (11, 47.803, 44.845),
    "1 3/4": (11, 53.746, 50.788), "2": (11, 59.614, 56.656),
}

# threads per inch: TD1 of G internal threads (mm) - ISO 228-1
BSP_TD1: Dict[int, float] = {28: 0.282, 19: 0.445, 14: 0.541, 11: 0.640}

# size: (gauge length mm, useful thread length of R external threads mm) - ISO 7-1 (only these sizes)
BSP_TAPER: Dict[str, Tuple[float, float]] = {
    "1/16": (4.0, 6.5), "1/8": (4.0, 6.5), "1/4": (6.0, 9.7), "3/8": (6.4, 10.1), "1/2": (8.2, 13.2),
    "3/4": (9.5, 14.5), "1": (10.4, 16.8), "1 1/4": (12.7, 19.1), "1 1/2": (12.7, 19.1), "2": (15.9, 23.4),
}

# size: tap drill mm for G and Rp (parallel internal) threads
BSP_TAP_DRILL: Dict[str, float] = {
    "1/16": 6.8, "1/8": 8.8, "1/4": 11.8, "3/8": 15.25, "1/2": 19.0, "5/8": 21.0, "3/4": 24.5, "7/8": 28.25,
    "1": 30.75, "1 1/8": 35.25, "1 1/4": 39.25, "1 1/2": 45.25, "1 3/4": 51.0, "2": 57.0,
}

# size: tap drill mm for Rc (taper internal) threads, without a taper reamer
BSPT_TAP_DRILL: Dict[str, float] = {
    "1/16": 6.4, "1/8": 8.4, "1/4": 11.2, "3/8": 14.75, "1/2": 18.25, "3/4": 23.75, "1": 30.0, "1 1/4": 38.5,
    "1 1/2": 44.5, "2": 56.0,
}

# size: (threads per inch, pipe OD D, E0, L1, L2), inches - ASME B1.20.1 Table 2
NPT: Dict[str, Tuple[float, float, float, float, float]] = {
    "1/16": (27, 0.3125, 0.27118, 0.160, 0.2611), "1/8": (27, 0.405, 0.36351, 0.1615, 0.2639),
    "1/4": (18, 0.540, 0.47739, 0.2278, 0.4018), "3/8": (18, 0.675, 0.61201, 0.240, 0.4078),
    "1/2": (14, 0.840, 0.75843, 0.320, 0.5337), "3/4": (14, 1.050, 0.96768, 0.339, 0.5457),
    "1": (11.5, 1.315, 1.21363, 0.400, 0.6828), "1 1/4": (11.5, 1.660, 1.55713, 0.420, 0.7068),
    "1 1/2": (11.5, 1.900, 1.79609, 0.420, 0.7235), "2": (11.5, 2.375, 2.26902, 0.436, 0.7565),
}

# size: (drill, diameter in inches) - NPT tap drills without reaming (Machinery's Handbook)
NPT_TAP_DRILL: Dict[str, Tuple[str, float]] = {
    "1/16": ("D", 0.246), "1/8": ("R", 0.339), "1/4": ("7/16", 0.4375), "3/8": ("37/64", 0.5781),
    "1/2": ("23/32", 0.7188), "3/4": ("59/64", 0.9219), "1": ("1-5/32", 1.1562), "1 1/4": ("1-1/2", 1.5000),
    "1 1/2": ("1-47/64", 1.7344), "2": ("2-7/32", 2.2188),
}

PIPE_FAMILIES: List[str] = ["G", "Rp", "Rc", "R", "NPT"]
PIPE_SIZES: List[str] = (["G" + s for s in BSP] + ["Rp" + s for s in BSP_TAPER] + ["Rc" + s for s in BSP_TAPER]
                         + ["R" + s for s in BSP_TAPER]
                         + ["%s-%s NPT" % (s, _fmt_tpi(row[0])) for s, row in NPT.items()])
# threads a hole can have (R is external only)
PIPE_HOLE_SIZES: List[str] = [s for s in PIPE_SIZES if not (s.startswith("R") and not s[1:2].isalpha())]


# every inch designation, by diameter, then UNC, UNF, UNEF, UN: "#0-80 UNF", "#1-64 UNC", ..., "2-8 UN"
INCH_SIZES: List[str] = ["%s-%s %s" % (size, _fmt_tpi(INCH_TPI[series][size]), series)
                         for size in INCH_NOMINAL for series in INCH_SERIES if size in INCH_TPI[series]]

ALL_SIZES: List[str] = SIZES + INCH_SIZES + FINE_SIZES + PIPE_SIZES

_INCH_DESIGNATION = re.compile(r"^(#\d+|\d+ \d+/\d+|\d+/\d+|\d+)-(\d+(?:\.\d+)?) (UNC|UNF|UNEF|UN)$")


def _format_number(value: float) -> str:
    return ("%.3f" % value).rstrip("0").rstrip(".")


def _num(value: float):
    """4.0 -> 4, 4.5 -> 4.5 (for JSON results)."""
    return int(value) if float(value).is_integer() else value


METRIC_SIZE_HELP = "a metric size (M1.6 to M24, or a fine pitch such as M8x1 or M12x1.5)"

# ----------------------------------------------------------------------
# lead screw threads: metric trapezoidal (ISO 2901-2904, DIN 103) and ACME (ASME B1.5)
# ----------------------------------------------------------------------
#
# Trapezoidal: 30 degree thread, flank height H1 = 0.5 P, crest clearance ac (ISO 2904: 0.15 mm for
# P = 1.5, 0.25 mm for P = 2 to 5, 0.5 mm for P = 6 to 12, 1 mm above). External: major d, pitch
# diameter d2 = d - 0.5 P, minor d3 = d - P - 2 ac. Internal: major D4 = d + 2 ac, minor D1 = d - P.
# Pitches by diameter: ISO 2902 (the first one is ISO 2904's preferred pitch); Tr8x2, though not in ISO
# 2902, is the common 3D printer lead screw (Tr8x8(P2) has four starts) and is offered too.
TRAPEZOIDAL_STANDARD = "ISO 2904"
TRAPEZOIDAL: Dict[int, Tuple[float, ...]] = {
    8: (1.5, 2.0), 10: (2.0, 1.5), 12: (3.0, 2.0), 14: (3.0, 2.0), 16: (4.0, 2.0), 18: (4.0, 2.0), 20: (4.0, 2.0),
    22: (5.0, 3.0, 8.0), 24: (5.0, 3.0, 8.0), 26: (5.0, 3.0, 8.0), 28: (5.0, 3.0, 8.0), 30: (6.0, 3.0, 10.0),
    32: (6.0, 3.0, 10.0), 36: (6.0, 3.0, 10.0), 40: (7.0, 3.0, 10.0), 44: (7.0, 3.0, 12.0), 48: (8.0, 3.0, 12.0),
    50: (8.0, 3.0, 12.0),
}
TRAPEZOIDAL_SIZES: List[str] = ["Tr%dx%s" % (d, _format_number(p)) for d, ps in TRAPEZOIDAL.items() for p in ps]
TRAPEZOIDAL_CLASS = ("7H", "7e")  # ISO 2903 medium class: internal, external


def trapezoidal_clearance(p: float) -> float:
    """ISO 2904 crest clearance ac in mm."""
    return 0.15 if p <= 1.5 else 0.25 if p <= 5 else 0.5 if p <= 12 else 1.0


# ACME general purpose (ASME B1.5): 29 degree thread, basic height 0.5 P, class 2G. The minor diameter of
# the screw and the major diameter of the nut have an allowance of 0.010 in (10 tpi and finer) or
# 0.020 in (coarser). Sizes: the standard diameter-pitch combinations.
ACME_STANDARD = "ASME B1.5"
ACME_CLASS = "2G"
ACME_TPI: Dict[str, Tuple[int, ...]] = {
    "1/4": (16,), "5/16": (14,), "3/8": (12, 10), "7/16": (12, 10), "1/2": (10, 8), "5/8": (8,), "3/4": (6,),
    "7/8": (6,), "1": (5,), "1 1/8": (5,), "1 1/4": (5,), "1 3/8": (4,), "1 1/2": (4,), "1 3/4": (4,), "2": (4,),
}
ACME_NOMINAL: Dict[str, float] = {"1/4": 0.25, "5/16": 0.3125, "3/8": 0.375, "7/16": 0.4375, "1/2": 0.5, "5/8": 0.625,
                                  "3/4": 0.75, "7/8": 0.875, "1": 1.0, "1 1/8": 1.125, "1 1/4": 1.25, "1 3/8": 1.375,
                                  "1 1/2": 1.5, "1 3/4": 1.75, "2": 2.0}
ACME_SIZES: List[str] = ["%s-%d ACME" % (d, t) for d, ts in ACME_TPI.items() for t in ts]
LEAD_SCREW_SIZES: List[str] = TRAPEZOIDAL_SIZES + ACME_SIZES
LEAD_SCREW_SIZE_HELP = "lead screw threads Tr8x1.5 to Tr50x8 (ISO 2904) or 1/4-16 ACME to 2-4 ACME"


def acme_allowance(p: float) -> float:
    """ASME B1.5 general purpose: the screw's minor and the nut's major diameter allowance, in mm."""
    return (0.010 if MM_PER_INCH / p >= 10 - 1e-9 else 0.020) * MM_PER_INCH


_TR = re.compile(r"^TR\s*(\d+)\s*[xX×]\s*(\d+(?:\.\d+)?)\s*(?:\(\s*P\s*(\d+(?:\.\d+)?)\s*\))?$", re.I)
_ACME = re.compile(r"^(#?\d+(?:[ -]\d+/\d+)?|\d+/\d+)\s*-\s*(\d+)\s*(?:TPI\s*)?ACME(?:-2G)?$", re.I)


def split_lead(text: Any) -> Tuple[Any, Optional[int]]:
    """A multi-start lead screw written with its lead: 'Tr8x8(P2)' -> ('Tr8x2', 4); 'Tr40x14(P7)' ->
    ('Tr40x7', 2). Anything else comes back unchanged with None."""
    m = _TR.match(str(text or "").strip())
    if not m or not m.group(3):
        return text, None
    lead, p = float(m.group(2)), float(m.group(3))
    starts = lead / p
    if abs(starts - round(starts)) > 1e-6 or round(starts) < 1:
        raise ValueError("%s: the lead (%s) must be a whole number of pitches (%s)" % (text, _format_number(lead),
                                                                                    _format_number(p)))
    return "Tr%sx%s" % (m.group(1), _format_number(p)), int(round(starts))


def _normalize_lead_screw(raw: str) -> Optional[str]:
    m = _TR.match(raw)
    if m:
        if m.group(3):
            raise ValueError("%s is a multi-start thread: give the size by its pitch (%s) and starts=%s"
                             % (raw, "Tr%sx%s" % (m.group(1), m.group(3)),
                                _format_number(float(m.group(2)) / float(m.group(3)))))
        d, p = int(m.group(1)), float(m.group(2))
        if d not in TRAPEZOIDAL:
            raise ValueError("ISO 2902 has no Tr%d; trapezoidal diameters: %s" % (d, ", ".join(
                "Tr%d" % k for k in TRAPEZOIDAL)))
        if not any(abs(p - q) < 1e-9 for q in TRAPEZOIDAL[d]):
            raise ValueError("Tr%d comes with pitches %s mm (ISO 2902), not %s" % (
                d, ", ".join(_format_number(q) for q in TRAPEZOIDAL[d]), _format_number(p)))
        return "Tr%dx%s" % (d, _format_number(p))
    m = _ACME.match(raw)
    if m:
        d = m.group(1).replace("-", " ")
        t = int(m.group(2))
        if d not in ACME_TPI:
            raise ValueError("ASME B1.5 general purpose ACME sizes are %s" % ", ".join(ACME_TPI))
        if t not in ACME_TPI[d]:
            raise ValueError("%s ACME comes with %s threads per inch, not %d" % (
                d, " or ".join(str(x) for x in ACME_TPI[d]), t))
        return "%s-%d ACME" % (d, t)
    return None


def is_lead_screw(size: str) -> bool:
    return thread_family(size) in ("Tr", "ACME")


def _normalize_metric(raw: str) -> str:
    s = raw.upper().replace(" ", "").replace("×", "X")
    pitch: Optional[float] = None
    if "X" in s:
        s, _, p = s.partition("X")
        try:
            pitch = float(p)
        except ValueError:
            raise ValueError("bad thread size %r; use a metric size like M3, M3x0.5 or M8x1" % raw)
    try:
        size = "M" + _format_number(float(s[1:]))
    except ValueError:
        raise ValueError("unknown size %r; use %s" % (raw, METRIC_SIZE_HELP))
    if size not in METRIC_COARSE:
        raise ValueError("unknown size %r; use one of %s, or a fine pitch such as M8x1" % (raw, ", ".join(SIZES)))
    coarse = METRIC_COARSE[size][1]
    if pitch is None or abs(pitch - coarse) < 1e-9:
        return size
    fine = "%sx%s" % (size, _format_number(pitch))
    if fine in METRIC_FINE:
        return fine
    pitches = [_format_number(METRIC_FINE[f][1]) for f in FINE_SIZES if METRIC_FINE[f][0] == METRIC_COARSE[size][0]]
    raise ValueError(
        "%s has no %s mm pitch in the ISO 261 tables; %s comes with %s mm (coarse)%s"
        % (raw, _format_number(pitch), size, _format_number(coarse),
           (" or the fine pitches %s mm" % ", ".join(pitches)) if pitches else ", and no fine pitch here")
    )


# '#10', 'No. 10', '10', '1/4', '1 1/4', '1-1/4', '0.25', '.190' then optional '-20' TPI, series, class
_INCH_INPUT = re.compile(
    r"^(?P<size>#\s*\d+|NO\.?\s*\d+|\d+(?:\s+|-)\d+\s*/\s*\d+|\d+\s*/\s*\d+|\d*\.\d+|\d+)\s*(?P<unit>\"|INCH|IN)?"
    r"(?:\s*-\s*(?P<tpi>\d+(?:\.\d+)?))?"
    r"(?:\s*-?\s*(?P<series>UNEF|UNC|UNF|UN))?"
    r"(?:\s*-?\s*(?P<cls>[123][AB]))?$"
)

INCH_SIZE_HELP = "inch sizes #0 to 2 in, such as #4-40, #10-32 UNF, 1/4-20 UNC, 1/2-13 or 1 1/4-7"
PIPE_SIZE_HELP = "pipe threads G1/4, Rp1/2, Rc3/8 or 1/4 NPT (1/16 to 2 in)"

_MIXED = re.compile(r"^(\d+)(?:\s+|-)(\d+)\s*/\s*(\d+)$")


def _fraction_value(text: str) -> Optional[float]:
    """'1/4' -> 0.25, '1 1/4' or '1-1/4' -> 1.25, '.25' -> 0.25, '2' -> 2.0 (None if not a number)."""
    t = text.strip()
    m = _MIXED.match(t)
    if m:
        den = int(m.group(3))
        return int(m.group(1)) + int(m.group(2)) / float(den) if den else None
    t = t.replace(" ", "")
    try:
        if "/" in t:
            num, den = t.split("/")
            return int(num) / float(int(den)) if int(den) else None
        return float(t)
    except ValueError:
        return None


def _inch_size_key(text: str, tpi: Optional[float], whole_inch: bool = False) -> Optional[str]:
    """The INCH_NOMINAL key for '#10', 'NO.10', '10', '1/4', '1 1/4', '.25' (None if not a size).
    ``whole_inch``: a bare integer is inches ('2 in'), not a screw number."""
    t = text.strip()
    if t.startswith("NO"):
        t = "#" + t[2:].lstrip(".").strip()
    if t.startswith("#"):
        key = "#" + str(int(t[1:].strip()))
        return key if key in INCH_NOMINAL else None
    if re.match(r"^\d+$", t) and not whole_inch:
        n = int(t)
        # a bare integer is a screw number (#0..#12), except 1 and 2 inch with their coarse pitches:
        # '1-8', '1-12', '1-20', '2-4.5', '2-8' (but #1-64, #1-72, #2-56, #2-64)
        if n == 1 and (tpi is None or tpi < 32):
            return "1"
        if n == 2 and tpi is not None and tpi <= 8:
            return "2"
        key = "#%d" % n
        return key if key in INCH_NOMINAL else None
    value = _fraction_value(t)
    if value is None:
        return None
    for key, d in INCH_NOMINAL.items():
        if abs(d - value) < 0.0006:
            return key
    return None


def _offered(size: str) -> str:
    return ", ".join("%s (%s)" % (_fmt_tpi(INCH_TPI[sr][size]), "8-UN" if sr == "UN" else sr)
                     for sr in INCH_SERIES if size in INCH_TPI[sr])


def _normalize_inch(raw: str) -> str:
    s = raw.upper().replace("”", '"').replace("″", '"')
    s = re.sub(r"\s+", " ", s).strip()
    m = _INCH_INPUT.match(s)
    if not m:
        raise ValueError("unknown size %r; use %s, %s or %s" % (raw, METRIC_SIZE_HELP, INCH_SIZE_HELP, PIPE_SIZE_HELP))
    tpi = float(m.group("tpi")) if m.group("tpi") else None
    if re.match(r"^\d+$", m.group("size")) and tpi is None and not m.group("series") \
            and not m.group("unit"):
        n = m.group("size")
        raise ValueError("ambiguous size %r; write M%s for metric, #%s for a numbered inch screw (with its "
                         "threads per inch, e.g. #10-32) or %s in" % (raw, n, n, n))
    size = _inch_size_key(m.group("size"), tpi, whole_inch=bool(m.group("unit")))
    if size is None:
        raise ValueError("unknown size %r; use %s or %s" % (raw, METRIC_SIZE_HELP, INCH_SIZE_HELP))
    series = m.group("series")
    offered = _offered(size)
    if series in ("UNC", "UNF", "UNEF"):
        if size not in INCH_TPI[series]:
            raise ValueError("there is no %s %s thread; %s comes with %s threads per inch" % (size, series, size, offered))
        if tpi is not None and abs(tpi - INCH_TPI[series][size]) > 1e-9:
            raise ValueError("%s %s has %s threads per inch, not %s; %s comes with %s"
                             % (size, series, _fmt_tpi(INCH_TPI[series][size]), _fmt_tpi(tpi), size, offered))
    elif tpi is not None:  # find the series from the pitch ('UN' too: 1-8 UN is 1-8 UNC)
        found = [sr for sr in INCH_SERIES if size in INCH_TPI[sr] and abs(INCH_TPI[sr][size] - tpi) < 1e-9]
        if not found:
            raise ValueError("%s-%s is not a UNC, UNF, UNEF or 8-UN thread; %s comes with %s threads per inch"
                             % (size, _fmt_tpi(tpi), size, offered))
        series = found[0]
    elif series == "UN":  # 8-UN; at 1 in that is 1-8 UNC
        if size in INCH_TPI["UN"]:
            series = "UN"
        elif INCH_TPI["UNC"].get(size) == 8:
            series = "UNC"
        else:
            raise ValueError("there is no %s 8-UN thread; %s comes with %s threads per inch" % (size, size, offered))
    else:  # coarse by default, as for metric sizes; 8-UN where there is no UNC or UNF
        series = next(sr for sr in ("UNC", "UNF", "UN", "UNEF") if size in INCH_TPI[sr])
    return "%s-%s %s" % (size, _fmt_tpi(INCH_TPI[series][size]), series)


# ---- pipe threads ----

_PIPE_SIZE = r"(?P<size>\d+(?:\s+|-)\d+\s*/\s*\d+|\d+\s*/\s*\d+|\d+)"
_PIPE_UNIT = r"(?:\s*(?:\"|INCH|IN))?"
_PIPE_INPUTS = [
    re.compile(r"^(?P<fam>RP|RC|R|G)\s*" + _PIPE_SIZE + _PIPE_UNIT + r"\s*(?P<cls>[AB])?$"),
    re.compile(r"^(?P<fam>BSPP|BSPT|BSP|NPT)\s*" + _PIPE_SIZE + _PIPE_UNIT + r"$"),
    re.compile(r"^" + _PIPE_SIZE + _PIPE_UNIT + r"(?:\s*-\s*(?P<tpi>\d+(?:\.\d+)?))?\s*-?\s*(?P<fam>BSPP|BSPT|BSP|NPT)$"),
]
_PIPE_FAMILY = {"G": "G", "RP": "Rp", "RC": "Rc", "R": "R", "BSPP": "G", "BSP": "G", "BSPT": "Rc", "NPT": "NPT"}
_PIPE_DESIGNATION = re.compile(r"^(G|Rp|Rc|R)(\d+ \d+/\d+|\d+/\d+|\d+)$|^(\d+ \d+/\d+|\d+/\d+|\d+)-([\d.]+) NPT$")


def _pipe_size_key(text: str) -> Optional[str]:
    """'1/4' -> '1/4', '1-1/4' or '1 1/4' -> '1 1/4', '2' -> '2' (the key of the pipe tables)."""
    m = _MIXED.match(text.strip())
    if m:
        return "%s %s/%s" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    t = text.replace(" ", "")
    if "/" in t:
        num, den = t.split("/")
        return "%d/%d" % (int(num), int(den))
    return str(int(t))


def _normalize_pipe(raw: str) -> Optional[str]:
    """The canonical pipe thread ('G1/4', 'Rc1/2', '1/4-18 NPT'), None if ``raw`` is not written as one."""
    s = raw.upper().replace("”", '"').replace("″", '"')
    s = re.sub(r"\s+", " ", s).strip()
    for rx in _PIPE_INPUTS:
        m = rx.match(s)
        if m:
            break
    else:
        return None
    fam = _PIPE_FAMILY[m.group("fam")]
    size = _pipe_size_key(m.group("size"))
    if fam == "NPT":
        if size not in NPT:
            raise ValueError("there is no %s NPT thread here; NPT sizes are %s" % (size, ", ".join(NPT)))
        tpi = (m.groupdict().get("tpi") or "")
        if tpi and abs(float(tpi) - NPT[size][0]) > 1e-9:
            raise ValueError("%s NPT has %s threads per inch, not %s" % (size, _fmt_tpi(NPT[size][0]), tpi))
        return "%s-%s NPT" % (size, _fmt_tpi(NPT[size][0]))
    table = BSP if fam == "G" else BSP_TAPER
    if size not in table:
        std = BSP_STANDARD if fam == "G" else BSP_TAPER_STANDARD
        raise ValueError("there is no %s%s thread in %s; its sizes are %s" % (fam, size, std, ", ".join(table)))
    return fam + size


def _pipe_parts(size: str) -> Tuple[str, str]:
    """'G1/4' -> ('G', '1/4'); '1/4-18 NPT' -> ('NPT', '1/4')."""
    m = _PIPE_DESIGNATION.match(size)
    if not m:
        raise ValueError("%s is not a pipe thread" % size)
    return (m.group(1), m.group(2)) if m.group(1) else ("NPT", m.group(3))


def normalize_size(text: str) -> str:
    """Canonical size: 'm3', 'M3x0.5' -> 'M3'; 'M8x1.0' -> 'M8x1' (fine); '1/4-20', '1/4-20 UNC-2B', '1/4 UNC',
    '.25-20' -> '1/4-20 UNC'; '#10-32', '10-32 UNF', 'No. 10-32' -> '#10-32 UNF'; '1/4' -> '1/4-20 UNC'
    (coarse by default); '1-1/4-7' -> '1 1/4-7 UNC'; 'G 1/4', '1/4 BSPP' -> 'G1/4'; '1/2 BSPT' -> 'Rc1/2';
    '1/4 NPT' -> '1/4-18 NPT'. Raises ValueError for unknown sizes and non-standard pitches."""
    raw = str(text or "").strip()
    if raw in METRIC_COARSE or raw in METRIC_FINE or raw in INCH_SIZES or raw in PIPE_SIZES or raw in LEAD_SCREW_SIZES:
        return raw
    if not raw:
        raise ValueError("unknown size %r; use %s, %s or %s" % (raw, METRIC_SIZE_HELP, INCH_SIZE_HELP, PIPE_SIZE_HELP))
    lead = _normalize_lead_screw(raw)
    if lead is not None:
        return lead
    if raw.upper().startswith("M"):
        return _normalize_metric(raw)
    pipe = _normalize_pipe(raw)
    if pipe is not None:
        return pipe
    return _normalize_inch(raw)


def thread_family(size: str) -> str:
    """'metric' (coarse), 'metric_fine', 'unified' (UNC, UNF, UNEF, 8-UN), or the pipe thread 'G', 'Rp', 'Rc',
    'R' or 'NPT'."""
    s = normalize_size(size)
    if s in METRIC_COARSE:
        return "metric"
    if s in METRIC_FINE:
        return "metric_fine"
    if _INCH_DESIGNATION.match(s):
        return "unified"
    if s in TRAPEZOIDAL_SIZES:
        return "Tr"
    if s in ACME_SIZES:
        return "ACME"
    return _pipe_parts(s)[0]


def is_metric(size: str) -> bool:
    return thread_family(size) in ("metric", "metric_fine")


def is_pipe(size: str) -> bool:
    return thread_family(size) in PIPE_FAMILIES


def is_taper(size: str) -> bool:
    """Taper pipe threads (Rc, R, NPT): 1 in 16 on the diameter."""
    return thread_family(size) in ("Rc", "R", "NPT")


def is_inch(size: str) -> bool:
    """Sizes whose holes are dimensioned in inches: Unified threads and NPT (BSP pipe threads are metric
    standards, dimensioned in mm)."""
    return thread_family(size) in ("unified", "NPT", "ACME")


def _lead_parts(size: str) -> Tuple[float, float]:
    """(major diameter, pitch) in mm of a Tr or ACME size."""
    s = normalize_size(size)
    if s in TRAPEZOIDAL_SIZES:
        d, p = s[2:].split("x")
        return float(d), float(p)
    d, t = s[:-5].rsplit("-", 1)
    return ACME_NOMINAL[d] * MM_PER_INCH, MM_PER_INCH / int(t)


def _inch_parts(size: str) -> Tuple[str, float, str]:
    """'1/4-20 UNC' -> ('1/4', 20, 'UNC'); '2-4.5 UNC' -> ('2', 4.5, 'UNC')."""
    m = _INCH_DESIGNATION.match(normalize_size(size))
    if not m:
        raise ValueError("%s is not an inch size" % size)
    return m.group(1), _num(float(m.group(2))), m.group(3)


def _metric_base(s: str) -> str:
    """'M8x1' -> 'M8' (the coarse key that clearance and head tables use)."""
    return s.split("x")[0] if s in METRIC_FINE else s


def nominal_size(size: str) -> str:
    """The screw size without the thread: 'M5' -> 'M5'; 'M8x1' -> 'M8'; '#10-32 UNF' -> '#10'; pipe threads
    keep their designation ('G1/4')."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam in ("metric", "metric_fine"):
        return _metric_base(s)
    if fam == "unified":
        return _inch_parts(s)[0]
    return s  # pipe and lead screw threads keep their designation


def thread_series(size: str) -> str:
    """'ISO metric coarse', 'ISO metric fine', 'UNC', 'UNF', 'UNEF', 'UN' (8-UN), or the pipe thread 'G',
    'Rp', 'Rc', 'R', 'NPT'."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam == "metric":
        return "ISO metric coarse"
    if fam == "metric_fine":
        return "ISO metric fine"
    if fam == "unified":
        return _inch_parts(s)[2]
    if fam == "Tr":
        return "ISO metric trapezoidal"
    if fam == "ACME":
        return "ACME general purpose"
    return fam


def threads_per_inch(size: str):
    """Threads per inch of inch and pipe threads (an int, or 4.5 / 11.5); None for metric threads."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam in ("metric", "metric_fine", "Tr"):
        return None
    if fam == "unified":
        return _inch_parts(s)[1]
    if fam == "ACME":
        return int(s[:-5].rsplit("-", 1)[1])
    key = _pipe_parts(s)[1]
    return _num(NPT[key][0] if fam == "NPT" else BSP[key][0])


def _npt_e1(key: str) -> float:
    """Pitch diameter at the gauge plane, inches (E1 = E0 + L1 / 16)."""
    _n, _d, e0, l1, _l2 = NPT[key]
    return e0 + PIPE_TAPER * l1


def nominal_diameter(size: str) -> float:
    """Major diameter in mm (of taper threads: at the gauge plane)."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam in ("metric", "metric_fine"):
        return (METRIC_COARSE.get(s) or METRIC_FINE[s])[0]
    if fam == "unified":
        return INCH_NOMINAL[_inch_parts(s)[0]] * MM_PER_INCH
    if fam in ("Tr", "ACME"):
        return _lead_parts(s)[0]
    key = _pipe_parts(s)[1]
    if fam == "NPT":
        n = NPT[key][0]
        return (_npt_e1(key) + 0.8 / n) * MM_PER_INCH
    return BSP[key][1]


def pitch(size: str) -> float:
    """Thread pitch in mm (25.4 / TPI for inch and pipe threads)."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam == "metric":
        return METRIC_COARSE[s][1]
    if fam == "metric_fine":
        return METRIC_FINE[s][1]
    if fam == "Tr":
        return _lead_parts(s)[1]
    return MM_PER_INCH / threads_per_inch(s)


def can_tap(size: str) -> bool:
    """False for R, the external taper pipe thread (holes take Rc or Rp)."""
    return thread_family(size) != "R"


def tap_drill(size: str) -> float:
    s = normalize_size(size)
    fam = thread_family(s)
    if fam == "metric":
        return TAP_DRILL[s]
    if fam == "metric_fine":
        return FINE_TAP_DRILL[s]
    if fam == "unified":
        return INCH_TAP_DRILL[s][1] * MM_PER_INCH
    if fam in ("Tr", "ACME"):  # bored to the nut's minor diameter D1 = d - P before the thread is cut
        d, p = _lead_parts(s)
        return round(d - p, 3)
    key = _pipe_parts(s)[1]
    if fam in ("G", "Rp"):
        return BSP_TAP_DRILL[key]
    if fam == "Rc":
        return BSPT_TAP_DRILL[key]
    if fam == "NPT":
        return NPT_TAP_DRILL[key][1] * MM_PER_INCH
    raise ValueError("%s is an external taper thread; a hole for it is Rc%s (taper) or Rp%s (parallel)" % (s, key, key))


def tap_drill_name(size: str) -> Optional[str]:
    """The stock drill for an inch or NPT tap drill, e.g. '#7' for 1/4-20 UNC (None for metric and BSP)."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam == "unified":
        return INCH_TAP_DRILL[s][0]
    if fam == "NPT":
        return NPT_TAP_DRILL[_pipe_parts(s)[1]][0]
    return None


def tap_drill_standard(size: str) -> str:
    fam = thread_family(size)
    return {"metric": "ISO 2306 tap drill", "metric_fine": "ISO 2306 tap drill", "unified": "75% thread tap drill",
            "G": "ISO 228-1 tap drill", "Rp": "ISO 228-1 tap drill", "Rc": "ISO 7-1 taper tap drill",
            "NPT": "NPT tap drill", "Tr": "ISO 2904 minor diameter D1",
            "ACME": "ASME B1.5 minor diameter"}.get(fam, "")


def _check_fit(fit: str) -> str:
    f = str(fit or "normal").strip().lower()
    if f not in FITS:
        raise ValueError("unknown fit %r; use one of %s" % (fit, ", ".join(FITS)))
    return f


def clearance(size: str, fit: str = "normal") -> float:
    """Clearance hole diameter (mm) for ``fit`` in close / normal / loose: ISO 273 or ASME B18.2.8."""
    f = _check_fit(fit)
    s = normalize_size(size)
    fam = thread_family(s)
    if fam in ("metric", "metric_fine"):
        return CLEARANCE[_metric_base(s)][FITS.index(f)]
    if fam in ("Tr", "ACME"):
        raise ValueError("%s is a lead screw thread; it has no clearance hole (use kind='tapped' for a nut thread, "
                         "or kind='plain' with a diameter)" % s)
    if fam != "unified":
        raise ValueError("%s is a pipe thread; pipe threads have no clearance hole (use kind='tapped', or "
                         "kind='plain' with a diameter)" % s)
    row = INCH_CLEARANCE.get(_inch_parts(s)[0])
    if row is None:
        raise ValueError("ASME B18.2.8 has no clearance hole for %s; use kind='plain' with a diameter" % s)
    return row[FITS.index(f)][1] * MM_PER_INCH


def clearance_drill_name(size: str, fit: str = "normal") -> Optional[str]:
    s = normalize_size(size)
    if thread_family(s) != "unified":
        return None
    row = INCH_CLEARANCE.get(_inch_parts(s)[0])
    return None if row is None else row[FITS.index(_check_fit(fit))][0]


def has_clearance(size: str) -> bool:
    s = normalize_size(size)
    fam = thread_family(s)
    if fam in ("metric", "metric_fine"):
        return True
    return fam == "unified" and _inch_parts(s)[0] in INCH_CLEARANCE


def clearance_standard(size: str, fit: str = "normal") -> str:
    return ("ISO 273 %s" if is_metric(size) else "ASME B18.2.8 %s") % _check_fit(fit)


def counterbore(size: str) -> Optional[Tuple[float, float]]:
    """(diameter, depth) in mm of the counterbore for a socket head cap screw (ISO 4762 or ASME B18.3),
    or None if the size has none."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam in ("metric", "metric_fine"):
        return COUNTERBORE.get(_metric_base(s))
    if fam != "unified":
        return None
    row = INCH_COUNTERBORE.get(_inch_parts(s)[0])
    return None if row is None else (row[0] * MM_PER_INCH, row[1] * MM_PER_INCH)


def counterbore_standard(size: str) -> str:
    return COUNTERBORE_STANDARD if is_metric(size) else INCH_COUNTERBORE_STANDARD


def countersink(size: str) -> Optional[Tuple[float, float]]:
    """(diameter in mm, angle) of the countersink for a countersunk socket head screw (ISO 10642, 90 deg;
    ASME B18.3 flat head, 82 deg), or None if the size has none."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam in ("metric", "metric_fine"):
        d = COUNTERSINK.get(_metric_base(s))
        return None if d is None else (d, COUNTERSINK_ANGLE)
    if fam != "unified":
        return None
    d = INCH_COUNTERSINK.get(_inch_parts(s)[0])
    return None if d is None else (d * MM_PER_INCH, INCH_COUNTERSINK_ANGLE)


def countersink_standard(size: str) -> str:
    return COUNTERSINK_STANDARD if is_metric(size) else INCH_COUNTERSINK_STANDARD


def thread_class(size: str, external: bool = False) -> str:
    """Default tolerance class: 6H / 6g (ISO 965-1), 2B / 2A (ASME B1.1), A for external G threads
    (ISO 228-1); '' for the other pipe threads, which have none."""
    fam = thread_family(size)
    if fam in ("metric", "metric_fine"):
        return EXTERNAL_THREAD_CLASS if external else INTERNAL_THREAD_CLASS
    if fam == "unified":
        return INCH_EXTERNAL_THREAD_CLASS if external else INCH_THREAD_CLASS
    if fam == "Tr":
        return TRAPEZOIDAL_CLASS[1 if external else 0]
    if fam == "ACME":
        return ACME_CLASS
    return "A" if fam == "G" and external else ""


MAX_STARTS = 4


def check_thread_options(size: str, left_hand: bool = False, starts: int = 1) -> None:
    """ValueError unless a thread of ``size`` can be left-hand / have ``starts`` starts: multi-start threads
    (1 to 4 starts) are metric, Unified, trapezoidal and ACME only; any thread can be left-hand."""
    s = normalize_size(size)
    if isinstance(starts, bool) or int(starts) != starts or not 1 <= starts <= MAX_STARTS:
        raise ValueError("starts must be a whole number from 1 to %d (got %r)" % (MAX_STARTS, starts))
    if starts > 1 and thread_family(s) not in ("metric", "metric_fine", "unified", "Tr", "ACME"):
        raise ValueError("%s is a pipe thread; multi-start threads are metric or Unified only (or Tr and ACME lead screws)" % s)


def thread_lead(size: str, starts: int = 1) -> float:
    """Axial advance per turn in mm: the pitch times the number of starts."""
    return pitch(size) * starts


def _multi_start(s: str, starts: int) -> str:
    """The size with its lead and pitch: 'M16xPh3P1.5' (ISO 965-1), '.2500-.0500P-.1000L (2 STARTS) UNC'
    (ASME B1.1)."""
    P = pitch(s)
    if thread_family(s) == "Tr":  # ISO 2903: Tr40x14(P7)
        return "Tr%sx%s(P%s)" % (_num(nominal_diameter(s)), _format_number(P * starts), _format_number(P))
    if thread_family(s) in ("unified", "ACME"):
        def dec(mm: float) -> str:
            text = ("%.4f" % (mm / MM_PER_INCH)).rstrip("0")
            text = text if len(text.split(".")[1]) >= 3 else "%.3f" % (mm / MM_PER_INCH)
            return text[1:] if text.startswith("0.") else text
        series = "ACME" if thread_family(s) == "ACME" else thread_series(s)
        return "%s-%sP-%sL (%d STARTS) %s" % (dec(nominal_diameter(s)), dec(P), dec(P * starts), starts, series)
    return "M%sxPh%sP%s" % (_num(nominal_diameter(s)), _num(P * starts), _num(P))


def thread_designation(size: str, external: bool = False, left_hand: bool = False, starts: int = 1) -> str:
    """Designation of the thread: 'M5-6H' (ISO, the coarse pitch is not written), 'M8x1-6H',
    '1/4-20 UNC-2B' (ASME B1.1), 'G1/4' (G1/4A external), 'Rc1/2', '1/4-18 NPT'. With ``external`` the
    class of a bolt: 'M5-6g', '1/4-20 UNC-2A'. Left-hand threads end in '-LH' ('M8-6H-LH',
    '1/4-20 UNC-2B-LH', 'G1/2-LH'); multi-start threads give lead and pitch ('M16xPh3P1.5-6H',
    '.2500-.0500P-.1000L (2 STARTS) UNC-2B')."""
    s = normalize_size(size)
    check_thread_options(s, left_hand, starts)
    cls = thread_class(s, external)
    base = _multi_start(s, starts) if starts > 1 else s
    if thread_family(s) == "Tr":  # ISO 2903: Tr40x7LH-7H
        return "%s%s-%s" % (base, "LH" if left_hand else "", cls)
    if not cls:
        text = base
    elif thread_family(s) == "G":
        text = base + cls
    else:
        text = "%s-%s" % (base, cls)
    return text + "-LH" if left_hand else text


def thread_label(size: str, left_hand: bool = False, starts: int = 1) -> str:
    """The thread as a drawing names it, without the class: 'M5', 'M8×1', '1/4-20 UNC', 'G1/4'; 'M8-LH',
    'M16×Ph3P1.5'."""
    s = normalize_size(size)
    check_thread_options(s, left_hand, starts)
    if starts > 1:
        text = _multi_start(s, starts)
        text = text.replace("x", "×", 1) if text.startswith(("M", "Tr")) else text
    else:
        text = s.replace("x", "×") if s in METRIC_FINE or s in TRAPEZOIDAL_SIZES else s
    if thread_family(s) == "Tr":
        return text + "LH" if left_hand else text
    return text + "-LH" if left_hand else text


def minor_diameter(size: str) -> Tuple[float, Optional[float]]:
    """(min, max) minor diameter in mm of the internal thread (tapped hole): ISO 965-1 6H, ISO 228-1 for G
    and Rp; for Unified threads the basic minor diameter and None (the 2B maximum is not tabulated here).
    Taper threads: at the gauge plane (the face), and None."""
    s = normalize_size(size)
    fam = thread_family(s)
    P = pitch(s)
    if fam in ("metric", "metric_fine"):
        d1 = nominal_diameter(s) - 1.082532 * P
        return round(d1, 3), round(d1 + METRIC_TD1_6[P], 3)
    if fam == "unified":
        return round(nominal_diameter(s) - 1.082532 * P, 3), None
    if fam in ("Tr", "ACME"):
        return tap_drill(s), None
    key = _pipe_parts(s)[1]
    if fam == "NPT":
        return round((_npt_e1(key) - 0.8 / NPT[key][0]) * MM_PER_INCH, 3), None
    tpi, _major, minor = BSP[key]
    if fam in ("G", "Rp"):
        return minor, round(minor + BSP_TD1[tpi], 3)
    return minor, None


def taper_bore_diameter(size: str) -> float:
    """Diameter in mm at the face of a taper pipe thread's bore (Rc, NPT): the minor diameter at the gauge
    plane. The bore narrows by 1/16 of its depth."""
    s = normalize_size(size)
    if thread_family(s) not in ("Rc", "NPT"):
        raise ValueError("%s is not an internal taper thread" % s)
    return minor_diameter(s)[0]


def gauge_length(size: str) -> Optional[float]:
    """Taper pipe threads: the basic gauge length in mm (ISO 7-1) or the hand-tight engagement L1 (NPT)."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam in ("Rc", "R"):
        return BSP_TAPER[_pipe_parts(s)[1]][0]
    if fam == "NPT":
        return round(NPT[_pipe_parts(s)[1]][3] * MM_PER_INCH, 3)
    return None


def thread_length(size: str) -> Optional[float]:
    """Taper pipe threads: the standard length of a full thread in mm, useful as the depth of a tapped
    hole (ISO 7-1 useful thread length; NPT effective thread length L2)."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam in ("Rc", "R"):
        return BSP_TAPER[_pipe_parts(s)[1]][1]
    if fam == "NPT":
        return round(NPT[_pipe_parts(s)[1]][4] * MM_PER_INCH, 3)
    return None


def pipe_outside_diameter(size: str) -> Optional[float]:
    """The outside diameter in mm of the pipe an external pipe thread is cut on (NPT: D; BSP: the major
    diameter); None for screw threads."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam not in PIPE_FAMILIES:
        return None
    key = _pipe_parts(s)[1]
    return round(NPT[key][1] * MM_PER_INCH, 3) if fam == "NPT" else BSP[key][1]


def thread_profile(size: str) -> Dict[str, float]:
    """The basic profile in mm, for modelling threads: major diameter D, pitch P, pitch diameter D2, minor
    diameter of the internal thread D1 and of the external thread d3, flank angle (60 or 55 degrees) and
    taper (0, or 1/16 on the diameter). Taper threads give the profile at the gauge plane.

    ISO 68-1 / ASME B1.1: D2 = D - 0.649519 P, D1 = D - 1.082532 P, d3 = D - 1.226869 P (ISO 965-1 root).
    Whitworth (ISO 228-1, ISO 7-1): D2 = D - 0.640327 P, D1 = d3 = D - 1.280654 P (the tabulated minor).
    Trapezoidal (ISO 2904, 30 deg) and ACME (ASME B1.5, 29 deg): D2 = D - 0.5 P, D1 = D - P, d3 = D - P - 2 ac,
    and the nut's major diameter ``major_internal`` = D + 2 ac (ac: crest clearance or half the allowance)."""
    s = normalize_size(size)
    fam = thread_family(s)
    P = pitch(s)
    D = nominal_diameter(s)
    if fam in ("metric", "metric_fine", "unified"):
        return {"major": D, "pitch": P, "pitch_diameter": D - 0.649519 * P, "minor_internal": D - 1.082532 * P,
                "minor_external": D - 1.226869 * P, "angle": 60.0, "taper": 0.0}
    if fam in ("Tr", "ACME"):
        c = trapezoidal_clearance(P) if fam == "Tr" else acme_allowance(P) / 2.0
        return {"major": D, "major_internal": D + 2 * c, "pitch": P, "pitch_diameter": D - 0.5 * P,
                "minor_internal": D - P, "minor_external": D - P - 2 * c, "angle": 30.0 if fam == "Tr" else 29.0,
                "taper": 0.0}
    if fam == "NPT":
        n = NPT[_pipe_parts(s)[1]][0]
        e1 = _npt_e1(_pipe_parts(s)[1]) * MM_PER_INCH
        h = 0.8 / n * MM_PER_INCH
        return {"major": e1 + h, "pitch": P, "pitch_diameter": e1, "minor_internal": e1 - h, "minor_external": e1 - h,
                "angle": 60.0, "taper": PIPE_TAPER}
    minor = BSP[_pipe_parts(s)[1]][2]
    return {"major": D, "pitch": P, "pitch_diameter": D - 0.640327 * P, "minor_internal": minor,
            "minor_external": minor, "angle": 55.0, "taper": PIPE_TAPER if fam in ("Rc", "R") else 0.0}


# Stock twist drills (the metric jobber series of DIN 338 / ISO 235 as commonly stocked): 0.1 mm steps
# from 0.5 to 13 mm, 0.5 mm steps to 20 mm. Larger holes are usually bored or helically milled, so no
# size is "non-standard" above MAX_DRILL.
MAX_DRILL = 20.0
STOCK_DRILLS: List[float] = [round(0.5 + 0.1 * i, 1) for i in range(126)] + [13.5 + 0.5 * i for i in range(14)]


def standard_hole(diameter: float, tol: float = 0.005) -> Optional[str]:
    """What a hole diameter is in the tables: 'M5 tap drill', 'M5 clearance (normal)', 'M5 counterbore',
    '5.5 mm drill', or None if it matches nothing (within ``tol`` mm)."""
    d = float(diameter)
    for size in SIZES:
        if abs(TAP_DRILL[size] - d) <= tol:
            return "%s tap drill" % size
    for size in SIZES:
        for fit, value in zip(FITS, CLEARANCE[size]):
            if abs(value - d) <= tol:
                return "%s clearance (%s)" % (size, fit)
    for size, (cb, _depth) in COUNTERBORE.items():
        if abs(cb - d) <= tol:
            return "%s counterbore" % size
    for x in STOCK_DRILLS:
        if abs(x - d) <= tol:
            return "%s mm drill" % _format_number(x)
    return None


def nearest_drills(diameter: float) -> List[float]:
    """The standard sizes just below and just above ``diameter`` (stock drills and tap drills)."""
    d = float(diameter)
    sizes = sorted(set(STOCK_DRILLS) | set(TAP_DRILL.values()))
    below = [x for x in sizes if x < d]
    above = [x for x in sizes if x > d]
    return ([below[-1]] if below else []) + ([above[0]] if above else [])


def freecad_thread_candidates(size: str) -> Tuple[List[str], List[str], bool]:
    """PartDesign::Hole ThreadType and ThreadSize values to try for a size, and whether ThreadSize matches
    by prefix ('M3' matches FreeCAD's 'M3x0.5'). FreeCAD's tables and names differ between releases; the
    hole tool sets the first values this FreeCAD offers and falls back to a plain hole otherwise."""
    s = normalize_size(size)
    fam = thread_family(s)
    if fam == "metric":
        return ["ISOMetricProfile"], [s], True
    if fam == "metric_fine":
        base, p = s.split("x")
        return ["ISOMetricFineProfile"], [s, "%sx%.1f" % (base, float(p)), "%sx%.2f" % (base, float(p))], False
    if fam == "unified":
        base, _tpi, series = _inch_parts(s)
        return [series], [base, base.replace(" ", "-")], False
    if fam in ("Tr", "ACME"):  # not in FreeCAD's hole tables: the hole is bored to D1 and the thread recorded
        return [], [s], False
    key = _pipe_parts(s)[1]
    sizes = [key, key.replace(" ", "-"), fam + key]
    types = {"G": ["BSP", "BSPP", "G"], "Rp": ["BSP", "BSPP", "Rp"], "Rc": ["BSPT", "Rc"], "NPT": ["NPT"]}.get(fam, [])
    return types, sizes, False


def freecad_thread(size: str) -> Tuple[str, str]:
    """(ThreadType, ThreadSize) of FreeCAD's PartDesign::Hole: ('ISOMetricProfile', 'M5'), ('UNC', '1/4'),
    ('UNF', '#10'). FreeCAD's metric sizes carry the pitch ('M5x0.8'): match them by prefix."""
    types, sizes, _prefix = freecad_thread_candidates(size)
    return (types[0] if types else "None"), sizes[0]


def from_freecad_thread(thread_type: str, thread_size: str) -> Optional[str]:
    """The designation for a PartDesign::Hole's ThreadType / ThreadSize: ('UNC', '1/4') -> '1/4-20 UNC'.
    None for types this module does not know."""
    t = str(thread_type or "")
    if t in INCH_TPI:
        tpi = INCH_TPI[t].get(str(thread_size or "").strip())
        return None if tpi is None else "%s-%d %s" % (str(thread_size).strip(), tpi, t)
    return None


# ----------------------------------------------------------------------
# ISO 286 limits and fits, ISO 2768 general tolerances
# ----------------------------------------------------------------------
#
# Sources:
#
# * Standard tolerance grades IT1 to IT16: ISO 286-1:2010, Table 1 (nominal sizes up to 500 mm).
# * Fundamental deviations: ISO 286-1:2010, Table 2 (shafts: upper deviation es for c to h, lower
#   deviation ei for k to s) and Table 3 (holes). Holes C to H mirror the shafts (EI = -es). For K, M
#   and N up to IT8 and P to S up to IT7, ES = -ei + delta, where delta = IT(n) - IT(n-1) of the size
#   range (ISO 286-1, 5.3.2.3 "special rule"); for sizes up to 3 mm delta is 0.
# * js / JS: +-IT/2 (ISO 286-1:2010, without the rounding of the 1988 edition).
# * The resulting limit deviations agree with ISO 286-2:2010 (for example 10 H7 = +0.015 / 0,
#   25 s6 = +0.048 / +0.035, 10 K7 = +0.005 / -0.010) and with FreeCAD TechDraw's own ISO 286 table
#   (TechDrawTools/TaskHoleShaftFit.py), which tests/freecad cross-checks.
# * General tolerances for linear sizes: ISO 2768-1:1989, Table 1 (classes f, m, c, v).

# Upper limits (inclusive) of the size ranges of ISO 286-1 Table 1: a size belongs to the first range
# whose limit it does not exceed ("over 3 up to and including 6").
IT_RANGES: List[float] = [3, 6, 10, 18, 30, 50, 80, 120, 180, 250, 315, 400, 500]

# grade: tolerance in micrometres per range of IT_RANGES - ISO 286-1 Table 1
IT_GRADES: Dict[int, List[float]] = {
    1: [0.8, 1, 1, 1.2, 1.5, 1.5, 2, 2.5, 3.5, 4.5, 6, 7, 8],
    2: [1.2, 1.5, 1.5, 2, 2.5, 2.5, 3, 4, 5, 7, 8, 9, 10],
    3: [2, 2.5, 2.5, 3, 4, 4, 5, 6, 8, 10, 12, 13, 15],
    4: [3, 4, 4, 5, 6, 7, 8, 10, 12, 14, 16, 18, 20],
    5: [4, 5, 6, 8, 9, 11, 13, 15, 18, 20, 23, 25, 27],
    6: [6, 8, 9, 11, 13, 16, 19, 22, 25, 29, 32, 36, 40],
    7: [10, 12, 15, 18, 21, 25, 30, 35, 40, 46, 52, 57, 63],
    8: [14, 18, 22, 27, 33, 39, 46, 54, 63, 72, 81, 89, 97],
    9: [25, 30, 36, 43, 52, 62, 74, 87, 100, 115, 130, 140, 155],
    10: [40, 48, 58, 70, 84, 100, 120, 140, 160, 185, 210, 230, 250],
    11: [60, 75, 90, 110, 130, 160, 190, 220, 250, 290, 320, 360, 400],
    12: [100, 120, 150, 180, 210, 250, 300, 350, 400, 460, 520, 570, 630],
    13: [140, 180, 220, 270, 330, 390, 460, 540, 630, 720, 810, 890, 970],
    14: [250, 300, 360, 430, 520, 620, 740, 870, 1000, 1150, 1300, 1400, 1550],
    15: [400, 480, 580, 700, 840, 1000, 1200, 1400, 1600, 1850, 2100, 2300, 2500],
    16: [600, 750, 900, 1100, 1300, 1600, 1900, 2200, 2500, 2900, 3200, 3600, 4000],
}

# Some fundamental deviations change within a range of Table 1 (r and s above 50 mm, c above 30 mm):
# these letters use the finer intermediate ranges of ISO 286-1 Tables 2 and 3.
FINE_RANGES: List[float] = [3, 6, 10, 14, 18, 24, 30, 40, 50, 65, 80, 100, 120, 140, 160, 180, 200, 225, 250, 280,
                            315, 355, 400, 450, 500]

# shaft letter: fundamental deviation in micrometres (es for c-h, ei for k-s), per range - ISO 286-1 Table 2
SHAFT_DEVIATIONS: Dict[str, List[float]] = {  # IT_RANGES
    "d": [-20, -30, -40, -50, -65, -80, -100, -120, -145, -170, -190, -210, -230],
    "e": [-14, -20, -25, -32, -40, -50, -60, -72, -85, -100, -110, -125, -135],
    "f": [-6, -10, -13, -16, -20, -25, -30, -36, -43, -50, -56, -62, -68],
    "g": [-2, -4, -5, -6, -7, -9, -10, -12, -14, -15, -17, -18, -20],
    "h": [0] * 13,
    "k": [0, 1, 1, 1, 2, 2, 2, 3, 3, 4, 4, 4, 5],  # IT4 to IT7; 0 for coarser and finer grades
    "m": [2, 4, 6, 7, 8, 9, 11, 13, 15, 17, 20, 21, 23],
    "n": [4, 8, 10, 12, 15, 17, 20, 23, 27, 31, 34, 37, 40],
    "p": [6, 12, 15, 18, 22, 26, 32, 37, 43, 50, 56, 62, 68],
}
SHAFT_DEVIATIONS_FINE: Dict[str, List[float]] = {  # FINE_RANGES
    "c": [-60, -70, -80, -95, -95, -110, -110, -120, -130, -140, -150, -170, -180, -200, -210, -230, -240, -260,
          -280, -300, -330, -360, -400, -440, -480],
    "r": [10, 15, 19, 23, 23, 28, 28, 34, 34, 41, 43, 51, 54, 63, 65, 68, 77, 80, 84, 94, 98, 108, 114, 126, 132],
    "s": [14, 19, 23, 28, 28, 35, 35, 43, 43, 53, 59, 71, 79, 92, 100, 108, 122, 130, 140, 158, 170, 190, 208, 232,
          252],
}
FIT_LETTERS = sorted(SHAFT_DEVIATIONS) + sorted(SHAFT_DEVIATIONS_FINE) + ["js"]

# ISO 2768-1 Table 1: (upper size limit of the range, {class: permissible deviation +-mm}); sizes from 0.5 mm
GENERAL_TOLERANCES: List[Tuple[float, Dict[str, Optional[float]]]] = [
    (3, {"f": 0.05, "m": 0.1, "c": 0.2, "v": None}),
    (6, {"f": 0.05, "m": 0.1, "c": 0.3, "v": 0.5}),
    (30, {"f": 0.1, "m": 0.2, "c": 0.5, "v": 1.0}),
    (120, {"f": 0.15, "m": 0.3, "c": 0.8, "v": 1.5}),
    (400, {"f": 0.2, "m": 0.5, "c": 1.2, "v": 2.5}),
    (1000, {"f": 0.3, "m": 0.8, "c": 2.0, "v": 4.0}),
    (2000, {"f": 0.5, "m": 1.2, "c": 3.0, "v": 6.0}),
    (4000, {"f": None, "m": 2.0, "c": 4.0, "v": 8.0}),
]
GENERAL_TOLERANCE_CLASSES = {"f": "fine", "m": "medium", "c": "coarse", "v": "very coarse"}


def _range_index(size: float, limits: List[float]) -> int:
    if not 0 < size <= limits[-1]:
        raise ValueError("ISO 286 covers nominal sizes above 0 up to %g mm, not %s mm" % (limits[-1], _format_number(size)))
    for i, limit in enumerate(limits):
        if size <= limit + 1e-9:
            return i
    return len(limits) - 1  # pragma: no cover


def it_tolerance(grade: int, size: float) -> float:
    """Standard tolerance ITgrade for a nominal size, in micrometres (ISO 286-1 Table 1)."""
    if grade not in IT_GRADES:
        raise ValueError("tolerance grade IT%s is not covered; use IT1 to IT16" % grade)
    return IT_GRADES[grade][_range_index(size, IT_RANGES)]


def parse_fit(text: str) -> Tuple[str, int]:
    """'H7' -> ('H', 7), 'g6' -> ('g', 6), 'JS9' -> ('JS', 9). Raises ValueError for unknown classes."""
    s = str(text or "").strip().replace(" ", "")
    letters = s.rstrip("0123456789")
    digits = s[len(letters):]
    if not letters or not digits or letters.lower() not in FIT_LETTERS or not (letters.isupper() or letters.islower()):
        raise ValueError("unknown tolerance class %r; use a hole class such as H7, G7, K7, N7, P7 or a shaft class "
                         "such as g6, h6, k6, p6 (letters %s)" % (text, ", ".join(FIT_LETTERS)))
    if letters.lower() == "js":
        letters = "JS" if letters[0].isupper() else "js"
    return letters, int(digits)


def _shaft_deviation(letter: str, size: float) -> float:
    if letter in SHAFT_DEVIATIONS_FINE:
        return SHAFT_DEVIATIONS_FINE[letter][_range_index(size, FINE_RANGES)]
    return SHAFT_DEVIATIONS[letter][_range_index(size, IT_RANGES)]


def fit_deviations(size: float, fit: str) -> Tuple[float, float]:
    """(upper, lower) limit deviations in millimetres of a size with tolerance class ``fit`` (ISO 286).

    Upper case letters are holes (H7), lower case shafts (h6). Covered: holes C D E F G H JS K M N P R S
    and shafts c d e f g h js k m n p r s, grades IT1 to IT16 (K up to IT8), sizes up to 500 mm.
    """
    letters, grade = parse_fit(fit)
    it = it_tolerance(grade, size)
    hole = letters[0].isupper()
    low = letters.lower()
    if low == "js":
        upper, lower = it / 2.0, -it / 2.0
    elif not hole:
        if low in ("c", "d", "e", "f", "g", "h"):
            upper = _shaft_deviation(low, size)
            lower = upper - it
        else:
            ei = _shaft_deviation(low, size)
            if low == "k" and not 4 <= grade <= 7:
                ei = 0.0
            lower, upper = ei, ei + it
    else:
        if low in ("c", "d", "e", "f", "g", "h"):
            lower = -_shaft_deviation(low, size)
            upper = lower + it
        else:
            if low == "k" and grade > 8:
                raise ValueError("ISO 286 defines K only up to K8")
            # delta = IT(n) - IT(n-1), defined for IT3 to IT8; 0 up to 3 mm (ISO 286-1 Table 3)
            delta = it - it_tolerance(grade - 1, size) if size > 3 and 3 <= grade <= 8 else 0.0
            ei = _shaft_deviation(low, size)
            if low == "k":
                upper = 0.0 if size <= 3 else -ei + delta
            elif low == "m":
                upper = -ei + (delta if grade <= 8 else 0.0)
            elif low == "n":
                upper = -ei + delta if grade <= 8 or size <= 3 else 0.0
            else:  # p, r, s
                upper = -ei + (delta if grade <= 7 else 0.0)
            lower = upper - it
    return round(upper / 1000.0, 6), round(lower / 1000.0, 6)


def parse_general_tolerance(text: str) -> Optional[Tuple[str, str]]:
    """'ISO 2768-m' or 'ISO 2768-mK' -> ('m', 'K'); None if the text names no ISO 2768 class."""
    s = str(text or "").replace(" ", "").upper()
    if not s.startswith("ISO2768-") and not s.startswith("ISO2768"):
        return None
    rest = s[len("ISO2768"):].lstrip("-")
    if not rest or rest[0].lower() not in GENERAL_TOLERANCE_CLASSES:
        return None
    geo = rest[1:]
    if geo and geo not in ("H", "K", "L"):
        return None
    return rest[0].lower(), geo


def general_tolerance(size: float, cls: str = "m") -> Optional[float]:
    """Permissible deviation (+-mm) of a linear size under ISO 2768-1 class f, m, c or v; None if the
    class gives none for that size (below 0.5 mm, or f above 2000 mm, v below 3 mm)."""
    c = str(cls).strip().lower()
    if c not in GENERAL_TOLERANCE_CLASSES:
        raise ValueError("unknown ISO 2768-1 class %r; use f, m, c or v" % cls)
    if size < 0.5:
        return None
    for limit, values in GENERAL_TOLERANCES:
        if size <= limit + 1e-9:
            return values[c]
    return None
