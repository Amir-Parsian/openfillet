"""The redesign loop: change a part's dimensions and features until its requirements are met.

Plain Python, tested without FreeCAD. :func:`improve` decides what to try next; what a trial is worth comes
from ``evaluate``, which builds the part and has the engines check every requirement. The loop

1. checks the part as it is,
2. changes each dimension a little, to see which results follow which dimension,
3. fits a power law to that (stress goes with 1 / thickness², and so on), takes from it the lightest part
   that should meet every requirement, builds and checks that, and corrects the fit with what came out,
4. switches on a feature that was offered (a rib, a fillet) when the dimensions alone don't get there,
5. checks the result again on a finer mesh.

The fit only picks the next trial. Whether a requirement is met is always the engines' answer, and the
requirements are read once and never touched here.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .requirements import FAIL, PASS, UNCHECKED

BUFFER = 0.02  # how far inside a limit a trial aims, so that the next mesh does not put it outside
PROBE = 0.1  # how much a dimension is changed to see what follows from it
FIRST_TRUST = math.log(1.6)  # a first step changes a dimension by at most this factor
MIN_TRUST = math.log(1.02)
BAD_TRIALS = 4  # this many trials in a row that bring nothing: no progress


class Halted(Exception):
    """A check was broken off: the user pressed Stop, or the time is up. Its text is the reason."""


@dataclass
class Variable:
    name: str
    value: float
    low: float
    high: float
    step: float = 0.1
    unit: str = "mm"

    def snap(self, x: float) -> float:
        """The nearest value on the step's grid inside the range (the ends of the range count too)."""
        x = min(max(x, self.low), self.high)
        snapped = round(round(x / self.step) * self.step, 9)
        if snapped < self.low - 1e-9:
            snapped += self.step
        if snapped > self.high + 1e-9:
            snapped -= self.step
        return round(snapped, 9) if self.low - 1e-9 <= snapped <= self.high + 1e-9 else x

    def text(self, x: float) -> str:
        return "%s %g%s" % (self.name, round(x, 6), " " + self.unit if self.unit else "")


@dataclass
class Trial:
    values: Dict[str, float]
    on: Tuple[str, ...]
    rows: List[Dict[str, Any]] = field(default_factory=list)
    mass: Optional[float] = None
    error: str = ""
    what: str = ""
    kept: bool = False
    number: int = 0
    fine_rows: List[Dict[str, Any]] = field(default_factory=list)  # the same check on the finer mesh

    @property
    def passed(self) -> bool:
        return not self.error and bool(self.rows) and all(r["status"] == PASS for r in self.rows)


@dataclass
class Outcome:
    reason: str  # passed, no progress, step limit, time limit, stopped
    best: Trial
    start: Trial
    trials: List[Trial]
    confirmed: bool = False


def slack(row: Dict[str, Any], correction: float = 0.0) -> Optional[float]:
    """How far a number is inside its limit, as a logarithm; None for a row without one."""
    value, limit = row.get("value"), row.get("limit")
    if value is None or not limit or value <= 0 or limit <= 0:
        return None
    return (math.log(value / limit) + correction) * (1.0 if row.get("op") == "min" else -1.0)


def weight(row: Dict[str, Any]) -> float:
    """The user's own requirements come before the load cases that were only assumed."""
    return 1.0 if row.get("group") == "assumptions" else 10.0


def shortfall(trial: Trial, corrections: Optional[Dict[str, float]] = None) -> float:
    """How far a trial is from meeting everything: 0 when it does. A requirement that is a yes or no, or
    was not checked, counts as 1."""
    if trial.error or not trial.rows:
        return float("inf")
    total = 0.0
    for r in trial.rows:
        room = slack(r, (corrections or {}).get(r["key"], 0.0))
        if room is not None:
            total += weight(r) * max(0.0, -room)
        elif r["status"] != PASS:
            total += weight(r)
    return total


class _Fit:
    """ln(result) as a linear function of ln(dimension), for every numeric row and the mass."""

    def __init__(self, names: Sequence[str]) -> None:
        self.names = list(names)
        self.slopes: Dict[str, List[float]] = {}

    @staticmethod
    def numbers(trial: Trial) -> Dict[str, float]:
        out = {r["key"]: math.log(r["value"]) for r in trial.rows if r.get("value") and r["value"] > 0}
        if trial.mass and trial.mass > 0:
            out["mass"] = math.log(trial.mass)
        return out

    def learn(self, a: Trial, b: Trial) -> None:
        """Correct the slopes with the step from ``a`` to ``b`` (Broyden's rank-one update)."""
        if a.error or b.error or a.on != b.on:
            return
        move = [math.log(b.values[n] / a.values[n]) for n in self.names]
        size = sum(m * m for m in move)
        if size < 1e-12:
            return
        before, after = self.numbers(a), self.numbers(b)
        for key in set(before) & set(after):
            old = self.slopes.setdefault(key, [0.0] * len(self.names))
            miss = after[key] - before[key] - sum(s * m for s, m in zip(old, move))
            self.slopes[key] = [s + miss * m / size for s, m in zip(old, move)]

    def change(self, key: str, move: Sequence[float]) -> float:
        return sum(s * m for s, m in zip(self.slopes.get(key, []), move))


def plan(variables: Sequence[Variable], base: Trial, fit: _Fit, trust: float,
         corrections: Dict[str, float]) -> Dict[str, float]:
    """The next trial: inside the ranges and at most ``trust`` away, the lightest part for which the fit
    meets every requirement; if there is none, the one closest to it."""
    rooms = [(r["key"], 1.0 if r.get("op") == "min" else -1.0, slack(r, corrections.get(r["key"], 0.0)), weight(r))
             for r in base.rows]
    rooms = [item for item in rooms if item[2] is not None]
    box = [(max(math.log(v.low / base.values[v.name]), -trust), min(math.log(v.high / base.values[v.name]), trust))
           for v in variables]

    def cost(move: Sequence[float]) -> float:
        missing = sum(w * max(0.0, BUFFER - room - sign * fit.change(key, move)) for key, sign, room, w in rooms)
        return 100.0 * missing + fit.change("mass", move) + 0.001 * sum(m * m for m in move)

    count = len(variables)
    ways = [[float(i == k) for i in range(count)] for k in range(count)]
    # along two dimensions at once too: a limit can block each of them alone
    ways += [[float(i == k) + s * float(i == j) for i in range(count)]
             for k in range(count) for j in range(k + 1, count) for s in (0.25, 0.5, 1.0, 2.0, 4.0, -0.25, -0.5, -1.0, -2.0, -4.0)]
    best = [min(max(0.0, lo), hi) for lo, hi in box]
    value, stride = cost(best), trust / 2.0
    while stride > 1e-4:
        moved = False
        for way in ways:
            for s in (stride, -stride):
                trial = [min(max(m + s * w, lo), hi) for m, w, (lo, hi) in zip(best, way, box)]
                c = cost(trial)
                if c < value - 1e-12:
                    best, value, moved = trial, c, True
        if not moved:
            stride /= 2.0

    # onto the grid: of the two neighbours of each dimension, the one that costs less
    out = [v.snap(base.values[v.name] * math.exp(m)) for v, m in zip(variables, best)]
    for _ in range(2):
        for i, v in enumerate(variables):
            options = {out[i], v.snap(out[i] - v.step), v.snap(out[i] + v.step)}
            options = {x for x in options if x > 0 and abs(math.log(x / base.values[v.name])) <= trust + v.step / x}
            out[i] = min(sorted(options) or [out[i]], key=lambda x: cost(
                [math.log((x if j == i else y) / base.values[w.name]) for j, (y, w) in enumerate(zip(out, variables))]))
    return {v.name: x for v, x in zip(variables, out)}


def improve(variables: Sequence[Variable], evaluate: Callable[[Dict[str, float], Tuple[str, ...], bool], Trial],
            switches: Sequence[str] = (), max_trials: int = 20, lighten: bool = False, confirm: bool = True,
            keep: Callable[[Trial], None] = lambda trial: None, halt: Callable[[], str] = lambda: "") -> Outcome:
    """Look for dimensions (and offered features) with which every row of ``evaluate`` passes.

    ``evaluate(values, switched_on, fine)`` builds and checks a part, ``fine`` on the finer mesh. ``keep``
    is called for each trial that is better than the best before it, in order. ``halt`` gives a reason to
    stop early, or "". ``lighten``: go on to make a part that passes lighter."""
    corrections: Dict[str, float] = {}
    trials: List[Trial] = []
    seen: Dict[Tuple[Any, ...], Trial] = {}

    def key(values: Dict[str, float], on: Tuple[str, ...]) -> Tuple[Any, ...]:
        return tuple(round(values[v.name], 6) for v in variables) + tuple(on)

    def run(values: Dict[str, float], on: Tuple[str, ...], what: str) -> Trial:
        known = seen.get(key(values, on))
        if known is not None:
            return known
        trial = evaluate(dict(values), on, False)
        trial.what, trial.number = what, len(trials)
        trials.append(trial)
        seen[key(values, on)] = trial
        return trial

    def passes(trial: Trial) -> bool:
        return trial.passed and shortfall(trial, corrections) <= 0.0

    def better(new: Trial, old: Trial) -> bool:
        a, b = shortfall(new, corrections), shortfall(old, corrections)
        if passes(new) and passes(old):
            return new.mass is not None and old.mass is not None and new.mass < old.mass * (1 - 1e-4)
        return a < b - 1e-6

    start = best = run({v.name: v.value for v in variables}, (), "as it was")
    start.kept = True
    if start.error:
        return Outcome("no progress", best, start, trials)

    def confirmed() -> bool:
        """The finer mesh agrees. If not, remember by how much it differs and go on from there."""
        if not confirm:
            return True
        fine = evaluate(dict(best.values), best.on, True)
        best.fine_rows = fine.rows
        if fine.passed:
            return True
        if fine.error:
            best.error = fine.error
            return False
        coarse = {r["key"]: r for r in best.rows}
        for r in fine.rows:
            old = coarse.get(r["key"])
            if old and old.get("value") and r.get("value") and old["value"] > 0 and r["value"] > 0:
                corrections[r["key"]] = math.log(r["value"] / old["value"])
        best.what += "; a finer mesh showed it does not quite pass"
        return False

    def take(trial: Trial) -> None:
        nonlocal best
        best = trial
        trial.kept = True
        keep(trial)

    waiting, fit, trust, bad, checks = list(switches), None, FIRST_TRUST, 0, 0
    agreed: Optional[Trial] = None
    reason = ""
    try:
        while True:
            if passes(best) and best is not agreed:
                if confirmed():
                    agreed = best
                    if not lighten:
                        reason = "passed"
                        break
                else:
                    checks += 1
                    bad = 0
                    if best.error or checks > 3:
                        reason = "no progress"
                        break
            reason = halt() or ("step limit" if len(trials) > max_trials else "")
            if reason:
                break
            if variables and fit is None:
                fit = _Fit([v.name for v in variables])
                for v in variables:
                    if len(trials) > max_trials or halt():
                        break
                    base = best.values[v.name]
                    steps = max(v.step, PROBE * base)
                    for x in (v.snap(base + steps), v.snap(base - steps)):
                        if abs(x - base) < 1e-9:
                            continue
                        probe = run(dict(best.values, **{v.name: x}), best.on, "trying %s" % v.text(x))
                        if not probe.error:
                            fit.learn(best, probe)
                            break
                done = [t for t in trials if t.on == best.on and better(t, best)]
                good = [t for t in done if passes(t)]
                if good:  # a small change was enough
                    take(min(good, key=lambda t: t.mass if t.mass is not None else 0.0))
                continue
            values = plan(variables, best, fit, trust, corrections) if variables and fit else dict(best.values)
            known = seen.get(key(values, best.on))
            if known is not None and known is not best and better(known, best):
                take(known)
                continue
            if known is not None and trust >= MIN_TRUST and bad < BAD_TRIALS:
                trust *= 0.5  # that one is known to be no better: look closer by
                continue
            if known is not None or trust < MIN_TRUST or bad >= BAD_TRIALS:
                if waiting and agreed is None:
                    name = waiting.pop(0)
                    trial = run(best.values, best.on + (name,), "switching on %s" % name)
                    if better(trial, best):
                        take(trial)
                        trust, bad = FIRST_TRUST, 0  # the slopes of the part without it are a fair first guess
                    continue
                reason = "no progress"
                break
            trial = run(values, best.on, "changing %s" % ", ".join(
                v.text(values[v.name]) for v in variables if abs(values[v.name] - best.values[v.name]) > 1e-9))
            assert fit is not None
            fit.learn(best, trial)
            if better(trial, best):
                gain = shortfall(best, corrections) - shortfall(trial, corrections)
                take(trial)
                trust, bad = min(trust * 1.5, math.log(4.0)), 0 if gain > 0.005 or passes(trial) else bad + 1
            else:
                trust, bad = trust * 0.5, bad + 1
    except Halted as exc:
        reason = str(exc)
    if agreed is not None:
        reason = "passed"
        if best is not agreed:
            take(agreed)  # a lighter part that the finer mesh did not confirm: back to the one it did
    return Outcome(reason, best, start, trials, agreed is not None)


def blocking(trial: Trial) -> List[Dict[str, Any]]:
    return [r for r in trial.rows if r["status"] in (FAIL, UNCHECKED)]


def account(outcome: Outcome, variables: Sequence[Variable]) -> List[Dict[str, Any]]:
    """What was tried, a line for each trial."""
    lines = []
    for t in outcome.trials:
        line: Dict[str, Any] = {"trial": t.number, "what": t.what,
                                "values": {v.name: round(t.values[v.name], 6) for v in variables}}
        if t.on:
            line["switched_on"] = list(t.on)
        if t.error:
            line["result"] = "does not work: %s" % t.error
        else:
            failing = blocking(t)
            known = [r for r in t.rows if r.get("margin_percent") is not None]
            least = min(known, key=lambda r: r["margin_percent"]) if known else None
            line["result"] = "everything passes" if not failing else "%d not met: %s" % (
                len(failing), ", ".join(r["requirement"] for r in failing[:4]) + (", ..." if len(failing) > 4 else ""))
            if least is not None:
                line["tightest"] = "%s %+g %%" % (least["requirement"], least["margin_percent"])
            if t.mass is not None:
                line["mass_g"] = round(t.mass, 3)
        line["kept"] = t.kept
        lines.append(line)
    return lines


REASONS = {
    "no progress": "I stopped because nothing I could change brought it closer",
    "step limit": "I stopped at the limit of trials",
    "time limit": "I stopped at the time limit",
    "stopped": "You stopped it",
}
