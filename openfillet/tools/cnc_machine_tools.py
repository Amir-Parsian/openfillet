"""``cnc_machine``: the project's CNC machines, which ``generate_toolpaths`` posts for. They are kept in
``cnc-machines.json`` in the project folder; :mod:`openfillet.cam.machine` checks and uses them."""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Tuple

from ..cam import gcode, machine
from .fc import FreeCADContext
from .io_tools import resolve_path
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string


# controller first: it cannot be reset
ALL_FIELDS = list(machine.FIELDS) + [f for f in machine.LATHE_FIELDS if f not in machine.FIELDS and f != "type"]


def load_machines(ctx: FreeCADContext) -> Dict[str, Any]:
    """The project's machines file, checked: {"default", "machines"}; empty when there is none."""
    empty: Dict[str, Any] = {"default": None, "machines": {}}
    try:
        path = resolve_path(ctx, machine.MACHINES_FILE)
    except ToolError:
        return empty
    if not os.path.isfile(path):
        return empty
    try:
        with open(path, encoding="utf-8") as fh:
            return machine.check(json.load(fh))
    except (ValueError, OSError) as exc:
        raise ToolError("%s: %s; correct the file, or remove it" % (machine.MACHINES_FILE, exc))


def pick_machine(ctx: FreeCADContext, a: Dict[str, Any]) -> Tuple[str, Dict[str, Any], List[str]]:
    """The machine a generate_toolpaths call posts for: (name, settings, warnings). The one it names, else
    the project's default, unless the call asks for another controller; ("", {}, ...) for none."""
    given = (a.get("machine") or "").strip()
    if given.lower() == "none":
        return "", {}, []
    data = load_machines(ctx)
    name = machine.find(data["machines"], given) if given else data["default"]
    if given and name is None:
        raise ToolError("there is no machine %r in this project (%s); save it with cnc_machine first"
                        % (given, ", ".join(sorted(data["machines"])) or "none are saved"))
    if not name:
        return "", {}, []
    m = data["machines"][name]
    if machine.is_lathe(m):
        raise ToolError("%s is a lathe: use generate_lathe_program for it" % name)
    if a.get("post") and a["post"] != m["controller"]:
        why = "%s has the controller %s, not %s" % (name, m["controller"], a["post"])
        if given:
            raise ToolError("%s: leave out post" % why)
        return "", {}, ["%s: the program is for a %s controller in general, not for that machine" % (why, a["post"])]
    return name, m, []


def pick_lathe(ctx: FreeCADContext, a: Dict[str, Any]) -> Tuple[str, Dict[str, Any], List[str]]:
    """The same for a generate_lathe_program call: the lathe it names, else the project's default lathe."""
    given = (a.get("machine") or "").strip()
    if given.lower() == "none":
        return "", {}, []
    data = load_machines(ctx)
    lathes = sorted(n for n, m in data["machines"].items() if machine.is_lathe(m))
    name = machine.find(data["machines"], given) if given else data.get("default_lathe")
    if given and name not in lathes:
        raise ToolError("there is no lathe %r in this project (%s); save it with cnc_machine, type lathe"
                        % (given, ", ".join(lathes) or "none are saved"))
    if not name:
        return "", {}, []
    m = data["machines"][name]
    if a.get("post") and a["post"] != m["controller"]:
        why = "%s has the controller %s, not %s" % (name, m["controller"], a["post"])
        if given:
            raise ToolError("%s: leave out post" % why)
        return "", {}, ["%s: the program is for a %s controller in general, not for that lathe" % (why, a["post"])]
    return name, m, []


def cnc_machine(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    """Show, save or remove the project's machines."""
    data = load_machines(ctx)
    machines = data["machines"]
    settings = {k: a[k] for k in ALL_FIELDS if a.get(k) is not None}
    if a.get("type") == "lathe":
        settings["type"] = "lathe"
    reset = a.get("reset") or []
    given = (a.get("name") or "").strip()
    if not given and (settings or reset or a.get("remove") or a.get("default")):
        raise ToolError("give the machine's name")
    name = machine.find(machines, given) or given
    changed = False
    if a.get("remove"):
        if settings or reset or a.get("default"):
            raise ToolError("remove takes the name only")
        if name not in machines:
            raise ToolError("there is no machine %r in this project" % given)
        del machines[name]
        for key in ("default", "default_lathe"):
            if data.get(key) == name:
                data[key] = None
        changed = True
    elif settings or reset:
        new = {k: v for k, v in machines.get(name, {}).items() if k not in reset}
        new.update(settings)
        machines[name] = new
        key = "default_lathe" if machine.is_lathe(new) else "default"
        if all(n == name or machine.is_lathe(m) != machine.is_lathe(new) for n, m in machines.items()):
            data[key] = name
        changed = True
    elif given and name not in machines:
        raise ToolError("there is no machine %r in this project (%s); give its controller to save it"
                        % (given, ", ".join(sorted(machines)) or "none are saved"))
    key = "default_lathe" if machine.is_lathe(machines.get(name, {})) else "default"
    if a.get("default") and data.get(key) != name:
        data[key] = name
        changed = True
    if changed:
        try:
            data = machine.check(data)
        except ValueError as exc:
            raise ToolError(str(exc))
        path = resolve_path(ctx, machine.MACHINES_FILE)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({k: v for k, v in data.items() if v is not None}, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    out: Dict[str, Any] = {"file": machine.MACHINES_FILE, "changed": changed, "default": data["default"]}
    if data.get("default_lathe"):
        out["default_lathe"] = data["default_lathe"]
    saved = machine.find(data["machines"], given) if given else None
    if saved:
        m = data["machines"][saved]
        out.update({"name": saved, "machine": m})
        if a.get("sample"):
            out["sample"] = machine.sample(m, saved)
            out["note"] = ("compare the sample with a program that is known to run on this machine, above all its "
                           "first lines, tool change and end, before cutting with it")
    else:
        if a.get("sample"):
            raise ToolError("give the machine's name for a sample program")
        out["machines"] = data["machines"]
    return out


LATHE_TOOL_SIZES = {
    "nose_radius": num("Nose or corner radius, mm (lathe)."),
    "width": num("A grooving or parting tool's width, mm."),
    "reach": num("How deep it cuts, mm."),
    "min_bore": num("The smallest bore an internal tool enters, mm."),
    "bar": num("A boring bar's diameter, mm."),
}
LATHE_TOOL_ITEM = {"type": "object", "properties": dict(
    {"number": integer("T number."), "kind": enum("Kind.", list(machine.LATHE_TOOL)), "diameter": num("A drill's."),
     "pitch": num("A threading insert's.")}, **LATHE_TOOL_SIZES), "required": ["number", "kind"]}


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "cnc_machine",
        """
        The project's CNC machines, each with its controller and its own conventions and limits, kept in
        cnc-machines.json. generate_toolpaths posts for the default mill (the first one saved) or
        the one it names, generate_lathe_program for the default lathe (type lathe). With no arguments, shows them; with a name and settings, saves those and keeps the
        others. Take the values from the user or their machine's manual, and ask for what you don't know:
        never guess travel, tool numbers or start and end lines. sample shows a short program in the
        machine's format, for the user to compare with one that runs on it.
        """,
        {
            "name": string("The machine's name, e.g. 'Workshop Haas'."),
            "type": enum("mill (default) or lathe. A lathe takes controller (fanuc, haas, linuxcnc), speeds, tools, "
                         "units, coolant, work_offset, program_number, canned_cycles, lines and the lathe settings.",
                         ["mill", "lathe"]),
            "controller": enum("Its controller; needed for a new machine.", list(gcode.POSTS)),
            "travel": array({"type": "number"}, "Travel of X, Y and Z in mm; programs that move further get a "
                                                "warning.", minItems=3, maxItems=3),
            "max_rpm": num("Spindle's maximum speed."),
            "min_rpm": num("Spindle's minimum speed."),
            "max_feed": num("Fastest cutting feed in X and Y, mm/min."),
            "max_plunge": num("Fastest cutting feed in Z, mm/min."),
            "rapid_rate": num("Rapid speed, mm/min."),
            "acceleration": num("Acceleration, mm/s^2, for the time estimate."),
            "tools": array({"type": "object", "properties": {
                "number": integer("T number."), "kind": enum(
                    "Kind; the turning kinds are a lathe's.",
                    list(machine.TOOL_KINDS) + [k for k in machine.LATHE_TOOL if k not in machine.TOOL_KINDS]),
                "diameter": num("Diameter in mm (a tap's: its thread's)."),
                "pitch": num("A tap's or threading insert's pitch in mm."),
                **LATHE_TOOL_SIZES,
                "left_hand": boolean("A tap for left-hand threads."),
                "point": num("Length in mm of the point in front of a tap's threads; 0 for a flat end.")},
                "required": ["number", "kind"]},
                "The tools in its magazine (the whole list): programs use these T numbers."),
            "tool_change": enum("auto: T.. M6. pause: M0, for a change by hand.", list(machine.TOOL_CHANGES)),
            "length_offset": boolean("Use the control's tool length table (G43 H..)."),
            "work_offset": enum("Work offset the programs select.", list(machine.WORK_OFFSETS)),
            "retract": enum("Where Z goes before a tool change and at the end: just above the stock, or the "
                            "machine's top with G91 G28 Z0 or G53 G0 Z0 (after homing).", list(machine.RETRACTS)),
            "clearance": num("Height above the stock for moves across it, mm: above its clamps or vise jaws."),
            "spindle_wait": num("Seconds to wait for the spindle to reach its speed."),
            "canned_cycles": boolean("Drill with G81 and G83, turn with G71 and G70 (else written out as moves)."),
            "rigid_tapping": boolean("It can tap rigidly, the spindle and Z in step (fanuc, haas, linuxcnc). Ask; don't "
                                     "assume it."),
            "rigid_tap_m": integer("fanuc: the M code before the tapping cycle (default 29; 0 for none)."),
            "program_number": integer("O number (fanuc, haas), 1 to 7999; a second setup gets the next one."),
            "line_numbers": boolean("Number the lines (N10, N20 ...)."),
            "max_diameter": num("Lathe: largest diameter it turns, mm."),
            "max_length": num("Lathe: longest part it turns, mm."),
            "tool_change_at": array({"type": "number"}, "Lathe: [X diameter, Z] in mm from the work zero where the "
                                                        "turret turns (default: its home).", minItems=2, maxItems=2),
            "catcher_out": integer("Lathe: M code that puts the parts catcher out."),
            "catcher_in": integer("Lathe: M code that takes it back."),
            "units": enum("Program units.", list(gcode.UNITS)),
            "coolant": enum("Coolant the programs use.", list(gcode.COOLANTS)),
            "extension": enum("File extension.", list(machine.EXTENSIONS)),
            "start_lines": array({"type": "string"}, "Its own lines before the first tool, e.g. ['M10']."),
            "end_lines": array({"type": "string"}, "Its own lines after the spindle stops, e.g. ['G91 G28 Y0']."),
            "note": string("Anything to remember about it."),
            "reset": array({"type": "string", "enum": ALL_FIELDS[1:]},
                           "Settings to put back to the controller's default."),
            "default": boolean("Make it the project's default machine.", default=False),
            "sample": boolean("Also return a short sample program for it.", default=False),
            "remove": boolean("Forget this machine.", default=False),
        },
        category="inspect",
    )
    def _cnc_machine(ctx: FreeCADContext, a: Dict[str, Any]):
        return cnc_machine(ctx, a)
