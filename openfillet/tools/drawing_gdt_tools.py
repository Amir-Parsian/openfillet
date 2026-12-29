"""GD&T on drawings: datum feature symbols, feature control frames and surface texture symbols.

``add_gdt`` puts them on a drawing made by ``create_drawing``. A symbol on a surface is attached to
the line that shows the surface edge-on in a view (a planar face seen side-on, or the silhouette of a
cylinder); one for a feature of size (a hole pattern's axis, a shaft's diameter) hangs under its size
dimension or hole callout. The records are kept in the page's settings (``meta['gdt']``); the layout
(:func:`drawing_pages.arrange`) places them beside the views and moves the dimensions out to make
room, the built-in writer draws them (:mod:`drawing_gdt`) and each is mirrored as a TechDraw symbol so
FreeCAD's page shows it too.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import drawing_features as feat
from . import drawing_gdt as gdt
from .drawing_geometry import (
    ORTHO, Projector, ViewGeom, as_vec, dot, edge_info, edge_points, normalized, settle, view_scale,
)
from .drawing_pages import (
    ROLE_PROP, arrange, describe_dimension, describe_gdt, find_view, get_page, layout_problems, load_meta,
    page_dimensions, part_views, save_meta,
)
from .fc import FreeCADContext, document_shape
from .registry import ToolError, ToolRegistry, array, boolean, object_schema, string

# face words: outward normal in model coordinates (the front view looks at the -Y side)
DIRECTIONS = {"top": (0.0, 0.0, 1.0), "bottom": (0.0, 0.0, -1.0), "left": (-1.0, 0.0, 0.0),
              "right": (1.0, 0.0, 0.0), "front": (0.0, -1.0, 0.0), "back": (0.0, 1.0, 0.0)}
_DIRECTION_ALIASES = {"upper": "top", "lower": "bottom", "underside": "bottom", "base": "bottom", "rear": "back"}
VIEW_PREFERENCE = ["front", "top", "right", "left", "bottom", "back"]


def _target_schema(surface_only: bool = False) -> Dict[str, Any]:
    out = {
        "face": string("Surface: top, bottom, left, right, front, back or a face name (Face6, Part.Face6)."),
        "view": string("View to show it in (default: the first that sees the surface edge-on)."),
        "element": string("Or: an edge of 'view', e.g. Edge7."),
    }
    if not surface_only:
        out["dimension"] = string("Or, for an axis: the size dimension or hole callout (name, role such as "
                                  "'holes', or text such as 'Ø6.6').")
    return out


def _schemas() -> Dict[str, Dict[str, Any]]:
    datum = object_schema(dict({"letter": string("A, B, C ... (not I, O, Q).")}, **_target_schema()),
                          required=["letter"])
    frame = object_schema(dict({
        "characteristic": string("flatness, straightness, circularity, cylindricity, profile_line, "
                                 "profile_surface, parallelism, perpendicularity, angularity, position, "
                                 "concentricity, symmetry, circular_runout, total_runout."),
        "tolerance": {"type": "number", "description": "Zone in mm.", "exclusiveMinimum": 0},
        "diameter": boolean("Ø zone (default: on for an axis)."),
        "modifier": string("M or L (features of size only)."),
        "datums": array({"type": "string"}, "e.g. ['A', 'B(M)'] or ['A-B']."),
        "projected_height": {"type": "number", "description": "Projected tolerance zone Ⓟ: its height in mm "
                             "above the surface (e.g. the thickness of the mating part).", "exclusiveMinimum": 0},
        "composite": object_schema({
            "tolerance": {"type": "number", "description": "Lower row: the smaller zone (pattern to itself).",
                          "exclusiveMinimum": 0},
            "datums": array({"type": "string"}, "Lower row: the upper row's first datums, e.g. ['A']."),
            "modifier": string("Lower row: M or L (default: as the upper row)."),
        }, required=["tolerance"]),
        "all_around": boolean("Profile tolerances: all around the outline (a circle on the leader)."),
        "unequal": {"type": "number", "description": "Profile tolerances: how much of the zone (mm) lies outside "
                    "the true profile, adding material (Ⓤ, unequally disposed).", "minimum": 0},
        "common_zone": boolean("One tolerance zone for all the features the frame controls (CZ)."),
        "between": array({"type": "string"}, "Profile tolerances: the two points that limit the zone, e.g. "
                         "['J', 'K'] (J ↔ K)."),
    }, **_target_schema()), required=["characteristic", "tolerance"])
    surface = object_schema(dict({
        "value": string("e.g. 'Ra 3.2', 'Rz 6.3' or 1.6 (Ra)."),
        "process": string("removal_required (default), removal_prohibited or any."),
        "lay": string("= ⊥ X M C R P."),
        "method": string("e.g. 'ground'."),
        "second": string("A second requirement under the first, e.g. 'Rz 12.5'."),
        "allowance": {"type": "number", "description": "Machining allowance in mm, left of the symbol.",
                      "exclusiveMinimum": 0},
        "all_around": boolean("The same texture on all surfaces around the outline (a circle on the symbol)."),
    }, **_target_schema(surface_only=True)))
    target = object_schema(dict({
        "label": string("Datum letter and number, e.g. 'A1'."),
        "kind": string("point (default), line or area."),
        "size": string("Area targets: a diameter such as '6' or a rectangle such as '10x20'."),
        "at": {"type": "number", "description": "Where along the surface's outline in the view, 0 to 1 "
               "(default: spread out by the layout).", "minimum": 0, "maximum": 1},
    }, **_target_schema(surface_only=True)), required=["label"])
    return {"datum": datum, "frame": frame, "surface": surface, "target": target}


# ----------------------------------------------------------------------
# finding what a symbol is attached to
# ----------------------------------------------------------------------

def _source_objects(ctx: FreeCADContext, page: Any, meta: Dict[str, Any]) -> List[Any]:
    for v in part_views(page):
        if meta["views"].get(v.Name) in ORTHO:
            return list(v.Source)
    views = part_views(page)
    if not views:
        raise ToolError("%s has no views" % page.Label)
    return list(views[0].Source)


def _faces(ctx: FreeCADContext, page: Any, meta: Dict[str, Any], ref: str) -> Tuple[Any, str]:
    """(Part.Face in document coordinates, description) for a face word or name."""
    text = re.sub(r"\s+(face|surface|side)$", "", ref.strip().lower())
    text = _DIRECTION_ALIASES.get(text, text)
    objs = _source_objects(ctx, page, meta)
    if text in DIRECTIONS:
        want = DIRECTIONS[text]
        best: Optional[Tuple[float, float, Any, str]] = None
        for o in objs:
            try:
                shape = document_shape(o)
            except Exception:
                continue
            for i, f in enumerate(shape.Faces):
                if type(f.Surface).__name__ != "Plane":
                    continue
                n = _face_normal(f)
                if dot(n, want) < 1 - 1e-6:
                    continue
                c = f.CenterOfMass
                level = dot((c.x, c.y, c.z), want)
                key = (round(level, 4), f.Area)
                if best is None or key > (best[0], best[1]):
                    best = (key[0], key[1], f, "%s.Face%d" % (o.Name, i + 1))
        if best is None:
            raise ToolError("the drawn part has no planar face facing %s; name the face (e.g. 'Face6', see "
                            "get_topology)" % text)
        return best[2], "%s (%s)" % (best[3], text)
    m = re.match(r"^(?:(.+)[.:])?face(\d+)$", ref.strip(), re.I)
    if not m:
        raise ToolError("face %r: use top, bottom, left, right, front, back or a face name such as 'Face6' or "
                        "'Bracket.Face6'" % ref)
    if m.group(1):
        obj = ctx.get_shape_obj(m.group(1))
    elif len(objs) == 1:
        obj = objs[0]
    else:
        raise ToolError("the drawing shows several objects (%s); write the face as Object.Face6"
                        % ", ".join(o.Name for o in objs))
    if str(getattr(obj, "CopilotRole", "")) == "break_part":
        raise ToolError("the drawing shows the part shortened by a break, whose faces are numbered differently: "
                        "name the face by side (top, left ...) or attach to a view edge with 'view' and 'element'")
    shape = document_shape(obj)
    i = int(m.group(2))
    if not 1 <= i <= len(shape.Faces):
        raise ToolError("%s has %d faces (Face1 ... Face%d)" % (obj.Name, len(shape.Faces), len(shape.Faces)))
    return shape.Faces[i - 1], "%s.Face%d" % (obj.Name, i)


def _face_normal(face: Any) -> Tuple[float, float, float]:
    u0, u1, v0, v1 = face.ParameterRange
    n = face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
    return normalized((n.x, n.y, n.z))


def _unit2(v: Sequence[float]) -> Tuple[float, float]:
    n = math.hypot(v[0], v[1])
    return (v[0] / n, v[1] / n) if n > 1e-12 else (0.0, 1.0)


def _visible_stretch(geom: ViewGeom, n2: Tuple[float, float], c: float, s_lo: float, s_hi: float
                     ) -> Optional[Tuple[float, float]]:
    """The longest stretch of visible straight view edges on the line {p: p.n2 = c} within [s_lo, s_hi]
    (s measured along the line)."""
    t2 = (-n2[1], n2[0])
    size = max(geom.size[0], geom.size[1], 1.0)
    tol = max(5e-3, 1e-4 * size)
    pieces = []
    for i, e in enumerate(geom.edges):
        if not geom.visible(i):
            continue
        # straight edges, and curves that project to a straight line (a circle seen edge-on comes out of
        # TechDraw's hidden-line removal as a B-spline or an ellipse, not as a line)
        info = edge_info(e)
        pts = [info["start"], info["end"]] if info["kind"] == "line" else edge_points(e)
        if len(pts) < 2:
            continue
        if any(abs(p[0] * n2[0] + p[1] * n2[1] - c) > tol for p in pts):
            continue
        along = [p[0] * t2[0] + p[1] * t2[1] for p in pts]
        sa, sb = min(along), max(along)
        lo, hi = max(sa, s_lo - tol), min(sb, s_hi + tol)
        if hi - lo > tol:
            pieces.append((lo, hi))
    if not pieces:
        return None
    pieces.sort()
    merged = [list(pieces[0])]
    for lo, hi in pieces[1:]:
        if lo <= merged[-1][1] + tol:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    best = max(merged, key=lambda p: p[1] - p[0])
    return best[0], best[1]


def _candidate_views(page: Any, meta: Dict[str, Any], view_ref: Optional[str]) -> List[Any]:
    if view_ref:
        return [find_view(page, view_ref, meta)]
    roles = meta["views"]
    views = [v for v in part_views(page) if roles.get(v.Name) in ORTHO]
    return sorted(views, key=lambda v: VIEW_PREFERENCE.index(roles[v.Name]))


def _face_target(ctx: FreeCADContext, page: Any, meta: Dict[str, Any], face_ref: str,
                 view_ref: Optional[str]) -> Dict[str, Any]:
    face, name = _faces(ctx, page, meta, face_ref)
    kind = type(face.Surface).__name__
    pts = [(v.Point.x, v.Point.y, v.Point.z) for v in face.Vertexes]
    try:
        pts += [(p.x, p.y, p.z) for p in face.OuterWire.discretize(Number=48)]
    except Exception:
        pass
    if kind == "Plane":
        normal = _face_normal(face)
        axis = None
    elif kind == "Cylinder":
        axis = normalized(as_vec(face.Surface.Axis))
        centre = as_vec(face.Surface.Center)
        radius = float(face.Surface.Radius)
        u0, u1, v0, v1 = face.ParameterRange
        p = face.valueAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
        n = face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
        radial = (p.x - centre[0], p.y - centre[1], p.z - centre[2])
        radial = tuple(r - dot(radial, axis) * a for r, a in zip(radial, axis))
        if dot((n.x, n.y, n.z), radial) < 0:
            raise ToolError("%s is the inside of a hole: put the frame or datum under its hole callout or "
                            "diameter ('dimension'), which stands for its axis" % name)
        normal = None
    else:
        raise ToolError("%s is a %s surface; symbols attach to planar faces and the outside of cylinders. Use "
                        "'view' and 'element' to attach to a view edge instead" % (name, kind.lower()))
    tried = []
    candidates = _candidate_views(page, meta, view_ref)
    found: List[Tuple[float, Dict[str, Any]]] = []
    for view in candidates:
        d = normalized(as_vec(view.Direction))
        if normal is not None and abs(dot(normal, d)) > 1e-4:
            continue
        if axis is not None and abs(dot(axis, d)) > 1e-4:
            continue
        tried.append(view.Label)
        geom = ViewGeom(view)
        pr = Projector(ctx, view, geom, feat._view_shape(ctx, view))
        flat = [pr(p) for p in pts]
        if normal is not None:
            options = [_unit2(pr.direction(normal))]
        else:
            a2 = _unit2(pr.direction(axis))
            w2 = (-a2[1], a2[0])
            options = sorted([w2, (-w2[0], -w2[1])], key=lambda n: (-n[1], -n[0]))  # top first, then right
        for n2 in options:
            t2 = (-n2[1], n2[0])
            s_vals = [q[0] * t2[0] + q[1] * t2[1] for q in flat]
            if normal is not None:
                c = sum(q[0] * n2[0] + q[1] * n2[1] for q in flat) / len(flat)
            else:
                c2 = pr(centre)
                c = c2[0] * n2[0] + c2[1] * n2[1] + radius
            stretch = _visible_stretch(geom, n2, c, min(s_vals), max(s_vals))
            if stretch is None:
                continue
            p1 = (n2[0] * c + t2[0] * stretch[0], n2[1] * c + t2[1] * stretch[0])
            p2 = (n2[0] * c + t2[0] * stretch[1], n2[1] * c + t2[1] * stretch[1])
            found.append(((stretch[1] - stretch[0]) * view_scale(view), {
                "kind": "face", "view": view.Name, "p1": [round(v, 6) for v in p1], "p2": [round(v, 6) for v in p2],
                "normal": [round(n2[0], 9), round(n2[1], 9)], "face": name.split(" ")[0],
                "on": "%s in %s" % (name, view.Label)}))
            break
    if not found:
        if not tried:
            raise ToolError("%s is not seen edge-on in %s; add a view that looks along it (create_drawing views) "
                            "or name another view" % (name, ", ".join(v.Label for v in candidates) or "any view"))
        raise ToolError("%s is not a visible line in %s (hidden or covered); name another 'view', or attach to "
                        "a view edge with 'view' and 'element'" % (name, ", ".join(tried)))
    # the first view (front, top, right ...) that shows it nearly as long as the best one
    longest = max(length for length, _t in found)
    return next(t for length, t in found if length >= 0.6 * longest)


def _element_target(page: Any, meta: Dict[str, Any], view_ref: str, element: str) -> Dict[str, Any]:
    view = find_view(page, view_ref, meta)
    geom = ViewGeom(view)
    ref = element.strip()
    kind, e = geom.element(ref[0].upper() + ref[1:] if ref else ref)
    if kind != "edge":
        raise ToolError("attach to an edge (e.g. Edge7), not a vertex")
    info = edge_info(e)
    gx0, gx1, gy0, gy1 = geom.bounds
    mid = ((gx0 + gx1) / 2.0, (gy0 + gy1) / 2.0)
    if info["kind"] == "line":
        a, b = info["start"], info["end"]
        t = _unit2((b[0] - a[0], b[1] - a[1]))
        n = (-t[1], t[0])
        m = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        if (m[0] - mid[0]) * n[0] + (m[1] - mid[1]) * n[1] < 0:
            n = (-n[0], -n[1])
        p1, p2 = a, b
    elif info["kind"] in ("circle", "arc"):
        c, r = info["center"], info["radius"]
        if info["kind"] == "arc":
            pm = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
            n = _unit2((pm.x - c[0], pm.y - c[1]))
        else:
            n = (0.5, math.sqrt(3.0) / 2.0)
        p1 = p2 = (c[0] + n[0] * r, c[1] + n[1] * r)
    else:
        raise ToolError("%s of %s is a %s; attach to a straight edge or a circle" % (ref, view.Label,
                                                                                     info.get("curve", "curve")))
    return {"kind": "face", "view": view.Name, "p1": [p1[0], p1[1]], "p2": [p2[0], p2[1]],
            "normal": [n[0], n[1]], "on": "%s of %s" % (ref, view.Label)}


def _dimension_target(page: Any, ref: str) -> Tuple[Dict[str, Any], Any]:
    dims = page_dimensions(page)
    low = ref.strip().lower()
    geoms = {v.Name: ViewGeom(v) for v in part_views(page)}
    infos = {d.Name: describe_dimension(d, geoms) for d in dims}

    def listing() -> str:
        return ", ".join("%s (%s%s)" % (d.Name, getattr(d, ROLE_PROP, "") or d.Type,
                                        ", '%s'" % infos[d.Name]["text"] if infos[d.Name].get("text") else "")
                         for d in dims) or "none"

    match = [d for d in dims if low in (d.Name.lower(), d.Label.lower(), str(getattr(d, ROLE_PROP, "")).lower())]
    if not match:
        match = [d for d in dims if str(getattr(d, ROLE_PROP, "")).lower().startswith(low + ":")]
    if not match:
        match = [d for d in dims if low and low in str(infos[d.Name].get("text", "")).lower()]
    if not match:
        raise ToolError("no dimension %r on %s (add_dimensions first). Dimensions: %s" % (ref, page.Label, listing()))
    if len(match) > 1:
        raise ToolError("%r matches several dimensions: %s; name one" % (
            ref, ", ".join("%s (%s)" % (d.Name, infos[d.Name].get("text", d.Type)) for d in match)))
    d = match[0]
    if d.Type not in ("Radius", "Diameter", "DistanceX", "DistanceY", "Distance"):
        raise ToolError("%s is an %s dimension; frames and datums go under size dimensions and hole callouts"
                        % (d.Name, d.Type.lower()))
    text = infos[d.Name].get("text") or d.Name
    return {"kind": "dimension", "dimension": d.Name, "on": "%s '%s'" % (d.Name, text)}, d


def _resolve(ctx: FreeCADContext, page: Any, meta: Dict[str, Any], item: Dict[str, Any], allow_dimension: bool
             ) -> Tuple[Dict[str, Any], Any]:
    given = [k for k in ("face", "dimension", "element") if item.get(k)]
    if len(given) != 1:
        raise ToolError("say where it goes with one of %s" % (
            "'face', 'dimension' (size dimension or hole callout) or 'view' + 'element'" if allow_dimension
            else "'face' or 'view' + 'element'"))
    if item.get("dimension"):
        if not allow_dimension:
            raise ToolError("surface symbols go on a surface ('face'), not on a dimension")
        return _dimension_target(page, str(item["dimension"]))
    if item.get("element"):
        if not item.get("view"):
            raise ToolError("'element' needs 'view' (the view the edge belongs to)")
        return _element_target(page, meta, str(item["view"]), str(item["element"])), None
    return _face_target(ctx, page, meta, str(item["face"]), item.get("view")), None


def _next_id(records: Sequence[Dict[str, Any]], prefix: str) -> str:
    used = {r["id"] for r in records}
    k = 1
    while "%s:%d" % (prefix, k) in used:
        k += 1
    return "%s:%d" % (prefix, k)


def register(reg: ToolRegistry) -> None:
    schemas = _schemas()

    @reg.tool(
        "add_gdt",
        """
        Add datum symbols, feature control frames (ISO 1101 / ASME Y14.5) and surface texture symbols
        (ISO 21920-1) to a drawing. Attach each to a surface ('face', shown where a view sees it
        edge-on) or, for an axis (hole pattern, shaft), under its size dimension or hole callout
        ('dimension'). Example: datums [{letter A, face bottom}], frames [{characteristic position,
        tolerance 0.1, modifier M, datums [A, B], dimension holes}, {flatness 0.05, face top}].
        Use it after add_dimensions, with datums on functional surfaces. Surface symbols are for single
        surfaces finer than the title block's finish.
        """,
        {
            "page": string("Drawing page (default: the only page)."),
            "datums": array(schemas["datum"], "Datum feature symbols."),
            "frames": array(schemas["frame"], "Feature control frames."),
            "surfaces": array(schemas["surface"], "Surface texture symbols."),
            "targets": array(schemas["target"], "Datum targets (ISO 5459): points, lines or areas on a surface "
                             "that establish a datum, e.g. [{label A1, face bottom}]."),
            "remove": array({"type": "string"}, "Ids to remove (datum:A, frame:2) or 'all'."),
        },
        mutates=True,
        category="drawing",
    )
    def add_gdt(ctx: FreeCADContext, a: Dict[str, Any]):
        page = get_page(ctx, a.get("page"))
        meta = load_meta(page)
        if not any(a.get(k) for k in ("datums", "frames", "surfaces", "targets", "remove")):
            raise ToolError("nothing to do: pass datums, frames, surfaces, targets or remove")
        settle(ctx, part_views(page))
        records: List[Dict[str, Any]] = [dict(r) for r in meta.get("gdt") or []]
        removed: List[str] = []
        for key in a.get("remove") or []:
            key = str(key).strip()
            if key.lower() == "all":
                removed.extend(r["id"] for r in records)
                records = []
                continue
            match = [r for r in records if r["id"].lower() == key.lower()
                     or (r["spec"]["type"] == "datum" and key.upper() == r["spec"]["letter"])]
            if not match:
                raise ToolError("no symbol %r on %s. Symbols: %s" % (key, page.Label,
                                                                    ", ".join(r["id"] for r in records) or "none"))
            removed.extend(r["id"] for r in match)
            records = [r for r in records if r not in match]
        added: List[Dict[str, Any]] = []
        hints: List[str] = []

        def add(rec: Dict[str, Any]) -> None:
            records.append(rec)
            added.append(rec)

        for item in a.get("datums") or []:
            try:
                spec = gdt.normalize_datum(item.get("letter"))
            except ValueError as exc:
                raise ToolError(str(exc))
            target, _dim = _resolve(ctx, page, meta, item, True)
            rid = "datum:%s" % spec["letter"]
            if any(r["id"] == rid for r in records):
                records = [r for r in records if r["id"] != rid]
                hints.append("datum %s was already on the drawing and has been moved" % spec["letter"])
            add({"id": rid, "spec": spec, "target": target, "on": target.pop("on", "")})
        for item in a.get("frames") or []:
            target, dim = _resolve(ctx, page, meta, item, True)
            try:
                spec = gdt.normalize_frame(item, feature_of_size=dim is not None)
            except ValueError as exc:
                raise ToolError(str(exc))
            add({"id": _next_id(records, "frame"), "spec": spec, "target": target, "on": target.pop("on", "")})
            if dim is not None and spec["characteristic"] == "position":
                hint = _basic_hint(page, dim)
                if hint:
                    hints.append(hint)
        for item in a.get("surfaces") or []:
            try:
                spec = gdt.normalize_surface(item)
            except ValueError as exc:
                raise ToolError(str(exc))
            target, _dim = _resolve(ctx, page, meta, item, False)
            add({"id": _next_id(records, "surface"), "spec": spec, "target": target, "on": target.pop("on", "")})
        for item in a.get("targets") or []:
            try:
                spec = gdt.normalize_target(item)
            except ValueError as exc:
                raise ToolError(str(exc))
            target, _dim = _resolve(ctx, page, meta, item, False)
            rid = "target:%s" % spec["label"]
            if any(r["id"] == rid for r in records):
                records = [r for r in records if r["id"] != rid]
                hints.append("datum target %s was already on the drawing and has been moved" % spec["label"])
            add({"id": rid, "spec": spec, "target": target, "on": target.pop("on", "")})
        stacks: Dict[str, List[str]] = {}
        for r in records:
            if r["target"]["kind"] == "dimension":
                stacks.setdefault(r["target"]["dimension"], []).append(r["spec"]["type"])
        for name, kinds in stacks.items():
            if kinds.count("datum") > 1:
                raise ToolError("%s carries two datums; a feature is one datum" % name)
        meta["gdt"] = records
        ctx.active_doc().recompute()
        arrange(ctx, page, meta)
        save_meta(page, meta)
        ctx.active_doc().recompute()
        settle(ctx, part_views(page))
        listing = {item["id"]: item for item in describe_gdt(page, meta)}
        out: Dict[str, Any] = {"page": page.Name}
        if added:
            out["added"] = [listing[r["id"]] for r in added if r["id"] in listing]
        if removed:
            out["removed"] = removed
        out["gdt"] = list(listing.values())
        defined = {r["spec"]["letter"] for r in records if r["spec"]["type"] == "datum"}
        defined |= {r["spec"]["datum"] for r in records if r["spec"]["type"] == "target"}
        referenced = []
        for r in records:
            for d in r["spec"].get("datums") or []:
                for letter in d["letters"].split("-"):
                    if letter not in defined and letter not in referenced:
                        referenced.append(letter)
        if referenced:
            hints.append("datum %s is referenced but not on the drawing: add it with 'datums'"
                         % ", ".join(referenced))
        if hints:
            out["notes"] = hints
        problems = layout_problems(page, meta)
        if problems:
            out["layout_problems"] = problems
        return out


def _basic_hint(page: Any, dim: Any) -> str:
    """Position tolerances need basic (theoretically exact) location dimensions."""
    view = dim.References2D[0][0] if dim.References2D else None
    if view is None:
        return ""
    names = []
    for d in page_dimensions(page):
        role = str(getattr(d, ROLE_PROP, ""))
        if not role.startswith("holepos:%s:" % view.Name):
            continue
        if (feat.tolerance_of(d) or {}).get("kind") != "basic":
            names.append(role)
    if not names:
        return ""
    return ("a position tolerance locates the holes from basic dimensions: frame the hole positions with "
            "set_tolerance dimensions %s tolerance {kind: basic}" % names)
