"""Geometry for 2D drawings: view directions, the projected edges and vertices of TechDraw views,
mapping model points into a view, the geometry a dimension measures, hole detection and hole
callouts, and waiting for TechDraw's (asynchronous) projections.

FreeCAD is only imported inside functions, so the pure helpers (callouts, hole grouping, DXF
parsing) are unit-tested with plain Python.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import time
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import drawing_breaks as brk
from . import drawing_sheet as sheet
from .fc import FreeCADContext, center_of, document_shape, global_placement
from .registry import ToolError


Vec = Tuple[float, float, float]
P2 = Tuple[float, float]
VIEW_ROLES = ["front", "top", "right", "left", "back", "bottom", "iso"]


# role: (TechDraw projection name, direction towards the viewer, x direction on the sheet)
ORTHO: Dict[str, Tuple[str, Vec, Vec]] = {
    "front": ("Front", (0.0, -1.0, 0.0), (1.0, 0.0, 0.0)),
    "back": ("Rear", (0.0, 1.0, 0.0), (-1.0, 0.0, 0.0)),
    "top": ("Top", (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
    "bottom": ("Bottom", (0.0, 0.0, -1.0), (1.0, 0.0, 0.0)),
    "right": ("Right", (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
    "left": ("Left", (-1.0, 0.0, 0.0), (0.0, -1.0, 0.0)),
}


ISO_AXES: Tuple[Vec, Vec] = ((1.0, -1.0, 1.0), (1.0, 1.0, 0.0))


def as_vec(v: Any) -> Vec:
    return (float(v[0]), float(v[1]), float(v[2])) if isinstance(v, (list, tuple)) else (float(v.x), float(v.y),
                                                                                          float(v.z))


def dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def normalized(a: Vec) -> Vec:
    n = math.sqrt(dot(a, a))
    if n < 1e-12:
        raise ToolError("a direction vector must not be zero")
    return (a[0] / n, a[1] / n, a[2] / n)


def sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def scaled(a: Vec, k: float) -> Vec:
    return (a[0] * k, a[1] * k, a[2] * k)


def added(a: Vec, b: Vec) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def view_axes(direction: Vec, xdir: Vec) -> Tuple[Vec, Vec, Vec]:
    """(x, y, d) of a view: d points towards the viewer, x right and y up on the sheet."""
    d = normalized(direction)
    x = sub(xdir, scaled(d, dot(xdir, d)))
    x = normalized(x)
    return x, cross(d, x), d


def canonical_axis(a: Vec) -> Vec:
    """Direction with a stable sign (first clearly non-zero component positive)."""
    a = normalized(a)
    for c in a:
        if abs(c) > 1e-6:
            return a if c > 0 else (-a[0], -a[1], -a[2])
    return a


def axis_name(a: Vec) -> str:
    c = canonical_axis(a)
    for name, v in (("X", (1.0, 0.0, 0.0)), ("Y", (0.0, 1.0, 0.0)), ("Z", (0.0, 0.0, 1.0))):
        if abs(dot(c, v)) > 1 - 1e-6:
            return name
    return "[%s]" % ", ".join(sheet.fmt_num(x, 3) for x in c)


def hole_callout(count: int, diameter: Optional[float] = None, thread: Optional[str] = None, through: bool = False,
                 depth: Optional[float] = None, head: Optional[Dict[str, Any]] = None,
                 thread_depth: Optional[float] = None, inch: bool = False, tolerance: Optional[str] = None) -> str:
    """ISO 15786 / ASME Y14.5 style hole note, e.g. '4× Ø3.4 THRU ⌴ Ø6.5 ↧3.3' or '2× M5 ↧10'; with an ISO 286
    ``tolerance`` class 'Ø10 H7 ↧15'.

    Tapped holes show the thread and its depth (``thread_depth`` if given, else the hole depth).
    With ``inch`` (inch screws) the values are printed in decimal inches the ASME way, and a blind
    tapped hole names its tap drill too: 'Ø.201 ↧.50, 1/4-20 UNC-2B ↧.38'. Values are given in mm.
    """
    if inch:
        text = _inch_hole_callout(count, diameter, thread, through, depth, head, thread_depth)
        if tolerance and not thread:
            d = "Ø" + _inch_dia_text(diameter or 0.0)
            text = text.replace(d, "%s %s" % (d, tolerance), 1)
        return text
    parts = []
    if count > 1:
        parts.append("%d×" % count)
    parts.append(thread if thread else "Ø" + sheet.fmt_num(diameter or 0.0) + (" " + tolerance if tolerance else ""))
    if through:
        parts.append("THRU")
    elif thread and thread_depth:
        parts.append("↧" + sheet.fmt_num(thread_depth))
    elif depth:
        parts.append("↧" + sheet.fmt_num(depth))
    if head:
        if head.get("kind") == "counterbore":
            parts.append("⌴ Ø%s ↧%s" % (sheet.fmt_num(head["diameter"]), sheet.fmt_num(head.get("depth") or 0.0)))
        elif head.get("kind") == "spotface":  # ASME Y14.5: the counterbore symbol with SF
            parts.append("⌴SF Ø%s ↧%s" % (sheet.fmt_num(head["diameter"]), sheet.fmt_num(head.get("depth") or 0.0)))
        elif head.get("kind") == "countersink":
            parts.append("⌵ Ø%s × %s°" % (sheet.fmt_num(head["diameter"]), sheet.fmt_num(head.get("angle") or 90.0, 1)))
    return " ".join(parts)


def _inch_dia_text(mm: float) -> str:
    from .units import fmt_inch, to_inch

    return fmt_inch(to_inch(mm), 3)


def _inch_hole_callout(count: int, diameter: Optional[float], thread: Optional[str], through: bool,
                       depth: Optional[float], head: Optional[Dict[str, Any]], thread_depth: Optional[float]) -> str:
    from .units import fmt_inch, fmt_inch_auto, to_inch

    def dia(mm: float) -> str:
        return "Ø" + fmt_inch(to_inch(mm), 3)

    def deep(mm: float) -> str:
        return "↧" + fmt_inch_auto(to_inch(mm), 2)

    parts = []
    if count > 1:
        parts.append("%d×" % count)
    if thread:
        if through:
            parts.append("%s THRU" % thread)
        else:
            drill = dia(diameter or 0.0) + (" " + deep(depth) if depth else "")
            parts.append("%s, %s" % (drill, thread) + (" " + deep(thread_depth or depth) if (thread_depth or depth) else ""))
    else:
        parts.append(dia(diameter or 0.0))
        if through:
            parts.append("THRU")
        elif depth:
            parts.append(deep(depth))
    if head:
        if head.get("kind") == "counterbore":
            parts.append("⌴ %s %s" % (dia(head["diameter"]), deep(head.get("depth") or 0.0)))
        elif head.get("kind") == "spotface":
            parts.append("⌴SF %s %s" % (dia(head["diameter"]), deep(head.get("depth") or 0.0)))
        elif head.get("kind") == "countersink":
            parts.append("⌵ %s × %s°" % (dia(head["diameter"]), sheet.fmt_num(head.get("angle") or 82.0, 1)))
    return " ".join(parts)


def hole_key(h: Dict[str, Any]) -> str:
    """Holes with the same key are one group (one callout)."""
    head = h.get("head") or {}
    parts = [axis_name(h["axis"]), sheet.fmt_num(h["diameter"], 3), h.get("thread") or "",
             "thru" if h.get("through") else "d" + sheet.fmt_num(h.get("depth") or 0.0, 2)]
    if h.get("thread_depth"):
        parts.append("t" + sheet.fmt_num(h["thread_depth"], 2))
    if h.get("inch"):
        parts.append("in")
    if head:
        parts.append("%s%s/%s" % (head.get("kind", "")[:2], sheet.fmt_num(head.get("diameter", 0.0), 3),
                                  sheet.fmt_num(head.get("depth") or head.get("angle") or 0.0, 2)))
    return "|".join(parts)


def group_holes(holes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Group holes by direction, size, depth and head; biggest groups first."""
    groups: Dict[str, Dict[str, Any]] = {}
    for h in holes:
        key = hole_key(h)
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"key": key, "members": [], "axis": canonical_axis(h["axis"]), "diameter": h["diameter"],
                               "thread": h.get("thread"), "through": bool(h.get("through")), "depth": h.get("depth"),
                               "head": h.get("head"), "thread_depth": h.get("thread_depth"),
                               "inch": bool(h.get("inch"))}
        g["members"].append(h)
    out = sorted(groups.values(), key=lambda g: (-len(g["members"]), -g["diameter"]))
    for g in out:
        g["callout"] = hole_callout(len(g["members"]), g["diameter"], g["thread"], g["through"], g["depth"], g["head"],
                                    g["thread_depth"], g["inch"])
    return out


def thread_label(size: str, thread_type: str = "") -> str:
    """'M5x0.8' (ISO coarse) -> 'M5'; fine threads keep the pitch: 'M8x1' -> 'M8×1'."""
    s = str(size or "").strip()
    if not s or s.lower() == "none":
        return ""
    if thread_type in ("UNC", "UNF", "UNEF"):
        from .standards import from_freecad_thread

        return from_freecad_thread(thread_type, s) or s
    m = re.match(r"^(M[\d.]+)\s*[x×]\s*([\d.]+)$", s)
    if m:
        from .standards import METRIC_COARSE

        coarse = METRIC_COARSE.get(m.group(1))
        if thread_type == "ISOMetricProfile" or (thread_type == "" and (
                coarse is None or abs(coarse[1] - float(m.group(2))) < 1e-9)):
            return m.group(1)
        return "%s×%g" % (m.group(1), float(m.group(2)))  # a fine pitch is written: 'M8x1' -> 'M8×1'
    return s


def parse_copilot_holes(text: Any) -> List[Dict[str, Any]]:
    """``CopilotHoles`` design intent: the hole tool's JSON object (a list of them is accepted too).

    Entries without positions are skipped.
    """
    try:
        data = json.loads(text) if isinstance(text, str) else text
    except ValueError:
        return []
    if isinstance(data, dict):
        data = data.get("holes") or [data]
    out = []
    for entry in data if isinstance(data, list) else []:
        if not isinstance(entry, dict):
            continue
        positions = entry.get("positions") or ([entry["position"]] if entry.get("position") else [])
        pts = [tuple(float(c) for c in p[:3]) for p in positions if isinstance(p, (list, tuple)) and len(p) >= 3]
        if pts:
            out.append(dict(entry, positions=pts))
    return out


def dxf_entity_counts(text: str) -> Dict[str, int]:
    """Entity types in a DXF file's ENTITIES section, e.g. {'LINE': 24, 'ARC': 4, 'DIMENSION': 3}."""
    lines = text.splitlines()
    counts: Counter = Counter()
    in_entities = False
    for i in range(0, len(lines) - 1, 2):  # group code / value pairs
        code, value = lines[i].strip(), lines[i + 1].strip()
        if code == "2" and value == "ENTITIES":
            in_entities = True
        elif code == "0" and in_entities:
            if value == "ENDSEC":
                break
            counts[value] += 1
    return dict(counts)


def techdraw():
    try:
        import TechDraw  # type: ignore
    except ImportError:
        raise ToolError("the TechDraw workbench is not available in this FreeCAD")
    return TechDraw


def qtcore():
    try:
        from PySide import QtCore  # type: ignore  # FreeCAD's own Qt shim
    except ImportError:
        return None
    return QtCore


_QT_APP: List[Any] = []  # keeps a headless QCoreApplication alive


def pump_events(QtCore: Any) -> None:
    if QtCore is None or QtCore.QCoreApplication.instance() is None:
        return
    flag = getattr(QtCore.QEventLoop, "ExcludeUserInputEvents", None)
    if flag is None:  # PySide6 scoped enums
        flag = QtCore.QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents
    try:
        QtCore.QCoreApplication.processEvents(flag)
    except TypeError:  # pragma: no cover
        QtCore.QCoreApplication.processEvents()


BACKGROUND_WAIT = 30.0  # seconds; the pool is FreeCAD's, and may be busy with work that is not TechDraw's


def finish_background(QtCore: Any, timeout: float = BACKGROUND_WAIT) -> None:
    """Take over what TechDraw computes in the background, waiting for what is still running.

    Where Qt runs, TechDraw projects a view in a thread of Qt's global pool and takes the result over when
    the event loop delivers the thread's end. It then finds the view's faces in a second thread, and only
    when that one has ended too does it measure the view's dimensions again. Without this wait a tool can
    read new edges next to dimensions that still show the values of the model before the change.
    """
    if QtCore is None or QtCore.QCoreApplication.instance() is None:
        return
    try:
        pool = QtCore.QThreadPool.globalInstance()
    except Exception:  # pragma: no cover - a Qt binding without the pool
        pump_events(QtCore)
        return
    end = time.time() + max(0.0, timeout)
    quiet = 0
    while quiet < 2:  # twice: a result taken over may have started (and ended) the next thread
        pump_events(QtCore)
        if not pool.activeThreadCount():
            quiet += 1
            continue
        quiet = 0
        if time.time() >= end:
            return
        try:
            pool.waitForDone(10)
        except Exception:  # pragma: no cover
            time.sleep(0.01)


def _has_geometry(view: Any) -> bool:
    try:
        return bool(view.getVisibleEdges())
    except Exception:
        return False


def _geometry_signature(view: Any) -> Tuple[float, ...]:
    """(edge count, xmin, xmax, ymin, ymax) of the visible edges as drawn (scaled), or ()."""
    try:
        edges = view.getVisibleEdges()
        bb = None
        for e in edges:
            bb = e.BoundBox if bb is None else bb.united(e.BoundBox)
        if bb is None:
            return ()
        return (float(len(edges)), round(bb.XMin, 4), round(bb.XMax, 4), round(bb.YMin, 4), round(bb.YMax, 4))
    except Exception:
        return ()


def model_signature(shape: Any) -> str:
    """Changes when the shape does, also when only something inside it moves (a hole, say): from the
    numbers of faces and edges, the bounding box, the area and every vertex position."""
    h = hashlib.sha1()
    for v in shape.Vertexes:
        h.update(struct.pack("<3d", round(v.X, 6) + 0.0, round(v.Y, 6) + 0.0, round(v.Z, 6) + 0.0))
    bb = shape.BoundBox
    box = [round(c, 6) + 0.0 for c in (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)]
    h.update(repr((len(shape.Faces), len(shape.Edges), round(shape.Area, 4), box)).encode("ascii"))
    return h.hexdigest()[:16]


def _view_shape(ctx: FreeCADContext, view: Any, shapes: Optional[Dict[Any, Any]] = None) -> Any:
    """The shape a view projects; ``shapes`` keeps it for the other views of the same objects."""
    key = tuple(o.Name for o in view.Source)
    if shapes is None or key not in shapes:
        shape = source_shape(ctx, list(view.Source))
        if shapes is None:
            return shape
        shapes[key] = shape
    return shapes[key]


def _expected_size(ctx: FreeCADContext, view: Any, shapes: Optional[Dict[Any, Any]] = None) -> Optional[P2]:
    """The size (model mm) the view should have, from its source shape; None if it cannot be predicted
    (a detail view shows only what lies inside its circle)."""
    if view.TypeId == "TechDraw::DrawViewDetail":
        return None
    try:
        shape = _view_shape(ctx, view, shapes)
        if view.TypeId == "TechDraw::DrawViewSection":
            shape = kept_piece(ctx, shape, as_vec(view.SectionOrigin), normalized(as_vec(view.SectionNormal)))
        x0, x1, y0, y1 = projected_bounds(ctx, shape, view_axes(as_vec(view.Direction), as_vec(view.XDirection)))
        return (x1 - x0, y1 - y0)
    except Exception:
        return None


_SETTLED: Dict[Tuple[str, str], Tuple[Any, ...]] = {}
_PROJECTED: Dict[Tuple[Any, Any], Tuple[Any, ...]] = {}  # what each view showed when settle last left it


def _view_key(view: Any) -> Tuple[Any, Any]:
    doc = view.Document
    return (getattr(doc, "Uid", None) or doc.Name, getattr(view, "ID", None) or view.Name)


def _projected_from(ctx: FreeCADContext, view: Any, shapes: Dict[Any, Any],
                    signatures: Dict[Any, str]) -> Optional[Tuple[Any, ...]]:
    """What a view's projection depends on in the model: the shape of its objects, where it looks from
    and, for a section or a detail, what it cuts out. None if it cannot be told."""
    try:
        key = tuple(o.Name for o in view.Source)
        if key not in signatures:
            signatures[key] = model_signature(_view_shape(ctx, view, shapes))
        out: Tuple[Any, ...] = (signatures[key],) + tuple(round(c, 9) for c in as_vec(view.Direction)) \
            + tuple(round(c, 9) for c in as_vec(view.XDirection))
        if view.TypeId == "TechDraw::DrawViewSection":
            out += tuple(round(c, 6) for c in as_vec(view.SectionOrigin) + as_vec(view.SectionNormal))
        elif view.TypeId == "TechDraw::DrawViewDetail":
            out += tuple(round(c, 6) for c in as_vec(view.AnchorPoint)) + (round(as_float(view.Radius), 6),)
        return out
    except Exception:
        return None


def _detail_inputs(view: Any) -> Optional[Tuple[Any, ...]]:
    """What a detail view's projection depends on (its size cannot be predicted from the model), with
    its current edges; None for other views."""
    if view.TypeId != "TechDraw::DrawViewDetail":
        return None
    try:
        base = view.BaseView
        sources = []
        for o in list(getattr(base, "Source", None) or []) + list(view.Source or []):
            shape = getattr(o, "Shape", None)
            sources.append((o.Name, shape.hashCode() if shape is not None else 0))
        return (as_float(view.Scale), tuple(round(c, 6) for c in as_vec(view.AnchorPoint)),
                round(as_float(view.Radius), 6), base.Name, round(as_float(base.Scale), 9),
                tuple(as_vec(base.Direction)), tuple(as_vec(base.XDirection)), tuple(sources),
                _geometry_signature(view))
    except Exception:
        return None


def settle(ctx: FreeCADContext, views: Iterable[Any], timeout: float = 120.0) -> None:
    """Wait until TechDraw has projected ``views`` for their current model and scale.

    FreeCAD 1.0 (and the GUI) run the hidden-line removal in a Qt thread and hand the result back
    through the Qt event loop; until then a view keeps its old edges (rescaled to the new scale). A
    headless FreeCAD has no event loop, so one is created here and pumped. A view counts as done when
    its drawn size matches the size predicted from the model, or, if that cannot be predicted, once
    its edges have not changed for a second. A detail view whose inputs and edges are those it had
    when it last settled is done at once.

    A view that is waiting for a result to be handed back does nothing when it is recomputed. Between
    two tool calls nothing pumps the event loop of a headless FreeCAD, so after a second change of the
    model (or a second recompute inside one tool) the view would end up showing the model as it was
    after the first, and stay "up to date" like that. Views whose model is not the one they showed when
    they last settled are therefore projected again here, once the pending results are in.
    """
    views = list(views)
    if not views:
        return
    doc = ctx.active_doc()
    QtCore = qtcore()
    if QtCore is not None and QtCore.QCoreApplication.instance() is None and not all(_has_geometry(v) for v in views):
        _QT_APP.append(QtCore.QCoreApplication([]))
        for v in views:
            v.touch()
        doc.recompute()
    start = time.time()
    shapes: Dict[Any, Any] = {}
    shown: Dict[str, Optional[Tuple[Any, ...]]] = {}
    # TechDraw works in the background where a Qt application runs (FreeCAD 1.0: any; later: the GUI's)
    background = QtCore is not None and QtCore.QCoreApplication.instance() is not None
    if background:
        finish_background(QtCore, min(timeout, BACKGROUND_WAIT))
        signatures: Dict[Any, str] = {}
        shown = {v.Name: _projected_from(ctx, v, shapes, signatures) for v in views}
        behind = [v for v in views if shown[v.Name] is not None
                  and _PROJECTED.get(_view_key(v)) not in (None, shown[v.Name])]
        if behind:
            for v in behind:
                v.touch()
            doc.recompute()
    expected = {v.Name: _expected_size(ctx, v, shapes) for v in views}
    seen: Dict[str, Tuple[float, ...]] = {}
    since: Dict[str, float] = {}
    while True:
        pump_events(QtCore)
        now = time.time()
        waiting = []
        for v in views:
            sig = _geometry_signature(v)
            if sig != seen.get(v.Name):
                seen[v.Name], since[v.Name] = sig, now
            if not sig:
                waiting.append(v)
                continue
            exp, scale = expected[v.Name], view_scale(v)
            if exp is None:
                key = _detail_inputs(v)
                if key is not None and _SETTLED.get((v.Document.Name, v.Name)) == key:
                    continue
            if exp is not None:
                tol = 0.005 * max(exp) * scale + 0.05
                if abs(sig[2] - sig[1] - exp[0] * scale) < tol and abs(sig[4] - sig[3] - exp[1] * scale) < tol:
                    continue
            if now - start > 2.0 and now - since[v.Name] > 1.0:
                continue  # stable, though not the size we predicted (e.g. a rotated view)
            waiting.append(v)
        if not waiting:
            if background:
                # a view of the right size may still be the old one (a hole moved inside the outline), and
                # its dimensions are measured only after its faces are found: wait for both
                finish_background(QtCore, min(timeout - (time.time() - start), BACKGROUND_WAIT))
                for v in views:
                    if shown.get(v.Name) is not None:
                        _PROJECTED[_view_key(v)] = shown[v.Name]  # type: ignore[assignment]
            for v in views:
                key = _detail_inputs(v)
                if key is not None:
                    _SETTLED[(v.Document.Name, v.Name)] = key
            return
        if now - start > timeout:
            names = ", ".join(v.Label for v in waiting)
            raise ToolError("TechDraw did not finish projecting %s within %d s. The model may be too complex, or "
                            "the view shows nothing (check its direction and source)." % (names, timeout))
        time.sleep(0.01)


def has_hidden_edges(view: Any) -> bool:
    try:
        return bool(view.getHiddenEdges())
    except AttributeError:  # a TechDraw without getHiddenEdges: the hidden edges follow the visible ones
        pass
    except Exception:
        return False
    try:
        view.getEdgeByIndex(len(view.getVisibleEdges()))
        return True
    except Exception:
        return False


def project_with_hidden_lines(ctx: FreeCADContext, views: Iterable[Any], wanted: bool, timeout: float) -> List[Any]:
    """Project again those of ``views`` whose edges do not match their hidden-line setting; returns them.

    A projection group projects a view as soon as it is added, and where Qt runs (the GUI) it does so
    in a thread. That projection reads ``HardHidden`` when it is nearly done, which on a busy computer
    can be before the caller has set it, and a recompute is skipped while a projection runs: the view
    would then keep edges without hidden lines (or with them, against the setting). ``settle`` cannot
    see this, because the visible edges are the same. Call this after ``settle``.

    A view that has no hidden edges at all (a flat shape, a sphere) is projected a second time for
    nothing; the wait for it ends after ``timeout`` seconds.
    """
    stale = [v for v in views if has_hidden_edges(v) != wanted]
    if not stale:
        return []
    for v in stale:
        v.touch()
    ctx.active_doc().recompute()
    QtCore = qtcore()
    end = time.time() + timeout
    while True:
        pump_events(QtCore)
        if all(has_hidden_edges(v) == wanted for v in stale) or time.time() >= end:
            return stale
        time.sleep(0.01)


def set_enum(obj: Any, prop: str, wanted: str) -> bool:
    """Set an enumeration by case-insensitive match (values are spelled differently across versions)."""
    try:
        values = obj.getEnumerationsOfProperty(prop) or []
    except Exception:
        values = []
    for v in values:
        if v.lower() == wanted.lower():
            setattr(obj, prop, v)
            return True
    try:
        setattr(obj, prop, wanted)
        return True
    except Exception:
        return False


def add_string_property(obj: Any, name: str, value: str, doc: str = "") -> None:
    if name not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", name, "Copilot", doc)
        try:
            obj.setEditorMode(name, 2)  # hidden in the property editor
        except Exception:
            pass
    setattr(obj, name, value)


def as_float(q: Any) -> float:
    try:
        return float(q)
    except TypeError:
        return float(q.Value)


def source_shape(ctx: FreeCADContext, objs: Sequence[Any]):
    """The objects' shapes in document coordinates (links and parts in assemblies included), as one shape."""
    import Part  # type: ignore

    shapes = []
    for o in objs:
        try:
            s = document_shape(o)
        except Exception:
            try:
                s = Part.getShape(o)
            except Exception:
                continue
        if s is not None and not s.isNull():
            shapes.append(s)
    if not shapes:
        raise ToolError("the drawing's objects have no shape")
    return shapes[0] if len(shapes) == 1 else Part.makeCompound(shapes)


def projected_bounds(ctx: FreeCADContext, shape: Any, axes: Tuple[Vec, Vec, Vec]) -> Tuple[float, float, float, float]:
    """(xmin, xmax, ymin, ymax) of the shape seen along a view (model mm, unscaled)."""
    x, y, d = axes
    m = ctx.App.Matrix(x[0], x[1], x[2], 0, y[0], y[1], y[2], 0, d[0], d[1], d[2], 0, 0, 0, 0, 1)
    rotated = shape.transformed(m)
    try:
        bb = rotated.optimalBoundingBox()
    except Exception:  # pragma: no cover - older FreeCAD
        bb = rotated.BoundBox
    return bb.XMin, bb.XMax, bb.YMin, bb.YMax


def kept_piece(ctx: FreeCADContext, shape: Any, origin: Vec, normal: Vec):
    """What a section view shows: the part behind the cutting plane (the side opposite the normal)."""
    import Part  # type: ignore

    App = ctx.App
    size = shape.BoundBox.DiagonalLength * 2.0 + 10.0
    rot = App.Rotation(App.Vector(0, 0, 1), App.Vector(*normal))
    box = Part.makeBox(size, size, size)
    corner = rot.multVec(App.Vector(-size / 2.0, -size / 2.0, -size))
    box.Placement = App.Placement(App.Vector(*origin).add(corner), rot)
    return shape.common(box)


class ViewGeom:
    """A view's projected edges and vertices (model mm, relative to the view centre, Y up)."""

    def __init__(self, view: Any) -> None:
        self.view = view
        self.edges: List[Any] = []
        self.vertices: List[P2] = []
        for i in range(200000):
            try:
                self.edges.append(view.getEdgeByIndex(i))
            except Exception:
                break
        for i in range(200000):
            try:
                v = view.getVertexByIndex(i)
            except Exception:
                break
            p = getattr(v, "Point", v)
            self.vertices.append((float(p.x), float(p.y)))
        try:
            self.n_visible = len(view.getVisibleEdges())
        except Exception:
            self.n_visible = len(self.edges)
        xs: List[float] = []
        ys: List[float] = []
        for e in self.edges:
            for p in edge_points(e):
                xs.append(p[0])
                ys.append(p[1])
        if xs:
            self.bounds = (min(xs), max(xs), min(ys), max(ys))
        else:
            self.bounds = (0.0, 0.0, 0.0, 0.0)

    @property
    def size(self) -> P2:
        return (self.bounds[1] - self.bounds[0], self.bounds[3] - self.bounds[2])

    def visible(self, index: int) -> bool:
        return index < self.n_visible

    def element(self, name: str) -> Tuple[str, Any]:
        """'Edge3' -> ('edge', Part.Edge), 'Vertex2' -> ('vertex', (x, y))."""
        m = re.match(r"^(Edge|Vertex)(\d+)$", name or "")
        if not m:
            raise ToolError("bad reference %r: use view edge or vertex names such as Edge3 or Vertex5 "
                            "(see get_drawing_info)" % name)
        i = int(m.group(2))
        items = self.edges if m.group(1) == "Edge" else self.vertices
        if i >= len(items):
            raise ToolError("%s has only %d %s (Edge0 ... ); see get_drawing_info"
                            % (self.view.Label, len(items), "edges" if m.group(1) == "Edge" else "vertices"))
        return ("edge", items[i]) if m.group(1) == "Edge" else ("vertex", items[i])

    def _grid(self, kind: str, tol: float) -> Dict[Tuple[int, int], List[int]]:
        """Indices of the circles (kind 'circle') or vertices by grid cell of size ``tol``, built once, so
        that looking up the circle or vertex at a point does not scan every edge (models with many holes)."""
        grids = self.__dict__.setdefault("_grids", {})
        grid = grids.get((kind, tol))
        if grid is None:
            grid = grids[(kind, tol)] = {}
            if kind == "circle":
                points = [(i, c) for i, (c, _r) in self.circles().items()]
            else:
                points = list(enumerate(self.vertices))
            for i, p in points:
                grid.setdefault((int(math.floor(p[0] / tol)), int(math.floor(p[1] / tol))), []).append(i)
        return grid

    def circles(self) -> Dict[int, Tuple[P2, float]]:
        """{edge index: (centre, radius)} of the full circles."""
        if "_circles" not in self.__dict__:
            self._circles: Dict[int, Tuple[P2, float]] = {}
            for i, e in enumerate(self.edges):
                info = edge_info(e)
                if info["kind"] == "circle":
                    self._circles[i] = (info["center"], info["radius"])
        return self._circles

    def _near(self, kind: str, p: P2, tol: float) -> List[int]:
        grid = self._grid(kind, tol)
        cx, cy = int(math.floor(p[0] / tol)), int(math.floor(p[1] / tol))
        return sorted(i for dx in (-1, 0, 1) for dy in (-1, 0, 1) for i in grid.get((cx + dx, cy + dy), ()))

    def find_circle(self, center: P2, radius: float, tol: float = 0.02) -> Optional[int]:
        best = None
        for i in self._near("circle", center, tol):
            c, r = self.circles()[i]
            if abs(r - radius) > tol or math.hypot(c[0] - center[0], c[1] - center[1]) > tol:
                continue
            if self.visible(i):
                return i
            best = i if best is None else best
        return best

    def find_vertex(self, p: P2, tol: float = 0.02) -> Optional[int]:
        for i in self._near("vertex", p, tol):
            q = self.vertices[i]
            if abs(q[0] - p[0]) <= tol and abs(q[1] - p[1]) <= tol:
                return i
        return None


def edge_info(e: Any) -> Dict[str, Any]:
    """Compact description of a projected edge."""
    kind = type(e.Curve).__name__
    if kind in ("Line", "LineSegment") and len(e.Vertexes) == 2:
        p, q = e.Vertexes[0].Point, e.Vertexes[-1].Point
        return {"kind": "line", "start": (p.x, p.y), "end": (q.x, q.y), "length": e.Length}
    if kind == "Circle":
        c = center_of(e.Curve)
        closed = len(e.Vertexes) == 1 or e.isClosed()
        info: Dict[str, Any] = {"kind": "circle" if closed else "arc", "center": (c.x, c.y), "radius": e.Curve.Radius}
        if not closed:
            p, q = e.Vertexes[0].Point, e.Vertexes[-1].Point
            info.update(start=(p.x, p.y), end=(q.x, q.y))
        return info
    return {"kind": "curve", "curve": kind, "length": e.Length}


def edge_points(e: Any) -> List[P2]:
    kind = type(e.Curve).__name__
    if kind in ("Line", "LineSegment"):
        return [(v.Point.x, v.Point.y) for v in e.Vertexes]
    try:
        return [(p.x, p.y) for p in e.discretize(Deflection=0.005)]
    except Exception:
        return [(v.Point.x, v.Point.y) for v in e.Vertexes]


class Projector:
    """Maps 3D model points into a view's 2D coordinates (model mm, relative to the view centre)."""

    def __init__(self, ctx: FreeCADContext, view: Any, geom: ViewGeom, shape: Any) -> None:
        self.axes = view_axes(as_vec(view.Direction), as_vec(view.XDirection))
        xmin, xmax, ymin, ymax = projected_bounds(ctx, shape, self.axes)
        gx0, gx1, gy0, gy1 = geom.bounds
        # TechDraw centres a view on its projected bounding box: align the two boxes
        self.offset = ((xmin + xmax) / 2.0 - (gx0 + gx1) / 2.0, (ymin + ymax) / 2.0 - (gy0 + gy1) / 2.0)

    def __call__(self, p: Vec) -> P2:
        x, y, _ = self.axes
        return (dot(p, x) - self.offset[0], dot(p, y) - self.offset[1])

    def direction(self, v: Vec) -> P2:
        x, y, _ = self.axes
        return (dot(v, x), dot(v, y))

    def along(self, axis: Vec) -> bool:
        """True if ``axis`` points along the view direction (seen end-on)."""
        return abs(abs(dot(normalized(axis), self.axes[2])) - 1.0) < 1e-6


def is_circle(edge: Any) -> bool:
    """Whether an edge lies on a circle. A degenerated edge (the apex of a cone, the poles of a sphere)
    has no curve at all, and FreeCAD raises when asked for it."""
    try:
        return type(edge.Curve).__name__ == "Circle"
    except Exception:
        return False


def find_holes(shape: Any) -> List[Dict[str, Any]]:
    """Cylindrical holes of a solid: axis, diameter, through or depth, counterbore / countersink head,
    and 'face', the number of its (first) cylindrical face among the solid's faces."""
    groups: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    for index, face in enumerate(shape.Faces):
        surf = face.Surface
        if type(surf).__name__ != "Cylinder":
            continue
        axis = canonical_axis(as_vec(surf.Axis))
        c = as_vec(center_of(surf))
        u0, u1, v0, v1 = face.ParameterRange
        um, vm = (u0 + u1) / 2.0, (v0 + v1) / 2.0
        p = as_vec(face.valueAt(um, vm))
        n = as_vec(face.normalAt(um, vm))
        rel = sub(p, c)
        radial = sub(rel, scaled(axis, dot(rel, axis)))
        if dot(n, radial) >= 0:  # material inside the cylinder: a boss, not a hole
            continue
        foot = sub(c, scaled(axis, dot(c, axis)))
        key = tuple(round(x, 4) for x in axis) + tuple(round(x, 3) for x in foot) + (round(surf.Radius, 4),)
        g = groups.setdefault(key, {"axis": axis, "foot": foot, "radius": surf.Radius, "faces": [], "span": 0.0,
                                    "face": index})
        g["faces"].append(face)
        g["span"] += abs(u1 - u0)
    cylinders = []
    for g in groups.values():
        if g["span"] < 2 * math.pi - 1e-3:  # a partial cylinder (slot end, concave fillet)
            continue
        ts = [dot(sub(as_vec(v.Point), g["foot"]), g["axis"]) for f in g["faces"] for v in f.Vertexes]
        g["t0"], g["t1"] = min(ts), max(ts)
        cylinders.append(g)

    def on_axis(g: Dict[str, Any], other: Dict[str, Any]) -> bool:
        if abs(abs(dot(g["axis"], other["axis"])) - 1) > 1e-6:
            return False
        d = sub(other["foot"], g["foot"])
        return math.sqrt(max(0.0, dot(d, d) - dot(d, g["axis"]) ** 2)) < 1e-3

    # the faces around each circular edge and each face's vertices, looked up once: a plate with many
    # holes has faces with thousands of vertices, met again at every hole
    circle_faces: Dict[int, List[Tuple[Any, Any]]] = {}
    for f in shape.Faces:
        for e in f.Edges:
            if is_circle(e):
                circle_faces.setdefault(e.hashCode(), []).append((e, f))
    face_data: Dict[int, List[Tuple[Any, Any, List[Vec]]]] = {}

    def faces_of(e: Any) -> List[Any]:
        out: List[Any] = []
        for e2, f in circle_faces.get(e.hashCode(), []):
            if e2.isSame(e) and not any(f.isSame(o) for o in out):
                out.append(f)
        return out

    def data_of(f: Any) -> Tuple[Any, List[Vec]]:
        """(surface, vertex points) of a face."""
        bucket = face_data.setdefault(f.hashCode(), [])
        for f2, surf, pts in bucket:
            if f2.isSame(f):
                return surf, pts
        surf, pts = f.Surface, [as_vec(v.Point) for v in f.Vertexes]
        bucket.append((f, surf, pts))
        return surf, pts

    def ring(g: Dict[str, Any], pts: List[Vec]) -> Tuple[bool, Optional[float]]:
        """(all points within the hole radius, the radius of the points outside it if they are all on one
        circle around the axis)."""
        lo = hi = None
        for p in pts:
            d = _dist_to_axis(p, g)
            if d > g["radius"] + 1e-4:
                lo, hi = (d, d) if lo is None else (min(lo, d), max(hi, d))
                if hi - lo >= 1e-4:
                    return False, None
        return lo is None, hi

    def end(g: Dict[str, Any], t_end: float) -> Dict[str, Any]:
        """What closes this end of the hole: open (maybe with a head) or a bottom."""
        own = g["faces"]
        edges = [e for f in own for e in f.Edges if is_circle(e)
                 and abs(e.Curve.Radius - g["radius"]) < 1e-4
                 and abs(dot(sub(as_vec(e.Vertexes[0].Point), g["foot"]), g["axis"]) - t_end) < 1e-4]
        result: Dict[str, Any] = {"open": True}
        for e in edges:
            for nf in faces_of(e):
                if any(nf.isSame(f) for f in own):
                    continue
                surf, pts = data_of(nf)
                kind = type(surf).__name__
                if kind == "Plane":
                    inside, outer = ring(g, pts)
                    if inside:
                        return {"open": False}  # flat bottom
                    if outer is not None:  # annular step: a counterbore?
                        for other in cylinders:
                            if other is not g and on_axis(g, other) and abs(other["radius"] - outer) < 1e-4:
                                ends = (other["t0"], other["t1"])
                                if min(abs(t - t_end) for t in ends) < 1e-4:
                                    result["head"] = {"kind": "counterbore", "diameter": 2 * other["radius"],
                                                      "depth": other["t1"] - other["t0"], "cylinder": other}
                if kind == "Cone":
                    rmax = max(_dist_to_axis(p, g) for p in pts)
                    if rmax <= g["radius"] + 1e-4:
                        return {"open": False}  # drill point
                    angle = math.degrees(surf.SemiAngle) * 2.0
                    result["head"] = {"kind": "countersink", "diameter": 2 * rmax, "angle": abs(angle)}
        return result

    holes = []
    consumed = set()
    ends = {}
    for g in cylinders:
        ends[id(g)] = (end(g, g["t0"]), end(g, g["t1"]))
        for e in ends[id(g)]:
            head = e.get("head")
            if head and head["kind"] == "counterbore":
                consumed.add(id(head["cylinder"]))
    for g in cylinders:
        if id(g) in consumed:
            continue
        e0, e1 = ends[id(g)]
        if not e0["open"] and not e1["open"]:
            continue  # closed both ends: not a hole (an internal void)
        through = e0["open"] and e1["open"]
        # the hole starts at its open end (for through holes: the end with a head, else the upper one)
        start_t = g["t1"]
        if not e1["open"] or (through and e0.get("head") and not e1.get("head")):
            start_t = g["t0"]
        start_end = e0 if start_t == g["t0"] else e1
        head = start_end.get("head") or (e1.get("head") or e0.get("head") if through else None)
        if head:
            head = {k: v for k, v in head.items() if k != "cylinder"}
        into = g["axis"] if start_t == g["t0"] else scaled(g["axis"], -1.0)
        holes.append({
            "axis": g["axis"],
            "into": into,
            "point": added(g["foot"], scaled(g["axis"], start_t)),
            "diameter": 2 * g["radius"],
            "through": through,
            "depth": None if through else g["t1"] - g["t0"],
            "head": head,
            "face": g["face"],
        })
    return holes


def _dist_to_axis(p: Vec, g: Dict[str, Any]) -> float:
    d = sub(p, g["foot"])
    return math.sqrt(max(0.0, dot(d, d) - dot(d, g["axis"]) ** 2))


def _point_line_distance(p: Vec, foot: Vec, axis: Vec) -> float:
    d = sub(p, foot)
    return math.sqrt(max(0.0, dot(d, d) - dot(d, axis) ** 2))


def hole_metadata(ctx: FreeCADContext, objs: Sequence[Any]) -> List[Dict[str, Any]]:
    """Design intent recorded with the holes: PartDesign::Hole features and CopilotHoles properties.

    Returns entries {positions: [(x, y, z)], thread, kind}; positions are global points on the axes.
    """
    out: List[Dict[str, Any]] = []
    seen = set()
    candidates: List[Any] = []
    for o in objs:
        candidates.append(o)
        candidates.extend(getattr(o, "Group", []) or [])
        candidates.extend(getattr(o, "OutListRecursive", []) or [])
    for o in candidates:
        if o.Name in seen:
            continue
        seen.add(o.Name)
        for prop in ("CopilotHoles", "CopilotThreads"):  # CopilotThreads: the thread tool (internal ones only)
            text = getattr(o, prop, None)
            for entry in parse_copilot_holes(text) if text else []:
                kind = str(entry.get("kind") or "")
                if prop == "CopilotThreads" and kind != "tapped":
                    continue
                size = str(entry.get("size") or "")
                inch = _is_inch_size(size)
                thread = ""
                if kind == "tapped":
                    info = entry.get("thread")
                    designation = info.get("designation") if inch and isinstance(info, dict) else None
                    thread = str(designation or _label_with_options(size, info))
                td = entry.get("thread_depth")
                out.append({"positions": entry["positions"], "thread": thread or None, "kind": kind,
                            "thread_depth": float(td) if isinstance(td, (int, float)) else None, "inch": inch})
        if o.TypeId == "PartDesign::Hole":
            try:
                threaded = bool(getattr(o, "Threaded", False))
                thread_type = str(getattr(o, "ThreadType", "") or "")
                size = thread_label(str(getattr(o, "ThreadSize", "") or ""), thread_type)
                inch = thread_type in ("UNC", "UNF", "UNEF")
                if inch and size and threaded:
                    size = "%s-%s" % (size, getattr(o, "ThreadClass", "") or "2B")
                thread_depth = None
                if threaded and "hole" not in str(getattr(o, "ThreadDepthType", "Hole Depth")).lower():
                    thread_depth = as_float(o.ThreadDepth) if hasattr(o, "ThreadDepth") else None
                profile = o.Profile[0] if isinstance(o.Profile, tuple) else o.Profile
                pl = global_placement(profile)
                pts = []
                for geo in getattr(profile, "Geometry", []):
                    if type(geo).__name__ == "Circle":
                        pts.append(as_vec(pl.multVec(center_of(geo))))
                if pts:
                    out.append({"positions": pts, "thread": size if threaded and size else None,
                                "kind": "tapped" if threaded else "hole", "thread_depth": thread_depth, "inch": inch})
            except Exception:
                continue
    return out


def _label_with_options(size: str, info: Any) -> str:
    """The thread's drawing label, with '-LH' and the lead of a multi-start thread when the record has them."""
    label = thread_label(size)
    if not isinstance(info, dict) or not (info.get("left_hand") or (info.get("starts") or 1) > 1):
        return label
    from . import standards

    try:
        return standards.thread_label(size, left_hand=bool(info.get("left_hand")), starts=int(info.get("starts") or 1))
    except ValueError:
        return label


def _is_inch_size(size: str) -> bool:
    from . import standards

    try:
        return bool(size) and size.lower() != "custom" and standards.is_inch(size)
    except ValueError:
        return False


def apply_metadata(holes: List[Dict[str, Any]], meta: List[Dict[str, Any]], tol: float = 0.05) -> None:
    for h in holes:
        foot = h["point"]
        for entry in meta:
            if any(_point_line_distance(p, foot, h["axis"]) < tol for p in entry["positions"]):
                if entry.get("inch"):
                    h["inch"] = True
                if entry.get("thread"):
                    h["thread"] = entry["thread"]
                    if entry.get("thread_depth") and not h.get("through"):
                        h["thread_depth"] = entry["thread_depth"]
                break


def view_origin(view: Any) -> P2:
    """The view's centre on the sheet."""
    x, y = as_float(view.X), as_float(view.Y)
    if view.TypeId == "TechDraw::DrawProjGroupItem":
        grp = next((o for o in view.InList if o.TypeId == "TechDraw::DrawProjGroup"), None)
        if grp is not None:
            x, y = x + as_float(grp.X), y + as_float(grp.Y)
    return x, y


def view_scale(view: Any) -> float:
    try:
        return float(view.getScale())
    except Exception:
        return as_float(view.Scale)


def dimension_geometry(geom: ViewGeom, refs: Sequence[str], dtype: str) -> Dict[str, Any]:
    """Geometry a dimension measures, in view coordinates (model mm)."""
    els = [geom.element(r) for r in refs]
    if dtype in ("Radius", "Diameter"):
        kind, e = els[0]
        info = edge_info(e) if kind == "edge" else {"kind": "vertex"}
        if info["kind"] not in ("circle", "arc"):
            raise ToolError("%s dimensions need a circle or arc edge; %s is a %s" % (dtype.lower(), refs[0],
                                                                                   info["kind"]))
        value = info["radius"] * (2 if dtype == "Diameter" else 1)
        return {"center": info["center"], "radius": info["radius"], "value": value}
    if dtype == "Angle":
        lines = [edge_info(e) for k, e in els if k == "edge"]
        if len(lines) != 2 or any(li["kind"] != "line" for li in lines):
            raise ToolError("angle dimensions need two straight edges")
        (a1, a2), (b1, b2) = (lines[0]["start"], lines[0]["end"]), (lines[1]["start"], lines[1]["end"])
        d1 = (a2[0] - a1[0], a2[1] - a1[1])
        d2 = (b2[0] - b1[0], b2[1] - b1[1])
        den = d1[0] * d2[1] - d1[1] * d2[0]
        if abs(den) < 1e-9:
            raise ToolError("the two edges are parallel; there is no angle between them")
        t = ((b1[0] - a1[0]) * d2[1] - (b1[1] - a1[1]) * d2[0]) / den
        vertex = (a1[0] + t * d1[0], a1[1] + t * d1[1])

        def away(p: P2, q: P2) -> P2:  # direction from the vertex towards the far end of the edge
            far = p if math.hypot(p[0] - vertex[0], p[1] - vertex[1]) > math.hypot(q[0] - vertex[0],
                                                                                   q[1] - vertex[1]) else q
            return (far[0] - vertex[0], far[1] - vertex[1])

        r1, r2 = away(a1, a2), away(b1, b2)
        cosang = (r1[0] * r2[0] + r1[1] * r2[1]) / (math.hypot(*r1) * math.hypot(*r2))
        return {"vertex": vertex, "d1": r1, "d2": r2, "value": math.degrees(math.acos(max(-1.0, min(1.0, cosang))))}
    # linear
    pts: List[P2] = []
    lines: List[Tuple[P2, P2]] = []
    for kind, e in els:
        if kind == "vertex":
            pts.append(e)
            continue
        info = edge_info(e)
        if info["kind"] == "line":
            lines.append((info["start"], info["end"]))
        elif info["kind"] in ("circle", "arc"):
            pts.append(info["center"])
        else:
            raise ToolError("%s cannot be measured with a linear dimension" % info.get("curve", "this edge"))
    if len(lines) == 1 and not pts:
        p1, p2 = lines[0]
    elif len(lines) == 2:  # distance between two edges: from the middle of the first to the second's line
        (a1, a2), (b1, b2) = lines
        p1 = ((a1[0] + a2[0]) / 2.0, (a1[1] + a2[1]) / 2.0)
        p2 = _foot(p1, b1, b2)
    elif len(lines) == 1 and len(pts) == 1:
        p1, p2 = pts[0], _foot(pts[0], lines[0][0], lines[0][1])
    elif len(pts) == 2:
        p1, p2 = pts
    else:
        raise ToolError("a linear dimension needs one straight edge, or two vertices / edges")
    if dtype == "DistanceX":
        value = abs(p2[0] - p1[0])
    elif dtype == "DistanceY":
        value = abs(p2[1] - p1[1])
    else:
        value = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    out = {"p1": p1, "p2": p2, "value": value}
    broken = _break_of(geom)
    if broken is not None:  # a broken view: the dimension shows the true length across the gaps
        info, a2, c = broken
        out["value"], out["spans_break"] = brk.true_measure(p1, p2, dtype, info, a2, c)
    return out


def _break_of(geom: ViewGeom) -> Optional[Tuple[Dict[str, Any], P2, float]]:
    """(break info, axis direction in the view, offset) if the view shows a broken part lengthwise."""
    view = geom.view
    info = brk.read_view_info(view)
    if info is None:
        return None
    try:
        x, y, _d = view_axes(as_vec(view.Direction), as_vec(view.XDirection))
    except Exception:
        return None
    a2 = brk.axis_in_view(info, x, y)
    if a2 is None:
        return None
    return info, a2, brk.view_offset(geom.bounds, a2, info["umin"])


def break_marked(d: Any) -> bool:
    """Whether the dimension's text was set by OpenFillet to show a true length across a break."""
    mark = str(getattr(d, BREAK_TEXT_PROP, "") or "")
    return bool(mark) and str(getattr(d, "FormatSpec", "") or "") == mark


def user_arbitrary(d: Any) -> bool:
    """Whether the dimension shows text of the user's own instead of its measured value."""
    return bool(getattr(d, "Arbitrary", False)) and not break_marked(d)


def _foot(p: P2, a: P2, b: P2) -> P2:
    d = (b[0] - a[0], b[1] - a[1])
    n2 = d[0] * d[0] + d[1] * d[1]
    if n2 < 1e-18:
        return a
    t = ((p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]) / n2
    return (a[0] + t * d[0], a[1] + t * d[1])


BREAK_TEXT_PROP = "CopilotBreakText"


def dim_text(d: Any, value: float) -> str:
    if user_arbitrary(d) and d.FormatSpec:
        return str(d.FormatSpec)
    prefix = {"Radius": "R", "Diameter": "Ø"}.get(d.Type, "")
    return prefix + sheet.fmt_num(value) + ("°" if d.Type in ("Angle", "Angle3Pt") else "")


def dimension_refs(d: Any) -> Tuple[Any, List[str]]:
    view, subs = None, []
    for obj, sub in d.References2D:
        view = view or obj
        subs.extend(sub if isinstance(sub, (list, tuple)) else [sub])
    return view, [s for s in subs if s]


def unit2(v: P2) -> P2:
    n = math.hypot(v[0], v[1])
    return (v[0] / n, v[1] / n) if n > 1e-12 else (1.0, 0.0)


def fmt_vec(v: Sequence[float]) -> str:
    return "[%s]" % ", ".join(sheet.fmt_num(c, 3) for c in v)


def set_if_present(obj: Any, prop: str, value: Any) -> None:
    if prop in obj.PropertiesList:
        setattr(obj, prop, value)
