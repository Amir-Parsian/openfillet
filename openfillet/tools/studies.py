"""Saved simulation studies: every analysis that ran, kept in the document.

A *study* is one successful run of a study tool (:data:`STUDY_TOOLS`) with its setup: the tool, its
arguments, the result's summary line and a few key numbers, when it ran, and a fingerprint of the
geometry it ran on. The tool context records one after every such run (``FreeCADContext.invoke`` calls
:func:`record_run`), so a tool needs nothing of its own to be listed: adding its name to
:data:`STUDY_TOOLS` is enough. Running the same tool with the same arguments again updates its study.

The studies are a JSON string in a hidden property of the document (:data:`PROPERTY`), saved in the
FCStd file. A document's own properties are not part of FreeCAD's undo steps, so undoing a change to
the model leaves the list as it is and marks the studies of the changed part ``stale``; the web
app's versions hold the whole file, so there the list goes back and forth with the model.

``simulation_studies`` lists the studies, runs them again with their stored setup (through the tool
context, like any tool call, and reporting old and new key numbers side by side), renames and deletes
them. The web app's Simulations panel is built on it.

The bookkeeping (what is stored, how runs are compared) is plain Python; only reading the document
and fingerprinting shapes touch FreeCAD.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .registry import ToolError, ToolOutput, ToolRegistry, enum, string

#: The tools whose runs are kept as studies. A new analysis tool is added here and nowhere else.
STUDY_TOOLS: Tuple[str, ...] = ("analyze_stress", "simulate_dynamics", "analyze_heat", "analyze_vibration",
                               "analyze_assembly_stress", "analyze_flow")

PROPERTY = "CopilotStudies"
FORMAT = 1
MAX_STUDIES = 40
MAX_NUMBERS = 6
MAX_SUMMARY = 600
MAX_NAME = 80
RERUN_TIME_LIMIT = 900.0  # seconds: "rerun all" starts no further study after this

MISSING = "missing"  # the fingerprint of a target that is not in the document any more

STATE = "studies"  # ctx.state: the studies of a context whose document cannot keep them
#: ctx.state entries that hold a result for the web app's 3D view, and what the page calls them. The
#: entry of the run that made a study is stamped with the study's id (see _stamp_views).
VIEW_STATES: Tuple[Tuple[str, str], ...] = (("fem_view", "results"), ("simulation_view", "playback"))
#: Study tools whose result has nothing for the 3D view (a picture and numbers only): the list says so
#: (``no_view``) and the app offers no Show for them.
NO_VIEW_TOOLS: Tuple[str, ...] = ("analyze_assembly_stress",)

#: Study tools whose whole result is kept with the study, because it belongs to no single part:
#: stress_results reads it (:func:`last_results`). Only the newest run of each analysis of the same parts
#: keeps it.
RESULT_TOOLS: Tuple[str, ...] = ("analyze_assembly_stress",)

#: Arguments that only say which files and pictures a run writes. A study is kept, compared and run
#: again without them (a rerun writes no files), so an output path can neither make two studies of
#: one setup nor fail a rerun because the file exists.
OUTPUT_ARGUMENTS: Tuple[str, ...] = ("csv", "path", "overwrite")
TOOL_OUTPUT_ARGUMENTS: Dict[str, Tuple[str, ...]] = {
    "simulate_dynamics": ("frames", "view", "report"),
    "analyze_stress": ("view",),
    "analyze_heat": ("view",),
    "analyze_vibration": ("view",),
    "analyze_assembly_stress": ("view",),
    # the camera and the cut of its picture, and the new folder a run can keep its OpenFOAM case in
    "analyze_flow": ("view", "section_point", "section_normal", "keep_case"),
}
#: Arguments that name what a study is about, in the order they are looked for.
TARGET_ARGUMENTS: Tuple[str, ...] = ("object", "assembly", "body", "part")
#: The argument of a study of several objects (analyze_assembly_stress): its target is their names
#: joined by TARGET_SEPARATOR, which no FreeCAD object name contains.
TARGETS_ARGUMENT = "objects"
TARGET_SEPARATOR = ","

#: What a study is called until it is renamed: "<title>: <target>".
TITLES: Dict[str, str] = {"analyze_stress": "Stress", "simulate_dynamics": "Dynamics", "analyze_heat": "Heat",
                          "analyze_vibration": "Vibration response", "analyze_assembly_stress": "Assembly stress",
                          "analyze_flow": "Flow"}
ANALYSIS_TITLES: Dict[str, str] = {"modal": "Vibration modes", "buckling": "Buckling"}

#: tool -> (name, unit, path into the result). The first MAX_NUMBERS that the result has are kept.
KEY_NUMBERS: Dict[str, Tuple[Tuple[str, str, str], ...]] = {
    "analyze_stress": (
        ("max von Mises stress", "MPa", "stress.max_von_mises_mpa"),
        ("max displacement", "mm", "displacement.max_displacement_mm"),
        ("safety factor", "", "safety.safety_factor"),
        ("max plastic strain", "%", "plasticity.max_plastic_strain_percent"),
        ("fatigue safety factor", "", "fatigue.safety_factor"),
        ("first natural frequency", "Hz", "frequencies_hz.0"),
        ("lowest buckling factor", "", "lowest_buckling_factor"),
        ("max temperature", "°C", "temperature.max_c"),
    ),
    "analyze_heat": (
        ("max temperature", "°C", "temperature.max_c"),
        ("min temperature", "°C", "temperature.min_c"),
        ("mean temperature", "°C", "temperature.mean_c"),
        ("thermal resistance", "K/W", "thermal_resistance.k_per_w"),
        ("margin to the temperature limit", "K", "limit.margin_k"),
        ("heat stored", "J", "heat_stored_j"),
    ),
    "analyze_vibration": (
        ("max von Mises stress", "MPa", "stress.max_von_mises_mpa"),
        ("max displacement", "mm", "displacement.max_displacement_mm"),
        ("safety factor", "", "safety.safety_factor"),
        ("worst frequency", "Hz", "frequency_hz"),
        ("first natural frequency", "Hz", "natural_frequencies_hz.0"),
    ),
    "analyze_assembly_stress": (
        ("max von Mises stress", "MPa", "stress.max_von_mises_mpa"),
        ("max displacement", "mm", "displacement.max_displacement_mm"),
        ("safety factor", "", "safety.safety_factor"),
        ("worst frequency", "Hz", "frequency_hz"),
        ("first natural frequency", "Hz", "frequencies_hz.0"),
        ("lowest buckling factor", "", "lowest_buckling_factor"),
    ),
    "analyze_flow": (  # a flow around a part has the first three, a flow through one the next three
        ("drag", "N", "drag_n"),
        ("lift", "N", "lift_n"),
        ("drag coefficient", "", "drag_coefficient"),
        ("pressure drop", "Pa", "pressure_drop_pa"),
        ("total pressure loss", "Pa", "total_pressure_loss_pa"),
        ("loss coefficient", "", "loss_coefficient"),
        ("max speed", "m/s", "max_speed_m_s"),
    ),
}
_UNITS = (("_mpa", "MPa"), ("_gpa", "GPa"), ("_mm_s", "mm/s"), ("_deg_s", "deg/s"), ("_m_s2", "m/s²"), ("_mm", "mm"),
          ("_nm", "N·m"), ("_hz", "Hz"), ("_kg", "kg"), ("_deg", "deg"), ("_pct", "%"), ("_percent", "%"), ("_n", "N"),
          ("_j", "J"), ("_w", "W"), ("_c", "°C"), ("_k", "K"), ("_s", "s"), ("_g", "g"))
_SKIPPED_KEYS = ("time_s", "seconds", "notes", "warnings", "series", "mesh", "samples", "plot", "csv", "frames",
                 "time_step_ms", "gravity_m_s2", "restored", "end_placements", "material", "loads", "supports")


# ----------------------------------------------------------------------
# plain data: arguments, numbers, names
# ----------------------------------------------------------------------

def clean(value: Any) -> Any:
    """``value`` as plain JSON data (what is stored)."""
    return json.loads(json.dumps(value, default=str))


def study_arguments(tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """The arguments a study keeps: without output files and pictures, without unset values."""
    skip = set(OUTPUT_ARGUMENTS) | set(TOOL_OUTPUT_ARGUMENTS.get(tool, ()))
    return clean({k: v for k, v in (args or {}).items() if k not in skip and v is not None})


def arguments_key(tool: str, args: Dict[str, Any]) -> str:
    """Equal for two runs of the same tool with the same setup."""
    text = json.dumps([tool, args], sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if value == value and abs(value) != float("inf") else None


def _dig(data: Any, path: str) -> Any:
    for step in path.split("."):
        if isinstance(data, dict):
            data = data.get(step)
        elif isinstance(data, list) and step.isdigit() and int(step) < len(data):
            data = data[int(step)]
        else:
            return None
    return data


def _unit_of(key: str) -> Tuple[str, str]:
    """("max von mises", "MPa") from "max_von_mises_mpa"."""
    low = key.lower()
    for suffix, unit in _UNITS:
        if low.endswith(suffix) and len(low) > len(suffix):
            return key[:-len(suffix)].replace("_", " "), unit
    return key.replace("_", " "), ""


def _dynamics_numbers(result: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []

    def add(name: str, unit: str, value: Any) -> None:
        number = _number(value)
        if number is not None:
            out.append({"name": name, "unit": unit, "value": number})

    add("simulated", "s", result.get("simulated_s"))
    for joint in result.get("joints") or []:
        if not isinstance(joint, dict):
            continue
        label = str(joint.get("joint") or "joint")
        for kind in ("angle", "travel"):
            axis = joint.get(kind)
            if not isinstance(axis, dict):
                continue
            unit = str(axis.get("unit") or ("deg" if kind == "angle" else "mm"))
            add("%s end" % label, unit, axis.get("end"))
            add("%s max speed" % label, unit + "/s", axis.get("max_speed"))
            for effort, effort_unit in (("drive_torque_Nm", "N·m"), ("drive_force_N", "N")):
                if isinstance(axis.get(effort), dict):
                    add("%s drive peak" % label, effort_unit, axis[effort].get("peak"))
        if isinstance(joint.get("force_N"), dict):
            add("%s force peak" % label, "N", joint["force_N"].get("peak"))
    if not result.get("joints"):
        for part in result.get("moving") or []:
            if isinstance(part, dict):
                add("%s moved" % part.get("part"), "mm", part.get("moved_mm"))
                add("%s max speed" % part.get("part"), "mm/s", part.get("max_speed_mm_s"))
    return out


NUMBER_READERS: Dict[str, Callable[[Dict[str, Any]], List[Dict[str, Any]]]] = {
    "simulate_dynamics": _dynamics_numbers,
}


def _generic_numbers(result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The first numbers of a result, for a tool without an entry in KEY_NUMBERS: named by their keys."""
    out: List[Dict[str, Any]] = []

    def walk(data: Any, prefix: str, depth: int) -> None:
        if len(out) >= MAX_NUMBERS or depth > 2 or not isinstance(data, dict):
            return
        for key, value in data.items():
            if len(out) >= MAX_NUMBERS:
                return
            if key in _SKIPPED_KEYS:
                continue
            number = _number(value)
            if number is not None:
                name, unit = _unit_of(str(key))
                out.append({"name": (prefix + name).strip(), "unit": unit, "value": number})
            elif isinstance(value, dict):
                walk(value, "%s%s " % (prefix, str(key).replace("_", " ")), depth + 1)

    walk(result, "", 0)
    return out


def key_numbers(tool: str, result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A few numbers that say how a run came out: [{name, unit, value}], the same names every run."""
    if tool in NUMBER_READERS:
        numbers = NUMBER_READERS[tool](result)
    elif tool in KEY_NUMBERS:
        numbers = []
        for name, unit, path in KEY_NUMBERS[tool]:
            value = _number(_dig(result, path))
            if value is not None:
                numbers.append({"name": name, "unit": unit, "value": value})
    else:
        numbers = _generic_numbers(result)
    return numbers[:MAX_NUMBERS]


def show_number(value: Any) -> str:
    number = _number(value)
    if number is None:
        return "–"
    text = "%.4g" % number
    return "0" if text in ("-0", "0") else text


def numbers_text(numbers: List[Dict[str, Any]], limit: int = 3) -> str:
    return ", ".join("%s %s%s" % (n["name"], show_number(n["value"]), " " + n["unit"] if n.get("unit") else "")
                     for n in numbers[:limit])


def summary_of(tool: str, result: Dict[str, Any], numbers: List[Dict[str, Any]]) -> str:
    """The result's own summary line; without one, the stop reason and the key numbers."""
    text = result.get("summary")
    if not isinstance(text, str) or not text.strip():
        parts = []
        if isinstance(result.get("stopped"), str):
            parts.append(result["stopped"])
        if numbers:
            parts.append(numbers_text(numbers, 4))
        if result.get("at_rest_at_end") is True:
            parts.append("at rest at the end")
        text = "; ".join(parts) or "ran"
        text = text[:1].upper() + text[1:] + "."
    text = " ".join(text.split())
    return text if len(text) <= MAX_SUMMARY else text[:MAX_SUMMARY - 1].rstrip() + "…"


def default_name(tool: str, args: Dict[str, Any], label: str) -> str:
    title = ANALYSIS_TITLES.get(str(args.get("analysis") or "")) or TITLES.get(tool)
    if not title:
        title = tool.replace("_", " ")
        title = title[:1].upper() + title[1:]
    return ("%s: %s" % (title, label) if label else title)[:MAX_NAME]


def compare(old: List[Dict[str, Any]], new: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Old and new key numbers side by side: [{name, unit, old, new}] in the new run's order, then
    the numbers only the old run had."""
    before = {n["name"]: n for n in old}
    out = [{"name": n["name"], "unit": n.get("unit", ""), "old": (before.get(n["name"]) or {}).get("value"),
            "new": n["value"]} for n in new]
    seen = {n["name"] for n in new}
    out += [{"name": n["name"], "unit": n.get("unit", ""), "old": n["value"], "new": None}
            for n in old if n["name"] not in seen]
    return out


def changes_text(changes: List[Dict[str, Any]], limit: int = 4) -> str:
    """"safety factor 2.1 → 1.6, max displacement 0.12 → 0.15 mm"."""
    parts = []
    for c in changes[:limit]:
        unit = " " + c["unit"] if c.get("unit") else ""
        if c["old"] is None:
            parts.append("%s %s%s (new)" % (c["name"], show_number(c["new"]), unit))
        elif show_number(c["old"]) == show_number(c["new"]):
            parts.append("%s %s%s (unchanged)" % (c["name"], show_number(c["new"]), unit))
        else:
            parts.append("%s %s → %s%s" % (c["name"], show_number(c["old"]), show_number(c["new"]), unit))
    return ", ".join(parts)


def age_text(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 45:
        return "just now"
    if seconds < 3600:
        return "%d min ago" % max(1, int(round(seconds / 60.0)))
    if seconds < 86400:
        return "%d h ago" % max(1, int(round(seconds / 3600.0)))
    days = int(round(seconds / 86400.0))
    return "%d day%s ago" % (days, "" if days == 1 else "s")


# ----------------------------------------------------------------------
# the store: {"format", "next", "runs", "studies": [...]}
# ----------------------------------------------------------------------

def empty_store() -> Dict[str, Any]:
    """``next`` numbers the ids, ``runs`` counts the runs (a study's ``order`` is the run that last
    wrote it: what "newest" means when two ran in the same moment)."""
    return {"format": FORMAT, "next": 1, "runs": 0, "studies": []}


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _order(study: Dict[str, Any]) -> Tuple[int, float]:
    return (_int(study.get("order")), float(study.get("ran_at") or 0))


def parse_store(raw: Any) -> Dict[str, Any]:
    """The store from the property's text; an unreadable one starts empty."""
    try:
        data = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("studies"), list):
        return empty_store()
    studies = [s for s in data["studies"] if isinstance(s, dict) and s.get("id") and s.get("tool")]
    highest = max([int(str(s["id"])[1:]) for s in studies if str(s["id"])[1:].isdigit()] or [0])
    runs = max([_int(data.get("runs"))] + [_int(s.get("order")) for s in studies])
    return {"format": FORMAT, "next": max(_int(data.get("next"), 1), highest + 1), "runs": runs, "studies": studies}


def _unique_name(studies: List[Dict[str, Any]], name: str, but: Optional[Dict[str, Any]] = None) -> str:
    taken = {str(s.get("name", "")).lower() for s in studies if s is not but}
    if name.lower() not in taken:
        return name
    for i in range(2, len(studies) + 3):
        candidate = "%s (%d)" % (name[:MAX_NAME - 6], i)
        if candidate.lower() not in taken:
            return candidate
    return name


def upsert(store: Dict[str, Any], tool: str, arguments: Dict[str, Any], target: str, label: str, summary: str,
           numbers: List[Dict[str, Any]], fingerprint: Optional[str], now: float
           ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """Record a run: updates the study of the same tool and arguments, else adds one. Returns the
    study and a copy of what it was before (None for a new one). Keeps the newest MAX_STUDIES."""
    key = arguments_key(tool, arguments)
    studies = store["studies"]
    entry = next((s for s in studies if s.get("key") == key and s.get("tool") == tool), None)
    previous = dict(entry) if entry is not None else None
    if entry is None:
        entry = {"id": "s%d" % store["next"], "tool": tool, "key": key, "runs": 0, "renamed": False}
        store["next"] += 1
        studies.append(entry)
    store["runs"] = _int(store.get("runs")) + 1
    entry.update({"arguments": arguments, "target": target, "target_label": label, "summary": summary,
                  "numbers": numbers, "fingerprint": fingerprint, "ran_at": round(float(now), 3),
                  "runs": _int(entry.get("runs")) + 1, "order": store["runs"]})
    if not entry.get("renamed") or not entry.get("name"):
        entry["name"] = _unique_name(studies, default_name(tool, arguments, label), entry)
    if len(studies) > MAX_STUDIES:
        oldest = sorted((s for s in studies if s is not entry), key=_order)
        for s in oldest[:len(studies) - MAX_STUDIES]:
            studies.remove(s)
    return entry, previous


def find(studies: List[Dict[str, Any]], ref: Any) -> Dict[str, Any]:
    """The study with this id or name (any case; a part of the name if only one study has it)."""
    text = str(ref or "").strip()
    known = ", ".join("%s (%s)" % (s["id"], s.get("name", "")) for s in studies) or "none"
    if not text:
        raise ToolError("pass 'study': the id or name of a study. Studies: %s" % known)
    low = text.lower()
    for match in (lambda s: str(s["id"]).lower() == low, lambda s: str(s.get("name", "")).lower() == low):
        hits = [s for s in studies if match(s)]
        if len(hits) == 1:
            return hits[0]
    hits = [s for s in studies if low in str(s.get("name", "")).lower()]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise ToolError("several studies match %r (%s); pass the id" % (
            text, ", ".join("%s: %s" % (s["id"], s.get("name", "")) for s in hits)))
    raise ToolError("there is no study %r. Studies: %s" % (text, known))


def is_stale(study: Dict[str, Any], current: Optional[str]) -> bool:
    old = study.get("fingerprint")
    return bool(old is not None and current is not None and old != current)


def public(study: Dict[str, Any], now: float, current: Optional[str] = None, view: str = "") -> Dict[str, Any]:
    """A study as the list shows it."""
    ran = float(study.get("ran_at") or 0)
    out: Dict[str, Any] = {
        "id": study["id"], "name": study.get("name") or study["id"], "tool": study["tool"],
        "target": study.get("target") or "", "target_label": study.get("target_label") or "",
        "summary": study.get("summary") or "", "numbers": list(study.get("numbers") or []),
        "ran_at": datetime.datetime.fromtimestamp(ran).replace(microsecond=0).isoformat() if ran else "",
        "age": age_text(now - ran) if ran else "", "runs": int(study.get("runs") or 1),
        "stale": is_stale(study, current),
    }
    if current == MISSING:
        out["missing"] = True
        out["note"] = "%s is not in the model any more" % (study.get("target_label") or study.get("target") or "its part")
    elif out["stale"]:
        out["note"] = "the model has changed since this run; rerun it for current results"
    if view:
        out["view"] = view
    if study["tool"] in NO_VIEW_TOOLS:
        out["no_view"] = True
    return out


# ----------------------------------------------------------------------
# the document: where the studies are kept, what they ran on
# ----------------------------------------------------------------------


def _document(ctx: Any) -> Any:
    get = getattr(ctx, "active_doc", None)
    if get is None:
        return None
    try:
        return get()
    except ToolError:
        return None


def load(ctx: Any) -> Dict[str, Any]:
    doc = _document(ctx)
    if doc is not None and PROPERTY in (getattr(doc, "PropertiesList", None) or ()):
        return parse_store(getattr(doc, PROPERTY, ""))
    kept = (ctx.state.get(STATE) or {}).get(getattr(doc, "Name", ""))
    return parse_store(kept)


def save(ctx: Any, store: Dict[str, Any]) -> None:
    """Write the studies into the document's hidden property (in ctx.state when it has none)."""
    text = json.dumps(store, sort_keys=True, separators=(",", ":"))
    doc = _document(ctx)
    if doc is not None and hasattr(doc, "addProperty"):
        try:
            if PROPERTY not in doc.PropertiesList:
                doc.addProperty("App::PropertyString", PROPERTY, "Copilot",
                                "Simulation studies (JSON, set by OpenFillet)")
                try:
                    doc.setPropertyStatus(PROPERTY, ["Hidden"])
                except Exception:  # pragma: no cover - older FreeCAD
                    pass
            setattr(doc, PROPERTY, text)
            return
        except Exception:  # pragma: no cover - a FreeCAD whose documents take no properties
            pass
    ctx.state.setdefault(STATE, {})[getattr(doc, "Name", "")] = text


def _object(ctx: Any, ref: str) -> Any:
    """The object called ``ref`` (name or label), or None."""
    if not ref:
        return None
    get = getattr(ctx, "get", None)
    if get is not None:
        try:
            return get(ref)
        except ToolError:
            return None
    doc = _document(ctx)
    find_object = getattr(doc, "getObject", None)
    return find_object(ref) if find_object is not None else None


def _target(ctx: Any, args: Dict[str, Any], result: Dict[str, Any]) -> Tuple[str, str]:
    """(name, label) of what the run was about; the argument that names it is rewritten to the
    object's internal name, which stays when the user renames the part."""
    for key in TARGET_ARGUMENTS:
        given = args.get(key) if isinstance(args.get(key), str) else None
        value = given or (result.get(key) if isinstance(result.get(key), str) else None)
        if not value:
            continue
        obj = _object(ctx, value)
        if obj is None:
            return value, value
        if given:
            args[key] = obj.Name
        return obj.Name, str(getattr(obj, "Label", obj.Name))
    several = args.get(TARGETS_ARGUMENT)
    if isinstance(several, list) and several and all(isinstance(v, str) and v for v in several):
        names, labels = [], []
        for value in several:
            obj = _object(ctx, value)
            names.append(obj.Name if obj is not None else value)
            labels.append(str(getattr(obj, "Label", obj.Name)) if obj is not None else value)
        args[TARGETS_ARGUMENT] = list(names)
        return TARGET_SEPARATOR.join(names), ", ".join(labels)
    return "", ""


def _material_name(obj: Any) -> str:
    try:
        from .materials import object_material

        assigned = object_material(obj)
        return assigned.name if assigned is not None else ""
    except Exception:
        return ""


def replaced_by(ctx: Any, target: str) -> List[str]:
    """Labels of the features that have replaced ``target`` since (a fillet or cut made from it)."""
    doc = _document(ctx)
    find_object = getattr(doc, "getObject", None)
    obj = find_object(target) if find_object is not None and target else None
    if obj is None:
        return []
    try:
        from .fc import final_results

        return [str(o.Label) for o in final_results(obj)]
    except Exception:
        return []


def _matrix(placement: Any) -> List[float]:
    return [round(v, 6) for v in placement.toMatrix().A]


def _fingerprint_data(obj: Any) -> Any:
    from . import assembly_api as api
    from .fc import document_placement, document_shape, final_results
    from .fem_tools import fingerprint as shape_fingerprint

    if not api.is_container(obj):
        if str(obj.TypeId).startswith("Mesh::"):
            mesh = obj.Mesh
            return [obj.Name, int(mesh.CountPoints), int(mesh.CountFacets), round(float(mesh.Area), 3)]
        return [obj.Name, shape_fingerprint(document_shape(obj)), _material_name(obj),
                [o.Name for o in final_results(obj)]]
    # an assembly: where its parts are, every part's shape and material, and how they are joined
    from .assembly_tools import walk

    data: List[Any] = [obj.Name]
    for part in api.components(obj):
        data.append([part.Name, _matrix(document_placement(part))])
    for leaf, path, _quantity in walk(obj):
        shape = getattr(leaf, "Shape", None)
        if shape is None or shape.isNull():
            continue
        data.append([path, shape_fingerprint(shape), _matrix(leaf.Placement), _material_name(leaf)])
    for joint in api.joints(obj):
        limits = api.get_limits(joint) if api.has_limits(joint) else None
        data.append([joint.Name, api.joint_type(joint), bool(api.is_active(joint)), limits])
    data.append(sorted(p.Name for p in api.grounded(obj)))
    return data


def fingerprint(ctx: Any, target: str) -> Optional[str]:
    """A short hash of what a study of ``target`` ran on: a solid's size, shape counts and material; an
    assembly's parts, their places and its joints. MISSING when the target is gone, None when it cannot
    be told (no target, no FreeCAD document)."""
    doc = _document(ctx)
    find_object = getattr(doc, "getObject", None)
    if not target or find_object is None:
        return None
    objects = [find_object(name) for name in target.split(TARGET_SEPARATOR)]
    if any(obj is None for obj in objects):
        return MISSING
    try:
        data = [_fingerprint_data(obj) for obj in objects]
        if len(data) == 1:
            data = data[0]
    except Exception:
        return None
    return hashlib.sha1(json.dumps(data, default=str, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def _stamp_views(ctx: Any, study: Dict[str, Any]) -> None:
    """Mark the 3D-view result that this run left in ctx.state as this study's."""
    for key, _kind in VIEW_STATES:
        kept = ctx.state.get(key)
        if isinstance(kept, dict) and "study" not in kept and kept.get("object") == study.get("target"):
            kept["study"] = study["id"]


def views(ctx: Any) -> Dict[str, str]:
    """study id -> "results" (colours on the part) or "playback" (a run to play), for the studies
    whose result the web app's 3D view still holds."""
    out: Dict[str, str] = {}
    for key, kind in VIEW_STATES:
        kept = ctx.state.get(key)
        if not isinstance(kept, dict) or not kept.get("study"):
            continue
        try:
            if key == "fem_view":
                from .fem_tools import view_result

                alive = view_result(ctx) is not None
            else:
                from .simulation_view import view_run

                alive = view_run(ctx) is not None
        except Exception:
            alive = False
        if alive:
            out[str(kept["study"])] = kind
    return out


# ----------------------------------------------------------------------
# recording and listing
# ----------------------------------------------------------------------

def record(ctx: Any, tool: str, args: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    """Keep a successful run of ``tool`` as a study (or update the study of the same setup)."""
    arguments = study_arguments(tool, args)
    target, label = _target(ctx, arguments, result)
    numbers = key_numbers(tool, result)
    store = load(ctx)
    entry, _previous = upsert(store, tool, arguments, target, label, summary_of(tool, result, numbers), numbers,
                              fingerprint(ctx, target), time.time())
    if tool in RESULT_TOOLS:
        for other in store["studies"]:
            if other.get("tool") == tool and other.get("target") == target and _analysis(other) == _analysis(entry):
                other.pop("result", None)
        entry["result"] = {k: v for k, v in result.items() if k not in ("time_s", "plot")}
    save(ctx, store)
    _stamp_views(ctx, entry)
    return entry


def _analysis(study: Dict[str, Any]) -> str:
    return str((study.get("arguments") or {}).get("analysis") or "static")


def last_results(ctx: Any, name: str) -> Dict[str, Dict[str, Any]]:
    """The last whole results of the runs that had the object ``name`` among their parts, by analysis
    ("static", "modal", ...), each with when it ran and whether one of its parts has changed since."""
    out: Dict[str, Dict[str, Any]] = {}
    for study in sorted(load(ctx)["studies"], key=_order, reverse=True):
        result = study.get("result")
        if study["tool"] not in RESULT_TOOLS or not isinstance(result, dict) or _analysis(study) in out:
            continue
        target = str(study.get("target") or "")
        if name not in target.split(TARGET_SEPARATOR) and name not in [
                row.get("object") for row in result.get("parts") or [] if isinstance(row, dict)]:
            continue
        shown = public(study, time.time(), fingerprint(ctx, target))
        data = dict(result, tool=study["tool"], objects=target.split(TARGET_SEPARATOR), study=study["id"],
                    analysed_at=shown["ran_at"], stale=shown["stale"])
        if shown["stale"]:
            data["note"] = "a part, its material or its place has changed since this analysis (%s); run %s again for " \
                           "current results" % (shown["ran_at"], study["tool"])
        out[_analysis(study)] = data
    return out


def record_run(ctx: Any, tool: Any, args: Dict[str, Any], result: Any) -> None:
    """Called by the tool context after every successful tool run: keeps the runs of study tools. A
    study that cannot be recorded never fails the run it came from."""
    name = getattr(tool, "name", "")
    if name not in STUDY_TOOLS:
        return
    data = result.data if isinstance(result, ToolOutput) else result
    if not isinstance(data, dict):
        return
    try:
        record(ctx, name, args, data)
    except Exception:
        pass


def list_studies(ctx: Any) -> List[Dict[str, Any]]:
    """The document's studies, newest first, each with ``stale`` and what the 3D view holds of it."""
    store = load(ctx)
    now = time.time()
    current: Dict[str, Optional[str]] = {}
    shown = views(ctx) if store["studies"] else {}
    out = []
    replaced: Dict[str, List[str]] = {}
    for study in sorted(store["studies"], key=_order, reverse=True):
        target = study.get("target") or ""
        if target not in current:
            current[target] = fingerprint(ctx, target)
            replaced[target] = replaced_by(ctx, target)
        item = public(study, now, current[target], shown.get(study["id"], ""))
        if replaced[target]:
            item["replaced_by"] = replaced[target]
            item["note"] = "%s has since been replaced by %s: this study is of %s as it was" % (
                item["target_label"] or target, ", ".join(replaced[target]), item["target_label"] or target)
        out.append(item)
    return out


def _list_result(ctx: Any) -> Dict[str, Any]:
    studies = list_studies(ctx)
    stale = sum(1 for s in studies if s["stale"])
    if not studies:
        summary = "No simulation studies yet: every run of a simulation tool (%s) is kept here." % ", ".join(STUDY_TOOLS)
    else:
        summary = "%d simulation stud%s%s." % (len(studies), "y" if len(studies) == 1 else "ies",
                                               ", %d stale (the model changed since)" % stale if stale else "")
    return {"summary": summary, "count": len(studies), "stale": stale, "studies": studies}


def _cancelled(ctx: Any) -> bool:
    """Whether the user pressed Stop (the web app keeps the turn's cancel token in ctx.state)."""
    return bool(getattr(ctx.state.get("cancel"), "cancelled", False))


def rerun(ctx: Any, reg: ToolRegistry, ref: Any) -> Dict[str, Any]:
    """Run studies again with their stored setup: one (id or name), "stale" or "all"."""
    from ..llm.types import ToolCall

    store = load(ctx)
    studies = store["studies"]
    which = str(ref or "").strip().lower()
    if which in ("all", "stale"):
        picked = sorted(studies, key=_order)
        if which == "stale":
            picked = [s for s in picked if is_stale(s, fingerprint(ctx, s.get("target") or ""))]
        if not studies:
            raise ToolError("there are no simulation studies to rerun: run a simulation tool first (%s)"
                            % ", ".join(STUDY_TOOLS))
        if not picked:
            return dict(_list_result(ctx), summary="No study is stale: nothing to rerun.", reran=[])
    else:
        picked = [find(studies, ref)]

    started = time.monotonic()
    reran: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []
    for study in picked:
        before = dict(study)
        entry = {"id": before["id"], "name": before.get("name") or before["id"], "tool": before["tool"]}
        if reran or failed:
            if _cancelled(ctx):
                failed.append(dict(entry, error="stopped before it ran"))
                continue
            if time.monotonic() - started > RERUN_TIME_LIMIT:
                failed.append(dict(entry, error="not run: the reruns before it took more than %d s; rerun it on "
                                                "its own" % RERUN_TIME_LIMIT))
                continue
        tool = reg.get(before["tool"])
        if tool is None or before["tool"] not in STUDY_TOOLS:
            failed.append(dict(entry, error="the %s tool is not available (turned off in Settings?)" % before["tool"]))
            continue
        try:
            # The setup comes from the model file, which may be someone else's: what names a file to
            # write is dropped again here, so that a rerun writes only what the tool writes by itself.
            args = study_arguments(tool.name, before.get("arguments") or {})
            if "overwrite" in (tool.parameters.get("properties") or {}):
                args["overwrite"] = True  # whatever it still writes replaces what the earlier run wrote
            ctx.invoke(tool, reg.prepare(ToolCall("study", tool.name, args)))
        except ToolError as exc:
            failed.append(dict(entry, error=str(exc)))
            continue
        after = next((s for s in load(ctx)["studies"] if s["id"] == before["id"]), None)
        if after is None:  # a tool whose run could not be recorded
            failed.append(dict(entry, error="ran, but its result could not be kept"))
            continue
        changes = compare(before.get("numbers") or [], after.get("numbers") or [])
        reran.append(dict(entry, summary=after.get("summary") or "", numbers=changes, changes=changes_text(changes)))

    if not reran:
        raise ToolError("; ".join("%s could not be run again: %s" % (f["name"], f["error"]) for f in failed))
    out = _list_result(ctx)
    lines = ["%s: %s" % (r["name"], r["changes"] or r["summary"]) for r in reran]
    out["summary"] = "Reran %d stud%s. %s" % (len(reran), "y" if len(reran) == 1 else "ies", "; ".join(lines))
    if failed:
        out["summary"] += " Not rerun: %s." % "; ".join("%s (%s)" % (f["name"], f["error"]) for f in failed)
        out["failed"] = failed
    out["summary"] = out["summary"] if out["summary"].endswith(".") else out["summary"] + "."
    out["reran"] = reran
    return out


def rename(ctx: Any, ref: Any, name: Any) -> Dict[str, Any]:
    text = " ".join(str(name or "").split())
    if not text:
        raise ToolError("pass 'name': the study's new name")
    if len(text) > MAX_NAME:
        raise ToolError("a study's name has at most %d characters" % MAX_NAME)
    store = load(ctx)
    study = find(store["studies"], ref)
    if any(s is not study and str(s.get("name", "")).lower() == text.lower() for s in store["studies"]):
        raise ToolError("another study is already called %r; choose a different name" % text)
    old = study.get("name") or study["id"]
    study["name"], study["renamed"] = text, True
    save(ctx, store)
    return dict(_list_result(ctx), summary="Renamed %s to %s." % (old, text), renamed={"id": study["id"], "name": text})


def delete(ctx: Any, ref: Any) -> Dict[str, Any]:
    store = load(ctx)
    study = find(store["studies"], ref)
    store["studies"].remove(study)
    save(ctx, store)
    for key, _kind in VIEW_STATES:  # what the 3D view holds stays; it is no study's any more
        kept = ctx.state.get(key)
        if isinstance(kept, dict) and kept.get("study") == study["id"]:
            kept["study"] = ""
    return dict(_list_result(ctx), summary="Deleted the study %s (the model and its stored results are untouched)."
                % (study.get("name") or study["id"]), deleted={"id": study["id"], "name": study.get("name") or ""})


# ----------------------------------------------------------------------
# the tool
# ----------------------------------------------------------------------

def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "simulation_studies",
        """
        The document's saved simulation studies: every run of %s is kept with its setup, summary line and
        key numbers (saved in the file). list (default) shows them, stale=true where the model changed
        since the run. rerun runs one again with its stored setup (study: an id such as s2, a name,
        'stale' for every study whose model changed, or 'all') and reports old and new key numbers side
        by side, e.g. "safety factor 2.1 → 1.6". rename and delete manage the list. After changing a
        part, rerun its stale studies instead of setting the analyses up again.
        """ % ", ".join(STUDY_TOOLS),
        {
            "action": enum("What to do (default list).", ["list", "rerun", "rename", "delete"], default="list"),
            "study": string("rerun, rename, delete: the study's id (e.g. s2) or name; rerun also takes 'stale' "
                            "and 'all'."),
            "name": string("rename: the new name."),
        },
        mutates=True,
        category="inspect",
    )
    def simulation_studies(ctx: Any, a: Dict[str, Any]):
        action = a.get("action") or "list"
        if action == "rerun":
            if not a.get("study"):
                raise ToolError("rerun needs 'study': an id or name, 'stale' or 'all'")
            return rerun(ctx, reg, a["study"])
        if action == "rename":
            return rename(ctx, a.get("study"), a.get("name"))
        if action == "delete":
            return delete(ctx, a.get("study"))
        return _list_result(ctx)


__all__ = ["STUDY_TOOLS", "PROPERTY", "record_run", "record", "list_studies", "rerun", "rename", "delete",
           "key_numbers", "compare", "changes_text", "fingerprint", "register"]
