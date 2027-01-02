"""G-code for CNC mills and routers: a post-processor for a few controller dialects, and a reader that
works out machining time, path lengths and the region the tool cuts in.

FreeCAD's CAM workbench makes the toolpaths; its own post-processors changed between releases (1.0
and 1.1+), so :func:`post` writes the program itself from the operations' commands. That also makes
the output the same on every FreeCAD and testable without it.

Dialects (``DIALECTS``):

- ``grbl`` (Grbl 1.1, most hobby routers): no canned drilling cycles (expanded to G0/G1), no M6 (a
  tool change stops with M0 and a comment), ``G4 P`` in seconds.
- ``linuxcnc``: canned cycles G81/G82/G83 with G98, ``T.. M6``.
- ``mach3`` / ``mach4``: as LinuxCNC; ends with M30.
- ``marlin`` (Marlin-firmware routers such as MPCNC and LowRider): ``;`` comments, no canned cycles,
  G0 with an explicit feed, ``G4 S`` in seconds, M0 for tool changes.
- ``fanuc`` and ``haas`` (machining centres): ``%`` and a program number, capitals, a decimal point on
  every coordinate (without one these controls may read X10 as 0.010 mm), G54, ``G43 H..`` tool length
  offsets, Z sent home (``G91 G28 Z0.``; ``G53 G0 Z0.`` on Haas) before tool changes and at the end.

Rigid tapping (``G84``, ``G74`` for left-hand threads, in an operation's commands; K is the thread's lead):
``fanuc`` writes ``M29 S..`` and the cycle, ``haas`` ``S..`` and the cycle (both controls turn the spindle
themselves, so there is no M3), ``linuxcnc`` ``G33.1``, its spindle-synchronized move (its own G84 is for a
floating tap holder). The feed is always the speed times the lead. The other controllers have no such cycle,
or one that depends on hardware the program cannot know about (Mach3/4): they are refused.

A machine differs from its controller's dialect in details: ``Program.overrides`` replaces entries of the
dialect (see :mod:`openfillet.cam.machine`, which makes them from a saved machine).

Options on a :class:`Program`: ``units`` mm (G21) or inch (G20, every length and feed converted);
``coolant`` mist (M7) or flood (M8), off (M9) at tool changes and the end; ``probe`` the thickness of a
touch plate, to zero Z with G38.2 (G31 on Mach3/4) and G92 after every tool is loaded; ``air_cut`` mm to
run the whole program that much higher, above the stock, as a dry run.
"""

import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

DIALECTS: Dict[str, Dict[str, Any]] = {
    "grbl": {"name": "Grbl 1.1", "ext": ".nc", "comment": "()", "canned": False, "m6": False,
             "header": ["G21 G90 G17 G94"], "end": ["M5", "M2"], "dwell": "G4 P%s", "rapid_feed": False},
    "linuxcnc": {"name": "LinuxCNC", "ext": ".ngc", "comment": "()", "canned": True, "m6": True,
                 "header": ["G21 G90 G17 G94 G40 G49 G80"], "end": ["M5", "M2"], "dwell": "G4 P%s",
                 "rapid_feed": False, "tapping": "G33.1"},
    "mach3": {"name": "Mach3", "ext": ".tap", "comment": "()", "canned": True, "m6": True,
              "header": ["G21 G90 G17 G94 G40 G49 G80"], "end": ["M5", "M30"], "dwell": None, "rapid_feed": False},
    "mach4": {"name": "Mach4", "ext": ".tap", "comment": "()", "canned": True, "m6": True,
              "header": ["G21 G90 G17 G94 G40 G49 G80"], "end": ["M5", "M30"], "dwell": None, "rapid_feed": False},
    "marlin": {"name": "Marlin", "ext": ".gcode", "comment": ";", "canned": False, "m6": False,
               "header": ["G21", "G90"], "end": ["M5"], "dwell": "G4 S%s", "rapid_feed": True},
    # G4 X (Fanuc) and G4 P with a decimal point (Haas) are seconds on every setting of these controls;
    # G82's dwell has no such form, so it is written out as moves
    "fanuc": {"name": "Fanuc", "ext": ".nc", "comment": "()", "canned": True, "m6": True,
              "header": ["G21", "G90 G17 G94 G40 G49 G80"], "end": ["M5", "M30"], "dwell": "G4 X%s",
              "rapid_feed": False, "capitals": True, "points": True, "percent": True, "number": "O%04d",
              "program_number": 1001, "work_offset": "G54", "length_offset": True, "retract": "G28",
              "probe": None, "expand": ("G82",), "arc_words": "IJ", "tapping": "G84", "rigid_tap_m": 29},
    "haas": {"name": "Haas", "ext": ".nc", "comment": "()", "canned": True, "m6": True,
             "header": ["G21", "G90 G17 G94 G40 G49 G80"], "end": ["M5", "M30"], "dwell": "G4 P%s",
             "rapid_feed": False, "capitals": True, "points": True, "percent": True, "number": "O%05d",
             "program_number": 1001, "work_offset": "G54", "length_offset": True, "retract": "G53",
             "probe": None, "expand": ("G82",), "arc_words": "IJ", "tapping": "G84"},
}
DIALECTS["mach3"]["probe"] = DIALECTS["mach4"]["probe"] = "G31"  # the others: G38.2
POSTS = tuple(DIALECTS)
UNITS = ("mm", "inch")
COOLANTS = ("none", "mist", "flood")
COOLANT_CODES = {"mist": "M7", "flood": "M8"}
INCH = 25.4
PROBE_TRAVEL = 25.0  # mm the probe moves down at most
PROBE_FEED = 100.0  # mm/min
LENGTHS = "XYZRIJKQ"
SPINDLE_WAIT = 2  # seconds to let the spindle get up to speed
RETRACTS = ("G28", "G53")  # how Z goes to the machine's top; any other value: to the safe height only
MOTION = ("G0", "G1", "G2", "G3")
CYCLES = ("G81", "G82", "G83")
TAPS = ("G84", "G74")  # right-hand and left-hand threads
TAP_NEEDS = {"fanuc": "its rigid tapping option, called with M29", "haas": "its rigid tapping option",
             "linuxcnc": "an encoder on the spindle, for G33.1"}
PASSED = MOTION + CYCLES + TAPS + ("G4", "G80", "G90", "G91", "G98", "G99", "G17")


@dataclass
class Tool:
    number: int
    diameter: float
    kind: str = "end mill"  # or "drill", "thread mill", "v-bit", "tap", "spot drill", "face mill", "ball mill", "bull nose mill"
    flutes: int = 2
    material: str = "carbide"
    thread: str = ""  # a tap's thread, such as M6-6H
    left_hand: bool = False  # a tap for left-hand threads
    corner: float = 0.0  # corner radius of a ball or bull nose mill, mm

    def describe(self) -> str:
        if self.kind == "tap":
            return "%s %s%s tap" % (self.thread or "%s mm" % _num(self.diameter), "left-hand " if self.left_hand else "",
                                    self.material.upper() if self.material == "hss" else self.material)
        if self.kind in ("thread mill", "v-bit", "spot drill"):
            extra = "" if self.kind == "thread mill" else " 90 degree"
            return "%s mm%s %s %s" % (_num(self.diameter), extra, self.material.upper() if self.material == "hss"
                                      else self.material, self.kind)
        if self.kind == "drill":
            return "%s mm %s drill" % (_num(self.diameter), self.material.upper() if self.material == "hss" else self.material)
        return "%s mm %d-flute %s %s%s" % (_num(self.diameter), self.flutes, self.material.upper()
                                           if self.material == "hss" else self.material, self.kind,
                                           ", %s mm corner radius" % _num(self.corner) if self.kind == "bull nose mill" else "")


@dataclass
class Operation:
    label: str
    tool: Tool
    rpm: int
    commands: List[Tuple[str, Dict[str, float]]]  # (G-word or "(comment)", parameters); feeds in mm/min


@dataclass
class Program:
    name: str
    dialect: str
    operations: List[Operation]
    origin: Tuple[float, float, float] = (0.0, 0.0, 0.0)  # model point that becomes X0 Y0 Z0
    safe_z: float = 5.0  # model Z for moves between tools
    rapid_feed: float = 3000.0  # mm/min, written on G0 for Marlin
    notes: List[str] = field(default_factory=list)  # header comments
    units: str = "mm"  # or "inch": G20, lengths and feeds divided by 25.4
    coolant: str = "none"  # mist (M7) or flood (M8)
    probe: Optional[float] = None  # touch plate thickness, mm: probe Z after loading each tool
    air_cut: float = 0.0  # mm: run everything this much higher, a dry run above the stock
    machine: str = ""  # the machine's name, for the header
    overrides: Dict[str, Any] = field(default_factory=dict)  # entries of DIALECTS[dialect] to replace


def _num(v: float, places: int = 3) -> str:
    s = ("%." + str(places) + "f") % v
    s = s.rstrip("0").rstrip(".") if "." in s else s
    return "0" if s in ("-0", "") else s


def extension(dialect: str) -> str:
    return DIALECTS[dialect]["ext"]


def dialect_for(name: str, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A controller's dialect with a machine's overrides."""
    if name not in DIALECTS:
        raise ValueError("unknown post-processor %r; use one of %s" % (name, ", ".join(POSTS)))
    return dict(DIALECTS[name], **(overrides or {}))


def comment_text(text: str, capitals: bool = False) -> str:
    """What a comment can hold: no brackets, semicolons or line breaks; on controls that read capitals
    only, no small letters, accents or unusual signs either."""
    text = re.sub(r"[()\n\r;]", " ", text).strip()
    if capitals:
        text = unicodedata.normalize("NFKD", text.replace("_", "-"))
        text = "".join(c for c in text if not unicodedata.combining(c)).upper()  # a letter without its accent
        text = " ".join(re.sub(r"[^A-Z0-9 .,+\-*/=#:]", " ", text).split())
    return text


def no_length(g: str, start: Sequence[Optional[float]], params: Dict[str, float], least: float) -> bool:
    """Whether the arc ``g`` (G2 or G3) from ``start`` is shorter than ``least``: its end can then be written like its
    start, which a control takes for a full circle. FreeCAD makes such arcs, a ten-millionth of a millimetre long,
    where it joins passes."""
    x0, y0 = start[0], start[1]
    if x0 is None or y0 is None:
        return False
    x1, y1 = params.get("X", x0), params.get("Y", y0)
    chord = math.hypot(x1 - x0, y1 - y0)
    if chord < 1e-10 or chord >= least:
        return False  # a full circle, or an arc that can be told from one
    cx, cy = x0 + params.get("I", 0.0), y0 + params.get("J", 0.0)
    ahead = (x0 - cx) * (y1 - cy) - (y0 - cy) * (x1 - cx)  # above 0: its end is just counterclockwise of its start
    return (ahead > 0) == (g == "G3")  # else it goes nearly all the way round


class _Writer:
    def __init__(self, program: Program):
        self.p = program
        self.d = dialect_for(program.dialect, program.overrides)
        self.lines: List[str] = []
        self.dropped: Dict[str, int] = {}
        self.feed: Optional[float] = None  # the modal F word
        self.cut_feed: Optional[float] = None  # the last cutting feed
        self.pos: List[Optional[float]] = [None, None, None]  # machine coordinates
        self.retract_to_r = False  # G99 (else G98: back to the Z before the cycle)
        self.in_cycle = False
        self.rpm = 0  # of the operation being written
        if program.units not in UNITS:
            raise ValueError("units are mm or inch")
        if program.coolant not in COOLANTS:
            raise ValueError("coolant is none, mist or flood")
        if program.probe is not None and self.d.get("probe", "G38.2") is None:
            raise ValueError("the %s post does not probe Z on a touch plate: measure the tool lengths and set the work "
                             "offset at the machine" % self.d["name"])
        if program.probe is not None and self.d.get("length_offset"):
            raise ValueError("a touch plate zeroes Z for each tool, which tool length offsets (G43) do too: use one or "
                             "the other")
        self.scale = 1.0 / INCH if program.units == "inch" else 1.0
        self.places = 4 if program.units == "inch" else 3

    def comment(self, text: str) -> None:
        text = comment_text(text, self.d.get("capitals", False))
        if not text:
            return
        self.lines.append("(%s)" % text if self.d["comment"] == "()" else "; %s" % text)

    def emit(self, line: str) -> None:
        self.lines.append(line)

    def xyz(self, params: Dict[str, float]) -> Dict[str, float]:
        """Model coordinates (mm) to the program's: from the origin, raised by the air cut, in its units."""
        ox, oy, oz = self.p.origin
        oz -= self.p.air_cut
        out = {}
        for k, v in params.items():
            k = k.upper()
            if k == "X":
                v -= ox
            elif k == "Y":
                v -= oy
            elif k in ("Z", "R"):
                v -= oz
            if k in LENGTHS or k == "F":
                v *= self.scale
            out[k] = float(v)
        return out

    def length(self, mm: float) -> float:
        return mm * self.scale

    def num(self, v: float, places: int = 3) -> str:
        """A number with a decimal point, for controls that need one."""
        s = _num(v, places)
        return s + "." if self.d.get("points") and "." not in s else s

    def words(self, params: Dict[str, float], keys: str) -> str:
        return " ".join("%s%s" % (k, self.num(params[k], self.places)) for k in keys if k in params)

    def dwell(self, seconds: float) -> None:
        if self.d["dwell"] and seconds > 0:
            self.emit(self.d["dwell"] % self.num(seconds))

    def move(self, g: str, params: Dict[str, float]) -> None:
        if g in ("G2", "G3") and no_length(g, self.pos, params, 10.0 ** -self.places):
            g = "G1"
            params = {k: v for k, v in params.items() if k in "ZF"}  # a helix this short still goes down
        parts = [g]
        coords = self.words(params, "XYZ")
        if coords:
            parts.append(coords)
        if g in ("G2", "G3"):
            parts.append(self.words(params, self.d.get("arc_words", "IJK")))
        if g == "G0":
            rapid = self.length(self.p.rapid_feed)
            if self.d["rapid_feed"] and self.feed != rapid:
                parts.append("F%s" % self.num(rapid, 1 if self.scale != 1 else 0))
                self.feed = rapid
        else:
            f = params.get("F") or self.cut_feed
            if not f:
                raise ValueError("a cutting move without a feed rate")
            if f != self.feed:
                parts.append("F%s" % self.num(f, 1 if self.scale != 1 else 0))
                self.feed = f
            self.cut_feed = f
        if not coords or all(self.pos[i] is not None and abs(self.pos[i] - params[k]) < 1e-9
                             for i, k in enumerate("XYZ") if k in params) and g in ("G0", "G1"):
            return
        self.emit(" ".join(p for p in parts if p))
        for i, k in enumerate("XYZ"):
            if k in params:
                self.pos[i] = params[k]

    def cycle(self, g: str, params: Dict[str, float]) -> None:
        if self.d["canned"] and g not in self.d.get("expand", ()):
            line = [g, self.words(params, "XYZ"), self.words(params, "R")]
            if g == "G83" and "Q" in params:
                line.append("Q%s" % self.num(params["Q"], self.places))
            if g == "G82" and "P" in params:
                line.append("P%s" % _num(params["P"]))
            f = params.get("F")
            if f:
                line.append("F%s" % self.num(f, 1 if self.scale != 1 else 0))
                self.feed = self.cut_feed = f
            self.emit(" ".join(x for x in line if x))
            self.in_cycle = True
            for i, k in enumerate("XY"):
                if k in params:
                    self.pos[i] = params[k]
            self.pos[2] = None  # R or the starting height: write the next Z move whatever it is
            return
        # expand for controllers without canned cycles
        if self.in_cycle:
            self.emit("G80")
            self.in_cycle = False
        start_z = self.pos[2]
        r = params.get("R", start_z)
        z = params["Z"]
        if r is None:
            raise ValueError("a drilling cycle without a retract height")
        clear = r if self.retract_to_r or start_z is None else max(start_z, r)
        xy = {k: params[k] for k in "XY" if k in params}
        if start_z is not None and start_z < r:
            self.move("G0", {"Z": r})
        if xy:
            self.move("G0", xy)
        self.move("G0", {"Z": r})
        f = params.get("F") or self.cut_feed
        q = params.get("Q") if g == "G83" else None
        if q and q > 0:
            depth = r
            while depth - q > z + 1e-9:
                depth -= q
                self.move("G1", {"Z": depth, "F": f})
                self.move("G0", {"Z": r})
                self.move("G0", {"Z": depth + min(self.length(0.5), q / 2.0)})
            self.move("G1", {"Z": z, "F": f})
        else:
            self.move("G1", {"Z": z, "F": f})
        if g == "G82":
            self.dwell(params.get("P") or 0.0)
        self.move("G0", {"Z": clear})

    def tap(self, g: str, params: Dict[str, float]) -> None:
        """Rigid tapping: down and back up with the spindle turning once per lead (K)."""
        how = self.d.get("tapping")
        if not how:
            raise ValueError("the %s post has no rigid tapping" % self.d["name"])
        lead = params["K"]
        if how == "G33.1":
            clear = self.pos[2] if self.pos[2] is not None else self.safe()["Z"]
            self.move("G0", {k: params[k] for k in "XY" if k in params})  # first: G33.1 would go there slantwise
            self.move("G0", {"Z": params["R"]})
            self.emit("G33.1 %s K%s" % (self.words(params, "Z"), self.num(lead, 6)))  # back at R when it is done
            self.move("G0", {"Z": clear})
            return
        if not self.in_cycle:
            m = self.d.get("rigid_tap_m")
            self.emit("M%d S%d" % (m, self.rpm) if m else "S%d" % self.rpm)
        f = self.rpm * lead
        self.emit("%s %s %s F%s" % (g, self.words(params, "XYZ"), self.words(params, "R"), self.num(f, self.places)))
        self.feed = f
        self.in_cycle = True
        for i, k in enumerate("XY"):
            if k in params:
                self.pos[i] = params[k]
        self.pos[2] = None

    def command(self, name: str, params: Dict[str, float]) -> None:
        if name.startswith("("):
            self.comment(name.strip("()"))
            return
        g = name.upper()
        if len(g) > 1 and g[0] == "G" and g[1:].replace(".", "").isdigit():
            g = "G%s" % _num(float(g[1:]))
        if g not in PASSED:
            self.dropped[g] = self.dropped.get(g, 0) + 1
            return
        p = self.xyz(params)
        if self.in_cycle and g not in CYCLES + TAPS:
            self.emit("G80")
            self.in_cycle = False
        if g in MOTION:
            self.move(g, p)
        elif g in CYCLES:
            self.cycle(g, p)
        elif g in TAPS:
            self.tap(g, p)
        elif g in ("G98", "G99"):
            self.retract_to_r = g == "G99"
            if self.d["canned"]:
                self.emit(g)
        elif g == "G4":
            self.dwell(p.get("P") or 0.0)
        elif g == "G91":
            raise ValueError("incremental moves (G91) in a toolpath are not supported")
        elif g == "G80":
            pass
        # G90 / G17 are in the header already

    def safe(self) -> Dict[str, float]:
        return self.xyz({"Z": self.p.safe_z})

    def probe_z(self, t: Tool) -> None:
        """Zero Z on a touch plate: the tool comes down on it slowly, and the plate's top becomes Z = its
        thickness (the stock's top stays Z0)."""
        plate = float(self.p.probe or 0.0)
        self.comment("Probe Z for T%d: put the %s mm touch plate on the stock's top under the tool, "
                     "connect the probe, then resume" % (t.number, _num(plate)))
        self.emit("M0")
        g = self.d.get("probe", "G38.2")
        self.emit("%s Z-%s F%s" % (g, _num(self.length(PROBE_TRAVEL), self.places),
                                   _num(self.length(PROBE_FEED), 1 if self.scale != 1 else 0)))
        self.feed = None
        self.emit("G92 Z%s" % _num(self.length(plate), self.places))  # real heights: the air cut is in the moves
        self.pos = [self.pos[0], self.pos[1], None]
        self.move("G0", self.safe())
        self.comment("Remove the touch plate, then resume")
        self.emit("M0")

    def coolant(self, on: bool) -> None:
        code = COOLANT_CODES.get(self.p.coolant)
        if code:
            self.emit(code if on else "M9")

    def retract(self) -> None:
        """Send Z to the machine's own top, where no clamp or stock is."""
        how = self.d.get("retract")
        if how not in RETRACTS:
            return
        if how == "G28":
            self.emit("G91 G28 Z%s" % self.num(0))  # G91: straight up, not by way of Z0 on the stock
            self.emit("G90")
        else:
            self.emit("G53 G0 Z%s" % self.num(0))
        self.pos = [None, None, None]

    def own_lines(self, key: str) -> None:
        """The machine's own lines at the start or end, checked by openfillet.cam.machine."""
        for line in self.d.get(key) or ():
            self.emit(line)
            if re.search(r"G91(?!\d)", line):
                self.emit("G90")
            self.pos = [None, None, None]

    def approach(self, op: Operation) -> None:
        """From the tool change down to the safe height, over the operation's first point: with the tool's
        length offset, when the machine has them."""
        first = {k: next((p[k] for _, p in op.commands if k in p), None) for k in "XY"}
        xy = self.xyz({k: v for k, v in first.items() if v is not None})
        if xy:
            self.move("G0", xy)
        safe = self.safe()
        if self.d.get("length_offset"):
            self.emit("G0 G43 H%d %s" % (op.tool.number, self.words(safe, "Z")))
            self.pos[2] = safe["Z"]
        else:
            self.move("G0", safe)

    def spindle(self, op: Operation) -> None:
        """Start the spindle. A tapping cycle starts it itself; for G33.1 it turns the way of the thread."""
        tap = op.tool.kind == "tap"
        if tap and self.d.get("tapping") != "G33.1":
            return
        self.emit("S%d %s" % (op.rpm, "M4" if tap and op.tool.left_hand else "M3"))

    def tool_change(self, op: Operation, first: bool) -> None:
        t = op.tool
        if not first:
            self.coolant(False)
            self.emit("M5")
            self.move("G0", self.safe())
            self.retract()
        if self.d["m6"]:
            self.emit("T%d M6" % t.number)
        elif not first:
            self.comment("Change to tool %d: %s, then resume" % (t.number, t.describe()))
            self.emit("M0")
        if self.p.probe is not None:
            self.probe_z(t)
        before = len(self.lines)
        self.spindle(op)
        if len(self.lines) > before:
            self.dwell(self.d.get("spindle_wait", SPINDLE_WAIT))
        if self.d.get("length_offset") or self.d.get("retract") in RETRACTS:
            self.approach(op)
        self.coolant(True)

    def write(self) -> str:
        p = self.p
        if self.d.get("percent"):
            self.emit("%")
        if self.d.get("number") and self.d.get("program_number"):
            self.emit("%s (%s)" % (self.d["number"] % self.d["program_number"],
                                   comment_text(p.name, True) or "OPENFILLET"))
        self.comment("%s, made by OpenFillet" % p.name)
        if p.machine:
            self.comment("Machine: %s" % p.machine)
        self.comment("Post: %s. Units %s. Origin X0 Y0 Z0: %s" % (self.d["name"], "inch" if self.scale != 1 else "mm",
                                                               "; ".join(p.notes[:1]) or "model origin"))
        if p.air_cut:
            self.comment("AIR CUT: every move is %s mm above the real program, clear of the stock. A dry run only: "
                         "it cuts nothing" % _num(p.air_cut))
        for note in p.notes[1:]:
            self.comment(note)
        tools = []
        for op in p.operations:
            if op.tool.number not in [t.number for t in tools]:
                tools.append(op.tool)
        for t in tools:
            self.comment("T%d: %s" % (t.number, t.describe()))
        if tools and not self.d["m6"]:
            self.comment("Load T%d before starting" % tools[0].number)
        for line in self.d["header"]:
            self.emit(line.replace("G21", "G20") if self.scale != 1 else line)
        if self.d.get("work_offset"):
            self.emit(self.d["work_offset"])
        self.retract()
        self.own_lines("start_lines")
        current = None
        rpm = None
        for i, op in enumerate(p.operations):
            self.comment("OP %d: %s, T%d" % (i + 1, op.label, op.tool.number))
            self.rpm = op.rpm
            if current != op.tool.number:
                self.tool_change(op, current is None)
                current, rpm = op.tool.number, op.rpm
            elif rpm != op.rpm:
                self.spindle(op)
                rpm = op.rpm
            for name, params in op.commands:
                self.command(name, params)
            if self.in_cycle:
                self.emit("G80")
                self.in_cycle = False
            if op.tool.kind == "tap":
                rpm = None  # the spindle stands still, or turns the other way
        self.comment("End")
        self.move("G0", self.safe())
        self.coolant(False)
        self.emit("M5")
        self.retract()
        self.own_lines("end_lines")
        for line in self.d["end"][1:]:  # after its M5
            self.emit(line)
        if self.d.get("percent"):
            self.emit("%")
        if self.d.get("line_numbers"):
            self.number_lines()
        return "\n".join(self.lines) + "\n"

    def number_lines(self) -> None:
        """N10, N20 ... on every line of code; they start again after N9990, the most older controls take."""
        n = 0
        for i, line in enumerate(self.lines):
            if line[0] not in "(;%O":
                n = n + 10 if n < 9990 else 10
                self.lines[i] = "N%d %s" % (n, line)


def at_the_machine(dialect: Dict[str, Any], numbers: Sequence[int], taps: bool = False) -> str:
    """What the operator sets at the control before the program runs: work offset, tool lengths; with
    ``taps``, what rigid tapping needs."""
    out = []
    if dialect.get("work_offset"):
        out.append("set the work zero in %s" % dialect["work_offset"])
    if dialect.get("length_offset"):
        out.append("measure the tool lengths into %s" % ", ".join("H%d" % n for n in sorted(set(numbers))))
    if dialect.get("retract") in RETRACTS:
        out.append("home the machine first (Z goes to its top with %s)" % dialect["retract"])
    if taps:
        out.append("hold the taps in a rigid (collet) holder, and leave the speed and feed overrides at 100 %")
    return "; ".join(out)


def post(program: Program) -> Tuple[str, Dict[str, int]]:
    """The G-code of a program, and the commands left out ({G-word: count}) because the dialect, or this
    post, has no equivalent."""
    w = _Writer(program)
    text = w.write()
    return text, w.dropped


# ----------------------------------------------------------------------
# reading G-code
# ----------------------------------------------------------------------

_WORD = re.compile(r"([A-Za-z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")


def _strip(line: str) -> Tuple[str, str]:
    comments = re.findall(r"\(([^)]*)\)", line)
    code = re.sub(r"\([^)]*\)", " ", line)
    if ";" in code:
        code, rest = code.split(";", 1)
        comments.append(rest)
    return code, " ".join(c.strip() for c in comments)


@dataclass
class Segment:
    kind: str  # rapid, feed or dwell
    start: Tuple[float, float, float]
    end: Tuple[float, float, float]
    length: float
    feed: float  # mm/min (0 for rapids)
    op: str
    seconds: float = 0.0
    points: List[Tuple[float, float, float]] = field(default_factory=list)  # arc points for bounds
    arc: Optional[Tuple[float, float, float, float, float]] = None  # centre x, y, radius, start angle, sweep
    tool: int = 0  # the T number from the operation's comment

    def path(self, pieces: int = 24) -> List[Tuple[float, float, float]]:
        """The move as points: its ends, and for an arc points along it."""
        if not self.arc:
            return [self.start, self.end]
        cx, cy, r, a0, sweep = self.arc
        n = max(2, int(pieces * abs(sweep) / (2 * math.pi)) + 1)
        return [(cx + r * math.cos(a0 + sweep * i / n), cy + r * math.sin(a0 + sweep * i / n),
                 self.start[2] + (self.end[2] - self.start[2]) * i / n) for i in range(n + 1)]


def parse(text: str, rapid_rate: float = 3000.0) -> List[Segment]:
    """The tool's moves, in order, with their times, in mm. Understands absolute G0/G1/G2/G3 (XY plane),
    G4, the drilling cycles G81/G82/G83 and rigid tapping (G84, G74, and G33.1 at the S word's speed: both ways
    at the feed of the thread) with G98/G99, G20/G21, a probing move (G38.2, G31: skipped, the
    tool is where the next G92 says), moves in machine coordinates (G28, G30, G53: skipped, where they end
    in the program's coordinates is not known) and macro calls (G65: skipped), and comments ``OP n: label`` that name operations."""
    pos = [0.0, 0.0, 0.0]
    scale = 1.0
    known = [False, False, False]
    motion = "G0"
    feed = 0.0
    retract_r = False
    cycle: Optional[Dict[str, float]] = None
    cycle_g = ""
    op = ""
    tool = 0
    incremental = False  # after G91 on a G28 line, until G90
    spindle = 0.0
    out: List[Segment] = []

    def add(kind: str, end: List[float], length: float, f: float, points=None, arc=None) -> None:
        start = tuple(pos)
        secs = length / (rapid_rate if kind == "rapid" else max(f, 1e-9)) * 60.0 if length else 0.0
        out.append(Segment(kind, start, tuple(end), length, f if kind != "rapid" else 0.0, op, secs, points or [],
                           arc, tool))
        pos[:] = end

    for raw in text.splitlines():
        code, comment = _strip(raw)
        m = re.match(r"\s*OP\s+\d+\s*:\s*(.*?)(?:,\s*T(\d+))?\s*$", comment)
        if m:
            op = m.group(1)
            tool = int(m.group(2)) if m.group(2) else 0
        words = [(a.upper(), float(b)) for a, b in _WORD.findall(code)]
        if not words:
            continue
        gs = [v for a, v in words if a == "G"]
        if 20 in gs:
            scale = INCH
        elif 21 in gs:
            scale = 1.0
        raw_vals = {a: v for a, v in words if a != "G"}
        vals = {a: (v * scale if a in LENGTHS or a == "F" else v) for a, v in words if a != "G"}
        if any(abs(g - 38.2) < 1e-6 or abs(g - 31) < 1e-6 for g in gs):
            continue  # a probing move ends wherever the probe touches
        if 90 in gs:
            incremental = False
        if any(g in gs for g in (28, 30, 53, 65)):
            incremental = incremental or 91 in gs
            continue
        if 92 in gs:
            for i, k in enumerate("XYZ"):
                if k in vals:
                    pos[i] = vals[k]
            continue
        if "F" in vals:
            feed = vals["F"]
        if "S" in vals:
            spindle = vals["S"]
        if any(abs(g - 33.1) < 1e-6 for g in gs):
            top, bottom = pos[2], vals.get("Z", pos[2])
            for z in (bottom, top):
                add("feed", [pos[0], pos[1], z], abs(top - bottom), spindle * vals.get("K", 0.0))
            continue
        new_motion = None
        for g in gs:
            name = "G%s" % _num(g)
            if name in MOTION:
                new_motion, cycle = name, None
            elif name in CYCLES + TAPS:
                new_motion, cycle_g = name, name
                cycle = {}
            elif name == "G80":
                cycle, new_motion = None, None
                motion = "G0"
            elif name == "G98":
                retract_r = False
            elif name == "G99":
                retract_r = True
            elif name == "G91":
                raise ValueError("incremental moves (G91) are not supported")
            elif name == "G4":
                secs = next((raw_vals[k] for k in "PSX" if k in raw_vals), None)
                if secs is not None:
                    out.append(Segment("dwell", tuple(pos), tuple(pos), 0.0, 0.0, op, secs))
                new_motion = "dwell"
        if new_motion == "dwell":
            continue
        if new_motion:
            motion = new_motion
        has_xyz = any(k in vals for k in "XYZ")
        if has_xyz and incremental:
            raise ValueError("incremental moves (G91) are not supported")
        if motion in CYCLES + TAPS:
            if cycle is None:
                continue
            for k in ("Z", "R", "Q", "P"):
                if k in vals:
                    cycle[k] = vals[k]
            if not has_xyz and new_motion is None:
                continue
            start_z = pos[2]
            r = cycle.get("R", start_z)
            z = cycle.get("Z", start_z)
            target = list(pos)
            for i, k in enumerate("XY"):
                if k in vals:
                    target[i] = vals[k]
            if start_z < r:
                add("rapid", [pos[0], pos[1], r], r - start_z, 0)
            add("rapid", [target[0], target[1], pos[2]], math.hypot(target[0] - pos[0], target[1] - pos[1]), 0)
            add("rapid", [pos[0], pos[1], r], abs(pos[2] - r), 0)
            q = cycle.get("Q") if cycle_g == "G83" else None
            if q and q > 0:
                depth = r
                while depth - q > z + 1e-9:
                    depth -= q
                    add("feed", [pos[0], pos[1], depth], abs(pos[2] - depth), feed)
                    add("rapid", [pos[0], pos[1], r], abs(r - depth), 0)
                    back = depth + min(0.5, q / 2.0)
                    add("rapid", [pos[0], pos[1], back], abs(back - r), 0)
            add("feed", [pos[0], pos[1], z], abs(pos[2] - z), feed)
            if cycle_g == "G82" and cycle.get("P"):
                out.append(Segment("dwell", tuple(pos), tuple(pos), 0.0, 0.0, op, cycle["P"]))
            clear = r if retract_r else max(start_z, r)
            if cycle_g in TAPS:
                add("feed", [pos[0], pos[1], r], abs(r - z), feed)
            add("rapid", [pos[0], pos[1], clear], abs(clear - pos[2]), 0)
            known = [True, True, True]
            continue
        if not has_xyz:
            continue
        end = list(pos)
        for i, k in enumerate("XYZ"):
            if k in vals:
                end[i] = vals[k]
                known[i] = True
        if motion == "G0":
            add("rapid", end, _dist(pos, end), 0)
        elif motion == "G1":
            add("feed", end, _dist(pos, end), feed)
        else:
            cx, cy = pos[0] + vals.get("I", 0.0), pos[1] + vals.get("J", 0.0)
            r0 = math.hypot(pos[0] - cx, pos[1] - cy)
            a0 = math.atan2(pos[1] - cy, pos[0] - cx)
            a1 = math.atan2(end[1] - cy, end[0] - cx)
            sweep = a1 - a0
            if motion == "G2":  # clockwise
                if sweep >= -1e-9:
                    sweep -= 2 * math.pi
            elif sweep <= 1e-9:
                sweep += 2 * math.pi
            length = math.hypot(r0 * abs(sweep), end[2] - pos[2])
            # the arc's extremes for the bounds: where it crosses 0, 90, 180 and 270 degrees
            pts = []
            for k in range(-8, 9):
                t = (k * math.pi / 2 - a0) / sweep if sweep else 0.0
                if 0.0 < t < 1.0:
                    a = a0 + sweep * t
                    pts.append((cx + r0 * math.cos(a), cy + r0 * math.sin(a), pos[2] + (end[2] - pos[2]) * t))
            add("feed", end, length, feed, pts, (cx, cy, r0, a0, sweep))
    return out


def _dist(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


JUNCTION_DEVIATION = 0.01  # mm, Grbl's default: how far a corner may be rounded at speed


def _direction(s: Segment, at_end: bool) -> Tuple[float, float, float]:
    pts = [s.start] + list(s.points) + [s.end]
    a, b = (pts[-2], pts[-1]) if at_end else (pts[0], pts[1])
    d = _dist(a, b)
    if d < 1e-12:
        d = _dist(s.start, s.end) or 1.0
        a, b = s.start, s.end
    return ((b[0] - a[0]) / d, (b[1] - a[1]) / d, (b[2] - a[2]) / d)


def _corner_speed(prev: Segment, nxt: Segment, accel: float) -> float:
    """The speed (mm/s) the tool can keep through the corner between two moves: Grbl's junction deviation
    model, so a straight continuation keeps full speed and a reversal stops."""
    u, v = _direction(prev, True), _direction(nxt, False)
    cos_theta = -(u[0] * v[0] + u[1] * v[1] + u[2] * v[2])
    if cos_theta >= 0.999999:
        return 0.0
    if cos_theta <= -0.999999:
        return math.inf
    sin_half = math.sqrt(0.5 * (1.0 - cos_theta))
    return math.sqrt(accel * JUNCTION_DEVIATION * sin_half / (1.0 - sin_half))


def _move_time(length: float, v0: float, v1: float, vmax: float, accel: float) -> float:
    """Seconds for a move of ``length`` mm entered at v0 and left at v1 (mm/s): speed up to vmax, cruise,
    slow down (a trapezoid, or a triangle when the move is too short to reach vmax)."""
    d_acc = max(0.0, (vmax * vmax - v0 * v0) / (2 * accel))
    d_dec = max(0.0, (vmax * vmax - v1 * v1) / (2 * accel))
    if d_acc + d_dec <= length:
        return (vmax - v0) / accel + (vmax - v1) / accel + (length - d_acc - d_dec) / vmax
    peak = math.sqrt(max(0.0, (2 * accel * length + v0 * v0 + v1 * v1) / 2.0))
    return max(0.0, (peak - v0) / accel) + max(0.0, (peak - v1) / accel)


def accelerate(segs: List[Segment], acceleration: float, rapid_rate: float) -> None:
    """Recompute each move's seconds with ``acceleration`` (mm/s^2): every move starts from and ends at the
    speed its corners allow (a look-ahead over the whole program, as a planner does), and stops at dwells
    and at the program's start and end."""
    if not acceleration or acceleration <= 0:
        return
    moves = [i for i, s in enumerate(segs) if s.kind in ("rapid", "feed") and s.length > 1e-9]
    if not moves:
        return
    vmax = [(rapid_rate if segs[i].kind == "rapid" else max(segs[i].feed, 1e-9)) / 60.0 for i in moves]
    n = len(moves)
    junction = [0.0] * (n + 1)  # speed limit at the start of move k (junction[n]: the end)
    for k in range(1, n):
        a, b = moves[k - 1], moves[k]
        if any(segs[j].kind == "dwell" for j in range(a + 1, b)):
            continue  # a dwell stops the tool
        junction[k] = min(_corner_speed(segs[a], segs[b], acceleration), vmax[k - 1], vmax[k])
    # backward: each move must be able to slow down to the next limit
    for k in range(n - 1, -1, -1):
        reach = math.sqrt(junction[k + 1] ** 2 + 2 * acceleration * segs[moves[k]].length)
        junction[k] = min(junction[k], reach)
    # forward: and to speed up from the one before
    for k in range(n):
        reach = math.sqrt(junction[k] ** 2 + 2 * acceleration * segs[moves[k]].length)
        junction[k + 1] = min(junction[k + 1], reach)
    for k, i in enumerate(moves):
        segs[i].seconds = _move_time(segs[i].length, junction[k], junction[k + 1], vmax[k], acceleration)


def analyze(text: str, rapid_rate: float = 3000.0, top: float = 0.0,
            acceleration: Optional[float] = None) -> Dict[str, Any]:
    """Machining time (feed moves at their feed, rapids at ``rapid_rate``; with ``acceleration`` in
    mm/s^2, speeding up, slowing down and cornering too), path lengths, and the box the tool's tip moves in
    while below ``top`` (Z of the stock's top), in total and per operation."""
    segs = parse(text, rapid_rate)
    full_speed = sum(s.seconds for s in segs)
    accelerate(segs, acceleration or 0.0, rapid_rate)
    total = sum(s.seconds for s in segs)
    ops: Dict[str, Dict[str, Any]] = {}
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    for s in segs:
        o = ops.setdefault(s.op or "", {"operation": s.op, "time_s": 0.0, "cut_length_mm": 0.0, "min_z": math.inf})
        o["time_s"] += s.seconds
        if s.kind == "feed":
            o["cut_length_mm"] += s.length
            for p in [s.start, s.end] + list(s.points):
                if p[2] < top - 1e-6:
                    for i in range(3):
                        lo[i], hi[i] = min(lo[i], p[i]), max(hi[i], p[i])
                o["min_z"] = min(o["min_z"], p[2])
    by_op = []
    for o in ops.values():
        if not o["operation"] and not o["time_s"]:
            continue
        by_op.append({"operation": o["operation"] or "(between operations)", "time_s": round(o["time_s"], 1),
                      "cut_length_mm": round(o["cut_length_mm"], 1),
                      "min_z": None if o["min_z"] == math.inf else round(o["min_z"], 3)})
    cut = sum(s.length for s in segs if s.kind == "feed")
    rapid = sum(s.length for s in segs if s.kind == "rapid")
    extra = {"time_at_full_feed_s": round(full_speed, 1), "acceleration_mm_s2": acceleration} if acceleration else {}
    return {"time_s": round(total, 1), "time": format_duration(total), **extra, "cut_length_mm": round(cut, 1),
            "rapid_length_mm": round(rapid, 1), "operations": by_op,
            "cut_box": None if lo[0] == math.inf else {"min": [round(v, 3) for v in lo], "max": [round(v, 3) for v in hi]}}


def format_duration(seconds: float) -> str:
    s = int(round(seconds))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    if h:
        return "%dh %dm" % (h, m)
    if m:
        return "%dm %ds" % (m, s)
    return "%ds" % s
