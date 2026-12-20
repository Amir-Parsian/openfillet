"""CNC toolpaths (CAM) for 2.5D milling and routing: ``generate_toolpaths``.

The part is milled from the top (+Z), in one setup, out of a block of stock around it that sits on
the machine bed (a sheet on a router's spoilboard, a block in a vise). The toolpaths come from
FreeCAD's CAM workbench, run without its GUI in a temporary document, so the user's model gets no CAM
objects:

- facing: the stock above the part's top (MillFace);
- pockets: every upward flat face below the top, one operation per depth (PocketShape, or Adaptive
  clearing);
- drilling: the holes the ``hole`` tool recorded (``CopilotHoles``), drilled from the top with a drill
  of the recorded diameter; written here, not by FreeCAD, so it is the same on every release;
- profile: through cut-outs, then the outline, with holding tabs (Profile + the Tags dress-up).

Depths are set on every operation: FreeCAD's defaults differ between releases (1.0 stops a pocket a
step above its floor). The G-code is written by :mod:`openfillet.cam.gcode` for the chosen controller,
with X0 Y0 at the stock's front left corner and Z0 on its top. Nothing is run outside this process.
"""

from __future__ import annotations

import math
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..cam import feeds, gcode
from .fc import FreeCADContext, document_shape
from .io_tools import resolve_path
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string

OPERATIONS = ["face", "pocket", "drill", "profile"]
STRATEGIES = ["offset", "adaptive"]
EPS = 1e-4
CLEARANCE = 5.0  # mm above the stock for moves between operations
RETRACT = 2.0  # mm above the stock: the drilling retract plane
DRILL_POINT = 0.3  # a 118 degree drill's tip is 0.3 x its diameter long
MAX_WARNINGS = 8


# ----------------------------------------------------------------------
# what to machine
# ----------------------------------------------------------------------

def _horizontal(face, up: bool) -> bool:
    try:
        if face.Surface.__class__.__name__ != "Plane":
            return False
        u0, u1, v0, v1 = face.ParameterRange
        n = face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
    except Exception:
        return False
    return n.z > 1 - 1e-6 if up else n.z < -1 + 1e-6


def pocket_floors(shape, holes: Sequence[Dict[str, Any]]) -> Dict[float, List[str]]:
    """Upward flat faces strictly between the part's bottom and top, by height: what pocketing clears
    to. Floors of recorded holes (a disk where a hole is drilled) are left to the drill."""
    bb = shape.BoundBox
    out: Dict[float, List[str]] = {}
    for i, f in enumerate(shape.Faces):
        z = f.BoundBox.ZMax
        if abs(f.BoundBox.ZMin - z) > EPS or not (bb.ZMin + EPS < z < bb.ZMax - EPS) or not _horizontal(f, True):
            continue
        if _is_hole_floor(f, holes):
            continue
        out.setdefault(round(z, 4), []).append("Face%d" % (i + 1))
    return out


def _is_hole_floor(face, holes: Sequence[Dict[str, Any]]) -> bool:
    if len(face.Wires) != 1 or len(face.Edges) != 1:
        return False
    c = face.BoundBox.Center
    radius = (face.BoundBox.XMax - face.BoundBox.XMin) / 2.0
    for h in holes:
        if math.hypot(c.x - h["x"], c.y - h["y"]) < 0.05 and abs(radius - h["diameter"] / 2.0) < 0.05:
            return True
    return False


def top_faces(shape) -> List[str]:
    bb = shape.BoundBox
    return ["Face%d" % (i + 1) for i, f in enumerate(shape.Faces)
            if abs(f.BoundBox.ZMin - bb.ZMax) < EPS and _horizontal(f, True)]


def bottom_face(shape) -> Optional[str]:
    bb = shape.BoundBox
    best, area = None, 0.0
    for i, f in enumerate(shape.Faces):
        if abs(f.BoundBox.ZMax - bb.ZMin) < EPS and _horizontal(f, False) and f.Area > area:
            best, area = "Face%d" % (i + 1), f.Area
    return best


def through_openings(shape, holes: Sequence[Dict[str, Any]], tool_d: float) -> Tuple[Dict[str, int], List[str]]:
    """Inner outlines of the bottom face that no recorded hole explains (cut-outs, and round holes made
    some other way) that the tool fits: {"round": n, "other": n}; and warnings for those too small."""
    found = {"round": 0, "other": 0}
    name = bottom_face(shape)
    if name is None:
        return found, []
    face = shape.getElement(name)
    warnings = []
    outer = face.OuterWire
    for w in face.Wires:
        if w.isSame(outer):
            continue
        bb = w.BoundBox
        c = bb.Center
        size = min(bb.XLength, bb.YLength)
        if any(math.hypot(c.x - h["x"], c.y - h["y"]) < 0.05 and h["through"] for h in holes):
            continue
        if size < tool_d * 1.05:
            warnings.append("an opening of %s mm at X%s Y%s is too small for the %s mm tool; drill it with the hole "
                            "tool, or use a smaller tool" % (_n(size), _n(c.x), _n(c.y), _n(tool_d)))
            continue
        round_ = len(w.Edges) <= 2 and all(e.Curve.__class__.__name__ == "Circle" for e in w.Edges)
        found["round" if round_ else "other"] += 1
    return found, warnings


def top_holes(ctx: FreeCADContext, obj, top: float, bottom: float) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Recorded holes drilled straight down from the top side, as {x, y, z_top, depth, diameter,
    through}; and warnings for those that are not (other sides need another setup)."""
    from .standard_parts import recorded_holes

    try:
        recs = recorded_holes(ctx, obj)
    except ToolError:
        return [], []
    out, warnings = [], []
    for r in recs:
        rec, p, axis = r["record"], r["position"], r["axis"]
        if not (abs(axis[0]) < 1e-6 and abs(axis[1]) < 1e-6 and axis[2] < 0):
            warnings.append("hole %s points along %s, not down from the top: it needs another setup" % (
                r["ref"], [round(v, 3) for v in axis]))
            continue
        d = float(rec.get("drill_diameter") or 0)
        if not d:
            continue
        through = rec.get("depth") == "through_all"
        z_top = float(p[2])
        if through:
            depth = z_top - bottom
        else:
            depth = float(rec.get("depth") or 0)
            if rec.get("drill_point", "angled") == "angled":
                depth += DRILL_POINT * d
            else:
                warnings.append("hole %s has a flat bottom: it is drilled to its depth, so its last %s mm narrow to "
                                "the drill's point; finish it with a flat-bottom drill or end mill if that matters"
                                % (r["ref"], _n(DRILL_POINT * d)))
        head = rec.get("head") or {}
        if head.get("type") == "countersink":
            warnings.append("hole %s has a countersink: the drilling makes the hole only; cut the countersink with "
                            "a countersink or chamfer tool" % r["ref"])
        out.append({"ref": r["ref"], "x": float(p[0]), "y": float(p[1]), "z_top": z_top, "depth": depth,
                    "diameter": d, "through": through, "thread": bool(rec.get("thread"))})
    return out, warnings


# ----------------------------------------------------------------------
# FreeCAD's CAM workbench
# ----------------------------------------------------------------------

def _set_depths(op, start: float, final: float, step: Optional[float] = None) -> None:
    props = [("StartDepth", start), ("FinalDepth", final)] + ([("StepDown", step)] if step else [])
    for prop, value in props:
        if hasattr(op, prop):
            try:
                op.setExpression(prop, None)
            except Exception:
                pass
            setattr(op, prop, value)


def _set(obj, prop: str, value) -> bool:
    if hasattr(obj, prop):
        try:
            setattr(obj, prop, value)
            return True
        except Exception:
            return False
    return False


def _commands(op) -> List[Tuple[str, Dict[str, float]]]:
    """An operation's toolpath as (G-word, parameters) with feeds in mm/min."""
    out = []
    path = getattr(op, "Path", None)
    for c in (path.Commands if path is not None else []):
        params = {k.upper(): float(v) for k, v in c.Parameters.items()}
        if "F" in params:
            params["F"] = params["F"] * 60.0  # FreeCAD keeps feeds in mm/s
            if params["F"] <= 0:
                del params["F"]
        out.append((c.Name, params))
    return out


def _moves(cmds: Sequence[Tuple[str, Dict[str, float]]]) -> int:
    return sum(1 for name, _ in cmds if name in ("G1", "G2", "G3", "G01", "G02", "G03"))


def _drill_commands(holes: Sequence[Dict[str, Any]], retract: float, feed: float, peck: float,
                    breakthrough: float) -> List[Tuple[str, Dict[str, float]]]:
    cmds: List[Tuple[str, Dict[str, float]]] = [("G98", {})]
    for h in holes:
        bottom = h["z_top"] - h["depth"]
        if h["through"]:
            bottom -= breakthrough + DRILL_POINT * h["diameter"]
        p = {"X": h["x"], "Y": h["y"], "Z": bottom, "R": retract, "F": feed}
        if peck and h["depth"] > 3 * h["diameter"]:
            p["Q"] = peck
            cmds.append(("G83", p))
        else:
            cmds.append(("G81", p))
    return cmds


class _Doc:
    """A hidden scratch document for the CAM job; the active document comes back afterwards."""

    def __init__(self, App):
        self.App = App
        self.before = App.ActiveDocument
        try:
            self.doc = App.newDocument("OpenFilletCAM", hidden=True)
        except TypeError:  # pragma: no cover - older signature
            self.doc = App.newDocument("OpenFilletCAM")
        App.setActiveDocument(self.doc.Name)

    def close(self) -> None:
        try:
            self.App.closeDocument(self.doc.Name)
        finally:
            if self.before is not None:
                try:
                    self.App.setActiveDocument(self.before.Name)
                except Exception:
                    pass


def _cancelled(ctx: FreeCADContext) -> bool:
    flag = getattr(ctx, "state", {}).get("cancel") if isinstance(getattr(ctx, "state", None), dict) else None
    try:
        return bool(flag is not None and (flag.is_set() if hasattr(flag, "is_set") else flag()))
    except Exception:
        return False


def build_operations(ctx: FreeCADContext, shape, plan: Dict[str, Any]) -> Tuple[List[gcode.Operation], List[str]]:
    """Make the job in a scratch document and return the operations' toolpaths, in machining order."""
    App = ctx.App
    scratch = _Doc(App)
    warnings: List[str] = []
    try:
        doc = scratch.doc
        part = doc.addObject("Part::Feature", "Part")
        part.Shape = shape.copy()
        doc.recompute()
        from Path.Main import Job as PathJob  # type: ignore

        job = PathJob.Create("Job", [part], None)
        model = job.Model.Group[0]
        stock = job.Stock
        m = plan["margin"]
        for prop, v in (("ExtXneg", m), ("ExtXpos", m), ("ExtYneg", m), ("ExtYpos", m), ("ExtZneg", 0.0),
                        ("ExtZpos", plan["stock_top"])):
            _set(stock, prop, v)
        tc = job.Tools.Group[0]
        tool = plan["tool"]
        sp = plan["speeds"]
        tc.Label = "T1: %s" % tool.describe()
        _set(tc.Tool, "Diameter", tool.diameter)
        _set(tc.Tool, "Flutes", tool.flutes)
        _set(tc, "ToolNumber", 1)
        tc.HorizFeed = "%s mm/min" % sp.feed
        tc.VertFeed = "%s mm/min" % sp.plunge
        tc.SpindleSpeed = float(sp.rpm)
        doc.recompute()

        top, bottom = plan["top"], plan["bottom"]
        stock_top = top + plan["stock_top"]
        step = sp.depth_per_pass
        stepover = max(5.0, min(90.0, sp.stepover / tool.diameter * 100.0))
        made: List[Tuple[str, Any, str]] = []  # (label, op, kind)

        if "face" in plan["operations"] and plan["stock_top"] > EPS and plan["top_faces"]:
            import Path.Op.MillFace as MillFace  # type: ignore

            op = MillFace.Create("Facing")
            op.Label = "Facing to Z%s" % _n(top)
            op.Base = [(model, plan["top_faces"])]  # FreeCAD 1.0 faces nothing without them
            _set(op, "BoundaryShape", "Stock")
            _set(op, "StepOver", stepover)
            _set_depths(op, stock_top, top, min(step, plan["stock_top"]) if plan["stock_top"] > step else None)
            made.append((op.Label, op, "face"))

        if "pocket" in plan["operations"]:
            for z in sorted(plan["floors"], reverse=True):
                if _cancelled(ctx):
                    raise ToolError("stopped")
                faces = plan["floors"][z]
                if plan["strategy"] == "adaptive":
                    import Path.Op.Adaptive as Adaptive  # type: ignore

                    op = Adaptive.Create("Adaptive")
                    _set(op, "StepOver", min(stepover, 40.0))
                else:
                    import Path.Op.PocketShape as PocketShape  # type: ignore

                    op = PocketShape.Create("Pocket")
                    _set(op, "StepOver", stepover)
                op.Base = [(model, faces)]
                op.Label = "Pocket to Z%s on %s" % (_n(z), " ".join(faces))
                _set_depths(op, stock_top, z, step)
                made.append((op.Label, op, "pocket"))

        profile_end = bottom - plan["breakthrough"]
        if "profile" in plan["operations"]:
            import Path.Op.Profile as Profile  # type: ignore

            openings = plan["openings"]
            if (openings["round"] or openings["other"]) and plan["bottom_face"]:
                op = Profile.Create("ProfileInside")
                op.Label = "Profile of the cut-outs"
                op.Base = [(model, [plan["bottom_face"]])]
                _set(op, "processPerimeter", False)
                _set(op, "processHoles", bool(openings["other"]))
                _set(op, "processCircles", bool(openings["round"]))  # this also mills drilled holes it fits
                _set_depths(op, stock_top, profile_end, step)
                made.append((op.Label, op, "profile"))
            op = Profile.Create("Profile")
            op.Label = "Profile of the outline"
            _set(op, "Side", "Outside")
            _set(op, "processPerimeter", True)
            _set(op, "processHoles", False)
            _set(op, "processCircles", False)
            _set_depths(op, stock_top, profile_end, step)
            made.append((op.Label, op, "outline"))
        doc.recompute()

        if plan["tabs"] and any(kind == "outline" for _, _, kind in made):
            import Path.Dressup.Tags as Tags  # type: ignore

            label, base, _ = made[-1]
            tags = Tags.Create(base)
            if tags is None:
                warnings.append("FreeCAD could not add holding tabs to the outline")
            else:
                tags.Height = plan["tab_height"]
                tags.Width = plan["tab_width"]
                proxy = tags.Proxy
                count = int(plan["tabs"])
                proxy.minCount = proxy.maxCount = float(count)
                proxy.setup(tags)
                try:
                    proxy.generateTags(tags)  # 1.1 and later read the count set above
                except TypeError:
                    proxy.generateTags(tags, count)  # 1.0
                doc.recompute()
                made[-1] = ("%s, %d tabs %s mm high" % (label, len(tags.Positions), _n(plan["tab_height"])), tags,
                            "outline")
        doc.recompute()

        ops: List[gcode.Operation] = []
        for label, op, kind in made:
            cmds = _commands(op)
            if not _moves(cmds):
                warnings.append("%s: FreeCAD made no toolpath (is the %s mm tool too big for it?)"
                                % (label, _n(tool.diameter)))
                continue
            ops.append(gcode.Operation(label, tool, sp.rpm, cmds))
        if plan["holes"]:
            drills = plan["drills"]
            at = 1 if ops and made and made[0][2] == "face" and ops[0].label == made[0][0] else 0
            for i, (d, (dtool, dspeeds)) in enumerate(sorted(drills.items())):
                holes = [h for h in plan["holes"] if abs(h["diameter"] - d) < 1e-6]
                cmds = _drill_commands(holes, stock_top + RETRACT, dspeeds.feed, dspeeds.depth_per_pass,
                                       plan["breakthrough"])
                label = "Drill %d hole%s, %s mm" % (len(holes), "" if len(holes) == 1 else "s", _n(d))
                ops.insert(at + i, gcode.Operation(label, dtool, dspeeds.rpm, cmds))
        return ops, warnings
    finally:
        scratch.close()


# ----------------------------------------------------------------------
# the tool
# ----------------------------------------------------------------------

def _n(v: float) -> str:
    return ("%.3f" % v).rstrip("0").rstrip(".")


def _material(ctx: FreeCADContext, obj, given: Optional[str]) -> feeds.Cutting:
    if given:
        m = feeds.find(given)
        if m is None:
            raise ToolError("unknown stock material %r; use one of %s" % (given, ", ".join(feeds.names())))
        return m
    try:
        from .materials import object_material

        assigned = object_material(obj)
    except Exception:
        assigned = None
    if assigned is not None:
        mat = getattr(assigned, "material", None)
        for text in (getattr(mat, "category", ""), getattr(mat, "name", ""), getattr(assigned, "name", "")):
            m = feeds.find(feeds.CATEGORY.get(text, text)) if text else None
            if m is not None:
                return m
    raise ToolError("say what the stock is made of: 'material' (%s), or assign the part a material"
                    % ", ".join(feeds.names()))


def _dfm_warnings(ctx: FreeCADContext, obj, tool_d: float) -> List[str]:
    """check_manufacturability's milling findings, from the top only: corners the tool cannot reach,
    narrow or deep pockets, undercuts."""
    try:
        from . import dfm
        from .dfm_tools import build_model

        params = dict(dfm.MACHINING_DEFAULTS["cnc_milling"], tool_diameter=tool_d, setups=["+Z"])
        issues, _, _ = dfm.check_milling(build_model(ctx, obj), params)
    except Exception:
        return []
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for i in issues:
        if i.get("severity") in ("error", "warning") and i.get("check") != "hole_size":
            groups.setdefault(i.get("check", ""), []).append(i)
    out = []
    for found in groups.values():
        plural = found[0].get("plural")
        if len(found) > 1 and plural:
            try:
                out.append(plural % len(found))
                continue
            except (TypeError, ValueError):
                pass
        out.append(found[0].get("message", "") + ("" if len(found) == 1 else " (and %d more)" % (len(found) - 1)))
    return out


def _output(ctx: FreeCADContext, a: Dict[str, Any], stem: str, ext: str) -> str:
    if a.get("path"):
        path = resolve_path(ctx, a["path"])
        if not os.path.splitext(path)[1]:
            path += ext
        return path
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in stem) or "part"
    return resolve_path(ctx, safe + ext)


def generate_toolpaths(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    obj = ctx.get(a["object"])
    try:
        shape = document_shape(obj)
    except Exception:
        shape = getattr(obj, "Shape", None)
    if shape is None or not shape.Solids:
        raise ToolError("%s is not a solid; CNC toolpaths need a solid part" % obj.Name)
    bb = shape.BoundBox
    post_name = a.get("post") or "grbl"
    ext = gcode.extension(post_name)
    out_path = _output(ctx, a, obj.Label, ext)
    if os.path.exists(out_path) and not a.get("overwrite"):
        raise ToolError("%s already exists; set overwrite=true to replace it, or give another path" % a.get("path", out_path))

    material = _material(ctx, obj, a.get("material"))
    d = float(a.get("tool_diameter") or 6.0)
    flutes = int(a.get("flutes") or 2)
    tool_mat = a.get("tool_material") or "carbide"
    max_rpm = float(a.get("max_rpm") or 24000)
    min_rpm = float(a.get("min_rpm") or 0)
    try:
        sp = feeds.end_mill(material.key, d, flutes, tool_mat, max_rpm, min_rpm)
    except ValueError as e:
        raise ToolError(str(e))
    if a.get("rpm"):
        sp.rpm = int(a["rpm"])
    if a.get("feed"):
        sp.feed = float(a["feed"])
        sp.plunge = sp.feed / 3.0
    if a.get("plunge_feed"):
        sp.plunge = float(a["plunge_feed"])
    if a.get("depth_per_pass"):
        sp.depth_per_pass = float(a["depth_per_pass"])
    tool = gcode.Tool(1, d, "end mill", flutes, tool_mat)

    operations = a.get("operations") or OPERATIONS
    unknown = [o for o in operations if o not in OPERATIONS]
    if unknown:
        raise ToolError("unknown operation %s; use %s" % (unknown[0], ", ".join(OPERATIONS)))
    thickness = bb.ZMax - bb.ZMin
    stock_top = float(a["stock_top"]) if a.get("stock_top") is not None else 0.0
    margin = float(a["margin"]) if a.get("margin") is not None else max(d + 2.0, 5.0)
    if margin < d + 1.0 and "profile" in operations:
        raise ToolError("a %s mm margin is too small for the %s mm tool to cut around the part; use at least %s mm"
                        % (_n(margin), _n(d), _n(d + 1.0)))
    tabs = int(a["tabs"]) if a.get("tabs") is not None else 4
    tab_height = float(a.get("tab_height") or min(2.0, thickness / 3.0))
    breakthrough = float(a["breakthrough"]) if a.get("breakthrough") is not None else 0.2

    warnings: List[str] = []
    holes, hole_warnings = top_holes(ctx, obj, bb.ZMax, bb.ZMin) if "drill" in operations else ([], [])
    warnings += hole_warnings
    drills: Dict[float, Tuple[gcode.Tool, feeds.Speeds]] = {}
    for number, dia in enumerate(sorted({h["diameter"] for h in holes}), start=2):  # T2, T3 ... smallest first
        ds = feeds.drill(material.key, dia, "hss", max_rpm, min_rpm)
        drills[dia] = (gcode.Tool(number, dia, "drill", 2, "hss"), ds)
    floors = pocket_floors(shape, holes)
    openings, opening_warnings = (through_openings(shape, holes, d) if "profile" in operations
                                  else ({"round": 0, "other": 0}, []))
    warnings += opening_warnings
    plan = {"operations": operations, "top": bb.ZMax, "bottom": bb.ZMin, "stock_top": stock_top, "margin": margin,
            "tool": tool, "speeds": sp, "floors": floors, "strategy": a.get("strategy") or "offset",
            "openings": openings, "bottom_face": bottom_face(shape), "top_faces": top_faces(shape), "tabs": tabs, "tab_height": tab_height,
            "tab_width": float(a.get("tab_width") or max(6.0, 2 * d)), "breakthrough": breakthrough,
            "holes": holes, "drills": drills}
    ops, cam_warnings = build_operations(ctx, shape, plan)
    warnings += cam_warnings
    if not ops:
        raise ToolError("no toolpaths: %s" % ("; ".join(warnings) or "nothing to machine from the top"))

    origin = (bb.XMin - margin, bb.YMin - margin, bb.ZMax + stock_top)
    program = gcode.Program(obj.Label, post_name, ops, origin=origin, safe_z=origin[2] + CLEARANCE,
                            rapid_feed=float(a.get("rapid_rate") or 3000),
                            notes=["top of the stock, at its front left corner",
                                   "Stock %s x %s x %s mm, the part sits on its bottom"
                                   % (_n(bb.XLength + 2 * margin), _n(bb.YLength + 2 * margin), _n(thickness + stock_top)),
                                   "Material %s" % material.name])
    try:
        text, dropped = gcode.post(program)
    except ValueError as e:
        raise ToolError("could not write the G-code: %s" % e)
    if dropped:
        warnings.append("left out of the G-code: %s" % ", ".join("%s (x%d)" % kv for kv in sorted(dropped.items())))
    report = gcode.analyze(text, float(a.get("rapid_rate") or 3000), top=0.0)

    # the tool must stay over the stock (plus its radius around the outline) and above the bed
    box = report.get("cut_box")
    sx, sy = bb.XLength + 2 * margin, bb.YLength + 2 * margin
    if box:
        lo, hi = box["min"], box["max"]
        if lo[0] < -1e-3 or lo[1] < -1e-3 or hi[0] > sx + 1e-3 or hi[1] > sy + 1e-3:
            warnings.append("the tool leaves the stock (cuts between X%s..%s, Y%s..%s; the stock is %s x %s mm)"
                            % (_n(lo[0]), _n(hi[0]), _n(lo[1]), _n(hi[1]), _n(sx), _n(sy)))
        floor = -(thickness + stock_top) - breakthrough - max([DRILL_POINT * h["diameter"] for h in holes] or [0])
        if lo[2] < floor - 1e-3:
            warnings.append("the tool goes %s mm below the stock's bottom" % _n(floor - lo[2]))
    warnings += ["check_manufacturability: " + w for w in _dfm_warnings(ctx, obj, d)]
    if sp.notes:
        warnings += sp.notes
    for _, (_, ds) in sorted(drills.items()):
        warnings += [n for n in ds.notes if n not in warnings]

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)

    root = getattr(ctx, "file_root", None)
    shown = os.path.relpath(out_path, os.path.realpath(root)).replace(os.sep, "/") if root else out_path
    tools = [{"number": 1, "tool": tool.describe(), **sp.as_dict()}]
    for dia, (dt, ds) in sorted(drills.items()):
        tools.append({"number": dt.number, "tool": dt.describe(), "rpm": ds.rpm, "feed_mm_min": round(ds.feed),
                      "peck_mm": round(ds.depth_per_pass, 2) or None})
    return {
        "file": shown,
        "post": post_name,
        "material": material.name,
        "time": report["time"],
        "time_s": report["time_s"],
        "operations": report["operations"],
        "tools": tools,
        "stock": {"size_mm": [round(sx, 3), round(sy, 3), round(thickness + stock_top, 3)],
                  "origin": "X0 Y0 at the stock's front left corner, Z0 on its top"},
        "cut_box_mm": box,
        "lines": text.count("\n"),
        "warnings": warnings[:MAX_WARNINGS] + (["and %d more" % (len(warnings) - MAX_WARNINGS)]
                                               if len(warnings) > MAX_WARNINGS else []),
        "note": "Time counts feeds and rapids at %s mm/min without acceleration, so the machine takes longer. "
                "Feeds and speeds are starting values for light machines (%s); check them for your machine "
                "and simulate the program before running it." % (_n(float(a.get("rapid_rate") or 3000)),
                                                                   feeds.SOURCES.split(";")[0]),
    }


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "generate_toolpaths",
        """
        CNC toolpaths for 2.5D milling or routing of a solid part from the top, in one setup, with FreeCAD's
        CAM workbench; writes G-code for grbl, linuxcnc, mach3/mach4 or marlin into the project folder.
        Operations: face (stock above the part), pocket (every flat floor below the top), drill (holes
        made by the hole tool), profile (cut-outs, then the outline with holding tabs). Feeds and speeds
        come from the stock material and the end mill. Returns machining time per operation, tools,
        and warnings (corners the tool cannot reach, holes it cannot cut). X0 Y0 is the stock's front left
        corner, Z0 its top. Run check_manufacturability with the same tool_diameter first.
        """,
        {
            "object": string("The part to machine."),
            "material": string("Stock material: aluminium, steel, stainless, brass, copper, plastic (acrylic, "
                               "POM, HDPE), hardwood, softwood, sheet_wood (MDF, plywood), cast_iron, titanium "
                               "(default: the part's assigned material)."),
            "tool_diameter": num("End mill diameter in mm (default 6).", minimum=0.1, maximum=50),
            "flutes": integer("End mill flutes (default 2).", minimum=1, maximum=8),
            "tool_material": enum("carbide (default) or hss.", list(feeds.TOOL_MATERIALS)),
            "operations": array({"type": "string", "enum": OPERATIONS},
                                "Which operations (default all); they run as face, drill, pocket, profile."),
            "strategy": enum("Pocket clearing: offset (default) or adaptive (constant tool load, slower to "
                             "compute).", STRATEGIES),
            "post": enum("Controller dialect (default grbl).", list(gcode.POSTS)),
            "stock_top": num("Extra stock above the part's top in mm, removed by facing (default 0).", minimum=0),
            "margin": num("Stock around the part on each side in mm (default tool diameter + 2, at least 5).",
                          minimum=0),
            "tabs": integer("Holding tabs on the outline (default 4; 0 for none).", minimum=0, maximum=20),
            "tab_height": num("Tab height in mm (default 2, at most a third of the thickness).", minimum=0.1),
            "tab_width": num("Tab width in mm (default 2 x tool diameter, at least 6).", minimum=0.5),
            "breakthrough": num("How far the outline cut and through holes go below the part, into the "
                                "spoilboard, in mm (default 0.2).", minimum=0, maximum=5),
            "max_rpm": num("Spindle's maximum speed (default 24000).", minimum=100),
            "min_rpm": num("Spindle's minimum speed (default 0).", minimum=0),
            "rpm": num("Override the spindle speed.", minimum=100),
            "feed": num("Override the cutting feed, mm/min.", minimum=1),
            "plunge_feed": num("Override the plunge feed, mm/min.", minimum=1),
            "depth_per_pass": num("Override the depth of cut per pass, mm.", minimum=0.01),
            "rapid_rate": num("Rapid speed for the time estimate, mm/min (default 3000).", minimum=100),
            "path": string("Output file (default: the part's name with the post's extension, in the project "
                           "folder)."),
            "overwrite": boolean("Replace an existing file.", default=False),
        },
        required=["object"],
        category="io",
    )
    def _generate(ctx: FreeCADContext, a: Dict[str, Any]):
        return generate_toolpaths(ctx, a)
