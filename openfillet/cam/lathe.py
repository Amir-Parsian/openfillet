"""G-code for CNC lathes: write a program from the operations :mod:`openfillet.cam.turning` plans, read it
back, and turn the stock with it on a grid to check it against the part.

X is a diameter and Z0 the finished face. Controllers (``CONTROLS``):

- ``fanuc`` (G-code system A, the usual one on lathes: G50 caps the speed, G98/G99 feed per minute or
  revolution): rough with G71 and finish with G70, both in their two-block form, threads with the two-block G76;
  with ``canned`` off written out as moves, threads with G92.
- ``haas``: written out as moves, threads with G92, whose forms do not depend on the control's settings.
- ``linuxcnc``: written out as moves, diameters with G7, threads with G33; ``T.. M6 G43``.

Finishing passes run with nose radius compensation (G42 outside, G41 in a bore), so the nose radius and tip
direction of those tools must be in the control's offset table; the header says which. Every other number is for
the tool's corner as a tool setter measures it, a grooving or parting tool's being its chuck-side corner.
"""

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import turning
from .gcode import INCH, _num, comment_text
from .turning import CLEAR, DRILL_POINT, START, TIP, TOL, Contour, Operation, Part, Setup, Tool

CONTROLS: Dict[str, Dict[str, Any]] = {
    "fanuc": {"name": "Fanuc", "ext": ".nc", "capitals": True, "points": True, "percent": True, "number": "O%04d",
              "header": ["G18 G40 G97 G99"], "home": ["G28 U0. W0."], "dwell": "G4 X%s", "end": "M30",
              "canned": True, "thread": "G76"},
    "haas": {"name": "Haas", "ext": ".nc", "capitals": True, "points": True, "percent": True, "number": "O%05d",
             "header": ["G18 G40 G97 G99"], "home": ["G53 G0 X0.", "G53 G0 Z0."], "dwell": "G4 P%s", "end": "M30",
             "canned": False, "thread": "G92"},
    "linuxcnc": {"name": "LinuxCNC", "ext": ".ngc", "capitals": False, "points": False, "percent": False, "number": None,
                 "header": ["G18 G7 G90 G40 G80 G97 G95"], "home": None, "dwell": "G4 P%s", "end": "M2",
                 "canned": False, "thread": "G33"},
}
POSTS = tuple(CONTROLS)
COOLANT_CODES = {"mist": "M7", "flood": "M8"}
FOOT = 0.3048
TOOL_CHANGE_TIME = 4.0  # s
RAPID_RATE = 15000.0  # mm/min
TRAIL = 3.0  # mm of a turning insert's edge behind its nose
MAX_TOOL = 99


@dataclass
class Program:
    name: str
    dialect: str
    operations: List[Operation]
    stock_radius: float
    notes: List[str] = field(default_factory=list)
    units: str = "mm"
    coolant: str = "flood"
    max_rpm: float = 3000
    number: int = 1001
    work_offset: Optional[str] = None
    canned: Optional[bool] = None  # G71, G70 and G76; None: as the control does it
    change_at: Optional[Tuple[float, float]] = None  # X (diameter) and Z for tool changes; None: the machine's home
    catcher_out: Optional[int] = None  # M codes of a parts catcher
    catcher_in: Optional[int] = None
    start_lines: Sequence[str] = ()
    end_lines: Sequence[str] = ()


class _Writer:
    def __init__(self, p: Program):
        if p.dialect not in CONTROLS:
            raise ValueError("lathe programs are written for %s, not %r" % (", ".join(POSTS), p.dialect))
        self.p, self.d = p, CONTROLS[p.dialect]
        self.canned = self.d["canned"] if p.canned is None else p.canned
        if self.canned and not self.d["canned"]:
            raise ValueError("G71, G70 and G76 cycles are written for fanuc only")
        self.cycle = "G92" if self.d["thread"] == "G76" and not self.canned else self.d["thread"]
        inch = p.units == "inch"
        self.scale, self.places = (1.0 / INCH, 4) if inch else (1.0, 3)
        self.lines: List[str] = []
        self.at: List[Optional[str]] = [None, None]  # X and Z words as written
        self.feed: Optional[str] = None
        self.sign = 1.0
        self.blocks: Dict[int, Tuple[int, int]] = {}  # contour id -> its N numbers
        self.n = 0
        self.capped: Optional[int] = None
        self.turning = ""  # the last speed line of the tool in use
        self.comp = False  # nose radius compensation is on

    def comment(self, text: str) -> None:
        text = comment_text(text, self.d["capitals"])
        while text:
            cut = len(text) if len(text) <= 70 else max(text.rfind(" ", 0, 70), 40)
            self.lines.append("(%s)" % text[:cut].strip())
            text = text[cut:].strip()

    def num(self, v: float, places: Optional[int] = None) -> str:
        s = _num(v, self.places if places is None else places)
        return s + "." if self.d["points"] and "." not in s else s

    def x(self, u: float) -> str:
        return "X" + self.num(2 * self.sign * u * self.scale)

    def z(self, z: float) -> str:
        return "Z" + self.num(z * self.scale)

    def f(self, v: float) -> str:
        word = "F" + self.num(v * self.scale, 4 if self.scale == 1 else 5)
        if word == self.feed:
            return ""
        self.feed = word
        return word

    def move(self, g: str, z: Optional[float] = None, u: Optional[float] = None, f: Optional[float] = None,
             extra: str = "", label: str = "") -> bool:
        words = []
        for i, w in enumerate((None if u is None else self.x(u), None if z is None else self.z(z))):
            if w is not None and w != self.at[i]:
                words.append(w)
                self.at[i] = w
        if not words:
            return False
        parts = [label, g] + words + [extra, self.f(f) if f else ""]
        self.lines.append(" ".join(w for w in parts if w))
        return True

    def contour(self, c: Contour, feed: float, label: bool = False) -> Tuple[int, int]:
        """A finishing contour with compensation on, from the tool's place in front of it."""
        comp = "G0 G41" if self.sign < 0 else "G0 G42"
        first, last = self.n + 10, self.n + 20
        self.n = last
        self.move(comp, u=c.start[1], label="N%d" % first if label else "")
        cmds = [("feed", {"z": c.start[0], "u": c.start[1], "f": feed})] + turning.contour_path(c, feed)
        for i, (kind, q) in enumerate(cmds):
            self.cut(kind, q, "N%d" % last if label and i == len(cmds) - 1 else "")
        return first, last

    def cut(self, kind: str, q: Dict[str, Any], label: str = "") -> None:
        if kind == "arc":
            a = self.at[:]
            r = math.hypot(q["z"] - q["centre"][0], q["u"] - q["centre"][1])
            self.move("G2" if q["cw"] == (self.sign > 0) else "G3", q["z"], q["u"], q["f"],
                      "R" + self.num(r * self.scale), label)
            if a == self.at and label:
                raise ValueError("a contour ends with an arc too short to write")
        else:
            self.move("G1", q["z"], q["u"], q["f"], label=label)

    def thread(self, q: Dict[str, Any]) -> None:
        depth, end, depths = q["surface"] - q["root"], q["z1"] - q["pull"], q["depths"]
        pitch = "%s" + self.num(q["lead"] * self.scale, 4 if self.scale == 1 else 6)
        if self.cycle == "G76":
            whole = 1000 if self.scale == 1 else 10000
            self.move("G0", q["z0"], q["u"])
            self.lines.append("G76 P02%02d%02d Q%d R%s" % (
                10 if q["pull"] else 0, q["angle"], round(0.1 * self.scale * whole),
                self.num((depth - depths[-3]) * self.scale)))
            self.lines.append("G76 %s %s P%d Q%d %s" % (self.x(q["root"]), self.z(end), round(depth * self.scale * whole),
                                                        round(depths[0] * self.scale * whole), pitch % "F"))
            self.feed = None
            return
        for d in depths:
            self.move("G0", q["z0"] + turning.flank(q["angle"]) * (depth - d), q["u"])
            if self.cycle == "G92":
                self.lines.append("G92 %s %s %s" % (self.x(q["surface"] - d), self.z(end), pitch % "F"))
            else:
                self.move("G0", u=q["surface"] - d)
                self.move("G33", end, extra=pitch % "K")
                self.move("G0", u=q["u"])
        self.feed = None

    def command(self, name: str, q: Dict[str, Any]) -> None:
        if name == "rapid":
            comp = self.comp
            if self.move("G0 G40" if comp else "G0", q.get("z"), q.get("u")):
                self.comp = False
        elif name in ("feed", "arc"):
            self.cut(name, q)
        elif name == "dwell":
            self.lines.append(self.d["dwell"] % self.num(q["s"], 3))
        elif name == "m":
            code = self.p.catcher_out if q["which"] == "catcher_out" else self.p.catcher_in
            if code is not None:
                self.lines.append("M%d" % code)
        elif name == "thread":
            self.thread(q)
        elif name == "rough":
            c = q["contour"]
            self.move("G0", START, q["from"])
            if not self.canned:
                for kind, w in turning.rough_path(c, q["from"], q["depth"], q["f"]):
                    self.command(kind, w)
                self.move("G0", u=q["from"])
                return
            first, last = self.n + 10, self.n + 20
            at = self.at[:]
            self.lines.append("G71 U%s R%s" % (self.num(q["depth"] * self.scale), self.num(turning.RETRACT * self.scale)))
            self.lines.append("G71 P%d Q%d U%s W%s F%s" % (
                first, last, self.num(2 * self.sign * turning.ROUGH_U * self.scale),
                self.num(turning.ROUGH_W * self.scale), self.num(q["f"] * self.scale, 4 if self.scale == 1 else 5)))
            self.feed = None
            self.blocks[id(c)] = self.contour(c, q["finish"], True)
            self.feed, self.at = None, at  # the cycle ends where it started
        elif name == "finish":
            self.move("G0", START, q["from"])
            block = self.blocks.get(id(q["contour"]))
            if block:
                self.lines.append("G70 P%d Q%d" % block)
                self.feed = None
            else:
                self.contour(q["contour"], q["f"])
            self.comp = True
        else:
            raise ValueError("unknown command %r" % name)

    def speed(self, op: Operation) -> None:
        cap = int(self.p.max_rpm)
        if op.speed.css:
            s = int(round(op.speed.css / FOOT if self.scale != 1 else op.speed.css))
            if self.d["home"] is None:
                line = "G96 D%d S%d M3" % (cap, s)
            else:
                line = "G96 S%d M3" % s
                if self.capped != cap:
                    self.lines.append("G50 S%d" % cap)
                    self.capped = cap
        else:
            line = "G97 S%d M3" % op.speed.rpm
        if line != self.turning:
            self.lines.append(line)
            self.turning = line

    def home(self) -> None:
        if self.p.change_at is not None or self.d["home"] is None:
            x, z = self.p.change_at or (2 * self.p.stock_radius + 60.0, 60.0)
            self.sign = 1.0
            self.move("G0", z, x / 2.0)
        else:
            self.lines += self.d["home"]
            self.at = [None, None]

    def write(self) -> str:
        p, d = self.p, self.d
        tools: List[Tool] = []
        for op in p.operations:
            if op.tool not in tools:
                tools.append(op.tool)
            if op.tool.number > MAX_TOOL:
                raise ValueError("a lathe's tool number has two digits, not T%d" % op.tool.number)
        if d["percent"]:
            self.lines += ["%", "%s (%s)" % (d["number"] % p.number, comment_text(p.name, True)[:40])]
        else:
            self.comment(p.name)
        for note in p.notes:
            self.comment(note)
        for t in tools:
            self.comment("T%d %s" % (t.number, t.describe()))
        self.lines += ["G20" if self.scale != 1 else "G21"] + d["header"]
        if p.work_offset:
            self.lines.append(p.work_offset)
        self.lines += list(p.start_lines)
        coolant = COOLANT_CODES.get(p.coolant)
        now: Optional[int] = None
        for op in p.operations:
            if op.tool.number != now:
                if now is not None and coolant:
                    self.lines.append("M9")
                self.home()
            self.comment(op.label)
            if op.tool.number != now:
                n = op.tool.number
                self.lines.append("T%02d%02d" % (n, n) if d["home"] else "T%d M6 G43" % n)
                now, self.turning = n, ""
                fresh = True
            else:
                fresh = False
            self.sign = -1.0 if op.internal else 1.0
            self.speed(op)
            self.feed = None
            for i, (name, q) in enumerate(op.commands):
                self.command(name, q)
                if not i and fresh and coolant:
                    self.lines[-1] += " " + coolant
        if coolant:
            self.lines.append("M9")
        self.home()
        self.lines.append("M5")
        self.lines += list(p.end_lines)
        self.lines.append(d["end"])
        if d["percent"]:
            self.lines.append("%")
        return "\n".join(self.lines) + "\n"


def program_settings(m: Dict[str, Any]) -> Dict[str, Any]:
    """The fields of a :class:`Program` a saved lathe (openfillet.cam.machine) fills in."""
    out: Dict[str, Any] = {k: m[k] for k in ("units", "coolant", "max_rpm", "catcher_out", "catcher_in", "start_lines",
                                            "end_lines") if k in m}
    if "program_number" in m:
        out["number"] = m["program_number"]
    if "canned_cycles" in m:
        out["canned"] = m["canned_cycles"]
    if "tool_change_at" in m:
        out["change_at"] = tuple(m["tool_change_at"])
    if m.get("work_offset", "none") != "none":
        out["work_offset"] = m["work_offset"]
    return out


def sample(m: Dict[str, Any], name: str = "") -> str:
    """A short program as a saved lathe gets it, to hold against one that is known to run on it."""
    part = Part(30.0, Contour((0.0, 10.0), [turning.Elem(-1.0, 11.0), turning.Elem(-20.0, 11.0), turning.Elem(-20.0, 14.0),
                                            turning.Elem(-30.0, 14.0)]))
    plan = turning.plan(part, turning.Options("steel", 15.0, max_rpm=m.get("max_rpm") or 3000),
                        turning.Turret(m.get("tools") or ()))
    notes = ["%sa sample, not for cutting" % (name + ": " if name else "")]
    return post(Program("Sample", m["controller"], plan.setups[0].operations, 15.0, notes, **program_settings(m)))


def post(p: Program) -> str:
    """The program's text."""
    return _Writer(p).write()


# ----------------------------------------------------------------------
# reading a program back
# ----------------------------------------------------------------------

@dataclass
class Move:
    kind: str  # rapid, feed, thread, dwell
    z0: float
    r0: float
    z1: float
    r1: float
    tool: int = 0
    centre: Optional[Tuple[float, float]] = None
    cw: bool = False
    f: float = 0.0  # mm per revolution
    comp: int = 40
    css: float = 0.0  # m/min, else rpm
    rpm: float = 0.0
    cap: float = math.inf
    label: str = ""
    seconds: float = 0.0  # of a dwell

    def points(self, step: float) -> List[Tuple[float, float]]:
        """(z, r) from start to end."""
        return [(self.z0, self.r0)] + turning.along((self.z0, self.r0), turning.Elem(self.z1, self.r1, self.centre, self.cw),
                                                   step)

    @property
    def length(self) -> float:
        if self.centre:
            r, _, sweep = turning.arc_angles((self.z0, self.r0), turning.Elem(self.z1, self.r1, self.centre, self.cw))
            return r * abs(sweep)
        return math.hypot(self.z1 - self.z0, self.r1 - self.r0)

    def time(self, rapid: float = RAPID_RATE) -> float:
        """Seconds."""
        if self.kind == "dwell":
            return self.seconds
        if self.kind == "rapid":
            return self.length / rapid * 60.0 + (0.1 if self.length > TOL else 0.0)
        total, n = 0.0, 8 if self.css and abs(self.r1 - self.r0) > TOL else 1
        for i in range(n):
            r = abs(self.r0 + (self.r1 - self.r0) * (i + 0.5) / n)
            rpm = min(self.cap, self.css * 1000.0 / (2 * math.pi * max(r, 0.01))) if self.css else self.rpm
            total += self.length / n / max(self.f * rpm, 1e-6) * 60.0
        return total


_WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")


class _Reader:
    def __init__(self, text: str):
        self.blocks: List[Tuple[Optional[int], List[Tuple[str, float, str]], str]] = []
        label = ""
        for line in text.splitlines():
            notes = re.findall(r"\(([^)]*)\)", line)
            code = re.sub(r"\([^)]*\)", "", line.upper()).strip()
            if notes and not code:
                label = notes[0]
            words = [(a, float(b), b) for a, b in _WORD.findall(code)]
            n = int(words[0][1]) if words and words[0][0] == "N" else None
            if n is not None:
                words = words[1:]
            if words:
                self.blocks.append((n, words, label))
        self.moves: List[Move] = []
        self.z, self.r = math.nan, math.nan
        self.g, self.f, self.comp = 0, 0.0, 40
        self.css, self.rpm, self.cap = 0.0, 0.0, math.inf
        self.k, self.tool, self.label = 1.0, 0, ""
        self.rough: Dict[str, float] = {}
        self.fine: Dict[str, Any] = {}

    def add(self, kind: str, z: float, r: float, **kw: Any) -> None:
        if not math.isnan(self.z) and not math.isnan(self.r):
            self.moves.append(Move(kind, self.z, self.r, z, r, self.tool, kw.get("centre"), kw.get("cw", False),
                                   kw.get("f", self.f), self.comp, self.css, self.rpm, self.cap, self.label))
        elif kind != "rapid":
            raise ValueError("the program cuts before it says where the tool is")
        self.z, self.r = z, r

    def between(self, p: int, q: int) -> Tuple[int, int]:
        numbers = [b[0] for b in self.blocks]
        if p not in numbers or q not in numbers:
            raise ValueError("a cycle calls blocks N%d to N%d, which are not there" % (p, q))
        return numbers.index(p), numbers.index(q)

    def run(self) -> List[Move]:
        i = 0
        while i < len(self.blocks):
            i = self.block(i)
        return self.moves

    def block(self, i: int) -> int:
        """Carry out block ``i``; returns the next one's number."""
        _, words, self.label = self.blocks[i]
        v = {a: b for a, b, _ in words if a not in "GM"}
        raw = {a: c for a, _, c in words}
        g = [int(round(b * 10)) / 10.0 for a, b, _ in words if a == "G"]
        if "T" in v:
            t = int(v["T"])
            self.tool = t // 100 if t >= 100 else t
        for c in g:
            if c in (20, 21):
                self.k = INCH if c == 20 else 1.0
            elif c in (40, 41, 42):
                self.comp = int(c)
            elif c == 96:
                self.css, self.rpm = v["S"] * (FOOT if self.k != 1 else 1.0), 0.0
                self.cap = v.get("D", self.cap)
            elif c == 97 and "S" in v:
                self.css, self.rpm = 0.0, v["S"]
        if 50 in g:
            self.cap = v.get("S", self.cap)
            return i + 1
        if 4 in g:
            self.moves.append(Move("dwell", self.z, self.r, self.z, self.r, self.tool, label=self.label,
                                   seconds=v.get("X", v.get("P", 0.0))))
            return i + 1
        if 28 in g or 53 in g:
            self.z = self.r = math.nan
            return i + 1
        k = self.k
        x = v["X"] * k / 2.0 if "X" in v else self.r
        z = v["Z"] * k if "Z" in v else self.z
        if 71 in g:
            if "P" not in v:
                self.rough = {"depth": v["U"] * k, "retract": v["R"] * k}
                return i + 1
            a, b = self.between(int(v["P"]), int(v["Q"]))
            self.g71(a, b, v["U"] * k / 2.0, v["W"] * k, v["F"] * k)
            return b + 1
        if 70 in g:
            a, b = self.between(int(v["P"]), int(v["Q"]))
            start, label = (self.z, self.r), self.label
            j = a
            while j <= b:
                was = len(self.moves)
                j = self.block(j)
                for m in self.moves[was:]:
                    m.label = label
            self.label = label
            self.add("rapid", *start)
            return i + 1
        if 76 in g:
            if "X" not in v:
                p = raw["P"].zfill(6)
                self.fine = {"passes": int(p[:2]), "pull": int(p[2:4]) / 10.0, "angle": int(p[4:]), "allow": v["R"] * k}
                return i + 1
            unit = k / (1000.0 if k == 1 else 10000.0)
            self.g76(x, z, v["P"] * unit, v["Q"] * unit, v["F"] * k)
            return i + 1
        if 92 in g:
            start = (self.z, self.r)
            self.add("rapid", self.z, x)
            self.add("thread", z, x, f=v["F"] * k)
            self.add("rapid", self.z, start[1])
            self.add("rapid", *start)
            return i + 1
        if "F" in v:
            self.f = v["F"] * k
        for c in g:
            if c in (0, 1, 2, 3, 33):
                self.g = int(c)
        if "X" not in v and "Z" not in v:
            return i + 1
        if self.g == 0:
            self.add("rapid", z, x)
        elif self.g == 33:
            self.add("thread", z, x, f=v["K"] * k)
        elif self.g == 1:
            self.add("feed", z, x)
        else:
            cw, r = self.g == 2, v["R"] * k
            dz, dx = z - self.z, x - self.r
            d = math.hypot(dz, dx)
            h = math.sqrt(max(0.0, r * r - d * d / 4)) / max(d, 1e-9)
            side = -1.0 if cw else 1.0  # the centre of a short arc: right of a clockwise one
            centre = (self.z + dz / 2 - side * dx * h, self.r + dx / 2 + side * dz * h)
            self.add("feed", z, x, centre=centre, cw=cw)
        return i + 1

    def g71(self, a: int, b: int, du: float, dw: float, feed: float) -> None:
        z0, r0, before, comp, f, label = self.z, self.r, self.moves, self.comp, self.f, self.label
        self.moves = []
        j = a
        while j <= b:
            j = self.block(j)
        got, self.moves, self.comp, self.f, self.label = self.moves, before, 40, f, label
        sign = -1.0 if du < 0 else 1.0
        c = Contour((got[1].z1, sign * got[1].r1))
        for m in got[2:]:
            c.elems.append(turning.Elem(m.z1, sign * m.r1, (m.centre[0], sign * m.centre[1]) if m.centre else None,
                                        m.cw == (sign > 0)))
        self.z, self.r = z0, r0
        for kind, q in turning.rough_path(c, sign * r0, self.rough["depth"], feed, self.rough["retract"], abs(du), dw, z0):
            z, r = q.get("z", self.z), sign * q["u"] if "u" in q else self.r
            centre = (q["centre"][0], sign * q["centre"][1]) if q.get("centre") else None
            self.add("rapid" if kind == "rapid" else "feed", z, r, f=feed, centre=centre, cw=q.get("cw", False) == (sign > 0))
        self.add("rapid", z0, r0)
        self.comp = comp

    def g76(self, root: float, end: float, depth: float, first: float, lead: float) -> None:
        z0, r0 = self.z, self.r
        sign = 1.0 if root < r0 else -1.0
        last = depth - self.fine["allow"]
        depths, n = [], 1
        while first * math.sqrt(n) < last - 1e-9 and n < 200:
            depths.append(first * math.sqrt(n))
            n += 1
        depths += [last] + [depth] * self.fine["passes"]
        pull = self.fine["pull"] * lead
        for d in depths:
            r = root + sign * (depth - d)
            self.add("rapid", z0 + turning.flank(self.fine["angle"]) * (depth - d), r0)
            self.add("rapid", self.z, r)
            self.add("thread", end + pull, r, f=lead)
            if pull:
                self.add("thread", end, r + sign * min(pull, depth), f=lead)
            self.add("rapid", self.z, r0)
            self.add("rapid", z0, r0)


def parse(text: str) -> List[Move]:
    """The moves of a program this module wrote, its cycles written out. Lengths in mm, X as a radius."""
    return _Reader(text).run()


def times(moves: Sequence[Move], rapid: float = RAPID_RATE) -> Tuple[float, Dict[str, float]]:
    """Seconds in all, tool changes included, and by operation."""
    by: Dict[str, float] = {}
    total, tool = 0.0, None
    for m in moves:
        s = m.time(rapid)
        if m.tool != tool:
            s, tool = s + TOOL_CHANGE_TIME, m.tool
        by[m.label] = by.get(m.label, 0.0) + s
        total += s
    return total, by


# ----------------------------------------------------------------------
# turning the stock with it
# ----------------------------------------------------------------------

class Blank:
    """The stock as two heights on a grid along z: of the outside (u = r) and of the hole (u = -r). Without
    material the two meet."""

    def __init__(self, length: float, extra: float, cells: int = 2600):
        self.length, self.lo, self.hi = length, -length - extra, extra
        self.dz = max(0.02, (self.hi - self.lo) / cells)
        self.n = int(math.ceil((self.hi - self.lo) / self.dz))
        self.dz = (self.hi - self.lo) / self.n
        self.out = [-1.0] * self.n  # no material: below the axis
        self.hole = [0.0] * self.n

    def fill(self, front: float, back: float, radius: float, bore: float) -> "Blank":
        for i in range(self.n):
            if back <= self.at(i) <= front:
                self.out[i], self.hole[i] = radius, -bore
        return self

    def at(self, i: int) -> float:
        return self.lo + (i + 0.5) * self.dz

    def cell(self, z: float) -> int:
        return max(0, min(self.n - 1, int((z - self.lo) / self.dz)))

    def turned_round(self) -> "Blank":
        b = Blank.__new__(Blank)
        b.length, b.lo, b.hi, b.dz, b.n = self.length, self.lo, self.hi, self.dz, self.n
        b.out, b.hole = self.out[::-1], self.hole[::-1]
        return b


def _spread(blank: Blank, contour: Sequence[Tuple[float, float]], top: bool) -> Dict[int, float]:
    """The highest (``top``) or lowest u of a line of points in every cell it passes."""
    pick = max if top else min
    out: Dict[int, float] = {}
    for (z0, u0), (z1, u1) in zip(contour, contour[1:]):
        a, b = sorted((blank.cell(z0), blank.cell(z1)))
        for i in range(a, b + 1):
            if abs(z1 - z0) < 1e-9:
                u = pick(u0, u1)
            else:
                lo, hi = blank.lo + i * blank.dz, blank.lo + (i + 1) * blank.dz
                t = [min(1.0, max(0.0, (z - z0) / (z1 - z0))) for z in (lo, hi)]
                u = pick(u0 + (u1 - u0) * t[0], u0 + (u1 - u0) * t[1])
            out[i] = pick(out[i], u) if i in out else u
    return out


class Check:
    """What turning the stock with a program showed."""

    def __init__(self) -> None:
        self.crashes: List[str] = []
        self.gouges: List[str] = []
        self.left: List[str] = []
        self.parted = False

    def texts(self) -> List[str]:
        return self.crashes + self.gouges + self.left


def _shape(tool: Tool, dz: float) -> List[float]:
    """How high a tool's edge is above its programmed corner, cell by cell towards +z."""
    if tool.width:
        n = max(1, int(tool.width / dz - 1e-6))
        out = []
        for k in range(n):
            d = min((k + 0.5) * dz, tool.width - (k + 0.5) * dz)
            out.append(tool.nose - math.sqrt(max(0.0, tool.nose ** 2 - (tool.nose - d) ** 2)) if d < tool.nose else 0.0)
        return out
    r = tool.nose
    return [r - math.sqrt(max(0.0, r * r - (r - (k + 0.5) * dz) ** 2)) for k in range(int(r / dz))] or [0.0]


def _say(seen: List[str], text: str) -> None:
    if text not in seen:
        seen.append(text)


def cut(blank: Blank, moves: Sequence[Move], tools: Dict[int, Tool], spans: Sequence[Tuple[bool, float, float]],
        check: Check) -> None:
    """Take away what the moves cut. ``spans`` are the planned threads: (internal, front, back)."""
    i = 0
    while i < len(moves):
        m = moves[i]
        tool = tools.get(m.tool)
        if tool is None or m.kind == "dwell":
            i += 1
            continue
        s = -1.0 if tool.internal or tool.kind == "drill" else 1.0
        surface = blank.hole if s < 0 else blank.out
        if m.comp != 40 and m.kind != "rapid":
            j = i
            pts = [(m.z0, s * m.r0)]
            while j < len(moves) and moves[j].comp != 40 and moves[j].kind == "feed":
                pts += [(z, s * r) for z, r in moves[j].points(blank.dz)[1:]]
                j += 1
            _follow(blank, surface, pts, tool.nose)
            i = j
            continue
        if tool.kind == "drill":
            _drill(blank, m, tool, check)
            i += 1
            continue
        dz = blank.dz
        shape = _shape(tool, dz)
        line = [(z, s * r) for z, r in ([(m.z0, m.r0), (m.z1, m.r1)] if not m.centre else m.points(dz))]
        if m.kind == "rapid":
            _rapid(blank, surface, line, shape, tool, m, s, check)
            i += 1
            continue
        low = _spread(blank, line, False)
        if m.kind == "thread":
            exempt = [(blank.cell(b), blank.cell(f)) for inside, f, b in spans if inside == (s < 0)]
            for c, u in low.items():
                if not any(a <= c <= b for a, b in exempt):
                    surface[c] = min(surface[c], max(u, surface[c] if _empty(blank, c) else u))
            i += 1
            continue
        for c, u in low.items():
            for k, h in enumerate(shape):
                if c + k < blank.n and u + h < surface[c + k]:
                    surface[c + k] = u + h
        if not tool.width and abs(m.z1 - m.z0) < TOL and s * (m.r1 - m.r0) < 0:  # facing: the edge behind the nose
            c, u = blank.cell(m.z0), s * m.r1
            for k in range(len(shape), int(TRAIL / dz)):
                if c + k < blank.n:
                    surface[c + k] = min(surface[c + k], u + 0.09 * k * dz)
        i += 1


def _empty(blank: Blank, c: int) -> bool:
    return blank.out[c] <= -blank.hole[c] + 1e-9


def _follow(blank: Blank, surface: List[float], pts: Sequence[Tuple[float, float]], r: float) -> None:
    """A nose of radius ``r`` rolling along a contour that runs towards the chuck, as compensation moves it."""
    dz = blank.dz
    h = _spread(blank, pts, True)
    lo, hi = min(h), max(h)
    n = int(r / dz)
    ball = [(k, math.sqrt(max(0.0, r * r - (k * dz) ** 2))) for k in range(-n, n + 1)]
    for c in range(lo + n, hi + 1):
        centre = max(h[c + k] + b for k, b in ball if lo <= c + k <= hi)
        for k, b in ball:
            if 0 <= c + k < blank.n and centre - b < surface[c + k]:
                surface[c + k] = centre - b


def _drill(blank: Blank, m: Move, tool: Tool, check: Check) -> None:
    r, z = tool.diameter / 2, m.z1
    if m.kind == "rapid" and m.z1 > m.z0 - TOL:
        return
    c0 = blank.cell(z)
    for c in range(c0, blank.n):
        u = -min(r, max(0.0, blank.at(c) - z) * r / (DRILL_POINT * 2 * r))
        if m.kind == "rapid":
            if not _empty(blank, c) and blank.hole[c] > u + 0.1:
                _say(check.crashes, "%s: the drill runs into the work at rapid speed at Z%s" % (m.label, _num(z, 1)))
                return
        elif blank.hole[c] > u:
            blank.hole[c] = u


def _rapid(blank: Blank, surface: List[float], line: Sequence[Tuple[float, float]], shape: Sequence[float], tool: Tool,
           m: Move, s: float, check: Check) -> None:
    low = _spread(blank, line, False)
    hit = None
    for c, u in low.items():
        z = blank.at(c)
        if z < min(line[0][0], line[-1][0]) - blank.dz or z > max(line[0][0], line[-1][0]) + blank.dz:
            continue  # off the grid: in front of it
        for k, h in enumerate(shape):
            if c + k < blank.n and not _empty(blank, c + k) and u + h < surface[c + k] - 0.02:
                hit = (blank.at(c + k), surface[c + k])
                break
        if hit:
            break
    if hit:
        _say(check.crashes, "%s: the tool runs into the work at rapid speed at Z%s, D%s"
             % (m.label, _num(hit[0], 1), _num(2 * abs(hit[1]), 1)))
    if s < 0 and tool.min_bore:
        z = max(min(m.z0, m.z1), blank.lo)
        ring = [-blank.hole[c] for c in range(blank.cell(z), blank.n) if not _empty(blank, c)]
        if ring and min(ring) + min(m.r0, m.r1) < 0.93 * tool.min_bore:
            _say(check.crashes, "%s: T%d needs a hole of D%s and has D%s" % (m.label, tool.number, _num(tool.min_bore, 1),
                                                                            _num(2 * min(ring), 1)))


def _ranges(bad: Sequence[Tuple[float, float]], gap: float) -> List[Tuple[float, float, float]]:
    """Cells with an error (z, mm) as (from, to, worst)."""
    out: List[Tuple[float, float, float]] = []
    for z, e in bad:
        if out and z - out[-1][1] <= gap:
            out[-1] = (out[-1][0], z, max(out[-1][2], e))
        else:
            out.append((z, z, e))
    return out


def _nosed(blank: Blank, high: Dict[int, float], nose: float) -> Dict[int, float]:
    """The lowest surface a round nose can leave over a contour: the contour with its hollow corners filled."""
    dz = blank.dz
    w = int(nose / dz)
    ball = [(k, math.sqrt(max(0.0, nose * nose - (k * dz) ** 2))) for k in range(-w, w + 1)]
    lo, hi = min(high), max(high)
    centre = {c: max(high[c + k] + b for k, b in ball if c + k in high) for c in range(lo - w, hi + w + 1)}
    return {c: min(centre[c + k] - b for k, b in ball) for c in range(lo, hi + 1) if c in high}


def compare(blank: Blank, part: Part, done: Tuple[float, float], check: Check, nose: float,
            left_out: Sequence[Tuple[bool, float, float]] = ()) -> None:
    """Hold the turned stock against the part: material missing anywhere, and left where the program should have
    finished it: outside down to z ``done[0]``, in the bore down to ``done[1]``. ``left_out`` are places the plan
    says it does not cut: (internal, front, back)."""
    dz = blank.dz
    for inside, contour in ((False, part.outer), (True, part.bore), (True, part.back_bore)):
        if contour is None:
            continue
        if contour is part.back_bore:
            contour = turning.from_other_end(contour, part.length)
        pts = [contour.start]
        for p, e in contour.pairs():
            pts += turning.along(p, e, dz) if e.centre else [(e.z, e.u)]
        if inside:
            pts = [(z, -u) for z, u in pts]
        surface = blank.hole if inside else blank.out
        low, high = _spread(blank, pts, False), _spread(blank, pts, True)
        w = int(math.ceil((nose + 0.1) / dz))
        reached = _nosed(blank, high, nose)
        missing, left = [], []
        for c in sorted(low):
            z = blank.at(c)
            if not -part.length + dz < z < -dz:
                continue
            under = min(low.get(c + k, math.inf) for k in (-1, 0, 1)) - surface[c]
            if under > 0.015:
                missing.append((z, under))
            over = surface[c] - max(reached.get(c + k, -math.inf) for k in (-1, 0, 1))
            if over > 0.05 and z > done[1 if inside else 0] + w * dz and not any(
                    i == inside and b - w * dz <= z <= f + w * dz for i, f, b in left_out):
                left.append((z, over))
        name = "the bore" if inside else "the outside"
        for a, b, e in _ranges(missing, 3 * dz):
            _say(check.gouges, "the program cuts up to %s mm too deep into %s between Z%s and Z%s"
                 % (_num(e, 2), name, _num(b, 1), _num(a, 1)))
        for a, b, e in _ranges(left, 3 * dz):
            if b - a > 2 * dz:
                _say(check.left, "the program leaves up to %s mm on the radius of %s between Z%s and Z%s"
                     % (_num(e, 2), name, _num(b, 1), _num(a, 1)))


def _thread_span(part: Part, t: turning.Thread) -> Tuple[bool, float, float]:
    """Where a thread may cut below the surface: its cylinder and the chamfers at its ends."""
    front, back = t.front, t.back
    c = part.bore if t.internal else part.outer
    for p, e in c.pairs() if c is not None else ():
        if abs(e.z - front) < TOL and 0.01 < p[0] - front < 3 * t.pitch:
            front = p[0]
        if abs(p[0] - t.back) < TOL and 0.01 < t.back - e.z < 3 * t.pitch:
            back = e.z
    return t.internal, front, back


def verify(setups: Sequence[Setup], programs: Sequence[List[Move]], part: Part, stock_radius: float, stock_bore: float,
           back_allowance: float, left_out: Sequence[Tuple[bool, float, float]] = ()) -> Check:
    """Turn the stock with the programs of all setups and compare the result with the part."""
    check = Check()
    widest = max([0.0] + [o.tool.width for s in setups for o in s.operations])
    extra = max(setups[0].face, back_allowance, widest) + 6.0
    blank = Blank(part.length, extra)
    bar = setups[0].parted
    blank.fill(setups[0].face, blank.lo if bar else -part.length - back_allowance, stock_radius, stock_bore)
    nose = max([0.2] + [o.tool.nose for s in setups for o in s.operations if o.label.startswith("Finish")
                        or o.tool.width])
    for i, (s, moves) in enumerate(zip(setups, programs)):
        here = part if not i else turning.turned_round(part)
        if i:
            blank = blank.turned_round()
        spans = [_thread_span(here, t) for t in here.threads]
        cut(blank, moves, {o.tool.number: o.tool for o in s.operations}, spans, check)
        out = [(k, -part.length - b, -part.length - f) for k, f, b in left_out] if i else list(left_out)
        whole = len(setups) > 1 and i == len(setups) - 1
        done = (-part.length, -part.length) if whole else (s.covers, s.bore_covers)
        compare(blank, here, done, check, nose, out)
        if s.parted:
            z = blank.cell(-part.length - max(o.tool.width for o in s.operations) / 2)
            check.parted = _empty(blank, z)
            if not check.parted:
                check.left.append("the part is not parted off all the way through")
    return check


# ----------------------------------------------------------------------
# a picture
# ----------------------------------------------------------------------

COLOURS = ("#2171b5", "#238b45", "#cb181d", "#6a51a3", "#b35900", "#117a8b", "#7a5c00", "#ad1f7a")


def svg(moves: Sequence[Move], tools: Dict[int, Tool], part: Part, setup: Setup, stock_radius: float,
        stock_bore: float = 0.0, title: str = "") -> str:
    """The part's section with the toolpaths over it: cuts in a colour per tool, rapids dashed."""
    from .preview import RAPID, WIDTH, _esc

    def line(c: Contour, sign: float) -> List[Tuple[float, float]]:
        pts = [c.start]
        for p, e in c.pairs():
            pts += turning.along(p, e, 0.2) if e.centre else [(e.z, e.u)]
        return [(z, sign * r) for z, r in pts]

    lo_z = min([setup.reach, -part.length]) - 8.0
    hi_z, top = max(setup.face, 5.0) + 8.0, stock_radius + CLEAR + 3.0
    w, h = hi_z - lo_z, 2 * top
    legend = 5.0 * (len(tools) + (2 if title else 1)) * max(w / 160.0, 0.5)
    text = 3.6 * max(w / 160.0, 0.5)
    stroke = max(w, h) / 700.0
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="%s %s %s %s">' % (
        WIDTH, int(WIDTH * (h + legend) / w), _num(lo_z, 2), _num(-top, 2), _num(w, 2), _num(h + legend, 2))]
    if title:
        out.append("<title>%s</title>" % _esc(title))
    out.append('<rect x="%s" y="%s" width="%s" height="%s" fill="#ffffff"/>' % (
        _num(lo_z, 2), _num(-top, 2), _num(w, 2), _num(h + legend, 2)))
    end = lo_z if setup.parted else -part.length - (setup.face if setup.name == "front" and setup.covers > -part.length else 0.0)
    for s in (1, -1):
        y = -stock_radius if s > 0 else stock_bore
        out.append('<rect x="%s" y="%s" width="%s" height="%s" fill="#f7f4ec" stroke="#8c6d31" stroke-width="%s"/>' % (
            _num(end, 2), _num(y, 2), _num(setup.face - end, 2), _num(stock_radius - stock_bore, 2), _num(stroke, 3)))
        ring = line(part.outer, 1)
        if part.bore is not None and part.through:
            ring += line(part.bore, 1)[::-1]
        else:
            if part.back_bore is not None:
                ring += line(turning.from_other_end(part.back_bore, part.length), 1)[::-1]
            ring.append((ring[-1][0], 0.0))
            inner = line(part.bore, 1) if part.bore is not None else [(0.0, 0.0)]
            ring += [(inner[-1][0], 0.0)] + inner[::-1]
        out.append('<polygon points="%s" fill="#d9dee3" stroke="#4a5560" stroke-width="%s"/>' % (
            " ".join("%s,%s" % (_num(z, 3), _num(-s * r, 3)) for z, r in ring), _num(stroke, 3)))
    numbers = sorted(tools)
    for m in moves:
        if m.kind == "dwell" or m.length < 1e-6:
            continue
        pts = " ".join("%s,%s" % (_num(z, 3), _num(-r, 3)) for z, r in (m.points(0.2) if m.centre
                                                                       else [(m.z0, m.r0), (m.z1, m.r1)]))
        if m.kind == "rapid":
            out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="%s" stroke-dasharray="%s" opacity="0.5"/>'
                       % (pts, RAPID, _num(stroke * 0.6, 3), _num(stroke * 3, 3)))
        else:
            out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="%s"/>' % (
                pts, COLOURS[numbers.index(m.tool) % len(COLOURS)], _num(stroke, 3)))
    out.append('<line x1="%s" y1="0" x2="%s" y2="0" stroke="#000000" stroke-width="%s" stroke-dasharray="%s %s %s %s"/>' % (
        _num(lo_z, 2), _num(hi_z, 2), _num(stroke * 0.7, 3), _num(stroke * 12, 2), _num(stroke * 3, 2), _num(stroke * 3, 2),
        _num(stroke * 3, 2)))
    y = top + text
    if title:
        out.append('<text x="%s" y="%s" font-family="sans-serif" font-size="%s">%s</text>' % (
            _num(lo_z + 2, 2), _num(y, 2), _num(text, 2), _esc(title)))
        y += text * 1.3
    for k, n in enumerate(numbers):
        out.append('<text x="%s" y="%s" font-family="sans-serif" font-size="%s" fill="%s">T%d %s</text>' % (
            _num(lo_z + 2, 2), _num(y, 2), _num(text, 2), COLOURS[k % len(COLOURS)], n, _esc(tools[n].describe())))
        y += text * 1.3
    out.append("</svg>")
    return "\n".join(out) + "\n"


def offsets_note(tools: Sequence[Tool]) -> str:
    """What to enter at the control before a program with compensation runs."""
    need = ["T%d R%s, tip direction %d" % (t.number, _num(t.nose, 3), TIP[t.kind]) for t in tools
            if t.kind in ("rough turning", "finish turning", "boring")]
    return "; ".join(need)
