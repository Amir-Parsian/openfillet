"""External threads on drawings: the thread tool's records (``CopilotThreads``) as callouts and ISO 6410 lines.

A thread recorded by the ``thread`` tool on a shaft is drawn the conventional way (ISO 6410-1):

* seen from the side, a thin continuous line at the minor (root) diameter along the thread, and a thick line
  across the major diameter where the thread ends;
* seen end-on from the threaded end, three quarters of a thin circle at the minor diameter.

``add_dimensions`` puts the thread's callout ('M8-6g × 20', '1/4-20 UNC-2A × .75', 'G1/2A × 15') on a
dimension across the shaft in a side view. Everything here works from the record and the view's projector, so
it needs no geometry the thread tool did not make; the module is plain Python apart from the objects passed in.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .drawing_geometry import Vec, cross, dot, normalized, scaled, sub

P2 = Tuple[float, float]


def _add(a: Vec, b: Vec) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def parse_threads(text: Any) -> List[Dict[str, Any]]:
    """The external threads in a ``CopilotThreads`` value (a JSON list of records)."""
    try:
        data = json.loads(text) if isinstance(text, str) else text
    except ValueError:
        return []
    out = []
    for rec in data if isinstance(data, list) else [data] if isinstance(data, dict) else []:
        if not isinstance(rec, dict) or rec.get("kind") != "external":
            continue
        try:
            start = tuple(float(x) for x in rec["start"])
            end = tuple(float(x) for x in rec["end"])
            major = float(rec["major_diameter"])
            minor = float(rec["minor_diameter"])
        except (KeyError, TypeError, ValueError):
            continue
        if len(start) != 3 or len(end) != 3 or not 0 < minor < major:
            continue
        axis = sub(end, start)
        if math.sqrt(dot(axis, axis)) < 1e-9:
            continue
        out.append({"start": start, "end": end, "axis": normalized(axis), "major": major, "minor": minor,
                    "size": str(rec.get("size") or ""), "designation": str(rec.get("designation") or ""),
                    "callout": str(rec.get("callout") or rec.get("designation") or rec.get("size") or ""),
                    "object": str(rec.get("object") or "")})
    return out


def external_threads(objs: Sequence[Any]) -> List[Dict[str, Any]]:
    """External threads recorded on ``objs``, their groups and the objects they are built from (a thread stays
    recorded on the shaft when a later feature or cut uses it), each once."""
    seen, out, keys = set(), [], set()
    candidates: List[Any] = []
    for o in objs:
        candidates.append(o)
        candidates.extend(getattr(o, "Group", []) or [])
        candidates.extend(getattr(o, "OutListRecursive", []) or [])
    for o in candidates:
        if getattr(o, "Name", None) in seen:
            continue
        seen.add(getattr(o, "Name", None))
        for rec in parse_threads(getattr(o, "CopilotThreads", None)):
            key = (rec["size"],) + tuple(round(x, 3) for x in rec["start"] + rec["end"])
            if key in keys:
                continue
            keys.add(key)
            out.append(rec)
    return out


def _side(rec: Dict[str, Any], view_dir: Vec) -> Optional[Vec]:
    """Unit vector across the thread in the view's plane, or None when the view looks along the thread."""
    n = cross(rec["axis"], view_dir)
    if math.sqrt(dot(n, n)) < 1e-6:
        return None
    return normalized(n)


def side_lines(rec: Dict[str, Any], pr: Any) -> Dict[str, List[Tuple[P2, P2]]]:
    """In a view that sees the thread from the side: {"thin": the two root lines, "thick": the thread limit},
    in view coordinates; empty lists for a view along the axis."""
    n = _side(rec, pr.axes[2])
    if n is None:
        return {"thin": [], "thick": []}
    r_min, r_maj = rec["minor"] / 2.0, rec["major"] / 2.0
    thin = [(pr(_add(rec["start"], scaled(n, k * r_min))), pr(_add(rec["end"], scaled(n, k * r_min))))
            for k in (1.0, -1.0)]
    thick = [(pr(_add(rec["end"], scaled(n, r_maj))), pr(_add(rec["end"], scaled(n, -r_maj))))]
    return {"thin": thin, "thick": thick}


def end_arc(rec: Dict[str, Any], pr: Any) -> Optional[Tuple[P2, float, float, float]]:
    """In a view that looks at the threaded end along the axis: (centre, radius, start angle, sweep) of the
    three-quarter circle at the minor diameter (open in the upper right quadrant); else None."""
    view_dir = pr.axes[2]
    if _side(rec, view_dir) is not None:
        return None
    if dot(rec["axis"], view_dir) > 0:  # the threaded end faces away from the viewer
        return None
    return pr(rec["start"]), rec["minor"] / 2.0, 90.0, 270.0


def plan_callout(rec: Dict[str, Any], pr: Any, geom: Any, tol: float = 0.02) -> Optional[Dict[str, Any]]:
    """A dimension across the shaft carrying the thread's callout, in a side view: {"type": DistanceX or
    DistanceY, "refs": [Vertex.., Vertex..], "place"}; None when the view has no pair of silhouette vertices
    across the shaft (the view looks along the thread, or the shaft's outline is hidden)."""
    n3 = _side(rec, pr.axes[2])
    if n3 is None:
        return None
    p0 = pr(rec["start"])
    a2 = pr.direction(rec["axis"])
    n2 = pr.direction(n3)
    la, ln = math.hypot(*a2), math.hypot(*n2)
    if la < 1e-9 or ln < 1e-9:
        return None
    a2 = (a2[0] / la, a2[1] / la)
    n2 = (n2[0] / ln, n2[1] / ln)
    length = math.sqrt(dot(sub(rec["end"], rec["start"]), sub(rec["end"], rec["start"])))
    best = None
    for radius in sorted({round(rec["major"] / 2.0, 6), round(_nominal_radius(rec), 6)}):
        plus, minus = [], []
        for i, q in enumerate(geom.vertices):
            d = (q[0] - p0[0], q[1] - p0[1])
            t, s = d[0] * a2[0] + d[1] * a2[1], d[0] * n2[0] + d[1] * n2[1]
            if abs(s - radius) <= tol:
                plus.append((t, i))
            elif abs(s + radius) <= tol:
                minus.append((t, i))
        for t1, i1 in plus:
            for t2, i2 in minus:
                if abs(t1 - t2) > tol:
                    continue
                # prefer the pair nearest the thread's start, then inside the thread
                score = (0 if -tol <= t1 <= length + tol else 1, abs(t1))
                if best is None or score < best[0]:
                    best = (score, i1, i2)
    if best is None:
        return None
    horizontal = abs(n2[0]) >= abs(n2[1])
    return {"type": "DistanceX" if horizontal else "DistanceY",
            "refs": ["Vertex%d" % best[1], "Vertex%d" % best[2]], "place": "bottom" if horizontal else "left"}


def _nominal_radius(rec: Dict[str, Any]) -> float:
    """The shaft's radius before a modeled thread's clearance: the nominal diameter when it is known."""
    from . import standards

    try:
        return standards.nominal_diameter(rec["size"]) / 2.0
    except (ValueError, KeyError):
        return rec["major"] / 2.0


def drawing_text(rec: Dict[str, Any]) -> str:
    """The callout as a drawing prints it: metric 'M8x1' written 'M8×1'."""
    text = rec["callout"]
    if not text.startswith("M"):
        return text
    head, sep, rest = text.partition("-")
    return head.replace("x", "×", 1) + sep + rest


def draw_threads(canvas: Any, threads: Sequence[Dict[str, Any]], pr: Any, ox: float, oy: float, s: float,
                 thin: float, thick: float) -> int:
    """Draw the ISO 6410 thread lines of ``threads`` in a view (origin ``ox, oy`` on the sheet, scale ``s``).
    Returns how many threads were drawn."""
    def at(p: P2) -> P2:
        return (ox + s * p[0], oy + s * p[1])

    n = 0
    for rec in threads:
        lines = side_lines(rec, pr)
        for (p1, p2) in lines["thin"]:
            (x1, y1), (x2, y2) = at(p1), at(p2)
            canvas.line(x1, y1, x2, y2, thin, None)
        for (p1, p2) in lines["thick"]:
            (x1, y1), (x2, y2) = at(p1), at(p2)
            canvas.line(x1, y1, x2, y2, thick, None)
        arc = end_arc(rec, pr)
        if arc is not None:
            (cx, cy), r, a0, sweep = arc
            x, y = at((cx, cy))
            canvas.arc(x, y, s * r, a0, sweep, thin, None)
        if lines["thin"] or arc is not None:
            n += 1
    return n
