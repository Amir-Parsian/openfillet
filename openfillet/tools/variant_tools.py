"""Design variants (configurations): run one model through a table of parameter sets.

A variant is a name plus values for parameters of the parameter spreadsheet (set_parameters).
``run_variants`` applies each variant in turn, recomputes, checks the geometry, measures the result
and optionally exports files named after the variant, then puts the original values back. The table
is kept in the document as a spreadsheet ("Variants"): column A holds the variant names, row 1 the
parameter names, so FreeCAD users can read and edit it and a later request can re-run or extend it.
A column ``feature:Pocket`` switches a feature on or off (see variant_features).

The helpers at the top are pure Python (unit-tested without FreeCAD); FreeCAD is imported lazily.
"""

from __future__ import annotations

import math
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import variant_features as vf
from . import variant_more as vm
from .fc import FreeCADContext, r, recompute_from_sheet
from .registry import ToolError, ToolRegistry, array, boolean, enum, num, string

TABLE = "Variants"
MAX_VARIANTS = 50
MAX_COLUMNS = 200
MAX_ROWS = 500
FORMATS = ("step", "stp", "iges", "igs", "brep", "stl", "obj", "3mf", "ply", "dxf", "svg")
_UNIT = re.compile(r"^=?\s*[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?\s*([A-Za-z\u00b0\u00b5][A-Za-z0-9\u00b0\u00b5^/*]*)\s*$")


# ----------------------------------------------------------------------
# pure helpers
# ----------------------------------------------------------------------
def column(index: int) -> str:
    """Spreadsheet column letters for a 0-based index: 0 -> A, 25 -> Z, 26 -> AA."""
    if index < 0:
        raise ValueError("negative column")
    out = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def parse_assignments(items: Sequence[str], where: str) -> List[Tuple[str, str]]:
    """["width=30", "height = 20 mm"] -> [("width", "30"), ("height", "20 mm")]."""
    out: List[Tuple[str, str]] = []
    seen = set()
    for item in items:
        name, sep, value = str(item).partition("=")
        name, value = name.strip(), value.strip()
        if not sep or not value:
            raise ToolError("%s: %r must look like name=value, e.g. width=30 or 'height=20 mm'" % (where, item))
        if not name.isidentifier():
            raise ToolError("%s: parameter name %r must be a valid identifier" % (where, name))
        if name in seen:
            raise ToolError("%s sets %s twice" % (where, name))
        seen.add(name)
        out.append((name, value))
    return out


def fmt_number(value: float) -> str:
    """Short decimal text: 30.0 -> '30', 2.5 -> '2.5', no float noise."""
    text = ("%.6f" % value).rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def unit_of(contents: str) -> str:
    """The unit of a plain quantity cell such as '=10 mm' or '45 deg'; '' for numbers and expressions."""
    m = _UNIT.match((contents or "").strip())
    return m.group(1) if m else ""


def sweep_values(start: float, stop: float, count: Optional[int] = None, step: Optional[float] = None) -> List[float]:
    """Evenly spaced values from start to stop (both included), by count or by step."""
    if count is None and step is None:
        raise ToolError("sweep needs 'count' or 'step'")
    if step is not None:
        if step <= 0:
            raise ToolError("sweep step must be positive")
        span = abs(stop - start)
        n = int(math.floor(span / step + 1e-9))
        sign = 1.0 if stop >= start else -1.0
        values = [start + sign * step * i for i in range(n + 1)]
        if abs(values[-1] - stop) > 1e-9 * max(1.0, abs(stop)):
            values.append(stop)  # the end point always runs; the last interval may be shorter
    else:
        if count < 2:
            raise ToolError("sweep count must be at least 2")
        values = [start + (stop - start) * i / (count - 1) for i in range(count)]
    if len(values) > MAX_VARIANTS:
        raise ToolError("the sweep gives %d variants; at most %d run at once" % (len(values), MAX_VARIANTS))
    return [round(v, 9) for v in values]


def sweep_variants(parameter: str, values: Sequence[float], unit: str) -> List[Tuple[str, List[Tuple[str, str]]]]:
    rows = []
    for v in values:
        text = fmt_number(v)
        rows.append(("%s=%s" % (parameter, text), [(parameter, (text + " " + unit) if unit else text)]))
    return rows


def file_stem(name: str) -> str:
    """A file name for a variant that is safe on Linux, macOS and Windows."""
    stem = re.sub(r"[^A-Za-z0-9._+-]+", "_", name.replace("=", "_")).strip("._ ")
    return stem[:80] or "variant"


def unique_stems(names: Sequence[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    used = set()
    for n in names:
        stem = base = file_stem(n)
        i = 2
        while stem.lower() in used:
            stem = "%s_%d" % (base, i)
            i += 1
        used.add(stem.lower())
        out[n] = stem
    return out


def normalise_formats(formats: Sequence[str]) -> List[str]:
    out: List[str] = []
    for f in formats:
        ext = str(f).strip().lower().lstrip(".")
        if ext not in FORMATS:
            raise ToolError("unknown export format %r; use %s" % (f, ", ".join(FORMATS)))
        if ext not in out:
            out.append(ext)
    return out


def merge_table(stored: List[Tuple[str, Dict[str, str]]], new: List[Tuple[str, List[Tuple[str, str]]]]
                ) -> List[Tuple[str, Dict[str, str]]]:
    """Add new variants to the stored table; a variant with a stored name replaces the stored values
    it names (other stored values of that variant stay)."""
    table = [(n, dict(v)) for n, v in stored]
    index = {n.lower(): i for i, (n, _) in enumerate(table)}
    for name, values in new:
        i = index.get(name.lower())
        if i is None:
            index[name.lower()] = len(table)
            table.append((name, dict(values)))
        else:
            table[i][1].update(dict(values))
    return table


def table_columns(table: Sequence[Tuple[str, Dict[str, str]]], first: Sequence[str] = ()) -> List[str]:
    cols = list(first)
    for _name, values in table:
        for p in values:
            if p not in cols:
                cols.append(p)
    return cols


def cell_value(value: str) -> str:
    """Spreadsheet text for a parameter value: as written, or '=...' so the spreadsheet evaluates it."""
    value = value.strip()
    return value if value.startswith(("=", "'")) else "=" + value


def summary_line(rows: Sequence[Dict[str, Any]]) -> str:
    bad = [row["variant"] for row in rows if not row.get("ok")]
    if not bad:
        return "all %d variants passed" % len(rows)
    return "%d of %d variants failed: %s" % (len(bad), len(rows), ", ".join(bad))


# ----------------------------------------------------------------------
# FreeCAD side
# ----------------------------------------------------------------------
def _sheet(doc, label: str):
    sheet = doc.getObject(label) or (doc.getObjectsByLabel(label) or [None])[0]
    if sheet is not None and sheet.TypeId != "Spreadsheet::Sheet":
        raise ToolError("%s is not a spreadsheet" % label)
    return sheet


def _plain(contents: str) -> str:
    return contents[1:] if contents.startswith("'") else contents


def parameter_cells(sheet) -> Dict[str, str]:
    """Alias -> cell of every named cell of a parameter spreadsheet."""
    cells: Dict[str, str] = {}
    try:
        used = sheet.getUsedCells()
    except Exception:  # older FreeCAD: scan the set_parameters layout
        used = ["B%d" % i for i in range(1, MAX_ROWS)]
    for cell in used:
        try:
            alias = sheet.getAlias(cell)
        except Exception:
            alias = None
        if alias:
            cells[alias] = cell
    return cells


def read_table(doc, label: str = TABLE) -> List[Tuple[str, Dict[str, str]]]:
    sheet = _sheet(doc, label)
    if sheet is None:
        return []
    cols: List[str] = []
    for i in range(1, MAX_COLUMNS):
        name = _plain(sheet.getContents("%s1" % column(i)) or "").strip()
        if not name:
            break
        cols.append(name)
    table: List[Tuple[str, Dict[str, str]]] = []
    for row in range(2, MAX_ROWS):
        name = _plain(sheet.getContents("A%d" % row) or "").strip()
        if not name:
            break
        values = {}
        for i, p in enumerate(cols):
            v = _plain(sheet.getContents("%s%d" % (column(i + 1), row)) or "").strip()
            if v:
                values[p] = v
        table.append((name, values))
    return table


def write_table(doc, table: Sequence[Tuple[str, Dict[str, str]]], label: str = TABLE):
    sheet = _sheet(doc, label)
    old_rows, old_cols = 0, 0
    if sheet is None:
        sheet = doc.addObject("Spreadsheet::Sheet", label)
        sheet.Label = label
    else:
        old = read_table(doc, label)
        old_rows, old_cols = len(old), len(table_columns(old))
    cols = table_columns(table)
    if len(cols) + 1 > MAX_COLUMNS:
        raise ToolError("the variant table has too many parameters (%d)" % len(cols))
    sheet.set("A1", "Variant")
    for i, p in enumerate(cols):
        sheet.set("%s1" % column(i + 1), p)
    for row, (name, values) in enumerate(table, start=2):
        sheet.set("A%d" % row, "'" + name)
        for i, p in enumerate(cols):
            v = values.get(p, "")
            sheet.set("%s%d" % (column(i + 1), row), ("'" + v) if v else "")
    for row in range(len(table) + 2, old_rows + 2):  # a shorter table: clear the rest
        for i in range(max(old_cols, len(cols)) + 1):
            sheet.set("%s%d" % (column(i), row), "")
    for i in range(len(cols) + 1, old_cols + 1):
        sheet.set("%s1" % column(i), "")
    return sheet


def _parts(ctx: FreeCADContext, names: Optional[Sequence[str]]) -> List[Any]:
    from .io_tools import exportable_objects

    if names:
        return [ctx.get_shape_obj(n) for n in names]
    objs = exportable_objects(ctx)
    if not objs:
        raise ToolError("no visible solids to measure; pass 'objects'")
    return objs


def _export(ctx: FreeCADContext, objs: List[Any], folder: str, stem: str, formats: Sequence[str]) -> List[str]:
    from .io_tools import export_objects

    files = []
    for ext in formats:
        path = os.path.join(folder, "%s.%s" % (stem, ext))
        if ext in ("dxf", "svg"):
            from .io2d import export_profile

            if not os.path.isdir(folder):
                os.makedirs(folder, exist_ok=True)
            # a 1:1 top view of the first part: the outline for laser or waterjet cutting
            export_profile(ctx, path, {"source": objs[0].Name, "layer": "CUT", "tolerance": 0.01,
                                       "approximate_splines": True, "hidden_lines": False, "move_to_origin": True})
        else:
            export_objects(ctx, objs, path)
        files.append(path)
    return files


def measure(ctx: FreeCADContext, reg: ToolRegistry, objs: List[Any]) -> Dict[str, Any]:
    """Size, volume and (when every part has a material) mass of ``objs`` as they are now."""
    import FreeCAD as App  # type: ignore

    bb = App.BoundBox()
    volume = area = 0.0
    moment = App.Vector(0, 0, 0)
    for o in objs:
        shape = ctx.shape_of(o)
        if shape.isNull():
            continue
        bb.add(shape.BoundBox)
        for s in shape.Solids:
            volume += abs(s.Volume)
            area += s.Area
            moment += s.CenterOfMass * abs(s.Volume)
    out: Dict[str, Any] = {}
    if bb.isValid():
        out["size"] = [r(bb.XLength), r(bb.YLength), r(bb.ZLength)]
    out["volume_mm3"] = r(volume)
    out["area_mm2"] = r(area)
    if volume > 0:
        c = moment * (1.0 / volume)
        out["center_of_volume"] = [r(c.x), r(c.y), r(c.z)]
    tool = reg.get("mass_properties")
    if tool is not None:
        try:
            mp = tool.func(ctx, {"objects": [o.Name for o in objs]})
            total = mp.get("total", mp)
            if "mass_g" in total:
                out["mass_g"] = total["mass_g"]
        except ToolError:
            pass  # no material assigned
    return out


def check(ctx: FreeCADContext, doc, objs: List[Any], before_bad: Dict[str, str]) -> Tuple[List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []
    for name, msg in ctx.invalid_objects(doc).items():
        if name not in before_bad:
            errors.append("%s: %s" % (name, msg))
    for o in objs:
        shape = ctx.shape_of(o)
        if shape.isNull():
            errors.append("%s: no shape" % o.Name)
            continue
        try:
            shape.check(False)
        except Exception as exc:
            errors.append("%s: %s" % (o.Name, str(exc).strip()[:300]))
        if not shape.Solids:
            errors.append("%s: no solid" % o.Name)
        elif len(shape.Solids) > 1 and o.TypeId not in ("App::Part", "Assembly::AssemblyObject", "App::LinkGroup"):
            warnings.append("%s: %d separate solids" % (o.Name, len(shape.Solids)))
    return errors, warnings


def sweep_schema() -> Dict[str, Any]:
    return {"type": "object", "description": "One parameter's range; each value is a variant.",
            "properties": {"parameter": {"type": "string"}, "start": {"type": "number"}, "stop": {"type": "number"},
                           "count": {"type": "integer", "minimum": 2}, "step": num("Instead of count."),
                           "values": array({"type": "number"}, "Instead of a range."),
                           "parameter2": string("Grid: every combination with this one's values2."),
                           "values2": {"type": "array", "items": {"type": "number"}}},
            "required": ["parameter"]}


def _sweep_values(sweep: Dict[str, Any], what: str) -> List[float]:
    if sweep.get("values") is not None:
        return vm.value_list(sweep["values"], what, MAX_VARIANTS)
    if sweep.get("start") is None or sweep.get("stop") is None:
        raise ToolError("%s needs start and stop (with count or step), or values" % what)
    return sweep_values(float(sweep["start"]), float(sweep["stop"]), sweep.get("count"), sweep.get("step"))


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "run_variants",
        """
        Design variants (configurations) of a parametric model. Each sets parameters of the spreadsheet
        (set_parameters) and can switch PartDesign features off; it is recomputed, checked, measured
        (size, volume, area, mass with a material) and optionally exported to files named after it;
        the original returns. The table is kept in the sheet 'Variants': a known name is updated;
        without 'variants'/'sweep' the stored table runs again.
        """,
        {
            "variants": array({"type": "object", "properties": {
                "name": string("e.g. 'M6'."),
                "values": array({"type": "string"}, "e.g. ['width=30', 'height=20 mm']."),
                "off": array({"type": "string"}, "Features to leave out (with their patterns, fillets)."),
                "on": {"type": "array", "items": {"type": "string"}},
            }, "required": ["name"]}, "Variants to add or update."),
            "sweep": sweep_schema(),
            "table_file": string("CSV: name, parameters, feature:Name (on/off)."),
            "remove": array({"type": "string"}, "Variants to delete."),
            "limits": array({"type": "string"}, "e.g. 'mass_g<=50', 'size_z>=10' (also volume_mm3, area_mm2)."),
            "best": string("Lowest: 'mass_g' ('-mass_g': highest)."),
            "report": string("A .csv or .md file."),
            "only": array({"type": "string"}, "Run only these."),
            "objects": array({"type": "string"}, "Parts to use (default: visible solids)."),
            "export": array({"type": "string"}, "Per variant: step, stl, 3mf, dxf (top-view outline), ..."),
            "folder": string("Export folder (default 'variants'); files are replaced."),
            "apply": string("Leave this variant applied."),
            "run": boolean("false: only store it.", default=True),
            "spreadsheet": string("Parameter spreadsheet (default Params).", default="Params"),
        },
        mutates=True,
        category="edit",
    )
    def run_variants(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        params = _sheet(doc, a["spreadsheet"])
        cells = parameter_cells(params) if params is not None else {}

        def need_parameters() -> None:  # variants that only switch features do without a spreadsheet
            if params is None:
                raise ToolError("no spreadsheet %r; create the parameters with set_parameters first" % a["spreadsheet"])
            if not cells:
                raise ToolError("%s has no named parameters (aliases); add them with set_parameters" % params.Name)

        new: List[Tuple[str, List[Tuple[str, str]]]] = []
        for v in a.get("variants") or []:
            name = v["name"].strip()
            if not name:
                raise ToolError("a variant needs a name")
            where = "variant %r" % name
            new.append((name, parse_assignments(v.get("values") or [], where)
                        + vf.switches(ctx, v.get("off") or [], v.get("on") or [], where)))
        if a.get("table_file"):
            from .io_tools import resolve_path

            path = resolve_path(ctx, a["table_file"])
            if not os.path.isfile(path):
                raise ToolError("no file %s" % path)
            with open(path, encoding="utf-8-sig") as fh:
                for name, values in vm.read_variant_csv(fh.read()):
                    new.append((name, [(vf.column_for(ctx, p), vf.state(v, "variant %r, %s" % (name, p)))
                                       if vf.is_feature(p) else (p, v) for p, v in values]))
        sweep = a.get("sweep")
        if sweep:
            need_parameters()
            sweeps = []
            for key, vals in (("parameter", None), ("parameter2", "values2")):
                p = (sweep.get(key) or "").strip()
                if not p:
                    continue
                if p not in cells:
                    raise ToolError("unknown parameter %r; %s has: %s" % (p, params.Name, ", ".join(sorted(cells))))
                if vals and not sweep.get(vals):
                    raise ToolError("sweep: parameter2 needs values2")
                values = vm.value_list(sweep[vals], "sweep values2", MAX_VARIANTS) if vals else \
                    _sweep_values(sweep, "sweep")
                sweeps.append((p, values, unit_of(params.getContents(cells[p]))))
            if sweep.get("values2") and len(sweeps) < 2:
                raise ToolError("sweep: values2 needs parameter2")
            if len(sweeps) == 2:
                new.extend(vm.grid_variants(sweeps[0], sweeps[1], fmt_number, MAX_VARIANTS))
            else:
                new.extend(sweep_variants(*sweeps[0]))
        for name, values in new:
            unknown = [p for p, _ in values if p not in cells and not vf.is_feature(p)]
            if unknown:
                need_parameters()
                raise ToolError("variant %r: unknown parameter(s) %s; %s has: %s"
                                % (name, ", ".join(unknown), params.Name, ", ".join(sorted(cells))))

        limits = vm.parse_limits(a.get("limits") or [])
        best = (a.get("best") or "").strip()
        best_mode = "maximize" if best.startswith("-") else "minimize"
        best_q = vm.check_quantity_name(best.lstrip("-+"), "best") if best else ""
        stored = read_table(doc)
        removed: List[str] = []
        if a.get("remove"):
            stored, missing = vm.remove_variants(stored, a["remove"])
            if missing:
                raise ToolError("unknown variant(s) %s to remove; the table has: %s"
                                % (", ".join(missing), ", ".join(n for n, _ in read_table(doc))))
            removed = list(a["remove"])
        table = merge_table(stored, new)
        if not table and not removed:
            raise ToolError("no variants: pass 'variants' or 'sweep' (the document has no stored Variants table)")
        columns = vf.feature_columns(table)
        gone = [c for c in columns if vf.feature_of(doc, c) is None]
        if gone:  # the feature was deleted: nothing to switch any more
            table = [(n, {k: v for k, v in values.items() if k not in gone}) for n, values in table]
            columns = [c for c in columns if c not in gone]
        table = vf.fill_states(table, vf.current_states(doc, columns))
        if new or removed or gone or table != stored:
            write_table(doc, table)
        if removed and not new and not a.get("only") and not a.get("apply"):
            return {"table": TABLE, "removed": removed, "variants_stored": len(table),
                    "stored": [n for n, _ in table]}

        names = [n for n, _ in table]
        lookup = {n.lower(): n for n in names}
        if a.get("only"):
            missing = [n for n in a["only"] if n.lower() not in lookup]
            if missing:
                raise ToolError("unknown variant(s) %s; the table has: %s" % (", ".join(missing), ", ".join(names)))
            chosen = [lookup[n.lower()] for n in a["only"]]
        elif new:
            chosen = []  # the variants of this request, by their stored names
            for n, _ in new:
                if lookup[n.lower()] not in chosen:
                    chosen.append(lookup[n.lower()])
        else:
            chosen = names
        apply_name = None
        if a.get("apply"):
            apply_name = lookup.get(a["apply"].strip().lower())
            if apply_name is None:
                raise ToolError("unknown variant %r to apply; the table has: %s" % (a["apply"], ", ".join(names)))
        out: Dict[str, Any] = {"table": TABLE, "variants_stored": len(table)}
        if params is not None:
            out["spreadsheet"] = params.Name
        if gone:
            out["dropped"] = "no longer in the model, so taken out of the table: " + ", ".join(
                c[len(vf.PREFIX):] for c in gone)
        if not a["run"]:
            if apply_name is None:
                out["stored"] = names
                return out
            chosen = []
        if len(chosen) > MAX_VARIANTS:
            raise ToolError("%d variants; at most %d run at once (use 'only')" % (len(chosen), MAX_VARIANTS))

        values_of = dict(table)
        used = table_columns([(n, values_of[n]) for n in chosen + ([apply_name] if apply_name else [])])
        used_features = [c for c in used if vf.is_feature(c)]
        used = [p for p in used if not vf.is_feature(p)]
        states_of = {n: {c: vf.state(values_of[n][c], "variant %r, %s" % (n, c)) for c in used_features
                         if values_of[n].get(c)} for n in values_of}
        if used or not used_features:
            need_parameters()
        bad_cols = [p for p in used if p not in cells]
        if bad_cols:
            raise ToolError("the Variants table names parameter(s) %s that %s does not have"
                            % (", ".join(bad_cols), params.Name))
        formats = normalise_formats(a.get("export") or [])
        objs = _parts(ctx, a.get("objects"))
        folder = ""
        if formats:
            from .io_tools import resolve_path

            folder = resolve_path(ctx, a.get("folder") or "variants")
        stems = unique_stems(chosen)
        original = {p: params.getContents(cells[p]) for p in used}
        original_states = vf.current_states(doc, used_features)
        if apply_name is not None:
            wrong = vf.problems(doc, states_of[apply_name])
            if wrong:
                raise ToolError("variant %r can't be applied: %s" % (apply_name, "; ".join(wrong)))
        doc.recompute()
        before_bad = ctx.invalid_objects(doc)
        rows: List[Dict[str, Any]] = []
        baseline = measure(ctx, reg, objs) if chosen else {}

        def recompute() -> None:
            if params is not None:
                recompute_from_sheet(doc, params)
            else:
                doc.recompute()

        def apply(name: str) -> None:
            for p in used:
                v = values_of[name].get(p)
                params.set(cells[p], cell_value(v) if v else original[p])
            vf.set_states(doc, dict(original_states, **states_of[name]))
            recompute()

        try:
            for name in chosen:
                states = states_of[name]
                row: Dict[str, Any] = {"variant": name, "values": vf.parameters_only(values_of[name])}
                if states:
                    row["features"] = vf.labels(doc, states)
                try:
                    wrong = vf.problems(doc, states)
                    if wrong:
                        raise ToolError("; ".join(wrong))
                    apply(name)
                    errors, warnings = check(ctx, doc, objs, before_bad)
                    errors = vf.explain(doc, errors, states)
                    if not (errors and vf.OFF in states.values()):  # a Body keeps its old shape then
                        row.update(measure(ctx, reg, objs))
                    if warnings:
                        row["warnings"] = warnings
                    if errors:
                        row["errors"] = errors
                    elif formats:
                        row["files"] = _export(ctx, objs, folder, stems[name], formats)
                except ToolError as exc:
                    row["errors"] = row.get("errors", []) + [str(exc)]
                except Exception as exc:
                    row["errors"] = row.get("errors", []) + ["%s: %s" % (type(exc).__name__, exc)]
                row["ok"] = not row.get("errors")
                if row["ok"] and limits:
                    failures = vm.limit_failures(row, limits)
                    row["within_limits"] = not failures
                    if failures:
                        row["limit_failures"] = failures
                if row["ok"] and baseline:
                    row["change_percent"] = vm.changes(row, baseline)
                rows.append(row)
        finally:
            for p in used:
                params.set(cells[p], original[p])
            vf.set_states(doc, original_states)
            recompute()
            if apply_name is not None:
                apply(apply_name)
        if apply_name is not None:
            bad = {k: v for k, v in ctx.invalid_objects(doc).items() if k not in before_bad}
            if bad:
                raise ToolError("variant %r makes the model invalid (%s); nothing was applied"
                                % (apply_name, "; ".join(vf.explain(doc, ["%s: %s" % kv for kv in bad.items()],
                                                               states_of[apply_name]))))
            out["applied"] = apply_name
        else:
            out["restored"] = True
        if removed:
            out["removed"] = removed
        if rows:
            out["summary"] = summary_line(rows)
            if limits:
                outside = [row["variant"] for row in rows if row.get("within_limits") is False]
                out["limits"] = ("all variants that built are within the limits" if not outside else
                                 "%d outside the limits: %s" % (len(outside), ", ".join(outside)))
            out["original"] = baseline
            out["variants"] = rows
            if best:
                pick = vm.pick_best(rows, best_q, best_mode)
                features = {"features": pick["features"]} if pick and pick.get("features") else {}
                out["best"] = ({"variant": pick["variant"], best_q: vm.quantity(pick, best_q), "values": pick["values"],
                                **features}
                               if pick else "no variant builds and meets the limits")
            if not any("mass_g" in row for row in rows):
                out["note"] = "no mass: assign a material with set_material"
            if a.get("report"):
                out["report"] = _write_report(ctx, a["report"], rows, doc.Label)
        if folder:
            out["folder"] = folder
        return out

    @reg.tool(
        "goal_seek",
        """
        Find the value of one parameter of the parameter spreadsheet (between start and stop) that
        makes a measured quantity hit a target: the wall thickness for a mass of 40 g, the length
        for a volume. Recomputes for each try; the original value is put back.
        """,
        {
            "parameter": string("Parameter name."),
            "start": num("Low end of the range."),
            "stop": num("High end."),
            "quantity": enum("What to hit.", list(vm.QUANTITIES)),
            "target": num("The wanted value (g, mm^3, mm^2 or mm)."),
            "tolerance": num("Accepted difference (default 0.1 % of the target).", minimum=0),
            "objects": array({"type": "string"}, "Parts to measure (default: visible solids)."),
            "spreadsheet": string("Parameter spreadsheet (default Params).", default="Params"),
        },
        required=["parameter", "start", "stop", "quantity", "target"],
        mutates=True,
        category="edit",
    )
    def goal_seek(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        params = _sheet(doc, a["spreadsheet"])
        if params is None:
            raise ToolError("no spreadsheet %r; create the parameters with set_parameters first" % a["spreadsheet"])
        return _goal(ctx, reg, a, doc, params, parameter_cells(params))


def _write_report(ctx: FreeCADContext, target: str, rows: List[Dict[str, Any]], title: str) -> str:
    from .io_tools import resolve_path

    path = resolve_path(ctx, target)
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".csv", ".md", ".markdown"):
        raise ToolError("write the report to a .csv or .md file")
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    text = vm.report_csv(rows) if ext == ".csv" else vm.report_markdown(rows, title)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    return path


def _goal(ctx: FreeCADContext, reg: ToolRegistry, a: Dict[str, Any], doc, params, cells) -> Dict[str, Any]:
    """Goal seek on one parameter; the original value is put back."""
    g = a
    p = g["parameter"].strip()
    if p not in cells:
        raise ToolError("unknown parameter %r; %s has: %s" % (p, params.Name, ", ".join(sorted(cells))))
    q = vm.check_quantity_name(g["quantity"], "goal")
    target = float(g["target"])
    tol = float(g["tolerance"]) if g.get("tolerance") is not None else max(1e-9, abs(target) * 1e-3)
    objs = _parts(ctx, a.get("objects"))
    cell = cells[p]
    original = params.getContents(cell)
    unit = unit_of(original)
    doc.recompute()
    before_bad = ctx.invalid_objects(doc)

    def f(x: float):
        text = fmt_number(x)
        params.set(cell, cell_value((text + " " + unit) if unit else text))
        recompute_from_sheet(doc, params)
        errors, _warnings = check(ctx, doc, objs, before_bad)
        if errors:
            return None
        return vm.quantity(measure(ctx, reg, objs), q)

    try:
        found = vm.goal_seek(f, float(g["start"]), float(g["stop"]), target, tol)
    finally:
        params.set(cell, original)
        recompute_from_sheet(doc, params)
    value = fmt_number(found["value"])
    out: Dict[str, Any] = {"goal": {"parameter": p, "quantity": q, "target": target, "tolerance": tol,
                                    "value": value + (" " + unit if unit else ""), "result": r(found["result"], 6),
                                    "reached": found["reached"], "evaluations": len(found["steps"])},
                           "steps": found["steps"], "restored": True,
                           "next": "keep it with set_parameters, or add it as a variant with run_variants"}
    if not found["reached"]:
        out["note"] = "the closest value did not reach the tolerance (the quantity may jump with this parameter)"
    return out
