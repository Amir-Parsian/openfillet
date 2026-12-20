"""Result plots of a stress analysis: a part coloured by a nodal value, with a legend.

The finite element mesh's boundary (6-node triangles, each split into four flat ones through its
mid-side nodes) is rendered by the software renderer in :mod:`openfillet.scene.raster` with one
colour band per triangle, and the face boundaries of the CAD part drawn as edges. A legend with
the band limits, a title and a marker at the maximum are drawn on top with a small bitmap font, so
the picture can be read without the tool's text (by a person or by a vision model).
"""

from __future__ import annotations

from array import array
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .model import Scene, SceneObject, U32, b64
from .png import encode_png
from .raster import Camera, render

RGB = Tuple[float, float, float]

# Blue (low) to red (high) in 12 bands, like most FEA post-processors (a "turbo"-like ramp, which
# stays readable in greyscale better than the classic rainbow).
BANDS: List[RGB] = [
    (0.19, 0.07, 0.23), (0.25, 0.27, 0.67), (0.27, 0.46, 0.94), (0.16, 0.65, 0.98), (0.07, 0.82, 0.83),
    (0.20, 0.93, 0.60), (0.52, 0.99, 0.33), (0.80, 0.93, 0.21), (0.98, 0.78, 0.22), (0.99, 0.55, 0.15),
    (0.88, 0.30, 0.05), (0.66, 0.11, 0.01),
]

# 5 x 7 bitmap font: rows top to bottom, '#' = ink.
_FONT: Dict[str, Tuple[str, ...]] = {
    "0": (".###.", "#...#", "#..##", "#.#.#", "##..#", "#...#", ".###."),
    "1": ("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "2": (".###.", "#...#", "....#", "...#.", "..#..", ".#...", "#####"),
    "3": ("#####", "...#.", "..#..", "...#.", "....#", "#...#", ".###."),
    "4": ("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
    "5": ("#####", "#....", "####.", "....#", "....#", "#...#", ".###."),
    "6": ("..##.", ".#...", "#....", "####.", "#...#", "#...#", ".###."),
    "7": ("#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."),
    "8": (".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": (".###.", "#...#", "#...#", ".####", "....#", "...#.", ".##.."),
    "A": (".###.", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "B": ("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
    "C": (".###.", "#...#", "#....", "#....", "#....", "#...#", ".###."),
    "D": ("###..", "#..#.", "#...#", "#...#", "#...#", "#..#.", "###.."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "F": ("#####", "#....", "#....", "####.", "#....", "#....", "#...."),
    "G": (".###.", "#...#", "#....", "#.###", "#...#", "#...#", ".####"),
    "H": ("#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "I": (".###.", "..#..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "J": ("..###", "...#.", "...#.", "...#.", "...#.", "#..#.", ".##.."),
    "K": ("#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"),
    "L": ("#....", "#....", "#....", "#....", "#....", "#....", "#####"),
    "M": ("#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#", "#...#"),
    "N": ("#...#", "#...#", "##..#", "#.#.#", "#..##", "#...#", "#...#"),
    "O": (".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "P": ("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
    "Q": (".###.", "#...#", "#...#", "#...#", "#.#.#", "#..#.", ".##.#"),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": (".####", "#....", "#....", ".###.", "....#", "....#", "####."),
    "T": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "U": ("#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "V": ("#...#", "#...#", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "W": ("#...#", "#...#", "#...#", "#.#.#", "#.#.#", "#.#.#", ".#.#."),
    "X": ("#...#", "#...#", ".#.#.", "..#..", ".#.#.", "#...#", "#...#"),
    "Y": ("#...#", "#...#", ".#.#.", "..#..", "..#..", "..#..", "..#.."),
    "Z": ("#####", "....#", "...#.", "..#..", ".#...", "#....", "#####"),
    "a": (".....", ".....", ".###.", "....#", ".####", "#...#", ".####"),
    "m": (".....", ".....", "##.#.", "#.#.#", "#.#.#", "#...#", "#...#"),
    "e": (".....", ".....", ".###.", "#...#", "#####", "#....", ".###."),
    ".": (".....", ".....", ".....", ".....", ".....", ".##..", ".##.."),
    ",": (".....", ".....", ".....", ".....", ".##..", "..#..", ".#..."),
    "-": (".....", ".....", ".....", "#####", ".....", ".....", "....."),
    "+": (".....", "..#..", "..#..", "#####", "..#..", "..#..", "....."),
    "(": ("...#.", "..#..", ".#...", ".#...", ".#...", "..#..", "...#."),
    ")": (".#...", "..#..", "...#.", "...#.", "...#.", "..#..", ".#..."),
    ":": (".....", ".##..", ".##..", ".....", ".##..", ".##..", "....."),
    "=": (".....", ".....", "#####", ".....", "#####", ".....", "....."),
    "/": (".....", "....#", "...#.", "..#..", ".#...", "#....", "....."),
    " ": (".....",) * 7,
}

TEXT_RGB = (30, 34, 42)
MARK_RGB = (255, 255, 255)


def band_of(value: float, lo: float, hi: float, bands: int = len(BANDS)) -> int:
    if hi <= lo:
        return bands - 1 if value >= hi and hi > 0 else 0
    k = int((value - lo) / (hi - lo) * bands)
    return 0 if k < 0 else bands - 1 if k >= bands else k


def label(value: float) -> str:
    """A legend number: 3 significant figures, exponent only for very large or small values."""
    a = abs(value)
    if a == 0:
        return "0"
    if a >= 1e5 or a < 1e-3:
        return ("%.2e" % value).replace("e+0", "E+").replace("e-0", "E-").replace("e+", "E+").replace("e-", "E-")
    if a >= 100:
        return "%.0f" % value
    if a >= 10:
        return "%.1f" % value
    if a >= 1:
        return "%.2f" % value
    return ("%.3g" % value)


MAX_PLOT_TRIANGLES = 240000


def subdivisions(triangles: int, limit: int = MAX_PLOT_TRIANGLES) -> int:
    """Sub-triangles per side for each 6-node triangle: 4 (smooth contours) down to 1 for big meshes."""
    for n in (4, 3, 2):
        if triangles * n * n <= limit:
            return n
    return 1


def _quadratic(corner: Sequence[float], mid: Sequence[float], l1: float, l2: float, l3: float) -> List[float]:
    """Quadratic interpolation over a 6-node triangle: ``corner`` (a, b, c) and ``mid`` (ab, bc, ca) values."""
    w = (l1 * (2 * l1 - 1), l2 * (2 * l2 - 1), l3 * (2 * l3 - 1), 4 * l1 * l2, 4 * l2 * l3, 4 * l3 * l1)
    return [w[0] * corner[0] + w[1] * corner[1] + w[2] * corner[2] + w[3] * mid[0] + w[4] * mid[1]
            + w[5] * mid[2]]


def plot_scene(nodes: Dict[int, Sequence[float]], tris: Sequence[Sequence[int]], tri_face: Sequence[int],
               values: Dict[int, float], lo: float, hi: float,
               displacement: Optional[Dict[int, Sequence[float]]] = None, scale: float = 0.0,
               limit: int = MAX_PLOT_TRIANGLES) -> Scene:
    """The boundary of a 6-node triangle mesh coloured by ``values``, optionally drawn deformed by
    ``scale`` x ``displacement``, with its face boundaries as edges.

    Each triangle is split into n x n flat ones, with positions and values interpolated quadratically
    through its mid-side nodes, and every sub-triangle gets the colour band of its mean value."""
    def pos(n: int) -> Tuple[float, float, float]:
        p = nodes[n]
        if displacement is not None and scale:
            u = displacement.get(n) or (0.0, 0.0, 0.0)
            return (p[0] + scale * u[0], p[1] + scale * u[1], p[2] + scale * u[2])
        return (p[0], p[1], p[2])

    sub = subdivisions(len(tris), limit)
    # barycentric grid of one triangle, and its sub-triangles as grid indices
    grid: List[Tuple[float, float, float]] = []
    at: Dict[Tuple[int, int], int] = {}
    for i in range(sub + 1):
        for j in range(sub + 1 - i):
            at[(i, j)] = len(grid)
            grid.append((1.0 - (i + j) / sub, i / sub, j / sub))  # weights of a, b, c
    cells: List[Tuple[int, int, int]] = []
    for i in range(sub):
        for j in range(sub - i):
            cells.append((at[(i, j)], at[(i + 1, j)], at[(i, j + 1)]))
            if i + j < sub - 1:
                cells.append((at[(i + 1, j)], at[(i + 1, j + 1)], at[(i, j + 1)]))

    positions = array("f")
    indices = array(U32)
    colors = array("H")
    edge_faces: Dict[Tuple[int, int], Tuple[int, List[int]]] = {}
    for t, face in zip(tris, tri_face):
        a, b, c, ab, bc, ca = t[:6]
        cp = [pos(n) for n in (a, b, c)]
        mp = [pos(n) for n in (ab, bc, ca)]
        cv = [values.get(n, 0.0) for n in (a, b, c)]
        mv = [values.get(n, 0.0) for n in (ab, bc, ca)]
        base = len(positions) // 3
        vals: List[float] = []
        for l1, l2, l3 in grid:
            for k in range(3):
                positions.append(_quadratic([q[k] for q in cp], [q[k] for q in mp], l1, l2, l3)[0])
            vals.append(_quadratic(cv, mv, l1, l2, l3)[0])
        for p, q, r in cells:
            indices.extend((base + p, base + q, base + r))
            colors.append(band_of((vals[p] + vals[q] + vals[r]) / 3.0, lo, hi))
        for p, q, m in ((a, b, ab), (b, c, bc), (c, a, ca)):
            key = (p, q) if p < q else (q, p)
            hit = edge_faces.get(key)
            if hit is None:
                edge_faces[key] = (m, [face])
            elif face not in hit[1]:
                hit[1].append(face)
    edge_positions = array("f")
    edge_verts = array(U32, [0])
    for (p, q), (m, faces) in edge_faces.items():
        if len(faces) < 2:
            continue  # inside a face
        for n in (p, m, q):
            edge_positions.extend(pos(n))
        edge_verts.append(len(edge_positions) // 3)
    obj = SceneObject("plot", "plot", "result", positions=positions, indices=indices, closed=True,
                      edge_positions=edge_positions, edge_verts=edge_verts)
    obj.tri_color = colors
    obj.color_table = list(BANDS)
    return Scene([obj])


MAX_VIEW_TRIANGLES = 200000


def view_payload(nodes: Dict[int, Sequence[float]], tris: Sequence[Sequence[int]], tri_face: Sequence[int],
                 values: Dict[int, float], lo: float, hi: float, limit: int = MAX_VIEW_TRIANGLES) -> Dict[str, Any]:
    """The mesh boundary with a value per vertex, for the browser's 3D view to colour (in ``BANDS``)
    in place of the part's own surface: {positions, indices, values} as base64 typed arrays (see
    :func:`openfillet.scene.model.b64`), lo, hi, bands. Every face gets its own vertices, so its
    shading stays smooth while the edges between faces stay sharp. A 6-node triangle becomes four
    flat ones through its mid-side nodes, or one (its corners) for very large meshes."""
    split = len(tris) * 4 <= limit
    positions = array("f")
    vals = array("f")
    indices = array(U32)
    index: Dict[Tuple[int, int], int] = {}

    def vertex(n: int, face: int) -> int:
        k = index.get((face, n))
        if k is None:
            k = index[(face, n)] = len(vals)
            positions.extend(nodes[n][:3])
            vals.append(values.get(n, 0.0))
        return k

    for t, face in zip(tris, tri_face):
        a, b, c, ab, bc, ca = (vertex(n, face) for n in t[:6])
        if split:
            indices.extend((a, ab, ca, ab, b, bc, ca, bc, c, ab, bc, ca))
        else:
            indices.extend((a, b, c))
    return {"positions": b64(positions), "indices": b64(indices), "values": b64(vals), "lo": lo, "hi": hi,
            "bands": [[round(x, 3) for x in c] for c in BANDS], "triangles": len(indices) // 3}


class Canvas:
    """Packed RGB rows to draw on."""

    def __init__(self, rgb: bytes, width: int, height: int) -> None:
        self.buf = bytearray(rgb)
        self.w, self.h = width, height

    def px(self, x: int, y: int, rgb: Sequence[int]) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            i = (y * self.w + x) * 3
            self.buf[i:i + 3] = bytes(rgb)

    def rect(self, x0: int, y0: int, x1: int, y1: int, rgb: Sequence[int]) -> None:
        x0, x1 = max(0, x0), min(self.w, x1)
        row = bytes(rgb) * max(0, x1 - x0)
        for y in range(max(0, y0), min(self.h, y1)):
            i = (y * self.w + x0) * 3
            self.buf[i:i + len(row)] = row

    def frame(self, x0: int, y0: int, x1: int, y1: int, rgb: Sequence[int]) -> None:
        self.rect(x0, y0, x1, y0 + 1, rgb)
        self.rect(x0, y1 - 1, x1, y1, rgb)
        self.rect(x0, y0, x0 + 1, y1, rgb)
        self.rect(x1 - 1, y0, x1, y1, rgb)

    def text(self, x: int, y: int, s: str, rgb: Sequence[int] = TEXT_RGB, size: int = 2) -> int:
        """Draw ``s`` with its top-left corner at (x, y); returns the x after it."""
        for ch in s:
            glyph = _FONT.get(ch) or _FONT.get(ch.upper()) or _FONT[" "]
            for gy, row in enumerate(glyph):
                for gx, bit in enumerate(row):
                    if bit == "#":
                        self.rect(x + gx * size, y + gy * size, x + (gx + 1) * size, y + (gy + 1) * size, rgb)
            x += 6 * size
        return x

    @staticmethod
    def text_width(s: str, size: int = 2) -> int:
        return len(s) * 6 * size - size


def _rgb255(c: RGB) -> Tuple[int, int, int]:
    return (int(c[0] * 255 + 0.5), int(c[1] * 255 + 0.5), int(c[2] * 255 + 0.5))


def draw_legend(cv: Canvas, title: str, unit: str, lo: float, hi: float, lines: Sequence[str] = ()) -> int:
    """A vertical colour bar with band limits at the right, title on top, notes at the bottom left.
    Returns the width the legend takes at the right."""
    size = 2 if cv.h >= 480 else 1
    bands = len(BANDS)
    labels = [label(lo + (hi - lo) * k / bands) for k in range(bands + 1)]
    bar_w = 18 * size
    lab_w = max(Canvas.text_width(s, size) for s in labels)
    width = bar_w + lab_w + 20 * size
    x0 = cv.w - width
    top = 14 * size + 16 * size
    bottom = cv.h - 14 * size - (len(lines) * 10 * size)
    step = max(4, (bottom - top) // bands)
    cv.text(min(x0, cv.w - Canvas.text_width(title, size) - 6), 6 * size, title, size=size)
    cv.text(x0, 6 * size + 10 * size, unit, size=size)
    for k in range(bands):
        y1 = top + (bands - k) * step
        cv.rect(x0, y1 - step, x0 + bar_w, y1, _rgb255(BANDS[k]))
    cv.frame(x0 - 1, top - 1, x0 + bar_w + 1, top + bands * step + 1, TEXT_RGB)
    every = 1 if step >= 9 * size else 2
    for k in range(0, bands + 1, every):
        y = top + (bands - k) * step
        cv.rect(x0 + bar_w, y, x0 + bar_w + 4 * size, y + 1, TEXT_RGB)
        cv.text(x0 + bar_w + 6 * size, y - 3 * size, labels[k], size=size)
    for i, s in enumerate(lines):
        cv.text(6 * size, cv.h - (len(lines) - i) * 10 * size - 4 * size, s, size=size)
    return width


def draw_marker(cv: Canvas, x: float, y: float, text: str, hidden: bool, right: Optional[int] = None) -> None:
    """A ring with a dot at the maximum and a label (kept left of ``right``); a hidden point gets a
    dashed ring."""
    import math

    size = 2 if cv.h >= 480 else 1
    cx, cy = int(round(x)), int(round(y))
    radius = 7 * size
    for k in range(72):
        if hidden and k % 6 >= 3:
            continue
        a = k * math.pi / 36
        for rr, rgb in ((radius, TEXT_RGB), (radius + 1, MARK_RGB), (radius - 1, MARK_RGB)):
            cv.px(cx + int(round(rr * math.cos(a))), cy + int(round(rr * math.sin(a))), rgb)
    cv.rect(cx - size, cy - size, cx + size + 1, cy + size + 1, TEXT_RGB)
    tx = cx + radius + 4 * size
    if tx + Canvas.text_width(text, size) > (cv.w if right is None else right):
        tx = cx - radius - 4 * size - Canvas.text_width(text, size)
    ty = cy - radius - 8 * size
    cv.rect(tx - 2 * size, ty - 2 * size, tx + Canvas.text_width(text, size) + 2 * size, ty + 9 * size, (255, 255, 255))
    cv.text(tx, ty, text, size=size)


def render_plot(scene: Scene, camera: Camera, width: int, height: int, title: str, unit: str, lo: float, hi: float,
                peak: Optional[Sequence[float]] = None, peak_text: str = "MAX", notes: Sequence[str] = (),
                time_limit: Optional[float] = None) -> bytes:
    """PNG bytes of the plot: the scene on the left, the legend on the right."""
    size = 2 if height >= 480 else 1
    bands_labels = [label(lo + (hi - lo) * k / len(BANDS)) for k in range(len(BANDS) + 1)]
    legend_w = 18 * size + max(Canvas.text_width(s, size) for s in bands_labels) + 20 * size
    model_w = max(64, width - legend_w)
    view: Dict[str, Any] = {}
    rgb = render(scene, camera, model_w, height, "white", True, margin=1.18, time_limit=time_limit, view=view)
    cv = Canvas(b"", width, height)
    cv.buf = bytearray(b"\xff" * (width * height * 3))
    row = model_w * 3
    for y in range(height):
        cv.buf[y * width * 3:y * width * 3 + row] = rgb[y * row:(y + 1) * row]
    if peak is not None and view:
        x, y, depth = view["to_screen"](peak)
        xi, yi = int(x), int(y)
        nearest = min((view["depth"](xi + dx, yi + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)))
        tolerance = 4.0 / float(view["scale"])
        hidden = depth > nearest + tolerance
        if 0 <= x < model_w and 0 <= y < height:
            draw_marker(cv, x, y, peak_text + (" (BEHIND)" if hidden else ""), hidden, model_w)
    draw_legend(cv, title, unit, lo, hi, notes)
    return encode_png(width, height, bytes(cv.buf))
