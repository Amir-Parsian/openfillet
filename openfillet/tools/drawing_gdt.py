"""GD&T and surface texture on drawings, without FreeCAD: datum feature symbols, feature control frames
and surface texture symbols, their specifications, how they are drawn and where they go around a view.

* **Datum feature symbol** (ISO 5459 / ASME Y14.5): the datum letter in a square frame, joined by a
  line to a filled triangle whose base sits on the feature (the outline of a surface seen edge-on), or
  hung below a size dimension or a feature control frame for a feature of size.
* **Feature control frame** (ISO 1101 / ASME Y14.5): compartments for the characteristic symbol, the
  tolerance (with Ø for a cylindrical zone and a material condition modifier such as Ⓜ) and the datum
  references, joined by a leader ending in an arrow on the surface, or placed under a size dimension
  or hole callout (the feature's axis).
* **Surface texture symbol** (ISO 21920-1, formerly ISO 1302): basic, material removal required or
  prohibited, with the requirement (Ra 3.2) under the extension line, the manufacturing method above
  it and the lay symbol beside the V.

Proportions follow ISO 7083 and ISO 1302, relative to the lettering height h, which is the capital
height of the drawing's dimension text (2.5 mm): frames are 2h high, the first compartment is a 2h
square, the datum frame a 2h square, the surface symbol's legs are 1.4h and 3h long. Symbols are drawn
as lines (no GD&T font is needed), so they come out the same in the PDF, the SVG and the DXF.

Coordinates are sheet millimetres, Y up, as in :mod:`drawing_sheet`. Nothing here imports FreeCAD.
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import drawing_sheet as sheet
from .drawing_sheet import Canvas, Point, Rect

CAP = 0.716  # capital height per em of Helvetica / Arial (as drawing_dxf.CAP_HEIGHT)
H = sheet.TEXT * CAP  # lettering height h: the capital height of the dimension text
FONT = sheet.TEXT  # font size whose capitals are h high
LINE = 0.25  # ISO 7083: line width h / 10
BAND_GAP = 4.0  # from the view outline to the first symbol beside it
STACK_GAP = 0.8  # from a dimension line or callout shoulder to the frames under it
ELBOW = 3.0  # horizontal run of a leader into the end of its frame
TAN60 = math.tan(math.radians(60.0))

LAYER_GDT = "GDT"
LAYER_SURFACE = "SURFACE"

# ----------------------------------------------------------------------
# specifications
# ----------------------------------------------------------------------

# name: (symbol, datums: "none" / "required" / "optional", what it controls)
CHARACTERISTICS: Dict[str, Tuple[str, str, str]] = {
    "straightness": ("⏤", "none", "form"),
    "flatness": ("⏥", "none", "form"),
    "circularity": ("○", "none", "form"),
    "cylindricity": ("⌭", "none", "form"),
    "profile_line": ("⌒", "optional", "profile"),
    "profile_surface": ("⌓", "optional", "profile"),
    "parallelism": ("∥", "required", "orientation"),
    "perpendicularity": ("⊥", "required", "orientation"),
    "angularity": ("∠", "required", "orientation"),
    "position": ("⌖", "optional", "location"),
    "concentricity": ("◎", "required", "location"),
    "symmetry": ("⌯", "required", "location"),
    "circular_runout": ("↗", "required", "runout"),
    "total_runout": ("⌰", "required", "runout"),
}
_ALIASES = {
    "straight": "straightness", "flat": "flatness", "flatness_tolerance": "flatness",
    "roundness": "circularity", "round": "circularity", "circular": "circularity",
    "cylindrical": "cylindricity", "cylindricity_tolerance": "cylindricity",
    "line_profile": "profile_line", "profile_of_a_line": "profile_line", "profile_of_line": "profile_line",
    "surface_profile": "profile_surface", "profile_of_a_surface": "profile_surface",
    "profile_of_surface": "profile_surface", "profile": "profile_surface",
    "parallel": "parallelism", "perpendicular": "perpendicularity", "squareness": "perpendicularity",
    "perp": "perpendicularity", "angle": "angularity", "angular": "angularity",
    "true_position": "position", "tp": "position", "pos": "position", "positional": "position",
    "coaxiality": "concentricity", "coaxial": "concentricity", "concentric": "concentricity",
    "symmetric": "symmetry", "runout": "circular_runout", "circular_run_out": "circular_runout",
    "run_out": "circular_runout", "total_run_out": "total_runout",
}
_ALIASES.update({sym: name for name, (sym, _d, _g) in CHARACTERISTICS.items()})
_ALIASES.update({"⌯": "symmetry", "//": "parallelism", "⫽": "parallelism", "⊚": "concentricity", "⌀": "position"})

# Characteristics whose zone can be a cylinder (Ø) when they control an axis.
DIAMETER_ZONE = ("straightness", "parallelism", "perpendicularity", "angularity", "position", "concentricity")
# Material condition and other modifiers written in a circle after the tolerance or a datum letter.
MODIFIERS = {"M": "maximum material condition", "L": "least material condition", "F": "free state",
             "P": "projected tolerance zone", "T": "tangent plane"}
_MODIFIER_ALIASES = {"mmc": "M", "max": "M", "maximum": "M", "maximum_material": "M", "ⓜ": "M", "Ⓜ": "M",
                     "lmc": "L", "least": "L", "least_material": "L", "ⓛ": "L", "Ⓛ": "L", "free_state": "F",
                     "Ⓕ": "F", "projected": "P", "Ⓟ": "P", "tangent": "T", "tangent_plane": "T", "Ⓣ": "T"}
_CIRCLED = {"M": "Ⓜ", "L": "Ⓛ", "F": "Ⓕ", "P": "Ⓟ", "T": "Ⓣ", "U": "Ⓤ"}
DATUM_LETTERS = "ABCDEFGHJKLMNPRSTUVWXYZ"  # ASME Y14.5 leaves out I, O and Q

SURFACE_PROCESSES = ("any", "removal_required", "removal_prohibited")
_PROCESS_ALIASES = {"basic": "any", "any_process": "any", "machined": "removal_required",
                    "removal": "removal_required", "material_removal_required": "removal_required",
                    "required": "removal_required", "prohibited": "removal_prohibited",
                    "no_removal": "removal_prohibited", "material_removal_prohibited": "removal_prohibited",
                    "not_machined": "removal_prohibited", "as_cast": "removal_prohibited"}
LAYS = {"=": "parallel to the plane of projection of the view", "⊥": "perpendicular to the plane of projection",
        "X": "crossed in two oblique directions", "M": "multidirectional", "C": "approximately circular",
        "R": "approximately radial", "P": "particulate, non-directional"}
_LAY_ALIASES = {"parallel": "=", "perpendicular": "⊥", "crossed": "X", "x": "X", "multidirectional": "M",
                "multi": "M", "circular": "C", "radial": "R", "particulate": "P", "non_directional": "P"}
_SURFACE_PARAM = re.compile(r"^(R[apqtzv]|Rsk|Rku|Rmr|Wa|Wt|Wz|Pt|Pa)\s*([0-9.]+.*)$", re.I)


def _key(text: Any) -> str:
    return re.sub(r"[\s\-]+", "_", str(text or "").strip().lower())


def characteristic_name(text: Any) -> str:
    """'true position', '⌖' or 'Perpendicularity' -> the characteristic's name; ValueError otherwise."""
    raw = str(text or "").strip()
    if raw in _ALIASES:
        return _ALIASES[raw]
    k = _key(raw)
    if k in CHARACTERISTICS:
        return k
    if k in _ALIASES:
        return _ALIASES[k]
    raise ValueError("unknown characteristic %r; use one of %s" % (raw, ", ".join(CHARACTERISTICS)))


def modifier_letter(text: Any) -> str:
    raw = str(text or "").strip()
    if raw in _MODIFIER_ALIASES:
        return _MODIFIER_ALIASES[raw]
    if raw.upper() in MODIFIERS:
        return raw.upper()
    k = _key(raw)
    if k in _MODIFIER_ALIASES:
        return _MODIFIER_ALIASES[k]
    if k in ("", "rfs", "s", "regardless_of_feature_size", "none"):
        return ""
    raise ValueError("unknown modifier %r; use M (maximum material), L (least material), F, P or T" % raw)


_DATUM_RE = re.compile(r"^([A-Z](?:\s*-\s*[A-Z])*)\s*(?:\(\s*([A-Za-zⓂⓁⓕⓅⓉⓜⓛ])\s*\)|([MLⓂⓁ]))?$")


def parse_datum_ref(text: Any) -> Dict[str, str]:
    """'A', 'B(M)', 'BM', 'A-B' (a common datum) -> {'letters': 'A-B', 'modifier': 'M'}."""
    raw = re.sub(r"\s+", "", str(text or "").upper().replace("Ⓜ", "M").replace("Ⓛ", "L"))
    m = _DATUM_RE.match(raw)
    if not m:
        raise ValueError("bad datum reference %r: use a letter such as 'A', 'B(M)' for B at maximum material, "
                         "or 'A-B' for a common datum" % text)
    letters = re.sub(r"\s+", "", m.group(1))
    for ch in letters.replace("-", ""):
        if ch not in DATUM_LETTERS:
            raise ValueError("datum letter %r is not used (I, O and Q are left out)" % ch)
    mod = m.group(2) or m.group(3) or ""
    return {"letters": letters, "modifier": modifier_letter(mod) if mod else ""}


def split_datums(value: Any) -> List[str]:
    """['A', 'B'], 'A B C', 'A|B|C' or 'A, B(M)' -> a list of datum references."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        out: List[str] = []
        for v in value:
            out.extend(split_datums(v) if isinstance(v, str) and re.search(r"[|,;]", v) else [str(v)])
        return [v for v in (s.strip() for s in out) if v]
    text = str(value).strip()
    if not text:
        return []
    if re.search(r"[|,;]", text):
        return [p for p in re.split(r"\s*[|,;]\s*", text) if p]
    joined: List[str] = []
    for p in re.split(r"\s+", re.sub(r"\s*-\s*", "-", text)):
        if joined and p.startswith("("):  # 'B (M)'
            joined[-1] += p
        elif p:
            joined.append(p)
    return joined


def format_value(value: float) -> str:
    """0.1 -> '0.1', 0.05 -> '0.05', 0.0125 -> '0.0125' (ISO 1101: a leading zero, no trailing zeros)."""
    return sheet.fmt_num(value, 4)


def normalize_datum(letter: Any) -> Dict[str, Any]:
    raw = str(letter or "").strip().upper()
    if len(raw) != 1 or raw not in DATUM_LETTERS:
        raise ValueError("a datum needs one capital letter (A, B, C ...; not I, O or Q), got %r" % letter)
    return {"type": "datum", "letter": raw}


TARGET_KINDS = ("point", "line", "area")
_TARGET_RE = re.compile(r"^([A-Z])\s*([1-9][0-9]?)$")


def normalize_target(spec: Dict[str, Any]) -> Dict[str, Any]:
    """A datum target (ISO 5459, ASME Y14.5): 'label' such as A1 (the datum letter and the target's number),
    'kind' point, line or area, and for an area its 'size' (a number for a round area, Ø6, or text such as
    '10x20'), written in the upper half of the target circle."""
    raw = re.sub(r"\s+", "", str(spec.get("label") or "").upper())
    m = _TARGET_RE.match(raw)
    if not m or m.group(1) not in DATUM_LETTERS:
        raise ValueError("a datum target needs a label of its datum letter and a number, e.g. 'A1' (not I, O or "
                         "Q), got %r" % spec.get("label"))
    kind = _key(spec.get("kind") or "point")
    if kind not in TARGET_KINDS:
        raise ValueError("kind must be point, line or area, got %r" % spec.get("kind"))
    size = spec.get("size")
    text = ""
    if size is not None and str(size).strip():
        try:
            number: Optional[float] = float(size)
        except (TypeError, ValueError):
            number = None
        if number is not None:
            text = "Ø" + format_value(_positive(number, "size"))
        else:
            text = str(size).strip().replace("x", "×").replace("X", "×").replace("*", "×")
            if not re.match(r"^Ø?[0-9.]+(×[0-9.]+)?$", text):
                raise ValueError("size is the target area's size: a number for a round area (its diameter) or "
                                 "'10x20' for a rectangle, got %r" % size)
    if kind == "area" and not text:
        raise ValueError("an area target needs its size, e.g. size 6 (a Ø6 area) or '10x20'")
    if kind != "area" and text:
        raise ValueError("only an area target has a size; this one is a %s target" % kind)
    out = {"type": "target", "label": m.group(1) + m.group(2), "datum": m.group(1), "kind": kind, "size": text}
    if spec.get("at") is not None:
        try:
            at = float(spec["at"])
        except (TypeError, ValueError):
            at = -1.0
        if not 0.0 <= at <= 1.0:
            raise ValueError("at is where the target lies along the surface's outline, from 0 (one end) to 1 (the "
                             "other), got %r" % spec["at"])
        out["at"] = at
    return out


def normalize_frame(spec: Dict[str, Any], feature_of_size: bool) -> Dict[str, Any]:
    """Check and complete a feature control frame. ``feature_of_size`` says whether it is attached to a
    size dimension (an axis or median plane) rather than to a surface."""
    if spec.get("characteristic") in (None, ""):
        raise ValueError("a frame needs 'characteristic' (e.g. position, flatness, perpendicularity)")
    name = characteristic_name(spec["characteristic"])
    tol = spec.get("tolerance")
    try:
        tol = float(tol)
    except (TypeError, ValueError):
        raise ValueError("a frame needs 'tolerance': the zone width in mm, e.g. 0.05")
    if not (tol > 0 and math.isfinite(tol)):
        raise ValueError("the tolerance must be a positive number of mm, got %r" % spec.get("tolerance"))
    need = CHARACTERISTICS[name][1]
    datums = [parse_datum_ref(d) for d in split_datums(spec.get("datums"))]
    if need == "none" and datums:
        raise ValueError("%s is a form tolerance and takes no datum references" % name)
    if need == "required" and not datums:
        raise ValueError("%s needs at least one datum reference, e.g. datums ['A']" % name)
    if len(datums) > 3:
        raise ValueError("a frame has at most three datum references (primary, secondary, tertiary)")
    letters = [d["letters"] for d in datums]
    if len(set(letters)) != len(letters):
        raise ValueError("a datum is referenced twice in one frame: %s" % ", ".join(letters))
    modifier = modifier_letter(spec.get("modifier"))
    diameter = spec.get("diameter")
    if diameter is None:
        diameter = feature_of_size and name in DIAMETER_ZONE
    diameter = bool(diameter)
    if diameter and name not in DIAMETER_ZONE:
        raise ValueError("%s has no cylindrical tolerance zone, so no Ø" % name)
    if not feature_of_size:
        if modifier in ("M", "L"):
            raise ValueError("%s (%s) applies to features of size only: attach the frame to the size "
                             "dimension or hole callout ('dimension') instead of a surface"
                             % (modifier, MODIFIERS[modifier]))
        if diameter:
            raise ValueError("a Ø (cylindrical) zone needs an axis: attach the frame to the size dimension "
                             "or hole callout ('dimension') instead of a surface")
    if modifier in ("M", "L") and CHARACTERISTICS[name][2] in ("runout", "profile") or \
            (modifier in ("M", "L") and name in ("flatness", "circularity", "cylindricity", "concentricity",
                                                  "symmetry")):
        raise ValueError("%s cannot be applied at %s" % (name, MODIFIERS[modifier]))
    out = {"type": "frame", "characteristic": name, "tolerance": tol, "diameter": diameter,
           "modifier": modifier, "datums": datums}
    _frame_extras(out, spec, feature_of_size)
    return out


def _positive(value: Any, what: str) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise ValueError("%s must be a number of mm, got %r" % (what, value))
    if not (x > 0 and math.isfinite(x)):
        raise ValueError("%s must be a positive number of mm, got %r" % (what, value))
    return x


def _frame_extras(out: Dict[str, Any], spec: Dict[str, Any], feature_of_size: bool) -> None:
    """The projected zone height (Ⓟ 12), all around, between, and the lower row of a composite frame."""
    name = out["characteristic"]
    if spec.get("projected_height") is not None:
        out["projected_height"] = _positive(spec["projected_height"], "projected_height")
        if out["modifier"] not in ("", "P"):
            raise ValueError("a projected tolerance zone (Ⓟ) takes the modifier's place: leave out modifier %s"
                             % out["modifier"])
        if CHARACTERISTICS[name][2] not in ("location", "orientation"):
            raise ValueError("a projected tolerance zone applies to location and orientation tolerances "
                             "(position, perpendicularity ...), not %s" % name)
        out["modifier"] = "P"
    if spec.get("all_around"):
        if CHARACTERISTICS[name][2] != "profile":
            raise ValueError("'all around' applies to profile tolerances (profile_line, profile_surface), not %s"
                             % name)
        if feature_of_size:
            raise ValueError("'all around' marks the leader to a surface: attach the frame to a face")
        out["all_around"] = True
    between = spec.get("between")
    if between:
        letters = [str(x).strip().upper() for x in (between if isinstance(between, (list, tuple))
                                                    else re.split(r"[\s,;↔-]+", str(between))) if str(x).strip()]
        if len(letters) != 2 or any(len(x) != 1 or not x.isalpha() for x in letters) or letters[0] == letters[1]:
            raise ValueError("between takes two different letters for the two points or lines that limit the "
                             "zone, e.g. ['J', 'K']; got %r" % (between,))
        if CHARACTERISTICS[name][2] != "profile":
            raise ValueError("'between' limits a profile tolerance (profile_line, profile_surface), not %s" % name)
        out["between"] = letters
    if spec.get("unequal") is not None and str(spec["unequal"]).strip() != "":
        if CHARACTERISTICS[name][2] != "profile":
            raise ValueError("an unequally disposed zone (Ⓤ) applies to profile tolerances, not %s" % name)
        try:
            u = float(spec["unequal"])
        except (TypeError, ValueError):
            raise ValueError("unequal is how much of the zone lies outside the true profile (adding material), in "
                             "mm, got %r" % spec["unequal"])
        if not 0.0 <= u <= out["tolerance"] or not math.isfinite(u):
            raise ValueError("unequal must lie between 0 (all inside the material) and the tolerance %s (all "
                             "outside), got %s" % (format_value(out["tolerance"]), format_value(u)))
        if abs(u - out["tolerance"] / 2.0) < 1e-12:
            raise ValueError("unequal %s is half the zone: that is the ordinary equally disposed zone, so leave "
                             "unequal out" % format_value(u))
        out["unequal"] = u
    if spec.get("common_zone"):
        out["common_zone"] = True
    lower = spec.get("composite")
    if lower:
        if name not in ("position", "profile_line", "profile_surface"):
            raise ValueError("composite frames are for position and profile tolerances, not %s" % name)
        if not isinstance(lower, dict):
            lower = {"tolerance": lower}
        tol = _positive(lower.get("tolerance"), "the composite row's tolerance")
        if tol >= out["tolerance"]:
            raise ValueError("the lower row of a composite frame refines the upper one: its tolerance (%s) must "
                             "be smaller than %s" % (format_value(tol), format_value(out["tolerance"])))
        datums = [parse_datum_ref(d) for d in split_datums(lower.get("datums"))]
        upper = [d["letters"] for d in out["datums"]]
        letters = [d["letters"] for d in datums]
        if letters != upper[:len(letters)]:
            raise ValueError("the lower row of a composite frame repeats the upper row's datums in order, or the "
                             "first of them (upper: %s; lower: %s)" % (" ".join(upper) or "none",
                                                                        " ".join(letters) or "none"))
        out["composite"] = {"tolerance": tol, "modifier": modifier_letter(lower.get("modifier"))
                            if lower.get("modifier") else out["modifier"] if out["modifier"] in ("M", "L") else "",
                            "datums": datums}


def normalize_surface(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Check and complete a surface texture symbol: process, requirement ('Ra 3.2'), lay, method."""
    process = _key(spec.get("process") or "removal_required")
    process = _PROCESS_ALIASES.get(process, process)
    if process not in SURFACE_PROCESSES:
        raise ValueError("process must be one of %s, got %r" % (", ".join(SURFACE_PROCESSES), spec.get("process")))
    value = spec.get("value")
    if value is None and spec.get("ra") is not None:
        value = spec["ra"]
    text = _requirement(value, "value")
    second = _requirement(spec.get("second"), "second")
    if second and not text:
        raise ValueError("a second requirement goes under the first: give 'value' too")
    allowance = spec.get("allowance")
    if allowance is not None and str(allowance).strip() != "":
        allowance = _positive(allowance, "allowance (the machining allowance)")
    else:
        allowance = None
    lay = str(spec.get("lay") or "").strip()
    if lay:
        lay = _LAY_ALIASES.get(_key(lay), lay)
        lay = lay.upper() if lay.upper() in LAYS else lay
        if lay not in LAYS:
            raise ValueError("lay must be one of %s (or parallel, perpendicular, crossed, multidirectional, "
                             "circular, radial, particulate), got %r" % (" ".join(LAYS), spec.get("lay")))
    method = str(spec.get("method") or "").strip()
    if not (text or lay or method) and process == "any":
        raise ValueError("a basic surface symbol alone says nothing: give a value such as 'Ra 3.2'")
    out = {"type": "surface", "process": process, "value": text, "lay": lay, "method": method}
    if second:
        out["second"] = second
    if allowance is not None:
        if process == "removal_prohibited":
            raise ValueError("a machining allowance needs material removal: leave out process removal_prohibited")
        out["allowance"] = allowance
    if spec.get("all_around"):
        out["all_around"] = True
    return out


def _requirement(value: Any, what: str) -> str:
    """'Ra 3.2', 'rz 6.3' or 1.6 -> the requirement text written on the symbol ('' for none)."""
    if value is None or not str(value).strip():
        return ""
    raw = str(value).strip()
    try:
        number = float(raw)
    except ValueError:
        m = _SURFACE_PARAM.match(raw)
        if not m:
            raise ValueError("%s must be a parameter and a number in µm, e.g. 'Ra 3.2' or 'Rz 6.3', or "
                             "just a number for Ra; got %r" % (what, raw))
        param = m.group(1)
        param = param[0].upper() + param[1:].lower() if len(param) == 2 else param
        return "%s %s" % (param, m.group(2).strip())
    if not number > 0:
        raise ValueError("the roughness value must be positive, got %r" % raw)
    return "Ra %s" % sheet.fmt_num(number, 3)


def describe(spec: Dict[str, Any]) -> str:
    """One-line text of an annotation, as tool results show it."""
    if spec["type"] == "datum":
        return "datum %s" % spec["letter"]
    if spec["type"] == "target":
        return "datum target %s (%s%s)" % (spec["label"], spec["kind"], " " + spec["size"] if spec.get("size") else "")
    if spec["type"] == "frame":
        def row(r: Dict[str, Any]) -> List[str]:
            tol = ("Ø" if spec.get("diameter") else "") + format_value(r["tolerance"])
            if r.get("modifier"):
                tol += " " + _CIRCLED[r["modifier"]]
            if r is spec:
                if r.get("modifier") == "P" and spec.get("projected_height"):
                    tol += " " + format_value(spec["projected_height"])
                if spec.get("unequal") is not None:
                    tol += " Ⓤ " + format_value(spec["unequal"])
                if spec.get("common_zone"):
                    tol += " CZ"
            out = [tol]
            for d in r.get("datums") or []:
                out.append(d["letters"] + (" " + _CIRCLED[d["modifier"]] if d.get("modifier") else ""))
            return out

        text = "|" + "|".join([CHARACTERISTICS[spec["characteristic"]][0]] + row(spec)) + "|"
        if spec.get("composite"):
            text += " over |" + "|".join(row(spec["composite"])) + "|"
        if spec.get("between"):
            text += " %s ↔ %s" % tuple(spec["between"])
        if spec.get("all_around"):
            text += ", all around"
        return text
    words = {"any": "√", "removal_required": "√ machined", "removal_prohibited": "√ no material removal"}
    out = [words[spec["process"]]]
    if spec.get("method"):
        out.append(spec["method"])
    if spec.get("value"):
        out.append(spec["value"])
    if spec.get("second"):
        out.append(spec["second"])
    if spec.get("lay"):
        out.append("lay %s" % spec["lay"])
    if spec.get("allowance"):
        out.append("allowance %s mm" % format_value(spec["allowance"]))
    if spec.get("all_around"):
        out.append("all around")
    return ", ".join(out)


# ----------------------------------------------------------------------
# drawing helpers: a local frame (u along, v up) mapped onto the sheet
# ----------------------------------------------------------------------

Mapper = Callable[[float, float], Point]


def local(origin: Point, angle: float = 0.0) -> Mapper:
    ca, sa = math.cos(math.radians(angle)), math.sin(math.radians(angle))

    def at(u: float, v: float) -> Point:
        return (origin[0] + u * ca - v * sa, origin[1] + u * sa + v * ca)

    return at


def _poly(canvas: Canvas, at: Mapper, pts: Sequence[Point], width: float = LINE, closed: bool = False,
          fill: bool = False) -> None:
    canvas.polyline([at(u, v) for u, v in pts], width, closed=closed, fill=fill)


def _circle(canvas: Canvas, at: Mapper, u: float, v: float, r: float, width: float = LINE) -> None:
    c = at(u, v)
    canvas.circle(c[0], c[1], r, width)


def _arrow(canvas: Canvas, at: Mapper, base: Point, tip: Point, length: float, width: float) -> None:
    b, t = at(*base), at(*tip)
    canvas.arrow(t, (t[0] - b[0], t[1] - b[1]), length, width)


def _text(canvas: Canvas, at: Mapper, angle: float, u: float, v: float, text: str, size: float = FONT,
          anchor: str = "start") -> float:
    p = at(u, v)
    return canvas.text(p[0], p[1], text, size, anchor, angle)


def draw_characteristic(canvas: Canvas, at: Mapper, name: str, cu: float, cv: float, h: float = H) -> None:
    """The characteristic's symbol centred at (cu, cv), about 1.5h wide (ISO 7083 / ASME Y14.5)."""
    def P(u: float, v: float) -> Point:
        return (cu + u * h, cv + v * h)

    def line(*pts: Tuple[float, float]) -> None:
        _poly(canvas, at, [P(*p) for p in pts])

    if name == "straightness":
        line((-0.75, 0), (0.75, 0))
    elif name == "flatness":
        _poly(canvas, at, [P(-0.75, -0.35), P(0.45, -0.35), P(0.75, 0.35), P(-0.45, 0.35)], closed=True)
    elif name == "circularity":
        _circle(canvas, at, cu, cv, 0.6 * h)
    elif name == "cylindricity":
        _circle(canvas, at, cu, cv, 0.48 * h)
        d, m = (0.5, TAN60 / 2.0), (TAN60 / 2.0, -0.5)
        for side in (1.0, -1.0):
            c = (m[0] * 0.48 * side, m[1] * 0.48 * side)
            line((c[0] - d[0] * 0.85, c[1] - d[1] * 0.85), (c[0] + d[0] * 0.85, c[1] + d[1] * 0.85))
    elif name in ("profile_line", "profile_surface"):
        r, base = 0.65, -0.3
        pts = [P(r * math.cos(math.radians(a)), base + r * math.sin(math.radians(a))) for a in range(0, 181, 10)]
        _poly(canvas, at, pts, closed=name == "profile_surface")
    elif name == "parallelism":
        line((-0.65, -0.6), (0.05, 0.6))
        line((-0.05, -0.6), (0.65, 0.6))
    elif name == "perpendicularity":
        line((-0.7, -0.6), (0.7, -0.6))
        line((0, -0.6), (0, 0.7))
    elif name == "angularity":
        line((0.7, -0.6), (-0.7, -0.6), (0.6, 0.15))
    elif name == "position":
        _circle(canvas, at, cu, cv, 0.42 * h)
        line((-0.75, 0), (0.75, 0))
        line((0, -0.75), (0, 0.75))
    elif name == "concentricity":
        _circle(canvas, at, cu, cv, 0.28 * h)
        _circle(canvas, at, cu, cv, 0.6 * h)
    elif name == "symmetry":
        line((-0.75, 0), (0.75, 0))
        line((-0.45, 0.38), (0.45, 0.38))
        line((-0.45, -0.38), (0.45, -0.38))
    elif name == "circular_runout":
        line((-0.55, -0.65), (0.3, 0.38))
        _arrow(canvas, at, P(-0.55, -0.65), P(0.55, 0.68), 0.55 * h, 0.4 * h)
    elif name == "total_runout":
        line((-0.8, -0.6), (0.6, -0.6))
        line((-0.8, -0.6), (-0.1, 0.35))
        line((-0.1, -0.6), (0.6, 0.35))
        _arrow(canvas, at, P(-0.8, -0.6), P(0.05, 0.68), 0.5 * h, 0.38 * h)
        _arrow(canvas, at, P(-0.1, -0.6), P(0.75, 0.68), 0.5 * h, 0.38 * h)
    else:  # pragma: no cover - names are checked by normalize_frame
        raise ValueError(name)


def draw_modifier(canvas: Canvas, at: Mapper, angle: float, letter: str, cu: float, cv: float, h: float = H) -> None:
    """A material condition (or other) modifier: the letter in a circle (Ⓜ)."""
    _circle(canvas, at, cu, cv, 0.62 * h)
    size = 0.78 * h / CAP
    _text(canvas, at, angle, cu, cv - 0.39 * h, letter, size, "middle")


MODIFIER_WIDTH = 1.24  # diameter of the modifier circle, in h


def _tokens_width(tokens: Sequence[Tuple[str, str]], h: float) -> float:
    w = 0.0
    for i, (kind, value) in enumerate(tokens):
        if i:
            w += 0.25 * h
        w += MODIFIER_WIDTH * h if kind == "m" else sheet.text_width(value, h / CAP)
    return w


def _row_cells(spec: Dict[str, Any], row: Dict[str, Any], h: float, upper: bool) -> List[Dict[str, Any]]:
    tol = [("t", ("Ø" if spec.get("diameter") else "") + format_value(row["tolerance"]))]
    if row.get("modifier"):
        tol.append(("m", row["modifier"]))
    if upper and row.get("modifier") == "P" and spec.get("projected_height"):
        tol.append(("t", format_value(spec["projected_height"])))
    if upper and spec.get("unequal") is not None:  # ASME Y14.5: Ⓤ and the amount outside the true profile
        tol.extend([("m", "U"), ("t", format_value(spec["unequal"]))])
    if upper and spec.get("common_zone"):  # ISO 1101: one zone for all the features
        tol.append(("t", "CZ"))
    cells = []
    for d in [None] + list(row.get("datums") or []):
        tokens = tol if d is None else [("t", d["letters"])] + ([("m", d["modifier"])] if d.get("modifier") else [])
        cells.append({"w": max(2 * h, _tokens_width(tokens, h) + h), "tokens": tokens})
    return cells


def frame_rows(spec: Dict[str, Any], h: float = H) -> List[List[Dict[str, Any]]]:
    """The compartments after the characteristic symbol, row by row from the top (two rows for a composite
    frame, which shares one symbol compartment)."""
    rows = [_row_cells(spec, spec, h, True)]
    if spec.get("composite"):
        rows.append(_row_cells(spec, spec["composite"], h, False))
    return rows


def frame_cells(spec: Dict[str, Any], h: float = H) -> List[Dict[str, Any]]:
    """The compartments of a feature control frame's first row: [{'w': width, 'symbol' or 'tokens': ...}]."""
    return [{"w": 2 * h, "symbol": spec["characteristic"]}] + frame_rows(spec, h)[0]


BETWEEN_ARROW = 2.4  # length of the 'between' double arrow, in h


def _between_width(spec: Dict[str, Any], h: float) -> float:
    if not spec.get("between"):
        return 0.0
    a, b = spec["between"]
    return 0.8 * h + sheet.text_width(a, h / CAP) + (BETWEEN_ARROW + 0.8) * h + sheet.text_width(b, h / CAP)


def frame_size(spec: Dict[str, Any], h: float = H) -> Tuple[float, float]:
    rows = frame_rows(spec, h)
    w = 2 * h + max(sum(c["w"] for c in r) for r in rows)
    return (w + _between_width(spec, h), 2 * h * len(rows))


def draw_frame(canvas: Canvas, at: Mapper, angle: float, u0: float, v0: float, spec: Dict[str, Any],
               h: float = H) -> float:
    """A feature control frame with its bottom left corner at local (u0, v0): one row, or two sharing the
    symbol compartment (composite), then the 'between' indication beside it. Returns its width."""
    rows = frame_rows(spec, h)
    n = len(rows)
    top = v0 + 2 * h * n
    _poly(canvas, at, [(u0, v0), (u0 + 2 * h, v0), (u0 + 2 * h, top), (u0, top)], closed=True)
    draw_characteristic(canvas, at, spec["characteristic"], u0 + h, v0 + h * n, h)
    width = 2 * h
    for i, cells in enumerate(rows):
        rv = top - 2 * h * (i + 1)
        rw = sum(c["w"] for c in cells)
        width = max(width, 2 * h + rw)
        _poly(canvas, at, [(u0 + 2 * h, rv), (u0 + 2 * h + rw, rv), (u0 + 2 * h + rw, rv + 2 * h),
                           (u0 + 2 * h, rv + 2 * h)], closed=True)
        u = u0 + 2 * h
        for j, c in enumerate(cells):
            if j:
                _poly(canvas, at, [(u, rv), (u, rv + 2 * h)])
            x = u + (c["w"] - _tokens_width(c["tokens"], h)) / 2.0
            for k, (kind, value) in enumerate(c["tokens"]):
                if k:
                    x += 0.25 * h
                if kind == "m":
                    draw_modifier(canvas, at, angle, value, x + MODIFIER_WIDTH * h / 2.0, rv + h, h)
                    x += MODIFIER_WIDTH * h
                else:
                    x += _text(canvas, at, angle, x, rv + 0.5 * h, value, h / CAP)
            u += c["w"]
    if spec.get("between"):
        a, b = spec["between"]
        rv = top - 2 * h
        x = u0 + width + 0.8 * h
        x += _text(canvas, at, angle, x, rv + 0.5 * h, a, h / CAP) + 0.4 * h
        y = rv + h
        _poly(canvas, at, [(x, y), (x + BETWEEN_ARROW * h, y)])
        _arrow(canvas, at, (x + h, y), (x, y), 0.7 * h, 0.5 * h)
        _arrow(canvas, at, (x + (BETWEEN_ARROW - 1) * h, y), (x + BETWEEN_ARROW * h, y), 0.7 * h, 0.5 * h)
        x += (BETWEEN_ARROW + 0.4) * h
        _text(canvas, at, angle, x, rv + 0.5 * h, b, h / CAP)
    return width + _between_width(spec, h)


TRIANGLE_SIDE = 1.2  # datum triangle: equilateral, side 1.2h


def draw_datum(canvas: Canvas, base: Point, direction: Point, letter: str, h: float = H,
               square: Optional[Point] = None, angle: float = 0.0) -> None:
    """Datum feature symbol: the filled triangle with its base centred on ``base`` (on the feature),
    pointing along ``direction``, a line to the square frame (centre ``square``, default 1.5h beyond
    the apex) and the letter. The square and the letter are drawn upright, rotated by ``angle``."""
    d = sheet._unit(direction)
    nrm = (-d[1], d[0])
    side = TRIANGLE_SIDE * h
    th = side * math.sqrt(3.0) / 2.0
    b1 = (base[0] + nrm[0] * side / 2.0, base[1] + nrm[1] * side / 2.0)
    b2 = (base[0] - nrm[0] * side / 2.0, base[1] - nrm[1] * side / 2.0)
    apex = (base[0] + d[0] * th, base[1] + d[1] * th)
    canvas.polyline([b1, b2, apex], LINE, fill=True)
    if square is None:
        square = (apex[0] + d[0] * 2.5 * h, apex[1] + d[1] * 2.5 * h)
    at = local(square, angle)
    # the line from the apex to the middle of the square's near side
    ca, sa = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    rel = (apex[0] - square[0], apex[1] - square[1])
    ru, rv = rel[0] * ca + rel[1] * sa, -rel[0] * sa + rel[1] * ca
    if abs(rv) >= abs(ru):
        entry = at(0.0, h if rv > 0 else -h)
    else:
        entry = at(h if ru > 0 else -h, 0.0)
    canvas.line(apex[0], apex[1], entry[0], entry[1], LINE)
    _poly(canvas, at, [(-h, -h), (h, -h), (h, h), (-h, h)], closed=True)
    _text(canvas, at, angle, 0.0, -0.5 * h, letter, FONT, "middle")


ALL_AROUND = 0.6  # radius of the 'all around' circle, in h
TARGET_RADIUS = 1.8  # datum target circle, in h (ISO 5459: about 3.5 times the lettering height across)


def draw_target(canvas: Canvas, point: Point, centre: Point, spec: Dict[str, Any], h: float = H,
                body: bool = True, leader: bool = True) -> None:
    """A datum target: the X on the surface at ``point``, a leader (no arrow) to the circle at ``centre``,
    divided by a horizontal line, the label (A1) in its lower half and an area's size in its upper half."""
    r = TARGET_RADIUS * h
    if leader:
        x = 0.55 * h
        canvas.line(point[0] - x, point[1] - x, point[0] + x, point[1] + x, LINE)
        canvas.line(point[0] - x, point[1] + x, point[0] + x, point[1] - x, LINE)
        d = (point[0] - centre[0], point[1] - centre[1])
        n = math.hypot(*d)
        if n > r + 1e-6:
            edge = (centre[0] + d[0] / n * r, centre[1] + d[1] / n * r)
            canvas.line(edge[0], edge[1], point[0], point[1], LINE)
    if not body:
        return
    canvas.circle(centre[0], centre[1], r, LINE)
    canvas.line(centre[0] - r, centre[1], centre[0] + r, centre[1], LINE)
    canvas.text(centre[0], centre[1] - 0.5 * r - 0.5 * h, spec["label"], FONT, "middle")
    if spec.get("size"):
        size = min(FONT, FONT * 1.7 * r / max(sheet.text_width(spec["size"], FONT), 1e-6))
        canvas.text(centre[0], centre[1] + 0.5 * r - 0.5 * h * size / FONT, spec["size"], size, "middle")


SURFACE_SHORT = 1.4  # ISO 1302: short leg H1 = 1.4h
SURFACE_LONG = 3.0  # long leg H2 = 3h (for one line of requirement)


LINE_PITCH = 1.45  # from one requirement line to the next, in h


def _long_leg(spec: Dict[str, Any], h: float) -> float:
    """The long leg grows by a line for a second requirement (ISO 1302: H2 depends on the lines)."""
    return SURFACE_LONG * h + (LINE_PITCH * h if spec.get("second") else 0.0)


def _allowance_text(spec: Dict[str, Any]) -> str:
    return format_value(spec["allowance"]) if spec.get("allowance") else ""


def surface_size(spec: Dict[str, Any], h: float = H) -> Tuple[float, float, float]:
    """(left, right, top) extents of a surface texture symbol around its tip (local, upright)."""
    h1, h2 = SURFACE_SHORT * h, _long_leg(spec, h)
    left = h1 / TAN60
    if spec.get("allowance"):
        left = max(left, 1.2 * h / TAN60 + 0.4 * h + sheet.text_width(_allowance_text(spec), FONT))
    texts = [sheet.text_width(spec.get(k) or "", FONT) for k in ("value", "second", "method")]
    start = (h2 - 0.35 * h) / TAN60 + 0.35 * h
    right = max(h2 / TAN60 + 1.2 * h, start + max(texts) + 0.5 * h)
    if spec.get("lay"):
        right = max(right, h1 / TAN60 + 0.5 * h + 1.1 * h)
    top = h2 + (1.45 * h if spec.get("method") else 0.0)
    return left, right, top


def draw_surface(canvas: Canvas, tip: Point, spec: Dict[str, Any], angle: float = 0.0, h: float = H) -> None:
    """ISO 21920-1 / ISO 1302 surface texture symbol with its tip at ``tip``, upright when ``angle`` is 0.
    The requirement goes under the long leg's extension line (position a), the manufacturing method
    above it (c) and the lay symbol beside the V (d)."""
    at = local(tip, angle)
    h1, h2 = SURFACE_SHORT * h, _long_leg(spec, h)
    left, right, _top = surface_size(spec, h)
    short_end = (-h1 / TAN60, h1)
    top = (h2 / TAN60, h2)
    _poly(canvas, at, [short_end, (0.0, 0.0), top, (right, h2)])
    if spec["process"] == "removal_required":
        _poly(canvas, at, [short_end, (h1 / TAN60, h1)])
    elif spec["process"] == "removal_prohibited":
        _circle(canvas, at, 0.0, 2.0 * h1 / 3.0, h1 / 3.0)
    start = (h2 - 0.35 * h) / TAN60 + 0.35 * h
    if spec.get("value"):
        _text(canvas, at, angle, start, h2 - 1.35 * h, spec["value"])
    if spec.get("second"):  # position b, under a
        _text(canvas, at, angle, start, h2 - (1.35 + LINE_PITCH) * h, spec["second"])
    if spec.get("allowance"):  # position e, left of the V
        _text(canvas, at, angle, -1.2 * h / TAN60 - 0.4 * h, 0.2 * h, _allowance_text(spec), FONT, "end")
    if spec.get("all_around"):  # a circle where the long leg meets the extension line
        _circle(canvas, at, top[0], top[1], ALL_AROUND * h)
    if spec.get("method"):
        _text(canvas, at, angle, h2 / TAN60 + 0.35 * h, h2 + 0.45 * h, spec["method"])
    lay = spec.get("lay")
    if lay:
        u = h1 / TAN60 + 0.5 * h
        if lay == "=":
            _poly(canvas, at, [(u, 0.3 * h), (u + 0.9 * h, 0.3 * h)])
            _poly(canvas, at, [(u, 0.7 * h), (u + 0.9 * h, 0.7 * h)])
        elif lay == "⊥":
            _poly(canvas, at, [(u, 0.0), (u + 0.9 * h, 0.0)])
            _poly(canvas, at, [(u + 0.45 * h, 0.0), (u + 0.45 * h, h)])
        elif lay == "X":
            _poly(canvas, at, [(u, 0.0), (u + 0.9 * h, h)])
            _poly(canvas, at, [(u, h), (u + 0.9 * h, 0.0)])
        else:
            _text(canvas, at, angle, u, 0.0, lay)


# ----------------------------------------------------------------------
# bounding boxes and moving drawn items
# ----------------------------------------------------------------------

def items_box(items: Iterable[Dict[str, Any]]) -> Optional[Rect]:
    """Bounding box of canvas items (paths by their points and control points, texts by their extent)."""
    xs: List[float] = []
    ys: List[float] = []
    for it in items:
        if it["kind"] == "path":
            for seg in it["segs"]:
                xs.extend(seg[1::2])
                ys.extend(seg[2::2])
        elif it["kind"] == "text":
            a = math.radians(it.get("angle", 0.0))
            ca, sa = math.cos(a), math.sin(a)
            for u, v in ((0.0, -0.22 * it["size"]), (it["length"], -0.22 * it["size"]), (0.0, 0.75 * it["size"]),
                         (it["length"], 0.75 * it["size"])):
                xs.append(it["x"] + u * ca - v * sa)
                ys.append(it["y"] + u * sa + v * ca)
    if not xs:
        return None
    return Rect(min(xs), min(ys), max(xs), max(ys))


def shifted(items: Iterable[Dict[str, Any]], dx: float, dy: float) -> List[Dict[str, Any]]:
    """Copies of canvas items moved by (dx, dy)."""
    out = []
    for it in items:
        it = dict(it)
        if it["kind"] == "path":
            segs = []
            for seg in it["segs"]:
                coords = list(seg[1:])
                for i in range(0, len(coords), 2):
                    coords[i] += dx
                    coords[i + 1] += dy
                segs.append((seg[0],) + tuple(coords))
            it["segs"] = segs
            if it.get("arc"):
                cx, cy, r, a0, sweep = it["arc"]
                it["arc"] = (cx + dx, cy + dy, r, a0, sweep)
        elif it["kind"] == "text":
            for kx, ky in (("x", "y"), ("ax", "ay")):
                if kx in it:
                    it[kx] += dx
                    it[ky] += dy
        out.append(it)
    return out


def _segment_hits(a: Point, b: Point, r: Rect) -> bool:
    """Whether segment a-b passes through the inside of r (Liang-Barsky)."""
    t0, t1 = 0.0, 1.0
    dx, dy = b[0] - a[0], b[1] - a[1]
    for p, q in ((-dx, a[0] - r.x0), (dx, r.x1 - a[0]), (-dy, a[1] - r.y0), (dy, r.y1 - a[1])):
        if abs(p) < 1e-12:
            if q < 0:
                return False
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return False
    return t1 - t0 > 1e-9


# ----------------------------------------------------------------------
# annotations on a surface seen edge-on: placement beside the view
# ----------------------------------------------------------------------

SIDES = {"top": (0.0, 1.0), "bottom": (0.0, -1.0), "left": (-1.0, 0.0), "right": (1.0, 0.0)}


def side_of(normal: Point) -> str:
    nx, ny = normal
    if abs(ny) >= abs(nx) - 1e-9:
        return "top" if ny > 0 else "bottom"
    return "right" if nx > 0 else "left"


def _reach(p: Point, n: Point, side: str, coord: float) -> Point:
    """The point on the line from p along n where the side's coordinate reaches ``coord``."""
    k = 1 if side in ("top", "bottom") else 0
    if abs(n[k]) < 1e-9:
        return p
    t = (coord - p[k]) / n[k]
    t = max(t, 0.0)
    return (p[0] + n[0] * t, p[1] + n[1] * t)


def _level(side: str, edge: float, dist: float) -> float:
    return edge + dist if side in ("top", "right") else edge - dist


def surface_direct(normal: Point) -> bool:
    """A symbol can stand directly on the surface when it is then read from the bottom or the right."""
    angle = math.degrees(math.atan2(normal[1], normal[0])) - 90.0
    angle = (angle + 180.0) % 360.0 - 180.0
    return -1.0 <= angle <= 91.0


def draw_face_item(canvas: Canvas, spec: Dict[str, Any], place: Dict[str, Any], origin: Point = (0.0, 0.0),
                   h: float = H, body_only: bool = False, leader_only: bool = False) -> None:
    """Draw an annotation attached to a surface seen edge-on, as ``place`` says (see :func:`place_face_items`):
    'anchor' (the point on the outline), 'normal' (pointing out of the material), 'side' of the view,
    'edge' (the view's outline coordinate on that side), 'flip' and 'mode'. ``origin`` is added to
    every point (the view's centre on the sheet)."""
    ox, oy = origin
    p = (place["anchor"][0] + ox, place["anchor"][1] + oy)
    n = sheet._unit((place["normal"][0], place["normal"][1]))
    side = place["side"]
    k = 1 if side in ("top", "bottom") else 0
    edge = place["edge"] + (oy if k == 1 else ox)
    out = SIDES[side]
    flip = -1.0 if place.get("flip") else 1.0
    kind = spec["type"]
    if kind == "datum":
        side_len = TRIANGLE_SIDE * h
        apex_t = side_len * math.sqrt(3.0) / 2.0
        s0 = _reach(p, n, side, _level(side, edge, BAND_GAP))
        apex = (p[0] + n[0] * apex_t, p[1] + n[1] * apex_t)
        if (s0[0] - p[0]) * n[0] + (s0[1] - p[1]) * n[1] < apex_t + 0.8:
            s0 = (apex[0] + n[0] * 0.8, apex[1] + n[1] * 0.8)
        square = (s0[0] + out[0] * h, s0[1] + out[1] * h)
        if not leader_only:
            draw_datum(canvas, p, n, spec["letter"], h, square)
        return
    if kind == "target":
        r = TARGET_RADIUS * h
        q = _reach(p, n, side, _level(side, edge, BAND_GAP + r))
        along = (-out[1], out[0]) if side in ("top", "bottom") else (out[1], -out[0])
        k2 = 1.2 * r * flip
        centre = (q[0] + along[0] * k2, q[1] + along[1] * k2)
        draw_target(canvas, p, centre, spec, h, body=not leader_only, leader=not body_only)
        return
    if kind == "frame":
        w, fh = frame_size(spec, h)
        down = fh - h  # the leader meets the middle of the first row
        if k == 1:
            q = _reach(p, n, side, _level(side, edge, BAND_GAP + (down if side == "top" else h)))
            end = (q[0] + flip * ELBOW, q[1])
            u0 = end[0] if flip > 0 else end[0] - w
            corner = (u0, q[1] - down)
            leader = [p, q, end]
        else:
            q = _reach(p, n, side, _level(side, edge, BAND_GAP))
            corner = (q[0] if side == "right" else q[0] - w, q[1] - down)
            leader = [p, q]
        if not body_only:
            canvas.polyline(leader, LINE)
            canvas.arrow(p, (-n[0], -n[1]))
            if spec.get("all_around"):  # ISO 1101 / ASME Y14.5: a circle where the leader bends
                canvas.circle(q[0], q[1], ALL_AROUND * h, LINE)
        if not leader_only:
            draw_frame(canvas, local(corner), 0.0, 0.0, 0.0, spec, h)
        return
    # surface texture
    left, right, top = surface_size(spec, h)
    if place.get("mode") == "direct":
        angle = math.degrees(math.atan2(n[1], n[0])) - 90.0
        if not leader_only:
            draw_surface(canvas, p, spec, angle, h)
        return
    # on a leader: the symbol stands on the leader's horizontal reference line, beside the bend
    q = _reach(p, n, side, _level(side, edge, BAND_GAP + (top if side == "bottom" else 0.0)))
    ahead = flip > 0 if side in ("top", "bottom") else side == "right"
    tip = (q[0] + (left + 0.6 * h) if ahead else q[0] - (right + 0.6 * h), q[1])
    if not body_only:
        canvas.polyline([p, q, tip], LINE)
        canvas.arrow(p, (-n[0], -n[1]))
    if not leader_only:
        draw_surface(canvas, tip, spec, 0.0, h)


def _drawn(spec: Dict[str, Any], place: Dict[str, Any], h: float, **kw: Any) -> List[Dict[str, Any]]:
    c = Canvas(1.0, 1.0)
    draw_face_item(c, spec, place, h=h, **kw)
    return c.items


_TS = (0.5, 0.35, 0.65, 0.2, 0.8, 0.27, 0.73, 0.42, 0.58, 0.12, 0.88, 0.05, 0.95)


def place_face_items(entries: Sequence[Dict[str, Any]], bounds: Tuple[float, float, float, float],
                     keepouts: Sequence[Rect] = (), h: float = H) -> Dict[str, Any]:
    """Choose where the annotations on a view's surfaces go.

    ``entries``: [{'id', 'spec', 'p1', 'p2', 'normal'}], where p1-p2 is the stretch of outline that
    shows the surface (sheet mm relative to the view centre) and normal points out of the material.
    ``bounds`` (x0, x1, y0, y1) is the view's outline and ``keepouts`` are areas to keep clear
    (extension lines, callout leaders). Each symbol is tried at points along its surface, on both
    sides of its leader, standing on the surface or on a leader, and the first spot that is free of
    the view, the keep-outs and the symbols already placed is taken (else the least crowded one).

    Returns {'placed': {id: place}, 'extent': {side: mm beyond the outline}, 'boxes': {id: Rect}}.
    """
    x0, x1, y0, y1 = bounds
    view = Rect(x0, y0, x1, y1)
    edges = {"top": y1, "bottom": y0, "left": x0, "right": x1}
    taken: List[Rect] = []
    bodies: List[Rect] = []
    placed: Dict[str, Dict[str, Any]] = {}
    boxes: Dict[str, Rect] = {}
    order = sorted(range(len(entries)), key=lambda i: ({"datum": 0, "frame": 1}.get(entries[i]["spec"]["type"], 2), i))
    for i in order:
        e = entries[i]
        spec = e["spec"]
        n = sheet._unit((e["normal"][0], e["normal"][1]))
        side = side_of(n)
        p1, p2 = e["p1"], e["p2"]
        centre_x = (x0 + x1) / 2.0
        modes = ["leader"]
        if spec["type"] == "surface" and surface_direct(n):
            modes = ["direct", "leader"]
        best: Optional[Tuple[float, Dict[str, Any], Rect, Rect]] = None
        for mode in modes:
            ts = _TS if (p1[0], p1[1]) != (p2[0], p2[1]) else (0.0,)
            if spec.get("at") is not None:
                ts = (float(spec["at"]),)  # a datum target lies where it is put
            for t in ts:
                p = (p1[0] + (p2[0] - p1[0]) * t, p1[1] + (p2[1] - p1[1]) * t)
                outward = p[0] >= centre_x
                for flip in ((not outward), outward):
                    place = {"anchor": [p[0], p[1]], "normal": [n[0], n[1]], "side": side, "edge": edges[side],
                             "flip": bool(flip), "mode": mode}
                    body = items_box(_drawn(spec, place, h, body_only=True))
                    full = items_box(_drawn(spec, place, h))
                    if body is None or full is None:
                        continue
                    leader = _drawn(spec, place, h, leader_only=True)
                    cost = 0.0
                    if body.overlaps(view.expanded(-0.05)):
                        cost += 100.0
                    for o in taken:
                        if full.overlaps(o.expanded(1.0)):
                            cost += 10.0
                    for o in keepouts:
                        if body.overlaps(o):
                            cost += 5.0
                    for it in leader:
                        if it["kind"] != "path" or it.get("fill"):
                            continue
                        pts = [(s[1], s[2]) for s in it["segs"] if s[0] in ("M", "L")]
                        for a, b in zip(pts, pts[1:]):
                            if any(_segment_hits(a, b, o.expanded(0.3)) for o in bodies):
                                cost += 10.0
                    cost += abs(t - 0.5) * 0.01 + (0.5 if mode == "leader" and len(modes) > 1 else 0.0)
                    if best is None or cost < best[0]:
                        best = (cost, place, full, body)
                    if cost < 1.0 and mode == modes[0] or cost < 0.6:
                        break
                if best is not None and best[0] < 1.0:
                    break
            if best is not None and best[0] < 1.0:
                break
        if best is None:
            continue
        _cost, place, full, body = best
        placed[e["id"]] = place
        boxes[e["id"]] = full
        taken.append(full)
        bodies.append(body)
    extent = {"top": 0.0, "bottom": 0.0, "left": 0.0, "right": 0.0}
    for r in boxes.values():
        extent["top"] = max(extent["top"], r.y1 - y1)
        extent["bottom"] = max(extent["bottom"], y0 - r.y0)
        extent["left"] = max(extent["left"], x0 - r.x0)
        extent["right"] = max(extent["right"], r.x1 - x1)
    return {"placed": placed, "extent": extent, "boxes": boxes}


# ----------------------------------------------------------------------
# annotations under a dimension (features of size)
# ----------------------------------------------------------------------

def stack_extent(specs: Sequence[Dict[str, Any]], h: float = H) -> float:
    """How far frames and a datum symbol hung under a dimension reach below its line or shoulder."""
    frames = [s for s in specs if s["type"] == "frame"]
    datum = any(s["type"] == "datum" for s in specs)
    out = STACK_GAP + sum(frame_size(f, h)[1] for f in frames) if frames else 0.0
    if datum:
        out += TRIANGLE_SIDE * h * math.sqrt(3.0) / 2.0 + 0.8 * h + 2 * h
    return out


def dimension_frame(kind: str, label: Point, text_width: float, center: Optional[Point] = None,
                    u: Point = (1.0, 0.0)) -> Dict[str, Any]:
    """Where a dimension's stack starts: {'origin', 'angle', 'align'} for :func:`draw_stack`.

    kind 'radial' (diameter, radius and hole callouts: under the shoulder, from its near end), 'x'
    (horizontal: under the dimension line, centred), 'y' (vertical: beside the line, towards the view)
    or 'aligned' (along ``u``). ``label`` is the text centre as TechDraw stores it."""
    if kind == "radial":
        base_y = label[1] - 0.36 * sheet.TEXT
        shoulder = base_y - sheet.TEXT_LIFT
        right = center is None or label[0] >= center[0]
        near = label[0] - text_width / 2.0 - 1.0 if right else label[0] + text_width / 2.0 + 1.0
        return {"origin": (near, shoulder), "angle": 0.0, "align": "left" if right else "right"}
    if kind == "y":
        u = (0.0, 1.0)
    elif kind == "x":
        u = (1.0, 0.0)
    u = sheet._unit(u)
    if u[0] < -1e-9 or (abs(u[0]) <= 1e-9 and u[1] < 0):
        u = (-u[0], -u[1])
    n = (-u[1], u[0])
    origin = (label[0] - n[0] * sheet.LABEL_TO_LINE, label[1] - n[1] * sheet.LABEL_TO_LINE)
    return {"origin": origin, "angle": math.degrees(math.atan2(u[1], u[0])), "align": "center"}


def draw_stack(canvas: Canvas, specs: Sequence[Dict[str, Any]], frame: Dict[str, Any], h: float = H) -> None:
    """Feature control frames (touching, one under the other) and a datum symbol under a dimension."""
    at = local(frame["origin"], frame["angle"])
    angle = frame["angle"]
    frames = [s for s in specs if s["type"] == "frame"]
    datums = [s for s in specs if s["type"] == "datum"]
    v = -STACK_GAP if frames else 0.0
    widths = [frame_size(s, h)[0] for s in frames]
    first_u = 0.0
    for s, w in zip(frames, widths):
        u0 = {"left": 0.0, "right": -w, "center": -w / 2.0}[frame["align"]]
        if s is frames[0]:
            first_u = u0
        fh = frame_size(s, h)[1]
        draw_frame(canvas, at, angle, u0, v - fh, s, h)
        v -= fh
    for d in datums[:1]:
        if frames:
            bu = first_u + h
        else:
            bu = {"left": h, "right": -h, "center": 0.0}[frame["align"]]
        base = at(bu, v)
        down = at(bu, v - 1.0)
        direction = (down[0] - base[0], down[1] - base[1])
        th = TRIANGLE_SIDE * h * math.sqrt(3.0) / 2.0
        square = at(bu, v - th - 0.8 * h - h)
        draw_datum(canvas, base, direction, d["letter"], h, square, angle)


def stack_box(specs: Sequence[Dict[str, Any]], frame: Dict[str, Any], h: float = H) -> Optional[Rect]:
    c = Canvas(1.0, 1.0)
    draw_stack(c, specs, frame, h)
    return items_box(c.items)
