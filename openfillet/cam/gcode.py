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
"""

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

DIALECTS: Dict[str, Dict[str, Any]] = {
    "grbl": {"name": "Grbl 1.1", "ext": ".nc", "comment": "()", "canned": False, "m6": False,
             "header": ["G21 G90 G17 G94"], "end": ["M5", "M2"], "dwell": "G4 P%s", "rapid_feed": False},
    "linuxcnc": {"name": "LinuxCNC", "ext": ".ngc", "comment": "()", "canned": True, "m6": True,
                 "header": ["G21 G90 G17 G94 G40 G49 G80"], "end": ["M5", "M2"], "dwell": "G4 P%s",
                 "rapid_feed": False},
    "mach3": {"name": "Mach3", "ext": ".tap", "comment": "()", "canned": True, "m6": True,
              "header": ["G21 G90 G17 G94 G40 G49 G80"], "end": ["M5", "M30"], "dwell": None, "rapid_feed": False},
    "mach4": {"name": "Mach4", "ext": ".tap", "comment": "()", "canned": True, "m6": True,
              "header": ["G21 G90 G17 G94 G40 G49 G80"], "end": ["M5", "M30"], "dwell": None, "rapid_feed": False},
    "marlin": {"name": "Marlin", "ext": ".gcode", "comment": ";", "canned": False, "m6": False,
               "header": ["G21", "G90"], "end": ["M5"], "dwell": "G4 S%s", "rapid_feed": True},
}
POSTS = tuple(DIALECTS)
SPINDLE_WAIT = 2  # seconds to let the spindle get up to speed
MOTION = ("G0", "G1", "G2", "G3")
CYCLES = ("G81", "G82", "G83")
PASSED = MOTION + CYCLES + ("G4", "G80", "G90", "G91", "G98", "G99", "G17")


@dataclass
class Tool:
    number: int
    diameter: float
    kind: str = "end mill"  # or "drill"
    flutes: int = 2
    material: str = "carbide"

    def describe(self) -> str:
        if self.kind == "drill":
            return "%s mm %s drill" % (_num(self.diameter), self.material.upper() if self.material == "hss" else self.material)
        return "%s mm %d-flute %s end mill" % (_num(self.diameter), self.flutes,
                                                self.material.upper() if self.material == "hss" else self.material)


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


def _num(v: float, places: int = 3) -> str:
    s = ("%." + str(places) + "f") % v
    s = s.rstrip("0").rstrip(".") if "." in s else s
    return "0" if s in ("-0", "") else s


def extension(dialect: str) -> str:
    return DIALECTS[dialect]["ext"]


class _Writer:
    def __init__(self, program: Program):
        if program.dialect not in DIALECTS:
            raise ValueError("unknown post-processor %r; use one of %s" % (program.dialect, ", ".join(POSTS)))
        self.p = program
        self.d = DIALECTS[program.dialect]
        self.lines: List[str] = []
        self.dropped: Dict[str, int] = {}
        self.feed: Optional[float] = None  # the modal F word
        self.cut_feed: Optional[float] = None  # the last cutting feed
        self.pos: List[Optional[float]] = [None, None, None]  # machine coordinates
        self.retract_to_r = False  # G99 (else G98: back to the Z before the cycle)
        self.in_cycle = False

    def comment(self, text: str) -> None:
        text = re.sub(r"[()\n\r;]", " ", text).strip()
        if not text:
            return
        self.lines.append("(%s)" % text if self.d["comment"] == "()" else "; %s" % text)

    def emit(self, line: str) -> None:
        self.lines.append(line)

    def xyz(self, params: Dict[str, float]) -> Dict[str, float]:
        ox, oy, oz = self.p.origin
        out = {}
        for k, v in params.items():
            k = k.upper()
            if k == "X":
                v -= ox
            elif k == "Y":
                v -= oy
            elif k in ("Z", "R"):
                v -= oz
            out[k] = float(v)
        return out

    def words(self, params: Dict[str, float], keys: str) -> str:
        return " ".join("%s%s" % (k, _num(params[k])) for k in keys if k in params)

    def move(self, g: str, params: Dict[str, float]) -> None:
        parts = [g]
        coords = self.words(params, "XYZ")
        if coords:
            parts.append(coords)
        if g in ("G2", "G3"):
            parts.append(self.words(params, "IJK"))
        if g == "G0":
            if self.d["rapid_feed"] and self.feed != self.p.rapid_feed:
                parts.append("F%s" % _num(self.p.rapid_feed, 0))
                self.feed = self.p.rapid_feed
        else:
            f = params.get("F") or self.cut_feed
            if not f:
                raise ValueError("a cutting move without a feed rate")
            if f != self.feed:
                parts.append("F%s" % _num(f, 0))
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
        if self.d["canned"]:
            line = [g, self.words(params, "XYZ"), self.words(params, "R")]
            if g == "G83" and "Q" in params:
                line.append("Q%s" % _num(params["Q"]))
            if g == "G82" and "P" in params:
                line.append("P%s" % _num(params["P"]))
            f = params.get("F")
            if f:
                line.append("F%s" % _num(f, 0))
                self.feed = self.cut_feed = f
            self.emit(" ".join(x for x in line if x))
            self.in_cycle = True
            for i, k in enumerate("XY"):
                if k in params:
                    self.pos[i] = params[k]
            self.pos[2] = None  # R or the starting height: write the next Z move whatever it is
            return
        # expand for controllers without canned cycles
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
                self.move("G0", {"Z": depth + min(0.5, q / 2.0)})
            self.move("G1", {"Z": z, "F": f})
        else:
            self.move("G1", {"Z": z, "F": f})
        if g == "G82" and params.get("P") and self.d["dwell"]:
            self.emit(self.d["dwell"] % _num(params["P"]))
        self.move("G0", {"Z": clear})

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
        if self.in_cycle and g not in CYCLES:
            self.emit("G80")
            self.in_cycle = False
        if g in MOTION:
            self.move(g, p)
        elif g in CYCLES:
            self.cycle(g, p)
        elif g in ("G98", "G99"):
            self.retract_to_r = g == "G99"
            if self.d["canned"]:
                self.emit(g)
        elif g == "G4":
            if self.d["dwell"] and p.get("P"):
                self.emit(self.d["dwell"] % _num(p["P"]))
        elif g == "G91":
            raise ValueError("incremental moves (G91) in a toolpath are not supported")
        elif g == "G80":
            pass
        # G90 / G17 are in the header already

    def tool_change(self, op: Operation, first: bool) -> None:
        t = op.tool
        safe = {"Z": self.p.safe_z - self.p.origin[2]}
        if not first:
            self.emit("M5")
            self.move("G0", safe)
        if self.d["m6"]:
            self.emit("T%d M6" % t.number)
        elif not first:
            self.comment("Change to tool %d: %s, then resume" % (t.number, t.describe()))
            self.emit("M0")
        self.emit("S%d M3" % op.rpm)
        if self.d["dwell"]:
            self.emit(self.d["dwell"] % SPINDLE_WAIT)

    def write(self) -> str:
        p = self.p
        self.comment("%s, made by OpenFillet" % p.name)
        self.comment("Post: %s. Units mm. Origin X0 Y0 Z0: %s" % (self.d["name"], "; ".join(p.notes[:1]) or "model origin"))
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
            self.emit(line)
        current = None
        rpm = None
        for i, op in enumerate(p.operations):
            self.comment("OP %d: %s, T%d" % (i + 1, op.label, op.tool.number))
            if current != op.tool.number:
                self.tool_change(op, current is None)
                current, rpm = op.tool.number, op.rpm
            elif rpm != op.rpm:
                self.emit("S%d M3" % op.rpm)
                rpm = op.rpm
            for name, params in op.commands:
                self.command(name, params)
            if self.in_cycle:
                self.emit("G80")
                self.in_cycle = False
        self.comment("End")
        self.move("G0", {"Z": p.safe_z - p.origin[2]})
        for line in self.d["end"]:
            self.emit(line)
        return "\n".join(self.lines) + "\n"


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


def parse(text: str, rapid_rate: float = 3000.0) -> List[Segment]:
    """The tool's moves, in order, with their times. Understands absolute G0/G1/G2/G3 (XY plane), G4,
    the drilling cycles G81/G82/G83 with G98/G99, and comments ``OP n: label`` that name operations."""
    pos = [0.0, 0.0, 0.0]
    known = [False, False, False]
    motion = "G0"
    feed = 0.0
    retract_r = False
    cycle: Optional[Dict[str, float]] = None
    cycle_g = ""
    op = ""
    out: List[Segment] = []

    def add(kind: str, end: List[float], length: float, f: float, points=None) -> None:
        start = tuple(pos)
        secs = length / (rapid_rate if kind == "rapid" else max(f, 1e-9)) * 60.0 if length else 0.0
        out.append(Segment(kind, start, tuple(end), length, f if kind != "rapid" else 0.0, op, secs, points or []))
        pos[:] = end

    for raw in text.splitlines():
        code, comment = _strip(raw)
        m = re.match(r"\s*OP\s+\d+\s*:\s*(.*?)(?:,\s*T\d+)?\s*$", comment)
        if m:
            op = m.group(1)
        words = [(a.upper(), float(b)) for a, b in _WORD.findall(code)]
        if not words:
            continue
        gs = [v for a, v in words if a == "G"]
        vals = {a: v for a, v in words if a != "G"}
        if "F" in vals:
            feed = vals["F"]
        new_motion = None
        for g in gs:
            name = "G%s" % _num(g)
            if name in MOTION:
                new_motion, cycle = name, None
            elif name in CYCLES:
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
                secs = vals.get("P", vals.get("S", 0.0))
                if "S" in vals or "P" in vals:
                    out.append(Segment("dwell", tuple(pos), tuple(pos), 0.0, 0.0, op, secs))
                new_motion = "dwell"
        if new_motion == "dwell":
            continue
        if new_motion:
            motion = new_motion
        has_xyz = any(k in vals for k in "XYZ")
        if motion in CYCLES:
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
            add("rapid", [pos[0], pos[1], clear], abs(clear - z), 0)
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
            add("feed", end, length, feed, pts)
    return out


def _dist(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def analyze(text: str, rapid_rate: float = 3000.0, top: float = 0.0) -> Dict[str, Any]:
    """Machining time (feed moves at their feed, rapids at ``rapid_rate``, no acceleration), path
    lengths, and the box the tool's tip moves in while below ``top`` (Z of the stock's top), in total
    and per operation."""
    segs = parse(text, rapid_rate)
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
    return {"time_s": round(total, 1), "time": format_duration(total), "cut_length_mm": round(cut, 1),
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
