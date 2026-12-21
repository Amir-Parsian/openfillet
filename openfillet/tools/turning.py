"""Whether a part can be turned on a lathe, and about which axis. Plain geometry, no FreeCAD, so the rules
are unit-tested; ``cost_tools`` describes the part's faces and calls :func:`analyse`.

A face is turned when a lathe tool makes it while the part spins about the axis: a cylinder, cone,
torus or surface of revolution whose axis is the turning axis, a sphere centred on it, or a flat face
square to the axis whose outer edge is circles about it (a faced shoulder or end; holes inside it are
features). Every other face (a flat,
a cross or off-axis hole, a keyway, gear teeth, a knurl modelled as faces) is a feature machined
after turning. The turning axis is the axis, of all the revolved faces' axes, that turns the most
surface; a part is a turned part when that is at least :data:`TURNED_SHARE` of its surface.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

TURNED_SHARE = 0.6  # share of the surface turned about one axis for a turned part
REVOLVED = ("cylinder", "cone", "torus", "revolution")
PARALLEL = 1.0 - 1e-6

Vec = Tuple[float, float, float]


def _sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(a: Sequence[float]) -> Vec:
    n = math.sqrt(_dot(a, a))
    if n == 0:
        raise ValueError("zero-length axis")
    return (a[0] / n, a[1] / n, a[2] / n)


def distance_to_line(p: Sequence[float], point: Sequence[float], direction: Sequence[float]) -> float:
    """Distance from ``p`` to the line through ``point`` along the unit vector ``direction``."""
    c = _cross(_sub(p, point), direction)
    return math.sqrt(_dot(c, c))


def _parallel(a: Sequence[float], b: Sequence[float]) -> bool:
    return abs(_dot(_unit(a), _unit(b))) > PARALLEL


def _on_line(face: Dict[str, Any], point: Vec, direction: Vec, tol: float) -> bool:
    kind = face["kind"]
    if kind in REVOLVED:
        return _parallel(face["axis"], direction) and distance_to_line(face["center"], point, direction) < tol
    if kind == "sphere":
        return distance_to_line(face["center"], point, direction) < tol
    if kind == "plane":
        circles = face.get("circles") or []
        return (_parallel(face["axis"], direction) and bool(circles) and not face.get("other_edges")
                and all(_parallel(axis, direction) and distance_to_line(center, point, direction) < tol
                        for center, axis in circles))
    return False


def _groups(faces: Sequence[Dict[str, Any]], ids: Sequence[int]) -> int:
    """Connected groups among the faces ``ids`` (by shared edge keys): the features."""
    parent = {i: i for i in ids}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: Dict[Any, int] = {}
    for i in ids:
        for key in faces[i].get("edges") or []:
            if key in owner:
                a, b = find(owner[key]), find(i)
                if a != b:
                    parent[a] = b
            else:
                owner[key] = i
    return len({find(i) for i in ids})


def analyse(faces: Sequence[Dict[str, Any]], tol: float = 1e-3) -> Dict[str, Any]:
    """The best turning axis of a part described face by face.

    Each face is a dict: ``kind`` (cylinder, cone, torus, revolution, sphere, plane or other), ``area``;
    for revolved faces ``axis`` (direction) and ``center`` (a point on the axis); for a sphere
    ``center``; for a plane ``axis`` (its normal), ``circles`` ([(center, axis)] of the circular edges of its
    outer wire) and ``other_edges`` (True when its outer wire has edges that are not circles); optionally ``edges``, keys of
    its edges, to group the other faces into features.

    Returns ``share`` (of the surface turned about the best axis, 0 when no face is revolved),
    ``turned`` (True from :data:`TURNED_SHARE`), and with an axis: ``point``, ``direction``,
    ``turned_faces`` and ``other_faces`` (indices), ``turned_area``, ``other_area`` and ``features``
    (connected groups of the other faces)."""
    total = sum(float(f["area"]) for f in faces)
    lines: List[Tuple[Vec, Vec]] = []
    for f in faces:
        if f["kind"] not in REVOLVED:
            continue
        d = _unit(f["axis"])
        # one sign per direction, so the same axis is not tried twice
        for c in d:
            if abs(c) > 1e-9:
                if c < 0:
                    d = (-d[0], -d[1], -d[2])
                break
        p = tuple(float(x) for x in f["center"])
        if not any(_parallel(d, e) and distance_to_line(p, q, e) < tol for q, e in lines):
            lines.append((p, d))  # type: ignore[arg-type]
    best: Optional[Dict[str, Any]] = None
    for p, d in lines:
        on = [i for i, f in enumerate(faces) if _on_line(f, p, d, tol)]
        area = sum(float(faces[i]["area"]) for i in on)
        if best is None or area > best["turned_area"] + 1e-9:
            best = {"point": p, "direction": d, "turned_faces": on, "turned_area": area}
    if best is None or total <= 0:
        return {"share": 0.0, "turned": False}
    others = [i for i in range(len(faces)) if i not in set(best["turned_faces"])]
    share = best["turned_area"] / total
    best.update({"share": share, "turned": share >= TURNED_SHARE, "other_faces": others,
                 "other_area": total - best["turned_area"], "features": _groups(faces, others) if others else 0})
    return best
