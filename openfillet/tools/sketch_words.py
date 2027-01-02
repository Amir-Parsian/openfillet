"""A sketch in words: names for its geometry, constraints as sentences, what is free, open outlines.

Works on plain data (the dicts ``sketch_session`` sends to the page), so nothing here imports FreeCAD.
Geometry is numbered from 1 here, as FreeCAD's own element list numbers it; tools count from 0.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

KINDS = {"line": "Line", "circle": "Circle", "arc": "Arc", "point": "Point", "curve": "Curve"}
ORIGIN = (-1, 1)
DIMENSIONS = ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle")
NOBODY = -2000  # what FreeCAD gives for a constraint's unused geometry


def fmt(x: float, digits: int = 3) -> str:
    text = "%.*f" % (digits, float(x))
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def geometry_name(g: int, kinds: Sequence[str]) -> str:
    if g == -1:
        return "the X axis"
    if g == -2:
        return "the Y axis"
    if g < -2:
        return "reference %d" % (-g - 2)
    kind = KINDS.get(kinds[g], "Curve") if g < len(kinds) else "Geometry"
    return "%s %d" % (kind, g + 1)


def point_name(g: int, pos: int, kinds: Sequence[str]) -> str:
    if (g, pos) == ORIGIN:
        return "the origin"
    name = geometry_name(g, kinds)
    if not pos or (0 <= g < len(kinds) and kinds[g] == "point"):
        return name
    return "the %s of %s" % ({1: "start", 2: "end"}.get(pos, "centre"), name)


def constraint_words(c: Dict[str, Any], kinds: Sequence[str]) -> str:
    """``c`` (type, g: [first, firstPos, second, secondPos, third, thirdPos], value) as a sentence."""
    t = c["type"]
    f, fp, s, sp, th, tp = c["g"]

    def item(g: int, p: int) -> str:
        return point_name(g, p, kinds)

    a = item(f, fp)
    b = item(s, sp) if s != NOBODY else ""
    if t == "Coincident":
        text = "%s is on %s" % (a, b)
    elif t == "PointOnObject":
        text = "%s lies on %s" % (a, b)
    elif t in ("Horizontal", "Vertical"):
        text = "%s and %s are level" % (a, b) if b and t == "Horizontal" else \
            "%s and %s are in line vertically" % (a, b) if b else "%s is %s" % (a, t.lower())
    elif t == "Parallel":
        text = "%s is parallel to %s" % (a, b)
    elif t in ("Perpendicular", "Tangent"):
        word = "perpendicular" if t == "Perpendicular" else "tangent"
        text = "%s is %s to %s" % (geometry_name(f, kinds), word, geometry_name(s, kinds))
        if fp:
            text += " at its %s" % {1: "start", 2: "end"}.get(fp, "centre")
    elif t == "Equal":
        text = "%s and %s are equal" % (a, b)
    elif t == "Symmetric":
        text = "%s is the middle between %s and %s" % (item(th, tp), a, b) if tp else \
            "%s and %s are symmetric about %s" % (a, b, geometry_name(th, kinds))
    elif t == "Block":
        text = "%s is fixed in place" % a
    elif t in DIMENSIONS:
        text = _dimension_words(t, a, b, fp, c.get("value"))
    else:
        text = "%s constraint on %s%s" % (t, a, " and %s" % b if b else "")
    if c.get("driving") is False:
        text += " (reference, measured)"
    return text[:1].upper() + text[1:]


def _dimension_words(t: str, a: str, b: str, pos: int, value: Optional[float]) -> str:
    v = "" if value is None else " = %s%s" % (fmt(abs(value) if t != "Angle" else value), "°" if t == "Angle" else " mm")
    along = {"DistanceX": "horizontal ", "DistanceY": "vertical "}.get(t, "")
    if t in ("Radius", "Diameter"):
        return "%s of %s%s" % (t.lower(), a, v)
    if t == "Angle":
        return ("angle between %s and %s%s" % (a, b, v)) if b else "angle of %s%s" % (a, v)
    if b:
        return "%sdistance from %s to %s%s" % (along, a, b, v)
    if pos:
        return "%sdistance from the origin to %s%s" % (along, a, v)
    return "%slength of %s%s" % (along, a, v)


# ----------------------------------------------------------------------
# what is free
# ----------------------------------------------------------------------

def direction_words(moves: Sequence[Tuple[float, float]], eps: float) -> str:
    """How a point moved when it was pulled along x and along y by ``eps``: "" (it stayed), "any way",
    "left and right", "up and down" or "along one line (30°)"."""
    strong = [m for m in moves if math.hypot(*m) > eps * 0.02]
    if not strong:
        return ""
    if len(strong) == 2:
        (ax, ay), (bx, by) = strong
        if abs(ax * by - ay * bx) > 0.05 * math.hypot(ax, ay) * math.hypot(bx, by):
            return "any way"
    dx, dy = max(strong, key=lambda m: math.hypot(*m))
    angle = math.degrees(math.atan2(dy, dx)) % 180.0
    if angle < 1 or angle > 179:
        return "left and right"
    if abs(angle - 90) < 1:
        return "up and down"
    return "along one direction (%s°)" % fmt(angle, 0)


def freedom_words(free: List[Dict[str, Any]], kinds: Sequence[str]) -> List[str]:
    """One sentence per thing the solver can still move ({g, pos, how}; how is "size" for a radius)."""
    out = []
    for f in free:
        if f["how"] == "size":
            out.append("The size of %s is free" % geometry_name(f["g"], kinds))
        else:
            name = point_name(f["g"], f["pos"], kinds)
            out.append("%s can move %s" % (name[:1].upper() + name[1:], f["how"]))
    return out


# ----------------------------------------------------------------------
# outlines
# ----------------------------------------------------------------------

def outlines(geometry: Sequence[Dict[str, Any]], tol: float = 1e-4) -> Dict[str, Any]:
    """{closed: number of closed outlines, open_ends: [[x, y], ...], crossings?} of the curves that are
    not construction. An end where no other curve ends, or where three meet, keeps an outline open."""
    ends: Dict[Tuple[int, int], List[int]] = {}
    places: Dict[Tuple[int, int], Tuple[float, float]] = {}
    closed = 0
    parent: Dict[int, int] = {}

    def find(i: int) -> int:
        while parent[i] != i:
            i = parent[i]
        return i

    def key(x: float, y: float) -> Tuple[int, int]:
        kx, ky = int(round(x / tol)), int(round(y / tol))
        for dx in (0, -1, 1):  # a corner that falls between two cells
            for dy in (0, -1, 1):
                if (kx + dx, ky + dy) in places:
                    return kx + dx, ky + dy
        places[(kx, ky)] = (x, y)
        return kx, ky

    for g in geometry:
        if g.get("x") or g["kind"] == "point":
            continue
        pts = end_points(g)
        if pts is None:
            closed += 1
            continue
        parent[g["i"]] = g["i"]
        for x, y in pts:
            ends.setdefault(key(x, y), []).append(g["i"])
    bad = [k for k, who in ends.items() if len(who) != 2]
    for who in ends.values():
        for other in who[1:]:
            parent[find(other)] = find(who[0])
    broken = {find(ends[k][0]) for k in bad}
    closed += len({find(i) for i in parent} - broken)
    return {"closed": closed, "open": len(broken), "open_ends": [list(places[k]) for k in bad]}


def end_points(g: Dict[str, Any]) -> Optional[List[Tuple[float, float]]]:
    """The two ends of a curve, or None for a closed one."""
    p = g["p"]
    if g["kind"] == "line":
        return [(p[0], p[1]), (p[2], p[3])]
    if g["kind"] == "arc":
        cx, cy, r, a0, a1 = p
        return [(cx + r * math.cos(a), cy + r * math.sin(a)) for a in (a0, a1)]
    if g["kind"] == "curve":
        first, last = p[0], p[-1]
        return None if math.hypot(first[0] - last[0], first[1] - last[1]) < 1e-6 else [tuple(first), tuple(last)]
    return None


def summary(geometry: Sequence[Dict[str, Any]]) -> str:
    """"4 lines, 1 circle and 2 construction lines" """
    counts: Dict[str, int] = {}
    for g in geometry:
        name = ("construction " if g.get("x") else "") + KINDS[g["kind"]].lower()
        counts[name] = counts.get(name, 0) + 1
    parts = ["%d %s%s" % (n, name, "" if n == 1 else "s") for name, n in counts.items()]
    if not parts:
        return "nothing"
    return parts[0] if len(parts) == 1 else "%s and %s" % (", ".join(parts[:-1]), parts[-1])
