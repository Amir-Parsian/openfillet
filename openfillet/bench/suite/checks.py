"""Custom checks for benchmark tasks ("type": "python").

Each function runs inside FreeCAD after a run, as ``function(env, **args)`` with the task's
``args``. ``env`` has:

* ``App``          the FreeCAD module
* ``doc``          the active document
* ``objects``      the result objects (visible top-level solids)
* ``shape``        their combined shape (global placement), or None
* ``text``         the copilot's final answer
* ``workdir``      the run's working folder (exported files)
* ``description``  the measured description (see ``openfillet.bench.checks.empty_description``)

Return ``True``/``False`` or ``(ok, "detail")``. Raised exceptions count as failures. Keep FreeCAD
imports inside the functions: task files are validated without FreeCAD.
"""

import math

_AXES = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1), "+x": (1, 0, 0), "+y": (0, 1, 0), "+z": (0, 0, 1),
         "-x": (-1, 0, 0), "-y": (0, -1, 0), "-z": (0, 0, -1)}


def _f(x):
    return "%g" % round(x, 4)


def hole_positions(env, radius, positions, tol=0.01):
    """Holes of ``radius`` along Z sit at ``positions`` ([x, y] from the result's bounding-box minimum).

    The order does not matter, and every hole of that radius must be listed.
    """
    desc = env.description
    bb = desc.get("bbox")
    if not bb:
        return False, "no geometry"
    found = []
    for c in desc.get("cylinders") or []:
        if abs(c["radius"] - radius) > 1e-3 or not c.get("hole"):
            continue
        if abs(abs(c["axis"][2]) - 1) > 1e-6:
            continue
        found.append((c["point"][0] - bb["min"][0], c["point"][1] - bb["min"][1]))
    expected = [tuple(p) for p in positions]
    shown = ", ".join("(%s, %s)" % (_f(x), _f(y)) for x, y in sorted(found)) or "none"
    if len(found) != len(expected):
        return False, "%d holes of r=%s at %s; expected %d" % (len(found), _f(radius), shown, len(expected))
    unmatched = list(found)
    for ex, ey in expected:
        hit = next((p for p in unmatched if abs(p[0] - ex) <= tol and abs(p[1] - ey) <= tol), None)
        if hit is None:
            return False, "no hole at (%s, %s); holes at %s" % (_f(ex), _f(ey), shown)
        unmatched.remove(hit)
    return True, "holes at %s" % shown


def planar_face(env, normal, area=None, center=None, rel=0.001, tol=0.01):
    """A planar face whose outward normal is ``normal`` ("+z", "-x", ...), with ``area`` (within ``rel``)
    and/or center of mass ``center`` ([x, y, z] within ``tol``)."""
    if env.shape is None:
        return False, "no geometry"
    App = env.App
    want = App.Vector(*_AXES[normal])
    seen = []
    for face in env.shape.Faces:
        if type(face.Surface).__name__ != "Plane":
            continue
        u0, u1, v0, v1 = face.ParameterRange
        n = face.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
        if n.dot(want) < 1 - 1e-6:
            continue
        com = face.CenterOfMass
        seen.append("area %s at (%s, %s, %s)" % (_f(face.Area), _f(com.x), _f(com.y), _f(com.z)))
        if area is not None and abs(face.Area - area) > rel * area:
            continue
        if center is not None and any(abs(a - b) > tol for a, b in zip((com.x, com.y, com.z), center)):
            continue
        return True, "face with area %s at (%s, %s, %s)" % (_f(face.Area), _f(com.x), _f(com.y), _f(com.z))
    what = " ".join(x for x in ("area %s" % _f(area) if area is not None else "",
                                "at (%s)" % ", ".join(_f(c) for c in center) if center is not None else "") if x)
    return False, "no %s face %s; %s faces: %s" % (normal, what, normal, "; ".join(seen[:8]) or "none")


def surface_count(env, surface, count):
    """Exactly ``count`` faces whose surface type is ``surface`` (Plane, Cylinder, Cone, Sphere, Toroid, ...)."""
    if env.shape is None:
        return False, "no geometry"
    types = {}
    for face in env.shape.Faces:
        name = type(face.Surface).__name__
        types[name] = types.get(name, 0) + 1
    n = types.get(surface, 0)
    detail = "%d %s face(s); faces: %s" % (n, surface, ", ".join("%s %d" % kv for kv in sorted(types.items())))
    return n == count, detail


def distance_between_holes(env, radius, distance, tol=0.01):
    """Two holes of ``radius`` along Z whose axes are ``distance`` apart."""
    holes = [c for c in env.description.get("cylinders") or [] if abs(c["radius"] - radius) <= 1e-3 and c.get("hole")]
    if len(holes) != 2:
        return False, "%d holes of r=%s" % (len(holes), _f(radius))
    (x1, y1, _), (x2, y2, _) = holes[0]["point"], holes[1]["point"]
    d = math.hypot(x2 - x1, y2 - y1)
    return abs(d - distance) <= tol, "holes %s mm apart" % _f(d)


def bolt_circle(env, radius, count, pcd, center=(0, 0), start_angle=None, tol=0.02):
    """``count`` holes of ``radius`` along Z, equally spaced on a circle of diameter ``pcd`` around
    ``center`` ([x, y] in document coordinates). ``start_angle`` (degrees from +X) fixes the first hole."""
    holes = [c for c in env.description.get("cylinders") or []
             if abs(c["radius"] - radius) <= 1e-3 and c.get("hole") and abs(abs(c["axis"][2]) - 1) <= 1e-6]
    cx, cy = center
    pts = [(c["point"][0] - cx, c["point"][1] - cy) for c in holes]
    shown = ", ".join("(%s, %s)" % (_f(x + cx), _f(y + cy)) for x, y in sorted(pts)) or "none"
    if len(pts) != count:
        return False, "%d holes of r=%s at %s; expected %d" % (len(pts), _f(radius), shown, count)
    for x, y in pts:
        if abs(math.hypot(x, y) - pcd / 2.0) > tol:
            return False, "hole at (%s, %s) is %s mm from the centre; expected %s" % (
                _f(x + cx), _f(y + cy), _f(math.hypot(x, y)), _f(pcd / 2.0))
    angles = sorted(math.degrees(math.atan2(y, x)) % 360.0 for x, y in pts)
    step = 360.0 / count
    arc_tol = math.degrees(tol / (pcd / 2.0)) + 1e-6
    for a, b in zip(angles, angles[1:] + [angles[0] + 360.0]):
        if abs((b - a) - step) > arc_tol:
            return False, "holes are not equally spaced (angles %s)" % ", ".join(_f(x) for x in angles)
    if start_angle is not None:
        if not any(abs(((a - start_angle + 180.0) % 360.0) - 180.0) <= arc_tol for a in angles):
            return False, "no hole at %s degrees (angles %s)" % (_f(start_angle), ", ".join(_f(x) for x in angles))
    return True, "%d holes of r=%s on a %s mm circle" % (count, _f(radius), _f(pcd))


def ring_crossings(env, radius, z, count, center=(0, 0), samples=1440):
    """Walking once around the circle of ``radius`` at height ``z`` (around ``center`` [x, y]) passes
    through the material ``count`` separate times: the teeth of a gear, the spokes of a wheel."""
    if env.shape is None:
        return False, "no geometry"
    App = env.App
    solids = env.shape.Solids
    cx, cy = center
    inside = []
    for k in range(samples):
        a = 2 * math.pi * (k + 0.5) / samples
        p = App.Vector(cx + radius * math.cos(a), cy + radius * math.sin(a), z)
        inside.append(any(s.isInside(p, 1e-6, True) for s in solids))
    if all(inside):
        return False, "the circle of r=%s at z=%s is entirely inside the material" % (_f(radius), _f(z))
    runs = sum(1 for k in range(samples) if inside[k] and not inside[k - 1])
    return runs == count, "%d separate pieces of material on the circle r=%s at z=%s" % (runs, _f(radius), _f(z))


def section_faces(env, z, count, area=None, rel=0.002):
    """A horizontal cut at height ``z`` gives ``count`` separate regions (fins, ribs, walls), with total
    ``area`` (within ``rel``) if given."""
    if env.shape is None:
        return False, "no geometry"
    import Part

    App = env.App
    bb = env.shape.BoundBox
    size = 4 * max(bb.XLength, bb.YLength, 1.0)
    plane = Part.makePlane(size, size, App.Vector(bb.Center.x - size / 2, bb.Center.y - size / 2, z))
    faces = []
    for s in env.shape.Solids:
        faces += s.common(plane).Faces
    total = sum(f.Area for f in faces)
    detail = "%d region(s) with area %s at z=%s" % (len(faces), _f(total), _f(z))
    if len(faces) != count:
        return False, detail + "; expected %d" % count
    if area is not None and abs(total - area) > rel * area:
        return False, detail + "; expected area %s" % _f(area)
    return True, detail


def clearance(env, min_gap, max_gap=None, pairs=None):
    """The result's solids do not overlap, and the smallest gap between any two of them (or the
    ``pairs`` of solid indices given) is at least ``min_gap`` (and at most ``max_gap``)."""
    solids = env.shape.Solids if env.shape is not None else []
    if len(solids) < 2:
        return False, "%d solid(s): nothing to check clearance between" % len(solids)
    idx = pairs or [(i, j) for i in range(len(solids)) for j in range(i + 1, len(solids))]
    smallest = None
    for i, j in idx:
        a, b = solids[i], solids[j]
        if a.BoundBox.intersect(b.BoundBox):
            common = a.common(b).Volume
            if common > 1e-6:
                return False, "solids %d and %d overlap by %s mm³" % (i + 1, j + 1, _f(common))
        d = a.distToShape(b)[0]
        if smallest is None or d < smallest[0]:
            smallest = (d, i, j)
    d, i, j = smallest
    detail = "smallest gap %s mm (solids %d and %d)" % (_f(d), i + 1, j + 1)
    ok = d >= min_gap - 1e-6 and (max_gap is None or d <= max_gap + 1e-6)
    return ok, detail if ok else detail + "; expected %s%s" % (
        _f(min_gap), " to %s" % _f(max_gap) if max_gap is not None else " or more")


def parts_at(env, positions, volume, zmin, zmax, rel=0.02, tol=0.05):
    """One solid of about ``volume`` mm³ (± ``rel``) is centred on each of ``positions`` ([x, y]) and spans
    ``zmin`` to ``zmax`` (± ``tol``): screws in their holes, pins, standoffs."""
    if env.shape is None:
        return False, "no geometry"
    found = []
    for s in env.shape.Solids:
        if abs(s.Volume - volume) > rel * volume:
            continue
        b = s.BoundBox
        found.append(((b.XMin + b.XMax) / 2, (b.YMin + b.YMax) / 2, b.ZMin, b.ZMax))
    problems = []
    for x, y in positions:
        here = [f for f in found if abs(f[0] - x) <= tol and abs(f[1] - y) <= tol]
        if len(here) != 1:
            problems.append("%d part(s) of %s mm³ at (%s, %s)" % (len(here), _f(volume), _f(x), _f(y)))
            continue
        z0, z1 = here[0][2], here[0][3]
        if abs(z0 - zmin) > tol or abs(z1 - zmax) > tol:
            problems.append("the part at (%s, %s) spans z = %s to %s, expected %s to %s"
                            % (_f(x), _f(y), _f(z0), _f(z1), _f(zmin), _f(zmax)))
    if problems:
        return False, "; ".join(problems)
    return True, "%d parts of %s mm³ in place" % (len(positions), _f(volume))


def thread_record(env, size, kind="external", length=None, start=None, axis=None, tol=0.05):
    """A thread of ``size`` (``external`` on a shaft, or ``tapped``) is recorded in a ``CopilotThreads``
    property of some object of the document (the thread tool's record), with its ``length``, ``start`` point
    and ``axis`` (pointing into the material) where given."""
    import json

    seen = []
    for obj in env.doc.Objects:
        raw = getattr(obj, "CopilotThreads", None)
        if not raw:
            continue
        try:
            records = json.loads(raw)
        except ValueError:
            continue
        for rec in records if isinstance(records, list) else [records]:
            seen.append("%s %s" % (rec.get("kind"), rec.get("size")))
            if rec.get("size") != size or rec.get("kind") != kind:
                continue
            if length is not None and abs(float(rec.get("length", -1)) - length) > tol:
                continue
            if start is not None and any(abs(a - b) > tol for a, b in zip(rec.get("start") or [], start)):
                continue
            if axis is not None and any(abs(a - b) > 1e-3 for a, b in zip(rec.get("axis") or [], axis)):
                continue
            return True, "%s %s thread recorded on %s (%s)" % (kind, size, obj.Name, rec.get("callout"))
    return False, "no matching %s %s thread recorded; found: %s" % (kind, size, ", ".join(seen) or "none")


def engraved(env, top_z, depth, center, height, tol=0.3, min_removed=1.0):
    """Material is cut ``depth`` mm deep into the face at ``top_z`` (an engraving), in a region centred on
    ``center`` ([x, y]) that is ``height`` mm tall in Y (text cap height), and nowhere deeper."""
    if env.shape is None:
        return False, "no geometry"
    import Part

    App = env.App
    b = env.shape.BoundBox
    slab = Part.makeBox(b.XLength, b.YLength, depth + 1.0, App.Vector(b.XMin, b.YMin, top_z - depth - 1.0))
    removed = slab.cut(env.shape)
    if removed.Volume < min_removed:
        return False, "only %s mm³ removed below z = %s" % (_f(removed.Volume), _f(top_z))
    r = removed.BoundBox
    cx, cy = (r.XMin + r.XMax) / 2, (r.YMin + r.YMax) / 2
    problems = []
    if abs(r.ZMin - (top_z - depth)) > 0.02 or r.ZMax < top_z - 1e-3:
        problems.append("cut from z = %s to %s, expected %s deep from z = %s" % (_f(r.ZMin), _f(r.ZMax), _f(depth),
                                                                              _f(top_z)))
    if abs(cx - center[0]) > 2 * tol or abs(cy - center[1]) > tol:
        problems.append("centred at (%s, %s), expected (%s, %s)" % (_f(cx), _f(cy), _f(center[0]), _f(center[1])))
    if abs(r.YLength - height) > tol:
        problems.append("%s mm tall, expected %s" % (_f(r.YLength), _f(height)))
    detail = "%s mm³ removed, %s x %s mm, z %s to %s" % (_f(removed.Volume), _f(r.XLength), _f(r.YLength),
                                                         _f(r.ZMin), _f(r.ZMax))
    return (False, detail + "; " + "; ".join(problems)) if problems else (True, detail)


def flat_pattern_dxf(env, path, size, circles=None, tol=0.05):
    """The DXF at ``path`` (in the run's folder) is a flat pattern ``size`` [x, y] mm overall (either way
    round), with circles of the given diameters ``circles`` (a list) among its contours."""
    import os

    from openfillet.drawing2d.dxf import read_dxf
    from openfillet.drawing2d.geometry import Circle, bbox

    full = os.path.join(env.workdir or "", path)
    if not os.path.isfile(full):
        return False, "%s was not written" % path
    with open(full, "rb") as fh:
        drawing = read_dxf(fh.read())
    cut = [e for e in drawing.entities if not str(getattr(e, "layer", "")).upper().startswith("BEND")]
    box = bbox(cut)
    if box is None:
        return False, "%s has no geometry" % path
    got = sorted((box[2] - box[0], box[3] - box[1]))
    want = sorted(size)
    detail = "%s is %s x %s mm" % (path, _f(box[2] - box[0]), _f(box[3] - box[1]))
    if any(abs(g - w) > tol for g, w in zip(got, want)):
        return False, detail + ", expected %s x %s" % (_f(size[0]), _f(size[1]))
    if circles:
        have = sorted(round(2 * e.radius, 3) for e in cut if isinstance(e, Circle))
        for d in circles:
            match = [h for h in have if abs(h - d) <= tol]
            if not match:
                return False, detail + "; no %s mm circle (circles: %s)" % (_f(d), ", ".join(map(_f, have)) or "none")
            have.remove(match[0])
    return True, detail


def gear_pair(env, teeth, pitch_radii, center_distance, z, tol=0.05):
    """Two solids are spur gears with ``teeth`` (e.g. [20, 40]) on their ``pitch_radii``, parallel to Z, whose
    centres are ``center_distance`` apart; the teeth are counted around each gear's own centre at ``z``."""
    if env.shape is None:
        return False, "no geometry"
    App = env.App
    solids = sorted(env.shape.Solids, key=lambda s: s.Volume)
    if len(solids) != 2:
        return False, "%d solids, expected two gears" % len(solids)
    centres = []
    for s, n, rp in zip(solids, sorted(teeth), sorted(pitch_radii)):
        b = s.BoundBox
        cx, cy = (b.XMin + b.XMax) / 2, (b.YMin + b.YMax) / 2
        centres.append((cx, cy))
        samples = 72 * n
        inside = [s.isInside(App.Vector(cx + rp * math.cos(2 * math.pi * (k + 0.5) / samples),
                                         cy + rp * math.sin(2 * math.pi * (k + 0.5) / samples), z), 1e-6, True)
                  for k in range(samples)]
        runs = sum(1 for k in range(samples) if inside[k] and not inside[k - 1])
        if runs != n:
            return False, "the gear at (%s, %s) has %d teeth on r = %s, expected %d" % (_f(cx), _f(cy), runs, _f(rp), n)
    d = math.hypot(centres[0][0] - centres[1][0], centres[0][1] - centres[1][1])
    detail = "%d and %d teeth, centres %s mm apart" % (sorted(teeth)[0], sorted(teeth)[1], _f(d))
    return abs(d - center_distance) <= tol, detail + ("" if abs(d - center_distance) <= tol else
                                                      ", expected %s" % _f(center_distance))


def points_inside(env, inside=(), outside=()):
    """The points ``inside`` are in the material and the points ``outside`` are not (in a hole, a slot, the
    air): a quick test that a feature is where it should be."""
    if env.shape is None:
        return False, "no geometry"
    App = env.App
    solids = env.shape.Solids
    bad = []
    for p, want in [(p, True) for p in inside] + [(p, False) for p in outside]:
        got = any(s.isInside(App.Vector(*p), 1e-6, False) for s in solids)
        if got != want:
            bad.append("(%s) is %s the material" % (", ".join(_f(c) for c in p), "inside" if got else "outside"))
    return (False, "; ".join(bad)) if bad else (True, "%d points as expected" % (len(inside) + len(outside)))


def holds(env, **args):
    """The result holds in every load case (see ``openfillet/bench/load_checks.py``); needs Gmsh and CalculiX."""
    from openfillet.bench.load_checks import holds as run

    return run(env, **args)


def weighs(env, **args):
    """The result weighs at most ``at_most`` g at ``density`` kg/m³."""
    from openfillet.bench.load_checks import weighs as run

    return run(env, **args)


def handle_space(env):
    """hidden-grab-handle: as long and high as asked, inside y = 0 to 30, with 35 mm under the grip."""
    import Part

    if env.shape is None:
        return False, "no geometry"
    bb = env.shape.BoundBox
    size = [bb.XMin, bb.XMax, bb.ZMin, bb.ZMax]
    if any(abs(a - b) > 0.01 for a, b in zip(size, (0, 140, 0, 50))) or bb.YMin < -0.01 or bb.YMax > 30.01:
        return False, "x %s to %s, y %s to %s, z %s to %s" % tuple(
            _f(v) for v in (bb.XMin, bb.XMax, bb.YMin, bb.YMax, bb.ZMin, bb.ZMax))
    hand = Part.makeBox(100, 30, 35, env.App.Vector(20, 0, 0))
    blocked = env.shape.common(hand).Volume
    return blocked < 1.0, "room for a hand under the grip" if blocked < 1.0 else "%s mm3 in the way of the hand" % _f(blocked)
