"""Power transmission parts for ``add_standard_part``: helical and internal gears, timing belt pulleys, roller
chain sprockets, shaft collars, retaining rings and spline shafts, plus the set screw hole in a hub.

Specs are plain functions (no FreeCAD); shapes take ``App`` and ``Part`` like the builders in
:mod:`standard_parts`. Every part is built in a local frame whose +Z is its axis, starting at z = 0.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional, Tuple

from . import part_tables as pt
from . import standards

_fmt = pt._fmt

DRIVE_TYPES = pt.DRIVE_TYPES
HUB_TYPES = ("spur_gear", "helical_gear", "timing_pulley", "sprocket")


# --------------------------------------------------------------------------------------------
# hubs, bores and set screws
# --------------------------------------------------------------------------------------------

def hub_and_bore(out: Dict[str, Any], bore: Any, hub_diameter: Any, hub_length: Any, rim: float,
                 set_screw: Any = None) -> None:
    """Validate and record a bore (smaller than ``rim``), a hub and a radial set screw hole through it."""
    if bore is not None and float(bore) > 0:
        if float(bore) >= rim:
            raise ValueError("bore %s mm leaves no rim (at most %s mm here)" % (_fmt(float(bore)), _fmt(rim)))
        out["bore"] = float(bore)
    if hub_diameter is not None or hub_length is not None:
        if hub_diameter is None or hub_length is None:
            raise ValueError("a hub needs hub_diameter and hub_length")
        hd, hl = float(hub_diameter), float(hub_length)
        if hd <= out.get("bore", 0) or hl <= 0:
            raise ValueError("hub_diameter must exceed the bore and hub_length must be positive")
        out["hub_diameter"], out["hub_length"] = hd, hl
    if set_screw:
        add_set_screw(out, set_screw, out.get("hub_diameter"), out.get("hub_length"))


def add_set_screw(out: Dict[str, Any], size: Any, diameter: Optional[float], length: Optional[float]) -> None:
    if not diameter or not length:
        raise ValueError("a set screw goes through a hub: give hub_diameter and hub_length")
    text = str(size).strip()
    if not text.upper().startswith("M"):
        text = "M" + text
    try:
        drill = standards.tap_drill(text)
    except (KeyError, ValueError):
        drill = None
    if not drill:
        raise ValueError("unknown set screw size %r; use a metric size such as 'M4'" % size)
    if drill >= 0.8 * length:
        raise ValueError("an %s set screw does not fit a %s mm long hub" % (text, _fmt(length)))
    wall = (diameter - out.get("bore", 0.0)) / 2.0
    if wall < 0.75 * float(text[1:].split("x")[0]):
        raise ValueError("the hub wall (%s mm) is too thin for an %s set screw" % (_fmt(wall), text))
    out["set_screw"] = text
    out["set_screw_drill"] = drill


def finish_hub(App, Part, solid, spec: Dict[str, Any], top: float):
    """Add the hub above ``top``, cut the bore and the set screw hole (tap drill, along +X)."""
    V = App.Vector
    if spec.get("hub_diameter"):
        hub = Part.makeCylinder(spec["hub_diameter"] / 2.0, spec["hub_length"] + 1e-3, V(0, 0, top - 1e-3),
                                V(0, 0, 1))
        solid = solid.fuse(hub).removeSplitter()
    total = top + spec.get("hub_length", 0.0)
    if spec.get("bore"):
        solid = solid.cut(Part.makeCylinder(spec["bore"] / 2.0, total + 2, V(0, 0, -1), V(0, 0, 1)))
    if spec.get("set_screw"):
        z = top + spec["hub_length"] / 2.0
        solid = solid.cut(Part.makeCylinder(spec["set_screw_drill"] / 2.0, spec["hub_diameter"], V(0, 0, z),
                                            V(1, 0, 0)))
    return solid


# --------------------------------------------------------------------------------------------
# gears
# --------------------------------------------------------------------------------------------

def gear_wire(App, Part, tooth_spec: Dict[str, Any]):
    """The closed outline of an involute gear (tooth 0 on +X) from a spec with module, teeth, pressure_angle,
    tip/root/base diameters and backlash (all transverse)."""
    tooth = pt.gear_tooth(tooth_spec)
    z = tooth_spec["teeth"]
    V = App.Vector
    rf, ra, psi = tooth["rf"], tooth["ra"], tooth["psi_base"]
    lower = tooth["flank"]

    def rot(p, ang):
        c, s = math.cos(ang), math.sin(ang)
        return V(p[0] * c - p[1] * s, p[0] * s + p[1] * c, 0)

    def spline(points):
        curve = Part.BSplineCurve()
        curve.interpolate(points)
        return curve.toShape()

    pitch = 2 * math.pi / z
    edges = []
    for k in range(z):
        a = k * pitch
        lo = [rot(p, a) for p in lower]
        up = [rot((p[0], -p[1]), a) for p in reversed(lower)]
        if tooth["radial"]:
            lo_root = rot((rf * math.cos(psi), -rf * math.sin(psi)), a)
            up_root = rot((rf * math.cos(psi), rf * math.sin(psi)), a)
            prev_up = rot((rf * math.cos(psi), rf * math.sin(psi)), a - pitch)
        else:
            lo_root, up_root = lo[0], up[-1]
            prev_up = rot((lower[0][0], -lower[0][1]), a - pitch)
        edges.append(Part.Arc(prev_up, rot((rf, 0.0), a - pitch / 2.0), lo_root).toShape())
        if tooth["radial"]:
            edges.append(Part.LineSegment(lo_root, lo[0]).toShape())
        edges.append(spline(lo))
        edges.append(Part.Arc(lo[-1], rot((ra, 0.0), a), up[0]).toShape())
        edges.append(spline(up))
        if tooth["radial"]:
            edges.append(Part.LineSegment(up[-1], up_root).toShape())
    return Part.Wire(edges)


def _pointed(tooth_spec: Dict[str, Any], radius: float) -> bool:
    m, z, alpha = tooth_spec["module"], tooth_spec["teeth"], math.radians(tooth_spec["pressure_angle"])
    r = m * z / 2.0
    rb = tooth_spec["base_diameter"] / 2.0
    half = math.pi / (2.0 * z) - tooth_spec.get("backlash", 0.0) / (4.0 * r)
    return half + pt.involute(alpha) - pt.involute(math.acos(min(1.0, rb / radius))) <= 0.01 / radius


def helical_gear_spec(module: Any, teeth: Any, helix_angle: Any, hand: Any = "right", pressure_angle: Any = 20.0,
                      face_width: Any = None, bore: Any = None, hub_diameter: Any = None, hub_length: Any = None,
                      backlash: Any = 0.0, set_screw: Any = None) -> Dict[str, Any]:
    """A helical gear given by its normal module and pressure angle (ISO 53 rack in the normal section)."""
    if module is None or teeth is None or helix_angle is None:
        raise ValueError("a helical gear needs module (normal), teeth and helix_angle")
    mn, z, beta = float(module), int(teeth), float(helix_angle)
    an = float(pressure_angle if pressure_angle is not None else 20.0)
    hand = (hand or "right").lower()
    if hand not in ("right", "left"):
        raise ValueError("hand is right or left")
    if not 0 < beta <= 45:
        raise ValueError("helix_angle must be over 0 and at most 45 degrees (spur gears: use spur_gear)")
    if mn <= 0 or z < 6:
        raise ValueError("module must be positive and teeth at least 6")
    if not 10 <= an <= 30:
        raise ValueError("pressure_angle (normal) must be between 10 and 30 degrees (20 is standard)")
    cb = math.cos(math.radians(beta))
    mt = mn / cb
    at = math.degrees(math.atan(math.tan(math.radians(an)) / cb))
    d = mt * z
    bl = float(backlash or 0.0)
    if bl < 0 or bl > 0.5 * mn:
        raise ValueError("backlash must be between 0 and half the module (%s mm)" % _fmt(0.5 * mn))
    fw = float(face_width) if face_width is not None else 10.0 * mn
    if fw <= 0:
        raise ValueError("face_width must be positive")
    out: Dict[str, Any] = {
        "type": "helical_gear", "standard": "ISO 53 involute, helical", "module": mn, "normal_module": mn,
        "transverse_module": mt, "teeth": z, "pressure_angle": an, "transverse_pressure_angle": at,
        "helix_angle": beta, "hand": hand, "pitch_diameter": d, "tip_diameter": d + 2 * pt.ADDENDUM * mn,
        "root_diameter": d - 2 * pt.DEDENDUM * mn, "base_diameter": d * math.cos(math.radians(at)),
        "face_width": fw, "backlash": bl, "lead": math.pi * d / math.tan(math.radians(beta)),
        "twist_deg": math.degrees(2 * fw * math.tan(math.radians(beta)) / d),
        "designation": "Helical gear mn%s z%d %sdeg %s" % (_fmt(mn), z, _fmt(beta), "RH" if hand == "right" else "LH"),
        "description": "helical gear", "size": "mn%s z%d" % (_fmt(mn), z),
        "axial_force_ratio": math.tan(math.radians(beta)),
    }
    if _pointed(transverse(out), out["tip_diameter"] / 2.0):
        raise ValueError("the teeth come to a point below the tip circle; use more teeth")
    if not any(abs(mn - x) < 1e-9 for x in pt.MODULES):
        out["note"] = "module %s is not an ISO 54 preferred module" % _fmt(mn)
    z_min = 2 * cb / math.sin(math.radians(at)) ** 2
    if z < z_min:
        out["undercut_warning"] = ("%d teeth is below %d, where a generated helical gear is undercut; check the mesh "
                                   "with check_interference" % (z, math.ceil(z_min)))
    hub_and_bore(out, bore, hub_diameter, hub_length, out["root_diameter"] - 2 * mn, set_screw)
    return out


def transverse(spec: Dict[str, Any]) -> Dict[str, Any]:
    """The spec of the transverse section, which gear_tooth and the mesh functions take."""
    if spec["type"] != "helical_gear":
        return spec
    return dict(spec, module=spec["transverse_module"], pressure_angle=spec["transverse_pressure_angle"])


def internal_gear_spec(module: Any, teeth: Any, pressure_angle: Any = 20.0, face_width: Any = None,
                       outer_diameter: Any = None, backlash: Any = 0.0) -> Dict[str, Any]:
    """A ring gear with internal teeth. Its tips are trimmed to the base circle where the addendum would reach
    below it, so the whole flank is involute."""
    if module is None or teeth is None:
        raise ValueError("an internal gear needs module and teeth")
    m, z = float(module), int(teeth)
    alpha = float(pressure_angle if pressure_angle is not None else 20.0)
    if m <= 0 or z < 20:
        raise ValueError("module must be positive and an internal gear needs at least 20 teeth")
    if not 10 <= alpha <= 30:
        raise ValueError("pressure_angle must be between 10 and 30 degrees (20 is standard)")
    r = m * z / 2.0
    rb = r * math.cos(math.radians(alpha))
    ra = max(r - pt.ADDENDUM * m, rb * 1.0005)  # tips, inside
    rf = r + pt.DEDENDUM * m  # roots, outside
    bl = float(backlash or 0.0)
    if bl < 0 or bl > 0.5 * m:
        raise ValueError("backlash must be between 0 and half the module (%s mm)" % _fmt(0.5 * m))
    fw = float(face_width) if face_width is not None else 10.0 * m
    od = float(outer_diameter) if outer_diameter is not None else 2 * rf + 2 * max(2.5 * m, 3.0)
    if fw <= 0:
        raise ValueError("face_width must be positive")
    if od < 2 * rf + 2 * m:
        raise ValueError("outer_diameter must be at least %s mm (root diameter + 2 x module)" % _fmt(2 * rf + 2 * m))
    out = {"type": "internal_gear", "standard": "ISO 53 involute, internal", "module": m, "teeth": z,
           "pressure_angle": alpha, "pitch_diameter": 2 * r, "tip_diameter": 2 * ra, "root_diameter": 2 * rf,
           "base_diameter": 2 * rb, "outer_diameter": od, "face_width": fw, "backlash": bl,
           "designation": "Internal gear m%s z%d %sdeg" % (_fmt(m), z, _fmt(alpha)), "description": "internal gear",
           "size": "m%s z%d" % (_fmt(m), z)}
    if ra > r - pt.ADDENDUM * m + 1e-9:
        out["note"] = "tips trimmed to the base circle (%s mm instead of %s mm)" % (_fmt(2 * ra), _fmt(2 * r - 2 * m))
    if _pointed(internal_cutter(out), rf):
        raise ValueError("the tooth spaces come to a point; use more teeth or a smaller pressure angle")
    return out


def internal_cutter(spec: Dict[str, Any]) -> Dict[str, Any]:
    """An external gear the shape of the ring gear's tooth spaces (thicker by the backlash)."""
    return {"module": spec["module"], "teeth": spec["teeth"], "pressure_angle": spec["pressure_angle"],
            "tip_diameter": spec["root_diameter"], "root_diameter": spec["tip_diameter"],
            "base_diameter": spec["base_diameter"], "backlash": -spec["backlash"]}


def helical_shape(App, Part, spec: Dict[str, Any]):
    wire = gear_wire(App, Part, transverse(spec))
    fw = spec["face_width"]
    twist = spec["twist_deg"] * (1 if spec["hand"] == "right" else -1)
    n = max(3, int(math.ceil(abs(twist) / 4.0)) + 1)
    sections = []
    for i in range(n):
        w = wire.copy()
        w.rotate(App.Vector(), App.Vector(0, 0, 1), twist * i / (n - 1))
        w.translate(App.Vector(0, 0, fw * i / (n - 1)))
        sections.append(w)
    solid = Part.makeLoft(sections, True, False)
    return finish_hub(App, Part, solid, spec, fw)


def internal_shape(App, Part, spec: Dict[str, Any]):
    V = App.Vector
    fw = spec["face_width"]
    ring = Part.makeCylinder(spec["outer_diameter"] / 2.0, fw)
    cutter = Part.Face(gear_wire(App, Part, internal_cutter(spec))).extrude(V(0, 0, fw + 2))
    cutter.translate(V(0, 0, -1))
    return ring.cut(cutter)


def mesh_gears(spec1: Dict[str, Any], spec2: Dict[str, Any], direction_deg: float) -> Tuple[float, float]:
    """Centre distance and rotation (deg, in gear 1's frame) of gear 2 meshing with gear 1, for pairs with a
    helical or internal gear. ``direction_deg`` is the direction of gear 2's centre from gear 1's."""
    t1, t2 = spec1["type"], spec2["type"]
    if "helical_gear" in (t1, t2):
        if t1 != t2:
            raise ValueError("a helical gear meshes only with a helical gear (same module and helix angle)")
        if abs(spec1["helix_angle"] - spec2["helix_angle"]) > 1e-9 or spec1["hand"] == spec2["hand"]:
            raise ValueError("helical gears on parallel shafts need the same helix angle and opposite hands "
                             "(%s %s and %s %s)" % (_fmt(spec1["helix_angle"]), spec1["hand"],
                                                    _fmt(spec2["helix_angle"]), spec2["hand"]))
        if abs(spec1["module"] - spec2["module"]) > 1e-9 or abs(spec1["pressure_angle"] - spec2["pressure_angle"]) > 1e-9:
            raise ValueError("helical gears mesh only with the same normal module and pressure angle")
        return pt.mesh_placement(transverse(spec1), transverse(spec2), direction_deg)
    ring, pinion = (spec1, spec2) if t1 == "internal_gear" else (spec2, spec1)
    if ring["type"] != "internal_gear" or pinion["type"] != "spur_gear":
        raise ValueError("an internal gear meshes with a spur gear inside it")
    pt._check_pair(ring, pinion)
    z2, z1 = ring["teeth"], pinion["teeth"]
    if z2 - z1 < 10:
        raise ValueError("the internal gear needs at least 10 teeth more than the pinion (%d and %d), or the tips "
                         "interfere" % (z2, z1))
    a = ring["module"] * (z2 - z1) / 2.0
    p1, p2 = 2 * math.pi / z1, 2 * math.pi / z2
    phi = math.radians(direction_deg)
    if t1 == "internal_gear":  # a pinion placed inside an existing ring
        f2 = (phi / p2) % 1.0
        theta = phi - f2 * p1
    else:  # a ring placed around an existing pinion: the pitch point is opposite the ring's centre
        psi = phi + math.pi
        f1 = (psi / p1) % 1.0
        theta = psi - f1 * p2
    return a, math.degrees(theta) % 360.0


# --------------------------------------------------------------------------------------------
# timing belt pulleys
# --------------------------------------------------------------------------------------------

# profile: pitch, pitch line differential u, groove depth, groove shape (round: radius; trapezoid: top width,
# included angle), usual belt width, smallest pulley
PULLEYS: Dict[str, Dict[str, Any]] = {
    "GT2": {"pitch": 2.0, "u": 0.254, "depth": 0.75, "radius": 0.555, "belt": 6.0, "min_teeth": 12},
    "GT3": {"pitch": 3.0, "u": 0.381, "depth": 1.14, "radius": 0.85, "belt": 9.0, "min_teeth": 12},
    "HTD3M": {"pitch": 3.0, "u": 0.381, "depth": 1.17, "radius": 0.86, "belt": 9.0, "min_teeth": 10},
    "HTD5M": {"pitch": 5.0, "u": 0.5715, "depth": 2.06, "radius": 1.49, "belt": 15.0, "min_teeth": 14},
    "HTD8M": {"pitch": 8.0, "u": 0.686, "depth": 3.38, "radius": 2.59, "belt": 20.0, "min_teeth": 22},
    "MXL": {"pitch": 2.032, "u": 0.254, "depth": 0.51, "top": 1.14, "angle": 40.0, "belt": 6.35, "min_teeth": 10},
    "XL": {"pitch": 5.08, "u": 0.254, "depth": 1.27, "top": 2.57, "angle": 50.0, "belt": 9.53, "min_teeth": 10},
    "T5": {"pitch": 5.0, "u": 0.5, "depth": 1.2, "top": 2.65, "angle": 40.0, "belt": 10.0, "min_teeth": 10},
    "T10": {"pitch": 10.0, "u": 1.0, "depth": 2.5, "top": 5.3, "angle": 40.0, "belt": 16.0, "min_teeth": 12},
}
GROOVE_CLEARANCE = 0.1  # mm added to the groove's width so the belt seats


def pulley_spec(profile: Any, teeth: Any, face_width: Any = None, flanges: Any = True, bore: Any = None,
                hub_diameter: Any = None, hub_length: Any = None, set_screw: Any = None) -> Dict[str, Any]:
    key = str(profile or "").upper().replace(" ", "").replace("-", "")
    if key not in PULLEYS:
        raise ValueError("a timing pulley needs profile: one of %s" % ", ".join(PULLEYS))
    if teeth is None:
        raise ValueError("a timing pulley needs teeth")
    d, z = PULLEYS[key], int(teeth)
    if z < 8:
        raise ValueError("a timing pulley needs at least 8 teeth")
    pd = z * d["pitch"] / math.pi
    od = pd - 2 * d["u"]
    fw = float(face_width) if face_width is not None else d["belt"] + 1.0
    if fw <= 0:
        raise ValueError("face_width must be positive")
    out: Dict[str, Any] = {
        "type": "timing_pulley", "standard": "%s belt profile (approximate groove)" % key, "profile": key, "teeth": z,
        "pitch": d["pitch"], "pitch_diameter": pd, "outer_diameter": od, "root_diameter": od - 2 * d["depth"],
        "face_width": fw, "belt_width": d["belt"],
        "designation": "Timing pulley %s %dT" % (key, z), "description": "timing belt pulley",
        "size": "%s %dT" % (key, z),
    }
    if flanges:
        ft = max(1.0, round(0.5 * d["depth"] + 0.5, 1))
        out["flange_diameter"] = od + 2 * max(1.5, 2 * d["depth"])
        out["flange_thickness"] = ft
    if z < d["min_teeth"]:
        out["note"] = "%s belts usually need at least %d teeth" % (key, d["min_teeth"])
    hub_and_bore(out, bore, hub_diameter, hub_length, out["root_diameter"] - 2.0, set_screw)
    return out


def _groove_face(App, Part, spec: Dict[str, Any], angle: float):
    d = PULLEYS[spec["profile"]]
    ro = spec["outer_diameter"] / 2.0
    V = App.Vector
    c, s = math.cos(angle), math.sin(angle)

    def at(x, y):  # local groove coordinates: x radial (outward), y tangential
        return V(x * c - y * s, x * s + y * c, 0)

    if "radius" in d:
        rg = d["radius"] + GROOVE_CLEARANCE / 2.0
        center = at(ro - d["depth"] + rg, 0)
        circle = Part.Face(Part.Wire(Part.makeCircle(rg, center)))
        # widen to a straight-sided slot above the circle's centre so the opening is the full groove width
        if d["depth"] > rg:
            box = [at(ro - d["depth"] + rg, -rg), at(ro + 1, -rg), at(ro + 1, rg), at(ro - d["depth"] + rg, rg)]
            slot = Part.Face(Part.makePolygon(box + [box[0]]))
            return circle.fuse(slot)
        return circle
    top = d["top"] / 2.0 + GROOVE_CLEARANCE / 2.0
    bottom = max(top - d["depth"] * math.tan(math.radians(d["angle"] / 2.0)), 0.1)
    pts = [at(ro - d["depth"], -bottom), at(ro, -top), at(ro + 1, -top), at(ro + 1, top), at(ro, top),
           at(ro - d["depth"], bottom)]
    return Part.Face(Part.makePolygon(pts + [pts[0]]))


def pulley_shape(App, Part, spec: Dict[str, Any]):
    V = App.Vector
    z = spec["teeth"]
    face = Part.Face(Part.Wire(Part.makeCircle(spec["outer_diameter"] / 2.0)))
    grooves = [_groove_face(App, Part, spec, 2 * math.pi * k / z) for k in range(z)]
    face = face.cut(Part.makeCompound(grooves) if len(grooves) > 1 else grooves[0])
    face = face.Faces[0] if face.Faces else face
    ft = spec.get("flange_thickness", 0.0)
    fw = spec["face_width"]
    teeth = face.extrude(V(0, 0, fw))
    teeth.translate(V(0, 0, ft))
    solid = teeth
    if ft:
        rfl = spec["flange_diameter"] / 2.0
        for z0 in (0.0, ft + fw):
            solid = solid.fuse(Part.makeCylinder(rfl, ft, V(0, 0, z0), V(0, 0, 1)))
        solid = solid.removeSplitter()
    return finish_hub(App, Part, solid, spec, fw + 2 * ft)


# --------------------------------------------------------------------------------------------
# roller chain sprockets (ISO 606)
# --------------------------------------------------------------------------------------------

# chain: pitch, roller diameter d1, inner width b1 (ISO 606; ANSI numbers are the A series)
CHAINS: Dict[str, Tuple[float, float, float]] = {
    "04B": (6.0, 4.0, 2.80), "05B": (8.0, 5.0, 3.00), "06B": (9.525, 6.35, 5.72), "08B": (12.7, 8.51, 7.75),
    "10B": (15.875, 10.16, 9.65), "12B": (19.05, 12.07, 11.68), "16B": (25.4, 15.88, 17.02),
    "25": (6.35, 3.30, 3.18), "35": (9.525, 5.08, 4.77), "40": (12.7, 7.92, 7.85), "50": (15.875, 10.16, 9.40),
    "60": (19.05, 11.91, 12.57), "80": (25.4, 15.88, 15.75),
}


def sprocket_spec(size: Any, teeth: Any, bore: Any = None, hub_diameter: Any = None, hub_length: Any = None,
                  set_screw: Any = None) -> Dict[str, Any]:
    key = str(size or "").upper().replace("ANSI", "").replace("-1", "").strip()
    if key not in CHAINS:
        raise ValueError("a sprocket needs size: the chain, one of %s" % ", ".join(CHAINS))
    if teeth is None:
        raise ValueError("a sprocket needs teeth")
    p, d1, b1 = CHAINS[key]
    z = int(teeth)
    if not 9 <= z <= 150:
        raise ValueError("a sprocket has 9 to 150 teeth")
    d = p / math.sin(math.pi / z)
    ri = 0.505 * d1 + 0.069 * d1 ** (1.0 / 3.0)
    da_max = d + 1.25 * p - d1
    da_min = d + p * (1 - 1.6 / z) - d1
    width = (0.93 if p <= 12.7 else 0.95) * b1
    out: Dict[str, Any] = {
        "type": "sprocket", "standard": "ISO 606 tooth form", "size": key, "chain": key, "teeth": z, "pitch": p,
        "roller_diameter": d1, "pitch_diameter": d, "tip_diameter": (da_max + da_min) / 2.0,
        "root_diameter": d - 2 * ri, "seating_radius": ri, "flank_radius": 0.008 * d1 * (z * z + 180),
        "seating_angle": 140.0 - 90.0 / z, "face_width": width, "width": width,
        "designation": "Sprocket %s z%d" % (key, z), "description": "chain sprocket",
    }
    if z < 17:
        out["note"] = "fewer than 17 teeth runs rough (chordal action); 17 or more is usual"
    hub_and_bore(out, bore, hub_diameter, hub_length, out["root_diameter"] - 0.5 * p, set_screw)
    return out


def _disc(App, Part, center, radius):
    return Part.Face(Part.Wire(Part.makeCircle(radius, center)))


def sprocket_shape(App, Part, spec: Dict[str, Any]):
    V = App.Vector
    z, R = spec["teeth"], spec["pitch_diameter"] / 2.0
    ri, re = spec["seating_radius"], spec["flank_radius"]
    half = math.radians(spec["seating_angle"]) / 2.0
    big = spec["tip_diameter"]
    gaps = []
    for k in range(z):
        th = 2 * math.pi * k / z
        out_dir = V(math.cos(th), math.sin(th), 0)
        tan_dir = V(-math.sin(th), math.cos(th), 0)
        C = out_dir * R
        ends = []
        for sgn in (1, -1):  # seating arc ends, half the seating angle either side of the inward direction
            ends.append(C + (out_dir * -math.cos(half) + tan_dir * (sgn * math.sin(half))) * ri)
        lens = None
        for E in ends:
            centre = E + (C - E) * (re / ri)
            disc = _disc(App, Part, centre, re)
            lens = disc if lens is None else lens.common(disc)
        # keep the lens beyond the chord between the two ends, then add the seating circle
        mid = (ends[0] + ends[1]) * 0.5
        a, b = mid + tan_dir * big, mid - tan_dir * big
        box = [a, b, b + out_dir * big, a + out_dir * big]
        outer = Part.Face(Part.makePolygon(box + [box[0]]))
        gaps.append(lens.common(outer).fuse(_disc(App, Part, C, ri)))
    face = _disc(App, Part, V(0, 0, 0), spec["tip_diameter"] / 2.0)
    face = face.cut(Part.makeCompound(gaps))
    face = face.Faces[0]
    solid = face.extrude(V(0, 0, spec["face_width"]))
    return finish_hub(App, Part, solid, spec, spec["face_width"])


# --------------------------------------------------------------------------------------------
# shaft collars (DIN 705 A), retaining rings (DIN 471, DIN 472), spline shafts (ISO 14)
# --------------------------------------------------------------------------------------------

# bore: outer diameter, width, set screw
COLLARS: Dict[float, Tuple[float, float, str]] = {
    3: (7, 5, "M2.5"), 4: (8, 6, "M3"), 5: (10, 6, "M3"), 6: (12, 8, "M4"), 8: (16, 8, "M4"), 10: (20, 10, "M5"),
    12: (22, 12, "M6"), 14: (25, 12, "M6"), 15: (25, 12, "M6"), 16: (28, 12, "M6"), 18: (32, 14, "M6"),
    20: (32, 14, "M6"), 22: (36, 14, "M6"), 25: (40, 16, "M8"), 28: (45, 16, "M8"), 30: (45, 16, "M8"),
    32: (50, 16, "M8"), 35: (56, 16, "M8"), 40: (63, 18, "M10"), 45: (70, 18, "M10"), 50: (80, 18, "M10"),
}

# DIN 471 (shafts): d -> ring thickness s, free inner diameter d3, groove diameter d2, groove width m
RINGS_471: Dict[float, Tuple[float, float, float, float]] = {
    8: (0.8, 7.4, 7.6, 0.9), 10: (1.0, 9.3, 9.6, 1.1), 12: (1.0, 11.0, 11.5, 1.1), 15: (1.0, 13.8, 14.3, 1.1),
    17: (1.0, 15.7, 16.2, 1.1), 20: (1.2, 18.5, 19.0, 1.3), 25: (1.2, 23.2, 23.9, 1.3), 30: (1.5, 27.9, 28.6, 1.6),
    35: (1.5, 32.2, 33.0, 1.6), 40: (1.75, 36.5, 37.5, 1.85), 45: (1.75, 41.5, 42.5, 1.85),
    50: (2.0, 45.8, 47.0, 2.15),
}
# DIN 472 (bores): d -> s, free outer diameter d3, groove diameter d2, groove width m
RINGS_472: Dict[float, Tuple[float, float, float, float]] = {
    12: (1.0, 13.0, 12.5, 1.1), 15: (1.0, 16.2, 15.7, 1.1), 16: (1.0, 17.3, 16.8, 1.1), 19: (1.0, 20.5, 20.0, 1.1),
    20: (1.0, 21.5, 21.0, 1.1), 22: (1.0, 23.5, 23.0, 1.1), 24: (1.2, 25.9, 25.2, 1.3), 26: (1.2, 27.9, 27.2, 1.3),
    28: (1.2, 30.1, 29.4, 1.3), 30: (1.2, 32.1, 31.4, 1.3), 32: (1.2, 34.4, 33.7, 1.3), 35: (1.5, 37.8, 37.0, 1.6),
    37: (1.5, 39.8, 39.0, 1.6), 40: (1.75, 43.5, 42.5, 1.85), 42: (1.75, 45.5, 44.5, 1.85),
    47: (1.75, 50.5, 49.5, 1.85), 52: (2.0, 55.8, 55.0, 2.15), 62: (2.0, 66.2, 65.0, 2.15),
}

# ISO 14 straight-sided splines: designation n x d x D -> spline width B
SPLINES: Dict[str, float] = {
    # light series
    "6x23x26": 6, "6x26x30": 6, "6x28x32": 7, "8x32x36": 6, "8x36x40": 7, "8x42x46": 8, "8x46x50": 9,
    "8x52x58": 10, "8x56x62": 10, "8x62x68": 12,
    # medium series
    "6x11x14": 3, "6x13x16": 3.5, "6x16x20": 4, "6x18x22": 5, "6x21x25": 5, "6x23x28": 6, "6x26x32": 6,
    "6x28x34": 7, "8x32x38": 6, "8x36x42": 7, "8x42x48": 8, "8x46x54": 9, "8x52x60": 10, "8x56x65": 10,
    "8x62x72": 12,
}


def _size_number(size: Any, kind: str, table: Dict[float, Any]) -> float:
    try:
        d = float(str(size).strip().upper().lstrip("D").replace("MM", ""))
    except (TypeError, ValueError):
        raise ValueError("a %s needs size: the shaft or bore diameter in mm, one of %s"
                         % (kind, ", ".join(_fmt(k) for k in table)))
    if d not in table:
        raise ValueError("no %s for %s mm; sizes: %s" % (kind, _fmt(d), ", ".join(_fmt(k) for k in table)))
    return d


def collar_spec(size: Any) -> Dict[str, Any]:
    d = _size_number(size, "shaft collar", COLLARS)
    D, b, screw = COLLARS[d]
    out = {"type": "shaft_collar", "standard": "DIN 705 A", "size": _fmt(d), "bore": float(d), "outer_diameter": float(D),
           "width": float(b), "designation": "DIN 705 A %sx%sx%s" % (_fmt(d), _fmt(D), _fmt(b)),
           "description": "set collar"}
    add_set_screw(out, screw, D, b)
    return out


def collar_shape(App, Part, spec: Dict[str, Any]):
    ro, ri, b = spec["outer_diameter"] / 2.0, spec["bore"] / 2.0, spec["width"]
    c = min(0.5, (ro - ri) / 6.0)
    prof = [(ri + c, 0), (ro - c, 0), (ro, c), (ro, b - c), (ro - c, b), (ri + c, b), (ri, b - c), (ri, c)]
    pts = [App.Vector(x, 0, zz) for x, zz in prof]
    solid = Part.Face(Part.makePolygon(pts + [pts[0]])).revolve(App.Vector(), App.Vector(0, 0, 1), 360)
    hole = Part.makeCylinder(spec["set_screw_drill"] / 2.0, ro + 1, App.Vector(0, 0, b / 2.0), App.Vector(1, 0, 0))
    return solid.cut(hole)


def ring_spec(kind: str, size: Any) -> Dict[str, Any]:
    external = kind == "external_retaining_ring"
    table = RINGS_471 if external else RINGS_472
    d = _size_number(size, "DIN %s retaining ring" % ("471" if external else "472"), table)
    s, d3, d2, m = table[d]
    band = round(0.08 * d + 0.9, 1)  # radial width of the ring's band (simplified, without lugs)
    out = {"type": kind, "standard": "DIN 471" if external else "DIN 472", "size": _fmt(d), "thickness": s,
           "groove_diameter": d2, "groove_width": m, "groove_depth": round(abs(d - d2) / 2.0, 3),
           "designation": "Retaining ring DIN %s %sx%s" % ("471" if external else "472", _fmt(d), _fmt(s)),
           "description": "retaining ring for %s" % ("shafts" if external else "bores")}
    if external:
        out["inner_diameter"], out["outer_diameter"], out["shaft_diameter"] = d3, d3 + 2 * band, float(d)
    else:
        out["outer_diameter"], out["inner_diameter"], out["bore_diameter"] = d3, d3 - 2 * band, float(d)
    return out


def ring_shape(App, Part, spec: Dict[str, Any]):
    V = App.Vector
    ro, ri, s = spec["outer_diameter"] / 2.0, spec["inner_diameter"] / 2.0, spec["thickness"]
    ring = Part.makeCylinder(ro, s).cut(Part.makeCylinder(ri, s + 2, V(0, 0, -1)))
    gap = 0.25 * ri + 0.5  # the opening, on -X
    cut = Part.makeBox(ro + 1, gap, s + 2, V(-ro - 1, -gap / 2.0, -1))
    return ring.cut(cut)


def spline_spec(size: Any, length: Any = None) -> Dict[str, Any]:
    key = str(size or "").lower().replace(" ", "").replace("×", "x")
    if key not in SPLINES:
        raise ValueError("a spline_shaft needs size: n x d x D from ISO 14, one of %s" % ", ".join(SPLINES))
    n, d, D = (float(x) for x in key.split("x"))
    L = float(length) if length is not None else 3.0 * D
    if L <= 0:
        raise ValueError("length must be positive")
    return {"type": "spline_shaft", "standard": "ISO 14", "size": key, "splines": int(n), "inner_diameter": d,
            "outer_diameter": D, "spline_width": SPLINES[key], "length": L,
            "series": "light" if key in list(SPLINES)[:10] else "medium",
            "designation": "Spline shaft ISO 14 %s x %s" % (key, _fmt(L)), "description": "spline shaft"}


def spline_shape(App, Part, spec: Dict[str, Any]):
    V = App.Vector
    n, d, D, B, L = spec["splines"], spec["inner_diameter"], spec["outer_diameter"], spec["spline_width"], spec["length"]
    core = Part.makeCylinder(d / 2.0, L)
    keys = []
    for k in range(n):
        box = Part.makeBox(D / 2.0 + 1, B, L, V(0, -B / 2.0, 0))
        box.rotate(V(), V(0, 0, 1), 360.0 * k / n)
        keys.append(box)
    teeth = Part.makeCompound(keys).common(Part.makeCylinder(D / 2.0, L))
    return core.fuse(teeth).removeSplitter()


# --------------------------------------------------------------------------------------------
# dispatch
# --------------------------------------------------------------------------------------------

def drive_spec(kind: str, a: Dict[str, Any]) -> Dict[str, Any]:
    if kind == "helical_gear":
        return helical_gear_spec(a.get("module"), a.get("teeth"), a.get("helix_angle"), a.get("hand"),
                                 a.get("pressure_angle"), a.get("face_width"), a.get("bore"), a.get("hub_diameter"),
                                 a.get("hub_length"), a.get("backlash"), a.get("set_screw"))
    if kind == "internal_gear":
        return internal_gear_spec(a.get("module"), a.get("teeth"), a.get("pressure_angle"), a.get("face_width"),
                                  a.get("outer_diameter"), a.get("backlash"))
    if kind == "timing_pulley":
        return pulley_spec(a.get("profile") or a.get("size"), a.get("teeth"), a.get("face_width"),
                           a.get("flanges", True), a.get("bore"), a.get("hub_diameter"), a.get("hub_length"),
                           a.get("set_screw"))
    if kind == "sprocket":
        return sprocket_spec(a.get("size"), a.get("teeth"), a.get("bore"), a.get("hub_diameter"), a.get("hub_length"),
                             a.get("set_screw"))
    if kind == "shaft_collar":
        return collar_spec(a.get("size"))
    if kind in ("external_retaining_ring", "internal_retaining_ring"):
        return ring_spec(kind, a.get("size"))
    if kind == "spline_shaft":
        return spline_spec(a.get("size"), a.get("length"))
    raise ValueError("unknown type %r" % kind)


BUILDERS = {"helical_gear": helical_shape, "internal_gear": internal_shape, "timing_pulley": pulley_shape,
            "sprocket": sprocket_shape, "shaft_collar": collar_shape, "external_retaining_ring": ring_shape,
            "internal_retaining_ring": ring_shape, "spline_shaft": spline_shape}

SUMMARY_KEYS = ("normal_module", "transverse_module", "helix_angle", "hand", "lead", "axial_force_ratio", "profile",
                "belt_width", "chain", "roller_diameter", "set_screw", "groove_diameter", "groove_width",
                "groove_depth", "shaft_diameter", "bore_diameter", "splines", "spline_width")
