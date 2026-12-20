"""Modeled (helical) screw threads: the profiles, their volumes and the FreeCAD solids.

A thread is cut with one helical sweep of a planar profile around the thread axis:

* an **internal** thread (a tapped hole) is cut by the *ridge*: the shape of the mating bolt's tooth,
  from just inside the drilled core out to the major diameter;
* an **external** thread (a bolt, a shaft end) is cut by the *groove*: the shape of the mating nut's
  tooth, from the outside of the cylinder down to the root diameter d3.

The profiles follow the basic profile of :func:`standards.thread_profile` (ISO 68-1 / ASME B1.1 60
degree threads, Whitworth 55 degree pipe threads) with flat crests and roots. A ``clearance`` moves the
whole profile outwards (internal threads) or inwards (external threads) by that radial amount, which is
how threads are usually loosened for 3D printing.

The sweep is a screw motion of a profile that contains the axis, so its volume is exactly
2 pi * (first moment of the profile about the axis) per turn: :func:`sweep_volume` gives it without
FreeCAD, and the tools check the FreeCAD solid against it.

Pure helpers (profiles, volumes) need no FreeCAD; :func:`helical_solid` imports FreeCAD's ``Part``
lazily.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

Point = Tuple[float, float]  # (radius, axial position)

OVERLAP = 0.15  # times the pitch: how far a profile reaches past the surface it must cut from
VOLUME_TOLERANCE = 0.01  # relative: a swept solid whose volume is further off than this is refused


def tooth_width(profile: Dict[str, float], radius: float) -> float:
    """Axial width of the external thread's tooth (the bolt's material) at ``radius``."""
    half = math.radians(profile["angle"] / 2.0)
    return profile["pitch"] / 2.0 - 2.0 * (radius - profile["pitch_diameter"] / 2.0) * math.tan(half)


def internal_cutter_profile(profile: Dict[str, float], clearance: float = 0.0) -> List[Point]:
    """The ridge that cuts an internal thread: the mating bolt's tooth between the internal minor diameter D1
    and the major diameter D (moved out by ``clearance``), reaching OVERLAP * P further in so it overlaps the
    drilled core. Centred on z = 0, as a closed polygon (first point not repeated)."""
    P = profile["pitch"]
    r1 = profile["minor_internal"] / 2.0 + clearance
    r2 = profile["major"] / 2.0 + clearance
    w1 = tooth_width(profile, profile["minor_internal"] / 2.0)
    w2 = tooth_width(profile, profile["major"] / 2.0)
    r0 = r1 - OVERLAP * P
    return [(r0, -w1 / 2), (r1, -w1 / 2), (r2, -w2 / 2), (r2, w2 / 2), (r1, w1 / 2), (r0, w1 / 2)]


def external_cutter_profile(profile: Dict[str, float], clearance: float = 0.0,
                            outer_radius: Optional[float] = None) -> List[Point]:
    """The groove that cuts an external thread: the mating nut's tooth between the root diameter d3 and the
    major diameter D (moved in by ``clearance``), reaching OVERLAP * P past ``outer_radius`` (default D / 2)
    so it cuts through the surface of the cylinder. Centred on z = 0."""
    P = profile["pitch"]
    r3 = profile["minor_external"] / 2.0 - clearance
    r2 = profile["major"] / 2.0 - clearance
    w3 = P - tooth_width(profile, profile["minor_external"] / 2.0)
    w2 = P - tooth_width(profile, profile["major"] / 2.0)
    r4 = max(outer_radius or 0.0, profile["major"] / 2.0) + OVERLAP * P
    return [(r3, -w3 / 2), (r2, -w2 / 2), (r4, -w2 / 2), (r4, w2 / 2), (r2, w2 / 2), (r3, w3 / 2)]


def profile_width(points: Sequence[Point]) -> float:
    zs = [z for _r, z in points]
    return max(zs) - min(zs)


def area_and_moment(points: Sequence[Point]) -> Tuple[float, float]:
    """(area, first moment about the axis = integral of r dA) of a simple polygon in the (r, z) plane."""
    a = m = 0.0
    n = len(points)
    for i in range(n):
        r0, z0 = points[i]
        r1, z1 = points[(i + 1) % n]
        cross = r0 * z1 - r1 * z0
        a += cross
        m += (r0 + r1) * cross
    return abs(a) / 2.0, abs(m) / 6.0


def sweep_volume(points: Sequence[Point], pitch: float, height: float) -> float:
    """Volume swept by the profile in a screw motion of ``pitch`` over ``height`` (exact while consecutive turns
    do not overlap, which the profiles above guarantee)."""
    _area, moment = area_and_moment(points)
    return 2.0 * math.pi * moment * height / pitch


def sweep_span(points: Sequence[Point], height: float) -> Tuple[float, float]:
    """Axial range (relative to the profile's start position) that the sweep covers."""
    zs = [z for _r, z in points]
    return min(zs), height + max(zs)


def plan_sweep(points: Sequence[Point], pitch: float, start: float, end: float) -> Tuple[float, float]:
    """(z of the profile's centre at the start, sweep height) for a thread that begins (full profile) at or
    before ``start`` - one pitch before it - and whose profile stays within ``end``."""
    half = profile_width(points) / 2.0
    z0 = start - pitch
    height = (end - half) - z0
    return z0, max(height, 0.0)


# --------------------------------------------------------------------------
# FreeCAD
# --------------------------------------------------------------------------


def _helix(Part, pitch: float, height: float, radius: float):
    """A right-handed helix along +Z starting at (radius, 0, 0), as a wire of one edge per turn.

    Each turn is ``makeHelix`` over one pitch, copied up the axis, so the error of a single long B-spline does
    not accumulate; ``makeLongHelix`` is not used because in some FreeCAD versions its pitch drifts (a 20 mm
    helix came out 6 % short)."""
    turns = int(height / pitch + 1e-9)
    rest = height - turns * pitch
    edges = []
    if turns:
        one = Part.makeHelix(pitch, pitch, radius).Edges[0]
        for k in range(turns):
            e = one.copy()
            e.translate(_vector(0, 0, k * pitch))
            edges.append(e)
    if rest > 1e-6 * pitch:
        e = Part.makeHelix(pitch, rest, radius).Edges[0]
        e.translate(_vector(0, 0, turns * pitch))
        edges.append(e)
    return Part.Wire(edges)


def _vector(x: float, y: float, z: float):
    import FreeCAD as App  # type: ignore

    return App.Vector(x, y, z)


def _solid_of(shape):
    import Part  # type: ignore

    if shape.ShapeType == "Solid":
        return shape
    if shape.Solids:
        return shape.Solids[0] if len(shape.Solids) == 1 else None
    try:
        return Part.Solid(Part.Shell(shape.Faces))
    except Exception:
        return None


def helical_solid(App, points: Sequence[Point], pitch: float, height: float, z0: float, origin, axis):
    """The solid swept by the profile ``points`` (r, z relative to z0) in a right-handed screw motion of
    ``pitch`` over ``height`` along ``axis`` (a unit vector), the profile's z = 0 at ``origin + axis * z0``.

    Tries a binormal-mode pipe shell (the profile keeps the axis direction, as FreeCAD's own helix features
    do), then a Frenet sweep; the result must be a valid solid within VOLUME_TOLERANCE of
    :func:`sweep_volume`. Raises RuntimeError otherwise."""
    import Part  # type: ignore

    V = App.Vector
    radius = sum(r for r, _z in points) / len(points)
    pts = [V(r, 0, z + z0) for r, z in points]
    profile = Part.makePolygon(pts + [pts[0]])
    expected = sweep_volume(points, pitch, height)
    errors = []
    attempts = []

    def binormal():
        helix = Part.Wire(_helix(Part, pitch, height, radius))
        helix.translate(V(0, 0, z0))
        mps = Part.BRepOffsetAPI.MakePipeShell(helix)
        mps.setBiNormalMode(V(0, 0, 1))
        mps.add(profile, False, False)
        mps.build()
        mps.makeSolid()
        return mps.shape()

    def frenet():
        helix = Part.Wire(_helix(Part, pitch, height, radius))
        helix.translate(V(0, 0, z0))
        return helix.makePipeShell([profile], True, True)

    attempts = [("binormal", binormal), ("frenet", frenet)]
    for name, make in attempts:
        try:
            solid = _solid_of(make())
        except Exception as exc:  # pragma: no cover - depends on the kernel
            errors.append("%s: %s" % (name, exc))
            continue
        if solid is None:
            errors.append("%s: no single solid" % name)
            continue
        if solid.Volume < 0:
            solid.reverse()
        if not solid.isValid():
            try:
                solid.fix(1e-7, 1e-7, 1e-7)
            except Exception:
                pass
        if not solid.isValid():
            errors.append("%s: invalid solid" % name)
            continue
        if abs(solid.Volume - expected) > VOLUME_TOLERANCE * expected:
            errors.append("%s: volume %.4g instead of %.4g" % (name, solid.Volume, expected))
            continue
        rot = App.Rotation(V(0, 0, 1), axis)
        solid.Placement = App.Placement(origin, rot).multiply(solid.Placement)
        return solid
    raise RuntimeError("the helical sweep failed (%s)" % "; ".join(errors))
