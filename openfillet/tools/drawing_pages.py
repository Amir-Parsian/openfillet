"""Drawing pages: the settings OpenFillet keeps on a page, view layout, dimension placement and
automatic dimensioning (overall sizes, hole callouts and positions), and the built-in renderer that
draws a page for the SVG / PDF writer when FreeCAD's GUI is not available.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import drawing_annotations as annot
from . import drawing_breaks as brk
from . import drawing_features as feat
from . import drawing_gdt as gdt
from . import drawing_sections as sect
from . import drawing_sheet as sheet
from . import drawing_threads as dt
from .drawing_budget import DrawingBudget
from .drawing_geometry import (
    ISO_AXES, ORTHO, P2, Projector, ViewGeom, add_string_property, apply_metadata, as_float, as_vec, axis_name,
    cross, dim_text, dimension_geometry, dimension_refs, dot, edge_info, edge_points, find_holes, group_holes,
    hole_metadata, kept_piece, normalized, projected_bounds, pump_events, qtcore, scaled, set_enum, settle,
    source_shape, user_arbitrary, view_axes, view_origin, view_scale, BREAK_TEXT_PROP,
)
from . import standards
from .fc import FreeCADContext
from .materials import object_material
from .registry import ToolError


ROLE_PRIORITY = ["front", "top", "right", "left", "bottom", "back"]
META_PROP = "CopilotDrawing"
ROLE_PROP = "CopilotRole"
PLACE_PROP = "CopilotPlace"


# dimension placement, in sheet mm
FIRST_ROW = 10.0  # outline to the first dimension line


ROW_STEP = 7.0  # between stacked dimension lines
TOP_FIRST = 8.0  # outline to the first callout
MIN_MARGIN = 6.0
SECTION_MARGIN = 12.0  # below a section view, for its caption


def drawing_summary(page: Any) -> str:
    """'A3 sheet, 1:2, 5 views, 12 dimensions' for a TechDraw page."""
    views = dims = 0
    for v in getattr(page, "Views", []) or []:
        if v.TypeId == "TechDraw::DrawProjGroup":
            views += len(getattr(v, "Views", []) or [])
        elif v.TypeId.startswith("TechDraw::DrawViewDimension"):
            dims += 1
        elif v.isDerivedFrom("TechDraw::DrawViewPart"):
            views += 1
    parts = []
    try:
        texts = dict(page.Template.EditableTexts)
        if texts.get("sheet_size"):
            parts.append("%s sheet" % texts["sheet_size"])
        if texts.get("scale"):
            parts.append(texts["scale"])
    except Exception:
        pass
    parts.append("%d views, %d dimensions" % (views, dims))
    return ", ".join(parts)


def pages_in(ctx: FreeCADContext) -> List[Any]:
    return [o for o in ctx.active_doc().Objects if o.TypeId == "TechDraw::DrawPage"]


def get_page(ctx: FreeCADContext, ref: Optional[str]):
    if ref:
        obj = ctx.get(ref)
        if obj.TypeId != "TechDraw::DrawPage":
            page = next((p for p in getattr(obj, "InList", []) if p.TypeId == "TechDraw::DrawPage"), None)
            if page is None:
                raise ToolError("%s is not a drawing page" % obj.Name)
            return page
        return obj
    pages = pages_in(ctx)
    if not pages:
        raise ToolError("the document has no drawing yet; create one with create_drawing")
    if len(pages) > 1:
        raise ToolError("the document has several drawings (%s); pass 'page'"
                        % ", ".join("%s (%s)" % (p.Name, p.Label) for p in pages))
    return pages[0]


def part_views(page: Any) -> List[Any]:
    """Every projected view on the page (projection group items, single views, sections)."""
    out = []
    for v in page.Views:
        if v.TypeId == "TechDraw::DrawProjGroup":
            out.extend(v.Views)
        elif v.isDerivedFrom("TechDraw::DrawViewPart"):
            out.append(v)
    return out


def page_dimensions(page: Any) -> List[Any]:
    return [v for v in page.Views if v.isDerivedFrom("TechDraw::DrawViewDimension")]


def projection_group(page: Any):
    return next((v for v in page.Views if v.TypeId == "TechDraw::DrawProjGroup"), None)


def role_of(view: Any) -> str:
    if view.TypeId == "TechDraw::DrawViewSection":
        return "section"
    if view.TypeId == "TechDraw::DrawViewDetail":
        return "detail"
    try:
        d = normalized(as_vec(view.Direction))
    except ToolError:
        return "view"
    for role, (_, direction, _x) in ORTHO.items():
        if dot(d, direction) > 1 - 1e-6:
            return role
    return "iso"


def load_meta(page: Any) -> Dict[str, Any]:
    meta: Dict[str, Any] = {}
    text = getattr(page, META_PROP, "")
    if text:
        try:
            meta = json.loads(text)
        except ValueError:
            meta = {}
    tpl = page.Template
    w, h = (as_float(tpl.Width), as_float(tpl.Height)) if tpl is not None else sheet.sheet_size("A3")
    meta.setdefault("width", w)
    meta.setdefault("height", h)
    if "projection" not in meta:
        meta["projection"] = "third_angle" if "third" in str(getattr(page, "ProjectionType", "")).lower() \
            else "first_angle"
    meta.setdefault("scale_mode", "fixed")
    meta.setdefault("scale", as_float(page.Scale))
    meta.setdefault("margins", {})
    meta.setdefault("details", {})
    meta.setdefault("centerlines", True)
    roles = meta.setdefault("views", {})
    for v in part_views(page):
        roles.setdefault(v.Name, role_of(v))
        if v.TypeId == "TechDraw::DrawViewDetail":
            meta["details"].setdefault(v.Name, {"scale": as_float(v.Scale)})
    for name in list(roles):
        if page.Document.getObject(name) is None:
            roles.pop(name)
            meta["margins"].pop(name, None)
            meta["details"].pop(name, None)
    return meta


def blocks(meta: Dict[str, Any]) -> Dict[str, sheet.Rect]:
    """The areas above the title block that the parts list and the notes take."""
    rows = (meta.get("parts_list") or {}).get("rows") or []
    return annot.reserved_blocks(meta["width"], meta["height"], rows, meta.get("notes") or [])


def scale_at(meta: Dict[str, Any], name: str, s: float) -> float:
    """The scale of view ``name`` when the page is at scale ``s`` (detail views have their own)."""
    details = meta.get("details", {})
    return feat.detail_scale(details[name], s) if name in details else s


def managed_balloons(page: Any) -> List[Any]:
    return [v for v in page.Views if v.TypeId == "TechDraw::DrawViewBalloon"
            and str(getattr(v, ROLE_PROP, "")).startswith("balloon:")]


def refresh_parts_list(ctx: FreeCADContext, page: Any, meta: Dict[str, Any]) -> None:
    """Read the parts list again from its assembly (quantities and materials may have changed)."""
    pl = meta.get("parts_list")
    if not pl or not pl.get("assembly"):
        return
    asm = page.Document.getObject(pl["assembly"])
    if asm is None:
        return
    try:
        rows = feat.parts_rows(asm)
    except Exception:
        return
    pl["rows"] = [annot.parts_list_cells(r) for r in rows]


def save_meta(page: Any, meta: Dict[str, Any]) -> None:
    add_string_property(page, META_PROP, json.dumps(meta, sort_keys=True), "Drawing settings used by OpenFillet")


def find_view(page: Any, ref: str, meta: Optional[Dict[str, Any]] = None):
    """A view on the page by name, label or role (front, top, iso, section ...)."""
    views = part_views(page)
    roles = (meta or load_meta(page))["views"]
    low = (ref or "").strip().lower()
    for v in views:
        if v.Name == ref:
            return v
    for v in views:
        if v.Label.lower() == low or v.Name.lower() == low:
            return v
    matches = [v for v in views if roles.get(v.Name) == low]
    if len(matches) == 1:
        return matches[0]
    listing = ", ".join("%s (%s, %s)" % (v.Name, v.Label, roles.get(v.Name, "?")) for v in views)
    raise ToolError("no view %r on %s. Views: %s" % (ref, page.Label, listing or "none"))


def template_file(ctx: FreeCADContext, width: float, height: float, projection: str, zones: bool = True,
                  finish_symbol: bool = False) -> str:
    try:
        base = ctx.App.getUserCachePath()
    except Exception:
        base = ""
    folder = os.path.join(base or tempfile.gettempdir(), "openfillet_templates")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "sheet_%gx%g_%s%s%s.svg" % (width, height, projection, "_zones" if zones else "",
                                                             "_finish" if finish_symbol else ""))
    text = sheet.template_svg(width, height, projection, zones=zones, finish_symbol=finish_symbol)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            current = fh.read()
    except OSError:
        current = ""
    if current != text:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    return path


def model_size(ctx: FreeCADContext, shape: Any, role: str) -> P2:
    axes = view_axes(*ISO_AXES) if role == "iso" else view_axes(ORTHO[role][1], ORTHO[role][2])
    x0, x1, y0, y1 = projected_bounds(ctx, shape, axes)
    return (x1 - x0, y1 - y0)


def _update(obj: Any, prop: str, value: Any, tol: float = 0.0, changes: Optional[Dict[str, set]] = None) -> None:
    """Set a property only if it changes (by more than ``tol``): setting one, even to its current value,
    makes TechDraw project the view again on the next recompute, which is slow for big models.
    ``changes`` collects the names of the properties set, by object name."""
    current = getattr(obj, prop, None)
    if isinstance(value, (int, float)) and current is not None:
        try:
            if abs(as_float(current) - float(value)) <= tol:
                return
        except (TypeError, ValueError, AttributeError):
            pass
    elif current == value:
        return
    setattr(obj, prop, value)
    if changes is not None:
        changes.setdefault(obj.Name, set()).add(prop)


POSITION_TOL = 1e-3  # sheet mm: moving a view by less is not worth projecting it again


def relayout(ctx: FreeCADContext, page: Any, meta: Dict[str, Any], sizes: Optional[Dict[str, P2]] = None,
             strict: bool = False, reserve: Optional[Dict[str, P2]] = None) -> Dict[str, Any]:
    """Choose the scale (if 'auto') and place every view, honouring each view's margins.

    ``sizes`` gives the model-mm size of views (by name) that are not projected yet. ``reserve`` gives
    the size of free views (by name) that are not on the page yet but get room in the layout.
    """
    views = part_views(page)
    refresh_parts_list(ctx, page, meta)
    if not meta.get("layout"):  # a page made by hand: leave its views where the user put them
        s = view_scale(views[0]) if views else 1.0
        return {"scale": s, "fits": True, "positions": {}, "boxes": {}, "needed": (0.0, 0.0), "previous_scale": s}
    roles = meta["views"]
    grp = projection_group(page)
    group_names = {v.Name for v in (grp.Views if grp is not None else [])}
    sizes = dict(sizes or {})
    for v in views:
        if v.Name not in sizes:
            sizes[v.Name] = ViewGeom(v).size
    group: Dict[str, P2] = {}
    extras: List[Tuple[str, float, float]] = []
    margins: Dict[str, Sequence[float]] = {}
    by_role: Dict[str, Any] = {}
    for v in views:
        role = roles.get(v.Name, "view")
        if v.Name in group_names and role in ORTHO:
            group[role] = sizes[v.Name]
            by_role[role] = v
            if v.Name in meta["margins"]:
                margins[role] = meta["margins"][v.Name]
        else:
            extras.append((v.Name, sizes[v.Name][0], sizes[v.Name][1]))
            if v.Name in meta["margins"]:
                margins[v.Name] = meta["margins"][v.Name]
            elif role == "section":
                margins[v.Name] = (sheet.DEFAULT_MARGIN, sheet.DEFAULT_MARGIN, SECTION_MARGIN, sheet.DEFAULT_MARGIN)
    for name, size in (reserve or {}).items():
        extras.append((name, size[0], size[1]))
        if name in meta["margins"]:
            margins[name] = meta["margins"][name]
    fixed = meta.get("scale_mode") != "auto"
    current = view_scale(views[0]) if views else 1.0
    scale = meta.get("scale") if fixed else None
    res = sheet.layout_views(meta["width"], meta["height"], group, extras, margins, meta["projection"],
                             scale=scale, max_scale=meta.get("max_scale"), blocked=list(blocks(meta).values()),
                             view_scales=lambda key, s: scale_at(meta, key, s))
    if not res["fits"] and strict:
        need = res["needed"]
        raise ToolError("the views do not fit on the %s sheet at %s (they need about %d x %d mm). Use scale "
                        "'auto', a smaller scale or a larger sheet." % (meta.get("sheet", ""),
                                                                       sheet.format_scale(res["scale"]),
                                                                       need[0], need[1]))
    s = res["scale"]
    pos = res["positions"]
    objs = views + ([grp] if grp is not None else [])
    clean = [o for o in objs if "Touched" not in (getattr(o, "State", None) or ["Touched"])]
    changes: Dict[str, set] = {}
    if grp is not None:
        _update(grp, "ScaleType", "Custom", changes=changes)
        _update(grp, "Scale", s, changes=changes)
        front = pos.get("front", (0.0, 0.0))
        _update(grp, "X", front[0], POSITION_TOL, changes)
        _update(grp, "Y", front[1], POSITION_TOL, changes)
        for role, v in by_role.items():
            _update(v, "X", pos[role][0] - front[0], POSITION_TOL, changes)
            _update(v, "Y", pos[role][1] - front[1], POSITION_TOL, changes)
    for v in views:
        if v.Name in pos:
            _update(v, "ScaleType", "Custom", changes=changes)
            _update(v, "Scale", res.get("scales", {}).get(v.Name, s), changes=changes)
            _update(v, "X", pos[v.Name][0], POSITION_TOL, changes)
            _update(v, "Y", pos[v.Name][1], POSITION_TOL, changes)
    _update(page, "Scale", s)  # last: views that still follow the page's scale would be projected again
    # A view that was up to date and has only moved keeps its projection, which does not depend on the
    # position: projecting it again is what makes big drawings slow. (A new group scale rescales its views.)
    rescaled = grp is not None and bool(changes.get(grp.Name, set()) - {"X", "Y"})
    for o in clean:
        if not rescaled and changes.get(o.Name) and changes[o.Name] <= {"X", "Y"}:
            o.purgeTouched()
    tpl = page.Template
    if tpl is not None and "scale" in dict(tpl.EditableTexts):
        texts = dict(tpl.EditableTexts)
        texts["scale"] = sheet.format_scale(s)
        tpl.EditableTexts = texts
    meta["scale"] = s
    if meta.get("scale_mode") == "auto":
        meta["max_scale"] = s  # later layouts may shrink the drawing, never enlarge it
    res["previous_scale"] = current
    return res


def arrange(ctx: FreeCADContext, page: Any, meta: Dict[str, Any],
            sizes: Optional[Dict[str, P2]] = None) -> Dict[str, Any]:
    """Reserve room for the managed dimensions and balloons, lay the views out again and place them."""
    refresh_sections(ctx, page, meta)
    refresh_break(ctx, page, meta)
    settle(ctx, part_views(page))
    geoms = {v.Name: ViewGeom(v) for v in part_views(page)}
    sizes = dict({name: g.size for name, g in geoms.items()}, **(sizes or {}))
    managed: Dict[str, List[Tuple[Any, str, Dict[str, Any]]]] = {}
    for d in page_dimensions(page):
        place = getattr(d, PLACE_PROP, "")
        view, refs = dimension_refs(d)
        if not place or view is None or view.Name not in geoms:
            continue
        try:
            pts = dimension_geometry(geoms[view.Name], refs, d.Type)
        except ToolError:
            continue
        managed.setdefault(view.Name, []).append((d, place, pts))
    balloons: Dict[str, List[Any]] = {}
    for b in managed_balloons(page):
        src = getattr(b, "SourceView", None)
        if src is not None and src.Name in geoms:
            balloons.setdefault(src.Name, []).append(b)

    gdt_faces, gdt_stacks = gdt_targets(page, meta, geoms)

    def plan(page_scale: float) -> Dict[str, Dict[str, Any]]:
        out = {}
        for name in set(managed) | set(balloons) | set(gdt_faces):
            s = scale_at(meta, name, page_scale)
            items = managed.get(name, [])
            gx0, gx1, gy0, gy1 = geoms[name].bounds
            bottom = sorted([it for it in items if it[1] == "bottom"], key=lambda it: it[2]["value"])
            left = sorted([it for it in items if it[1] == "left"], key=lambda it: it[2]["value"])
            top = sorted([it for it in items if it[1] == "top"], key=lambda it: it[2].get("center", (0, 0))[0])
            # GD&T and surface symbols on the view's outline come first, next to it; the dimensions
            # are stacked beyond them, and dimensions carrying frames get room for them
            faces = gdt_layout(gdt_faces.get(name, []), (gx0 * s, gx1 * s, gy0 * s, gy1 * s), items, s)
            band = faces["extent"]
            extra = {d.Name: gdt.stack_extent(gdt_stacks[d.Name]) + 1.0 for d, _, _ in items if d.Name in gdt_stacks}
            positions = {}
            off = max(FIRST_ROW, band["bottom"] + 6.0) if band["bottom"] else FIRST_ROW
            for d, _, pts in bottom:
                line = gy0 * s - off
                positions[d.Name] = ((pts["p1"][0] + pts["p2"][0]) / 2.0 * s, line + sheet.LABEL_TO_LINE)
                off += ROW_STEP + extra.get(d.Name, 0.0)
            bottom_reach = off - ROW_STEP
            off = max(FIRST_ROW, band["left"] + 3.0) if band["left"] else FIRST_ROW
            for d, _, pts in left:
                off += extra.get(d.Name, 0.0)
                line = gx0 * s - off
                positions[d.Name] = (line - sheet.LABEL_TO_LINE, (pts["p1"][1] + pts["p2"][1]) / 2.0 * s)
                off += ROW_STEP
            left_reach = off - ROW_STEP
            over_left = over_right = 0.0
            off = max(TOP_FIRST, band["top"] + 4.0) if band["top"] else TOP_FIRST
            for d, _, pts in top:
                cx = pts["center"][0] * s
                tw = sheet.label_width(dimension_label(d, pts["value"]))
                right = pts["center"][0] >= (gx0 + gx1) / 2.0
                x = cx + 4.0 + tw / 2.0 if right else cx - 4.0 - tw / 2.0
                off += extra.get(d.Name, 0.0)
                positions[d.Name] = (x, gy1 * s + off)
                off += ROW_STEP
                over_right = max(over_right, x + tw / 2.0 - gx1 * s)
                over_left = max(over_left, gx0 * s - (x - tw / 2.0))
            top_reach = off - ROW_STEP
            def rows(n: int, reach: float, extra: float) -> float:  # room for n stacked dimensions
                return max(MIN_MARGIN, reach + extra) if n else MIN_MARGIN

            margins = [
                rows(len(left), left_reach, sheet.LABEL_TO_LINE + 2.5),
                max(MIN_MARGIN, over_right + 2.0),
                rows(len(bottom), bottom_reach, 2.5),
                rows(len(top), top_reach, 3.0),
            ]
            margins[0] = max(margins[0], over_left + 2.0)
            # the symbols themselves, and the frames hung under dimensions
            reach = dict(band)
            for d, _, pts in items:
                if d.Name in gdt_stacks and d.Name in positions:
                    box = gdt.stack_box(gdt_stacks[d.Name], dimension_stack_frame(d, pts, positions[d.Name], s))
                    if box is not None:
                        reach["left"] = max(reach["left"], gx0 * s - box.x0)
                        reach["right"] = max(reach["right"], box.x1 - gx1 * s)
                        reach["bottom"] = max(reach["bottom"], gy0 * s - box.y0)
                        reach["top"] = max(reach["top"], box.y1 - gy1 * s)
            for i, key in enumerate(("left", "right", "bottom", "top")):
                if reach[key] > 0:
                    margins[i] = max(margins[i], reach[key] + 2.0)
            if balloons.get(name):
                anchors = [(b.Name, (as_float(b.OriginX) * s, as_float(b.OriginY) * s)) for b in balloons[name]]
                bpos = annot.place_balloons(anchors, (gx0 * s - margins[0] + MIN_MARGIN, gx1 * s + margins[1]
                                                      - MIN_MARGIN, gy0 * s, gy1 * s))
                need = annot.BALLOON_RADIUS + 2.0
                for key, (bx, by) in bpos.items():
                    positions[key] = (bx, by)
                    margins[0] = max(margins[0], gx0 * s - bx + need)
                    margins[1] = max(margins[1], bx - gx1 * s + need)
                    margins[2] = max(margins[2], gy0 * s - by + need)
                    margins[3] = max(margins[3], by - gy1 * s + need)
            out[name] = {"positions": positions, "margins": margins, "scale": s, "gdt": faces["placed"]}
        return out

    res: Dict[str, Any] = {}
    s = view_scale(part_views(page)[0]) if part_views(page) else 1.0
    start = s
    for _ in range(4):
        planned = plan(s)
        for name, p in planned.items():
            meta["margins"][name] = [round(m, 3) for m in p["margins"]]
        res = relayout(ctx, page, meta, sizes)
        if abs(res["scale"] - s) < 1e-12:
            break
        s = res["scale"]
    final = plan(res.get("scale", s))
    for name, p in final.items():
        for d in managed.get(name, []):
            x, y = p["positions"][d[0].Name]
            d[0].X, d[0].Y = x, y
        for b in balloons.get(name, []):
            x, y = p["positions"][b.Name]
            b.X, b.Y = x / p["scale"], y / p["scale"]
    meta["gdt_place"] = {key: dict(place, view=name) for name, p in final.items() for key, place in p["gdt"].items()}
    if not meta["gdt_place"]:
        meta.pop("gdt_place")
    sync_break_dimensions(page)
    sync_sheet_objects(ctx, page, meta)
    res["previous_scale"] = start
    return res


def add_dimension(ctx: FreeCADContext, page: Any, view: Any, dtype: str, refs: Sequence[str],
                  text: Optional[str] = None, role: str = "", place: str = "") -> Any:
    doc = ctx.active_doc()
    d = doc.addObject("TechDraw::DrawViewDimension", "Dimension")
    d.Type = dtype
    set_enum(d, "MeasureType", "Projected")
    d.References2D = [(view, r) for r in refs]
    page.addView(d)
    if text:
        d.Arbitrary = True
        d.FormatSpec = text
    if role:
        add_string_property(d, ROLE_PROP, role, "What OpenFillet dimensioned")
    if place:
        add_string_property(d, PLACE_PROP, place, "Side of the view where OpenFillet keeps this dimension")
    return d


def describe_dimension(d: Any, geoms: Optional[Dict[str, ViewGeom]] = None) -> Dict[str, Any]:
    view, refs = dimension_refs(d)
    out: Dict[str, Any] = {"name": d.Name, "type": d.Type, "view": view.Name if view is not None else None,
                           "references": refs}
    value = None
    try:
        if view is None or not brk.read_view_info(view):  # TechDraw measures a broken view shortened
            value = float(d.getRawValue())
    except Exception:
        pass
    if (value is None or value == 0.0) and view is not None:
        try:
            geom = (geoms or {}).get(view.Name) or ViewGeom(view)
            value = dimension_geometry(geom, refs, d.Type)["value"]
        except Exception:
            pass
    if value is not None:
        out["value"] = round(value, 4)
        out["text"] = str(dimension_label(d, value))
    tol = annot.describe_tolerance(feat.tolerance_of(d))
    if tol:
        out["tolerance"] = tol
    role = getattr(d, ROLE_PROP, "")
    if role:
        out["role"] = role
    return out


def _extreme_vertices(geom: ViewGeom, axis: int, tol: float = 2e-3) -> Optional[Tuple[int, int]]:
    """Vertices at the view's minimum and maximum along x (axis 0) or y (axis 1)."""
    lo, hi = geom.bounds[axis * 2], geom.bounds[axis * 2 + 1]
    other = 1 - axis
    lows = [i for i, p in enumerate(geom.vertices) if abs(p[axis] - lo) < tol]
    highs = [i for i, p in enumerate(geom.vertices) if abs(p[axis] - hi) < tol]
    if not lows or not highs:
        return None
    return (min(lows, key=lambda i: geom.vertices[i][other]), min(highs, key=lambda i: geom.vertices[i][other]))


def _overall_circle(geom: ViewGeom, axis: int) -> Optional[int]:
    """A circle whose diameter is the view's whole extent along ``axis`` (round parts)."""
    lo, hi = geom.bounds[axis * 2], geom.bounds[axis * 2 + 1]
    for i, e in enumerate(geom.edges):
        info = edge_info(e)
        if info["kind"] == "circle" and abs(info["center"][axis] - info["radius"] - lo) < 2e-3 and \
                abs(info["center"][axis] + info["radius"] - hi) < 2e-3 and geom.visible(i):
            return i
    return None


MAX_POSITIONS = 12  # hole positions dimensioned one by one per group and direction; more would bury the view


def plan_auto(ctx: FreeCADContext, page: Any, meta: Dict[str, Any], views: List[Any], overall: bool,
              holes: bool, budget: Optional[DrawingBudget] = None
              ) -> Tuple[List[Dict[str, Any]], List[str], List[Dict[str, Any]]]:
    """Dimensions to add: overall sizes and hole callouts / positions. Returns (planned, notes, hole groups).

    Hole groups are left out (and recorded in ``budget``) once the time budget is used up."""
    roles = meta["views"]
    notes: List[str] = []
    planned: List[Dict[str, Any]] = []
    ortho = sorted([v for v in views if roles.get(v.Name) in ORTHO],
                   key=lambda v: ROLE_PRIORITY.index(roles[v.Name]))
    if not ortho:
        raise ToolError("the drawing has no orthographic view to dimension (front, top, right ...)")
    objs = list(ortho[0].Source)
    shape = source_shape(ctx, objs)
    geoms = {v.Name: ViewGeom(v) for v in ortho}
    projectors = {v.Name: Projector(ctx, v, geoms[v.Name], shape) for v in ortho}
    model_axes = {"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)}

    if overall:
        bb = shape.BoundBox
        lengths = {"X": bb.XLength, "Y": bb.YLength, "Z": bb.ZLength}
        for name, axis in model_axes.items():
            if lengths[name] < 1e-6:
                continue
            done = False
            for v in ortho:
                pr = projectors[v.Name]
                d2 = pr.direction(axis)
                if abs(abs(d2[0]) - 1) < 1e-6:
                    sheet_axis = 0
                elif abs(abs(d2[1]) - 1) < 1e-6:
                    sheet_axis = 1
                else:
                    continue
                geom = geoms[v.Name]
                ends = _extreme_vertices(geom, sheet_axis)
                if ends is not None:
                    planned.append({"view": v, "type": "DistanceX" if sheet_axis == 0 else "DistanceY",
                                    "refs": ["Vertex%d" % ends[0], "Vertex%d" % ends[1]],
                                    "role": "overall:%s" % name, "place": "bottom" if sheet_axis == 0 else "left"})
                    done = True
                    break
                circle = _overall_circle(geom, sheet_axis)
                if circle is not None:
                    planned.append({"view": v, "type": "Diameter", "refs": ["Edge%d" % circle],
                                    "role": "overall:%s" % name, "place": "top"})
                    done = True
                    break
            if not done:
                notes.append("overall %s size (%s mm) not dimensioned: no view shows it between two vertices"
                             % (name, sheet.fmt_num(lengths[name])))

    groups: List[Dict[str, Any]] = []
    if holes:
        found = []
        for solid in (shape.Solids or [shape]):
            found.extend(find_holes(solid))
        apply_metadata(found, hole_metadata(ctx, objs))
        groups = group_holes(found)
        for g in groups:
            g["status"] = "not dimensioned"
            if budget is not None and budget.exceeded():
                budget.skip("%s: not dimensioned, the time_budget is used up" % g["callout"])
                continue
            target = None
            for v in ortho:
                if not projectors[v.Name].along(g["axis"]):
                    continue
                geom, pr = geoms[v.Name], projectors[v.Name]
                circles = []
                for h in g["members"]:
                    c2 = pr(h["point"])
                    idx = geom.find_circle(c2, h["diameter"] / 2.0)
                    circles.append((h, c2, idx))
                if all(idx is not None for _, _, idx in circles):
                    visible = sum(1 for _, _, idx in circles if geom.visible(idx))
                    if target is None or visible > target[2]:
                        target = (v, circles, visible)
            if target is None:
                notes.append("%s: no view looks along the hole axis (%s); add a view in that direction"
                             % (g["callout"], axis_name(g["axis"])))
                continue
            v, circles, _ = target
            geom = geoms[v.Name]
            g["view"] = v.Name
            # the callout points at the member nearest the top right corner
            h, c2, idx = max(circles, key=lambda it: it[1][0] + it[1][1])
            planned.append({"view": v, "type": "Diameter", "refs": ["Edge%d" % idx], "text": g["callout"],
                            "role": "holes:%s" % g["key"], "place": "top"})
            # positions of the hole centres from the lower left datum, one dimension per distinct x / y
            for axis, dtype, place, label in ((0, "DistanceX", "bottom", "x"), (1, "DistanceY", "left", "y")):
                datum = _extreme_vertices(geom, axis)
                if datum is None:
                    notes.append("%s: hole %s positions not dimensioned (no vertex on the %s edge of %s)"
                                 % (g["callout"], label, "left" if axis == 0 else "bottom", v.Label))
                    continue
                datum_i = datum[0]
                base = geom.vertices[datum_i][axis]
                seen: List[float] = []
                distinct = {round(p2[axis], 3) for _h, p2, _i in circles if abs(p2[axis] - base) >= 1e-3}
                if len(distinct) > MAX_POSITIONS:
                    notes.append("%s: the %d hole %s positions are not dimensioned one by one (more than %d); "
                                 "dimension the pattern's pitch explicitly"
                                 % (g["callout"], len(distinct), label, MAX_POSITIONS))
                    continue
                for h_, p2, _idx in circles:
                    coord = p2[axis]
                    if abs(coord - base) < 1e-3 or any(abs(coord - s) < 1e-3 for s in seen):
                        continue
                    seen.append(coord)
                    vi = geom.find_vertex(p2)
                    if vi is None:
                        notes.append("%s: no centre point for a hole in %s, so its position is not dimensioned"
                                     % (g["callout"], v.Label))
                        continue
                    planned.append({"view": v, "type": dtype, "refs": ["Vertex%d" % datum_i, "Vertex%d" % vi],
                                    "role": "holepos:%s:%s:%s" % (v.Name, label, sheet.fmt_num(coord - base, 3)),
                                    "place": place})
            g["status"] = "dimensioned"
        groups.extend(_plan_threads(objs, ortho, geoms, projectors, planned, notes))
    return planned, notes, groups


def _plan_threads(objs: Sequence[Any], ortho: Sequence[Any], geoms: Dict[str, ViewGeom], projectors: Dict[str, Any],
                  planned: List[Dict[str, Any]], notes: List[str]) -> List[Dict[str, Any]]:
    """Callouts of the external threads the thread tool recorded: a dimension across the shaft in the first view
    that sees it from the side, carrying the thread's callout. Returns report groups like the hole groups."""
    out = []
    for rec in dt.external_threads(objs):
        text = dt.drawing_text(rec)
        group = {"callout": text, "members": [rec], "axis": rec["axis"], "status": "not dimensioned",
                 "key": "thread:%s" % ",".join(sheet.fmt_num(x, 3) for x in rec["start"])}
        for v in ortho:
            plan = dt.plan_callout(rec, projectors[v.Name], geoms[v.Name])
            if plan is None:
                continue
            planned.append({"view": v, "type": plan["type"], "refs": plan["refs"], "text": text,
                            "role": "threads:%s" % group["key"], "place": plan["place"]})
            group.update(view=v.Name, status="dimensioned")
            break
        else:
            notes.append("%s: no view shows the threaded shaft from the side with its outline; add one" % text)
        out.append(group)
    return out


def _draw_edge(canvas: sheet.Canvas, e: Any, ox: float, oy: float, s: float, width: float,
               dash: Optional[Sequence[float]]) -> None:
    info = edge_info(e)
    if info["kind"] == "line":
        (x1, y1), (x2, y2) = info["start"], info["end"]
        canvas.line(ox + s * x1, oy + s * y1, ox + s * x2, oy + s * y2, width, dash)
    elif info["kind"] == "circle":
        cx, cy = info["center"]
        canvas.circle(ox + s * cx, oy + s * cy, s * info["radius"], width, dash)
    elif info["kind"] == "arc":
        cx, cy = info["center"]
        p0, pm, p1 = (e.valueAt(t) for t in (e.FirstParameter, (e.FirstParameter + e.LastParameter) / 2.0,
                                               e.LastParameter))
        a0 = math.degrees(math.atan2(p0.y - cy, p0.x - cx))
        am = math.degrees(math.atan2(pm.y - cy, pm.x - cx))
        a1 = math.degrees(math.atan2(p1.y - cy, p1.x - cx))
        ccw = (a1 - a0) % 360.0
        sweep = ccw if (am - a0) % 360.0 < ccw else -((a0 - a1) % 360.0)
        canvas.arc(ox + s * cx, oy + s * cy, s * info["radius"], a0, sweep, width, dash)
    else:
        pts = [(ox + s * p[0], oy + s * p[1]) for p in edge_points(e)]
        canvas.polyline(pts, width, dash)


MANAGED_SYMBOLS = ("parts_list", "notes")


def render_page(ctx: FreeCADContext, page: Any) -> sheet.Canvas:
    """Draw a TechDraw page for the built-in SVG / PDF / DXF writers: sheet, views (with centre lines,
    sections and details), dimensions with tolerances, balloons, parts list and notes."""
    meta = load_meta(page)
    refresh_parts_list(ctx, page, meta)
    canvas = sheet.Canvas(meta["width"], meta["height"])
    fields = dict(page.Template.EditableTexts) if page.Template is not None else {}
    sheet.draw_sheet(canvas, fields, meta["projection"], zones=bool(meta.get("zones", False)))
    views = part_views(page)
    geoms = {v.Name: ViewGeom(v) for v in views}
    threads, projectors = _thread_projectors(ctx, page, meta, views, geoms)
    cut_sections = section_records(page, meta)
    for v in views:
        if not getattr(v, "Visibility", True):
            continue
        g = geoms[v.Name]
        ox, oy = view_origin(v)
        s = view_scale(v)
        boundary = None
        if v.TypeId == "TechDraw::DrawViewDetail":
            boundary = as_float(v.Radius) * 1.01
        rec = cut_sections.get(v.Name)
        seam_lines = section_seams(ctx, v, g, rec) if rec else []
        break_ends = break_geometry(g)
        with canvas.on("HIDDEN"):  # hidden edges first: visible ones that coincide are drawn over them
            for i, e in enumerate(g.edges):
                if not g.visible(i) and not _on_seams(e, seam_lines) and not _on_break(e, break_ends):
                    _draw_edge(canvas, e, ox, oy, s, sheet.THIN, sheet.HIDDEN_DASH)
        for i, e in enumerate(g.edges):
            if not g.visible(i) or _on_seams(e, seam_lines) or _on_break(e, break_ends):
                continue
            elif boundary is not None and _is_boundary(e, boundary):
                with canvas.on("ANNOTATION"):
                    _draw_edge(canvas, e, ox, oy, s, sheet.THIN, None)
            else:
                with canvas.on("VISIBLE"):
                    _draw_edge(canvas, e, ox, oy, s, sheet.THICK, None)
        if meta.get("centerlines", True):
            with canvas.on("CENTER"):
                try:
                    _draw_centres(ctx, canvas, v, g, geoms, meta["views"])
                except Exception:
                    pass  # centre lines are decoration: never fail an export over them
        if break_ends:
            with canvas.on("ANNOTATION"):
                for p, q, style, toward in break_ends["lines"]:
                    pp, qq = (ox + s * p[0], oy + s * p[1]), (ox + s * q[0], oy + s * q[1])
                    if style == "s":
                        brk.draw_s_break(canvas, pp, qq, toward, s * break_ends["gap"])
                    else:
                        brk.draw_break_line(canvas, pp, qq)
        if threads and v.Name in projectors:
            with canvas.on("ANNOTATION"):
                try:
                    dt.draw_threads(canvas, threads, projectors[v.Name], ox, oy, s, sheet.THIN, sheet.THICK)
                except Exception:
                    pass  # thread lines are decoration: never fail an export over them
        if v.TypeId == "TechDraw::DrawViewSection":
            _draw_section(ctx, canvas, v, g, geoms)
        elif rec:
            draw_cut_section(ctx, canvas, v, g, geoms, rec)
        elif v.TypeId == "TechDraw::DrawViewDetail":
            with canvas.on("ANNOTATION"):
                _draw_detail(canvas, v, g, geoms)
    ex = meta.get("exploded") or {}
    trail_view = next((v for v in views if v.Name == ex.get("view") and getattr(v, "Visibility", True)), None)
    if trail_view is not None and ex.get("trails"):
        ox, oy = view_origin(trail_view)
        s = view_scale(trail_view)
        with canvas.on("CENTER"):  # explode trails: thin chain lines (ISO 128 type 04.1)
            for x1, y1, x2, y2 in ex["trails"]:
                canvas.line(ox + s * x1, oy + s * y1, ox + s * x2, oy + s * y2, sheet.THIN, sheet.CHAIN_DASH)
    with canvas.on("DIMENSIONS"):
        for d in page_dimensions(page):
            try:
                _draw_dimension(canvas, d, geoms)
            except Exception:
                continue  # a dimension we cannot interpret is left out rather than failing the export
    with canvas.on("ANNOTATION"):
        for b in page.Views:
            if b.TypeId == "TechDraw::DrawViewBalloon" and getattr(b, "Visibility", True):
                try:
                    _draw_balloon(canvas, b)
                except Exception:
                    continue
    for _rec, layer, items in gdt_drawings(page, meta, geoms):
        for it in items:
            canvas.items.append(dict(it, layer=layer))
    rects = blocks(meta)
    if "parts_list" in rects:
        with canvas.on("PARTS_LIST"):
            annot.draw_parts_list(canvas, rects["parts_list"], meta["parts_list"]["rows"])
    if "notes" in rects:
        with canvas.on("NOTES"):
            annot.draw_notes(canvas, rects["notes"], meta.get("notes") or [])
    return canvas


def _thread_projectors(ctx: FreeCADContext, page: Any, meta: Dict[str, Any], views: Sequence[Any],
                       geoms: Dict[str, ViewGeom]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """The external threads recorded on the drawing's part and a projector per orthographic view (none for
    isometric, section and detail views), for the ISO 6410 thread lines."""
    try:
        ortho = [v for v in views if meta["views"].get(v.Name) in ORTHO
                 and v.TypeId not in ("TechDraw::DrawViewSection", "TechDraw::DrawViewDetail")]
        if not ortho:
            return [], {}
        objs = list(ortho[0].Source)
        threads = dt.external_threads(objs)
        if not threads:
            return [], {}
        shape = source_shape(ctx, objs)
        return threads, {v.Name: Projector(ctx, v, geoms[v.Name], shape) for v in ortho}
    except Exception:
        return [], {}


def _is_boundary(e: Any, radius: float) -> bool:
    info = edge_info(e)
    return info["kind"] in ("circle", "arc") and abs(info["radius"] - radius) < 0.02 * radius and \
        math.hypot(*info["center"]) < 1e-3


def _draw_centres(ctx: FreeCADContext, canvas: sheet.Canvas, v: Any, g: ViewGeom, geoms: Dict[str, ViewGeom],
                  roles: Dict[str, str]) -> None:
    cg = feat.centre_geometry(ctx, v, g, geoms, roles)
    ox, oy = view_origin(v)
    s = view_scale(v)

    def at(p: P2) -> P2:
        return (ox + s * p[0], oy + s * p[1])

    for c, r in cg["marks"]:
        annot.draw_centre_mark(canvas, at(c), s * r)
    for b in cg["bolt_circles"]:
        annot.draw_bolt_circle(canvas, at(b["center"]), s * b["radius"], [(at(c), s * r) for c, r in b["holes"]])
        if not b["hub"]:
            annot.draw_centre_mark(canvas, at(b["center"]), 0.0)
    for p1, p2 in cg["lines"]:
        annot.draw_centre_line(canvas, at(p1), at(p2))


def _draw_detail(canvas: sheet.Canvas, v: Any, g: ViewGeom, geoms: Dict[str, ViewGeom]) -> None:
    """The detail's caption, and its circle and letter on the parent view."""
    ox, oy = view_origin(v)
    s = view_scale(v)
    letter = str(getattr(v, "Reference", "") or "A")
    gy0 = g.bounds[2]
    canvas.text(ox, oy + s * gy0 - 8.0, annot.detail_caption(letter, s), 5.0, "middle")
    base = v.BaseView
    if base is None or base.Name not in geoms:
        return
    bx, by = view_origin(base)
    bs = view_scale(base)
    anchor = as_vec(v.AnchorPoint)
    annot.draw_detail_outline(canvas, (bx + bs * anchor[0], by + bs * anchor[1]), bs * as_float(v.Radius), letter)


def _draw_balloon(canvas: sheet.Canvas, b: Any) -> None:
    src = b.SourceView
    if src is None:
        return
    ox, oy = view_origin(src)
    s = view_scale(src)
    tip = (ox + s * as_float(b.OriginX), oy + s * as_float(b.OriginY))
    centre = (ox + s * as_float(b.X), oy + s * as_float(b.Y))
    annot.draw_balloon(canvas, tip, centre, str(b.Text))


def dimension_label(d: Any, value: float) -> Any:
    """The text a dimension shows: str, or a drawing_sheet.Label when it has a tolerance."""
    text = dim_text(d, value)
    spec = feat.tolerance_of(d)
    if not spec:
        return text
    if spec.get("kind") == "fit":
        try:
            upper, lower = standards.fit_deviations(value, spec["fit"])
            spec = dict(spec, upper=upper, lower=lower)
        except ValueError:
            spec = {k: v for k, v in spec.items() if k not in ("upper", "lower")}
    angular = d.Type in ("Angle", "Angle3Pt")
    return annot.tolerance_label(text, value, spec, arbitrary=user_arbitrary(d),
                                 unit="°" if angular else "")


def _draw_dimension(canvas: sheet.Canvas, d: Any, geoms: Dict[str, ViewGeom]) -> None:
    view, refs = dimension_refs(d)
    if view is None or view.Name not in geoms or not getattr(d, "Visibility", True):
        return
    pts = dimension_geometry(geoms[view.Name], refs, d.Type)
    ox, oy = view_origin(view)
    s = view_scale(view)
    label = (ox + as_float(d.X), oy + as_float(d.Y))
    text = dimension_label(d, pts["value"])

    def page_pt(p: P2) -> P2:
        return (ox + s * p[0], oy + s * p[1])

    with canvas.grouped({"type": "dimension", "name": d.Name, "text": str(text)}) as gid:
        if d.Type in ("Radius", "Diameter"):
            kind = "leader" if user_arbitrary(d) else d.Type.lower()
            info = sheet.draw_radial_dimension(canvas, page_pt(pts["center"]), s * pts["radius"], label, text, kind)
        elif d.Type == "Angle":
            info = sheet.draw_angle_dimension(canvas, page_pt(pts["vertex"]), pts["d1"], pts["d2"], label, text)
        else:
            kind = {"DistanceX": "x", "DistanceY": "y"}.get(d.Type, "aligned")
            info = sheet.draw_linear_dimension(canvas, page_pt(pts["p1"]), page_pt(pts["p2"]), label, text, kind)
        canvas.groups[gid].update(info or {})


def foreign_objects(page: Any) -> List[str]:
    """Things on the page the built-in writer cannot draw (made by hand in TechDraw)."""
    out = []
    for v in page.Views:
        t = v.TypeId
        if t in ("TechDraw::DrawProjGroup", "TechDraw::DrawViewBalloon") or v.isDerivedFrom("TechDraw::DrawViewDimension"):
            continue
        if v.isDerivedFrom("TechDraw::DrawViewPart"):
            if getattr(v, "CosmeticEdges", None) or getattr(v, "CenterLines", None):
                out.append("%s (cosmetic lines)" % v.Label)
            continue
        if t == "TechDraw::DrawViewSymbol" and (getattr(v, ROLE_PROP, "") in MANAGED_SYMBOLS
                                                or str(getattr(v, ROLE_PROP, "")).startswith(
                                                    (GDT_ROLE, SECTION_ROLE))):
            continue
        out.append("%s (%s)" % (v.Label, t.split("::")[-1]))
    return out


def sync_sheet_objects(ctx: FreeCADContext, page: Any, meta: Dict[str, Any]) -> None:
    """Keep the parts list and notes as TechDraw symbols on the page, so FreeCAD's own page view
    shows them where the built-in writer draws them."""
    rects = blocks(meta)
    doc = page.Document
    for role, label in (("parts_list", "Parts list"), ("notes", "Notes")):
        obj = next((v for v in page.Views if getattr(v, ROLE_PROP, "") == role), None)
        rect = rects.get(role)
        if rect is None:
            if obj is not None:
                doc.removeObject(obj.Name)
            continue
        canvas = sheet.Canvas(rect.w, rect.h)
        local = sheet.Rect(0.0, 0.0, rect.w, rect.h)
        if role == "parts_list":
            annot.draw_parts_list(canvas, local, meta["parts_list"]["rows"])
        else:
            annot.draw_notes(canvas, local, meta.get("notes") or [])
        svg = sheet.to_svg(canvas, background=False)
        if obj is None:
            obj = doc.addObject("TechDraw::DrawViewSymbol", label.replace(" ", ""))
            page.addView(obj)
            add_string_property(obj, ROLE_PROP, role, "What OpenFillet keeps in this symbol")
            obj.Label = label
        if obj.Symbol != svg:
            obj.Symbol = svg
        set_enum(obj, "ScaleType", "Custom")
        obj.Scale = 1.0
        obj.X, obj.Y = rect.center
    sync_gdt_symbols(page, meta)
    sync_section_symbols(ctx, page, meta)


def _draw_section(ctx: FreeCADContext, canvas: sheet.Canvas, sec: Any, geom: ViewGeom,
                  geoms: Dict[str, ViewGeom]) -> None:
    """Hatching on the cut face, the caption and the cutting line on the base view."""
    normal = normalized(as_vec(sec.SectionNormal))
    origin = as_vec(sec.SectionOrigin)
    symbol = str(getattr(sec, "SectionSymbol", "") or "A")
    ox, oy = view_origin(sec)
    s = view_scale(sec)
    try:
        shape = source_shape(ctx, list(sec.Source))
        kept = kept_piece(ctx, shape, origin, normal)
        pr = Projector(ctx, sec, geom, kept)
        polys = []
        for wire in shape.slice(ctx.App.Vector(*normal), dot(normal, origin)):
            pts = [pr(as_vec(p)) for p in wire.discretize(Deflection=0.01)]
            polys.append([(ox + s * x, oy + s * y) for x, y in pts])
        with canvas.on("HATCH"):
            sheet.hatch(canvas, polys)
    except Exception:
        pass
    with canvas.on("ANNOTATION"):
        _draw_section_marks(ctx, canvas, sec, geom, geoms, symbol, origin, normal)


def _draw_section_marks(ctx: FreeCADContext, canvas: sheet.Canvas, sec: Any, geom: ViewGeom,
                        geoms: Dict[str, ViewGeom], symbol: str, origin: Any, normal: Any) -> None:
    ox, oy = view_origin(sec)
    s = view_scale(sec)
    gx0, gx1, gy0, _gy1 = geom.bounds
    canvas.text(ox + s * (gx0 + gx1) / 2.0, oy + s * gy0 - 8.0, "SECTION %s-%s" % (symbol, symbol), 5.0, "middle")
    base = sec.BaseView
    if base is None or base.Name not in geoms:
        return
    bgeom = geoms[base.Name]
    try:
        bshape = source_shape(ctx, list(base.Source))
        bpr = Projector(ctx, base, bgeom, bshape)
    except Exception:
        return
    bx, by = view_origin(base)
    bs = view_scale(base)
    o2 = bpr(origin)
    t3 = cross(normal, bpr.axes[2])
    t2 = bpr.direction(t3)
    n = math.hypot(*t2)
    if n < 1e-9:
        return
    t2 = (t2[0] / n, t2[1] / n)
    x0, x1, y0, y1 = bgeom.bounds
    reach = max(x1 - x0, y1 - y0) * 2.0 + 10.0
    ts = []
    for k in range(2):  # clip the infinite trace to the view's bounding box
        if abs(t2[k]) > 1e-12:
            lo, hi = (x0, x1) if k == 0 else (y0, y1)
            ts.extend(sorted(((lo - o2[k]) / t2[k], (hi - o2[k]) / t2[k])))
    t_lo = max([t for t in ts[0::2]] or [-reach])
    t_hi = min([t for t in ts[1::2]] or [reach])
    ext = 5.0 / bs
    a = (bx + bs * (o2[0] + t2[0] * (t_lo - ext)), by + bs * (o2[1] + t2[1] * (t_lo - ext)))
    b = (bx + bs * (o2[0] + t2[0] * (t_hi + ext)), by + bs * (o2[1] + t2[1] * (t_hi + ext)))
    view_dir = bpr.direction(scaled(normal, -1.0))
    sheet.draw_section_line(canvas, a, b, view_dir, symbol)


def gui_export(ctx: FreeCADContext, page: Any, path: str, fmt: str) -> None:
    """Export through TechDrawGui.

    The page's window must be open first (exporting a page that was never shown crashes FreeCAD 26).
    Opening it also switches to the TechDraw workbench, so the user's workbench and active window
    (usually the 3D view, which capture_view needs) are restored afterwards.
    """
    import TechDrawGui  # type: ignore

    QtCore = qtcore()
    Gui = ctx.Gui
    area = previous = workbench = None
    try:
        workbench = Gui.activeWorkbench().name()
    except Exception:
        pass
    try:
        from PySide import QtWidgets  # type: ignore

        area = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
        previous = area.activeSubWindow() if area is not None else None
    except Exception:
        area = None
    try:
        page.ViewObject.doubleClicked()
        deadline = time.time() + 0.5
        while time.time() < deadline:
            pump_events(QtCore)
            time.sleep(0.02)
        if fmt == ".pdf":
            TechDrawGui.exportPageAsPdf(page, path)
        else:
            TechDrawGui.exportPageAsSvg(page, path)
    finally:
        try:
            if workbench and Gui.activeWorkbench().name() != workbench:
                Gui.activateWorkbench(workbench)
        except Exception:
            pass
        if area is not None and previous is not None:
            try:
                area.setActiveSubWindow(previous)
            except Exception:
                pass


def title_defaults(ctx: FreeCADContext, objs: Sequence[Any]) -> Dict[str, str]:
    App = ctx.App
    author = ""
    try:
        author = App.ParamGet("User parameter:BaseApp/Preferences/Document").GetString("prefAuthor", "")
    except Exception:
        pass
    doc = ctx.active_doc()
    title = objs[0].Label if len(objs) == 1 else (doc.Label or "Assembly")
    return {"title": title, "author": author, "drawing_number": "", "material": material_of(objs), "revision": "",
            "date": datetime.date.today().isoformat(), "general_tolerance": sheet.DEFAULT_GENERAL_TOLERANCE}


def material_of(objs: Sequence[Any]) -> str:
    """The material assigned to the objects (see materials.object_material), joined if they differ."""
    names: List[str] = []
    for o in objs:
        try:
            assigned = object_material(o)
        except Exception:
            assigned = None
        if assigned is not None and assigned.name and assigned.name not in names:
            names.append(assigned.name)
    return ", ".join(names)


def default_projection(ctx: FreeCADContext) -> str:
    try:
        grp = ctx.App.ParamGet("User parameter:BaseApp/Preferences/Mod/TechDraw/General")
        return "third_angle" if grp.GetInt("ProjectionAngle", 0) == 1 else "first_angle"
    except Exception:
        return "first_angle"


def describe_view(v: Any, meta: Dict[str, Any], geom: Optional[ViewGeom] = None) -> Dict[str, Any]:
    geom = geom or ViewGeom(v)
    s = view_scale(v)
    x, y = view_origin(v)
    w, h = geom.size
    out = {"name": v.Name, "label": v.Label, "role": meta["views"].get(v.Name, role_of(v)),
           "center": [round(x, 1), round(y, 1)], "size_on_sheet": [round(w * s, 1), round(h * s, 1)],
           "edges": len(geom.edges), "hidden_edges": len(geom.edges) - geom.n_visible,
           "zone": sheet.zone_of(meta["width"], meta["height"], x, y)}
    if v.TypeId == "TechDraw::DrawViewDetail":
        base = v.BaseView
        anchor = as_vec(v.AnchorPoint)
        out.update(detail_of=base.Name if base is not None else None, letter=str(v.Reference),
                   scale=sheet.format_scale(s), anchor=[round(anchor[0], 3), round(anchor[1], 3)],
                   radius=round(as_float(v.Radius), 3))
    return out


def layout_problems(page: Any, meta: Dict[str, Any]) -> List[str]:
    """Views whose outlines overlap each other, the title block or the frame."""
    boxes = []
    for v in part_views(page):
        g = ViewGeom(v)
        s = view_scale(v)
        ox, oy = view_origin(v)
        x0, x1, y0, y1 = g.bounds
        boxes.append((v.Label, sheet.Rect(ox + s * x0, oy + s * y0, ox + s * x1, oy + s * y1)))
    out = []
    frame = sheet.frame_rect(meta["width"], meta["height"])
    tb = sheet.title_block_rect(meta["width"], meta["height"])
    reserved = blocks(meta)
    for i, (name, r) in enumerate(boxes):
        if not r.inside(frame):
            out.append("%s extends past the frame" % name)
        if r.overlaps(tb):
            out.append("%s overlaps the title block" % name)
        for what, rect in sorted(reserved.items()):
            if r.overlaps(rect):
                out.append("%s overlaps the %s" % (name, what.replace("_", " ")))
        for other, r2 in boxes[i + 1:]:
            if r.overlaps(r2):
                out.append("%s overlaps %s" % (name, other))
    return out


def page_summary(ctx: FreeCADContext, page: Any, meta: Dict[str, Any]) -> Dict[str, Any]:
    views = part_views(page)
    geoms = {v.Name: ViewGeom(v) for v in views}
    out = {
        "page": page.Name,
        "label": page.Label,
        "sheet": "%s %s" % (meta.get("sheet", ""), meta.get("orientation", "")),
        "scale": sheet.format_scale(meta.get("scale") or (view_scale(views[0]) if views else 1.0)),
        "projection": meta["projection"].replace("_", " "),
        "views": [describe_view(v, meta, geoms[v.Name]) for v in views],
        "dimensions": len(page_dimensions(page)),
        "centerlines": bool(meta.get("centerlines", True)),
    }
    if meta.get("parts_list"):
        out["parts_list"] = meta["parts_list"]["rows"]
    if meta.get("notes"):
        out["notes"] = list(meta["notes"])
    balloons = [{"item": str(b.Text), "view": b.SourceView.Name if b.SourceView is not None else None}
                for b in page.Views if b.TypeId == "TechDraw::DrawViewBalloon"]
    if balloons:
        out["balloons"] = balloons
    if meta.get("gdt"):
        out["gdt"] = describe_gdt(page, meta)
    if meta.get("break"):
        out["break"] = describe_break(page, meta)
    if meta.get("sections"):
        out["cut_sections"] = describe_sections(page, meta)
    problems = layout_problems(page, meta)
    out["fits"] = not problems
    if problems:
        out["layout_problems"] = problems
    return out


# ----------------------------------------------------------------------
# GD&T and surface texture symbols (drawing_gdt draws them; the records are in meta["gdt"])
# ----------------------------------------------------------------------

GDT_ROLE = "gdt:"
GDT_LAYERS = {"datum": gdt.LAYER_GDT, "frame": gdt.LAYER_GDT, "target": gdt.LAYER_GDT,
              "surface": gdt.LAYER_SURFACE}


def gdt_targets(page: Any, meta: Dict[str, Any], geoms: Dict[str, ViewGeom]
                ) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, List[Dict[str, Any]]]]:
    """The page's symbols by what carries them: ({view: [surface entries]}, {dimension: [specs]})."""
    faces: Dict[str, List[Dict[str, Any]]] = {}
    stacks: Dict[str, List[Dict[str, Any]]] = {}
    for rec in meta.get("gdt") or []:
        t = rec.get("target") or {}
        if t.get("kind") == "face" and t.get("view") in geoms:
            faces.setdefault(t["view"], []).append({"id": rec["id"], "spec": rec["spec"], "p1": t["p1"],
                                                    "p2": t["p2"], "normal": t["normal"]})
        elif t.get("kind") == "dimension" and page.Document.getObject(t.get("dimension", "")) is not None:
            stacks.setdefault(t["dimension"], []).append(rec["spec"])
    return faces, stacks


def gdt_layout(entries: List[Dict[str, Any]], bounds: Tuple[float, float, float, float],
               dims: Sequence[Tuple[Any, str, Dict[str, Any]]], s: float) -> Dict[str, Any]:
    """Place the symbols on a view's surfaces (sheet mm relative to the view centre at scale s), clear of
    the extension lines and callout leaders of the view's managed dimensions."""
    if not entries:
        return {"placed": {}, "extent": {"top": 0.0, "bottom": 0.0, "left": 0.0, "right": 0.0}}
    far = 1e4
    keep: List[sheet.Rect] = []
    for d, place, pts in dims:
        if place == "bottom":
            for p in (pts["p1"], pts["p2"]):
                keep.append(sheet.Rect(p[0] * s - 0.6, -far, p[0] * s + 0.6, p[1] * s))
        elif place == "left":
            for p in (pts["p1"], pts["p2"]):
                keep.append(sheet.Rect(-far, p[1] * s - 0.6, p[0] * s, p[1] * s + 0.6))
        elif place == "top" and "center" in pts:
            cx, cy, r = pts["center"][0] * s, pts["center"][1] * s, pts["radius"] * s
            right = cx >= (bounds[0] + bounds[1]) / 2.0
            near = cx + 3.0 if right else cx - 3.0
            keep.append(sheet.Rect(min(cx - r, near) - 0.5, cy, max(cx + r, near) + 0.5, far))
    scaled_entries = [dict(e, p1=[e["p1"][0] * s, e["p1"][1] * s], p2=[e["p2"][0] * s, e["p2"][1] * s])
                      for e in entries]
    return gdt.place_face_items(scaled_entries, bounds, keep)


def dimension_stack_frame(d: Any, pts: Dict[str, Any], label: P2, s: float) -> Dict[str, Any]:
    """Where the frames under dimension ``d`` start, relative to its view's centre (sheet mm)."""
    tw = sheet.label_width(dimension_label(d, pts["value"]))
    if d.Type in ("Radius", "Diameter"):
        return gdt.dimension_frame("radial", label, tw, (pts["center"][0] * s, pts["center"][1] * s))
    if d.Type == "DistanceX":
        return gdt.dimension_frame("x", label, tw)
    if d.Type == "DistanceY":
        return gdt.dimension_frame("y", label, tw)
    if "p1" in pts:
        u = (pts["p2"][0] - pts["p1"][0], pts["p2"][1] - pts["p1"][1])
        return gdt.dimension_frame("aligned", label, tw, u=u)
    return gdt.dimension_frame("x", label, tw)


def gdt_drawings(page: Any, meta: Dict[str, Any], geoms: Optional[Dict[str, ViewGeom]] = None
                 ) -> List[Tuple[Dict[str, Any], str, List[Dict[str, Any]]]]:
    """Each symbol drawn on the sheet: [(record, DXF layer, canvas items)]. Symbols whose surface or
    dimension is gone are left out."""
    records = meta.get("gdt") or []
    if not records:
        return []
    doc = page.Document
    if geoms is None:
        geoms = {v.Name: ViewGeom(v) for v in part_views(page)}
    places = meta.get("gdt_place") or {}
    out: List[Tuple[Dict[str, Any], str, List[Dict[str, Any]]]] = []
    stacks: Dict[str, List[Dict[str, Any]]] = {}
    for rec in records:
        t = rec.get("target") or {}
        if t.get("kind") == "dimension":
            stacks.setdefault(t.get("dimension", ""), []).append(rec)
            continue
        place = places.get(rec["id"])
        view = doc.getObject(place["view"]) if place else None
        if view is None or view.Name not in geoms or not getattr(view, "Visibility", True):
            continue
        c = sheet.Canvas(meta["width"], meta["height"])
        gdt.draw_face_item(c, rec["spec"], place, view_origin(view))
        out.append((rec, GDT_LAYERS[rec["spec"]["type"]], c.items))
    for name, recs in stacks.items():
        d = doc.getObject(name)
        if d is None or not getattr(d, "Visibility", True):
            continue
        view, refs = dimension_refs(d)
        if view is None or view.Name not in geoms:
            continue
        try:
            pts = dimension_geometry(geoms[view.Name], refs, d.Type)
        except ToolError:
            continue
        ox, oy = view_origin(view)
        frame = dimension_stack_frame(d, pts, (as_float(d.X), as_float(d.Y)), view_scale(view))
        frame["origin"] = (frame["origin"][0] + ox, frame["origin"][1] + oy)
        c = sheet.Canvas(meta["width"], meta["height"])
        gdt.draw_stack(c, [r["spec"] for r in recs], frame)
        # one entry per record keeps the listing simple; the stack is drawn once, with the first
        out.append((recs[0], gdt.LAYER_GDT, c.items))
        for r in recs[1:]:
            out.append((r, gdt.LAYER_GDT, []))
    return out


def sync_gdt_symbols(page: Any, meta: Dict[str, Any]) -> None:
    """Keep each GD&T and surface symbol as a TechDraw symbol on the page, so FreeCAD's own page view
    shows it where the built-in writer draws it."""
    doc = page.Document
    existing = {str(getattr(v, ROLE_PROP, ""))[len(GDT_ROLE):]: v for v in page.Views
                if v.TypeId == "TechDraw::DrawViewSymbol" and str(getattr(v, ROLE_PROP, "")).startswith(GDT_ROLE)}
    drawn = {rec["id"]: (rec, items) for rec, _layer, items in gdt_drawings(page, meta) if items}
    for key, obj in existing.items():
        if key not in drawn:
            doc.removeObject(obj.Name)
    for key, (rec, items) in drawn.items():
        box = gdt.items_box(items)
        if box is None:
            continue
        box = box.expanded(0.5)
        canvas = sheet.Canvas(box.w, box.h)
        canvas.items = gdt.shifted(items, -box.x0, -box.y0)
        svg = sheet.to_svg(canvas, background=False)
        obj = existing.get(key)
        if obj is None:
            obj = doc.addObject("TechDraw::DrawViewSymbol", "GDT")
            page.addView(obj)
            add_string_property(obj, ROLE_PROP, GDT_ROLE + key, "The GD&T or surface symbol OpenFillet keeps here")
        obj.Label = gdt.describe(rec["spec"]).replace("|", " ").strip()[:60] or key
        if obj.Symbol != svg:
            obj.Symbol = svg
        set_enum(obj, "ScaleType", "Custom")
        obj.Scale = 1.0
        obj.X, obj.Y = box.center


def describe_gdt(page: Any, meta: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The page's GD&T and surface symbols for tool results."""
    places = meta.get("gdt_place") or {}
    out = []
    for rec in meta.get("gdt") or []:
        t = rec.get("target") or {}
        item: Dict[str, Any] = {"id": rec["id"], "type": rec["spec"]["type"], "text": gdt.describe(rec["spec"]),
                                "on": rec.get("on", "")}
        if t.get("kind") == "face":
            item["view"] = t.get("view")
            if rec["id"] not in places:
                item["problem"] = "not drawn: its view is gone or the surface is not visible"
        else:
            item["dimension"] = t.get("dimension")
            if page.Document.getObject(t.get("dimension", "")) is None:
                item["problem"] = "not drawn: its dimension was deleted"
        out.append(item)
    return out


# ----------------------------------------------------------------------
# offset and aligned sections (see drawing_sections)
# ----------------------------------------------------------------------

SECTION_ROLE = "section:"


def section_records(page: Any, meta: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The offset and aligned sections whose view and helper are still in the document."""
    doc = page.Document
    names = {v.Name for v in part_views(page)}
    return {name: rec for name, rec in (meta.get("sections") or {}).items()
            if name in names and doc.getObject(rec.get("helper", "")) is not None}


def refresh_sections(ctx: FreeCADContext, page: Any, meta: Dict[str, Any]) -> bool:
    """Build each offset or aligned section's cut solid again if its part changed; forget sections
    whose view was deleted (and remove their helper). True if anything changed."""
    recs = meta.get("sections") or {}
    if not recs:
        return False
    doc = page.Document
    names = {v.Name for v in part_views(page)}
    changed = False
    for name in list(recs):
        rec = recs[name]
        helper = doc.getObject(rec.get("helper", ""))
        if name not in names:
            if helper is not None:
                try:
                    doc.removeObject(helper.Name)
                except Exception:
                    pass
            del recs[name]
            meta.get("views", {}).pop(name, None)
            changed = True
            continue
        base = doc.getObject(rec.get("base", ""))
        if helper is None or base is None:
            continue
        try:
            shape = source_shape(ctx, list(base.Source))
            sig = sect.signature(shape)
            if sig == rec.get("sig"):
                continue
            helper.Shape = sect.cut_solid(ctx, shape, sect.plan_of(rec), sect.frame_of(rec))
            rec["sig"] = sig
            changed = True
        except Exception:
            continue  # keep the last good cut: the model may be mid-edit
    return changed


def section_seams(ctx: FreeCADContext, v: Any, g: ViewGeom, rec: Dict[str, Any]) -> List[Tuple[P2, P2, float]]:
    """(point, direction, tolerance) in view mm of the lines where an offset or aligned section changes
    plane; the edges there are left out (ISO 128-44: the steps are not shown)."""
    try:
        fr = sect.frame_of(rec)
        plan = sect.plan_of(rec)
        pr = Projector(ctx, v, g, v.Source[0].Shape)
    except Exception:
        return []
    tol = max(1e-3, 1e-5 * max(g.size[0], g.size[1], 1.0))
    return [(pr(sect.from_plane((s, 0.0), fr)), pr.direction(fr[2]), tol) for s in sect.seams(plan)]


def _on_seams(e: Any, seam_lines: Sequence[Tuple[P2, P2, float]]) -> bool:
    if not seam_lines:
        return False
    info = edge_info(e)
    if info["kind"] != "line":
        return False
    return any(sect.on_seam(info["start"], info["end"], o, d, tol) for o, d, tol in seam_lines)


def draw_cut_section(ctx: FreeCADContext, canvas: sheet.Canvas, v: Any, g: ViewGeom, geoms: Dict[str, ViewGeom],
                     rec: Dict[str, Any], marks_only: bool = False) -> None:
    """Hatching on the cut faces, the caption, and the stepped or bent cutting line on the base view."""
    ox, oy = view_origin(v)
    s = view_scale(v)
    letter = rec.get("letter") or "A"
    try:
        fr = sect.frame_of(rec)
        plan = sect.plan_of(rec)
    except Exception:
        return
    try:
        solid = v.Source[0].Shape
        pr = Projector(ctx, v, g, solid)
        polys = []
        for f in sect.cut_faces(solid, plan, fr):
            for w in f.Wires:
                pts = [pr(as_vec(p)) for p in w.discretize(Deflection=0.01)]
                polys.append([(ox + s * x, oy + s * y) for x, y in pts])
        with canvas.on("HATCH"):
            sheet.hatch(canvas, polys)
    except Exception:
        pass
    with canvas.on("ANNOTATION"):
        gx0, gx1, gy0, _gy1 = g.bounds
        canvas.text(ox + s * (gx0 + gx1) / 2.0, oy + s * gy0 - 8.0, "SECTION %s-%s" % (letter, letter), 5.0,
                    "middle")
        base = page_object(v, rec.get("base", ""))
        if base is None or base.Name not in geoms:
            return
        bgeom = geoms[base.Name]
        try:
            bpr = Projector(ctx, base, bgeom, source_shape(ctx, list(base.Source)))
        except Exception:
            return
        bx, by = view_origin(base)
        bs = view_scale(base)
        corners = [bpr(sect.from_plane(c, fr)) for c in plan["corners"]]
        ext = 5.0 / bs
        corners[0] = sect.extend_end(corners[1], corners[0], bgeom.bounds, ext)
        corners[-1] = sect.extend_end(corners[-2], corners[-1], bgeom.bounds, ext)
        arrows = [bpr.direction(sect.plane_dir(e["arrow"], fr)) for e in plan["ends"]]
        sect.draw_cutting_path(canvas, [(bx + bs * x, by + bs * y) for x, y in corners], arrows, letter)


def page_object(v: Any, name: str) -> Any:
    try:
        return v.Document.getObject(name) if name else None
    except Exception:
        return None


def describe_sections(page: Any, meta: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{"view": name, "kind": rec["kind"], "symbol": rec.get("letter"), "base_view": rec.get("base"),
             "points": [[round(c, 3) for c in p] for p in rec["points"]]}
            for name, rec in section_records(page, meta).items()]


def sync_section_symbols(ctx: FreeCADContext, page: Any, meta: Dict[str, Any]) -> None:
    """Show each offset or aligned section's hatching, caption and cutting line in FreeCAD's own page
    view too, as a TechDraw symbol (TechDraw does not know these sections)."""
    doc = page.Document
    existing = {str(getattr(v, ROLE_PROP, ""))[len(SECTION_ROLE):]: v for v in page.Views
                if v.TypeId == "TechDraw::DrawViewSymbol" and str(getattr(v, ROLE_PROP, "")).startswith(SECTION_ROLE)}
    recs = section_records(page, meta)
    for key, obj in existing.items():
        if key not in recs:
            doc.removeObject(obj.Name)
    if not recs:
        return
    views = part_views(page)
    geoms = {v.Name: ViewGeom(v) for v in views}
    for v in views:
        rec = recs.get(v.Name)
        if rec is None:
            continue
        canvas = sheet.Canvas(meta["width"], meta["height"])
        draw_cut_section(ctx, canvas, v, geoms[v.Name], geoms, rec)
        box = gdt.items_box(canvas.items)
        if box is None:
            continue
        box = box.expanded(1.0)
        local = sheet.Canvas(box.w, box.h)
        local.items = gdt.shifted(canvas.items, -box.x0, -box.y0)
        svg = sheet.to_svg(local, background=False)
        obj = existing.get(v.Name)
        if obj is None:
            obj = doc.addObject("TechDraw::DrawViewSymbol", "SectionMarks")
            page.addView(obj)
            add_string_property(obj, ROLE_PROP, SECTION_ROLE + v.Name, "The section marks OpenFillet keeps here")
        obj.Label = "Section %s-%s marks" % (rec.get("letter", "A"), rec.get("letter", "A"))
        if obj.Symbol != svg:
            obj.Symbol = svg
        set_enum(obj, "ScaleType", "Custom")
        obj.Scale = 1.0
        obj.X, obj.Y = box.center


# ----------------------------------------------------------------------
# broken views (see drawing_breaks)
# ----------------------------------------------------------------------

BREAK_ROLE = "break_part"


def break_geometry(g: ViewGeom) -> Optional[Dict[str, Any]]:
    """Where a broken view's gaps are (view mm): the axis direction, the positions of the piece ends, and
    the break lines to draw there (across the outline at each end)."""
    info = brk.read_view_info(g.view)
    if info is None:
        return None
    try:
        x, y, _d = view_axes(as_vec(g.view.Direction), as_vec(g.view.XDirection))
    except Exception:
        return None
    a2 = brk.axis_in_view(info, x, y)
    if a2 is None:
        return None
    c = brk.view_offset(g.bounds, a2, info["umin"])
    tol = max(1e-3, 1e-5 * max(g.size[0], g.size[1], 1.0))
    points = [p for e in g.edges for p in edge_points(e)]
    w = (-a2[1], a2[0])
    lines = []
    ends = brk.gap_lines(info, a2, c)
    for at, (style, side) in zip(ends, brk.gap_styles(info)):
        span = brk.local_span(points, a2, at, tol)
        if span is None:
            continue
        p = (a2[0] * at + w[0] * span[0], a2[1] * at + w[1] * span[0])
        q = (a2[0] * at + w[0] * span[1], a2[1] * at + w[1] * span[1])
        if side < 0:  # an S-break's bulge into the gap goes on the other half at the far end
            p, q = q, p
        lines.append((p, q, style, (a2[0] * side, a2[1] * side)))
    return {"a2": a2, "ends": ends, "tol": tol, "lines": lines, "gap": float(info["gap"])}


def _on_break(e: Any, geo: Optional[Dict[str, Any]]) -> bool:
    """Whether a view edge is the straight end of a piece at a gap (a round bar's end circle, seen edge-on,
    comes out of TechDraw as a flat curve rather than a line)."""
    if not geo:
        return False
    pts = edge_points(e)
    if len(pts) < 2:
        return False
    return any(all(brk.on_line(p, p, geo["a2"], at, geo["tol"]) for p in pts) for at in geo["ends"])


def break_record(meta: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return meta.get("break") or None


def _break_views(page: Any, meta: Dict[str, Any]) -> List[Any]:
    """The views that show the part (not sections or details, which have their own source)."""
    return [v for v in part_views(page) if meta["views"].get(v.Name) not in ("section", "detail")]


def make_break(ctx: FreeCADContext, doc: Any, sources: List[Any], axis_name: str,
               ranges: Optional[Sequence[Sequence[float]]], helper: Any = None,
               style: Optional[str] = None) -> Tuple[Any, Dict[str, Any], Any]:
    """Build (or rebuild) the shortened part in a hidden helper: (helper, plan, the whole part's shape).
    Checks every range before changing anything."""
    axis = brk.AXES[axis_name]
    shape = source_shape(ctx, sources)
    extent = brk.axis_extent(shape, axis)
    if not ranges:
        ranges = [brk.auto_range(ctx, shape, axis)]
    for a, b in ranges:
        problem = brk.constant_section(ctx, shape, axis, min(a, b), max(a, b))
        if problem:
            raise ToolError("the part changes between %s and %s along %s (%s): a break must remove a stretch of "
                            "constant cross-section" % (sheet.fmt_num(min(a, b)), sheet.fmt_num(max(a, b)),
                                                        axis_name, problem))
    plan = brk.plan_breaks(extent, ranges)
    for br in plan["breaks"]:
        br["style"] = brk.choose_style(style, brk.round_section(ctx, shape, axis, br["a"], br["b"]))
    plan["style"] = (style or "auto").lower()
    solid = brk.shortened_solid(ctx, shape, axis, plan)
    if helper is None:
        helper = doc.addObject("Part::Feature", "BrokenPart")
        add_string_property(helper, ROLE_PROP, BREAK_ROLE, "The shortened part OpenFillet's broken views show")
        try:
            helper.Visibility = False
        except Exception:
            pass
    helper.Shape = solid
    helper.Label = "%s shortened (drawing helper)" % ", ".join(o.Label for o in sources)
    return helper, plan, shape


def attach_break(page: Any, meta: Dict[str, Any], helper: Any, plan: Dict[str, Any], sources: List[Any],
                 axis_name: str, shape: Any) -> None:
    """Point the page's views at the shortened part and record the break."""
    info = json.dumps(brk.view_info(plan, brk.AXES[axis_name]), sort_keys=True)
    grp = projection_group(page)
    if grp is not None and list(grp.Source) != [helper]:
        grp.Source = [helper]
    for v in _break_views(page, meta):
        if list(v.Source) != [helper]:
            v.Source = [helper]
        add_string_property(v, brk.VIEW_PROP, info, "The break OpenFillet's dimensions on this view account for")
    meta["break"] = {"sources": [o.Name for o in sources], "helper": helper.Name, "axis": axis_name,
                     "ranges": [[b["a"], b["b"]] for b in plan["breaks"]], "sig": brk_signature(shape),
                     "style": plan.get("style", "auto"), "styles": [b.get("style", "zigzag") for b in plan["breaks"]]}


def apply_break(ctx: FreeCADContext, page: Any, meta: Dict[str, Any], sources: List[Any], axis_name: str,
                ranges: Optional[Sequence[Sequence[float]]], style: Optional[str] = None) -> Dict[str, Any]:
    """Show the part shortened: build the solid, point the views at it, record the break."""
    rec = break_record(meta)
    current = page.Document.getObject(rec["helper"]) if rec else None
    helper, plan, shape = make_break(ctx, page.Document, sources, axis_name, ranges, current, style)
    attach_break(page, meta, helper, plan, sources, axis_name, shape)
    return plan


def brk_signature(shape: Any) -> List[float]:
    bb = shape.BoundBox
    return [round(float(x), 4) for x in (shape.Volume, shape.Area, bb.XMin, bb.XMax, bb.YMin, bb.YMax,
                                         bb.ZMin, bb.ZMax)]


def remove_break(ctx: FreeCADContext, page: Any, meta: Dict[str, Any]) -> List[Any]:
    """Show the whole part again; returns its objects."""
    rec = break_record(meta)
    if rec is None:
        return []
    doc = page.Document
    sources = [o for o in (doc.getObject(n) for n in rec["sources"]) if o is not None]
    grp = projection_group(page)
    if grp is not None and sources:
        grp.Source = sources
    for v in _break_views(page, meta):
        if sources:
            v.Source = sources
        if brk.VIEW_PROP in v.PropertiesList:
            v.removeProperty(brk.VIEW_PROP)
    helper = doc.getObject(rec.get("helper", ""))
    if helper is not None:
        doc.removeObject(helper.Name)
    meta.pop("break", None)
    return sources


def refresh_break(ctx: FreeCADContext, page: Any, meta: Dict[str, Any]) -> bool:
    """Shorten the part again if it changed since the break was made. True if anything changed."""
    rec = break_record(meta)
    if rec is None:
        return False
    doc = page.Document
    sources = [o for o in (doc.getObject(n) for n in rec["sources"]) if o is not None]
    if not sources or doc.getObject(rec.get("helper", "")) is None:
        return False
    try:
        shape = source_shape(ctx, sources)
        if brk_signature(shape) == rec.get("sig"):
            return False
        apply_break(ctx, page, meta, sources, rec["axis"], rec["ranges"], rec.get("style"))
        return True
    except Exception:
        return False  # keep the last good shortened part: the model may be mid-edit


def sync_break_dimensions(page: Any) -> None:
    """FreeCAD's page measures a broken view shortened: give the dimensions that span a gap their true
    value as text (marked, so the writer and set_tolerance still treat them as measured)."""
    geoms: Dict[str, ViewGeom] = {}
    for d in page_dimensions(page):
        view, refs = dimension_refs(d)
        if view is None or d.Type in ("Radius", "Diameter", "Angle", "Angle3Pt"):
            continue
        marked = bool(str(getattr(d, BREAK_TEXT_PROP, "") or ""))
        if not brk.read_view_info(view) and not marked:
            continue
        if user_arbitrary(d):
            continue
        try:
            geom = geoms.get(view.Name) or geoms.setdefault(view.Name, ViewGeom(view))
            pts = dimension_geometry(geom, refs, d.Type)
        except Exception:
            continue
        if pts.get("spans_break"):
            text = sheet.fmt_num(pts["value"])
            if getattr(d, "FormatSpec", "") != text or not getattr(d, "Arbitrary", False):
                if not marked:
                    add_string_property(d, "CopilotBreakFormat", str(d.FormatSpec or ""), "FormatSpec before the break")
                d.Arbitrary = True
                d.FormatSpec = text
            add_string_property(d, BREAK_TEXT_PROP, text, "Text OpenFillet set: the true length across a break")
        elif marked:
            d.Arbitrary = False
            d.FormatSpec = str(getattr(d, "CopilotBreakFormat", "") or d.FormatSpec)
            add_string_property(d, BREAK_TEXT_PROP, "", "Text OpenFillet set: the true length across a break")


def describe_break(page: Any, meta: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    rec = break_record(meta)
    if rec is None:
        return None
    styles = list(rec.get("styles") or []) + ["zigzag"] * len(rec["ranges"])
    out = {"axis": rec["axis"], "breaks": [{"from": round(a, 3), "to": round(b, 3), "removed": round(b - a, 3),
                                            "line": "S-break" if st == "s" else "zigzag"}
                                           for (a, b), st in zip(rec["ranges"], styles)],
           "broken_views": [v.Name for v in _break_views(page, meta) if brk.read_view_info(v)]}
    return out
