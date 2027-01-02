"""More solid modeling: draft angles on faces, splitting a solid with a plane, offsetting a solid, and coil
springs (with the spring's rate, stresses and buckling check). Also the helpers that the extrude, pocket,
fillet, chamfer and pattern tools in modeling_tools use for their extra options.

FreeCAD is imported lazily: the pure functions (spring_design, chamfer_second_distance, check_extent) work
without it.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .fc import FreeCADContext, add_to_frame, document_shape, feature_frame, frame_placement, parse_subelements, r
from .registry import ToolError, ToolRegistry, array, boolean, enum, num, string, vec3

PLANES = {"XY": (0.0, 0.0, 1.0), "XZ": (0.0, 1.0, 0.0), "YZ": (1.0, 0.0, 0.0)}


# --------------------------------------------------------------------------------------------
# helpers for modeling_tools (extrude, pocket, fillet, chamfer, pattern)
# --------------------------------------------------------------------------------------------

def chamfer_second_distance(size: float, size2: Optional[float], angle: Optional[float]) -> Optional[float]:
    """The second distance of an unequal chamfer: size2, or size·tan(angle) for an angle to the first face."""
    if size2 is not None and angle is not None:
        raise ToolError("give size2 or angle, not both")
    if size2 is not None:
        if size2 <= 0:
            raise ToolError("size2 must be positive")
        return float(size2)
    if angle is not None:
        if not 0 < angle < 90:
            raise ToolError("a chamfer angle is between 0 and 90 degrees (45 is an equal chamfer)")
        return float(size) * math.tan(math.radians(angle))
    return None


def check_extent(a: Dict[str, Any], length_key: str) -> None:
    """Check how far an extrusion goes: a length or a face to go up to (alone: no symmetric, reversed or
    direction), plus length2 and taper."""
    length, face = a.get(length_key), a.get("up_to_face")
    if face and length:
        raise ToolError("give %s or up_to_face, not both" % length_key)
    if not face:
        if not length:
            raise ToolError("give a %s or up_to_face" % length_key)
        if float(length) <= 0:
            raise ToolError("%s must be positive" % length_key)
    if face:
        # the face decides how far and which way: these would send the solid past it, short of it or away
        clash = [k for k in ("symmetric", "reversed") if a.get(k)] + (["direction"] if a.get("direction") is not None
                                                                     else [])
        if clash:
            raise ToolError("up_to_face sets how far and which way to extrude; leave out %s" % ", ".join(clash))
    if a.get("length2") is not None:
        if float(a["length2"]) <= 0:
            raise ToolError("length2 must be positive")
        if a.get("symmetric"):
            raise ToolError("length2 extrudes to the other side by its own length; it can't be symmetric too")
        if face:
            raise ToolError("length2 goes with a length, not with up_to_face")
    if a.get("taper") is not None:
        if not -60 < float(a["taper"]) < 60:
            raise ToolError("taper is an angle between -60 and 60 degrees")
        if face:
            raise ToolError("a taper goes with a length, not with up_to_face")


def set_two_sides(feat, length2: float) -> None:
    """A Pad extruded to both sides by different lengths (FreeCAD 1.0: Type TwoLengths; newer: SideType)."""
    if hasattr(feat, "SideType"):
        feat.SideType = "Two sides"
    else:
        feat.Type = "TwoLengths"
    feat.Length2 = length2


def tapered_side(ctx: FreeCADContext, feat, angle: float, two_sides: bool) -> None:
    """Taper an extrusion's sides: a positive angle narrows the solid away from the sketch (FreeCAD's own
    angle is the other way round, in 1.0 and newer, for Pads and Part extrusions alike)."""
    value = -angle  # FreeCAD's positive TaperAngle widens the solid
    if hasattr(feat, "UseLegacyTaperDirection"):
        feat.UseLegacyTaperDirection = False
    feat.TaperAngle = value
    if two_sides:
        for prop in ("TaperAngle2", "TaperAngleRev"):
            if hasattr(feat, prop):
                setattr(feat, prop, value)


def _profile_frame(ctx: FreeCADContext, profile) -> Tuple[Any, Any]:
    """(a point on the profile's plane, its normal), in document coordinates."""
    shape = document_shape(profile)
    faces = getattr(shape, "Faces", [])
    if faces and faces[0].Surface.__class__.__name__ == "Plane":
        f = faces[0]
        u0, u1, v0, v1 = f.ParameterRange
        return f.valueAt((u0 + u1) / 2, (v0 + v1) / 2), f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
    from .fc import document_placement

    pl = document_placement(profile)
    return pl.Base, pl.Rotation.multVec(ctx.App.Vector(0, 0, 1))


def face_plane(shape, face_name: str) -> Tuple[Any, Any]:
    """(center, normal) of a planar face of ``shape``."""
    idx = int(parse_subelements([face_name], "Face")[0][4:])
    if idx > len(shape.Faces):
        raise ToolError("the shape has only %d faces, not %s" % (len(shape.Faces), face_name))
    face = shape.Faces[idx - 1]
    if face.Surface.__class__.__name__ != "Plane":
        raise ToolError("%s is not planar" % face_name)
    u0, u1, v0, v1 = face.ParameterRange
    return face.CenterOfMass, face.normalAt((u0 + u1) / 2, (v0 + v1) / 2)


def split_face_ref(ref: str) -> Tuple[Optional[str], str]:
    """'Plate.Face6' -> ('Plate', 'Face6'); 'Face6' -> (None, 'Face6')."""
    owner, _, face = ref.strip().rpartition(".")
    return (owner or None), parse_subelements([face], "Face")[0]


def distance_to_face(ctx: FreeCADContext, profile, a: Dict[str, Any], notes: Optional[List[str]] = None,
                     default_owner: Optional[str] = None) -> Tuple[float, bool]:
    """How far the profile's plane is from up_to_face along the profile's normal, and whether the face lies
    against the normal (then the extrusion must be reversed)."""
    owner, face = split_face_ref(a["up_to_face"])
    owner = owner or default_owner
    if not owner:
        raise ToolError("outside a Body, write up_to_face as 'Object.FaceN': the object the face belongs to")
    target = ctx.get_shape_obj(owner)
    a = dict(a, up_to_face=face)
    center, normal = face_plane(document_shape(target), face)
    origin, n = _profile_frame(ctx, profile)
    n = n.normalize() if n.Length else n
    if abs(abs(normal.normalize().dot(n)) - 1.0) > 1e-6:
        raise ToolError("%s of %s is not parallel to the sketch; up_to_face needs a parallel planar face"
                        % (a["up_to_face"], target.Name))
    dist = (center - origin).dot(n)
    if abs(dist) < 1e-6:
        raise ToolError("%s lies in the sketch's plane" % a["up_to_face"])
    if notes is not None:
        notes.append("extruded %s mm, up to %s of %s" % (r(abs(dist), 4), a["up_to_face"], target.Name))
    return abs(dist), dist < 0


def edges_of_faces(shape, face_names: Sequence[str]) -> List[str]:
    """The names of the edges bounding the given faces, in the shape's edge numbering."""
    out: List[str] = []
    for name in face_names:
        idx = int(name[4:])
        if idx > len(shape.Faces):
            raise ToolError("the shape has only %d faces, not %s" % (len(shape.Faces), name))
        for e in shape.Faces[idx - 1].Edges:
            for i, candidate in enumerate(shape.Edges, 1):
                if candidate.isSame(e):
                    if "Edge%d" % i not in out:
                        out.append("Edge%d" % i)
                    break
    return out


def pd_grid(ctx: FreeCADContext, body, obj, a: Dict[str, Any]):
    """A two-direction linear pattern in a Body: a MultiTransform of two LinearPatterns."""
    from .modeling_tools import _set_originals

    feat = body.newObject("PartDesign::MultiTransform", "GridPattern")
    subs = []
    for direction, spacing, count in ((a["direction"], a["spacing"], a["count"]),
                                      (a["direction2"], a["spacing2"], a["count2"])):
        sub = body.newObject("PartDesign::LinearPattern", "GridDirection")
        for prop in ("Originals", "Features"):
            if hasattr(sub, prop):
                setattr(sub, prop, [])
        sub.Direction = (ctx.origin_feature(body, direction.upper() + "_Axis"), [""])
        sub.Length = float(spacing) * (count - 1)
        sub.Occurrences = count
        subs.append(sub)
    feat.Transformations = subs
    _set_originals(feat, [obj])
    for sub in subs:
        ctx.hide(sub)
    return feat


# --------------------------------------------------------------------------------------------
# springs
# --------------------------------------------------------------------------------------------

# name: (description, shear modulus G in GPa, A in MPa·mm^m, m, allowable torsional stress as a fraction of
# the tensile strength (static, Shigley table 10-6), density kg/m³). Tensile strength Sut = A / d^m
# (Shigley table 10-4).
SPRING_MATERIALS = {
    "music_wire": ("Music wire (ASTM A228, EN 10270-1 DH)", 81.0, 2211.0, 0.145, 0.45, 7850.0, (0.1, 6.5)),
    "hard_drawn": ("Hard-drawn spring wire (ASTM A227, EN 10270-1 SH)", 80.0, 1783.0, 0.190, 0.45, 7850.0,
                   (0.7, 12.0)),
    "oil_tempered": ("Oil-tempered wire (ASTM A229, EN 10270-2 FDC)", 77.2, 1855.0, 0.187, 0.50, 7850.0,
                     (0.5, 12.0)),
    "chrome_silicon": ("Chrome-silicon (ASTM A401, EN 10270-2 VDSiCr)", 77.2, 1974.0, 0.108, 0.50, 7850.0,
                       (1.6, 9.5)),
    "stainless_302": ("Stainless steel 302 (ASTM A313, EN 10270-3)", 69.0, 1867.0, 0.146, 0.35, 7900.0,
                      (0.3, 2.5)),
}
SPRING_ENDS = ("closed_ground", "closed", "open")
STABLE_SLENDERNESS = 5.26  # free length / mean diameter for ends on parallel plates (Shigley eq. 10-13)


def spring_design(wire_diameter: float, free_length: float, active_coils: float, mean_diameter: float,
                  ends: str = "closed_ground", material: str = "music_wire", load: Optional[float] = None,
                  deflection: Optional[float] = None) -> Dict[str, Any]:
    """Helical compression spring: geometry, rate, stresses (Shigley ch. 10, EN 13906-1)."""
    d, L0, n, D = float(wire_diameter), float(free_length), float(active_coils), float(mean_diameter)
    if material not in SPRING_MATERIALS:
        raise ToolError("material is one of %s" % ", ".join(SPRING_MATERIALS))
    if ends not in SPRING_ENDS:
        raise ToolError("ends is one of %s" % ", ".join(SPRING_ENDS))
    if min(d, L0, n, D) <= 0:
        raise ToolError("wire_diameter, free_length, active_coils and the diameter must be positive")
    if D <= d:
        raise ToolError("the mean diameter must be larger than the wire diameter")
    if load is not None and deflection is not None:
        raise ToolError("give load or deflection, not both")
    desc, G, A, m, frac, rho, (dmin, dmax) = SPRING_MATERIALS[material]
    extra, end_coils, solid_extra = {"closed_ground": (2.0, 2.0, 0.0), "closed": (3.0, 2.0, 1.0),
                                     "open": (1.0, 0.0, 1.0)}[ends]
    pitch = (L0 - extra * d) / n
    if pitch <= d:
        raise ToolError("at %s mm free length the coils of %s active turns would touch (pitch %s mm, wire %s mm); "
                        "make it longer or use fewer coils" % (r(L0, 3), r(n, 3), r(pitch, 3), r(d, 3)))
    total = n + end_coils
    solid = (total + solid_extra) * d
    C = D / d
    rate = G * 1000.0 * d ** 4 / (8.0 * D ** 3 * n)  # N/mm
    kb = (4 * C + 2) / (4 * C - 3)  # Bergstraesser curvature factor
    sut = A / d ** m
    allowable = frac * sut

    def stress(force: float) -> float:
        return kb * 8.0 * force * D / (math.pi * d ** 3)

    travel = L0 - solid
    f_solid = rate * travel
    tau_solid = stress(f_solid)
    wire_area = math.pi * d * d / 4.0
    mass = rho * wire_area * math.pi * D * total * 1e-9
    active_mass = rho * wire_area * math.pi * D * n * 1e-9
    out: Dict[str, Any] = {
        "material": desc, "ends": ends,
        "wire_diameter": r(d, 4), "mean_diameter": r(D, 4), "outer_diameter": r(D + d, 4),
        "inner_diameter": r(D - d, 4), "spring_index": r(C, 3), "free_length": r(L0, 4),
        "active_coils": r(n, 3), "total_coils": r(total, 3), "pitch": r(pitch, 4),
        "solid_length": r(solid, 4), "travel_to_solid": r(travel, 4),
        "rate_n_per_mm": r(rate, 4), "force_at_solid_n": r(f_solid, 2),
        "shear_modulus_gpa": G, "tensile_strength_mpa": r(sut, 0),
        "allowable_shear_stress_mpa": r(allowable, 0), "stress_at_solid_mpa": r(tau_solid, 1),
        "safety_factor_at_solid": r(allowable / tau_solid, 3),
        "slenderness": r(L0 / D, 3), "buckling_stable": L0 / D < STABLE_SLENDERNESS,
        "mass_g": r(mass * 1000.0, 2), "wire_length": r(math.pi * D * total, 1),
        "natural_frequency_hz": r(0.5 * math.sqrt(rate * 1000.0 / active_mass), 1),
        "standard": "Shigley's Mechanical Engineering Design ch. 10 (EN 13906-1 formulas)",
    }
    warnings: List[str] = []
    if not 4 <= C <= 12:
        warnings.append("spring index %s is outside 4 to 12: %s" % (
            r(C, 2), "hard to coil" if C < 4 else "springs tangle and buckle easily"))
    if n < 3:
        warnings.append("fewer than 3 active coils: the rate is less accurate")
    if not dmin <= d <= dmax:
        warnings.append("the tensile strength formula for %s holds for %s to %s mm wire" % (desc, dmin, dmax))
    if tau_solid > allowable:
        warnings.append("compressed solid the stress (%s MPa) is above the allowable %s MPa: the spring takes a set "
                        "unless something stops it before it closes" % (r(tau_solid, 0), r(allowable, 0)))
    if not out["buckling_stable"]:
        warnings.append("free length over %s × the mean diameter: the spring can buckle; guide it on a rod or in "
                        "a bore" % STABLE_SLENDERNESS)
    if load is not None or deflection is not None:
        delta = float(deflection) if deflection is not None else float(load) / rate
        force = rate * delta
        if delta <= 0:
            raise ToolError("load and deflection must be positive")
        tau = stress(force)
        out["working"] = {"deflection": r(delta, 4), "force_n": r(force, 2), "length": r(L0 - delta, 4),
                          "stress_mpa": r(tau, 1), "safety_factor": r(allowable / tau, 3),
                          "fraction_of_travel": r(delta / travel, 3)}
        if delta > travel:
            warnings.append("the working deflection is more than the spring can travel before it is solid")
        elif delta > 0.85 * travel:
            warnings.append("the working deflection uses more than 85 % of the travel to solid; keep 15 % in reserve")
    if warnings:
        out["warnings"] = warnings
    return out


def spring_centerline(d: float, L0: float, n: float, D: float, ends: str, left_hand: bool = False,
                      per_turn: int = 24) -> List[Tuple[float, float, float]]:
    """Points on the wire's centre line, from z = start to z = end, as (x, y, z)."""
    extra, end_coils, _ = {"closed_ground": (2.0, 2.0, 0.0), "closed": (3.0, 2.0, 1.0),
                           "open": (1.0, 0.0, 1.0)}[ends]
    pitch = (L0 - extra * d) / n
    # (turns, pitch) segments; ground ends start at z = 0 and are ground flat later
    segs = [(1.0, d), (n, pitch), (1.0, d)] if end_coils else [(n, pitch)]
    z0 = 0.0 if ends == "closed_ground" else d / 2.0
    R = D / 2.0
    pts = []
    turn, z = 0.0, z0
    hand = -1.0 if left_hand else 1.0
    for turns, p in segs:
        steps = max(int(math.ceil(turns * per_turn)), 2)
        for i in range(0 if not pts else 1, steps + 1):
            t = turns * i / steps
            ang = 2 * math.pi * (turn + t) * hand
            pts.append((R * math.cos(ang), R * math.sin(ang), z + p * t))
        turn += turns
        z += p * turns
    return pts


def spring_shape(App, d: float, L0: float, n: float, D: float, ends: str, left_hand: bool = False):
    import Part  # type: ignore

    pts = [App.Vector(*p) for p in spring_centerline(d, L0, n, D, ends, left_hand)]
    curve = Part.BSplineCurve()
    curve.interpolate(pts)
    path = Part.Wire(curve.toShape())
    tangent = curve.tangent(curve.FirstParameter)[0]
    circle = Part.Wire(Part.makeCircle(d / 2.0, pts[0], tangent))
    shape = path.makePipeShell([circle], True, True)
    if ends == "closed_ground":
        big = D + 2 * d
        shape = shape.common(Part.makeBox(2 * big, 2 * big, L0, App.Vector(-big, -big, 0)))
        if len(shape.Solids) == 1:
            shape = shape.Solids[0]
    if not shape.isValid():
        shape.fix(1e-7, 1e-7, 1e-7)
    return shape


# --------------------------------------------------------------------------------------------
# tools
# --------------------------------------------------------------------------------------------

def register(reg: ToolRegistry) -> None:
    from .modeling_tools import _input_in, _label, is_partdesign_feature, pd_base_feature

    @reg.tool(
        "draft",
        """
        Add a draft (taper) angle to faces of a solid, so a moulded or cast part releases from its mould.
        The faces turn about their line on the neutral face (often the parting plane or the base), leaning
        inward away from it. Inside a Body this is a PartDesign::Draft; a Part solid is wrapped in a new Body
        first (its base feature), since only PartDesign has a draft feature.
        """,
        {
            "object": string("Object (or Body) name or label."),
            "faces": array({"type": "string"}, "Faces to draft, e.g. ['Face1','Face2','Face3','Face4'].", minItems=1),
            "angle": num("Draft angle in degrees, typically 0.5 to 3."),
            "neutral_face": string("Planar face whose plane stays put, e.g. the base 'Face5'."),
            "reversed": boolean("Lean the faces outward instead of inward.", default=False),
            "label": string("Label for the new feature."),
        },
        required=["object", "faces", "angle", "neutral_face"],
        mutates=True,
        category="modify",
    )
    def draft(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        obj = ctx.get_shape_obj(a["object"])
        angle = float(a["angle"])
        if not 0 < angle < 45:
            raise ToolError("the draft angle is between 0 and 45 degrees")
        faces = parse_subelements(a["faces"], "Face")
        neutral = parse_subelements([a["neutral_face"]], "Face")[0]
        if neutral in faces:
            raise ToolError("the neutral face can't be one of the drafted faces")
        notes: List[str] = []
        body, base = pd_base_feature(ctx, obj)
        if body is None or not (is_partdesign_feature(obj) or obj.TypeId == "PartDesign::Body"):
            ctx.check_not_replaced(obj)
            frame = feature_frame(obj)
            source = _input_in(ctx, obj, frame)
            body = doc.addObject("PartDesign::Body", "Body")
            add_to_frame(body, frame)
            body.BaseFeature = source
            doc.recompute()
            base = next((o for o in body.Group if o.TypeId == "PartDesign::FeatureBase"), source)
            notes.append("%s is not in a Body, so a new Body %s with it as the base feature holds the draft"
                         % (obj.Name, body.Name))
        n_faces = len(base.Shape.Faces)
        bad = [f for f in faces + [neutral] if int(f[4:]) > n_faces]
        if bad:
            raise ToolError("%s has only %d faces; invalid: %s" % (base.Name, n_faces, ", ".join(bad)))
        face_plane(base.Shape, neutral)  # must be planar
        before = base.Shape.Volume
        feat = body.newObject("PartDesign::Draft", "Draft")
        feat.Base = (base, faces)
        feat.NeutralPlane = (base, [neutral])
        feat.Angle = angle
        feat.Reversed = bool(a["reversed"])
        doc.recompute()
        _label(feat, a.get("label"))
        out: Dict[str, Any] = {"created": ctx.later(feat), "faces": len(faces), "angle": angle}
        try:
            ok = feat.Shape.isValid() and not feat.Shape.isNull()
        except Exception:
            ok = False
        if ok:
            out["volume_change"] = r(feat.Shape.Volume - before, 3)
        else:
            out["warning"] = ("the draft failed: the drafted faces must meet the neutral face (or be cut by its "
                              "plane) and be planar, cylindrical or conical; try other faces or a smaller angle")
        if notes:
            out["notes"] = notes
        return out

    @reg.tool(
        "split",
        """
        Split a solid in two with a plane, for example to print a part in two halves or to see inside it. The
        result is two new solids (or only the side you keep); the original is hidden. The plane is a principal
        plane through 'point', or a planar face of the object, moved by 'offset' along its normal.
        """,
        {
            "object": string("Solid (or Body) name or label."),
            "plane": enum("Principal plane to split along.", list(PLANES)),
            "point": vec3("A point on the plane (default the origin)"),
            "face": string("Instead of plane: a planar face of the object whose plane splits it."),
            "offset": num("Move the plane along its normal (mm, default 0).", default=0.0),
            "keep": enum("Which side to keep: both (default), above (the normal's side) or below.",
                         ["both", "above", "below"], default="both"),
            "label": string("Label prefix for the new solids."),
        },
        required=["object"],
        mutates=True,
        category="modify",
    )
    def split(ctx: FreeCADContext, a: Dict[str, Any]):
        import Part  # type: ignore

        App = ctx.App
        doc = ctx.active_doc()
        obj = ctx.get_shape_obj(a["object"])
        if bool(a.get("plane")) == bool(a.get("face")):
            raise ToolError("give plane (XY, XZ or YZ) or face")
        shape = document_shape(obj)
        if not shape.Solids:
            raise ToolError("%s has no solid to split" % obj.Name)
        if a.get("face"):
            origin, normal = face_plane(shape, a["face"])
        else:
            origin, normal = ctx.vec(a.get("point")), App.Vector(*PLANES[a["plane"]])
        normal = normal.normalize()
        origin = origin + normal * float(a["offset"])
        size = shape.BoundBox.DiagonalLength * 2.0 + (origin - shape.BoundBox.Center).Length * 2.0 + 10.0
        rot = App.Rotation(App.Vector(0, 0, 1), normal)
        sides = {"above": 0.0, "below": -size}
        boxes = {}
        for side, z in sides.items():
            pl = App.Placement(origin + rot.multVec(App.Vector(-size / 2, -size / 2, z)), rot)
            boxes[side] = pl
            half = Part.makeBox(size, size, size)
            half.Placement = pl
            if shape.common(half).Volume < 1e-9:
                raise ToolError("the plane doesn't cut %s: all of it is %s the plane"
                                % (obj.Name, "below" if side == "above" else "above"))
        ctx.check_not_replaced(obj)
        frame = feature_frame(obj)
        source = _input_in(ctx, obj, frame)
        inv = frame_placement(frame).inverse()
        keep = ["above", "below"] if a["keep"] == "both" else [a["keep"]]
        created = []
        for side in keep:
            box = doc.addObject("Part::Box", "SplitHalfSpace")
            box.Length = box.Width = box.Height = size
            box.Placement = inv.multiply(boxes[side])
            add_to_frame(box, frame)
            part = doc.addObject("Part::Common", "Split")
            part.Base, part.Tool = source, box
            add_to_frame(part, frame)
            ctx.hide(box)
            part.Label = "%s (%s)" % (a.get("label") or obj.Label, side)
            created.append(part)
        ctx.hide(obj)
        doc.recompute()
        return {"created": [ctx.later(p) for p in created],
                "volumes": {side: r(p.Shape.Volume, 3) for side, p in zip(keep, created)},
                "plane": {"point": [r(c, 4) for c in origin], "normal": [r(c, 6) for c in normal]}}

    @reg.tool(
        "offset_solid",
        """
        Grow or shrink a whole solid by a distance on every face (Part::Offset), for example a clearance
        envelope around a part, a mould cavity, or a shrink allowance. Positive grows, negative shrinks. The
        original is hidden.
        """,
        {
            "object": string("Solid (or Body) name or label."),
            "distance": num("Offset in mm: positive grows, negative shrinks."),
            "join": enum("How convex edges are offset: arc (rounded, default) or intersection (sharp).",
                         ["arc", "intersection"], default="arc"),
            "label": string("Label for the new solid."),
        },
        required=["object", "distance"],
        mutates=True,
        category="modify",
    )
    def offset_solid(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        obj = ctx.get_shape_obj(a["object"])
        dist = float(a["distance"])
        if abs(dist) < 1e-6:
            raise ToolError("distance must not be zero")
        shape = document_shape(obj)
        if not shape.Solids:
            raise ToolError("%s has no solid to offset" % obj.Name)
        join = {"arc": 0, "intersection": 2}[a["join"]]
        try:
            trial = shape.makeOffsetShape(dist, 1e-6, join=join)
            ok = trial.isValid() and trial.Volume > 1e-9
        except Exception as exc:
            raise ToolError("the offset failed (%s); a negative offset larger than the thinnest wall or the smallest "
                            "concave radius can't be done" % exc)
        if not ok:
            raise ToolError("the offset gave no valid solid; with a negative offset, keep it smaller than half the "
                            "thinnest wall")
        ctx.check_not_replaced(obj)
        frame = feature_frame(obj)
        feat = doc.addObject("Part::Offset", "Offset")
        feat.Source = _input_in(ctx, obj, frame)
        feat.Value = dist
        feat.Join = "Intersection" if a["join"] == "intersection" else "Arc"
        feat.Mode = "Skin"
        feat.Fill = False
        feat.Intersection = False
        add_to_frame(feat, frame)
        ctx.hide(obj)
        _label(feat, a.get("label"))
        doc.recompute()
        bb = feat.Shape.BoundBox
        return {"created": ctx.later(feat), "volume_before": r(shape.Volume, 3), "volume_after": r(feat.Shape.Volume, 3),
                "size": [r(bb.XLength, 4), r(bb.YLength, 4), r(bb.ZLength, 4)]}

    @reg.tool(
        "spring",
        """
        Design and model a helical compression spring: its rate, solid length, stresses, buckling and
        natural frequency (Shigley, EN 13906-1), and, unless model=false, its solid with closed (and ground)
        ends. Give the wire diameter, one of outer/mean/inner diameter, the free length and the active coils;
        add load or deflection to check a working point. The spring stands on 'position' along +Z unless
        rotated.
        """,
        {
            "wire_diameter": num("Wire diameter d (mm)."),
            "outer_diameter": num("Outer diameter (mm)."),
            "mean_diameter": num("Mean coil diameter D (mm), instead of outer_diameter."),
            "inner_diameter": num("Inner diameter (mm), instead of outer_diameter."),
            "free_length": num("Free (unloaded) length L0 (mm)."),
            "active_coils": num("Number of active (working) coils."),
            "ends": enum("Ends: closed_ground (default; flat, square), closed (not ground) or open.",
                         list(SPRING_ENDS), default="closed_ground"),
            "material": enum("Spring wire.", list(SPRING_MATERIALS), default="music_wire"),
            "load": num("Check a working load (N)."),
            "deflection": num("Check a working deflection (mm), instead of load."),
            "left_hand": boolean("Coil left-handed.", default=False),
            "model": boolean("Model the spring's solid (default true); false only calculates.", default=True),
            "position": vec3("Centre of the spring's bottom end"),
            "rotation_axis": vec3("Rotation axis"),
            "rotation_angle": num("Rotation angle in degrees about rotation_axis."),
            "label": string("Label for the spring."),
        },
        required=["wire_diameter", "free_length", "active_coils"],
        mutates=True,
        category="create",
    )
    def spring(ctx: FreeCADContext, a: Dict[str, Any]):
        d = float(a["wire_diameter"])
        given = [k for k in ("outer_diameter", "mean_diameter", "inner_diameter") if a.get(k) is not None]
        if len(given) != 1:
            raise ToolError("give one of outer_diameter, mean_diameter or inner_diameter")
        value = float(a[given[0]])
        D = {"outer_diameter": value - d, "mean_diameter": value, "inner_diameter": value + d}[given[0]]
        out = spring_design(d, a["free_length"], a["active_coils"], D, a["ends"], a["material"], a.get("load"),
                            a.get("deflection"))
        if not a["model"]:
            return out
        App = ctx.App
        doc = ctx.active_doc(create=True)
        shape = spring_shape(App, d, float(a["free_length"]), float(a["active_coils"]), D, a["ends"],
                             bool(a["left_hand"]))
        feat = doc.addObject("Part::Feature", "Spring")
        feat.Shape = shape
        feat.Placement = ctx.placement(a.get("position"), a.get("rotation_axis"), a.get("rotation_angle"))
        feat.addProperty("App::PropertyString", "CopilotSpring", "Copilot", "Spring design (JSON)")
        feat.CopilotSpring = json.dumps({k: v for k, v in out.items() if k != "warnings"}, sort_keys=True)
        feat.Label = a.get("label") or "Spring d%s x %s" % (r(d, 3), r(float(a["free_length"]), 3))
        doc.recompute()
        out["created"] = ctx.later(feat)
        out["model_volume"] = r(shape.Volume, 2)
        return out
