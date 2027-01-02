"""Setups on the part's sides for ``generate_toolpaths``: on a three-axis machine, what the top and bottom cannot reach
is milled with the part clamped with that side up, one program for each side, each with its own zero.

They come after the other programs, so the part is out of its stock: it is its own stock, held in a vise or a
fixture. This module turns the part, tells what the other setups have already made from what is still to do, and
writes what the operator needs to know: how the part stands, where the jaws can hold it and where zero is. It looks
for two flat, parallel faces for the jaws and a flat face to rest on, and says so when there are none.

The turn is a plain rotation by a quarter, so a dimension that was along X, Y or Z still is along an axis.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from ..cam.dropcutter import Mesh, Roof, turned
from .cam_surface import cuts

SIDES = ("front", "back", "left", "right")
# side: (the axis and angle that bring it up, the face the part then stands on, where the part's top points)
TURNS: Dict[str, Tuple[Tuple[int, int, int], float, str, str]] = {
    "front": ((1, 0, 0), -90.0, "back", "the back of the machine, away from you"),
    "back": ((1, 0, 0), 90.0, "front", "the front of the machine, towards you"),
    "left": ((0, 1, 0), 90.0, "right", "the right"),
    "right": ((0, 1, 0), -90.0, "left", "the left"),
}
# what the sides of the turned part are: which face of the part is at -X, +X, -Y and +Y then
ROUND: Dict[str, Tuple[str, str, str, str]] = {
    "front": ("left", "right", "bottom", "top"), "back": ("left", "right", "top", "bottom"),
    "left": ("bottom", "top", "front", "back"), "right": ("top", "bottom", "front", "back")}
AXES = {"front": "-Y", "back": "+Y", "left": "-X", "right": "+X"}  # which way each side faces
GRIP = 3.0  # mm of height the jaws need at least
REST = 0.25  # share of its footprint the part should rest on
TALL = 3.0  # x its narrower side: a part taller than this tips or sings in a vise
DONE = 0.95  # share of a face another setup reaches for it to be finished there


def turn_vector(v: Sequence[float], side: str) -> Tuple[float, float, float]:
    x, y, z = v
    return {"front": (x, z, -y), "back": (x, -z, y), "left": (z, y, -x), "right": (-z, y, x)}[side]


def turn_point(p: Sequence[float], center: Sequence[float], side: str) -> Tuple[float, float, float]:
    """A point after turning the part about its centre so that ``side`` is up."""
    v = turn_vector([p[i] - center[i] for i in range(3)], side)
    return (center[0] + v[0], center[1] + v[1], center[2] + v[2])


def turn_shape(App, shape, side: str):
    axis, angle, _, _ = TURNS[side]
    out = shape.copy()
    out.rotate(shape.BoundBox.Center, App.Vector(*axis), angle)
    return out


def finished(ways: Sequence[Mesh], surfaces: bool) -> Set[int]:
    """The faces (Face1 is 1) setups on the part turned these ways can finish: open from above, and level or upright, or sloped
    where they mill ``surfaces``. What stands in two setups may be reached from either."""
    roofs = [Roof(m) for m in ways]
    done: Dict[int, float] = {}
    whole: Dict[int, float] = {}
    for t, f in enumerate(ways[0].faces if ways else ()):
        whole[f] = whole.get(f, 0.0) + ways[0].areas[t]
        for m, roof in zip(ways, roofs):
            nz = m.normals[t][2]
            made = abs(nz) < 0.02 or nz > 1 - 1e-6 or (surfaces and nz > 0)
            if made and roof.open(m.centre(t), m.normals[t]):
                done[f] = done.get(f, 0.0) + ways[0].areas[t]
                break
    return {f for f, a in whole.items() if done.get(f, 0.0) >= DONE * a}


def turned_mesh(mesh: Mesh, side: str) -> Mesh:
    return turned(mesh, lambda p: turn_vector(p, side))


def flipped_mesh(mesh: Mesh) -> Mesh:
    return turned(mesh, lambda p: (-p[0], p[1], -p[2]))


def still_open(warnings: Sequence[str], done: Set[int]) -> List[str]:
    """The warnings without those about faces under an overhang that another setup finishes (``done``)."""
    out = []
    for text in warnings:
        names = re.match(r"Face\d+(?:,? Face\d+)*(?! and)", text) if "under an overhang" in text else None
        if names:
            left = [n for n in re.findall(r"\d+", names.group(0)) if int(n) not in done]
            if not left:
                continue
            text = (", " if "," in names.group(0) else " ").join("Face" + n for n in left) + text[names.end():]
        out.append(text)
    return out


def _flat_at(shape, axis: int, high: bool) -> List[Any]:
    """The flat upright faces at the part's outermost X or Y, facing out."""
    bb = shape.BoundBox
    want = (bb.XMax if high else bb.XMin) if axis == 0 else (bb.YMax if high else bb.YMin)
    out = []
    for f in shape.Faces:
        b = f.BoundBox
        lo, hi = (b.XMin, b.XMax) if axis == 0 else (b.YMin, b.YMax)
        if f.Surface.__class__.__name__ == "Plane" and abs(lo - want) < 1e-3 and abs(hi - want) < 1e-3:
            out.append(f)
    return out


def grips(shape, deepest: float) -> List[Dict[str, Any]]:
    """Where vise jaws can hold the turned part below ``deepest``, the lowest cut: {axis (0: on its left and right sides,
    1: on its front and back), height of the faces the jaws have from the part's bottom, length along the jaws}, best first."""
    bb = shape.BoundBox
    out = []
    for axis in (1, 0):
        best = None
        for a in _flat_at(shape, axis, False):
            for b in _flat_at(shape, axis, True):
                p, q = a.BoundBox, b.BoundBox
                low = max(p.ZMin, q.ZMin)
                top = min(p.ZMax, q.ZMax, deepest)
                long = (min(p.XMax, q.XMax) - max(p.XMin, q.XMin) if axis else min(p.YMax, q.YMax) - max(p.YMin, q.YMin))
                if top - low >= GRIP and long >= GRIP and low - bb.ZMin < 1.0:
                    if best is None or (top - low) * long > best["height"] * best["length"]:
                        best = {"axis": axis, "height": top - low, "length": long}
        if best:
            out.append(best)
    return sorted(out, key=lambda g: -g["length"] * min(g["height"], 20.0))


def _n(v: float) -> str:
    return ("%.3f" % v).rstrip("0").rstrip(".")


def note(side: str, zero: str, size: Sequence[float]) -> str:
    """How the part stands in this setup and where its zero is, in words; for the program's header and the setup sheet."""
    _, _, down, top = TURNS[side]
    where = ("the centre of the part as it stands (probe both edges in X and in Y and take the middle)" if zero == "center" else
             "the front left corner of the part as it stands")
    return ("Take the part out of its stock first: cut the tabs, file them flush and clean the part. Stand it on its %s side, so "
            "that its %s side is up and its top points to %s. It is now %s wide in X, %s deep in Y and %s mm high: measure "
            "that, to be sure of the way it stands. Zero X Y on %s, and Z on its highest point" % (
                down, side, top, _n(size[0]), _n(size[1]), _n(size[2]), where))


def clamping(shape, side: str, deepest: float, past: float, below: float) -> Tuple[str, List[str]]:
    """How to hold the turned part (Z of the setup's shape): a sentence for the operator, and warnings. ``deepest``: its lowest
    cut beside or in the part; ``past``: how far the mill goes past its sides; ``below``: how far a tool comes out under it."""
    bb = shape.BoundBox
    found = grips(shape, deepest)
    warnings: List[str] = []
    names = ROUND[side]
    if found:
        text = []
        for g in found:
            pair = names[2:] if g["axis"] == 1 else names[:2]
            text.append("its %s and %s sides, up to %s mm above its lowest point" % (pair[0], pair[1], _n(math.floor(g["height"] * 10 + 1e-6) / 10)))
        how = "Hold it in the vise on %s. " % ", or on ".join(text)
        how += ("No cut goes over the part's sides: the jaws must stay below its top" if deepest > bb.ZMax - 1e-6 else
                "The lowest cut over its sides is %s mm above its lowest point: the jaws must stay below that" % (
                    _n(round(deepest - bb.ZMin, 2))))
    else:
        how = ("This tool found no two flat parallel sides the jaws could hold below the lowest cut, %s mm above the part's lowest "
               "point: it needs a fixture or soft jaws" % _n(round(deepest - bb.ZMin, 2)))
        warnings.append("%s setup: no two flat parallel sides for vise jaws below the lowest cut: make a fixture or soft jaws "
                        "before running it" % side)
    rest = sum(f.Area for f in shape.Faces if f.Surface.__class__.__name__ == "Plane" and abs(f.BoundBox.ZMax - bb.ZMin) < 1e-3)
    share = rest / max(1e-9, bb.XLength * bb.YLength)
    if share < REST:
        warnings.append("%s setup: the part rests on %s: support it with packing or a fixture so the cuts do not push it "
                        "down or tip it" % (side, "%d %% of its footprint" % round(100 * share) if rest > 1e-3 else "no flat face"))
    if bb.ZLength > TALL * min(bb.XLength, bb.YLength):
        warnings.append("%s setup: the part stands %s mm high on %s mm: hold it high up or support it, and cut lightly"
                        % (side, _n(round(bb.ZLength, 1)), _n(round(min(bb.XLength, bb.YLength), 1))))
    if past > 0.01:
        how += ". The mill goes up to %s mm past the part's sides: nothing may stand there above the lowest cut" % _n(math.ceil(past * 10) / 10)
    if below > 0:
        how += ". A tool comes out up to %s mm below the part: set it on parallels with that room under it" % _n(math.ceil(below * 10) / 10)
    return how, warnings


def reached(ops: Sequence[Any], shape, breakthrough: float, through: Sequence[Dict[str, Any]],
            openings: bool) -> Tuple[float, float, float]:
    """For :func:`clamping`: the lowest cut where the mill is over the part's edge, how far its edge goes past the part, and how
    far tools come out below it."""
    bb = shape.BoundBox
    deepest, past = bb.ZMax, 0.0
    for op in ops:
        r = op.tool.diameter / 2.0
        for points in cuts(op, 0.5):
            for x, y, z in points:
                out = max(bb.XMin - x, x - bb.XMax, bb.YMin - y, y - bb.YMax) + r
                if out > 0.01 and z < bb.ZMax - 1e-6:
                    deepest, past = min(deepest, z), max(past, out)
    below = [max(breakthrough, h.get("below", 0.0)) + 0.3 * h["diameter"] for h in through] + ([breakthrough] if openings else [])
    return deepest, past, max(below or [0.0])


def numbers(names: Optional[Sequence[str]]) -> Set[int]:
    return {int(n[4:]) for n in names or ()}
