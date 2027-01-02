"""design_requirements and check_requirements: what a part has to do, and whether it does.

The requirements are kept in the document (:mod:`requirements`, :mod:`requirements_check`), so they stay with
the model and can be checked again after every change. What the user said, what they accepted and what was
only assumed are kept apart throughout, and nothing is made easier without the user saying so.
"""

from __future__ import annotations

import copy
import datetime
import time
from typing import Any, Dict, List, Optional

from ..untrusted import clean
from . import fem_tools, studies
from . import requirements as rq
from . import requirements_check as rc
from . import variant_more as vm
from .fc import FreeCADContext
from .redesign import Halted
from .registry import (ToolError, ToolOutput, ToolRegistry, array, boolean, enum, num, object_schema, string,
                       without_descriptions)

PLASTIC_MAX_GPA = 20.0  # softer than this is taken for a plastic (aluminium has 69 GPa, glass-filled nylon 10)
PROCESSES = ["FDM", "SLA", "cnc_milling", "sheet_metal", "injection_molding"]
PROCESS_KEYS = {"FDM": ("build_direction", "nozzle_diameter", "min_wall", "max_overhang_angle", "max_bridge", "min_feature",
                        "printer"),
                "SLA": ("build_direction", "min_wall", "max_overhang_angle", "min_feature", "printer"),
                "cnc_milling": ("tool_diameter", "max_depth_ratio", "min_wall"),
                "sheet_metal": ("sheet_thickness", "min_bend_radius_ratio"),
                "injection_molding": ("pull_direction", "min_draft", "min_wall")}


def _now() -> str:
    return datetime.datetime.now().replace(microsecond=0).isoformat(" ")


def up_to_date(ctx: Any, store: Dict[str, Any]) -> Dict[str, str]:
    """Put the faces of every load case under the names they have now (face numbers move when the part
    changes). Returns {case id: reason} for the cases where that cannot be done; those stay as they were."""
    lost: Dict[str, str] = {}
    if not store["cases"]:
        return lost
    try:
        shape = fem_tools.solid_of(rc.part_of(ctx, store))
    except ToolError as exc:
        return {c["id"]: str(exc) for c in store["cases"]}
    faces, box = rc.faces_of(shape), rc.box_of(shape)
    for case in store["cases"]:
        try:
            names, _remarks = rc.now_called(case, faces, box)
        except ToolError as exc:
            lost[case["id"]] = str(exc)
            continue
        case["setup"] = rq.with_faces(case["setup"], names)
        if case.get("drop"):
            case["drop"]["impact_faces"] = [names.get(f, f) for f in case["drop"]["impact_faces"]]
        case["faces"], case["box"] = {now: faces[now] for now in names.values()}, box
    return lost


# ----------------------------------------------------------------------
# what the tools and the web app's panel show
# ----------------------------------------------------------------------

def _load_text(load: Dict[str, Any]) -> str:
    where = " on %s" % ", ".join(load.get("faces") or [])
    if load.get("moment") is not None:
        return "moment [%s] N·m%s" % (", ".join("%g" % c for c in load["moment"]), where)
    if load.get("pressure") is not None:
        return "%g MPa%s" % (load["pressure"], where)
    if load.get("torque") is not None:
        return "%g N·m%s" % (load["torque"], where)
    along = load.get("direction")
    return "%g N%s%s%s" % (load.get("force") or 0.0, where,
                           " along [%s]" % ", ".join("%.3g" % c for c in along) if along else " pushing into it",
                           " at [%s]" % ", ".join("%.4g" % c for c in load["point"]) if load.get("point") else "")


def setup_text(case: Dict[str, Any]) -> str:
    """A load case in words."""
    if case.get("drop"):
        return "falls %g mm onto %s" % (case["drop"]["height_mm"], ", ".join(case["drop"]["impact_faces"]))
    setup, parts = case["setup"], []
    parts += [_load_text(load) for load in setup.get("loads") or []]
    if setup.get("gravity"):
        parts.append("its own weight")
    if setup.get("rotation"):
        parts.append("turning at %g rpm" % setup["rotation"]["rpm"])
    if setup.get("temperature_change"):
        parts.append("%+g K" % setup["temperature_change"])
    if setup.get("displacements"):
        parts.append("faces moved: %s" % ", ".join(f for m in setup["displacements"] for f in m["faces"]))
    held = list(setup.get("fixed_faces") or [])
    if held:
        parts.append("held at %s" % ", ".join(held))
    for s in setup.get("supports") or []:
        parts.append("%s held in %s" % (", ".join(s["faces"]), ", ".join(s["fix"])))
    for key, words in (("springs", "on springs"), ("symmetry_faces", "symmetry")):
        names = [f for s in setup.get(key) or [] for f in (s["faces"] if isinstance(s, dict) else [s])]
        if names:
            parts.append("%s: %s" % (words, ", ".join(names)))
    spread = case.get("spread")
    if spread:
        parts.append("%g × strength, %g × stiffness%s" % (spread.get("strength", 1), spread.get("stiffness", 1),
                                                         ", dimensions at their tolerance" if spread.get("tolerance") else ""))
    return "; ".join(parts)


def public(ctx: Any, store: Dict[str, Any]) -> Dict[str, Any]:
    """The requirements as the tools and the panel show them, the user's own and the assumed ones apart."""
    limits = [{"name": k, "title": rq.LIMITS[k][2], "op": rq.LIMITS[k][0], "value": v, "unit": rq.LIMITS[k][1],
               "origin": "a limit I assumed" if k in store["assumed_limits"] else "yours"}
              for k, v in store["limits"].items()]
    if store["cases"] and "min_safety_factor" not in store["limits"]:
        limits.insert(0, {"name": "min_safety_factor", "title": "Safety factor", "op": "min", "value": rq.DEFAULT_SAFETY_FACTOR,
                          "unit": "", "origin": "a limit I assumed"})
    cases = []
    for c in store["cases"]:
        item = {"id": c["id"], "name": c["name"], "status": c["status"], "origin": rq.ORIGIN[c["status"]],
                "load": setup_text(c), "limits": {n: rq.case_limit(store, c, n) for n in rq.CASE_LIMITS
                                                  if rq.case_limit(store, c, n) is not None} if rc.carries(c) else {}}
        if c.get("why"):
            item["why"] = c["why"]
        cases.append(item)
    out: Dict[str, Any] = {"object": store["object"], "use": store["use"], "limits": limits,
                           "other_limits": list(store["other_limits"]), "cost": store["cost"], "process": store["process"],
                           "process_text": rq.process_text(store["process"]), "cases": cases,
                           "relaxed": list(store["history"])}
    last = store.get("last")
    if last:
        out["last_check"] = dict({k: v for k, v in last.items() if k not in ("fingerprint", "signature")},
                                 stale=rc.is_stale(ctx, store))
    return out


def panel(ctx: Any) -> Dict[str, Any]:
    """For the web app: the requirements of the open document, or {} when it has none. Each case also has
    its loads as they are stored, for the page to change their size."""
    store = rc.load(ctx)
    if rq.is_empty(store):
        return {}
    out = show(ctx, store)
    for item, case in zip(out["cases"], store["cases"]):
        item["loads"] = case["setup"].get("loads") or []
        if case.get("drop"):
            item["drop_height_mm"] = case["drop"]["height_mm"]
    return out


def show(ctx: Any, store: Dict[str, Any]) -> Dict[str, Any]:
    """public() with today's face names, and a note on each case whose faces were not found."""
    stale = rc.is_stale(ctx, store)  # before the faces are renamed: that is no change of the requirements
    lost = up_to_date(ctx, store) if studies._document(ctx) is not None else {}
    out = public(ctx, store)
    if "last_check" in out:
        out["last_check"]["stale"] = stale
    for item in out["cases"]:
        if item["id"] in lost:
            item["problem"] = lost[item["id"]]
    return out


def context_line(ctx: Any) -> str:
    """One line for the copilot's view of the document, "" without requirements."""
    store = rc.load(ctx)
    if rq.is_empty(store):
        return ""
    last, open_ = store.get("last"), sum(1 for c in store["cases"] if c["status"] == rq.PROPOSED)
    text = "design requirements: %d load case%s, %d limit%s for %s" % (
        len(store["cases"]), "" if len(store["cases"]) == 1 else "s", len(store["limits"]) + len(store["other_limits"]),
        "" if len(store["limits"]) + len(store["other_limits"]) == 1 else "s", clean(store["object"] or "no part"))
    if open_:
        text += " (%d load case%s only assumed, not confirmed by the user)" % (open_, "" if open_ == 1 else "s")
    if not last:
        return text + "; never checked"
    return text + "; last check: requirements %s, assumed cases %s%s" % (
        clean(str(last.get("requirements"))), clean(str(last.get("assumed_cases"))),
        "; OUT OF DATE, the part or the requirements changed since: run check_requirements" if rc.is_stale(ctx, store) else "")


# ----------------------------------------------------------------------
# design_requirements
# ----------------------------------------------------------------------

def _put_case(ctx: FreeCADContext, store: Dict[str, Any], item: Dict[str, Any], shape: Any, lost: Dict[str, str]
              ) -> Dict[str, Any]:
    """Add a load case, or change the one with the given id. ``lost``: cases whose faces were not found."""
    mine = bool(item.get("from_user"))
    given = {k: item[k] for k in rq.SETUP_KEYS if item.get(k) is not None}
    if item.get("study"):
        study = studies.find(studies.load(ctx)["studies"], item["study"])
        if study["tool"] != "analyze_stress":
            raise ToolError("study %s is a run of %s; a load case needs one of analyze_stress" % (study["id"], study["tool"]))
        given = dict(rq.clean_setup(study["arguments"]), **given)
    if item.get("id"):
        case = rq.find_case(store, item["id"])
        if case["id"] in lost and not (rq.held_faces(given) and given.get("loads")):
            raise ToolError("%s: %s. Give its supports and loads again" % (case["name"], lost[case["id"]]))
        if case["setup"] or given:
            case["setup"] = rq.clean_setup(dict(case["setup"], **given))
        if mine and case["status"] != rq.GIVEN:
            case["status"], case["why"] = rq.GIVEN, ""
    else:
        if len(store["cases"]) >= rq.MAX_CASES:
            raise ToolError("there are %d load cases already; remove some first" % len(store["cases"]))
        case = {"id": rq.new_id(store), "name": "", "status": rq.GIVEN if mine else rq.PROPOSED, "kind": "stated" if mine else "other",
                "of": "", "why": "", "setup": rq.clean_setup(given), "limits": {}}
        store["cases"].append(case)
    if item.get("name"):
        case["name"] = str(item["name"]).strip()[:80]
    case["name"] = case["name"] or "Load case %s" % case["id"][1:]
    if item.get("why"):
        case["why"] = str(item["why"]).strip()[:300]
    for name in rq.CASE_LIMITS:
        if item.get(name) is not None:
            case["limits"][name] = float(item[name])
    if item.get("drop_height_mm") is not None:
        if not case.get("drop"):
            raise ToolError("drop_height_mm belongs to a drop case, as design_requirements proposes for a part that is "
                            "carried around; for another drop use analyze_vibration")
        case["drop"]["height_mm"] = float(item["drop_height_mm"])
    for key in ("strength", "stiffness"):
        if item.get(key + "_factor") is not None:
            case.setdefault("spread", {})[key] = float(item[key + "_factor"])
    if not case.get("drop") and not rq.held_faces(case["setup"]) and not case["setup"].get("displacements") \
            and not case["setup"].get("symmetry_faces"):
        raise ToolError("%s: say how the part is held (fixed_faces or supports)" % case["name"])
    rc.remember_faces(case, shape)
    return case


def _set(ctx: FreeCADContext, a: Dict[str, Any], store: Dict[str, Any], lost: Dict[str, str]) -> List[str]:
    done: List[str] = []
    if a.get("object"):
        store["object"] = ctx.get(a["object"]).Name
    if a.get("use"):
        store["use"] = str(a["use"]).strip()[:500]
        done.append("use: %s" % store["use"])
    limits = {k: v for k, v in (a.get("limits") or {}).items() if v is not None}
    assumed = [str(n) for n in a.get("assumed") or []]
    unknown = [n for n in assumed if n not in rq.LIMITS]
    if unknown:
        raise ToolError("assumed: %s is not a limit (%s)" % (", ".join(unknown), ", ".join(rq.LIMITS)))
    for name, value in limits.items():
        store["limits"][name] = float(value)
        store["assumed_limits"] = [n for n in store["assumed_limits"] if n != name] + ([name] if name in assumed else [])
        unit = rq.LIMITS[name][1]
        done.append("%s %s %g%s%s" % (rq.LIMITS[name][2].lower(), "at least" if rq.LIMITS[name][0] == "min" else "at most", value,
                                      " " + unit if unit else "", " (assumed)" if name in assumed else ""))
    if a.get("other_limits") is not None:
        vm.parse_limits(a["other_limits"])
        store["other_limits"] = [str(t).strip() for t in a["other_limits"]]
        done += store["other_limits"]
    if a.get("cost"):
        store["cost"] = dict(store["cost"], **{k: v for k, v in a["cost"].items() if v is not None})
    if a.get("process"):
        rules = {k: v for k, v in a["process"].items() if v is not None}
        kind = rules.get("process") or store["process"].get("process")
        if not kind:
            raise ToolError("process: say which one (%s)" % ", ".join(PROCESSES))
        wrong = [k for k in rules if k != "process" and k not in PROCESS_KEYS[kind]]
        if wrong:
            raise ToolError("process: %s does not apply to %s (it takes %s)" % (", ".join(wrong), kind, ", ".join(PROCESS_KEYS[kind])))
        store["process"] = dict(store["process"] if kind == store["process"].get("process") else {}, **dict(rules, process=kind))
        done.append("made by %s" % rq.process_text(store["process"]))
    if a.get("cases"):
        shape = fem_tools.solid_of(rc.part_of(ctx, store))
        for item in a["cases"]:
            case = _put_case(ctx, store, item, shape, lost)
            done.append("%s %s: %s (%s)" % (case["id"], case["name"], setup_text(case), rq.ORIGIN[case["status"]]))
    return done


def _is_plastic(ctx: FreeCADContext, obj: Any) -> bool:
    try:
        material, _info = fem_tools.elastic_material(ctx, obj, {})
    except ToolError:
        return False
    return material.youngs_modulus_mpa / 1000.0 < PLASTIC_MAX_GPA


def _propose(ctx: FreeCADContext, store: Dict[str, Any]) -> List[str]:
    obj = rc.part_of(ctx, store)
    shape = fem_tools.solid_of(obj)
    faces, box = rc.faces_of(shape), rc.box_of(shape)
    store["cases"] = [c for c in store["cases"] if c["status"] != rq.PROPOSED or c.get("kind") == "other"]
    bases = []
    for case in store["cases"]:
        if case["status"] == rq.GIVEN:
            names, _remarks = rc.now_called(case, faces, box)
            bases.append(dict(case, setup=rq.with_faces(case["setup"], names)))
    _sheet, cells = rc.dimension_cells(ctx.active_doc())
    facts = {"faces": faces, "box": box, "plastic": _is_plastic(ctx, obj), "drop_faces": rc.drop_faces(shape),
             "parameters": any(unit for _cell, _value, unit in cells.values())}
    found, remarks = rq.propose(store["use"], str(store["process"].get("process", "")), bases, facts)
    known = {(c.get("kind"), c["name"]) for c in store["cases"]} | {tuple(r) for r in store["rejected"]}
    left_out = 0
    for case in found:
        if (case["kind"], case["name"]) in known:
            left_out += 1
            continue
        case = dict(case, id=rq.new_id(store), status=rq.PROPOSED)
        rc.remember_faces(case, shape)
        store["cases"].append(case)
    if left_out:
        remarks.append("%d that the user accepted or rejected before were not proposed again" % left_out)
    return remarks


def _ids(store: Dict[str, Any], a: Dict[str, Any], proposed: bool) -> List[Dict[str, Any]]:
    refs = [str(r) for r in a.get("items") or []]
    if not refs:
        raise ToolError("pass 'items': the ids of the load cases%s" % (", or ['all'] for every assumed one" if proposed else
                                                                      ", or the names of limits"))
    if proposed and [r.lower() for r in refs] == ["all"]:
        return [c for c in store["cases"] if c["status"] == rq.PROPOSED]
    return [rq.find_case(store, r) for r in refs]


def _need_user(a: Dict[str, Any], what: str) -> None:
    if not a.get("user_confirmed"):
        raise ToolError("only the user can %s: show them the load cases with their margins, ask, and pass user_confirmed=true "
                        "once they answered" % what)


def design_requirements(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    action = a.get("action") or "show"
    store = rc.load(ctx)
    if action == "show":
        if rq.is_empty(store):
            return {"summary": "No requirements yet: set what the part has to carry and its limits.", "cases": [], "limits": []}
        return dict(show(ctx, store), summary=context_line(ctx)[:1].upper() + context_line(ctx)[1:] + ".")
    lost = up_to_date(ctx, store)
    old, done, remarks = copy.deepcopy(store), [], []  # type: ignore[var-annotated]
    compare = old
    if action == "set":
        done = _set(ctx, a, store, lost)
        if not store["object"]:
            raise ToolError("pass 'object': the part that has to meet them")
    elif action == "propose":
        if a.get("use"):
            store["use"] = str(a["use"]).strip()[:500]
        if not store["use"]:
            raise ToolError("pass 'use': what the part is for and how it is used, in the user's words")
        compare = dict(old, cases=[c for c in old["cases"] if c["status"] != rq.PROPOSED or c.get("kind") == "other"])
        remarks = _propose(ctx, store)
    elif action in ("accept", "reject"):
        picked = _ids(store, a, True)
        _need_user(a, "%s an assumed load case" % action)
        wrong = [c["id"] for c in picked if c["status"] == rq.GIVEN]
        if wrong:
            raise ToolError("%s: these are the user's own, not assumptions" % ", ".join(wrong))
        for case in picked:
            done.append("%s %s %sed" % (case["id"], case["name"], action))
            if action == "accept":
                case["status"] = rq.ACCEPTED
            else:
                store["rejected"].append([case.get("kind", ""), case["name"]])
                store["cases"].remove(case)
    elif action == "remove":
        for ref in [str(r) for r in a.get("items") or []]:
            if ref in store["limits"]:
                del store["limits"][ref]
                store["assumed_limits"] = [n for n in store["assumed_limits"] if n != ref]
            elif ref in ("process", "cost"):
                store[ref] = {}
            elif ref in store["other_limits"]:
                store["other_limits"].remove(ref)
            else:
                store["cases"].remove(rq.find_case(store, ref))
            done.append("%s removed" % ref)
        if not done:
            raise ToolError("pass 'items': ids of load cases or names of limits (%s, process)" % ", ".join(rq.LIMITS))
    use_changed = bool(old["use"]) and store["use"] != old["use"] and any(c["status"] != rq.GIVEN for c in old["cases"])
    if use_changed and not a.get("user_confirmed"):
        raise ToolError("the load cases assumed so far come from the use %r. Another use makes others likely: ask the user, and "
                        "pass user_confirmed=true once they agreed" % old["use"])
    relaxed = rq.apply_changes(compare, store, bool(a.get("user_confirmed")), _now(), str(a.get("reason") or ""))
    if use_changed:
        store["history"].append({"when": _now(), "change": "use: %s → %s" % (old["use"], store["use"]), "why": ""})
    rc.save(ctx, store)
    out = public(ctx, store)
    out.pop("last_check", None)
    if action == "propose":
        new = [c for c in out["cases"] if c["status"] == rq.PROPOSED]
        out["summary"] = "%d assumed load case%s, worked out from the use. None of them is a requirement until it is accepted." % (
            len(new), "" if len(new) == 1 else "s") if new else "No load case to propose."
        if new:
            out["next"] = "Run check_requirements, show these with their margins as your assumptions, and ask the user which to " \
                          "accept, change or reject."
    else:
        out["summary"] = "; ".join(done) + "."
    if relaxed:
        out["relaxed_now"] = relaxed
    if remarks:
        out["remarks"] = remarks
    return out


# ----------------------------------------------------------------------
# check_requirements
# ----------------------------------------------------------------------

def keep_last(ctx: FreeCADContext, checker: rc.Checker, rows: List[Dict[str, Any]], mesh: str) -> None:
    """Remember the outcome of a whole check in the document."""
    store = rc.load(ctx)
    store["last"] = {"at": _now(), "mesh": mesh, "summary": rq.summary(checker.obj.Label, rows),
                     "requirements": rq.verdict(rows, "requirements"), "assumed_cases": rq.verdict(rows, "assumptions"),
                     "rows": [{k: v for k, v in r.items() if k not in ("value", "limit", "op")} for r in rows],
                     "fingerprint": studies.fingerprint(ctx, checker.obj.Name), "signature": rc.signature(store)}
    rc.save(ctx, store)


def ready(ctx: FreeCADContext) -> Dict[str, Any]:
    store = rc.load(ctx)
    if rq.is_empty(store):
        raise ToolError("there are no requirements yet: set them with design_requirements first (loads, supports, limits)")
    return store


def check_requirements(ctx: FreeCADContext, reg: ToolRegistry, a: Dict[str, Any]) -> Any:
    started = time.monotonic()
    store = ready(ctx)
    only: Optional[List[str]] = [rq.find_case(store, r)["id"] for r in a.get("only") or []] or None
    assumed = a.get("assumed_cases") is not False
    checker = rc.Checker(ctx, reg, store, assumed=assumed or bool(only), only=only)
    mesh = a.get("mesh") or "medium"
    try:
        rows = checker.rows(mesh)
    except Halted:
        raise ToolError("stopped before every requirement was checked")
    out = checker.report(rows, mesh, started)
    if only:
        out["note"] = "Only %s was checked, not the other requirements. %s" % (", ".join(only), out["note"])
    else:
        if not assumed and any(c["status"] == rq.PROPOSED for c in store["cases"]):
            out["not_checked"].insert(0, "the load cases I assumed (left out on request)")
        keep_last(ctx, checker, rows, mesh)
    return ToolOutput(out)


# ----------------------------------------------------------------------

def _bare(schema: Any) -> Any:
    """Another tool's schema without descriptions and defaults: a default would be taken for something said."""
    if isinstance(schema, dict):
        return {k: _bare(v) for k, v in schema.items() if k != "default"}
    return [_bare(v) for v in schema] if isinstance(schema, list) else schema


def register(reg: ToolRegistry) -> None:
    stress = reg.get("analyze_stress")
    known = _bare(without_descriptions(stress.parameters["properties"])) if stress is not None else {}
    setup = {k: known[k] for k in rq.SETUP_KEYS if k in known}
    case = object_schema(dict({
        "id": string("Change this case, e.g. L2; leave out to add one."),
        "name": string("Short name, e.g. 'Shelf load'."),
        "from_user": boolean("true only when the user stated this load; false: you assumed it, and it is shown as an "
                             "assumption."),
        "why": string("Assumed: why it is likely."),
        "study": string("Take loads and supports from this saved study, e.g. s2."),
        "drop_height_mm": num("A drop case: its height.", minimum=1),
        "strength_factor": num("Share of the material's book strength.", minimum=0.05, maximum=1),
        "stiffness_factor": num("Share of its stiffness.", minimum=0.05, maximum=1),
    }, **{n: num("This case's own limit.", minimum=0) for n in rq.CASE_LIMITS}, **setup), required=["from_user"])
    limits = {n: num("%s%s." % (title, " in " + unit if unit else ""), minimum=0)
              for n, (_op, unit, title, _each) in rq.LIMITS.items()}
    rules: Dict[str, Any] = {"process": enum("How it is made.", PROCESSES)}
    for name, keys in (("check_printability", PROCESS_KEYS["FDM"]),
                       ("check_manufacturability", PROCESS_KEYS["cnc_milling"] + PROCESS_KEYS["sheet_metal"]
                        + PROCESS_KEYS["injection_molding"])):
        tool = reg.get(name)
        for key in keys:
            if tool is not None and key not in rules:
                rules[key] = _bare(without_descriptions(tool.parameters["properties"][key]))

    @reg.tool(
        "design_requirements",
        """
        What a part has to do, kept in the document: load cases (loads and supports as in analyze_stress),
        smallest safety factor, largest deflection, buckling factor, lowest natural frequency, mass, cost,
        size, manufacturing process. set adds or changes them; take numbers from the user and mark what you
        chose yourself (from_user=false, assumed). propose works out load cases the user did not mention
        from the stated use (from the side, off centre, reversed, overload, weak material and thin
        tolerances, a drop): they stay assumptions until the user accepts them, so never call them the
        user's requirements. accept, reject and every change that asks for less (a lower safety factor, a
        smaller load, removing something) need user_confirmed=true, which you pass only after the user
        agreed in this conversation. When the part fails, change the part, not the requirement. Then run
        check_requirements, and improve_design if it fails.
        """,
        {
            "action": enum("What to do (default show).", ["show", "set", "propose", "accept", "reject", "remove"], default="show"),
            "object": string("set: the part (Body or solid) they apply to."),
            "use": string("What the part is for and how it is used, in the user's words."),
            "cases": array(case, "set: load cases to add or change."),
            "limits": object_schema(limits),
            "assumed": array({"type": "string"}, "Names of the limits in 'limits' that you chose, not the user."),
            "other_limits": array({"type": "string"}, "Limits on %s, e.g. ['size_x<=100'] (the whole list)." % ", ".join(vm.QUANTITIES)),
            "cost": object_schema({"quantity": {"type": "integer", "minimum": 1}, "process": string("As in estimate_cost."),
                                   "currency": {"type": "string"}}),
            "process": object_schema(rules),
            "items": array({"type": "string"}, "accept, reject, remove: case ids (accept and reject also take ['all']); "
                           "remove also takes names of limits."),
            "user_confirmed": boolean("true only when the user agreed to exactly this."),
            "reason": string("Why something was relaxed, in the user's words."),
        },
        mutates=False,  # kept with the document, outside its undo steps: undoing a change keeps what it has to meet
        category="inspect",
    )
    def _design_requirements(ctx: FreeCADContext, a: Dict[str, Any]):
        return design_requirements(ctx, a)

    @reg.tool(
        "check_requirements",
        """
        Check the part against everything design_requirements holds, with the real analyses: stress,
        deflection and buckling for each load case, natural frequency, mass, cost, size, process rules.
        Returns a table of pass or fail with margins (the user's own requirements and the assumed load
        cases apart), and what was not checked. Run it after setting requirements and after every change
        of the part. Show the user the table, say which cases are assumptions, and never say a part passes
        what is listed as not checked.
        """,
        {
            "mesh": enum("coarse for a quick look (default medium).", ["coarse", "medium", "fine"], default="medium"),
            "assumed_cases": boolean("Also check the load cases that are only assumed (default true)."),
            "only": array({"type": "string"}, "Check only these load cases, e.g. ['L2']."),
        },
        mutates=True,
        category="inspect",
    )
    def _check_requirements(ctx: FreeCADContext, a: Dict[str, Any]):
        return check_requirements(ctx, reg, a)
