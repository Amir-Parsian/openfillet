"""Feeds and speeds: spindle speed, feed rate, plunge rate, depth of cut and stepover for an end mill
or a drill in a workpiece material.

The numbers are starting values for hobby and prosumer machines (CNC routers, benchtop mills): the
low end of the ranges published in the speeds-and-feeds tables of Machinery's Handbook (cutting speeds
for end milling and drilling, by material and tool material) and in tool makers' chip-load charts for
2-3 flute end mills and router bits (Harvey Tool / Helical, Onsrud, Amana). A rigid mill can go faster;
a light router may need less. The tool result says so, and every value can be overridden.

    rpm  = cutting speed (m/min) x 1000 / (pi x tool diameter)       capped at the spindle's maximum
    feed = rpm x flutes x chip load per tooth                         chip load scales with diameter
"""

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

SOURCES = ("Machinery's Handbook (Industrial Press), speeds and feeds tables for end milling and drilling; "
           "end mill and router bit chip-load charts by Harvey Tool, Onsrud and Amana Tool. Low end of "
           "their ranges, for light machines.")

REFERENCE_DIAMETER = 6.0  # mm: chip loads below are for this diameter


@dataclass(frozen=True)
class Cutting:
    """Cutting data for one workpiece material group."""

    key: str
    name: str
    speed_carbide: float  # cutting speed, m/min
    speed_hss: float
    chip_load: float  # mm per tooth for a 6 mm carbide end mill
    depth_ratio: float  # depth of cut per pass, x tool diameter (slotting and profiling)
    stepover: float  # pocket stepover, x tool diameter
    drill_feed: float  # mm per revolution for a 6 mm drill
    aliases: Tuple[str, ...] = ()
    coolant: str = ""


MATERIALS: Tuple[Cutting, ...] = (
    Cutting("aluminium", "Aluminium alloys", 200, 60, 0.04, 0.25, 0.4, 0.10,
            ("aluminum", "alu", "al", "6061", "6082", "7075", "5083"), "mist or air blast, and lubricant"),
    Cutting("steel", "Carbon and structural steel", 100, 25, 0.03, 0.15, 0.4, 0.08,
            ("mild steel", "carbon steel", "s235", "s355", "1018", "1045", "c45"), "flood or mist"),
    Cutting("stainless", "Stainless steel", 60, 15, 0.025, 0.1, 0.35, 0.06,
            ("stainless steel", "inox", "304", "316"), "flood"),
    Cutting("cast_iron", "Cast iron", 90, 20, 0.03, 0.15, 0.4, 0.10, ("cast iron", "grey iron", "gjl"), "dry, with chip extraction"),
    Cutting("titanium", "Titanium alloys", 40, 10, 0.02, 0.08, 0.3, 0.05, ("ti", "ti-6al-4v", "grade 5"), "flood"),
    Cutting("brass", "Brass and bronze", 150, 60, 0.04, 0.3, 0.45, 0.12, ("bronze", "c36000"), "dry"),
    Cutting("copper", "Copper", 120, 40, 0.03, 0.2, 0.4, 0.08, ("cu",), "mist"),
    Cutting("plastic", "Plastics (acrylic, POM, HDPE, PVC, nylon, polycarbonate)", 250, 150, 0.08, 0.5, 0.45, 0.15,
            ("acrylic", "pmma", "pom", "acetal", "delrin", "hdpe", "pvc", "nylon", "pa", "polycarbonate", "pc",
             "abs", "petg", "pla", "asa", "peek", "ptfe"), "air blast (keeps chips from melting back)"),
    Cutting("hardwood", "Hardwood (oak, beech, maple, walnut)", 450, 250, 0.10, 0.75, 0.45, 0.2,
            ("oak", "beech", "maple", "walnut", "ash", "cherry"), "dust extraction"),
    Cutting("softwood", "Softwood (pine, spruce)", 550, 300, 0.12, 1.0, 0.45, 0.25,
            ("pine", "spruce", "fir", "balsa", "wood"), "dust extraction"),
    Cutting("sheet_wood", "MDF and plywood", 500, 300, 0.12, 1.0, 0.45, 0.25,
            ("mdf", "plywood", "ply", "hdf", "particle board", "chipboard"), "dust extraction"),
)

# cutting speeds for HSS machine taps, m/min: cautious starting values for rigid tapping. A tap is fed by its
# own thread and has to stop and turn round at the bottom, so it runs far slower than a drill. Wood is not here
TAP_SPEED = {"aluminium": 15, "steel": 8, "stainless": 4, "cast_iron": 8, "titanium": 3, "brass": 15, "copper": 8,
             "plastic": 10}
TAP_MAX_RPM = 1000  # above this small spindles are late in turning round

FACE_STEPOVER = 0.6  # x a face mill's diameter: wide enough to be quick, with the edge still entering at a good angle
FACE_DEPTH = 2.0  # mm, the deepest pass of a face mill

TOOL_MATERIALS = ("carbide", "hss")
# the project's material categories (tools/material_library.py) -> a group here. The other categories have
# no cutting data: nickel alloys, magnesium (its chips burn), zinc, lead, tungsten, magnets, rubber,
# laminates (abrasive, they need their own cutters), glass, ceramics and concrete.
CATEGORY = {"aluminium": "aluminium", "steel": "steel", "stainless steel": "stainless", "cast iron": "cast_iron",
            "titanium": "titanium", "copper alloy": "brass", "plastic": "plastic"}


def find(name: str) -> Optional[Cutting]:
    """The material group for a name: a key, a name, an alias or a word of one ('Aluminium 6061-T6')."""
    low = (name or "").strip().lower().replace("_", " ")
    if not low:
        return None
    for m in MATERIALS:
        if low in (m.key.replace("_", " "), m.name.lower()) or low in m.aliases:
            return m
    words = [w.strip("()") for w in low.replace("-", " ").replace("/", " ").replace(",", " ").split()]
    if "stainless" in words or "inox" in words:  # 'Stainless steel 304', not 'steel'
        return MATERIALS[2]
    if "cast" in words and "iron" in words:
        return MATERIALS[3]
    for w in words:
        for m in MATERIALS:
            if w == m.key or w in m.aliases:
                return m
    return None


def for_material(category: str, name: str) -> Optional[Cutting]:
    """The group for one of the project's materials: by its category, and by its name where a category
    spans several groups (copper or brass and bronze; hardwood, softwood or boards). None without data."""
    if category == "wood":
        return find(name)
    if category == "copper alloy" and "copper" in name.lower().split():
        return find("copper")
    key = CATEGORY.get(category)
    return find(key) if key else None


def names() -> List[str]:
    return [m.key for m in MATERIALS]


@dataclass
class Speeds:
    rpm: int
    feed: float  # mm/min
    plunge: float  # mm/min
    chip_load: float  # mm per tooth actually used
    depth_per_pass: float  # mm
    stepover: float  # mm
    notes: List[str]

    def as_dict(self) -> Dict[str, object]:
        return {"rpm": self.rpm, "feed_mm_min": round(self.feed), "plunge_mm_min": round(self.plunge),
                "chip_load_mm": round(self.chip_load, 4), "depth_per_pass_mm": round(self.depth_per_pass, 3),
                "stepover_mm": round(self.stepover, 3)}


def _chip_load(m: Cutting, diameter: float, tool_material: str) -> float:
    # chip load grows about linearly with diameter for small end mills; limit the scaling outside 1-16 mm
    scale = min(max(diameter, 1.0), 16.0) / REFERENCE_DIAMETER
    load = m.chip_load * scale
    return load * (0.8 if tool_material == "hss" else 1.0)


def _rpm(m: Cutting, diameter: float, tool_material: str, max_rpm: float, min_rpm: float,
         notes: List[str]) -> float:
    speed = m.speed_hss if tool_material == "hss" else m.speed_carbide
    rpm = speed * 1000.0 / (math.pi * diameter)
    if max_rpm and rpm > max_rpm:
        notes.append("%s calls for %d rpm with a %s mm tool; the spindle's maximum of %d rpm is used, with the "
                     "feed lowered to keep the chip load" % (m.name, round(rpm), _num(diameter), max_rpm))
        rpm = max_rpm
    if min_rpm and rpm < min_rpm:
        notes.append("%s calls for %d rpm with a %s mm tool, below the spindle's minimum of %d rpm: the cutting "
                     "speed is too high for this material (heat, tool wear); use a larger tool or a mill with a "
                     "slower spindle" % (m.name, round(rpm), _num(diameter), min_rpm))
        rpm = min_rpm
    return rpm


def end_mill(material: str, diameter: float, flutes: int = 2, tool_material: str = "carbide",
             max_rpm: float = 24000, min_rpm: float = 0) -> Speeds:
    """Cutting data for an end mill (slotting, pocketing, profiling)."""
    m = _material(material)
    _check(diameter, flutes, tool_material)
    notes: List[str] = []
    rpm = _rpm(m, diameter, tool_material, max_rpm, min_rpm, notes)
    load = _chip_load(m, diameter, tool_material)
    feed = rpm * flutes * load
    return Speeds(int(round(rpm)), feed, feed / 3.0, load, m.depth_ratio * diameter, m.stepover * diameter, notes)


def face_mill(material: str, diameter: float, flutes: int = 4, max_rpm: float = 24000, min_rpm: float = 0) -> Speeds:
    """Cutting data for a face mill or surfacing bit with carbide edges: shallow passes, FACE_STEPOVER of its
    diameter wide. The depth is that of a 6 mm end mill: across such a width a light spindle has no power for more."""
    sp = end_mill(material, diameter, flutes, "carbide", max_rpm, min_rpm)
    sp.depth_per_pass = min(sp.depth_per_pass, _material(material).depth_ratio * REFERENCE_DIAMETER, FACE_DEPTH)
    sp.stepover = FACE_STEPOVER * diameter
    return sp


def drill(material: str, diameter: float, tool_material: str = "hss", max_rpm: float = 24000,
          min_rpm: float = 0) -> Speeds:
    """Cutting data for a twist drill: feed per revolution scales with diameter. Drills are HSS unless
    said otherwise; depth_per_pass is the peck depth (one diameter in metals, none in wood and plastic)."""
    m = _material(material)
    _check(diameter, 2, tool_material)
    notes: List[str] = []
    rpm = _rpm(m, diameter, tool_material, max_rpm, min_rpm, notes)
    per_rev = m.drill_feed * min(max(diameter, 1.0), 16.0) / REFERENCE_DIAMETER
    feed = rpm * per_rev
    peck = diameter if m.key not in ("plastic", "hardwood", "softwood", "sheet_wood") else 0.0
    return Speeds(int(round(rpm)), feed, feed, per_rev / 2.0, peck, 0.0, notes)


def tap(material: str, diameter: float, pitch: float, tpi: Optional[float] = None, max_rpm: float = 24000,
        min_rpm: float = 0, max_feed: Optional[float] = None) -> Speeds:
    """Speed and feed for a tap (single start, so its lead is the pitch). The feed is exactly speed x pitch, so the
    speed is one that gives a feed with few decimals: a multiple of 20 rpm, or of the threads per inch."""
    m = _material(material)
    _check(diameter, 1, "hss")
    if pitch <= 0:
        raise ValueError("a thread's pitch must be positive")
    if m.key not in TAP_SPEED:
        raise ValueError("there are no tapping speeds for %s; use threaded inserts, or tap by hand" % m.name.lower())
    step = 20 if not tpi else int(round(tpi)) if abs(tpi - round(tpi)) < 1e-9 else int(round(2 * tpi))
    wanted = TAP_SPEED[m.key] * 1000.0 / (math.pi * diameter)
    highest = min(wanted, TAP_MAX_RPM, max_rpm or TAP_MAX_RPM, max_feed / pitch if max_feed else TAP_MAX_RPM)
    rpm = max(1, int(highest // step)) * step
    notes: List[str] = []
    if min_rpm and rpm < min_rpm:
        slowest = int(math.ceil(min_rpm / step)) * step
        if slowest > 1.5 * highest:
            raise ValueError("a %s mm tap in %s runs at about %d rpm, and the spindle turns no slower than %d rpm: "
                             "thread mill the holes, or tap them by hand" % (_num(diameter), m.name.lower(), rpm, min_rpm))
        notes.append("the %s mm tap runs at %d rpm, the slowest the spindle turns, not %d" % (_num(diameter), slowest, rpm))
        rpm = slowest
    return Speeds(rpm, rpm * pitch, rpm * pitch, 0.0, 0.0, 0.0, notes)


def _material(name: str) -> Cutting:
    m = find(name)
    if m is None:
        raise ValueError("unknown workpiece material %r; use one of %s" % (name, ", ".join(names())))
    return m


def _check(diameter: float, flutes: int, tool_material: str) -> None:
    if not diameter or diameter <= 0:
        raise ValueError("the tool diameter must be positive")
    if flutes < 1:
        raise ValueError("a tool has at least one flute")
    if tool_material not in TOOL_MATERIALS:
        raise ValueError("tool material must be one of %s" % ", ".join(TOOL_MATERIALS))


def _num(v: float) -> str:
    return ("%.3f" % v).rstrip("0").rstrip(".")
