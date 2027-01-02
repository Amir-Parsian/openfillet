"""3D surfaces for ``generate_toolpaths``: which faces of the part need them, the roughing and finishing operations
(:mod:`openfillet.cam.surfacing` works them out), and a check of the finished program against the part's exact shape.

FreeCAD has operations for this (Surface, Waterline and, from 26.3, PlanarSurface), which need the opencamlib package.
They are not used: the FreeCAD a user has may come without it, they differ between releases, and in a pocket with a
filleted floor FreeCAD 1.0 and 26.3 both cut 0.04 mm into the part at their default settings for the mesh.

The check (:func:`verify`) does not trust the paths. It reads the G-code as written and goes along every 3D move in steps
of ``STEP``, to hold the mill against the mesh. Then it takes the positions that came nearest, and others spread over the
program, and asks OpenCascade for the distance between the mill there and the part's real faces.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

from ..cam import gcode, surfacing
from ..cam.dropcutter import Cutter, DropCutter, Mesh, Roof
from ..cam.simulate import Grid

MESH = 0.01  # mm the mesh may be off the part's faces
ALLOWED = 0.03  # mm a finishing cut may be into the part: the mesh, the path's pieces and the program's rounding
LEAVE = 0.3  # mm roughing leaves, at most a twentieth of the finishing mill
SCALLOP = 0.02  # mm
MAX_COLUMNS = 90000
STEP = 0.5  # mm between the positions held against the mesh
CHECKS = 400  # positions checked against the exact shape
CHECK_SECONDS = 30.0
ROUGHING, FINISHING = "Surface roughing", "Surface finishing"


def mesh_of(shape, deflection: float = MESH) -> Mesh:
    """The part as triangles, each with the number of its face (Face1 is 1)."""
    plain = shape.copy()
    plain.tessellate(deflection)  # all at once first, so that faces share the points of their borders
    points: List[Tuple[float, float, float]] = []
    triangles: List[Tuple[int, int, int]] = []
    faces: List[int] = []
    for n, face in enumerate(plain.Faces):
        pts, facets = face.tessellate(deflection)
        base = len(points)
        points += [(p.x, p.y, p.z) for p in pts]
        triangles += [(base + f[0], base + f[1], base + f[2]) for f in facets]
        faces += [n + 1] * len(facets)
    mesh = Mesh(points, triangles, faces)
    return mesh if mesh.volume() > 0 else Mesh(points, [(a, c, b) for a, b, c in triangles], faces)


def _in_hole(face, holes: Sequence[Dict[str, Any]]) -> bool:
    """Whether a face belongs to a hole that is drilled: its wall, its point, its countersink or its thread."""
    bb = face.BoundBox
    for h in holes:
        r = max(h["diameter"] / 2.0, h.get("head_radius", 0.0), (h.get("thread_spec") or {}).get("major", 0.0) / 2.0) + 0.05
        if (bb.XMin > h["x"] - r and bb.XMax < h["x"] + r and bb.YMin > h["y"] - r and bb.YMax < h["y"] + r):
            return True
    return False


def open_share(mesh: Mesh, roof: Roof, faces: Set[int], up: bool = True) -> Dict[int, float]:
    """How much of each face nothing of the part is over, 0 to 1; with ``up`` only the triangles that do not face down."""
    clear: Dict[int, float] = {}
    whole: Dict[int, float] = {}
    for t, f in enumerate(mesh.faces):
        if f not in faces or (up and mesh.normals[t][2] < -surfacing.WALL):
            continue
        whole[f] = whole.get(f, 0.0) + mesh.areas[t]
        if roof.open(mesh.centre(t), mesh.normals[t]):
            clear[f] = clear.get(f, 0.0) + mesh.areas[t]
    return {f: clear.get(f, 0.0) / a for f, a in whole.items() if a > 0}


def sloped_faces(shape, mesh: Mesh, holes: Sequence[Dict[str, Any]] = (), leave_out: Sequence[int] = ()) -> Set[int]:
    """The faces that face up, at least in part, and are neither level nor walls: what 2.5D milling cannot make."""
    found: Set[int] = set()
    tilted: Dict[int, float] = {}
    for t, f in enumerate(mesh.faces):
        if surfacing.WALL < mesh.normals[t][2] < 1.0 - 1e-6:
            tilted[f] = tilted.get(f, 0.0) + mesh.areas[t]
    for f, area in tilted.items():
        if area > 1e-3 and f not in leave_out and not _in_hole(shape.Faces[f - 1], holes):
            found.add(f)
    return found


def walls_on(shape, mesh: Mesh, sloped: Set[int]) -> Set[int]:
    """The walls that stand on these faces, or on a wall that does: 2.5D operations go round level floors and the outline,
    so nothing else finishes them."""
    upright: Dict[int, bool] = {}
    top: Dict[int, float] = {}
    for t, f in enumerate(mesh.faces):
        upright[f] = upright.get(f, True) and abs(mesh.normals[t][2]) <= surfacing.WALL
        top[f] = max([top.get(f, -math.inf)] + [mesh.points[i][2] for i in mesh.triangles[t]])
    out: Set[int] = set()
    for n, face in enumerate(shape.Faces, 1):
        if not upright.get(n):
            continue
        for other in sloped:
            shared = [e for e in face.Edges for o in shape.Faces[other - 1].Edges if e.isSame(o)]
            if any(e.CenterOfMass.z < face.CenterOfMass.z - 1e-3 and e.BoundBox.ZMax < top[n] - 1e-3 for e in shared):
                out.add(n)
    return out


def _names(faces: Sequence[int], most: int = 8) -> str:
    faces = sorted(faces)
    return ", ".join("Face%d" % f for f in faces[:most]) + (" and %d more" % (len(faces) - most) if len(faces) > most else "")


def _n(v: float) -> str:
    return ("%.3f" % v).rstrip("0").rstrip(".")


def not_milled(shape, holes: Sequence[Dict[str, Any]], leave_out: Sequence[int], setup: str = "") -> List[str]:
    """What to say about sloped faces when there is no finishing mill for them."""
    flat = [f for f in shape.Faces if f.Surface.__class__.__name__ != "Plane"]
    if not flat and all(abs(f.normalAt(0, 0).z) > 1 - 1e-6 or abs(f.normalAt(0, 0).z) < 1e-6 for f in shape.Faces):
        return []
    mesh = mesh_of(shape, 0.1)
    found = sloped_faces(shape, mesh, holes, leave_out)
    share = open_share(mesh, Roof(mesh), found)
    found = {f for f in found if share.get(f, 0.0) > 0.05}
    if not found:
        return []
    return ["%s%s %s sloped or curved: not milled. Give finish_tool_diameter, a ball nose mill, to mill %s in 3D" % (
        "%s setup: " % setup if setup else "", _names(sorted(found)), "is" if len(found) == 1 else "are", "it" if len(found) == 1 else "them")]


def _inside_radius(shape, faces: Set[int], holes: Sequence[Dict[str, Any]]) -> Optional[float]:
    """The smallest radius of the hollow round faces among these (fillets on floors), which the mill must fit."""
    radii = []
    for f in faces:
        face = shape.Faces[f - 1]
        s = face.Surface
        kind = s.__class__.__name__
        try:
            u0, u1, v0, v1 = face.ParameterRange
            u, v = (u0 + u1) / 2.0, (v0 + v1) / 2.0
            p, n = face.valueAt(u, v), face.normalAt(u, v)
            if kind == "Cylinder":
                away = p - s.Center
                away = away - s.Axis * away.dot(s.Axis)
                r = s.Radius
            elif kind == "Sphere":
                away, r = p - s.Center, s.Radius
            elif kind == "Toroid":
                flat = p - s.Center
                flat = flat - s.Axis * flat.dot(s.Axis)
                away, r = p - (s.Center + flat.normalize() * s.MajorRadius), s.MinorRadius
            else:
                continue
            if away.dot(n) < 0:
                radii.append(float(r))
        except Exception:
            continue
    return min(radii) if radii else None


def operations(shape, plan: Dict[str, Any], before: Sequence[gcode.Operation],
               stopped: Callable[[], bool] = lambda: False) -> Tuple[List[gcode.Operation], Dict[str, Any], List[str]]:
    """The roughing and finishing operations of a setup's 3D surfaces, what they do, and warnings. ``before``: the
    operations that run before them, whose cuts are taken off the stock first."""
    tool, speeds = plan["finish_tool"]
    rtool, rspeeds = plan["tool"], plan["speeds"]
    warnings: List[str] = []
    mesh = mesh_of(shape)
    sloped = sloped_faces(shape, mesh, plan["holes"], plan.get("not_surfaces") or ())
    share = open_share(mesh, Roof(mesh), sloped)
    hidden = {f for f in sloped if share.get(f, 0.0) < 0.05}
    partly = {f for f in sloped if 0.05 <= share.get(f, 0.0) < 0.95}
    sloped -= hidden
    if hidden:
        warnings.append("%s: sloped or curved but under an overhang, so not milled; this needs another setup" % _names(sorted(hidden)))
    if partly:
        warnings.append("%s: partly under an overhang; only what is open from above is milled" % _names(sorted(partly)))
    if not sloped:
        return [], {}, warnings
    chosen = surfacing.Chosen(mesh, sloped, walls_on(shape, mesh, sloped))
    cutter = Cutter(tool.diameter, tool.corner)
    bb, margin = shape.BoundBox, plan["margin"]
    stock_top, bottom = plan["top"] + plan["stock_top"], plan["bottom"]
    clear = stock_top + plan["clearance"]
    floor = bottom - plan["breakthrough"]
    box = (bb.XMin - margin, bb.YMin - margin, bb.XMax + margin, bb.YMax + margin)
    area = (box[2] - box[0]) * (box[3] - box[1])
    res = max(0.1, min(0.3, tool.diameter / 12.0), math.sqrt(area / MAX_COLUMNS))
    stock = Grid(box, res, stock_top)
    for op in before:
        if stopped():
            raise InterruptedError("stopped")
        if op.tool.kind in ("end mill", "face mill"):
            surfacing_cut(stock, op)
    drop = DropCutter(mesh, cutter)
    paths, info = surfacing.finish(drop, chosen, plan["scallop"], floor, plan.get("finish_stepover"), stopped)
    if not paths:
        warnings.append("%s: the %s found no place to cut (is it too large?)" % (_names(sorted(sloped)), tool.describe()))
        return [], {}, warnings
    # what the finishing mill goes through has to be cleared first, but for what roughing leaves
    wanted = Grid(box, res, stock_top)
    for path in paths:
        surfacing.take_off(wanted, path, cutter)
    leave = plan["finish_stock"]
    tilt = []
    for axis in (1, 0):
        found = sorted((abs(mesh.normals[t][axis]) / mesh.normals[t][2], mesh.areas[t]) for t in chosen.flat)
        half, went = sum(a for _, a in found) * 0.9, 0.0
        at = 0.0
        for v, a in found:
            went += a
            at = v
            if went >= half:
                break
        tilt.append(at)
    roughing = surfacing.rough(mesh, rtool.diameter, leave, surfacing.copied(stock), wanted.h, rspeeds.depth_per_pass,
                               rspeeds.stepover, (tilt[0], tilt[1]), stopped)
    ops = []
    if roughing:
        cmds = surfacing.commands(roughing, stock, Cutter(rtool.diameter), clear, rspeeds.feed, rspeeds.plunge)
        ops.append(gcode.Operation("%s of %d face%s, leaving %s mm" % (ROUGHING, len(sloped), "" if len(sloped) == 1 else "s",
                                                                  _n(leave)), rtool, rspeeds.rpm, cmds))
    # how much the finishing mill meets, beside what is only the steps of the map on a slope
    around = int(math.ceil(max(2 * leave, 0.2 * tool.diameter) / res)) + 1
    most = 0.0
    for j in range(stock.ny):
        for i in range(stock.nx):
            n = j * stock.nx + i
            if stock.h[n] - wanted.h[n] > most + speeds.depth_per_pass and wanted.h[n] < stock_top:
                near = max(max(wanted.h[jj * stock.nx + max(0, i - around):jj * stock.nx + min(stock.nx, i + around + 1)])
                           for jj in range(max(0, j - around), min(stock.ny, j + around + 1)))
                most = max(most, stock.h[n] - near)
    if most > max(speeds.depth_per_pass, 2 * leave):
        warnings.append("the finishing mill meets up to %s mm of stock where the %s mm end mill does not fit: use a smaller "
                        "end mill (tool_diameter)" % (_n(round(most, 1)), _n(rtool.diameter)))
    cmds = surfacing.commands(paths, stock, cutter, clear, speeds.feed, speeds.plunge)
    if plan.get("finish_stepover"):
        ridges = surfacing.scallop(tool.corner, info["apart"])
    else:
        ridges = plan["scallop"]
    ops.append(gcode.Operation("%s of %d face%s, %s mm apart" % (FINISHING, len(sloped), "" if len(sloped) == 1 else "s",
                                                                 _n(round(info["apart"], 2))), tool, speeds.rpm, cmds))
    left = surfacing.left_on(mesh, chosen.all, stock, max(0.1, 3 * ridges))
    left = {f: v for f, v in left.items() if v[0] > max(1.0, 0.02 * shape.Faces[f - 1].Area)}
    if left:
        worst = max(left, key=lambda f: left[f][1])
        small = _inside_radius(shape, set(left), plan["holes"])
        why = ("it is too large for the inside radius of %s mm" % _n(small) if small and small < tool.corner - 1e-6 else
               "it does not reach the corners between them and what stands beside them" if not info["held"] else
               "near the part's bottom it would go below it (breakthrough)")
        warnings.append("the finishing mill leaves material on %s, up to %s mm high (%s): %s" % (
            _names(sorted(left)), _n(round(left[worst][1], 2)), "Face%d" % worst, why))
    lowest_tip = min(p[2] for path in paths for p in path)
    reach = stock_top - lowest_tip
    if reach > 4.0 * tool.diameter:
        warnings.append("the %s reaches %s mm deep, %s x its diameter: it needs that much reach, with a neck no thicker than "
                        "its edges" % (tool.describe(), _n(round(reach, 1)), _n(round(reach / tool.diameter, 1))))
    past = 0.0
    for path in list(paths) + list(roughing):
        for x, y, z in path:
            past = max(past, bb.XMin - x, x - bb.XMax, bb.YMin - y, y - bb.YMax)
    plan["past"] = max(plan.get("past", 0.0), past)
    about = {"faces": ["Face%d" % f for f in sorted(sloped)], "finish_tool": tool.describe(),
             "scallop_mm": round(ridges, 4), "stepover_mm": round(info["apart"], 3), "stock_left_by_roughing_mm": round(leave, 3)}
    if chosen.walls:
        about["walls_finished"] = len({mesh.faces[t] for t in chosen.walls})
    return ops, about, warnings


def cuts(op: gcode.Operation, step: float) -> Iterator[List[Tuple[float, float, float]]]:
    """An operation's cutting moves as points, arcs in pieces about ``step`` long."""
    at: Dict[str, float] = {}
    for name, params in op.commands:
        new = dict(at, **{k: v for k, v in params.items() if k in "XYZ"})
        if name in ("G1", "G2", "G3") and len(at) == 3:
            p, q = (at["X"], at["Y"], at["Z"]), (new["X"], new["Y"], new["Z"])
            points = [p, q]
            if name != "G1":
                cx, cy = p[0] + params.get("I", 0.0), p[1] + params.get("J", 0.0)
                r = math.hypot(p[0] - cx, p[1] - cy)
                a0, a1 = math.atan2(p[1] - cy, p[0] - cx), math.atan2(q[1] - cy, q[0] - cx)
                turn = (a1 - a0) % (2 * math.pi) or 2 * math.pi
                if name == "G2":
                    turn = turn - 2 * math.pi if turn < 2 * math.pi else -turn
                n = max(2, int(r * abs(turn) / step) + 1)
                points = [(cx + r * math.cos(a0 + turn * k / n), cy + r * math.sin(a0 + turn * k / n),
                           p[2] + (q[2] - p[2]) * k / n) for k in range(n)] + [q]
            yield points
        at = new


def surfacing_cut(stock: Grid, op: gcode.Operation) -> None:
    """Take what an operation of a flat mill cuts off the height map."""
    cutter = Cutter(op.tool.diameter)
    for points in cuts(op, stock.res):
        surfacing.take_off(stock, points, cutter)


# ----------------------------------------------------------------------
# the check against the exact shape
# ----------------------------------------------------------------------

def verify(shape, segs: Sequence[gcode.Segment], origin: Sequence[float], air_cut: float, tools: Dict[int, Tuple],
           stopped: Callable[[], bool] = lambda: False) -> Dict[str, Any]:
    """How near the mill comes to the part in the 3D operations of a posted program: ``deepest_mm`` into its exact faces
    (negative: it stays clear by that much), and the same held against the mesh, for many more ``moves_positions``. The mill is taken as a rod thinner than it by its corner
    radius all round, which must stay that far from the part; for a flat mill the rod is the mill."""
    import FreeCAD  # type: ignore
    import Part  # type: ignore

    found: Dict[str, List[Tuple[float, float, float, int]]] = {ROUGHING: [], FINISHING: []}
    for s in segs:
        kind = next((k for k in found if s.op.upper().startswith(k.upper())), None)
        if kind is None or s.kind != "feed" or s.length <= 0:
            continue
        n = max(2, int(math.ceil(s.length / STEP)))
        for k in range(n):
            t = (k + 1) / float(n)
            found[kind].append(tuple(s.start[i] + t * (s.end[i] - s.start[i]) for i in range(3)) + (s.tool,))  # type: ignore
    mesh = mesh_of(shape)
    drops: Dict[int, DropCutter] = {}
    along: Dict[str, List[Tuple[float, Tuple[float, float, float, int]]]] = {}
    for kind, points in found.items():
        for n, p in enumerate(points):
            if n % 5000 == 0 and stopped():
                raise InterruptedError("stopped")
            number = p[3]
            if number not in drops:
                tool = tools[number]
                # a mill that is ALLOWED thinner on every side must not cut at all: against a wall, a cut a hair deep
                # would otherwise count with the wall's whole height
                corner = max(0.0, (tool[2] if len(tool) > 2 else 0.0) - ALLOWED)
                drops[number] = DropCutter(mesh, Cutter(tool[1] - 2 * ALLOWED, corner))
            into = drops[number].height(p[0] + origin[0], p[1] + origin[1])[0] - (p[2] + origin[2] - air_cut + ALLOWED)
            along.setdefault(kind, []).append((into, p))
    top = shape.BoundBox.ZMax + 1.0
    out: Dict[str, Any] = {"moves_positions": sum(len(v) for v in found.values()), "positions": 0}
    began = time.time()
    worst, worst_at, worst_op = -math.inf, None, ""
    cut_short = False
    for kind, held in along.items():  # a path that is wrong shows here, wherever it is
        into, p = max(held)
        if into > 1e-6 and into > worst:
            worst, worst_at, worst_op = into, p[:3], kind
    if worst_at is not None:
        return dict(out, deepest_mm=round(ALLOWED + worst, 4), at=[round(v, 2) for v in worst_at], operation=worst_op)
    for kind, share in ((FINISHING, 0.75), (ROUGHING, 0.25)):
        points = found[kind]
        if not points:
            continue
        most = int(CHECKS * share)
        every = max(1.0, len(points) / float(most))
        picked = [points[int(i * every)] for i in range(min(most, len(points)))]
        picked += [p for _, p in sorted(along[kind], reverse=True)[:most // 4]]
        for x, y, z, number in picked:
            if stopped():
                raise InterruptedError("stopped")
            if time.time() - began > CHECK_SECONDS:
                cut_short = True
                break
            tool = tools[number]
            radius = tool[1] / 2.0
            corner = tool[2] if len(tool) > 2 else 0.0
            at = FreeCAD.Vector(x + origin[0], y + origin[1], z + origin[2] - air_cut + corner)
            high = max(1.0, top - at.z)
            if radius - corner > 1e-6:
                rod = Part.makeCylinder(radius - corner, high, at)
            else:
                rod = Part.makeLine(at, at + FreeCAD.Vector(0, 0, high))
            into = corner - shape.distToShape(rod)[0]
            if corner <= 1e-6 or into > corner - 1e-6:  # the rod itself touches the part: by how much?
                into = max(into, 0.0)
                if radius - corner > 1e-6 and shape.common(rod).Volume > 1e-4:
                    into = corner + 0.1  # more than any allowance
            out["positions"] += 1
            if into > worst:
                worst, worst_at, worst_op = into, (x, y, z), kind
    if worst_at is not None:
        out["deepest_mm"] = round(worst, 4)
        out["at"] = [round(v, 2) for v in worst_at]
        out["operation"] = worst_op
    if cut_short:
        out["stopped_early"] = True
    return out
