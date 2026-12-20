"""Software renderer: a :class:`~openfillet.scene.model.Scene` as an RGB image.

Orthographic camera (like FreeCAD's default), z-buffer, flat shading with a
headlight, and the model's edges drawn on top where they are visible. Pure
Python, so it runs in any FreeCAD and on servers without a GPU; it is meant for
images of up to about 1024 x 1024 pixels and a few hundred thousand triangles.

Camera conventions match FreeCAD's standard views: ``front`` looks along +Y,
``top`` down along -Z, ``right`` along -X, and ``iso`` from the (+X, -Y, +Z)
corner. The web viewer (``web/static/viewer.js``) uses the same ones.
"""

from __future__ import annotations

import math
import time
from array import array
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .model import Scene
from .png import encode_png

Vec = Tuple[float, float, float]

# view name -> (direction from the model towards the eye, up)
VIEWS: Dict[str, Tuple[Vec, Vec]] = {
    "iso": ((1.0, -1.0, 1.0), (0.0, 0.0, 1.0)),
    "front": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
    "back": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    "top": ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
    "bottom": ((0.0, 0.0, -1.0), (0.0, 1.0, 0.0)),
    "left": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "right": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
}

EDGE_RGB = (38, 42, 50)
GRADIENT_TOP = (222, 229, 239)
GRADIENT_BOTTOM = (247, 249, 252)
WHITE = (255, 255, 255)
SHADES = 64  # brightness levels per object colour
AMBIENT = 0.32
MAP_AMBIENT = 0.6  # brighter for per-triangle colours, so a plot's colours stay close to its legend
_LIGHT = (-0.28, 0.42, -1.0)  # in view space (x right, y up, z into the screen): from the upper left


class RenderTimeout(Exception):
    pass


def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a: Sequence[float]) -> Vec:
    n = math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])
    if n < 1e-12:
        raise ValueError("zero-length vector")
    return (a[0] / n, a[1] / n, a[2] / n)


@dataclass
class Camera:
    """An orthographic camera. ``height`` is the visible height in model units (mm)."""

    direction: Vec  # from the target towards the eye
    up: Vec
    center: Vec = (0.0, 0.0, 0.0)
    height: float = 0.0  # 0: fit the model

    @classmethod
    def standard(cls, view: str) -> "Camera":
        direction, up = VIEWS[view]
        return cls(_norm(direction), up)

    def basis(self) -> Tuple[Vec, Vec, Vec]:
        """(right, up, forward) unit vectors; forward points from the eye into the scene."""
        f = _norm((-self.direction[0], -self.direction[1], -self.direction[2]))
        up = self.up
        r = _cross(f, up)
        if math.sqrt(_dot(r, r)) < 1e-6:  # up parallel to the view direction
            for alt in ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0)):
                r = _cross(f, alt)
                if math.sqrt(_dot(r, r)) > 1e-6:
                    break
        r = _norm(r)
        return r, _cross(r, f), f


def _background_rows(height: int, background: str) -> List[bytes]:
    if background == "white":
        return [bytes(WHITE)] * height
    rows = []
    for y in range(height):
        t = y / max(1, height - 1)
        rows.append(bytes(int(round(a + (b - a) * t)) for a, b in zip(GRADIENT_TOP, GRADIENT_BOTTOM)))
    return rows


def render(scene: Scene, camera: Camera, width: int, height: int, background: str = "gradient",
           edges: bool = True, margin: float = 1.08, time_limit: Optional[float] = None,
           view: Optional[Dict[str, object]] = None) -> bytes:
    """Render ``scene`` to packed RGB rows. A camera with ``height`` 0 is fitted to the model first.

    ``view``, when given, receives the projection (``to_screen(point) -> (x, y, depth)``) and the
    depth buffer (``depth(x, y)``), so callers can draw on top of the picture."""
    deadline = time.monotonic() + time_limit if time_limit else None
    W, H = int(width), int(height)
    r, u, f = camera.basis()

    # 1. view-space coordinates of every vertex and edge point
    views = []
    for obj in scene.objects:
        views.append((_project(obj.positions, r, u, f), _project(obj.edge_positions, r, u, f)))

    # 2. where to look and how big
    if camera.height > 0:
        cx, cy = _dot(camera.center, r), _dot(camera.center, u)
        view_h = camera.height
    else:
        xs: List[float] = []
        ys: List[float] = []
        for (fx, fy, _fz), (ex, ey, _ez) in views:
            for px, py in ((fx, fy), (ex, ey)):
                if px:
                    xs += [min(px), max(px)]
                    ys += [min(py), max(py)]
        if not xs:
            xs, ys = [-1.0, 1.0], [-1.0, 1.0]
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        view_h = max(max(ys) - min(ys), (max(xs) - min(xs)) * H / W, 1e-6) * margin
    scale = H / view_h  # pixels per mm
    ox, oy = W / 2.0 - cx * scale, H / 2.0 + cy * scale

    zbuf = array("d", [math.inf]) * (W * H)
    cbuf = array("I", [0]) * (W * H)
    palette: List[bytes] = [b"", bytes(EDGE_RGB)]
    light = _norm(_LIGHT)
    lx, ly, lz = light
    shades = SHADES - 1
    count = 0

    # 3. faces
    for k, obj in enumerate(scene.objects):
        base = len(palette)
        mapped = obj.color_table is not None and obj.tri_color is not None
        ambient = MAP_AMBIENT if mapped else AMBIENT
        for rc, gc, bc in (obj.color_table if mapped else [obj.color]):  # type: ignore[union-attr]
            for level in range(SHADES):
                i = ambient + (1.0 - ambient) * level / shades
                palette.append(bytes((min(255, int(rc * i * 255 + 0.5)), min(255, int(gc * i * 255 + 0.5)),
                                      min(255, int(bc * i * 255 + 0.5)))))
        tri_color = obj.tri_color if mapped else None
        (vx, vy, vz), _ = views[k]
        sx = [ox + x * scale for x in vx]
        sy = [oy - y * scale for y in vy]
        closed = obj.closed
        idx = obj.indices
        it = iter(idx)
        for t, (a, b, c) in enumerate(zip(it, it, it)):
            count += 1
            if deadline is not None and not count & 1023 and time.monotonic() > deadline:
                raise RenderTimeout("rendering took longer than %g seconds" % time_limit)
            # normal in view space (the basis is left-handed, so this points away from the outside)
            ax, ay, az = vx[a], vy[a], vz[a]
            e1x, e1y, e1z = vx[b] - ax, vy[b] - ay, vz[b] - az
            e2x, e2y, e2z = vx[c] - ax, vy[c] - ay, vz[c] - az
            nx = e1y * e2z - e1z * e2y
            ny = e1z * e2x - e1x * e2z
            nz = e1x * e2y - e1y * e2x
            if nz <= 0:
                if closed or nz == 0:
                    continue  # facing away (or edge-on)
            else:
                nx, ny, nz = -nx, -ny, -nz
            ln = math.sqrt(nx * nx + ny * ny + nz * nz)
            d = (nx * lx + ny * ly + nz * lz) / ln
            color = base + (int(d * shades + 0.5) if d > 0 else 0)
            if tri_color is not None:
                color += tri_color[t] * SHADES
            _fill(sx[a], sy[a], vz[a], sx[b], sy[b], vz[b], sx[c], sy[c], vz[c], color, W, H, zbuf, cbuf)

    # 4. visible edges on top
    if edges:
        bias = 3.0 / scale
        for k, obj in enumerate(scene.objects):
            _, (ex, ey, ez) = views[k]
            if not ex:
                continue
            px = [ox + x * scale for x in ex]
            py = [oy - y * scale for y in ey]
            ev = obj.edge_verts
            for e in range(len(ev) - 1):
                for j in range(ev[e], ev[e + 1] - 1):
                    _line(px[j], py[j], ez[j], px[j + 1], py[j + 1], ez[j + 1], W, H, zbuf, cbuf, bias)

    if view is not None:
        def to_screen(p: Sequence[float]) -> Tuple[float, float, float]:
            return (ox + _dot(p, r) * scale, oy - _dot(p, u) * scale, _dot(p, f))  # type: ignore[arg-type]

        def depth(x: int, y: int) -> float:
            return zbuf[y * W + x] if 0 <= x < W and 0 <= y < H else math.inf

        view.update({"to_screen": to_screen, "depth": depth, "scale": scale})

    # 5. pixels
    rows = _background_rows(H, background)
    out = []
    for y in range(H):
        palette[0] = rows[y]
        out.append(b"".join([palette[c] for c in cbuf[y * W:(y + 1) * W]]))
    return b"".join(out)


def _project(points: Sequence[float], r: Vec, u: Vec, f: Vec) -> Tuple[List[float], List[float], List[float]]:
    if not len(points):
        return [], [], []
    px, py, pz = points[0::3], points[1::3], points[2::3]
    return ([x * r[0] + y * r[1] + z * r[2] for x, y, z in zip(px, py, pz)],
            [x * u[0] + y * u[1] + z * u[2] for x, y, z in zip(px, py, pz)],
            [x * f[0] + y * f[1] + z * f[2] for x, y, z in zip(px, py, pz)])


def _fill(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float, x2: float, y2: float, z2: float,
          color: int, W: int, H: int, zbuf: array, cbuf: array) -> None:
    """Scan-convert one triangle (screen coordinates, pixel centres at +0.5)."""
    if y1 < y0:
        x0, y0, z0, x1, y1, z1 = x1, y1, z1, x0, y0, z0
    if y2 < y0:
        x0, y0, z0, x2, y2, z2 = x2, y2, z2, x0, y0, z0
    if y2 < y1:
        x1, y1, z1, x2, y2, z2 = x2, y2, z2, x1, y1, z1
    area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
    if area == 0:
        return
    row0 = max(0, int(math.ceil(y0 - 0.5)))
    row1 = min(H - 1, int(math.ceil(y2 - 0.5)) - 1)
    if row0 > row1:
        return
    # depth is a plane over the screen: z = z0 + A (x - x0) + B (y - y0)
    A = ((z1 - z0) * (y2 - y0) - (z2 - z0) * (y1 - y0)) / area
    B = ((x1 - x0) * (z2 - z0) - (x2 - x0) * (z1 - z0)) / area
    # Every edge is evaluated from its upper end with the same arithmetic, so two triangles that
    # share an edge get exactly the same crossing and no pixel between them is missed.
    d02 = (x2 - x0) / (y2 - y0)
    d01 = (x1 - x0) / (y1 - y0) if y1 > y0 else 0.0
    d12 = (x2 - x1) / (y2 - y1) if y2 > y1 else 0.0
    for row in range(row0, row1 + 1):
        yc = row + 0.5
        xa = x0 + (yc - y0) * d02
        if yc < y1:
            xb = x0 + (yc - y0) * d01
        else:
            xb = x1 + (yc - y1) * d12
        if xa > xb:
            xa, xb = xb, xa
        c0 = int(math.ceil(xa - 0.5))
        c1 = int(math.ceil(xb - 0.5)) - 1
        if c0 < 0:
            c0 = 0
        if c1 >= W:
            c1 = W - 1
        if c0 > c1:
            continue
        z = z0 + A * (c0 + 0.5 - x0) + B * (yc - y0)
        start = row * W + c0
        for i in range(start, start + c1 - c0 + 1):
            if z < zbuf[i]:
                zbuf[i] = z
                cbuf[i] = color
            z += A


def _line(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float, W: int, H: int, zbuf: array,
          cbuf: array, bias: float) -> None:
    dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
    n = int(max(abs(dx), abs(dy))) + 1
    sx, sy, sz = dx / n, dy / n, dz / n
    x, y, z = x0, y0, z0
    for _ in range(n + 1):
        if 0 <= x < W and 0 <= y < H:
            i = int(y) * W + int(x)
            if z <= zbuf[i] + bias:
                cbuf[i] = 1
        x += sx
        y += sy
        z += sz


def render_png(scene: Scene, camera: Camera, width: int, height: int, background: str = "gradient",
               edges: bool = True, time_limit: Optional[float] = None) -> bytes:
    return encode_png(width, height, render(scene, camera, width, height, background, edges, time_limit=time_limit))
