"""Assembly motion and exploded views.

``motion_study`` drives one revolute, slider or cylindrical joint through a range of angles or lengths,
solves the assembly at each step (so parts joined to the moving one follow), and checks the moving
parts for collisions and clearance with the interference logic of ``check_interference``. The
assembly is put back exactly as it was afterwards. FreeCAD 1.1's Simulation (Assembly_CreateSimulation)
needs its GUI task panel and is not in FreeCAD 1.0, so the study solves step by step instead; see
``assembly_api.JointDriver`` for how a joint is held at each value.

``explode_assembly`` makes an exploded copy of an assembly: an ``App::Part`` of links to the same
parts, each moved along its joint axis (or a direction you choose). The assembly and its joints are
not touched; the copy is shown instead of it until ``collapse``. Drawings (``create_drawing``) and
screenshots of the copy show the exploded view, and its parts list is the assembly's.

With ``layout="board"`` the copy shows the parts separated on a board instead: every part (those of
sub-assemblies too) lies flat, next to the others in rows, on a thin plate. ``board_plan`` and
``flat_turn`` decide the arrangement without FreeCAD; ``make_board`` turns it into links.
"""

from __future__ import annotations

import json
import math
import os
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import assembly_api as api
from .assembly_tools import (
    _bbox_gap,
    find_assembly,
    find_interferences,
    find_joint,
    leaf_shape,
    part_in,
    target_of,
    walk,
)
from .fc import FreeCADContext, global_placement, is_link, r, rv
from .io_tools import resolve_path
from .registry import ToolError, ToolOutput, ToolRegistry, array, boolean, enum, integer, num, object_schema, string, vec3

MAX_STEPS = 200
MAX_FRAMES = 24
ANGLE_INCREMENT = 15.0  # degrees: larger motions are solved in smaller increments, so the solver follows
REACH_TOL_ANGLE = 0.05  # degrees
REACH_TOL_LENGTH = 1e-3  # mm
EXPLODED_PROP = "ExplodedFrom"  # on the exploded copy: Name of the assembly it shows
STEPS_PROP = "ExplodeSteps"  # on the exploded copy: JSON of the moves
PART_PROP = "ExplodedPart"  # on each link of the copy: Name of the assembly part it stands for
LAYOUT_PROP = "ExplodedLayout"  # on a copy that is not an exploded view: its layout ("board")
BOARD_PROP = "BoardFor"  # on the plate under a board layout: Name of the copy lying on it
LAYOUTS = ("exploded", "board")
MAX_CHECKED_PARTS = 120  # exploded views: check for remaining overlaps only up to this many parts
MAX_BOARD_PARTS = 2000  # board layouts: more parts than this are refused
LISTED_BOARD_PARTS = 40  # board layouts: parts whose places the result lists
BOARD_ASPECT = 1.6  # board layouts: about this much wider than deep
BOARD_GAP = 0.2  # board layouts: the gap between parts, as a share of a typical part's footprint side
BOARD_COLOR = (0.86, 0.82, 0.74)  # light plywood: the parts' own colours stand out on it


# ----------------------------------------------------------------------
# motion study
# ----------------------------------------------------------------------

def study_values(start: float, end: float, steps: int) -> List[float]:
    """``steps`` + 1 evenly spaced values from ``start`` to ``end``."""
    return [start + (end - start) * i / float(steps) for i in range(steps + 1)]


def increments(frm: float, to: float, largest: float) -> List[float]:
    """Intermediate values from ``frm`` (excluded) to ``to`` (included), at most ``largest`` apart."""
    n = max(1, int(math.ceil(abs(to - frm) / largest - 1e-9))) if largest > 0 else 1
    return [frm + (to - frm) * i / float(n) for i in range(1, n + 1)]


def angle_diff(a: float, b: float) -> float:
    """a - b in degrees, wrapped to -180..180."""
    d = (a - b) % 360.0
    return d - 360.0 if d > 180.0 else d


def frame_steps(n_steps: int, frames: int, extra: Sequence[int] = ()) -> List[int]:
    """Which of the steps 0..n_steps to render: ``frames`` evenly spaced ones, the first and the last
    included, plus the ``extra`` ones (e.g. the first collision) in place of the nearest."""
    if frames <= 0:
        return []
    frames = min(frames, n_steps + 1)
    if frames == 1:
        picked = [n_steps]
    else:
        picked = sorted({int(round(i * n_steps / float(frames - 1))) for i in range(frames)})
    for e in extra:
        if e in picked or not 0 <= e <= n_steps:
            continue
        inner = [p for p in picked if p not in (0, n_steps)] or picked
        nearest = min(inner, key=lambda p: abs(p - e))
        picked[picked.index(nearest)] = e
        picked = sorted(set(picked))
    return picked


def min_clearance(moving: List[Tuple[str, str, Any]], others: List[Tuple[str, str, Any]], tol: float = 1e-6
                  ) -> Optional[Dict[str, Any]]:
    """The closest pair of a moving part and a part that stays put that do not touch: {"value", "between"}.
    Moving parts are not measured against each other (most move together)."""
    best: Optional[Dict[str, Any]] = None
    seen: Set[Tuple[str, str]] = set()
    pairs = []
    for m in moving:
        for o in others:
            if o[0] == m[0] or (o[0], m[0]) in seen:
                continue
            seen.add((m[0], o[0]))
            pairs.append((max(0.0, _bbox_gap(m[2].BoundBox, o[2].BoundBox)), m, o))
    pairs.sort(key=lambda p: p[0])
    for gap, m, o in pairs:
        if best is not None and gap >= best["value"]:
            break
        try:
            d = m[2].distToShape(o[2])[0]
        except Exception:
            continue
        if d > tol and (best is None or d < best["value"]):
            best = {"value": d, "between": [m[1], o[1]]}
    return best


def _leaf_items(asm, names: Optional[Set[str]] = None) -> List[Tuple[str, str, Any, str]]:
    """(id, label, global shape, top-level part name) for every solid leaf of ``asm`` (or of its parts
    named in ``names``)."""
    out = []
    for obj, path, _ in walk(asm):
        top = path.split(".", 1)[0]
        if names is not None and top not in names:
            continue
        try:
            shape = leaf_shape(asm, path)
        except Exception:
            continue
        if shape is None or shape.isNull() or not shape.Solids:
            continue
        out.append((path.rstrip("."), obj.Label, shape, top))
    return out


def _place(parts: Dict[str, Any], placements: Dict[str, Any]) -> None:
    """Put the parts where a step recorded them (without solving)."""
    for name, pl in placements.items():
        part = parts.get(name)
        if part is not None and not part.Placement.isSame(pl, 0.0):
            part.Placement = pl


def _describe(ctx: FreeCADContext, part, pl) -> Dict[str, Any]:
    item: Dict[str, Any] = {"part": part.Name}
    item.update(ctx.describe_placement(pl))
    return item


def _render_frames(ctx: FreeCADContext, asm, recorded: List[Dict[str, Any]], steps: List[int], view: str,
                   size: Tuple[int, int]) -> List[bytes]:
    """RGB frames of the given steps: each step's recorded part placements set (without solving), the
    model rendered with one camera that fits every frame."""
    parts = {p.Name: p for p in api.components(asm)}
    shown = [(o, o.Visibility) for o in [asm] + exploded_copies(asm.Document, asm)]
    try:
        asm.Visibility = True  # an exploded view would hide the motion
        for o, _ in shown[1:]:
            o.Visibility = False
        return _render(ctx, parts, recorded, steps, view, size)
    finally:
        for o, visible in shown:
            if o.Visibility != visible:
                o.Visibility = visible


def _render(ctx: FreeCADContext, parts: Dict[str, Any], recorded: List[Dict[str, Any]], steps: List[int], view: str,
            size: Tuple[int, int]) -> List[bytes]:
    from ..scene.raster import Camera, _dot, render
    from ..scene.tessellate import require_scene

    cam = Camera.standard(view)
    rgt, up, _ = cam.basis()
    xs: List[float] = []
    ys: List[float] = []
    for s in steps:
        _place(parts, recorded[s])
        scene = require_scene(ctx)
        for obj in scene.objects:
            pts = obj.positions
            for i in range(0, len(pts), 3):
                p = (pts[i], pts[i + 1], pts[i + 2])
                xs.append(_dot(p, rgt))
                ys.append(_dot(p, up))
    if not xs:
        raise ToolError("nothing to render")
    W, H = size
    cx, cy = (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0
    cam.height = max(max(ys) - min(ys), (max(xs) - min(xs)) * H / float(W), 1e-6) * 1.08
    cam.center = tuple(cx * rgt[k] + cy * up[k] for k in range(3))  # type: ignore[assignment]
    out = []
    for s in steps:
        _place(parts, recorded[s])
        out.append(render(require_scene(ctx), cam, W, H, "white", time_limit=120.0))
    return out


# ----------------------------------------------------------------------
# exploded views
# ----------------------------------------------------------------------

def _unit(v):
    n = v.Length
    if n < 1e-12:
        return None
    return v * (1.0 / n)


def _interval(bb, d) -> Tuple[float, float]:
    """The extent of a bounding box along the unit vector ``d`` (from its eight corners)."""
    vals = []
    for x in (bb.XMin, bb.XMax):
        for y in (bb.YMin, bb.YMax):
            for z in (bb.ZMin, bb.ZMax):
                vals.append(x * d.x + y * d.y + z * d.z)
    return min(vals), max(vals)


def _moved_box(bb, v):
    import FreeCAD  # type: ignore

    return FreeCAD.BoundBox(bb.XMin + v.x, bb.YMin + v.y, bb.ZMin + v.z, bb.XMax + v.x, bb.YMax + v.y, bb.ZMax + v.z)


def auto_explode(asm, shapes: Dict[str, Any], spacing: float = 1.0) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Displacements (global vectors) of the assembly's direct parts for an automatic exploded view, and
    how each was chosen ("joint <name>", "radial").

    Starting from the grounded parts (else the biggest part), each part joined to an already placed part
    moves along that joint's axis, away from it, far enough to clear it plus a gap, and with it whatever
    the placed part moved. Parts moving off the same part in the same direction are stacked so they do
    not end up inside each other. Parts no joint reaches move outwards from the assembly's centre.
    """
    import FreeCAD  # type: ignore

    parts = [p for p in api.components(asm) if p.Name in shapes]
    if not parts:
        return {}, {}
    total = None
    for p in parts:
        bb = shapes[p.Name].BoundBox
        total = bb if total is None else total.united(bb)
    center, size = total.Center, max(total.DiagonalLength, 1e-6)
    by_name = {p.Name: p for p in parts}

    edges: Dict[str, List[Tuple[str, Any]]] = {}
    for j in api.joints(asm):
        if not api.is_active(j) or api.joint_type(j) in ("RackPinion", "Screw", "Gears", "Belt"):
            continue
        pa, pb = api.joint_parts(asm, j)
        if pa is None or pb is None or pa.Name not in by_name or pb.Name not in by_name or pa is pb:
            continue
        edges.setdefault(pa.Name, []).append((pb.Name, j))
        edges.setdefault(pb.Name, []).append((pa.Name, j))

    roots = [p.Name for p in api.grounded(asm) if p.Name in by_name]
    if not roots:
        roots = [max(parts, key=lambda p: _box_volume(shapes[p.Name].BoundBox)).Name]
    disp: Dict[str, Any] = {n: FreeCAD.Vector() for n in roots}
    how: Dict[str, str] = {n: "stays (grounded)" if api.grounded(asm) else "stays (largest part)" for n in roots}
    queue = list(roots)
    while queue:
        q = queue.pop(0)
        qbox = shapes[q].BoundBox
        children = []
        for p, j in edges.get(q, []):
            if p in disp or any(p == c[0] for c in children):
                continue
            axis = _unit(api.jcs_global(asm, j, 1).Rotation.multVec(FreeCAD.Vector(0, 0, 1)))
            if axis is None:
                continue
            pc = shapes[p].BoundBox.Center
            s = pc.sub(qbox.Center).dot(axis)
            if abs(s) < 1e-6 * size:
                s = pc.sub(center).dot(axis)
            d = axis if s >= -1e-6 * size else axis * -1.0
            children.append((p, j, d, pc.dot(d)))
        children.sort(key=lambda c: c[3])
        placed: List[Tuple[Any, Any]] = []  # (direction, moved box) of this part's children
        for p, j, d, _ in children:
            pbox = shapes[p].BoundBox
            p_lo, p_hi = _interval(pbox, d)
            q_lo, q_hi = _interval(qbox, d)
            gap = spacing * max(0.25 * (p_hi - p_lo), 0.05 * size)
            dist = max(0.0, q_hi - p_lo) + gap
            for sd, sbox in placed:  # stack on siblings going the same way
                if sd.dot(d) < 0.999:
                    continue
                if _bbox_gap(_moved_box(pbox, d * dist), sbox) < 0:
                    s_lo, s_hi = _interval(sbox, d)
                    dist += max(0.0, s_hi - (p_lo + dist)) + gap
            placed.append((d, _moved_box(pbox, d * dist)))
            disp[p] = disp[q] + d * dist
            how[p] = "joint %s" % j.Name
            queue.append(p)
    for p in parts:
        if p.Name in disp:
            continue
        d = _unit(shapes[p.Name].BoundBox.Center.sub(center)) or FreeCAD.Vector(0, 0, 1)
        disp[p.Name] = d * (spacing * 0.5 * size)
        how[p.Name] = "radial"
    return disp, how


def _box_volume(bb) -> float:
    return bb.XLength * bb.YLength * bb.ZLength


def exploded_copies(doc, asm, layout: Optional[str] = None) -> List[Any]:
    """The copies that show ``asm`` another way; with ``layout`` ("exploded" or "board") only those."""
    return [o for o in doc.Objects if getattr(o, EXPLODED_PROP, None) == asm.Name
            and (layout is None or copy_layout(o) == layout)]


def is_exploded_copy(obj) -> bool:
    """True for a copy made by explode_assembly: an exploded view or a board layout."""
    return bool(getattr(obj, EXPLODED_PROP, ""))


def copy_layout(obj) -> str:
    """What a copy made by explode_assembly shows: "exploded" or "board"."""
    return getattr(obj, LAYOUT_PROP, "") or "exploded"


def board_plates(doc, copy=None) -> List[Any]:
    """The plates under board layouts (under ``copy`` only, when given)."""
    return [o for o in doc.Objects if getattr(o, BOARD_PROP, "")
            and (copy is None or getattr(o, BOARD_PROP) == copy.Name)]


def shown_layout(doc, asm) -> str:
    """How the assembly is shown now: "exploded", "board" or "assembled"."""
    for copy in exploded_copies(doc, asm):
        if getattr(copy, "Visibility", True):
            return copy_layout(copy)
    return "assembled"


# ----------------------------------------------------------------------
# parts on a board
# ----------------------------------------------------------------------

def flat_turn(dx: float, dy: float, dz: float) -> Tuple[str, bool]:
    """How a part lies flat on a board, from the size of its bounding box in its own coordinates:
    (which of its axes points up, whether it is then turned a quarter turn about the vertical).

    Its smallest size becomes its height, so a plate lies on its face and a shaft on its side; a part
    whose Z size is (nearly) the smallest stays as it was modelled. The quarter turn puts the longer
    side of its footprint along the board's X.
    """
    low = min(dx, dy, dz)
    near = low * 1.05 + 1e-9
    if dz <= near:
        up, along, across = "z", dx, dy
    elif dy <= near:
        up, along, across = "y", dx, dz  # turned about X: its Z runs along the board's -Y
    else:
        up, along, across = "x", dz, dy  # turned about Y: its Z runs along the board's -X
    return up, across > along * (1 + 1e-9)


def board_gap(sizes: Sequence[Tuple[float, float]], spacing: float = 1.0) -> float:
    """The gap between parts on a board: a share of the side of a typical footprint."""
    if not sizes:
        return 0.0
    typical = sum(math.sqrt(max(w, 0.0) * max(d, 0.0)) for w, d in sizes) / len(sizes)
    return spacing * BOARD_GAP * typical


def board_plan(sizes: Sequence[Tuple[float, float]], gap: float, aspect: float = BOARD_ASPECT
               ) -> Tuple[List[Tuple[float, float]], float, float]:
    """Where footprints of these (width, depth) go on a board: the lower-left corner of each, in the
    order given, and the board's width and depth. The board's corner is (0, 0).

    The footprints fill rows from the left, in the order given (sorted by depth, the rows come out
    tidy), with ``gap`` between them and around them. The first row is the one at the back (the
    largest Y); each row is centred on the board and each footprint in the depth of its row. The rows
    are as long as makes the board about ``aspect`` times wider than deep.
    """
    if not sizes:
        return [], 0.0, 0.0
    gap = max(0.0, gap)
    area = sum((w + gap) * (d + gap) for w, d in sizes)
    limit = max(max(w for w, _ in sizes), math.sqrt(area * aspect) - gap)
    rows: List[List[int]] = [[]]
    used = 0.0
    for i, (w, _) in enumerate(sizes):
        if rows[-1] and used + gap + w > limit * (1 + 1e-9):
            rows.append([])
            used = 0.0
        used += (gap if rows[-1] else 0.0) + w
        rows[-1].append(i)
    widths = [sum(sizes[i][0] for i in row) + gap * (len(row) - 1) for row in rows]
    depths = [max(sizes[i][1] for i in row) for row in rows]
    width = max(widths) + 2 * gap
    depth = sum(depths) + gap * (len(rows) + 1)
    places: List[Tuple[float, float]] = [(0.0, 0.0)] * len(sizes)
    top = depth - gap
    for row, row_width, row_depth in zip(rows, widths, depths):
        x = (width - row_width) / 2.0
        for i in row:
            w, d = sizes[i]
            places[i] = (x, top - row_depth + (row_depth - d) / 2.0)
            x += w + gap
        top -= row_depth + gap
    return places, width, depth


def _add_prop(obj, kind: str, name: str, doc: str) -> None:
    if not hasattr(obj, name):
        obj.addProperty(kind, name, "Copilot", doc)


# ----------------------------------------------------------------------
# tools
# ----------------------------------------------------------------------

def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "motion_study",
        """
        Drive a revolute, slider or cylindrical joint through a range in steps, solving at each step, and
        check the moving parts for collisions and clearance ("does the lid open to 110 degrees without
        hitting the hinge?"). Values are the joint's 'position' (degrees or mm) as add_joint reports it,
        or offsets from the current position with relative=true; the default range is the joint's
        limits. Returns each step's value, collisions, clearance and placements, and the first colliding
        step; the assembly is left as it was. frames renders steps as one image; path writes a GIF.
        """,
        {
            "joint": string("The joint (name or label)."),
            "assembly": string("Assembly name (default: the joint's)."),
            "start": num("First value. Default: the lower limit, else the current position."),
            "end": num("Last value. Default: the upper limit."),
            "relative": boolean("start and end are offsets from the current position.", default=False),
            "steps": integer("Number of steps (default 12).", default=12, minimum=1, maximum=MAX_STEPS),
            "motion": enum("Cylindrical joints: turn or slide.", ["turn", "slide"], default="turn"),
            "clearance": num("Also report pairs closer than this (mm).", default=0.0, minimum=0),
            "objects": array({"type": "string"}, "Check the moving parts only against these parts."),
            "frames": integer("Steps to render as images (0-%d)." % MAX_FRAMES, default=0, minimum=0,
                              maximum=MAX_FRAMES),
            "view": enum("Camera for the frames.", ["iso", "front", "back", "top", "bottom", "left", "right"],
                         default="iso"),
            "path": string("Write an animated .gif here (12 frames unless 'frames' is set)."),
            "overwrite": boolean("Replace an existing file.", default=False),
            "also": array(object_schema({"joint": string("Another joint of the assembly."),
                                         "start": num("Its first value (default: its lower limit, else its current value)."),
                                         "end": num("Its last value."),
                                         "relative": boolean("Values are offsets from its current position.")},
                                        required=["joint", "end"]),
                          "More joints driven together with 'joint' over the same steps, each from its start to "
                          "its end (an XY stage, a two-joint arm)."),
        },
        required=["joint"],
        category="assembly",
    )
    def motion_study(ctx: FreeCADContext, a: Dict[str, Any]):
        started = time.time()
        joint, asm = find_joint(ctx, a["joint"], a.get("assembly"))
        main = _joint_range(asm, joint, a.get("start"), a.get("end"), bool(a["relative"]), a["motion"])
        ftype, quantity, unit, current = main["type"], main["quantity"], main["unit"], main["current"]
        limits, lo, hi, start, end = main["limits"], main["lo"], main["hi"], main["start"], main["end"]
        extra = []
        for k, item in enumerate(a.get("also") or []):
            j2, asm2 = find_joint(ctx, item["joint"], asm.Name)
            if asm2 is not asm:
                raise ToolError("also[%d]: %s is not in %s" % (k, j2.Name, asm.Name))
            if j2 is joint or any(e["joint"] is j2 for e in extra):
                raise ToolError("also[%d]: %s is driven twice" % (k, j2.Name))
            e = _joint_range(asm, j2, item.get("start"), item["end"], bool(item.get("relative")), a["motion"])
            e["joint"] = j2
            extra.append(e)
        n = int(a["steps"])
        values = study_values(start, end, n)
        for e in extra:
            e["values"] = study_values(e["start"], e["end"], n)
        path = None
        if a.get("path"):
            path = resolve_path(ctx, a["path"])
            if os.path.splitext(path)[1].lower() != ".gif":
                raise ToolError("the animation is written as a .gif file")
            if os.path.exists(path) and not a["overwrite"]:
                raise ToolError("%s already exists; set overwrite=true to replace it" % path)
        frames = int(a["frames"]) or (12 if path else 0)

        static_names = None
        if a.get("objects"):
            static_names = {part_in(ctx, asm, name).Name for name in a["objects"]}
        all_parts = {p.Name: p for p in api.components(asm)}
        items_all = _leaf_items(asm)
        driver = api.JointDriver(asm, joint, quantity)
        drivers = [(driver, values, quantity)] + [(api.JointDriver(asm, e["joint"], e["quantity"]), e["values"],
                                                   e["quantity"]) for e in extra]
        turned = [(d.joint, vals, d.start) for d, vals, q in drivers
                  if q == "angle" or api.joint_type(d.joint) == "Slider"]
        coupled, coupling_info, unfollowed = follow_couplings(asm, turned)
        for j, vals, _cur in coupled:
            q = "length" if api.joint_type(j) == "Slider" else "angle"
            drivers.append((api.JointDriver(asm, j, q), vals, q))
        suppressed = _gear_couplings(asm, None)
        out_steps: List[Dict[str, Any]] = []
        recorded: List[Dict[str, Any]] = []
        first_hit: Optional[Dict[str, Any]] = None
        closest: Optional[Dict[str, Any]] = None
        blocked = None
        prev = [d.start for d, _v, _q in drivers]
        try:
            for c in suppressed:  # followed by hand (see follow_couplings): the solver fails with them
                api.suppress(c, True)
            # 1. solve every step, recording where the parts are; every driven joint moves at once, in
            # increments small enough for the solver to follow (15 degrees)
            for i in range(len(values)):
                targets = [vals[i] for _d, vals, _q in drivers]
                parts_n = max(len(increments(p, t, ANGLE_INCREMENT if q == "angle" else abs(t - p) or 1))
                              for p, t, (_d, _v, q) in zip(prev, targets, drivers))
                code = 0
                for j in range(1, parts_n + 1):
                    for p, t, (d, _v, _q) in zip(prev, targets, drivers):
                        d.hold(p + (t - p) * j / float(parts_n))
                    code = api.solve(asm)
                    if code not in (0, -2):
                        break
                prev = targets
                for d, vals, q in drivers:
                    reached = d.measure()
                    miss = abs(angle_diff(reached, vals[i])) if q == "angle" else abs(reached - vals[i])
                    if code in (0, -2) and miss <= (REACH_TOL_ANGLE if q == "angle" else REACH_TOL_LENGTH):
                        continue
                    blocked = {"step": i, q: r(vals[i], 3), "reason":
                               "the solver failed (%s)" % api.SOLVE_ERRORS.get(code, "code %d" % code)
                               if code not in (0, -2) else
                               "the other joints hold the parts (%s reached %.4g %s)"
                               % (d.joint.Label, reached, "deg" if q == "angle" else "mm")}
                    if d is not driver:
                        blocked["joint"] = d.joint.Name
                    break
                if blocked:
                    break
                recorded.append({name: p.Placement for name, p in all_parts.items()})
            moving = {name for name in all_parts
                      if any(not rec[name].isSame(recorded[0][name], 1e-7) for rec in recorded[1:])} if recorded else set()
            others = [it[:3] for it in items_all if it[3] not in moving
                      and (static_names is None or it[3] in static_names)]
            # 2. check each step with the parts placed as solved
            for i, rec in enumerate(recorded):
                _place(all_parts, rec)
                step: Dict[str, Any] = {"step": i, quantity: r(values[i], 3)}
                if extra:
                    step["also"] = [r(e["values"][i], 3) for e in extra]
                if moving:
                    moved_items = [it[:3] for it in _leaf_items(asm, moving)]
                    pairs, _ = find_interferences(moved_items + others, float(a["clearance"]),
                                                  only={it[0] for it in moved_items})
                    hits = [p for p in pairs if p["status"] in ("interference", "clearance", "unknown")]
                    if hits:
                        step["collisions"] = [_pair_text(p) for p in hits[:4]]
                        if len(hits) > 4:
                            step["more_collisions"] = len(hits) - 4
                        if first_hit is None:
                            first_hit = {"step": i, quantity: r(values[i], 3), "pairs": step["collisions"]}
                    near = min_clearance(moved_items, others)
                    if near is not None:
                        step["min_clearance"] = r(near["value"], 3)
                        step["closest"] = near["between"]
                        if closest is None or near["value"] < closest["value"]:
                            closest = {"value": r(near["value"], 3), "step": i, "between": near["between"]}
                    if n <= 40 or i in (0, len(recorded) - 1) or "collisions" in step:
                        step["placements"] = [_describe(ctx, all_parts[name],
                                                        api.global_placement_of(asm, all_parts[name]))
                                              for name in sorted(moving)[:PLACED_PARTS]]
                out_steps.append(step)
            images: List[Any] = []
            gif_info = None
            if frames and recorded:
                picked = frame_steps(len(recorded) - 1, frames, [first_hit["step"]] if first_hit else [])
                size = (480, 360) if len(picked) <= 4 else (320, 240)
                rgb = _render_frames(ctx, asm, recorded, picked, a["view"], size)
                images = [_sheet_image(rgb, size)]
                if path:
                    from ..scene.gif import encode_gif

                    folder = os.path.dirname(path)
                    if folder and not os.path.isdir(folder):
                        os.makedirs(folder, exist_ok=True)
                    with open(path, "wb") as fh:
                        fh.write(encode_gif(rgb, size[0], size[1], delay_ms=250))
                    gif_info = path
        finally:
            for d, _v, _q in reversed(drivers):
                d.restore()
            for c in suppressed:
                api.suppress(c, False)
        restored = all(p.Placement.isSame(driver.parts[name], 1e-9) for name, p in all_parts.items())

        out: Dict[str, Any] = {"joint": joint.Name, "label": joint.Label, "type": ftype.lower(), "moves": quantity,
                               "unit": unit, "current": r(current, 3), "range": [r(start, 3), r(end, 3)]}
        if limits:
            out["limits"] = {k: r(v, 3) for k, v in limits.items()}
            outside = [s["step"] for s in out_steps if (lo is not None and s[quantity] < lo - 1e-6)
                       or (hi is not None and s[quantity] > hi + 1e-6)]
            if outside:
                out["beyond_limits"] = "steps %s are outside the joint's limits" % _ranges(outside)
        if extra:
            out["also"] = []
            for e in extra:
                item = {"joint": e["joint"].Name, "label": e["joint"].Label, "type": e["type"].lower(),
                        "moves": e["quantity"], "unit": e["unit"], "current": r(e["current"], 3),
                        "range": [r(e["start"], 3), r(e["end"], 3)]}
                outside = [k for k, v in enumerate(e["values"]) if k < len(out_steps) and (
                    (e["lo"] is not None and v < e["lo"] - 1e-6) or (e["hi"] is not None and v > e["hi"] + 1e-6))]
                if outside:
                    item["beyond_limits"] = "steps %s are outside its limits" % _ranges(outside)
                out["also"].append(item)
        if coupling_info:
            out["couplings"] = coupling_info
        if unfollowed:
            out["couplings_not_followed"] = ["%s (suppressed during the study: no driven joint turns either of its "
                                             "parts)" % c.Label for c in unfollowed]
        out["moving_parts"] = [{"part": name, "label": all_parts[name].Label} for name in sorted(moving)]
        if not moving:
            out["note"] = "no part moved: check that the joint connects a free part"
        out["first_collision"] = first_hit
        if first_hit is not None and first_hit["step"] == 0:
            out["note"] = "the parts already collide at the first step; collisions there may be modelled fits"
        out["collision_free"] = first_hit is None and blocked is None
        if closest is not None:
            out["min_clearance"] = closest
        if blocked is not None:
            out["blocked"] = blocked
        out["steps"] = out_steps
        out["restored"] = restored
        if frames and recorded:
            out["frames"] = {"count": len(picked), "steps": picked}
            if gif_info:
                out["frames"]["gif"] = gif_info
        out["seconds"] = round(time.time() - started, 2)
        if images:
            return ToolOutput(out, images)
        return out

    step_schema = object_schema({
        "parts": array({"type": "string"}, "Parts to move."),
        "direction": vec3("Direction (document coordinates)"),
        "distance": num("mm."),
    }, required=["parts", "direction", "distance"])

    @reg.tool(
        "explode_assembly",
        """
        Show an assembly another way, for screenshots and drawings, without changing it or its joints: a
        copy (links to the same parts) is shown instead of it. layout="exploded": each part moves along
        the axis of the joint that holds it, far enough to clear its neighbour; or give explicit steps.
        layout="board": every part separated, lying flat in rows on a board (a parts overview).
        capture_view shows it; create_drawing draws it with a parts list and balloons. collapse=true
        removes the copies and shows the assembly again. Running it again redoes the layout from the
        assembly as it is now, with the spacing it had; an exploded view keeps its moves unless steps
        or auto are given.
        """,
        {
            "assembly": string("Assembly name (default: the document's only one)."),
            "layout": enum("exploded (default), or board: the parts laid out on a board.", list(LAYOUTS),
                           default="exploded"),
            "steps": array(step_schema, "Exploded: explicit moves, applied in order (they add up)."),
            "auto": boolean("Exploded: move along the joint axes (default: true without steps; with steps, "
                            "both)."),
            "spacing": num("Scale of the gaps between the parts (default: 1, or what the view has).", minimum=0),
            "board": boolean("Board: a thin plate under the parts, which is not exported (default: true, or "
                             "as the board is)."),
            "collapse": boolean("Remove the exploded view and the board, and show the assembly again.",
                                default=False),
        },
        mutates=True,
        category="assembly",
    )
    def explode_assembly(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        asm = _explode_target(ctx, a.get("assembly"))
        if a["collapse"]:
            return _collapse(ctx, asm, exploded_copies(doc, asm))
        if a["layout"] == "board":
            if a.get("steps"):
                raise ToolError("steps move the parts of an exploded view; a board layout arranges them itself "
                                "(use layout='exploded' for steps)")
            copies = exploded_copies(doc, asm, "board")
            plate = a.get("board")
            if plate is None:  # shown again: with or without its plate, as it is
                plate = not copies or bool(board_plates(doc, copies[0]))
            return make_board(ctx, asm, copies, _spacing(a, copies), plate)
        copies = exploded_copies(doc, asm, "exploded")
        steps, auto = a.get("steps") or [], a.get("auto")
        if copies and not steps and auto is None:  # shown again: with the moves it has
            steps, auto = _stored_moves(ctx, asm, copies[0])
        return make_exploded(ctx, asm, copies, steps, auto, _spacing(a, copies))


def _spacing(a: Dict[str, Any], copies: List[Any]) -> float:
    """The spacing asked for, else the one the view was made with, else 1."""
    if a.get("spacing") is not None:
        return float(a["spacing"])
    try:
        kept = float(json.loads(getattr(copies[0], STEPS_PROP, "") or "{}")["spacing"])
    except (IndexError, ValueError, TypeError, KeyError):
        return 1.0
    return kept if 0 <= kept < float("inf") else 1.0


def make_exploded(ctx: FreeCADContext, asm, copies: List[Any], steps: List[Dict[str, Any]], auto: Optional[bool],
                  spacing: float, show: bool = True, tool: str = "explode_assembly") -> Dict[str, Any]:
    """Make (or redo) the exploded copy of ``asm``: explode_assembly's work. ``copies`` are its existing
    exploded copies (the first is reused). With ``show`` the copy is shown instead of the assembly.

    ``tool`` is the tool that is running. Another tool than explode_assembly gives its own name and
    calls this before it changes anything (see FreeCADContext.link_creation_step)."""
    doc = asm.Document
    parts = api.components(asm)
    if not parts:
        raise ToolError("%s has no parts to explode" % asm.Name)
    shapes: Dict[str, Any] = {}
    for p in parts:
        try:
            s = leaf_shape(asm, p.Name + ".")
        except Exception:
            s = None
        if s is not None and not s.isNull():
            shapes[p.Name] = s
    App = ctx.App
    disp: Dict[str, Any] = {p.Name: App.Vector() for p in parts}
    how: Dict[str, str] = {}
    use_auto = auto
    if use_auto is None:
        use_auto = not steps
    if use_auto:
        auto, how = auto_explode(asm, shapes, spacing)
        for name, v in auto.items():
            disp[name] = v
    for k, step in enumerate(steps):
        d = _unit(App.Vector(*step["direction"]))
        if d is None:
            raise ToolError("steps[%d].direction is a zero vector" % k)
        if not step["parts"]:
            raise ToolError("steps[%d] names no parts" % k)
        for name in step["parts"]:
            p = part_in(ctx, asm, name)
            disp[p.Name] = disp[p.Name] + d * float(step["distance"])
            how[p.Name] = "steps" if how.get(p.Name, "").startswith("stays") or not how.get(p.Name) else (
                how[p.Name] + " + steps")

    asm_pl = global_placement(asm)
    inv_rot = asm_pl.Rotation.inverted()
    copy = copies[0] if copies else None
    existing = {getattr(o, PART_PROP, ""): o for o in (copy.Group if copy is not None else [])}
    new_parts = [p for p in parts if p.Name not in existing]
    stale = [link for name, link in existing.items() if name not in {p.Name for p in parts}]
    with ctx.link_creation_step(doc, tool):
        ctx.unlink(stale)  # the links of parts that left the assembly, removed below
        if copy is None:
            copy = doc.addObject("App::Part", "Exploded")
            _add_prop(copy, "App::PropertyString", EXPLODED_PROP, "The assembly this exploded view shows")
            _add_prop(copy, "App::PropertyString", STEPS_PROP, "The moves of the exploded view (JSON)")
            setattr(copy, EXPLODED_PROP, asm.Name)
        made = {}
        for p in new_parts:
            link = copy.newObject("App::Link", "Exploded_" + p.Name)
            _add_prop(link, "App::PropertyString", PART_PROP, "The assembly part this link shows")
            setattr(link, PART_PROP, p.Name)
            made[p.Name] = link
    for link in stale:
        copy.removeObject(link)
        doc.removeObject(link.Name)
    existing.update(made)
    copy.Label = "%s (exploded)" % asm.Label
    copy.Placement = asm_pl
    moves = []
    for p in parts:
        link = existing[p.Name]
        src = target_of(p) if is_link(p) and not getattr(p, "ElementCount", 0) else p
        if link.LinkedObject is not src:
            link.LinkedObject = src
        local = inv_rot.multVec(disp[p.Name])  # the move in the assembly's coordinates
        pl = ctx.App.Placement(p.Placement)
        pl.Base = pl.Base + local
        link.Placement = pl
        link.Label = "%s (exploded)" % p.Label
        link.Visibility = True
        dist = disp[p.Name].Length
        item: Dict[str, Any] = {"part": p.Name, "label": p.Label, "distance": r(dist, 3)}
        if dist > 1e-9:
            item["direction"] = rv(disp[p.Name] * (1.0 / dist), 3)
        if how.get(p.Name):
            item["by"] = how[p.Name]
        moves.append(item)
    setattr(copy, STEPS_PROP, json.dumps({"auto": bool(use_auto), "spacing": spacing,
                                          "steps": steps}))
    _show_copy(doc, asm, copy, show)
    doc.recompute()

    out: Dict[str, Any] = {"exploded": copy.Name, "label": copy.Label, "assembly": asm.Name, "moves": moves}
    leaves = _leaf_items(copy)
    if 1 < len(leaves) <= MAX_CHECKED_PARTS:
        pairs, _ = find_interferences([it[:3] for it in leaves])
        hits = [p for p in pairs if p["status"] == "interference"]
        if hits:
            out["still_overlapping"] = [_pair_text(p) for p in hits[:10]]
            out["hint"] = "increase spacing, or move these parts with explicit steps"
    bb = None
    for it in leaves:
        bb = it[2].BoundBox if bb is None else bb.united(it[2].BoundBox)
    if bb is not None:
        out["size"] = [r(bb.XLength, 3), r(bb.YLength, 3), r(bb.ZLength, 3)]
    if show:
        out["shown"] = "%s is shown and %s is hidden" % (copy.Name, asm.Name)
    out["next"] = ("capture_view to look at it; create_drawing (objects=['%s'], views=['iso']) for an exploded "
                   "drawing with a parts list and balloons; explode_assembly collapse=true to go back"
                   % copy.Name)
    return out


def _stored_moves(ctx: FreeCADContext, asm, copy) -> Tuple[List[Dict[str, Any]], Optional[bool]]:
    """The explicit steps and the ``auto`` setting an exploded view was made with ([] and None, the
    automatic view, when it has none or its steps name parts that are gone)."""
    try:
        data = json.loads(getattr(copy, STEPS_PROP, "") or "{}")
        steps = [dict(s) for s in data.get("steps") or []]
        for s in steps:
            for name in s["parts"]:
                part_in(ctx, asm, name)
            direction = [float(x) for x in s["direction"]]
            if len(direction) != 3 or not any(direction):
                return [], None
            float(s["distance"])
    except (ValueError, TypeError, KeyError, AttributeError, ToolError):
        return [], None
    return (steps, bool(data.get("auto"))) if steps else ([], None)


def _show_copy(doc, asm, copy, show: bool) -> None:
    """Show ``copy`` instead of the assembly and of its other copies (or, without ``show``, hide it and
    leave the rest as it is). A board's plate follows its layout."""
    if show:
        asm.Visibility = False
        for other in exploded_copies(doc, asm):
            if other is not copy:
                other.Visibility = False
                for plate in board_plates(doc, other):
                    plate.Visibility = False
    copy.Visibility = show
    for plate in board_plates(doc, copy):
        plate.Visibility = show


def board_items(asm) -> List[Dict[str, Any]]:
    """The assembly's parts as a board layout places them, one per instance (sub-assemblies opened
    up): {key, label, source, shape}. ``source`` is the object a link shows the part through, and
    ``shape`` its shape in its own coordinates."""
    import Part  # type: ignore

    out: List[Dict[str, Any]] = []
    for obj, path, _ in walk(asm, True):
        src = target_of(obj) if is_link(obj) and not getattr(obj, "ElementCount", 0) else obj
        try:
            shape = Part.getShape(src, "", transform=False)
        except Exception:
            shape = None
        if shape is None or shape.isNull():
            continue
        bb = shape.BoundBox
        if not bb.isValid() or bb.DiagonalLength < 1e-9:
            continue
        out.append({"key": path.rstrip("."), "label": obj.Label, "source": src, "shape": shape})
    return out


def _flat_rotation(App, up: str, turn: bool):
    """The rotation that lays a part flat as flat_turn says."""
    rot = App.Rotation()
    if up == "y":
        rot = App.Rotation(App.Vector(1, 0, 0), 90)
    elif up == "x":
        rot = App.Rotation(App.Vector(0, 1, 0), -90)
    if turn:
        rot = App.Rotation(App.Vector(0, 0, 1), 90).multiply(rot)
    return rot


def make_board(ctx: FreeCADContext, asm, copies: List[Any], spacing: float, plate: bool = True,
               show: bool = True) -> Dict[str, Any]:
    """Make (or redo) the copy of ``asm`` that shows its parts separated on a board: explode_assembly
    with layout="board". ``copies`` are its existing board layouts (the first is reused).

    The board lies in the document's XY plane, centred under the assembly, with its top where the
    assembly's lowest point is; the parts lie on it in rows, the deepest at the back."""
    import Part  # type: ignore

    App = ctx.App
    doc = asm.Document
    items = board_items(asm)
    if not items:
        raise ToolError("%s has no parts to lay out" % asm.Name)
    if len(items) > MAX_BOARD_PARTS:
        raise ToolError("%s has %d parts: too many to lay out on a board (the limit is %d)"
                        % (asm.Name, len(items), MAX_BOARD_PARTS))
    for it in items:
        bb = it["shape"].BoundBox
        up, turn = flat_turn(bb.XLength, bb.YLength, bb.ZLength)
        rot = _flat_rotation(App, up, turn)
        lying = it["shape"].copy()
        lying.Placement = App.Placement(App.Vector(), rot)
        it.update(rotation=rot, box=lying.BoundBox, lies="as modelled" if up == "z" else "on its side")
    # rows of similar depth, the deepest first; instances of the same part next to each other
    items.sort(key=lambda it: (-round(it["box"].YLength, 6), -round(it["box"].XLength, 6), it["source"].Name,
                               it["key"]))
    sizes = [(it["box"].XLength, it["box"].YLength) for it in items]
    gap = board_gap(sizes, spacing)
    places, width, depth = board_plan(sizes, gap)

    try:
        total = leaf_shape(asm, "").BoundBox
    except Exception:
        total = None
    if total is None or not total.isValid():
        cx = cy = z0 = 0.0
    else:
        cx, cy, z0 = total.Center.x, total.Center.y, total.ZMin
    x0, y0 = cx - width / 2.0, cy - depth / 2.0

    copy = copies[0] if copies else None
    existing = {getattr(o, PART_PROP, ""): o for o in (copy.Group if copy is not None else [])}
    made: Dict[str, Any] = {}
    keys = {it["key"] for it in items}
    stale = {key: link for key, link in existing.items() if key not in keys}
    with ctx.link_creation_step(doc, "explode_assembly"):
        ctx.unlink(stale.values())  # the links of parts that left the assembly, removed below
        if copy is None:
            copy = doc.addObject("App::Part", "Board")
            _add_prop(copy, "App::PropertyString", EXPLODED_PROP, "The assembly whose parts this board shows")
            _add_prop(copy, "App::PropertyString", LAYOUT_PROP, "How the copy shows the assembly")
            setattr(copy, EXPLODED_PROP, asm.Name)
            setattr(copy, LAYOUT_PROP, "board")
        for it in items:
            if it["key"] not in existing:
                link = copy.newObject("App::Link", "Board_" + it["key"].replace(".", "_"))
                _add_prop(link, "App::PropertyString", PART_PROP, "The assembly part this link shows")
                setattr(link, PART_PROP, it["key"])
                made[it["key"]] = link
    for key, link in stale.items():
        copy.removeObject(link)
        doc.removeObject(link.Name)
        del existing[key]
    existing.update(made)
    copy.Label = "%s (on a board)" % asm.Label
    copy.Placement = App.Placement()
    height = 0.0
    listed = []
    for it, (px, py) in zip(items, places):
        link, box = existing[it["key"]], it["box"]
        if link.LinkedObject is not it["source"]:
            link.LinkedObject = it["source"]
        base = App.Vector(x0 + px - box.XMin, y0 + py - box.YMin, z0 - box.ZMin)
        link.Placement = App.Placement(base, it["rotation"])
        link.Label = "%s (on the board)" % it["label"]
        link.Visibility = True
        height = max(height, box.ZLength)
        listed.append({"part": it["label"], "link": link.Name,
                       "at": [r(x0 + px + box.XLength / 2.0, 3), r(y0 + py + box.YLength / 2.0, 3)],
                       "size": [r(box.XLength, 3), r(box.YLength, 3), r(box.ZLength, 3)], "lies": it["lies"]})

    thickness = max(0.5, round(0.015 * max(width, depth), 1))
    plates = board_plates(doc, copy)
    if plate:
        board = plates[0] if plates else doc.addObject("Part::Feature", "BoardPlate")
        _add_prop(board, "App::PropertyString", BOARD_PROP, "The parts layout that lies on this board")
        setattr(board, BOARD_PROP, copy.Name)
        board.Shape = Part.makeBox(width, depth, thickness, App.Vector(x0, y0, z0 - thickness))
        board.Label = "Board"
        _paint(board, BOARD_COLOR)
        plates = plates[1:]
    for old in plates:
        doc.removeObject(old.Name)
    _add_prop(copy, "App::PropertyString", STEPS_PROP, "The layout's settings (JSON)")
    setattr(copy, STEPS_PROP, json.dumps({"spacing": spacing}))
    _show_copy(doc, asm, copy, show)
    doc.recompute()

    out: Dict[str, Any] = {"board": copy.Name, "label": copy.Label, "assembly": asm.Name, "layout": "board",
                           "count": len(items), "parts": listed[:LISTED_BOARD_PARTS]}
    if len(listed) > LISTED_BOARD_PARTS:
        out["more_parts"] = len(listed) - LISTED_BOARD_PARTS
    out["size"] = [r(width, 3), r(depth, 3), r(height, 3)]
    out["rows"] = _rows(places, sizes)
    out["gap"] = r(gap, 3)
    if plate:
        out["plate"] = {"name": board.Name, "thickness": thickness,
                        "note": "under the parts; left out of exports, parts lists and prints"}
    if show:
        out["shown"] = "%s is shown and %s is hidden" % (copy.Name, asm.Name)
    out["next"] = ("capture_view (view='top' or 'iso') to look at it; create_drawing (objects=['%s'], "
                   "views=['top']) for a parts overview with a parts list and balloons; explode_assembly "
                   "collapse=true to go back" % copy.Name)
    return out


def _rows(places: Sequence[Tuple[float, float]], sizes: Sequence[Tuple[float, float]]) -> int:
    """How many rows a board plan has (the footprints of a row share the middle of its depth)."""
    return len({round(p[1] + s[1] / 2.0, 6) for p, s in zip(places, sizes)})


def _paint(obj, color: Tuple[float, float, float]) -> None:
    """Give an object a colour: kept on it for the web viewer, and shown in FreeCAD's 3D view."""
    from ..scene.appearance import store_appearance

    store_appearance(obj, color)
    vo = getattr(obj, "ViewObject", None)
    try:
        if vo is not None and hasattr(vo, "ShapeColor"):
            vo.ShapeColor = tuple(color)
    except Exception:
        pass


def _joint_range(asm, joint, start: Optional[float], end: Optional[float], relative: bool,
                 motion: str) -> Dict[str, Any]:
    """What motion_study drives for one joint: its type, quantity (angle or length), unit, current value,
    limits, and the range from start to end (defaults: the limits, else the current value)."""
    ftype = api.joint_type(joint)
    if ftype not in ("Revolute", "Slider", "Cylindrical"):
        raise ToolError("motion_study drives revolute, slider and cylindrical joints; %s is a %s joint"
                        % (joint.Name, ftype))
    if not api.is_active(joint):
        raise ToolError("%s is suppressed; make it active first (edit_joint suppressed=false)" % joint.Name)
    quantity = "angle" if ftype == "Revolute" or (ftype == "Cylindrical" and motion == "turn") else "length"
    unit = "deg" if quantity == "angle" else "mm"
    current = api.joint_angle(asm, joint) if quantity == "angle" else api.joint_length(asm, joint)
    limits = api.get_limits(joint)
    lo, hi = limits.get("min_" + quantity), limits.get("max_" + quantity)
    base = current if relative else 0.0
    first = base + float(start) if start is not None else (lo if lo is not None and not relative else current)
    if end is not None:
        last = base + float(end)
    elif hi is not None and not relative:
        last = hi
    else:
        raise ToolError("pass 'end' for %s (the joint has no upper limit). Its %s is now %.4g %s; with "
                        "relative=true, 'end' is measured from there." % (joint.Label, quantity, current, unit))
    if quantity == "angle" and not relative:
        # the path from the current position to 'start' and on to 'end' goes the short way round
        shifted = current + angle_diff(first, current)
        first, last = shifted, last + (shifted - first)
    return {"type": ftype, "quantity": quantity, "unit": unit, "current": current, "limits": limits, "lo": lo,
            "hi": hi, "start": first, "end": last}


def _explode_target(ctx: FreeCADContext, ref: Optional[str]):
    """The assembly to explode (an exploded copy, a board layout or its plate named in ``ref`` stands
    for its assembly)."""
    if ref:
        obj = ctx.get(ref)
        if getattr(obj, BOARD_PROP, ""):
            obj = ctx.active_doc().getObject(getattr(obj, BOARD_PROP)) or obj
        if is_exploded_copy(obj):
            asm = ctx.active_doc().getObject(getattr(obj, EXPLODED_PROP))
            if asm is not None:
                return asm
    return find_assembly(ctx, ref)


PLACED_PARTS = 6  # moving parts whose placements each step lists (a gear train moves several)
COUPLED_TYPES = ("Gears", "Belt", "RackPinion")
CARRIER_TYPES = ("Revolute", "Cylindrical")
_EPS = 1e-9


def _z_axis(asm, joint, side: int):
    import FreeCAD

    return api.jcs_global(asm, joint, side).Rotation.multVec(FreeCAD.Vector(0, 0, 1))


def _parallel(a, b) -> bool:
    return abs(abs(a.dot(b)) - 1.0) < 1e-6


def follow_couplings(asm, driven: List[Tuple[Any, List[float], float]]
                     ) -> Tuple[List[Tuple[Any, List[float], float]], List[Dict[str, Any]], List[Any]]:
    """Gears and belt joints, followed by hand: FreeCAD's solver fails when a joint coupled by one is
    held, so the study suppresses the couplings and turns each coupled part on its own revolute joint
    instead.

    ``driven`` is (joint, values, current value) of every revolute or cylindrical joint the study turns.
    Returns (joint, values, current) of the other joints to turn as well, a description of each coupling
    followed, and the couplings that are not (nothing the study drives turns their parts).

    Every coupling gives one equation between the turns of its parts about their common axis (Willis):
    a gear pair turns opposite ways and a belt's pulleys the same way, by the ratio of the pitch radii,
    relative to the part that holds their axes. That part is the frame for a fixed axis (gear trains)
    and the carrier (arm) for a planet gear, so planetary trains are followed too: with the sun driven
    and the ring held, the carrier and planets turn; with the carrier driven, the sun turns; and so on.
    Bevel gears (axes that meet) turn by the same ratio about their axes pointing away from where the
    axes meet, so right-angle drives and bevel differentials are followed as well. Gears whose axes
    cross without meeting (crossed helical gears, worm drives) turn by the ratio of the radii, which way
    the hand of their teeth says; hypoid gears (marked as such) turn like bevel gears. Helical gears on
    parallel axes turn like spur gears.
    A rack-and-pinion joint moves the rack along its slider by the pinion's pitch radius times its turn,
    or carries the pinion's carriage along a fixed rack. Each driven joint (revolute, cylindrical or
    slider) gives one more equation; the system is solved for every step.
    """
    couplings = [c for c in api.joints(asm) if api.is_active(c) and api.joint_type(c) in COUPLED_TYPES]
    if not couplings:
        return [], [], []
    return _follow(asm, couplings, driven)


def _bodies(asm, driven: Sequence[str]) -> Tuple[Dict[str, str], set]:
    """Parts held together by Fixed joints move as one body (a stepped planet made of two gears, a
    carrier with the next stage's sun fixed to it). Returns part name -> the name standing for its
    body, and the bodies that don't move: grounded, or fixed to a grounded part (a ring gear fixed to
    the frame, say)."""
    up: Dict[str, str] = {}

    def root(n):
        up.setdefault(n, n)
        while up[n] != n:
            up[n] = up[up[n]]
            n = up[n]
        return n

    for j in api.joints(asm):
        if j.Name in driven or not api.is_active(j) or api.joint_type(j) != "Fixed":
            continue
        a, b = api.joint_parts(asm, j)
        if a is not None and b is not None:
            ra, rb = root(a.Name), root(b.Name)
            if ra != rb:
                up[max(ra, rb)] = min(ra, rb)
    body = {n: root(n) for n in list(up)}
    held = {body.get(p.Name, p.Name) for p in api.grounded(asm)}
    return body, held


def _coaxial(asm, j1, j2, u0) -> bool:
    """Whether the axes of joints ``j1`` and ``j2`` (both parallel to ``u0``) are one line."""
    d = api.jcs_global(asm, j2, 1).Base.sub(api.jcs_global(asm, j1, 1).Base)
    along = d.dot(u0)
    return d.dot(d) - along * along < 1e-6


def _closest(p1, d1, p2, d2):
    """Where two lines (point, direction) come closest: the point on each, and the gap between them."""
    w = p1.sub(p2)
    a, b, c, d, e = d1.dot(d1), d1.dot(d2), d2.dot(d2), d1.dot(w), d2.dot(w)
    den = a * c - b * b
    t, s = (b * e - c * d) / den, (a * e - b * d) / den
    q1, q2 = p1 + d1 * t, p2 + d2 * s
    gap = q1.sub(q2)
    return q1, q2, gap.dot(gap) ** 0.5


def _cross(u, v):
    return type(u)(u.y * v.z - u.z * v.y, u.z * v.x - u.x * v.z, u.x * v.y - u.y * v.x)


def _crossed(c, za, zb, qa, qb, ta, tb, da, db, gap) -> Tuple[float, List[float]]:
    """A gears joint whose axes cross without meeting: crossed helical gears, or a worm drive (the
    worm a helical gear with a few long teeth), meshing where the axes come closest. The radii are in
    the ratio of the teeth (starts : teeth for a worm), so B turns da/db of A's turn. Which way follows
    from the hand of the teeth and the side each gear is on: turning a right-hand gear about its axis
    moves its teeth back along the axis where they mesh, like a screw, which pushes the other gear
    round. The two gears of a crossed helical pair usually share a hand; if not, the hand that counts
    is the one of the gear with the larger helix angle (the worm). Returns B's turn per A's (about each
    one's coupling axis) and the equation's coefficients."""
    hand = 1.0 if api.worm_hand(c) == "right" else -1.0
    n = qa.sub(qb) * (1.0 / gap)  # from B's axis toward A's
    s = za.dot(_cross(zb, n))  # the same from either side: a.(b x n) = b.(a x -n)
    f = -hand * abs(da / db) * (1.0 if s > 0 else -1.0)  # B's turn about zb per A's about za
    return f, [y - f * x for x, y in zip(ta, tb)]


def _rack(asm, c, rack, pinion, frame, mounting, parts, axis, rel, shift):
    """A rack-and-pinion joint (the rack on its first side): the rack slides past the pinion by the
    pinion's pitch radius times its turn (in radians), both relative to the body holding the pinion's
    axis. Returns the equation's coefficients, the rack's move (mm) per degree the pinion turns, and that
    body (None: the ground)."""
    radius = abs(api._number(c.Distance))
    if radius < _EPS:
        raise ToolError("%s has no pitch radius; set radius with edit_joint" % c.Label)
    hold = frame.get(pinion) if pinion is not None else None
    if rack is not None and rack not in mounting:
        raise ToolError("%s moves %s, but %s has no slider joint to slide on; add one (for example to the frame) "
                        "and study again" % (c.Label, parts[rack].Label, parts[rack].Label))
    # which way the rack runs: its slider, or the slider of what carries the pinion past a fixed rack
    runner = rack if rack is not None else hold
    if runner is None or runner not in mounting or api.joint_type(mounting[runner]) != "Slider":
        raise ToolError("%s: neither the rack nor the part holding the pinion slides on a slider joint, so the "
                        "study can't tell which way the rack runs" % c.Label)
    d = axis[runner]
    a = _z_axis(asm, c, 2)  # the pinion's axis
    if abs(a.dot(d)) > 0.1:
        raise ToolError("%s's rack runs along the pinion's axis, not across it; check the slider joint" % c.Label)
    v = api.jcs_global(asm, c, 1).Base.sub(api.jcs_global(asm, c, 2).Base)  # pinion's axis to the rack
    n = v.sub(a * v.dot(a)).sub(d * v.dot(d))
    if n.dot(n) < 1e-12:
        raise ToolError("%s's rack reference sits level with the pinion's axis, so the study can't tell which "
                        "side of the pinion the rack is on; reference a face of the rack (edit_joint)" % c.Label)
    k = _cross(a, n).dot(d) / n.dot(n) ** 0.5  # +1 or -1: the way the pinion's teeth there move along d
    per_degree = k * radius * math.pi / 180.0
    moved, turned = shift(rack, hold, d, c.Label), rel(pinion, hold, a, c.Label)
    return [m - per_degree * t for m, t in zip(moved, turned)], per_degree, hold


def coupling_equations(asm) -> List[Dict[str, Any]]:
    """Each active gears, belt and rack-and-pinion joint as its equation between joint positions, for
    simulate_dynamics, which holds the equations over time itself. Per coupling: ``terms``, a list of
    (joint name, coefficient, "angle" or "slide", name of the part that turns or slides on that joint)
    whose coefficients times the joints' moves (degrees and mm, on each joint's own scale) add up to
    zero; ``ratio`` (the second part's turn per the first's, or the rack's mm per degree of the pinion);
    ``relative_to`` (the label of the carrier, if the gears turn on one); and ``problem``, the reason
    when the coupling cannot be followed (then there are no terms)."""
    members = _gear_couplings(asm, None)
    found: List[Dict[str, Any]] = []
    if members:
        _follow(asm, members, [], found)
    return found


def _follow(asm, members: List[Any], driven: List[Tuple[Any, List[float], float]],
            equations: Optional[List[Dict[str, Any]]] = None):
    """follow_couplings for the active couplings ``members``.

    Each body that turns has one unknown: its turn about its own joint's axis relative to the body
    holding it (its frame). Each driven joint and each coupling gives one linear equation in those.
    With ``equations`` (a list to fill, see coupling_equations) nothing is solved."""
    all_driven = {j.Name for j, _v, _c in driven}
    bodies, fixed = _bodies(asm, all_driven)

    def B(p) -> Optional[str]:  # the body a part belongs to
        return None if p is None else bodies.get(p.Name, p.Name)

    drv = [(j, vals, cur) for j, vals, cur in driven if api.joint_type(j) in CARRIER_TYPES + ("Slider",)]
    drv_names = {j.Name for j, _v, _c in drv}
    steps = len(driven[0][1]) if driven else 0
    mounts = [j for j in api.joints(asm) if j not in members and api.is_active(j)
              and api.joint_type(j) in CARRIER_TYPES + ("Slider",)]

    # the bodies that turn: the coupled ones, the ones holding their axes, and so on
    parts: Dict[str, Any] = {}  # body -> a part of it, for its label
    order: List[str] = []

    def add(p):
        if p is not None and B(p) not in fixed and B(p) not in parts:
            parts[B(p)] = p
            order.append(B(p))

    sides: Dict[str, Tuple[Any, Any]] = {}
    gear_axis: Dict[str, Any] = {}  # coupled body -> the axis its coupling turns it about
    racks = set()  # bodies that slide: the racks of rack-and-pinion joints
    for c in members:
        sides[c.Name] = (api.ref_part(asm, c.Reference1), api.ref_part(asm, c.Reference2))
        for side, p in enumerate(sides[c.Name], 1):
            add(p)
            if p is None or B(p) in fixed:
                continue
            if api.joint_type(c) == "RackPinion" and side == 1:  # the rack, then the pinion
                racks.add(B(p))
            else:
                gear_axis.setdefault(B(p), _z_axis(asm, c, side))
    mounting: Dict[str, Any] = {}  # body -> the joint it turns on
    frame: Dict[str, Optional[str]] = {}  # body -> the moving body holding it (None: the ground)
    axis: Dict[str, Any] = {}  # body -> the axis of its turn (its joint's first Z axis)
    used = set()
    k = 0
    while k < len(order):
        name = order[k]
        k += 1
        best = None
        for j in mounts:
            if j.Name in used:
                continue
            a, b = api.joint_parts(asm, j)
            if a is None or b is None or B(a) == B(b) or name not in (B(a), B(b)):
                continue
            sliding = api.joint_type(j) == "Slider"
            if (name in racks and not sliding) or (name in gear_axis and sliding):
                continue  # a rack slides on a slider joint, a gear turns on a revolute one; carriers either
            if name in gear_axis and not _parallel(_z_axis(asm, j, 1), gear_axis[name]):
                continue  # not the joint the gear turns on
            other = b if B(a) == name else a
            # a joint to the ground first, then one to a part of the train, a driven joint first within
            # each: a part turns on the joint that holds it, not on a driven hinge of something it carries
            rank = (0 if B(other) in fixed else 1 if B(other) in parts else 2, 0 if j.Name in drv_names else 1)
            if best is None or rank < best[0]:
                best = (rank, j, other)
        if best is not None:
            _rank, j, other = best
            used.add(j.Name)
            mounting[name] = j
            frame[name] = None if B(other) in fixed else B(other)
            axis[name] = _z_axis(asm, j, 1)
            if B(other) not in fixed and B(other) not in parts:
                axis.setdefault(B(other), axis[name])  # until its own joint is found
            add(other)
        elif name in gear_axis:
            axis[name] = gear_axis[name]
        for j, _v, _c in drv:
            a, b = api.joint_parts(asm, j)
            if a is not None and b is not None and name in (B(a), B(b)):
                for p in (a, b):
                    if B(p) not in fixed and B(p) not in parts:
                        axis.setdefault(B(p), _z_axis(asm, j, 1))
                    add(p)
    idx = {name: n for n, name in enumerate(order)}
    nv, nd = len(order), len(drv)
    slides = {name for name in order if (api.joint_type(mounting[name]) == "Slider" if name in mounting
                                         else name in racks)}  # the others turn

    def chain(name) -> List[str]:
        out: List[str] = []
        while name is not None:
            if name in out:
                raise ToolError("nothing holds %s: its joints only join it to parts that turn with it; ground "
                                "one of them or join it to the frame" % parts[name].Label)
            out.append(name)
            name = frame.get(name)
        return out

    def rel(x, c, about, what) -> List[float]:
        """Coefficients of the turn of body ``x`` relative to body ``c`` (None: the ground) about
        ``about``: the turns along the way from one to the other, which must all be about that axis."""
        cx, cc = chain(x), chain(c)
        coef = [0.0] * nv
        for path, sign in ((cx, 1.0), (cc, -1.0)):
            for name in path:
                if name in cx and name in cc:
                    break
                if name in slides:
                    continue  # sliding doesn't turn anything
                if not _parallel(axis[name], about):
                    raise ToolError("%s turns %s about an axis at an angle to %s's, which the study can't "
                                    "follow; check the joints that hold the gears" % (
                                        what, parts[name].Label, parts[x or c].Label))
                coef[idx[name]] += sign * axis[name].dot(about)
        return coef

    def shift(x, c, along, what) -> List[float]:
        """Coefficients of the move (mm) of body ``x`` relative to body ``c`` along ``along``: the
        slides along the way from one to the other, which must all be along that direction."""
        cx, cc = chain(x), chain(c)
        coef = [0.0] * nv
        for path, sign in ((cx, 1.0), (cc, -1.0)):
            for name in path:
                if name in cx and name in cc:
                    break
                if name not in slides or not _parallel(axis[name], along):
                    raise ToolError("%s moves %s, which %s, so the study can't follow it; a rack must slide "
                                    "along its length relative to the part that holds the pinion" % (
                                        what, parts[name].Label, "turns" if name not in slides
                                        else "slides at an angle to the rack"))
                coef[idx[name]] += sign * axis[name].dot(along)
        return coef

    def side(p):
        return B(p) if B(p) in idx else None

    # one equation per driven joint and per coupling: coefficients of the bodies' turns and slides and
    # of the driven joints' moves
    rows: List[Tuple[List[float], List[float]]] = []
    for d, (j, _vals, _cur) in enumerate(drv):
        a, b = api.joint_parts(asm, j)
        if B(a) == B(b) or not (B(a) in idx or B(b) in idx):
            continue
        rhs = [0.0] * nd
        rhs[d] = 1.0  # the joint's value: side 2's turn about (or move along) side 1's Z
        how = shift if api.joint_type(j) == "Slider" else rel
        rows.append((how(side(b), side(a), _z_axis(asm, j, 1), j.Label), rhs))
    centre: Dict[str, Optional[str]] = {}
    ratios: Dict[str, float] = {}

    def coupling_row(c, pa, pb) -> Tuple[List[float], float, Optional[str]]:
        """One coupling's equation: (coefficients, B's turn per A's, the body holding their axes)."""
        if api.joint_type(c) == "RackPinion":
            coef, ratio, hold = _rack(asm, c, side(pa), side(pb), frame, mounting, parts, axis, rel, shift)
            return coef, ratio, hold
        da, db = api._number(c.Distance), api._number(c.Distance2)
        if abs(da) < _EPS or abs(db) < _EPS:
            raise ToolError("%s has no pitch radius on one side; set radius and radius_b with edit_joint" % c.Label)
        za, zb = _z_axis(asm, c, 1), _z_axis(asm, c, 2)
        fa = frame.get(B(pa)) if B(pa) in idx else None
        fb = frame.get(B(pb)) if B(pb) in idx else None
        if fa == fb or fb is None:
            hold = fa
        elif fa is None:
            hold = fb
        else:
            # the gears sit on different moving bodies (compound trains): the carrier is the one that
            # also holds the other gear's axis, which is then its axis of rotation (a sun on the next
            # stage's carrier axis)
            def on_axis(p, f):
                m, mf = mounting.get(B(p)), mounting.get(f)
                return (m is not None and mf is not None and _parallel(axis[B(p)], axis[f])
                        and _coaxial(asm, m, mf, axis[B(p)]))

            if on_axis(pa, fb):
                hold = fb
            elif on_axis(pb, fa):
                hold = fa
            else:
                raise ToolError("%s couples %s and %s, which turn on different moving parts (%s and %s), and "
                                "neither gear turns about the other part's axis, so the gears would not stay in "
                                "mesh; check the joints that hold them" % (
                                    c.Label, pa.Label, pb.Label, parts[fa].Label, parts[fb].Label))
        ta = rel(B(pa) if B(pa) in idx else None, hold, za, c.Label)  # each gear's turn relative to the
        tb = rel(B(pb) if B(pb) in idx else None, hold, zb, c.Label)  # carrier, about its own axis
        if _parallel(za, zb):
            # turn(B) - turn(C) = ratio * (turn(A) - turn(C)), about A's axis
            ratio = (-1.0 if api.joint_type(c) == "Gears" else 1.0) * da / db
            coef = [zb.dot(za) * y - ratio * x for x, y in zip(ta, tb)]
        else:
            if api.joint_type(c) != "Gears":
                raise ToolError("%s is a belt between parts whose axes are not parallel; motion studies follow "
                                "belts on parallel axes only" % c.Label)
            pa_at, pb_at = api.jcs_global(asm, c, 1).Base, api.jcs_global(asm, c, 2).Base
            qa, qb, gap = _closest(pa_at, za, pb_at, zb)
            if gap > 1e-3 and not api.is_hypoid(c):
                ratio, coef = _crossed(c, za, zb, qa, qb, ta, tb, da, db, gap)
                return coef, ratio, hold
            # bevel gears: about axes pointing away from where the axes meet, B turns -rA/rB times A. Hypoid
            # gears (offset bevel gears) the same, from where each axis passes closest to the other, with the
            # radii in the ratio of the teeth
            oa, ob = pa_at.sub(qa).dot(za), pb_at.sub(qb).dot(zb)
            if abs(oa) < 1e-6 or abs(ob) < 1e-6:
                raise ToolError("%s's references sit where the gears' axes %s, so the study can't tell which "
                                "side the gears are on; reference a face or edge of each gear (edit_joint)"
                                % (c.Label, "meet" if gap <= 1e-3 else "pass closest to each other"))
            sa, sb = (1.0 if oa > 0 else -1.0), (1.0 if ob > 0 else -1.0)
            ratio = -da / db * sa * sb  # B's turn about its coupling axis per A's about its own
            coef = [y - ratio * x for x, y in zip(ta, tb)]
        return coef, ratio, hold

    live = []
    refused: List[Tuple[Any, ToolError]] = []  # couplings the study can't follow: an error only if it turns them
    for c in members:
        pa, pb = sides[c.Name]
        if pa is None or pb is None or B(pa) == B(pb) or (B(pa) not in idx and B(pb) not in idx):
            continue
        try:
            coef, ratio, hold = coupling_row(c, pa, pb)
        except ToolError as e:
            refused.append((c, e))
            continue
        rows.append((coef, [0.0] * nd))
        centre[c.Name], ratios[c.Name] = hold, ratio
        live.append(c)

    if equations is not None:
        why = {c.Name: str(e) for c, e in refused}
        at = {c.Name: rows[len(rows) - len(live) + n][0] for n, c in enumerate(live)}
        for c in members:
            item: Dict[str, Any] = {"name": c.Name, "terms": []}
            if c.Name in why:
                item["problem"] = why[c.Name]
            for n, name in enumerate(order if c.Name in at else []):
                if abs(at[c.Name][n]) < _EPS:
                    continue
                j = mounting.get(name)
                if j is None:
                    item["terms"] = []
                    item["problem"] = "%s has no %s joint to %s on" % (
                        parts[name].Label, "slider" if name in slides else "revolute or cylindrical",
                        "slide" if name in slides else "turn")
                    break
                _a, b = api.joint_parts(asm, j)
                s = 1.0 if B(b) == name else -1.0  # the joint's value is side 2's turn (move) relative to side 1
                item["terms"].append((j.Name, s * at[c.Name][n], "slide" if name in slides else "angle",
                                      parts[name].Name))
            if c.Name in at:
                item["ratio"] = ratios[c.Name]
                if centre[c.Name] is not None:
                    item["relative_to"] = parts[centre[c.Name]].Label
            equations.append(item)
        return [], [], []

    # which parts move together, and which of those groups the study drives
    group = list(range(nv))

    def root(n):
        while group[n] != n:
            group[n] = group[group[n]]
            n = group[n]
        return n

    for coef, _rhs in rows:
        nz = [n for n in range(nv) if abs(coef[n]) > _EPS]
        for n in nz[1:]:
            group[root(n)] = root(nz[0])
    driven_groups = {root(n) for coef, rhs in rows if any(abs(x) > _EPS for x in rhs)
                     for n in range(nv) if abs(coef[n]) > _EPS}
    for c, err in refused:  # a coupling the study can't follow stops it only when it turns one of the parts
        if any(B(p) in idx and root(idx[B(p)]) in driven_groups for p in sides[c.Name]):
            raise err

    # solve (Gauss-Jordan): each part's turn as a combination of the driven joints' moves
    mat = [(list(coef), list(rhs)) for coef, rhs in rows]
    pivot: Dict[int, int] = {}
    r0 = 0
    for col in range(nv):
        best_row = max(range(r0, len(mat)), key=lambda i: abs(mat[i][0][col]), default=None)
        if best_row is None or abs(mat[best_row][0][col]) < _EPS:
            continue
        mat[r0], mat[best_row] = mat[best_row], mat[r0]
        p = mat[r0][0][col]
        mat[r0] = ([x / p for x in mat[r0][0]], [x / p for x in mat[r0][1]])
        for i in range(len(mat)):
            f = mat[i][0][col]
            if i != r0 and abs(f) > _EPS:
                mat[i] = ([x - f * y for x, y in zip(mat[i][0], mat[r0][0])],
                          [x - f * y for x, y in zip(mat[i][1], mat[r0][1])])
        pivot[col] = r0
        r0 += 1
    for coef, rhs in mat[r0:]:
        clash = [drv[d][0].Label for d in range(nd) if abs(rhs[d]) > 1e-7]
        if len(clash) > 1:
            raise ToolError("the study drives %s, but the gears and belts (%s) couple them; drive only one of "
                            "them and the couplings turn the rest" % (" and ".join(clash),
                                                                      ", ".join(c.Label for c in live)))
        if clash:
            raise ToolError("%s can't turn: the gears and belts (%s) lock it; check which parts are grounded "
                            "and which joints hold the gears" % (clash[0], ", ".join(c.Label for c in live)))
    turns_with = {}  # body -> the coupling that turns it, for messages
    for c in live:
        pa, pb = sides[c.Name]
        for p in (pb, pa):
            if B(p) in idx:
                turns_with.setdefault(B(p), c)
        if centre[c.Name] is not None:
            turns_with.setdefault(centre[c.Name], c)
    for n in range(nv):
        if root(n) in driven_groups and n not in pivot:
            raise ToolError("nothing holds %s, so the study can't tell how %s turns it: ground %s or drive its "
                            "joint, or ground another part of the train" % (
                                parts[order[n]].Label, turns_with[order[n]].Label if order[n] in turns_with
                                else "the train", parts[order[n]].Label))

    def turn(name, step):
        if name is None or name not in idx or idx[name] not in pivot:
            return 0.0
        rhs = mat[pivot[idx[name]]][1]
        return sum(rhs[d] * (drv[d][1][step] - drv[d][2]) for d in range(nd))

    extra: List[Tuple[Any, List[float], float]] = []
    for name in order:
        if root(idx[name]) not in driven_groups:
            continue
        j = mounting.get(name)
        if j is None and name in racks:
            raise ToolError("%s moves %s, but %s has no slider joint to slide on; add one (for example to the "
                            "frame) and study again" % (turns_with[name].Label, parts[name].Label, parts[name].Label))
        if j is None:
            c = turns_with.get(name)
            raise ToolError("%s turns %s, but %s has no revolute or cylindrical joint about the %s's axis to turn "
                            "on; add one (for example to the frame) and study again" % (
                                c.Label if c is not None else "the study", parts[name].Label, parts[name].Label,
                                api.joint_type(c).lower().rstrip("s") if c is not None else "gear"))
        if j.Name in all_driven:
            continue
        _a, b = api.joint_parts(asm, j)
        s = 1.0 if B(b) == name else -1.0  # the joint's value is side 2's turn (move) relative to side 1
        current = api.joint_length(asm, j) if name in slides else api.joint_angle(asm, j)
        extra.append((j, [current + s * turn(name, i) for i in range(steps)], current))

    # what to report: which part each coupling turns (the one farther from the driven joints)
    near: Dict[str, int] = {}
    todo = [n for coef, rhs in rows if any(abs(x) > _EPS for x in rhs) for n in order if abs(coef[idx[n]]) > _EPS]
    for name in todo:
        near.setdefault(name, 0)
    links: Dict[str, List[str]] = {n: [] for n in order}
    for c in live:
        names = [B(p) for p in sides[c.Name] if B(p) in idx] + ([centre[c.Name]] if centre[c.Name] else [])
        for x in names:
            links[x] += [y for y in names if y != x]
    for x, f in frame.items():
        if f is not None:
            links[x].append(f)
            links[f].append(x)
    queue = list(near)
    while queue:
        x = queue.pop(0)
        for y in links[x]:
            if y not in near:
                near[y] = near[x] + 1
                queue.append(y)
    info: List[Dict[str, Any]] = []
    idle: List[Any] = []
    for c in members:
        pa, pb = sides[c.Name]
        if c not in live or root(idx[B(pa) if B(pa) in idx else B(pb)]) not in driven_groups:
            idle.append(c)
            continue
        far = 10 ** 6
        a_first = B(pb) in idx and (B(pa) not in idx or near.get(B(pa), far) <= near.get(B(pb), far))
        dst = pb if a_first else pa
        entry = {"coupling": c.Label, "type": api.joint_type(c).lower(), "turns": dst.Label,
                 "on": mounting[B(dst)].Label}
        if api.joint_type(c) == "RackPinion":
            entry["type"] = "rack_pinion"
            entry["mm_per_turn"] = r(ratios[c.Name] * 360.0, 4)  # the rack's move per turn of the pinion
        else:
            entry["ratio"] = r(ratios[c.Name] if a_first else 1.0 / ratios[c.Name], 4)
        if centre[c.Name] is not None:
            entry["relative_to"] = parts[centre[c.Name]].Label
        info.append(entry)
    return extra, info, idle


def _gear_couplings(asm, driven) -> List[Any]:
    """Active gears, belt and rack-and-pinion joints of the assembly, other than the driven joint."""
    return [j for j in api.joints(asm) if j is not driven and api.is_active(j)
            and api.joint_type(j) in COUPLED_TYPES]


def _collapse(ctx: FreeCADContext, asm, copies: List[Any]) -> Dict[str, Any]:
    """Show the assembly again and remove its exploded view and board layout (a copy that a drawing
    shows is only hidden).

    FreeCAD starts the undo step at the first change other than to Visibility, and records what is
    shown from then on. So the assembly is shown last, after the copies went: Undo hides it again when
    it brings them back."""
    doc = asm.Document
    users = {copy.Name: sorted({o.Name for o in copy.InList if o.TypeId.startswith("TechDraw::")})
             for copy in copies}
    ctx.link_removal_step(doc, "explode_assembly",
                          [link for copy in copies if not users[copy.Name] for link in copy.Group])
    if not copies:
        asm.Visibility = True
        return {"collapsed": asm.Name, "note": "%s was not exploded" % asm.Name}
    out: Dict[str, Any] = {"collapsed": asm.Name, "shown": asm.Name}
    kept = []
    for copy in copies:
        name = copy.Name  # a deleted object has no name
        for plate in board_plates(doc, copy):
            doc.removeObject(plate.Name)
        if users[name]:
            copy.Placement = copy.Placement  # (starts the undo step when nothing was removed)
            copy.Visibility = False
            kept.append("%s (used by %s)" % (name, ", ".join(users[name])[:200]))
            continue
        for link_name in [link.Name for link in copy.Group]:
            doc.removeObject(link_name)
        doc.removeObject(name)
        out.setdefault("removed", []).append(name)
    asm.Visibility = True
    if kept:
        out["kept_hidden"] = kept
        out["note"] = "a drawing shows this view, so it is only hidden; delete the drawing to remove it"
    return out


def _pair_text(p: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"parts": p["labels"], "status": p["status"]}
    if p.get("overlap_volume") is not None:
        out["overlap_volume"] = p["overlap_volume"]
    if p.get("overlap_location"):
        out["at"] = p["overlap_location"]
    if p["status"] == "clearance":
        out["min_clearance"] = p.get("min_clearance")
    return out


def _ranges(nums: List[int]) -> str:
    """'0-3, 7, 9-10'."""
    out = []
    start = prev = nums[0]
    for v in nums[1:] + [None]:  # type: ignore[list-item]
        if v is not None and v == prev + 1:
            prev = v
            continue
        out.append("%d" % start if start == prev else "%d-%d" % (start, prev))
        if v is not None:
            start = prev = v
    return ", ".join(out)


def _sheet_image(frames: List[bytes], size: Tuple[int, int]):
    import base64

    from ..llm.types import ImageBlock
    from ..scene.gif import frame_sheet
    from ..scene.png import encode_png

    cols = 2 if len(frames) <= 4 else 3 if len(frames) <= 9 else 4
    rgb, w, h = frame_sheet(frames, size[0], size[1], cols)
    return ImageBlock(base64.b64encode(encode_png(w, h, rgb)).decode("ascii"), "image/png")
