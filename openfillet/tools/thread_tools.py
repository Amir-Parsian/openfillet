"""The ``thread`` tool: a screw or pipe thread on a cylindrical face.

External threads go on the outside of a shaft, pin or pipe end; internal threads into an existing bore (to
tap a plain hole, for example in an imported part). The thread is cosmetic by default: the geometry stays as
it is and the thread is recorded, as JSON in a ``CopilotThreads`` property, for drawings and BOMs. With
``modeled`` the real helical thread is cut (:mod:`thread_geometry`): a ``PartDesign::SubtractiveHelix`` in a
Body, a ``Part::Cut`` of a swept tool solid otherwise.

:func:`resolve_thread` and :func:`check_diameter` are pure Python (unit tested without FreeCAD).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from . import standards
from . import thread_geometry as tg
from .fc import FreeCADContext, add_to_frame, feature_frame, frame_placement, parse_subelements, r, rv
from .hole_tools import _cylinder_info, _mm, _pd_profile_sketch, _perpendicular, pd_helices
from .modeling_tools import _input_in, _label, is_partdesign_feature, pd_base_feature
from .registry import Measured, ToolError, ToolRegistry, boolean, enum, integer, num, string
from .units import MM_PER_INCH, fmt_inch_auto

INTENT_PROPERTY = "CopilotThreads"
UNITS = ["mm", "in"]
LEAD = 0.5  # mm: a cut that starts at an end of the cylinder starts this far outside it
REACH = 0.2  # mm: how far chamfer and undercut cutters reach past the surface they cut

# DIN 76-1 thread undercut, form A (normal), for external metric threads: pitch -> (d - dg, g1 min, g2 max, r)
DIN76_A: Dict[float, Tuple[float, float, float, float]] = {
    0.5: (0.8, 1.1, 1.75, 0.2), 0.7: (1.1, 1.5, 2.45, 0.4), 0.75: (1.2, 1.6, 2.6, 0.4), 0.8: (1.3, 1.7, 2.8, 0.4),
    1.0: (1.6, 2.1, 3.5, 0.6), 1.25: (2.0, 2.7, 4.4, 0.6), 1.5: (2.3, 3.2, 5.2, 0.8), 1.75: (2.6, 3.9, 6.1, 1.0),
    2.0: (3.0, 4.5, 7.0, 1.0), 2.5: (3.6, 5.6, 8.7, 1.2), 3.0: (4.4, 6.7, 10.5, 1.6),
}
UNDERCUT_FLANK = 30.0  # degrees: the groove's flank on the thread side, from the radial plane


def din76_undercut(size: str) -> Dict[str, Any]:
    """The DIN 76-1 form A undercut at the end of an external thread: groove diameter dg, width g2 (the
    groove, flank included), g1 and corner radius r. Pitches between the table's rows (inch threads) are
    interpolated; pitch below 0.5 mm or above 3 mm, pipe and lead screw threads have none here."""
    s = standards.normalize_size(size)
    fam = standards.thread_family(s)
    if fam not in ("metric", "metric_fine", "unified"):
        raise ToolError("DIN 76 undercuts are for metric (and here Unified) screw threads, not %s" % s)
    P = standards.pitch(s)
    keys = sorted(DIN76_A)
    if P < keys[0] - 1e-9 or P > keys[-1] + 1e-9:
        raise ToolError("DIN 76 undercuts are tabulated for pitches 0.5 to 3 mm; %s has %s mm" % (s, _mm(P)))
    lo = max(k for k in keys if k <= P + 1e-9)
    hi = min(k for k in keys if k >= P - 1e-9)
    f = 0.0 if hi == lo else (P - lo) / (hi - lo)
    row = [a + f * (b - a) for a, b in zip(DIN76_A[lo], DIN76_A[hi])]
    d = standards.nominal_diameter(s)
    return {"standard": "DIN 76-1 form A", "groove_diameter": r(d - row[0]), "width": r(row[2]), "g1": r(row[1]),
            "radius": r(row[3]), "interpolated": hi != lo}


def undercut_profile(R: float, dg: float, width: float, z_end: float) -> List[Tuple[float, float]]:
    """(r, z) polygon of the groove ending at ``z_end`` (z along the thread from its start): flat bottom at dg,
    a 30 degree flank on the thread side, straight up at the far side (the shoulder)."""
    rg = dg / 2.0
    t = math.tan(math.radians(UNDERCUT_FLANK))
    za = z_end - width
    return [(R + REACH, za - REACH * t), (rg, za + (R - rg) * t), (rg, z_end), (R + REACH, z_end)]


def chamfer_profile(spec: ThreadSpec, R: float, internal: bool) -> Tuple[List[Tuple[float, float]], float]:
    """(r, z) polygon of a 45 degree chamfer at the thread's start (z = 0 at the end face, z into the part) and
    the diameter it reaches: down to the root diameter d3 on a shaft (ISO 4753), out to the major diameter D at
    a bore's mouth (a 90 degree countersink)."""
    prof = standards.thread_profile(spec.size)
    if internal:
        rd = prof["major"] / 2.0 + spec.clearance
        if rd <= R + 1e-6:
            raise ToolError("the bore is already as wide as the thread's major diameter; there is nothing to chamfer")
        lo = R - REACH
        return [(lo, -LEAD), (rd + LEAD, -LEAD), (lo, rd - lo)], 2 * rd
    rc = prof["minor_external"] / 2.0 - spec.clearance
    hi = R + REACH
    return [(rc - LEAD, -LEAD), (hi, -LEAD), (hi, hi - rc)], 2 * rc  # the hypotenuse passes through (rc, 0)


@dataclass
class ThreadSpec:
    size: str
    family: str
    pitch: float
    modeled: bool
    clearance: float
    length: Optional[float]  # None: the whole face
    units: str
    left_hand: bool = False
    starts: int = 1

    @property
    def lead(self) -> float:
        return self.pitch * self.starts

    @property
    def inch(self) -> bool:
        return self.units == "in" or standards.is_inch(self.size)

    @property
    def taper(self) -> bool:
        return standards.is_taper(self.size)


def _length_arg(a: Dict[str, Any], key: str) -> Optional[float]:
    v = a.get(key)
    if v is None:
        return None
    if isinstance(v, Measured) or (a.get("units") or "mm") == "mm":
        return float(v)
    return float(v) * MM_PER_INCH


def resolve_thread(a: Dict[str, Any]) -> ThreadSpec:
    """Validate the size / length / modeled / clearance arguments."""
    units = a.get("units") or "mm"
    if units not in UNITS:
        raise ToolError("unknown units %r; use mm or in" % units)
    try:
        raw, lead_starts = standards.split_lead(a.get("size"))
        size = standards.normalize_size(raw)
    except ValueError as exc:
        raise ToolError(str(exc))
    if lead_starts is not None:
        if a.get("starts") not in (None, 1, lead_starts):
            raise ToolError("%s has %d starts, not %s" % (a.get("size"), lead_starts, a.get("starts")))
        a = dict(a, starts=lead_starts)
    length = _length_arg(a, "length")
    if length is not None and length <= 0:
        raise ToolError("length must be positive")
    modeled = bool(a.get("modeled"))
    clearance = _length_arg(a, "clearance")
    P = standards.pitch(size)
    if clearance is not None:
        if not modeled:
            raise ToolError("clearance only applies with modeled=true (a cosmetic thread has no geometry to loosen)")
        if clearance < 0 or clearance > 0.4 * P + 1e-9:
            raise ToolError("clearance must be between 0 and %s mm (0.4 x the %s pitch); 0.1 to 0.2 mm suits most FDM "
                            "printers" % (_mm(0.4 * P), size))
    if modeled and standards.is_taper(size):
        raise ToolError("%s is a taper pipe thread; modeled threads are parallel threads only (metric, Unified, G, Rp). "
                        "Leave modeled false: the thread is recorded as cosmetic" % size)
    left_hand = bool(a.get("left_hand"))
    starts = a.get("starts") if a.get("starts") is not None else 1
    try:
        standards.check_thread_options(size, left_hand, starts)
    except ValueError as exc:
        raise ToolError(str(exc))
    return ThreadSpec(size=size, family=standards.thread_family(size), pitch=P, modeled=modeled,
                      clearance=float(clearance or 0.0), length=length, units=units, left_hand=left_hand,
                      starts=int(starts))


def diameter_window(spec: ThreadSpec, internal: bool) -> Tuple[float, float]:
    """(min, max) diameter in mm of a cylinder that can take the thread: a shaft at (or a little under) the
    major diameter, the pipe's outside diameter for pipe threads; a bore between the minor diameter and half way
    to the major diameter (a tap drill size)."""
    prof = standards.thread_profile(spec.size)
    D = prof["major"]
    tol = max(0.25, 0.03 * D)
    if internal:
        d1 = prof["minor_internal"]
        return d1 - tol, (d1 + D) / 2.0
    od = standards.pipe_outside_diameter(spec.size) or D
    if spec.taper:  # NPT / R: the pipe's outside diameter, cut to the taper
        return od - tol, od + tol
    return od - tol, od + 0.02


def sizes_for(diameter: float, internal: bool) -> List[str]:
    """Standard threads (coarse and fine metric, Unified, G) that a cylinder of ``diameter`` can take."""
    out = []
    for size in (standards.SIZES + standards.FINE_SIZES + standards.INCH_SIZES + ["G" + k for k in standards.BSP]
                 + standards.LEAD_SCREW_SIZES):
        spec = ThreadSpec(size, standards.thread_family(size), standards.pitch(size), False, 0.0, None, "mm")
        lo, hi = diameter_window(spec, internal)
        if lo <= diameter <= hi:
            out.append(size)
    return out


def check_diameter(spec: ThreadSpec, diameter: float, internal: bool, face: str = "the face") -> None:
    lo, hi = diameter_window(spec, internal)
    if lo - 1e-6 <= diameter <= hi + 1e-6:
        return
    what = "bore" if internal else "cylinder"
    need = ("a bore between dia %s and %s (the tap drill is %s)" % (_mm(lo), _mm(hi), _mm(standards.tap_drill(spec.size)))
            if internal else "a dia %s to %s %s" % (_mm(lo), _mm(hi), "pipe" if standards.is_pipe(spec.size) else "shaft"))
    fits = sizes_for(diameter, internal)
    raise ToolError("%s is a dia %s %s; a %s thread needs %s. %s"
                    % (face, _mm(diameter), what, spec.size, need,
                       ("Threads that fit dia %s: %s" % (_mm(diameter), ", ".join(fits[:12]))) if fits else
                       "No standard thread here fits it: resize the %s first" % what))


def designation(spec: ThreadSpec, internal: bool) -> str:
    return standards.thread_designation(spec.size, external=not internal, left_hand=spec.left_hand,
                                        starts=spec.starts)


def callout(spec: ThreadSpec, internal: bool, length: float, full: bool) -> str:
    """'M8-6g × 20', '1/4-20 UNC-2A × .75', 'G1/2A × 15', 'M8-6g-LH × 20', 'M16×Ph3P1.5-6g × 30'; '... THRU' for an
    internal thread over the whole bore."""
    text = designation(spec, internal)
    if text.startswith("M"):
        text = text.replace("x", "×", 1)
    if internal and full:
        return text + " THRU"
    if spec.inch:
        return "%s × %s" % (text, fmt_inch_auto(length / MM_PER_INCH, 2))
    return "%s × %s" % (text, _mm(length))


# --------------------------------------------------------------------------
# FreeCAD
# --------------------------------------------------------------------------


def _end_kind(shape, face, cyl: Dict[str, Any], t_end: float) -> str:
    """What the face meets at the end ``t_end``: 'free' (a shaft's end, maybe chamfered), 'open' (a bore's mouth
    on a surrounding face), 'closed' (a bore's bottom) or 'wall' (a shaft standing on a larger face)."""
    import Part  # type: ignore

    R, axis, c0 = cyl["radius"], cyl["axis"], cyl["center"]
    for e in face.Edges:
        if type(e.Curve).__name__ != "Circle":
            continue
        if abs((e.Vertexes[0].Point - c0).dot(axis) - t_end) > 1e-4:
            continue
        try:
            neighbours = [f for f in shape.ancestorsOfType(e, Part.Face) if not f.isSame(face)]
        except Exception:
            neighbours = []
        for f in neighbours:
            rmax = 0.0
            for edge in f.Edges:
                for q in edge.discretize(12):
                    rel = q - c0
                    rmax = max(rmax, (rel - axis * rel.dot(axis)).Length)
            beyond = rmax > R + 1e-4
            if cyl["inside"]:
                return "open" if beyond else "closed"
            return "wall" if beyond else "free"
    return "free" if not cyl["inside"] else "open"


def _start_end(ctx: FreeCADContext, obj, shape, face, face_name: str, cyl: Dict[str, Any], a: Dict[str, Any],
               length: float, full: float) -> float:
    """The axial position (t0 or t1) the thread starts from."""
    ends = {cyl["t0"]: _end_kind(shape, face, cyl, cyl["t0"]), cyl["t1"]: _end_kind(shape, face, cyl, cyl["t1"])}
    start_face = a.get("start_face")
    if start_face:
        name = parse_subelements([start_face], "Face")[0]
        try:
            sf = shape.getElement(name)
        except Exception:
            raise ToolError("%s has no %s (see get_topology)" % (obj.Name, name))
        t = (sf.CenterOfMass - cyl["center"]).dot(cyl["axis"])
        for t_end in ends:
            if abs(t - t_end) < 1e-3:
                return t_end
        raise ToolError("start_face %s is not at either end of %s (its ends are at %s and %s)"
                        % (name, face_name, rv(cyl["center"] + cyl["axis"] * cyl["t0"], 3),
                           rv(cyl["center"] + cyl["axis"] * cyl["t1"], 3)))
    good = "open" if cyl["inside"] else "free"
    starts = [t for t, kind in ends.items() if kind == good]
    if len(starts) == 1:
        return starts[0]
    if length >= full - 1e-6:
        return starts[0] if starts else cyl["t0"]
    what = "bore's mouths" if cyl["inside"] else "free ends"
    raise ToolError("%s has %s at both %s; give start_face, the planar face at the end the %s mm thread starts from "
                    "(ends at %s and %s)" % (face_name, "no" if not starts else "two", what, _mm(length),
                                             rv(cyl["center"] + cyl["axis"] * cyl["t0"], 3),
                                             rv(cyl["center"] + cyl["axis"] * cyl["t1"], 3)))


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "thread",
        """
        Put a screw or pipe thread on a cylindrical face: external on a shaft, pin or pipe end (the face is
        the outside of the cylinder), or internal in an existing bore (tapping a plain hole). Cosmetic by
        default: the geometry stays and the thread is recorded for drawings and BOMs. modeled=true cuts the real
        helical thread (ISO / Unified 60 deg, Whitworth 55 deg for G and Rp), for 3D printing; clearance loosens
        it (internal threads grow, external shrink). Sizes as for the hole tool: M8, M8x1, 1/4-20 UNC, 1 1/4-7,
        G1/2, R1/2 (external taper), Rp/Rc (internal), 1/2 NPT; taper threads are cosmetic only. Lead screw
        threads: trapezoidal Tr8x1.5 to Tr50x8 (ISO 2904, 30 deg; multi-start as 'Tr8x8(P2)' or starts) and
        ACME '1/2-10 ACME' (ASME B1.5, 29 deg). The cylinder
        must suit the size (a shaft at the major diameter, a bore near the tap drill); the error lists sizes
        that fit. The thread starts at the free end of a shaft or the mouth of a bore (give start_face when both
        ends qualify) and runs 'length' along the axis (default: the whole face). chamfer and
        undercut add a 45 deg start chamfer and a DIN 76 relief groove (real geometry, also with a cosmetic
        thread). For new tapped holes use the hole tool.
        """,
        {
            "object": string("Body, PartDesign feature or Part solid."),
            "face": string("Cylindrical face: the outside of a shaft or pipe (external thread) or a bore (internal), "
                           "e.g. Face1 (see get_topology)."),
            "size": string("Thread: 'M8', 'M8x1', '1/4-20 UNC', '#10-32', '1 1/4-7', 'G1/2', 'R1/2', 'Rp1/2', "
                           "'1/2 NPT', 'Tr16x4', 'Tr8x8(P2)', '1/2-10 ACME'."),
            "length": num("Thread length from the start end (mm, or in with units='in'); default the whole face.",
                          minimum=0),
            "start_face": string("Planar face at the end the thread starts from, when both ends of the cylinder are "
                                 "free (e.g. a pin)."),
            "modeled": boolean("Cut the real helical thread (slow; for 3D printing) instead of a cosmetic thread.",
                               default=False),
            "clearance": num("Modeled threads: radial clearance, e.g. 0.15 mm for FDM printing (default 0).",
                             minimum=0),
            "left_hand": boolean("Left-hand thread.", default=False),
            "starts": integer("Number of starts, 1 to 4 (metric, Unified, Tr, ACME); the lead is starts x pitch.", minimum=1,
                              maximum=4, default=1),
            "units": enum("Units of length and clearance: mm (default) or in.", UNITS, default="mm"),
            "chamfer": boolean("Also chamfer the thread's start at 45 deg: a shaft's end down to the root diameter "
                               "(ISO 4753), a bore's mouth out to the major diameter (90 deg countersink).",
                               default=False),
            "undercut": boolean("External metric threads: cut a DIN 76-1 form A thread undercut (relief groove) at "
                                "the thread's end; at a shoulder when the thread runs the whole face.", default=False),
            "label": string("Label for the new feature (modeled threads)."),
        },
        required=["object", "face", "size"],
        mutates=True,
        category="modify",
    )
    def thread(ctx: FreeCADContext, a: Dict[str, Any]):
        spec = resolve_thread(a)
        obj = ctx.get_shape_obj(a["object"])
        if obj.TypeId.startswith("Sketcher::") or not obj.Shape.Solids:
            raise ToolError("%s is not a solid; give a Body or a solid object" % obj.Name)
        face_name = parse_subelements([a["face"]], "Face")[0]
        shape = ctx.shape_of(obj)
        try:
            face = shape.getElement(face_name)
        except Exception:
            raise ToolError("%s has no %s (it has %d faces; see get_topology)" % (obj.Name, face_name, len(shape.Faces)))
        if type(face.Surface).__name__ != "Cylinder":
            raise ToolError("%s of %s is a %s; threads go on a cylindrical face (a shaft or a bore)"
                            % (face_name, obj.Name, type(face.Surface).__name__))
        cyl = _cylinder_info(ctx, obj, face, face_name, allow_inside=True)
        internal = cyl["inside"]
        u0, u1, _v0, _v1 = face.ParameterRange
        if abs(u1 - u0) < 2 * math.pi - 1e-3:
            raise ToolError("%s of %s is only part of a cylinder; a thread needs the full circumference" % (face_name, obj.Name))
        family = spec.family
        if internal and family == "R":
            raise ToolError("%s is an external taper thread; a bore takes Rc%s (taper) or Rp%s (parallel)"
                            % (spec.size, spec.size[1:], spec.size[1:]))
        if not internal and family in ("Rp", "Rc"):
            raise ToolError("%s is an internal pipe thread; on a pipe or fitting use R%s (taper) or G%s (parallel)"
                            % (spec.size, spec.size[2:], spec.size[2:]))
        R = cyl["radius"]
        check_diameter(spec, 2 * R, internal, "%s of %s" % (face_name, obj.Name))
        if a.get("undercut") and internal:
            raise ToolError("undercut is for external threads (a groove at the end of a shaft's thread); internal "
                            "undercuts (DIN 76 form C/D) are not offered")
        undercut = din76_undercut(spec.size) if a.get("undercut") else None
        full = cyl["t1"] - cyl["t0"]
        length = full if spec.length is None else spec.length
        if length > full + 1e-6:
            raise ToolError("%s is %s mm long; the thread cannot be longer (length %s mm)" % (face_name, _mm(full), _mm(length)))
        t_start = _start_end(ctx, obj, shape, face, face_name, cyl, a, length, full)
        w = cyl["axis"] * (1.0 if abs(t_start - cyl["t0"]) < 1e-9 else -1.0)  # from the start into the thread
        start = cyl["center"] + cyl["axis"] * t_start
        end = start + w * length
        is_full = length >= full - 1e-6
        groove_end = None
        if undercut is not None:
            g = undercut["width"]
            if is_full:  # the thread runs to the shoulder: the groove takes its last g2
                if full < g + spec.pitch:
                    raise ToolError("%s is %s mm long; a DIN 76 undercut (%s mm) leaves no thread" % (
                        face_name, _mm(full), _mm(g)))
                groove_end = full
            elif length + g > full + 1e-6:
                raise ToolError("the %s mm undercut does not fit after a %s mm thread on the %s mm face; shorten the "
                                "thread to %s mm or less" % (_mm(g), _mm(length), _mm(full), _mm(full - g)))
            else:
                groove_end = length + g

        prof = standards.thread_profile(spec.size)
        c = spec.clearance
        if internal:
            major = prof.get("major_internal", prof["major"]) + 2 * c
            minor = max(2 * R, standards.tap_drill(spec.size) + 2 * c)
        else:
            major, minor = min(2 * R, prof["major"]) - 2 * c, prof["minor_external"] - 2 * c
        record: Dict[str, Any] = {
            "kind": "tapped" if internal else "external",
            "size": spec.size,
            "designation": designation(spec, internal),
            "series": standards.thread_series(spec.size),
            "pitch": r(spec.pitch),
            "length": r(length),
            "major_diameter": r(major),
            "minor_diameter": r(minor),
            "modeled": spec.modeled,
            "callout": callout(spec, internal, length, is_full),
        }
        tpi = standards.threads_per_inch(spec.size)
        if tpi:
            record["tpi"] = tpi
        if spec.modeled:
            record["clearance"] = r(c)
        if spec.taper:
            record["taper"] = "1:16"
        if spec.left_hand:
            record["left_hand"] = True
        if spec.starts > 1:
            record["starts"] = spec.starts
            record["lead"] = r(spec.lead)
        if internal:  # the keys of a CopilotHoles entry, so drawings read it like a tapped hole
            record["thread"] = {"designation": record["designation"], "pitch": record["pitch"], "modeled": spec.modeled}
            for key in ("left_hand", "starts", "lead"):
                if key in record:
                    record["thread"][key] = record[key]
            record["drill_diameter"] = r(2 * R)
            if is_full and all(k == "open" for k in (_end_kind(shape, face, cyl, cyl["t0"]),
                                                     _end_kind(shape, face, cyl, cyl["t1"]))):
                record["depth"] = "through_all"
            else:
                record["depth"] = r(full)
                record["thread_depth"] = r(length)
        if spec.inch:
            record["inch"] = {"length": round(length / MM_PER_INCH, 4), "major_diameter": round(major / MM_PER_INCH, 4),
                              "minor_diameter": round(minor / MM_PER_INCH, 4)}
        record.update({"object": obj.Name, "face": face_name, "axis": rv(w), "positions": [rv(start)],
                       "start": rv(start), "end": rv(end)})

        out: Dict[str, Any] = {}
        target = obj
        if spec.modeled:
            body, _base = pd_base_feature(ctx, obj)
            if body is not None and (obj.TypeId == "PartDesign::Body" or is_partdesign_feature(obj)):
                out = _partdesign_thread(ctx, a, spec, body, cyl, start, w, length, internal)
            else:
                ctx.check_not_replaced(obj)
                out = _part_thread(ctx, a, spec, obj, cyl, start, w, length, internal)
            target = out.pop("_feature")
            out["removed_volume"] = r(out.pop("_before") - target.Shape.Volume, 3)
            if out["removed_volume"] <= 0:
                raise ToolError("the thread removed no material; check the face and the size")
            if not target.Shape.isValid():
                raise ToolError("the modeled thread made an invalid solid; try a cosmetic thread")
        profiles = []
        if a.get("chamfer"):
            pts, reach = chamfer_profile(spec, R, internal)
            profiles.append(("chamfer", pts))
            record["chamfer"] = {"angle": 90 if internal else 45, "diameter": r(reach)}
        if undercut is not None:
            profiles.append(("undercut", undercut_profile(min(R, prof["major"] / 2.0), undercut["groove_diameter"],
                                                          undercut["width"], groove_end)))
            undercut = dict(undercut, start=rv(start + w * (groove_end - undercut["width"])),
                            end=rv(start + w * groove_end))
            record["undercut"] = undercut
            if is_full:
                record["usable_length"] = r(full - undercut["width"])
        if profiles:
            before = target.Shape.Volume
            target, made = _revolve_cuts(ctx, a, target, start, w, profiles)
            out["relief_features"] = made
            out["relief_removed_volume"] = r(before - target.Shape.Volume, 3)
            if not target.Shape.isValid():
                raise ToolError("the chamfer or undercut made an invalid solid")
        _append_intent(target, record)
        result: Dict[str, Any] = {"created": ctx.describe(target, detail=True),
                                  "workflow": out.pop("workflow", "cosmetic"), "property": INTENT_PROPERTY}
        result.update({k: v for k, v in record.items() if k not in ("object", "positions", "thread")})
        result.update(out)
        if not spec.modeled:
            result["note"] = ("cosmetic thread: the geometry is unchanged and the thread is recorded in %s of %s"
                              % (INTENT_PROPERTY, target.Name))
        return result


def _revolve_cuts(ctx: FreeCADContext, a, target, start, w, profiles):
    """Cut each (name, (r, z) polygon) revolved about the thread axis (z along ``w`` from ``start``): PartDesign
    Grooves in a Body, one Part::Cut of the fused solids otherwise. Returns (the last feature, feature names)."""
    doc = ctx.active_doc()
    body, _base = pd_base_feature(ctx, target)
    if body is not None and (target.TypeId == "PartDesign::Body" or is_partdesign_feature(target)):
        made, feat = [], None
        for name, pts in profiles:
            sk = _pd_profile_sketch(ctx, body, start, w, pts, 0.0, "%sSketch" % name.capitalize())
            feat = body.newObject("PartDesign::Groove", name.capitalize())
            feat.Profile = sk
            feat.ReferenceAxis = (sk, ["V_Axis"])
            feat.Angle = 360.0
            ctx.hide(sk)
            doc.recompute()
            made.append(feat.Name)
        return feat, made
    import Part  # type: ignore

    App = ctx.App
    u = _perpendicular(App, w)
    solids = []
    for _name, pts in profiles:
        poly = Part.makePolygon([start + u * rr + w * z for rr, z in pts] + [start + u * pts[0][0] + w * pts[0][1]])
        solids.append(Part.Face(poly).revolve(start, w, 360.0))
    tool = solids[0] if len(solids) == 1 else solids[0].fuse(solids[1:])
    frame = feature_frame(target)
    tool.Placement = frame_placement(frame).inverse().multiply(tool.Placement)
    tools = doc.addObject("Part::Feature", "ReliefTool")
    tools.Shape = tool
    add_to_frame(tools, frame)
    cut = doc.addObject("Part::Cut", "Relief")
    cut.Base, cut.Tool = _input_in(ctx, target, frame), tools
    add_to_frame(cut, frame)
    ctx.hide(target, tools)
    doc.recompute()
    return cut, [cut.Name]


def _append_intent(obj, record: Dict[str, Any]) -> None:
    if not hasattr(obj, INTENT_PROPERTY):
        obj.addProperty("App::PropertyString", INTENT_PROPERTY, "Copilot",
                        "Threads recorded by OpenFillet (JSON list)")
    try:
        data = json.loads(getattr(obj, INTENT_PROPERTY) or "[]")
    except ValueError:
        data = []
    if not isinstance(data, list):
        data = [data]
    data.append(record)
    setattr(obj, INTENT_PROPERTY, json.dumps(data, separators=(",", ":")))


def _cutter_plan(spec: ThreadSpec, R: float, length: float, internal: bool):
    prof = standards.thread_profile(spec.size)
    if internal:
        pts = tg.internal_cutter_profile(prof, spec.clearance)
    else:
        pts = tg.external_cutter_profile(prof, spec.clearance, outer_radius=R)
    z0, height = tg.plan_sweep(pts, spec.lead, 0.0, length)
    if height < spec.pitch:
        raise ToolError("a %s mm thread is too short to model at pitch %s mm" % (_mm(length), _mm(spec.pitch)))
    return pts, z0, height


def _core_band(spec: ThreadSpec, R: float, internal: bool) -> Optional[Tuple[float, float]]:
    """The ring (inner, outer radius) turned away over the thread length before the thread is cut, or None.

    Internal threads: the bore is opened up to the tap drill plus clearance if it is narrower. External threads:
    the shaft is turned down to the major diameter minus the clearance if it is wider, so the crests are where
    the result says they are."""
    if internal:
        core = standards.tap_drill(spec.size) / 2.0 + spec.clearance
        return (R - 0.1, core) if core > R + 1e-6 else None
    crest = min(R, standards.thread_profile(spec.size)["major"] / 2.0) - spec.clearance
    return (crest, R + 0.1) if crest < R - 1e-6 else None


def _part_thread(ctx: FreeCADContext, a, spec: ThreadSpec, target, cyl, start, w, length: float, internal: bool):
    import Part  # type: ignore

    App = ctx.App
    doc = ctx.active_doc()
    R = cyl["radius"]
    pts, z0, height = _cutter_plan(spec, R, length, internal)
    try:
        parts = tg.helical_solids(App, pts, spec.lead, height, z0, start, w, spec.starts, spec.left_hand)
        tool = parts[0] if len(parts) == 1 else parts[0].fuse(parts[1:])
    except RuntimeError as exc:
        raise ToolError("could not model the %s thread: %s. Try a cosmetic thread" % (spec.size, exc))
    band = _core_band(spec, R, internal)
    if band is not None:
        base, span = start - w * LEAD, length + LEAD
        ring = Part.makeCylinder(band[1], span, base, w)
        if not internal:
            ring = ring.cut(Part.makeCylinder(band[0], span, base, w))
        tool = tool.fuse(ring)
    frame = feature_frame(target)
    tool.Placement = frame_placement(frame).inverse().multiply(tool.Placement)
    tools = doc.addObject("Part::Feature", "ThreadTool")
    tools.Shape = tool
    add_to_frame(tools, frame)
    cut = doc.addObject("Part::Cut", "Thread")
    cut.Base, cut.Tool = _input_in(ctx, target, frame), tools
    add_to_frame(cut, frame)
    ctx.hide(target, tools)
    _label(cut, a.get("label"))
    doc.recompute()
    return {"workflow": "Part", "tool_shape": tools.Name, "_feature": cut, "_before": cut.Base.Shape.Volume}


def _partdesign_thread(ctx: FreeCADContext, a, spec: ThreadSpec, body, cyl, start, w, length: float, internal: bool):
    doc = ctx.active_doc()
    before = body.Tip.Shape.Volume if body.Tip is not None else 0.0
    R = cyl["radius"]
    out: Dict[str, Any] = {"workflow": "PartDesign"}
    band = _core_band(spec, R, internal)
    if band is not None:  # open the bore / turn the shaft down: a groove (revolved rectangle) round the axis
        r0, r1 = band
        rect = [(r0, -LEAD), (r1, -LEAD), (r1, length), (r0, length)]
        sk = _pd_profile_sketch(ctx, body, start, w, rect, 0.0, "ThreadCoreSketch")
        groove = body.newObject("PartDesign::Groove", "ThreadCore")
        groove.Profile = sk
        groove.ReferenceAxis = (sk, ["V_Axis"])
        groove.Angle = 360.0
        ctx.hide(sk)
        doc.recompute()
        out["core_feature"] = groove.Name
    pts, z0, height = _cutter_plan(spec, R, length, internal)
    helices = pd_helices(ctx, body, start, w, pts, spec.lead, z0, height, spec.starts, spec.left_hand, a.get("label"))
    helix = helices[-1]
    sk = helix.Profile[0] if isinstance(helix.Profile, (tuple, list)) else helix.Profile
    if len(helices) > 1:
        out["thread_features"] = [h.Name for h in helices]
    out.update({"sketch": sk.Name, "_feature": helix, "_before": before})
    return out
