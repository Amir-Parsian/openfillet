"""Task checks, evaluated against a *shape description*.

The description is plain data built by :mod:`openfillet.bench.measure` inside FreeCAD after a run
(see :func:`empty_description` for its keys). Keeping the evaluation separate from FreeCAD means every
check can be unit-tested with a hand-written description, and a stored ``results.json`` can be
re-checked without re-running anything.

Check types
-----------

=====================  ======================================================================
``solids``             number of solids in the result: ``equals`` / ``min`` / ``max``
``valid``              the result is a valid, closed solid (as ``check_geometry``)
``bbox``               bounding box ``size`` / ``min`` / ``max`` / ``center`` within ``tol`` mm;
                       ``any_orientation`` compares the sorted sizes
``volume``, ``area``   ``value`` within ``rel`` (relative, default 0.001) or ``tol`` (absolute)
``cyl_faces``          cylinders of ``radius`` (``tol``), counted with ``count`` / ``min`` / ``max``;
                       filters: ``through``, ``hole`` (concave), ``axis`` ("x", "y", "z")
``uses_partdesign``    the result is a PartDesign Body; ``features`` lists required feature types
``parameter``          a spreadsheet alias ``name`` (or one of a list) exists, optionally with ``value``
``expression_drives``  setting ``parameter`` to ``value`` and recomputing satisfies ``checks``
                       (shape checks, and ``python`` checks run on the changed model)
``file_exported``      a file at ``path`` and/or of ``format`` was written; ``checks`` run on its content
``answer_number``      the final answer contains ``value`` (or one of a list) within ``rel`` / ``tol``
``python``             ``function`` in the suite's ``checks.py`` (run inside FreeCAD) returned true
=====================  ======================================================================

Cylinders on the same axis with the same radius count once, so a hole split into two half faces is
still one hole.
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# Check types whose result depends on the FreeCAD document beyond the plain shape description; the
# measuring step computes their data up front (keyed by the check's index).
PROBE_TYPES = ("expression_drives", "python")
# Check types allowed inside ``expression_drives`` / ``file_exported``.
SHAPE_TYPES = ("solids", "valid", "bbox", "volume", "area", "cyl_faces")
# ``expression_drives`` also takes ``python`` checks: they run on the changed model, before it is restored.
NESTED_TYPES = {"expression_drives": SHAPE_TYPES + ("python",), "file_exported": SHAPE_TYPES}
FILE_FORMATS = {
    "step": (".step", ".stp"),
    "iges": (".iges", ".igs"),
    "brep": (".brep", ".brp"),
    "stl": (".stl",),
    "obj": (".obj",),
    "3mf": (".3mf",),
    "ply": (".ply",),
    "off": (".off",),
    "fcstd": (".fcstd",),
}
MESH_FILE_FORMATS = ("stl", "obj", "3mf", "ply", "off")

DEFAULT_LENGTH_TOL = 0.01  # mm
DEFAULT_REL = 0.001
DEFAULT_ANSWER_REL = 0.01


def empty_description() -> Dict[str, Any]:
    """The shape description of an empty document (also documents every key)."""
    return {
        "objects": [],  # measured result objects: [{"name", "label", "type"}]
        "solids": 0,
        "valid": False,
        "errors": ["no result geometry: the document has no visible solid"],
        "bbox": None,  # {"min": [x, y, z], "max": [...], "size": [...]}
        "volume": 0.0,
        "area": 0.0,
        # one entry per distinct cylinder: {"radius", "axis", "point", "length", "hole", "through", "faces"}
        "cylinders": [],
        "partdesign": {"bodies": 0, "objects": 0, "features": []},
        "parameters": {},  # spreadsheet alias -> {"value": number or text, "sheet", "cell"}
        "files": {},  # path relative to the working folder -> {"format", "bytes", "shape": description or None, "error"}
        "probes": {},  # check index -> description after changing a parameter, or {"error": ...}
        "python": {},  # check index -> {"ok": bool, "detail": str}
    }


# ----------------------------------------------------------------------
# validation (used when loading tasks)
# ----------------------------------------------------------------------

def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_vec3(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 3 and all(_is_num(x) for x in v)


def _is_names(v: Any) -> bool:
    if isinstance(v, str):
        return bool(v.strip())
    return isinstance(v, list) and bool(v) and all(isinstance(x, str) and x.strip() for x in v)


def _is_value(v: Any) -> bool:
    return _is_num(v) or (isinstance(v, str) and bool(v.strip()))


def _is_numbers(v: Any) -> bool:
    return _is_num(v) or (isinstance(v, list) and bool(v) and all(_is_num(x) for x in v))


def _non_negative(v: Any) -> bool:
    return _is_num(v) and v >= 0


_KEY_TYPES: Dict[str, Tuple[Callable[[Any], bool], str]] = {
    "equals": (_is_int, "an integer"),
    "min_max_int": (_is_int, "an integer"),
    "vec3": (_is_vec3, "a list of three numbers"),
    "tol": (_non_negative, "a number >= 0"),
    "num": (_is_num, "a number"),
    "bool": (lambda v: isinstance(v, bool), "true or false"),
    "axis": (lambda v: v in ("x", "y", "z"), '"x", "y" or "z"'),
    "names": (_is_names, "a name or a list of names"),
    "value": (_is_value, "a number or a string"),
    "numbers": (_is_numbers, "a number or a list of numbers"),
    "str": (lambda v: isinstance(v, str) and bool(v.strip()), "a non-empty string"),
    "strs": (lambda v: isinstance(v, list) and all(isinstance(x, str) and x for x in v), "a list of strings"),
    "dict": (lambda v: isinstance(v, dict), "an object"),
    "format": (lambda v: isinstance(v, str) and v.lower().lstrip(".") in FILE_FORMATS,
               "one of " + ", ".join(sorted(FILE_FORMATS))),
    "checks": (lambda v: isinstance(v, list), "a list of checks"),
}

# type -> ({key: kind}, required keys, "at least one of" keys)
CHECK_SPECS: Dict[str, Tuple[Dict[str, str], Sequence[str], Sequence[str]]] = {
    "solids": ({"equals": "equals", "min": "min_max_int", "max": "min_max_int"}, (), ("equals", "min", "max")),
    "valid": ({}, (), ()),
    "bbox": ({"size": "vec3", "min": "vec3", "max": "vec3", "center": "vec3", "tol": "tol",
              "any_orientation": "bool"}, (), ("size", "min", "max", "center")),
    "volume": ({"value": "num", "rel": "tol", "tol": "tol"}, ("value",), ()),
    "area": ({"value": "num", "rel": "tol", "tol": "tol"}, ("value",), ()),
    "cyl_faces": ({"radius": "num", "tol": "tol", "count": "min_max_int", "min": "min_max_int",
                   "max": "min_max_int", "through": "bool", "hole": "bool", "axis": "axis"},
                  ("radius",), ("count", "min", "max")),
    "uses_partdesign": ({"features": "strs"}, (), ()),
    "parameter": ({"name": "names", "value": "value", "tol": "tol"}, (), ("name", "value")),
    "expression_drives": ({"parameter": "names", "value": "value", "checks": "checks"},
                          ("parameter", "value", "checks"), ()),
    "file_exported": ({"path": "str", "format": "format", "checks": "checks"}, (), ("path", "format")),
    "answer_number": ({"value": "numbers", "rel": "tol", "tol": "tol"}, ("value",), ()),
    "python": ({"function": "str", "args": "dict"}, ("function",), ()),
}
_COMMON_KEYS = ("type", "label", "note")


def validate_check(check: Any, where: str, nested: Optional[str] = None) -> List[str]:
    """Problems with one check definition (empty list if it is fine). ``nested`` is the type of the check
    this one is inside, if any."""
    if not isinstance(check, dict):
        return ["%s: a check must be an object" % where]
    kind = check.get("type")
    if kind not in CHECK_SPECS:
        return ["%s: unknown check type %r (known: %s)" % (where, kind, ", ".join(CHECK_SPECS))]
    where = "%s (%s)" % (where, kind)
    if nested and kind not in NESTED_TYPES[nested]:
        return ["%s: only %s checks can be nested in %s" % (where, ", ".join(NESTED_TYPES[nested]), nested)]
    keys, required, one_of = CHECK_SPECS[kind]
    errors = []
    for key, value in check.items():
        if key in _COMMON_KEYS:
            continue
        if key not in keys:
            errors.append("%s: unknown key %r (allowed: %s)" % (where, key, ", ".join(keys) or "none"))
            continue
        test, expected = _KEY_TYPES[keys[key]]
        if not test(value):
            errors.append("%s: %r must be %s" % (where, key, expected))
    for key in required:
        if key not in check:
            errors.append("%s: %r is required" % (where, key))
    if one_of and not any(k in check for k in one_of):
        errors.append("%s: needs at least one of %s" % (where, ", ".join(one_of)))
    if kind in ("expression_drives", "file_exported") and isinstance(check.get("checks"), list):
        if kind == "expression_drives" and not check["checks"]:
            errors.append("%s: 'checks' must not be empty" % where)
        for i, sub in enumerate(check["checks"]):
            errors += validate_check(sub, "%s.checks[%d]" % (where, i), nested=kind)
    return errors


# ----------------------------------------------------------------------
# evaluation
# ----------------------------------------------------------------------

CheckOutcome = Tuple[bool, str]


def evaluate(checks: Sequence[Dict[str, Any]], desc: Dict[str, Any], text: str = "") -> List[Dict[str, Any]]:
    """Evaluate every check; returns ``[{"type", "ok", "detail", "label"?}]`` in order."""
    results = []
    for i, check in enumerate(checks):
        ok, detail = run_check(check, desc, text, str(i))
        item: Dict[str, Any] = {"type": check.get("type"), "ok": ok, "detail": detail}
        if check.get("label"):
            item["label"] = check["label"]
        results.append(item)
    return results


def run_check(check: Dict[str, Any], desc: Dict[str, Any], text: str = "", key: str = "") -> CheckOutcome:
    fn = _CHECKS.get(check.get("type", ""))
    if fn is None:
        return False, "unknown check type %r" % check.get("type")
    try:
        ok, detail = fn(check, desc, text, key)
        return bool(ok), detail
    except Exception as exc:  # a broken description must not stop the report
        return False, "could not evaluate: %s: %s" % (type(exc).__name__, exc)


def _sub_checks(checks: Sequence[Dict[str, Any]], desc: Dict[str, Any]) -> CheckOutcome:
    # a nested python check reads its recorded result under its index in ``checks``
    results = [run_check(c, desc, key=str(i)) for i, c in enumerate(checks)]
    failed = ["%s: %s" % (c.get("type"), d) for c, (ok, d) in zip(checks, results) if not ok]
    if failed:
        return False, "; ".join(failed)
    return True, "; ".join(d for _ok, d in results)


def fmt(x: Any) -> str:
    if isinstance(x, float):
        if x == 0:
            return "0"
        return ("%.6g" % x) if abs(x) >= 1e-3 else ("%.3g" % x)
    return str(x)


def fmt_vec(v: Optional[Sequence[float]]) -> str:
    return " x ".join(fmt(float(x)) for x in v) if v else "-"


def _count_ok(n: int, check: Dict[str, Any], exact_key: str) -> Tuple[bool, str]:
    parts = []
    ok = True
    if exact_key in check:
        ok = ok and n == check[exact_key]
        parts.append("%d" % check[exact_key])
    if "min" in check:
        ok = ok and n >= check["min"]
        parts.append(">= %d" % check["min"])
    if "max" in check:
        ok = ok and n <= check["max"]
        parts.append("<= %d" % check["max"])
    return ok, " and ".join(parts)


def _close(actual: float, expected: float, rel: Optional[float], tol: Optional[float]) -> bool:
    if tol is not None and abs(actual - expected) <= tol:
        return True
    if rel is not None and abs(actual - expected) <= rel * max(abs(expected), 1e-12):
        return True
    return False


def _tolerance_text(rel: Optional[float], tol: Optional[float]) -> str:
    if tol is not None and rel is None:
        return "±%s" % fmt(float(tol))
    if rel is not None and tol is None:
        return "±%s%%" % fmt(rel * 100.0)
    return "±%s or ±%s%%" % (fmt(float(tol or 0)), fmt((rel or 0) * 100.0))


def check_solids(check, desc, text, key) -> CheckOutcome:
    n = int(desc.get("solids") or 0)
    ok, expected = _count_ok(n, check, "equals")
    detail = "%d solid%s" % (n, "" if n == 1 else "s")
    return ok, detail if ok else "%s (expected %s)" % (detail, expected)


def check_valid(check, desc, text, key) -> CheckOutcome:
    errors = list(desc.get("errors") or [])
    if desc.get("valid") and not errors and (desc.get("solids") or 0) > 0:
        return True, "valid"
    return False, "; ".join(errors) or "invalid shape"


def check_bbox(check, desc, text, key) -> CheckOutcome:
    bb = desc.get("bbox")
    if not bb:
        return False, "no geometry"
    tol = float(check.get("tol", DEFAULT_LENGTH_TOL))
    size = [float(x) for x in bb["size"]]
    problems = []
    for name in ("size", "min", "max", "center"):
        if name not in check:
            continue
        expected = [float(x) for x in check[name]]
        if name == "center":
            actual = [(a + b) / 2.0 for a, b in zip(bb["min"], bb["max"])]
        else:
            actual = [float(x) for x in bb[name]]
        if name == "size" and check.get("any_orientation"):
            actual, expected = sorted(actual), sorted(expected)
        if any(abs(a - e) > tol for a, e in zip(actual, expected)):
            problems.append("%s %s (expected %s ±%s)" % (name, fmt_vec(actual), fmt_vec(expected), fmt(tol)))
    if problems:
        return False, "; ".join(problems)
    return True, "size %s" % fmt_vec(size)


def _value_check(prop: str):
    def check(check, desc, text, key) -> CheckOutcome:
        actual = float(desc.get(prop) or 0.0)
        expected = float(check["value"])
        rel = check.get("rel")
        tol = check.get("tol")
        if rel is None and tol is None:
            rel = DEFAULT_REL
        ok = _close(actual, expected, rel, tol)
        detail = "%s %s" % (prop, fmt(actual))
        return ok, detail if ok else "%s (expected %s %s)" % (detail, fmt(expected), _tolerance_text(rel, tol))

    return check


def _axis_letter(axis: Sequence[float]) -> Optional[str]:
    for i, letter in enumerate("xyz"):
        if abs(abs(axis[i]) - 1.0) < 1e-6:
            return letter
    return None


def cylinder_label(c: Dict[str, Any]) -> str:
    kind = "hole" if c.get("hole") else "boss"
    if c.get("hole") and c.get("through"):
        kind = "through hole"
    axis = _axis_letter(c.get("axis") or (0, 0, 0)) or fmt_vec(c.get("axis"))
    return "r=%s %s along %s" % (fmt(float(c.get("radius", 0))), kind, axis)


def check_cyl_faces(check, desc, text, key) -> CheckOutcome:
    radius = float(check["radius"])
    tol = float(check.get("tol", DEFAULT_LENGTH_TOL))
    cylinders = desc.get("cylinders") or []
    matches = []
    for c in cylinders:
        if abs(float(c.get("radius", 0)) - radius) > tol:
            continue
        if "hole" in check and bool(c.get("hole")) != check["hole"]:
            continue
        if "through" in check and bool(c.get("through")) != check["through"]:
            continue
        if "axis" in check and _axis_letter(c.get("axis") or (0, 0, 0)) != check["axis"]:
            continue
        matches.append(c)
    ok, expected = _count_ok(len(matches), check, "count")
    what = "r=%s" % fmt(radius)
    for name in ("through", "hole"):
        if name in check:
            what += " %s%s" % ("" if check[name] else "not ", "through" if name == "through" else "hole")
    if "axis" in check:
        what += " along %s" % check["axis"]
    detail = "%d cylinder%s %s" % (len(matches), "" if len(matches) == 1 else "s", what)
    if ok:
        return True, detail
    found = {}
    for c in cylinders:
        label = cylinder_label(c)
        found[label] = found.get(label, 0) + 1
    listing = ", ".join("%s x%d" % kv for kv in sorted(found.items())) or "none"
    return False, "%s (expected %s); cylinders found: %s" % (detail, expected, listing)


def check_uses_partdesign(check, desc, text, key) -> CheckOutcome:
    pd = desc.get("partdesign") or {}
    bodies, objects = int(pd.get("bodies") or 0), int(pd.get("objects") or 0)
    if bodies == 0:
        return False, "the result is not a PartDesign Body (result objects: %s)" % (
            ", ".join(o.get("type", "?") for o in desc.get("objects") or []) or "none")
    if bodies < objects:
        return False, "only %d of %d result objects are PartDesign Bodies" % (bodies, objects)
    features = list(pd.get("features") or [])
    missing = [f for f in check.get("features", []) if f not in features]
    if missing:
        return False, "the Body has no %s feature (features: %s)" % (", ".join(missing), ", ".join(features) or "none")
    return True, "PartDesign Body with %s" % (", ".join(features) or "no features")


def _names(value: Any) -> List[str]:
    return [value] if isinstance(value, str) else list(value)


def find_parameter(params: Dict[str, Any], names: Any) -> Optional[str]:
    """The alias in ``params`` matching one of ``names`` (exact first, then ignoring case and '_')."""
    wanted = _names(names)
    for n in wanted:
        if n in params:
            return n

    def norm(s: str) -> str:
        return s.lower().replace("_", "")

    folded = {norm(k): k for k in params}
    for n in wanted:
        if norm(n) in folded:
            return folded[norm(n)]
    return None


def _value_matches(actual: Any, expected: Any, tol: float) -> bool:
    if _is_num(expected):
        try:
            return abs(float(actual) - float(expected)) <= tol
        except (TypeError, ValueError):
            return False
    return str(actual).strip() == str(expected).strip()


def check_parameter(check, desc, text, key) -> CheckOutcome:
    params = desc.get("parameters") or {}
    tol = float(check.get("tol", 0.001))
    if "name" in check:
        alias = find_parameter(params, check["name"])
        if alias is None:
            return False, "no spreadsheet alias %s (aliases: %s)" % (
                " or ".join(_names(check["name"])), ", ".join(sorted(params)) or "none")
        value = (params[alias] or {}).get("value")
        if "value" in check and not _value_matches(value, check["value"], tol):
            return False, "%s = %s (expected %s)" % (alias, fmt(value), fmt(check["value"]))
        return True, "%s = %s" % (alias, fmt(value))
    for alias, info in sorted(params.items()):
        if _value_matches((info or {}).get("value"), check["value"], tol):
            return True, "%s = %s" % (alias, fmt((info or {}).get("value")))
    return False, "no spreadsheet alias has the value %s (aliases: %s)" % (
        fmt(check["value"]), ", ".join("%s=%s" % (k, fmt((v or {}).get("value"))) for k, v in sorted(params.items())) or "none")


def check_expression_drives(check, desc, text, key) -> CheckOutcome:
    probe = (desc.get("probes") or {}).get(key)
    if probe is None:
        return False, "not measured"
    if probe.get("error"):
        return False, probe["error"]
    ok, detail = _sub_checks(check["checks"], probe)
    prefix = "with %s = %s: " % (probe.get("parameter", "?"), fmt(check["value"]))
    return ok, prefix + detail


def file_format(path: str) -> Optional[str]:
    ext = "." + path.rsplit(".", 1)[-1].lower() if "." in path else ""
    for name, exts in FILE_FORMATS.items():
        if ext in exts:
            return name
    return None


def _norm_path(p: str) -> str:
    p = p.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    return p.lower()


def check_file_exported(check, desc, text, key) -> CheckOutcome:
    files = desc.get("files") or {}
    want_fmt = check.get("format", "").lower().lstrip(".") or None
    candidates = []
    for path, info in sorted(files.items()):
        if "path" in check and _norm_path(path) != _norm_path(check["path"]):
            continue
        if want_fmt and (info or {}).get("format") != want_fmt:
            continue
        candidates.append((path, info or {}))
    what = " ".join(x for x in (check.get("path"), "(%s)" % want_fmt if want_fmt else "") if x)
    if not candidates:
        return False, "no file %s was written (files: %s)" % (what, ", ".join(sorted(files)) or "none")
    failures = []
    for path, info in candidates:
        if not info.get("bytes"):
            failures.append("%s is empty" % path)
            continue
        if info.get("error"):
            failures.append("%s could not be read: %s" % (path, info["error"]))
            continue
        if check.get("checks"):
            shape = info.get("shape")
            if shape is None:
                failures.append("%s was not measured" % path)
                continue
            ok, detail = _sub_checks(check["checks"], shape)
            if not ok:
                failures.append("%s: %s" % (path, detail))
                continue
            return True, "%s (%d bytes): %s" % (path, info["bytes"], detail)
        return True, "%s (%d bytes)" % (path, info["bytes"])
    return False, "; ".join(failures)


# A number with optional sign, thousands separators (",", narrow or plain no-break space), decimals and
# exponent. Ordinary spaces are not separators: "4 holes 5 mm" must stay two numbers.
_NUMBER = re.compile(
    r"(?<![\w.])[-−]?(?:\d{1,3}(?:[,  ]\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?(?![\d])"
)


def extract_numbers(text: str) -> List[float]:
    """Every number in ``text`` ("23,528.76 mm³" -> 23528.76; "1.2e3" -> 1200)."""
    out = []
    for m in _NUMBER.finditer(text or ""):
        s = m.group(0).replace("−", "-")
        for sep in (",", " ", " "):
            s = s.replace(sep, "")
        try:
            out.append(float(s))
        except ValueError:
            continue
    return out


def check_answer_number(check, desc, text, key) -> CheckOutcome:
    expected = _names_num(check["value"])
    rel = check.get("rel")
    tol = check.get("tol")
    if rel is None and tol is None:
        rel = DEFAULT_ANSWER_REL
    numbers = extract_numbers(text)
    for n in numbers:
        for e in expected:
            if _close(n, e, rel, tol):
                return True, "answer contains %s" % fmt(n)
    shown = ", ".join(fmt(n) for n in numbers[:12]) or "no numbers"
    return False, "expected %s %s in the answer; found %s" % (
        " or ".join(fmt(float(e)) for e in expected), _tolerance_text(rel, tol), shown)


def _names_num(v: Any) -> List[float]:
    return [float(v)] if _is_num(v) else [float(x) for x in v]


def check_python(check, desc, text, key) -> CheckOutcome:
    res = (desc.get("python") or {}).get(key)
    if res is None:
        return False, "not run"
    return bool(res.get("ok")), res.get("detail") or ("passed" if res.get("ok") else "failed")


_CHECKS: Dict[str, Callable[[Dict[str, Any], Dict[str, Any], str, str], CheckOutcome]] = {
    "solids": check_solids,
    "valid": check_valid,
    "bbox": check_bbox,
    "volume": _value_check("volume"),
    "area": _value_check("area"),
    "cyl_faces": check_cyl_faces,
    "uses_partdesign": check_uses_partdesign,
    "parameter": check_parameter,
    "expression_drives": check_expression_drives,
    "file_exported": check_file_exported,
    "answer_number": check_answer_number,
    "python": check_python,
}
assert set(_CHECKS) == set(CHECK_SPECS)
