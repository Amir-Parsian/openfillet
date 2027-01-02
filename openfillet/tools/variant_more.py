"""More for run_variants: grids of two parameters, value lists, tables from CSV files, limits each
variant must meet, the best variant, a comparison with the original model, result reports, and goal
seek (the value of one parameter that gives a wanted mass, volume, area or size).

Plain Python, tested without FreeCAD; variant_tools calls it.
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import variant_features as vf
from .registry import ToolError

QUANTITIES = ("mass_g", "volume_mm3", "area_mm2", "size_x", "size_y", "size_z")
MAX_GOAL_STEPS = 30


def quantity(row: Dict[str, Any], name: str) -> Optional[float]:
    """A measured quantity of a result row: mass_g, volume_mm3, area_mm2 or size_x/y/z."""
    if name.startswith("size_"):
        size = row.get("size")
        if not size:
            return None
        return float(size["xyz".index(name[-1])])
    value = row.get(name)
    return None if value is None else float(value)


def check_quantity_name(name: str, what: str) -> str:
    name = str(name).strip().lower()
    if name not in QUANTITIES:
        raise ToolError("%s: %r is not measured; use %s" % (what, name, ", ".join(QUANTITIES)))
    return name


# ----------------------------------------------------------------------
# building the table
# ----------------------------------------------------------------------

def value_list(values: Sequence[Any], what: str, max_count: int) -> List[float]:
    try:
        out = [float(v) for v in values]
    except (TypeError, ValueError):
        raise ToolError("%s: values must be numbers" % what)
    if not out:
        raise ToolError("%s: values is empty" % what)
    if len(out) > max_count:
        raise ToolError("%s gives %d values; at most %d run at once" % (what, len(out), max_count))
    return out


def grid_variants(first: Tuple[str, Sequence[float], str], second: Tuple[str, Sequence[float], str],
                  fmt: Callable[[float], str], max_count: int) -> List[Tuple[str, List[Tuple[str, str]]]]:
    """Every combination of two parameters' values: (name, [(parameter, value)]) named 'a=1, b=2'."""
    p1, v1, u1 = first
    p2, v2, u2 = second
    if p1 == p2:
        raise ToolError("sweep2 must vary another parameter than sweep")
    if len(v1) * len(v2) > max_count:
        raise ToolError("the grid gives %d variants (%d x %d); at most %d run at once"
                        % (len(v1) * len(v2), len(v1), len(v2), max_count))
    rows = []
    for a in v1:
        for b in v2:
            ta, tb = fmt(a), fmt(b)
            rows.append(("%s=%s, %s=%s" % (p1, ta, p2, tb),
                         [(p1, (ta + " " + u1) if u1 else ta), (p2, (tb + " " + u2) if u2 else tb)]))
    return rows


def read_variant_csv(text: str) -> List[Tuple[str, List[Tuple[str, str]]]]:
    """A variant table from CSV: the first row names the columns, the first column the variants
    ('name' or anything), the others are parameters, or features as 'feature:Pocket' with on or off below;
    empty cells leave a parameter or feature as it is."""
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [row for row in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in row)]
    if len(rows) < 2:
        raise ToolError("the CSV file needs a header row and at least one variant")
    header = [h.strip() for h in rows[0]]
    params = header[1:]
    for p in params:
        if not p.isidentifier() and not vf.is_feature(p):
            raise ToolError("CSV column %r is not a parameter name (or 'feature:Name', with on and off below it)" % p)
    out = []
    for row in rows[1:]:
        name = row[0].strip()
        if not name:
            raise ToolError("a CSV row has no variant name in the first column")
        values = [(p, row[i + 1].strip()) for i, p in enumerate(params) if i + 1 < len(row) and row[i + 1].strip()]
        out.append((name, values))
    return out


def remove_variants(table: List[Tuple[str, Dict[str, str]]], names: Sequence[str]) -> Tuple[List[Tuple[str, Dict[str, str]]], List[str]]:
    """The table without the named variants (any case), and the names that were not in it."""
    wanted = {n.strip().lower() for n in names}
    have = {n.lower() for n, _ in table}
    missing = [n for n in names if n.strip().lower() not in have]
    return [(n, v) for n, v in table if n.lower() not in wanted], missing


# ----------------------------------------------------------------------
# judging the results
# ----------------------------------------------------------------------

_LIMIT = re.compile(r"^\s*([a-z_][a-z0-9_]*)\s*(<=|>=|<|>|=)\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*$")


def parse_limits(limits: Sequence[str]) -> Dict[str, Tuple[Optional[float], Optional[float]]]:
    """['mass_g<=50', 'size_z>=10', '20<=...'] -> {quantity: (min, max)}; '=' sets both."""
    out: Dict[str, Tuple[Optional[float], Optional[float]]] = {}
    for text in limits or []:
        m = _LIMIT.match(str(text).lower())
        if not m:
            raise ToolError("limits: %r should look like 'mass_g<=50' or 'size_z>=10'" % text)
        name = check_quantity_name(m.group(1), "limits")
        op, value = m.group(2), float(m.group(3))
        lo, hi = out.get(name, (None, None))
        if op in ("<=", "<", "="):
            hi = value if hi is None else min(hi, value)
        if op in (">=", ">", "="):
            lo = value if lo is None else max(lo, value)
        if lo is not None and hi is not None and lo > hi:
            raise ToolError("limits: no %s can be both >= %g and <= %g" % (name, lo, hi))
        out[name] = (lo, hi)
    return out


def limit_failures(row: Dict[str, Any], limits: Dict[str, Tuple[Optional[float], Optional[float]]]) -> List[str]:
    out = []
    for name, (lo, hi) in limits.items():
        v = quantity(row, name)
        if v is None:
            out.append("%s not measured" % name)
        elif lo is not None and v < lo - 1e-9:
            out.append("%s %g < %g" % (name, v, lo))
        elif hi is not None and v > hi + 1e-9:
            out.append("%s %g > %g" % (name, v, hi))
    return out


def pick_best(rows: Sequence[Dict[str, Any]], name: str, mode: str) -> Optional[Dict[str, Any]]:
    """The row with the lowest (minimize) or highest (maximize) quantity among those that built and meet
    their limits; None if no row qualifies."""
    good = [row for row in rows if row.get("ok") and row.get("within_limits", True)
            and quantity(row, name) is not None]
    if not good:
        return None
    key = (lambda row: quantity(row, name)) if mode == "minimize" else (lambda row: -quantity(row, name))  # type: ignore
    return min(good, key=key)


def changes(row: Dict[str, Any], baseline: Dict[str, Any]) -> Dict[str, float]:
    """Percent change of each quantity from the original model's."""
    out = {}
    for name in QUANTITIES:
        a, b = quantity(baseline, name), quantity(row, name)
        if a is None or b is None or abs(a) < 1e-12:
            continue
        out[name] = round(100.0 * (b - a) / a, 2)
    return out


# ----------------------------------------------------------------------
# goal seek
# ----------------------------------------------------------------------

def goal_seek(f: Callable[[float], Optional[float]], lo: float, hi: float, target: float, tol: float,
              max_steps: int = MAX_GOAL_STEPS) -> Dict[str, Any]:
    """The x in [lo, hi] where f(x) = target, by bisection (with a secant guess when it lands inside).
    f must change from below to above the target (or back) between lo and hi; f returning None means
    the model failed there. Returns value, result, steps and whether it reached ``tol``."""
    steps = []

    def ev(x):
        y = f(x)
        steps.append([round(x, 9), None if y is None else round(y, 6)])
        return y

    ya, yb = ev(lo), ev(hi)
    if ya is None or yb is None:
        raise ToolError("the model fails at %s; give a range where it builds" % (lo if ya is None else hi))
    for x, y in ((lo, ya), (hi, yb)):
        if abs(y - target) <= tol:
            return {"value": x, "result": y, "reached": True, "steps": steps}
    if (ya - target) * (yb - target) > 0:
        raise ToolError("the target %g is not between %g (at %g) and %g (at %g); widen the range"
                        % (target, ya, lo, yb, hi))
    a, b = lo, hi
    best = (lo, ya) if abs(ya - target) < abs(yb - target) else (hi, yb)
    for i in range(max_steps - 2):
        x = 0.5 * (a + b)
        if i % 2 == 0 and abs(yb - ya) > 1e-300:  # a secant step every other time, kept inside the bracket
            s = a + (target - ya) * (b - a) / (yb - ya)
            if min(a, b) < s < max(a, b):
                x = s
        y = ev(x)
        if y is None:
            raise ToolError("the model fails at %s, inside the range" % x)
        if abs(y - target) < abs(best[1] - target):
            best = (x, y)
        if abs(y - target) <= tol or abs(b - a) < 1e-6 * max(1.0, abs(a), abs(b)):
            break
        if (ya - target) * (y - target) <= 0:
            b, yb = x, y
        else:
            a, ya = x, y
    return {"value": best[0], "result": best[1], "reached": abs(best[1] - target) <= tol, "steps": steps}


# ----------------------------------------------------------------------
# reports
# ----------------------------------------------------------------------

def report_columns(rows: Sequence[Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    params: List[str] = []
    for row in rows:
        for p in row.get("values", {}):
            if p not in params:
                params.append(p)
    measured = [q for q in QUANTITIES if any(quantity(row, q) is not None for row in rows)]
    return params, measured


def _status(row: Dict[str, Any]) -> str:
    if not row.get("ok"):
        return "failed: " + "; ".join(row.get("errors", []))[:200]
    if row.get("within_limits") is False:
        return "outside limits: " + "; ".join(row.get("limit_failures", []))
    return "ok"


def report_rows(rows: Sequence[Dict[str, Any]]) -> Tuple[List[str], List[List[str]]]:
    params, measured = report_columns(rows)
    features: List[str] = []
    for row in rows:
        features.extend(f for f in row.get("features", {}) if f not in features)
    header = ["Variant"] + params + features + measured + ["Status"]
    body = []
    for row in rows:
        line = [row["variant"]] + [row.get("values", {}).get(p, "") for p in params]
        line += [row.get("features", {}).get(f, "") for f in features]
        for q in measured:
            v = quantity(row, q)
            line.append("" if v is None else "%g" % v)
        line.append(_status(row))
        body.append(line)
    return header, body


def report_csv(rows: Sequence[Dict[str, Any]]) -> str:
    header, body = report_rows(rows)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(body)
    return buf.getvalue()


def report_markdown(rows: Sequence[Dict[str, Any]], title: str = "") -> str:
    header, body = report_rows(rows)
    lines = (["# Variants: %s" % title, ""] if title else [])
    lines.append("| " + " | ".join(header) + " |")
    lines.append("|" + "|".join("---" for _ in header) + "|")
    for line in body:
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in line) + " |")
    return "\n".join(lines) + "\n"
