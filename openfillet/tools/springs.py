"""Extension and torsion springs: ``extension_spring`` and ``torsion_spring``.

The counterparts of ``spring`` (compression, in modeling_extra, whose wire data they share): the rate,
the stresses in the coils and in the hooks or legs, and the solid. Formulas and allowable stresses are those
of Shigley's Mechanical Engineering Design, chapter 10. The calculation and the centre line are plain
Python, tested without FreeCAD.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from .fc import FreeCADContext, r
from .modeling_extra import SPRING_MATERIALS
from .registry import ToolError, ToolRegistry, boolean, enum, num, string, vec3

# Young's modulus E (GPa, table 10-5); the allowable stress as a fraction of the tensile strength: torsion and
# bending in an extension spring's hook (table 10-7), bending in a torsion spring (its yield strength, 10-60)
BENDING = {
    "music_wire": (196.5, 0.40, 0.75, 0.78),
    "hard_drawn": (197.9, 0.40, 0.75, 0.78),
    "oil_tempered": (196.5, 0.40, 0.75, 0.87),
    "chrome_silicon": (203.4, 0.40, 0.75, 0.87),
    "stainless_302": (193.0, 0.30, 0.55, 0.61),
}
HOOK_SWEEP = math.radians(190)  # of the hook's loop: far enough round to hold, clear of the last coil
Point = Tuple[float, float, float]


class Wire(NamedTuple):
    d: float
    D: float
    E: float  # MPa
    G: float  # MPa
    sut: float  # MPa
    density: float  # kg/m^3
    material: str
    warnings: List[str]

    @property
    def index(self) -> float:
        return self.D / self.d


def _wire(wire_diameter: float, mean_diameter: float, material: str) -> Wire:
    d, D = float(wire_diameter), float(mean_diameter)
    if material not in SPRING_MATERIALS:
        raise ToolError("material is one of %s" % ", ".join(SPRING_MATERIALS))
    if d <= 0 or D <= 0:
        raise ToolError("wire_diameter and the coil diameter must be positive")
    if D <= 2 * d:
        raise ToolError("the mean diameter must be more than twice the wire diameter to leave room inside the coils")
    desc, G, A, m, _frac, rho, (low, high) = SPRING_MATERIALS[material]
    warnings = []
    C = D / d
    if not 4 <= C <= 12:
        warnings.append("spring index %s is outside 4 to 12: %s" % (
            r(C, 2), "hard to coil" if C < 4 else "springs tangle easily"))
    if not low <= d <= high:
        warnings.append("the tensile strength formula for %s holds for %s to %s mm wire" % (desc, low, high))
    return Wire(d, D, BENDING[material][0] * 1000.0, G * 1000.0, A / d ** m, rho, desc, warnings)


def _common(w: Wire, body_turns: float, length: float) -> Dict[str, Any]:
    return {
        "material": w.material, "wire_diameter": r(w.d, 4), "mean_diameter": r(w.D, 4),
        "outer_diameter": r(w.D + w.d, 4), "inner_diameter": r(w.D - w.d, 4), "spring_index": r(w.index, 3),
        "body_turns": r(body_turns, 4), "body_length": r((body_turns + 1) * w.d, 4),
        "tensile_strength_mpa": r(w.sut, 0), "wire_length": r(length, 1),
        "mass_g": r(w.density * math.pi * w.d ** 2 / 4.0 * length * 1e-6, 2),
    }


# --------------------------------------------------------------------------------------------
# extension springs
# --------------------------------------------------------------------------------------------
def initial_stress_range(index: float) -> Tuple[float, float]:
    """The initial torsional stress (MPa) coilers can wind in reliably (Shigley eq. 10-41)."""
    middle = 231.0 / math.exp(0.105 * index)
    half = 6.9 * (4.0 - (index - 3.0) / 6.5)
    return middle - half, middle + half


def hook_shape(w: Wire) -> Tuple[float, float, float]:
    """(bend radius from the coil into the hook, radius of the hook's loop, straight part between them),
    for a hook whose inside ends D - d beyond the body, as a loop bent up from the last coil does."""
    bend = min(2.0 * w.d, 0.35 * w.D)
    loop = math.hypot(w.D / 2.0, bend)
    return bend, loop, w.D - loop - bend


def extension_design(wire_diameter: float, mean_diameter: float, body_turns: float, material: str = "music_wire",
                     initial_tension: Optional[float] = None, load: Optional[float] = None,
                     deflection: Optional[float] = None) -> Dict[str, Any]:
    """Helical extension spring, close wound, with a hook at each end (Shigley 10-11)."""
    w = _wire(wire_diameter, mean_diameter, material)
    n = float(body_turns)
    if n < 1:
        raise ToolError("body_turns must be at least 1")
    if load is not None and deflection is not None:
        raise ToolError("give load or deflection, not both")
    warnings = list(w.warnings)
    d, D, C = w.d, w.D, w.index
    active = n + w.G / w.E  # the two hooks give like G/E more turns
    rate = d ** 4 * w.G / (8 * D ** 3 * active)
    kb = (4 * C + 2) / (4 * C - 3)

    def torsion(force: float) -> float:
        return 8 * force * D / (math.pi * d ** 3)

    low, high = initial_stress_range(C)
    low = max(low, 0.0)
    if initial_tension is None:
        fi = 0.5 * (low + high) * math.pi * d ** 3 / (8 * D)
    else:
        fi = float(initial_tension)
        if fi < 0:
            raise ToolError("initial_tension can't be negative")
        if not low <= torsion(fi) <= high:
            warnings.append("an initial tension of %s N is outside what is wound in reliably at this index, %s to %s N"
                            % (r(fi, 2), r(low / torsion(1.0), 2), r(high / torsion(1.0), 2)))
    bend, loop, straight = hook_shape(w)
    c1, c2 = 2 * loop / d, 2 * bend / d
    ka = (4 * c1 * c1 - c1 - 1) / (4 * c1 * (c1 - 1))
    khb = (4 * c2 - 1) / (4 * c2 - 4)
    arm = 2 * loop  # the force acts on the hook's centre line, at the loop's radius: M = F * loop
    _E, f_torsion, f_bending, _y = BENDING[material]
    body_ok, hook_t_ok, hook_b_ok = SPRING_MATERIALS[material][4] * w.sut, f_torsion * w.sut, f_bending * w.sut

    def stresses(force: float) -> Dict[str, float]:
        return {"coils": kb * torsion(force), "hook_bending": force * (ka * 16 * arm / (math.pi * d ** 3)
                                                                       + 4 / (math.pi * d * d)),
                "hook_torsion": khb * torsion(force)}

    allowed = {"coils": body_ok, "hook_bending": hook_b_ok, "hook_torsion": hook_t_ok}
    largest = min(allowed[k] / s for k, s in stresses(1.0).items())
    free = (2 * C - 1 + n) * d  # inside the hooks (10-39)
    hook = bend * math.pi / 2 + straight + loop * HOOK_SWEEP
    out = _common(w, n, math.pi * D * n + 2 * hook)
    out.update({
        "free_length": r(free, 4), "overall_length": r(free + 2 * d, 4), "active_coils": r(active, 4),
        "rate_n_per_mm": r(rate, 4), "initial_tension_n": r(fi, 3),
        "initial_tension_range_n": [r(low / torsion(1.0), 3), r(high / torsion(1.0), 3)],
        "allowable_stress_mpa": {k: r(v, 0) for k, v in allowed.items()},
        "max_load_n": r(largest, 2), "max_deflection": r(max(0.0, (largest - fi) / rate), 3),
        "hook": {"loop_radius": r(loop, 3), "bend_radius": r(bend, 3)},
        "standard": "Shigley's Mechanical Engineering Design, section 10-11",
    })
    if load is not None or deflection is not None:
        if (load if load is not None else deflection) <= 0:
            raise ToolError("load and deflection must be positive")
        force = float(load) if load is not None else fi + rate * float(deflection)
        stretch = max(0.0, (force - fi) / rate)
        found = stresses(force)
        factors = {k: allowed[k] / s for k, s in found.items()}
        weakest = min(factors, key=lambda k: factors[k])
        out["working"] = {"force_n": r(force, 3), "deflection": r(stretch, 4), "length": r(free + stretch, 4),
                          "stress_mpa": {k: r(v, 1) for k, v in found.items()},
                          "safety_factor": r(factors[weakest], 3), "weakest": weakest}
        if force <= fi:
            warnings.append("the load is not above the initial tension of %s N: the coils stay closed" % r(fi, 2))
        if factors[weakest] < 1:
            warnings.append("the stress at the working load is above the allowable one (%s): it takes at most %s N"
                            % (weakest.replace("_", " "), r(largest, 1)))
    if warnings:
        out["warnings"] = warnings
    return out


# --------------------------------------------------------------------------------------------
# torsion springs
# --------------------------------------------------------------------------------------------
def torsion_design(wire_diameter: float, mean_diameter: float, body_turns: float, leg1: float, leg2: float,
                   material: str = "music_wire", moment: Optional[float] = None, angle: Optional[float] = None,
                   pin_diameter: Optional[float] = None) -> Dict[str, Any]:
    """Helical torsion spring with straight tangential legs (Shigley 10-12). Moments in N mm, angles in degrees."""
    w = _wire(wire_diameter, mean_diameter, material)
    n, l1, l2 = float(body_turns), float(leg1), float(leg2)
    if n < 1:
        raise ToolError("body_turns must be at least 1")
    if min(l1, l2) < 0 or max(l1, l2) <= 0:
        raise ToolError("leg lengths must be positive")
    if moment is not None and angle is not None:
        raise ToolError("give moment or angle, not both")
    warnings = list(w.warnings)
    d, D, C = w.d, w.D, w.index
    active = n + (l1 + l2) / (3 * math.pi * D)
    per_turn = d ** 4 * w.E / (10.8 * D * active)  # 10.8 instead of 10.2: friction between the coils
    ki = (4 * C * C - C - 1) / (4 * C * (C - 1))
    allowed = BENDING[material][3] * w.sut

    def stress(m: float) -> float:
        return ki * 32 * m / (math.pi * d ** 3)

    def wound(m: float) -> Tuple[float, float]:
        """(inner diameter, body length) when wound up by the moment ``m``."""
        turns = 10.8 * m * D * n / (d ** 4 * w.E)  # of the body alone
        return n * D / (n + turns) - d, (n + 1 + turns) * d

    largest = allowed / stress(1.0)
    out = _common(w, n, math.pi * D * n + l1 + l2)
    out.update({
        "legs": [r(l1, 3), r(l2, 3)], "active_turns": r(active, 4),
        "rate_nmm_per_deg": r(per_turn / 360.0, 4), "rate_nmm_per_turn": r(per_turn, 2),
        "allowable_bending_stress_mpa": r(allowed, 0), "max_moment_nmm": r(largest, 1),
        "max_angle_deg": r(360 * largest / per_turn, 1),
        "load_direction": "winding the coils tighter",
        "standard": "Shigley's Mechanical Engineering Design, section 10-12",
    })
    at = largest
    if moment is not None or angle is not None:
        if (moment if moment is not None else angle) <= 0:
            raise ToolError("moment and angle must be positive; load a torsion spring so that its coils wind tighter")
        at = float(moment) if moment is not None else per_turn * float(angle) / 360.0
        inner, length = wound(at)
        out["working"] = {"moment_nmm": r(at, 2), "angle_deg": r(360 * at / per_turn, 3),
                          "stress_mpa": r(stress(at), 1), "safety_factor": r(allowed / stress(at), 3),
                          "inner_diameter": r(inner, 3), "body_length": r(length, 3)}
        if at > largest:
            warnings.append("the bending stress at the working moment (%s MPa) is above the allowable %s MPa: the "
                            "spring takes a set" % (r(stress(at), 0), r(allowed, 0)))
    if pin_diameter is not None:
        pin = float(pin_diameter)
        clearance = wound(at)[0] - pin
        out["pin"] = {"diameter": r(pin, 3), "diametral_clearance": r(clearance, 3),
                      "at": "the working moment" if "working" in out else "the largest moment"}
        if clearance <= 0:
            warnings.append("wound up at %s the coils grip the %s mm pin; use one of at most %s mm"
                            % (out["pin"]["at"], r(pin, 3), r(0.9 * wound(at)[0], 2)))
        elif clearance < 0.1 * pin:
            warnings.append("the clearance to the pin is less than 10 % of its diameter")
    if warnings:
        out["warnings"] = warnings
    return out


# --------------------------------------------------------------------------------------------
# geometry
# --------------------------------------------------------------------------------------------
def helix_points(d: float, D: float, turns: float, per_turn: int = 24) -> List[Point]:
    """Centre line of a close-wound right-hand body around +Z, its middle on the +X axis at z = 0: turned half
    way round X it is the same body, so one end can be made from the other."""
    steps = max(int(math.ceil(turns * per_turn)), 4)
    out = []
    for i in range(steps + 1):
        t = turns * (i / float(steps) - 0.5)
        a = 2 * math.pi * t
        out.append((D / 2 * math.cos(a), D / 2 * math.sin(a), d * t))
    return out


def _body_curve(App, d: float, D: float, turns: float):
    import Part  # type: ignore

    ends = []
    for s in (-0.5, 0.5):
        a = 2 * math.pi * turns * s
        t = App.Vector(-math.pi * D * math.sin(a), math.pi * D * math.cos(a), d)
        ends.append(t.normalize())
    curve = Part.BSplineCurve()
    pts = [App.Vector(*p) for p in helix_points(d, D, turns)]
    step = turns * math.hypot(math.pi * D, d) / (len(pts) - 1)
    curve.interpolate(Points=pts, Parameters=[i * step for i in range(len(pts))],
                      InitialTangent=ends[0], FinalTangent=ends[1], Scale=False)  # by length, so they are unit
    return curve.toShape(), pts[-1], ends[1]


def _solid(App, edges, d: float, start, direction, left_hand: bool):
    import Part  # type: ignore

    path = Part.Wire(edges)
    circle = Part.Wire(Part.makeCircle(d / 2.0, start, direction))
    shape = path.makePipeShell([circle], True, True)
    if left_hand:
        shape = shape.mirror(App.Vector(0, 0, 0), App.Vector(0, 1, 0))
    if not shape.isValid():
        shape.fix(1e-7, 1e-7, 1e-7)
    if not shape.isValid() or len(shape.Solids) != 1:
        raise ToolError("FreeCAD could not model this spring; use model=false for the numbers alone")
    return shape.Solids[0]


def _turned(App, edge):
    out = edge.copy()
    out.rotate(App.Vector(0, 0, 0), App.Vector(1, 0, 0), 180)
    return out


def extension_shape(App, design: Dict[str, Any], left_hand: bool = False):
    """The spring around Z, its middle at the origin, its hooks in planes through the axis."""
    import Part  # type: ignore

    d, D, n = design["wire_diameter"], design["mean_diameter"], design["body_turns"]
    w = Wire(d, D, 0, 0, 0, 0, "", [])
    bend = hook_shape(w)[0]
    body, p, t = _body_curve(App, d, D, n)
    up = App.Vector(0, 0, 1)
    # from the coil up: an arc from the coil's direction to +Z
    out = App.Vector(t.x, t.y, 0).normalize()
    a = math.asin(t.z)
    centre = p + (up * math.cos(a) - out * math.sin(a)) * bend
    mid = 0.5 * (math.pi / 2 + a)
    q = centre + out * bend
    first = Part.Arc(p, centre + (out * math.sin(mid) - up * math.cos(mid)) * bend, q).toShape()
    # the loop about the axis, its inside D - d beyond the end of the body
    side = App.Vector(q.x, q.y, 0)
    radius = side.Length  # a little less than hook_shape's: the coil already rises where the bend starts
    top = design["free_length"] / 2.0 + d / 2.0 - radius
    side.normalize()
    s = App.Vector(q.x, q.y, top)
    edges = [first]
    if (s - q).Length > 1e-6:
        edges.append(Part.makeLine(q, s))
    c = App.Vector(0, 0, top)

    def on_loop(angle: float):
        return c + side * (radius * math.cos(angle)) + up * (radius * math.sin(angle))

    edges.append(Part.Arc(s, on_loop(HOOK_SWEEP / 2), on_loop(HOOK_SWEEP)).toShape())
    others = [_turned(App, e) for e in reversed(edges)]
    end = on_loop(HOOK_SWEEP)
    along = side * math.sin(HOOK_SWEEP) - up * math.cos(HOOK_SWEEP)  # back along the wire from its end
    start = App.Vector(end.x, -end.y, -end.z)
    return _solid(App, others + [body] + edges, d, start, App.Vector(along.x, -along.y, -along.z), left_hand)


def torsion_shape(App, design: Dict[str, Any], left_hand: bool = False):
    """The spring around Z, its middle at the origin, its legs straight on from the coils."""
    import Part  # type: ignore

    d, D, n = design["wire_diameter"], design["mean_diameter"], design["body_turns"]
    body, p, t = _body_curve(App, d, D, n)
    l1, l2 = design["legs"]
    edges = [body]
    p0, t0 = App.Vector(p.x, -p.y, -p.z), App.Vector(-t.x, t.y, t.z)  # the other end, by symmetry
    start = p0
    if l1 > 0:
        start = p0 - t0 * l1
        edges.insert(0, Part.makeLine(start, p0))
    if l2 > 0:
        edges.append(Part.makeLine(p, p + t * l2))
    return _solid(App, edges, d, start, t0, left_hand)


# --------------------------------------------------------------------------------------------
# tools
# --------------------------------------------------------------------------------------------
def _mean_diameter(a: Dict[str, Any]) -> float:
    d = float(a["wire_diameter"])
    given = [k for k in ("outer_diameter", "mean_diameter", "inner_diameter") if a.get(k) is not None]
    if len(given) != 1:
        raise ToolError("give one of outer_diameter, mean_diameter or inner_diameter")
    return float(a[given[0]]) + {"outer_diameter": -d, "mean_diameter": 0.0, "inner_diameter": d}[given[0]]


def _make(ctx: FreeCADContext, a: Dict[str, Any], out: Dict[str, Any], shape, label: str) -> Dict[str, Any]:
    feat = ctx.active_doc(create=True).addObject("Part::Feature", "Spring")
    feat.Shape = shape
    feat.Placement = ctx.placement(a.get("position"), a.get("rotation_axis"), a.get("rotation_angle"))
    feat.addProperty("App::PropertyString", "CopilotSpring", "Copilot", "Spring design (JSON)")
    feat.CopilotSpring = json.dumps({k: v for k, v in out.items() if k != "warnings"}, sort_keys=True)
    feat.Label = a.get("label") or label
    out["created"] = ctx.later(feat)
    out["model_volume"] = r(shape.Volume, 2)
    return out


def _schema(extra: Dict[str, Any]) -> Dict[str, Any]:
    out = {
        "wire_diameter": num("Wire diameter (mm)."),
        "outer_diameter": num("Outer coil diameter (mm)."),
        "mean_diameter": num("Or: mean diameter."),
        "inner_diameter": num("Or: inner diameter."),
        "body_turns": num("Turns of the close-wound body."),
        "material": enum("Spring wire.", list(SPRING_MATERIALS), default="music_wire"),
    }
    out.update(extra)
    out.update({
        "left_hand": boolean("Coil left-handed.", default=False),
        "model": boolean("false: only calculate.", default=True),
        "position": vec3("Centre of the spring"),
        "rotation_axis": vec3("Rotation axis"),
        "rotation_angle": num("Rotation angle (deg)."),
        "label": string("Label."),
    })
    return out


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "extension_spring",
        """
        Design and model an extension (tension) spring, close wound with a hook at each end: free length inside
        the hooks, rate, initial tension, the stresses in coils and hooks (the hooks usually fail first) and the
        largest load (Shigley). Add load or deflection to check a working point. Modelled along Z.
        """,
        _schema({
            "initial_tension": num("Initial tension wound in (N; default the middle of the usual range).", minimum=0),
            "load": num("Check a working load (N)."),
            "deflection": num("Or: a working extension (mm)."),
        }),
        required=["wire_diameter", "body_turns"],
        mutates=True,
        category="create",
    )
    def extension_spring(ctx: FreeCADContext, a: Dict[str, Any]):
        out = extension_design(a["wire_diameter"], _mean_diameter(a), a["body_turns"], a["material"],
                               a.get("initial_tension"), a.get("load"), a.get("deflection"))
        if not a["model"]:
            return out
        return _make(ctx, a, out, extension_shape(ctx.App, out, bool(a["left_hand"])),
                     "Extension spring d%s x %s" % (r(out["wire_diameter"], 3), r(out["free_length"], 2)))

    @reg.tool(
        "torsion_spring",
        """
        Design and model a helical torsion spring with straight tangential legs: rate, bending stress, the
        largest moment and angle, and how far the coils tighten on a pin (Shigley). Add moment or angle to check
        a working point. Coil axis along Z.
        """,
        _schema({
            "leg1": num("Length of the first leg (mm).", minimum=0),
            "leg2": num("Length of the second leg (mm; default leg1).", minimum=0),
            "moment": num("Check a working moment (N mm)."),
            "angle": num("Or: a working angle (deg)."),
            "pin_diameter": num("Pin inside the coils (mm).", exclusiveMinimum=0),
        }),
        required=["wire_diameter", "body_turns", "leg1"],
        mutates=True,
        category="create",
    )
    def torsion_spring(ctx: FreeCADContext, a: Dict[str, Any]):
        leg2 = a["leg1"] if a.get("leg2") is None else a["leg2"]
        out = torsion_design(a["wire_diameter"], _mean_diameter(a), a["body_turns"], a["leg1"], leg2, a["material"],
                             a.get("moment"), a.get("angle"), a.get("pin_diameter"))
        if not a["model"]:
            return out
        return _make(ctx, a, out, torsion_shape(ctx.App, out, bool(a["left_hand"])),
                     "Torsion spring d%s, %s turns" % (r(out["wire_diameter"], 3), r(out["body_turns"], 2)))
