"""Forms and hardware on sheet metal parts: embosses, ribs, louvres and extruded (tapped) holes,
and self-clinching nuts, studs and standoffs.

A form or a fastener sits on the flat part of one face (the base or a flange), in that face's (u, v)
coordinates like a cutout. The plan in this module needs no FreeCAD: it validates the description,
gives each item a footprint (a union of circles and polygons) and, for extruded holes and hardware,
the hole cut in the flat blank. Those holes join the face's cutouts, so they are in the folded solid
and in the flat pattern like any cutout. The raised shapes are added to the folded solid afterwards
(:func:`apply_forms`); the flat pattern shows each form's footprint on the FORM layer, for the punch
or the form tool. Hardware bodies go in a separate object, so the part's mass stays the sheet's.

The hardware table holds typical values for self-clinching fasteners (mounting hole, the thinnest
sheet, the distance from the hole's centre to the sheet's edge, and the body's size); check them
against the catalogue of the fastener you buy. See docs/sheet-metal.md.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from . import sheet_metal as sm
from .registry import ToolError

FORM_TYPES = ["emboss", "rib", "louvre", "extruded_hole"]
EMBOSS_SHAPES = ["circle", "rect"]
FORM_SIDES = ["up", "down"]
OPEN_SIDES = ["left", "right"]
HARDWARE_TYPES = ["nut", "stud", "standoff"]
DEFAULT_WALL_ANGLE = 30.0  # degrees from the face's normal: the side walls of embosses, ribs and louvres
MIN_TOP = 0.2  # mm: the narrowest top an emboss's inside may have
PILOT_RATIO = 0.5  # extruded holes: the default collar height leaves a pilot hole of half the bore
FORM_LAYER = "FORM"

# Self-clinching fasteners, typical values (steel, for steel and aluminium sheet up to about HRB 80).
# thread: (mounting hole, thinnest sheet, hole centre to sheet edge, body diameter, body height)
NUTS: Dict[str, Tuple[float, float, float, float, float]] = {
    "M2.5": (4.22, 0.8, 4.8, 6.3, 1.5),
    "M3": (4.22, 0.8, 4.8, 6.3, 1.5),
    "M3.5": (4.75, 0.8, 5.6, 7.1, 1.5),
    "M4": (5.41, 0.8, 6.9, 7.9, 2.0),
    "M5": (6.35, 0.8, 7.1, 8.7, 2.0),
    "M6": (8.75, 1.4, 8.6, 11.1, 4.1),
    "M8": (10.5, 1.4, 9.7, 12.6, 5.5),
}
# thread: (mounting hole, thinnest sheet, hole centre to sheet edge, head diameter, head height)
STUDS: Dict[str, Tuple[float, float, float, float, float]] = {
    "M2.5": (2.5, 1.0, 5.6, 4.1, 1.0),
    "M3": (3.0, 1.0, 5.6, 4.6, 1.0),
    "M4": (4.0, 1.0, 7.1, 5.9, 1.0),
    "M5": (5.0, 1.0, 7.1, 6.9, 1.0),
    "M6": (6.0, 1.6, 8.0, 8.3, 1.5),
    "M8": (8.0, 2.4, 9.7, 10.8, 2.0),
}
# thread: (mounting hole, thinnest sheet, hole centre to sheet edge, barrel diameter, head height)
STANDOFFS: Dict[str, Tuple[float, float, float, float, float]] = {
    "M2.5": (4.22, 1.0, 6.4, 4.2, 1.0),
    "M3": (4.22, 1.0, 6.4, 4.2, 1.0),
    "M3.5": (5.41, 1.0, 6.9, 5.4, 1.0),
    "M4": (7.14, 1.0, 7.9, 7.1, 1.5),
    "M5": (7.14, 1.0, 7.9, 7.1, 1.5),
}
HARDWARE = {"nut": NUTS, "stud": STUDS, "standoff": STANDOFFS}
DEFAULT_LENGTH = {"stud": 10.0, "standoff": 8.0}

# Design rules (rules of thumb from sheet metal design guides)
FORM_BEND_RATIO = 3.0  # forms at least 3 x t + R from a bend
FORM_EDGE_RATIO = 3.0  # forms at least 3 x t from the sheet's edge
FORM_GAP_RATIO = 3.0  # forms at least 3 x t from each other and from hardware
MAX_HEIGHT_RATIO = {"emboss": 3.0, "rib": 3.0, "louvre": 5.0}  # deeper than this x t risks tearing


def _num(v: Any, what: str, minimum: Optional[float] = None, positive: bool = False) -> float:
    return sm._number(v, what, minimum=minimum, positive=positive)


def _point(v: Any, what: str) -> sm.Vec2:
    return sm._point(v, what)


def thread_key(size: Any) -> str:
    s = str(size or "").strip().upper().replace(" ", "")
    if s and s[0] != "M":
        s = "M" + s
    return s


# ----------------------------------------------------------------------------------------------
# the description
# ----------------------------------------------------------------------------------------------

def normalize_form(f: Dict[str, Any], i: int, used: set, t: float) -> Dict[str, Any]:
    what = "forms[%d]" % i
    if not isinstance(f, dict):
        raise ToolError("%s must be an object" % what)
    kind = f.get("type") or "emboss"
    if kind not in FORM_TYPES:
        raise ToolError("%s.type must be one of %s" % (what, ", ".join(FORM_TYPES)))
    fid = str(f.get("id") or sm.next_id("M", sorted(used)))
    sm._check_id(fid, what + ".id")
    if fid in used:
        raise ToolError("%s.id %r is already used" % (what, fid))
    used.add(fid)
    what = "%s %s" % (kind.replace("_", " "), fid)
    out: Dict[str, Any] = {"id": fid, "type": kind, "face": str(f.get("face") or "base")}
    side = f.get("side") or "up"
    if side not in FORM_SIDES:
        raise ToolError("%s.side must be up or down" % what)
    out["side"] = side
    if kind == "rib":
        out["start"] = list(_point(f.get("start"), what + ".start"))
        out["end"] = list(_point(f.get("end"), what + ".end"))
        if math.hypot(out["end"][0] - out["start"][0], out["end"][1] - out["start"][1]) < 1e-6:
            raise ToolError("%s: start and end are the same point" % what)
    else:
        out["center"] = list(_point(f.get("center"), what + ".center"))
    if kind == "extruded_hole":
        if f.get("thread"):
            from .standards import tap_drill

            size = thread_key(f["thread"])
            try:
                out["diameter"] = round(tap_drill(size), 3)
            except Exception:
                raise ToolError("%s: no tap drill for thread %r; give diameter instead" % (what, f["thread"]))
            out["thread"] = size
        else:
            out["diameter"] = _num(f.get("diameter"), what + ".diameter (or thread)", positive=True)
        out["wall"] = _num(f.get("wall") if f.get("wall") is not None else round(0.4 * t, 3), what + ".wall", positive=True)
        if f.get("height") is not None:
            out["height"] = _num(f["height"], what + ".height", positive=True)
        else:
            out["height"] = default_collar_height(out["diameter"], out["wall"], t)
        if out["height"] <= t + 1e-9:
            raise ToolError("%s: height %s mm is the collar's total height from the far face; make it more than the "
                            "%s mm sheet" % (what, sm._fmt(out["height"]), sm._fmt(t)))
        pilot_diameter(out, t)  # raises when the collar needs more metal than the hole gives
        return out
    out["height"] = _num(f.get("height"), what + ".height", positive=True)
    angle = f.get("wall_angle")
    out["wall_angle"] = _num(angle if angle is not None else DEFAULT_WALL_ANGLE, what + ".wall_angle", minimum=0.0)
    if out["wall_angle"] > 60.0:
        raise ToolError("%s.wall_angle must be at most 60 degrees from the normal" % what)
    if kind == "emboss":
        shape = f.get("shape") or ("rect" if f.get("width") is not None else "circle")
        if shape not in EMBOSS_SHAPES:
            raise ToolError("%s.shape must be circle or rect" % what)
        out["shape"] = shape
        if shape == "circle":
            out["diameter"] = _num(f.get("diameter"), what + ".diameter", positive=True)
        else:
            out["width"] = _num(f.get("width"), what + ".width", positive=True)
            out["length"] = _num(f.get("length"), what + ".length", positive=True)
    elif kind == "rib":
        out["width"] = _num(f.get("width"), what + ".width", positive=True)
    else:  # louvre
        out["length"] = _num(f.get("length"), what + ".length", positive=True)
        out["width"] = _num(f.get("width"), what + ".width", positive=True)
        open_side = f.get("open") or "left"
        if open_side not in OPEN_SIDES:
            raise ToolError("%s.open must be left or right (of the louvre's length direction)" % what)
        out["open"] = open_side
        if out["width"] > out["length"] + 1e-9:
            raise ToolError("%s: width (the opening's depth) must not exceed length" % what)
    if kind != "rib" and f.get("angle"):
        out["angle"] = _num(f["angle"], what + ".angle")
    _check_inside(out, t, what)
    return out


def default_collar_height(d: float, wall: float, t: float) -> float:
    """The tallest collar a pilot hole of half the bore gives metal for, at most 2 x t."""
    outer = d + 2.0 * wall
    h = t + t * (d * d - (PILOT_RATIO * d) ** 2) / (outer * outer - d * d)
    return round(min(2.0 * t, h), 3)


def pilot_diameter(f: Dict[str, Any], t: float) -> float:
    """The hole to cut in the blank for an extruded hole: the metal of the disc between it and the
    collar's bore becomes the collar beyond the sheet (constant volume, no thinning of the sheet)."""
    d, h, w = f["diameter"], f["height"], f["wall"]
    outer = d + 2.0 * w
    sq = d * d - (outer * outer - d * d) * (h - t) / t
    if sq < (0.25 * d) ** 2:
        raise ToolError("extruded hole %s: a %s mm collar %s mm high with %s mm walls needs more metal than the hole "
                        "gives; make it lower or its wall thinner" % (f["id"], sm._fmt(d), sm._fmt(h), sm._fmt(w)))
    return math.sqrt(sq)


def _check_inside(f: Dict[str, Any], t: float, what: str) -> None:
    """The emboss's inside (the footprint less the wall, then less the slope) must keep a top."""
    narrow = _narrow_side(f)
    inset = t / math.cos(math.radians(f["wall_angle"])) + f["height"] * math.tan(math.radians(f["wall_angle"]))
    if narrow - 2.0 * inset < MIN_TOP - 1e-9:
        raise ToolError("%s is too narrow for its height in %s mm sheet: its inside would close up. Make it at least "
                        "%s mm wide, lower, or with steeper walls" % (what, sm._fmt(t), sm._fmt(round(
                            2.0 * inset + MIN_TOP, 2))))


def _narrow_side(f: Dict[str, Any]) -> float:
    if f["type"] == "emboss":
        return f["diameter"] if f["shape"] == "circle" else min(f["width"], f["length"])
    return f["width"]


def normalize_hardware(h: Dict[str, Any], i: int, used: set) -> Dict[str, Any]:
    what = "hardware[%d]" % i
    if not isinstance(h, dict):
        raise ToolError("%s must be an object" % what)
    kind = h.get("type") or "nut"
    if kind not in HARDWARE_TYPES:
        raise ToolError("%s.type must be one of %s" % (what, ", ".join(HARDWARE_TYPES)))
    hid = str(h.get("id") or sm.next_id("P", sorted(used)))
    sm._check_id(hid, what + ".id")
    if hid in used:
        raise ToolError("%s.id %r is already used" % (what, hid))
    used.add(hid)
    what = "%s %s" % (kind, hid)
    size = thread_key(h.get("thread") or h.get("size"))
    table = HARDWARE[kind]
    if size not in table:
        raise ToolError("%s: no self-clinching %s for thread %r; sizes: %s" % (what, kind, h.get("thread") or "",
                                                                             ", ".join(table)))
    out: Dict[str, Any] = {"id": hid, "type": kind, "thread": size, "face": str(h.get("face") or "base"),
                           "center": list(_point(h.get("center"), what + ".center"))}
    side = h.get("side") or "up"
    if side not in FORM_SIDES:
        raise ToolError("%s.side must be up or down" % what)
    out["side"] = side
    if kind in DEFAULT_LENGTH:
        out["length"] = _num(h.get("length") if h.get("length") is not None else DEFAULT_LENGTH[kind],
                             what + ".length", positive=True)
    return out


def normalize(desc: Dict[str, Any], t: float) -> Dict[str, Any]:
    """The forms and hardware of a description, validated (only the keys given)."""
    out: Dict[str, Any] = {}
    used = {"base"} | {str(f.get("id")) for f in desc.get("flanges") or [] if isinstance(f, dict) and f.get("id")}
    used |= {str(c.get("id")) for c in desc.get("cutouts") or [] if isinstance(c, dict) and c.get("id")}
    if desc.get("forms"):
        out["forms"] = [normalize_form(f, i, used, t) for i, f in enumerate(desc["forms"])]
    if desc.get("hardware"):
        out["hardware"] = [normalize_hardware(h, i, used) for i, h in enumerate(desc["hardware"])]
    return out


def mounting_hole(h: Dict[str, Any]) -> float:
    return HARDWARE[h["type"]][h["thread"]][0]


# ----------------------------------------------------------------------------------------------
# footprints and placement
# ----------------------------------------------------------------------------------------------

def _frame(f: Dict[str, Any]) -> Tuple[float, float]:
    a = math.radians(float(f.get("angle") or 0.0))
    return math.cos(a), math.sin(a)


def outline(f: Dict[str, Any], inset: float = 0.0) -> Tuple[str, Any]:
    """The footprint of a form shrunk by ``inset``: ("circle", c, r), ("rect", c, length, width, (cos, sin))
    or ("stadium", p1, p2, r)."""
    kind = f["type"]
    if kind == "rib":
        return ("stadium", tuple(f["start"]), tuple(f["end"]), f["width"] / 2.0 - inset)
    if kind == "extruded_hole":
        return ("circle", tuple(f["center"]), f["diameter"] / 2.0 + f["wall"] - inset)
    if kind == "emboss" and f["shape"] == "circle":
        return ("circle", tuple(f["center"]), f["diameter"] / 2.0 - inset)
    if kind == "emboss":
        return ("rect", tuple(f["center"]), f["width"] - 2 * inset, f["length"] - 2 * inset, _frame(f))
    return ("rect", tuple(f["center"]), f["length"] - 2 * inset, f["width"] - 2 * inset, _frame(f))


def primitives(o: Tuple[str, Any]) -> List[sm.Prim]:
    """An outline as the cutout primitives the distance checks use."""
    if o[0] == "circle":
        return [("circle", o[1], o[2])]
    if o[0] == "stadium":
        return sm.stadium(o[1], o[2], o[3])
    (cx, cy), a, b, (c, s) = o[1], o[2], o[3], o[4]
    return [sm._rect_poly((cx, cy), a, b, math.degrees(math.atan2(s, c)))]


def footprint(f: Dict[str, Any]) -> List[sm.Prim]:
    return primitives(outline(f))


def hardware_footprint(h: Dict[str, Any]) -> List[sm.Prim]:
    """What the fastener covers on its face: its body or head, at least the mounting hole."""
    row = HARDWARE[h["type"]][h["thread"]]
    return [("circle", tuple(h["center"]), max(row[0], row[3]) / 2.0)]


def place(p: sm.Plan) -> None:
    """Check that every form and fastener is on a face, off its bends, and add the holes the blank
    needs (extruded holes' pilot holes, mounting holes) to the face's cutouts."""
    for f in p.desc.get("forms") or []:
        seg = _segment(p, f, "form")
        prims = footprint(f)
        _off_bends(p, seg, f, prims)
        if f["type"] == "extruded_hole":
            seg.cutouts.append((f["id"], [("circle", tuple(f["center"]), pilot_diameter(f, p.t) / 2.0)]))
    for h in p.desc.get("hardware") or []:
        seg = _segment(p, h, "fastener")
        _off_bends(p, seg, h, hardware_footprint(h))
        seg.cutouts.append((h["id"], [("circle", tuple(h["center"]), mounting_hole(h) / 2.0)]))


def _segment(p: sm.Plan, item: Dict[str, Any], what: str) -> sm.Segment:
    face = item["face"]
    if face not in p.segments:
        raise ToolError("%s %s is on %r, which is not a face of this part. Faces: %s" % (
            what, item["id"], face, ", ".join(p.order)))
    return p.segments[face]


def _off_bends(p: sm.Plan, seg: sm.Segment, item: Dict[str, Any], prims: List[sm.Prim]) -> None:
    for why, poly in seg.forbidden:
        if sm.prims_distance(prims, poly) <= 1e-9:
            raise ToolError("%s %s crosses the %s zone of %s: forms and hardware must lie on the flat part of their "
                            "face (%s)" % (item["type"].replace("_", " "), item["id"], why, seg.id,
                                           sm.flat_range_text(p, seg)))
    if len(seg.outline) >= 3:
        samples = [q for pr in prims for q in sm._prim_samples(pr)]
        if any(not sm._point_in_poly(q, seg.outline) for q in samples):
            raise ToolError("%s %s reaches past the edge of %s" % (item["type"].replace("_", " "), item["id"], seg.id))


def describe(p: sm.Plan) -> Dict[str, Any]:
    """For the tool's result: one row per form and fastener."""
    out: Dict[str, Any] = {}
    rows = []
    for f in p.desc.get("forms") or []:
        row = {k: f[k] for k in ("id", "type", "face", "side") if k in f}
        if f["type"] == "extruded_hole":
            row.update({"bore": f["diameter"], "collar_height": f["height"], "wall": f["wall"],
                        "pilot_hole": round(pilot_diameter(f, p.t), 3)})
            if f.get("thread"):
                row["thread"] = f["thread"]
        else:
            row["height"] = f["height"]
            o = outline(f)
            row["footprint"] = _footprint_text(o)
        rows.append(row)
    if rows:
        out["forms"] = rows
    rows = []
    for h in p.desc.get("hardware") or []:
        hole, min_t, edge = HARDWARE[h["type"]][h["thread"]][:3]
        row = {"id": h["id"], "type": "self-clinching " + h["type"], "thread": h["thread"], "face": h["face"],
               "side": h["side"], "mounting_hole": hole, "min_sheet": min_t, "min_edge_distance": edge}
        if h.get("length"):
            row["length"] = h["length"]
        rows.append(row)
    if rows:
        out["hardware"] = rows
    return out


def _footprint_text(o: Tuple[str, Any]) -> str:
    if o[0] == "circle":
        return "diameter %s" % sm._fmt(round(2 * o[2], 3))
    if o[0] == "stadium":
        L = math.hypot(o[2][0] - o[1][0], o[2][1] - o[1][1]) + 2 * o[3]
        return "%s x %s" % (sm._fmt(round(L, 3)), sm._fmt(round(2 * o[3], 3)))
    return "%s x %s" % (sm._fmt(round(o[2], 3)), sm._fmt(round(o[3], 3)))


def counts(desc: Dict[str, Any]) -> Tuple[int, int, int]:
    """(forms, kinds of form, fasteners) for costing."""
    forms = desc.get("forms") or []
    return len(forms), len({f.get("type") for f in forms}), len(desc.get("hardware") or [])


# ----------------------------------------------------------------------------------------------
# editing
# ----------------------------------------------------------------------------------------------

def ids(desc: Dict[str, Any]) -> List[str]:
    return [x["id"] for key in ("forms", "hardware") for x in desc.get(key) or []]


def apply_edit(new: Dict[str, Any], a: Dict[str, Any], remove: set) -> List[str]:
    """Forms and hardware of an edited description: remove those with an id in ``remove`` or on a removed
    face, then add or change those given by id. Returns what changed."""
    changed: List[str] = []
    for key, what in (("forms", "form"), ("hardware", "hardware")):
        items = [dict(x) for x in new.get(key) or []]
        gone = [x["id"] for x in items if x["id"] in remove or x.get("face") in remove]
        with_face = [g for g in gone if g not in remove]
        if with_face:
            changed.append("removed with their face " + ", ".join(with_face))
        items = [x for x in items if x["id"] not in gone]
        updates = a.get(key) or []
        for u in updates:
            uid = u.get("id")
            target = next((x for x in items if uid and x["id"] == uid), None)
            if target is not None and u.get("type") and u["type"] != target.get("type"):
                raise ToolError("%s %s is a %s; remove it and add a new one to change its type" % (
                    what, uid, target.get("type")))
            if target is not None and what == "form" and u.get("thread") is not None:
                target.pop("diameter", None)
        items, ch = sm._upsert(items, updates, what)
        changed += ch
        if items or key in new:
            new[key] = items
    return changed


# ----------------------------------------------------------------------------------------------
# design checks
# ----------------------------------------------------------------------------------------------

def design_checks(p: sm.Plan, issues: List[Dict[str, Any]], checks: List[Dict[str, Any]]) -> None:
    """Forms and fasteners near bends, edges and each other; form depth; sheet thickness and hardness
    for self-clinching fasteners."""
    forms = p.desc.get("forms") or []
    hardware = p.desc.get("hardware") or []
    if not forms and not hardware:
        return
    from . import dfm

    t = p.t
    placed: List[Tuple[str, str, List[sm.Prim]]] = []
    for f in forms:
        placed.append((f["id"], f["face"], footprint(f)))
    for h in hardware:
        placed.append((h["id"], h["face"], hardware_footprint(h)))
    edge_gap = FORM_EDGE_RATIO * t
    for f in forms:
        seg = p.segments[f["face"]]
        prims = footprint(f)
        d, bend = _bend_distance(p, seg, prims)
        if bend is not None:
            lim = FORM_BEND_RATIO * t + bend.radius
            if d < lim - 1e-6:
                issues.append(dfm.issue("form_bend_distance", "warning", "%s %s is %s mm from bend %s" % (
                    _name(f), f["id"], sm._fmt(round(d, 3)), bend.id), value=d, limit=lim, rank=d, feature=f["id"],
                    fix="Move %s at least %s mm (3 × t + R) from the bend: forming pulls the bend, and bending "
                        "distorts the form." % (f["id"], sm._fmt(lim))))
        if len(seg.outline) >= 3:
            e = sm._edge_gap(prims, seg.outline)
            if e < edge_gap - 1e-6:
                issues.append(dfm.issue("form_edge_distance", "warning", "%s %s is %s mm from the edge of %s" % (
                    _name(f), f["id"], sm._fmt(round(e, 3)), f["face"]), value=e, limit=edge_gap, rank=e,
                    feature=f["id"], fix="Move %s at least %s mm (3 × t) from the edge, or the edge pulls in "
                                         "when it is formed." % (f["id"], sm._fmt(edge_gap))))
        ratio = MAX_HEIGHT_RATIO.get(f["type"])
        if ratio and f["height"] > ratio * t + 1e-9:
            issues.append(dfm.issue("form_height", "warning", "%s %s is %s mm deep, more than %s × the %s mm sheet" % (
                _name(f), f["id"], sm._fmt(f["height"]), sm._fmt(ratio), sm._fmt(t)), value=f["height"],
                limit=ratio * t, feature=f["id"], fix="Make %s at most %s mm deep, or it may tear at its walls." % (
                    f["id"], sm._fmt(ratio * t))))
    checks.append(dfm.check_status("form_bend_distance", "Forms at least 3 × t + R from bends", issues,
                                   "%d form(s)" % len(forms)))
    checks.append(dfm.check_status("form_edge_distance", "Forms at least 3 × t from the sheet's edges", issues,
                                   "%d form(s)" % len(forms)))
    checks.append(dfm.check_status("form_height", "Forms not deeper than the sheet allows", issues,
                                   "%d form(s)" % len(forms)))
    gap = FORM_GAP_RATIO * t
    pairs = 0
    for i in range(len(placed)):
        for j in range(i + 1, len(placed)):
            (ia, fa, pa), (ib, fb, pb) = placed[i], placed[j]
            if fa != fb:
                continue
            pairs += 1
            d = sm._prim_gap(pa, pb)
            if d < gap - 1e-6:
                issues.append(dfm.issue("form_spacing", "warning", "%s and %s on %s are %s mm apart" % (
                    ia, ib, fa, sm._fmt(round(d, 3))), value=d, limit=gap, rank=d, feature=ia,
                    fix="Keep forms and fasteners at least %s mm (3 × t) apart." % sm._fmt(gap)))
    checks.append(dfm.check_status("form_spacing", "Forms and fasteners at least 3 × t apart", issues,
                                   "%d pair(s)" % pairs))
    for h in hardware:
        hole, min_t, edge = HARDWARE[h["type"]][h["thread"]][:3]
        seg = p.segments[h["face"]]
        c = tuple(h["center"])
        n = len(seg.outline)
        e = min(sm._seg_dist(c, seg.outline[k], seg.outline[(k + 1) % n]) for k in range(n)) if n >= 3 else edge
        d, bend = _bend_distance(p, seg, [("circle", c, 0.0)])
        where, dist = ("the edge of %s" % h["face"], e)
        if bend is not None and d < dist:
            where, dist = ("bend %s" % bend.id, d)
        if dist < edge - 1e-6:
            issues.append(dfm.issue("hardware_edge_distance", "warning", "%s %s %s is %s mm from %s" % (
                h["thread"], h["type"], h["id"], sm._fmt(round(dist, 3)), where), value=dist, limit=edge, rank=dist,
                feature=h["id"], fix="Move %s's centre at least %s mm from edges and bends, or the sheet bulges when "
                                     "it is pressed in." % (h["id"], sm._fmt(edge))))
        if t < min_t - 1e-9:
            issues.append(dfm.issue("hardware_sheet", "warning", "%s %s %s needs a sheet at least %s mm thick; this is "
                                    "%s mm" % (h["thread"], h["type"], h["id"], sm._fmt(min_t), sm._fmt(t)),
                                    value=t, limit=min_t, feature=h["id"],
                                    fix="Use a thicker sheet, a fastener for thin sheet, or a rivet nut."))
    if hardware and p.material_class == "hard":
        issues.append(dfm.issue("hardware_sheet", "warning", "Self-clinching fasteners need a sheet softer than the "
                                "fastener; this sheet is stainless steel or titanium",
                                fix="Use hardened stainless fasteners made for stainless sheet, or rivet nuts."))
    checks.append(dfm.check_status("hardware_edge_distance", "Fasteners far enough from edges and bends", issues,
                                   "%d fastener(s)" % len(hardware)))
    checks.append(dfm.check_status("hardware_sheet", "Sheet thick and soft enough for the fasteners", issues,
                                   "%d fastener(s)" % len(hardware)))


def _name(f: Dict[str, Any]) -> str:
    return f["type"].replace("_", " ").capitalize()


def _bend_distance(p: sm.Plan, seg: sm.Segment, prims: List[sm.Prim]):
    """(distance, bend) to the nearest bend strip on this face, or (inf, None)."""
    best: Tuple[float, Any] = (float("inf"), None)
    bends = [b for b in p.bends if b.parent == seg.id] + ([seg.bend] if seg.bend is not None else [])
    for why, poly in seg.forbidden:
        bid = why.split()[-1]
        bend = next((b for b in bends if b.id == bid), None)
        if bend is None:
            continue
        d = sm.prims_distance(prims, poly)
        if d < best[0]:
            best = (d, bend)
    return best


# ----------------------------------------------------------------------------------------------
# the flat pattern's FORM layer
# ----------------------------------------------------------------------------------------------

def flat_marks(p: sm.Plan) -> List[Any]:
    """The forms' footprints (and a centre cross) in the flat pattern's coordinates, on the FORM layer.
    Extruded holes are marked by the collar's outside diameter around the pilot hole."""
    from ..drawing2d import geometry as g2

    out: List[Any] = []
    for f in p.desc.get("forms") or []:
        seg = p.segments[f["face"]]
        o = outline(f)
        if o[0] == "circle":
            out.append(g2.Circle(seg.flat(o[1]), o[2], FORM_LAYER))
            centre = o[1]
        elif o[0] == "stadium":
            p1, p2, rr = o[1], o[2], o[3]
            for poly in sm.stadium(p1, p2, rr)[:1]:
                pts = [seg.flat(q) for q in poly[1]]
                out.append(g2.Line(pts[1], pts[2], FORM_LAYER))
                out.append(g2.Line(pts[3], pts[0], FORM_LAYER))
            ang = math.atan2(p2[1] - p1[1], p2[0] - p1[0])
            for c, a0 in ((p1, ang + math.pi / 2), (p2, ang - math.pi / 2)):
                out += _flat_arc(seg, c, rr, a0, a0 + math.pi)
            centre = ((p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0)
        else:
            pts = [seg.flat(q) for q in primitives(o)[0][1]]
            out += [g2.Line(pts[k], pts[(k + 1) % 4], FORM_LAYER) for k in range(4)]
            centre = o[1]
        s = min(1.0, 0.25 * _narrow_side(f)) if f["type"] != "extruded_hole" else 0.0
        if s:
            for dx, dy in ((s, 0.0), (0.0, s)):
                out.append(g2.Line(seg.flat((centre[0] - dx, centre[1] - dy)), seg.flat((centre[0] + dx, centre[1] + dy)),
                                   FORM_LAYER))
    return out


def _flat_arc(seg: sm.Segment, c: sm.Vec2, rr: float, a0: float, a1: float) -> List[Any]:
    """An arc in face coordinates mapped to the flat pattern (the map may mirror it), through three points."""
    from ..drawing2d import geometry as g2

    def at(a: float) -> sm.Vec2:
        return seg.flat((c[0] + rr * math.cos(a), c[1] + rr * math.sin(a)))

    arc = g2.arc_through(at(a0), at((a0 + a1) / 2.0), at(a1), FORM_LAYER)
    return [arc] if arc is not None else []


# ----------------------------------------------------------------------------------------------
# building (FreeCAD)
# ----------------------------------------------------------------------------------------------

def _wire(App, Part, o: Tuple[str, Any], z: float):
    V = App.Vector
    if o[0] == "circle":
        return Part.Wire(Part.makeCircle(float(o[2]), V(o[1][0], o[1][1], z), V(0, 0, 1)))
    if o[0] == "rect":
        pts = [V(q[0], q[1], z) for q in primitives(o)[0][1]]
        return Part.makePolygon(pts + [pts[0]])
    p1, p2, rr = o[1], o[2], o[3]
    ang = math.atan2(p2[1] - p1[1], p2[0] - p1[0])
    nx, ny = -math.sin(ang), math.cos(ang)
    a = V(p1[0] + nx * rr, p1[1] + ny * rr, z)
    b = V(p2[0] + nx * rr, p2[1] + ny * rr, z)
    c = V(p2[0] - nx * rr, p2[1] - ny * rr, z)
    d = V(p1[0] - nx * rr, p1[1] - ny * rr, z)
    ux, uy = math.cos(ang), math.sin(ang)
    m2 = V(p2[0] + ux * rr, p2[1] + uy * rr, z)
    m1 = V(p1[0] - ux * rr, p1[1] - uy * rr, z)
    return Part.Wire([Part.LineSegment(a, b).toShape(), Part.Arc(b, m2, c).toShape(),
                      Part.LineSegment(c, d).toShape(), Part.Arc(d, m1, a).toShape()])


def _frustum(App, Part, f: Dict[str, Any], inset0: float, z0: float, z1: float, slope: float):
    """A solid between the footprint shrunk by inset0 at z0 and shrunk by inset0 + slope at z1."""
    lo = _wire(App, Part, outline(f, inset0), z0)
    hi = _wire(App, Part, outline(f, inset0 + slope), z1)
    return Part.makeLoft([lo, hi], True, True)


def form_shapes(App, Part, f: Dict[str, Any], t: float):
    """(added, removed) solids for one form in its face's (u, v, w) frame, the sheet between w = 0 and
    w = t, raised toward +w (side up; down is mirrored by the caller)."""
    if f["type"] == "extruded_hole":
        c = App.Vector(f["center"][0], f["center"][1], 0.0)
        r_in = f["diameter"] / 2.0
        h = f["height"]
        outer = Part.makeCylinder(r_in + f["wall"], h, c)
        bore = Part.makeCylinder(r_in, h + 2.0, c - App.Vector(0, 0, 1.0))
        return outer, bore
    h = f["height"]
    tan = math.tan(math.radians(f["wall_angle"]))
    wall = t / math.cos(math.radians(f["wall_angle"]))
    outer = _frustum(App, Part, f, 0.0, t, t + h, h * tan)
    inner = _frustum(App, Part, f, wall, 0.0, h, h * tan)
    # the inner loft starts on the bottom face; extend it a little below so the cut is clean
    below = _frustum(App, Part, f, wall, -0.01, 0.0, 0.0)
    inner = inner.fuse(below)
    if f["type"] != "louvre":
        return outer, inner
    # louvre: open the long side by cutting away the wall there
    (cx, cy), (ca, sa) = tuple(f["center"]), _frame(f)
    L, W = f["length"], f["width"]
    sign = 1.0 if f["open"] == "left" else -1.0
    top_half = W / 2.0 - h * tan
    reach = W / 2.0 + 1.0
    span = L / 2.0 - h * tan
    pts = []
    for du, dv in ((-span, top_half), (span, top_half), (span, reach), (-span, reach)):
        dv *= sign
        pts.append(App.Vector(cx + du * ca - dv * sa, cy + du * sa + dv * ca, -1.0))
    box = Part.Face(Part.makePolygon(pts + [pts[0]])).extrude(App.Vector(0, 0, t + h + 2.0))
    return outer.cut(box), inner.fuse(box)


def _local(App, seg: sm.Segment, shape, side: str, t: float):
    """Place a shape built in the face's (u, v, w) frame, rising toward +w, on its face. For side down it
    rises from the bottom face: mirrored about the sheet's middle (w = t / 2). The plate's w runs along
    seg.Z, which may be opposite to D x W, the placement's own z: then it is mirrored about w = 0 too."""
    from .sheet_metal_tools import _placement

    out = shape.copy()
    if side == "down":
        out = out.mirror(App.Vector(0, 0, t / 2.0), App.Vector(0, 0, 1))
    n = App.Vector(*seg.D).cross(App.Vector(*seg.W))
    if n.dot(App.Vector(*seg.Z)) < 0:
        out = out.mirror(App.Vector(0, 0, 0), App.Vector(0, 0, 1))
    out.Placement = _placement(App, seg.O, seg.D, seg.W).multiply(out.Placement)
    return out


def apply_forms(App, p: sm.Plan, solid, warnings: List[str]):
    """The folded solid with its forms raised (and the extruded holes' collars)."""
    forms = p.desc.get("forms") or []
    if not forms:
        return solid
    import Part  # type: ignore

    adds, cuts = [], []
    for f in forms:
        seg = p.segments[f["face"]]
        add, cut = form_shapes(App, Part, f, p.t)
        cuts.append(_local(App, seg, cut, f["side"], p.t))
        adds.append(_local(App, seg, add, f["side"], p.t))
    out = solid.fuse(adds) if len(adds) > 1 else solid.fuse(adds[0])
    out = out.cut(cuts) if len(cuts) > 1 else out.cut(cuts[0])
    try:
        out = out.removeSplitter()
    except Exception:  # pragma: no cover
        pass
    if len(out.Solids) != 1:
        raise ToolError("the forms leave the part in %d pieces; move them apart or off the edges" % len(out.Solids))
    result = out.Solids[0]
    if not result.isValid():
        result.fix(1e-7, 1e-7, 1e-7)
        if not result.isValid():
            warnings.append("the part with its forms is not a valid solid; check the forms near each other")
    return result


def hardware_shape(App, p: sm.Plan):
    """The fasteners as one compound, in place (None without hardware)."""
    items = p.desc.get("hardware") or []
    if not items:
        return None
    import Part  # type: ignore

    V = App.Vector
    shapes = []
    t = p.t
    for h in items:
        seg = p.segments[h["face"]]
        hole, _min_t, _edge, body_d, body_h = HARDWARE[h["type"]][h["thread"]]
        d = float(h["thread"][1:])
        c = V(h["center"][0], h["center"][1], 0.0)
        if h["type"] == "nut":
            body = Part.makeCylinder(hole / 2.0, t, c).fuse(Part.makeCylinder(body_d / 2.0, body_h, c + V(0, 0, t)))
            body = body.cut(Part.makeCylinder(d / 2.0, t + body_h + 2.0, c - V(0, 0, 1.0)))
        elif h["type"] == "stud":
            body = Part.makeCylinder(hole / 2.0, t, c).fuse(Part.makeCylinder(d / 2.0, h["length"], c + V(0, 0, t)))
        else:  # standoff
            body = Part.makeCylinder(body_d / 2.0, t + h["length"], c)
            body = body.cut(Part.makeCylinder(d / 2.0, t + h["length"] + 2.0, c - V(0, 0, 1.0)))
        shapes.append(_local(App, seg, body, h["side"], t))
    return Part.makeCompound(shapes)
