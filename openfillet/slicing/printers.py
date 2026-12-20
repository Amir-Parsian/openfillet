"""Common 3D printers and filaments: build volumes, densities and prices.

``slice_for_print`` reads a printer's bed from the slicer's own profile when a slicer is installed; this
table is what it (and ``check_printability``'s ``printer`` option) uses otherwise, and how a printer the
user names in their own words ("Bambu P1S", "neptune 4 plus") is found. Sizes are the printable area and
height the makers publish, in millimetres.
"""

from __future__ import annotations

import re
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple


class Printer(NamedTuple):
    key: str
    name: str
    volume: Tuple[float, float, float]  # x, y, z in mm
    aliases: Tuple[str, ...] = ()
    nozzle: float = 0.4


PRINTERS: Tuple[Printer, ...] = (
    Printer("prusa-mk4", "Prusa MK4 / MK4S", (250, 210, 220), ("Original Prusa MK4", "MK4", "MK4S", "MK4IS")),
    Printer("prusa-mk3", "Prusa MK3S", (250, 210, 210), ("Original Prusa i3 MK3S", "MK3", "MK3S", "MK3S+")),
    Printer("prusa-core-one", "Prusa Core One", (250, 220, 270), ("Core One", "CORE One", "COREONE")),
    Printer("prusa-mini", "Prusa MINI", (180, 180, 180), ("Original Prusa MINI", "MINI", "MINI+")),
    Printer("prusa-xl", "Prusa XL", (360, 360, 360), ("Original Prusa XL",)),
    Printer("bambu-x1", "Bambu Lab X1 / X1C / X1E", (256, 256, 256), ("Bambu Lab X1 Carbon", "X1", "X1C", "X1E")),
    Printer("bambu-p1s", "Bambu Lab P1S / P1P", (256, 256, 256), ("Bambu Lab P1S", "Bambu Lab P1P", "P1S", "P1P")),
    Printer("bambu-a1", "Bambu Lab A1", (256, 256, 256), ("A1",)),
    Printer("bambu-a1-mini", "Bambu Lab A1 mini", (180, 180, 180), ("A1 mini",)),
    Printer("elegoo-neptune-4", "Elegoo Neptune 4 / 4 Pro", (225, 225, 265), ("Neptune 4", "Neptune 4 Pro", "N4")),
    Printer("elegoo-neptune-4-plus", "Elegoo Neptune 4 Plus", (320, 320, 385), ("Neptune 4 Plus", "N4 Plus")),
    Printer("elegoo-neptune-4-max", "Elegoo Neptune 4 Max", (420, 420, 480), ("Neptune 4 Max", "N4 Max")),
    Printer("creality-ender-3-v3", "Creality Ender-3 V3", (220, 220, 250), ("Ender 3 V3", "Ender-3 V3", "Ender3 V3")),
    Printer("creality-ender-3-v3-se", "Creality Ender-3 V3 SE", (220, 220, 250), ("Ender 3 V3 SE", "Ender-3 V3 SE")),
    Printer("creality-ender-3-v3-ke", "Creality Ender-3 V3 KE", (220, 220, 240), ("Ender 3 V3 KE", "Ender-3 V3 KE")),
    Printer("creality-ender-3", "Creality Ender-3 / V2 / S1", (220, 220, 250), ("Ender 3", "Ender-3", "Ender 3 V2",
                                                                               "Ender 3 S1", "Ender 3 Pro")),
    Printer("creality-k1", "Creality K1 / K1C", (220, 220, 250), ("K1", "K1C")),
    Printer("creality-k1-max", "Creality K1 Max", (300, 300, 300), ("K1 Max",)),
    Printer("voron-0", "Voron 0", (120, 120, 120), ("Voron V0", "Voron 0.2")),
    Printer("voron-2.4-250", "Voron 2.4 250", (250, 250, 230), ("Voron 2.4 250mm", "Voron v2 250", "Voron Trident 250")),
    Printer("voron-2.4-300", "Voron 2.4 300", (300, 300, 280), ("Voron 2.4", "Voron 2.4 300mm", "Voron v2 300",
                                                                 "Voron Trident 300", "Voron Trident")),
    Printer("voron-2.4-350", "Voron 2.4 350", (350, 350, 330), ("Voron 2.4 350mm", "Voron v2 350", "Voron Trident 350")),
)


class Filament(NamedTuple):
    key: str  # also the slicers' filament_type (PrusaSlicer's FLEX is TPU here)
    name: str
    density: float  # g/cm^3
    price: float  # per kg, a typical retail price (in whatever currency the user thinks in)
    aliases: Tuple[str, ...] = ()


FILAMENTS: Tuple[Filament, ...] = (
    Filament("PLA", "PLA", 1.24, 20.0, ("polylactic acid", "pla+", "pla plus")),
    Filament("PETG", "PETG", 1.27, 22.0, ("pet-g", "pet")),
    Filament("ABS", "ABS", 1.04, 22.0, ()),
    Filament("ASA", "ASA", 1.07, 28.0, ()),
    Filament("TPU", "TPU (flexible)", 1.21, 35.0, ("flex", "flexible", "tpe", "ninjaflex")),
    Filament("PA", "Nylon (PA)", 1.14, 45.0, ("nylon", "pa6", "pa12", "pa11", "polyamide", "nylon pa12")),
    Filament("PC", "Polycarbonate (PC)", 1.20, 35.0, ("polycarbonate",)),
)

FILAMENT_DIAMETER = 1.75  # mm


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9.+]+", " ", (text or "").lower()).strip()


def tokens(text: str) -> List[str]:
    """Lower-case words and numbers of a printer or profile name; 'Ender-3' and 'ender 3' read alike,
    and so do 'X1C' and 'X1 Carbon'."""
    out = []
    for t in _norm(text).replace("+", " plus ").split():
        out.extend(p for p in re.split(r"(?<=[a-z])(?=\d)", t) if p)  # 'ender3' -> 'ender', '3'
    return out


def _score(query: Sequence[str], name: Sequence[str]) -> Optional[float]:
    """How well a printer name matches: every query word must be in it; fewer extra words is better."""
    have = list(name)
    for t in query:
        if t in have:
            have.remove(t)
        else:
            return None
    return float(len(have))


def find_printer(text: str) -> Optional[Printer]:
    """The printer of the table a name means, or None. Exact names and aliases first, then the entry
    whose name holds every word of ``text`` with the fewest other words."""
    if not text:
        return None
    want = tokens(text)
    for p in PRINTERS:
        if any(tokens(n) == want for n in (p.key.replace("-", " "), p.name) + p.aliases):
            return p
    best: Optional[Tuple[float, int, Printer]] = None
    for i, p in enumerate(PRINTERS):
        for n in (p.name,) + p.aliases:
            s = _score(want, tokens(n))
            if s is not None and (best is None or (s, i) < best[:2]):
                best = (s, i, p)
    return best[2] if best else None


def printer_names() -> List[str]:
    return [p.name for p in PRINTERS]


def find_filament(text: Optional[str]) -> Optional[Filament]:
    """The filament a material name means ('PLA', 'petg', 'Nylon PA12', 'TPU 95A'), or None."""
    if not text:
        return None
    norm = _norm(text)
    words = norm.split()
    for f in FILAMENTS:
        if norm == f.key.lower() or norm in f.aliases or norm == _norm(f.name):
            return f
    for f in FILAMENTS:
        keys = [f.key.lower()] + [a for a in f.aliases if " " not in a]
        if any(k in words for k in keys):
            return f
    for f in FILAMENTS:  # 'Prusament PETG Tungsten', 'Generic PLA @PG'
        if f.key.lower() in norm:
            return f
    return None


def filament_names() -> List[str]:
    return [f.key for f in FILAMENTS]


def bed_from_shape(bed_shape: str) -> Optional[Tuple[float, float]]:
    """Width and depth of a slicer's bed outline: PrusaSlicer's ``bed_shape`` ('0x0,250x0,250x210,0x210')
    or OrcaSlicer's ``printable_area`` (a list of the same points)."""
    pts: List[Tuple[float, float]] = []
    items = bed_shape if isinstance(bed_shape, (list, tuple)) else str(bed_shape or "").split(",")
    for item in items:
        m = re.match(r"^\s*(-?[\d.]+)\s*x\s*(-?[\d.]+)\s*$", str(item))
        if m:
            pts.append((float(m.group(1)), float(m.group(2))))
    if len(pts) < 3:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    w, d = max(xs) - min(xs), max(ys) - min(ys)
    return (w, d) if w > 0 and d > 0 else None


DEFAULTS: Dict[str, float] = {"layer_height": 0.2, "infill": 15.0}
