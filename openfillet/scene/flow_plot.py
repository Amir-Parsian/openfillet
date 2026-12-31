"""Result plots of a flow analysis.

* :func:`render_slice`: a cut through the flow, each cut cell filled with the colour band of its
  speed (or pressure), with small arrows for the direction, the part left white, and the legend of
  the stress plots.
* :func:`surface_scene`: the walls coloured by the pressure on them, as a scene for the software
  renderer (:func:`openfillet.scene.fem_plot.render_plot` draws it with its legend).
* :func:`view_payload`: the same surface for the browser's 3D view.
"""

from __future__ import annotations

import math
from array import array
from typing import Any, Dict, Optional, Sequence, Tuple

from .fem_plot import BANDS, Canvas, _rgb255, band_of, draw_legend, label
from .model import Scene, SceneObject, U32, b64
from .png import encode_png

Point2 = Tuple[float, float]
ARROW_RGB = (38, 42, 52)
EMPTY_RGB = (255, 255, 255)
FRAME_RGB = (150, 154, 162)


def legend_width(lo: float, hi: float, height: int) -> int:
    size = 2 if height >= 480 else 1
    labels = [label(lo + (hi - lo) * k / len(BANDS)) for k in range(len(BANDS) + 1)]
    return 18 * size + max(Canvas.text_width(s, size) for s in labels) + 20 * size


def _fill(cv: Canvas, owner: Optional[array], pts: Sequence[Point2], rgb: bytes, cell: int) -> None:
    """Fill a convex polygon given in pixel coordinates."""
    ys = [p[1] for p in pts]
    top = max(0, int(math.ceil(min(ys) - 0.5)))
    bottom = min(cv.h - 1, int(math.floor(max(ys) - 0.5)))
    n = len(pts)
    for j in range(top, bottom + 1):
        y = j + 0.5
        lo = math.inf
        hi = -math.inf
        for i in range(n):
            (xa, ya), (xb, yb) = pts[i], pts[(i + 1) % n]
            if (ya <= y < yb) or (yb <= y < ya):
                x = xa + (y - ya) / (yb - ya) * (xb - xa)
                if x < lo:
                    lo = x
                if x > hi:
                    hi = x
        if hi < lo:
            continue
        a = max(0, int(math.ceil(lo - 0.5)))
        b = min(cv.w - 1, int(math.floor(hi - 0.5)))
        if b < a:
            continue
        start = (j * cv.w + a) * 3
        cv.buf[start:start + (b - a + 1) * 3] = rgb * (b - a + 1)
        if owner is not None:
            row = j * cv.w
            for x in range(a, b + 1):
                owner[row + x] = cell


def _line(cv: Canvas, x0: float, y0: float, x1: float, y1: float, rgb: Sequence[int]) -> None:
    steps = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
    for k in range(steps + 1):
        t = k / steps
        cv.px(int(round(x0 + t * (x1 - x0))), int(round(y0 + t * (y1 - y0))), rgb)


def _arrow(cv: Canvas, x: float, y: float, dx: float, dy: float) -> None:
    """An arrow centred on (x, y) along (dx, dy), in pixels."""
    size = math.hypot(dx, dy)
    if size < 2.0:
        cv.px(int(round(x)), int(round(y)), ARROW_RGB)
        return
    x0, y0, x1, y1 = x - dx / 2, y - dy / 2, x + dx / 2, y + dy / 2
    _line(cv, x0, y0, x1, y1, ARROW_RGB)
    ux, uy = dx / size, dy / size
    head = min(4.0, size * 0.45)
    for side in (1.0, -1.0):
        _line(cv, x1, y1, x1 - head * (ux + side * 0.6 * uy), y1 - head * (uy - side * 0.6 * ux), ARROW_RGB)


def render_slice(cells: Sequence[Tuple[Sequence[Point2], float]], window: Tuple[float, float, float, float],
                 width: int, height: int, title: str, unit: str, lo: float, hi: float,
                 notes: Sequence[str] = (), arrows: Optional[Sequence[Point2]] = None,
                 arrow_scale: float = 0.0) -> bytes:
    """PNG bytes of a cut through the flow.

    ``cells`` are (polygon in the plane's coordinates, value); ``window`` (u0, v0, u1, v1) is the part
    of the plane to show, u to the right and v up. ``arrows``, when given, has each cell's in-plane
    velocity; arrows are drawn on a regular grid, ``arrow_scale`` being the speed that gets the
    longest arrow."""
    size = 2 if height >= 480 else 1
    model_w = max(64, width - legend_width(lo, hi, height))
    cv = Canvas(b"", width, height)
    cv.buf = bytearray(b"\xff" * (width * height * 3))
    u0, v0, u1, v1 = window
    top_margin, bottom_margin = 12 * size, (len(notes) * 10 + 14) * size
    span_u, span_v = max(u1 - u0, 1e-12), max(v1 - v0, 1e-12)
    scale = min((model_w - 16 * size) / span_u, (height - top_margin - bottom_margin) / span_v)
    left = 8 * size + ((model_w - 16 * size) - span_u * scale) / 2.0
    top = top_margin + ((height - top_margin - bottom_margin) - span_v * scale) / 2.0
    x_min, x_max = left, left + span_u * scale
    y_min, y_max = top, top + span_v * scale
    owner = array("i", [-1]) * (width * height) if arrows is not None else None
    colours = [bytes(_rgb255(c)) for c in BANDS]
    for index, (polygon, value) in enumerate(cells):
        pts = [(left + (p[0] - u0) * scale, top + (v1 - p[1]) * scale) for p in polygon]
        if max(p[0] for p in pts) < x_min or min(p[0] for p in pts) > x_max \
                or max(p[1] for p in pts) < y_min or min(p[1] for p in pts) > y_max:
            continue
        _fill(cv, owner, pts, colours[band_of(value, lo, hi)], index)
    # nothing is drawn outside the window, the legend's side included
    cv.rect(0, 0, int(x_min), height, EMPTY_RGB)
    cv.rect(int(math.ceil(x_max)), 0, width, height, EMPTY_RGB)
    cv.rect(0, 0, width, int(y_min), EMPTY_RGB)
    cv.rect(0, int(math.ceil(y_max)), width, height, EMPTY_RGB)
    if arrows is not None and owner is not None and arrow_scale > 0.0:
        step = 22 * size
        longest = step * 0.85
        # a grid of arrows centred on the window, so a narrow passage gets its row down the middle
        columns = max(1, int((x_max - x_min) // step))
        rows = max(1, int((y_max - y_min) // step))
        x_first = x_min + ((x_max - x_min) - (columns - 1) * step) / 2.0
        y_first = y_min + ((y_max - y_min) - (rows - 1) * step) / 2.0
        for row in range(rows):
            y = y_first + row * step
            for column in range(columns):
                x = x_first + column * step
                if not (0 <= int(x) < width and 0 <= int(y) < height):
                    continue
                cell = owner[int(y) * width + int(x)]
                if cell >= 0:
                    au, av = arrows[cell]
                    k = longest / arrow_scale
                    dx, dy = au * k, -av * k
                    over = math.hypot(dx, dy) / longest
                    if over > 1.0:
                        dx, dy = dx / over, dy / over
                    _arrow(cv, x, y, dx, dy)
    cv.frame(int(x_min) - 1, int(y_min) - 1, int(math.ceil(x_max)) + 1, int(math.ceil(y_max)) + 1, FRAME_RGB)
    draw_legend(cv, title, unit, lo, hi, notes)
    return encode_png(width, height, bytes(cv.buf))


def surface_scene(polygons: Sequence[Sequence[Sequence[float]]], values: Sequence[float], lo: float, hi: float,
                  edges: Sequence[Tuple[Sequence[float], Sequence[float]]] = ()) -> Scene:
    """A scene of flat polygons (3D points, mm), each in the colour band of its value, with ``edges``
    (pairs of points: the part's sharp edges) drawn as lines."""
    positions = array("f")
    indices = array(U32)
    colours = array("H")
    for polygon, value in zip(polygons, values):
        base = len(positions) // 3
        for p in polygon:
            positions.extend((p[0], p[1], p[2]))
        band = band_of(value, lo, hi)
        for k in range(1, len(polygon) - 1):
            indices.extend((base, base + k, base + k + 1))
            colours.append(band)
    edge_positions = array("f")
    edge_verts = array(U32, [0])
    for a, b in edges:
        edge_positions.extend((a[0], a[1], a[2], b[0], b[1], b[2]))
        edge_verts.append(len(edge_positions) // 3)
    obj = SceneObject("plot", "plot", "result", positions=positions, indices=indices, closed=True,
                      edge_positions=edge_positions, edge_verts=edge_verts)
    obj.tri_color = colours
    obj.color_table = list(BANDS)
    return Scene([obj])


MAX_VIEW_POLYGONS = 150000


def view_payload(polygons: Sequence[Sequence[Sequence[float]]], values: Sequence[float], lo: float,
                 hi: float) -> Optional[Dict[str, Any]]:
    """The coloured surface for the browser's 3D view, in the form the stress results have (see
    :func:`openfillet.scene.fem_plot.view_payload`); None when it is too large to send."""
    if len(polygons) > MAX_VIEW_POLYGONS:
        return None
    positions = array("f")
    vals = array("f")
    indices = array(U32)
    for polygon, value in zip(polygons, values):
        base = len(vals)
        for p in polygon:
            positions.extend((p[0], p[1], p[2]))
            vals.append(value)
        for k in range(1, len(polygon) - 1):
            indices.extend((base, base + k, base + k + 1))
    return {"positions": b64(positions), "indices": b64(indices), "values": b64(vals), "lo": lo, "hi": hi,
            "bands": [[round(x, 3) for x in c] for c in BANDS], "triangles": len(indices) // 3}
