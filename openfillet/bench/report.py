"""Benchmark reports: ``results.json``, ``report.md`` and a self-contained ``report.html``.

Costs are estimated from the prices the runner records for each profile (US dollars per million
tokens), its own ``options`` or the built-in table: ``price_in_per_mtok``, ``price_out_per_mtok`` and, optionally, ``price_cached_per_mtok``
(cache reads) and ``price_cache_write_per_mtok``. Missing cache prices fall back to the input price.
"""

from __future__ import annotations

import html
import json
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

PRICE_KEYS = {
    "input": "price_in_per_mtok",
    "cached": "price_cached_per_mtok",
    "cache_write": "price_cache_write_per_mtok",
    "output": "price_out_per_mtok",
}


def run_cost(tokens: Dict[str, Any], prices: Dict[str, Any]) -> Optional[float]:
    """Estimated cost of one run in dollars, or None without prices."""
    try:
        p_in = float(prices[PRICE_KEYS["input"]])
        p_out = float(prices[PRICE_KEYS["output"]])
    except (KeyError, TypeError, ValueError):
        return None
    p_cached = float(prices.get(PRICE_KEYS["cached"], p_in))
    p_write = float(prices.get(PRICE_KEYS["cache_write"], p_in))
    total = (tokens.get("input", 0) * p_in + tokens.get("cached", 0) * p_cached
             + tokens.get("cache_write", 0) * p_write + tokens.get("output", 0) * p_out)
    return round(total / 1e6, 6)


_REASONS = {"budget": "the budget of $%.2f ran out", "service": "the model's service failed",
            "interrupted": "the benchmark was interrupted"}


def unfinished_text(results: Dict[str, Any]) -> str:
    """Why runs are missing from the results: "12 run(s) were not finished and are not counted: 12 because the
    budget of $5.00 ran out." Empty when none are."""
    runs = results.get("unfinished") or []
    if not runs:
        return ""
    reasons: Dict[str, int] = {}
    for r in runs:
        reasons[r.get("reason") or "budget"] = reasons.get(r.get("reason") or "budget", 0) + 1
    budget = (results.get("options") or {}).get("budget") or 0.0
    parts = []
    for reason, n in sorted(reasons.items()):
        text = _REASONS.get(reason, reason)
        parts.append("%d because %s" % (n, text % budget if "%" in text else text))
    return "%d run(s) were not finished and are not counted: %s." % (len(runs), ", ".join(parts))


def _rate(passed: int, total: int) -> Optional[float]:
    return passed / total if total else None


def _avg(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def run_tier(run: Dict[str, Any], tiers: Optional[Dict[str, str]] = None) -> str:
    """A run's tier: recorded in the run, else the task's (``tiers``: task id -> tier), else basic."""
    return run.get("tier") or (tiers or {}).get(run.get("task", "")) or "basic"


def _task_tiers(results: Dict[str, Any]) -> Dict[str, str]:
    return {t["id"]: t["tier"] for t in results.get("tasks") or [] if t.get("tier")}


def finish_results(results: Dict[str, Any]) -> Dict[str, Any]:
    """Add costs and the ``summary`` block (per profile, tier, category and task) to ``results``."""
    prices = {p["label"]: p.get("prices") or {} for p in results.get("profiles", [])}
    runs = [r for r in results.get("runs", []) if r]
    for r in runs:
        r["cost"] = r["spent"] if isinstance(r.get("spent"), (int, float)) else run_cost(
            r.get("tokens") or {}, prices.get(r.get("profile"), {}))
    labels = [p["label"] for p in results.get("profiles", [])]
    for r in runs:
        if r.get("profile") not in labels:
            labels.append(r.get("profile"))
    categories = sorted({r.get("category", "") for r in runs})
    task_ids = [t["id"] for t in results.get("tasks", [])] or sorted({r["task"] for r in runs})
    summary: Dict[str, Any] = {"profiles": {}, "tiers": {}, "categories": {}, "tasks": {}}
    tiers = _task_tiers(results)
    for label in labels:
        rs = [r for r in runs if r.get("profile") == label]
        passed = sum(1 for r in rs if r.get("passed"))
        costs = [r["cost"] for r in rs if r.get("cost") is not None]
        statuses: Dict[str, int] = {}
        for r in rs:
            statuses[r.get("status", "?")] = statuses.get(r.get("status", "?"), 0) + 1
        summary["profiles"][label] = {
            "runs": len(rs),
            "passed": passed,
            "pass_rate": _rate(passed, len(rs)),
            "tasks_solved": sum(1 for t in task_ids if any(r.get("passed") for r in rs if r["task"] == t)),
            "statuses": statuses,
            "avg_steps": _avg([r.get("steps", 0) for r in rs]),
            "avg_tool_calls": _avg([r.get("tool_calls", 0) for r in rs]),
            "avg_tool_errors": _avg([r.get("tool_errors", 0) for r in rs]),
            "avg_run_python": _avg([r.get("run_python", 0) for r in rs]),
            "runs_using_python": sum(1 for r in rs if r.get("run_python")),
            "avg_tokens": {k: _avg([(r.get("tokens") or {}).get(k, 0) for r in rs])
                           for k in ("input", "cached", "cache_write", "output")},
            "avg_seconds": _avg([r.get("seconds", 0.0) for r in rs]),
            "cost": round(sum(costs), 6) if costs and len(costs) == len(rs) else None,
        }
    for tier in sorted({run_tier(r, tiers) for r in runs}):
        summary["tiers"][tier] = {}
        for label in labels:
            rs = [r for r in runs if r.get("profile") == label and run_tier(r, tiers) == tier]
            passed = sum(1 for r in rs if r.get("passed"))
            summary["tiers"][tier][label] = {"runs": len(rs), "passed": passed, "pass_rate": _rate(passed, len(rs))}
    for cat in categories:
        summary["categories"][cat] = {}
        for label in labels:
            rs = [r for r in runs if r.get("profile") == label and r.get("category", "") == cat]
            passed = sum(1 for r in rs if r.get("passed"))
            summary["categories"][cat][label] = {"runs": len(rs), "passed": passed, "pass_rate": _rate(passed, len(rs))}
    for tid in task_ids:
        summary["tasks"][tid] = {}
        for label in labels:
            rs = [r for r in runs if r.get("profile") == label and r["task"] == tid]
            summary["tasks"][tid][label] = {"runs": len(rs), "passed": sum(1 for r in rs if r.get("passed"))}
    total = len(runs)
    passed = sum(1 for r in runs if r.get("passed"))
    summary["overall"] = {"runs": total, "passed": passed, "pass_rate": _rate(passed, total)}
    results["summary"] = summary
    return results


# ----------------------------------------------------------------------
# formatting helpers
# ----------------------------------------------------------------------

def fmt_pct(rate: Optional[float]) -> str:
    return "-" if rate is None else "%d%%" % round(rate * 100)


def fmt_tokens(n: float) -> str:
    if n >= 1e6:
        return "%.2fM" % (n / 1e6)
    if n >= 1e3:
        return "%.1fk" % (n / 1e3)
    return "%d" % round(n)


def fmt_cost(c: Optional[float]) -> str:
    if c is None:
        return "-"
    return "$%.2f" % c if c >= 0.1 else "$%.4f" % c


def fmt_seconds(s: float) -> str:
    return "%d s" % round(s) if s >= 10 else "%.1f s" % s


def anchor(r: Dict[str, Any]) -> str:
    raw = "fail-%s-%s-%s" % (r.get("profile"), r.get("task"), r.get("repeat"))
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in raw).lower()


def _md(text: Any) -> str:
    """Escape text for a Markdown table cell or line."""
    s = " ".join(str(text).split())
    for ch in ("\\", "|", "*", "`", "[", "]", "<", ">"):
        s = s.replace(ch, "\\" + ch)
    return s


def _profile_meta(results: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {p["label"]: p for p in results.get("profiles", [])}


def _failures(results: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [r for r in results.get("runs", []) if r and not r.get("passed")]


def _header_lines(results: Dict[str, Any]) -> List[Tuple[str, str]]:
    opts = results.get("options") or {}
    started = (results.get("started") or "").replace("T", " ")
    finished = (results.get("finished") or "").replace("T", " ")
    when = started + (" to " + finished[11:] if finished[:10] == started[:10] else (" to " + finished if finished else ""))
    python = {"allow": "auto-approved", "deny": "declined", "off": "not offered"}.get(opts.get("python"), opts.get("python"))
    return [
        ("Date", when),
        ("FreeCAD", results.get("freecad") or "?"),
        ("openfillet", results.get("openfillet") or "?"),
        ("Mode", results.get("mode") or "live"),
        ("Tasks", "%d, %d repeat(s)" % (len(results.get("tasks") or []), opts.get("repeat") or 1)),
        ("run_python", python or "?"),
    ]


# ----------------------------------------------------------------------
# Markdown
# ----------------------------------------------------------------------

def render_markdown(results: Dict[str, Any]) -> str:
    summary = results.get("summary") or finish_results(results)["summary"]
    meta = _profile_meta(results)
    labels = list(summary["profiles"])
    out = ["# OpenFillet benchmark", ""]
    out.append(" · ".join("**%s:** %s" % (k, _md(v)) for k, v in _header_lines(results)))
    overall = summary.get("overall") or {}
    out += ["", "Overall pass rate: **%s** (%d of %d runs)." % (
        fmt_pct(overall.get("pass_rate")), overall.get("passed", 0), overall.get("runs", 0)), ""]

    out += ["## Summary", "",
            "| Profile | Model | Pass rate | Tasks solved | Steps | Tool calls | Tool errors | run_python "
            "| Tokens in / cached / out | Time | Cost |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    n_tasks = len(results.get("tasks") or [])
    for label in labels:
        s = summary["profiles"][label]
        t = s["avg_tokens"]
        out.append("| %s | %s | **%s** (%d/%d) | %d/%d | %.1f | %.1f | %.1f | %.1f | %s / %s / %s | %s | %s |" % (
            _md(label), _md(meta.get(label, {}).get("model") or "-"), fmt_pct(s["pass_rate"]), s["passed"], s["runs"],
            s["tasks_solved"], n_tasks, s["avg_steps"], s["avg_tool_calls"], s["avg_tool_errors"], s["avg_run_python"],
            fmt_tokens(t["input"]), fmt_tokens(t["cached"]), fmt_tokens(t["output"]), fmt_seconds(s["avg_seconds"]),
            fmt_cost(s["cost"])))
    out += ["", "Steps, tool calls, errors, tokens and time are averages per run. *Tasks solved*: passed in at least "
            "one repeat. Cost is estimated from the profile's `price_*` options, else from the built-in prices.", ""]
    if results.get("unfinished"):
        out += ["**Incomplete:** " + unfinished_text(results), ""]
        errors = sorted({"%s: %s" % (r["profile"], r["error"]) for r in results["unfinished"] if r.get("error")})
        out += ["- %s" % _md(e)[:500] for e in errors] + ([""] if errors else [])
    statuses = {label: summary["profiles"][label]["statuses"] for label in labels}
    if any(set(st) - {"done"} for st in statuses.values()):
        out += ["Run endings: " + "; ".join("%s: %s" % (_md(label), ", ".join("%s %d" % (_md(k), v) for k, v in sorted(st.items())))
                                          for label, st in statuses.items()), ""]

    tier_summary = summary.get("tiers") or {}
    if len(tier_summary) > 1 or any(t != "basic" for t in tier_summary):
        tasks_per_tier: Dict[str, int] = {}
        for t in results.get("tasks") or []:
            tasks_per_tier[t.get("tier") or "basic"] = tasks_per_tier.get(t.get("tier") or "basic", 0) + 1
        out += ["## Pass rate by tier", "", "| Tier | Tasks | " + " | ".join(_md(lb) for lb in labels) + " |",
                "|---|---:|" + "---:|" * len(labels)]
        for tier, per in sorted(tier_summary.items()):
            cells = ["%s (%d/%d)" % (fmt_pct(per[lb]["pass_rate"]), per[lb]["passed"], per[lb]["runs"])
                     if per[lb]["runs"] else "-" for lb in labels]
            out.append("| %s | %d | %s |" % (_md(tier), tasks_per_tier.get(tier, 0), " | ".join(cells)))
        out.append("")

    out += ["## Pass rate by category", "", "| Category | Tasks | " + " | ".join(_md(lb) for lb in labels) + " |",
            "|---|---:|" + "---:|" * len(labels)]
    tasks_per_cat: Dict[str, int] = {}
    for t in results.get("tasks") or []:
        tasks_per_cat[t["category"]] = tasks_per_cat.get(t["category"], 0) + 1
    for cat, per in sorted(summary["categories"].items()):
        cells = ["%s (%d/%d)" % (fmt_pct(per[lb]["pass_rate"]), per[lb]["passed"], per[lb]["runs"]) if per[lb]["runs"] else "-"
                 for lb in labels]
        out.append("| %s | %d | %s |" % (_md(cat), tasks_per_cat.get(cat, 0), " | ".join(cells)))

    first_failure: Dict[Tuple[str, str], str] = {}
    for r in _failures(results):
        first_failure.setdefault((r["profile"], r["task"]), anchor(r))
    cat_of = {t["id"]: t["category"] for t in results.get("tasks") or []}
    out += ["", "## Tasks", "", "| Task | Category | " + " | ".join(_md(lb) for lb in labels) + " |",
            "|---|---|" + "---:|" * len(labels)]
    for tid, per in summary["tasks"].items():
        cells = []
        for lb in labels:
            c = per[lb]
            if not c["runs"]:
                cells.append("-")
            elif c["passed"] == c["runs"]:
                cells.append("%d/%d" % (c["passed"], c["runs"]))
            else:
                cells.append("[%d/%d](#%s)" % (c["passed"], c["runs"], first_failure.get((lb, tid), "")))
        out.append("| %s | %s | %s |" % (_md(tid), _md(cat_of.get(tid, "")), " | ".join(cells)))

    failures = _failures(results)
    out += ["", "## Failures", ""]
    if not failures:
        out += ["None.", ""]
    for r in failures:
        out += ['<a id="%s"></a>' % anchor(r), "",
                "### %s · %s #%s: %s" % (_md(r["profile"]), _md(r["task"]), r.get("repeat"), _md(r.get("status")))]
        out.append("")
        if r.get("error"):
            out += ["%s" % _md(r["error"])[:1500], ""]
        for c in r.get("checks") or []:
            if not c.get("ok"):
                out.append("- ✗ **%s**: %s" % (_md(c.get("label") or c.get("type")), _md(c.get("detail", ""))[:800]))
        if any(not c.get("ok") for c in r.get("checks") or []):
            out.append("")
        links = []
        for key, name in (("transcript", "transcript"), ("model_file", "model.FCStd")):
            if r.get(key):
                links.append("[%s](%s)" % (name, r[key]))
        if r.get("dir"):
            links.append("[run folder](%s/)" % r["dir"])
        if links:
            out += [" · ".join(links), ""]
    return "\n".join(out).rstrip() + "\n"


# ----------------------------------------------------------------------
# HTML
# ----------------------------------------------------------------------

_CSS = """
body{font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;margin:2rem auto;max-width:1200px;padding:0 1rem;
color:#1f2328;background:#fff}
h1{font-size:1.6rem}h2{font-size:1.2rem;margin-top:2rem;border-bottom:1px solid #d0d7de;padding-bottom:.3rem}
h3{font-size:1rem;margin:1.2rem 0 .3rem}
table{border-collapse:collapse;margin:.5rem 0;font-variant-numeric:tabular-nums}
th,td{border:1px solid #d0d7de;padding:.3rem .6rem;text-align:right;white-space:nowrap}
th:first-child,td:first-child,td.l{text-align:left}th{background:#f6f8fa}
.meta span{margin-right:1.2rem;color:#59636e}.meta b{color:#1f2328}
.r0{background:#ffebe9}.r1{background:#fff8c5}.r2{background:#dafbe1}
ul.checks{margin:.2rem 0 .4rem;padding-left:1.2rem}ul.checks li{margin:.1rem 0}
.err{color:#82071e}.muted{color:#59636e}a{color:#0969da}
@media (prefers-color-scheme:dark){body{background:#0d1117;color:#e6edf3}th{background:#161b22}
th,td{border-color:#30363d}.meta b{color:#e6edf3}.r0{background:#4b1d1d}.r1{background:#4a3c10}.r2{background:#123d24}
a{color:#4493f8}.err{color:#ff8182}}
"""


def _cls(rate: Optional[float]) -> str:
    if rate is None:
        return ""
    return "r2" if rate >= 0.999 else ("r1" if rate >= 0.5 else "r0")


def render_html(results: Dict[str, Any]) -> str:
    e = html.escape
    summary = results.get("summary") or finish_results(results)["summary"]
    meta = _profile_meta(results)
    labels = list(summary["profiles"])
    overall = summary.get("overall") or {}
    parts = ["<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">",
             "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">",
             "<title>OpenFillet benchmark</title><style>%s</style></head><body>" % _CSS,
             "<h1>OpenFillet benchmark</h1>",
             "<p class=\"meta\">%s</p>" % "".join("<span>%s: <b>%s</b></span>" % (e(k), e(str(v)))
                                                  for k, v in _header_lines(results)),
             "<p>Overall pass rate: <b>%s</b> (%d of %d runs).</p>" % (
                 e(fmt_pct(overall.get("pass_rate"))), overall.get("passed", 0), overall.get("runs", 0))]
    n_tasks = len(results.get("tasks") or [])
    parts.append("<h2>Summary</h2><table><tr><th>Profile</th><th>Model</th><th>Pass rate</th><th>Tasks solved</th>"
                 "<th>Steps</th><th>Tool calls</th><th>Tool errors</th><th>run_python</th><th>Tokens in</th>"
                 "<th>Cached</th><th>Out</th><th>Time</th><th>Cost</th></tr>")
    for label in labels:
        s = summary["profiles"][label]
        t = s["avg_tokens"]
        parts.append("<tr><td>%s</td><td class=\"l\">%s</td><td class=\"%s\"><b>%s</b> (%d/%d)</td><td>%d/%d</td>"
                     "<td>%.1f</td><td>%.1f</td><td>%.1f</td><td>%.1f</td><td>%s</td><td>%s</td><td>%s</td>"
                     "<td>%s</td><td>%s</td></tr>" % (
                         e(label), e(meta.get(label, {}).get("model") or "-"), _cls(s["pass_rate"]),
                         fmt_pct(s["pass_rate"]), s["passed"], s["runs"], s["tasks_solved"], n_tasks, s["avg_steps"],
                         s["avg_tool_calls"], s["avg_tool_errors"], s["avg_run_python"], fmt_tokens(t["input"]),
                         fmt_tokens(t["cached"]), fmt_tokens(t["output"]), fmt_seconds(s["avg_seconds"]),
                         fmt_cost(s["cost"])))
    parts.append("</table><p class=\"muted\">Averages per run. Cost is estimated from the profile's "
                 "<code>price_*</code> options, else from the built-in prices.</p>")
    if results.get("unfinished"):
        parts.append("<p><b>Incomplete:</b> %s</p>" % e(unfinished_text(results)))

    head = "".join("<th>%s</th>" % e(lb) for lb in labels)
    parts.append("<h2>Pass rate by category</h2><table><tr><th>Category</th>%s</tr>" % head)
    for cat, per in sorted(summary["categories"].items()):
        cells = "".join("<td class=\"%s\">%s (%d/%d)</td>" % (_cls(per[lb]["pass_rate"]), fmt_pct(per[lb]["pass_rate"]),
                                                             per[lb]["passed"], per[lb]["runs"]) if per[lb]["runs"]
                        else "<td>-</td>" for lb in labels)
        parts.append("<tr><td>%s</td>%s</tr>" % (e(cat), cells))
    parts.append("</table>")

    first_failure: Dict[Tuple[str, str], str] = {}
    for r in _failures(results):
        first_failure.setdefault((r["profile"], r["task"]), anchor(r))
    cat_of = {t["id"]: t["category"] for t in results.get("tasks") or []}
    parts.append("<h2>Tasks</h2><table><tr><th>Task</th><th>Category</th>%s</tr>" % head)
    for tid, per in summary["tasks"].items():
        cells = []
        for lb in labels:
            c = per[lb]
            if not c["runs"]:
                cells.append("<td>-</td>")
                continue
            text = "%d/%d" % (c["passed"], c["runs"])
            if c["passed"] < c["runs"]:
                text = "<a href=\"#%s\">%s</a>" % (e(first_failure.get((lb, tid), "")), text)
            cells.append("<td class=\"%s\">%s</td>" % (_cls(c["passed"] / c["runs"]), text))
        parts.append("<tr><td>%s</td><td class=\"l\">%s</td>%s</tr>" % (e(tid), e(cat_of.get(tid, "")), "".join(cells)))
    parts.append("</table><h2>Failures</h2>")
    failures = _failures(results)
    if not failures:
        parts.append("<p>None.</p>")
    for r in failures:
        parts.append("<h3 id=\"%s\">%s · %s #%s: %s</h3>" % (e(anchor(r)), e(str(r["profile"])), e(str(r["task"])),
                                                             e(str(r.get("repeat"))), e(str(r.get("status")))))
        if r.get("error"):
            parts.append("<p class=\"err\">%s</p>" % e(str(r["error"])[:1500]))
        bad = [c for c in r.get("checks") or [] if not c.get("ok")]
        if bad:
            parts.append("<ul class=\"checks\">%s</ul>" % "".join(
                "<li>✗ <b>%s</b>: %s</li>" % (e(str(c.get("label") or c.get("type"))), e(str(c.get("detail", ""))[:800]))
                for c in bad))
        links = []
        for key, name in (("transcript", "transcript"), ("model_file", "model.FCStd")):
            if r.get(key):
                links.append("<a href=\"%s\">%s</a>" % (e(r[key]), name))
        if r.get("dir"):
            links.append("<a href=\"%s/\">run folder</a>" % e(r["dir"]))
        if links:
            parts.append("<p>%s</p>" % " · ".join(links))
    parts.append("</body></html>\n")
    return "\n".join(parts)


def write_reports(out_dir: str, results: Dict[str, Any]) -> List[str]:
    """Write results.json, report.md and report.html; returns their paths."""
    if "summary" not in results:
        finish_results(results)
    os.makedirs(out_dir, exist_ok=True)
    paths = []
    for name, text in (("results.json", json.dumps(results, ensure_ascii=False, indent=1, default=str) + "\n"),
                       ("report.md", render_markdown(results)),
                       ("report.html", render_html(results))):
        path = os.path.join(out_dir, name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
        paths.append(path)
    return paths


# ----------------------------------------------------------------------
# publishable pass-rate table (several result folders, e.g. for README / docs/results.md)
# ----------------------------------------------------------------------

TABLE_START = "<!-- bench-results:start -->"
TABLE_END = "<!-- bench-results:end -->"
TABLE_GROUPS = ("tier", "category", "difficulty")
_MODE_NOTES = {"replay": "replayed cassettes", "solutions": "reference solutions"}


def load_results(path: str) -> Dict[str, Any]:
    """``results.json`` from a results folder (or the file itself), with its summary."""
    file = os.path.join(path, "results.json") if os.path.isdir(path) else path
    with open(file, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        raise ValueError("%s is not an openfillet bench results file" % file)
    data["_path"] = file
    return data


def _run_model(label: str, meta: Dict[str, Any], runs: Sequence[Dict[str, Any]]) -> str:
    """The model a profile's runs used (the most common one the provider reported)."""
    models = [r.get("model") for r in runs if r.get("model")]
    return (max(sorted(set(models)), key=models.count) if models else None) or meta.get("model") or label


def _group_value(run: Dict[str, Any], by: str, tasks: Dict[str, Dict[str, Any]]) -> str:
    if by == "tier":
        return run_tier(run, {k: v.get("tier") for k, v in tasks.items() if v.get("tier")})
    if by == "difficulty":
        d = run.get("difficulty") or (tasks.get(run.get("task", "")) or {}).get("difficulty")
        return {1: "1 easy", 2: "2 medium", 3: "3 hard"}.get(d, "unrated")
    return run.get("category") or (tasks.get(run.get("task", "")) or {}).get("category") or "-"


def _stats(runs: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    passed = sum(1 for r in runs if r.get("passed"))
    costs = [r.get("cost") for r in runs]
    return {
        "runs": len(runs),
        "passed": passed,
        "pass_rate": _rate(passed, len(runs)),
        "tasks": len({r.get("task") for r in runs}),
        "steps": _avg([r.get("steps", 0) for r in runs]),
        "turns": _avg([r.get("turns", 0) for r in runs]),
        "tokens_in": _avg([(r.get("tokens") or {}).get("input", 0) + (r.get("tokens") or {}).get("cached", 0)
                           + (r.get("tokens") or {}).get("cache_write", 0) for r in runs]),
        "tokens_out": _avg([(r.get("tokens") or {}).get("output", 0) for r in runs]),
        "cost": _avg([float(c) for c in costs]) if runs and all(c is not None for c in costs) else None,
        "seconds": _avg([r.get("seconds", 0.0) for r in runs]),
    }


def table_rows(result_sets: Sequence[Dict[str, Any]], by: str = "tier",
               task_info: Optional[Dict[str, Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """One row per model and ``by`` value (``tier``, ``category`` or ``difficulty``) plus an ``all`` row per
    model, over every run in ``result_sets`` (results with the same profile label and mode are pooled)."""
    if by not in TABLE_GROUPS:
        raise ValueError("--by must be one of %s" % ", ".join(TABLE_GROUPS))
    groups: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for results in result_sets:
        if "summary" not in results:
            finish_results(results)
        meta = _profile_meta(results)
        tasks = dict(task_info or {})
        tasks.update({t["id"]: t for t in results.get("tasks") or []})
        mode = results.get("mode") or "live"
        for r in results.get("runs") or []:
            if not r:
                continue
            key = (str(r.get("profile")), mode)
            g = groups.setdefault(key, {"meta": meta.get(r.get("profile"), {}), "mode": mode, "runs": [], "tasks": tasks})
            g["tasks"].update(tasks)
            g["runs"].append(r)
    models = {key: _run_model(key[0], g["meta"], g["runs"]) for key, g in groups.items()}
    rows = []
    for (label, mode), g in groups.items():
        name = models[(label, mode)]
        if sum(1 for (lb, md), m in models.items() if m == name and md == mode) > 1 and label != name:
            name += " (%s)" % label  # the same model under two profiles, e.g. with and without run_python
        if mode in _MODE_NOTES:
            name += " (%s)" % _MODE_NOTES[mode]
        values = sorted({_group_value(r, by, g["tasks"]) for r in g["runs"]})
        for v in values:
            rows.append(dict(_stats([r for r in g["runs"] if _group_value(r, by, g["tasks"]) == v]), model=name, group=v))
        if len(values) > 1:
            rows.append(dict(_stats(g["runs"]), model=name, group="all"))
    order = {"all": 1}
    best = {}
    for row in rows:
        if row["group"] == "all" or row["model"] not in best:
            best[row["model"]] = row["pass_rate"] or 0.0
    rows.sort(key=lambda row: (-best[row["model"]], row["model"], order.get(row["group"], 0), row["group"]))
    return rows


def render_table(result_sets: Sequence[Dict[str, Any]], by: str = "tier",
                 task_info: Optional[Dict[str, Dict[str, Any]]] = None) -> str:
    """A Markdown pass-rate table by model and tier (or category / difficulty), with where it came from."""
    rows = table_rows(result_sets, by, task_info)
    head = by.capitalize()
    out = ["| Model | %s | Pass rate | Passed / runs | Tasks | Steps | Tokens in / out | Cost / run | Time / run |" % head,
           "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for row in rows:
        group = "**all**" if row["group"] == "all" else _md(row["group"])
        rate = fmt_pct(row["pass_rate"])
        out.append("| %s | %s | %s | %d / %d | %d | %.1f | %s / %s | %s | %s |" % (
            _md(row["model"]), group, "**%s**" % rate if row["group"] == "all" else rate, row["passed"], row["runs"],
            row["tasks"], row["steps"], fmt_tokens(row["tokens_in"]), fmt_tokens(row["tokens_out"]),
            fmt_cost(row["cost"]), fmt_seconds(row["seconds"])))
    out += ["", "Pass rate: runs where the model finished and every geometric check passed. Steps (model calls), "
            "tokens (input including cached), cost and time are means per run; cost only where the model's "
            "prices are known."]
    sources = []
    for results in result_sets:
        opts = results.get("options") or {}
        python = {"allow": "allowed", "deny": "declined", "off": "not offered"}.get(opts.get("python"), opts.get("python"))
        sources.append("%s: %s, FreeCAD %s, openfillet %s, %d task(s) x %s repeat(s), run_python %s" % (
            (results.get("started") or "?")[:10], results.get("mode") or "live", results.get("freecad") or "?",
            results.get("openfillet") or "?", len(results.get("tasks") or []), opts.get("repeat") or 1, python or "?"))
    out += ["", "Runs: " + "; ".join(_md(s) for s in sources) + "."]
    for results in result_sets:
        if results.get("unfinished"):
            per = {}  # type: Dict[str, int]
            for r in results["unfinished"]:
                per[r["profile"]] = per.get(r["profile"], 0) + 1
            out += ["", "**Incomplete:** %s: %s Per profile: %s." % (
                (results.get("started") or "?")[:10], unfinished_text(results),
                ", ".join("%s %d" % (_md(k), v) for k, v in sorted(per.items())))]
    return "\n".join(out) + "\n"


def update_marked(path: str, table: str) -> bool:
    """Replace the text between ``TABLE_START`` and ``TABLE_END`` in ``path``; False if the markers are missing."""
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    start, end = text.find(TABLE_START), text.find(TABLE_END)
    if start < 0 or end < start:
        return False
    text = text[:start + len(TABLE_START)] + "\n" + table.rstrip("\n") + "\n" + text[end:]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    return True
