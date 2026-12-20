"""The ``add_text`` tool: text and logos engraved into or embossed on a face.

Text on a flat face with a font file becomes a Draft ShapeString (sized by cap height, justified at
its anchor point) that a PartDesign Pocket / Pad cuts or adds inside a Body, or a ``Part::Extrusion``
with a ``Part::Cut`` / ``Part::Fuse`` for Part solids. Everything stays parametric: changing the
ShapeString's ``String`` with set_property changes the engraving, and the text stays aligned.

The built-in single-stroke font (:mod:`hershey`) and text wrapped around a cylinder are made as a
static tool solid (``TextTool``) and subtracted or added with ``Part::Cut`` / ``Part::Fuse`` or a
PartDesign Boolean. On a cylinder each glyph is laid on the tangent plane at its own angle and cut to
a uniform depth below the curved surface.

Logos (``logo``: a DXF or SVG file, read by :mod:`openfillet.drawing2d`) are scaled into a sketch on the
face, then pocketed or padded like text.

The new feature gets a ``CopilotText`` property with the design intent as JSON. The pure-Python
helpers at the top (argument checks, alignment, stroke widths) are unit-tested without FreeCAD.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import fonts, hershey
from .fc import FreeCADContext, add_to_frame, feature_frame, frame_placement, geo_parent, parse_subelements, r, rv
from .modeling_tools import _input_in, _label, _set_if, is_partdesign_feature, pd_base_feature
from .registry import ToolError, ToolRegistry, enum, num, string, vec2, vec3

MODES = ["engrave", "emboss"]
ALIGNS = ["center", "left", "right", "top", "bottom", "top-left", "top-right", "bottom-left", "bottom-right"]
WRAPS = ["around", "along"]
INTENT_PROPERTY = "CopilotText"
DEFAULT_HEIGHT = 5.0  # mm, cap height
DEFAULT_DEPTH = 0.5  # mm
DEFAULT_MIN_FEATURE = 0.4  # mm: a 0.4 mm FDM nozzle
STROKE_RATIO = 0.12  # default single-stroke groove width, as a fraction of the cap height
PLANE_TOLERANCE = 0.05  # mm: how far a position may be off the face (rounding)
MAX_CHARS = 200
MAX_LOGO_CURVES = 5000
FIT_TOLERANCE = 1e-3  # fraction of the text's area allowed outside the face (rounding)


def _mm(x: float) -> str:
    return ("%.2f" % x).rstrip("0").rstrip(".")


# ----------------------------------------------------------------------
# arguments, alignment and estimates (pure Python)
# ----------------------------------------------------------------------

@dataclass
class TextSpec:
    text: str
    mode: str
    height: float
    depth: float
    font: str  # as given ('' for the default)
    single_stroke: bool
    stroke_width: Optional[float]
    align: str
    offset: Tuple[float, float]
    rotation: float
    margin: float
    min_feature: float
    wrap: str


def split_align(align: str) -> Tuple[str, str]:
    """'top-left' -> ('top', 'left'); 'center' -> ('middle', 'center'); 'right' -> ('middle', 'right')."""
    v, h = "middle", "center"
    for part in (align or "center").lower().split("-"):
        if part in ("top", "bottom"):
            v = part
        elif part in ("left", "right"):
            h = part
    return v, h


def justification(align: str) -> str:
    """The Draft ShapeString Justification for an alignment: 'top-left' -> 'Top-Left'."""
    v, h = split_align(align)
    return "%s-%s" % (v.capitalize(), h.capitalize())


def align_shift(align: str, box: Tuple[float, float, float, float]) -> Tuple[float, float]:
    """Translation that puts the aligned point of ``box`` (xmin, ymin, xmax, ymax) at the origin, as
    ShapeString's justification does: 'left' puts the left edge there, 'top' the top edge."""
    v, h = split_align(align)
    x0, y0, x1, y1 = box
    dx = -x0 if h == "left" else -x1 if h == "right" else -(x0 + x1) / 2.0
    dy = -y0 if v == "bottom" else -y1 if v == "top" else -(y0 + y1) / 2.0
    return dx, dy


def anchor_in_box(align: str, box: Tuple[float, float, float, float], margin: float) -> Tuple[float, float]:
    """Where the text's aligned point goes in a face whose extent is ``box``: the middle, or ``margin``
    in from the edges named by the alignment."""
    v, h = split_align(align)
    x0, y0, x1, y1 = box
    x = x0 + margin if h == "left" else x1 - margin if h == "right" else (x0 + x1) / 2.0
    y = y0 + margin if v == "bottom" else y1 - margin if v == "top" else (y0 + y1) / 2.0
    return x, y


def equivalent_width(area: float, perimeter: float) -> float:
    """Width of the rectangle with this area and perimeter: about the stroke width of a letter (a
    long stroke w wide gives w, a ring gives its width, a dot of diameter d about 0.8 d)."""
    if area <= 0 or perimeter <= 0:
        return 0.0
    return (perimeter - math.sqrt(max(0.0, perimeter * perimeter - 16.0 * area))) / 4.0


def fit_height(height: float, size: Tuple[float, float], room: Tuple[float, float]) -> float:
    """The largest cap height (rounded down to 0.1 mm) at which text of ``size`` (made at ``height``)
    fits in ``room``."""
    sx = room[0] / size[0] if size[0] > 0 else float("inf")
    sy = room[1] / size[1] if size[1] > 0 else float("inf")
    return max(0.0, math.floor(height * min(sx, sy) * 10.0) / 10.0)


def _num(a: Dict[str, Any], key: str, default: Optional[float]) -> Optional[float]:
    v = a.get(key)
    return default if v is None else float(v)


def resolve_text(a: Dict[str, Any], cylinder: bool = False) -> TextSpec:
    """Check the text arguments and fill in the defaults."""
    text = a.get("text")
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    text = text.strip("\r\n")
    if "\n" in text or "\r" in text:
        raise ToolError("add_text makes one line of text; call it once per line, moving each line with offset "
                        "(e.g. offset [0, -1.6 * height] for the next line)")
    if not text.strip():
        raise ToolError("text is empty")
    if len(text) > MAX_CHARS:
        raise ToolError("text is %d characters long; at most %d per call" % (len(text), MAX_CHARS))
    mode = (a.get("mode") or "engrave").lower()
    if mode not in MODES:
        raise ToolError("unknown mode %r; use engrave (cut into the face) or emboss (raised)" % mode)
    height = _num(a, "height", DEFAULT_HEIGHT)
    depth = _num(a, "depth", DEFAULT_DEPTH)
    if height <= 0:
        raise ToolError("height (the cap height in mm) must be positive")
    if depth <= 0:
        raise ToolError("depth must be positive")
    font = (a.get("font") or "").strip()
    single = fonts.is_single_stroke(font)
    stroke = _num(a, "stroke_width", None)
    if stroke is not None:
        if not single:
            raise ToolError("stroke_width only applies to font='single-stroke' (outline fonts have their own "
                            "stroke widths; choose height or a bolder font)")
        if stroke <= 0:
            raise ToolError("stroke_width must be positive")
        if stroke > height / 2.0:
            raise ToolError("stroke_width %s mm is more than half the text height %s mm: the letters would fill in"
                            % (_mm(stroke), _mm(height)))
    elif single:
        stroke = round(height * STROKE_RATIO, 3)
    align = (a.get("align") or "center").lower()
    if align not in ALIGNS:
        raise ToolError("unknown align %r; use one of %s" % (align, ", ".join(ALIGNS)))
    off = a.get("offset") or [0.0, 0.0]
    if len(off) != 2:
        raise ToolError("offset is [dx, dy] in mm along the text's direction and its up direction")
    rotation = _num(a, "rotation", 0.0) or 0.0
    if cylinder and abs(rotation) > 1e-9:
        raise ToolError("rotation applies to flat faces; on a cylindrical face use wrap='around' (text runs "
                        "around the axis) or wrap='along' (text runs along it)")
    margin = _num(a, "margin", None)
    if margin is None:
        margin = height / 2.0
    if margin < 0:
        raise ToolError("margin cannot be negative")
    min_feature = _num(a, "min_feature", DEFAULT_MIN_FEATURE)
    if min_feature < 0:
        raise ToolError("min_feature cannot be negative (0 turns the check off)")
    wrap = (a.get("wrap") or "around").lower()
    if wrap not in WRAPS:
        raise ToolError("unknown wrap %r; use around or along" % wrap)
    return TextSpec(text=text, mode=mode, height=height, depth=depth, font=font, single_stroke=single,
                    stroke_width=stroke, align=align, offset=(float(off[0]), float(off[1])), rotation=rotation,
                    margin=margin, min_feature=min_feature, wrap=wrap)


def thin_warning(spec_mode: str, stroke: float, min_feature: float, height: float, what: str = "text",
                 single: bool = False) -> Optional[str]:
    """A warning when strokes are narrower than the process makes reliably, with a size that would work."""
    if min_feature <= 0 or stroke <= 0 or stroke >= min_feature - 1e-9:
        return None
    if single:
        return ("the grooves are %s mm wide, less than min_feature %s mm: use stroke_width %s or more (the "
                "nozzle or the tool's diameter)" % (_mm(stroke), _mm(min_feature), _mm(min_feature)))
    need = math.ceil(height * min_feature / stroke * 2.0 - 1e-6) / 2.0
    kind = "raised strokes" if spec_mode == "emboss" else "engraved strokes"
    return ("the %s's thinnest %s are about %s mm wide, less than min_feature %s mm, so they may not print or "
            "cut cleanly: make it %s mm tall or more%s" % (
                what, kind, _mm(stroke), _mm(min_feature), _mm(need),
                ", or use a bolder font" if what == "text" else ""))


# ----------------------------------------------------------------------
# fonts and glyph shapes (FreeCAD)
# ----------------------------------------------------------------------

def resolve_font(ctx: FreeCADContext, spec: TextSpec) -> Tuple[Optional[str], str, List[str]]:
    """(font file or None for the single-stroke font, how to name it in the result, notes)."""
    if spec.single_stroke:
        return None, "single-stroke (Hershey Simplex)", []
    resource = ctx.App.getResourceDir()
    if fonts.is_default(spec.font):
        path = fonts.default_font(resource)
        if path:
            return path, "osifont", []
        spec.single_stroke = True
        spec.stroke_width = round(spec.height * STROKE_RATIO, 3)
        return None, "single-stroke (Hershey Simplex)", [
            "FreeCAD's osifont was not found in this installation, so the built-in single-stroke font was used"]
    if fonts.looks_like_path(spec.font):
        from .io_tools import resolve_path

        path = resolve_path(ctx, spec.font)
        if os.path.splitext(path)[1].lower() not in fonts.FONT_EXTENSIONS:
            raise ToolError("%s is not a TrueType or OpenType font (.ttf, .otf)" % spec.font)
        if not os.path.isfile(path):
            raise ToolError("font file %s does not exist" % spec.font)
        return path, os.path.basename(path), []
    dirs = [d for d in [getattr(ctx, "file_root", None), fonts.freecad_font_dir(resource)] if d]
    dirs += fonts.system_font_dirs()
    try:
        path = fonts.find_font(spec.font, dirs)
    except fonts.FontNotFound as exc:
        raise ToolError("%s. Give another family name, a .ttf/.otf file, leave font out for FreeCAD's osifont, "
                        "or use font='single-stroke'" % exc)
    return path, os.path.basename(path), []


def _wire_signature(wires) -> Tuple[Any, ...]:
    if not wires:
        return ()
    edges = sum(len(w.Edges) for w in wires)
    xs = [w.BoundBox for w in wires]
    return (len(wires), edges, round(max(b.XMax for b in xs) - min(b.XMin for b in xs), 2),
            round(max(b.YMax for b in xs) - min(b.YMin for b in xs), 2))


def missing_glyphs(font: str, text: str) -> List[str]:
    """Characters ``font`` has no glyph for: FreeType draws them as the font's 'missing' box (or as
    nothing), so they are found by comparing with the box drawn for a character no font has."""
    import Part  # type: ignore

    chars: List[str] = []
    for ch in text:
        if not ch.isspace() and ch not in chars:
            chars.append(ch)
    if not chars:
        return []
    try:
        notdef = _wire_signature(Part.makeWireString("\uffff", font, 10.0, 0.0)[0])
        drawn = Part.makeWireString("".join(chars), font, 10.0, 0.0)
    except Exception as exc:
        raise ToolError("FreeCAD cannot read the font %s: %s" % (os.path.basename(font), exc))
    out = []
    for ch, wires in zip(chars, drawn):
        sig = _wire_signature(wires)
        if not sig or (notdef and sig == notdef):
            out.append(ch)
    return out


def _font_glyph_faces(font: str, text: str, height: float) -> List[Any]:
    """One face (or compound of faces) per visible character, cap height ``height``, baseline y = 0."""
    import Part  # type: ignore

    size = 10.0
    ref = Part.makeWireString("H", font, size, 0.0)[0]
    cap = max(w.BoundBox.YMax for w in ref) if ref else 0.0
    if cap <= 1e-9:
        raise ToolError("cannot measure the cap height of %s (it has no 'H')" % os.path.basename(font))
    scale = height / cap
    out = []
    for wires in Part.makeWireString(text, font, size, 0.0):
        if not wires:
            continue
        try:
            face = Part.makeFace([w.copy() for w in wires], "Part::FaceMakerBullseye")
        except Exception:
            continue
        face.scale(scale)
        if face.Faces:
            out.append(face)
    return out


def _stadium(Part, V, a, b, rad: float):
    d = b - a
    if d.Length < 1e-9:
        return Part.Face(Part.Wire(Part.makeCircle(rad, a)))
    d.normalize()
    n = V(-d.y, d.x, 0)
    p1, p2, p3, p4 = a + n * rad, b + n * rad, b - n * rad, a - n * rad
    edges = [Part.LineSegment(p1, p2).toShape(), Part.Arc(p2, b + d * rad, p3).toShape(),
             Part.LineSegment(p3, p4).toShape(), Part.Arc(p4, a - d * rad, p1).toShape()]
    return Part.Face(Part.Wire(edges))


def stroke_region(strokes: Sequence[Sequence[Tuple[float, float]]], width: float):
    """The area a tool of diameter ``width`` sweeps following the strokes (one glyph): a face, or a
    compound of faces."""
    import FreeCAD as App  # type: ignore
    import Part  # type: ignore

    V = App.Vector
    rad = width / 2.0
    pieces = []
    for st in strokes:
        pts: List[Any] = []
        for x, y in st:
            p = V(float(x), float(y), 0.0)
            if not pts or (p - pts[-1]).Length > 1e-9:
                pts.append(p)
        if len(pts) == 1:
            pieces.append(_stadium(Part, V, pts[0], pts[0], rad))
        for p, q in zip(pts, pts[1:]):
            pieces.append(_stadium(Part, V, p, q, rad))
    if not pieces:
        return None
    if len(pieces) == 1:
        return pieces[0]
    fused = pieces[0].fuse(pieces[1:])
    try:
        bound = [e for e in fused.Edges if len(fused.ancestorsOfType(e, Part.Face)) == 1]
        wires = [Part.Wire(group) for group in Part.sortEdges(bound)]
        face = Part.makeFace(wires, "Part::FaceMakerBullseye")
        if face.isValid() and abs(face.Area - fused.Area) <= 1e-6 * max(1.0, fused.Area):
            return face
    except Exception:
        pass
    return Part.makeCompound(fused.Faces)  # pragma: no cover - the split faces cover the same area


def _hershey_glyph_faces(text: str, height: float, width: float) -> List[Any]:
    glyphs, _advance = hershey.layout(text, height)
    out = []
    for g in glyphs:
        region = stroke_region(g, width)
        if region is not None:
            out.append(region)
    return out


def glyph_faces(spec: TextSpec, font: Optional[str]) -> List[Any]:
    """Per-character 2D shapes in text coordinates, aligned at the origin as ShapeString justifies:
    horizontally by the ink, vertically by the cap height (baseline 0, cap top ``height``)."""
    import FreeCAD as App  # type: ignore

    if font is None:
        faces = _hershey_glyph_faces(spec.text, spec.height, spec.stroke_width or spec.height * STROKE_RATIO)
    else:
        faces = _font_glyph_faces(font, spec.text, spec.height)
    if not faces:
        raise ToolError("the text %r has no visible characters" % spec.text)
    x0 = min(f.BoundBox.XMin for f in faces)
    x1 = max(f.BoundBox.XMax for f in faces)
    dx, dy = align_shift(spec.align, (x0, 0.0, x1, spec.height))
    for f in faces:
        f.translate(App.Vector(dx, dy, 0))
    return faces


def stroke_estimate(shape) -> float:
    """The narrowest stroke among the faces of ``shape`` (see equivalent_width)."""
    widths = [equivalent_width(f.Area, sum(e.Length for e in f.Edges)) for f in shape.Faces]
    widths = [w for w in widths if w > 0]
    return min(widths) if widths else 0.0


# ----------------------------------------------------------------------
# where the text goes
# ----------------------------------------------------------------------

def _selected_face(ctx: FreeCADContext, obj_ref: Optional[str]) -> Tuple[str, str]:
    from .document_tools import _selection

    for item in _selection(ctx):
        if obj_ref and obj_ref not in (item.get("object"), item.get("label")):
            continue
        for el in item.get("elements") or []:
            if str(el).startswith("Face"):
                return item["object"], str(el).split(".")[-1]
    if obj_ref:
        raise ToolError("give 'face' (e.g. Face6; see get_topology) or select a face of %s" % obj_ref)
    raise ToolError("give 'object' and 'face' (see get_topology), or select a face first")


def _target(ctx: FreeCADContext, a: Dict[str, Any]):
    obj_ref, face_ref = a.get("object"), a.get("face")
    if not face_ref:
        obj_ref, face_ref = _selected_face(ctx, obj_ref)
    elif not obj_ref:
        raise ToolError("give 'object' together with 'face'")
    obj = ctx.get_shape_obj(obj_ref)
    if obj.TypeId.startswith("Sketcher::") or not obj.Shape.Solids:
        raise ToolError("%s is not a solid; give a Body or a solid object" % obj.Name)
    face_name = parse_subelements([face_ref], "Face")[0]
    shape = ctx.shape_of(obj)
    try:
        face = shape.getElement(face_name)
    except Exception:
        raise ToolError("%s has no %s (it has %d faces; see get_topology)" % (obj.Name, face_name, len(shape.Faces)))
    return obj, face_name, face


def _rotation(App, x, y, z):
    return App.Rotation(x, y, z, "ZXY")


def _optimal_box(shape):
    fn = getattr(shape, "optimalBoundingBox", None)
    if fn is not None:
        try:
            return fn()
        except Exception:  # pragma: no cover
            pass
    return shape.BoundBox


class PlaneFrame:
    """The text's frame on a flat face: ``x`` along the text, ``y`` up, ``z`` out of the face, origin at
    the text's anchor point; :attr:`placement` maps text coordinates to the document."""

    def __init__(self, ctx: FreeCADContext, face, face_name: str, obj, spec: TextSpec, position) -> None:
        from .io2d import view_frame

        App = ctx.App
        center = face.CenterOfMass
        u, v = face.Surface.parameter(center)
        n = face.normalAt(u, v)
        n.normalize()
        fr = view_frame(ctx, n)
        rot = App.Rotation(n, spec.rotation)
        x, y = rot.multVec(fr.x), rot.multVec(fr.y)
        base = App.Placement(center, _rotation(App, x, y, n))
        local = face.copy()
        local.transformShape(base.inverse().toMatrix())
        bb = _optimal_box(local)
        self.box = (bb.XMin, bb.YMin, bb.XMax, bb.YMax)  # the face in the text's directions, about its centre
        if position is not None:
            p = ctx.vec(position)
            off = p.sub(center).dot(n)
            if abs(off) > PLANE_TOLERANCE:
                raise ToolError(
                    "position %s is %s mm from the plane of %s of %s (normal %s), so it is not on that face. Face "
                    "names change after every feature: look the face up again with get_topology."
                    % (rv(p, 3), _mm(abs(off)), face_name, obj.Name, rv(n, 3)))
            q = base.inverse().multVec(p - n * off)
            ax, ay = q.x, q.y
        else:
            ax, ay = anchor_in_box(spec.align, self.box, spec.margin)
        ax += spec.offset[0]
        ay += spec.offset[1]
        self.anchor2d = (ax, ay)
        self.origin = center + x * ax + y * ay
        self.x, self.y, self.z = x, y, n
        self.placement = App.Placement(self.origin, _rotation(App, x, y, n))

    def describe(self) -> Dict[str, Any]:
        return {"anchor": rv(self.origin), "text_direction": rv(self.x), "up": rv(self.y), "normal": rv(self.z)}


class CylinderFrame:
    """Text on the outside of a cylindrical face, in unrolled coordinates: X along the text, Y up, both in
    mm on the surface; around the axis (wrap 'around', up = the axis) or along it ('along')."""

    def __init__(self, ctx: FreeCADContext, face, face_name: str, obj, spec: TextSpec, position) -> None:
        App = ctx.App
        V = App.Vector
        surf = face.Surface
        a = V(surf.Axis)
        a.normalize()
        # 'up' along the axis: towards +Z, else +Y, else +X
        for ref in (V(0, 0, 1), V(0, 1, 0), V(1, 0, 0)):
            d = a.dot(ref)
            if abs(d) > 1e-6:
                if d < 0:
                    a = a * -1.0
                break
        self.C, self.a, self.R = V(surf.Center), a, float(surf.Radius)
        cm = face.CenterOfMass
        rad_cm = self._radial(cm)
        # convex if the face's normal points away from the axis (checked at a point on the face: the centre
        # of mass of a full cylinder is on its axis)
        u0, u1, v0, v1 = face.ParameterRange
        um, vm = (u0 + u1) / 2.0, (v0 + v1) / 2.0
        if face.normalAt(um, vm).dot(self._radial(face.valueAt(um, vm))) < 0:
            raise ToolError("%s of %s is the inside of a bore or a concave fillet; text on cylinders goes on "
                            "outer (convex) faces only" % (face_name, obj.Name))
        if position is not None:
            p = ctx.vec(position)
            rad = self._radial(p)
            if rad.Length < 1e-9 or abs(rad.Length - self.R) > PLANE_TOLERANCE:
                raise ToolError("position %s is %s mm from the surface of %s of %s (radius %s), so it is not on that "
                                "face. Look the face up again with get_topology." % (
                                    rv(p, 3), _mm(abs(rad.Length - self.R)), face_name, obj.Name, _mm(self.R)))
            r0 = rad
            z0 = (p - self.C).dot(a)
        else:
            r0 = rad_cm if rad_cm.Length > 0.1 * self.R else None
            if r0 is None:  # a full cylinder: the side facing the front view (-Y), else the top
                for d in (V(0, -1, 0), V(0, 0, 1), V(1, 0, 0)):
                    pr = d - a * d.dot(a)
                    if pr.Length > 0.1:
                        r0 = pr
                        break
            z0 = None
        r0.normalize()
        self.r0 = r0
        self.t = a.cross(r0)  # the direction of increasing angle
        # the face's extent: angles relative to r0 and positions along the axis
        angles, zs = [], []
        for e in face.Edges:
            for p in e.discretize(48):
                zs.append((p - self.C).dot(a))
                rad = self._radial(p)
                if rad.Length > 1e-9:
                    angles.append(math.atan2(rad.dot(self.t), rad.dot(r0)))
        self.zmin, self.zmax = min(zs), max(zs)
        full = (max(angles) - min(angles)) > 2 * math.pi - 0.2 if angles else True
        self.full = full
        self.amin, self.amax = (-math.pi, math.pi) if full else (min(angles), max(angles))
        if z0 is None:
            z0 = 0.0
            fixed = False
        else:
            fixed = True
        self.wrap = spec.wrap
        # the face in unrolled coordinates about (angle 0, axial z0 or 0)
        arc = (self.amin * self.R, self.amax * self.R)
        ax_range = (self.zmin - z0, self.zmax - z0)
        if self.wrap == "around":
            self.box = (arc[0], ax_range[0], arc[1], ax_range[1])
        else:
            self.box = (ax_range[0], -arc[1], ax_range[1], -arc[0])
        if fixed:
            ax, ay = 0.0, 0.0
        else:
            ax, ay = anchor_in_box(spec.align, self.box, spec.margin)
            if self.wrap == "around" and full:
                ax = 0.0  # a full circle has no left or right edge: the text starts or ends at the front
            if self.wrap == "along" and full:
                ay = 0.0
        self.z0 = z0
        self.anchor2d = (ax + spec.offset[0], ay + spec.offset[1])

    def _radial(self, p):
        d = p - self.C
        return d - self.a * d.dot(self.a)

    def angle_axial(self, X: float, Y: float) -> Tuple[float, float]:
        """(angle from r0, position along the axis) of an unrolled point."""
        if self.wrap == "around":
            return X / self.R, self.z0 + Y
        return -Y / self.R, self.z0 + X

    def radial(self, theta: float):
        return self.r0 * math.cos(theta) + self.t * math.sin(theta)

    def point(self, X: float, Y: float, rho: Optional[float] = None):
        theta, z = self.angle_axial(X, Y)
        return self.C + self.a * z + self.radial(theta) * (self.R if rho is None else rho)

    def tangent_axes(self, theta: float):
        """(right, up, out) at the angle ``theta``."""
        out = self.radial(theta)
        tang = self.a.cross(out)
        if self.wrap == "around":
            return tang, self.a, out
        return self.a, tang * -1.0, out

    def describe(self) -> Dict[str, Any]:
        theta, z = self.angle_axial(*self.anchor2d)
        return {"anchor": rv(self.point(*self.anchor2d)), "axis": rv(self.a), "radius": r(self.R),
                "wrap": self.wrap, "anchor_angle_deg": r(math.degrees(theta), 2)}


# ----------------------------------------------------------------------
# building the features
# ----------------------------------------------------------------------

def _workflow(ctx: FreeCADContext, obj):
    """(body, base feature) for PartDesign targets, else (None, None)."""
    body, base = pd_base_feature(ctx, obj)
    if body is not None and (obj.TypeId == "PartDesign::Body" or is_partdesign_feature(obj)):
        return body, base
    ctx.check_not_replaced(obj)
    return None, None


def _container(obj, body):
    return body if body is not None else feature_frame(obj)


def _local(placement, container):
    """A document placement in ``container``'s coordinates."""
    return frame_placement(container).inverse().multiply(placement)


def make_shapestring(ctx: FreeCADContext, container, body, spec: TextSpec, font: str, placement):
    """A Draft ShapeString in ``container`` (a Body, App::Part or None), justified at ``placement``."""
    from draftobjects.shapestring import ShapeString  # type: ignore

    doc = ctx.active_doc()
    ss = doc.addObject("Part::Part2DObjectPython", "ShapeString")
    ShapeString(ss)
    if ctx.gui_available:
        try:
            from draftviewproviders.view_shapestring import ViewProviderShapeString  # type: ignore

            ViewProviderShapeString(ss.ViewObject)
        except Exception:  # pragma: no cover - the object works without its view provider
            pass
    if body is not None:
        body.addObject(ss)
    else:
        add_to_frame(ss, container)
    ss.String = spec.text
    ss.FontFile = font
    ss.Size = spec.height
    _set_if(ss, "ScaleToSize", True)
    _set_if(ss, "JustificationReference", "Cap Height")
    _set_if(ss, "Justification", justification(spec.align))
    _set_if(ss, "MakeFace", True)
    ss.Placement = _local(placement, container)
    ss.Label = "Text " + spec.text[:40]
    ss.recompute()
    if ss.Shape.isNull() or not ss.Shape.Faces:
        raise ToolError("the font %s made no shapes for %r" % (os.path.basename(font), spec.text))
    return ss


def make_sketch(ctx: FreeCADContext, container, body, geos: List[Any], placement, label: str):
    doc = ctx.active_doc()
    if body is not None:
        sk = body.newObject("Sketcher::SketchObject", "LogoSketch")
    else:
        sk = doc.addObject("Sketcher::SketchObject", "LogoSketch")
        add_to_frame(sk, container)
    sk.Placement = _local(placement, container)
    sk.addGeometry(geos, False)
    sk.Label = label
    sk.recompute()
    return sk


def _from_profile(ctx: FreeCADContext, a, mode: str, depth: float, target, body, profile) -> Dict[str, Any]:
    """Pocket / Pad (PartDesign) or Extrusion + Cut / Fuse (Part) of a ShapeString or sketch."""
    doc = ctx.active_doc()
    if body is not None:
        feat = body.newObject("PartDesign::Pocket" if mode == "engrave" else "PartDesign::Pad",
                              "Engraving" if mode == "engrave" else "Embossing")
        feat.Profile = profile
        feat.Length = depth
        ctx.hide(profile)
        _label(feat, a.get("label"))
        doc.recompute()
        if feat.BaseFeature is None:
            raise ToolError("the new feature has no base feature in %s" % body.Name)
        return {"feature": feat, "before": feat.BaseFeature.Shape, "after": feat.Shape,
                "edit": {"depth": "%s.Length" % feat.Name}}
    frame = feature_frame(target)
    ext = doc.addObject("Part::Extrusion", "TextExtrude")
    ext.Base = profile
    add_to_frame(ext, frame)
    ext.DirMode = "Normal"
    ext.LengthFwd = depth
    ext.Solid = True
    ext.Reversed = mode == "engrave"
    feat = doc.addObject("Part::Cut" if mode == "engrave" else "Part::Fuse",
                         "Engraving" if mode == "engrave" else "Embossing")
    feat.Base, feat.Tool = _input_in(ctx, target, frame), ext
    add_to_frame(feat, frame)
    _set_if(feat, "Refine", True)
    ctx.hide(profile, ext, target)
    _label(feat, a.get("label"))
    doc.recompute()
    return {"feature": feat, "before": feat.Base.Shape, "after": feat.Shape, "tool": ext.Name,
            "edit": {"depth": "%s.LengthFwd" % ext.Name}}


def _from_solid(ctx: FreeCADContext, a, mode: str, target, body, solid) -> Dict[str, Any]:
    """A static tool solid (document coordinates) cut from or fused to the target."""
    doc = ctx.active_doc()
    tool = doc.addObject("Part::Feature", "TextTool")
    tool.Shape = solid
    if body is not None:
        feat = body.newObject("PartDesign::Boolean", "Engraving" if mode == "engrave" else "Embossing")
        feat.addObjects([tool])
        # FreeCAD 1.0 moves the tool into the Body (Body coordinates); later versions keep it outside.
        if geo_parent(tool) is not None:
            tool.Placement = frame_placement(body).inverse().multiply(tool.Placement)
        feat.Type = "Cut" if mode == "engrave" else "Fuse"
        ctx.hide(tool)
        _label(feat, a.get("label"))
        doc.recompute()
        if feat.BaseFeature is None:
            raise ToolError("the new feature has no base feature in %s" % body.Name)
        return {"feature": feat, "before": feat.BaseFeature.Shape, "after": feat.Shape, "tool": tool.Name}
    frame = feature_frame(target)
    tool.Placement = frame_placement(frame).inverse().multiply(tool.Placement)
    add_to_frame(tool, frame)
    feat = doc.addObject("Part::Cut" if mode == "engrave" else "Part::Fuse",
                         "Engraving" if mode == "engrave" else "Embossing")
    feat.Base, feat.Tool = _input_in(ctx, target, frame), tool
    add_to_frame(feat, frame)
    _set_if(feat, "Refine", True)
    ctx.hide(target, tool)
    _label(feat, a.get("label"))
    doc.recompute()
    return {"feature": feat, "before": feat.Base.Shape, "after": feat.Shape, "tool": tool.Name}


def _verify(built: Dict[str, Any], mode: str, expected: Optional[float], warnings: List[str]) -> Dict[str, Any]:
    before, after = built["before"], built["after"]
    if after.isNull() or not after.isValid():
        raise ToolError("the %s produced an invalid solid; try a larger height, a smaller depth or another font"
                        % ("engraving" if mode == "engrave" else "embossing"))
    change = (before.Volume - after.Volume) if mode == "engrave" else (after.Volume - before.Volume)
    if change <= max(1e-9, before.Volume * 1e-9):
        raise ToolError("the %s changed no material: check that the face belongs to the solid"
                        % ("engraving" if mode == "engrave" else "embossing"))
    if len(after.Solids) > len(before.Solids):
        if mode == "engrave":
            raise ToolError("the engraving cuts through the part, leaving %d loose pieces: use a smaller depth"
                            % (len(after.Solids) - len(before.Solids)))
        raise ToolError("the embossed text does not touch the part (%d separate solids)"
                        % (len(after.Solids) - len(before.Solids)))
    key = "removed_volume" if mode == "engrave" else "added_volume"
    out: Dict[str, Any] = {key: r(change, 3)}
    if expected and change < 0.9 * expected:
        warnings.append("only %d%% of the expected volume was %s: part of the %s is over a hole or an edge, or the "
                        "part is thinner than the depth there" % (
                            int(round(100 * change / expected)), "removed" if mode == "engrave" else "added",
                            "text" if built.get("kind") != "logo" else "logo"))
    return out


def _store_intent(feat, intent: Dict[str, Any]) -> None:
    if not hasattr(feat, INTENT_PROPERTY):
        feat.addProperty("App::PropertyString", INTENT_PROPERTY, "Copilot",
                         "Text or logo recorded by OpenFillet (JSON)")
    setattr(feat, INTENT_PROPERTY, json.dumps(intent, separators=(",", ":")))


def _check_fit_plane(face, face_name: str, obj, region, frame: PlaneFrame, spec_height: float, margin: float,
                     what: str) -> None:
    """Refuse text that runs off the face (or over a hole in it)."""
    area = region.Area
    inside = region.common(face).Area
    if area - inside <= max(FIT_TOLERANCE * area, 1e-6):
        return
    loc = region.copy()
    loc.transformShape(frame.placement.inverse().toMatrix())
    bb = loc.BoundBox
    fx0, fy0, fx1, fy1 = frame.box
    size = (bb.XLength, bb.YLength)
    room = (fx1 - fx0 - 2 * margin, fy1 - fy0 - 2 * margin)
    msg = ("the %s does not fit on %s of %s: it is %s x %s mm, and %s%% of it lies outside the face (or over a hole "
           "in it). The face is %s x %s mm in the text's directions" % (
               what, face_name, obj.Name, _mm(size[0]), _mm(size[1]), int(math.ceil(100 * (area - inside) / area)),
               _mm(fx1 - fx0), _mm(fy1 - fy0)))
    if what == "text" and room[0] > 0 and room[1] > 0:
        h = fit_height(spec_height, size, room)
        if h > 0:
            msg += "; at height %s mm it would fit (with margin %s)" % (_mm(h), _mm(margin))
    raise ToolError(msg + ". Make it smaller, move it (position, offset, align) or choose a larger face.")


def _wrapped_solid(ctx: FreeCADContext, frame: CylinderFrame, blocks: List[Any], mode: str, depth: float,
                   face, face_name: str, obj, what: str):
    """The tool solid for text on a cylinder: each block (a glyph, or the whole line for wrap='along') is laid
    on the tangent plane at its own angle, pushed in along that plane's normal and cut to a shell between the
    surface and ``depth`` below it (engrave) or above it (emboss)."""
    import Part  # type: ignore

    App = ctx.App
    V = App.Vector
    R = frame.R
    if mode == "engrave":
        r_in, r_out = R - depth, R + min(0.2, depth)  # starts just outside the surface
    else:
        r_in, r_out = R - min(0.1, depth / 2.0), R + depth
    if r_in <= 0:
        raise ToolError("depth %s mm is more than the cylinder's radius %s mm" % (_mm(depth), _mm(R)))
    # Fit: every outline point must lie on the face.
    xs = [b.BoundBox.XMin for b in blocks] + [b.BoundBox.XMax for b in blocks]
    ys = [b.BoundBox.YMin for b in blocks] + [b.BoundBox.YMax for b in blocks]
    span_x, span_y = max(xs) - min(xs), max(ys) - min(ys)
    around = span_x if frame.wrap == "around" else span_y
    if around > 2 * math.pi * R * 0.97:
        raise ToolError("the %s is %s mm long, but the circumference of %s is only %s mm: make it smaller" % (
            what, _mm(around), face_name, _mm(2 * math.pi * R)))
    tol = max(1e-3, R * 1e-5)
    outside = 0
    for b in blocks:
        for e in b.Edges:
            for p in e.discretize(12):
                q = frame.point(p.x, p.y)
                if not face.isInside(q, tol, True):
                    outside += 1
    if outside:
        fx0, fy0, fx1, fy1 = frame.box
        raise ToolError(
            "the %s does not fit on %s of %s: it is %s x %s mm (unrolled), the face is %s mm along the axis%s. Make it "
            "smaller, move it (position, offset, align) or choose another face." % (
                what, face_name, obj.Name, _mm(span_x), _mm(span_y), _mm(frame.zmax - frame.zmin),
                "" if frame.full else " and %s mm around" % _mm((frame.amax - frame.amin) * R)))
    prisms = []
    for b in blocks:
        bb = b.BoundBox
        xc, yc = (bb.XMin + bb.XMax) / 2.0, (bb.YMin + bb.YMax) / 2.0
        half = (bb.XLength if frame.wrap == "around" else bb.YLength) / 2.0
        if half >= r_in:
            raise ToolError("a character is %s mm wide, too wide to wrap onto a %s mm radius; make the text smaller"
                            % (_mm(2 * half), _mm(R)))
        theta, z = frame.angle_axial(xc, yc)
        right, up, out = frame.tangent_axes(theta)
        rp = r_out + 0.01
        origin = frame.C + frame.a * z + out * rp
        pl = App.Placement(origin, _rotation(App, right, up, out)).multiply(App.Placement(V(-xc, -yc, 0), App.Rotation()))
        placed = b.copy()
        placed.Placement = pl.multiply(placed.Placement)
        length = rp - math.sqrt(r_in * r_in - half * half) + 0.01
        prisms.append(placed.extrude(out * -length))
    lo = min(frame.angle_axial(x, y)[1] for x in (min(xs), max(xs)) for y in (min(ys), max(ys))) - 2.0
    hi = max(frame.angle_axial(x, y)[1] for x in (min(xs), max(xs)) for y in (min(ys), max(ys))) + 2.0
    base = frame.C + frame.a * lo
    shell = Part.makeCylinder(r_out, hi - lo, base, frame.a).cut(Part.makeCylinder(r_in, hi - lo, base, frame.a))
    solid = Part.makeCompound(prisms).common(shell)
    solids = solid.Solids
    if not solids:
        raise ToolError("wrapping the %s onto %s produced no solid" % (what, face_name))
    return solids[0].fuse(solids[1:]) if len(solids) > 1 else solids[0]


def _planar_solid(ctx: FreeCADContext, region_doc, frame: PlaneFrame, mode: str, depth: float):
    d = frame.z * (depth if mode == "emboss" else -depth)
    return region_doc.extrude(d)


def _placed(shape, placement):
    s = shape.copy()
    s.Placement = placement.multiply(s.Placement)
    return s


def _result(built: Dict[str, Any], workflow: str, extra: Dict[str, Any], ctx: FreeCADContext) -> Dict[str, Any]:
    out: Dict[str, Any] = {"created": ctx.later(built["feature"]), "workflow": workflow}
    out.update(extra)
    return out


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "add_text",
        """
        Engrave (cut) or emboss (raise) one line of text, e.g. a part number, or a logo from an SVG/DXF
        file, on a flat face or, text only, the outside of a cylinder (letters tangent to the surface,
        uniform depth). Centred on the face by default. Text in a font file stays editable: set_property
        on the ShapeString's String or Size (names in the result). Refuses what does not fit the face
        and warns about strokes thinner than min_feature.
        """,
        {
            "text": string("The text (one line)."),
            "logo": string("Instead of text: SVG or DXF file with closed outlines."),
            "object": string("Body, PartDesign feature or Part solid (default: the selection)."),
            "face": string("Face, e.g. Face6 (default: the selected face)."),
            "mode": enum("engrave (default) or emboss.", MODES, default="engrave"),
            "height": num("Cap height of the text (default 5), or the logo's height (mm).", minimum=0),
            "width": num("Logo width (mm); keeps the aspect ratio.", minimum=0),
            "depth": num("Depth, or emboss height (mm, default 0.5).", minimum=0),
            "font": string("Default FreeCAD's osifont; a family ('DejaVu Sans Bold'), a .ttf/.otf file, or "
                           "'single-stroke' (built-in Hershey font for V-bit/CNC engraving)."),
            "stroke_width": num("single-stroke groove width (mm, default 0.12 x height).", minimum=0),
            "align": enum("Placement on the face, edges 'margin' in (default center). With position: the point of "
                          "the text placed there.", ALIGNS, default="center"),
            "position": vec3("Anchor point on the face, document coordinates"),
            "offset": vec2("Shift (mm) along the text and its up direction"),
            "rotation": num("Degrees, flat faces (0: up is +Z, or +Y on faces looking up/down)."),
            "wrap": enum("Cylinders: around the axis (default) or along it.", WRAPS, default="around"),
            "margin": num("Gap to the face edge when aligned to one (mm; default half the height, 1 for logos).",
                          minimum=0),
            "min_feature": num("Thinnest stroke the process makes (mm, default 0.4 = FDM nozzle; CNC: bit "
                               "diameter; 0: no check).", minimum=0),
            "label": string("Label for the new feature."),
        },
        mutates=True,
        category="modify",
    )
    def add_text(ctx: FreeCADContext, a: Dict[str, Any]):
        if a.get("logo"):
            if a.get("text"):
                raise ToolError("give either text or logo, not both (call add_text twice)")
            return _add_logo(ctx, a)
        if not a.get("text"):
            raise ToolError("give the text (or logo: an SVG or DXF file)")
        if a.get("width") is not None:
            raise ToolError("width applies to logos; text is sized by height (the cap height)")
        return _add_text(ctx, a)


def _add_text(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    obj, face_name, face = _target(ctx, a)
    kind = type(face.Surface).__name__
    if kind not in ("Plane", "Cylinder"):
        raise ToolError("%s of %s is a %s; text goes on flat faces and on the outside of cylinders"
                        % (face_name, obj.Name, kind))
    spec = resolve_text(a, cylinder=kind == "Cylinder")
    font, font_name, notes = resolve_font(ctx, spec)
    warnings: List[str] = []
    if font is None:
        bad = hershey.unsupported(spec.text)
        if bad:
            notes.append("the single-stroke font has no %s; drawn as '?'" % ", ".join(repr(c) for c in bad))
    else:
        bad = missing_glyphs(font, spec.text)
        if bad:
            raise ToolError("the font %s has no glyph for %s; use another font (font='DejaVu Sans' or a .ttf "
                            "file that has them) or leave those characters out"
                            % (font_name, ", ".join(repr(c) for c in bad)))
    body, _base = _workflow(ctx, obj)
    workflow = "PartDesign" if body is not None else "Part"
    container = _container(obj, body)
    extra: Dict[str, Any] = {"text": spec.text, "font": font_name, "mode": spec.mode, "height": r(spec.height),
                             "depth": r(spec.depth)}
    edit: Dict[str, Any] = {}
    expected = None
    if kind == "Plane":
        frame = PlaneFrame(ctx, face, face_name, obj, spec, a.get("position"))
        extra["placement"] = frame.describe()
        if font is not None:
            ss = make_shapestring(ctx, container, body, spec, font, frame.placement)
            region = ctx.shape_of(ss)
            _check_fit_plane(face, face_name, obj, region, frame, spec.height, spec.margin, "text")
            stroke = stroke_estimate(region)
            built = _from_profile(ctx, a, spec.mode, spec.depth, obj, body, ss)
            edit = {"text": "%s.String" % ss.Name, "height": "%s.Size" % ss.Name,
                    "position": "%s.Placement" % ss.Name}
            edit.update(built.pop("edit", {}))
            extra["profile"] = ss.Name
        else:
            faces = glyph_faces(spec, None)
            region = _placed(_compound(faces), frame.placement)
            _check_fit_plane(face, face_name, obj, region, frame, spec.height, spec.margin, "text")
            stroke = spec.stroke_width or 0.0
            built = _from_solid(ctx, a, spec.mode, obj, body, _planar_solid(ctx, region, frame, spec.mode,
                                                                             spec.depth))
        loc = region.copy()
        loc.transformShape(frame.placement.inverse().toMatrix())
        extra["text_size"] = [r(loc.BoundBox.XLength, 2), r(loc.BoundBox.YLength, 2)]
        expected = region.Area * spec.depth
    else:
        frame_c = CylinderFrame(ctx, face, face_name, obj, spec, a.get("position"))
        extra["placement"] = frame_c.describe()
        faces = glyph_faces(spec, font)
        shift = ctx.App.Vector(frame_c.anchor2d[0], frame_c.anchor2d[1], 0)
        for f in faces:
            f.translate(shift)
        blocks = faces if spec.wrap == "around" else [_compound(faces)]
        solid = _wrapped_solid(ctx, frame_c, blocks, spec.mode, spec.depth, face, face_name, obj, "text")
        comp = _compound(faces)
        extra["text_size"] = [r(comp.BoundBox.XLength, 2), r(comp.BoundBox.YLength, 2)]
        stroke = spec.stroke_width if font is None else stroke_estimate(comp)
        built = _from_solid(ctx, a, spec.mode, obj, body, solid)
    if spec.single_stroke:
        extra["stroke_width"] = r(spec.stroke_width or 0, 3)
        if (spec.stroke_width or 0) > 0.25 * spec.height:
            warnings.append("stroke_width is more than a quarter of the height: small letters (e, a, 8) may fill in")
    else:
        extra["stroke_width_estimate"] = r(stroke, 3)
    thin = thin_warning(spec.mode, stroke, spec.min_feature, spec.height, "text", spec.single_stroke)
    if thin:
        warnings.append(thin)
    if built.get("tool"):
        extra["tool_object"] = built["tool"]
    extra.update(_verify(built, spec.mode, expected, warnings))
    feat = built["feature"]
    intent = {"kind": "text", "text": spec.text, "mode": spec.mode, "font": font_name, "height": r(spec.height),
              "depth": r(spec.depth), "object": obj.Name, "face": face_name, "surface": kind.lower()}
    if spec.single_stroke:
        intent["stroke_width"] = r(spec.stroke_width or 0, 3)
    if kind == "Cylinder":
        intent["wrap"] = spec.wrap
    _store_intent(feat, intent)
    out = _result(built, workflow, extra, ctx)
    if edit:
        out["edit_with_set_property"] = edit
    else:
        out["edit"] = "static geometry: to change the text, undo or delete %s and call add_text again" % feat.Name
    if notes:
        out["notes"] = notes
    if warnings:
        out["warnings"] = warnings
    return out


def _add_logo(ctx: FreeCADContext, a: Dict[str, Any]) -> Dict[str, Any]:
    obj, face_name, face = _target(ctx, a)
    kind = type(face.Surface).__name__
    if kind != "Plane":
        raise ToolError("%s of %s is a %s; logos go on flat faces (text can also wrap around a cylinder)"
                        % (face_name, obj.Name, kind))
    spec, geos, info, notes = _logo_spec(ctx, a)
    warnings: List[str] = []
    body, _base = _workflow(ctx, obj)
    workflow = "PartDesign" if body is not None else "Part"
    container = _container(obj, body)
    frame = PlaneFrame(ctx, face, face_name, obj, spec, a.get("position"))
    label = "Logo " + os.path.splitext(os.path.basename(a["logo"]))[0][:40]
    sk = make_sketch(ctx, container, body, geos, frame.placement, label)
    region = _sketch_region(ctx, sk)
    _check_fit_plane(face, face_name, obj, region, frame, spec.height, spec.margin, "logo")
    thin = thin_warning(spec.mode, stroke_estimate(region), spec.min_feature, spec.height, "logo")
    if thin:
        warnings.append(thin)
    built = _from_profile(ctx, a, spec.mode, spec.depth, obj, body, sk)
    built["kind"] = "logo"
    extra: Dict[str, Any] = {"logo": os.path.basename(a["logo"]), "mode": spec.mode, "depth": r(spec.depth),
                             "logo_size": [r(info["width"], 2), r(info["height"], 2)],
                             "scale": r(info["scale"], 6), "sketch": sk.Name, "curves": info["curves"],
                             "placement": frame.describe()}
    edit = {"position": "%s.Placement" % sk.Name}
    edit.update(built.pop("edit", {}))
    if built.get("tool"):
        extra["tool_object"] = built["tool"]
    extra.update(_verify(built, spec.mode, region.Area * spec.depth, warnings))
    _store_intent(built["feature"], {"kind": "logo", "file": os.path.basename(a["logo"]), "mode": spec.mode,
                                     "size": extra["logo_size"], "depth": r(spec.depth), "object": obj.Name,
                                     "face": face_name})
    out = _result(built, workflow, extra, ctx)
    out["edit_with_set_property"] = edit
    if notes:
        out["notes"] = notes
    if warnings:
        out["warnings"] = warnings
    return out


def _compound(faces: Sequence[Any]):
    import Part  # type: ignore

    return Part.makeCompound(list(faces))


def _sketch_region(ctx: FreeCADContext, sk):
    """The faces a sketch encloses, in document coordinates."""
    import Part  # type: ignore

    shape = ctx.shape_of(sk)
    try:
        region = Part.makeFace(shape.Wires, "Part::FaceMakerBullseye")
    except Exception as exc:
        raise ToolError("the logo's outlines do not make faces (%s): they must be closed and must not cross" % exc)
    if not region.Faces:
        raise ToolError("the logo's outlines enclose no area")
    return region


def _logo_spec(ctx: FreeCADContext, a: Dict[str, Any]):
    """(TextSpec for the placement options, sketch geometry centred at the origin, size info, notes)."""
    from ..drawing2d import geometry as g2
    from ..drawing2d import read_drawing
    from .io2d import JOIN_TOLERANCE, _selected, part_geometry
    from .io_tools import resolve_path

    path = resolve_path(ctx, a["logo"])
    name = os.path.basename(path)
    if os.path.splitext(path)[1].lower() not in (".dxf", ".svg"):
        raise ToolError("%s is not a DXF or SVG file" % name)
    if not os.path.isfile(path):
        raise ToolError("file %s does not exist" % a["logo"])
    try:
        drawing = read_drawing(path)
    except ValueError as exc:
        raise ToolError("could not read %s: %s" % (name, exc))
    entities, notes = _selected(drawing, None)
    entities = g2.drop_tiny(g2.dedupe(entities), 1e-6)
    if not entities:
        raise ToolError("%s has no lines or curves" % name)
    if len(entities) > MAX_LOGO_CURVES:
        raise ToolError("%s has %d curves; at most %d for a logo (simplify it)"
                        % (name, len(entities), MAX_LOGO_CURVES))
    entities = g2.snap_endpoints(entities, JOIN_TOLERANCE)
    x0, y0, x1, y1 = g2.bbox(entities)
    w, h = x1 - x0, y1 - y0
    info = g2.analyze(entities, JOIN_TOLERANCE, max(1.0, 0.02 * math.hypot(w, h)))
    if info["open"]:
        gaps = "; gaps at " + ", ".join("[%s, %s]" % (r(g[0][0], 2), r(g[0][1], 2)) for g in info["gaps"][:5]) \
            if info["gaps"] else ""
        raise ToolError("%s has %d open contour(s) (in drawing coordinates%s); a logo needs closed outlines. Close "
                        "them in the drawing, or choose the layers with the closed shapes" % (name, info["open"], gaps))
    want_w, want_h = a.get("width"), a.get("height")
    if want_w is None and want_h is None:
        s = 1.0
        notes.append("no width or height given: the logo keeps the drawing's own size")
    else:
        sx = float(want_w) / w if want_w and w > 0 else None
        sy = float(want_h) / h if want_h and h > 0 else None
        cands = [v for v in (sx, sy) if v]
        if not cands:
            raise ToolError("width and height must be positive")
        s = min(cands)
    spec_args = dict(a)
    spec_args["text"] = "logo"
    spec_args["height"] = h * s if h > 0 else 1.0
    spec_args.pop("font", None)
    spec_args.pop("stroke_width", None)
    spec_args.pop("wrap", None)
    spec_args.pop("width", None)
    if spec_args.get("margin") is None:
        spec_args["margin"] = 1.0
    spec = resolve_text(spec_args)
    dx, dy = align_shift(spec.align, (x0 * s, y0 * s, x1 * s, y1 * s))
    m = g2.Affine.translate(dx, dy) @ g2.Affine.scale(s)
    placed = g2.transform_all(entities, m)
    geos = [part_geometry(ctx, e) for e in placed]
    return spec, geos, {"width": w * s, "height": h * s, "scale": s, "curves": g2.counts(placed)}, notes
