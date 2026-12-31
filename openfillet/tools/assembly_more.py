"""More assembly tools: mass properties, editing and patterning parts, and holes that should line up.

* ``assembly_properties``: the assembly's mass, centre of gravity and inertia (about the centre of
  gravity, a point or an axis, with the principal moments), from each part's material, and each
  part's degrees of freedom: grounded, held by joints, or free to move.
* ``edit_part``: remove a part (with its joints), replace it with another source (its joints are kept
  where the new part has the same faces), ground or unground it, move it or rename it.
* ``pattern_part``: copies of a part in a row or around an axis, as links, each held to the original
  by a fixed joint so the pattern moves with it.
* ``check_interference`` with ``holes``: holes in parts that touch, which nearly line up but not
  quite (a bolt would not pass), or differ in size.

The geometry (combining inertias, eigenvalues, pattern placements, degrees of freedom, hole pairs) is
plain Python, so it is tested without FreeCAD.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .registry import ToolError

Vec = Tuple[float, float, float]
Mat = List[List[float]]


# ----------------------------------------------------------------------
# small vector helpers
# ----------------------------------------------------------------------

def _sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a: Sequence[float]) -> float:
    return math.sqrt(_dot(a, a))


def unit(a: Sequence[float], what: str = "direction") -> Vec:
    n = _norm(a)
    if n < 1e-12:
        raise ToolError("%s must not be [0, 0, 0]" % what)
    return (a[0] / n, a[1] / n, a[2] / n)


# ----------------------------------------------------------------------
# mass properties
# ----------------------------------------------------------------------

def shift_inertia(inertia: Mat, mass: float, d: Sequence[float]) -> Mat:
    """Parallel axis theorem: the inertia tensor about a point ``d`` away from the centre of mass, given
    the tensor about the centre of mass (I + m (|d|^2 E - d d^T))."""
    dd = _dot(d, d)
    return [[inertia[i][j] + mass * ((dd if i == j else 0.0) - d[i] * d[j]) for j in range(3)] for i in range(3)]


def combine(parts: Sequence[Tuple[float, Vec, Mat]]) -> Tuple[float, Vec, Mat]:
    """(mass, centre of mass, inertia about it) of bodies given as (mass, centre, inertia about own centre),
    all in the same axes."""
    total = sum(m for m, _c, _i in parts)
    if total <= 0:
        raise ToolError("the parts have no mass (no volume, or no density)")
    c = tuple(sum(m * cc[k] for m, cc, _i in parts) / total for k in range(3))
    out = [[0.0] * 3 for _ in range(3)]
    for m, cc, inertia in parts:
        moved = shift_inertia(inertia, m, _sub(cc, c))
        for i in range(3):
            for j in range(3):
                out[i][j] += moved[i][j]
    return total, c, out  # type: ignore[return-value]


def about_axis(inertia: Mat, mass: float, cog: Sequence[float], point: Sequence[float], direction: Sequence[float]) -> float:
    """Moment of inertia about the axis through ``point`` along ``direction``."""
    u = unit(direction, "axis")
    i_cg = sum(u[i] * inertia[i][j] * u[j] for i in range(3) for j in range(3))
    d = _sub(cog, point)
    perp2 = _dot(d, d) - _dot(d, u) ** 2
    return i_cg + mass * perp2


def eigen_symmetric(m: Mat, sweeps: int = 50) -> Tuple[List[float], List[Vec]]:
    """Eigenvalues (ascending) and unit eigenvectors of a symmetric 3 x 3 matrix (Jacobi rotations)."""
    a = [row[:] for row in m]
    v = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    scale = max(abs(a[i][j]) for i in range(3) for j in range(3)) or 1.0
    for _ in range(sweeps):
        off = sum(a[i][j] ** 2 for i in range(3) for j in range(3) if i != j)
        if off <= (1e-24 * scale) ** 2 or off == 0.0:
            break
        for p in range(3):
            for q in range(p + 1, 3):
                if abs(a[p][q]) <= 1e-300:
                    continue
                theta = (a[q][q] - a[p][p]) / (2.0 * a[p][q])
                t = (1.0 if theta >= 0 else -1.0) / (abs(theta) + math.sqrt(theta * theta + 1.0))
                c = 1.0 / math.sqrt(t * t + 1.0)
                s = t * c
                for k in range(3):
                    akp, akq = a[k][p], a[k][q]
                    a[k][p], a[k][q] = c * akp - s * akq, s * akp + c * akq
                for k in range(3):
                    apk, aqk = a[p][k], a[q][k]
                    a[p][k], a[q][k] = c * apk - s * aqk, s * apk + c * aqk
                for k in range(3):
                    vkp, vkq = v[k][p], v[k][q]
                    v[k][p], v[k][q] = c * vkp - s * vkq, s * vkp + c * vkq
    pairs = sorted(((a[i][i], (v[0][i], v[1][i], v[2][i])) for i in range(3)), key=lambda x: x[0])
    vecs = []
    for _val, vec in pairs:  # a stable sign: largest component positive
        k = max(range(3), key=lambda i: abs(vec[i]))
        vecs.append(tuple(-c for c in vec) if vec[k] < 0 else vec)
    return [p[0] for p in pairs], vecs  # type: ignore[return-value]


# ----------------------------------------------------------------------
# degrees of freedom per part
# ----------------------------------------------------------------------

def part_freedom(parts: Sequence[str], grounded: Sequence[str], joints: Sequence[Tuple[str, str, str, int]]) -> Dict[str, Dict[str, Any]]:
    """Per part: 'grounded', 'held' (connected to a grounded part through joints), 'floating' (joints, but
    none leading to ground) or 'free' (no joints); its joints; and an estimate of the motion left to it
    relative to what holds it (6 minus what its joints remove, at least 0). ``joints`` holds (name, part a,
    part b, degrees of freedom removed)."""
    ground = set(grounded)
    links: Dict[str, List[str]] = {p: [] for p in parts}
    removed: Dict[str, int] = {p: 0 for p in parts}
    named: Dict[str, List[str]] = {p: [] for p in parts}
    for name, a, b, dof in joints:
        for x, y in ((a, b), (b, a)):
            if x in links:
                if y:
                    links[x].append(y)
                named[x].append(name)
        # a joint's freedom belongs to the part further from ground; credit both ends, capped below
        for x in (a, b):
            if x in removed:
                removed[x] += dof
    reach = set(p for p in parts if p in ground)
    todo = list(reach)
    while todo:
        p = todo.pop()
        for q in links.get(p, []):
            if q not in reach and q in links:
                reach.add(q)
                todo.append(q)
    out: Dict[str, Dict[str, Any]] = {}
    for p in parts:
        if p in ground:
            state, left = "grounded", 0
        elif p in reach:
            state, left = "held", max(0, 6 - removed[p])
        elif named[p]:
            state, left = "floating", max(0, 6 - removed[p])
        else:
            state, left = "free", 6
        out[p] = {"state": state, "dof_estimate": left, "joints": named[p]}
    return out


# ----------------------------------------------------------------------
# patterns
# ----------------------------------------------------------------------

def linear_offsets(count: int, spacing: float, direction: Sequence[float], count2: int = 1, spacing2: float = 0.0,
                   direction2: Optional[Sequence[float]] = None) -> List[Vec]:
    """Offsets of the copies of a linear (or grid) pattern, the original's (0, 0, 0) left out."""
    if count < 1 or count2 < 1 or count * count2 < 2:
        raise ToolError("a pattern needs at least 2 instances (count, count2)")
    d1 = unit(direction)
    d2 = unit(direction2 or (0.0, 1.0, 0.0), "direction2") if count2 > 1 else (0.0, 0.0, 0.0)
    if count2 > 1 and abs(_dot(d1, d2)) > 1 - 1e-9:
        raise ToolError("direction2 must not be parallel to direction")
    out = []
    for j in range(count2):
        for i in range(count):
            if i == 0 and j == 0:
                continue
            out.append(tuple(d1[k] * spacing * i + d2[k] * spacing2 * j for k in range(3)))
    return out  # type: ignore[return-value]


def circular_angles(count: int, angle: float = 360.0) -> List[float]:
    """Angles (degrees) of the copies of a circular pattern: ``count`` instances over ``angle`` (a full
    turn spaces them evenly with none on top of the original), the original's 0 left out."""
    if count < 2:
        raise ToolError("a pattern needs at least 2 instances (count)")
    if not 0 < abs(angle) <= 360:
        raise ToolError("angle must be between 0 and 360 degrees")
    step = angle / count if abs(abs(angle) - 360.0) < 1e-9 else angle / (count - 1)
    return [step * i for i in range(1, count)]


def rotate_point(p: Sequence[float], center: Sequence[float], axis: Sequence[float], degrees: float) -> Vec:
    """``p`` turned about the axis through ``center`` (Rodrigues)."""
    u = unit(axis, "axis")
    t = math.radians(degrees)
    v = _sub(p, center)
    c, s = math.cos(t), math.sin(t)
    cr = _cross(u, v)
    d = _dot(u, v)
    return tuple(center[k] + v[k] * c + cr[k] * s + u[k] * d * (1 - c) for k in range(3))  # type: ignore


# ----------------------------------------------------------------------
# holes that should line up
# ----------------------------------------------------------------------

def hole_pairs(holes: Sequence[Dict[str, Any]], touching: Sequence[Tuple[str, str]], max_offset: float = 0.0,
               angle_tol: float = 1.0, axial_gap: float = 0.5, size_tol: float = 0.05) -> List[Dict[str, Any]]:
    """Holes in parts that touch that ought to line up: parallel axes within ``angle_tol`` degrees, ends
    within ``axial_gap`` mm of each other along the axis, and axes closer than the larger radius (or
    ``max_offset`` if given). Each pair found is 'aligned', 'offset' (axes apart by more than 0.01 mm:
    a bolt or pin would bind) or 'size' (aligned, diameters differ by more than ``size_tol`` mm, which
    may be intended: a clearance hole over a tapped one). ``holes`` hold part, label, point (on the
    axis), axis, radius, and start/end (the hole's extent along the axis from point)."""
    touch = {tuple(sorted(p)) for p in touching}
    out = []
    cos_tol = math.cos(math.radians(angle_tol))
    for i in range(len(holes)):
        for j in range(i + 1, len(holes)):
            h1, h2 = holes[i], holes[j]
            if h1["part"] == h2["part"] or tuple(sorted((h1["part"], h2["part"]))) not in touch:
                continue
            u1, u2 = unit(h1["axis"]), unit(h2["axis"])
            if abs(_dot(u1, u2)) < cos_tol:
                continue
            d = _sub(h2["point"], h1["point"])
            along = _dot(d, u1)
            offset = _norm(_sub(d, tuple(u1[k] * along for k in range(3))))
            limit = max_offset if max_offset > 0 else max(h1["radius"], h2["radius"])
            if offset > limit:
                continue
            # extent of hole 2 on hole 1's axis
            s = 1.0 if _dot(u1, u2) > 0 else -1.0
            a0, a1 = sorted((along + s * h2["start"], along + s * h2["end"]))
            b0, b1 = sorted((h1["start"], h1["end"]))
            gap = max(a0 - b1, b0 - a1)
            if gap > axial_gap:
                continue
            pair: Dict[str, Any] = {"parts": [h1["label"], h2["label"]], "diameters": [round(2 * h1["radius"], 3),
                                                                                       round(2 * h2["radius"], 3)],
                                    "axis_offset": round(offset, 4)}
            if offset > 0.01:
                pair["status"] = "offset"
                pair["passage"] = round(max(0.0, 2 * min(h1["radius"], h2["radius"]) - offset), 3)
            elif abs(h1["radius"] - h2["radius"]) * 2 > size_tol:
                pair["status"] = "size"
            else:
                pair["status"] = "aligned"
            pair["at"] = [round(c, 3) for c in h1["point"]]
            out.append(pair)
    order = {"offset": 0, "size": 1, "aligned": 2}
    out.sort(key=lambda p: (order[p["status"]], -p["axis_offset"]))
    return out


# ----------------------------------------------------------------------
# FreeCAD side
# ----------------------------------------------------------------------

def _matrix(m) -> Mat:
    return [[float(m.A[4 * i + j]) for j in range(3)] for i in range(3)]


def _vec(v) -> Vec:
    return (float(v.x), float(v.y), float(v.z))


def _rm(m: Mat, digits: int = 4) -> List[List[float]]:
    from .fc import r

    return [[r(x, digits) for x in row] for row in m]


def mass_properties(ctx, asm, density: Optional[float] = None, flatten: bool = True):
    """(rows per part, [(mass kg, cog, inertia kg*mm^2)] of the parts with a density, parts without one)."""
    from . import materials as mat
    from .assembly_tools import leaf_shape, target_of, walk

    rows, bodies, missing = [], [], []
    for obj, path, _qty in walk(asm, flatten):
        try:
            shape = leaf_shape(asm, path)
        except Exception:
            shape = None
        if shape is None or shape.isNull() or not shape.Solids:
            continue
        try:
            assigned = mat.object_material(obj)
        except Exception:
            assigned = None
        rho = assigned.density if assigned is not None and assigned.density else density
        label = obj.Label if obj.Label else target_of(obj).Label
        if not rho:
            missing.append(label)
            continue
        parts = []
        for s in shape.Solids:
            m = mat.mass_kg(s.Volume, rho)
            inertia = [[mat.inertia_kg_mm2(x, rho) for x in row] for row in _matrix(s.MatrixOfInertia)]
            parts.append((m, _vec(s.CenterOfMass), inertia))
        if not parts or sum(p[0] for p in parts) <= 0:
            continue
        m, c, inertia = combine(parts)
        bodies.append((m, c, inertia))
        rows.append({"part": path.rstrip("."), "label": label, "mass_kg": m, "center_of_gravity": c,
                     "material": assigned.name if assigned is not None and assigned.density else
                     "density %g kg/m^3 (given)" % density})
    return rows, bodies, missing


def register(reg) -> None:
    from . import assembly_api as api
    from .assembly_tools import (_check_element, _instance_label, _moved, _object_name, _source, _status,
                                 find_assembly, part_in, target_of)
    from .fc import FreeCADContext, geo_parent, is_link, r, rv
    from .registry import boolean, integer, num, string, vec3

    @reg.tool(
        "assembly_properties",
        """
        Mass, centre of gravity and inertia of an assembly from its parts' materials (set_material, or
        'density' for parts without one): the inertia tensor about the centre of gravity, the
        principal moments and axes, and optionally about a 'point' or an 'axis'. Also each part's
        state: grounded, held by joints (with the motion its joints leave), floating or free.
        """,
        {
            "assembly": string("Assembly name (default: the document's only assembly)."),
            "density": num("Density (kg/m^3) for parts without a material, e.g. 7850 for steel.", minimum=0),
            "point": vec3("Also give the inertia tensor about this point (mm, global)"),
            "axis": vec3("Also give the moment of inertia about this axis direction, through 'point' (default: "
                         "through the centre of gravity)"),
            "flatten": boolean("Look inside sub-assemblies (default true).", default=True),
        },
        category="assembly",
    )
    def assembly_properties(ctx: FreeCADContext, a: Dict[str, Any]):
        asm = find_assembly(ctx, a.get("assembly"))
        rows, bodies, missing = mass_properties(ctx, asm, a.get("density"), a["flatten"])
        if not bodies:
            raise ToolError("no part of %s has a density: assign materials with set_material, or pass density "
                            "(kg/m^3)%s" % (asm.Name, " (parts: %s)" % ", ".join(missing[:20]) if missing else ""))
        mass, cog, inertia = combine(bodies)
        values, axes = eigen_symmetric(inertia)
        out: Dict[str, Any] = {
            "assembly": asm.Name, "label": asm.Label, "mass_kg": r(mass, 6), "center_of_gravity": [r(c) for c in cog],
            "inertia_kg_mm2": {"about": "centre of gravity, global axes", "tensor": _rm(inertia),
                               "principal_moments": [r(v, 4) for v in values],
                               "principal_axes": [[r(c, 6) for c in ax] for ax in axes]},
            "parts": [dict(row, mass_kg=r(row["mass_kg"], 6), center_of_gravity=[r(c) for c in row["center_of_gravity"]])
                      for row in rows[:60]],
        }
        if len(rows) > 60:
            out["parts_truncated"] = "%d more parts not listed" % (len(rows) - 60)
        point = a.get("point")
        if point is not None:
            out["inertia_kg_mm2"]["about_point"] = {"point": list(point),
                                                    "tensor": _rm(shift_inertia(inertia, mass, _sub(point, cog)))}
        if a.get("axis") is not None:
            through = point if point is not None else cog
            out["inertia_kg_mm2"]["about_axis"] = {"axis": list(unit(a["axis"], "axis")),
                                                   "through": [r(c) for c in through],
                                                   "moment": r(about_axis(inertia, mass, cog, through, a["axis"]), 4)}
        if missing:
            out["not_included"] = missing[:30]
            out["note"] = ("%d part(s) have no material and are left out; assign materials or pass density"
                           % len(missing))
        if api.has_solver(asm):
            comps = api.components(asm)
            names = [p.Name for p in comps]
            joints = []
            for j in api.joints(asm):
                if not api.is_active(j):
                    continue
                pa, pb = api.joint_parts(asm, j)
                joints.append((j.Label, pa.Name if pa is not None else "", pb.Name if pb is not None else "",
                               api.CONSTRAINED_DOF.get(api.joint_type(j), 0)))
            free = part_freedom(names, [g.Name for g in api.grounded(asm)], joints)
            out["freedom"] = [dict({"part": p.Name, "label": p.Label}, **free[p.Name]) for p in comps]
            out.update(_status(asm))
        return out

    @reg.tool(
        "edit_part",
        """
        Change a part of an assembly: remove it (with its joints), replace it with another 'source'
        (an object or a file; its joints stay where the new part has the same faces, others are
        suppressed and listed), ground or unground it, move it (position / rotation, assembly
        coordinates; joints may pull it back) or rename it. Solves and returns what moved.
        """,
        {
            "part": string("The part (instance) name or label."),
            "assembly": string("Assembly name (default: the part's)."),
            "remove": boolean("Remove the part and its joints.", default=False),
            "source": string("Replace the part with this object or file (STEP, IGES, BREP, STL, FCStd)."),
            "grounded": boolean("Ground (true) or unground (false) the part."),
            "position": vec3("New position (mm, assembly coordinates)"),
            "rotation_axis": vec3("New rotation axis"),
            "rotation_angle": num("New rotation angle in degrees."),
            "label": string("New label."),
        },
        required=["part"],
        mutates=True,
        category="assembly",
    )
    def edit_part(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        obj = ctx.get(a["part"])
        asm = find_assembly(ctx, a.get("assembly"), hint=obj)
        source = None
        if a.get("source"):
            with ctx.link_creation_step(doc, "edit_part"):
                source, _imported = _source(ctx, a["source"])
        part = part_in(ctx, asm, a["part"])
        moves = a.get("position") is not None or a.get("rotation_angle") is not None
        if not (a["remove"] or source is not None or a.get("grounded") is not None or moves or a.get("label")):
            raise ToolError("nothing to change: pass remove, source, grounded, position / rotation or label")
        solver = api.has_solver(asm)
        mine = [j for j in api.joints(asm) if part in api.joint_parts(asm, j)] if solver else []
        grounds = [g for g in (api.joint_group(asm).Group if solver and api.joint_group(asm) is not None else [])
                   if api.is_ground(g) and g.ObjectToGround is part]
        if a["remove"]:
            if source is not None or moves or a.get("grounded") is not None or a.get("label"):
                raise ToolError("remove takes no other changes")
            removed = [j.Label for j in mine]
            ctx.link_removal_step(doc, "edit_part", mine + grounds + [part])
            for j in mine + grounds:
                doc.removeObject(j.Name)
            label, name = part.Label, part.Name
            doc.removeObject(name)
            doc.recompute()
            out: Dict[str, Any] = {"removed": name, "label": label, "joints_removed": removed}
            if solver:
                code = api.solve(asm)
                if code not in (0, -2):
                    out["solver"] = api.SOLVE_ERRORS.get(code, "code %d" % code)
                out.update(_status(asm))
            return out
        before = {p.Name: api.global_placement_of(asm, p) for p in api.components(asm)}
        changed: List[str] = []
        out = {"part": part.Name}
        if source is not None:
            if not is_link(part):
                raise ToolError("%s is not a link; only parts added with add_part can be replaced" % part.Name)
            target = target_of(source)
            body = ctx.body_of(target)
            if body is not None and body is not target:
                target = body
            if target is asm or target is target_of(part):
                raise ToolError("%s is already what %s shows" % (target.Name, part.Name))
            old = target_of(part)
            broken = []
            for j in mine:  # joints on faces the new part lacks: suppressed, held at its origin until re-picked
                side = api.side_of(asm, j, part)
                el = api.ref_element(getattr(j, "Reference%d" % side))
                try:
                    _check_element(target, el)
                except ToolError:
                    api.suppress(j, True)
                    broken.append((j, side))
            part.LinkedObject = target
            for j, side in broken:
                setattr(j, "Reference%d" % side, api.make_ref(asm, part, ""))
            broken = [j.Label for j, _side in broken]
            if geo_parent(target) is not asm:
                target.Visibility = False
            doc.recompute()
            out["replaced"] = {"was": old.Name, "now": target.Name}
            if broken:
                out["joints_suppressed"] = broken
                out["note"] = ("the new part lacks the faces these joints used: they are suppressed and point at "
                               "its origin; re-pick them with edit_joint (a, b) and suppressed=false")
            changed.append("source")
        if a.get("label"):
            part.Label = a["label"]
            changed.append("label")
        if moves:
            part.Placement = ctx.placement(a.get("position"), a.get("rotation_axis"), a.get("rotation_angle"),
                                           base=part.Placement)
            for g in grounds:  # FreeCAD 1.0 keeps a grounded part's placement on its grounded joint
                if hasattr(g, "Placement"):
                    g.Placement = part.Placement
            changed.append("placement")
        if a.get("grounded") is not None:
            if not solver:
                raise ToolError("%s has no solver, so nothing is grounded in it" % asm.Name)
            if a["grounded"] and not grounds:
                api.ground(asm, part, ctx.gui_available)
                changed.append("grounded")
            elif not a["grounded"] and grounds:
                for g in grounds:
                    doc.removeObject(g.Name)
                changed.append("ungrounded")
        doc.recompute()
        if solver:
            code = api.solve(asm)
            if code not in (0, -2):
                out["solver"] = api.SOLVE_ERRORS.get(code, "code %d" % code)
            if moves and not grounds and [j for j in mine if api.is_active(j)]:
                pl = api.global_placement_of(asm, part)
                out["note_joints"] = "its joints solved it to %s" % ctx.describe_placement(pl)["position"]
            out.update(_status(asm))
        out["changed"] = changed
        out["moved"] = _moved(ctx, asm, before)
        return out

    @reg.tool(
        "pattern_part",
        """
        Copies of an assembly part in a row or grid ('count', 'spacing', 'direction', optional count2 /
        spacing2 / direction2) or around an axis ('axis', 'center', 'count', 'angle'), as links to the
        same part (counted in the bill of materials). Each copy is held to the original by a fixed joint,
        so the pattern moves with it (attach=false leaves them free).
        """,
        {
            "part": string("The part to copy (instance name or label)."),
            "assembly": string("Assembly name (default: the part's)."),
            "count": integer("Instances in the (first) direction or around the axis, the original included.",
                             minimum=2),
            "spacing": num("Linear: distance between instances (mm)."),
            "direction": vec3("Linear: direction, assembly coordinates (default [1, 0, 0])"),
            "count2": integer("Grid: instances in the second direction (default 1).", minimum=1),
            "spacing2": num("Grid: distance in the second direction (mm)."),
            "direction2": vec3("Grid: second direction (default [0, 1, 0])"),
            "axis": vec3("Circular: the axis direction; makes the pattern circular"),
            "center": vec3("Circular: a point on the axis (mm, default [0, 0, 0])"),
            "angle": num("Circular: total angle (degrees, default 360: evenly spaced all round).", default=360.0),
            "attach": boolean("Hold each copy to the original with a fixed joint (default true).", default=True),
        },
        required=["part", "count"],
        mutates=True,
        category="assembly",
    )
    def pattern_part(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        doc = ctx.active_doc()
        obj = ctx.get(a["part"])
        asm = find_assembly(ctx, a.get("assembly"), hint=obj)
        part = part_in(ctx, asm, a["part"])
        count = int(a["count"])
        if a.get("axis") is not None:
            angles = circular_angles(count, float(a["angle"]))
            center = a.get("center") or [0.0, 0.0, 0.0]
            axis = unit(a["axis"], "axis")
            moves = [App.Placement(App.Vector(0, 0, 0), App.Rotation(App.Vector(*axis), ang), App.Vector(*center))
                     for ang in angles]
            kind = {"kind": "circular", "axis": list(axis), "center": list(center), "angles": [r(x) for x in angles]}
        else:
            if a.get("spacing") is None:
                raise ToolError("give spacing (linear pattern) or axis (circular pattern)")
            offsets = linear_offsets(count, float(a["spacing"]), a.get("direction") or (1.0, 0.0, 0.0),
                                     int(a.get("count2") or 1), float(a.get("spacing2") or 0.0), a.get("direction2"))
            moves = [App.Placement(App.Vector(*o), App.Rotation()) for o in offsets]
            kind = {"kind": "linear", "offsets": [[r(c) for c in o] for o in offsets[:50]]}
        if len(moves) > 200:
            raise ToolError("that would make %d copies; at most 200" % len(moves))
        attach = a["attach"] and api.has_solver(asm)
        target = target_of(part)
        links, joints = [], []
        with ctx.link_creation_step(doc, "pattern_part"):
            for _ in moves:
                label = _instance_label(doc, target.Label)
                link = asm.newObject("App::Link", _object_name(label))
                link.Label = label
                links.append(link)
                if attach:
                    joints.append(api.new_joint(asm, "Fixed", "Pattern_%s" % label, ctx.gui_available))
        for i, (link, move) in enumerate(zip(links, moves)):
            link.LinkedObject = target
            link.Placement = move.multiply(part.Placement)
            if attach:
                api.fix_in_place(asm, part, link, joint=joints[i])
        doc.recompute()
        out: Dict[str, Any] = {"part": part.Name, "assembly": asm.Name, "copies": [ln.Name for ln in links[:50]],
                               "instances": len(links) + 1}
        out.update(kind)
        if attach:
            code = api.solve(asm)
            if code not in (0, -2):
                out["solver"] = api.SOLVE_ERRORS.get(code, "code %d" % code)
            out["attached_to"] = part.Name
            out.update(_status(asm))
        elif a["attach"]:
            out["note"] = "%s has no solver: the copies are placed but not attached" % asm.Name
        out["positions"] = [rv(api.global_placement_of(asm, ln).Base) for ln in links[:50]]
        return out


def holes_of(shape, part: str, label: str) -> List[Dict[str, Any]]:
    """The cylindrical holes (inner faces at least half round) of a global shape, coaxial faces merged."""
    found: List[Dict[str, Any]] = []
    for face in shape.Faces:
        surf = face.Surface
        if type(surf).__name__ != "Cylinder":
            continue
        u0, u1, v0, v1 = face.ParameterRange
        if u1 - u0 < math.pi * 0.99:
            continue
        um, vm = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
        p = face.valueAt(um, vm)
        n = face.normalAt(um, vm)
        c, ax = _vec(surf.Center), unit(_vec(surf.Axis))
        rel = _sub(_vec(p), c)
        radial = _sub(rel, tuple(ax[k] * _dot(rel, ax) for k in range(3)))
        if _dot(_vec(n), radial) >= 0:  # the normal points away from the axis: a boss, not a hole
            continue
        h = {"part": part, "label": label, "point": c, "axis": ax, "radius": float(surf.Radius),
             "start": float(v0), "end": float(v1)}
        for g in found:
            if abs(g["radius"] - h["radius"]) < 1e-6 and abs(abs(_dot(g["axis"], ax)) - 1) < 1e-9:
                d = _sub(c, g["point"])
                along = _dot(d, g["axis"])
                if _norm(_sub(d, tuple(g["axis"][k] * along for k in range(3)))) < 1e-6:
                    s = 1.0 if _dot(g["axis"], ax) > 0 else -1.0
                    lo = min(g["start"], g["end"], along + s * h["start"], along + s * h["end"])
                    hi = max(g["start"], g["end"], along + s * h["start"], along + s * h["end"])
                    g["start"], g["end"] = lo, hi
                    break
        else:
            found.append(h)
    return found


def hole_report(items, pairs, max_offset: float = 0.0) -> Dict[str, Any]:
    """check_interference's holes report from its items and the pairs found."""
    touching = [(p["a"], p["b"]) for p in pairs if p["status"] in ("contact", "interference", "clearance")]
    holes: List[Dict[str, Any]] = []
    for ident, label, shape in items:
        try:
            holes += holes_of(shape, ident, label)
        except Exception:
            continue
    found = hole_pairs(holes, touching, max_offset)
    return {"holes_found": len(holes), "hole_pairs": found[:50],
            "misaligned": sum(1 for p in found if p["status"] == "offset"),
            "size_mismatch": sum(1 for p in found if p["status"] == "size")}
