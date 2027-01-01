"""More on a drawing sheet, all in plain Python: the revision table, a status stamp, a hole table with its
tags, the ISO 2768 general tolerance table, view labels, general notes for fillets and chamfers from
feature recognition, a check of the drawing before it is released, and the sheet's tables as CSV.

``drawing_pages`` places and draws them from the page's meta (``revisions``, ``status``, ``hole_table``,
``tolerance_table``, ``view_labels``); see docs/drawings.md.
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import drawing_sheet as sheet
from . import standards
from .drawing_sheet import Canvas, Rect
from .registry import ToolError

ROW = 6.5
TEXT = 2.5
HEADING = 3.0
GAP = 4.0

# ----------------------------------------------------------------------
# tables in general: a header row and rows, columns with widths summing to 180 mm
# ----------------------------------------------------------------------


def table_height(rows: Sequence[Any], title: bool = False) -> float:
    if not rows:
        return 0.0
    return (len(rows) + 1) * ROW + (ROW if title else 0.0)


def draw_table(canvas: Canvas, rect: Rect, columns: Sequence[Tuple[str, str, float]], rows: Sequence[Dict[str, str]],
               header_top: bool = True, title: str = "") -> None:
    """A ruled table: the header row on top (or at the bottom, as a parts list has it), a title above."""
    if not rows:
        return
    canvas.rect(rect, 0.5)
    x = rect.x0
    edges = [x]
    total = sum(w for _k, _t, w in columns)
    for _key, _title, w in columns:
        x += w * rect.w / total
        edges.append(x)
    body_top = rect.y1 - (ROW if title else 0.0)
    if title:
        canvas.line(rect.x0, body_top, rect.x1, body_top, sheet.THIN)
        canvas.text(rect.x0 + 1.5, body_top + (ROW - 0.72 * HEADING) / 2.0, title, HEADING)
    for e in edges[1:-1]:
        canvas.line(e, rect.y0, e, body_top, sheet.THIN)
    lines = [{k: t for k, t, _w in columns}] + list(rows)
    for k, cells in enumerate(lines):
        y0 = body_top - (k + 1) * ROW if header_top else rect.y0 + k * ROW
        if k:
            edge = y0 + ROW if header_top else y0
            canvas.line(rect.x0, edge, rect.x1, edge, 0.5 if k == 1 else sheet.THIN)
        base = y0 + (ROW - 0.72 * TEXT) / 2.0
        for i, (key, _title, _w) in enumerate(columns):
            a, b = edges[i], edges[i + 1]
            text = str(cells.get(key, ""))
            if k == 0 or key in ("rev", "tag", "range", "value"):
                canvas.text((a + b) / 2.0, base, text, TEXT, "middle", max_width=b - a - 2.0)
            elif key in ("x", "y"):
                canvas.text(b - 1.5, base, text, TEXT, "end", max_width=b - a - 3.0)
            else:
                canvas.text(a + 1.5, base, text, TEXT, max_width=b - a - 3.0)


# ----------------------------------------------------------------------
# revision table (ISO 7200 revision history), top right of the frame
# ----------------------------------------------------------------------

REV_COLUMNS = (("rev", "Rev.", 15.0), ("description", "Description", 95.0), ("date", "Date", 30.0),
               ("by", "By", 40.0))
MAX_REVISIONS = 20


def normalize_revisions(items: Sequence[Dict[str, Any]], existing: Sequence[Dict[str, str]],
                        today: str) -> List[Dict[str, str]]:
    """New revision rows added to the existing ones; a known revision letter replaces its row. Each row
    needs a description; rev defaults to the next letter (A, B, ...), date to today."""
    rows = [dict(r) for r in existing]
    for item in items or []:
        desc = str(item.get("description") or "").strip()
        if not desc:
            raise ToolError("revisions: each revision needs a description")
        rev = str(item.get("rev") or "").strip() or next_revision(rows)
        row = {"rev": rev, "description": desc, "date": str(item.get("date") or today).strip(),
               "by": str(item.get("by") or "").strip()}
        for i, r in enumerate(rows):
            if r["rev"].upper() == rev.upper():
                rows[i] = dict(row, rev=r["rev"])
                break
        else:
            rows.append(row)
    if len(rows) > MAX_REVISIONS:
        raise ToolError("revisions: at most %d rows; start a new drawing number for more" % MAX_REVISIONS)
    return rows


def next_revision(rows: Sequence[Dict[str, str]]) -> str:
    """The letter after the last one (A, B, ... Z, AA): letters without I, O, Q, S, X and Z (ASME Y14.35)."""
    letters = "ABCDEFGHJKLMNPRTUVWY"
    if not rows:
        return "A"
    last = rows[-1]["rev"].upper()
    if last.isdigit():
        return str(int(last) + 1)
    if len(last) == 1 and last in letters and last != letters[-1]:
        return letters[letters.index(last) + 1]
    if last and all(c in letters for c in last):
        return last + "A"
    return chr(ord(last[-1]) + 1) if last else "A"


# ----------------------------------------------------------------------
# status stamp
# ----------------------------------------------------------------------

STAMP_TEXT = 5.0


def stamp_size(text: str) -> Tuple[float, float]:
    return sheet.text_width(text.upper(), STAMP_TEXT) + 8.0, STAMP_TEXT + 7.0


def draw_stamp(canvas: Canvas, rect: Rect, text: str) -> None:
    canvas.rect(rect, 0.7)
    canvas.rect(rect.expanded(-1.2), sheet.THIN)
    canvas.text((rect.x0 + rect.x1) / 2.0, rect.y0 + (rect.h - 0.72 * STAMP_TEXT) / 2.0, text.upper(), STAMP_TEXT,
                "middle")


# ----------------------------------------------------------------------
# hole table
# ----------------------------------------------------------------------

HOLE_COLUMNS = (("tag", "Hole", 20.0), ("x", "X", 30.0), ("y", "Y", 30.0), ("size", "Size", 100.0))
MAX_HOLE_ROWS = 40
TAG_TEXT = 2.5


def hole_size_text(callout: str) -> str:
    """'4× Ø6.6 THRU' -> 'Ø6.6 THRU': the table has a row per hole."""
    return re.sub(r"^\s*\d+\s*[×x]\s*", "", callout or "").strip()


def hole_table_rows(groups: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """groups: {callout, members: [(x, y) from the datum, (x, y) in the view]} in the order to letter them.
    Rows: tag (A1, A2 ... B1), x, y, size, and where the tag goes in the view."""
    rows: List[Dict[str, Any]] = []
    for gi, g in enumerate(groups):
        letter = _letters(gi)
        members = sorted(g["members"], key=lambda m: (round(m[0][1], 3), round(m[0][0], 3)))
        for k, (pos, at) in enumerate(members, start=1):
            rows.append({"tag": "%s%d" % (letter, k), "x": sheet.fmt_num(pos[0], 2), "y": sheet.fmt_num(pos[1], 2),
                         "size": hole_size_text(g["callout"]), "at": [round(at[0], 4), round(at[1], 4)],
                         "r": round(float(g.get("radius", 0.0)), 4)})
    if len(rows) > MAX_HOLE_ROWS:
        raise ToolError("hole table: %d holes; a table takes up to %d (dimension the patterns instead)"
                        % (len(rows), MAX_HOLE_ROWS))
    return rows


def _letters(i: int) -> str:
    letters = "ABCDEFGHJKLMNPRTUVWY"
    return letters[i] if i < len(letters) else letters[i // len(letters) - 1] + letters[i % len(letters)]


def draw_hole_tags(canvas: Canvas, tags: Sequence[Tuple[str, float, float, float]]) -> None:
    """Each hole's tag beside it, up and right of the hole (sheet mm: tag, x, y, radius)."""
    for tag, x, y, r in tags:
        d = r * 0.7071 + 0.8
        canvas.text(x + d, y + d, tag, TAG_TEXT)


# ----------------------------------------------------------------------
# ISO 2768-1 general tolerance table
# ----------------------------------------------------------------------


def tolerance_rows(general_tolerance: str, largest: float) -> Tuple[str, List[Dict[str, str]]]:
    """The ISO 2768-1 ranges up to the largest size on the drawing with their deviations; ('', []) when the
    general tolerance is not an ISO 2768 class."""
    parsed = standards.parse_general_tolerance(general_tolerance)
    if not parsed:
        return "", []
    cls = parsed[0]
    rows = []
    lower = 0.5
    for upper, values in standards.GENERAL_TOLERANCES:
        dev = values.get(cls)
        if dev is not None:
            rows.append({"range": "%s–%s" % (sheet.fmt_num(lower, 1), sheet.fmt_num(upper, 0)),
                         "value": "±" + sheet.fmt_num(dev, 2)})
        if upper >= largest:
            break
        lower = upper
    return "ISO 2768-%s linear sizes (mm)" % cls, rows


def tolerance_height(rows: Sequence[Any]) -> float:
    return 3 * ROW if rows else 0.0


def draw_tolerance_table(canvas: Canvas, rect: Rect, title: str, rows: Sequence[Dict[str, str]]) -> None:
    """A title row, then the ranges across and their deviations below them."""
    if not rows:
        return
    canvas.rect(rect, 0.5)
    y1 = rect.y1 - ROW
    y0 = y1 - ROW
    canvas.line(rect.x0, y1, rect.x1, y1, sheet.THIN)
    canvas.line(rect.x0, y0, rect.x1, y0, sheet.THIN)
    canvas.text(rect.x0 + 1.5, y1 + (ROW - 0.72 * HEADING) / 2.0, title, HEADING)
    w = rect.w / len(rows)
    for i, row in enumerate(rows):
        a = rect.x0 + i * w
        if i:
            canvas.line(a, rect.y0, a, y1, sheet.THIN)
        canvas.text(a + w / 2.0, y0 + (ROW - 0.72 * TEXT) / 2.0, row["range"], TEXT, "middle", max_width=w - 1.5)
        canvas.text(a + w / 2.0, rect.y0 + (ROW - 0.72 * TEXT) / 2.0, row["value"], TEXT, "middle",
                    max_width=w - 1.5)


# ----------------------------------------------------------------------
# where they go
# ----------------------------------------------------------------------


def extra_blocks(width: float, height: float, top: float, meta: Dict[str, Any]) -> Dict[str, Rect]:
    """Rectangles for the revision table (top right of the frame), the status stamp (left of the title
    block, or on the stack above it), the hole table and the tolerance table (on the stack above the title
    block, from ``top`` up). Returns them with '_top', the top of the stack."""
    f = sheet.frame_rect(width, height)
    tb = sheet.title_block_rect(width, height)
    out: Dict[str, Rect] = {}
    revs = meta.get("revisions") or []
    if revs:
        h = table_height(revs, title=True)
        out["revisions"] = Rect(f.x1 - sheet.TB_WIDTH, f.y1 - h, f.x1, f.y1)
    y = top
    holes = (meta.get("hole_table") or {}).get("rows") or []
    if holes:
        h = table_height(holes, title=True)
        out["hole_table"] = Rect(tb.x0, y + GAP, tb.x1, y + GAP + h)
        y += GAP + h
    tol = (meta.get("tolerance_table") or {}).get("rows") or []
    if tol:
        h = tolerance_height(tol)
        out["tolerance_table"] = Rect(tb.x0, y + GAP, tb.x1, y + GAP + h)
        y += GAP + h
    status = str(meta.get("status") or "").strip()
    if status:
        w, h = stamp_size(status)
        if tb.x0 - GAP - w >= f.x0 + 3.0:
            out["status"] = Rect(tb.x0 - GAP - w, tb.y0 + 3.0, tb.x0 - GAP, tb.y0 + 3.0 + h)
        else:
            out["status_stack"] = Rect(tb.x1 - w, y + GAP, tb.x1, y + GAP + h)
    out["_top"] = Rect(tb.x0, y, tb.x1, y)
    return out


# ----------------------------------------------------------------------
# view labels
# ----------------------------------------------------------------------

LABEL_TEXT = 3.5
LABEL_SPACE = 7.0
LABELLED = ("front", "top", "right", "left", "bottom", "back", "iso")


def view_label(role: str, view_scale: float, sheet_scale: float) -> str:
    text = "ISOMETRIC VIEW" if role == "iso" else "%s VIEW" % role.upper()
    if abs(view_scale - sheet_scale) > 1e-9 * max(1.0, sheet_scale):
        text += " (%s)" % sheet.format_scale(view_scale)
    return text


# ----------------------------------------------------------------------
# notes from the part's fillets and chamfers
# ----------------------------------------------------------------------

EDGE_NOTE_PREFIXES = ("Fillets R", "Chamfers ", "Break sharp edges")


def edge_notes(fillets: Sequence[Dict[str, Any]], chamfers: Sequence[Dict[str, Any]]) -> List[str]:
    """'Fillets R2 unless otherwise specified.' for the most common fillet radius, the same for chamfers,
    and a note to break the other sharp edges when the part has no chamfers."""
    out = []
    if fillets:
        counts: Dict[float, int] = {}
        for f in fillets:
            counts[float(f["radius"])] = counts.get(float(f["radius"]), 0) + int(f.get("count", 1))
        radius = max(sorted(counts), key=lambda r: counts[r])
        out.append("Fillets R%s unless otherwise specified." % sheet.fmt_num(radius, 3))
    sizes: Dict[str, int] = {}
    for c in chamfers or []:
        size = c["size"]
        if isinstance(size, list):
            text = "%s × %s" % (sheet.fmt_num(size[0], 3), sheet.fmt_num(size[1], 3))
        else:
            text = "%s × 45°" % sheet.fmt_num(size, 3)
        sizes[text] = sizes.get(text, 0) + int(c.get("count", 1))
    if sizes:
        text = max(sorted(sizes), key=lambda t: sizes[t])
        out.append("Chamfers %s unless otherwise specified." % text)
    else:
        out.append("Break sharp edges 0.2 to 0.5 mm.")
    return out


def merge_notes(notes: Sequence[str], new: Sequence[str]) -> List[str]:
    """The notes with the edge notes replaced by ``new`` (the others kept, in order)."""
    kept = [n for n in notes if not str(n).startswith(EDGE_NOTE_PREFIXES)]
    return kept + list(new)


# ----------------------------------------------------------------------
# checking a drawing before release
# ----------------------------------------------------------------------

REQUIRED_FIELDS = (("drawing_number", "drawing number"), ("material", "material"), ("author", "drawn by"),
                   ("approved_by", "approved by"), ("general_tolerance", "general tolerance"))
RELEASED = ("approved", "released", "issued for manufacture")


def check_drawing(info: Dict[str, Any]) -> Dict[str, Any]:
    """Issues a reviewer would raise. ``info``: title_block (fields), dimensions (each may have 'problem'),
    layout_problems, missing_callouts (hole or thread callouts not on the sheet), status, revisions,
    views (count), assembly (bool), parts_list (bool)."""
    issues: List[str] = []
    tb = info.get("title_block") or {}
    for key, name in REQUIRED_FIELDS:
        if not str(tb.get(key, "") or "").strip():
            issues.append("the title block has no %s" % name)
    dims = info.get("dimensions") or []
    if not dims:
        issues.append("no dimensions: run add_dimensions")
    for d in dims:
        if d.get("problem"):
            issues.append("dimension %s: %s" % (d.get("name", "?"), d["problem"]))
    for p in info.get("layout_problems") or []:
        issues.append(p)
    for c in info.get("missing_callouts") or []:
        issues.append("%s is not called out" % c)
    if info.get("assembly") and not info.get("parts_list"):
        issues.append("an assembly drawing without a parts list")
    revs = info.get("revisions") or []
    if revs and str(tb.get("revision", "")).strip() != revs[-1]["rev"]:
        issues.append("the title block's revision (%s) is not the last in the revision table (%s)"
                      % (tb.get("revision") or "none", revs[-1]["rev"]))
    status = str(info.get("status") or "").strip()
    if status and status.lower() not in RELEASED:
        issues.append("status is %s" % status.upper())
    text = "ready to release" if not issues else "%d issue(s): %s" % (len(issues), "; ".join(issues[:6]))
    return {"ok": not issues, "issues": issues, "text": text}


# ----------------------------------------------------------------------
# the sheet's tables as CSV
# ----------------------------------------------------------------------


def tables_csv(meta: Dict[str, Any]) -> Tuple[str, List[str]]:
    """The parts list, hole table, revisions and tolerance table, each under a heading line; with the names
    of the tables written."""
    from .drawing_annotations import PARTS_COLUMNS

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    done = []

    def table(name: str, columns: Sequence[Tuple[str, str, float]], rows: Sequence[Dict[str, Any]]) -> None:
        if done:
            w.writerow([])
        w.writerow([name])
        w.writerow([t for _k, t, _w in columns])
        for r in rows:
            w.writerow([r.get(k, "") for k, _t, _w in columns])
        done.append(name)

    parts = (meta.get("parts_list") or {}).get("rows") or []
    if parts:
        table("Parts list", PARTS_COLUMNS, parts)
    holes = (meta.get("hole_table") or {}).get("rows") or []
    if holes:
        table("Hole table", HOLE_COLUMNS, holes)
    if meta.get("revisions"):
        table("Revisions", REV_COLUMNS, meta["revisions"])
    tol = meta.get("tolerance_table") or {}
    if tol.get("rows"):
        table(tol.get("title") or "General tolerances", (("range", "Size range", 1.0), ("value", "Deviation", 1.0)),
              tol["rows"])
    if not done:
        raise ToolError("the drawing has no tables to write (parts list, hole table, revisions, tolerances)")
    return buf.getvalue(), done


def status_text(value: Optional[str]) -> str:
    return " ".join(str(value or "").split())
