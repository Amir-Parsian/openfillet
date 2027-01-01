"""Standard parts: ``add_standard_part`` builds catalogue parts (screws, nuts, washers, dowel pins, ball
bearings, spur gears, racks, T-slot profiles) from the tables in :mod:`part_tables`, and ``fasten``
puts matching screws, washers and nuts into the holes the ``hole`` tool recorded (``CopilotHoles``).

Parts are plain ``Part::Feature`` solids built in a local frame whose +Z is the part's axis: a screw's
shank runs along +Z from its head's bearing face at the origin (a countersunk screw: from its head's
top), a nut, washer, pin, bearing, gear or profile starts at the origin and extends along +Z. The
placement turns +Z onto the requested axis. Each part carries its designation and data in a
``CopilotStandardPart`` property (JSON), a ``Designation`` property and its label, so the bill of
materials lists it, and a material (steel; aluminium for profiles).
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional, Tuple

from . import assembly_api as api
from . import drive_parts as dp
from . import materials as mat
from . import part_tables as pt
from . import standards
from .fc import FreeCADContext, document_placement, final_results, geo_parent, global_placement, is_link, r, rv
from .registry import ToolError, ToolRegistry, array, boolean, enum, integer, num, string, vec3

PROPERTY = "CopilotStandardPart"
GROUP = "Standard part"
HOLE_PROPERTY = "CopilotHoles"
POCKET_PROPERTY = "CopilotPockets"  # print_pockets: heat-set inserts, nut traps, magnets


# --------------------------------------------------------------------------------------------
# geometry (local frame: axis +Z)
# --------------------------------------------------------------------------------------------

def _revolve(App, Part, profile: List[Tuple[float, float]]):
    """Solid of revolution about Z from (radius, z) points (closed automatically)."""
    pts = [App.Vector(x, 0, z) for x, z in profile]
    pts.append(pts[0])
    face = Part.Face(Part.makePolygon(pts))
    return face.revolve(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 360)


def _prism(App, Part, points: List[Tuple[float, float]], z0: float, height: float):
    pts = [App.Vector(x, y, z0) for x, y in points]
    pts.append(pts[0])
    return Part.Face(Part.makePolygon(pts)).extrude(App.Vector(0, 0, height))


def _hexagon(across_flats: float) -> List[Tuple[float, float]]:
    """Hexagon with flats parallel to X (corners on the Y axis... and at +-30 deg)."""
    R = across_flats / math.sqrt(3.0)
    return [(R * math.cos(math.radians(30 + 60 * i)), R * math.sin(math.radians(30 + 60 * i))) for i in range(6)]


def _shank_profile(d: float, length: float, tip: float, start: float = 0.0) -> List[Tuple[float, float]]:
    return [(d / 2.0, start), (d / 2.0, length - tip), (d / 2.0 - tip, length), (0, length)]


def screw_shape(App, Part, spec: Dict[str, Any]):
    d, L, P = spec["diameter"], spec["length"], spec["pitch"]
    head = spec["head"]
    tip = min(0.6 * P, d / 4.0)  # end chamfer about one thread depth deep (ISO 4753 chamfered end)
    k = head["height"]
    if head["kind"] == "cylinder":
        R, c = head["diameter"] / 2.0, min(0.1 * k, 0.5)
        shape = _revolve(App, Part, [(0, -k), (R - c, -k), (R, -k + c), (R, 0)] + _shank_profile(d, L, tip))
    elif head["kind"] == "countersunk":
        R = head["diameter"] / 2.0
        shape = _revolve(App, Part, [(0, 0), (R, 0), (d / 2.0, k)] + _shank_profile(d, L, tip, k)[1:])
    elif head["kind"] == "button":
        R = head["diameter"] / 2.0
        rho = (R * R + k * k) / (2.0 * k)  # sphere through the rim and the top
        mid_angle = math.atan2(R, rho - k) / 2.0
        top = App.Vector(0, 0, -k)
        rim = App.Vector(R, 0, 0)
        center_z = -k + rho
        mid = App.Vector(rho * math.sin(mid_angle), 0, center_z - rho * math.cos(mid_angle))
        prof = _shank_profile(d, L, tip)
        pts = [rim] + [App.Vector(x, 0, z) for x, z in prof]
        edges = [Part.Arc(top, mid, rim).toShape()]
        edges += [Part.LineSegment(pts[i], pts[i + 1]).toShape() for i in range(len(pts) - 1)]
        edges.append(Part.LineSegment(pts[-1], top).toShape())
        face = Part.Face(Part.Wire(edges))
        shape = face.revolve(App.Vector(0, 0, 0), App.Vector(0, 0, 1), 360)
    else:  # hex head
        s, e = head["across_flats"], head["diameter"]
        prism = _prism(App, Part, _hexagon(s), -k, k)
        # 30 degree chamfer on the top corners, starting just inside the flats
        r_top = 0.95 * s / 2.0
        drop = (e / 2.0 + 0.1 - r_top) * math.tan(math.radians(30))
        crown = _revolve(App, Part, [(0, 0), (e / 2.0 + 0.1, 0), (e / 2.0 + 0.1, -k + drop), (r_top, -k), (0, -k)])
        hexhead = prism.common(crown)
        shank = _revolve(App, Part, [(0, 0)] + _shank_profile(d, L, tip))
        shape = hexhead.fuse(shank).removeSplitter()
    if head.get("socket"):
        z0 = 0.0 if head["kind"] == "countersunk" else -k
        socket = _prism(App, Part, _hexagon(head["socket"]), z0 - 0.01, head["socket_depth"] + 0.01)
        shape = shape.cut(socket).removeSplitter()
    return _solid(Part, shape)


def nut_shape(App, Part, spec: Dict[str, Any]):
    s, e, m, d = spec["across_flats"], spec["across_corners"], spec["height"], spec["diameter"]
    prism = _prism(App, Part, _hexagon(s), 0, m)
    r_face = 0.95 * s / 2.0
    drop = (e / 2.0 + 0.1 - r_face) * math.tan(math.radians(30))
    crown = _revolve(App, Part, [(0, 0), (r_face, 0), (e / 2.0 + 0.1, drop), (e / 2.0 + 0.1, m - drop), (r_face, m),
                                 (0, m)])
    bore = Part.makeCylinder(d / 2.0, m + 2, App.Vector(0, 0, -1), App.Vector(0, 0, 1))
    return _solid(Part, prism.common(crown).cut(bore).removeSplitter())


def lock_nut_shape(App, Part, spec: Dict[str, Any]):
    """A nylon-insert lock nut: the hexagon for about 3/4 of its height, then the round collar holding the insert."""
    s, e, h, d = spec["across_flats"], spec["across_corners"], spec["height"], spec["diameter"]
    hb = 0.75 * h
    r_face = 0.95 * s / 2.0
    rc = 0.45 * s  # collar radius, inside the flats
    c = min(0.1 * h, 0.5 * (rc - d / 2.0))
    drop = (e / 2.0 + 0.1 - r_face) * math.tan(math.radians(30))
    prism = _prism(App, Part, _hexagon(s), 0, h)
    crown = _revolve(App, Part, [(0, 0), (r_face, 0), (e / 2.0 + 0.1, drop), (e / 2.0 + 0.1, hb), (rc, hb),
                                 (rc, h - c), (rc - c, h), (0, h)])
    bore = Part.makeCylinder(d / 2.0, h + 2, App.Vector(0, 0, -1), App.Vector(0, 0, 1))
    return _solid(Part, prism.common(crown).cut(bore).removeSplitter())


def flange_nut_shape(App, Part, spec: Dict[str, Any]):
    """A flange nut: a round flange (the bearing face) under a hexagon chamfered on top."""
    s, e, m, d = spec["across_flats"], spec["across_corners"], spec["height"], spec["diameter"]
    dc, c = spec["flange_diameter"], spec["flange_thickness"]
    r_face = 0.95 * s / 2.0
    drop = (e / 2.0 + 0.1 - r_face) * math.tan(math.radians(30))
    prism = _prism(App, Part, _hexagon(s), c - 0.01, m - c + 0.01)
    crown = _revolve(App, Part, [(0, c - 0.01), (e / 2.0 + 0.1, c - 0.01), (e / 2.0 + 0.1, m - drop), (r_face, m),
                                 (0, m)])
    flange = _revolve(App, Part, [(0, 0), (dc / 2.0, 0), (dc / 2.0, c), (0, c)])
    bore = Part.makeCylinder(d / 2.0, m + 2, App.Vector(0, 0, -1), App.Vector(0, 0, 1))
    return _solid(Part, prism.common(crown).fuse(flange).cut(bore).removeSplitter())


def spring_washer_shape(App, Part, spec: Dict[str, Any]):
    """A spring lock washer, flat at its section thickness, split across one side."""
    r1, r2, t = spec["inner_diameter"] / 2.0, spec["outer_diameter"] / 2.0, spec["thickness"]
    ring = _revolve(App, Part, [(r1, 0), (r2, 0), (r2, t), (r1, t)])
    gap = Part.makeBox(r2 + 1, t, t + 2, App.Vector(0, -t / 2.0, -1))
    return _solid(Part, ring.cut(gap).removeSplitter())


def set_screw_shape(App, Part, spec: Dict[str, Any]):
    """A socket set screw from its socket end (z = 0) to its point (z = length): flat or cup point."""
    d, L, P, dp = spec["diameter"], spec["length"], spec["pitch"], spec["point_diameter"]
    top = min(0.5 * P, d / 8.0)
    ch = max(0.0, (d - dp) / 2.0)  # 45 degree chamfer down to the point diameter
    shape = _revolve(App, Part, [(0, 0), (d / 2.0 - top, 0), (d / 2.0, top), (d / 2.0, L - ch), (dp / 2.0, L), (0, L)])
    if spec["point"] == "cup":
        rc = 0.4 * dp
        cup = _revolve(App, Part, [(0, L + 0.01), (rc, L + 0.01), (0, L - rc * 0.6)])
        shape = shape.cut(cup)
    socket = _prism(App, Part, _hexagon(spec["socket"]), -0.01, spec["socket_depth"] + 0.01)
    return _solid(Part, shape.cut(socket).removeSplitter())


def threaded_rod_shape(App, Part, spec: Dict[str, Any]):
    d, L, P = spec["diameter"], spec["length"], spec["pitch"]
    tip = min(0.6 * P, d / 4.0, L / 4.0)
    return _solid(Part, _revolve(App, Part, [(0, 0), (d / 2.0 - tip, 0), (d / 2.0, tip), (d / 2.0, L - tip),
                                             (d / 2.0 - tip, L), (0, L)]))


def washer_shape(App, Part, spec: Dict[str, Any]):
    r1, r2, h = spec["inner_diameter"] / 2.0, spec["outer_diameter"] / 2.0, spec["thickness"]
    if spec["type"] == "chamfered_washer":
        c = h / 2.0  # 30 degree chamfer on the outer edge of the top face, half the thickness deep
        prof = [(r1, 0), (r2, 0), (r2, h - c), (r2 - c / math.tan(math.radians(30)), h), (r1, h)]
    else:
        prof = [(r1, 0), (r2, 0), (r2, h), (r1, h)]
    return _solid(Part, _revolve(App, Part, prof))


def insert_shape(App, Part, spec: Dict[str, Any]):
    """A heat-set insert: a brass sleeve at its knurl diameter with two grooves, bore = thread size."""
    L, R, ri = spec["length"], spec["outer_diameter"] / 2.0, spec["diameter"] / 2.0
    g = min(0.25, (R - ri) / 3.0)  # groove depth
    a, b = 0.35 * L, 0.45 * L  # one groove at the middle, between the two knurl bands
    c = min(0.2, g)
    prof = [(ri, 0), (R - c, 0), (R, c), (R, a), (R - g, a), (R - g, b), (R, b), (R, L - c), (R - c, L), (ri, L)]
    return _solid(Part, _revolve(App, Part, prof))


def magnet_shape(App, Part, spec: Dict[str, Any]):
    R, h = spec["diameter"] / 2.0, spec["height"]
    c = min(0.1, R / 10.0, h / 10.0)
    return _solid(Part, _revolve(App, Part, [(0, 0), (R - c, 0), (R, c), (R, h - c), (R - c, h), (0, h)]))


def dowel_shape(App, Part, spec: Dict[str, Any]):
    R, L, c = spec["diameter"] / 2.0, spec["length"], spec["chamfer"]
    return _solid(Part, _revolve(App, Part, [(0, 0), (R - c, 0), (R, c), (R, L - c), (R - c, L), (0, L)]))


def bearing_shape(App, Part, spec: Dict[str, Any]):
    """One solid: inner and outer ring joined by recessed shields, with the edge chamfers."""
    ri, ro, B, c = spec["bore"] / 2.0, spec["outer_diameter"] / 2.0, spec["width"], spec["chamfer"]
    t = ro - ri
    a, b = ri + 0.3 * t, ro - 0.3 * t  # inner ring outside, outer ring inside
    g = min(0.5, 0.08 * B)  # shield recess
    prof = [(ri + c, 0), (a, 0), (a, g), (b, g), (b, 0), (ro - c, 0), (ro, c), (ro, B - c), (ro - c, B), (b, B),
            (b, B - g), (a, B - g), (a, B), (ri + c, B), (ri, B - c), (ri, c)]
    return _solid(Part, _revolve(App, Part, prof))


def gear_shape(App, Part, spec: Dict[str, Any]):
    tooth = pt.gear_tooth(spec)
    z = spec["teeth"]
    V = App.Vector
    rf, ra, psi = tooth["rf"], tooth["ra"], tooth["psi_base"]
    lower = tooth["flank"]  # root end -> tip, below the X axis

    def rot(p, ang):
        c, s = math.cos(ang), math.sin(ang)
        return V(p[0] * c - p[1] * s, p[0] * s + p[1] * c, 0)

    pitch = 2 * math.pi / z
    edges = []
    for k in range(z):
        a = k * pitch
        lo = [rot(p, a) for p in lower]
        up = [rot((p[0], -p[1]), a) for p in reversed(lower)]  # tip -> root end
        if tooth["radial"]:
            lo_root, up_root = rot((rf * math.cos(psi), -rf * math.sin(psi)), a), rot((rf * math.cos(psi), rf * math.sin(psi)), a)
        else:
            lo_root, up_root = lo[0], up[-1]
        # root arc from the previous tooth's upper root point to this tooth's lower root point
        prev_up = rot((rf * math.cos(psi), rf * math.sin(psi)), a - pitch) if tooth["radial"] else rot(
            (lower[0][0], -lower[0][1]), a - pitch)
        mid = rot((rf, 0.0), a - pitch / 2.0)
        edges.append(Part.Arc(prev_up, mid, lo_root).toShape())
        if tooth["radial"]:
            edges.append(Part.LineSegment(lo_root, lo[0]).toShape())
        edges.append(_spline(Part, lo))
        edges.append(Part.Arc(lo[-1], rot((ra, 0.0), a), up[0]).toShape())
        edges.append(_spline(Part, up))
        if tooth["radial"]:
            edges.append(Part.LineSegment(up[-1], up_root).toShape())
    face = Part.Face(Part.Wire(edges))
    solid = face.extrude(V(0, 0, spec["face_width"]))
    return _solid(Part, dp.finish_hub(App, Part, solid, spec, spec["face_width"]))


def _spline(Part, points):
    curve = Part.BSplineCurve()
    curve.interpolate(points)
    return curve.toShape()


def rack_shape(App, Part, spec: Dict[str, Any]):
    return _solid(Part, _prism(App, Part, pt.rack_outline(spec), 0, spec["face_width"]))


def tslot_shape(App, Part, spec: Dict[str, Any]):
    outline = pt.tslot_outline(spec["outer_size"], spec["slot_width"], spec["lip_thickness"], spec["cavity_width"],
                               spec["slot_depth"])
    body = _prism(App, Part, outline, 0, spec["length"])
    bore = Part.makeCylinder(spec["core_bore"] / 2.0, spec["length"] + 2, App.Vector(0, 0, -1), App.Vector(0, 0, 1))
    return _solid(Part, body.cut(bore))


def _solid(Part, shape):
    solids = shape.Solids
    if len(solids) != 1:
        raise ToolError("building the part gave %d solids instead of one" % len(solids))
    solid = solids[0]
    if not solid.isValid():
        solid.fix(1e-7, 1e-7, 1e-7)
    return solid


BUILDERS = {"hex_nut": nut_shape, "washer": washer_shape, "chamfered_washer": washer_shape, "uss_washer": washer_shape, "dowel_pin": dowel_shape,
            "heat_set_insert": insert_shape, "magnet": magnet_shape, "lock_nut": lock_nut_shape,
            "thin_nut": nut_shape, "flange_nut": flange_nut_shape, "spring_washer": spring_washer_shape,
            "set_screw": set_screw_shape, "cup_point_set_screw": set_screw_shape, "threaded_rod": threaded_rod_shape,
            "ball_bearing": bearing_shape, "spur_gear": gear_shape, "rack": rack_shape, "tslot_profile": tslot_shape}
BUILDERS.update(dp.BUILDERS)


def build_shape(App, Part, spec: Dict[str, Any]):
    if spec["type"] in pt.SCREWS:
        return screw_shape(App, Part, spec)
    return BUILDERS[spec["type"]](App, Part, spec)


# --------------------------------------------------------------------------------------------
# specs from tool arguments
# --------------------------------------------------------------------------------------------

def part_spec(a: Dict[str, Any]) -> Dict[str, Any]:
    """The part a call of add_standard_part describes (pure; raises ToolError)."""
    kind = a.get("type")
    if kind not in pt.PART_TYPES:
        raise ToolError("unknown type %r; use one of %s" % (kind, ", ".join(pt.PART_TYPES)))
    try:
        if kind in pt.SCREWS:
            _need(a, "size", kind, "e.g. 'M5'")
            return pt.screw_spec(kind, a["size"], a.get("length"))
        if kind in pt.NUTS:
            _need(a, "size", kind, "e.g. 'M5' or 'M8x1'")
            return pt.any_nut_spec(kind, a["size"])
        if kind == "spring_washer":
            _need(a, "size", kind, "the screw size, e.g. 'M5'")
            return pt.spring_washer_spec(a["size"])
        if kind in pt.SET_SCREWS:
            _need(a, "size", kind, "e.g. 'M5'")
            return pt.set_screw_spec(kind, a["size"], a.get("length"))
        if kind == "threaded_rod":
            _need(a, "size", kind, "e.g. 'M8' or 'M10x1.25'")
            return pt.threaded_rod_spec(a["size"], a.get("length"))
        if kind in ("washer", "chamfered_washer", "uss_washer"):
            _need(a, "size", kind, "the screw size, e.g. 'M5' or '1/4'")
            return pt.washer_spec(a["size"], kind == "chamfered_washer", kind == "uss_washer")
        if kind == "heat_set_insert":
            _need(a, "size", kind, "the thread, e.g. 'M3'")
            return pt.insert_spec(a["size"], a.get("length"))
        if kind == "magnet":
            _need(a, "size", kind, "diameter x height in mm, e.g. '6x3'")
            return pt.magnet_spec(a["size"])
        if kind == "dowel_pin":
            _need(a, "size", kind, "the diameter in mm, e.g. '6'")
            return pt.dowel_spec(a["size"], a.get("length"))
        if kind == "ball_bearing":
            _need(a, "size", kind, "the bearing designation, e.g. '608' or '6204-2RS'")
            return pt.bearing_spec(a["size"])
        if kind == "tslot_profile":
            _need(a, "size", kind, "'20x20', '30x30' or '40x40'")
            return pt.tslot_spec(a["size"], a.get("length"))
        if kind == "spur_gear":
            spec = pt.gear_spec(a.get("module"), a.get("teeth"), a.get("pressure_angle"), a.get("face_width"),
                                a.get("bore"), a.get("hub_diameter"), a.get("hub_length"), a.get("backlash"))
            if a.get("set_screw"):
                dp.add_set_screw(spec, a["set_screw"], spec.get("hub_diameter"), spec.get("hub_length"))
            return spec
        if kind in pt.DRIVE_TYPES:
            return dp.drive_spec(kind, a)
        return pt.rack_spec(a.get("module"), a.get("teeth"), a.get("pressure_angle"), a.get("face_width"),
                            a.get("height"), a.get("backlash"))
    except ValueError as exc:
        raise ToolError(str(exc))


def _need(a: Dict[str, Any], key: str, kind: str, example: str) -> None:
    if a.get(key) in (None, ""):
        raise ToolError("a %s needs %s (%s)" % (kind, key, example))


def summary(spec: Dict[str, Any]) -> Dict[str, Any]:
    """What the result tells the model about a part: designation and the key dimensions."""
    keep = ("designation", "standard", "size", "length", "diameter", "pitch", "thread", "thread_length", "head",
            "across_flats", "height", "inner_diameter", "outer_diameter", "thickness", "bore", "width", "module",
            "teeth", "pressure_angle", "pitch_diameter", "tip_diameter", "root_diameter", "face_width", "backlash",
            "hub_diameter", "hub_length", "outer_size", "slot_width", "core_bore", "note", "undercut_warning",
            "tolerance", "length_in", "outer_diameter", "hole_diameter", "series", "flange_diameter",
            "flange_thickness", "free_height", "point", "point_diameter", "socket", "socket_depth") + dp.SUMMARY_KEYS
    out: Dict[str, Any] = {}
    for k in keep:
        if k in spec:
            v = spec[k]
            if isinstance(v, float):
                v = r(v)
            elif isinstance(v, dict):
                v = {kk: (r(vv) if isinstance(vv, float) else vv) for kk, vv in v.items()}
            out[k] = v
    return out


# --------------------------------------------------------------------------------------------
# document helpers
# --------------------------------------------------------------------------------------------

def _object_name(text: str) -> str:
    name = "".join(ch if ch.isalnum() else "_" for ch in text)
    while "__" in name:
        name = name.replace("__", "_")
    name = name.strip("_") or "StandardPart"
    return name if not name[0].isdigit() else "P_" + name


def stored_spec(obj) -> Optional[Dict[str, Any]]:
    """The standard part data of ``obj`` (or of the object a link points to), None if it is not one."""
    target = obj
    if is_link(obj):
        try:
            target = obj.getLinkedObject(True) or obj
        except Exception:
            target = obj
    text = getattr(target, PROPERTY, None)
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _new_part(ctx: FreeCADContext, spec: Dict[str, Any], material: Optional[str], label: Optional[str] = None):
    """A Part::Feature with the part's solid at the origin, its data and material."""
    import Part  # type: ignore

    doc = ctx.active_doc(create=True)
    shape = build_shape(ctx.App, Part, spec)
    obj = doc.addObject("Part::Feature", _object_name(spec["designation"]))
    obj.Shape = shape
    obj.Label = label or spec["designation"]
    obj.addProperty("App::PropertyString", "Designation", GROUP, "Standard designation, e.g. ISO 4762 M5x20")
    obj.Designation = spec["designation"]
    obj.addProperty("App::PropertyString", PROPERTY, GROUP, "Standard part data recorded by OpenFillet (JSON)")
    setattr(obj, PROPERTY, json.dumps(spec, separators=(",", ":"), sort_keys=True))
    name = material or pt.default_material(spec["type"])
    if not name:  # no such material in the library (magnets)
        return obj, None
    res = mat.find_material(name)
    mat.assign_material(obj, res)
    return obj, res


def _rotation(App, axis, angle: float):
    """Rotation that turns local +Z onto ``axis``, then by ``angle`` degrees about it."""
    z = App.Vector(0, 0, 1)
    w = App.Vector(axis)
    if w.Length < 1e-12:
        raise ToolError("axis must not be zero")
    w.normalize()
    base = App.Rotation(z, w)
    return base.multiply(App.Rotation(z, float(angle or 0.0)))


def _find_assembly(ctx: FreeCADContext, ref: Optional[str]):
    if not ref:
        return None
    from .assembly_tools import find_assembly

    return find_assembly(ctx, ref)


def _place_links(ctx: FreeCADContext, tool: str, container, items: List[Tuple[Any, Any, str]],
                 joints: Optional[List[Any]] = None) -> List[Any]:
    """Links to (source, global placement, label) items, in ``container`` (an assembly) or at the top
    level. All links are created in one link-creation step (see FreeCADContext.link_creation_step),
    and, if ``joints`` is a list, one Fixed joint per link (unconnected) appended to it."""
    doc = ctx.active_doc()
    with ctx.link_creation_step(doc, tool):
        links = []
        for _source, _pl, label in items:
            name = _object_name(label)
            links.append(container.newObject("App::Link", name) if container is not None else doc.addObject("App::Link", name))
        if joints is not None:
            for label in [lb for _s, _p, lb in items]:
                joints.append(api.new_joint(container, "Fixed", "Fastened %s" % label, ctx.gui_available))
    inv = global_placement(container).inverse() if container is not None else None
    for link, (source, pl, label) in zip(links, items):
        link.LinkedObject = source
        link.Label = label
        link.Placement = inv.multiply(pl) if inv is not None else pl
    return links


def _instance_labels(doc, base: str, n: int) -> List[str]:
    used = {o.Label for o in doc.Objects}
    out, i = [], 1
    while len(out) < n:
        label = "%s_%d" % (base, i)
        if label not in used:
            out.append(label)
        i += 1
    return out


def _source_for(ctx: FreeCADContext, spec: Dict[str, Any], material: Optional[str], made: List[Any]):
    """A hidden source object for links of this part: an existing one with the same designation and
    material, else a new one."""
    doc = ctx.active_doc()
    wanted = (material or pt.default_material(spec["type"])).strip().lower()
    for o in doc.Objects:
        if getattr(o, "Designation", None) != spec["designation"] or getattr(o, "Visibility", True):
            continue
        if o.TypeId != "Part::Feature" or geo_parent(o) is not None or stored_spec(o) is None:
            continue
        note = getattr(o, "CopilotStandardMaterial", "")
        if note == wanted:
            return o
    obj, _res = _new_part(ctx, spec, material)
    obj.addProperty("App::PropertyString", "CopilotStandardMaterial", GROUP, "Material asked for (OpenFillet)")
    obj.CopilotStandardMaterial = wanted
    ctx.hide(obj)
    made.append(obj)
    return obj


# --------------------------------------------------------------------------------------------
# recorded holes
# --------------------------------------------------------------------------------------------

def _hole_features(ctx: FreeCADContext, obj) -> List[Any]:
    """Objects carrying CopilotHoles that ``obj``'s shape depends on: its Body's features and its
    inputs, recursively (a hole cut under a later fillet still counts)."""
    seen, out, stack = set(), [], [obj]
    body = ctx.body_of(obj)
    if body is not None:
        stack.append(body)
        stack += list(getattr(body, "Group", []) or [])
    while stack:
        o = stack.pop()
        if o is None or o.Name in seen:
            continue
        seen.add(o.Name)
        if getattr(o, HOLE_PROPERTY, None) or getattr(o, POCKET_PROPERTY, None):
            out.append(o)
        for dep in getattr(o, "OutList", []) or []:
            if dep.TypeId.startswith(("App::Origin", "App::Line", "App::Plane", "Sketcher::")):
                continue
            stack.append(dep)
    doc_order = {o.Name: i for i, o in enumerate(ctx.active_doc().Objects)}
    out.sort(key=lambda o: doc_order.get(o.Name, 0))
    return out


def recorded_holes(ctx: FreeCADContext, obj, wanted: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """One entry per hole position: {ref 'Holes:2', feature, index, record, position, axis}."""
    feats = _hole_features(ctx, obj)
    if not feats:
        raise ToolError("%s has no holes made by the hole tool or pockets made by hardware_pocket. Drill them "
                        "first, or place parts with add_standard_part" % obj.Name)
    picks: Dict[str, Optional[set]] = {}
    if wanted:
        names = {f.Name: f for f in feats}
        labels = {f.Label.lower(): f for f in feats}
        for w in wanted:
            text = str(w).strip()
            head, _, idx = text.partition(":")
            f = names.get(head.strip()) or labels.get(head.strip().lower())
            if f is None:
                raise ToolError("no recorded hole feature %r in %s; its hole features: %s" % (
                    head, obj.Name, ", ".join("%s (%s)" % (x.Name, x.Label) for x in feats)))
            if not idx.strip():
                picks[f.Name] = None
            else:
                try:
                    n = int(idx)
                except ValueError:
                    raise ToolError("bad hole reference %r; use 'Holes' or 'Holes:2' (1-based position)" % text)
                cur = picks.get(f.Name, set())
                if cur is not None:
                    cur.add(n)
                    picks[f.Name] = cur
    out = []
    for f in feats:
        if wanted and f.Name not in picks:
            continue
        try:
            data = json.loads(getattr(f, HOLE_PROPERTY, None) or getattr(f, POCKET_PROPERTY))
        except ValueError:
            continue
        # one record, or {"holes": [records]} (holes recorded by record_recognized_holes)
        records = data.get("holes") if isinstance(data, dict) and isinstance(data.get("holes"), list) else [data]
        spots = [(rec, p) for rec in records if isinstance(rec, dict) for p in rec.get("positions") or []]
        only = picks.get(f.Name) if wanted else None
        if only is not None:
            bad = [n for n in only if not 1 <= n <= len(spots)]
            if bad:
                raise ToolError("%s has %d holes; there is no hole %s" % (f.Name, len(spots), bad[0]))
        for i, (rec, p) in enumerate(spots, start=1):
            if only is not None and i not in only:
                continue
            out.append({"ref": "%s:%d" % (f.Name, i), "feature": f, "index": i, "record": rec, "position": p,
                        "axis": rec.get("axis") or [0, 0, -1]})
    return out


def _segments_along(shape, start, w, length: float):
    """Depth ranges (from ``start`` along ``w``) where a line runs inside the solid."""
    import Part  # type: ignore

    edge = Part.LineSegment(start, start + w * length).toShape()
    try:
        inside = shape.common(edge)
        edges = inside.Edges
    except Exception:
        edges = []
    out = []
    for e in edges:
        a = (e.Vertexes[0].Point - start).dot(w)
        b = (e.Vertexes[-1].Point - start).dot(w)
        out.append((min(a, b), max(a, b)))
    out.sort()
    merged: List[List[float]] = []
    for a, b in out:
        if merged and a <= merged[-1][1] + 1e-6:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def _perpendicular(App, w):
    ref = App.Vector(1, 0, 0) if abs(w.x) < 0.9 else App.Vector(0, 1, 0)
    u = w.cross(ref)
    u.normalize()
    return u


def probe_hole(App, shape, center, w, record: Dict[str, Any], seat: float) -> Optional[float]:
    """Check the hole is where it was recorded and measure where it leaves the part: the depth of the
    exit for a through hole, None for a blind one. Raises ToolError when the hole is not there."""
    drill = float(record.get("drill_diameter") or 1.0)
    u = _perpendicular(App, w)
    big = shape.BoundBox.DiagonalLength + 10.0
    blind_depth = record.get("depth")
    blind = blind_depth != "through_all"
    probe_to = float(blind_depth) if blind else None
    # the hole's own axis must be empty just past the seat
    test = center + w * (max(seat, 0.0) + 0.3)
    if shape.isInside(test, 1e-6, True):
        raise ToolError("there is material at %s, on the axis of a recorded hole: the part has changed or moved "
                        "since it was drilled. Drill the hole again or pass 'holes' to skip it" % rv(test, 3))
    # material just outside the hole wall, from the face down
    start = center + u * (drill / 2.0 + min(0.25, drill * 0.1)) - w * 1.0
    segs = _segments_along(shape, start, w, big)
    segs = [(a - 1.0, b - 1.0) for a, b in segs]
    if not segs:
        raise ToolError("found no material around a recorded hole at %s; the part has changed or moved since it was "
                        "drilled" % rv(center, 3))
    first = [s for s in segs if s[1] > seat + 1e-3]
    if not first:
        raise ToolError("found no material below the seat of the hole at %s" % rv(center, 3))
    a, b = first[0]
    if a > _material_start(record, drill / 2.0 + min(0.25, drill * 0.1)) + 0.5:
        raise ToolError("the hole at %s does not start where it was recorded (material starts %s mm below the "
                        "face); the part has changed since it was drilled" % (rv(center, 3), r(a, 3)))
    if blind and probe_to is not None and probe_to < b - 1e-3:
        # blind hole: check its bottom is really there
        bottom = center + w * (probe_to + 0.3)
        if not shape.isInside(bottom, 1e-6, True):
            return b  # drilled at least as deep as the part: it is through after all
        return None
    return b


def _material_start(record: Dict[str, Any], radius: float) -> float:
    """Depth where material starts at ``radius`` from a recorded hole's axis: under the counterbore or
    spotface, or on the countersink's cone (0 on a plain face)."""
    head = record.get("head") or {}
    if head.get("type") in ("counterbore", "spotface") and radius < float(head.get("diameter", 0)) / 2.0:
        return float(head.get("depth") or 0.0)
    if head.get("type") == "countersink":
        R = float(head.get("diameter", 0)) / 2.0
        half = math.radians(float(head.get("angle") or 90.0) / 2.0)
        return max(0.0, (R - radius) / math.tan(half))
    return 0.0


def _interference(items: List[Tuple[str, str, Any]], expected: Dict[str, float]) -> Dict[str, Any]:
    """check_interference's measurement for the part and its fasteners. ``expected`` maps a fastener id to
    the overlap a thread engagement in a tapped hole accounts for (mm^3)."""
    from .assembly_tools import find_interferences

    pairs, measured = find_interferences(items)
    bad, engaged = [], []
    for p in pairs:
        if p["status"] == "interference":
            allowed = expected.get(p["b"], expected.get(p["a"], 0.0))
            vol = p.get("overlap_volume") or 0.0
            if allowed and vol <= allowed * 1.05 + 1e-3:
                engaged.append(p["b"] if p["b"] in expected else p["a"])
                continue
            bad.append(p)
        elif p["status"] == "unknown":
            bad.append(p)
    out: Dict[str, Any] = {"pairs_measured": measured, "contacts": sum(1 for p in pairs if p["status"] == "contact"),
                           "interferences": len(bad), "ok": not bad}
    if engaged:
        out["thread_engagements"] = len(engaged)
    if bad:
        out["pairs"] = bad[:10]
    return out


# --------------------------------------------------------------------------------------------
# tools
# --------------------------------------------------------------------------------------------

def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "add_standard_part",
        """
        Add a catalogue part sized from ISO tables, labelled with its designation (e.g. 'ISO 4762
        M5x20'), steel (profiles aluminium, magnets NdFeB): screws M2-M24 (socket_head_cap_screw ISO
        4762, hex_head_screw 4017, hex_head_bolt 4014, countersunk_screw 10642, button_head_screw
        7380; preferred lengths), set_screw 4026 (flat point), cup_point_set_screw 4029,
        threaded_rod DIN 976 (any length), hex_nut 4032, lock_nut 10511 (nylon insert), thin_nut
        4035, flange_nut DIN 6923, washer 7089, chamfered_washer 7090, spring_washer DIN 127,
        dowel_pin 8734, ball_bearing, involute spur_gear, helical_gear, internal_gear (ring gear), rack,
        timing_pulley (GT2, GT3, HTD, MXL, XL, T5, T10), sprocket (ISO 606 roller chain), shaft_collar
        DIN 705, external_retaining_ring DIN 471, internal_retaining_ring DIN 472, spline_shaft ISO 14,
        tslot_profile, heat_set_insert, magnet. Fine threads ('M8x1', 'M12x1.5') for hex and socket head screws, nuts and threaded
        rod. Inch #4 to 1/2 ('1/4-20', '#10-32'): socket_head_cap_screw, countersunk_screw and
        button_head_screw (ASME B18.3), hex_head_screw and hex_head_bolt (B18.2.1 hex cap screws,
        1/4 and up), hex_nut, washer (SAE), uss_washer. The part extends from position along axis;
        a screw's shank starts at its head's bearing face (countersunk: the head's top), a set screw
        at its socket end. For screws in holes made by hole, use fasten.
        """,
        {
            "type": enum("Part type.", pt.PART_TYPES),
            "size": string("'M5', 'M8x1' or '1/4-20' (screws, nuts, washers, inserts); pin diameter '6'; bearing '608', "
                           "'6204-2RS'; profile '20x20', '30x30', '40x40'; magnet '6x3' (d x h mm); chain '08B' or "
                           "'40' (sprocket); shaft or bore diameter '20' (collar, retaining ring); spline '6x23x26'."),
            "length": num("mm: screw length (under the head; countersunk overall; inch screws also inches, 0.75), "
                          "set screw, threaded rod, pin, profile or short insert length.", minimum=0),
            "module": num("Gear/rack module (mm).", minimum=0),
            "teeth": integer("Gear teeth; rack teeth (length = teeth x pi x module).", minimum=1),
            "pressure_angle": num("Gear/rack pressure angle (deg).", default=20.0),
            "face_width": num("Gear/rack face width (mm, default 10 x module).", minimum=0),
            "bore": num("Gear bore diameter (mm).", minimum=0),
            "hub_diameter": num("Gear hub diameter (mm), with hub_length.", minimum=0),
            "hub_length": num("Gear hub length beyond the face (mm).", minimum=0),
            "backlash": num("Gear/rack backlash on the pitch line (mm, default 0).", minimum=0),
            "height": num("Rack: pitch line to back face (mm, default 3.25 x module).", minimum=0),
            "helix_angle": num("Helical gear helix angle (deg, up to 45); module is the normal module.", minimum=0),
            "hand": enum("Helical gear hand; a meshing pair has opposite hands.", ["right", "left"], default="right"),
            "outer_diameter": num("Internal gear outside diameter (mm).", minimum=0),
            "profile": enum("Timing pulley belt profile.", list(dp.PULLEYS)),
            "flanges": boolean("Timing pulley flanges either side.", default=True),
            "set_screw": string("Radial set screw hole through the hub, e.g. 'M4' (gears, pulleys, sprockets)."),
            "mesh_with": string("Existing gear to mesh with: sets position, axis and tooth phase (centre "
                                "distance m(z1+z2)/2; inside an internal gear m(z2-z1)/2)."),
            "mesh_angle": num("With mesh_with: direction from that gear's centre, deg from its local X.", default=0.0),
            "position": vec3("Origin (mm)"),
            "axis": vec3("Direction the part extends (default: screws and pins [0,0,-1], others [0,0,1])"),
            "angle": num("Rotation about the axis (deg).", default=0.0),
            "material": string("Material (default steel; profiles aluminium)."),
            "assembly": string("Add it to this assembly as a link."),
            "label": string("Label (default: the designation)."),
        },
        required=["type"],
        mutates=True,
        category="create",
    )
    def add_standard_part(ctx: FreeCADContext, a: Dict[str, Any]):
        spec = part_spec(a)
        App = ctx.App
        doc = ctx.active_doc(create=True)
        asm = _find_assembly(ctx, a.get("assembly"))
        out: Dict[str, Any] = {}
        if a.get("mesh_with"):
            pl = _mesh_placement(ctx, spec, a, out)
        else:
            down = pt.SCREWS + pt.SET_SCREWS + ["dowel_pin"]
            default_axis = (0, 0, -1) if spec["type"] in down else (0, 0, 1)
            axis = ctx.vec(a.get("axis"), default_axis)
            pl = App.Placement(ctx.vec(a.get("position")), _rotation(App, axis, a.get("angle") or 0.0))
        if asm is not None:
            label = a.get("label") or _instance_labels(doc, spec["designation"], 1)[0]
            link = _place_links(ctx, "add_standard_part", asm, [(None, pl, label)])[0]
            made: List[Any] = []
            source = _source_for(ctx, spec, a.get("material"), made)
            link.LinkedObject = source
            obj = link
            res = mat.object_material(source)
            out["assembly"] = asm.Name
            out["source"] = source.Name
        else:
            obj, resolved = _new_part(ctx, spec, a.get("material"), a.get("label"))
            obj.Placement = pl
            res = resolved
        out = dict({"created": ctx.later(obj, detail=True), "part": summary(spec)}, **out)
        if res is not None:
            out["material"] = getattr(res, "name", None)
            if getattr(res, "assumption", None):
                out["material_assumption"] = res.assumption
        out["axis"] = rv(pl.Rotation.multVec(App.Vector(0, 0, 1)))
        out["origin"] = rv(pl.Base)
        return out

    def _mesh_placement(ctx: FreeCADContext, spec: Dict[str, Any], a: Dict[str, Any], out: Dict[str, Any]):
        gears = ("spur_gear", "helical_gear", "internal_gear")
        if spec["type"] not in gears + ("rack",):
            raise ToolError("mesh_with is for gears and racks")
        other = ctx.get(a["mesh_with"])
        ospec = stored_spec(other)
        if not ospec or ospec.get("type") not in gears:
            raise ToolError("%s is not a gear made by add_standard_part" % other.Name)
        if spec["type"] == "rack" and ospec["type"] != "spur_gear":
            raise ToolError("a rack meshes with a spur gear")
        App = ctx.App
        P1 = global_placement(other)
        x1 = P1.Rotation.multVec(App.Vector(1, 0, 0))
        y1 = P1.Rotation.multVec(App.Vector(0, 1, 0))
        z1 = P1.Rotation.multVec(App.Vector(0, 0, 1))
        phi = math.radians(float(a.get("mesh_angle") or 0.0))
        n = x1 * math.cos(phi) + y1 * math.sin(phi)
        try:
            if spec["type"] != "rack":
                if "spur_gear" == spec["type"] == ospec["type"]:
                    dist, theta = pt.mesh_placement(ospec, spec, math.degrees(phi))
                else:
                    dist, theta = dp.mesh_gears(ospec, spec, math.degrees(phi))
                rot = P1.Rotation.multiply(App.Rotation(App.Vector(0, 0, 1), theta))
                pl = App.Placement(P1.Base + n * dist, rot)
                out["mesh"] = {"with": other.Name, "center_distance": r(dist), "rotation_deg": r(theta, 3)}
                return pl
            dist, x_contact = pt.rack_mesh_offset(ospec, spec, math.degrees(phi))
        except ValueError as exc:
            raise ToolError(str(exc))
        t = z1.cross(n)  # the gear's direction of rotation at the contact point
        contact = P1.Base + n * dist
        rot = App.Rotation(t, n * -1.0, z1, "ZXY")
        pl = App.Placement(contact - t * x_contact, rot)
        out["mesh"] = {"with": other.Name, "pitch_line_distance": r(dist), "contact_point": rv(contact)}
        return pl

    @reg.tool(
        "fasten",
        """
        Put matching screws (and washers, nuts) into holes made by the hole tool, and inserts, nuts,
        magnets and their screws into hardware_pocket's pockets. Size from each hole, metric or inch;
        screw from its head (counterbore: ISO 4762, countersink: ISO 10642, plain: ISO 4762); seated on
        the counterbore floor, in the countersink or on the face; shortest preferred length that
        clamps the part and holds in a nut, in a tapped hole or 'engagement' into the part below.
        Fasteners are links to shared sources (counted by bill_of_materials) and are checked for
        collisions.
        """,
        {
            "object": string("Drilled part (Body, Part solid, or its link in an assembly)."),
            "holes": array({"type": "string"}, "Hole features, e.g. ['Holes', 'Hole001:2'] (1-based); default all."),
            "size": string("Only holes of this size ('M4'); also the size for plain holes."),
            "screw": enum("Screw type (auto: from the hole's head).", ["auto"] + pt.SCREWS, default="auto"),
            "washer": boolean("ISO 7089 washers under the head (plain face) and the nut.", default=False),
            "nut": boolean("A nut under through holes (ISO 4032 unless nut_type).", default=False),
            "nut_type": enum("With nut: hex_nut (ISO 4032), lock_nut (nylon insert, ISO 10511), thin_nut (ISO 4035) "
                             "or flange_nut (DIN 6923, no washer).", pt.NUTS, default="hex_nut"),
            "grip": num("Clearance holes: clamped thickness from the seat (default: to the hole's exit). Tapped "
                        "holes: thickness of the parts clamped on the face (default 0).", minimum=0),
            "engagement": num("Thread engagement (mm, default 1.5 x d) in a tapped hole or the part below.", minimum=0),
            "length": num("Screw length (mm) instead of choosing one.", minimum=0),
            "assembly": string("Assembly for the fasteners (default: the object's)."),
            "material": string("Fastener material (default steel)."),
        },
        required=["object"],
        mutates=True,
        category="assembly",
    )
    def fasten(ctx: FreeCADContext, a: Dict[str, Any]):
        App = ctx.App
        doc = ctx.active_doc()
        obj = ctx.get(a["object"])
        later = final_results(obj)
        if len(later) == 1 and not is_link(obj):
            obj = later[0]  # a hidden base: the holes are in the feature that replaced it
        if not is_link(obj) and not a.get("assembly"):
            obj = _assembly_instance(ctx, obj)  # a part used in an assembly: fasten it there
        target, to_global = _drilled(ctx, obj)
        holes = recorded_holes(ctx, target, a.get("holes"))
        size_filter = None
        if a.get("size"):
            try:
                size_filter = pt.fastener_size(a["size"])
            except ValueError as exc:
                raise ToolError(str(exc))
        asm = _find_assembly(ctx, a.get("assembly"))
        if asm is None and is_link(obj) and api.is_container(geo_parent(obj)):
            asm = geo_parent(obj)
        fixed = asm is not None and api.has_solver(asm) and is_link(obj) and geo_parent(obj) is asm
        shape = ctx.shape_of(obj)
        if not shape.Solids:
            raise ToolError("%s has no solid" % obj.Name)
        skipped, plans, problems = [], [], []
        present = _screws_in_document(ctx)
        for h in holes:
            rec = h["record"]
            center = to_global.multVec(App.Vector(*h["position"]))
            w = to_global.Rotation.multVec(App.Vector(*h["axis"]))
            w.normalize()
            if rec.get("kind") in pt.POCKET_KINDS:
                if size_filter and (rec["kind"] == "magnet" or not _same_size(rec.get("size", ""), size_filter)):
                    skipped.append("%s (%s)" % (h["ref"], rec.get("size")))
                    continue
                there = _screw_on_axis(present, center, w)
                if there:
                    skipped.append("%s (already has %s)" % (h["ref"], there))
                    continue
                kind = "socket_head_cap_screw" if a["screw"] == "auto" else a["screw"]
                try:
                    exit_depth = probe_pocket(App, shape, center, w, rec)
                    plan = pt.pocket_stack(rec, kind, exit_depth, a.get("grip"), a.get("engagement"), a["washer"],
                                           a.get("length"))
                except (ToolError, ValueError) as exc:
                    problems.append("%s: %s" % (h["ref"], exc))
                    continue
                x = rec.get("x_axis")
                x_axis = to_global.Rotation.multVec(App.Vector(*x)) if x else None
                plans.append(_pocket_pieces(App, h, center, w, x_axis, plan))
                continue
            hole_size = rec.get("size")
            size = hole_size if hole_size not in (None, "custom") else size_filter
            if size_filter and hole_size not in (None, "custom") and not _same_size(hole_size, size_filter):
                skipped.append("%s (%s)" % (h["ref"], hole_size))
                continue
            if size is None:
                problems.append("%s is a plain hole without a size; give size" % h["ref"])
                continue
            try:
                size = pt.fastener_size(size)
            except ValueError as exc:
                problems.append("%s: %s" % (h["ref"], exc))
                continue
            head_type = (rec.get("head") or {}).get("type", "none")
            kind = pt.screw_for_head(head_type) if a["screw"] == "auto" else a["screw"]
            try:
                pt.check_size(kind, size)
                probe = pt.screw_spec(kind, size, pt.screw_lengths(kind, size)[-1])
                seat = pt.seat_depth(rec, probe)
            except ValueError as exc:
                problems.append("%s: %s" % (h["ref"], exc))
                continue
            there = _screw_on_axis(present, center, w)
            if there:
                skipped.append("%s (already has %s)" % (h["ref"], there))
                continue
            try:
                exit_depth = probe_hole(App, shape, center, w, rec, seat)
                plan = pt.fastener_stack(rec, kind, size, exit_depth, a.get("grip"), a.get("engagement"),
                                         a["washer"], a["nut"], a.get("length"), a.get("nut_type") or "hex_nut")
            except (ToolError, ValueError) as exc:
                problems.append("%s: %s" % (h["ref"], exc))
                continue
            plans.append(_hole_pieces(App, h, kind, size, center, w, plan))
        if problems:
            raise ToolError("cannot fasten %d of the holes, so nothing was added: %s" % (len(problems), "; ".join(
                problems[:8])))
        if not plans:
            raise ToolError("no holes to fasten%s" % (" (skipped: %s)" % ", ".join(skipped[:20]) if skipped else ""))

        # what goes where: (spec, global placement, hole ref, expected overlap with the part)
        pieces: List[Tuple[Dict[str, Any], Any, str, float]] = []
        rows = []
        for plan_pieces, row in plans:
            pieces += plan_pieces
            rows.append(row)

        labels: Dict[str, List[str]] = {}
        counts: Dict[str, int] = {}
        for spec, _pl, _ref, _allow in pieces:
            counts[spec["designation"]] = counts.get(spec["designation"], 0) + 1
        for des, n in counts.items():
            labels[des] = _instance_labels(doc, des, n)
        items = []
        used = {des: 0 for des in counts}
        for spec, pl, _ref, _allow in pieces:
            label = labels[spec["designation"]][used[spec["designation"]]]
            used[spec["designation"]] += 1
            items.append((spec, pl, label))
        joints: Optional[List[Any]] = [] if fixed else None
        links = _place_links(ctx, "fasten", asm, [(None, pl, label) for _s, pl, label in items], joints)
        made: List[Any] = []
        sources: Dict[str, Any] = {}
        for (spec, _pl, _label), link in zip(items, links):
            src = sources.get(spec["designation"])
            if src is None:
                own = spec["type"] in ("heat_set_insert", "magnet")  # brass inserts, magnets: not the screws' material
                src = sources[spec["designation"]] = _source_for(ctx, spec, None if own else a.get("material"), made)
            link.LinkedObject = src
        doc.recompute()
        moved = []
        if joints:
            # held to the drilled part where they are, so they move with it (joints, motion studies)
            for link, joint in zip(links, joints):
                api.fix_in_place(asm, obj, link, joint=joint)
            keep = {p.Name: p.Placement for p in api.components(asm)}
            api.solve(asm)
            moved = [p.Name for p in api.components(asm) if not p.Placement.isSame(keep[p.Name], 1e-6)]
            for p in api.components(asm):  # nothing should move; if the solver did, put it back
                p.Placement = keep[p.Name]
            doc.recompute()

        # check like check_interference: the part and every fastener
        check_items = [(obj.Name, obj.Label, shape)]
        expected: Dict[str, float] = {}
        for (_spec, _pl, label), link, piece in zip(items, links, pieces):
            check_items.append((link.Name, label, ctx.shape_of(link)))
            if piece[3] > 0:
                expected[link.Name] = piece[3]
        check = _interference(check_items, expected)
        out: Dict[str, Any] = {"object": obj.Name, "fastened": len(plans), "holes": rows,
                               "parts": [{"designation": des, "quantity": n} for des, n in counts.items()],
                               "created": [lk.Name for lk in links][:60], "sources": [o.Name for o in made],
                               "interference_check": check}
        if asm is not None:
            out["assembly"] = asm.Name
            if joints:
                out["joints"] = "%d Fixed joints hold the fasteners to %s" % (len(joints), obj.Name)
                if moved:
                    out["joint_warning"] = "the solver moved %s; they were put back" % ", ".join(moved[:8])
            elif api.has_solver(asm):
                out["note"] = ("%s is not a part of %s, so the fasteners are not joined to it; ground them or "
                               "add joints" % (obj.Name, asm.Name))
        if skipped:
            out["skipped"] = skipped
        if not check["ok"]:
            out["warning"] = ("the fasteners collide with the part or each other (see interference_check.pairs); "
                              "check the holes and the grip")
        return out


def _frame(App, z, x=None):
    """Rotation whose local Z is ``z`` and local X is ``x`` (made perpendicular to z), or any X."""
    z = App.Vector(z)
    z.normalize()
    if x is None:
        return _rotation(App, z, 0.0)
    x = App.Vector(x)
    x = x - z * x.dot(z)
    if x.Length < 1e-9:
        return _rotation(App, z, 0.0)
    x.normalize()
    return App.Rotation(x, z.cross(x), z, "ZXY")


def _hole_pieces(App, h, kind: str, size: str, center, w, plan: Dict[str, Any]):
    """The parts for a recorded hole (fastener_stack's plan) and its row in fasten's result."""
    rot = _rotation(App, w, 0.0)
    screw = pt.screw_spec(kind, size, plan["length"])
    ref = h["ref"]
    rec = h["record"]
    allow = 0.0
    if rec.get("kind") == "tapped":  # the thread engagement overlaps the tap drill's wall
        d = pt.thread_dp(size)[0]
        drill = float(rec.get("drill_diameter") or d)
        inside = max(plan.get("engagement") or 0.0, plan.get("tip") or 0.0)  # a longer screw goes deeper
        allow = math.pi / 4.0 * (d * d - drill * drill) * inside
    pieces = [(screw, App.Placement(center + w * plan["bearing"], rot), ref, allow)]
    row: Dict[str, Any] = {"hole": ref, "position": rv(center), "screw": screw["designation"],
                           "seat_depth": r(plan["seat"])}
    if "grip" in plan:
        row["grip"] = r(plan["grip"])
    if plan.get("engagement") is not None:
        row["engagement"] = r(plan["engagement"])
    if "head_washer" in plan:
        pieces.append((pt.washer_spec(size), App.Placement(center + w * plan["head_washer"], rot), ref, 0.0))
    if "nut_washer" in plan:
        pieces.append((pt.washer_spec(size), App.Placement(center + w * plan["nut_washer"], rot), ref, 0.0))
    if "nut" in plan:
        nut = pt.any_nut_spec(plan.get("nut_type", "hex_nut"), size)
        pieces.append((nut, App.Placement(center + w * plan["nut"], rot), ref, 0.0))
        row["nut"] = nut["designation"]
        row["protrusion"] = r(plan["tip"] - plan["nut"] - nut["height"])
    for n in plan.get("notes", []):
        if n not in row.setdefault("notes", []):
            row["notes"].append(n)
    return pieces, row


def _pocket_pieces(App, h, center, w, x_axis, plan: Dict[str, Any]):
    """The parts for a recorded pocket (pocket_stack's plan) and its row in fasten's result."""
    pieces = []
    row: Dict[str, Any] = {"hole": h["ref"], "position": rv(center), "pocket": h["record"]["kind"]}
    for piece in plan["pieces"]:
        z = w * -1.0 if piece.get("reverse") else w
        rot = _frame(App, z, x_axis if piece.get("hex") else None)
        pieces.append((piece["spec"], App.Placement(center + w * piece["depth"], rot), h["ref"],
                       piece.get("allowance") or 0.0))
        t = piece["spec"]["type"]
        key = "screw" if piece.get("screw") else {"hex_nut": "nut", "heat_set_insert": "insert"}.get(t, t)
        row[key] = piece["spec"]["designation"]
    if "screw" in plan:
        row["grip"] = r(plan["grip"])
        row["screw_from"] = "back" if plan["pieces"][0].get("reverse") else "face"
    if plan.get("notes"):
        row["notes"] = plan["notes"]
    return pieces, row


def probe_pocket(App, shape, center, w, rec: Dict[str, Any]) -> Optional[float]:
    """Check a recorded pocket is there; the depth where its hole leaves the part (through pockets), else None."""
    test = center + w * 0.3
    if shape.isInside(test, 1e-6, True):
        raise ToolError("there is material at %s, inside a recorded pocket: the part has changed or moved since "
                        "the pocket was cut" % rv(test, 3))
    if rec.get("depth") != "through_all":
        return None
    u = _perpendicular(App, w)
    drill = float(rec.get("drill_diameter") or 1.0)
    big = shape.BoundBox.DiagonalLength + 10.0
    segs = _segments_along(shape, center + u * (drill / 2.0 + min(0.25, drill * 0.1)) - w * 1.0, w, big)
    if not segs:
        raise ToolError("found no material around the recorded pocket at %s" % rv(center, 3))
    return segs[-1][1] - 1.0


def _same_size(hole_size: str, wanted: str) -> bool:
    """A hole's recorded size matches the size asked for: the same screw diameter (an inch clearance hole
    recorded as 1/4-20 UNC also takes 1/4-28 UNF screws)."""
    try:
        return standards.nominal_size(hole_size) == standards.nominal_size(wanted)
    except ValueError:
        return False
def _assembly_instance(ctx: FreeCADContext, obj):
    """The link that puts ``obj`` (or its Body) into an assembly, if there is exactly one; ``obj``
    itself if there is none. Several: ToolError, name the instance."""
    wanted = {obj.Name}
    body = ctx.body_of(obj)
    if body is not None:
        wanted.add(body.Name)
    found = []
    for o in ctx.active_doc().Objects:
        if not is_link(o) or not api.is_container(geo_parent(o)):
            continue
        try:
            t = o.getLinkedObject(True)
        except Exception:
            continue
        if t is not None and t.Name in wanted:
            found.append(o)
    if len(found) > 1:
        raise ToolError("%s is in assemblies %d times (%s): name the instance to fasten as 'object'"
                        % (obj.Name, len(found), ", ".join(sorted(o.Name for o in found))[:300]))
    return found[0] if found else obj


def _screws_in_document(ctx: FreeCADContext) -> List[Tuple[Any, Any, str]]:
    """(origin, axis, designation) of every visible screw (standard part or a link to one)."""
    App = ctx.App
    out = []
    for o in ctx.active_doc().Objects:
        if not getattr(o, "Visibility", True):
            continue
        spec = stored_spec(o) if (is_link(o) or getattr(o, PROPERTY, None)) else None
        if not spec or spec.get("type") not in pt.SCREWS + ["magnet", "heat_set_insert"]:
            continue
        try:
            pl = document_placement(o)
        except Exception:
            continue
        out.append((pl.Base, pl.Rotation.multVec(App.Vector(0, 0, 1)), spec.get("designation", "a screw")))
    return out


def _screw_on_axis(present, center, w) -> Optional[str]:
    """The designation of a screw (or insert, magnet) already on the hole's axis, if any."""
    for origin, axis, designation in present:
        if abs(axis.dot(w)) < 0.999:
            continue
        off = origin - center
        radial = off - w * off.dot(w)
        if radial.Length < 0.01 and abs(off.dot(w)) < 50.0:
            return designation
    return None


def _drilled(ctx: FreeCADContext, obj):
    """(object whose history holds the hole records, placement from the recorded document coordinates
    to where ``obj`` is now): a link maps its target's coordinates onto its own position."""
    App = ctx.App
    if is_link(obj):
        try:
            target = obj.getLinkedObject(True)
        except Exception:
            target = None
        if target is None or target is obj:
            raise ToolError("%s links to nothing" % obj.Name)
        return target, document_placement(obj).multiply(document_placement(target).inverse())
    return obj, App.Placement()
