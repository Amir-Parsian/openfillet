"""Sheet metal parts: the description, the bend maths and the plan of the folded part and its flat pattern.

A sheet metal part is described by a small JSON document (stored on the folded part in the
``CopilotSheetMetal`` property): thickness, inside bend radius, K-factor (or a material and a bend
table to look it up), a base flange (a rectangle or a closed polygon in the XY plane) and edge
flanges, hems and jogs added on straight edges of the base or on the far edge of other flanges,
plus cutouts given in the flat coordinates of the face they are on.

:func:`plan` turns a description into everything needed to build the part, without FreeCAD: for
each flat segment (the base and every flange) its outline and the regions to remove from it (bend
strips, reliefs, corner squares, cutouts) in its own 2D coordinates, where those coordinates lie in
3D (folded) and in the flat pattern, and for each bend the cylindrical bend zone in 3D and its
developed strip and bend line in the flat pattern. ``sheet_metal_tools`` builds the FreeCAD shapes
from it. Keeping the geometry rules here means they are unit-tested without FreeCAD.

Conventions (see docs/sheet-metal.md):

* The base lies on the XY plane, from z = 0 (bottom face) to z = thickness (top face). Its outline
  is the outer mould line of the part: a flange's outside face is flush with the outline edge.
* A flange's ``height`` is measured from the outer virtual sharp (where the outside faces of the
  parent and the flange meet when extended): at 90 deg it is the outside height. A hem's height is
  measured from the outside of the fold.
* Flat coordinates of a flange are (u, v): u along its edge (the edge's own direction), v from the
  virtual sharp along the flange. The base's flat coordinates are its x, y.
* ``direction`` up bends toward the base's top face side: the top face is on the inside of the
  bend. On a flange the same face counts, so an up lip on an up flange bends inward.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .registry import ToolError

DESCRIPTION_PROPERTY = "CopilotSheetMetal"
FLAT_PROPERTY = "CopilotFlatPatternOf"
VERSION = 1

FLANGE_TYPES = ["flange", "hem", "jog"]
DIRECTIONS = ["up", "down"]
RELIEFS = ["rect", "round", "none"]
CORNERS = ["overlap", "open"]
CUTOUT_SHAPES = ["circle", "rect", "slot", "polygon"]
RECT_SIDES = ["front", "right", "back", "left"]
MAX_FLANGE_ANGLE = 150.0  # beyond this the virtual sharp runs away; use a hem for 180 deg
DEFAULT_CORNER_GAP = 0.2  # mm, between a flange and the one it overlaps at a closed box corner
MIN_HEM_GAP = 0.05  # mm: a closed hem is modelled with this gap so that it stays a separate layer
EPS = 1e-9

# Generic air-bending K-factors (Steve Benson, "The Fabricator": K-factor chart for air bending).
# Columns: soft (aluminium, copper, brass), medium (mild steel), hard (stainless steel, titanium).
# Rows by inside radius: up to 1 x thickness, 1 to 3 x thickness, above 3 x thickness.
K_CHART = (
    (1.0, {"soft": 0.33, "medium": 0.38, "hard": 0.40}),
    (3.0, {"soft": 0.40, "medium": 0.43, "hard": 0.45}),
    (float("inf"), {"soft": 0.50, "medium": 0.50, "hard": 0.50}),
)
MATERIAL_CLASSES = ["soft", "medium", "hard"]
_CLASS_OF_CATEGORY = {"aluminium": "soft", "aluminum": "soft", "copper alloy": "soft", "copper": "soft",
                      "brass": "soft", "steel": "medium", "stainless steel": "hard", "stainless": "hard",
                      "titanium": "hard", "nickel alloy": "hard"}
_CLASS_WORDS = (("stainless", "hard"), ("inox", "hard"), ("titanium", "hard"), ("alumin", "soft"),
                ("copper", "soft"), ("brass", "soft"), ("bronze", "soft"), ("steel", "medium"),
                ("galvani", "medium"), ("iron", "medium"))

Vec2 = Tuple[float, float]
Vec3 = Tuple[float, float, float]
Prim = Tuple[Any, ...]  # ("poly", [points]) or ("circle", center, radius), in a segment's (u, v)


# ----------------------------------------------------------------------------------------------
# small vector helpers
# ----------------------------------------------------------------------------------------------

def _add2(a: Vec2, b: Vec2) -> Vec2:
    return (a[0] + b[0], a[1] + b[1])


def _sub2(a: Vec2, b: Vec2) -> Vec2:
    return (a[0] - b[0], a[1] - b[1])


def _mul2(a: Vec2, s: float) -> Vec2:
    return (a[0] * s, a[1] * s)


def _dot2(a: Vec2, b: Vec2) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _cross2(a: Vec2, b: Vec2) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _len2(a: Vec2) -> float:
    return math.hypot(a[0], a[1])


def _add3(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub3(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _mul3(a: Vec3, s: float) -> Vec3:
    return (a[0] * s, a[1] * s, a[2] * s)


def _dot3(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross3(a: Vec3, b: Vec3) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit3(a: Vec3) -> Vec3:
    n = math.sqrt(_dot3(a, a))
    return (a[0] / n, a[1] / n, a[2] / n)


def _clean(x: float) -> float:
    return 0.0 if abs(x) < 1e-12 else x


def _c3(a: Vec3) -> Vec3:
    return (_clean(a[0]), _clean(a[1]), _clean(a[2]))


def rotate_about(p: Vec3, center: Vec3, axis: Vec3, angle: float) -> Vec3:
    """``p`` rotated by ``angle`` (radians, right hand) about the line through ``center`` along unit ``axis``."""
    r = _sub3(p, center)
    c, s = math.cos(angle), math.sin(angle)
    out = _add3(_add3(_mul3(r, c), _mul3(_cross3(axis, r), s)), _mul3(axis, _dot3(axis, r) * (1 - c)))
    return _add3(center, out)


def _num(x: float, nd: int = 4) -> float:
    v = round(float(x), nd)
    return 0.0 if v == 0 else v


def _fmt(x: float) -> str:
    return ("%.3f" % x).rstrip("0").rstrip(".")


# ----------------------------------------------------------------------------------------------
# bend maths
# ----------------------------------------------------------------------------------------------

def material_class(category: Optional[str] = None, name: Optional[str] = None) -> Optional[str]:
    """soft / medium / hard for the K-factor chart, from a material category or name (None if unknown)."""
    if category and category.lower() in _CLASS_OF_CATEGORY:
        return _CLASS_OF_CATEGORY[category.lower()]
    text = " ".join(x for x in (category, name) if x).lower()
    for word, cls in _CLASS_WORDS:
        if word in text:
            return cls
    return None


def chart_k_factor(cls: str, radius: float, thickness: float) -> float:
    """The generic air-bending K-factor for a material class and inside radius."""
    ratio = radius / thickness
    for limit, row in K_CHART:
        if ratio <= limit + 1e-9:
            return row[cls]
    return 0.5  # pragma: no cover - the last row is unbounded


def k_from_bend_deduction(bd90: float, radius: float, thickness: float) -> float:
    """K-factor from a 90 deg bend deduction (what press brake shops often publish)."""
    ba = 2.0 * (radius + thickness) - bd90
    return (ba / (math.pi / 2.0) - radius) / thickness


def setback(kind: str, angle: float, radius: float, thickness: float) -> float:
    """Distance from the edge (outer virtual sharp, or the outside of a hem's fold) to where the bend starts."""
    if kind == "hem":
        return radius + thickness
    return (radius + thickness) * math.tan(math.radians(angle) / 2.0)


def bend_allowance(angle: float, radius: float, k: float, thickness: float) -> float:
    """Length of the neutral fibre through a bend of ``angle`` degrees."""
    return math.radians(angle) * (radius + k * thickness)


def bend_deduction(kind: str, angle: float, radius: float, k: float, thickness: float) -> float:
    return 2.0 * setback(kind, angle, radius, thickness) - bend_allowance(angle, radius, k, thickness)


def developed_length(legs: Sequence[float], angle: float, radius: float, k: float, thickness: float) -> float:
    """Flat length of a strip bent between consecutive ``legs`` (outside dimensions to the virtual sharps)."""
    return sum(legs) - (len(legs) - 1) * bend_deduction("flange", angle, radius, k, thickness)


# ----------------------------------------------------------------------------------------------
# description: validation and defaults
# ----------------------------------------------------------------------------------------------

def _number(value: Any, what: str, minimum: Optional[float] = None, positive: bool = False) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise ToolError("%s must be a number, got %r" % (what, value))
    if not math.isfinite(x):
        raise ToolError("%s must be finite" % what)
    if positive and x <= 0:
        raise ToolError("%s must be greater than 0, got %s" % (what, _fmt(x)))
    if minimum is not None and x < minimum:
        raise ToolError("%s must be at least %s, got %s" % (what, _fmt(minimum), _fmt(x)))
    return x


def _point(value: Any, what: str) -> Vec2:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ToolError("%s must be a point [x, y]" % what)
    return (_number(value[0], what + "[0]"), _number(value[1], what + "[1]"))


def _segments_cross(p1: Vec2, p2: Vec2, q1: Vec2, q2: Vec2) -> bool:
    d1 = _cross2(_sub2(p2, p1), _sub2(q1, p1))
    d2 = _cross2(_sub2(p2, p1), _sub2(q2, p1))
    d3 = _cross2(_sub2(q2, q1), _sub2(p1, q1))
    d4 = _cross2(_sub2(q2, q1), _sub2(p2, q1))
    return ((d1 > EPS and d2 < -EPS) or (d1 < -EPS and d2 > EPS)) and \
        ((d3 > EPS and d4 < -EPS) or (d3 < -EPS and d4 > EPS))


def signed_area(points: Sequence[Vec2]) -> float:
    n = len(points)
    return 0.5 * sum(_cross2(points[i], points[(i + 1) % n]) for i in range(n))


def _check_polygon(points: List[Vec2], what: str) -> None:
    n = len(points)
    if n < 3:
        raise ToolError("%s needs at least 3 points" % what)
    for i in range(n):
        if _len2(_sub2(points[(i + 1) % n], points[i])) < 1e-6:
            raise ToolError("%s has two equal consecutive points (point %d); remove one" % (what, i + 1))
    if abs(signed_area(points)) < 1e-9:
        raise ToolError("%s has no area" % what)
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            if _segments_cross(points[i], points[(i + 1) % n], points[j], points[(j + 1) % n]):
                raise ToolError("%s crosses itself (edges E%d and E%d)" % (what, i + 1, j + 1))



def lookup_k_factor(desc: Dict[str, Any], t: float, radius: float, cls: str,
                    notes: Optional[List[str]] = None) -> Tuple[float, str]:
    """The K-factor for a bend of inside ``radius`` in sheet ``t``, and where it came from: ``desc``'s
    k_factor, a matching row of its bend_table, else the chart for material class ``cls``."""
    if desc.get("k_factor") is not None:
        return float(desc["k_factor"]), "given"
    for row in desc.get("bend_table") or []:
        if abs(row["thickness"] - t) <= 1e-6 and abs(row["radius"] - radius) <= 1e-6:
            if "k_factor" in row:
                return float(row["k_factor"]), "bend table"
            k = k_from_bend_deduction(row["bend_deduction"], radius, t)
            return k, "bend table (90 deg bend deduction %s)" % _fmt(row["bend_deduction"])
    if desc.get("bend_table"):
        from .sheet_metal_shop import interpolate_k

        found = interpolate_k(desc["bend_table"], t, radius, lambda row: float(row["k_factor"]) if "k_factor" in row
                              else k_from_bend_deduction(row["bend_deduction"], row["radius"], row["thickness"]))
        if found is not None:
            return found
    if desc.get("bend_table") and notes is not None:
        note = ("the bend table has no row for thickness %s and radius %s and the bend is outside its range; the "
                "K-factor comes from the generic chart" % (_fmt(t), _fmt(radius)))
        if note not in notes:
            notes.append(note)
    return chart_k_factor(cls, radius, t), "chart (%s material, R/t %s)" % (cls, _fmt(radius / t))


def normalize_bending(desc: Dict[str, Any]) -> Dict[str, Any]:
    """The validated k_factor, material, material_class and bend_table of ``desc`` (those given)."""
    out: Dict[str, Any] = {}
    if desc.get("k_factor") is not None:
        k = _number(desc["k_factor"], "k_factor")
        if not 0.0 <= k <= 1.0:
            raise ToolError("k_factor must be between 0 and 1 (typically 0.3 to 0.5), got %s" % _fmt(k))
        out["k_factor"] = k
    for key in ("material", "material_class"):
        if desc.get(key):
            out[key] = str(desc[key])
    if out.get("material_class") and out["material_class"] not in MATERIAL_CLASSES:
        raise ToolError("material_class must be one of %s" % ", ".join(MATERIAL_CLASSES))
    rows = []
    for i, row in enumerate(desc.get("bend_table") or []):
        what = "bend_table[%d]" % i
        if isinstance(row, (list, tuple)) and len(row) == 3:
            row = {"thickness": row[0], "radius": row[1], "k_factor": row[2]}
        if not isinstance(row, dict):
            raise ToolError("%s must be an object {thickness, radius, k_factor or bend_deduction}" % what)
        r = {"thickness": _number(row.get("thickness"), what + ".thickness", positive=True),
             "radius": _number(row.get("radius"), what + ".radius", positive=True)}
        if row.get("k_factor") is not None:
            r["k_factor"] = _number(row["k_factor"], what + ".k_factor", minimum=0.0)
        elif row.get("bend_deduction") is not None:
            r["bend_deduction"] = _number(row["bend_deduction"], what + ".bend_deduction")
        else:
            raise ToolError("%s needs k_factor or bend_deduction (for a 90 deg bend)" % what)
        rows.append(r)
    if rows:
        out["bend_table"] = rows
    return out


def normalize(desc: Dict[str, Any]) -> Dict[str, Any]:
    """A validated copy of a description. Values the user did not give stay unset, so that defaults
    that depend on others (the bend radius on the thickness, for example) follow later edits."""
    out: Dict[str, Any] = {"version": VERSION}
    if desc.get("gauge") is not None:
        from .sheet_metal_shop import gauge_system, gauge_thickness

        system = desc.get("gauge_system") or gauge_system(desc.get("material"), desc.get("material_class"))
        t = gauge_thickness(desc["gauge"], system)
        out["gauge"] = int(float(desc["gauge"]))
        if desc.get("gauge_system"):
            out["gauge_system"] = system
    else:
        t = _number(desc.get("thickness"), "thickness", positive=True)
    out["thickness"] = t
    if desc.get("grain") is not None:
        if desc["grain"] not in ("x", "y"):
            raise ToolError("grain must be x or y: the rolling direction of the sheet in the flat pattern")
        out["grain"] = desc["grain"]
    if desc.get("stock_sheet") is not None:
        sheet = desc["stock_sheet"]
        if not isinstance(sheet, (list, tuple)) or len(sheet) != 2:
            raise ToolError("stock_sheet must be [length, width] in mm, e.g. [2500, 1250]")
        out["stock_sheet"] = [_number(sheet[0], "stock_sheet[0]", positive=True),
                              _number(sheet[1], "stock_sheet[1]", positive=True)]
    if desc.get("tensile_strength_mpa") is not None:
        out["tensile_strength_mpa"] = _number(desc["tensile_strength_mpa"], "tensile_strength_mpa", positive=True)
    if desc.get("bend_radius") is not None:
        out["bend_radius"] = _number(desc["bend_radius"], "bend_radius", positive=True)
    out.update(normalize_bending(desc))
    corners = desc.get("corners") or "overlap"
    if corners not in CORNERS:
        raise ToolError("corners must be one of %s" % ", ".join(CORNERS))
    out["corners"] = corners
    if desc.get("corner_gap") is not None:
        out["corner_gap"] = _number(desc["corner_gap"], "corner_gap", minimum=0.0)

    base = desc.get("base") or {}
    if base.get("outline"):
        pts = [_point(p, "outline[%d]" % i) for i, p in enumerate(base["outline"])]
        if len(pts) > 3 and _len2(_sub2(pts[0], pts[-1])) < 1e-6:
            pts = pts[:-1]  # closed by repeating the first point
        _check_polygon(pts, "the base outline")
        out["base"] = {"outline": [list(p) for p in pts]}
    else:
        if base.get("width") is None or base.get("length") is None:
            raise ToolError("the base needs width and length (a rectangle from (0, 0) to (width, length)) or an "
                            "outline (a closed polygon of [x, y] points)")
        out["base"] = {"width": _number(base["width"], "width", positive=True),
                       "length": _number(base["length"], "length", positive=True)}

    flanges: List[Dict[str, Any]] = []
    used = {"base"}
    for i, f in enumerate(desc.get("flanges") or []):
        flanges.append(_normalize_flange(f, i, used))
    out["flanges"] = flanges
    cutouts: List[Dict[str, Any]] = []
    cut_ids = set()
    for i, c in enumerate(desc.get("cutouts") or []):
        cutouts.append(_normalize_cutout(c, i, cut_ids))
    out["cutouts"] = cutouts
    from . import sheet_metal_forms

    out.update(sheet_metal_forms.normalize(desc, t))
    return out


def next_id(prefix: str, used: Sequence[str]) -> str:
    n = 1
    while "%s%d" % (prefix, n) in used:
        n += 1
    return "%s%d" % (prefix, n)


def _check_id(fid: str, what: str) -> None:
    if not fid or "." in fid or len(fid) > 40 or not all(ch.isalnum() or ch in "_-" for ch in fid):
        raise ToolError("%s must be 1-40 letters, digits, '_' or '-', got %r" % (what, fid))


def _normalize_flange(f: Dict[str, Any], i: int, used: set) -> Dict[str, Any]:
    what = "flanges[%d]" % i
    if not isinstance(f, dict):
        raise ToolError("%s must be an object" % what)
    kind = f.get("type") or "flange"
    if kind not in FLANGE_TYPES:
        raise ToolError("%s.type must be one of %s" % (what, ", ".join(FLANGE_TYPES)))
    fid = str(f.get("id") or next_id({"flange": "F", "hem": "H", "jog": "J"}[kind], sorted(used)))
    _check_id(fid, what + ".id")
    if fid.lower() == "base" or fid in used:
        raise ToolError("%s.id %r is already used; ids must be unique" % (what, fid))
    used.add(fid)
    if kind == "jog":
        used.add(fid + "_2")
    what = "flange %s" % fid
    if not f.get("edge"):
        raise ToolError("%s needs an edge: front/right/back/left for a rectangular base, E1, E2, ... for an outline, "
                        "or the id of a flange (its far edge)" % what)
    out: Dict[str, Any] = {"id": fid, "type": kind, "edge": str(f["edge"])}
    if f.get("height") is None:
        need = {"flange": "height (outside height from the parent's outer face)",
                "hem": "height (hem length from the outside of the fold)",
                "jog": "height (length of the part after the jog)"}[kind]
        raise ToolError("%s needs %s" % (what, need))
    out["height"] = _number(f["height"], what + ".height", positive=True)
    direction = f.get("direction") or "up"
    if direction not in DIRECTIONS:
        raise ToolError("%s.direction must be up or down" % what)
    out["direction"] = direction
    if kind == "hem":
        if f.get("angle") not in (None, 180, 180.0):
            raise ToolError("%s is a hem: it always folds 180 deg (leave angle out)" % what)
        if f.get("gap") is not None:
            out["gap"] = _number(f["gap"], what + ".gap", minimum=0.0)
    else:
        if f.get("angle") is not None:
            a = _number(f["angle"], what + ".angle")
            if not 0.5 <= a <= MAX_FLANGE_ANGLE:
                raise ToolError("%s.angle must be between 0.5 and %s deg (use type hem for a 180 deg fold), got %s"
                                % (what, _fmt(MAX_FLANGE_ANGLE), _fmt(a)))
            out["angle"] = a
        if f.get("gap") is not None:
            raise ToolError("%s: gap is for hems" % what)
    if kind == "jog":
        if f.get("offset") is None:
            raise ToolError("%s is a jog: give offset (how far the sheet steps, between the same faces)" % what)
        out["offset"] = _number(f["offset"], what + ".offset", positive=True)
    elif f.get("offset") is not None:
        raise ToolError("%s: offset is for jogs (use offset_start / offset_end to shorten a flange)" % what)
    if f.get("radius") is not None:
        out["radius"] = _number(f["radius"], what + ".radius", positive=True)
    for key in ("offset_start", "offset_end", "relief_width", "relief_depth"):
        if f.get(key) is not None:
            out[key] = _number(f[key], "%s.%s" % (what, key), minimum=0.0)
    relief = f.get("relief") or "rect"
    if relief not in RELIEFS:
        raise ToolError("%s.relief must be one of %s" % (what, ", ".join(RELIEFS)))
    out["relief"] = relief
    return out


def _normalize_cutout(c: Dict[str, Any], i: int, used: set) -> Dict[str, Any]:
    what = "cutouts[%d]" % i
    if not isinstance(c, dict):
        raise ToolError("%s must be an object" % what)
    cid = str(c.get("id") or next_id("C", sorted(used)))
    _check_id(cid, what + ".id")
    if cid in used:
        raise ToolError("%s.id %r is already used" % (what, cid))
    used.add(cid)
    what = "cutout %s" % cid
    shape = c.get("shape") or ("polygon" if c.get("points") else "circle")
    if shape not in CUTOUT_SHAPES:
        raise ToolError("%s.shape must be one of %s" % (what, ", ".join(CUTOUT_SHAPES)))
    out: Dict[str, Any] = {"id": cid, "face": str(c.get("face") or "base"), "shape": shape}
    if shape == "polygon":
        pts = [_point(p, "%s.points[%d]" % (what, k)) for k, p in enumerate(c.get("points") or [])]
        _check_polygon(pts, what)
        out["points"] = [list(p) for p in pts]
        return out
    out["center"] = list(_point(c.get("center"), what + ".center"))
    if shape == "circle":
        out["diameter"] = _number(c.get("diameter"), what + ".diameter", positive=True)
    elif shape == "rect":
        out["width"] = _number(c.get("width"), what + ".width", positive=True)
        out["height"] = _number(c.get("height"), what + ".height", positive=True)
        r = _number(c.get("radius") or 0.0, what + ".radius", minimum=0.0)
        if r > min(out["width"], out["height"]) / 2.0 + 1e-9:
            raise ToolError("%s.radius must be at most half the smaller side" % what)
        if r:
            out["radius"] = r
    else:  # slot
        out["length"] = _number(c.get("length"), what + ".length", positive=True)
        out["width"] = _number(c.get("width"), what + ".width", positive=True)
        if out["width"] > out["length"] + 1e-9:
            raise ToolError("%s: a slot's width must not exceed its overall length" % what)
    if c.get("angle"):
        out["angle"] = _number(c["angle"], what + ".angle")
    return out


# ----------------------------------------------------------------------------------------------
# cutout and relief primitives (unions of polygons and circles)
# ----------------------------------------------------------------------------------------------

def _rect_poly(center: Vec2, w: float, h: float, angle: float = 0.0) -> Prim:
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    pts = []
    for du, dv in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)):
        pts.append((center[0] + du * c - dv * s, center[1] + du * s + dv * c))
    return ("poly", pts)


def stadium(p1: Vec2, p2: Vec2, r: float) -> List[Prim]:
    """A slot with round ends between the centres ``p1`` and ``p2``."""
    d = _sub2(p2, p1)
    n = _len2(d)
    if n < 1e-9:
        return [("circle", p1, r)]
    ux, uy = d[0] / n, d[1] / n
    ox, oy = -uy * r, ux * r
    poly = ("poly", [(p1[0] + ox, p1[1] + oy), (p1[0] - ox, p1[1] - oy), (p2[0] - ox, p2[1] - oy),
                     (p2[0] + ox, p2[1] + oy)])
    return [poly, ("circle", p1, r), ("circle", p2, r)]


def cutout_primitives(c: Dict[str, Any]) -> List[Prim]:
    shape = c["shape"]
    if shape == "polygon":
        return [("poly", [tuple(p) for p in c["points"]])]
    center = tuple(c["center"])
    angle = float(c.get("angle") or 0.0)
    if shape == "circle":
        return [("circle", center, c["diameter"] / 2.0)]
    if shape == "rect":
        w, h, r = c["width"], c["height"], float(c.get("radius") or 0.0)
        if r <= 0:
            return [_rect_poly(center, w, h, angle)]
        out = [_rect_poly(center, w - 2 * r, h, angle), _rect_poly(center, w, h - 2 * r, angle)]
        ca, sa = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        for du, dv in ((w / 2 - r, h / 2 - r), (-w / 2 + r, h / 2 - r), (-w / 2 + r, -h / 2 + r), (w / 2 - r, -h / 2 + r)):
            out.append(("circle", (center[0] + du * ca - dv * sa, center[1] + du * sa + dv * ca), r))
        return [p for p in out if p[0] == "circle" or abs(signed_area(p[1])) > 1e-12]
    # slot
    half = (c["length"] - c["width"]) / 2.0
    ca, sa = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    p1 = (center[0] - half * ca, center[1] - half * sa)
    p2 = (center[0] + half * ca, center[1] + half * sa)
    return stadium(p1, p2, c["width"] / 2.0)


def _prim_samples(p: Prim, n: int = 48) -> List[Vec2]:
    if p[0] == "circle":
        (cx, cy), r = p[1], p[2]
        return [(cx + r * math.cos(2 * math.pi * k / n), cy + r * math.sin(2 * math.pi * k / n)) for k in range(n)]
    pts = list(p[1])
    out = []
    for i in range(len(pts)):
        a, b = pts[i], pts[(i + 1) % len(pts)]
        for k in range(8):
            out.append(_add2(a, _mul2(_sub2(b, a), k / 8.0)))
    return out


def _point_in_poly(q: Vec2, pts: Sequence[Vec2]) -> bool:
    inside = False
    n = len(pts)
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        if (a[1] > q[1]) != (b[1] > q[1]):
            x = a[0] + (q[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if q[0] < x:
                inside = not inside
    return inside


def _seg_dist(q: Vec2, a: Vec2, b: Vec2) -> float:
    ab = _sub2(b, a)
    L2 = _dot2(ab, ab)
    t = 0.0 if L2 < 1e-18 else max(0.0, min(1.0, _dot2(_sub2(q, a), ab) / L2))
    return _len2(_sub2(q, _add2(a, _mul2(ab, t))))


def distance_to_polygon(q: Vec2, pts: Sequence[Vec2]) -> float:
    """0 inside the polygon, else the distance to its boundary."""
    if _point_in_poly(q, pts):
        return 0.0
    return min(_seg_dist(q, pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))


def prims_distance(prims: Sequence[Prim], poly: Sequence[Vec2]) -> float:
    """Distance between a cutout (union of primitives) and a convex polygon (0 when they overlap).
    Circles are exact; polygon edges are sampled."""
    best = float("inf")
    for p in prims:
        if p[0] == "circle":
            best = min(best, max(0.0, distance_to_polygon(p[1], poly) - p[2]))
        else:
            pts = list(p[1])
            if any(_point_in_poly(v, pts) for v in poly):
                return 0.0
            for i in range(len(pts)):
                for j in range(len(poly)):
                    if _segments_cross(pts[i], pts[(i + 1) % len(pts)], poly[j], poly[(j + 1) % len(poly)]):
                        return 0.0
            best = min(best, min(distance_to_polygon(q, poly) for q in _prim_samples(p)))
    return best


# ----------------------------------------------------------------------------------------------
# the plan
# ----------------------------------------------------------------------------------------------

class Edge:
    """A straight edge a flange can be added on, in its segment's flat coordinates: points
    ``p0 + u * e`` for ``lo <= u <= hi``, with outward normal ``n`` (away from the material)."""

    def __init__(self, name: str, p0: Vec2, e: Vec2, n: Vec2, lo: float, hi: float) -> None:
        self.name, self.p0, self.e, self.n, self.lo, self.hi = name, p0, e, n, lo, hi
        # per end ("lo"/"hi"): the base vertex index and whether the corner is convex
        self.vertex: Dict[str, Optional[int]] = {"lo": None, "hi": None}
        self.convex: Dict[str, bool] = {"lo": True, "hi": True}
        self.corner_angle: Dict[str, float] = {"lo": 90.0, "hi": 90.0}

    def at(self, u: float, s: float = 0.0) -> Vec2:
        """The point ``u`` along the edge and ``s`` along the outward normal."""
        return (self.p0[0] + u * self.e[0] + s * self.n[0], self.p0[1] + u * self.e[1] + s * self.n[1])

    @property
    def length(self) -> float:
        return self.hi - self.lo


class Segment:
    """A flat part of the sheet: the base or one flange."""

    def __init__(self, sid: str, kind: str) -> None:
        self.id = sid
        self.kind = kind  # base / flange / hem / jog
        self.outline: List[Vec2] = []
        self.removals: List[Tuple[str, List[Prim]]] = []  # (why, primitives) cut from the outline
        self.forbidden: List[Tuple[str, List[Vec2]]] = []  # bend strips cutouts must stay out of
        self.cutouts: List[Tuple[str, List[Prim]]] = []
        self.edges: Dict[str, Edge] = {}
        # folded: point(u, v, w) = O + u D + v W + w Z, the sheet between w = 0 and w = t
        self.O: Vec3 = (0.0, 0.0, 0.0)
        self.D: Vec3 = (1.0, 0.0, 0.0)
        self.W: Vec3 = (0.0, 1.0, 0.0)
        self.Z: Vec3 = (0.0, 0.0, 1.0)
        # flat pattern: flat(u, v) = o + u d + v w
        self.o: Vec2 = (0.0, 0.0)
        self.d: Vec2 = (1.0, 0.0)
        self.w: Vec2 = (0.0, 1.0)
        self.parent: Optional[str] = None
        self.bend: Optional["Bend"] = None
        self.height = 0.0
        self.u_range: Tuple[float, float] = (0.0, 0.0)
        self.v_flat: Tuple[float, float] = (0.0, 0.0)  # where the flange is flat (v), between its bends

    def point(self, u: float, v: float, w: float = 0.0) -> Vec3:
        return _add3(_add3(_add3(self.O, _mul3(self.D, u)), _mul3(self.W, v)), _mul3(self.Z, w))

    def lin(self, x: Vec2) -> Vec3:
        return _add3(_mul3(self.D, x[0]), _mul3(self.W, x[1]))

    def flat(self, q: Vec2) -> Vec2:
        return (self.o[0] + q[0] * self.d[0] + q[1] * self.w[0], self.o[1] + q[0] * self.d[1] + q[1] * self.w[1])

    def flat_lin(self, x: Vec2) -> Vec2:
        return (x[0] * self.d[0] + x[1] * self.w[0], x[0] * self.d[1] + x[1] * self.w[1])


class Bend:
    def __init__(self, fid: str, kind: str) -> None:
        self.id = fid
        self.kind = kind
        self.parent = ""
        self.edge = ""
        self.a = self.b = 0.0  # span along the edge (u)
        self.angle = 90.0
        self.direction = "up"
        self.radius = self.k = self.setback = self.allowance = self.deduction = 0.0
        self.k_source = ""
        self.axis_point: Vec3 = (0.0, 0.0, 0.0)  # on the bend axis at u = a
        self.axis_dir: Vec3 = (1.0, 0.0, 0.0)  # revolving the section by +angle about it makes the bend
        self.section: List[Vec3] = []  # the parent's end face at the bend start (4 corners)
        self.flat_zone: List[Vec2] = []  # developed bend strip in the flat pattern (4 corners)
        self.flat_line: Tuple[Vec2, Vec2] = ((0.0, 0.0), (0.0, 0.0))  # bend centre line in the flat pattern

    @property
    def span(self) -> float:
        return self.b - self.a

    def note(self) -> str:
        """The bend note for the flat pattern, e.g. 'F1 UP 90° R2'."""
        return "%s %s %s\u00b0 R%s" % (self.id, self.direction.upper(), _fmt(self.angle), _fmt(self.radius))

    def describe(self) -> Dict[str, Any]:
        out = {"id": self.id, "type": self.kind, "on": "%s.%s" % (self.parent, self.edge) if self.parent != "base"
               else self.edge, "direction": self.direction, "angle": _num(self.angle), "inside_radius": _num(self.radius),
               "k_factor": _num(self.k, 4), "k_source": self.k_source, "bend_allowance": _num(self.allowance),
               "bend_deduction": _num(self.deduction), "setback": _num(self.setback), "width": _num(self.span),
               "flat_line": [[_num(x) for x in p] for p in self.flat_line]}
        return out


class Plan:
    def __init__(self, desc: Dict[str, Any]) -> None:
        self.desc = desc
        self.t = float(desc["thickness"])
        self.radius = float(desc.get("bend_radius") or self.t)
        self.material_class = desc.get("material_class") or material_class(None, desc.get("material")) or "medium"
        self.corner_gap = float(desc["corner_gap"]) if desc.get("corner_gap") is not None else DEFAULT_CORNER_GAP
        self.segments: Dict[str, Segment] = {}
        self.order: List[str] = []
        self.bends: List[Bend] = []
        self.notes: List[str] = []
        self.flanges: Dict[str, Dict[str, Any]] = {}  # the expanded flanges (a jog becomes two), by id
        self.base_vertices: List[Vec2] = []
        self.ends: Dict[str, Dict[str, str]] = {}  # flange id -> {"lo"/"hi": free / corner / ear / interior}

    # -- K-factor --------------------------------------------------------------------------------
    def k_factor(self, radius: float) -> Tuple[float, str]:
        return lookup_k_factor(self.desc, self.t, radius, self.material_class, self.notes)

    # -- volumes and areas -------------------------------------------------------------------------
    def bend_volume(self, b: Bend) -> float:
        return math.radians(b.angle) * 0.5 * ((b.radius + self.t) ** 2 - b.radius ** 2) * b.span

    def flat_bend_area(self, b: Bend) -> float:
        return b.allowance * b.span


def _expand_flanges(flanges: List[Dict[str, Any]], t: float) -> List[Dict[str, Any]]:
    """Jogs become two flanges: the step and the part after it."""
    out = []
    for f in flanges:
        if f["type"] != "jog":
            out.append(dict(f))
            continue
        angle = float(f.get("angle") or 90.0)
        th = math.radians(angle)
        # The step's height (to the second bend's virtual sharp) so that the sheet steps by ``offset``
        # between the same faces.
        h1 = (f["offset"] + t - t * math.cos(th)) / math.sin(th)
        # The part after the step reaches ``height`` past the parent's edge (its outside), parallel to the
        # parent: its own height runs from the second bend's virtual sharp, on the step's other face.
        h2 = f["height"] - h1 * math.cos(th) + t * math.sin(th)
        if h2 <= 0:
            raise ToolError("jog %s: height %s mm does not reach past the step; make it more than %s mm" % (
                f["id"], _fmt(f["height"]), _fmt(h1 * math.cos(th) - t * math.sin(th))))
        step = dict(f, type="jog", height=h1, angle=angle)
        step.pop("offset", None)
        step["jog_offset"] = f["offset"]
        step["jog_reach"] = f["height"]
        after = {"id": f["id"] + "_2", "type": "jog", "edge": f["id"], "height": h2, "angle": angle,
                 "direction": "down" if f["direction"] == "up" else "up", "relief": "none", "jog_of": f["id"]}
        if f.get("radius") is not None:
            after["radius"] = f["radius"]
        out.extend([step, after])
    return out


def _base_segment(p: Plan) -> Segment:
    seg = Segment("base", "base")
    base = p.desc["base"]
    if "outline" in base:
        pts = [tuple(x) for x in base["outline"]]
        sign = 1.0 if signed_area(pts) > 0 else -1.0
        n = len(pts)
        for i in range(n):
            a, b = pts[i], pts[(i + 1) % n]
            d = _sub2(b, a)
            L = _len2(d)
            e = (d[0] / L, d[1] / L)
            nrm = (e[1] * sign, -e[0] * sign)
            edge = Edge("E%d" % (i + 1), a, e, nrm, 0.0, L)
            edge.vertex = {"lo": i, "hi": (i + 1) % n}
            seg.edges[edge.name] = edge
        for i in range(n):
            prev, nxt = pts[i - 1], pts[(i + 1) % n]
            turn = _cross2(_sub2(pts[i], prev), _sub2(nxt, pts[i])) * sign
            d1, d2 = _sub2(prev, pts[i]), _sub2(nxt, pts[i])
            ang = math.degrees(math.acos(max(-1.0, min(1.0, _dot2(d1, d2) / (_len2(d1) * _len2(d2))))))
            for edge in seg.edges.values():
                for end in ("lo", "hi"):
                    if edge.vertex[end] == i:
                        edge.convex[end] = turn > EPS
                        edge.corner_angle[end] = ang if turn > EPS else 360.0 - ang
    else:
        W, L = base["width"], base["length"]
        pts = [(0.0, 0.0), (W, 0.0), (W, L), (0.0, L)]
        # u runs along +X (front, back) or +Y (left, right), so it is the x or y of the base
        specs = (("front", (0.0, 0.0), (1.0, 0.0), (0.0, -1.0), W, 0, 1),
                 ("right", (W, 0.0), (0.0, 1.0), (1.0, 0.0), L, 1, 2),
                 ("back", (0.0, L), (1.0, 0.0), (0.0, 1.0), W, 3, 2),
                 ("left", (0.0, 0.0), (0.0, 1.0), (-1.0, 0.0), L, 0, 3))
        for name, p0, e, nrm, length, vlo, vhi in specs:
            edge = Edge(name, p0, e, nrm, 0.0, length)
            edge.vertex = {"lo": vlo, "hi": vhi}
            seg.edges[name] = edge
    seg.outline = list(pts)
    p.base_vertices = list(pts)
    xs, ys = [q[0] for q in pts], [q[1] for q in pts]
    seg.u_range = (min(xs), max(xs))
    seg.v_flat = (min(ys), max(ys))
    return seg


_SIDE_ALIASES = {"-y": "front", "+x": "right", "+y": "back", "-x": "left", "x+": "right", "x-": "left",
                 "y+": "back", "y-": "front"}


def _find_edge(p: Plan, ref: str, fid: str) -> Tuple[Segment, Edge]:
    base = p.segments["base"]
    key = ref.strip()
    low = key.lower()
    if low.startswith("base."):
        key = key[5:]
        low = key.lower()
    if low in _SIDE_ALIASES and "front" in base.edges:
        low = _SIDE_ALIASES[low]
    if low in base.edges:
        return base, base.edges[low]
    if key.upper() in base.edges:
        return base, base.edges[key.upper()]
    if key.endswith(".end"):
        key = key[:-4]
    if key in p.segments and key != "base":
        return p.segments[key], p.segments[key].edges["end"]
    if low in RECT_SIDES or (low.startswith("e") and low[1:].isdigit()):
        names = ", ".join(base.edges)
        raise ToolError("flange %s: the base has no edge %r; its edges are %s" % (fid, ref, names))
    raise ToolError("flange %s: unknown edge %r. Use one of the base's edges (%s) or the id of another flange for "
                    "its far edge" % (fid, ref, ", ".join(base.edges)))


def _neighbors(p: Plan, base: Segment, spans: Dict[str, Dict[str, Any]]) -> Dict[Tuple[str, str], Tuple[str, str]]:
    """For flanges on the base: (flange, end) -> (neighbour flange, its end) at a shared base corner."""
    at_vertex: Dict[int, List[Tuple[str, str]]] = {}
    for fid, info in spans.items():
        if info["parent"] != "base":
            continue
        edge = info["edge"]
        for end in ("lo", "hi"):
            if info["auto"][end] and edge.vertex[end] is not None:
                at_vertex.setdefault(edge.vertex[end], []).append((fid, end))
    out = {}
    for vid, items in at_vertex.items():
        edges = {}
        for fid, end in items:
            edges.setdefault(spans[fid]["edge"].name, []).append((fid, end))
        if len(edges) != 2:
            continue
        (ea, la), (eb, lb) = list(edges.items())
        if len(la) == 1 and len(lb) == 1:
            out[la[0]] = lb[0]
            out[lb[0]] = la[0]
    return out


def _edge_at_vertex(base: Segment, edge: Edge, end: str) -> Optional[Edge]:
    """The other base edge at ``edge``'s ``end``."""
    vid = edge.vertex[end]
    for other in base.edges.values():
        if other is not edge and vid in (other.vertex["lo"], other.vertex["hi"]):
            return other
    return None


def _inner_corner_trim(edge: Edge, end: str, sb: float, other: Edge, other_sb: float) -> float:
    """How far from the corner, along ``edge``, the two flanges' bend strips meet (convex corners)."""
    v = edge.at(edge.lo if end == "lo" else edge.hi)
    e_in = edge.e if end == "lo" else _mul2(edge.e, -1.0)  # from the corner into the edge
    # lines: points at depth sb inside edge, and depth other_sb inside the other edge
    p1 = _add2(v, _mul2(edge.n, -sb))
    d1 = edge.e
    p2 = _add2(v, _mul2(other.n, -other_sb))
    d2 = other.e
    den = _cross2(d1, d2)
    if abs(den) < 1e-12:
        return 0.0
    tpar = _cross2(_sub2(p2, p1), d2) / den
    x = _add2(p1, _mul2(d1, tpar))
    return max(0.0, _dot2(_sub2(x, v), e_in))


def plan(desc: Dict[str, Any]) -> Plan:
    """Everything needed to build the folded part and the flat pattern (see the module docstring)."""
    p = Plan(desc)
    t = p.t
    base = _base_segment(p)
    p.segments["base"] = base
    p.order.append("base")
    flanges = _expand_flanges(desc.get("flanges") or [], t)
    for f in flanges:
        p.flanges[f["id"]] = f

    # Parents first (a flange may be listed before the flange it is on).
    pending = list(flanges)
    resolved: List[Dict[str, Any]] = []
    known = {"base"}
    while pending:
        progress = False
        for f in list(pending):
            parent_id = _parent_of(f, p.flanges)
            if parent_id != "base" and parent_id not in known:
                continue
            if parent_id == f["id"]:
                raise ToolError("flange %s cannot be on its own edge" % f["id"])
            resolved.append(f)
            known.add(f["id"])
            pending.remove(f)
            progress = True
        if not progress:
            raise ToolError("flanges %s depend on each other in a loop" % ", ".join(f["id"] for f in pending))

    # Bend parameters first: neighbours at corners need each other's setbacks.
    params: Dict[str, Dict[str, Any]] = {}
    for f in resolved:
        kind = f["type"]
        if kind == "hem":
            gap = f.get("gap")
            if gap is None:
                gap = t
            gap = max(gap, MIN_HEM_GAP)
            if f.get("gap") is not None and f["gap"] < MIN_HEM_GAP:
                p.notes.append("hem %s: a closed hem is modelled with a %s mm gap" % (f["id"], _fmt(MIN_HEM_GAP)))
            radius = gap / 2.0
            angle = 180.0
        else:
            radius = float(f.get("radius") or p.radius)
            angle = float(f.get("angle") or 90.0)
        sb = setback(kind, angle, radius, t)
        k, src = p.k_factor(radius)
        ba = bend_allowance(angle, radius, k, t)
        params[f["id"]] = {"radius": radius, "angle": angle, "setback": sb, "k": k, "k_source": src, "allowance": ba,
                           "deduction": 2 * sb - ba, "sigma": 1.0 if f["direction"] == "up" else -1.0}

    # Spans on their edges, before corner trims.
    spans: Dict[str, Dict[str, Any]] = {}

    def make_span(f: Dict[str, Any]) -> None:
        seg, edge = _find_edge(p, f["edge"], f["id"])
        spans[f["id"]] = {"parent": seg.id, "edge": edge,
                          "a": edge.lo + float(f.get("offset_start") or 0.0),
                          "b": edge.hi - float(f.get("offset_end") or 0.0),
                          "auto": {"lo": not f.get("offset_start"), "hi": not f.get("offset_end")}}

    # Flanges on the base: their corners are known before any flange segment exists.
    base_flanges = [f for f in resolved if _parent_of(f, p.flanges) == "base"]
    for f in base_flanges:
        make_span(f)
    nb = _neighbors(p, base, spans)
    ears: Dict[Tuple[str, str], float] = {}
    corner_ext: Dict[Tuple[str, str], List[Vec2]] = {}
    ids = [x["id"] for x in flanges]
    for f in base_flanges:
        fid = f["id"]
        info = spans[fid]
        edge = info["edge"]
        p.ends[fid] = {}
        for end in ("lo", "hi"):
            other = nb.get((fid, end))
            convex = edge.convex[end]
            if other is not None and convex:
                ofid = other[0]
                oedge = spans[ofid]["edge"]
                trim = _inner_corner_trim(edge, end, params[fid]["setback"], oedge, params[ofid]["setback"])
                if end == "lo":
                    info["a"] = max(info["a"], edge.lo + trim)
                else:
                    info["b"] = min(info["b"], edge.hi - trim)
                # The corner outside both bends goes: from where the bends' inner lines meet, out past the
                # corner.
                ext = t + 1.0
                x = edge.at(edge.lo + trim if end == "lo" else edge.hi - trim, -params[fid]["setback"])
                v = edge.at(edge.lo if end == "lo" else edge.hi)
                corner_ext[(fid, end)] = [edge.at(edge.lo + trim if end == "lo" else edge.hi - trim, ext), x,
                                          _add2(x, _mul2(oedge.n, params[ofid]["setback"] + ext)),
                                          _add2(v, _mul2(_add2(edge.n, oedge.n), ext))]
                state = "corner"
                # A closed corner: the flat parts reach over the corner when both flanges are plain
                # 90 deg flanges bent the same way at a square corner. One runs out to the corner (flush
                # with the other's outside), the other stops at its inside less the gap.
                fa, fb = p.flanges[fid], p.flanges[ofid]
                if (desc.get("corners") or "overlap") == "overlap" and fa["type"] == fb["type"] == "flange" \
                        and abs(params[fid]["angle"] - 90) < 1e-9 and abs(params[ofid]["angle"] - 90) < 1e-9 \
                        and fa["direction"] == fb["direction"] and abs(edge.corner_angle[end] - 90.0) < 1e-6:
                    if _covers_corner(fid, edge, ofid, oedge, ids, base_flanges, spans):
                        ears[(fid, end)] = trim
                        state = "overlap"
                    elif trim - t - p.corner_gap > 1e-6:
                        ears[(fid, end)] = trim - t - p.corner_gap
                        state = "butt"
                p.ends[fid][end] = state
            elif convex and info["auto"][end]:
                p.ends[fid][end] = "free"
                if edge.corner_angle[end] < 90.0 - 1e-6:
                    # An acute corner: stop the bend where its inner line meets the other edge, so that it
                    # stays inside the outline.
                    oedge = _edge_at_vertex(base, edge, end)
                    if oedge is not None:
                        trim = _inner_corner_trim(edge, end, params[fid]["setback"], oedge, 0.0)
                        if end == "lo":
                            info["a"] = max(info["a"], edge.lo + trim)
                        else:
                            info["b"] = min(info["b"], edge.hi - trim)
            else:
                p.ends[fid][end] = "interior"

    for f in resolved:
        fid = f["id"]
        if fid not in spans:
            make_span(f)
            info = spans[fid]
            p.ends[fid] = {end: ("free" if info["auto"][end] else "interior") for end in ("lo", "hi")}
        info = spans[fid]
        edge = info["edge"]
        if info["b"] - info["a"] < 1e-6:
            raise ToolError("flange %s has no width left on edge %s (%s mm long): the offsets or the neighbouring "
                            "flanges' bends take it all" % (fid, edge.name, _fmt(edge.length)))
        parent = p.segments[info["parent"]]
        _add_flange(p, f, params[fid], parent, edge, info, ears, corner_ext)

    _check_spans_overlap(p)
    _finish_segments(p)
    _place_cutouts(p)
    from . import sheet_metal_forms

    sheet_metal_forms.place(p)
    return p


def _covers_corner(fid: str, edge: Edge, ofid: str, oedge: Edge, ids: List[str], base_flanges: List[Dict[str, Any]],
                   spans: Dict[str, Dict[str, Any]]) -> bool:
    """Whether ``fid`` (rather than ``ofid``) runs out over their shared corner: the flange on the longer edge,
    then the one parallel to the first flange on the base (so a box closes symmetrically), then the one listed
    first."""
    def key(f_id: str, e: Edge) -> Tuple[float, int, int]:
        first = spans[base_flanges[0]["id"]]["edge"]
        parallel = abs(_cross2(e.e, first.e)) < 1e-9
        return (-round(e.length, 6), 0 if parallel else 1, ids.index(f_id))

    return key(fid, edge) < key(ofid, oedge)


def _parent_of(f: Dict[str, Any], flanges: Dict[str, Dict[str, Any]]) -> str:
    """The id of the segment a flange is on: 'base' or another flange's id."""
    ref = f["edge"].strip()
    if ref.endswith(".end"):
        ref = ref[:-4]
    return ref if ref in flanges else "base"


def _add_flange(p: Plan, f: Dict[str, Any], prm: Dict[str, Any], parent: Segment, edge: Edge,
                info: Dict[str, Any], ears: Dict[Tuple[str, str], float],
                corner_ext: Dict[Tuple[str, str], List[Vec2]]) -> None:
    t = p.t
    fid = f["id"]
    a, b = info["a"], info["b"]
    sb, ba, bd = prm["setback"], prm["allowance"], prm["deduction"]
    sigma = prm["sigma"]
    th = math.radians(prm["angle"])
    h = float(f["height"])

    bend = Bend(fid, f["type"])
    bend.parent, bend.edge = parent.id, edge.name
    bend.a, bend.b = a, b
    bend.angle, bend.direction = prm["angle"], f["direction"]
    bend.radius, bend.k, bend.k_source = prm["radius"], prm["k"], prm["k_source"]
    bend.setback, bend.allowance, bend.deduction = sb, ba, bd

    # Folded geometry: the bend axis and the section where the parent's flat part ends.
    E3 = parent.lin(edge.e)
    N3 = parent.lin(edge.n)
    Zp = parent.Z
    axis = _unit3(_mul3(_cross3(N3, Zp), sigma))
    w_center = t + prm["radius"] if sigma > 0 else -prm["radius"]
    qa = edge.at(a, -sb)
    qb = edge.at(b, -sb)
    bend.axis_point = parent.point(qa[0], qa[1], w_center)
    bend.axis_dir = axis
    bend.section = [parent.point(qa[0], qa[1], 0.0), parent.point(qb[0], qb[1], 0.0),
                    parent.point(qb[0], qb[1], t), parent.point(qa[0], qa[1], t)]
    # Flat pattern: the developed strip and its centre line.
    zone = [edge.at(a, -sb), edge.at(b, -sb), edge.at(b, -sb + ba), edge.at(a, -sb + ba)]
    bend.flat_zone = [parent.flat(q) for q in zone]
    bend.flat_line = (parent.flat(edge.at(a, -sb + ba / 2.0)), parent.flat(edge.at(b, -sb + ba / 2.0)))
    p.bends.append(bend)

    # The flange's own frame: u as on the parent's edge, v from the virtual sharp (or the fold's outside).
    seg = Segment(fid, f["type"])
    seg.parent = parent.id
    seg.bend = bend
    seg.height = h
    seg.D = E3
    seg.W = _c3(_add3(_mul3(N3, math.cos(th)), _mul3(Zp, sigma * math.sin(th))))
    seg.Z = _c3(_sub3(_mul3(Zp, math.cos(th)), _mul3(N3, sigma * math.sin(th))))
    q00 = edge.at(0.0, -sb)
    start00 = parent.point(q00[0], q00[1], 0.0)  # where the bend starts at u = 0, on the w = 0 face
    end00 = rotate_about(start00, bend.axis_point, axis, th)  # ... and where it ends
    seg.O = _sub3(end00, _mul3(seg.W, sb))
    seg.d = parent.flat_lin(edge.e)
    seg.w = parent.flat_lin(edge.n)
    seg.o = parent.flat(edge.at(0.0, -bd))

    # Outline: the bend's width, plus the flat parts that reach over closed corners.
    lo = a - ears.get((fid, "lo"), 0.0)
    hi = b + ears.get((fid, "hi"), 0.0)
    seg.u_range = (lo, hi)
    seg.outline = [(lo, 0.0), (hi, 0.0), (hi, h), (lo, h)]
    margin = t + 1.0
    strip = [(lo, -margin), (hi, -margin), (hi, sb), (lo, sb)]
    seg.removals.append(("bend %s" % fid, [("poly", strip)]))
    seg.forbidden.append(("bend %s" % fid, [(lo, -margin), (hi, -margin), (hi, sb), (lo, sb)]))
    seg.v_flat = (sb, h)
    end_edge = Edge("end", (0.0, h), (1.0, 0.0), (0.0, 1.0), lo, hi)
    seg.edges["end"] = end_edge
    p.segments[fid] = seg
    p.order.append(fid)

    # What the flange takes from its parent: the bend strip, reliefs where the parent goes on beside
    # the bend, and the corner square where two flanges meet.
    ext = t + 1.0
    # Past a free end at a corner of 90 deg or less the strip runs on beyond the corner (outside the part)
    # so that no sliver is left; elsewhere it stops at the bend: at a corner shared with another flange the
    # corner polygon goes too, at an end inside the edge a relief separates the bend from the material
    # beside it.
    ends = p.ends.get(fid, {})

    def past(end: str) -> bool:
        return ends.get(end) == "free" and edge.corner_angle[end] <= 90.0 + 1e-6

    s_lo = min(a, edge.lo) - ext if past("lo") else a
    s_hi = max(b, edge.hi) + ext if past("hi") else b
    rect = [edge.at(s_lo, -sb), edge.at(s_hi, -sb), edge.at(s_hi, ext), edge.at(s_lo, ext)]
    parent.removals.append(("bend %s" % fid, [("poly", rect)]))
    for end in ("lo", "hi"):
        if (fid, end) in corner_ext:
            parent.removals.append(("corner of %s" % fid, [("poly", corner_ext[(fid, end)])]))
    parent.forbidden.append(("bend %s" % fid, [edge.at(a, -sb), edge.at(b, -sb), edge.at(b, ext), edge.at(a, ext)]))

    relief = f.get("relief") or "rect"
    rw = float(f["relief_width"]) if f.get("relief_width") is not None else t
    rd = float(f["relief_depth"]) if f.get("relief_depth") is not None else t
    interior_ends = [end for end in ("lo", "hi") if ends.get(end) == "interior"]
    if f["type"] == "jog" and f.get("jog_of"):
        interior_ends = []
    for end in interior_ends:
        if relief == "none" or rw <= 0:
            continue
        u_end = a if end == "lo" else b
        u_out = u_end - rw if end == "lo" else u_end + rw
        lo_u, hi_u = min(u_end, u_out), max(u_end, u_out)
        depth = sb + rd
        if relief == "rect":
            prims = [("poly", [edge.at(lo_u, -depth), edge.at(hi_u, -depth), edge.at(hi_u, ext), edge.at(lo_u, ext)])]
        else:
            mid = (lo_u + hi_u) / 2.0
            prims = stadium(edge.at(mid, -depth + rw / 2.0), edge.at(mid, ext), rw / 2.0)
        parent.removals.append(("relief %s" % fid, prims))
    p.ends[fid]["relief"] = relief if interior_ends else "not needed"


def _check_spans_overlap(p: Plan) -> None:
    by_edge: Dict[Tuple[str, str], List[Bend]] = {}
    for b in p.bends:
        by_edge.setdefault((b.parent, b.edge), []).append(b)
    for (parent, edge), bends in by_edge.items():
        bends.sort(key=lambda x: x.a)
        for x, y in zip(bends, bends[1:]):
            if y.a < x.b - 1e-6:
                raise ToolError("flanges %s and %s overlap on edge %s of %s (%s..%s and %s..%s mm along it); give "
                                "offset_start / offset_end so they are apart" % (
                                    x.id, y.id, edge, parent, _fmt(x.a), _fmt(x.b), _fmt(y.a), _fmt(y.b)))


def _finish_segments(p: Plan) -> None:
    """Flat length checks: a flange's flat part runs from its own bend to the bends on its far edge."""
    for sid in p.order:
        seg = p.segments[sid]
        if sid == "base":
            continue
        end_sb = max([b.setback for b in p.bends if b.parent == sid] or [0.0])
        flat = seg.height - seg.v_flat[0] - end_sb
        seg.v_flat = (seg.v_flat[0], seg.height - end_sb)
        if flat < -1e-6:
            f = p.flanges[sid]
            if f["type"] == "jog":
                step = f.get("jog_offset")
                if step is not None:
                    raise ToolError("jog %s: an offset of %s mm is too small for two %s deg bends of radius %s in %s mm "
                                    "sheet; make it larger, the angle smaller or the radius smaller" % (
                                        sid, _fmt(step), _fmt(seg.bend.angle), _fmt(seg.bend.radius), _fmt(p.t)))
            need = seg.v_flat[0] + end_sb
            what = "hem" if f["type"] == "hem" else "flange"
            raise ToolError("%s %s: height %s mm is shorter than its bend%s (%s mm: setback %s mm%s)" % (
                what, sid, _fmt(seg.height), "s need" if end_sb else " needs", _fmt(need), _fmt(seg.v_flat[0]),
                " plus %s mm for the next bend" % _fmt(end_sb) if end_sb else ""))


def _place_cutouts(p: Plan) -> None:
    for c in p.desc.get("cutouts") or []:
        face = c["face"]
        if face not in p.segments:
            raise ToolError("cutout %s is on %r, which is not a face of this part. Faces: %s" % (
                c["id"], face, ", ".join(p.order)))
        seg = p.segments[face]
        prims = cutout_primitives(c)
        for why, poly in seg.forbidden:
            if prims_distance(prims, poly) <= 1e-9:
                raise ToolError("cutout %s crosses the %s zone of %s: cutouts must lie on the flat part of their face "
                                "(%s)" % (c["id"], why, face, flat_range_text(p, seg)))
        seg.cutouts.append((c["id"], prims))


def flat_range_text(p: Plan, seg: Segment) -> str:
    if seg.id == "base":
        return "x, y inside the base outline, away from the bends"
    return "u %s..%s, v %s..%s" % (_fmt(seg.u_range[0]), _fmt(seg.u_range[1]), _fmt(seg.v_flat[0]), _fmt(seg.v_flat[1]))


# ----------------------------------------------------------------------------------------------
# results
# ----------------------------------------------------------------------------------------------

def faces_summary(p: Plan) -> List[Dict[str, Any]]:
    """Where each face's flat (u, v) coordinates are in 3D, for cutouts and to check the result."""
    out = []
    for sid in p.order:
        seg = p.segments[sid]
        if sid == "base":
            out.append({"face": "base", "coordinates": "x, y of the base (z = 0 bottom, z = %s top)" % _fmt(p.t),
                        "edges": list(seg.edges)})
            continue
        f = p.flanges[sid]
        item: Dict[str, Any] = {"face": sid, "type": f["type"], "on": seg.bend.parent + "." + seg.bend.edge
                                if seg.bend.parent != "base" else seg.bend.edge,
                                "height": _num(seg.height), "u_range": [_num(x) for x in seg.u_range],
                                "flat_v_range": [_num(x) for x in seg.v_flat],
                                "origin": [_num(x) for x in seg.point(0, 0, 0)],
                                "u_axis": [_num(x) for x in seg.D], "v_axis": [_num(x) for x in seg.W],
                                "outside_normal": [_num(-x) for x in seg.Z] if f["direction"] == "up"
                                else [_num(x) for x in seg.Z]}
        if f.get("jog_offset") is not None:
            item["jog_offset"] = _num(f["jog_offset"])
        ends = p.ends.get(sid) or {}
        if ends:
            item["ends"] = {"start": ends.get("lo"), "end": ends.get("hi")}
            if ends.get("relief") not in (None, "not needed"):
                item["relief"] = ends["relief"]
        out.append(item)
    return out


def describe_plan(p: Plan) -> Dict[str, Any]:
    out: Dict[str, Any] = {"thickness": _num(p.t), "inside_radius": _num(p.radius), "material_class": p.material_class}
    if p.desc.get("material"):
        out["material"] = p.desc["material"]
    out["bends"] = [b.describe() for b in p.bends]
    out["faces"] = faces_summary(p)
    if p.notes:
        out["notes"] = list(p.notes)
    return out


def analytic_volume(p: Plan, flat_areas: Dict[str, float]) -> float:
    """Folded volume from the flat regions' areas (``flat_areas`` by segment) and the bends."""
    return sum(flat_areas.values()) * p.t + sum(p.bend_volume(b) for b in p.bends)


# ----------------------------------------------------------------------------------------------
# editing
# ----------------------------------------------------------------------------------------------

def check_thickness_or_gauge(a: Dict[str, Any]) -> None:
    """A call gives the thickness or a gauge, not both (neither would be used silently)."""
    if a.get("thickness") is not None and a.get("gauge") is not None:
        raise ToolError("give thickness or gauge, not both: gauge %s is a thickness of its own" % a["gauge"])


def apply_edit(desc: Dict[str, Any], a: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """A new description from ``desc`` and the sheet_metal tool's arguments for a change, and what changed."""
    check_thickness_or_gauge(a)
    new = dict(desc)
    changed: List[str] = []
    for key in ("thickness", "gauge", "gauge_system", "bend_radius", "k_factor", "material", "corner_gap", "corners",
                "grain", "stock_sheet", "tensile_strength_mpa"):
        if a.get(key) is not None:
            new[key] = a[key]
            changed.append(key)
            if key == "material":
                new.pop("material_class", None)
            if key == "thickness":
                new.pop("gauge", None)
                new.pop("gauge_system", None)
    if a.get("material_class"):
        new["material_class"] = a["material_class"]
    if a.get("bend_table") is not None:
        new["bend_table"] = a["bend_table"]
        changed.append("bend_table")
    base = dict(new.get("base") or {})
    if a.get("outline"):
        base = {"outline": a["outline"]}
        changed.append("outline")
    for key in ("width", "length"):
        if a.get(key) is not None:
            if "outline" in base:
                raise ToolError("the base is an outline; give a new outline instead of %s" % key)
            base[key] = a[key]
            changed.append(key)
    new["base"] = base
    flanges = [dict(f) for f in new.get("flanges") or []]
    cutouts = [dict(c) for c in new.get("cutouts") or []]
    remove = set(a.get("remove") or [])
    from . import sheet_metal_forms

    unknown = remove - {f["id"] for f in flanges} - {c["id"] for c in cutouts} - set(sheet_metal_forms.ids(new))
    if unknown:
        raise ToolError("nothing to remove with id %s. Flanges: %s; cutouts: %s; forms and hardware: %s" % (
            ", ".join(sorted(unknown)), ", ".join(f["id"] for f in flanges) or "none",
            ", ".join(c["id"] for c in cutouts) or "none", ", ".join(sheet_metal_forms.ids(new)) or "none"))
    # removing a flange removes what is on it
    grew = True
    while grew:
        grew = False
        for f in flanges:
            ref = f["edge"][:-4] if f["edge"].endswith(".end") else f["edge"]
            if ref in remove and f["id"] not in remove:
                remove.add(f["id"])
                grew = True
    for c in cutouts:
        if c["face"] in remove:
            remove.add(c["id"])
    if remove:
        changed.append("removed " + ", ".join(sorted(remove)))
    flanges = [f for f in flanges if f["id"] not in remove]
    cutouts = [c for c in cutouts if c["id"] not in remove]
    flanges, ch = _upsert(flanges, a.get("flanges") or [], "flange")
    changed += ch
    cutouts, ch = _upsert(cutouts, a.get("cutouts") or [], "cutout")
    changed += ch
    new["flanges"] = flanges
    new["cutouts"] = cutouts
    changed += sheet_metal_forms.apply_edit(new, a, remove)
    return new, changed


def _upsert(items: List[Dict[str, Any]], updates: List[Dict[str, Any]], what: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    changed = []
    by_id = {x["id"]: x for x in items}
    for u in updates:
        uid = u.get("id")
        if uid and uid in by_id:
            target = by_id[uid]
            fields = [k for k, v in u.items() if k != "id" and v is not None]
            if what == "cutout" and "shape" in fields:
                for k in ("center", "diameter", "width", "height", "length", "radius", "points", "angle"):
                    if k not in u:
                        target.pop(k, None)
            target.update({k: v for k, v in u.items() if v is not None})
            changed.append("%s %s: %s" % (what, uid, ", ".join(fields) or "unchanged"))
        else:
            new = {k: v for k, v in u.items() if v is not None}
            items.append(new)
            if uid:
                by_id[uid] = new
            changed.append("added %s %s" % (what, uid or "(new)"))
    return items, changed


# ----------------------------------------------------------------------------------------------
# design checks for check_manufacturability(process=sheet_metal)
# ----------------------------------------------------------------------------------------------

MIN_FLANGE_RATIO = 4.0  # outside flange length at least 4 x thickness


def design_checks(p: Plan) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Checks that read the part's description: flange lengths, bend reliefs and cutouts near bends."""
    from . import dfm

    t = p.t
    issues: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []
    min_len = MIN_FLANGE_RATIO * t
    for sid in p.order[1:]:
        seg = p.segments[sid]
        f = p.flanges[sid]
        if f.get("jog_of") or f["type"] == "jog":
            continue  # a jog's step is set by its offset
        if seg.height < min_len - 1e-9:
            what = "Hem" if f["type"] == "hem" else "Flange"
            issues.append(dfm.issue("flange_length", "warning", "%s %s is %s mm long, less than %s × the %s mm sheet" % (
                what, sid, _fmt(seg.height), _fmt(MIN_FLANGE_RATIO), _fmt(t)), value=seg.height, limit=min_len,
                location=list(seg.point(sum(seg.u_range) / 2.0, seg.height / 2.0, t / 2.0)), rank=seg.height,
                fix="Make %s at least %s mm high, or the press brake cannot hold it." % (sid, _fmt(min_len)),
                feature=sid))
    checks.append(dfm.check_status("flange_length", "Flange length at least %s × thickness" % _fmt(MIN_FLANGE_RATIO),
                                   issues, "%d flange(s)" % (len(p.order) - 1)))
    for sid in p.order[1:]:
        f = p.flanges[sid]
        ends = p.ends.get(sid) or {}
        interior = [e for e in ("lo", "hi") if ends.get(e) == "interior"]
        if not interior or f.get("jog_of"):
            continue
        names = " and ".join({"lo": "start", "hi": "end"}[e] for e in interior)
        if f.get("relief") == "none":
            issues.append(dfm.issue("bend_relief", "warning", "Flange %s ends inside its edge (%s) without a bend "
                                    "relief: the sheet tears or bulges there" % (sid, names), feature=sid,
                                    fix="Set relief to rect or round on %s." % sid))
            continue
        rw = float(f["relief_width"]) if f.get("relief_width") is not None else t
        if rw < t - 1e-9:
            issues.append(dfm.issue("bend_relief", "warning", "Bend relief of %s is %s mm wide, less than the %s mm "
                                    "sheet" % (sid, _fmt(rw), _fmt(t)), value=rw, limit=t, feature=sid,
                                    fix="Make relief_width at least %s mm." % _fmt(t)))
    checks.append(dfm.check_status("bend_relief", "Bend reliefs where a flange ends inside an edge", issues))
    count = 0
    for sid in p.order:
        seg = p.segments[sid]
        bends = [b for b in p.bends if b.parent == sid] + ([seg.bend] if seg.bend is not None else [])
        for cid, prims in seg.cutouts:
            count += 1
            if len(prims) == 1 and prims[0][0] == "circle":
                continue  # round holes: the geometric hole_edge_distance check measures them
            best = None
            for why, poly in seg.forbidden:
                d = prims_distance(prims, poly)
                if best is None or d < best[0]:
                    best = (d, why)
            if best is None:
                continue
            d, why = best
            bid = why.split()[-1]
            bend = next((b for b in bends if b.id == bid), None)
            radius = bend.radius if bend is not None else p.radius
            lim = 2.5 * t + radius
            if d < lim - 1e-6:
                issues.append(dfm.issue("cutout_bend_distance", "warning", "Cutout %s on %s is %s mm from bend %s" % (
                    cid, sid, _fmt(round(d, 3)), bid), value=d, limit=lim, rank=d, feature=cid,
                    fix="Move %s at least %s mm (2.5 × t + R) from the bend, or it will distort when bent." % (
                        cid, _fmt(lim))))
    checks.append(dfm.check_status("cutout_bend_distance", "Cutouts (not round holes) at least 2.5 × t + R from bends",
                                   issues, "%d cutout(s)" % count))
    near_bend = set(i.get("feature") for i in issues if i["check"] == "cutout_bend_distance")
    _cutout_checks(p, issues, checks, near_bend)
    _grain_checks(p, issues, checks)
    from . import sheet_metal_forms

    sheet_metal_forms.design_checks(p, issues, checks)
    return issues, checks


MIN_CUTOUT_GAP_RATIO = 2.0  # between cutouts, and from a cutout to the sheet's edge, at least 2 x thickness
MIN_CUTOUT_WIDTH_RATIO = 1.0  # a punched slot or opening at least as wide as the sheet is thick


def _prim_gap(a: Sequence[Prim], b: Sequence[Prim]) -> float:
    """Distance between two cutouts (unions of primitives), from sampled outlines: 0 when they touch."""
    def to(q: Vec2, prims: Sequence[Prim]) -> float:
        best = float("inf")
        for p in prims:
            if p[0] == "circle":
                best = min(best, max(0.0, _len2(_sub2(q, p[1])) - p[2]))
            else:
                best = min(best, distance_to_polygon(q, p[1]))
        return best

    best = float("inf")
    for x, y in ((a, b), (b, a)):
        for p in x:
            for q in _prim_samples(p):
                best = min(best, to(q, y))
    return best


def _edge_gap(prims: Sequence[Prim], outline: Sequence[Vec2]) -> float:
    n = len(outline)
    return min(min(_seg_dist(q, outline[i], outline[(i + 1) % n]) for i in range(n))
               for p in prims for q in _prim_samples(p))


def _narrowest(c: Dict[str, Any]) -> Optional[float]:
    if c["shape"] == "rect":
        return min(c["width"], c["height"])
    if c["shape"] == "slot":
        return c["width"]
    return None


def _cutout_checks(p: Plan, issues: List[Dict[str, Any]], checks: List[Dict[str, Any]], near_bend: set) -> None:
    """Cutout spacing, distance to the sheet's edge and narrow openings, from the description (round
    holes alone are left to the geometric checks, which measure them on the solid)."""
    from . import dfm

    t = p.t
    gap = MIN_CUTOUT_GAP_RATIO * t
    by_id = {c["id"]: c for c in p.desc.get("cutouts") or []}
    pairs = 0
    for sid in p.order:
        seg = p.segments[sid]
        cuts = seg.cutouts
        for i in range(len(cuts)):
            for j in range(i + 1, len(cuts)):
                (ia, pa), (ib, pb) = cuts[i], cuts[j]
                if all(len(x) == 1 and x[0][0] == "circle" for x in (pa, pb)):
                    continue
                pairs += 1
                d = _prim_gap(pa, pb)
                if d < gap - 1e-6:
                    issues.append(dfm.issue("cutout_spacing", "warning", "Cutouts %s and %s on %s are %s mm apart" % (
                        ia, ib, sid, _fmt(round(d, 3))), value=d, limit=gap, rank=d, feature=ia,
                        fix="Keep cutouts at least %s mm (2 × t) apart, or the web between them tears or bulges "
                            "when punched." % _fmt(gap)))
    checks.append(dfm.check_status("cutout_spacing", "Cutouts at least 2 × t apart", issues, "%d pair(s)" % pairs))
    count = 0
    for sid in p.order:
        seg = p.segments[sid]
        for cid, prims in seg.cutouts:
            if (len(prims) == 1 and prims[0][0] == "circle") or cid in near_bend or len(seg.outline) < 3:
                continue
            count += 1
            d = _edge_gap(prims, seg.outline)
            if d < gap - 1e-6:
                issues.append(dfm.issue("cutout_edge_distance", "warning", "Cutout %s is %s mm from the edge of %s" % (
                    cid, _fmt(round(d, 3)), sid), value=d, limit=gap, rank=d, feature=cid,
                    fix="Move %s at least %s mm (2 × t) from the edge, or open it to the edge as a notch." % (
                        cid, _fmt(gap))))
    checks.append(dfm.check_status("cutout_edge_distance", "Cutouts at least 2 × t from the sheet's edges", issues,
                                   "%d cutout(s)" % count))
    narrow = 0
    for cid, c in by_id.items():
        w = _narrowest(c)
        if w is None:
            continue
        narrow += 1
        lim = MIN_CUTOUT_WIDTH_RATIO * t
        if w < lim - 1e-9:
            issues.append(dfm.issue("cutout_width", "warning", "Cutout %s is %s mm wide, narrower than the %s mm sheet" % (
                cid, _fmt(w), _fmt(t)), value=w, limit=lim, rank=w, feature=cid,
                fix="Make %s at least %s mm wide, or laser-cut it: a punch that narrow breaks." % (cid, _fmt(lim))))
    checks.append(dfm.check_status("cutout_width", "Slots and openings at least as wide as the sheet is thick", issues,
                                   "%d cutout(s)" % narrow))


def _grain_checks(p: Plan, issues: List[Dict[str, Any]], checks: List[Dict[str, Any]]) -> None:
    """Bends along the rolling direction crack sooner on the outside, most of all in hard material
    and at tight radii."""
    from . import dfm
    from .sheet_metal_shop import ALONG_GRAIN_DEG, GRAIN_RISK_RATIO, angle_to_grain, grain_relation

    grain = p.desc.get("grain")
    if not grain:
        checks.append(dfm.check_status("grain_direction", "Bends across the grain", issues,
                                       skipped="no grain direction given (grain x or y)"))
        return
    for b in p.bends:
        ang = angle_to_grain(b.flat_line, grain)
        if grain_relation(ang) != "along the grain":
            continue
        tight = b.radius < GRAIN_RISK_RATIO * p.t - 1e-9 or b.kind == "hem"
        severity = "warning" if tight or p.material_class == "hard" else "info"
        issues.append(dfm.issue("grain_direction", severity, "Bend %s runs along the grain (%s° to the rolling "
                                "direction)%s" % (b.id, _fmt(round(ang)), ", at a tight radius" if tight else ""),
                                value=ang, limit=ALONG_GRAIN_DEG, unit="deg", feature=b.id,
                                fix="Turn the blank so %s crosses the grain, or use an inside radius of at least %s mm "
                                    "(%s × t); the outside of the bend may crack." % (
                                        b.id, _fmt(GRAIN_RISK_RATIO * p.t), _fmt(GRAIN_RISK_RATIO))))
    checks.append(dfm.check_status("grain_direction", "Bends across the grain (rolling direction %s)" % grain, issues,
                                   "%d bend(s)" % len(p.bends)))
