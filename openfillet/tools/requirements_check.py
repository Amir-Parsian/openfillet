"""Checking design requirements on the real part, with the analysis tools there are.

:class:`Checker` takes the requirements once (:mod:`requirements`), builds each load case on the part as it
is now and has the existing engines answer: CalculiX through :mod:`fem_tools` and :mod:`vibration_tools`,
FreeCAD for mass and size, the manufacturing checks and the cost estimate. It only compares their numbers
with the limits. What an engine could not answer is a row "not checked" with the reason, never a pass.
"""

from __future__ import annotations

import contextlib
import copy
import re
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from . import fem_tools, studies
from . import requirements as rq
from . import variant_more as vm
from .fc import FreeCADContext, recompute_from_sheet
from .redesign import Halted
from .registry import ToolError, ToolOutput, ToolRegistry

PROPERTY = "CopilotRequirements"
STATE = "requirements"
PRINT_PROCESSES = ("FDM", "SLA")
# results the analyses keep on the part; a check puts back those that are not its own
KEPT = ("CopilotStress", "CopilotModes", "CopilotBuckling", "CopilotVibration")
NEVER_CHECKED = ("repeated loads (fatigue): run analyze_stress with fatigue",
                 "the screws, welds or glue that hold the part, and what it is fixed to",
                 "heat, corrosion, wear and slow creep under a lasting load")


# ----------------------------------------------------------------------
# where the requirements are kept
# ----------------------------------------------------------------------

def load(ctx: Any) -> Dict[str, Any]:
    doc = studies._document(ctx)
    if doc is not None and PROPERTY in (getattr(doc, "PropertiesList", None) or ()):
        return rq.parse(getattr(doc, PROPERTY, ""))
    return rq.parse((ctx.state.get(STATE) or {}).get(getattr(doc, "Name", "")))


def save(ctx: Any, store: Dict[str, Any]) -> None:
    """Into a hidden property of the document, as the simulation studies are: saved in the file, and not
    part of FreeCAD's undo steps, so undoing a change of the part never changes what it has to meet."""
    import json

    text = json.dumps(store, sort_keys=True, separators=(",", ":"))
    doc = studies._document(ctx)
    if doc is not None and hasattr(doc, "addProperty"):
        if PROPERTY not in doc.PropertiesList:
            doc.addProperty("App::PropertyString", PROPERTY, "Copilot", "Design requirements (JSON, set by OpenFillet)")
            try:
                doc.setPropertyStatus(PROPERTY, ["Hidden"])
            except Exception:  # pragma: no cover - older FreeCAD
                pass
        setattr(doc, PROPERTY, text)
        return
    ctx.state.setdefault(STATE, {})[getattr(doc, "Name", "")] = text


def part_of(ctx: FreeCADContext, store: Dict[str, Any]) -> Any:
    if not store["object"]:
        raise ToolError("the requirements name no part: pass 'object' to design_requirements")
    from .fc import final_results

    obj = ctx.get(store["object"])
    now = final_results(obj)  # a fillet or cut made from it since has taken its place
    return now[0] if len(now) == 1 else obj


def signature(store: Dict[str, Any]) -> str:
    """Equal for the same requirements: a check is out of date when they changed since."""
    import hashlib
    import json

    asked = {k: v for k, v in store.items() if k not in ("last", "history", "next", "rejected", "cases")}
    # without the faces' names and places: those follow the part, whose own changes show in its fingerprint
    asked["cases"] = [dict({k: v for k, v in c.items() if k not in ("faces", "box", "drop", "setup")},
                           setup=rq.with_faces(c["setup"], dict.fromkeys(c.get("faces") or {}, "")),
                           height=(c.get("drop") or {}).get("height_mm")) for c in store["cases"]]
    return hashlib.sha1(json.dumps(asked, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def is_stale(ctx: Any, store: Dict[str, Any]) -> bool:
    """Whether the part or the requirements have changed since the last check."""
    last = store.get("last")
    if not last:
        return False
    try:
        now = studies.fingerprint(ctx, part_of(ctx, store).Name)
    except ToolError:
        return True
    return now != last.get("fingerprint") or signature(store) != last.get("signature")


def carries(case: Dict[str, Any]) -> bool:
    """Whether a case loads the part: one that only says how it is held has no stress to check."""
    return bool(case.get("drop")) or any(case["setup"].get(k) for k in (
        "loads", "gravity", "rotation", "temperature_change", "displacements"))


# ----------------------------------------------------------------------
# faces
# ----------------------------------------------------------------------

def _xyz(v: Any) -> List[float]:
    return [round(float(c), 5) + 0.0 for c in (v.x, v.y, v.z)]


def box_of(shape: Any) -> List[List[float]]:
    bb = shape.BoundBox
    return [[round(c, 5) for c in (bb.XMin, bb.YMin, bb.ZMin)], [round(c, 5) for c in (bb.XMax, bb.YMax, bb.ZMax)]]


def describe_face(face: Any) -> Dict[str, Any]:
    """What a face looks like and where it sits, to find it again (requirements.find_face)."""
    surface = face.Surface
    kind = type(surface).__name__
    low, high = box_of(face)
    out: Dict[str, Any] = {"surface": kind, "center": _xyz(face.CenterOfMass), "area": round(float(face.Area), 5),
                           "low": low, "high": high}
    u0, u1, v0, v1 = face.ParameterRange
    um, vm_ = (u0 + u1) / 2.0, (v0 + v1) / 2.0
    if kind == "Plane":
        out["normal"] = _xyz(face.normalAt(um, vm_))
    elif getattr(surface, "Axis", None) is not None:
        from .fc import center_of

        out["axis"] = _xyz(surface.Axis)
        if hasattr(surface, "Radius"):
            out["radius"] = round(float(surface.Radius), 5)
            try:
                at, n, c = face.valueAt(um, vm_), face.normalAt(um, vm_), center_of(surface)
                out["hole"] = (at - c).dot(n) < (surface.Axis.dot(at - c) * surface.Axis.dot(n))
            except Exception:  # pragma: no cover - a surface without a normal there
                pass
    return out


def faces_of(shape: Any) -> Dict[str, Dict[str, Any]]:
    return {"Face%d" % (i + 1): describe_face(f) for i, f in enumerate(shape.Faces)}


def remember_faces(case: Dict[str, Any], shape: Any) -> None:
    """Keep what the faces of a case look like now."""
    faces = faces_of(shape)
    names = rq.setup_faces(case["setup"]) + [str(f) for f in (case.get("drop") or {}).get("impact_faces") or []]
    missing = [n for n in names if n not in faces]
    if missing:
        raise ToolError("%s: the part has no %s (it has %d faces; look them up with get_topology)"
                        % (case.get("name") or "the load case", ", ".join(missing), len(faces)))
    case["faces"] = {n: faces[n] for n in names}
    case["box"] = box_of(shape)


def now_called(case: Dict[str, Any], faces: Dict[str, Dict[str, Any]], box: Any) -> Tuple[Dict[str, str], List[str]]:
    """({name when the case was set: name now}, remarks); ToolError when a face cannot be told for certain."""
    names, remarks = {}, []
    for name, old in (case.get("faces") or {}).items():
        found, remark = rq.find_face(name, old, case["box"], faces, box)
        if found is None:
            raise ToolError(remark)
        if remark:
            remarks.append(remark)
        names[name] = found
    return names, remarks


def drop_faces(shape: Any) -> Dict[str, str]:
    """The flat faces the part can land on, those across its longest direction first."""
    faces, box = faces_of(shape), box_of(shape)
    sizes = [hi - lo for lo, hi in zip(*box)]
    out = {}
    for k in sorted(range(3), key=lambda i: -sizes[i]):
        flat = [(f["area"], n) for n, f in faces.items() if f.get("normal") and abs(f["normal"][k]) > 0.999
                and (abs(f["center"][k] - box[0][k]) < 1e-3 or abs(f["center"][k] - box[1][k]) < 1e-3)]
        if flat:
            out["on its %s end" % "XYZ"[k] if k == max(range(3), key=lambda i: sizes[i]) else "flat along %s" % "XYZ"[k]] = \
                max(flat)[1]
    return out


# ----------------------------------------------------------------------
# dimensions at the thin end of their tolerance
# ----------------------------------------------------------------------

def dimension_cells(doc: Any) -> Tuple[Any, Dict[str, Tuple[str, float, str]]]:
    """(the parameter spreadsheet, {name: (cell, value, unit)}) of the plain numbers above 0 in it: lengths, and
    numbers without a unit, which can be a length or a count."""
    from .variant_tools import _sheet, parameter_cells, unit_of

    try:
        sheet = _sheet(doc, "Params")
    except ToolError:
        sheet = None
    out: Dict[str, Tuple[str, float, str]] = {}
    for name, cell in (parameter_cells(sheet) if sheet is not None else {}).items():
        contents = (sheet.getContents(cell) or "").strip()
        unit = unit_of(contents)
        number = re.match(r"^=?\s*([-+]?[0-9.]+(?:[eE][-+]?\d+)?)", contents)
        if not number or unit not in ("", "mm", "cm", "in") or (not unit and not re.match(r"^=?\s*[-+]?[0-9.]+$", contents)):
            continue
        if float(number.group(1)) > 0:
            out[name] = (cell, float(number.group(1)), unit)
    return sheet, out


MM = {"": 1.0, "mm": 1.0, "cm": 10.0, "in": 25.4}


def cancelled(ctx: Any) -> bool:
    return studies._cancelled(ctx)


# ----------------------------------------------------------------------
# the check
# ----------------------------------------------------------------------

class Checker:
    """The requirements as they were when it was made, checked on the part as it is at each call."""

    def __init__(self, ctx: FreeCADContext, reg: ToolRegistry, store: Dict[str, Any], assumed: bool = True,
                 only: Optional[List[str]] = None, overrule: Optional[Callable[[], str]] = None) -> None:
        self.ctx, self.reg, self.store = ctx, reg, copy.deepcopy(store)
        self.obj = part_of(ctx, store)
        self.cases = [c for c in self.store["cases"] if (assumed or c["status"] != rq.PROPOSED)
                      and (not only or c["id"] in only)]
        self.only, self.assumed = only, assumed
        self.solves = 0
        self.install = ""
        self.halt = overrule or (lambda: "stopped" if cancelled(ctx) else "")
        self._thin: Dict[str, float] = {}
        self._governing: Optional[Tuple[float, Dict[str, Any], Any]] = None
        doc = ctx.active_doc()
        self.before_bad = ctx.invalid_objects(doc)

    # -- the engines -----------------------------------------------------
    def _call(self, name: str, args: Dict[str, Any], run: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
        """A tool's result as data, without an undo step or a saved study of its own."""
        from ..llm.types import ToolCall

        tool = self.reg.get(name)
        if tool is None:
            raise ToolError("the %s tool is turned off" % name)
        out = (run or tool.func)(self.ctx, self.reg.prepare(ToolCall("requirement", name, args)))
        return out.data if isinstance(out, ToolOutput) else out

    def _solve(self, args: Dict[str, Any], tool: str = "analyze_stress") -> Dict[str, Any]:
        reason = self.halt()
        if reason:
            raise Halted(reason)
        self.solves += 1
        return self._call(tool, dict(args, object=self.obj.Name, plot="none"))

    def _programs(self) -> str:
        try:
            fem_tools.find_programs(self.ctx.App)
            return ""
        except ToolError as exc:
            self.install = str(exc)
            return "needs the free programs Gmsh and CalculiX, which were not found"

    # -- a load case -----------------------------------------------------
    def _spread(self, case: Dict[str, Any]) -> Dict[str, Any]:
        """The analysis options for a weak batch of the part's material."""
        spread = case.get("spread") or {}
        if not spread:
            return {}
        em, _info = fem_tools.elastic_material(self.ctx, self.obj, {})
        strength, stiffness = float(spread.get("strength", 1.0)), float(spread.get("stiffness", 1.0))
        out = {"youngs_modulus_gpa": em.youngs_modulus_mpa / 1000.0 * stiffness}
        if em.yield_strength_mpa:
            out["yield_strength_mpa"] = em.yield_strength_mpa * strength
        else:
            for key, value in (("tensile_strength_mpa", em.tensile_strength_mpa),
                               ("compressive_strength_mpa", em.compressive_strength_mpa)):
                if value:
                    out[key] = value * strength
        return out

    @contextlib.contextmanager
    def _thinned(self, case: Dict[str, Any]) -> Iterator[str]:
        """The part with every dimension of the parameter sheet at the end of its tolerance that leaves
        less material, or a longer reach; afterwards as it was. Gives a remark on what was done."""
        if not (case.get("spread") or {}).get("tolerance"):
            yield ""
            return
        doc = self.ctx.active_doc()
        sheet, cells = dimension_cells(doc)
        cells = {name: cell for name, cell in cells.items() if cell[2]}  # one without a unit may be a count
        if not cells:
            yield "dimensions as drawn (no lengths with a unit in the parameter sheet to take to their tolerance)"
            return
        kind = (self.store["process"] or {}).get("process", "")
        before = {cell: sheet.getContents(cell) for cell, _value, _unit in cells.values()}

        def put(name: str, offset: float) -> None:
            cell, value, unit = cells[name]
            sheet.set(cell, "=%r%s" % (value + offset / MM[unit], " " + unit if unit else ""))
            recompute_from_sheet(doc, sheet)

        def sound() -> bool:
            return not [n for n in self.ctx.invalid_objects(doc) if n not in self.before_bad] and bool(self.obj.Shape.Solids)

        def state() -> Tuple[float, float]:
            shape = fem_tools.solid_of(self.obj)
            return float(shape.Volume), sum(self.reaches(shape, [case]).get(case["id"], []))

        try:
            volume, arm = state()
            for name in cells:
                if name in self._thin:
                    continue
                tol = rq.tolerance_of(cells[name][1] * MM[cells[name][2]], kind)
                put(name, -tol)
                self._thin[name] = 0.0
                if sound():
                    less, nearer = state()
                    if abs(less - volume) > 1e-6 or abs(nearer - arm) > 1e-6:
                        self._thin[name] = -tol if nearer > arm - 0.25 * tol and less < volume else tol
                sheet.set(cells[name][0], before[cells[name][0]])
                recompute_from_sheet(doc, sheet)
            used = [name for name in cells if self._thin.get(name)]
            for name in used:
                put(name, self._thin[name])
            if not sound():
                raise ToolError("the part cannot be built at the end of its tolerances")
            yield "with %s" % ", ".join("%s %+g mm" % (n, self._thin[n]) for n in used) if used else ""
        finally:
            for cell, contents in before.items():
                sheet.set(cell, contents)
            recompute_from_sheet(doc, sheet)

    def reaches(self, shape: Any, cases: Optional[List[Dict[str, Any]]] = None) -> Dict[str, List[float]]:
        """How far from the supports the forces act, by load case (requirements.reach)."""
        faces, box = faces_of(shape), box_of(shape)
        out = {}
        for case in self.cases if cases is None else cases:
            try:
                names, _remarks = now_called(case, faces, box)
            except ToolError:
                continue
            out[case["id"]] = rq.reach(rq.with_faces(case["setup"], names), faces)
        return out

    def _case_rows(self, case: Dict[str, Any], mesh: str) -> List[Dict[str, Any]]:
        group = "assumptions" if case["status"] == rq.PROPOSED else "requirements"
        if not carries(case):
            return []
        wanted = [(name, rq.case_limit(self.store, case, name)) for name in rq.CASE_LIMITS]
        rows: List[Dict[str, Any]] = []
        results: Dict[str, Any] = {}
        remarks: List[str] = []
        problem = self._programs()
        if not problem:
            try:
                with self._thinned(case) as thinned:
                    shape = fem_tools.solid_of(self.obj)
                    names, remarks = now_called(case, faces_of(shape), box_of(shape))
                    remarks = ([thinned] if thinned else []) + remarks
                    args = dict(rq.with_faces(case["setup"], names), mesh=mesh, **self._spread(case))
                    if case.get("drop"):
                        drop = case["drop"]
                        results["static"] = self._solve(
                            {"analysis": "drop", "mesh": mesh, "height_mm": drop["height_mm"],
                             "impact_faces": [names.get(f, f) for f in drop["impact_faces"]]}, "analyze_vibration")
                    else:
                        if any(limit is not None for name, limit in wanted if name != "min_buckling_factor"):
                            results["static"] = self._solve(args)
                            self._remember(case, results["static"])
                        if dict(wanted)["min_buckling_factor"] is not None:
                            args.pop("refine_faces", None)
                            results["buckling"] = self._buckling(args)
            except ToolError as exc:
                problem = str(exc)
        for name, limit in wanted:
            if limit is None:
                continue
            op, unit, title, _ = rq.LIMITS[name]
            origin = rq.ORIGIN[case["status"]]
            if case["status"] == rq.GIVEN and rq.assumed_limit(self.store, case, name):
                origin = "your load, a limit I assumed"
            found = results.get("buckling" if name == "min_buckling_factor" else "static")
            value, note = (None, "") if found is None else value_of(name, found)
            key = "%s.%s" % (case["id"], name)
            label = "%s, %s" % (title, case["name"])
            if found is not None and name == "min_buckling_factor" and value is None and found.get("nothing_buckles"):
                rows.append(rq.row(key, label, "at least %g" % limit, "nothing buckles", rq.PASS, origin, group,
                                   note=found["nothing_buckles"], case=case["id"]))
                continue
            rows.append(rq.limit_row(key, label, op, limit, value, unit, origin, group,
                                     "; ".join(x for x in [note] + remarks if x), problem or note, case=case["id"]))
        return rows

    def _buckling(self, args: Dict[str, Any]) -> Dict[str, Any]:
        try:
            out = self._solve(dict(args, analysis="buckling"))
        except ToolError as exc:
            if "may not compress" in str(exc):
                return {"nothing_buckles": "the solver found nothing in compression"}
            raise
        if out.get("lowest_buckling_factor") is None:
            out["nothing_buckles"] = "it would only buckle with the loads reversed"
        return out

    def _remember(self, case: Dict[str, Any], result: Dict[str, Any]) -> None:
        """The stress result to leave on the part: that of the tightest load case of the user."""
        if case["status"] != rq.GIVEN:
            return
        sf = value_of("min_safety_factor", result)[0]
        limit = rq.case_limit(self.store, case, "min_safety_factor") or 1.0
        tight = sf / limit if sf is not None else float("inf")
        if self._governing is None or tight < self._governing[0]:
            self._governing = (tight, result, self.ctx.state.get(fem_tools.VIEW_STATE))

    # -- everything else ---------------------------------------------------
    def _origin(self, name: str) -> str:
        return "a limit I assumed" if name in self.store["assumed_limits"] else "yours"

    def _part_rows(self, mesh: str) -> List[Dict[str, Any]]:
        from . import variant_tools

        store, limits = self.store, self.store["limits"]
        rows: List[Dict[str, Any]] = []
        if limits.get("min_frequency_hz") is not None:
            held = next((c for c in self.cases if c["status"] != rq.PROPOSED and rq.held_faces(c["setup"])), None)
            value, note, problem = None, "", self._programs()
            if held is None:
                problem = "no load case says how the part is held"
            elif not problem:
                try:
                    shape = fem_tools.solid_of(self.obj)
                    names, remarks = now_called(held, faces_of(shape), box_of(shape))
                    setup = {k: v for k, v in rq.with_faces(held["setup"], names).items()
                             if k in ("fixed_faces", "supports", "symmetry_faces", "springs")}
                    found = self._solve(dict(setup, analysis="modal", modes=1, mesh=mesh))
                    value = float(found["frequencies_hz"][0])
                    note = "; ".join(["held as in %s, carrying nothing but itself" % held["name"]] + remarks)
                except ToolError as exc:
                    problem = str(exc)
            rows.append(self._limit("min_frequency_hz", value, note, problem))
        measured: Dict[str, Any] = {}
        if limits.get("max_mass_g") is not None or store["other_limits"]:
            measured = variant_tools.measure(self.ctx, self.reg, [self.obj])
        if limits.get("max_mass_g") is not None:
            rows.append(self._limit("max_mass_g", measured.get("mass_g"), "", "the part has no material (set_material)"))
        for name, (low, high) in vm.parse_limits(store["other_limits"]).items():
            for op, limit in (("min", low), ("max", high)):
                if limit is not None:
                    unit = {"size": "mm", "volu": "mm³", "area": "mm²"}.get(name[:4], "g")
                    title = {"size": "Size along %s" % name[-1].upper(), "volu": "Volume", "area": "Surface area"}.get(name[:4], "Mass")
                    rows.append(rq.limit_row("%s.%s" % (op, name), title, op, limit, vm.quantity(measured, name), unit,
                                             "yours", "requirements"))
        if limits.get("max_cost") is not None:
            rows.append(self._cost())
        if store["process"]:
            rows.append(self._process())
        return rows

    def _limit(self, name: str, value: Optional[float], note: str, problem: str) -> Dict[str, Any]:
        op, unit, title, _ = rq.LIMITS[name]
        return rq.limit_row(name, title, op, self.store["limits"][name], value, unit, self._origin(name), "requirements",
                            note, problem)

    def _cost(self) -> Dict[str, Any]:
        terms, limit = self.store["cost"], self.store["limits"]["max_cost"]
        quantity = int(terms.get("quantity") or 1)
        value, note, problem, unit = None, "", "", str(terms.get("currency") or "")
        try:
            args: Dict[str, Any] = {"object": self.obj.Name, "quantities": [quantity], "process": terms.get("process") or "auto"}
            if unit:
                args["currency"] = unit
            found = self._call("estimate_cost", args)
            value, unit = float(found["batches"][0]["per_part"]), str(found.get("currency") or unit)
            note = "a rough estimate for %d by %s, not a quote" % (quantity, found["process"].replace("_", " "))
        except (ToolError, KeyError, IndexError) as exc:
            problem = str(exc)
        return rq.limit_row("max_cost", "Cost per part", "max", limit, value, unit, self._origin("max_cost"), "requirements",
                            note, problem)

    def _process(self) -> Dict[str, Any]:
        rules = self.store["process"]
        kind = str(rules["process"])
        tool = "check_printability" if kind in PRINT_PROCESSES else "check_manufacturability"
        needed = "no problems for %s" % rq.process_text(rules).replace("_", " ")
        try:
            found = self._call(tool, dict(rules, object=self.obj.Name))
        except ToolError as exc:
            return rq.row("process", "Can be made", needed, None, rq.UNCHECKED, "yours", "requirements", note=str(exc))
        bad = [i for i in found["issues"] if i["severity"] == "error"]
        soft = [i for i in found["issues"] if i["severity"] == "warning"]
        note = "; ".join(str(i.get("message", "")) for i in (bad or soft)[:3])
        return rq.row("process", "Can be made", needed,
                      "%d problem%s" % (len(bad), "" if len(bad) == 1 else "s") if bad else
                      "no problems, %d warning%s" % (len(soft), "" if len(soft) == 1 else "s") if soft else "no problems",
                      rq.FAIL if bad else rq.PASS, "yours", "requirements", note=note)

    # -- all of it ---------------------------------------------------------
    def sound(self) -> str:
        """"" when the part is one valid solid, else what is wrong with it."""
        from . import variant_tools

        errors, warnings = variant_tools.check(self.ctx, self.ctx.active_doc(), [self.obj], self.before_bad)
        return "; ".join(errors + warnings)

    def rows(self, mesh: str) -> List[Dict[str, Any]]:
        broken = self.sound()
        rows = [rq.row("solid", "One valid solid", "yes", "no" if broken else "yes", rq.FAIL if broken else rq.PASS,
                       "always checked", "requirements", note=broken)]
        kept = {p: getattr(self.obj, p) for p in KEPT if p in self.obj.PropertiesList}
        view = self.ctx.state.get(fem_tools.VIEW_STATE)
        self._governing = None
        try:
            for case in self.cases:
                rows += self._case_rows(case, mesh)
            if not self.only:
                rows += self._part_rows(mesh)
        finally:
            # the analyses leave their results on the part: keep that of the user's tightest case only
            for prop in KEPT:
                if prop in self.obj.PropertiesList:
                    setattr(self.obj, prop, kept.get(prop, ""))
            if self._governing is not None:
                _tight, result, view = self._governing
                fem_tools.store_result(self.obj, fem_tools.solid_of(self.obj), result)
            if view is not None:
                self.ctx.state[fem_tools.VIEW_STATE] = view
        return rows

    def report(self, rows: List[Dict[str, Any]], mesh: str, started: float) -> Dict[str, Any]:
        """The check as the tools return it and the document keeps it."""
        store = self.store
        buckling = any(r["key"].endswith("min_buckling_factor") and r["group"] == "requirements" for r in rows)
        out: Dict[str, Any] = {
            "object": self.obj.Name, "summary": rq.summary(self.obj.Label, rows),
            "requirements": rq.verdict(rows, "requirements"), "assumed_cases": rq.verdict(rows, "assumptions"),
            "rows": [{k: v for k, v in r.items() if k not in ("value", "limit", "op", "group")} for r in rows],
            "assumptions": ["%s (%s): %s" % (c["name"], rq.ORIGIN[c["status"]], c.get("why", "")) for c in self.cases
                            if c["status"] != rq.GIVEN and c.get("why")],
            "not_checked": ["%s: %s" % (r["requirement"], r.get("note", "")) for r in rows if r["status"] == rq.UNCHECKED]
            + ([] if buckling else ["buckling of thin parts that are pushed: set min_buckling_factor"]) + list(NEVER_CHECKED),
            "mesh": mesh, "solves": self.solves, "time_s": round(time.monotonic() - started, 1),
            "note": "Estimates from idealised analyses (elastic, ideal supports), not a proof that the part is safe.",
        }
        if store["history"]:
            out["relaxed_since_set"] = ["%s: %s%s" % (h["when"], h["change"], " (%s)" % h["why"] if h.get("why") else "")
                                        for h in store["history"]]
        if self.install:
            out["install"] = self.install
        out["table"] = rq.markdown({"rows": rows})
        return out


def value_of(name: str, found: Dict[str, Any]) -> Tuple[Optional[float], str]:
    """(the number a limit is about, a remark on it) from an analysis result."""
    if name == "max_deflection_mm":
        value = (found.get("displacement") or {}).get("max_displacement_mm")
        big = any("deflects a lot" in w for w in found.get("warnings") or [])
        return value, "it bends so far that this linear analysis is only approximate" if big else ""
    if name == "min_buckling_factor":
        return found.get("lowest_buckling_factor"), ""
    safety, stress = found.get("safety") or {}, found.get("stress") or {}
    value, notes = safety.get("safety_factor"), []
    away = safety.get("safety_factor_away_from_supports")
    if away is not None and value is not None:
        notes.append("taken away from the ideal clamp; %g right at it" % value)
        value = away
    corner = (stress.get("away_from_supports") or {}).get("at_sharp_corner") if away is not None else stress.get("at_sharp_corner")
    if corner:
        notes.append("the peak is at the sharp corner between %s and %s, so this number depends on the mesh: give it "
                     "the fillet it will have" % (corner[0], corner[1]))
    if value is None:
        notes.append(str(safety.get("note") or "no safety factor"))
    return value, "; ".join(notes)
