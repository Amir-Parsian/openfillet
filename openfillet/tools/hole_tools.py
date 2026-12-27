"""The ``hole`` tool: clearance, tapped and plain holes, optionally counterbored or countersunk.

Sizes come from :mod:`standards`. Inside a PartDesign Body the tool creates a real
``PartDesign::Hole`` (thread, fit and head recorded in FreeCAD's own properties). For Part (CSG)
solids it cuts an equivalent revolved tool solid with ``Part::Cut``. Both record the design intent
as JSON in a ``CopilotHoles`` property, for drawings and BOMs.

Holes go into a planar face, or radially into the outside of a cylinder (a cross hole in a shaft or a
tube; one feature per drilling direction). Taper pipe threads (Rc, NPT) get a bore that narrows 1 in 16.
Modeled threads are cut with a helical sweep of the thread profile (:mod:`thread_geometry`): a
``PartDesign::SubtractiveHelix`` in a Body, a fused tool solid in the Part workflow.

:func:`resolve_spec` turns the tool arguments into concrete dimensions; it is pure Python so the
rules can be unit-tested without FreeCAD.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional, Sequence

from . import standards
from .fc import FreeCADContext, add_to_frame, feature_frame, frame_placement, parse_subelements, r, rv
from .modeling_tools import _input_in, _label, _set_if, is_partdesign_feature, pd_base_feature
from .registry import Measured, ToolError, ToolRegistry, array, boolean, enum, integer, num, object_schema, string
from .sketch_tools import _support_prop
from .units import MM_PER_INCH, fmt_inch

KINDS = ["clearance", "tapped", "plain"]
HEADS = ["none", "counterbore", "countersink", "spotface"]
DRILL_POINTS = ["flat", "angled"]
UNITS = ["mm", "in"]
LENGTH_ARGS = ("diameter", "depth", "head_diameter", "head_depth", "thread_depth", "thread_clearance")
INTENT_PROPERTY = "CopilotHoles"
PLANE_TOLERANCE = 0.05  # mm: how far a position may be off the face's plane (rounding)
CURVED_LEAD = 0.5  # mm: holes into a curved face start this far outside it (no tangent contact)
TAPER_ANGLE = math.degrees(math.atan(standards.PIPE_TAPER / 2.0))  # half angle of a 1:16 taper, 1.7899 deg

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
    taper: bool = False  # taper pipe thread (Rc, NPT): the bore narrows 1 in 16 from bore_diameter at the face
    bore_diameter: Optional[float] = None  # taper threads: bore diameter at the face (minor dia at the gauge plane)
    thread_clearance: float = 0.0  # modeled threads: radial clearance added to the thread (3D printing)
    left_hand: bool = False  # tapped holes: a left-hand thread
    thread_starts: int = 1  # tapped holes: number of starts (lead = starts x pitch)
    spotface: bool = False  # head is a shallow counterbore that only levels the seat (head stays "counterbore")
    tolerance: Optional[str] = None  # plain holes: ISO 286 hole tolerance class, e.g. "H7"

    @property
    def inch(self) -> bool:
        return self.units == "in" or (self.size is not None and standards.is_inch(self.size))

    @property
    def threaded(self) -> bool:
        return self.kind == "tapped"

    @property
    def top_diameter(self) -> float:
        """Diameter of the cylindrical (or tapered) part where it starts below the face or head."""
        return self.bore_diameter if self.taper and self.bore_diameter else self.drill

    def bore_diameter_at(self, depth: float) -> float:
        """Diameter of the bore ``depth`` below the face (taper threads narrow 1 in 16)."""
        if not self.taper:
            return self.drill
        return self.top_diameter - standards.PIPE_TAPER * depth

    def thread_geometry(self) -> Dict[str, float]:
        """Modeled internal thread: major / minor diameter and pitch of the thread that is cut."""
        prof = standards.thread_profile(self.size)
        c = self.thread_clearance
        major = prof.get("major_internal", prof["major"])
        return {"major_diameter": r(major + 2 * c), "minor_diameter": r(self.drill + 2 * c),
                "pitch": r(prof["pitch"])}

    @property
    def outer_radius(self) -> float:
        return (self.head_diameter if self.head != "none" else self.top_diameter) / 2.0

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
        if self.tolerance:
            out["tolerance"] = self.tolerance_summary()
        if self.threaded and self.size:
            out["thread"] = {
                "designation": standards.thread_designation(self.size, left_hand=self.left_hand,
                                                            starts=self.thread_starts),
                "pitch": r(standards.pitch(self.size)),
                "modeled": self.model_thread,
            }
            if self.left_hand:
                out["thread"]["left_hand"] = True
            if self.thread_starts > 1:
                out["thread"]["starts"] = self.thread_starts
                out["thread"]["lead"] = r(standards.thread_lead(self.size, self.thread_starts))
            tpi = standards.threads_per_inch(self.size)
            if tpi:
                out["thread"]["tpi"] = tpi
            family = standards.thread_family(self.size)
            if family not in ("metric", "unified"):
                out["thread"]["series"] = standards.thread_series(self.size)
            if self.model_thread:
                out["thread"].update(self.thread_geometry())
                out["thread"]["clearance"] = r(self.thread_clearance)
            if self.taper:
                out["thread"]["taper"] = "1:16"
                gauge = standards.gauge_length(self.size)
                if gauge:
                    out["thread"]["gauge_length"] = r(gauge)
                bore: Dict[str, Any] = {"diameter_at_face": r(self.top_diameter)}
                if not self.through_all and self.depth:
                    bore["diameter_at_depth"] = r(self.bore_diameter_at(self.depth))
                out["bore"] = bore
        if self.head != "none":
            head: Dict[str, Any] = {"type": "spotface" if self.spotface else self.head,
                                    "diameter": r(self.head_diameter or 0)}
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

    def tolerance_summary(self) -> Dict[str, Any]:
        """The ISO 286 limits of a toleranced plain hole and how it is usually made."""
        upper, lower = standards.fit_deviations(self.drill, self.tolerance)
        grade = standards.parse_fit(self.tolerance)[1]
        out: Dict[str, Any] = {"class": self.tolerance, "standard": "ISO 286", "upper_deviation": round(upper, 4),
                               "lower_deviation": round(lower, 4), "max_diameter": round(self.drill + upper, 4),
                               "min_diameter": round(self.drill + lower, 4)}
        if grade <= 6:
            out["process"] = "ream or bore, then hone or grind (IT%d)" % grade
        elif grade <= 8:
            out["process"] = "drill undersize and ream (IT%d), or bore" % grade
        else:
            out["process"] = "drill (IT%d is within a good drill's accuracy)" % grade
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
            head = {"kind": "spotface" if self.spotface else self.head, "diameter": self.head_diameter,
                    "depth": self.head_depth,
                    "angle": self.countersink_angle}
        thread = None
        if self.threaded and self.size:
            opts = {"left_hand": self.left_hand, "starts": self.thread_starts}
            thread = (standards.thread_designation(self.size, **opts) if self.inch
                      else standards.thread_label(self.size, **opts))
        return hole_callout(1, self.drill, thread, self.through_all, self.depth, head, self.thread_depth, self.inch,
                            self.tolerance)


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
            raw_size, lead_starts = standards.split_lead(raw_size)
            size = standards.normalize_size(raw_size)
        except ValueError as exc:
            raise ToolError("%s, or size='custom' with a diameter" % exc)
        if lead_starts is not None:
            if a.get("starts") not in (None, 1, lead_starts):
                raise ToolError("%s has %d starts, not %s" % (a.get("size"), lead_starts, a.get("starts")))
            a = dict(a, starts=lead_starts)
    pipe = size is not None and standards.is_pipe(size)
    lead_screw = size is not None and standards.is_lead_screw(size)
    kind = a.get("kind") or ("plain" if size is None else "tapped" if pipe or lead_screw else "clearance")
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
        if not standards.can_tap(size):
            base = size[1:]
            raise ToolError("%s is an external taper pipe thread (ISO 7-1 R); a tapped hole for it is Rc%s (taper) or "
                            "Rp%s (parallel). Put R threads on a pipe or fitting with the thread tool"
                            % (size, base, base))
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
        if pipe:
            raise ToolError("%s is a pipe thread; pipe threads have no clearance hole. Use kind='tapped' for a threaded "
                            "port, or kind='plain' with a diameter" % size)
        if lead_screw:
            raise ToolError("%s is a lead screw thread; it has no clearance hole. Use kind='tapped' for a nut thread, "
                            "or kind='plain' with a diameter" % size)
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
    taper = kind == "tapped" and size is not None and standards.is_taper(size)
    if taper and a.get("model_thread"):
        raise ToolError("%s is a taper pipe thread; modeled threads are parallel threads only. Leave model_thread "
                        "false: the hole gets a bore with the 1:16 taper and the thread is recorded" % size)
    clearance = a.get("thread_clearance")
    if clearance is not None:
        if not a.get("model_thread"):
            raise ToolError("thread_clearance only applies with model_thread=true")
        clearance = float(clearance)
        P = standards.pitch(size)
        if clearance < 0 or clearance > 0.4 * P + 1e-9:
            raise ToolError("thread_clearance must be between 0 and %s (0.4 x the %s pitch); 0.1 to 0.2 mm suits most "
                            "FDM printers" % (_both(0.4 * P, inch or units == "in"), size))

    left_hand = bool(a.get("left_hand"))
    starts = a.get("starts", 1) if a.get("starts") is not None else 1
    if (left_hand or starts != 1) and kind != "tapped":
        raise ToolError("left_hand and starts only apply to kind='tapped'")
    if kind == "tapped" and size is not None:
        try:
            standards.check_thread_options(size, left_hand, starts)
        except ValueError as exc:
            raise ToolError(str(exc))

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

    tolerance = a.get("tolerance")
    if tolerance not in (None, ""):
        if kind != "plain":
            raise ToolError("tolerance (an ISO 286 class such as H7) applies to plain holes; standard clearance and "
                            "tapped holes have their own tolerances (fit, thread class)")
        try:
            letters, grade = standards.parse_fit(str(tolerance))
            if not letters[0].isupper():
                raise ValueError("%s is a shaft class; holes take upper case classes such as H7, G7, K7, N7, P7"
                                 % tolerance)
            tolerance = "%s%d" % (letters, grade)
            standards.fit_deviations(drill, tolerance)
        except ValueError as exc:
            raise ToolError(str(exc))
    else:
        tolerance = None
    spec = HoleSpec(kind=kind, size=size, fit=fit, drill=drill, drill_standard=drill_standard, head="none",
                    through_all=through_all, depth=depth, drill_point=drill_point,
                    model_thread=bool(a.get("model_thread")), thread_depth=thread_depth, units=units,
                    drill_name=drill_name, thread_clearance=float(clearance or 0.0), left_hand=left_hand,
                    thread_starts=int(starts), tolerance=tolerance)
    if taper:
        spec.taper = True
        spec.bore_diameter = standards.taper_bore_diameter(size)
        if spec.drill_point != "flat":
            raise ToolError("taper pipe thread holes have a flat bottom here; leave drill_point flat")
    _resolve_head(spec, a)
    return spec


PATTERNS = ["bolt_circle", "grid"]


def _face_axes(normal: Sequence[float]):
    """(u, v) in the face's plane: u is the reference direction (+X, or +Y for faces facing X, or +Z for faces
    facing Y, as radial_positions uses), projected onto the plane; v = normal x u, so angles turn right-handed
    about the face's outward normal (counterclockwise looking at the face)."""
    n = _unit(normal)
    ax = max(range(3), key=lambda i: abs(n[i]))
    ref = [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)][{2: 0, 0: 1, 1: 2}[ax]]
    d = sum(a * b for a, b in zip(ref, n))
    u = _unit([a - d * b for a, b in zip(ref, n)])
    v = (n[1] * u[2] - n[2] * u[1], n[2] * u[0] - n[0] * u[2], n[0] * u[1] - n[1] * u[0])
    return u, v


def _unit(x: Sequence[float]):
    m = math.sqrt(sum(c * c for c in x))
    if m < 1e-12:
        raise ToolError("zero-length direction")
    return tuple(c / m for c in x)


def pattern_positions(pattern: Dict[str, Any], normal: Sequence[float], units: str = "mm") -> List[List[float]]:
    """Hole centres of a ``pattern`` on a face with outward ``normal``:

    * {type: bolt_circle, center: [x, y, z], radius or diameter, count, start_angle (deg, default 0)}: equally
      spaced on a circle, the first at start_angle from the face's reference direction (see :func:`_face_axes`);
      ``angle`` (deg) instead of an even spacing places them that far apart (a partial circle);
    * {type: grid, origin: [x, y, z] (the first hole), count: [n_u, n_v], spacing: [s_u, s_v] or a number,
      angle (deg, default 0)}: rows along the reference direction turned by angle.

    Centres and origins are document coordinates in mm; radius, diameter and spacing are in ``units``."""
    if not isinstance(pattern, dict):
        raise ToolError("pattern must be an object such as {type: bolt_circle, center: [x, y, z], radius: 40, count: 6}")
    kind = pattern.get("type")
    if kind not in PATTERNS:
        raise ToolError("pattern type must be one of %s" % ", ".join(PATTERNS))
    f = MM_PER_INCH if units == "in" else 1.0

    def length(v: Any, name: str) -> float:
        val = float(v) if isinstance(v, Measured) else float(v) * f
        if val <= 0:
            raise ToolError("pattern %s must be positive" % name)
        return val

    u, v = _face_axes(normal)
    if kind == "bolt_circle":
        c = pattern.get("center")
        if not (isinstance(c, (list, tuple)) and len(c) == 3):
            raise ToolError("a bolt_circle pattern needs center: [x, y, z] on the face")
        if pattern.get("radius") is not None:
            rad = length(pattern["radius"], "radius")
        elif pattern.get("diameter") is not None:
            rad = length(pattern["diameter"], "diameter") / 2.0
        else:
            raise ToolError("a bolt_circle pattern needs radius or diameter (the bolt circle's)")
        n = int(pattern.get("count") or 0)
        if n < 1 or n > 360:
            raise ToolError("a bolt_circle pattern needs count, 1 to 360")
        a0 = float(pattern.get("start_angle") or 0.0)
        step = float(pattern["angle"]) if pattern.get("angle") is not None else 360.0 / n
        out = []
        for k in range(n):
            t = math.radians(a0 + k * step)
            out.append([c[i] + rad * (math.cos(t) * u[i] + math.sin(t) * v[i]) for i in range(3)])
        return out
    o = pattern.get("origin")
    if not (isinstance(o, (list, tuple)) and len(o) == 3):
        raise ToolError("a grid pattern needs origin: [x, y, z], the first hole on the face")
    cnt = pattern.get("count")
    if not (isinstance(cnt, (list, tuple)) and len(cnt) == 2) or min(int(x) for x in cnt) < 1:
        raise ToolError("a grid pattern needs count: [holes along, rows], each 1 or more")
    nu, nv = int(cnt[0]), int(cnt[1])
    if nu * nv > 1000:
        raise ToolError("a grid pattern makes at most 1000 holes")
    sp = pattern.get("spacing")
    if sp is None:
        raise ToolError("a grid pattern needs spacing: [along, across] (or one number for both)")
    su, sv = (sp, sp) if not isinstance(sp, (list, tuple)) else (sp[0], sp[1] if len(sp) > 1 else sp[0])
    su = length(su, "spacing") if nu > 1 else 0.0
    sv = length(sv, "spacing") if nv > 1 else 0.0
    t = math.radians(float(pattern.get("angle") or 0.0))
    du = [math.cos(t) * u[i] + math.sin(t) * v[i] for i in range(3)]
    dv = [-math.sin(t) * u[i] + math.cos(t) * v[i] for i in range(3)]
    return [[o[i] + a * su * du[i] + b * sv * dv[i] for i in range(3)] for b in range(nv) for a in range(nu)]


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
            raise ToolError("%s needs head='counterbore', 'countersink' or 'spotface'" % ", ".join(given))
        return
    if head == "spotface":
        if angle is not None:
            raise ToolError("countersink_angle only applies to head='countersink'")
        table = standards.spotface(spec.size) if spec.size is not None else None
        if table is None and hd is None:
            raise ToolError("there is no standard spotface for %s; give head_diameter (head_depth defaults to %s mm)"
                            % (spec.size or "a custom size", _mm(standards.SPOTFACE_DEPTH)))
        spec.head, spec.spotface = "counterbore", True
        spec.head_diameter = float(hd) if hd is not None else table
        spec.head_depth = float(hdepth) if hdepth is not None else standards.SPOTFACE_DEPTH
        if hd is None:
            spec.head_standard = standards.SPOTFACE_STANDARD
        if spec.head_depth <= 0:
            raise ToolError("head_depth must be positive")
        _check_head_fits(spec, "spotface")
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
    if head == "countersink" and spec.head_diameter > spec.top_diameter:
        half = math.radians(spec.countersink_angle / 2.0)
        spec.head_depth = (spec.head_diameter - spec.top_diameter) / 2.0 / math.tan(half)
    _check_head_fits(spec, head)


def _check_head_fits(spec: HoleSpec, head: str) -> None:
    if spec.head_diameter <= spec.top_diameter:
        raise ToolError("head_diameter (%s) must be larger than the %s (%s)"
                        % (_both(spec.head_diameter, spec.inch), "bore at the face" if spec.taper else "drill diameter",
                           _both(spec.top_diameter, spec.inch)))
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


def _count_taper_cones(shape) -> int:
    """Conical faces with the 1:16 pipe taper."""
    n = 0
    for f in shape.Faces:
        s = f.Surface
        if type(s).__name__ == "Cone" and abs(abs(math.degrees(s.SemiAngle)) - TAPER_ANGLE) < 0.01:
            n += 1
    return n


def _perpendicular(App, w):
    ref = App.Vector(1, 0, 0) if abs(w.x) < 0.9 else App.Vector(0, 1, 0)
    u = w.cross(ref)
    u.normalize()
    return u


def hole_solid(App, Part, center, w, spec: HoleSpec, length: float, lead: float = 0.0):
    """Solid removed by one hole: a revolved profile starting at ``center`` and going along ``w``.

    ``lead`` > 0 starts the solid that far outside the face (holes into curved faces), at the full width of
    the head or the hole. Taper threads (spec.taper) narrow 1 in 16 below the face."""
    u = _perpendicular(App, w)

    def P(radial: float, down: float):
        return center + u * radial + w * down

    rad = spec.top_diameter / 2.0
    pts = [P(0, -lead)]
    if spec.head == "counterbore":
        R = spec.head_diameter / 2.0
        pts += [P(R, -lead), P(R, spec.head_depth), P(spec.bore_diameter_at(spec.head_depth) / 2.0, spec.head_depth)]
    elif spec.head == "countersink":
        R = spec.head_diameter / 2.0
        if lead:
            pts.append(P(R, -lead))
        pts += [P(R, 0), P(spec.bore_diameter_at(spec.head_depth) / 2.0, spec.head_depth)]
    else:
        if lead:
            pts.append(P(rad, -lead))
        if not lead or spec.taper:
            pts.append(P(rad, 0))
    pts.append(P(spec.bore_diameter_at(length) / 2.0, length))
    pts.append(P(0, length + spec.point_height))
    pts.append(pts[0])
    face = Part.Face(Part.makePolygon(pts))
    return face.revolve(center, w, 360)


def _thread_span(spec: HoleSpec, length: float):
    """(start, end) of a modeled internal thread below the face."""
    end = length
    if not spec.through_all:
        end = spec.thread_depth if spec.thread_depth is not None else spec.depth
    return 0.0, end


def _internal_thread_plan(spec: HoleSpec, length: float):
    """(profile points, lead, z0, height) of the helical ridge (one per start) that cuts a modeled internal
    thread."""
    from . import thread_geometry as tg

    prof = standards.thread_profile(spec.size)
    pts = tg.internal_cutter_profile(prof, spec.thread_clearance)
    start, end = _thread_span(spec, length)
    lead = prof["pitch"] * spec.thread_starts
    z0, height = tg.plan_sweep(pts, lead, start, end)
    if height < prof["pitch"]:
        raise ToolError("the thread is too short to model (%s deep, pitch %s); give a deeper hole or thread_depth"
                        % (_both(end, spec.inch), _both(prof["pitch"], spec.inch)))
    return pts, lead, z0, height


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "hole",
        """
        Drill holes into a planar face, or radially into the outside of a cylinder (cross holes in shafts and
        tubes): clearance holes for screws (close/normal/loose fit per ISO 273 or, for inch screws, ASME
        B18.2.8), tapped holes (standard tap drill, cosmetic thread unless model_thread) or plain holes of
        any diameter, each optionally counterbored (socket head cap screw defaults: ISO 4762 / ASME B18.3)
        or countersunk (ISO 10642 90 deg / ASME B18.3 flat head 82 deg). Holes go along the face's inward
        normal (towards the axis on a cylinder); depth is measured from the face to the end of the
        cylindrical part (an angled drill point adds a 118 deg cone below). Inside a PartDesign Body this
        creates a PartDesign::Hole; for Part solids it cuts an equivalent solid. Use it instead of sketch +
        pocket for screw holes. Find the face and points on it with get_topology or measure. Sizes: metric
        M1.6 to M24 coarse and fine ('M8x1', 'M12x1.5'), inch #0 to 2 in, UNC, UNF, UNEF and 8-UN
        ('1/4-20 UNC', '#10-32', '1 1/4-7'), and tapped pipe threads 'G1/4' / 'Rp1/2' (parallel), 'Rc1/2'
        and '1/4 NPT' (taper: the bore narrows 1:16), and lead screw nut threads 'Tr16x4', 'Tr8x8(P2)' (ISO
        2904 trapezoidal; bored to D1) and '1/2-10 ACME'. model_thread cuts the real helical thread (both
        workflows; thread_clearance loosens it for 3D printing). Lengths are mm unless units='in'
        (positions are always document coordinates in mm); a value may also carry its unit, e.g. depth
        '0.5 in'. The result gives the drawing callout and, for inch holes, the sizes in inches.
        """,
        {
            "object": string("Body, PartDesign feature or Part solid to drill into."),
            "face": string("Planar face, or cylindrical face (outside of a shaft or tube), to drill into, e.g. Face6 "
                           "(see get_topology)."),
            "positions": array(
                array({"type": "number"}, "Point [x, y, z]", minItems=3, maxItems=3),
                "Hole centers on the face, e.g. [[5, 5, 10], [55, 5, 10]], in the coordinates get_topology "
                "and measure report for 'object'. Within 0.05 mm of the face's plane (or cylinder surface).",
                minItems=1,
            ),
            "radial_positions": array(
                array({"type": "number"}, "[axial, angle]", minItems=2, maxItems=2),
                "Cylindrical faces only, instead of positions: [axial distance from the face's lower end along "
                "its axis (mm, or in with units='in'), angle in degrees around the axis], e.g. [[10, 0], "
                "[10, 90]]. Angle 0 points along +X (axis Z), +Y (axis X) or +Z (axis Y); 90 is a right-handed "
                "quarter turn about the axis.",
                minItems=1,
            ),
            "pattern": dict(object_schema(
                {"type": enum("bolt_circle or grid.", PATTERNS),
                 "center": array({"type": "number"}, "bolt_circle: centre [x, y, z] on the face.", minItems=3,
                                 maxItems=3),
                 "radius": num("bolt_circle: radius (mm, or in with units='in').", minimum=0),
                 "diameter": num("bolt_circle: bolt circle diameter, instead of radius.", minimum=0),
                 "count": {"description": "bolt_circle: number of holes; grid: [holes along, rows]."},
                 "start_angle": num("bolt_circle: angle of the first hole, degrees from the face's reference "
                                    "direction (as radial_positions), counterclockwise looking at the face."),
                 "angle": num("bolt_circle: spacing in degrees (a partial circle; default 360/count); grid: "
                              "rotation of the rows in degrees."),
                 "origin": array({"type": "number"}, "grid: the first hole [x, y, z] on the face.", minItems=3,
                                 maxItems=3),
                 "spacing": {"description": "grid: [along, across] (mm, or in) or one number for both."}},
                ["type"]),
                description="Planar faces, instead of positions: a bolt circle or a rectangular grid of holes."),
            "size": string("Screw size: metric M1.6 to M24 (e.g. 'M5') or fine 'M8x1', inch #0 to 2 in as "
                           "'1/4-20 UNC', '#10-32 UNF', '1/2-13', '1 1/4-7' or '3/8 UNF' (UNC if no pitch or series "
                           "is given), pipe threads 'G1/4', 'Rp1/2', 'Rc1/2', '1/4 NPT' and lead screw threads "
                           "'Tr16x4', 'Tr8x8(P2)', '1/2-10 ACME' (tapped holes), or "
                           "'custom' with 'diameter'."),
            "kind": enum("clearance (screw passes through; default with a screw size), tapped (threaded; default "
                         "with a pipe thread) or plain (uses 'diameter'; default without a size).", KINDS),
            "fit": enum("Clearance fit per ISO 273 / ASME B18.2.8 (clearance holes only).", standards.FITS,
                        default="normal"),
            "diameter": num("Hole diameter for kind=plain or size=custom (mm, or inches with units='in').",
                            minimum=0),
            "tolerance": string("Plain holes: ISO 286 hole tolerance class, e.g. 'H7' for a dowel pin or bearing seat; "
                                "the limits go in the result and the callout ('Ø6 H7')."),
            "depth": num("Hole depth from the face (mm, or inches with units='in'); ignored with through_all.",
                         minimum=0),
            "thread_depth": num("Tapped blind holes: thread depth, when shorter than the drilled depth (mm, or "
                                "inches with units='in').", minimum=0),
            "units": enum("Units of diameter, depth, thread_depth, head_diameter, head_depth, thread_clearance and "
                          "the axial radial_positions: mm (default) or in.", UNITS, default="mm"),
            "through_all": boolean("Drill through the whole part.", default=False),
            "head": enum("Counterbore or countersink for the screw head, or spotface (a shallow seat, default 0.5 "
                         "mm deep, for a washer under a hex head on a rough surface); dimensions default from the "
                         "size.", HEADS, default="none"),
            "head_diameter": num("Override: counterbore / countersink diameter at the face (mm, or in).", minimum=0),
            "head_depth": num("Override: counterbore depth (mm, or in).", minimum=0),
            "countersink_angle": num("Override: countersink included angle in degrees (default 90; 82 for inch "
                                     "sizes).", minimum=0),
            "model_thread": boolean("Tapped holes: cut the real helical thread instead of a cosmetic one (slower; "
                                    "for 3D printing). Parallel threads only.", default=False),
            "thread_clearance": num("Modeled threads: radial clearance added to the thread, e.g. 0.15 mm for FDM "
                                    "printing (default 0).", minimum=0),
            "left_hand": boolean("Tapped holes: left-hand thread.", default=False),
            "starts": integer("Tapped holes: thread starts, 1 to 4 (metric, Unified, Tr, ACME).", minimum=1, maximum=4,
                              default=1),
            "drill_point": enum("Bottom of blind holes: flat, or angled (118 deg drill point).", DRILL_POINTS,
                                default="flat"),
            "label": string("Label for the new feature."),
        },
        required=["object", "face"],
        mutates=True,
        category="modify",
    )
    def hole(ctx: FreeCADContext, a: Dict[str, Any]):
        spec = resolve_spec(a)
        if spec.taper and spec.through_all:
            raise ToolError("taper pipe threads need a depth (the standard thread length of %s is %s); for a hole "
                            "through a wall give the wall thickness as depth"
                            % (spec.size, _both(standards.thread_length(spec.size), spec.inch)))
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
        surface = type(face.Surface).__name__
        if a.get("positions") and a.get("radial_positions"):
            raise ToolError("give positions or radial_positions, not both")
        cyl = None
        if surface == "Plane":
            if a.get("radial_positions"):
                raise ToolError("radial_positions are for cylindrical faces; %s of %s is planar: give positions "
                                "[[x, y, z], ...] on it" % (face_name, obj.Name))
            if a.get("pattern"):
                if a.get("positions"):
                    raise ToolError("give positions or pattern, not both")
                cu, cv = face.Surface.parameter(face.CenterOfMass)
                n = face.normalAt(cu, cv)
                a = dict(a, positions=pattern_positions(a["pattern"], (n.x, n.y, n.z), a.get("units") or "mm"))
            if not a.get("positions"):
                raise ToolError("give positions (the hole centers [[x, y, z], ...]) or a pattern on %s" % face_name)
            normal, points = _points_on_face(ctx, obj, face, face_name, a["positions"])
            groups = [(normal, points)]
        elif surface == "Cylinder":
            if a.get("pattern"):
                raise ToolError("pattern is for planar faces; on a cylinder give radial_positions")
            cyl = _cylinder_info(ctx, obj, face, face_name)
            groups = _points_on_cylinder(ctx, obj, face, face_name, cyl, a, spec)
        else:
            raise ToolError("%s of %s is a %s; holes need a planar face or the outside of a cylinder"
                            % (face_name, obj.Name, surface))
        notes: List[str] = []
        points_all = [p for _n, pts in groups for p in pts]
        warnings = _breakout_warnings(face, face_name, points_all, spec, cyl)

        body, base = pd_base_feature(ctx, obj)
        outs = []
        if body is not None and (obj.TypeId == "PartDesign::Body" or is_partdesign_feature(obj)):
            for normal, points in groups:
                out = _partdesign_hole(ctx, a, spec, obj, body, base, face_name, points, normal, warnings, notes,
                                       curved=cyl is not None)
                outs.append((normal, points, out))
                base = body.Tip
        else:
            ctx.check_not_replaced(obj)
            target = obj
            for normal, points in groups:
                out = _part_hole(ctx, a, spec, target, points, normal * -1.0, warnings, curved=cyl is not None)
                outs.append((normal, points, out))
                target = out["_feature"]

        for normal, points, out in outs:
            intent = spec.summary()
            intent.update({"object": obj.Name, "face": face_name, "axis": rv(normal * -1.0),
                           "positions": [rv(p) for p in points]})
            if cyl is not None:
                intent["surface"] = "cylinder"
                intent["radial_positions"] = [cyl["radial"](p) for p in points]
            for feat in out.pop("_features"):
                _store_intent(feat, intent)
            out.pop("_feature")
        last = outs[-1][2]
        names = [o["created"]["name"] for _n, _p, o in outs]
        result: Dict[str, Any] = {"created": last.pop("created"), "workflow": last.pop("workflow"),
                                  "count": len(points_all)}
        result.update(spec.summary())
        result["axis"] = rv(outs[0][0] * -1.0)
        if len(outs) > 1:
            result["axes"] = [rv(n * -1.0) for n, _p, _o in outs]
            result["features"] = names
        result["positions"] = [rv(p) for p in points_all]
        if cyl is not None:
            result["radial_positions"] = [cyl["radial"](p) for p in points_all]
            result["cylinder"] = {"diameter": r(2 * cyl["radius"]), "axis": rv(cyl["axis"]),
                                  "length": r(cyl["t1"] - cyl["t0"])}
        for key in ("removed_volume", "new_cylindrical_faces"):
            values = [o[key] for _n, _p, o in outs if key in o]
            if values:
                result[key] = r(sum(values), 3) if key == "removed_volume" else sum(values)
        for key, value in last.items():
            if key not in result and key not in ("removed_volume", "new_cylindrical_faces"):
                result[key] = value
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


def _cylinder_info(ctx: FreeCADContext, obj, face, face_name: str, allow_inside: bool = False) -> Dict[str, Any]:
    """Axis (canonical sign), a point on it, radius, axial extent and the angle reference of a cylindrical face,
    plus functions between (axial, angle) and points. Refuses the inside of a bore unless ``allow_inside``
    ('inside' tells which it is)."""
    App = ctx.App
    surf = face.Surface
    axis = App.Vector(surf.Axis)
    axis.normalize()
    for c in (axis.x, axis.y, axis.z):  # first clearly non-zero component positive, as drawings report it
        if abs(c) > 1e-6:
            if c < 0:
                axis = axis * -1.0
            break
    c0 = App.Vector(surf.Center)
    R = surf.Radius
    u0, u1, v0, v1 = face.ParameterRange
    um, vm = (u0 + u1) / 2.0, (v0 + v1) / 2.0
    pm, nm = face.valueAt(um, vm), face.normalAt(um, vm)
    rel = pm - c0
    radial = rel - axis * rel.dot(axis)
    inside = nm.dot(radial) <= 0
    if inside and not allow_inside:
        raise ToolError("%s of %s is the inside of a bore (dia %s); holes go into the outside of a cylinder (a shaft "
                        "or tube) or into a planar face" % (face_name, obj.Name, _mm(2 * R)))
    ts = []
    for e in face.Edges:
        for q in e.discretize(24):
            ts.append((q - c0).dot(axis))
    t0, t1 = min(ts), max(ts)
    if abs(axis.z) > 0.9:
        ref = App.Vector(1, 0, 0)
    elif abs(axis.x) > 0.9:
        ref = App.Vector(0, 1, 0)
    elif abs(axis.y) > 0.9:
        ref = App.Vector(0, 0, 1)
    else:
        ref = App.Vector(1, 0, 0) if abs(axis.x) < 0.9 else App.Vector(0, 1, 0)
    e1 = ref - axis * ref.dot(axis)
    e1.normalize()
    e2 = axis.cross(e1)

    def direction(angle: float):
        a = math.radians(angle)
        return e1 * math.cos(a) + e2 * math.sin(a)

    def point(axial: float, angle: float):
        return c0 + axis * (t0 + axial) + direction(angle) * R

    def radial_of(p) -> List[float]:
        rel = p - c0
        t = rel.dot(axis)
        d = rel - axis * t
        ang = math.degrees(math.atan2(d.dot(e2), d.dot(e1)))
        ang = 0.0 if abs(ang) < 1e-9 else ang % 360.0
        return [r(t - t0), r(ang, 3)]

    return {"axis": axis, "center": c0, "radius": R, "t0": t0, "t1": t1, "direction": direction, "point": point,
            "radial": radial_of, "inside": inside}


def _points_on_cylinder(ctx: FreeCADContext, obj, face, face_name: str, cyl: Dict[str, Any], a: Dict[str, Any],
                        spec: HoleSpec):
    """Hole entry points on the outside of a cylindrical face, grouped by drilling direction:
    [(outward normal, [points])]."""
    App = ctx.App
    R, axis, c0 = cyl["radius"], cyl["axis"], cyl["center"]
    length = cyl["t1"] - cyl["t0"]
    tol = max(1e-4, face.BoundBox.DiagonalLength * 1e-7)
    span = ("%s of %s is a dia %s cylinder, axis %s, %s long (axial 0 at %s)"
            % (face_name, obj.Name, _mm(2 * R), rv(axis, 3), _mm(length), rv(c0 + axis * cyl["t0"], 3)))
    points = []
    if a.get("radial_positions"):
        scale = MM_PER_INCH if (a.get("units") or "mm") == "in" else 1.0
        for i, (axial, angle) in enumerate(a["radial_positions"], start=1):
            axial = float(axial) * scale
            if axial < -1e-6 or axial > length + 1e-6:
                raise ToolError("radial position %d: axial %s mm is off the cylinder; %s"
                                % (i, _mm(axial), span))
            points.append((i, cyl["point"](axial, float(angle))))
    elif a.get("positions"):
        for i, pos in enumerate(a["positions"], start=1):
            p = ctx.vec(pos)
            rel = p - c0
            d = rel - axis * rel.dot(axis)
            if abs(d.Length - R) > PLANE_TOLERANCE or d.Length < 1e-9:
                raise ToolError("position %d %s is %s mm from the surface of %s, so it is not on that face. Use "
                                "radial_positions [[axial, angle]] for a cylinder, or look the face up again with "
                                "get_topology." % (i, rv(p, 3), _mm(abs(d.Length - R)), span))
            d.normalize()
            points.append((i, c0 + axis * rel.dot(axis) + d * R))
    else:
        raise ToolError("give radial_positions [[axial, angle], ...] (or points on the surface as positions) for "
                        "holes into the cylindrical %s" % face_name)
    if 2 * spec.outer_radius >= 2 * R - 1e-6:
        raise ToolError("a dia %s hole does not fit across the dia %s cylinder %s"
                        % (_mm(2 * spec.outer_radius), _mm(2 * R), face_name))
    groups: List[Any] = []
    seen: List[Any] = []
    for i, q in points:
        if not face.isInside(q, tol, True):
            raise ToolError("position %d %s is not on %s (that part of the cylinder is cut away); %s"
                            % (i, rv(q, 3), face_name, span))
        for j, other in seen:
            if (q - other).Length < tol:
                raise ToolError("positions %d and %d are the same point" % (j, i))
        seen.append((i, q))
        rel = q - c0
        n = rel - axis * rel.dot(axis)
        n.normalize()
        for g in groups:
            if (g[0] - n).Length < 1e-6:
                g[1].append(q)
                break
        else:
            groups.append((App.Vector(n), [q]))
    return groups


def _breakout_warnings(face, face_name: str, points, spec: HoleSpec, cyl: Optional[Dict[str, Any]] = None) -> List[str]:
    import Part  # type: ignore

    out = []
    R = spec.outer_radius
    what = "%s %s" % ("counterbore" if spec.head == "counterbore" else "countersink" if spec.head == "countersink" else "hole",
                      "(dia %s)" % _mm(2 * R))
    for i, p in enumerate(points, start=1):
        if cyl is not None:  # a cylinder: only its ends are edges a hole can run over (not the seam)
            t = (p - cyl["center"]).dot(cyl["axis"])
            d = min(t - cyl["t0"], cyl["t1"] - t)
        else:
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
        if not after.isValid():
            raise ToolError("the modeled thread made an invalid solid; try a cosmetic thread (model_thread false) or "
                            "a different thread_depth")
        return out
    if spec.taper:
        new = _count_taper_cones(after) - _count_taper_cones(before)
        out["new_taper_faces"] = new
        if new < n:
            warnings.append("expected %d new 1:16 taper faces but found %d: some holes may break out of the part or "
                            "merge" % (n, new))
        return out
    rad = spec.drill / 2.0
    new = _count_cylinders(after, rad) - _count_cylinders(before, rad)
    out["new_cylindrical_faces"] = new
    if new < n:
        warnings.append("expected %d new dia %s mm cylindrical faces but found %d: some holes may break out of the part "
                        "or merge" % (n, _mm(spec.drill), new))
    return out


def _lifted(spec: HoleSpec, lead: float) -> HoleSpec:
    """The spec of a PartDesign hole whose sketch is ``lead`` outside the face: depths grow by lead, a countersink
    and a taper bore start wider."""
    if not lead:
        return spec
    out = replace(spec)
    if out.depth is not None:
        out.depth = spec.depth + lead
    if out.thread_depth is not None:
        out.thread_depth = spec.thread_depth + lead
    if spec.head == "counterbore":
        out.head_depth = spec.head_depth + lead
    elif spec.head == "countersink":
        half = math.radians(spec.countersink_angle / 2.0)
        out.head_diameter = spec.head_diameter + 2 * lead * math.tan(half)
        out.head_depth = spec.head_depth + lead
    if spec.taper:
        out.bore_diameter = spec.top_diameter + standards.PIPE_TAPER * lead
    return out


def _placement_from_axes(App, origin, x, y):
    """Placement whose local X and Y axes are ``x`` and ``y`` (unit, perpendicular) at ``origin``."""
    z = x.cross(y)
    m = App.Matrix(x.x, y.x, z.x, 0, x.y, y.y, z.y, 0, x.z, y.z, z.z, 0, 0, 0, 0, 1)
    pl = App.Placement(m)
    pl.Base = origin
    return pl


def _partdesign_hole(ctx: FreeCADContext, a, spec: HoleSpec, obj, body, base, face_name, points, normal, warnings, notes,
                     curved: bool = False):
    import Part  # type: ignore
    import Sketcher  # type: ignore

    App = ctx.App
    doc = ctx.active_doc()
    sk = body.newObject("Sketcher::SketchObject", "HoleSketch")
    to_body = frame_placement(body).inverse()  # document -> Body coordinates
    lead = CURVED_LEAD if curved else 0.0
    if curved:
        # a sketch on the plane tangent to the cylinder along the holes, lead outside it; the sketch X axis runs
        # along the cylinder (all holes of one direction lie on that line)
        _pick_enum(sk, "MapMode", ["Deactivated"])
        n_body = to_body.Rotation.multVec(normal)
        if len(points) > 1:
            xdir = to_body.Rotation.multVec(points[-1] - points[0])
            xdir.normalize()
        else:
            xdir = _perpendicular(App, n_body)
        ydir = n_body.cross(xdir)
        sk.Placement = _placement_from_axes(App, to_body.multVec(points[0] + normal * lead), xdir, ydir)
    else:
        setattr(sk, _support_prop(sk), (base, [face_name]))
        sk.MapMode = "FlatFace"
    doc.recompute()  # places the sketch on the face

    pd_spec = _lifted(spec, lead)
    inv = sk.Placement.inverse()
    rad = spec.drill / 2.0
    V = App.Vector
    for p in points:
        q = to_body.multVec(p + normal * lead)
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
    native = _configure_pd_hole(feat, pd_spec, notes)
    # The hole cuts against the sketch normal; make sure that is into the material.
    sk_normal = sk.Placement.Rotation.multVec(V(0, 0, 1))
    face_normal = to_body.Rotation.multVec(normal)
    if sk_normal.dot(face_normal) < 0:
        _set_if(feat, "Reversed", True)
    ctx.hide(sk)
    doc.recompute()
    if feat.BaseFeature is None:
        raise ToolError("the new hole has no base feature in %s" % body.Name)
    if spec.taper:
        _make_taper(ctx, feat, pd_spec, spec, len(points), native, warnings)
    features = [feat]
    last = feat
    if spec.model_thread:
        length = (feat.BaseFeature.Shape.BoundBox.DiagonalLength + 1.0) if spec.through_all else None
        for p in points:
            helices = _pd_thread_helices(ctx, body, spec, p, normal * -1.0, length)
            features.extend(helices)
            last = helices[-1]
    _label(last, a.get("label"))
    doc.recompute()
    out = {"created": ctx.describe(last, detail=True), "workflow": "PartDesign", "sketch": sk.Name, "_feature": last,
           "_features": [feat]}
    if len(features) > 1:
        out["hole_feature"] = feat.Name
        out["thread_features"] = [f.Name for f in features[1:]]
    out.update(_verify(feat.BaseFeature.Shape, last.Shape, spec, len(points), warnings))
    return out


def _make_taper(ctx: FreeCADContext, feat, pd_spec: HoleSpec, spec: HoleSpec, n: int, native: bool,
                warnings: List[str]) -> None:
    """Make the PartDesign::Hole a 1:16 taper bore. FreeCAD's TaperedAngle convention and its own pipe thread
    tables differ between releases, so each way is checked against the expected cone and volume."""
    doc = ctx.active_doc()
    expected = n * analytic_volume(spec)

    def ok() -> bool:
        if feat.Shape.isNull() or feat.BaseFeature is None:
            return False
        if _count_taper_cones(feat.Shape) - _count_taper_cones(feat.BaseFeature.Shape) < 1:
            return False
        removed = feat.BaseFeature.Shape.Volume - feat.Shape.Volume
        return bool(warnings) or abs(removed - expected) <= 0.01 * expected

    attempts = []
    if native:
        attempts.append(("native", None))
    attempts += [("plain", 90.0 - TAPER_ANGLE), ("plain", 90.0 + TAPER_ANGLE)]
    for how, angle in attempts:
        if how == "plain":
            _pick_enum(feat, "ThreadType", ["None"])
            _set_if(feat, "Threaded", False)
            feat.Diameter = pd_spec.top_diameter
        if angle is not None or not getattr(feat, "Tapered", False):
            _set_if(feat, "Tapered", True)
            _set_if(feat, "TaperedAngle", angle if angle is not None else 90.0 - TAPER_ANGLE)
        doc.recompute()
        if ok():
            return
    raise ToolError("this FreeCAD could not make the 1:16 taper bore of %s with a PartDesign Hole; drill it into a "
                    "Part solid instead" % spec.size)


def _pd_thread_helices(ctx: FreeCADContext, body, spec: HoleSpec, point, w, through_length: Optional[float]):
    """PartDesign::SubtractiveHelix features (one per start) that cut the modeled internal thread of the hole at
    ``point`` (document coordinates), drilled along ``w``."""
    length = through_length if through_length is not None else spec.depth
    pts, lead, z0, height = _internal_thread_plan(spec, length)
    return pd_helices(ctx, body, point, w, pts, lead, z0, height, spec.thread_starts, spec.left_hand)


def pd_helices(ctx: FreeCADContext, body, point, w, pts, lead: float, z0: float, height: float, starts: int = 1,
               left_hand: bool = False, label: Optional[str] = None) -> List[Any]:
    """One PartDesign::SubtractiveHelix of the profile ``pts`` per start, each in a sketch through the axis turned
    by 360/starts degrees; every one is checked (:func:`_check_helix`)."""
    from . import thread_geometry as tg

    doc = ctx.active_doc()
    out = []
    for k, phase in enumerate(tg.start_phases(starts)):
        sk = _pd_profile_sketch(ctx, body, point, w, pts, z0, "ThreadSketch", phase)
        helix = body.newObject("PartDesign::SubtractiveHelix", "Thread")
        helix.Profile = sk
        helix.ReferenceAxis = (sk, ["V_Axis"])
        _pick_enum(helix, "Mode", ["pitch-height-angle"])
        helix.Pitch = lead
        helix.Height = height
        _set_if(helix, "Angle", 0.0)
        _set_if(helix, "LeftHanded", bool(left_hand))
        _set_if(helix, "Reversed", False)
        ctx.hide(sk)
        if label:
            helix.Label = label if starts == 1 else "%s start %d" % (label, k + 1)
        doc.recompute()
        _check_helix(ctx, body, helix, point, w, z0, height, tg.sweep_volume(pts, lead, height), pts, lead, left_hand)
        out.append(helix)
    return out


def _pd_profile_sketch(ctx: FreeCADContext, body, point, w, pts, z0: float, name: str, phase: float = 0.0):
    """A sketch in the plane through the thread axis: sketch X radial, sketch Y (V_Axis) along ``w`` from ``point``,
    holding the closed profile ``pts`` (r, z) shifted by z0; ``phase`` turns the plane about the axis (degrees)."""
    import Part  # type: ignore

    App = ctx.App
    V = App.Vector
    to_body = frame_placement(body).inverse()
    wb = to_body.Rotation.multVec(w)
    wb.normalize()
    ub = _perpendicular(App, wb)
    if phase:
        ub = App.Rotation(wb, phase).multVec(ub)
    sk = body.newObject("Sketcher::SketchObject", name)
    _pick_enum(sk, "MapMode", ["Deactivated"])
    sk.Placement = _placement_from_axes(App, to_body.multVec(point), ub, wb)
    corners = [V(rr, z + z0, 0) for rr, z in pts]
    for i in range(len(corners)):
        sk.addGeometry(Part.LineSegment(corners[i], corners[(i + 1) % len(corners)]), False)
    ctx.active_doc().recompute()
    return sk


def _check_helix(ctx: FreeCADContext, body, helix, point, w, z0: float, height: float, expected: float,
                 pts=None, lead: Optional[float] = None, left_hand: bool = False) -> None:
    """Check the helix feature's tool shape (AddSubShape): the expected swept volume, running from the face into
    the material, and (given the profile ``pts`` and ``lead``) the handedness. FreeCAD's helix direction
    convention has changed between releases: flip it if needed."""
    from . import thread_geometry as tg

    doc = ctx.active_doc()
    to_body = frame_placement(body).inverse()
    o = to_body.multVec(point)
    wb = to_body.Rotation.multVec(w)
    want = z0 + height / 2.0

    def tool():
        sh = getattr(helix, "AddSubShape", None)
        return sh if sh is not None and not sh.isNull() else None

    sh = tool()
    if sh is not None and abs((sh.CenterOfMass - o).dot(wb) - want) > height / 4.0:
        helix.Reversed = not helix.Reversed
        doc.recompute()
        sh = tool()
    if sh is None or helix.Shape.isNull():
        raise ToolError("FreeCAD could not sweep the thread of %s (PartDesign Helix failed); try a cosmetic thread or "
                        "the Part workflow" % helix.Name)
    if abs(sh.Volume - expected) > 0.01 * expected or abs((sh.CenterOfMass - o).dot(wb) - want) > height / 4.0:
        raise ToolError("the PartDesign Helix for the thread came out wrong (volume %s instead of %s mm^3); try a "
                        "cosmetic thread or the Part workflow" % (_mm(sh.Volume), _mm(expected)))
    if pts is not None and lead:
        sk = helix.Profile[0] if isinstance(helix.Profile, (tuple, list)) else helix.Profile
        ref = sk.Placement.Rotation.multVec(ctx.App.Vector(1, 0, 0))
        hand = tg.check_handedness(ctx.App, sh, pts, lead, z0, height, o, wb, ref, left_hand)
        if hand:
            raise ToolError("the PartDesign Helix %s: %s; try the Part workflow" % (helix.Name, hand))


def _configure_pd_hole(feat, spec: HoleSpec, notes: List[str]) -> bool:
    """Set PartDesign::Hole properties. Names and enumeration values differ between FreeCAD versions.
    Returns whether FreeCAD's own thread table has the size."""
    metric = spec.size is not None and spec.kind in ("clearance", "tapped")  # a standard size (metric or inch)
    if metric:
        types, sizes, prefix = standards.freecad_thread_candidates(spec.size)
        if not _pick_enum(feat, "ThreadType", types) or not _pick_enum(feat, "ThreadSize", sizes, prefix=prefix):
            if not standards.is_pipe(spec.size) and not standards.is_lead_screw(spec.size):
                notes.append("this FreeCAD has no %s in its hole table, so the hole was made as a plain dia %s mm hole "
                             "(the %s intent is kept in %s)" % (spec.size, _mm(spec.drill), spec.kind, INTENT_PROPERTY))
            metric = False
    if metric:
        _set_if(feat, "Threaded", spec.threaded)
        if spec.threaded:
            _pick_enum(feat, "ThreadClass", [standards.thread_class(spec.size)])
            if spec.left_hand and not _pick_enum(feat, "ThreadDirection", ["Left"]):
                notes.append("this FreeCAD's hole has no thread direction; the left-hand thread is recorded in %s"
                             % INTENT_PROPERTY)
            if spec.thread_starts > 1:
                notes.append("FreeCAD's hole has no multi-start threads; the %d starts are recorded in %s%s"
                             % (spec.thread_starts, INTENT_PROPERTY,
                                " and modeled by the helix features" if spec.model_thread else ""))
            # modeled threads are cut by a helix feature of their own; the hole keeps a cosmetic thread record
            _set_if(feat, "ModelThread", False) or _set_if(feat, "ModelActualThread", False)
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
        feat.Diameter = spec.top_diameter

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
    # inch clearances are rounded to 0.1 mm). Keep the tool's tables authoritative. A modeled thread's core is
    # the tap drill plus the clearance.
    want = spec.top_diameter + (2 * spec.thread_clearance if spec.model_thread else 0.0)
    if metric and abs(feat.Diameter.Value - want) > 1e-6:
        feat.Diameter = want
    return metric


def _part_hole(ctx: FreeCADContext, a, spec: HoleSpec, target, points, axis, warnings, curved: bool = False):
    import Part  # type: ignore

    from . import thread_geometry as tg

    App = ctx.App
    doc = ctx.active_doc()
    if spec.through_all:
        length = target.Shape.BoundBox.DiagonalLength + 1.0
    else:
        length = spec.depth
    lead = CURVED_LEAD if curved else 0.0
    core = replace(spec, drill=spec.drill + 2 * spec.thread_clearance) if spec.model_thread else spec
    solids = [hole_solid(App, Part, p, axis, core, length, lead) for p in points]
    if spec.model_thread:
        pts, P, z0, height = _internal_thread_plan(spec, length)
        for p in points:
            try:
                solids.extend(tg.helical_solids(App, pts, P, height, z0, p, axis, spec.thread_starts, spec.left_hand))
            except RuntimeError as exc:
                raise ToolError("could not model the %s thread: %s. Try a cosmetic thread (model_thread false)"
                                % (spec.size, exc))
    shape = solids[0] if len(solids) == 1 else solids[0].fuse(solids[1:])
    if spec.model_thread:
        shape = shape.removeSplitter() if hasattr(shape, "removeSplitter") else shape
    # The holes are in document coordinates; cut them where the target is, in its container.
    frame = feature_frame(target)
    shape.Placement = frame_placement(frame).inverse().multiply(shape.Placement)
    tools = doc.addObject("Part::Feature", "HoleTools")
    tools.Shape = shape
    add_to_frame(tools, frame)
    cut = doc.addObject("Part::Cut", "Holes")
    cut.Base, cut.Tool = _input_in(ctx, target, frame), tools
    add_to_frame(cut, frame)
    _set_if(cut, "Refine", not spec.model_thread)
    ctx.hide(target, tools)
    _label(cut, a.get("label"))
    doc.recompute()
    out = {"created": ctx.describe(cut, detail=True), "workflow": "Part", "tool_shape": tools.Name, "_feature": cut,
           "_features": [cut]}
    out.update(_verify(cut.Base.Shape, cut.Shape, spec, len(points), warnings))
    return out


def _frustum(r1: float, r2: float, h: float) -> float:
    return math.pi * h / 3.0 * (r1 * r1 + r1 * r2 + r2 * r2)


def analytic_volume(spec: HoleSpec, length: Optional[float] = None) -> float:
    """Volume removed by one hole drilled ``length`` deep (default: spec.depth) into solid material."""
    L = spec.depth if length is None else length

    def rad(depth: float) -> float:
        return spec.bore_diameter_at(depth) / 2.0

    v = _frustum(rad(0), rad(L), L)
    if spec.head == "counterbore":
        R, h = spec.head_diameter / 2.0, spec.head_depth
        v += math.pi * R * R * h - _frustum(rad(0), rad(h), h)
    elif spec.head == "countersink":
        R, h = spec.head_diameter / 2.0, spec.head_depth
        v += _frustum(R, rad(h), h) - _frustum(rad(0), rad(h), h)
    v += math.pi * rad(L) ** 2 * spec.point_height / 3.0
    return v
