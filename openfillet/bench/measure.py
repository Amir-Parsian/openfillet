"""Measure the result of a run inside FreeCAD and build the shape description the checks read.

The *result* is what a user would download: the visible top-level solids of the active document
(the same selection ``export_file`` uses), combined. Everything here imports FreeCAD lazily and
only runs in a FreeCAD-capable interpreter.
"""

from __future__ import annotations

import importlib.util
import math
import os
import re
import sys
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .checks import MESH_FILE_FORMATS, empty_description, file_format, find_parameter

MAX_FILES = 40
MAX_PROBE_BYTES = 64 * 1024 * 1024
_AXIS_TOL = 1e-6
_GROUP_TOL = 1e-4


def _r(x: float, nd: int = 6) -> float:
    v = round(float(x), nd)
    return 0.0 if v == 0 else v


def _rv(v: Any, nd: int = 6) -> List[float]:
    return [_r(v.x, nd), _r(v.y, nd), _r(v.z, nd)]


# ----------------------------------------------------------------------
# result objects and shapes
# ----------------------------------------------------------------------

def result_objects(ctx: Any) -> List[Any]:
    from ..tools.io_tools import exportable_objects
    from ..tools.registry import ToolError

    try:
        return [o for o in exportable_objects(ctx) if not o.TypeId.startswith("Mesh::")]
    except ToolError:  # no document
        return []


def global_shape(obj: Any) -> Any:
    from ..tools.fc import global_placement

    shape = obj.Shape.copy()
    try:
        shape.Placement = global_placement(obj)
    except Exception:
        pass
    return shape


def combine(shapes: Sequence[Any]) -> Any:
    import Part  # type: ignore

    if not shapes:
        return None
    return shapes[0] if len(shapes) == 1 else Part.makeCompound(list(shapes))


def _feature_errors(objs: Sequence[Any]) -> List[str]:
    from ..tools.fc import FreeCADContext

    out, seen = [], set()
    for o in objs:
        deps = [o] + list(getattr(o, "OutListRecursive", []) or [])
        for d in deps:
            if d.Name in seen:
                continue
            seen.add(d.Name)
            state = getattr(d, "State", []) or []
            if "Invalid" in state or "Error" in state:
                msg = FreeCADContext.status_message(d) or "invalid"
                out.append("feature %s (%s) is in error: %s" % (d.Name, d.Label, msg))
    return out


def tight_bbox(shape: Any) -> Any:
    """The exact bounding box (``BoundBox`` is padded around curved faces such as fillets and sweeps)."""
    fn = getattr(shape, "optimalBoundingBox", None)
    if fn is not None:
        try:
            return fn(False, False)
        except Exception:  # pragma: no cover - fall back to the approximate box
            pass
    return shape.BoundBox


def describe_shape(shape: Any, shapes: Optional[Sequence[Any]] = None) -> Dict[str, Any]:
    """Geometry part of the description: solids, validity, bbox, volume, area, cylinders.

    ``shapes`` are the separate result shapes (validated one by one); default: ``[shape]``.
    """
    desc = empty_description()
    if shape is None or shape.isNull():
        return desc
    shapes = list(shapes) if shapes else [shape]
    errors: List[str] = []
    solids = shape.Solids
    if not solids:
        errors.append("no solids (surface or wire geometry only)")
    try:
        if not shape.isValid():
            errors.append("the shape is not a valid B-rep")
    except Exception as exc:  # pragma: no cover
        errors.append("validity check failed: %s" % exc)
    for i, s in enumerate(shapes):
        try:
            s.check(True)
        except Exception as exc:
            text = " ".join(str(exc).split())[:300]
            errors.append("geometry check%s: %s" % (" of shape %d" % (i + 1) if len(shapes) > 1 else "", text))
    open_shells = sum(1 for s in shape.Shells if not s.isClosed())
    if open_shells:
        errors.append("%d open shell(s)" % open_shells)
    bb = tight_bbox(shape)
    desc.update({
        "solids": len(solids),
        "errors": errors,
        "valid": not errors,
        "bbox": {
            "min": [_r(bb.XMin), _r(bb.YMin), _r(bb.ZMin)],
            "max": [_r(bb.XMax), _r(bb.YMax), _r(bb.ZMax)],
            "size": [_r(bb.XLength), _r(bb.YLength), _r(bb.ZLength)],
        },
        "volume": _r(sum(s.Volume for s in solids), 4),
        "area": _r(shape.Area, 4),
    })
    try:
        desc["cylinders"] = cylinders(shape)
    except Exception as exc:  # pragma: no cover - keep the rest of the description
        desc["errors"].append("could not analyse cylinders: %s" % exc)
    return desc


def _canonical_axis(v: Any) -> Any:
    v = v.normalize() if hasattr(v, "normalize") else v
    for c in (v.x, v.y, v.z):
        if abs(c) > 1e-9:
            return v if c > 0 else v.negative()
    return v


def _perpendiculars(App: Any, axis: Any) -> Tuple[Any, Any]:
    ref = App.Vector(1, 0, 0) if abs(axis.x) < 0.9 else App.Vector(0, 1, 0)
    p1 = axis.cross(ref)
    p1.normalize()
    p2 = axis.cross(p1)
    p2.normalize()
    return p1, p2


def cylinders(shape: Any) -> List[Dict[str, Any]]:
    """Distinct cylinders (faces on the same axis with the same radius are merged).

    ``hole``: the surface is concave (its normal points at the axis), as in a drilled hole.
    ``through``: a hole that is open at both ends.
    """
    import FreeCAD as App  # type: ignore

    from ..tools.fc import center_of

    groups: List[Dict[str, Any]] = []
    for face in shape.Faces:
        surf = face.Surface
        if type(surf).__name__ != "Cylinder":
            continue
        axis = _canonical_axis(App.Vector(surf.Axis))
        loc = App.Vector(center_of(surf))
        point = loc.sub(App.Vector(axis).multiply(loc.dot(axis)))  # axis point closest to the origin
        u0, u1, v0, v1 = face.ParameterRange
        um, vm = (u0 + u1) / 2.0, (v0 + v1) / 2.0
        ends = [face.valueAt(um, v).sub(point).dot(axis) for v in (v0, v1)]
        p = face.valueAt(um, vm)
        n = face.normalAt(um, vm)
        d = p.sub(point)
        radial = d.sub(App.Vector(axis).multiply(d.dot(axis)))
        hole = n.dot(radial) < 0
        for g in groups:
            if (abs(g["radius"] - surf.Radius) < _GROUP_TOL and abs(abs(g["_axis"].dot(axis)) - 1) < _AXIS_TOL
                    and g["_point"].sub(point).Length < _GROUP_TOL and g["hole"] == hole):
                g["_lo"], g["_hi"] = min(g["_lo"], *ends), max(g["_hi"], *ends)
                g["faces"] += 1
                break
        else:
            groups.append({"radius": surf.Radius, "hole": hole, "faces": 1, "_axis": axis, "_point": point,
                           "_lo": min(ends), "_hi": max(ends)})
    solids = shape.Solids
    out = []
    for g in groups:
        axis, point = g["_axis"], g["_point"]
        through = None
        if g["hole"] and solids:
            through = True
            p1, p2 = _perpendiculars(App, axis)
            eps = 0.01
            for t in (g["_lo"] - eps, g["_hi"] + eps):
                base = point.add(App.Vector(axis).multiply(t))
                for k in range(4):
                    ang = k * math.pi / 2.0
                    off = App.Vector(p1).multiply(math.cos(ang)).add(App.Vector(p2).multiply(math.sin(ang)))
                    probe = base.add(off.multiply(0.9 * g["radius"]))
                    if any(s.isInside(probe, 1e-6, True) for s in solids):
                        through = False
                        break
                if not through:
                    break
        out.append({
            "radius": _r(g["radius"]),
            "axis": _rv(axis),
            "point": _rv(point.add(App.Vector(axis).multiply(g["_lo"]))),
            "length": _r(g["_hi"] - g["_lo"]),
            "hole": g["hole"],
            "through": through,
            "faces": g["faces"],
        })
    out.sort(key=lambda c: (c["radius"], c["point"]))
    return out


def describe_result(ctx: Any) -> Dict[str, Any]:
    """Description of the document's result: geometry plus PartDesign use and parameters."""
    objs = result_objects(ctx)
    shapes = [global_shape(o) for o in objs]
    desc = describe_shape(combine(shapes), shapes) if shapes else empty_description()
    desc["objects"] = [{"name": o.Name, "label": o.Label, "type": o.TypeId} for o in objs]
    if objs:
        desc["errors"] = list(desc["errors"]) + _feature_errors(objs)
        desc["valid"] = not desc["errors"]
    bodies = [o for o in objs if o.TypeId == "PartDesign::Body"]
    features = sorted({f.TypeId.split("::", 1)[1] for b in bodies for f in getattr(b, "Group", [])
                       if f.TypeId.startswith("PartDesign::")})
    desc["partdesign"] = {"bodies": len(bodies), "objects": len(objs), "features": features}
    doc = ctx.App.ActiveDocument
    desc["parameters"] = parameters(doc) if doc is not None else {}
    return desc


# ----------------------------------------------------------------------
# parameters
# ----------------------------------------------------------------------

def _sheet_cells(sheet: Any) -> List[str]:
    for name in ("getUsedCells", "getNonEmptyCells"):
        fn = getattr(sheet, name, None)
        if fn is not None:
            try:
                return list(fn())
            except Exception:
                continue
    return ["%s%d" % (col, row) for row in range(1, 200) for col in "ABCDEFGH"]  # pragma: no cover


def _plain(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if hasattr(value, "Value") and hasattr(value, "Unit"):  # Quantity
        return float(value.Value)
    return str(value)


def parameters(doc: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for sheet in doc.Objects:
        if sheet.TypeId != "Spreadsheet::Sheet":
            continue
        for cell in _sheet_cells(sheet):
            try:
                alias = sheet.getAlias(cell)
            except Exception:
                alias = None
            if not alias:
                continue
            try:
                value = _plain(sheet.get(cell))
            except Exception as exc:
                value = "<error: %s>" % exc
            out[alias] = {"value": value, "sheet": sheet.Name, "cell": cell, "content": sheet.getContents(cell)}
    return out


_UNIT_SUFFIX = re.compile(r"[\d.]\s*([A-Za-z°µ]+)\s*$")


def _new_content(old: str, value: Any) -> str:
    if isinstance(value, str):
        return value if value.startswith(("=", "'")) else "=" + value
    m = _UNIT_SUFFIX.search(old or "")
    return "=%s%s" % (repr(float(value)) if not float(value).is_integer() else int(value),
                      " " + m.group(1) if m else "")


def _set_cell(doc: Any, sheet: Any, cell: str, content: str) -> None:
    sheet.set(cell, content)
    doc.recompute()
    # FreeCAD 26 does not re-evaluate expressions that were bound to an alias before the sheet's first
    # recompute; touching the sheet's dependents makes every bound expression pick up the new value.
    for obj in getattr(sheet, "InListRecursive", None) or []:
        try:
            obj.touch()
        except Exception:  # pragma: no cover
            pass
    doc.recompute()


def probe_parameter(ctx: Any, names: Any, value: Any, checks: Sequence[Dict[str, Any]] = (),
                    checks_file: Optional[str] = None) -> Dict[str, Any]:
    """Set a spreadsheet alias, recompute, describe the result, then restore the old value.

    ``checks`` are the checks nested in the ``expression_drives`` check: its ``python`` checks run on the
    changed model, and their results go into the description's ``python`` under their index."""
    doc = ctx.App.ActiveDocument
    if doc is None:
        return {"error": "no document"}
    params = parameters(doc)
    alias = find_parameter(params, names)
    if alias is None:
        wanted = [names] if isinstance(names, str) else list(names)
        return {"error": "no spreadsheet alias %s (aliases: %s)" % (" or ".join(wanted), ", ".join(sorted(params)) or "none")}
    info = params[alias]
    sheet = doc.getObject(info["sheet"])
    cell, old = info["cell"], info["content"]
    before = ctx.invalid_objects(doc) if hasattr(ctx, "invalid_objects") else {}
    try:
        _set_cell(doc, sheet, cell, _new_content(old, value))
        desc = describe_result(ctx)
        desc["parameter"] = alias
        after = ctx.invalid_objects(doc) if hasattr(ctx, "invalid_objects") else {}
        bad = {k: v for k, v in after.items() if k not in before}
        if bad:
            desc["errors"] = list(desc["errors"]) + ["after the change: %s: %s" % kv for kv in sorted(bad.items())]
            desc["valid"] = False
        run_python_checks(ctx, checks, desc, checks_file)
        return desc
    except Exception as exc:
        return {"error": "changing %s failed: %s" % (alias, exc), "parameter": alias}
    finally:
        try:
            _set_cell(doc, sheet, cell, old)
        except Exception:  # pragma: no cover
            pass


# ----------------------------------------------------------------------
# exported files
# ----------------------------------------------------------------------

def list_files(folder: str) -> List[str]:
    out: List[str] = []
    if not folder or not os.path.isdir(folder):
        return out
    for dirpath, _dirs, names in os.walk(folder):
        for n in sorted(names):
            out.append(os.path.relpath(os.path.join(dirpath, n), folder).replace(os.sep, "/"))
    return sorted(out)[:MAX_FILES]


def describe_file(path: str) -> Dict[str, Any]:
    fmt = file_format(path)
    info: Dict[str, Any] = {"format": fmt, "bytes": os.path.getsize(path), "shape": None}
    if not info["bytes"] or info["bytes"] > MAX_PROBE_BYTES or fmt in (None, "fcstd"):
        return info
    try:
        if fmt in MESH_FILE_FORMATS:
            import Mesh  # type: ignore

            mesh = Mesh.Mesh(path)
            if not mesh.CountFacets:
                raise ValueError("no facets")
            bb = mesh.BoundBox
            solid = bool(mesh.isSolid())
            shape = empty_description()
            shape.update({
                "solids": 1 if solid else 0,
                "valid": solid,
                "errors": [] if solid else ["the mesh is not closed"],
                "bbox": {"min": [_r(bb.XMin), _r(bb.YMin), _r(bb.ZMin)], "max": [_r(bb.XMax), _r(bb.YMax), _r(bb.ZMax)],
                         "size": [_r(bb.XLength), _r(bb.YLength), _r(bb.ZLength)]},
                "volume": _r(mesh.Volume, 4),
                "area": _r(mesh.Area, 4),
                "facets": mesh.CountFacets,
            })
            info["shape"] = shape
        else:
            import Part  # type: ignore

            shape = Part.Shape()
            shape.read(path)
            if shape.isNull():
                raise ValueError("no shape in the file")
            info["shape"] = describe_shape(shape, shape.Solids or [shape])
    except Exception as exc:
        info["error"] = " ".join(str(exc).split())[:300] or type(exc).__name__
    return info


# ----------------------------------------------------------------------
# python checks
# ----------------------------------------------------------------------

def load_checks_module(path: str) -> Any:
    name = "openfillet_bench_checks_%d" % (abs(hash(os.path.abspath(path))) % 10 ** 8)
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    sys.modules[name] = module
    return module


def run_python_check(env: Any, checks_file: str, function: str, args: Dict[str, Any]) -> Dict[str, Any]:
    try:
        fn = getattr(load_checks_module(checks_file), function)
        res = fn(env, **(args or {}))
    except Exception as exc:
        return {"ok": False, "detail": "%s raised %s: %s" % (function, type(exc).__name__, exc)}
    if isinstance(res, tuple) and len(res) == 2:
        return {"ok": bool(res[0]), "detail": str(res[1])}
    return {"ok": bool(res), "detail": "passed" if res else "failed"}


# ----------------------------------------------------------------------
# everything
# ----------------------------------------------------------------------

def run_python_checks(ctx: Any, checks: Sequence[Dict[str, Any]], desc: Dict[str, Any], checks_file: Optional[str],
                      files_dir: Optional[str] = None, text: str = "") -> None:
    """Run the ``python`` checks among ``checks`` on the document as it is now; their results go into
    ``desc["python"]`` under each check's index."""
    python_checks = [(i, c) for i, c in enumerate(checks) if c.get("type") == "python"]
    if not python_checks:
        return
    objs = result_objects(ctx)
    shapes = [global_shape(o) for o in objs]
    env = SimpleNamespace(App=ctx.App, doc=ctx.App.ActiveDocument, objects=objs, shape=combine(shapes),
                          text=text, workdir=files_dir, description=desc)
    for i, check in python_checks:
        if not checks_file or not os.path.isfile(checks_file):
            desc["python"][str(i)] = {"ok": False, "detail": "no checks.py next to the tasks folder"}
            continue
        desc["python"][str(i)] = run_python_check(env, checks_file, check["function"], check.get("args") or {})


def measure(ctx: Any, checks: Sequence[Dict[str, Any]], files_dir: Optional[str] = None, text: str = "",
            checks_file: Optional[str] = None) -> Dict[str, Any]:
    """The full description for a task's ``checks`` after a run (FreeCAD side)."""
    try:
        desc = describe_result(ctx)
    except Exception as exc:
        desc = empty_description()
        desc["errors"] = ["measuring the result failed: %s: %s" % (type(exc).__name__, exc)]
    files: Dict[str, Any] = {}
    if any(c.get("type") == "file_exported" for c in checks):
        for rel in list_files(files_dir or ""):
            try:
                files[rel] = describe_file(os.path.join(files_dir or "", rel))
            except Exception as exc:  # pragma: no cover
                files[rel] = {"format": file_format(rel), "bytes": 0, "shape": None, "error": str(exc)}
    else:
        for rel in list_files(files_dir or ""):
            files[rel] = {"format": file_format(rel), "bytes": os.path.getsize(os.path.join(files_dir or "", rel)),
                          "shape": None}
    desc["files"] = files
    for i, check in enumerate(checks):
        if check.get("type") == "expression_drives":
            desc["probes"][str(i)] = probe_parameter(ctx, check["parameter"], check["value"],
                                                     check.get("checks") or (), checks_file)
    run_python_checks(ctx, checks, desc, checks_file, files_dir, text)
    return desc
