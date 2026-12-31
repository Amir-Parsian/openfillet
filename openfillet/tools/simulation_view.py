"""A dynamics run for the web app's 3D view: playback of the parts' motion and a chart of its series.

``simulate_dynamics`` leaves the document as it was; what the page plays is the recording. After a run
in the web app the tool calls :func:`keep_for_view`, which keeps in ``ctx.state``:

* the *motion*: for every moving part, where it is at a bounded number of samples (a point of the part
  and a rotation, see :func:`motion`). The page moves the part's triangles there, interpolating
  between samples (positions linearly, rotations along the shortest arc);
* the *chart*: the run's time series (the columns of the tool's CSV, plus drive power and total
  energy), thinned to a bounded number of points that keeps every series' extremes;
* the run's events (a stop reached, first contact) for ticks on the timeline, and the full CSV for
  the page's download button.

:func:`view_run` hands the payload out while the assembly is as it was when the run was made (as
``fem_tools.view_result`` does for a stress result). Building the payload is plain Python
(:func:`build_payload`); only :func:`keep_for_view` and :func:`view_run` look at the document.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

VIEW_STATE = "simulation_view"

MAX_MOTION_SAMPLES = 300  # samples of motion per part (the page interpolates between them)
MIN_MOTION_SAMPLES = 16
MOTION_BUDGET = 120000  # numbers of motion in a payload: 7 per part and sample
MAX_PARTS = 400  # moving parts that are played; more stay where they are (and the payload says so)
MAX_CHART_POINTS = 400  # evenly spread points per series; the extremes of every series come on top
MAX_SERIES = 80
MAX_EVENTS = 40
MAX_CSV_BYTES = 8 * 1024 * 1024

#: column-name suffix -> (unit, what it is, group in the page's list of quantities)
SUFFIXES: Tuple[Tuple[str, str, str, str], ...] = (
    ("_deg_s", "deg/s", "speed", "Speeds"),
    ("_mm_s", "mm/s", "speed", "Speeds"),
    ("_Nm", "N·m", "torque", "Forces and torques"),
    ("_deg", "deg", "angle", "Positions"),
    ("_mm", "mm", "length", "Positions"),
    ("_N", "N", "force", "Forces and torques"),
    ("_W", "W", "power", "Power"),
    ("_J", "J", "energy", "Energy"),
)


# ----------------------------------------------------------------------
# plain Python: thinning, the motion, the chart
# ----------------------------------------------------------------------

def sample_indices(count: int, limit: int) -> List[int]:
    """At most ``limit`` (at least 2) indices of ``count`` samples, evenly spread, the first and the
    last among them."""
    if count <= 0:
        return []
    limit = max(2, int(limit))
    if count <= limit:
        return list(range(count))
    return sorted({int(round(i * (count - 1) / float(limit - 1))) for i in range(limit)})


def sig(value: float, digits: int = 6) -> float:
    """``value`` with ``digits`` significant digits (what the payload carries)."""
    value = float(value)
    if value != value or abs(value) == float("inf"):
        return 0.0
    return float("%.*g" % (digits, value))


def describe_column(name: str) -> Dict[str, str]:
    """A CSV column of the run for people: "Hinge_deg_s" is {label "Hinge speed", unit "deg/s",
    quantity "speed", group "Speeds"}."""
    for suffix, unit, quantity, group in SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            label = name[:-len(suffix)].replace("_", " ").strip()
            if quantity in ("speed", "energy", "power") and not label.lower().endswith(quantity):
                label += " " + quantity
            return {"label": label, "unit": unit, "quantity": quantity, "group": group}
    return {"label": name.replace("_", " "), "unit": "", "quantity": "", "group": "Other"}


def with_derived(columns: Sequence[Tuple[str, Sequence[float]]]) -> List[Tuple[str, List[float]]]:
    """The run's columns plus what follows from them: the power of every drive (its torque or force
    times the joint's speed) and the total energy."""
    out = [(name, list(values)) for name, values in columns]
    by_name = dict(out)
    extra: List[Tuple[str, List[float]]] = []
    for name, values in out:
        for effort, rate, factor in (("_drive_Nm", "_deg_s", math.pi / 180.0), ("_drive_N", "_mm_s", 1e-3)):
            if name.endswith(effort):
                speed = by_name.get(name[:-len(effort)] + rate)
                if speed is not None and len(speed) == len(values):
                    extra.append((name[:-len(effort)] + "_drive_W", [d * s * factor for d, s in zip(values, speed)]))
    kinetic, potential = by_name.get("kinetic_J"), by_name.get("potential_J")
    if kinetic is not None and potential is not None and len(kinetic) == len(potential):
        extra.append(("total_J", [k + p for k, p in zip(kinetic, potential)]))
    return out + [c for c in extra if c[0] not in by_name]


def chart(columns: Sequence[Tuple[str, Sequence[float]]], defaults: Sequence[str] = (),
          event_times: Sequence[float] = ()) -> Dict[str, Any]:
    """The series for the page's chart: {times, series: [{name, label, unit, group, values, min, max}],
    left_out}. Every series is given at the same times: MAX_CHART_POINTS evenly spread samples, the
    samples at which a series has its smallest and largest value, and the samples of the events."""
    if not columns:
        return {"times": [], "series": [], "left_out": 0}
    times = list(columns[0][1])
    count = len(times)
    series = [(name, values) for name, values in columns[1:] if len(values) == count]
    left_out = max(0, len(series) - MAX_SERIES)
    if left_out:  # joints, springs and the first parts come first; the energies are last: keep both ends
        tail = [c for c in series[MAX_SERIES - 4:] if c[0].endswith(("_J", "_W"))][-4:]
        series = series[:MAX_SERIES - len(tail)] + tail
    picked = set(sample_indices(count, MAX_CHART_POINTS))
    for _name, values in series:
        if values:
            picked.add(max(range(count), key=values.__getitem__))
            picked.add(min(range(count), key=values.__getitem__))
    for t in event_times:
        picked.add(next((i for i, x in enumerate(times) if x >= t - 1e-12), count - 1))
    order = sorted(picked)
    shown = set(defaults)
    out = []
    for name, values in series:
        item: Dict[str, Any] = dict(describe_column(name), name=name, values=[sig(values[i]) for i in order],
                                    min=sig(min(values)), max=sig(max(values)))
        if name in shown:
            item["default"] = True
        out.append(item)
    return {"times": [sig(times[i]) for i in order], "series": out, "left_out": left_out}


def motion(scenario: Any, rec: Any, parts: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Where the moving parts are over the run: {times, parts: [{name, label, objects, origin,
    positions, rotations}], left_out}.

    ``origin`` is a point of the part at the start (its centre of gravity, mm, document coordinates),
    ``positions`` where that point is at every sample (x, y, z each) and ``rotations`` how the part
    has turned since the start (quaternions x, y, z, w each, kept on one side so that neighbours
    interpolate the short way). A point ``p`` of the part at the start is at
    ``R(rotation) (p - origin) + position``."""
    from ..dynamics.vec import m_vec, q_matrix

    cogs = {p.get("name"): p.get("cog") for p in getattr(scenario, "parts", []) or []}
    played = list(parts)[:MAX_PARTS]
    limit = MOTION_BUDGET // (7 * max(1, len(played)))
    order = sample_indices(len(rec.times), max(MIN_MOTION_SAMPLES, min(MAX_MOTION_SAMPLES, limit)))
    out = []
    for part in played:
        origin = [float(c) for c in (cogs.get(part["name"]) or (0.0, 0.0, 0.0))][:3]
        positions: List[float] = []
        rotations: List[float] = []
        last: Optional[Tuple[float, ...]] = None
        for i in order:
            q, shift = scenario.placement(rec, part["name"], i)
            q = tuple(float(c) for c in q)
            if last is not None and sum(a * b for a, b in zip(q, last)) < 0.0:
                q = tuple(-c for c in q)  # the same rotation; the neighbour's side of the sphere
            last = q
            turned = m_vec(q_matrix(q), origin)
            positions.extend(round(turned[k] + shift[k], 4) for k in range(3))
            rotations.extend(round(c, 7) for c in q)
        out.append({"name": part["name"], "label": part.get("label") or part["name"],
                    "objects": list(part.get("objects") or [part["name"]]),
                    "origin": [round(c, 4) for c in origin], "positions": positions, "rotations": rotations})
    return {"times": [sig(rec.times[i]) for i in order], "parts": out, "left_out": max(0, len(parts) - len(played))}


def events_of(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The run's events for the timeline: [{t_s, text}] in time order."""
    out = []
    for event in (report.get("events") or [])[:MAX_EVENTS]:
        if isinstance(event, dict) and isinstance(event.get("t_s"), (int, float)):
            out.append({"t_s": float(event["t_s"]), "text": str(event.get("event") or "")[:300]})
    reached = report.get("reached")
    if isinstance(reached, dict) and isinstance(reached.get("at_s"), (int, float)) and len(out) < MAX_EVENTS:
        out.append({"t_s": float(reached["at_s"]), "text": "%s reached %s" % (
            reached.get("joint") or "the joint", reached.get("value"))})
    return sorted(out, key=lambda e: e["t_s"])


def build_payload(scenario: Any, rec: Any, report: Dict[str, Any],
                  parts: Optional[Sequence[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """What the page needs to play a run and chart it (bounded in size, whatever the run's).

    ``parts`` are the moving parts to play as {name, label, objects}: ``objects`` are the names of
    the 3D view's objects that move with the part (default: the part itself)."""
    if parts is None:
        labels = {p.get("name"): p.get("label") for p in getattr(scenario, "parts", []) or []}
        parts = [{"name": n, "label": labels.get(n) or n} for n in scenario.moving_parts()]
    events = events_of(report)
    columns = with_derived(scenario.columns(rec))
    try:
        defaults = [name for name, _values in scenario.columns(rec, limit=3)[1:]]
    except TypeError:  # a scenario without a short list of its most telling columns
        defaults = [name for name, _values in columns[1:3]]
    payload: Dict[str, Any] = {
        "duration_s": sig(rec.times[-1] - rec.times[0]) if len(rec.times) else 0.0,
        "start_s": sig(rec.times[0]) if len(rec.times) else 0.0,
        "samples": max(0, len(rec.times) - 1),
        "motion": motion(scenario, rec, parts),
        "chart": chart(columns, defaults, [e["t_s"] for e in events]),
        "events": events,
    }
    if isinstance(report.get("stopped"), str):
        payload["stopped"] = report["stopped"]
    return payload


# ----------------------------------------------------------------------
# the document side
# ----------------------------------------------------------------------

def _view_objects(part: Any) -> List[str]:
    """The names of the 3D view's objects that show ``part``: itself, or the parts of a container."""
    from ..scene.tessellate import _parts_of

    return [o.Name for o in _parts_of(part)]


def _fingerprint(ctx: Any, asm: Any) -> Optional[str]:
    """What the run depends on in the model: the fingerprint a study of the assembly is checked by."""
    from .studies import fingerprint

    return fingerprint(ctx, asm.Name)


def keep_for_view(ctx: Any, asm: Any, scenario: Any, rec: Any, report: Dict[str, Any]) -> None:
    """Keep the run for the browser's 3D view (see view_run). Never fails the run it came from."""
    from . import assembly_api as api

    try:
        moving = set(scenario.moving_parts())
        parts = [{"name": p.Name, "label": p.Label, "objects": _view_objects(p)}
                 for p in api.components(asm) if p.Name in moving]
        payload = build_payload(scenario, rec, report, parts)
        previous = ctx.state.get(VIEW_STATE) or {}
        # a new id for every run (and after a restart of the app): the page shows it when it changes
        rid = max(int(time.time() * 1000), int((previous.get("payload") or {}).get("id", 0)) + 1)
        payload.update({"id": rid, "assembly": asm.Name, "label": asm.Label})
        text = scenario.csv(rec)
        ctx.state[VIEW_STATE] = {"object": asm.Name, "fingerprint": _fingerprint(ctx, asm), "payload": payload,
                                 "csv": text if len(text) <= MAX_CSV_BYTES else ""}
    except Exception:
        ctx.state.pop(VIEW_STATE, None)


def _kept(ctx: Any) -> Optional[Dict[str, Any]]:
    kept = ctx.state.get(VIEW_STATE)
    if not kept:
        return None
    doc = ctx.App.ActiveDocument
    asm = doc.getObject(kept["object"]) if doc is not None else None
    if asm is None or _fingerprint(ctx, asm) != kept["fingerprint"]:
        return None
    return kept


def view_run(ctx: Any) -> Optional[Dict[str, Any]]:
    """The last dynamics run for the 3D view, or None when there is none or its assembly has changed
    (a part moved, changed, added or removed, a joint or a material changed): exactly when a study of
    the run turns stale."""
    kept = _kept(ctx)
    if kept is None:
        return None
    return dict(kept["payload"], study=kept.get("study") or "", csv=bool(kept.get("csv")))


def view_csv(ctx: Any) -> Optional[Tuple[str, str]]:
    """(file name, text) of every sample of that run as CSV, or None."""
    kept = _kept(ctx)
    if kept is None or not kept.get("csv"):
        return None
    return "%s-dynamics.csv" % kept["payload"].get("label", "run"), kept["csv"]


__all__ = ["VIEW_STATE", "build_payload", "chart", "motion", "sample_indices", "describe_column", "with_derived",
           "keep_for_view", "view_run", "view_csv"]
