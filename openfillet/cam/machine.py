"""One specific CNC machine: its controller, and what sets it apart from other machines with the same
controller. Saved machines make :mod:`openfillet.cam.gcode` post for that machine.

A project keeps its machines in ``cnc-machines.json`` (``MACHINES_FILE``)::

    {"default": "Shop VMC", "machines": {"Shop VMC": {"controller": "haas", "travel": [762, 406, 508], ...}}}

:func:`check` validates the file and :func:`check_machine` one machine; both raise ValueError with what is
wrong. A lathe (``"type": "lathe"``) has entries of its own (``LATHE_FIELDS``), and ``"default_lathe"`` names the
one :mod:`openfillet.cam.lathe` posts for. The values reach a program that moves a real machine, so nothing is guessed or passed over: an
unknown entry, a setting the controller has no code for, or a line of G-code that would change what the
rest of the program means is refused.

:func:`post_overrides` turns a machine into the entries of its controller's dialect it replaces,
:func:`defaults` into the arguments of generate_toolpaths it stands in for, :class:`ToolNumbers` gives
tools the numbers they have in its magazine, :func:`limit_feeds` keeps them within what its axes can do and
:func:`check_travel` compares a program with its travel. Pure Python.
"""

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import gcode, lathe
from .feeds import Speeds

MACHINES_FILE = "cnc-machines.json"
EXTENSIONS = (".nc", ".ngc", ".tap", ".gcode", ".cnc")
WORK_OFFSETS = ("none", "G54", "G55", "G56", "G57", "G58", "G59")
TOOL_CHANGES = ("auto", "pause")
RETRACTS = ("safe_height",) + gcode.RETRACTS
TOOL_KINDS = ("end mill", "face mill", "drill", "thread mill", "v-bit", "tap", "spot drill")
MAX_LINE = 80  # characters of an own line: Grbl's limit
SAME_DIAMETER = 0.011  # mm: 3.175 and 3.18 are the same tool
SAME_PITCH = 0.004  # mm: 24 threads per inch are 1.058 or 1.06 mm; 1.25 mm and 20 per inch are not the same

# number entries: lowest and highest value
NUMBERS: Dict[str, Tuple[float, float]] = {
    "max_rpm": (100, 200000), "min_rpm": (0, 200000), "max_feed": (1, 200000), "max_plunge": (1, 200000),
    "rapid_rate": (100, 200000), "acceleration": (0, 50000), "spindle_wait": (0, 120), "clearance": (1, 500)}
INTEGERS: Dict[str, Tuple[int, int]] = {"program_number": (1, 7999),  # from 8000 on they can be protected
                                        "rigid_tap_m": (0, 999)}
FLAGS = ("length_offset", "canned_cycles", "line_numbers", "rigid_tapping")
CHOICES: Dict[str, Sequence[str]] = {
    "controller": gcode.POSTS, "extension": EXTENSIONS, "units": gcode.UNITS, "coolant": gcode.COOLANTS,
    "work_offset": WORK_OFFSETS, "tool_change": TOOL_CHANGES, "retract": RETRACTS}
FIELDS = tuple(CHOICES) + tuple(NUMBERS) + tuple(INTEGERS) + FLAGS + (
    "travel", "tools", "start_lines", "end_lines", "note")
# what generate_toolpaths takes from the machine when the call does not say
CALL_DEFAULTS = ("units", "coolant", "clearance", "max_rpm", "min_rpm", "rapid_rate", "acceleration")

# settings a controller has no (safe) code for: {controller: {(entry, value or None for any): why}}
_NO_NUMBER = "it has no program numbers"
_MACH_DWELL = "its G4 counts seconds or milliseconds by a setting of its own; set the spindle's delay in Mach"
_MACH_TAP = "whether it can depends on the motion controller and spindle drive, and so does the code"
_NO_TAP_M = "its rigid tapping is not called with an M code"
UNSUPPORTED: Dict[str, Dict[Tuple[str, Any], str]] = {
    "grbl": {("length_offset", True): "it has no tool length table (G43 H)", ("program_number", None): _NO_NUMBER,
             ("rigid_tapping", True): "it has no tapping cycle", ("rigid_tap_m", None): _NO_TAP_M},
    "linuxcnc": {("program_number", None): _NO_NUMBER, ("rigid_tap_m", None): _NO_TAP_M},
    "haas": {("rigid_tap_m", None): _NO_TAP_M},
    "mach3": {("program_number", None): _NO_NUMBER, ("spindle_wait", None): _MACH_DWELL,
              ("rigid_tapping", True): _MACH_TAP, ("rigid_tap_m", None): _NO_TAP_M},
    "mach4": {("program_number", None): _NO_NUMBER, ("spindle_wait", None): _MACH_DWELL,
              ("rigid_tapping", True): _MACH_TAP, ("rigid_tap_m", None): _NO_TAP_M},
    "marlin": {("length_offset", True): "it has no tool length table (G43 H)",
               ("canned_cycles", True): "it has no drilling cycles",
               ("line_numbers", True): "it takes N numbers for its serial protocol and then expects checksums",
               ("program_number", None): _NO_NUMBER,
               ("rigid_tapping", True): "it has no tapping cycle", ("rigid_tap_m", None): _NO_TAP_M,
               ("tool_change", "auto"): "it has no M6",
               ("retract", "G28"): "its G28 homes the axes, which can drive the tool down into the work",
               ("retract", "G53"): "it has machine coordinates only in some builds",
               ("work_offset", None): "it has work offsets only in some builds"},
}

# G-words an own line may hold; the others would change what the rest of the program means (units,
# distance mode, offsets, planes) or cut without the checks the toolpaths get
LINE_G = frozenset({0, 4, 28, 30, 53, 65, 91})
LINE_M_REFUSED = {2: "ends the program", 30: "ends the program", 99: "ends the program", 6: "changes the tool",
                  98: "calls a subprogram that is not in this file"}
_TOKEN = re.compile(r"([A-Z])([-+]?(?:\d+\.?\d*|\.\d+))")


def _number(name: str, v: Any, low: float, high: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError("%s is a number" % name)
    if not low <= v <= high:
        raise ValueError("%s is between %g and %g, not %g" % (name, low, high, v))
    return v


def _text(name: str, v: Any, longest: int = 200) -> str:
    if not isinstance(v, str) or not v.strip() or not v.isprintable():
        raise ValueError("%s is a line of text" % name)
    if len(v.strip()) > longest:
        raise ValueError("%s is at most %d characters" % (name, longest))
    return v.strip()


def check_line(line: Any, name: str) -> str:
    """A line of G-code for the start or end of every program, in capitals; ValueError when it is not one
    or when it could change how the rest of the program reads or moves."""
    if not isinstance(line, str):
        raise ValueError("%s is a list of lines of G-code" % name)
    text = re.sub(r"\s+", " ", line.strip().upper())
    if not text or len(text) > MAX_LINE or not text.isascii():
        raise ValueError("%s: a line has 1 to %d plain characters" % (name, MAX_LINE))
    code = text.replace(" ", "")
    words = _TOKEN.findall(code)
    if not words or "".join(a + b for a, b in words) != code:
        raise ValueError("%s: %r is not a line of G-code such as 'M8' or 'G53 G0 X0 Y0' (one line each, without "
                         "comments)" % (name, line))
    letters = {a for a, _ in words}
    g = [float(b) for a, b in words if a == "G"]
    for v in g:
        if v not in LINE_G:
            raise ValueError("%s: G%g is not allowed in %r; an own line can hold M codes, G0 in X and Y, G4, G53 G0, "
                             "G91 G28 or G30, and G65" % (name, v, line))
    for a, b in words:
        if a == "M" and float(b) in LINE_M_REFUSED:
            raise ValueError("%s: M%g %s; it does not belong in %r" % (name, float(b), LINE_M_REFUSED[int(float(b))], line))
    if letters & {"O", "N"}:
        raise ValueError("%s: %r has a program or line number; those are written by the post" % (name, line))
    axes = letters & set("XYZABC")
    home = bool({28.0, 30.0} & set(g))
    if home and axes and 91.0 not in g:
        raise ValueError("%s: %r goes by way of a point on the work; write G91 before it on the same line "
                         "('G91 G28 Y0')" % (name, line))
    if 91.0 in g and not home:
        raise ValueError("%s: G91 is allowed only with G28 or G30, in %r" % (name, line))
    if axes and not set(g) & {0.0, 4.0, 28.0, 30.0, 53.0, 65.0}:
        raise ValueError("%s: %r moves without a G0" % (name, line))
    if "Z" in letters and not (home or 53.0 in g or 65.0 in g):
        raise ValueError("%s: %r moves Z in the work's coordinates, which can hit the work; use G53 G0 Z or G91 G28 Z"
                         % (name, line))
    return text


def _check_numbers(line: str, name: str, controller: str) -> None:
    """A dwell in the controller's own form, and decimal points where a number without one means microns."""
    d = gcode.DIALECTS[controller]
    words = _TOKEN.findall(line.replace(" ", ""))
    if ("G", "4") in words or ("G", "04") in words:
        if not d["dwell"]:
            raise ValueError("%s: G4 is not allowed on %s: %s" % (name, d["name"], _MACH_DWELL))
        example = d["dwell"] % ("2." if d.get("points") else "2")
        letter = example.split()[1][0]
        if [a for a, _ in words if a != "G"] != [letter] or d.get("points") and "." not in words[-1][1]:
            raise ValueError("%s: write a dwell on its own line, on %s as %r for 2 seconds, not %r"
                             % (name, d["name"], example, line))
    if d.get("points") and any(a in "XYZABC" and "." not in b and float(b) for a, b in words):
        raise ValueError("%s: give the coordinates in %r a decimal point: %s can read X100 as 0.1 mm"
                         % (name, line, d["name"]))


def check_tools(tools: Any) -> List[Dict[str, Any]]:
    """The tools in a machine's magazine: [{"number", "kind", "diameter"}], by number; a tap also has its
    "pitch" and, for left-hand threads, "left_hand": true. "point" is the length of a tap's pointed end."""
    if not isinstance(tools, list):
        raise ValueError("tools is a list of {number, kind, diameter}")
    out: Dict[int, Dict[str, Any]] = {}
    for t in tools:
        if not isinstance(t, dict) or set(t) - {"number", "kind", "diameter", "pitch", "left_hand", "point"}:
            raise ValueError("a tool has a number, a kind and a diameter, and a tap a pitch")
        number = _number("a tool's number", t.get("number"), 1, 999)
        if number != int(number):
            raise ValueError("a tool's number is a whole number")
        if t.get("kind") not in TOOL_KINDS:
            raise ValueError("tool %d: kind is one of %s" % (number, ", ".join(TOOL_KINDS)))
        if int(number) in out:
            raise ValueError("tool number %d is given twice" % number)
        out[int(number)] = {"number": int(number), "kind": t["kind"],
                            "diameter": _number("tool %d's diameter" % number, t.get("diameter"), 0.1, 200)}
        if t["kind"] == "tap":
            out[int(number)]["pitch"] = _number("tap %d's pitch in mm (25.4 / threads per inch)" % number,
                                                t.get("pitch"), 0.1, 12)
            if t.get("left_hand") not in (None, True, False):
                raise ValueError("tool %d: left_hand is true or false" % number)
            if t.get("left_hand"):
                out[int(number)]["left_hand"] = True
            if t.get("point") is not None:
                out[int(number)]["point"] = _number("tap %d's point in mm" % number, t["point"], 0, 20)
        elif t.get("pitch") is not None or t.get("left_hand") or t.get("point") is not None:
            raise ValueError("tool %d: only a tap has a pitch or a point, or is left-hand" % number)
    return [out[n] for n in sorted(out)]


# ----------------------------------------------------------------------
# lathes
# ----------------------------------------------------------------------

LATHE_CHOICES: Dict[str, Sequence[str]] = {"type": ("lathe",), "controller": lathe.POSTS, "extension": EXTENSIONS,
                                           "units": gcode.UNITS, "coolant": gcode.COOLANTS, "work_offset": WORK_OFFSETS}
LATHE_NUMBERS: Dict[str, Tuple[float, float]] = {
    "max_rpm": (100, 200000), "min_rpm": (0, 200000), "max_feed": (1, 200000), "rapid_rate": (100, 200000),
    "max_diameter": (1, 10000), "max_length": (1, 100000)}
LATHE_INTEGERS: Dict[str, Tuple[int, int]] = {"program_number": (1, 7999), "catcher_out": (3, 999), "catcher_in": (3, 999)}
LATHE_FIELDS = tuple(LATHE_CHOICES) + tuple(LATHE_NUMBERS) + tuple(LATHE_INTEGERS) + (
    "canned_cycles", "tool_change_at", "tools", "start_lines", "end_lines", "note")
# a lathe tool's sizes: {kind: (needed, optional)}
LATHE_TOOL: Dict[str, Tuple[Sequence[str], Sequence[str]]] = {
    "rough turning": ((), ("nose_radius",)), "finish turning": ((), ("nose_radius",)),
    "grooving": (("width",), ("nose_radius", "reach")), "parting": (("width",), ("nose_radius", "reach")),
    "threading": ((), ("pitch",)), "drill": (("diameter",), ()), "boring": (("min_bore",), ("nose_radius", "bar")),
    "internal grooving": (("width", "min_bore"), ("nose_radius", "reach")),
    "internal threading": (("min_bore",), ("pitch",))}
LATHE_SIZES: Dict[str, Tuple[float, float]] = {
    "nose_radius": (0, 6), "width": (0.5, 20), "reach": (0.2, 200), "pitch": (0.2, 20), "diameter": (0.5, 200),
    "min_bore": (1, 500), "bar": (1, 200)}


def check_lathe_tools(tools: Any) -> List[Dict[str, Any]]:
    """The tools in a lathe's turret: [{"number", "kind", sizes as in LATHE_TOOL}], by number."""
    if not isinstance(tools, list):
        raise ValueError("tools is a list of {number, kind, ...}")
    out: Dict[int, Dict[str, Any]] = {}
    for t in tools:
        if not isinstance(t, dict):
            raise ValueError("a lathe tool has a number and a kind")
        number = _number("a tool's number", t.get("number"), 1, lathe.MAX_TOOL)
        if number != int(number):
            raise ValueError("a tool's number is a whole number")
        number = int(number)
        kind = t.get("kind")
        if kind not in LATHE_TOOL:
            raise ValueError("tool %d: a lathe's tool is one of %s" % (number, ", ".join(LATHE_TOOL)))
        if number in out:
            raise ValueError("tool number %d is given twice" % number)
        needed, optional = LATHE_TOOL[kind]
        given = {k: v for k, v in t.items() if k not in ("number", "kind") and v is not None}
        wrong = sorted(set(given) - set(needed) - set(optional))
        if wrong:
            raise ValueError("tool %d: a %s tool has no %s; it takes %s" % (
                number, kind, ", ".join(wrong), ", ".join(tuple(needed) + tuple(optional))))
        for k in needed:
            if k not in given:
                raise ValueError("tool %d: give the %s tool's %s in mm" % (number, kind, k))
        out[number] = dict({"number": number, "kind": kind},
                           **{k: _number("tool %d's %s" % (number, k), v, *LATHE_SIZES[k]) for k, v in given.items()})
        if out[number].get("width") and 2 * out[number].get("nose_radius", 0) > out[number]["width"]:
            raise ValueError("tool %d: its corner radius is more than half its width" % number)
    return [out[n] for n in sorted(out)]


def check_lathe(name: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """One lathe's checked entries."""
    unknown = sorted(set(data) - set(LATHE_FIELDS))
    if unknown:
        raise ValueError("a lathe has no %s; it has %s" % (", ".join(unknown), ", ".join(LATHE_FIELDS)))
    if not data.get("controller"):
        raise ValueError("say which controller %r has: %s" % (name, ", ".join(lathe.POSTS)))
    out: Dict[str, Any] = {}
    for key, value in data.items():
        if value is None:
            continue
        if key in LATHE_CHOICES:
            if value not in LATHE_CHOICES[key]:
                raise ValueError("a lathe's %s is one of %s, not %r" % (key, ", ".join(LATHE_CHOICES[key]), value))
            out[key] = value
        elif key in LATHE_NUMBERS:
            out[key] = _number(key, value, *LATHE_NUMBERS[key])
        elif key in LATHE_INTEGERS:
            if _number(key, value, *LATHE_INTEGERS[key]) != int(value):
                raise ValueError("%s is a whole number" % key)
            if key != "program_number" and int(value) in (3, 4, 5, 6, 7, 8, 9, 30, 98, 99):
                raise ValueError("%s: M%d has another meaning" % (key, value))
            out[key] = int(value)
        elif key == "canned_cycles":
            if not isinstance(value, bool):
                raise ValueError("canned_cycles is true or false")
            out[key] = value
        elif key == "tool_change_at":
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise ValueError("tool_change_at is [X as a diameter, Z] in mm from the work zero")
            out[key] = [_number("tool_change_at", v, 0, 10000) for v in value]
        elif key == "tools":
            out[key] = check_lathe_tools(value)
        elif key == "note":
            out[key] = _text("note", value, 500)
        else:  # start_lines, end_lines
            if not isinstance(value, list) or len(value) > 20:
                raise ValueError("%s is a list of up to 20 lines of G-code" % key)
            out[key] = [check_line(line, key) for line in value]
            for line in out[key]:
                _check_numbers(line, key, out.get("controller") or data["controller"])
    d = lathe.CONTROLS[out["controller"]]
    if "program_number" in out and d["number"] is None:
        raise ValueError("program_number is not available on %s: %s" % (d["name"], _NO_NUMBER))
    if out.get("canned_cycles") and not d["canned"]:
        raise ValueError("canned_cycles is not available on %s: its turning cycles are written out as moves" % d["name"])
    if ("catcher_out" in out) != ("catcher_in" in out):
        raise ValueError("a parts catcher has two M codes: catcher_out and catcher_in")
    if out.get("min_rpm") and out.get("max_rpm") and out["min_rpm"] > out["max_rpm"]:
        raise ValueError("min_rpm is above max_rpm")
    return {k: out[k] for k in LATHE_FIELDS if k in out}


def check_machine(name: str, data: Any) -> Dict[str, Any]:
    """One machine's checked entries."""
    if isinstance(data, dict) and data.get("type") == "lathe":
        return check_lathe(name, data)
    if not isinstance(data, dict):
        raise ValueError("machine %r is an object of settings" % name)
    unknown = sorted(set(data) - set(FIELDS))
    if unknown:
        raise ValueError("unknown entries %s; a machine has %s" % (", ".join(unknown), ", ".join(FIELDS)))
    if not data.get("controller"):
        raise ValueError("say which controller %r has: %s" % (name, ", ".join(gcode.POSTS)))
    out: Dict[str, Any] = {}
    for key, value in data.items():
        if value is None:
            continue
        if key in CHOICES:
            if value not in CHOICES[key]:
                raise ValueError("%s is one of %s, not %r" % (key, ", ".join(CHOICES[key]), value))
            out[key] = value
        elif key in NUMBERS:
            out[key] = _number(key, value, *NUMBERS[key])
        elif key in INTEGERS:
            if _number(key, value, *INTEGERS[key]) != int(value):
                raise ValueError("%s is a whole number" % key)
            out[key] = int(value)
        elif key in FLAGS:
            if not isinstance(value, bool):
                raise ValueError("%s is true or false" % key)
            out[key] = value
        elif key == "travel":
            if not isinstance(value, (list, tuple)) or len(value) != 3:
                raise ValueError("travel is the three axes' travel in mm: [X, Y, Z]")
            out[key] = [_number("travel", v, 1, 100000) for v in value]
        elif key == "tools":
            out[key] = check_tools(value)
        elif key == "note":
            out[key] = _text("note", value, 500)
        else:  # start_lines, end_lines
            if not isinstance(value, list) or len(value) > 20:
                raise ValueError("%s is a list of up to 20 lines of G-code" % key)
            out[key] = [check_line(line, key) for line in value]
    controller = out["controller"]
    for (key, value), why in UNSUPPORTED.get(controller, {}).items():
        if key in out and (out[key] == value or value is None and out[key] != "none"):
            what = key if value is None or value is True else "%s %s" % (key, value)
            raise ValueError("%s is not available on %s: %s" % (what, gcode.DIALECTS[controller]["name"], why))
    for key in ("start_lines", "end_lines"):
        for line in out.get(key, ()):
            _check_numbers(line, key, controller)
    if out.get("min_rpm") and out.get("max_rpm") and out["min_rpm"] > out["max_rpm"]:
        raise ValueError("min_rpm is above max_rpm")
    return {k: out[k] for k in FIELDS if k in out}


def check(data: Any) -> Dict[str, Any]:
    """The checked contents of a machines file: {"default": name or None, "machines": {name: machine}}."""
    if not isinstance(data, dict) or not isinstance(data.get("machines", {}), dict):
        raise ValueError("a machines file holds {\"default\": name, \"machines\": {name: settings}}")
    unknown = sorted(set(data) - {"default", "default_lathe", "machines"})
    if unknown:
        raise ValueError("unknown entries %s; a machines file has default, default_lathe and machines" % ", ".join(unknown))
    machines: Dict[str, Any] = {}
    for name, m in (data.get("machines") or {}).items():
        label = _text("a machine's name", name, 60)
        if label.lower() == "none" or find(machines, label):
            raise ValueError("%r cannot be a machine's name: %s" % (
                label, "it means no machine" if label.lower() == "none" else "another one has it"))
        try:
            machines[label] = check_machine(label, m)
        except ValueError as e:
            raise ValueError("%s: %s" % (label, e))
    default = data.get("default")
    if default is not None and default not in machines:
        raise ValueError("the default machine %r is not in the file" % (default,))
    if default is not None and is_lathe(machines[default]):
        raise ValueError("%r is a lathe: name it under default_lathe" % default)
    out: Dict[str, Any] = {"default": default, "machines": machines}
    turns = data.get("default_lathe")
    if turns is not None:
        if turns not in machines or not is_lathe(machines[turns]):
            raise ValueError("the default lathe %r is not a lathe in the file" % (turns,))
        out["default_lathe"] = turns
    return out


def is_lathe(m: Dict[str, Any]) -> bool:
    return m.get("type") == "lathe"


def find(machines: Dict[str, Any], name: str) -> Optional[str]:
    """A machine's name as saved, whatever its capitals."""
    return next((n for n in machines if n.lower() == (name or "").strip().lower()), None)


# ----------------------------------------------------------------------
# using a machine
# ----------------------------------------------------------------------

def post_overrides(m: Dict[str, Any]) -> Dict[str, Any]:
    """The entries of the controller's dialect (gcode.DIALECTS) this machine replaces."""
    out: Dict[str, Any] = {}
    for key, entry in (("extension", "ext"), ("program_number", "program_number"), ("spindle_wait", "spindle_wait"),
                       ("length_offset", "length_offset"), ("canned_cycles", "canned"), ("line_numbers", "line_numbers"),
                       ("rigid_tap_m", "rigid_tap_m"), ("retract", "retract"), ("start_lines", "start_lines"), ("end_lines", "end_lines")):
        if key in m:
            out[entry] = m[key]
    if "tool_change" in m:
        out["m6"] = m["tool_change"] == "auto"
    if m.get("rigid_tapping") is False:
        out["tapping"] = None
    if "work_offset" in m:
        out["work_offset"] = None if m["work_offset"] == "none" else m["work_offset"]
    return out


def defaults(m: Dict[str, Any]) -> Dict[str, Any]:
    """generate_toolpaths arguments the machine gives when the call does not."""
    return dict({k: m[k] for k in CALL_DEFAULTS if k in m}, post=m["controller"])


class ToolNumbers:
    """T numbers for a program's tools: a tool in the machine's magazine keeps its number there; the others
    get the lowest numbers that are free (1, 2, 3 ... without a tool list)."""

    def __init__(self, tools: Sequence[Dict[str, Any]] = ()):
        self.tools = list(tools)
        self.taken = {t["number"] for t in self.tools}
        self.missing: Dict[int, str] = {}  # number -> what to load there

    def has(self, kind: str, diameter: float) -> bool:
        return any(t["kind"] == kind and abs(t["diameter"] - diameter) < SAME_DIAMETER for t in self.tools)

    def _own(self, kind: str, diameter: float, pitch: Optional[float], left_hand: bool) -> Optional[Dict[str, Any]]:
        near = [t for t in self.tools if t["kind"] == kind and abs(t["diameter"] - diameter) < SAME_DIAMETER
                and (pitch is None or abs(t["pitch"] - pitch) < SAME_PITCH) and bool(t.get("left_hand")) == left_hand]
        return min(near, key=lambda t: abs(t["diameter"] - diameter)) if near else None

    def tap_point(self, diameter: float, pitch: float, left_hand: bool = False) -> Optional[float]:
        """How long the pointed end of the tap in the magazine is; None when that is not known."""
        return (self._own("tap", diameter, pitch, left_hand) or {}).get("point")

    def take(self, kind: str, diameter: float, pitch: Optional[float] = None, left_hand: bool = False) -> int:
        own = self._own(kind, diameter, pitch, left_hand)
        if own:
            return own["number"]
        number = next(n for n in range(1, len(self.taken) + 2) if n not in self.taken)
        self.taken.add(number)
        if self.tools:
            self.missing[number] = "%g%s mm %s%s" % (round(diameter, 3), " x %g" % round(pitch, 3) if pitch else "",
                                                     "left-hand " if left_hand else "", kind)
        return number


def limit_feeds(sp: Speeds, max_feed: Optional[float], max_plunge: Optional[float], min_rpm: float = 0.0,
                keep_rpm: bool = False) -> Optional[str]:
    """Bring cutting data within the axes' fastest feeds, in place. The spindle slows down with the feed, so
    each tooth still cuts its chip, but not below ``min_rpm`` and not with ``keep_rpm``. Returns what
    changed, or None."""
    note = None
    if max_feed and sp.feed > max_feed * (1 + 1e-9):
        share = max_feed / sp.feed
        rpm = sp.rpm if keep_rpm else int(round(max(sp.rpm * share, min(min_rpm, sp.rpm))))
        load = sp.chip_load * share * sp.rpm / max(rpm, 1)
        note = "the machine feeds at most %d mm/min, not the %d worked out: " % (round(max_feed), round(sp.feed))
        if load < 0.98 * sp.chip_load:
            note += "the chip load drops to %.3f mm per tooth at %d rpm, where the tool may rub" % (load, rpm)
        else:
            note += "the spindle slows to %d rpm with it" % rpm
        sp.plunge *= rpm / float(max(sp.rpm, 1))
        sp.feed, sp.rpm, sp.chip_load = float(max_feed), rpm, load
    if max_plunge and sp.plunge > max_plunge:
        sp.plunge = float(max_plunge)
    return note


def check_travel(segs: Sequence[gcode.Segment], travel: Sequence[float]) -> Optional[str]:
    """What is too long for the machine, from all the moves (the tool's centre and tip), or None. Where the
    work sits on the table is not known, so this compares lengths only."""
    points = [p for s in segs if s.kind != "dwell" for p in [s.end] + list(s.points)]
    if not points:
        return None
    over = []
    for i, axis in enumerate("XYZ"):
        span = max(p[i] for p in points) - min(p[i] for p in points)
        if span > travel[i] + 1e-6:
            over.append("%s %.1f of %g mm" % (axis, span, travel[i]))
    return ("the program does not fit the machine's travel: it moves %s" % ", ".join(over)) if over else None


def sample(m: Dict[str, Any], name: str = "") -> str:
    """A short program as this machine gets it (a facing cut and a shoulder on a lathe; on a mill a slot and two holes, one tapped if it is saved with rigid
    tapping), to hold against one that is known to run on it."""
    if is_lathe(m):
        return lathe.sample(m, name)
    numbers = ToolNumbers(m.get("tools") or ())
    mill = gcode.Tool(numbers.take("end mill", 6), 6)
    drill = gcode.Tool(numbers.take("drill", 5), 5, "drill", material="hss")
    top = {"Z": 5.0}
    ops = [gcode.Operation("Slot", mill, 8000, [
               ("G0", top), ("G0", {"X": 20, "Y": 10}), ("G1", {"Z": -2, "F": 200}), ("G1", {"X": 40, "F": 600}),
               ("G3", {"X": 40, "Y": 20, "I": 0, "J": 5}), ("G1", {"X": 20}), ("G0", top)]),
           gcode.Operation("Drill 2 holes", drill, 3000, [
               ("G98", {}), ("G83", {"X": 10, "Y": 10, "Z": -12, "R": 2, "Q": 5, "F": 150}),
               ("G81", {"X": 50, "Y": 10, "Z": -6, "R": 2, "F": 150}), ("G0", top)])]
    if m.get("rigid_tapping"):
        tap = gcode.Tool(numbers.take("tap", 6, 1.0), 6, "tap", material="hss", thread="M6")
        ops.append(gcode.Operation("Tap 1 hole", tap, 400, [
            ("G0", top), ("G0", {"X": 10, "Y": 10}), ("G98", {}), ("G84", {"X": 10, "Y": 10, "Z": -8, "R": 3, "K": 1.0}),
            ("G0", top)]))
    return gcode.post(gcode.Program("Sample", m["controller"], ops, rapid_feed=float(m.get("rapid_rate") or 3000),
                                    notes=["a sample, not for cutting"], units=m.get("units") or "mm",
                                    coolant=m.get("coolant") or "none", machine=name, overrides=post_overrides(m)))[0]
