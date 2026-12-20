"""Feature recognition without FreeCAD: matching hole diameters to the standard tables, and finding hole
patterns (linear, grid, circular) among hole positions.

The geometry side is :mod:`recognition_tools`.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import standards

Vec = Tuple[float, float, float]

DIAMETER_TOL = 0.02  # mm: a recognised diameter matches a table value this closely (STEP keeps exact values)
HEAD_TOL = 0.3  # mm: counterbore and countersink diameters vary more between makers' tables
COUNTERSINK_RATIO = 1.4  # a cone wider than this x the hole at its mouth is a countersink, not an edge chamfer


def _fmt(x: float) -> str:
    return ("%.3f" % x).rstrip("0").rstrip(".")


# ----------------------------------------------------------------------------------------------
# standard sizes
# ----------------------------------------------------------------------------------------------

def _metric_rank(size: str) -> int:
    return 0 if standards.thread_family(size) == "metric" else 1 if standards.is_metric(size) else 2


def standard_matches(diameter: float, tol: float = DIAMETER_TOL) -> List[Dict[str, Any]]:
    """Every table hole of this diameter: clearance holes (ISO 273, ASME B18.2.8) and tap drills
    (metric coarse and fine, UNC/UNF/UNEF, parallel pipe threads). Metric coarse first."""
    out: List[Dict[str, Any]] = []
    for size in standards.SIZES + standards.INCH_SIZES:
        if not standards.has_clearance(size):
            continue
        for fit in standards.FITS:
            try:
                d = standards.clearance(size, fit)
            except ValueError:
                continue
            if abs(d - diameter) <= tol:
                label = "%s clearance (%s)" % (standards.nominal_size(size), fit)
                if any(m["label"] == label for m in out):
                    continue  # inch clearance holes are the same for UNC and UNF
                out.append({"kind": "clearance", "size": size, "fit": fit, "diameter": d, "label": label})
    for size in standards.SIZES + standards.FINE_SIZES + standards.INCH_SIZES + [
            s for s in standards.PIPE_HOLE_SIZES if not standards.is_taper(s)]:
        try:
            d = standards.tap_drill(size)
        except (ValueError, KeyError):
            continue
        if abs(d - diameter) <= tol:
            out.append({"kind": "tapped", "size": size, "diameter": d, "label": "%s tap drill" % size})
    out.sort(key=lambda m: (_metric_rank(m["size"]), abs(m["diameter"] - diameter), m["kind"] != "clearance"))
    return out


def _head_fits(match: Dict[str, Any], head: Optional[Dict[str, Any]]) -> Optional[bool]:
    """Whether the counterbore or countersink is the standard one for the match's size (None: no head)."""
    if not head or head.get("type") not in ("counterbore", "countersink"):
        return None
    if head["type"] == "counterbore":
        std = standards.counterbore(match["size"])
    else:
        std = standards.countersink(match["size"])
    if std is None:
        return False
    if abs(std[0] - float(head.get("diameter") or 0)) > HEAD_TOL:
        return False
    if head["type"] == "countersink" and abs(std[1] - float(head.get("angle") or 0)) > 1.0:
        return False
    return True


def pick_standard(diameter: float, through: bool, head: Optional[Dict[str, Any]] = None,
                  tol: float = DIAMETER_TOL) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """The likeliest table hole for a drill diameter, and the labels of the other candidates.

    A counterbore or countersink means a clearance hole (and confirms the size when it is the
    standard one); a blind hole is more likely tapped, a through hole a clearance hole."""
    matches = standard_matches(diameter, tol)
    if not matches:
        return None, []

    def score(m: Dict[str, Any]) -> Tuple[int, int, int, int]:
        fits = _head_fits(m, head)
        if head and head.get("type") in ("counterbore", "countersink"):
            kind_rank = 0 if m["kind"] == "clearance" else 2
        elif through:
            kind_rank = 0 if m["kind"] == "clearance" else 1
        else:
            kind_rank = 0 if m["kind"] == "tapped" else 1
        fit_rank = {"normal": 0, "close": 1, "loose": 2}.get(m.get("fit") or "normal", 0)
        rare = 1 if standards.thread_family(m["size"]) == "metric_fine" or standards.is_pipe(m["size"]) else 0
        return (0 if fits else 1 if fits is None else 2, kind_rank + rare, _metric_rank(m["size"]), fit_rank)

    ranked = sorted(matches, key=score)
    best = dict(ranked[0])
    fits = _head_fits(best, head)
    if fits:
        best["head_standard"] = (standards.counterbore_standard(best["size"]) if head["type"] == "counterbore"
                                 else standards.countersink_standard(best["size"]))
    seen = {best["label"]}
    others = []
    for m in ranked[1:]:
        if m["label"] not in seen:
            seen.add(m["label"])
            others.append(m["label"])
    return best, others


# ----------------------------------------------------------------------------------------------
# patterns
# ----------------------------------------------------------------------------------------------

def _sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(a: Sequence[float]) -> Vec:
    n = math.sqrt(_dot(a, a))
    return (a[0] / n, a[1] / n, a[2] / n) if n > 1e-15 else (0.0, 0.0, 0.0)


def plane_basis(axis: Sequence[float]) -> Tuple[Vec, Vec]:
    """Two unit vectors perpendicular to ``axis`` (and to each other), x-like first."""
    n = _unit(axis)
    ref = (1.0, 0.0, 0.0) if abs(n[0]) < 0.9 else (0.0, 1.0, 0.0)
    e1 = _unit(_sub(ref, tuple(n[i] * _dot(ref, n) for i in range(3))))
    e2 = _cross(n, e1)
    return e1, e2


def _r(x: float, nd: int = 4) -> float:
    v = round(x, nd)
    return 0.0 if v == 0 else v


def find_pattern(points: Sequence[Sequence[float]], axis: Sequence[float], tol: float = 1e-3) -> Optional[Dict[str, Any]]:
    """The arrangement of hole positions with a common axis: 'pair', 'linear' (even pitch), 'line' (uneven),
    'grid' (rows x columns), 'circular' (even, on a PCD) or 'circle' (uneven); None for one hole or no
    pattern."""
    pts = [tuple(float(c) for c in p[:3]) for p in points]
    n = len(pts)
    if n < 2:
        return None
    if n == 2:
        d = _sub(pts[1], pts[0])
        return {"type": "pair", "spacing": _r(math.sqrt(_dot(d, d)))}
    e1, e2 = plane_basis(axis)
    p0 = pts[0]
    uv = [(_dot(_sub(p, p0), e1), _dot(_sub(p, p0), e2)) for p in pts]

    out = _linear(pts, uv, tol)
    if out is None:
        out = _grid(pts, uv, tol)
    circ = _circular(pts, uv, e1, e2, tol)
    if out is None:
        return circ
    if circ is not None and circ["type"] == "circular":
        out["pcd"] = circ["pcd"]
    return out


def _linear(pts, uv, tol) -> Optional[Dict[str, Any]]:
    far = max(range(len(uv)), key=lambda i: uv[i][0] ** 2 + uv[i][1] ** 2)
    du, dv = uv[far]
    length = math.hypot(du, dv)
    if length < tol:
        return None
    ux, uy = du / length, dv / length
    for (u, v) in uv:
        if abs(-uy * u + ux * v) > tol:
            return None
    order = sorted(range(len(uv)), key=lambda i: uv[i][0] * ux + uv[i][1] * uy)
    s = [uv[i][0] * ux + uv[i][1] * uy for i in order]
    gaps = [b - a for a, b in zip(s, s[1:])]
    first, last = pts[order[0]], pts[order[-1]]
    direction = _unit(_sub(last, first))
    if max(gaps) - min(gaps) <= tol:
        return {"type": "linear", "count": len(pts), "pitch": _r(sum(gaps) / len(gaps)),
                "direction": [_r(c) for c in direction], "start": [_r(c) for c in first]}
    return {"type": "line", "count": len(pts), "spacings": [_r(g) for g in gaps],
            "direction": [_r(c) for c in direction], "start": [_r(c) for c in first]}


def _clusters(values: List[float], tol: float) -> List[float]:
    out: List[float] = []
    for v in sorted(values):
        if not out or v - out[-1] > tol:
            out.append(v)
    return out


def _grid(pts, uv, tol) -> Optional[Dict[str, Any]]:
    n = len(uv)
    # the nearest neighbour of the first point gives one grid direction
    best = None
    for i in range(1, n):
        d = math.hypot(uv[i][0] - uv[0][0], uv[i][1] - uv[0][1])
        if d > tol and (best is None or d < best[0]):
            best = (d, i)
    if best is None:
        return None
    i = best[1]
    ux, uy = (uv[i][0] - uv[0][0]) / best[0], (uv[i][1] - uv[0][1]) / best[0]
    a = [u * ux + v * uy for u, v in uv]
    b = [-u * uy + v * ux for u, v in uv]
    ca, cb = _clusters(a, tol), _clusters(b, tol)
    if len(ca) < 2 or len(cb) < 2 or len(ca) * len(cb) != n:
        return None
    cells = set()
    for x, y in zip(a, b):
        cells.add((min(range(len(ca)), key=lambda k: abs(ca[k] - x)), min(range(len(cb)), key=lambda k: abs(cb[k] - y))))
    if len(cells) != n:
        return None
    ga, gb = [q - p for p, q in zip(ca, ca[1:])], [q - p for p, q in zip(cb, cb[1:])]
    if max(ga) - min(ga) > tol or max(gb) - min(gb) > tol:
        return None
    return {"type": "grid", "count": n, "rows": len(cb), "columns": len(ca),
            "pitch": [_r(sum(ga) / len(ga)), _r(sum(gb) / len(gb))]}


def _circular(pts, uv, e1, e2, tol) -> Optional[Dict[str, Any]]:
    n = len(uv)
    if n < 3:
        return None
    # circumcentre of three well-spread points
    (x1, y1), (x2, y2), (x3, y3) = uv[0], uv[n // 3], uv[(2 * n) // 3]
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return None
    s1, s2, s3 = x1 * x1 + y1 * y1, x2 * x2 + y2 * y2, x3 * x3 + y3 * y3
    cx = (s1 * (y2 - y3) + s2 * (y3 - y1) + s3 * (y1 - y2)) / d
    cy = (s1 * (x3 - x2) + s2 * (x1 - x3) + s3 * (x2 - x1)) / d
    radii = [math.hypot(u - cx, v - cy) for u, v in uv]
    R = sum(radii) / n
    if R < tol or max(abs(r - R) for r in radii) > tol:
        return None
    angles = sorted(math.atan2(v - cy, u - cx) for u, v in uv)
    gaps = [b - a for a, b in zip(angles, angles[1:])] + [angles[0] + 2 * math.pi - angles[-1]]
    p0 = pts[0]
    center = tuple(p0[i] + cx * e1[i] + cy * e2[i] for i in range(3))
    out: Dict[str, Any] = {"count": n, "pcd": _r(2 * R), "center": [_r(c) for c in center]}
    if max(gaps) - min(gaps) <= tol / R:
        out["type"] = "circular"
        out["angle_step"] = _r(360.0 / n, 3)
    else:
        out["type"] = "circle"
        out["angles"] = [_r(math.degrees(g), 3) for g in gaps]
    return out


def describe_pattern(p: Optional[Dict[str, Any]]) -> str:
    if not p:
        return ""
    t = p["type"]
    if t == "pair":
        return "%s apart" % _fmt(p["spacing"])
    if t == "linear":
        return "in a row at %s pitch" % _fmt(p["pitch"])
    if t == "line":
        return "in a row"
    if t == "grid":
        return "in a %d x %d grid, pitch %s x %s" % (p["columns"], p["rows"], _fmt(p["pitch"][0]), _fmt(p["pitch"][1]))
    if t == "circular":
        return "evenly on a %s PCD" % _fmt(p["pcd"])
    return "on a %s PCD" % _fmt(p["pcd"])
