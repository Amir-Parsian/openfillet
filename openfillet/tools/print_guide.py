"""Design rules for 3D printing: what makes a part print well, as numbers for a process, a material and
a nozzle.

Three things live here, without FreeCAD:

* :data:`MATERIALS`: how the common filaments print (temperatures, enclosure, how much they warp);
* :func:`numbers`: the design values a part is modelled with (thinnest wall, how much larger to model
  a hole, the gap between mating parts, the steepest overhang, the layer heights a nozzle prints);
* :func:`rules`: the same knowledge as short sentences by topic, and :func:`settings`: the slicer
  settings that suit a goal (a balanced, fast, strong or fine print).

``print_guidelines`` returns them to the model before it designs a part for printing, and
:mod:`openfillet.tools.print_plan` uses the same numbers to plan a print, so a rule is written once.
The rules are common practice from printer makers' and universities' design guides (listed in
``docs/print-design.md``); they are starting values, and a test print of a critical fit settles it.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

from ..slicing import printers

PROCESSES = ("FDM", "SLA")
GOALS = ("balanced", "fast", "strong", "fine")
TOPICS = ("walls", "overhangs", "holes", "fits", "fasteners", "first_layer", "warping", "strength",
          "time_and_material", "material")

LINE_WIDTH_FACTOR = 1.125  # extrusion width of a nozzle, as the slicers and slicing/results.py assume
DEFAULT_NOZZLE = 0.4
DEFAULT_MATERIAL = "PLA"

NOTE = ("Common practice and starting values, not guarantees: printers, filaments and settings differ. "
        "Print a small test piece of a critical fit before the whole part.")


class Traits(NamedTuple):
    """How a filament prints."""

    key: str  # as in slicing.printers.FILAMENTS
    nozzle_temp: Tuple[int, int]  # °C
    bed_temp: Tuple[int, int]  # °C
    enclosure: bool  # needs an enclosed, warm printer
    warp: int  # 0 none ... 3 shrinks a lot and lifts corners
    cooling: str  # part cooling fan
    dry: str  # when to dry it
    softens: str  # where a part loses its stiffness
    brim: float  # brim width in mm when the part needs one
    notes: str


MATERIALS: Tuple[Traits, ...] = (
    Traits("PLA", (190, 220), (50, 60), False, 1, "full", "rarely needed", "above about 55 °C", 5.0,
           "The easiest to print and the stiffest of the common filaments, with the cleanest overhangs and "
           "bridges; brittle, creeps under a steady load and softens in a hot car."),
    Traits("PETG", (230, 250), (70, 85), False, 1, "30 to 50 %", "when it strings or pops (65 °C for 6 h)",
           "above about 70 °C", 5.0,
           "Tough, a little flexible, and bonds well between layers; strings, bridges worse than PLA, and "
           "sticks very hard to smooth PEI (use a textured sheet)."),
    Traits("ABS", (240, 260), (95, 110), True, 3, "off or low", "when it pops (65 °C for 4 h)",
           "above about 95 °C", 8.0,
           "Heat resistant and easy to sand; shrinks as it cools, so it warps and splits between layers "
           "without an enclosure. Ventilate: it smells and gives off fumes."),
    Traits("ASA", (240, 260), (95, 110), True, 3, "off or low", "when it pops (65 °C for 4 h)",
           "above about 95 °C", 8.0,
           "Prints like ABS and withstands sunlight: the choice for parts that live outdoors."),
    Traits("TPU", (220, 240), (40, 60), False, 0, "50 to 100 %", "always: it absorbs moisture", "stays flexible", 0.0,
           "Rubber-like. Print slowly (20 to 40 mm/s) with little retraction; supports are hard to remove, "
           "so design them out. Wall count and infill set how soft the part is."),
    Traits("PA", (250, 280), (70, 100), True, 3, "off or low",
           "always, and print from a dry box (80 °C for 8 to 12 h)", "depends on the grade", 8.0,
           "Nylon: tough, wear resistant and slippery, for gears, hinges and clips; warps, and absorbs "
           "moisture within hours."),
    Traits("PC", (260, 300), (100, 115), True, 3, "off or low", "always (80 °C or more for 6 h)",
           "above about 110 °C", 8.0,
           "The strongest and most heat resistant of these; needs a hot enclosure and an all-metal hot end."),
)


def material(name: Optional[str]) -> Optional[Traits]:
    """The traits of the filament a name means ('petg', 'Nylon PA12', 'Prusament PLA'), or None."""
    fil = printers.find_filament(name)
    if fil is None:
        return None
    for t in MATERIALS:
        if t.key == fil.key:
            return t
    return None


def material_info(t: Traits) -> Dict[str, Any]:
    return {"material": t.key, "nozzle_temperature_c": list(t.nozzle_temp), "bed_temperature_c": list(t.bed_temp),
            "enclosure": t.enclosure, "warping": ("none", "low", "moderate", "high")[t.warp], "part_cooling": t.cooling,
            "drying": t.dry, "softens": t.softens, "notes": t.notes}


# ----------------------------------------------------------------------
# numbers
# ----------------------------------------------------------------------

def _r(x: float, nd: int = 2) -> float:
    return round(x + 1e-9, nd)


def _n(x: float) -> str:
    return ("%.2f" % x).rstrip("0").rstrip(".")


def line_width(nozzle: float = DEFAULT_NOZZLE) -> float:
    return _r(nozzle * LINE_WIDTH_FACTOR)


def layer_heights(nozzle: float = DEFAULT_NOZZLE) -> Dict[str, float]:
    """The layer heights a nozzle prints: 25 to 75 % of its diameter, with the usual three steps."""
    return {"min": _r(0.25 * nozzle), "fine": _r(0.3 * nozzle), "standard": _r(0.5 * nozzle),
            "draft": _r(0.7 * nozzle), "max": _r(0.75 * nozzle)}


def numbers(process: str = "FDM", nozzle: float = DEFAULT_NOZZLE) -> Dict[str, Any]:
    """The design values for a process (and, for FDM, a nozzle), in mm and degrees. Clearances are the
    gap on each side between two printed parts; ``hole_oversize`` is added to a hole's diameter."""
    if process == "SLA":
        return {
            "process": "SLA", "layer_height": {"fine": 0.025, "standard": 0.05, "draft": 0.1},
            "min_wall": 0.6, "min_supported_wall": 0.4, "min_hole": 0.5, "min_pin": 0.8,
            "max_overhang_angle": 60.0, "hollow_wall": 2.0, "drain_hole": 3.5,
            "clearance": {"press": 0.0, "snug": 0.1, "free": 0.2, "print_in_place": 0.3},
            "accuracy": 0.1,
        }
    w = line_width(nozzle)
    k = max(1.0, nozzle / DEFAULT_NOZZLE)  # a wider nozzle is less exact

    def gap(x: float) -> float:
        return _r(math.ceil(x * k * 20 - 1e-9) / 20.0)

    heights = layer_heights(nozzle)
    return {
        "process": "FDM", "nozzle_diameter": nozzle, "line_width": w, "layer_height": heights,
        "min_wall": _r(2 * w), "structural_wall": _r(3 * w), "min_hole": _r(max(2.0, 5 * nozzle)),
        "min_pin": _r(max(2.0, 5 * nozzle)), "sturdy_pin": 5.0, "hole_oversize": gap(0.2),
        "max_overhang_angle": 45.0, "max_bridge": 10.0, "max_horizontal_hole": 10.0,
        "bottom_chamfer": _r(max(0.4, 2 * heights["standard"])), "corner_radius": 3.0, "inside_fillet": 1.0,
        "top_bottom_thickness": 0.8, "modelled_thread_from": "M6",
        "clearance": {"press": gap(0.1), "snug": gap(0.2), "free": gap(0.3), "print_in_place": gap(0.4)},
        "accuracy": 0.2, "accuracy_percent": 0.5,
    }


# ----------------------------------------------------------------------
# slicer settings for a goal
# ----------------------------------------------------------------------

_FDM_GOALS: Dict[str, Dict[str, Any]] = {
    "balanced": {"layer": "standard", "walls": 2, "infill": 15, "skin": 0.8, "pattern": "grid or gyroid",
                 "why": "The standard profile: right for housings, brackets and prototypes."},
    "fast": {"layer": "draft", "walls": 2, "infill": 10, "skin": 0.8, "pattern": "rectilinear, or lightning "
             "when the inside only has to hold the top up",
             "why": "Thick layers and little infill: about a third less time, with visible layer lines."},
    "strong": {"layer": "standard", "walls": 4, "infill": 25, "skin": 1.0, "pattern": "gyroid or cubic",
               "why": "Walls carry the load, so add walls before infill; these patterns are strong in every "
                      "direction."},
    "fine": {"layer": "fine", "walls": 2, "infill": 15, "skin": 0.8, "pattern": "grid or gyroid",
             "why": "Thin layers hide the steps on curved and sloped surfaces; the print takes about twice as "
                    "long, so use variable layer height where only part of it is curved."},
}
_SLA_LAYER = {"balanced": "standard", "fast": "draft", "strong": "standard", "fine": "fine"}


def settings(process: str = "FDM", goal: str = "balanced", nozzle: float = DEFAULT_NOZZLE,
             traits: Optional[Traits] = None) -> Dict[str, Any]:
    """Slicer settings for a goal: layer height, walls, top and bottom layers, infill and its pattern.
    Supports and brim depend on the part; :mod:`print_plan` adds them."""
    if goal not in GOALS:
        raise ValueError("unknown goal %r" % goal)
    if process == "SLA":
        return {"layer_height": numbers("SLA")["layer_height"][_SLA_LAYER[goal]]}
    g = _FDM_GOALS[goal]
    lh = layer_heights(nozzle)[g["layer"]]
    walls = g["walls"]
    if traits is not None and traits.key == "TPU":
        walls = max(walls, 3)  # thin flexible walls buckle
    out = {"layer_height": lh, "walls": walls, "top_bottom_layers": max(3, int(math.ceil(g["skin"] / lh - 1e-9))),
           "infill": g["infill"], "infill_pattern": g["pattern"], "why": g["why"]}
    return out


# ----------------------------------------------------------------------
# the rules, as sentences
# ----------------------------------------------------------------------

def _fdm_rules(nozzle: float, traits: Optional[Traits]) -> Dict[str, List[str]]:
    n = numbers("FDM", nozzle)
    w, c, lh = n["line_width"], n["clearance"], n["layer_height"]
    walls = [
        "Thinnest wall: 2 lines, %s mm with this nozzle (line width %s mm). A single line prints but is fragile."
        % (_n(n["min_wall"]), _n(w)),
        "Walls that carry load: 3 to 4 lines, %s to %s mm. Whole numbers of lines print cleanest."
        % (_n(3 * w), _n(4 * w)),
        "Thick sections cost little: the inside is infill, mostly air. Don't hollow a part by hand; set the "
        "infill instead.",
        "Top and bottom skins: at least %s mm, so a floor or lid thinner than that has no infill under it."
        % _n(n["top_bottom_thickness"]),
        "Pins and posts: ⌀%s mm at the least, and ⌀%s mm or a metal pin or screw when they carry anything."
        % (_n(n["min_pin"]), _n(n["sturdy_pin"])),
        "Raised or sunk details and lettering: at least %s mm wide and 2 to 3 layers (%s mm) high or deep; "
        "add_text checks lettering against the nozzle." % (_n(n["min_wall"]), _n(max(0.4, 2 * lh["standard"]))),
    ]
    overhangs = [
        "A face may lean out up to %d° from vertical without support (PLA with good cooling manages about 60°). "
        "Steeper faces need support or a redesign." % n["max_overhang_angle"],
        "On an edge that faces the bed use a 45° chamfer, not a fillet: the first layers of a fillet are "
        "almost flat overhangs and print rough.",
        "A flat ceiling between two walls (a bridge) prints clean up to about %d mm and sags beyond 20 mm. "
        "For a longer one add a rib, an arch or a 45° gable roof." % n["max_bridge"],
        "Horizontal holes up to ⌀%d mm print as they are. Give larger ones a teardrop top (two 45° flats "
        "meeting above the hole) or a flat roof." % n["max_horizontal_hole"],
        "Nothing may start in mid-air: every feature grows from the bed or from the part below it.",
        "A hole in the floor of a downward counterbore cannot be bridged: close it with a one-layer skin "
        "(%s mm) and pierce that after printing." % _n(lh["standard"]),
        "Design supports out where you can. They cost material and time and scar the face they touch; where "
        "they stay, leave room to reach and break them off.",
    ]
    holes = [
        "Vertical holes come out 0.1 to 0.3 mm too small: model them %s mm larger in diameter (up to 0.4 mm "
        "for holes under ⌀5 mm), or drill or ream them for an exact fit." % _n(n["hole_oversize"]),
        "Screw clearance holes from the hole tool (ISO 273) already leave that room.",
        "Smallest hole: about ⌀%s mm. Smaller ones close up: print a dimple and drill it." % _n(n["min_hole"]),
        "Horizontal holes print slightly oval with a rough top: for a bearing or shaft fit put the hole's "
        "axis vertical.",
        "Chamfer the mouth of a hole on the bed by %s mm, or the first layers narrow it."
        % _n(n["bottom_chamfer"]),
    ]
    fits = [
        "Gap on each side between printed parts: %s mm for a press fit, %s mm for a snug sliding fit, %s mm "
        "to run free, %s mm for joints printed in place." % (_n(c["press"]), _n(c["snug"]), _n(c["free"]),
                                                            _n(c["print_in_place"])),
        "Expect about ±%s mm on small features and ±%s %% on long ones; materials that shrink (ABS, ASA, "
        "nylon, PC) do worse." % (_n(n["accuracy"]), _n(n["accuracy_percent"])),
        "Print the fit as a small test piece first, in the orientation of the real part, and adjust the gap.",
        "Give mating parts lead-in chamfers, and put fits in the bed plane where the printer is most exact.",
    ]
    fasteners = [
        "Threads to use often: heat-set brass inserts or captive nuts (hardware_pocket), not printed threads.",
        "A screw cuts its own thread into a hole of tap drill size (M3: 2.5 mm) for a few assemblies; give "
        "the hole 3 or more walls.",
        "Printed threads work from %s up, modelled with clearance (hole with model_thread, or thread). "
        "Print them with the axis vertical." % n["modelled_thread_from"],
        "Leave at least %s mm of plastic around a screw hole, and a flat seat for the head."
        % _n(n["structural_wall"]),
    ]
    first_layer = [
        "Give the part a flat face to stand on with as much bed contact as you can. A tall part on a small "
        "foot needs a brim.",
        "The first layers bulge out by 0.1 to 0.3 mm (elephant's foot): a %s mm 45° chamfer on the bottom "
        "edges hides it where parts must fit." % _n(n["bottom_chamfer"]),
        "No fillets and no fine detail on the face that lies on the bed; lettering there prints mirrored "
        "and squashed.",
    ]
    warping = [
        "Shrinking plastic lifts corners. It is worst with ABS, ASA, nylon and PC, with large flat parts "
        "and with sharp corners.",
        "Round the corners of the footprint (radius %d mm or more) and keep wall thickness even."
        % n["corner_radius"],
        "Add a brim of 5 mm where the footprint is small, 8 to 10 mm for ABS, ASA and nylon; small discs "
        "(mouse ears) on corners do the same with less to trim.",
        "ABS, ASA, nylon and PC need an enclosed printer and little part cooling. PLA and PETG do not.",
    ]
    strength = [
        "A print is weakest between its layers, typically 20 to 50 % weaker than along them.",
        "Orient the part so the main pulling or bending load runs along the layers and never peels them "
        "apart: hooks, clips, snap arms and long levers lie flat.",
        "Walls carry the load: go from 2 to 3 or 4 walls before raising the infill. 15 to 25 % infill is "
        "enough for most working parts; above about 50 % it adds weight faster than strength.",
        "Round inside corners with a fillet of %d mm or more: sharp ones start cracks along the layer lines."
        % n["inside_fillet"],
        "Thin pins and posts printed upright break at the root: lay them down, thicken and fillet the "
        "root, or use a metal pin or screw.",
        "Snap arms and living hinges: print them flat so they bend along the layers, in PETG, nylon or TPU "
        "rather than PLA.",
    ]
    time_and_material = [
        "Print time follows the height (the number of layers) and the length of the outer walls. Material "
        "follows the surface (the shells) more than the volume, because infill is mostly air.",
        "Lay the part down when its shape allows: fewer layers, more bed contact, and often no support.",
        "Layer height: %s to %s mm with this nozzle. %s mm is the standard, %s mm prints about a third "
        "faster for drafts, and %s mm is for smooth curved surfaces and takes about twice as long."
        % (_n(lh["min"]), _n(lh["max"]), _n(lh["standard"]), _n(lh["draft"]), _n(lh["fine"])),
        "Infill: 10 to 15 % where it only holds the top up, 15 to 25 % for working parts.",
        "Supports are the first thing to remove by orientation or design; what remains is cheapest as "
        "supports on the bed only, or tree supports under curved shapes.",
        "Lightening holes rarely pay off: each one adds walls, the slowest lines to print. Reduce the "
        "wall count or the infill first.",
        "A part that needs support whichever way it lies is often cheaper split into pieces that each lie "
        "flat, joined with pins, a dovetail, glue or screws.",
    ]
    out = {"walls": walls, "overhangs": overhangs, "holes": holes, "fits": fits, "fasteners": fasteners,
           "first_layer": first_layer, "warping": warping, "strength": strength,
           "time_and_material": time_and_material, "material": _material_rules(traits)}
    return out


def _material_rules(traits: Optional[Traits]) -> List[str]:
    out = []
    for t in ([traits] if traits is not None else list(MATERIALS)):
        out.append("%s: nozzle %d to %d °C, bed %d to %d °C, part cooling %s, %s; softens %s; dry it %s. %s"
                   % (t.key, t.nozzle_temp[0], t.nozzle_temp[1], t.bed_temp[0], t.bed_temp[1], t.cooling,
                      "needs an enclosure" if t.enclosure else "no enclosure needed", t.softens, t.dry, t.notes))
    return out


def _sla_rules() -> Dict[str, List[str]]:
    n = numbers("SLA")
    c = n["clearance"]
    return {
        "walls": [
            "Walls: %s mm or more when they stand free, %s mm when joined to other walls on two sides."
            % (_n(n["min_wall"]), _n(n["min_supported_wall"])),
            "Pins and wires: ⌀%s mm or more, thicker the taller they are. Raised detail needs 0.1 mm, "
            "engraved detail 0.15 mm or it fills with resin." % _n(n["min_pin"]),
        ],
        "overhangs": [
            "Tilt flat faces 30 to 45° instead of printing them level: each layer is then a smaller slice, "
            "so the peel force is lower and fewer supports are needed.",
            "Faces up to %d° from vertical are self-supporting; put supports on faces nobody sees, because "
            "each leaves a small mark." % n["max_overhang_angle"],
            "Every lowest point of the part as it hangs from the platform needs a support, or it starts "
            "in mid-air.",
        ],
        "holes": [
            "Holes under ⌀%s mm close with resin." % _n(n["min_hole"]),
            "A hollow part needs two drain holes of ⌀%s mm or more (smaller ones work on some printers), at "
            "its lowest points as printed: one lets resin out, the other lets air in." % _n(n["drain_hole"]),
        ],
        "fits": [
            "Gap on each side between printed parts: %s mm for a snug sliding fit, %s mm to run free."
            % (_n(c["snug"]), _n(c["free"])),
            "Expect about ±%s mm; parts shrink a little in post-curing, so test a critical fit."
            % _n(n["accuracy"]),
        ],
        "fasteners": [
            "Cured resin is brittle: use metal inserts or through bolts with nuts, not self-tapping screws.",
        ],
        "first_layer": [
            "Print on supports rather than flat on the platform: faces on the platform come out squashed "
            "and are hard to remove.",
        ],
        "warping": [
            "Large flat thin plates bow as they cure: tilt them, support them densely and cure them evenly.",
        ],
        "strength": [
            "Resin parts are about equally strong in every direction, so choose the orientation for "
            "supports and surface finish, not for strength.",
            "Round inside corners: cured resin is brittle and cracks from sharp ones.",
        ],
        "time_and_material": [
            "Resin is paid by volume: hollow thick parts to walls of %s mm or more, with drain holes."
            % _n(n["hollow_wall"]),
            "A cup that opens towards the resin tank traps air and can blow out: turn the opening away "
            "or add a vent hole.",
            "Print time follows the height as tilted; layer height %s mm is the standard, %s mm for drafts."
            % (_n(n["layer_height"]["standard"]), _n(n["layer_height"]["draft"])),
        ],
        "material": [
            "Wash thin walls and wires only briefly: a long alcohol bath softens them. Parts reach their "
            "strength only after post-curing.",
        ],
    }


def rules(process: str = "FDM", nozzle: float = DEFAULT_NOZZLE, traits: Optional[Traits] = None,
          topics: Optional[Sequence[str]] = None) -> Dict[str, List[str]]:
    """The rules by topic (all of :data:`TOPICS`, or the ones asked for, in that order)."""
    table = _sla_rules() if process == "SLA" else _fdm_rules(nozzle, traits)
    wanted = [t for t in TOPICS if not topics or t in topics]
    return {t: table[t] for t in wanted if table.get(t)}


def guidelines(process: str = "FDM", material_name: Optional[str] = None, nozzle: float = DEFAULT_NOZZLE,
               topics: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """What ``print_guidelines`` returns: the design numbers, the settings for each goal and the rules."""
    if process not in PROCESSES:
        raise ValueError("unknown process %r" % process)
    unknown = [t for t in (topics or ()) if t not in TOPICS]
    if unknown:
        raise ValueError("unknown topic %r; topics: %s" % (unknown[0], ", ".join(TOPICS)))
    traits = material(material_name) if process == "FDM" else None
    out: Dict[str, Any] = {"process": process}
    if process == "FDM":
        out["nozzle_diameter"] = nozzle
        if traits is not None:
            out["material"] = material_info(traits)
        elif material_name:
            out["material_note"] = ("%r is not one of %s: the rules are the general ones"
                                    % (material_name, ", ".join(t.key for t in MATERIALS)))
    out["numbers"] = numbers(process, nozzle)
    out["settings"] = {g: {k: v for k, v in settings(process, g, nozzle, traits).items() if k != "why"}
                       for g in GOALS}
    out["rules"] = rules(process, nozzle, traits, topics)
    out["note"] = NOTE
    return out
