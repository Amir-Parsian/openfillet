"""Quote sheets: the results of ``estimate_cost`` (one process or a comparison) and
``estimate_assembly_cost`` as Markdown or CSV, to save in the project folder and share. Plain
formatting, no FreeCAD; the numbers are the results' own.
"""

from __future__ import annotations

import csv
import io
from typing import Any, Dict, List, Sequence

FORMATS = {".csv": "csv", ".md": "markdown", ".markdown": "markdown"}

LABELS = {"fdm": "FDM printing", "sla": "SLA printing", "metal_printing": "Metal printing", "cnc": "CNC milling", "cnc_turning": "CNC turning",
          "sheet_metal": "Sheet metal", "injection_molding": "Injection moulding"}


def _money(x: Any) -> str:
    return "%.2f" % float(x)


def _words(key: str) -> str:
    return key.replace("_", " ")


def _value(v: Any) -> str:
    if isinstance(v, float):
        return ("%.3f" % v).rstrip("0").rstrip(".")
    if isinstance(v, (list, tuple)):
        return " x ".join(_value(x) for x in v) if all(isinstance(x, (int, float)) for x in v) else ", ".join(
            _value(x) for x in v)
    return str(v)


def _table(head: Sequence[str], rows: Sequence[Sequence[Any]], right: Sequence[int] = ()) -> List[str]:
    out = ["| " + " | ".join(head) + " |",
           "|" + "|".join("---:" if i in right else "---" for i in range(len(head))) + "|"]
    for row in rows:
        out.append("| " + " | ".join(str(c).replace("|", "\\|") for c in row) + " |")
    return out + [""]


def _csv(rows: Sequence[Sequence[Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def kind(result: Dict[str, Any]) -> str:
    if "parts" in result and "batches" in result:
        return "assembly"
    if "comparison" in result:
        return "compare"
    return "part"


# --------------------------------------------------------------------------------------------
# one part, one process
# --------------------------------------------------------------------------------------------

def _part_md(res: Dict[str, Any], title: str) -> List[str]:
    cur = res["currency"]
    lines = ["# Cost estimate: %s, %s" % (title, LABELS.get(res["process"], res["process"])), "",
             "> %s" % res["estimate_only"], ""]
    m = res.get("material") or {}
    if m:
        price = (", %s %s per kg (%s)" % (_money(m["price_per_kg"]), cur, m.get("price_source", ""))
                 if "price_per_kg" in m else "")
        lines += ["Material: %s (%s)%s. Currency: %s." % (m["name"], m.get("source", ""), price, cur), ""]
    lines += ["## Price per batch", ""]
    lines += _table(["Quantity", "Per part", "Total", "Of which batch costs, per part"],
                    [[b["quantity"], _money(b["per_part"]), _money(b["total"]), _money(b["setup_share_per_part"])]
                     for b in res["batches"]], right=(0, 1, 2, 3))
    if res.get("repeat_batches"):
        lines += ["Repeat batches, without the mould:", ""]
        lines += _table(["Quantity", "Per part", "Total"],
                        [[b["quantity"], _money(b["per_part"]), _money(b["total"])] for b in res["repeat_batches"]],
                        right=(0, 1, 2))
    lines += ["## Breakdown", ""]
    rows = [["each part", _words(k), _money(v)] for k, v in res["per_part_costs"].items()]
    rows += [["each batch", _words(k), _money(v)] for k, v in res["per_batch_costs"].items()]
    lines += _table(["Paid for", "Item", "Cost (%s)" % cur], rows, right=(2,))
    if res.get("details"):
        lines += ["## Measured", ""]
        lines += _table(["", "Value"], [[_words(k), _value(v)] for k, v in res["details"].items()])
    if res.get("rates"):
        lines += ["## Rates used", ""]
        lines += _table(["Rate", "Value"], [[k, _value(v)] for k, v in res["rates"].items()], right=(1,))
    if res.get("notes"):
        lines += ["## Notes", ""] + ["- %s" % n for n in res["notes"]] + [""]
    return lines


def _part_csv(res: Dict[str, Any]) -> List[List[Any]]:
    part = list(res["per_part_costs"])
    batch = list(res["per_batch_costs"])
    head = (["process", "quantity", "per_part", "total"] + ["part: %s" % k for k in part]
            + ["batch: %s" % k for k in batch] + ["currency"])
    rows: List[List[Any]] = [head]
    for b in res["batches"]:
        rows.append([res["process"], b["quantity"], _money(b["per_part"]), _money(b["total"])]
                    + [_money(res["per_part_costs"][k]) for k in part]
                    + [_money(res["per_batch_costs"][k]) for k in batch] + [res["currency"]])
    return rows


# --------------------------------------------------------------------------------------------
# a comparison
# --------------------------------------------------------------------------------------------

def _procs(res: Dict[str, Any]) -> List[str]:
    return list(res["processes"])


def _per_part(res: Dict[str, Any], q: int) -> Dict[str, float]:
    for c in res["comparison"]:
        if c["quantity"] == q:
            return {x["process"]: x["per_part"] for x in c["ranking"]}
    return {}


def _compare_md(res: Dict[str, Any], title: str) -> List[str]:
    cur = res["currency"]
    procs = _procs(res)
    lines = ["# Cost comparison: %s" % title, "", "> %s" % res["estimate_only"], "",
             "Price per part (%s) by batch size; the cheapest is marked." % cur, ""]
    rows = []
    for c in res["comparison"]:
        prices = _per_part(res, c["quantity"])
        rows.append([c["quantity"]] + [("**%s**" if p == c["cheapest"] else "%s") % _money(prices[p]) for p in procs]
                    + [LABELS.get(c["cheapest"], c["cheapest"])])
    lines += _table(["Quantity"] + [LABELS.get(p, p) for p in procs] + ["Cheapest"], rows,
                    right=tuple(range(len(procs) + 1)))
    lines += ["## Materials", ""]
    lines += _table(["Process", "Material", "Price per kg"],
                    [[LABELS.get(p, p), res["processes"][p]["material"]["name"],
                      _money(res["processes"][p]["material"]["price_per_kg"])
                      if "price_per_kg" in res["processes"][p]["material"] else ""] for p in procs], right=(2,))
    if res.get("molding_break_even"):
        mould = res["processes"].get("injection_molding", {}).get("mould_cost")
        lines += ["## Injection moulding break-even", ""]
        if mould is not None:
            lines += ["The mould costs about %s %s." % (_money(mould), cur), ""]
        lines += _table(["Against", "Moulding is cheaper from"],
                        [[LABELS.get(x["against"], x["against"]),
                          "%d parts" % x["from_quantity"] if x["from_quantity"] else "never"]
                         for x in res["molding_break_even"]], right=(1,))
    if res.get("skipped"):
        lines += ["## Left out", ""] + ["- %s: %s" % (LABELS.get(s["process"], s["process"]), s["reason"])
                                         for s in res["skipped"]] + [""]
    if res.get("note"):
        lines += ["%s." % res["note"].rstrip("."), ""]
    return lines


def _compare_csv(res: Dict[str, Any]) -> List[List[Any]]:
    procs = _procs(res)
    rows: List[List[Any]] = [["quantity"] + ["%s per_part" % p for p in procs] + ["cheapest", "currency"]]
    for c in res["comparison"]:
        prices = _per_part(res, c["quantity"])
        rows.append([c["quantity"]] + [_money(prices[p]) for p in procs] + [c["cheapest"], res["currency"]])
    return rows


# --------------------------------------------------------------------------------------------
# an assembly
# --------------------------------------------------------------------------------------------

def _how(p: Dict[str, Any], cur: str) -> str:
    if p["kind"] == "made":
        return "%s, %s" % (LABELS.get(p["process"], p["process"]), p.get("material", ""))
    return "bought at %s %s each" % (_money(p["unit_price"]), cur)


def _assembly_md(res: Dict[str, Any], title: str) -> List[str]:
    cur = res["currency"]
    ns = [b["assemblies"] for b in res["batches"]]
    lines = ["# Cost estimate: %s (assembly)" % title, "", "> %s" % res["estimate_only"], "",
             "## Price per batch of assemblies (%s)" % cur, ""]
    lines += _table(["Assemblies", "Per assembly", "Total", "Made parts", "Bought parts", "Assembly labour"],
                    [[b["assemblies"], _money(b["per_assembly"]), _money(b["total"]), _money(b["made_parts"]),
                      _money(b["bought_parts"]), _money(b["assembly_labour"])] for b in res["batches"]],
                    right=(0, 1, 2, 3, 4, 5))
    lines += ["## Parts: cost per assembly (%s)" % cur, ""]
    rows = []
    for p in res["parts"]:
        rows.append([p["item"], p["label"], p["quantity"], _how(p, cur)] + [_money(c["per_assembly"]) for c in p["cost"]])
    lines += _table(["Item", "Part", "Qty", "Made or bought"] + ["at %d" % n for n in ns], rows,
                    right=tuple([0, 2] + list(range(4, 4 + len(ns)))))
    labour = res.get("assembly_labour") or {}
    if labour:
        lines += ["Assembly labour: %s s per assembly at %s %s per hour." % (
            labour["seconds_per_assembly"], _value(labour["rate"]), cur), ""]
    if res.get("not_estimated"):
        lines += ["## Not estimated (left out of the totals)", ""]
        lines += ["- %s: %s" % (x["label"], x["reason"]) for x in res["not_estimated"]] + [""]
    notes = [n for p in res["parts"] for n in p.get("notes", []) if "assumed" in n]
    if notes:
        lines += ["## Assumptions", ""] + ["- %s" % n for n in sorted(set(notes))] + [""]
    return lines


def _assembly_csv(res: Dict[str, Any]) -> List[List[Any]]:
    ns = [b["assemblies"] for b in res["batches"]]
    rows: List[List[Any]] = [["item", "part", "quantity", "kind", "process", "material", "unit_price"]
                             + ["cost_per_assembly_at_%d" % n for n in ns] + ["currency"]]
    for p in res["parts"]:
        rows.append([p["item"], p["label"], p["quantity"], p["kind"], p.get("process", ""), p.get("material", ""),
                     _money(p["unit_price"]) if "unit_price" in p else ""]
                    + [_money(c["per_assembly"]) for c in p["cost"]] + [res["currency"]])
    rows.append(["", "assembly labour", "", "", "", "", ""]
                + [_money(b["assembly_labour"] / b["assemblies"]) for b in res["batches"]] + [res["currency"]])
    rows.append(["", "total per assembly", "", "", "", "", ""]
                + [_money(b["per_assembly"]) for b in res["batches"]] + [res["currency"]])
    return rows


# --------------------------------------------------------------------------------------------

def render(result: Dict[str, Any], fmt: str, title: str) -> str:
    """The quote sheet of an estimate_cost or estimate_assembly_cost result, as 'markdown' or 'csv'."""
    k = kind(result)
    if fmt == "csv":
        rows = {"part": _part_csv, "compare": _compare_csv, "assembly": _assembly_csv}[k](result)
        return _csv(rows)
    lines = {"part": _part_md, "compare": _compare_md, "assembly": _assembly_md}[k](result, title)
    return "\n".join(lines).rstrip("\n") + "\n"
