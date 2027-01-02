"""What a benchmark would cost, before it is run (``openfillet bench --estimate``). Calls no model.

There are two ways:

* **Without measured runs**, from the size of what every request carries (the system prompt and the
  tools, counted here), the prices, and assumptions about how models work: how many calls a task takes,
  how much each adds to the conversation and how much the model writes. :data:`ASSUMPTIONS` lists them as
  a low, an expected and a high case. They are guesses, and the result says so.
* **From measured runs** (``--from RESULTS``, such as a trial's folder): the mean cost of that profile's
  runs in each tier, times the runs planned.

Either way it is an estimate. What limits the spending is ``--budget``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

CASES = ("low", "expected", "high")

# Per case: (low, expected, high). ``chars`` are characters per token; ``calls`` model calls per user turn,
# by tier; ``growth`` tokens a call and its tool results add to the conversation; ``output`` tokens the
# model writes per call, reasoning included; ``image`` tokens per attached image; ``uncached`` how many
# calls of a run pay for the whole prompt again instead of reading it from the cache (the first one does,
# and the one after each group of tools the model loads).
ASSUMPTIONS: Dict[str, Any] = {
    "chars": (4.0, 3.5, 3.0),
    "calls": {"basic": (3, 7, 15), "advanced": (8, 18, 35), "cadgenbench": (10, 25, 50)},
    "growth": (700, 1500, 3000),
    "output": (400, 1000, 2000),
    "image": (1500, 2500, 5000),
    "uncached": (1, 2, 5),
}


def prefix_chars() -> int:
    """Characters of the system prompt and the tool definitions, which every request of a run carries."""
    import json

    from ..agent.prompts import build_system_prompt
    from ..agent.toolsets import ON_REQUEST, lean_specs
    from ..tools import build_registry
    from .runner import BENCH_ENVIRONMENT

    specs = lean_specs(build_registry(["manage_document"]).specs(), set(), ON_REQUEST)
    system = build_system_prompt("1.0", "", BENCH_ENVIRONMENT)
    return len(system) + sum(len(json.dumps({"name": s.name, "description": s.description, "input_schema": s.parameters}))
                             for s in specs)


def run_estimate(price: Any, tier: str, turns: int, images: int, prefix: int, case: int,
                 max_steps: int = 40) -> float:
    """Dollars for one run in one case: each call reads the conversation so far from the cache and writes
    what is new to it, at the price for a prompt of that length."""
    a = ASSUMPTIONS
    per_turn = a["calls"].get(tier, a["calls"]["advanced"])[case]
    calls = min(per_turn, max_steps) * max(1, turns)
    context = prefix / a["chars"][case] + images * a["image"][case]
    total, cached = 0.0, 0.0
    for i in range(calls):
        if i < a["uncached"][case]:
            cached = 0.0
        total += price.for_prompt(int(context)).cost(cached=int(cached), cache_write=int(context - cached),
                                                     output=a["output"][case])
        cached = context
        context += a["growth"][case]
    return total


def measured_means(result_sets: Sequence[Dict[str, Any]]) -> Dict[Tuple[str, str], Tuple[float, int]]:
    """(model, tier) -> (mean cost of a run, runs) from real runs with a known cost."""
    costs: Dict[Tuple[str, str], List[float]] = {}
    for results in result_sets:
        if (results.get("mode") or "live") not in ("live", "record"):
            continue
        for r in results.get("runs") or []:
            if r and isinstance(r.get("cost"), (int, float)):
                costs.setdefault((r.get("model") or "", r.get("tier") or "basic"), []).append(float(r["cost"]))
    return {k: (sum(v) / len(v), len(v)) for k, v in costs.items()}


def estimate(tasks: Sequence[Any], profiles: Sequence[Tuple[str, str, Any]], repeat: int = 1,
             measured: Optional[Sequence[Dict[str, Any]]] = None, max_steps: Optional[int] = None) -> Dict[str, Any]:
    """``profiles`` are (label, model, price or None). Returns one row per profile with its dollars per
    case (None when its price, or with ``measured`` a tier's cost, is unknown)."""
    from ..llm.pricing import table_model

    prefix = prefix_chars() if measured is None else 0
    means = measured_means(measured) if measured is not None else {}

    def mean(model: str, tier: str) -> Optional[Tuple[float, int]]:
        for (name, t), value in means.items():
            if t == tier and (name == model or (table_model(name) or name) == (table_model(model) or model)):
                return value
        return None

    rows = []
    for label, model, price in profiles:
        row: Dict[str, Any] = {"profile": label, "model": model, "runs": len(tasks) * repeat, "cost": [0.0] * 3,
                               "missing": None}
        for task in tasks:
            if measured is not None:
                found = mean(model, task.tier)
                if found is None:
                    row["cost"], row["missing"] = None, "no measured %s runs" % task.tier
                    break
                values = [found[0]] * 3
            elif price is None:
                row["cost"], row["missing"] = None, "price unknown"
                break
            else:
                steps = int(max_steps or task.max_steps or 40)
                values = [run_estimate(price, task.tier, len(task.turns), len(task.images), prefix, c, steps)
                          for c in range(3)]
            row["cost"] = [a + b * repeat for a, b in zip(row["cost"], values)]
        rows.append(row)
    return {"rows": rows, "tasks": len(tasks), "repeat": repeat, "measured": measured is not None,
            "prefix_tokens": int(prefix / ASSUMPTIONS["chars"][1])}


def _usd(value: float) -> str:
    return "$%.2f" % value if value >= 0.1 else "$%.3f" % value


def render(result: Dict[str, Any], budget: Optional[float] = None, jobs: int = 1) -> str:
    """The estimate as a Markdown table, with what it rests on."""
    from ..llm.pricing import PRICES_CHECKED

    measured = result["measured"]
    out = ["**Estimated cost** (no model was called): %d task(s), %d run(s) of each." % (result["tasks"], result["repeat"]), ""]
    if measured:
        out += ["| Profile | Model | Runs | From the measured runs |", "|---|---|---:|---:|"]
    else:
        out += ["| Profile | Model | Runs | Low | Expected | High |", "|---|---|---:|---:|---:|---:|"]
    totals, unknown = [0.0] * 3, False
    for r in result["rows"]:
        if r["cost"] is None:
            unknown = True
            cells = [r["missing"]] + ([] if measured else ["", ""])
        else:
            totals = [a + b for a, b in zip(totals, r["cost"])]
            cells = [_usd(r["cost"][0])] if measured else [_usd(c) for c in r["cost"]]
        out.append("| %s | %s | %d | %s |" % (r["profile"], r["model"] or "?", r["runs"], " | ".join(cells)))
    if len(result["rows"]) > 1:
        cells = [_usd(totals[0])] if measured else [_usd(c) for c in totals]
        out.append("| **Total%s** | | %d | %s |" % (" of the known ones" if unknown else "",
                                                     sum(r["runs"] for r in result["rows"]), " | ".join(cells)))
    a = ASSUMPTIONS
    out.append("")
    if measured:
        out.append("The mean cost of each model's measured runs per tier, times the runs planned.")
    else:
        out.append("Counted: about %d tokens of instructions and tools in every request; prices checked %s. Assumed "
                   "(low / expected / high): %s model calls per request in a basic task and %s in an advanced one (%s for a "
                   "CADGenBench sample), %s tokens added and %s written per call. These are guesses until a trial "
                   "has run; then `--from RESULTS` uses its measured costs." % (
                       (result["prefix_tokens"], PRICES_CHECKED)
                       + tuple(" / ".join(str(v) for v in x) for x in (
                           a["calls"]["basic"], a["calls"]["advanced"], a["calls"]["cadgenbench"], a["growth"],
                           a["output"]))))
    if budget is not None:
        out.append("")
        out.append("Spending limit: $%.2f for everything together. Only the calls under way when it is reached can go "
                   "past it, one for each of the %d parallel run(s)." % (budget, max(1, jobs)))
    return "\n".join(out) + "\n"


def cmd_estimate(args: Any, tasks: Sequence[Any]) -> int:
    """``openfillet bench --estimate``: needs neither FreeCAD, nor a key, nor the network."""
    import sys

    from ..llm.pricing import price_for
    from .launch import chosen_profiles
    from .report import load_results

    chosen = chosen_profiles(args)
    if isinstance(chosen, int):
        return chosen
    measured = None
    if args.measured:
        try:
            measured = [load_results(p) for p in args.measured]
        except (OSError, ValueError) as exc:
            print("Cannot read results: %s" % exc, file=sys.stderr)
            return 2
        from .report import finish_results

        for m in measured:
            finish_results(m)
    rows = [(ref.label, ref.model or p.model, price_for(ref.model or p.model, p.options, p.service_url))
            for ref, p in chosen]
    result = estimate(tasks, rows, max(1, args.repeat), measured, args.max_steps)
    sys.stdout.write(render(result, args.budget, args.jobs))
    return 0
