"""Design requirements: what a part has to do, kept with the project and checked by the engines.

Plain Python, tested without FreeCAD. Here are

* the store (loads and supports as *cases*, limits, process rules, the history of what was relaxed),
* the rule that a requirement is never weakened silently (:func:`weakenings`, :func:`apply_changes`),
* how a face is found again after the model changed (:func:`find_face`): face numbers move when the
  model changes, so every face is kept with what it looks like and where it sits,
* the load cases proposed from the stated use (:func:`propose`): always assumptions, never requirements
  of the user,
* the result table: a row for each requirement with its margin, and what was not checked.

No number here is a result: :mod:`requirements_check` gets those from the analysis tools.
"""

from __future__ import annotations

import copy
import json
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .registry import ToolError

FORMAT = 1
DEFAULT_SAFETY_FACTOR = 2.0
BUCKLING_FACTOR = 3.0  # what analyze_stress recommends (fem.BUCKLING_MARGIN)
MAX_CASES = 40
MAX_HISTORY = 50

# limit -> (direction, unit, what it is called, checked for each load case)
LIMITS: Dict[str, Tuple[str, str, str, bool]] = {
    "min_safety_factor": ("min", "", "Safety factor", True),
    "max_deflection_mm": ("max", "mm", "Deflection", True),
    "min_buckling_factor": ("min", "", "Buckling factor", True),
    "min_frequency_hz": ("min", "Hz", "Lowest natural frequency", False),
    "max_mass_g": ("max", "g", "Mass", False),
    "max_cost": ("max", "", "Cost per part", False),
}
CASE_LIMITS = tuple(name for name, spec in LIMITS.items() if spec[3])
# what of an analyze_stress call makes up a load case
SETUP_KEYS = ("fixed_faces", "supports", "symmetry_faces", "displacements", "springs", "loads", "gravity",
              "gravity_direction", "rotation", "temperature_change", "refine_faces")
# the keys of a setup whose items (or which themselves) name faces
FACE_LISTS = ("fixed_faces", "symmetry_faces", "refine_faces")
FACE_ITEMS = ("supports", "displacements", "springs", "loads")

GIVEN, PROPOSED, ACCEPTED = "given", "proposed", "accepted"
PASS, FAIL, UNCHECKED = "pass", "fail", "not checked"


# ----------------------------------------------------------------------
# the store
# ----------------------------------------------------------------------

def empty() -> Dict[str, Any]:
    return {"format": FORMAT, "next": 1, "object": "", "use": "", "cases": [], "limits": {}, "assumed_limits": [],
            "other_limits": [], "cost": {}, "process": {}, "rejected": [], "history": [], "last": None}


def parse(raw: Any) -> Dict[str, Any]:
    """The store from the document's text; an unreadable one starts empty."""
    try:
        data = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        data = None
    out = empty()
    if isinstance(data, dict):
        for key, default in out.items():
            value = data.get(key)
            if value is not None and (default is None or isinstance(value, type(default))):
                out[key] = value
    out["cases"] = [c for c in out["cases"] if isinstance(c, dict) and c.get("id") and isinstance(c.get("setup"), dict)]
    out["limits"] = {k: float(v) for k, v in out["limits"].items()
                     if k in LIMITS and isinstance(v, (int, float)) and not isinstance(v, bool)}
    return out


def is_empty(store: Dict[str, Any]) -> bool:
    return not (store["cases"] or store["limits"] or store["other_limits"] or store["process"])


def find_case(store: Dict[str, Any], ref: Any) -> Dict[str, Any]:
    text = str(ref or "").strip().lower()
    hits = [c for c in store["cases"] if str(c["id"]).lower() == text] or \
           [c for c in store["cases"] if str(c.get("name", "")).lower() == text]
    if len(hits) == 1:
        return hits[0]
    raise ToolError("there is no load case %r. Load cases: %s" % (
        ref, ", ".join("%s (%s)" % (c["id"], c.get("name", "")) for c in store["cases"]) or "none"))


def new_id(store: Dict[str, Any]) -> str:
    number = int(store.get("next") or 1)
    store["next"] = number + 1
    return "L%d" % number


def clean_setup(setup: Dict[str, Any]) -> Dict[str, Any]:
    return {k: copy.deepcopy(setup[k]) for k in SETUP_KEYS if setup.get(k) not in (None, [], False)}


def setup_faces(setup: Dict[str, Any]) -> List[str]:
    """Every face a setup names, once each, in order."""
    names: List[str] = []
    for key in FACE_LISTS:
        names += [str(f) for f in setup.get(key) or []]
    for key in FACE_ITEMS:
        for item in setup.get(key) or []:
            names += [str(f) for f in item.get("faces") or []]
    return list(dict.fromkeys(names))


def with_faces(setup: Dict[str, Any], now: Dict[str, str]) -> Dict[str, Any]:
    """The setup with each face under the name it has now."""
    out = copy.deepcopy(setup)
    for key in FACE_LISTS:
        if out.get(key):
            out[key] = [now.get(str(f), str(f)) for f in out[key]]
    for key in FACE_ITEMS:
        for item in out.get(key) or []:
            item["faces"] = [now.get(str(f), str(f)) for f in item.get("faces") or []]
    return out


# ----------------------------------------------------------------------
# never weaker without the user
# ----------------------------------------------------------------------

def _looser(name: str, old: Optional[float], new: Optional[float]) -> bool:
    if old is None:
        return False
    if new is None:
        return True
    return new < old - 1e-12 if LIMITS[name][0] == "min" else new > old + 1e-12


def _num(value: Optional[float]) -> str:
    return "none" if value is None else "%g" % value


def weakenings(old: Dict[str, Any], new: Dict[str, Any]) -> List[str]:
    """What ``new`` asks less of than ``old``, in words. Any change to the loads, supports, process rules or
    cost terms of an existing requirement counts: whether it is easier cannot be told for certain."""
    out: List[str] = []
    for name, value in old["limits"].items():
        if _looser(name, value, new["limits"].get(name)):
            out.append("%s: %s → %s" % (LIMITS[name][2].lower(), _num(value), _num(new["limits"].get(name))))
    stated = new["limits"].get("min_safety_factor")
    if old["cases"] and "min_safety_factor" not in old["limits"] and stated is not None and stated < DEFAULT_SAFETY_FACTOR:
        out.append("safety factor: %g (assumed until now) → %g" % (DEFAULT_SAFETY_FACTOR, stated))
    for text in old["other_limits"]:
        if text not in new["other_limits"]:
            out.append("limit dropped: %s" % text)
    now = {c["id"]: c for c in new["cases"]}
    for case in old["cases"]:
        after = now.get(case["id"])
        title = "load case %s (%s)" % (case["id"], case.get("name", ""))
        if after is None:
            out.append("%s removed" % title)
            continue
        if after["setup"] != case["setup"]:
            out.append("%s: loads or supports changed" % title)
        if (after.get("spread") or {}) != (case.get("spread") or {}) or (after.get("drop") or {}) != (case.get("drop") or {}):
            out.append("%s: its assumptions changed" % title)
        for name in CASE_LIMITS:
            before, later = case_limit(old, case, name), case_limit(new, after, name)
            if _looser(name, before, later) and not (
                    name not in (case.get("limits") or {}) and name not in (after.get("limits") or {})):
                out.append("%s, %s: %s → %s" % (title, LIMITS[name][2].lower(), _num(before), _num(later)))
    if old["process"] and new["process"] != old["process"]:
        out.append("process rules changed: %s → %s" % (process_text(old["process"]), process_text(new["process"]) or "none"))
    if old["limits"].get("max_cost") is not None and new["cost"] != old["cost"]:
        out.append("what the cost is worked out for changed: %s → %s" % (
            json.dumps(old["cost"], sort_keys=True), json.dumps(new["cost"], sort_keys=True)))
    if old["object"] and new["object"] != old["object"]:
        out.append("the part they apply to changed: %s → %s" % (old["object"], new["object"]))
    return out


def apply_changes(old: Dict[str, Any], new: Dict[str, Any], confirmed: bool, when: str, why: str = "") -> List[str]:
    """Accept ``new`` in place of ``old``: refused when it asks for less and the user has not said so; what
    was relaxed is kept in the history, which every check shows. Returns what was relaxed."""
    relaxed = weakenings(old, new)
    if relaxed and not confirmed:
        raise ToolError(
            "this would weaken what the part has to meet (%s). Only the user can decide that: ask them, and pass "
            "user_confirmed=true once they agreed. To make the part pass, change the part." % "; ".join(relaxed))
    for text in relaxed:
        new["history"].append({"when": when, "change": text, "why": str(why or "")[:200]})
    del new["history"][:-MAX_HISTORY]
    return relaxed


def case_limit(store: Dict[str, Any], case: Dict[str, Any], name: str) -> Optional[float]:
    """The limit a case is held to: its own (None there: it does not apply), else the project's. A load
    case always has a safety factor: 2 when nobody said one."""
    own = case.get("limits") or {}
    if name in own:
        return None if own[name] is None else float(own[name])
    value = store["limits"].get(name)
    if value is None and name == "min_safety_factor":
        return DEFAULT_SAFETY_FACTOR
    return value


def assumed_limit(store: Dict[str, Any], case: Optional[Dict[str, Any]], name: str) -> bool:
    if case is not None and name in (case.get("limits") or {}):
        return case.get("status") != GIVEN
    return name in store["assumed_limits"] or store["limits"].get(name) is None


# ----------------------------------------------------------------------
# finding a face again
# ----------------------------------------------------------------------
# A face is kept as {"surface", "normal" or "axis", "radius", "center", "area", "low", "high"}: its box,
# with the part's box, says where on the part it sits.

def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def length(a: Sequence[float]) -> float:
    return math.sqrt(_dot(a, a))


def unit(a: Sequence[float]) -> List[float]:
    size = length(a)
    return [x / size for x in a] if size > 0 else [0.0] * len(a)


def _relative(point: Sequence[float], box: Sequence[Sequence[float]]) -> List[float]:
    return [(p - lo) / (hi - lo) if hi - lo > 1e-9 else 0.5 for p, lo, hi in zip(point, box[0], box[1])]


SAME_PLACE = 0.03  # two faces this alike cannot be told apart by place; the same number decides
TOO_FAR = 0.35


def face_distance(old: Dict[str, Any], old_box: Any, new: Dict[str, Any], new_box: Any) -> Optional[float]:
    """How unlike two faces are (0: the same place and size), None when they are different kinds."""
    if old.get("surface") != new.get("surface"):
        return None
    if old.get("normal") and new.get("normal") and _dot(old["normal"], new["normal"]) < 0.98:
        return None
    if old.get("axis") and new.get("axis") and abs(_dot(old["axis"], new["axis"])) < 0.98:
        return None
    if old.get("hole") is not None and new.get("hole") is not None and old["hole"] != new["hole"]:
        return None
    size = length([hi - lo for lo, hi in zip(*new_box)]) or 1.0
    # a dimension that grew moves faces: near in millimetres, or at the same share of the part's box
    near = length([a - b for a, b in zip(old["center"], new["center"])]) / size
    share = length([a - b for a, b in zip(_relative(old["center"], old_box), _relative(new["center"], new_box))])
    # or at the same distance from a side of the part
    sides = length([min(abs((a - lo) - (b - nlo)), abs((hi - a) - (nhi - b))) for a, b, lo, hi, nlo, nhi in zip(
        old["center"], new["center"], old_box[0], old_box[1], new_box[0], new_box[1])]) / size
    ratio = abs(math.log(max(new["area"], 1e-9) / max(old["area"], 1e-9)))
    bend = abs(math.log(new["radius"] / old["radius"])) if old.get("radius") and new.get("radius") else 0.0
    return min(near, share, sides) + 0.05 * min(ratio, 3.0) + 0.1 * min(bend, 2.0)


def find_face(name: str, old: Dict[str, Any], old_box: Any, faces: Dict[str, Dict[str, Any]], box: Any
              ) -> Tuple[Optional[str], str]:
    """(the face's name now, a remark) for a face kept as ``old``. None when it cannot be told for certain:
    a load on the wrong face would be a wrong answer, so then nothing is checked."""
    scored = []
    for now, face in faces.items():
        d = face_distance(old, old_box, face, box)
        if d is not None:
            scored.append((d, now))
    scored.sort()
    if not scored or scored[0][0] > TOO_FAR:
        return None, "%s is not on the part any more" % name
    best = scored[0]
    alike = [n for d, n in scored if d <= best[0] + SAME_PLACE]
    if len(alike) > 1 and name not in alike:
        return None, "%s could now be %s: set the load case again" % (name, " or ".join(alike[:4]))
    found = name if name in alike else best[1]
    remark = ""
    ratio = faces[found]["area"] / max(old["area"], 1e-9)
    if ratio < 0.5 or ratio > 2.0:
        remark = "%s is now %.3g times the size it had when the load case was set" % (found, ratio)
    return found, remark


# ----------------------------------------------------------------------
# load cases nobody mentioned
# ----------------------------------------------------------------------
# Words in the stated use, and what they make likely. Every number is an assumption and is shown as one.

USES: Tuple[Dict[str, Any], ...] = (
    {"name": "people lean on it, pull it or hang things on it", "overload": 2.0, "side": 0.5, "reverse": 1.0,
     "words": "handle hook shelf chair stool seat step ladder grip pull hang hanger hanging rack railing bench stand "
              "furniture door bracket wall mount"},
    {"name": "it moves with a vehicle", "overload": 3.0, "side": 1.0, "reverse": 1.0,
     "words": "car bike bicycle motorcycle motorbike truck van vehicle boat trailer drone robot rover"},
    {"name": "a machine shakes or jerks it", "overload": 2.0, "side": 0.5, "reverse": 1.0,
     "words": "motor machine engine pump fan compressor cnc press conveyor gearbox actuator vibration"},
    {"name": "it lifts a load", "overload": 2.0, "side": 0.3, "reverse": 0.0,
     "words": "lift lifting hoist crane sling winch tow eyebolt shackle"},
    {"name": "it is carried around and can be dropped", "overload": 1.5, "side": 0.3, "reverse": 0.5, "drop": 1000.0,
     "words": "handheld portable phone tool toy remote case camera helmet controller drone carried carry pocket"},
    {"name": "it stands outside in the wind", "overload": 1.5, "side": 0.5, "reverse": 1.0,
     "words": "outdoor outdoors outside wind roof antenna sign solar garden"},
)
ANY_USE = {"overload": 1.5, "side": 0.3, "reverse": 0.5, "drop": 0.0}
OFF_CENTRE = 0.25  # of the loaded face's size: half way from its middle to its edge
# share of the book value a weak batch may have: strength, stiffness, in words
SPREAD = {"printed": (0.6, 0.9, "printed parts are weaker across the layers"),
          "plastic": (0.85, 0.9, "plastics vary between batches, and soften when warm"),
          "": (0.9, 0.95, "book values are typical ones; a batch can be weaker")}
TOLERANCE_BANDS = ((6.0, 0.1), (30.0, 0.2), (120.0, 0.3), (400.0, 0.5), (1000.0, 0.8), (float("inf"), 1.2))


def tolerance_of(size: float, process: str = "") -> float:
    """What a dimension without a tolerance of its own may be off by, in mm: ISO 2768-m; prints at least 0.2."""
    band = next(t for limit, t in TOLERANCE_BANDS if abs(size) <= limit)
    return max(band, 0.2) if process in ("FDM", "SLA") else band


def use_profile(use: str) -> Tuple[Dict[str, float], List[str]]:
    """(the assumptions for a use described in words, what was recognised in it)."""
    words = set(re.findall(r"[a-z]+", str(use or "").lower()))
    words |= {w[:-1] for w in words if w.endswith("s")}
    profile, names = dict(ANY_USE), []
    for entry in USES:
        if words & set(entry["words"].split()):
            names.append(entry["name"])
            for key in profile:
                profile[key] = max(profile[key], float(entry.get(key, 0.0)))
    return profile, names


def _scaled(setup: Dict[str, Any], factor: float) -> Dict[str, Any]:
    """The setup with its loads ``factor`` times as large (-1: the other way round)."""
    out = copy.deepcopy(setup)
    for load in out.get("loads") or []:
        if load.get("moment") is not None:
            load["moment"] = [c * factor for c in load["moment"]]
        elif load.get("pressure") is not None:
            load["pressure"] *= factor
        elif load.get("torque") is not None:
            load["torque"] *= factor
        elif load.get("force") is not None:
            if factor < 0 and load.get("direction") is not None:
                load["direction"] = [-c for c in load["direction"]]
                load["force"] *= -factor
            else:
                load["force"] *= factor
    return out


def _direction(load: Dict[str, Any], faces: Dict[str, Dict[str, Any]]) -> Optional[List[float]]:
    """The unit direction of a force; one without a direction pushes into its (single, flat) face."""
    if load.get("direction") is not None:
        return unit(load["direction"])
    normals = [faces.get(f, {}).get("normal") for f in load.get("faces") or []]
    return [-c for c in normals[0]] if len(normals) == 1 and normals[0] else None


def centre_of(names: Sequence[str], faces: Dict[str, Dict[str, Any]]) -> Optional[List[float]]:
    known = [faces[n] for n in names if n in faces]
    area = sum(f["area"] for f in known)
    return [sum(f["center"][k] * f["area"] for f in known) / area for k in range(3)] if area > 0 else None


def held_faces(setup: Dict[str, Any]) -> List[str]:
    return list(setup.get("fixed_faces") or []) + [f for key in ("supports", "springs") for item in setup.get(key) or []
                                                   for f in item.get("faces") or []]


AXES = {"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)}


def reach(setup: Dict[str, Any], faces: Dict[str, Dict[str, Any]]) -> List[float]:
    """For each force of a setup, how far from the supports it acts, measured across its direction (the
    lever that bends the part). A redesign must not make the part pass by shortening it."""
    held = centre_of(held_faces(setup), faces)
    out = []
    for load in setup.get("loads") or []:
        if load.get("force") is None or load.get("moment") is not None:
            continue
        d = _direction(load, faces)
        at = load.get("point") or centre_of(load.get("faces") or [], faces)
        if d is None or at is None or held is None:
            continue
        arm = [a - b for a, b in zip(at, held)]
        along = _dot(arm, d)
        out.append(length([a - along * c for a, c in zip(arm, d)]))
    return out


def propose(use: str, process: str, cases: Sequence[Dict[str, Any]], facts: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Load cases the user did not give, worked out from those they gave and the stated use. ``facts``:
    "faces" {name: face}, "box" the part's box, "plastic" (bool), "drop_faces" {what: face name},
    "parameters" (bool: the part has dimensions to take to their tolerance).
    Returns (cases without ids, remarks). Each says why it is likely and what was assumed."""
    profile, names = use_profile(use)
    faces = facts["faces"]
    size = length([hi - lo for lo, hi in zip(*facts["box"])])
    told = " (%s)" % "; ".join(names) if names else " (the use says nothing more exact)"
    remarks = [] if names else [
        "the stated use names nothing these proposals know, so they are general ones: say what the part is for "
        "(a shelf, a bike, a hand tool) for closer ones"]
    out: List[Dict[str, Any]] = []

    def add(base: Dict[str, Any], kind: str, name: str, why: str, setup: Dict[str, Any], limits: Optional[Dict[str, Any]] = None,
            **extra: Any) -> None:
        several = len(usable) > 1 and kind != "drop"
        out.append(dict({"kind": kind, "of": base.get("id", ""), "name": name + (" (%s)" % base["name"] if several else ""),
                         "why": why, "setup": clean_setup(setup), "limits": dict(base.get("limits") or {}, **(limits or {}))},
                        **extra))

    # an extreme that happens once: nothing may bend for good, but it need not keep the everyday margins
    once = {"min_safety_factor": 1.0, "max_deflection_mm": None, "min_buckling_factor": None}
    usable = [c for c in cases if c.get("status") == GIVEN and c["setup"].get("loads")]
    if len(usable) > 2:
        remarks.append("proposals were made for the first two of %d load cases: %s" % (
            len(usable), ", ".join(c["name"] for c in usable[:2])))
        usable = usable[:2]
    if not usable:
        remarks.append("no load case with a load was given, so there is nothing to vary: set one first")
    factor = profile["overload"]
    strength, stiffness, reason = SPREAD["printed" if process in ("FDM", "SLA") else "plastic" if facts.get("plastic") else ""]
    for base in usable:
        setup = base["setup"]
        forces = [ld for ld in setup["loads"] if ld.get("force") is not None and ld.get("moment") is None
                  and ld.get("torque") is None and _direction(ld, faces) is not None]
        main = max(forces, key=lambda ld: abs(ld["force"])) if forces else None
        if main is not None:
            d = _direction(main, faces) or [0.0, 0.0, 0.0]
            across = [a for a, v in AXES.items() if abs(_dot(v, d)) < 0.5]
            push = profile["side"] * abs(main["force"])
            for axis in across:
                side = copy.deepcopy(setup)
                extra = {"faces": list(main["faces"]), "force": push, "direction": list(AXES[axis])}
                if main.get("point") is not None:
                    extra["point"] = list(main["point"])
                side["loads"].append(extra)
                add(base, "side", "Pushed sideways along %s" % axis,
                    "Loads are rarely exactly straight%s. Assumed: %g N sideways (%d %% of the load) on top of it."
                    % (told, push, round(100 * profile["side"])), side)
            at = centre_of(main["faces"], faces)
            if at is not None and not main.get("bearing") and main.get("point") is None:
                held = centre_of(held_faces(setup), faces)
                low = [min(faces[f]["low"][k] for f in main["faces"] if f in faces) for k in range(3)]
                high = [max(faces[f]["high"][k] for f in main["faces"] if f in faces) for k in range(3)]
                for axis in across:
                    k = "XYZ".index(axis)
                    shift = OFF_CENTRE * (high[k] - low[k])
                    if shift < 0.01 * size:
                        continue
                    away = held is None or at[k] >= held[k] - 1e-6
                    point = list(at)
                    point[k] += shift if away else -shift
                    moved = copy.deepcopy(setup)
                    target = moved["loads"][setup["loads"].index(main)]
                    target.update({"direction": d, "point": [round(c, 4) for c in point]})
                    add(base, "off-centre", "Off centre along %s" % axis,
                        "The load may not sit in the middle. Assumed: it acts %.3g mm off the middle of its face, half "
                        "way to the edge." % shift, moved)
        else:
            remarks.append("%s has no force to turn or move (a pressure, torque or moment): only its size was varied"
                           % base["name"])
        if profile["reverse"] > 0:
            add(base, "reversed", "The other way round",
                "The load can come from the other side%s. Assumed: %d %% of it, reversed. What is pulled is then "
                "pushed, so buckling is checked too." % (told, round(100 * profile["reverse"])),
                _scaled(setup, -profile["reverse"]), {"min_buckling_factor": BUCKLING_FACTOR})
        add(base, "overload", "%g times the load" % factor,
            "Parts get loaded beyond what they were made for%s. Assumed: %g times the load, once; nothing may bend "
            "for good." % (told, factor), _scaled(setup, factor), once)
        add(base, "spread", "Overload on a weak, thin part",
            "Everything against it at once. Assumed: %g times the load, a material with %d %% of its book strength and "
            "%d %% of its stiffness (%s)%s; nothing may bend for good." % (
                factor, round(100 * strength), round(100 * stiffness), reason,
                ", and its dimensions at the thin end of their tolerance (ISO 2768-m%s)" % (
                    ", at least 0.2 mm for a print" if process in ("FDM", "SLA") else "") if facts.get("parameters") else ""),
            _scaled(setup, factor), once,
            spread={"strength": strength, "stiffness": stiffness, "tolerance": bool(facts.get("parameters"))})
    if profile["drop"] > 0 and facts.get("drop_faces"):
        for what, face in list(facts["drop_faces"].items())[:1]:
            add(usable[0] if usable else {"limits": {}}, "drop", "Dropped %s" % what,
                "It is carried around, so it gets dropped. Assumed: it falls %g m onto a hard floor and lands flat on %s; "
                "nothing may bend for good. This estimate is on the high side." % (profile["drop"] / 1000.0, face),
                {}, once, drop={"impact_faces": [face], "height_mm": profile["drop"]})
    return out, remarks


# ----------------------------------------------------------------------
# the result table
# ----------------------------------------------------------------------

ORIGIN = {GIVEN: "yours", ACCEPTED: "assumption you accepted", PROPOSED: "assumption, not confirmed"}


def row(key: str, name: str, needed: str, found: Any, status: str, origin: str, group: str, margin: Optional[float] = None,
        note: str = "", **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"key": key, "requirement": name, "needed": needed, "found": found, "status": status,
                           "margin_percent": None if margin is None else round(100.0 * margin, 1), "origin": origin,
                           "group": group}
    if note:
        out["note"] = note
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


def limit_row(key: str, name: str, op: str, limit: float, value: Optional[float], unit_: str, origin: str, group: str,
              note: str = "", missing: str = "", **extra: Any) -> Dict[str, Any]:
    """A row for a number against a limit. The margin is how far the number is on the right side of it, as
    a share of the limit; ``value`` None: not checked, because of ``missing``."""
    tail = " " + unit_ if unit_ else ""
    needed = "%s %g%s" % ("at least" if op == "min" else "at most", limit, tail)
    if value is None or not math.isfinite(value):
        return row(key, name, needed, None, UNCHECKED, origin, group, None, missing or "no result", **extra)
    margin = (value / limit - 1.0 if op == "min" else 1.0 - value / limit) if limit else (0.0 if value == limit else
                                                                                      1.0 if (value > limit) == (op == "min") else -1.0)
    ok = value >= limit if op == "min" else value <= limit
    return row(key, name, needed, "%.4g%s" % (value, tail), PASS if ok else FAIL, origin, group, margin, note,
               value=value, limit=limit, op=op, **extra)


def margin_text(r: Dict[str, Any]) -> str:
    margin = r["margin_percent"]
    return "–" if margin is None else "over +1000 %" if margin > 1000 else "%+g %%" % margin


def verdict(rows: Sequence[Dict[str, Any]], group: str) -> str:
    """"pass", "fail", "incomplete" (nothing failed, but something was not checked) or "none"."""
    mine = [r for r in rows if r["group"] == group]
    if not mine:
        return "none"
    if any(r["status"] == FAIL for r in mine):
        return "fail"
    return "incomplete" if any(r["status"] == UNCHECKED for r in mine) else "pass"


def _count(rows: Sequence[Dict[str, Any]], group: str) -> str:
    mine = [r for r in rows if r["group"] == group]
    return "%d of %d met" % (sum(1 for r in mine if r["status"] == PASS), len(mine))


def tightest(rows: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    known = [r for r in rows if r["margin_percent"] is not None]
    return min(known, key=lambda r: r["margin_percent"]) if known else None


def row_text(r: Dict[str, Any]) -> str:
    text = "%s: %s, %s" % (r["requirement"], r["found"] if r["found"] is not None else "not checked", r["needed"])
    return text + (" (margin %s)" % margin_text(r) if r["margin_percent"] is not None else "")


def summary(label: str, rows: Sequence[Dict[str, Any]]) -> str:
    """The outcome in a few plain sentences, the user's own requirements first and apart from the assumed."""
    words = {"pass": "meets your requirements", "fail": "does not meet your requirements",
             "incomplete": "was not checked against all of your requirements", "none": "has no confirmed requirements"}
    own = [r for r in rows if r["group"] == "requirements"]
    lines = ["%s %s%s." % (label, words[verdict(rows, "requirements")], " (%s)" % _count(rows, "requirements") if own else "")]
    for r in own:
        if r["status"] == FAIL:
            lines.append("Not met: %s." % row_text(r))
    least = tightest(own)
    if least is not None and verdict(rows, "requirements") == "pass":
        lines.append("Tightest: %s." % row_text(least))
    if any(r["group"] == "assumptions" for r in rows):
        lines.append("Under the load cases I assumed: %s." % _count(rows, "assumptions"))
        bad = sorted((r for r in rows if r["group"] == "assumptions" and r["status"] == FAIL),
                     key=lambda r: r["margin_percent"] if r["margin_percent"] is not None else 0.0)
        if bad:
            lines.append("Would fail: %s%s." % ("; ".join(row_text(r) for r in bad[:3]),
                                                "; and %d more" % (len(bad) - 3) if len(bad) > 3 else ""))
    missed = [r for r in rows if r["status"] == UNCHECKED]
    if missed:
        lines.append("Not checked: %s." % "; ".join("%s (%s)" % (r["requirement"], r.get("note", "")) for r in missed))
    return " ".join(lines)


def process_text(process: Dict[str, Any]) -> str:
    if not process:
        return ""
    rest = ", ".join("%s %s" % (k.replace("_", " "), v) for k, v in process.items() if k != "process")
    return str(process.get("process", "")) + (" (%s)" % rest if rest else "")


def markdown(result: Dict[str, Any]) -> str:
    """The table for the answer or a report."""
    lines = ["| Requirement | Needed | Found | Margin | Result | Whose |", "|---|---|---|---|---|---|"]
    for r in result["rows"]:
        lines.append("| %s | %s | %s | %s | %s | %s |" % (
            str(r["requirement"]).replace("|", "/"), r["needed"], r["found"] if r["found"] is not None else "–",
            margin_text(r), r["status"], r["origin"]))
    return "\n".join(lines)
