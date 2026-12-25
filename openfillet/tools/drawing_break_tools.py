"""The break_view tool: show a long part shortened on its drawing (see drawing_breaks)."""

from __future__ import annotations

from typing import Any, Dict, List

from . import drawing_sheet as sheet
from .drawing_geometry import as_vec, projected_bounds, settle, source_shape, view_axes
from .drawing_pages import (
    apply_break, arrange, break_record, describe_break, describe_view, get_page, layout_problems, load_meta,
    page_dimensions, part_views, relayout, remove_break, save_meta,
)
from .fc import FreeCADContext
from .registry import ToolError, ToolRegistry, array, boolean, enum, string


def _sources(page: Any, meta: Dict[str, Any]) -> List[Any]:
    rec = break_record(meta)
    if rec:
        objs = [page.Document.getObject(n) for n in rec["sources"]]
        return [o for o in objs if o is not None]
    for v in part_views(page):
        if meta["views"].get(v.Name) not in ("section", "detail"):
            return list(v.Source)
    raise ToolError("%s has no views; create the drawing first" % page.Label)


def _clear_annotations(page: Any, meta: Dict[str, Any]) -> int:
    """Dimensions and GD&T reference view edges by number, which a new projection renumbers."""
    doc = page.Document
    dims = page_dimensions(page)
    for d in dims:
        doc.removeObject(d.Name)
    n = len(dims) + len(meta.get("gdt") or [])
    meta.pop("gdt", None)
    meta.pop("gdt_place", None)
    return n


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "break_view",
        """
        Show a long part (shaft, extrusion, rail) shortened on its drawing: stretches of constant
        cross-section along 'axis' are taken out, with break lines, and length dimensions keep their
        true values. Without 'ranges' the middle of the longest constant stretch is taken out. Call it
        before add_dimensions (it clears the page's dimensions and GD&T). remove=true shows the whole
        part again.
        """,
        {
            "page": string("Drawing page (default: the only page)."),
            "axis": enum("Model axis the part is long along (default: its longest).", ["X", "Y", "Z"]),
            "ranges": array(array({"type": "number"}, "[from, to]", minItems=2, maxItems=2),
                            "Stretches to take out, model coordinates along the axis"),
            "style": enum("Break line: auto (an S-break on a round bar or tube, else a zigzag), zigzag or s.",
                          ["auto", "zigzag", "s"], default="auto"),
            "remove": boolean("Show the whole part again.", default=False),
        },
        mutates=True,
        category="drawing",
    )
    def break_view(ctx: FreeCADContext, a: Dict[str, Any]):
        page = get_page(ctx, a.get("page"))
        meta = load_meta(page)
        doc = ctx.active_doc()
        settle(ctx, part_views(page))
        if any(meta["views"].get(v.Name) in ("section", "detail") for v in part_views(page)):
            raise ToolError("add the break before section and detail views: they cut or enlarge the whole part")
        if (meta.get("parts_list") or {}).get("assembly"):
            raise ToolError("broken views are for single long parts, not assemblies")
        sources = _sources(page, meta)
        out: Dict[str, Any] = {}
        if a.get("remove"):
            if break_record(meta) is None:
                raise ToolError("%s shows the whole part already" % page.Label)
            cleared = _clear_annotations(page, meta)
            remove_break(ctx, page, meta)
            out["removed"] = True
            plan = None
        else:
            shape = source_shape(ctx, sources)
            bb = shape.BoundBox
            axis = a.get("axis") or max((("X", bb.XLength), ("Y", bb.YLength), ("Z", bb.ZLength)),
                                        key=lambda t: t[1])[0]
            plan = apply_break(ctx, page, meta, sources, axis, a.get("ranges"), a.get("style"))
            cleared = _clear_annotations(page, meta)
            out.update(describe_break(page, meta) or {})
            out["true_length"] = round(plan["extent"][1] - plan["extent"][0], 3)
            out["shown_length"] = round(plan["short_extent"][1] - plan["short_extent"][0], 3)
        views = [v for v in part_views(page)]
        shown = page.Document.getObject(break_record(meta)["helper"]) if break_record(meta) else None
        sizes = {}
        for v in views:
            try:
                solid = shown.Shape if shown is not None else source_shape(ctx, list(v.Source))
                x0, x1, y0, y1 = projected_bounds(ctx, solid, view_axes(as_vec(v.Direction), as_vec(v.XDirection)))
                sizes[v.Name] = (x1 - x0, y1 - y0)
            except Exception:
                continue
        relayout(ctx, page, meta, sizes)
        doc.recompute()
        res = arrange(ctx, page, meta)
        save_meta(page, meta)
        doc.recompute()
        settle(ctx, part_views(page))
        out["scale"] = sheet.format_scale(res.get("scale", 1.0))
        out["views"] = [describe_view(v, meta) for v in part_views(page)]
        if cleared:
            out["cleared"] = "%d dimensions and GD&T symbols were removed (view edges are numbered anew): run " \
                             "add_dimensions again" % cleared
        if plan is not None:
            out["note"] = "length dimensions across a break show the true length (%s mm overall)" % \
                sheet.fmt_num(out["true_length"])
        problems = layout_problems(page, meta)
        if problems:
            out["layout_problems"] = problems
        return out

