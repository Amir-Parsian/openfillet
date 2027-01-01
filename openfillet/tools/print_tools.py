"""3D printing: slice_for_print, plan_print, print_guidelines, and the 3MF export with print data.

``slice_for_print`` meshes the parts, turns them into the print orientation (as modelled, an axis, or the
one ``check_printability`` suggests), writes a print-ready 3MF, and slices it with an installed slicer
(``openfillet.slicing``): PrusaSlicer, OrcaSlicer, Bambu Studio, ElegooSlicer or CuraEngine. The G-code and
the 3MF are saved next to the project's files, and the result gives the slicer's print time, filament
length, weight and cost. Without a slicer it still writes the 3MF and gives a rough estimate from the
part's volume. See ``docs/printing.md``.

``plan_print`` reads a part as ``check_printability`` does and returns how to print it efficiently
(:mod:`print_plan`: orientation, slicer settings, design changes with what each saves); ``print_guidelines``
returns the design rules a printed part is modelled by (:mod:`print_guide`). See ``docs/print-design.md``.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..slicing import driver, finder, gcode, printers, results, threemf
from .fc import FreeCADContext, document_shape
from .io_tools import GROUP_TYPES, exportable_objects, resolve_path, without_replaced
from . import print_guide, print_plan
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string, vec3

ORIENTATIONS = ["as_modelled", "auto", "+Z", "-Z", "+X", "-X", "+Y", "-Y"]
SLICER_CHOICES = ["auto"] + list(finder.IDS) + ["none"]
LINEAR_DEFLECTION = 0.02  # mm: well under a 0.4 mm nozzle's line
ANGULAR_DEFLECTION = 5.0  # degrees
MAX_COPIES = 100
GAP = 5.0  # mm between copies on the plate
ROUGH_NOTE = ("Rough estimate from the part's volume and surface (shells + infill), not a slicer: expect "
              "±30 % on material and ±50 % on time. Install a slicer for real numbers.")


# ----------------------------------------------------------------------
# meshes
# ----------------------------------------------------------------------

def _is_mesh(obj: Any) -> bool:
    return obj.TypeId.startswith("Mesh::")


def _parts(obj: Any) -> List[Any]:
    if obj.TypeId in GROUP_TYPES:
        from ..scene.tessellate import _parts_of

        parts = _parts_of(obj)
        return parts or [obj]
    return [obj]


def _filament_name(obj: Any) -> Optional[str]:
    """The filament an object's material means ('PETG'), if it was set to a printing plastic."""
    try:
        from . import materials as mat

        assigned = mat.object_material(obj)
    except Exception:
        return None
    if assigned is None:
        return None
    fil = printers.find_filament(assigned.name)
    return fil.key if fil else None


def part_mesh(obj: Any, linear: float = LINEAR_DEFLECTION, angular: float = ANGULAR_DEFLECTION,
              index: int = 0) -> threemf.Mesh:
    """``obj`` as triangles in document coordinates, with its colour and material."""
    from ..scene.appearance import object_appearance

    if _is_mesh(obj):
        points, facets = obj.Mesh.Topology
    else:
        import MeshPart  # type: ignore

        shape = document_shape(obj) if obj.TypeId not in GROUP_TYPES else _group_shape(obj)
        if shape is None or shape.isNull() or not shape.Faces:
            raise ToolError("%s has no faces to print" % obj.Label)
        mesh = MeshPart.meshFromShape(Shape=shape, LinearDeflection=float(linear),
                                      AngularDeflection=math.radians(float(angular)), Relative=False)
        points, facets = mesh.Topology
    if not facets:
        raise ToolError("%s gave no triangles" % obj.Label)
    color, _opacity = object_appearance(obj, index)
    return threemf.Mesh(obj.Label, [(p.x, p.y, p.z) for p in points], facets, color, _filament_name(obj))


def _group_shape(obj: Any) -> Any:
    import Part  # type: ignore

    return Part.getShape(obj)


def object_meshes(ctx: FreeCADContext, objs: Sequence[Any], linear: float = LINEAR_DEFLECTION,
                  angular: float = ANGULAR_DEFLECTION) -> List[threemf.Object3MF]:
    """One 3MF object per object; assemblies and App::Part containers as one object of several parts."""
    out = []
    for i, obj in enumerate(objs):
        parts = [part_mesh(p, linear, angular, i + k) for k, p in enumerate(_parts(obj))]
        out.append(threemf.Object3MF(obj.Label, parts))
    return out


def write_print_3mf(ctx: FreeCADContext, objs: Sequence[Any], path: str, linear: float = 0.05,
                    angular: float = 5.0) -> int:
    """``export_file`` to .3mf: objects in place, in millimetres, with their names, colours and materials."""
    doc = ctx.active_doc()
    return threemf.write_3mf(path, object_meshes(ctx, objs, linear, angular), title=doc.Label if doc else "")


# ----------------------------------------------------------------------
# orientation and placement (pure geometry on 3MF meshes)
# ----------------------------------------------------------------------

def _rotation(u: Sequence[float]) -> List[List[float]]:
    """The rotation matrix that turns unit vector ``u`` to +Z (Rodrigues)."""
    ux, uy, uz = u
    c = max(-1.0, min(1.0, uz))
    if c > 1 - 1e-12:
        return [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    if c < -1 + 1e-12:  # upside down: half a turn about X
        return [[1, 0, 0], [0, -1, 0], [0, 0, -1]]
    ax, ay = uy, -ux  # u x Z, not normalised
    s = math.sqrt(ax * ax + ay * ay)
    kx, ky = ax / s, ay / s
    t = 1 - c
    return [[t * kx * kx + c, t * kx * ky, ky * s],
            [t * kx * ky, t * ky * ky + c, -kx * s],
            [-ky * s, kx * s, c]]


def orient(obj: threemf.Object3MF, up: Sequence[float]) -> None:
    """Turn the object so ``up`` points up, then put it on the bed (z = 0) centred on the origin."""
    r = _rotation(up)
    for mesh in obj.parts:
        mesh.points = [(r[0][0] * x + r[0][1] * y + r[0][2] * z, r[1][0] * x + r[1][1] * y + r[1][2] * z,
                        r[2][0] * x + r[2][1] * y + r[2][2] * z) for x, y, z in mesh.points]
    (x0, y0, z0), (x1, y1, z1) = bounds(obj)
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    for mesh in obj.parts:
        mesh.points = [(x - cx, y - cy, z - z0) for x, y, z in mesh.points]


def bounds(obj: threemf.Object3MF) -> Tuple[Tuple[float, float, float], Tuple[float, float, float]]:
    lows, highs = zip(*(m.bounds() for m in obj.parts))
    return (min(p[0] for p in lows), min(p[1] for p in lows), min(p[2] for p in lows)), \
        (max(p[0] for p in highs), max(p[1] for p in highs), max(p[2] for p in highs))


def size_of(obj: threemf.Object3MF) -> Tuple[float, float, float]:
    lo, hi = bounds(obj)
    return (hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])


def place(objects: Sequence[threemf.Object3MF], copies: int, center: Tuple[float, float]) -> None:
    """Copies of each object in a grid, the objects side by side, the whole group centred on ``center``."""
    blocks = []
    for obj in objects:
        w, d, _h = size_of(obj)
        cols = int(math.ceil(math.sqrt(copies)))
        rows = int(math.ceil(copies / float(cols)))
        blocks.append((cols * (w + GAP) - GAP, rows * (d + GAP) - GAP))
    total = sum(b[0] for b in blocks) + GAP * (len(blocks) - 1)
    x = center[0] - total / 2.0
    for obj, (bw, _bd) in zip(objects, blocks):
        w, d, _h = size_of(obj)
        obj.items = threemf.grid(copies, (w, d), (x + bw / 2.0, center[1]), GAP)
        x += bw + GAP


# ----------------------------------------------------------------------
# the tool
# ----------------------------------------------------------------------

def _orientation(ctx: FreeCADContext, obj: Any, choice: str, volume: Optional[Sequence[float]] = None,
                 nozzle: Optional[float] = None) -> Tuple[Tuple[float, float, float], str]:
    """The up direction for one object and how it was chosen: 'auto' ranks orientations as
    check_printability does, for the printer's build volume and nozzle when known."""
    from . import dfm

    if choice in dfm.AXES:
        return dfm.AXES[choice], "%s up" % choice
    if choice != "auto" or obj.TypeId in GROUP_TYPES:
        return (0.0, 0.0, 1.0), "as modelled"
    from .dfm_tools import build_model

    model = build_model(ctx, obj)
    params = dict(dfm.PRINT_DEFAULTS["FDM"], process="FDM", build_direction="auto")
    if volume:
        params["build_volume"] = [float(v) for v in volume]
    if nozzle:
        params["nozzle_diameter"] = float(nozzle)
    params["min_wall"] = 2 * params["nozzle_diameter"]
    best = dfm.rank_orientations(model, params)[0]
    up = tuple(best["up"])
    how = best["face_down"] and "%s on the bed" % best["face_down"] or "%s up" % best["build_direction"]
    return (float(up[0]), float(up[1]), float(up[2])), "%s (check_printability's suggestion)" % how


def _support_estimate(ctx: FreeCADContext, obj: Any, up: Sequence[float]) -> float:
    """Support volume (mm³) under the part printed with ``up`` up, from the printability check's model."""
    if obj.TypeId in GROUP_TYPES:
        return 0.0
    try:
        from . import dfm
        from .dfm_tools import build_model

        model = build_model(ctx, obj)
        params = dict(dfm.PRINT_DEFAULTS["FDM"], process="FDM")
        return float(dfm.orientation_stats(model, up, params, ray_budget=300)["support_volume"])
    except Exception:
        return 0.0


def _volume_area(objs: Sequence[threemf.Object3MF]) -> Tuple[float, float]:
    vol = area = 0.0
    for obj in objs:
        for m in obj.parts:
            p = m.points
            for a, b, c in m.triangles:
                ax, ay, az = p[a]
                bx, by, bz = p[b]
                cx, cy, cz = p[c]
                vol += (ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)) / 6.0
                ux, uy, uz = bx - ax, by - ay, bz - az
                vx, vy, vz = cx - ax, cy - ay, cz - az
                area += 0.5 * math.sqrt((uy * vz - uz * vy) ** 2 + (uz * vx - ux * vz) ** 2 + (ux * vy - uy * vx) ** 2)
    return abs(vol), area


def _file_stem(objs: Sequence[Any], ctx: FreeCADContext) -> str:
    doc = ctx.active_doc()
    base = objs[0].Label if len(objs) == 1 else (doc.Label if doc is not None else "print")
    base = re.sub(r"[^\w.-]+", "_", base, flags=re.UNICODE).strip("._") or "print"
    return base[:60]


def _cancelled(ctx: FreeCADContext):
    token = ctx.state.get("cancel")
    return (lambda: bool(getattr(token, "cancelled", False))) if token is not None else None


def _bed_problem(sizes: Dict[str, Tuple[float, float, float]], volume: Sequence[float], copies: int,
                 printer: str) -> Optional[str]:
    from . import dfm

    too_big = []
    area = 0.0
    for label, (w, d, h) in sizes.items():
        if not dfm.fits((max(w, d), min(w, d), h), volume):
            too_big.append("%s is %.0f x %.0f x %.0f mm" % (label, w, d, h))
        area += (w + GAP) * (d + GAP) * copies
    vol = "%g x %g x %g mm" % tuple(volume)
    if too_big:
        return ("%s does not fit %s's build volume (%s). Try orientation 'auto' or another axis, scale it, or split "
                "it into parts" % ("; ".join(too_big), printer, vol))
    if area > volume[0] * volume[1]:
        return ("%d copies do not fit on %s's %g x %g mm bed; slice fewer copies" % (copies, printer, volume[0],
                                                                                   volume[1]))
    return None


def _table_volume(printer: Optional[str]) -> Tuple[Optional[List[float]], str]:
    entry = printers.find_printer(printer or "")
    if entry is None:
        return None, printer or ""
    return [float(v) for v in entry.volume], entry.name


def _rel(ctx: FreeCADContext, path: str) -> str:
    root = getattr(ctx, "file_root", None)
    if root:
        try:
            return os.path.relpath(path, os.path.realpath(root)).replace(os.sep, "/")
        except ValueError:
            return path
    return path


def _target(ctx: FreeCADContext, a: Dict[str, Any], stem: str) -> Tuple[str, str]:
    """(G-code path without its extension, folder) for the output."""
    if a.get("path"):
        path = resolve_path(ctx, a["path"])
        low = path.lower()
        for ext in (".gcode.3mf", ".gcode", ".bgcode", ".3mf", ".gco", ".g"):
            if low.endswith(ext):
                path = path[:-len(ext)]
                break
        return path, os.path.dirname(path)
    root = getattr(ctx, "file_root", None)
    if root:
        folder = os.path.realpath(root)
    else:
        doc = ctx.App.ActiveDocument
        folder = os.path.dirname(doc.FileName) if doc is not None and doc.FileName else \
            os.path.join(os.path.expanduser("~"), "openfillet-prints")
    return os.path.join(folder, stem), folder


def _exclude(ctx: FreeCADContext) -> List[str]:
    """Folders a slicer program is never run from: the project folder and the document's folder."""
    out = []
    root = getattr(ctx, "file_root", None)
    if root:
        out.append(root)
    try:
        doc = ctx.App.ActiveDocument
        if doc is not None and doc.FileName:
            out.append(os.path.dirname(doc.FileName))
    except Exception:
        pass
    return out


def pick_slicer(choice: str, printer: Optional[str], exclude: Sequence[str]) -> Tuple[Optional[finder.Slicer], List[str]]:
    """The slicer to use (None when there is none) and what was found."""
    if choice == "none":
        return None, []
    found = finder.candidates(exclude=exclude, only=None if choice == "auto" else choice)
    names = ["%s (%s)" % (s.name, s.label) for s in found]
    if not found:
        return None, names
    if choice != "auto" or not printer:
        return found[0], names
    # the first slicer whose profiles know the printer: a Bambu printer is in Bambu Studio and OrcaSlicer,
    # not in PrusaSlicer
    for s in found:
        try:
            s2 = finder.unpack_appimage(s) if s.appimage else s
        except OSError:
            continue
        if _knows_printer(s2, printer):
            return s2, names
    return found[0], names


def _knows_printer(s: finder.Slicer, printer: str) -> bool:
    from ..slicing import profiles

    if not s.profiles:
        return False
    try:
        if s.kind == "prusa":
            return any(profiles.match_printer(b.names("printer"), printer)
                       for b in profiles.load_ini_bundles([s.profiles] + finder.user_profiles_dirs(s.id)))
        if s.kind == "orca":
            return bool(profiles.match_printer(profiles.JsonProfiles(s.profiles).names("printer"), printer))
        return bool(profiles.match_printer(list(driver._cura_definitions(s.profiles)), printer))
    except Exception:
        return False


def _stops(a: Dict[str, Any], commands: Dict[str, str]) -> List[Tuple[float, str, str]]:
    """The pauses and filament changes asked for, lowest first, with the printer's commands."""
    out = [(float(h), "pause", a.get("pause_command") or commands["pause"]) for h in a.get("pause_at") or []]
    out += [(float(h), "color_change", commands["color_change"]) for h in a.get("color_change_at") or []]
    return sorted(out)


def slice_for_print(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    if a.get("objects"):
        objs, _ = without_replaced([ctx.get(n) for n in a["objects"]])
        for o in objs:
            if getattr(o, "Shape", None) is None and not _is_mesh(o) and o.TypeId not in GROUP_TYPES:
                raise ToolError("%s has no shape to print" % o.Name)
    else:
        objs = exportable_objects(ctx, mesh_format=True)
        if not objs:
            raise ToolError("nothing to print: the model has no visible solids or meshes; pass 'objects'")
    copies = int(a.get("copies") or 1)
    if not 1 <= copies <= MAX_COPIES:
        raise ToolError("copies must be between 1 and %d" % MAX_COPIES)
    supports = a.get("supports")
    config = resolve_path(ctx, a["config"]) if a.get("config") else None
    if config and not os.path.isfile(config):
        raise ToolError("config file not found: %s" % a["config"])
    material = a.get("material")
    if not material:
        assigned = {m for m in (_filament_name(o) for o in objs) if m}
        material = assigned.pop() if len(assigned) == 1 else None

    # the parts, in print orientation
    meshes = object_meshes(ctx, objs)

    stem = _file_stem(objs, ctx)
    base, folder = _target(ctx, a, stem)
    slicer, found = pick_slicer(a.get("slicer") or "auto", a.get("printer"), _exclude(ctx))
    work = tempfile.mkdtemp(prefix="openfillet-slice-")
    try:
        if slicer is not None and slicer.appimage:
            try:
                slicer = finder.unpack_appimage(slicer)
            except OSError as e:
                raise ToolError("could not unpack %s: %s" % (slicer.label, e))
        model_path = os.path.join(work, "model.stl" if slicer is not None and slicer.kind == "cura" else "model.3mf")
        plan = None
        if slicer is not None:
            job = driver.Job(model=model_path, work=work, printer=a.get("printer"), config=config,
                             layer_height=a.get("layer_height"), infill=a.get("infill"), supports=supports,
                             material=material, nozzle=a.get("nozzle"), filament_price=a.get("filament_price"),
                             copies=copies * len(meshes), walls=a.get("walls"), brim=a.get("brim"),
                             text_gcode=bool(a.get("pause_at") or a.get("color_change_at")))
            try:
                plan = driver.plan(slicer, job)
            except driver.SliceError as e:
                raise ToolError(str(e))
            except Exception as e:  # a profile in a form we do not know
                raise ToolError("could not read %s's profiles (%s): %s; give a config file exported from the slicer"
                                % (slicer.name, slicer.profiles, e))
        volume, printer_label = (plan.build_volume, plan.presets.get("printer") or a.get("printer") or "") \
            if plan is not None and plan.build_volume else _table_volume(a.get("printer"))
        orientation: Dict[str, str] = {}
        ups: Dict[str, Tuple[float, float, float]] = {}
        for obj, m in zip(objs, meshes):
            up, how = _orientation(ctx, obj, a.get("orientation") or "as_modelled", volume, a.get("nozzle"))
            orient(m, up)
            orientation[obj.Label] = how
            ups[obj.Name] = up
        sizes = {m.name: size_of(m) for m in meshes}
        bed: Dict[str, Any] = {"sizes_mm": {k: [round(v, 1) for v in s] for k, s in sizes.items()}}
        if volume:
            bed["build_volume_mm"] = [round(v, 1) for v in volume]
            problem = _bed_problem(sizes, volume, copies, printer_label or "the printer")
            bed["fits"] = problem is None
            if problem:
                raise ToolError(problem)
        center = (volume[0] / 2.0, volume[1] / 2.0) if volume else (0.0, 0.0)
        place(meshes, copies, center)

        # write the print-ready 3MF (kept for the user) and the slicer's input
        targets = [base + ".3mf"]
        ext = plan.output_ext if plan is not None else ".gcode"
        if plan is not None:
            targets.append(base + ext)
            if plan.gcode_3mf:
                targets.append(base + ".gcode.3mf")
        existing = [t for t in targets if os.path.exists(t)]
        if existing and not a.get("overwrite"):
            raise ToolError("%s already exist%s; set overwrite=true to replace, or give another path"
                            % (", ".join(_rel(ctx, t) for t in existing), "s" if len(existing) == 1 else ""))
        title = ctx.active_doc().Label if ctx.active_doc() is not None else stem
        threemf.write_3mf(os.path.join(work, "model.3mf"), meshes, title=title)
        if slicer is not None and slicer.kind == "cura":
            threemf.write_stl(model_path, meshes)
        os.makedirs(folder, exist_ok=True)
        out: Dict[str, Any] = {}
        files: List[str] = []
        if plan is not None:
            try:
                code, log = driver.execute(plan, timeout=float(a.get("timeout") or driver.DEFAULT_TIMEOUT),
                                           cancelled=_cancelled(ctx))
                made, raw = driver.collect(plan, code, log)
            except driver.SliceError as e:
                raise ToolError(str(e))
            shutil.copyfile(made[0], base + ext)
            files.append(base + ext)
            packed = [f for f in made[1:] if f.lower().endswith(".3mf")]
            if packed and plan.gcode_3mf:
                shutil.copyfile(packed[0], base + ".gcode.3mf")
                files.append(base + ".gcode.3mf")
            stops = _stops(a, plan.commands or gcode.commands_for(""))
            if stops:
                placed = gcode.insert_in_file(base + ext, stops)
                if base + ".gcode.3mf" in files:
                    gcode.insert_in_3mf(base + ".gcode.3mf", stops)
                out["stops"] = placed
            out["slicer"] = dict(slicer.describe(), version=raw.get("slicer_version", ""))
            out["presets"] = plan.presets
            out["settings"] = plan.settings
            est = results.summary(raw, plan.density, plan.price, plan.diameter)
            est["filament"] = plan.filament_type or material or ""
            if plan.price is not None:
                est["price_per_kg"] = plan.price
            out["estimate"] = est
            if len(objs) == 1 and est.get("print_time_s") and copies:
                from .cost_tools import remember

                remember(ctx, objs[0], print_time_h=est["print_time_s"] / 3600.0 / copies,
                         filament_g=(est.get("filament_g") or 0.0) / copies or None,
                         sliced_with="%s, %s" % (slicer.name, est["filament"] or "default filament"))
            if plan.notes:
                out["notes"] = plan.notes
        shutil.copyfile(os.path.join(work, "model.3mf"), base + ".3mf")
        files.insert(0 if plan is None else 1, base + ".3mf")
        if plan is None:
            fil = printers.find_filament(material or "PLA") or printers.FILAMENTS[0]
            vol, area = _volume_area(meshes)
            height = max(s[2] for s in sizes.values())
            support = 0.0
            if supports in ("auto", "build_plate"):
                support = sum(_support_estimate(ctx, o, (0.0, 0.0, 1.0) if a.get("orientation") in (None, "as_modelled")
                                                else ups[o.Name]) for o in objs)
            price = a.get("filament_price") if a.get("filament_price") is not None else fil.price
            est = results.rough_estimate(vol, area, height, layer_height=a.get("layer_height") or 0.2,
                                         infill=a["infill"] if a.get("infill") is not None else 15.0,
                                         perimeters=a.get("walls") or 2,
                                         nozzle=a.get("nozzle") or 0.4, support_volume=support, density=fil.density,
                                         price_per_kg=price, copies=copies)
            est.update(filament=fil.key, price_per_kg=price, rough=True)
            out["slicer"] = None
            out["estimate"] = est
            out["note"] = ROUGH_NOTE
            if (a.get("slicer") or "auto") != "none":
                out["install"] = finder.not_found_message(None if (a.get("slicer") or "auto") == "auto" else a["slicer"])
        if plan is None and (a.get("pause_at") or a.get("color_change_at")):
            out["stops"] = "not inserted: there is no G-code without a slicer"
        out["files"] = [_rel(ctx, f) for f in files]
        out["objects"] = [o.Name for o in objs]
        out["copies"] = copies
        out["orientation"] = orientation
        out["bed"] = bed
        if plan is None and a.get("printer") and not volume:
            out["bed"]["note"] = ("%r is not in the printer table; the build volume was not checked"
                                  % a["printer"])
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def plan_print(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    from .dfm_tools import _resolve, build_model

    obj = _resolve(ctx, a["object"])
    if obj.TypeId in GROUP_TYPES:
        raise ToolError("%s is an assembly or a group; plan its parts one at a time" % obj.Label)
    process = a.get("process") or "FDM"
    opts: Dict[str, Any] = {"process": process, "goal": a.get("goal") or "balanced",
                            "build_direction": a.get("build_direction") or "auto",
                            "load_direction": a.get("load_direction")}
    if process == "FDM":
        material = a.get("material")
        if material and print_guide.material(material) is None:
            raise ToolError("unknown filament %r; known: %s" % (material, ", ".join(printers.filament_names())))
        opts["material"] = material or _filament_name(obj)
    entry = None
    if a.get("printer"):
        entry = printers.find_printer(a["printer"])
        if entry is None:
            raise ToolError("unknown printer %r; known printers: %s (or give build_volume)"
                            % (a["printer"], ", ".join(printers.printer_names())))
        opts["build_volume"] = [float(v) for v in entry.volume]
        opts["nozzle_diameter"] = entry.nozzle
    if a.get("build_volume") is not None:
        opts["build_volume"] = a["build_volume"]
    if a.get("nozzle_diameter") is not None:
        opts["nozzle_diameter"] = a["nozzle_diameter"]
    layers = print_guide.layer_heights(float(opts.get("nozzle_diameter") or print_guide.DEFAULT_NOZZLE))
    if process == "FDM" and not 0.1 <= float(opts.get("nozzle_diameter") or 0.4) <= 2.0:
        raise ToolError("nozzle_diameter must be between 0.1 and 2 mm")
    model = build_model(ctx, obj)
    if not model.is_mesh and not model.info.get("solids"):
        raise ToolError("%s is not a solid; check_geometry shows why" % obj.Label)
    try:
        plan = print_plan.plan(model, opts)
    except ValueError as e:
        raise ToolError(str(e))
    out: Dict[str, Any] = {"object": obj.Name, "label": obj.Label}
    out.update(plan)
    if entry is not None:
        out["printer"] = entry.name
    args = out.get("slice_arguments")
    if args is not None:
        args["objects"] = [obj.Name]
        if a.get("printer"):
            args["printer"] = a["printer"]
    if process == "FDM":
        out["settings"]["layer_height_range"] = [layers["min"], layers["max"]]
    if model.is_mesh:
        for ch in out["design_changes"]:
            ch.pop("faces", None)
            ch.pop("edges", None)
    return out


def register(reg: ToolRegistry) -> None:
    axes = ["+Z", "-Z", "+X", "-X", "+Y", "-Y"]

    @reg.tool(
        "plan_print",
        """
        Plan how to 3D print a part efficiently, for requests like "make this efficient to print", "print it
        faster / stronger / with less filament" or "get it ready for printing". Compares the print
        orientations (time, filament and support of each) and picks one for the goal; gives the slicer
        settings for the goal and material (layer height, walls, infill, supports, brim); and lists design
        changes with the faces and edges involved and what each saves: undersides that need support
        (ceilings, long bridges, horizontal holes, slopes), fillets on the bed, thin pins printed upright,
        sharp footprint corners that warp, no flat face to stand on, a part too big for the printer.
        It changes nothing: apply the design changes that keep the part's function with the modelling tools,
        run it again, then pass slice_arguments to slice_for_print.
        Returns {verdict pass|warn|fail, summary, orientation {build_direction, rotation, why}, settings,
        slice_arguments, estimate {as_modelled, planned, after_design_changes, saving}, design_changes [{id,
        kind, priority, message, change, faces, edges, tool, saves}], problems (what stops the print: fix
        first), tips, orientations}. The estimates are rough, for comparing: report them as estimates.
        """,
        {
            "object": string("Object name or label (a solid, or a mesh such as an imported STL)."),
            "goal": enum("balanced: least support and material, then time (default); fast: shortest print; "
                         "strong: layers along the load, more walls; fine: smoothest surfaces.",
                         list(print_plan.GOALS), default="balanced"),
            "process": enum("FDM (filament) or SLA (resin).", ["FDM", "SLA"], default="FDM"),
            "material": string("Filament: PLA, PETG, ABS, ASA, TPU, PA (nylon) or PC (default: the part's "
                               "material if it is one of these, else PLA)."),
            "printer": string("Printer, for its build volume and nozzle, e.g. 'Prusa MK4', 'Bambu Lab P1S', "
                              "'Elegoo Neptune 4 Plus'."),
            "nozzle_diameter": num("Nozzle diameter in mm (default 0.4).", minimum=0.1, maximum=2.0),
            "load_direction": enum("Direction of the main pulling or bending load on the part; goal strong keeps "
                                   "the layers along it (default: along the part's length).", axes),
            "build_direction": enum("auto (default): choose the orientation; or the part's direction that must "
                                    "point up.", axes + ["auto"], default="auto"),
            "build_volume": vec3("Printer build volume in mm, instead of printer"),
        },
        required=["object"],
        category="inspect",
    )
    def _plan(ctx: FreeCADContext, a: Dict[str, Any]):
        return plan_print(ctx, a)

    @reg.tool(
        "print_guidelines",
        """
        Design rules for 3D printing, to read once before modelling a part that will be printed. Returns the
        numbers for the process, material and nozzle (thinnest wall, how much larger to model holes, the gap
        between mating parts, steepest overhang, longest bridge, layer heights), the slicer settings for a
        balanced, fast, strong or fine print, and short rules by topic. Needs no document.
        """,
        {
            "process": enum("FDM (filament) or SLA (resin).", ["FDM", "SLA"], default="FDM"),
            "material": string("Filament, for its temperatures and traps: PLA, PETG, ABS, ASA, TPU, PA or PC "
                               "(default: all of them)."),
            "nozzle_diameter": num("Nozzle diameter in mm (default 0.4).", minimum=0.1, maximum=2.0),
            "topics": array({"type": "string", "enum": list(print_guide.TOPICS)},
                            "Only these topics (default: all)."),
        },
        category="inspect",
    )
    def _guidelines(ctx: FreeCADContext, a: Dict[str, Any]):
        try:
            return print_guide.guidelines(a.get("process") or "FDM", a.get("material"),
                                          float(a.get("nozzle_diameter") or print_guide.DEFAULT_NOZZLE),
                                          a.get("topics"))
        except ValueError as e:
            raise ToolError(str(e))

    @reg.tool(
        "slice_for_print",
        """
        Slice parts for 3D printing with the slicer installed on this computer (PrusaSlicer, OrcaSlicer,
        Bambu Studio, ElegooSlicer, or CuraEngine) and save printer-ready G-code (.bgcode for Prusa printers
        that use it, plus .gcode.3mf for Bambu printers) and a print-ready 3MF next to the project's files.
        Uses the slicer's own profile for the printer, e.g. 'Prusa MK4', 'Bambu Lab P1S', 'Elegoo Neptune 4
        Plus', 'Creality K1', 'Voron 2.4 300'. Returns print time, filament length, weight and cost, the
        profiles used, and the bed check (it fails when a part does not fit the printer). Run
        check_printability first and fix its errors; orientation 'auto' prints in the orientation it suggests.
        Without a slicer it still writes the 3MF and returns a rough estimate from the volume (marked rough),
        with how to install one. plan_print gives the orientation and settings that print a part efficiently.
        """,
        {
            "objects": array({"type": "string"}, "Objects to print (default: all visible solids and meshes)."),
            "printer": string("Printer to slice for, e.g. 'Prusa MK4', 'Bambu Lab X1 Carbon', or the exact name "
                              "of a slicer printer profile."),
            "material": string("Filament: PLA, PETG, ABS, ASA, TPU, PA (nylon), PC, or a filament profile name "
                               "(default: the parts' material if set, else the printer's default, usually PLA)."),
            "layer_height": num("Layer height in mm (default: the profile's, usually 0.2).", minimum=0.03,
                                maximum=1.2),
            "infill": num("Infill density in percent (default: the profile's, usually 15).", minimum=0, maximum=100),
            "supports": enum("auto: supports where needed; build_plate: only on the bed; none (default: the "
                             "profile's, usually none).", ["auto", "build_plate", "none"]),
            "walls": integer("Wall lines (perimeters) of every wall (default: the profile's, usually 2).",
                             minimum=1, maximum=20),
            "brim": num("Brim width in mm around the first layer, 0 for none (default: the profile's).",
                        minimum=0, maximum=50),
            "orientation": enum("as_modelled (default); auto: check_printability's suggested orientation; or the "
                                "part's direction that points up.", ORIENTATIONS, default="as_modelled"),
            "copies": integer("Copies of each part on the plate (default 1).", minimum=1, maximum=MAX_COPIES,
                              default=1),
            "slicer": enum("Which slicer (default auto: the first installed that has the printer's profile); "
                           "none: no slicer, rough estimate and 3MF only.", SLICER_CHOICES, default="auto"),
            "config": string("A slicer configuration in the project folder to use instead of the system "
                             "profiles: PrusaSlicer .ini (or a PrusaSlicer project .3mf), OrcaSlicer preset .json."),
            "nozzle": num("Nozzle diameter in mm (default 0.4).", minimum=0.1, maximum=2.0),
            "filament_price": num("Filament price per kg, for the cost (default: the profile's, else a typical "
                                  "price).", minimum=0),
            "path": string("Output file name, e.g. 'bracket.gcode' (default: the part's name, in the project "
                           "folder)."),
            "overwrite": boolean("Replace existing output files.", default=False),
            "timeout": num("Seconds to let the slicer run (default 600).", minimum=5, maximum=3600, default=600),
            "pause_at": array({"type": "number", "minimum": 0}, "Pause the print at these heights above the bed "
                              "(mm), e.g. to drop in nuts or magnets: it stops after the last layer below each."),
            "color_change_at": array({"type": "number", "minimum": 0}, "Change the filament at these heights (mm), "
                                     "for a second colour."),
            "pause_command": string("G-code for the pause (default: the printer profile's, else M0, PAUSE on "
                                    "Klipper)."),
        },
        category="io",
    )
    def _slice(ctx: FreeCADContext, a: Dict[str, Any]):
        return slice_for_print(ctx, a)
