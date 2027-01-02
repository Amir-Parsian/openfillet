"""improve_design: change a part until it meets its requirements (:mod:`redesign`), on the real model.

The requirements are read once, before the first trial, and never written. Two more things keep a pass
honest: a trial that shortens the lever of a load, or the face a pressure acts on, is thrown out, because the
part would then no longer do the same job; and the result is checked again on a finer mesh. Each
improvement that is kept is an undo step of its own.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import feature_tools, fem_tools
from . import redesign as rd
from . import requirements as rq
from . import requirements_check as rc
from .fc import TRANSACTION_PREFIX, FreeCADContext, _undo_names, recompute_from_sheet
from .registry import ToolError, ToolOutput, ToolRegistry, array, boolean, enum, integer, num, object_schema, string
from .requirements_tools import keep_last, ready

NAME = "improve_design"
DEFAULT_TRIALS = 20
DEFAULT_MINUTES = 20.0
LOW, HIGH = 0.5, 2.5  # the range of a dimension nobody gave one for, as multiples of what it is now
SHORTER = 0.05  # how much of its lever a load may lose before the part counts as another one
FINER = {"coarse": "medium", "medium": "fine", "fine": "fine"}


class Model:
    """The dimensions and features the loop may change, set on the real document."""

    def __init__(self, ctx: FreeCADContext, parameters: List[Dict[str, Any]], switches: List[str]) -> None:
        self.ctx, self.doc = ctx, ctx.active_doc()
        self.sheet, self.cells = rc.dimension_cells(self.doc)
        self.setters: Dict[str, Callable[[float], None]] = {}
        self.ranges_assumed: List[str] = []
        self.variables = [self._variable(p) for p in parameters]
        self.features: Dict[str, Any] = {}
        for ref in switches:
            feature = ctx.get(ref)
            if not feature_tools.can_suppress(feature):
                raise ToolError("switch_on: %s cannot be switched off and on (only PartDesign features can)" % feature.Label)
            if not feature.Suppressed:
                raise ToolError("switch_on: %s is on already. Model the feature, switch it off with suppress_feature, and "
                                "offer it here" % feature.Label)
            self.features[feature.Name] = feature
        names = [v.name for v in self.variables]
        if len(set(names)) < len(names):
            raise ToolError("parameters: each one once")
        if not self.variables and not self.features:
            raise ToolError("nothing to change: pass 'parameters' (the dimensions that are free to change) or 'switch_on'")
        self.start = {v.name: v.value for v in self.variables}

    def _variable(self, item: Dict[str, Any]) -> rd.Variable:
        name = str(item["name"]).strip()
        unit = "mm"
        if name in self.cells:
            cell, value, unit_ = self.cells[name]
            factor = rc.MM[unit_]
            tail = " " + unit_ if unit_ else ""
            value *= factor

            def put(x: float) -> None:
                self.sheet.set(cell, "=%r%s" % (round(x / factor, 9), tail))

        elif "." in name:
            from .property_edit import set_property

            ref, path = name.split(".", 1)
            obj = self.ctx.get(ref)
            current = getattr(obj, path, None)
            number = getattr(current, "Value", current)
            if isinstance(number, bool) or not isinstance(number, (int, float)):
                raise ToolError("parameters: %s is not a dimension" % name)
            if [e for e in getattr(obj, "ExpressionEngine", []) or [] if str(e[0]).lstrip(".") == path]:
                raise ToolError("parameters: %s follows an expression; name the parameter it comes from" % name)
            value = float(number)
            if hasattr(current, "Unit") and "deg" in str(current.getUserPreferred()[2] if hasattr(current, "getUserPreferred") else ""):
                unit = "deg"

            def put(x: float) -> None:
                set_property(self.ctx, obj, path, "%r %s" % (round(x, 9), unit))

        else:
            raise ToolError("parameters: there is no dimension %r in the parameter spreadsheet (%s); another one is "
                            "written Object.Property, e.g. Pad.Length" % (name, ", ".join(self.cells) or "none"))
        if value <= 0:
            raise ToolError("parameters: %s is %g; only dimensions above 0 can be changed" % (name, value))
        low, high = item.get("min"), item.get("max")
        if low is None or high is None:
            self.ranges_assumed.append(name)
        step = float(item.get("step") or (0.1 if value >= 1.0 else 0.01))
        low = float(low) if low is not None else min(value, max(LOW * value, step))
        high = float(high) if high is not None else HIGH * value
        if not 0 < low <= value <= high or low >= high:
            raise ToolError("parameters: %s needs 0 < min <= %g (what it is now) <= max" % (name, value))
        self.setters[name] = put
        return rd.Variable(name, value, low, high, step, unit)

    def put(self, values: Dict[str, float], on: Tuple[str, ...]) -> None:
        for name, x in values.items():
            self.setters[name](x)
        for name, feature in self.features.items():
            if bool(feature.Suppressed) != (name not in on):
                feature.Suppressed = name not in on
        if self.sheet is not None:
            recompute_from_sheet(self.doc, self.sheet)
        else:
            self.doc.recompute()


class Redesign:
    def __init__(self, ctx: FreeCADContext, reg: ToolRegistry, a: Dict[str, Any]) -> None:
        self.ctx, self.started = ctx, time.monotonic()
        self.store = ready(ctx)
        self.asked = rc.signature(self.store)
        self.deadline = self.started + 60.0 * float(a.get("time_limit_min") or DEFAULT_MINUTES)
        self.checker = rc.Checker(ctx, reg, self.store, assumed=a.get("assumed_cases") is not False, overrule=self.halt)
        self.model = Model(ctx, a.get("parameters") or [], a.get("switch_on") or [])
        self.mesh = a.get("mesh") or "coarse"
        self.a, self.doc = a, ctx.active_doc()
        self.levers, self.pressed = self._job()
        self.steps = 0

    def halt(self) -> str:
        return "stopped" if rc.cancelled(self.ctx) else "time limit" if time.monotonic() > self.deadline else ""

    # -- the job must stay the same ----------------------------------------
    def _job(self) -> Tuple[Dict[str, List[float]], Dict[str, float]]:
        """(the levers of every load case, the area every pressure acts on) of the part as it is."""
        shape = fem_tools.solid_of(self.checker.obj)
        faces, box = rc.faces_of(shape), rc.box_of(shape)
        pressed = {}
        for case in self.checker.cases:
            names, _remarks = rc.now_called(case, faces, box)
            area = sum(faces[f]["area"] for load in rq.with_faces(case["setup"], names).get("loads") or []
                       if load.get("pressure") is not None for f in load["faces"])
            if area:
                pressed[case["id"]] = area
        return self.checker.reaches(shape), pressed

    def _another_job(self) -> str:
        levers, pressed = self._job()
        size = self.checker.obj.Shape.BoundBox.DiagonalLength
        for cid, before in self.levers.items():
            now = levers.get(cid, [])
            if len(now) != len(before):
                return "a face of load case %s is gone" % cid
            for a, b in zip(before, now):
                if a - b > max(SHORTER * a, 0.01 * size):
                    return "the load of %s would act %.3g mm from the supports instead of %.3g mm: that makes the job easier, " \
                           "not the part stronger" % (cid, b, a)
        for cid, area in self.pressed.items():
            if pressed.get(cid, 0.0) < (1.0 - SHORTER) * area:
                return "the pressure of %s would act on a smaller face: that makes the job easier, not the part stronger" % cid
        return ""

    # -- trials ------------------------------------------------------------
    def evaluate(self, values: Dict[str, float], on: Tuple[str, ...], fine: bool) -> rd.Trial:
        trial = rd.Trial(values, on)
        try:
            self.model.put(values, on)
            trial.error = self.checker.sound() or self._another_job()
            if not trial.error:
                trial.rows = self.checker.rows(FINER[self.mesh] if fine else self.mesh)
                trial.mass = self._mass()
        except ToolError as exc:
            trial.error = str(exc)
        return trial

    def _mass(self) -> Optional[float]:
        from .variant_tools import measure

        found = measure(self.ctx, self.checker.reg, [self.checker.obj])
        return found.get("mass_g") or (found.get("volume_mm3") or 0.0) / 1000.0 or None

    def keep(self, trial: rd.Trial) -> None:
        """Make a trial an undo step of its own; the trials between it and the last one leave no trace."""
        self.doc.abortTransaction()
        self.steps += 1
        name = "%s%s (step %d)" % (TRANSACTION_PREFIX, NAME, self.steps)
        self.doc.openTransaction(name)
        self.model.put(trial.values, trial.on)
        self.doc.openTransaction(TRANSACTION_PREFIX + NAME)  # commits the step
        names = _undo_names(self.doc)
        if names is None or (names and names[0] == name):
            self.ctx.turn_transactions.append((self.doc.Name, name))
            self.ctx._prepared.append((self.doc.Name, name))  # a tool that fails undoes its steps
            self.ctx.redo_turns = []

    def run(self) -> Dict[str, Any]:
        a, variables = self.a, self.model.variables
        unchecked: List[str] = []

        def evaluate(values: Dict[str, float], on: Tuple[str, ...], fine: bool) -> rd.Trial:
            trial = self.evaluate(values, on, fine)
            if not unchecked and not self.seen:
                self.seen = True
                unchecked.extend("%s (%s)" % (r["requirement"], r.get("note", "")) for r in trial.rows if r["status"] == rq.UNCHECKED)
                if trial.error:
                    raise ToolError("the part as it is cannot be checked: %s" % trial.error)
                if unchecked:
                    raise ToolError("not every requirement can be checked, so the part cannot be improved towards them: %s.%s" % (
                        "; ".join(unchecked), " " + self.checker.install if self.checker.install else ""))
            return trial

        self.seen = False
        try:
            out = rd.improve(variables, evaluate, list(self.model.features), int(a.get("max_trials") or DEFAULT_TRIALS),
                             bool(a.get("lighten")), True, self.keep, self.halt)
        except rd.Halted as exc:
            raise ToolError("%s before the part was checked once; nothing was changed" % str(exc))
        self.doc.abortTransaction()
        self.doc.openTransaction(TRANSACTION_PREFIX + NAME)
        self.model.put(out.best.values, out.best.on)
        if rc.signature(rc.load(self.ctx)) != self.asked:  # cannot happen: nothing here writes them
            raise ToolError("the requirements changed while the part was being improved; nothing was kept")
        return self._report(out)

    def _report(self, out: rd.Outcome) -> Dict[str, Any]:
        best, variables = out.best, self.model.variables
        rows = best.fine_rows or best.rows
        mesh = FINER[self.mesh] if best.fine_rows else self.mesh
        result = self.checker.report(rows, mesh, self.started)
        changes = ["%s → %g%s" % (v.text(v.value), round(best.values[v.name], 6), " " + v.unit if v.unit else "")
                   for v in variables if abs(best.values[v.name] - v.value) > 1e-9]
        changes += ["%s switched on" % self.model.features[n].Label for n in best.on]
        own, all_pass = rq.verdict(rows, "requirements") == "pass", out.reason == "passed"
        label = self.checker.obj.Label
        if all_pass:
            head = "%s meets everything that was checked" % label
            head += " as it is" if not changes else " after these changes: %s" % ", ".join(changes)
        else:
            head = "%s does not meet everything. %s after %d trials. " % (label, rd.REASONS[out.reason], len(out.trials))
            head += "The closest design is kept: %s" % ", ".join(changes) if changes else "It was left as it was"
            if own:
                head += ". It does meet your own requirements, but not every load case I assumed"
        result["summary"] = "%s. %s" % (head, result["summary"])
        result["reached"] = all_pass
        result["changes"] = changes
        result["tried"] = rd.account(out, variables)
        result["trials"] = len(out.trials)
        result["undo_steps"] = self.steps
        if not all_pass:
            result["in_the_way"] = [rq.row_text(r) for r in rd.blocking(best)][:8]
            result["at_the_end_of_its_range"] = [
                v.text(best.values[v.name]) for v in variables if best.values[v.name] in (v.low, v.high)]
            result["next"] = "Say plainly that it was not reached and what is in the way. Offer a wider range, another dimension, " \
                             "a rib or fillet, or a stronger material. Lowering a requirement is the user's decision only."
        if self.model.ranges_assumed:
            result["ranges_assumed"] = ["%s from %g to %g %s" % (v.name, v.low, v.high, v.unit) for v in variables
                                        if v.name in self.model.ranges_assumed]
        mass = [t.mass for t in (out.start, best)]
        if self.checker.obj and None not in mass and changes:
            result["mass_change_percent"] = round(100.0 * (mass[1] / mass[0] - 1.0), 1)  # type: ignore[operator]
        if self.checker.assumed:
            keep_last(self.ctx, self.checker, rows, mesh)
        return result


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        NAME,
        """
        Change a part until it meets its requirements (design_requirements), also under the assumed load
        cases. Give the dimensions that are free to change, with the range each may have; never one the
        user fixed or that something else has to fit. Every trial is built and checked with the real
        analyses, each kept improvement is an undo step, and the result is checked again on a finer mesh.
        It stops when everything passes, when nothing helps any more or at the limit, and returns what was
        tried. It never changes a requirement, and refuses a trial that makes a load's lever shorter. If the
        dimensions are not enough, model a rib, gusset or fillet, switch it off with suppress_feature and
        offer it in switch_on. Takes minutes. If it does not get there, say so.
        """,
        {
            "parameters": array(object_schema({
                "name": string("A name in the parameter spreadsheet, or Object.Property, e.g. Pad.Length."),
                "min": num("Smallest value in mm (default half of what it is).", minimum=0),
                "max": num("Largest value in mm (default 2.5 times what it is).", minimum=0),
                "step": num("Round to steps of this (default 0.1).", minimum=0.001),
            }, required=["name"]), "The dimensions free to change, at most 6."),
            "switch_on": array({"type": "string"}, "Suppressed features that may be switched on if the dimensions do not "
                               "get there, best first."),
            "assumed_cases": boolean("Also meet the load cases that are only assumed (default true)."),
            "lighten": boolean("Once it passes, go on to make it lighter (default false)."),
            "mesh": enum("For the trials; the result is checked one step finer (default coarse).", ["coarse", "medium"],
                         default="coarse"),
            "max_trials": integer("Stop after this many trials (default %d)." % DEFAULT_TRIALS, minimum=1, maximum=60),
            "time_limit_min": num("Stop after this many minutes (default %g)." % DEFAULT_MINUTES, minimum=0.1, maximum=120),
        },
        mutates=True,
        category="modify",
    )
    def improve_design(ctx: FreeCADContext, a: Dict[str, Any]):
        if len(a.get("parameters") or []) > 6:
            raise ToolError("parameters: at most 6 at once; choose those that matter most")
        return ToolOutput(Redesign(ctx, reg, a).run())
