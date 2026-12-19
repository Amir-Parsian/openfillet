"""The ``hole`` tool: clearance, tapped and plain holes, optionally counterbored or countersunk.

Sizes come from :mod:`standards`. Inside a PartDesign Body the tool creates a real
``PartDesign::Hole`` (thread, fit and head recorded in FreeCAD's own properties). For Part (CSG)
solids it cuts an equivalent revolved tool solid with ``Part::Cut``. Both record the design intent
as JSON in a ``CopilotHoles`` property, for drawings and BOMs.

:func:`resolve_spec` turns the tool arguments into concrete dimensions; it is pure Python so the
rules can be unit-tested without FreeCAD.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from . import standards
from .fc import FreeCADContext, add_to_frame, feature_frame, frame_placement, parse_subelements, r, rv
from .modeling_tools import _input_in, _label, _set_if, is_partdesign_feature, pd_base_feature
from .registry import Measured, ToolError, ToolRegistry, array, boolean, enum, num, string
from .sketch_tools import _support_prop
from .units import MM_PER_INCH, fmt_inch

KINDS = ["clearance", "tapped", "plain"]
HEADS = ["none", "counterbore", "countersink"]
DRILL_POINTS = ["flat", "angled"]
UNITS = ["mm", "in"]
LENGTH_ARGS = ("diameter", "depth", "head_diameter", "head_depth", "thread_depth")
INTENT_PROPERTY = "CopilotHoles"
PLANE_TOLERANCE = 0.05  # mm: how far a position may be off the face's plane (rounding)

# FreeCAD's names for the ISO 273 fits: 0.21 / 1.0 use Close/Standard/Wide, later releases Fine/Medium/Coarse.
_FIT_ENUMS = {"close": ["Close", "Fine"], "normal": ["Standard", "Medium", "Normal"], "loose": ["Wide", "Coarse", "Loose"]}


def _mm(x: float) -> str:
    return ("%.3f" % x).rstrip("0").rstrip(".")


@dataclass
class HoleSpec:
    kind: str
    size: Optional[str]  # standard size such as "M3" or "1/4-20 UNC", or None for a custom diameter
    fit: Optional[str]  # clearance holes with a standard size only
    drill: float  # diameter of the drilled (cylindrical) part
    drill_standard: Optional[str]
    head: str  # none / counterbore / countersink
    head_diameter: Optional[float] = None
    head_depth: Optional[float] = None  # counterbore depth, or the depth of the countersink cone
    countersink_angle: Optional[float] = None
    head_standard: Optional[str] = None
    through_all: bool = False
    depth: Optional[float] = None
    drill_point: str = "flat"
    model_thread: bool = False
    thread_depth: Optional[float] = None  # tapped blind holes: thread shorter than the drilled depth
    units: str = "mm"  # units the hole was given in (inch sizes and units='in' also report inches)
    drill_name: Optional[str] = None  # stock drill of an inch size, e.g. '#7' or 'F'

    @property
    def inch(self) -> bool:
        return self.units == "in" or (self.size is not None and standards.is_inch(self.size))

    @property
    def threaded(self) -> bool:
        return self.kind == "tapped"

    @property
    def outer_radius(self) -> float:
        return (self.head_diameter if self.head != "none" else self.drill) / 2.0

    @property
    def point_height(self) -> float:
        """Height of the drill point cone below the cylindrical part (0 for flat or through holes)."""
        if self.through_all or self.drill_point != "angled":
            return 0.0
        return self.drill / 2.0 / math.tan(math.radians(standards.DRILL_POINT_ANGLE / 2.0))

    def summary(self) -> Dict[str, Any]:
        """Compact description for the tool result and the CopilotHoles property."""
        out: Dict[str, Any] = {"kind": self.kind}
        out["size"] = self.size or "custom"
        if self.fit:
            out["fit"] = self.fit
        out["drill_diameter"] = r(self.drill)
        if self.drill_standard:
            out["drill_standard"] = self.drill_standard
        if self.drill_name:
            out["drill"] = self.drill_name
        if self.threaded and self.size:
            out["thread"] = {
                "designation": standards.thread_designation(self.size),
                "pitch": r(standards.pitch(self.size)),
                "modeled": self.model_thread,
            }
            tpi = standards.threads_per_inch(self.size)
            if tpi:
                out["thread"]["tpi"] = tpi
        if self.head != "none":
            head: Dict[str, Any] = {"type": self.head, "diameter": r(self.head_diameter or 0)}
            if self.head == "counterbore":
                head["depth"] = r(self.head_depth or 0)
            else:
                head["angle"] = r(self.countersink_angle or 0)
                head["depth"] = r(self.head_depth or 0)
            if self.head_standard:
                head["standard"] = self.head_standard
            out["head"] = head
        if self.through_all:
            out["depth"] = "through_all"
        else:
            out["depth"] = r(self.depth or 0)
            out["drill_point"] = self.drill_point
            if self.drill_point == "angled":
                out["drill_point_angle"] = standards.DRILL_POINT_ANGLE
        if self.thread_depth is not None:
            out["thread_depth"] = r(self.thread_depth)
        if self.inch:
            out["inch"] = self.inch_summary()
        out["callout"] = self.callout()
        return out

    def inch_summary(self) -> Dict[str, Any]:
        """The hole's dimensions in inches (3 decimals), for inch screws and holes given in inches."""
        def i(mm: Optional[float]) -> Optional[float]:
            return None if mm is None else round(mm / MM_PER_INCH, 4)

        out: Dict[str, Any] = {"drill_diameter": i(self.drill)}
        if self.through_all:
            out["depth"] = "through_all"
        else:
            out["depth"] = i(self.depth)
        if self.thread_depth is not None:
            out["thread_depth"] = i(self.thread_depth)
        if self.head != "none":
            out["head_diameter"] = i(self.head_diameter)
            out["head_depth"] = i(self.head_depth)
        return out

    def callout(self) -> str:
        """The drawing note for one hole, e.g. 'Ø3.4 THRU ⌴ Ø6.5 ↧3.3' or 'Ø.201 ↧.50, 1/4-20 UNC-2B ↧.38'."""
        from .drawing_geometry import hole_callout

        head = None
        if self.head != "none":
            head = {"kind": self.head, "diameter": self.head_diameter, "depth": self.head_depth,
                    "angle": self.countersink_angle}
        thread = None
        if self.threaded and self.size:
            thread = standards.thread_designation(self.size) if self.inch else standards.normalize_size(self.size)
        return hole_callout(1, self.drill, thread, self.through_all, self.depth, head, self.thread_depth, self.inch)


def _lengths(a: Dict[str, Any]) -> Dict[str, Any]:
    """``a`` with its length arguments in mm: plain numbers are in ``units``; strings with a unit ('0.5 in')
    were converted by the registry already (they arrive as :class:`Measured`)."""
    units = a.get("units") or "mm"
    if units not in UNITS:
        raise ToolError("unknown units %r; use mm or in" % units)
    if units == "mm":
        return a
    out = dict(a)
    for k in LENGTH_ARGS:
        v = out.get(k)
        if v is not None and not isinstance(v, Measured):
            out[k] = float(v) * MM_PER_INCH
    return out


def resolve_spec(a: Dict[str, Any]) -> HoleSpec:
    """Validate the size / kind / fit / head / depth arguments and look up the standard dimensions."""
    a = _lengths(a)
    units = a.get("units") or "mm"
    raw_size = a.get("size")
    size: Optional[str] = None
    if raw_size not in (None, "") and str(raw_size).strip().lower() != "custom":
        try:
            size = standards.normalize_size(raw_size)
        except ValueError as exc:
            raise ToolError("%s, or size='custom' with a diameter" % exc)
    kind = a.get("kind") or ("plain" if size is None else "clearance")
    if kind not in KINDS:
        raise ToolError("unknown kind %r; use one of %s" % (kind, ", ".join(KINDS)))
    diameter = a.get("diameter")

    fit: Optional[str] = None
    drill_standard: Optional[str] = None
    drill_name: Optional[str] = None
    inch = size is not None and standards.is_inch(size)
    if kind == "tapped":
        if size is None:
            raise ToolError("tapped holes need a standard size such as M5 or 1/4-20 UNC (custom thread sizes are "
                            "not supported)")
        drill = standards.tap_drill(size)
        drill_standard = standards.tap_drill_standard(size)
        drill_name = standards.tap_drill_name(size)
        if diameter is not None and abs(float(diameter) - drill) > 1e-6:
            raise ToolError(
                "%s %s tapped hole is drilled at %s (%s); diameter cannot change that. Use kind='plain' "
                "for a hole of your own diameter" % ("a" if inch else "an", size, _both(drill, inch), drill_standard)
            )
    elif kind == "plain" or size is None:
        if diameter is None:
            raise ToolError("give 'diameter' for a plain hole or size='custom', or give a standard size such as M4 "
                            "or #10-32")
        drill = float(diameter)
        if drill <= 0:
            raise ToolError("diameter must be positive")
    else:  # clearance hole for a screw
        fit = a.get("fit") or "normal"
        if fit not in standards.FITS:
            raise ToolError("unknown fit %r; use one of %s" % (fit, ", ".join(standards.FITS)))
        if not standards.has_clearance(size):
            raise ToolError("ASME B18.2.8 has no clearance hole for %s; use kind='plain' with a diameter" % size)
        drill = standards.clearance(size, fit)
        drill_standard = standards.clearance_standard(size, fit)
        drill_name = standards.clearance_drill_name(size, fit)
        if diameter is not None and abs(float(diameter) - drill) > 1e-6:
            raise ToolError(
                "the %s %s clearance hole is %s (%s); diameter cannot change that. Use fit (%s), or "
                "kind='plain' with your own diameter"
                % (size, fit, _both(drill, inch), drill_standard.rsplit(" ", 1)[0], _fits(size, inch))
            )

    if a.get("model_thread") and kind != "tapped":
        raise ToolError("model_thread only applies to kind='tapped'")

    through_all = bool(a.get("through_all"))
    depth: Optional[float] = None
    if not through_all:
        if a.get("depth") is None:
            raise ToolError("give a depth (mm) or set through_all=true")
        depth = float(a["depth"])
        if depth <= 0:
            raise ToolError("depth must be positive")
    drill_point = a.get("drill_point") or "flat"
    if drill_point not in DRILL_POINTS:
        raise ToolError("unknown drill_point %r; use flat or angled" % drill_point)
    if through_all:
        drill_point = "flat"

    thread_depth: Optional[float] = None
    if a.get("thread_depth") is not None:
        if kind != "tapped":
            raise ToolError("thread_depth only applies to kind='tapped'")
        if through_all:
            raise ToolError("thread_depth only applies to blind tapped holes; a through hole is threaded all the way")
        thread_depth = float(a["thread_depth"])
        if thread_depth <= 0:
            raise ToolError("thread_depth must be positive")
        if depth is not None and thread_depth > depth + 1e-9:
            raise ToolError("thread_depth (%s) cannot be more than the hole depth (%s)"
                            % (_both(thread_depth, inch or units == "in"), _both(depth, inch or units == "in")))

    spec = HoleSpec(kind=kind, size=size, fit=fit, drill=drill, drill_standard=drill_standard, head="none",
                    through_all=through_all, depth=depth, drill_point=drill_point,
                    model_thread=bool(a.get("model_thread")), thread_depth=thread_depth, units=units,
                    drill_name=drill_name)
    _resolve_head(spec, a)
    return spec


def _fits(size: str, inch: bool) -> str:
    """'close 3.2 / normal 3.4 / loose 3.6 mm', or for inch sizes 'close .266 / normal .281 / loose .297 in'."""
    values = [standards.clearance(size, f) for f in standards.FITS]
    if inch:
        return "%s in" % " / ".join("%s %s" % (f, fmt_inch(v / MM_PER_INCH, 3)) for f, v in zip(standards.FITS, values))
    return "%s mm" % " / ".join("%s %s" % (f, _mm(v)) for f, v in zip(standards.FITS, values))


def _both(mm: float, inch: bool) -> str:
    """'5.5 mm', or for inch holes '.201 in (5.105 mm)'."""
    if not inch:
        return "%s mm" % _mm(mm)
    return "%s in (%s mm)" % (fmt_inch(mm / MM_PER_INCH, 3), _mm(mm))


def _resolve_head(spec: HoleSpec, a: Dict[str, Any]) -> None:
    head = a.get("head") or "none"
    if head not in HEADS:
        raise ToolError("unknown head %r; use one of %s" % (head, ", ".join(HEADS)))
    hd, hdepth, angle = a.get("head_diameter"), a.get("head_depth"), a.get("countersink_angle")
    if head == "none":
        given = [n for n, v in (("head_diameter", hd), ("head_depth", hdepth), ("countersink_angle", angle)) if v is not None]
        if given:
            raise ToolError("%s needs head='counterbore' or head='countersink'" % ", ".join(given))
        return
    spec.head = head
    # The standard heads are for screws passing through the hole; a tapped hole has no screw head in it.
    use_table = spec.size is not None and spec.kind != "tapped"
    label = (standards.nominal_size(spec.size) if spec.size else None) or "a custom size"
    if head == "counterbore":
        if angle is not None:
            raise ToolError("countersink_angle only applies to head='countersink'")
        table = standards.counterbore(spec.size) if use_table else None
        if table is None and (hd is None or hdepth is None):
            why = "tapped holes" if spec.kind == "tapped" else label
            raise ToolError("there is no standard counterbore for %s; give head_diameter and head_depth" % why)
        spec.head_diameter = float(hd) if hd is not None else table[0]
        spec.head_depth = float(hdepth) if hdepth is not None else table[1]
        if table is not None and hd is None and hdepth is None:
            spec.head_standard = standards.counterbore_standard(spec.size)
        if spec.head_depth <= 0:
            raise ToolError("head_depth must be positive")
    else:
        if hdepth is not None:
            raise ToolError("head_depth does not apply to countersinks: their depth follows from head_diameter "
                            "and countersink_angle")
        table2 = standards.countersink(spec.size) if use_table else None
        if table2 is None and hd is None:
            why = "tapped holes" if spec.kind == "tapped" else label
            raise ToolError("there is no standard countersink for %s; give head_diameter (and countersink_angle, "
                            "default 90, 82 for inch sizes)" % why)
        spec.head_diameter = float(hd) if hd is not None else table2[0]
        default_angle = table2[1] if table2 is not None else (
            standards.INCH_COUNTERSINK_ANGLE if spec.inch else standards.COUNTERSINK_ANGLE)
        spec.countersink_angle = float(angle) if angle is not None else default_angle
        if not 0 < spec.countersink_angle < 180:
            raise ToolError("countersink_angle must be between 0 and 180 degrees")
        if table2 is not None and hd is None and angle is None:
            spec.head_standard = standards.countersink_standard(spec.size)
    if spec.head_diameter <= spec.drill:
        raise ToolError("head_diameter (%s) must be larger than the drill diameter (%s)"
                        % (_both(spec.head_diameter, spec.inch), _both(spec.drill, spec.inch)))
    if head == "countersink":
        half = math.radians(spec.countersink_angle / 2.0)
        spec.head_depth = (spec.head_diameter - spec.drill) / 2.0 / math.tan(half)
    if not spec.through_all and spec.depth is not None and spec.head_depth >= spec.depth:
        raise ToolError("the %s is %s deep, but the hole is only %s deep; increase depth or use through_all"
                        % (head, _both(spec.head_depth, spec.inch), _both(spec.depth, spec.inch)))


# --------------------------------------------------------------------------
# FreeCAD helpers
# --------------------------------------------------------------------------


def _pick_enum(obj, prop: str, candidates: Sequence[str], prefix: bool = False) -> Optional[str]:
    """Set an enumeration property to the first candidate this FreeCAD offers (checked with
    getEnumerationsOfProperty). With ``prefix``, 'M3' also matches 'M3x0.5'. Returns the value set."""
    if not hasattr(obj, prop):
        return None
    try:
        values = list(obj.getEnumerationsOfProperty(prop) or [])
    except Exception:
        values = []
    if not values:  # cannot list the values: try each candidate
        for c in candidates:
            try:
                setattr(obj, prop, c)
                return c
            except Exception:
                continue
        return None
    for c in candidates:
        for v in values:
            if v.lower() == c.lower() or (prefix and v.lower().startswith(c.lower() + "x")):
                setattr(obj, prop, v)
                return v
    return None


def _count_cylinders(shape, radius: float) -> int:
    n = 0
    for f in shape.Faces:
        s = f.Surface
        if type(s).__name__ == "Cylinder" and abs(s.Radius - radius) < 1e-6:
            n += 1
    return n


def _perpendicular(App, w):
    ref = App.Vector(1, 0, 0) if abs(w.x) < 0.9 else App.Vector(0, 1, 0)
    u = w.cross(ref)
    u.normalize()
    return u


def hole_solid(App, Part, center, w, spec: HoleSpec, length: float):
    """Solid removed by one hole: a revolved profile starting at ``center`` and going along ``w``."""
    u = _perpendicular(App, w)

    def P(radial: float, down: float):
        return center + u * radial + w * down

    rad = spec.drill / 2.0
    pts = [P(0, 0)]
    if spec.head == "counterbore":
        R = spec.head_diameter / 2.0
        pts += [P(R, 0), P(R, spec.head_depth), P(rad, spec.head_depth)]
    elif spec.head == "countersink":
        pts += [P(spec.head_diameter / 2.0, 0), P(rad, spec.head_depth)]
    else:
        pts += [P(rad, 0)]
    pts.append(P(rad, length))
    pts.append(P(0, length + spec.point_height))
    pts.append(pts[0])
    face = Part.Face(Part.makePolygon(pts))
    return face.revolve(center, w, 360)


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "hole",
        """
        Drill holes into a planar face: clearance holes for screws (close/normal/loose fit per ISO 273
        or, for inch screws, ASME B18.2.8), tapped holes (standard tap drill, cosmetic thread unless
        model_thread) or plain holes of any diameter, each optionally counterbored (socket head cap
        screw defaults: ISO 4762 / ASME B18.3) or countersunk (ISO 10642 90 deg / ASME B18.3 flat
        head 82 deg). Holes go along the face's inward normal; depth is measured from the face to the
        end of the cylindrical part (an angled drill point adds a 118 deg cone below). Inside a
        PartDesign Body this creates a PartDesign::Hole; for Part solids it cuts an equivalent solid.
        Use it instead of sketch + pocket for screw holes. Find the face and points on it with
        get_topology or measure. Sizes: metric M1.6 to M24 (coarse), fine metric as M10x1.25, and inch #0 to 1 in, UNC, UNF and
        UNEF ('1/4-20 UNC', '#10-32', '1/2-13'). Lengths are mm unless units='in' (positions are
        always document coordinates in mm); a value may also carry its unit, e.g. depth '0.5 in'.
        The result gives the drawing callout and, for inch holes, the sizes in inches.
        """,
        {
            "object": string("Body, PartDesign feature or Part solid to drill into."),
            "face": string("Planar face to drill into, e.g. Face6 (see get_topology)."),
            "positions": array(
                array({"type": "number"}, "Point [x, y, z]", minItems=3, maxItems=3),
                "Hole centers on the face, e.g. [[5, 5, 10], [55, 5, 10]], in the coordinates get_topology "
                "and measure report for 'object'. Within 0.05 mm of the face's plane.",
                minItems=1,
            ),
            "size": string("Screw size: metric M1.6 to M24 (e.g. 'M5'), inch #0 to 1 in as '1/4-20 UNC', "
                           "'#10-32 UNF', '1/2-13' or '3/8 UNF' (UNC if no pitch or series is given), or 'custom' "
                           "with 'diameter'."),
            "kind": enum("clearance (screw passes through; default with a size), tapped (threaded) or plain "
                         "(uses 'diameter'; default without a size).", KINDS),
            "fit": enum("Clearance fit per ISO 273 / ASME B18.2.8 (clearance holes only).", standards.FITS,
                        default="normal"),
            "diameter": num("Hole diameter for kind=plain or size=custom (mm, or inches with units='in').",
                            minimum=0),
            "depth": num("Hole depth from the face (mm, or inches with units='in'); ignored with through_all.",
                         minimum=0),
            "thread_depth": num("Tapped blind holes: thread depth, when shorter than the drilled depth (mm, or "
                                "inches with units='in').", minimum=0),
            "units": enum("Units of diameter, depth, thread_depth, head_diameter and head_depth: mm (default) or "
                          "in.", UNITS, default="mm"),
            "through_all": boolean("Drill through the whole part.", default=False),
            "head": enum("Counterbore or countersink for the screw head; dimensions default from the size.",
                         HEADS, default="none"),
            "head_diameter": num("Override: counterbore / countersink diameter at the face (mm, or in).", minimum=0),
            "head_depth": num("Override: counterbore depth (mm, or in).", minimum=0),
            "countersink_angle": num("Override: countersink included angle in degrees (default 90; 82 for inch "
                                     "sizes).", minimum=0),
            "model_thread": boolean("Tapped holes: model the real thread geometry (slow) instead of a cosmetic "
                                    "thread. PartDesign only.", default=False),
            "drill_point": enum("Bottom of blind holes: flat, or angled (118 deg drill point).", DRILL_POINTS,
                                default="flat"),
            "label": string("Label for the new feature."),
        },
        required=["object", "face", "positions"],
        mutates=True,
        category="modify",
    )
    def hole(ctx: FreeCADContext, a: Dict[str, Any]):
        spec = resolve_spec(a)
        obj = ctx.get_shape_obj(a["object"])
        if obj.TypeId.startswith("Sketcher::") or not obj.Shape.Solids:
            raise ToolError("%s is not a solid; give a Body or a solid object" % obj.Name)
        face_name = parse_subelements([a["face"]], "Face")[0]
        # Faces and positions in document coordinates, as get_topology and measure report them (also for
        # objects inside moved App::Part containers, assemblies and Bodies).
        shape = ctx.shape_of(obj)
        try:
            face = shape.getElement(face_name)
        except Exception:
            raise ToolError("%s has no %s (it has %d faces; see get_topology)" % (obj.Name, face_name, len(shape.Faces)))
        if type(face.Surface).__name__ != "Plane":
            raise ToolError("%s of %s is a %s; holes need a planar face" % (face_name, obj.Name, type(face.Surface).__name__))
        normal, points = _points_on_face(ctx, obj, face, face_name, a["positions"])
        notes: List[str] = []
        axis = normal * -1.0
        warnings = _breakout_warnings(face, face_name, points, spec)

        body, base = pd_base_feature(ctx, obj)
        if body is not None and (obj.TypeId == "PartDesign::Body" or is_partdesign_feature(obj)):
            out = _partdesign_hole(ctx, a, spec, obj, body, base, face_name, points, normal, warnings, notes)
        else:
            if spec.model_thread:
                raise ToolError("modeled threads need a PartDesign Body; %s is a Part solid. Leave model_thread "
                                "false (the thread is recorded as cosmetic) or drill into a Body" % obj.Name)
            ctx.check_not_replaced(obj)
            out = _part_hole(ctx, a, spec, obj, points, axis, warnings)

        intent = spec.summary()
        intent.update({"object": obj.Name, "face": face_name, "axis": rv(axis), "positions": [rv(p) for p in points]})
        _store_intent(out.pop("_feature"), intent)
        result: Dict[str, Any] = {"created": out.pop("created"), "workflow": out.pop("workflow"), "count": len(points)}
        result.update(spec.summary())
        result["axis"] = rv(axis)
        result["positions"] = [rv(p) for p in points]
        result.update(out)
        if notes:
            result["notes"] = notes
        if warnings:
            result["warnings"] = warnings
        return result


def _points_on_face(ctx: FreeCADContext, obj, face, face_name: str, positions: List[List[float]]):
    """Project the positions onto the face's plane and check they lie on the face.

    Projection only absorbs rounding: a point further than PLANE_TOLERANCE from the plane is refused,
    because it usually means a stale face name (they change after every feature) or a wrong face.
    """
    center = face.CenterOfMass
    u, v = face.Surface.parameter(center)
    normal = face.normalAt(u, v)
    normal.normalize()
    bb = face.BoundBox
    tol = max(1e-4, bb.DiagonalLength * 1e-7)
    span = "The face spans x %s..%s, y %s..%s, z %s..%s (bounding box)" % (
        _mm(bb.XMin), _mm(bb.XMax), _mm(bb.YMin), _mm(bb.YMax), _mm(bb.ZMin), _mm(bb.ZMax))
    points = []
    for i, pos in enumerate(positions, start=1):
        p = ctx.vec(pos)
        off = p.sub(center).dot(normal)
        if abs(off) > PLANE_TOLERANCE:
            raise ToolError(
                "position %d %s is %s mm from the plane of %s of %s (normal %s), so it is not on that face. %s. "
                "Face names change after every feature: look the face up again with get_topology and give points "
                "on it." % (i, rv(p, 3), _mm(abs(off)), face_name, obj.Name, rv(normal, 3), span)
            )
        q = p - normal * off
        if not face.isInside(q, tol, True):
            raise ToolError(
                "position %d %s is not on %s of %s. %s. Pick points on the face with get_topology or measure."
                % (i, rv(p, 3), face_name, obj.Name, span)
            )
        for j, other in enumerate(points, start=1):
            if (q - other).Length < tol:
                raise ToolError("positions %d and %d are the same point" % (j, i))
        points.append(q)
    return normal, points


def _breakout_warnings(face, face_name: str, points, spec: HoleSpec) -> List[str]:
    import Part  # type: ignore

    out = []
    R = spec.outer_radius
    what = "%s %s" % ("counterbore" if spec.head == "counterbore" else "countersink" if spec.head == "countersink" else "hole",
                      "(dia %s)" % _mm(2 * R))
    for i, p in enumerate(points, start=1):
        vert = Part.Vertex(p)
        try:
            d = min(vert.distToShape(w)[0] for w in face.Wires)
        except Exception:
            continue
        if d < R - 1e-6:
            out.append("hole %d: its %s reaches %s mm past the edge of %s" % (i, what, _mm(R - d), face_name))
    for i in range(len(points)):
        for j in range(i + 1, len(points)):
            if (points[i] - points[j]).Length < 2 * R - 1e-6:
                out.append("holes %d and %d overlap (centers %s mm apart, %s is %s mm)"
                           % (i + 1, j + 1, _mm((points[i] - points[j]).Length), what, _mm(2 * R)))
    return out


def _store_intent(feat, intent: Dict[str, Any]) -> None:
    if not hasattr(feat, INTENT_PROPERTY):
        feat.addProperty("App::PropertyString", INTENT_PROPERTY, "Copilot",
                         "Hole design intent recorded by OpenFillet (JSON)")
    setattr(feat, INTENT_PROPERTY, json.dumps(intent, separators=(",", ":")))


def _verify(before, after, spec: HoleSpec, n: int, warnings: List[str]) -> Dict[str, Any]:
    removed = before.Volume - after.Volume
    if removed <= max(1e-9, before.Volume * 1e-9):
        raise ToolError("the holes removed no material; check that the face belongs to the solid and the positions "
                        "are inside it")
    out: Dict[str, Any] = {"removed_volume": r(removed, 3)}
    if spec.model_thread:
        return out
    rad = spec.drill / 2.0
    new = _count_cylinders(after, rad) - _count_cylinders(before, rad)
    out["new_cylindrical_faces"] = new
    if new < n:
        warnings.append("expected %d new dia %s mm cylindrical faces but found %d: some holes may break out of the part "
                        "or merge" % (n, _mm(spec.drill), new))
    return out


def _partdesign_hole(ctx: FreeCADContext, a, spec: HoleSpec, obj, body, base, face_name, points, normal, warnings, notes):
    import Part  # type: ignore
    import Sketcher  # type: ignore

    App = ctx.App
    doc = ctx.active_doc()
    sk = body.newObject("Sketcher::SketchObject", "HoleSketch")
    setattr(sk, _support_prop(sk), (base, [face_name]))
    sk.MapMode = "FlatFace"
    doc.recompute()  # places the sketch on the face

    to_body = frame_placement(body).inverse()  # document -> Body coordinates
    inv = sk.Placement.inverse()
    rad = spec.drill / 2.0
    V = App.Vector
    for p in points:
        q = to_body.multVec(p)
        loc = inv.multVec(q)
        x = 0.0 if abs(loc.x) < 1e-9 else loc.x
        y = 0.0 if abs(loc.y) < 1e-9 else loc.y
        g = sk.addGeometry(Part.Circle(V(x, y, 0), V(0, 0, 1), rad), False)
        sk.addConstraint(Sketcher.Constraint("Diameter", g, spec.drill))
        sk.addConstraint(Sketcher.Constraint("DistanceX", -1, 1, g, 3, x))
        sk.addConstraint(Sketcher.Constraint("DistanceY", -1, 1, g, 3, y))
    doc.recompute()  # FreeCAD 1.0 needs the profile's shape before the hole's depth type can be set

    feat = body.newObject("PartDesign::Hole", "Hole")
    feat.Profile = sk
    _configure_pd_hole(feat, spec, notes)
    # The hole cuts against the sketch normal; make sure that is into the material.
    sk_normal = sk.Placement.Rotation.multVec(V(0, 0, 1))
    face_normal = to_body.Rotation.multVec(normal)
    if sk_normal.dot(face_normal) < 0:
        _set_if(feat, "Reversed", True)
    ctx.hide(sk)
    _label(feat, a.get("label"))
    doc.recompute()
    if feat.BaseFeature is None:
        raise ToolError("the new hole has no base feature in %s" % body.Name)
    out = {"created": ctx.describe(feat, detail=True), "workflow": "PartDesign", "sketch": sk.Name, "_feature": feat}
    out.update(_verify(feat.BaseFeature.Shape, feat.Shape, spec, len(points), warnings))
    return out


def _configure_pd_hole(feat, spec: HoleSpec, notes: List[str]) -> None:
    """Set PartDesign::Hole properties. Names and enumeration values differ between FreeCAD versions."""
    metric = spec.size is not None and spec.kind in ("clearance", "tapped")  # a standard size (metric or inch)
    if metric:
        thread_type, thread_size = standards.freecad_thread(spec.size)
        if not _pick_enum(feat, "ThreadType", [thread_type]) or not _pick_enum(feat, "ThreadSize", [thread_size],
                                                                              prefix=thread_type.startswith("ISO")):
            notes.append("this FreeCAD has no %s in its hole table, so the hole was made as a plain dia %s mm hole "
                         "(the %s intent is kept in %s)" % (spec.size, _mm(spec.drill), spec.kind, INTENT_PROPERTY))
            metric = False
    if metric:
        _set_if(feat, "Threaded", spec.threaded)
        if spec.threaded:
            _pick_enum(feat, "ThreadClass", [standards.thread_class(spec.size)])
            _set_if(feat, "ModelThread", spec.model_thread) or _set_if(feat, "ModelActualThread", spec.model_thread)
            _set_if(feat, "CosmeticThread", not spec.model_thread)
            if spec.thread_depth is not None and hasattr(feat, "ThreadDepth"):
                if _pick_enum(feat, "ThreadDepthType", ["Dimension"]):
                    feat.ThreadDepth = spec.thread_depth
                else:  # pragma: no cover - older FreeCAD
                    notes.append("this FreeCAD cannot limit the thread depth; it is recorded in %s" % INTENT_PROPERTY)
        else:
            _pick_enum(feat, "ThreadFit", _FIT_ENUMS[spec.fit or "normal"])
    else:
        _pick_enum(feat, "ThreadType", ["None"])
        _set_if(feat, "Threaded", False)
        feat.Diameter = spec.drill

    if spec.head == "counterbore":
        _pick_enum(feat, "HoleCutType", ["Counterbore"])
        feat.HoleCutDiameter = spec.head_diameter
        feat.HoleCutDepth = spec.head_depth
    elif spec.head == "countersink":
        _pick_enum(feat, "HoleCutType", ["Countersink"])
        feat.HoleCutDiameter = spec.head_diameter
        _set_if(feat, "HoleCutCountersinkAngle", spec.countersink_angle) or _set_if(feat, "CountersinkAngle", spec.countersink_angle)
    else:
        _pick_enum(feat, "HoleCutType", ["None"])

    if spec.through_all:
        _pick_enum(feat, "DepthType", ["ThroughAll"])
    else:
        _pick_enum(feat, "DepthType", ["Dimension"])
        feat.Depth = spec.depth
    _pick_enum(feat, "DrillPoint", ["Angled" if spec.drill_point == "angled" else "Flat"])
    _set_if(feat, "DrillPointAngle", standards.DRILL_POINT_ANGLE)
    _set_if(feat, "DrillForDepth", False)
    _set_if(feat, "Tapered", False)
    # Last: FreeCAD recomputes the diameter from its own tables when the thread, fit or hole cut changes (its
    # inch clearances are rounded to 0.1 mm). Keep the tool's tables authoritative.
    if metric and not spec.model_thread and abs(feat.Diameter.Value - spec.drill) > 1e-6:
        feat.Diameter = spec.drill


def _part_hole(ctx: FreeCADContext, a, spec: HoleSpec, target, points, axis, warnings):
    import Part  # type: ignore

    App = ctx.App
    doc = ctx.active_doc()
    if spec.through_all:
        length = target.Shape.BoundBox.DiagonalLength + 1.0
    else:
        length = spec.depth
    solids = [hole_solid(App, Part, p, axis, spec, length) for p in points]
    shape = solids[0] if len(solids) == 1 else solids[0].fuse(solids[1:])
    # The holes are in document coordinates; cut them where the target is, in its container.
    frame = feature_frame(target)
    shape.Placement = frame_placement(frame).inverse().multiply(shape.Placement)
    tools = doc.addObject("Part::Feature", "HoleTools")
    tools.Shape = shape
    add_to_frame(tools, frame)
    cut = doc.addObject("Part::Cut", "Holes")
    cut.Base, cut.Tool = _input_in(ctx, target, frame), tools
    add_to_frame(cut, frame)
    _set_if(cut, "Refine", True)
    ctx.hide(target, tools)
    _label(cut, a.get("label"))
    doc.recompute()
    out = {"created": ctx.describe(cut, detail=True), "workflow": "Part", "tool_shape": tools.Name, "_feature": cut}
    out.update(_verify(cut.Base.Shape, cut.Shape, spec, len(points), warnings))
    return out


def analytic_volume(spec: HoleSpec, length: Optional[float] = None) -> float:
    """Volume removed by one hole drilled ``length`` deep (default: spec.depth) into solid material."""
    L = spec.depth if length is None else length
    rad = spec.drill / 2.0
    v = math.pi * rad * rad * L
    if spec.head == "counterbore":
        R = spec.head_diameter / 2.0
        v += math.pi * (R * R - rad * rad) * spec.head_depth
    elif spec.head == "countersink":
        R, h = spec.head_diameter / 2.0, spec.head_depth
        v += math.pi * h / 3.0 * (R * R + R * rad + rad * rad) - math.pi * rad * rad * h
    v += math.pi * rad * rad * spec.point_height / 3.0
    return v
