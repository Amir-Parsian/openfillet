"""A rendered picture of the scene: appearances, an environment, shadows and reflections.

``raster.py`` draws what the copilot looks at: flat colours and edges, quickly. This module draws
what people show to others. It is still pure Python (it runs inside any FreeCAD and on servers
without a graphics card), so it works per pixel only where it has to:

1. The model is rasterised into a buffer of triangle numbers and depths at twice the picture's
   size (``raster._fill``).
2. Each pixel of the picture looks at its four samples. Where they belong to one face, the pixel
   is shaded once; on outlines every sample is, and the results are averaged, which is what
   smooths the edges.
3. Shading follows ``shading.py``: for a camera without perspective and lights that are far away,
   the light on a surface depends only on its normal, so the four colours of
   :meth:`~openfillet.scene.shading.Lighting.lobes` are cached per normal and a flat face costs one
   lookup. Normals are smooth within a face (and across creases of less than about 40 degrees in a
   mesh); the pattern is evaluated at the pixel's position on the part.
4. The first light casts shadows: a depth picture from the light decides which points on the model
   it reaches, and the same picture, blurred, is the shadow on the floor.
5. The floor is a plane under the model's lowest point that fades into the backdrop. A reflecting
   floor shows the model as a second camera sees it from below the floor.
6. Glass and other see-through parts are drawn over the finished picture, nearest surface only.

The camera is orthographic, like ``raster.py``'s. A picture of 1024 x 768 pixels takes a few
seconds for an ordinary part.
"""

from __future__ import annotations

import bisect
import math
import time
from array import array
from itertools import accumulate
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import shading
from .appearance_library import Surface
from .environment import PLAIN, Environment, ground_surface
from .model import Scene, SceneObject
from .png import encode_png
from .raster import GRADIENT_BOTTOM, GRADIENT_TOP, Camera, RenderTimeout, _fill, _project

Vec = Tuple[float, float, float]

SUPERSAMPLE = 2
SHADOW_MAP = 640  # pixels across the depth picture from the light
MAX_PIXELS = 1920 * 1200
CREASE = 0.766  # cos 40 degrees: sharper bends in a mesh stay sharp
FIT_MARGIN = 1.1
FIT_MARGIN_FLOOR = 1.3  # room for the shadow
FLOOR_FADE = (1.8, 5.0)  # the floor fades into the backdrop between these distances (in model radii)
SEE_THROUGH = 0.999  # below this opacity a part is drawn over the others


class _Material:
    __slots__ = ("cls", "metallic", "roughness", "clearcoat", "c1", "c2", "kind", "scale", "strength", "emission",
                 "axis", "ox", "oy", "oz", "opacity", "plain")

    def __init__(self, surface: Surface, bounds: Optional[Sequence[float]], opacity: float, cls: int) -> None:
        self.cls = cls << 33
        self.metallic, self.roughness, self.clearcoat = surface.metallic, surface.roughness, surface.clearcoat
        self.c1 = shading.to_linear(surface.color)
        self.c2 = shading.to_linear(surface.color2)
        self.kind = surface.pattern if surface.pattern and surface.strength > 0 else ""
        self.scale = max(surface.scale, 1e-6)
        self.strength = surface.strength
        self.emission = surface.emission
        b = bounds or (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.axis = surface.axis((b[3] - b[0], b[4] - b[1], b[5] - b[2]))
        self.ox, self.oy, self.oz = (b[0] + b[3]) / 2.0, (b[1] + b[4]) / 2.0, (b[2] + b[5]) / 2.0
        self.opacity = opacity
        self.plain = not self.kind and opacity >= SEE_THROUGH


class _Geometry:
    """The objects with what both cameras share: triangle numbers, materials and normals."""

    def __init__(self, objs: List[SceneObject]) -> None:
        self.objs = objs
        self.bases: List[int] = []
        base = 1  # 0 is the background
        for o in objs:
            self.bases.append(base)
            base += o.triangles
        classes: Dict[Tuple[float, float, float], int] = {}
        self.mats: List[_Material] = []
        for o in objs:
            self.mats.append(self.material(o.surface or Surface(color=o.color, color2=o.color), o.bounds(), o.opacity,
                                           classes))
        self.classes = classes
        self._normals: Dict[Tuple[int, int], Tuple[Optional[List[float]], int]] = {}

    @staticmethod
    def material(surface: Surface, bounds: Optional[Sequence[float]], opacity: float,
                 classes: Dict[Tuple[float, float, float], int]) -> _Material:
        key = (round(surface.metallic, 3), round(surface.roughness, 3), round(surface.clearcoat, 3))
        return _Material(surface, bounds, opacity, classes.setdefault(key, len(classes)))

    def group_normals(self, k: int, group: int) -> Tuple[Optional[List[float]], int]:
        """Smooth normals for the vertices of one face (of a whole mesh): (x, y, z per vertex, first
        vertex), or (None, 0) when the face is flat."""
        key = (k, group)
        hit = self._normals.get(key)
        if hit is not None:
            return hit
        obj = self.objs[k]
        if obj.faces:
            lo, hi = obj.face_tris[group], obj.face_tris[group + 1]
            v0, v1 = obj.face_verts[group], obj.face_verts[group + 1]
        else:
            lo, hi, v0, v1 = 0, obj.triangles, 0, len(obj.positions) // 3
        P, I = obj.positions, obj.indices
        acc = [0.0] * (3 * (v1 - v0))
        first: Optional[Vec] = None
        planar = True
        try:
            for t in range(3 * lo, 3 * hi, 3):
                a, b, c = I[t] * 3, I[t + 1] * 3, I[t + 2] * 3
                e1x, e1y, e1z = P[b] - P[a], P[b + 1] - P[a + 1], P[b + 2] - P[a + 2]
                e2x, e2y, e2z = P[c] - P[a], P[c + 1] - P[a + 1], P[c + 2] - P[a + 2]
                nx, ny, nz = e1y * e2z - e1z * e2y, e1z * e2x - e1x * e2z, e1x * e2y - e1y * e2x
                ln = math.sqrt(nx * nx + ny * ny + nz * nz)
                if ln < 1e-30:
                    continue
                if first is None:
                    first = (nx / ln, ny / ln, nz / ln)
                elif planar and (nx * first[0] + ny * first[1] + nz * first[2]) / ln < 0.99999:
                    planar = False
                for v in (a, b, c):
                    j = v - 3 * v0
                    acc[j] += nx
                    acc[j + 1] += ny
                    acc[j + 2] += nz
        except IndexError:  # a face whose triangles use another face's points: leave it flat
            planar = True
        result: Tuple[Optional[List[float]], int] = (None, 0)
        if not planar:
            for j in range(0, len(acc), 3):
                ln = math.sqrt(acc[j] * acc[j] + acc[j + 1] * acc[j + 1] + acc[j + 2] * acc[j + 2])
                if ln > 0:
                    acc[j] /= ln
                    acc[j + 1] /= ln
                    acc[j + 2] /= ln
            result = (acc, v0)
        self._normals[key] = result
        return result


class _Shadow:
    """What the first light sees: which points it reaches, and the soft shadow it leaves on the floor."""

    def __init__(self, geo: _Geometry, towards_light: Vec, softness: float, deadline: Optional[float]) -> None:
        r, u, f = Camera(towards_light, (0.0, 0.0, 1.0)).basis()
        self.r, self.u, self.f = r, u, f
        casters = [(o, _project(o.positions, r, u, f)) for o in geo.objs if o.opacity >= 0.5 and o.triangles]
        xs = [m(v[0]) for _o, v in casters for m in (min, max)]
        ys = [m(v[1]) for _o, v in casters for m in (min, max)]
        span = max(max(xs) - min(xs), max(ys) - min(ys), 1e-6)
        pad = span * (0.06 + 0.12 * softness)
        n = self.n = SHADOW_MAP
        self.scale = scale = n / (span + 2 * pad)
        self.ox = n / 2.0 - (min(xs) + max(xs)) / 2.0 * scale
        self.oy = n / 2.0 + (min(ys) + max(ys)) / 2.0 * scale
        texel = 1.0 / scale
        self.offset = 1.5 * texel  # along the normal, against stripes on surfaces the light grazes
        self.bias = 1.0 * texel
        self.zbuf = zbuf = array("d", [math.inf]) * (n * n)
        seen = array("B", [0]) * (n * n)
        ox, oy = self.ox, self.oy
        for obj, (vx, vy, vz) in casters:
            sx = [ox + x * scale for x in vx]
            sy = [oy - y * scale for y in vy]
            it = iter(obj.indices)
            for count, (a, b, c) in enumerate(zip(it, it, it)):
                if deadline is not None and not count & 2047 and time.monotonic() > deadline:
                    raise RenderTimeout("rendering took too long")
                _fill(sx[a], sy[a], vz[a], sx[b], sy[b], vz[b], sx[c], sy[c], vz[c], 1, n, n, zbuf, seen)
        # the floor's shadow: where the light is blocked at all, at half the size, blurred
        m = self.m = n // 2
        rows = []
        for y in range(0, n, 2):
            top, bottom = seen[y * n:(y + 1) * n], seen[(y + 1) * n:(y + 2) * n]
            rows.append([float(a | b | c | d) for a, b, c, d in zip(top[0::2], top[1::2], bottom[0::2], bottom[1::2])])
        radius = max(1, int(round((0.004 + 0.05 * softness) * m)))
        for _ in (0, 1):  # two box blurs: close to a Gaussian
            rows = [_box_blur(row, radius) for row in rows]
            rows = [list(col) for col in zip(*[_box_blur(list(col), radius) for col in zip(*rows)])]
        self.mask = [v for row in rows for v in row]

    def occlusion(self, px: float, py: float, pz: float, nx: float, ny: float, nz: float) -> float:
        """How much of the first light is blocked at a point on the model (0 to 1)."""
        o = self.offset
        px += nx * o
        py += ny * o
        pz += nz * o
        r, u, f = self.r, self.u, self.f
        x = self.ox + (px * r[0] + py * r[1] + pz * r[2]) * self.scale - 0.5
        y = self.oy - (px * u[0] + py * u[1] + pz * u[2]) * self.scale - 0.5
        ix, iy = int(x), int(y)
        n = self.n
        if x < 0 or y < 0 or ix >= n - 1 or iy >= n - 1:
            return 0.0
        d = px * f[0] + py * f[1] + pz * f[2] - self.bias
        z = self.zbuf
        i = iy * n + ix
        a = 1.0 if z[i] < d else 0.0
        b = 1.0 if z[i + 1] < d else 0.0
        c = 1.0 if z[i + n] < d else 0.0
        e = 1.0 if z[i + n + 1] < d else 0.0
        fx, fy = x - ix, y - iy
        a += (b - a) * fx
        c += (e - c) * fx
        return a + (c - a) * fy

    def on_floor(self, px: float, py: float, pz: float) -> float:
        """How dark the shadow on the floor is at a point (0 to 1)."""
        r, u = self.r, self.u
        x = (self.ox + (px * r[0] + py * r[1] + pz * r[2]) * self.scale) * 0.5 - 0.5
        y = (self.oy - (px * u[0] + py * u[1] + pz * u[2]) * self.scale) * 0.5 - 0.5
        ix, iy = int(x), int(y)
        m = self.m
        if x < 0 or y < 0 or ix >= m - 1 or iy >= m - 1:
            return 0.0
        k = self.mask
        i = iy * m + ix
        fx, fy = x - ix, y - iy
        a = k[i] + (k[i + 1] - k[i]) * fx
        c = k[i + m] + (k[i + m + 1] - k[i + m]) * fx
        return a + (c - a) * fy


def _box_blur(row: List[float], radius: int) -> List[float]:
    n = len(row)
    sums = [0.0] + list(accumulate(row))
    width = 2 * radius + 1
    return [(sums[min(n, i + radius + 1)] - sums[max(0, i - radius)]) / width for i in range(n)]


class _Frame:
    """One camera's view of the geometry: the triangle buffer and how to shade a point in it."""

    def __init__(self, geo: _Geometry, basis: Tuple[Vec, Vec, Vec], lighting: shading.Lighting, ox: float, oy: float,
                 scale: float, width: int, height: int, mirrored: bool, pixel: float) -> None:
        self.geo = geo
        self.r, self.u, self.f = basis
        self.lighting = lighting
        self.view = lighting.view
        self.ox, self.oy, self.scale = ox, oy, scale
        self.W, self.H = width, height
        self.mirrored = mirrored
        self.pixel = pixel  # mm per pixel of the finished picture
        self.views = [_project(o.positions, *basis) for o in geo.objs]
        self.zbuf = array("d")
        self.ibuf = array("I")
        self.records: Dict[int, tuple] = {}
        self.lobes: Dict[int, tuple] = {}
        self.shadow: Optional[_Shadow] = None
        self.shadow_strength = 0.0

    def rasterise(self, which: Sequence[bool], deadline: Optional[float]) -> None:
        """Fill the buffers with the triangle in front at every sample (number 0: none)."""
        W, H, ox, oy, scale = self.W, self.H, self.ox, self.oy, self.scale
        self.zbuf = zbuf = array("d", [math.inf]) * (W * H)
        self.ibuf = ibuf = array("I", [0]) * (W * H)
        front = -1.0 if self.mirrored else 1.0
        count = 0
        for k, obj in enumerate(self.geo.objs):
            if not which[k]:
                continue
            vx, vy, vz = self.views[k]
            sx = [ox + x * scale for x in vx]
            sy = [oy - y * scale for y in vy]
            closed = obj.closed
            it = iter(obj.indices)
            for number, (a, b, c) in enumerate(zip(it, it, it), self.geo.bases[k]):
                count += 1
                if deadline is not None and not count & 2047 and time.monotonic() > deadline:
                    raise RenderTimeout("rendering took too long")
                ax, ay = sx[a], sy[a]
                # the picture's y points down, so a triangle seen from outside has a negative area
                area = ((sx[b] - ax) * (sy[c] - ay) - (sx[c] - ax) * (sy[b] - ay)) * front
                if area >= 0 and (closed or area == 0):
                    continue
                _fill(ax, ay, vz[a], sx[b], sy[b], vz[b], sx[c], sy[c], vz[c], number, W, H, zbuf, ibuf)

    def position(self, x: float, y: float, z: float) -> Vec:
        r, u, f = self.r, self.u, self.f
        X = (x - self.ox) / self.scale
        Y = (self.oy - y) / self.scale
        return (X * r[0] + Y * u[0] + z * f[0], X * r[1] + Y * u[1] + z * f[1], X * r[2] + Y * u[2] + z * f[2])

    def _record(self, number: int) -> tuple:
        """What shading a triangle needs, worked out when it first shows: (face, material, kind, ...).
        Kind 0 is a flat face in one colour (its colours are ready), 1 a flat face with a pattern, 2 a
        curved one (the normal as a function of the position in the picture)."""
        geo = self.geo
        k = bisect.bisect_right(geo.bases, number) - 1
        obj = geo.objs[k]
        t = number - geo.bases[k]
        mat = geo.mats[k]
        I, P = obj.indices, obj.positions
        a, b, c = I[3 * t], I[3 * t + 1], I[3 * t + 2]
        ax, ay, az = P[3 * a], P[3 * a + 1], P[3 * a + 2]
        e1x, e1y, e1z = P[3 * b] - ax, P[3 * b + 1] - ay, P[3 * b + 2] - az
        e2x, e2y, e2z = P[3 * c] - ax, P[3 * c + 1] - ay, P[3 * c + 2] - az
        gx, gy, gz = e1y * e2z - e1z * e2y, e1z * e2x - e1x * e2z, e1x * e2y - e1y * e2x
        ln = math.sqrt(gx * gx + gy * gy + gz * gz)
        vx, vy, vz = self.view
        if ln < 1e-30:
            gx, gy, gz, ln = vx, vy, vz, 1.0
        sign = 1.0 if gx * vx + gy * vy + gz * vz >= 0 else -1.0  # the side that is seen
        gx, gy, gz = gx / ln * sign, gy / ln * sign, gz / ln * sign
        group = bisect.bisect_right(obj.face_tris, t) - 1 if obj.faces else 0
        face = (k << 24) | (group & 0xFFFFFF)
        smooth, v0 = geo.group_normals(k, group)
        if smooth is not None:
            corners = []
            bent = False
            for v in (a, b, c):
                j = 3 * (v - v0)
                nx, ny, nz = smooth[j] * sign, smooth[j + 1] * sign, smooth[j + 2] * sign
                d = nx * gx + ny * gy + nz * gz
                if d < CREASE:
                    nx, ny, nz = gx, gy, gz
                elif d < 0.999999:
                    bent = True
                corners.append((nx, ny, nz))
            if bent:
                sx, sy, _sz = self.views[k]
                xa, ya = self.ox + sx[a] * self.scale, self.oy - sy[a] * self.scale
                bx, by = self.ox + sx[b] * self.scale - xa, self.oy - sy[b] * self.scale - ya
                cx, cy = self.ox + sx[c] * self.scale - xa, self.oy - sy[c] * self.scale - ya
                det = bx * cy - cx * by
                if abs(det) > 1e-12:
                    na, nb, nc = corners
                    coef = [xa, ya]
                    for i in (0, 1, 2):
                        db, dc = nb[i] - na[i], nc[i] - na[i]
                        coef += [na[i], (db * cy - dc * by) / det, (bx * dc - cx * db) / det]
                    return (face, mat, 2, tuple(coef))
        n = (gx, gy, gz)
        lobes = self.lighting.lobes(n, mat.metallic, mat.roughness, mat.clearcoat)
        if not mat.plain:
            return (face, mat, 1, n, lobes)
        c1, glow = mat.c1, mat.emission
        rest = tuple(lobes[i] + c1[i] * (lobes[3 + i] + glow) for i in (0, 1, 2))
        key = tuple(lobes[6 + i] + c1[i] * lobes[9 + i] for i in (0, 1, 2))
        return (face, mat, 0, n, rest, key if max(key) > 0 else None)

    def face(self, number: int) -> int:
        rec = self.records.get(number)
        if rec is None:
            rec = self.records[number] = self._record(number)
        return rec[0]

    def shade(self, number: int, x: float, y: float, z: float, split: bool = False) -> tuple:
        """The light from the surface at a sample, linear RGB. With ``split`` also its mirror-like part
        (highlights and reflections) on its own, for see-through parts."""
        rec = self.records.get(number)
        if rec is None:
            rec = self.records[number] = self._record(number)
        mat = rec[1]
        kind = rec[2]
        shadow = self.shadow
        if kind == 0:
            rest, key = rec[4], rec[5]
            if key is None:
                return rest
            s = 1.0
            if shadow is not None:
                n = rec[3]
                p = self.position(x, y, z)
                s = 1.0 - self.shadow_strength * shadow.occlusion(p[0], p[1], p[2], n[0], n[1], n[2])
            return (rest[0] + s * key[0], rest[1] + s * key[1], rest[2] + s * key[2])
        if kind == 1:
            nx, ny, nz = rec[3]
            lobes = rec[4]
        else:
            xa, ya, n0x, axx, axy, n0y, ayx, ayy, n0z, azx, azy = rec[3]
            dx, dy = x - xa, y - ya
            nx = n0x + axx * dx + axy * dy
            ny = n0y + ayx * dx + ayy * dy
            nz = n0z + azx * dx + azy * dy
            inv = nx * nx + ny * ny + nz * nz
            inv = 1.0 / math.sqrt(inv) if inv > 1e-20 else 0.0
            nx *= inv
            ny *= inv
            nz *= inv
            slot = mat.cls | (int(nx * 1023.0 + 1024.0) << 22) | (int(ny * 1023.0 + 1024.0) << 11) | int(
                nz * 1023.0 + 1024.0)
            lobes = self.lobes.get(slot)
            if lobes is None:
                lobes = self.lobes[slot] = self.lighting.lobes((nx, ny, nz), mat.metallic, mat.roughness, mat.clearcoat)
        ar, ag, ab, br, bg, bb, kr, kg, kb, lr, lg, lb = lobes
        lit = kr + kg + kb + lr + lg + lb > 0
        c = mat.c1
        if mat.kind or (lit and shadow is not None):
            px, py, pz = self.position(x, y, z)
            if mat.kind:
                t = mat.strength * shading.pattern(mat.kind, px - mat.ox, py - mat.oy, pz - mat.oz, nx, ny, nz,
                                                   mat.scale, mat.axis, self.pixel)
                c2 = mat.c2
                c = (c[0] + (c2[0] - c[0]) * t, c[1] + (c2[1] - c[1]) * t, c[2] + (c2[2] - c[2]) * t)
            s = 1.0 - self.shadow_strength * shadow.occlusion(px, py, pz, nx, ny, nz) if lit and shadow is not None else 1.0
        else:
            s = 1.0
        glow = mat.emission
        if split:
            mirror = (ar + s * kr, ag + s * kg, ab + s * kb)
            return ((mirror[0] + c[0] * (br + glow + s * lr), mirror[1] + c[1] * (bg + glow + s * lg),
                     mirror[2] + c[2] * (bb + glow + s * lb)), mirror)
        return (ar + s * kr + c[0] * (br + glow + s * lr), ag + s * kg + c[1] * (bg + glow + s * lg),
                ab + s * kb + c[2] * (bb + glow + s * lb))


def _fit(geo: _Geometry, camera: Camera, basis: Tuple[Vec, Vec, Vec], aspect: float, margin: float,
         views: List[Tuple[List[float], List[float], List[float]]]) -> Tuple[float, float, float]:
    """(centre x, centre y, visible height) in the camera's coordinates."""
    r, u, _f = basis
    if camera.height > 0:
        c = camera.center
        return (c[0] * r[0] + c[1] * r[1] + c[2] * r[2], c[0] * u[0] + c[1] * u[1] + c[2] * u[2], camera.height)
    xs = [m(v[0]) for v in views if v[0] for m in (min, max)] or [-1.0, 1.0]
    ys = [m(v[1]) for v in views if v[1] for m in (min, max)] or [-1.0, 1.0]
    return ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2,
            max(max(ys) - min(ys), (max(xs) - min(xs)) / aspect, 1e-6) * margin)


def _backdrop(env: Environment, height: int, background: str) -> List[Tuple[float, float, float]]:
    """The backdrop's colour for every row of the picture (sRGB, 0 to 1)."""
    if env.background is not None:
        top, bottom = env.background
    elif background == "white":
        top = bottom = (1.0, 1.0, 1.0)
    else:
        top, bottom = [tuple(c / 255.0 for c in rgb) for rgb in (GRADIENT_TOP, GRADIENT_BOTTOM)]
    return [tuple(a + (b - a) * (y / max(1, height - 1)) for a, b in zip(top, bottom)) for y in range(height)]


def render(scene: Scene, camera: Camera, width: int, height: int, env: Environment = PLAIN,
           background: str = "gradient", time_limit: Optional[float] = None,
           stats: Optional[Dict[str, Any]] = None) -> bytes:
    """Render ``scene`` in ``env`` to packed RGB rows. A camera with ``height`` 0 is fitted to the model.

    ``background`` ("gradient" or "white") is the backdrop of the plain environment; the others bring
    their own. Raises :class:`~openfillet.scene.raster.RenderTimeout` after ``time_limit`` seconds."""
    W, H = int(width), int(height)
    if W < 1 or H < 1 or W * H > MAX_PIXELS:
        raise ValueError("a picture can have up to %d pixels" % MAX_PIXELS)
    deadline = time.monotonic() + time_limit if time_limit else None
    backdrop = _backdrop(env, H, background)
    objs = [o for o in scene.objects if o.triangles]
    if not objs:
        return b"".join(bytes(int(c * 255 + 0.5) for c in row) * W for row in backdrop)

    S = SUPERSAMPLE
    geo = _Geometry(objs)
    basis = r, u, f = camera.basis()
    box = scene.bounds() or (-1.0, -1.0, -1.0, 1.0, 1.0, 1.0)
    centre = ((box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2)
    radius = max(math.sqrt((box[3] - box[0]) ** 2 + (box[4] - box[1]) ** 2 + (box[5] - box[2]) ** 2) / 2, 1e-6)
    floor_z = box[2]
    floor = env.ground if f[2] < -0.02 else None  # seen from above only
    lighting = shading.Lighting(env, r, u, f, 2 * radius)

    probe = _Frame(geo, basis, lighting, 0.0, 0.0, 1.0, 1, 1, False, 1.0)
    cx, cy, view_h = _fit(geo, camera, basis, W / H, FIT_MARGIN_FLOOR if floor is not None else FIT_MARGIN, probe.views)
    scale = H * S / view_h  # samples per mm
    main = _Frame(geo, basis, lighting, W * S / 2.0 - cx * scale, H * S / 2.0 + cy * scale, scale, W * S, H * S, False,
                  view_h / H)
    main.views = probe.views
    solid = [o.opacity >= SEE_THROUGH for o in objs]
    main.rasterise(solid, deadline)

    glass: Optional[_Frame] = None
    if not all(solid):
        glass = _Frame(geo, basis, lighting, main.ox, main.oy, scale, W * S, H * S, False, view_h / H)
        glass.views = probe.views
        glass.rasterise([not s for s in solid], deadline)

    shadow: Optional[_Shadow] = None
    if env.shadow > 0 and env.lights:
        shadow = _Shadow(geo, env.lights[0].direction, env.shadow_softness, deadline)
        main.shadow = shadow
        main.shadow_strength = env.shadow
        if glass is not None:
            glass.shadow, glass.shadow_strength = shadow, env.shadow

    # the floor: its surface, and what it mirrors
    floor_mat = floor_lobes = None
    mirror: Optional[_Frame] = None
    reflection = 0.0
    if floor is not None:
        surface = ground_surface(floor, 2 * radius)
        floor_mat = geo.material(surface, (centre[0], centre[1], floor_z, centre[0], centre[1], floor_z), 1.0, {})
        floor_lobes = lighting.lobes((0.0, 0.0, 1.0), surface.metallic, surface.roughness, surface.clearcoat)
        reflection = floor.reflection
        if reflection > 0.02:
            flip = lambda v: (v[0], v[1], -v[2])  # noqa: E731
            below = shading.Lighting(env, r, u, f, 2 * radius, view=(-f[0], -f[1], f[2]))
            s1 = scale / S
            mirror = _Frame(geo, (flip(r), flip(u), flip(f)), below, main.ox / S + 2 * floor_z * r[2] * s1,
                            main.oy / S - 2 * floor_z * u[2] * s1, s1, W, H, True, view_h / H)
            mirror.rasterise([o.opacity >= 0.5 for o in objs], deadline)

    exposure = env.exposure
    pattern = shading.pattern
    pixel = view_h / H
    fade_in, fade_out = FLOOR_FADE[0] * radius, FLOOR_FADE[1] * radius
    ox, oy = main.ox, main.oy
    W2 = W * S
    ibuf, zbuf = main.ibuf, main.zbuf
    shade, face = main.shade, main.face
    floor_light = shadow is not None and env.lights[0].direction[2] > 0.05

    def floor_at(x: float, y: float, row: Tuple[float, float, float]) -> Tuple[float, float, float]:
        """The light from the floor at a point of the (supersampled) picture; ``row`` is the backdrop there."""
        X = (x - ox) / scale
        Y = (oy - y) / scale
        t = (floor_z - (X * r[2] + Y * u[2])) / f[2]
        px, py = X * r[0] + Y * u[0] + t * f[0], X * r[1] + Y * u[1] + t * f[1]
        dist = math.sqrt((px - centre[0]) ** 2 + (py - centre[1]) ** 2)
        if dist >= fade_out:
            return row
        m = floor_mat
        c = m.c1  # type: ignore[union-attr]
        if m.kind:  # type: ignore[union-attr]
            k = m.strength * pattern(m.kind, px - m.ox, py - m.oy, 0.0, 0.0, 0.0, 1.0, m.scale, m.axis, pixel)  # type: ignore[union-attr]
            c2 = m.c2  # type: ignore[union-attr]
            c = (c[0] + (c2[0] - c[0]) * k, c[1] + (c2[1] - c[1]) * k, c[2] + (c2[2] - c[2]) * k)
        s = 1.0 - env.shadow * shadow.on_floor(px, py, floor_z) if floor_light else 1.0  # type: ignore[union-attr]
        L = floor_lobes
        out = [(L[i] + s * L[6 + i] + c[i] * (L[3 + i] + s * L[9 + i])) * exposure for i in (0, 1, 2)]  # type: ignore[index]
        if mirror is not None:
            mx, my = int(x / S), int(y / S)
            j = my * W + mx
            number = mirror.ibuf[j] if 0 <= mx < W and 0 <= my < H else 0
            if number:
                mz = mirror.zbuf[j]
                seen = mirror.shade(number, mx + 0.5, my + 0.5, mz)
                k = reflection * math.exp(-1.5 * max(0.0, mirror.position(mx + 0.5, my + 0.5, mz)[2] - floor_z) / radius)
                out = [out[i] + (seen[i] * exposure - out[i]) * k for i in (0, 1, 2)]
        if dist > fade_in:
            w = (dist - fade_in) / (fade_out - fade_in)
            w = w * w * (3.0 - 2.0 * w)
            return (out[0] + (row[0] - out[0]) * w, out[1] + (row[1] - out[1]) * w, out[2] + (row[2] - out[2]) * w)
        return (out[0], out[1], out[2])

    # Light is added up as it is (linear) and turned into a colour at the very end; the backdrop's colours
    # are turned into the light that gives them, so that it blends with the floor and with outlines.
    tone = shading.tone
    rows = []
    for y in range(H):
        if deadline is not None and time.monotonic() > deadline:
            raise RenderTimeout("rendering took longer than %g seconds" % time_limit)
        y2 = y * S
        top, bottom = ibuf[y2 * W2:(y2 + 1) * W2], ibuf[(y2 + 1) * W2:(y2 + 2) * W2]
        if glass is not None:
            g0 = glass.ibuf[y2 * W2:(y2 + 1) * W2]
            g1 = glass.ibuf[(y2 + 1) * W2:(y2 + 2) * W2]
            gz0 = glass.zbuf[y2 * W2:(y2 + 1) * W2]
            gz1 = glass.zbuf[(y2 + 1) * W2:(y2 + 2) * W2]
            see_through = any(g0) or any(g1)
        else:
            see_through = False
        if floor is None and not see_through and not any(top) and not any(bottom):
            rows.append(bytes(int(c * 255 + 0.5) for c in backdrop[y]) * W)
            continue
        bg = tuple(shading.untone(c) for c in backdrop[y])
        ztop, zbottom = zbuf[y2 * W2:(y2 + 1) * W2], zbuf[(y2 + 1) * W2:(y2 + 2) * W2]
        out = bytearray(W * 3)
        j = 0
        yc = y2 + 1.0
        for x2 in range(0, W2, 2):
            a, b, c, d = top[x2], top[x2 + 1], bottom[x2], bottom[x2 + 1]
            if a == b and a == c and a == d:
                if a:
                    R, G, B = shade(a, x2 + 1.0, yc, (ztop[x2] + ztop[x2 + 1] + zbottom[x2] + zbottom[x2 + 1]) * 0.25)
                    R *= exposure
                    G *= exposure
                    B *= exposure
                elif floor is not None:
                    R, G, B = floor_at(x2 + 1.0, yc, bg)
                else:
                    R, G, B = bg
            else:
                # an outline: every face in the pixel is shaded once and weighted by its samples
                R = G = B = 0.0
                done: Dict[int, tuple] = {}
                for number, sx, sy, z in ((a, x2 + 0.5, y2 + 0.5, ztop[x2]), (b, x2 + 1.5, y2 + 0.5, ztop[x2 + 1]),
                                          (c, x2 + 0.5, y2 + 1.5, zbottom[x2]), (d, x2 + 1.5, y2 + 1.5, zbottom[x2 + 1])):
                    group = face(number) if number else 0
                    col = done.get(group)
                    if col is None:
                        if number:
                            lin = shade(number, sx, sy, z)
                            # a bright highlight on an outline would outweigh its neighbours
                            col = (min(lin[0] * exposure, 2.0), min(lin[1] * exposure, 2.0), min(lin[2] * exposure, 2.0))
                        elif floor is not None:
                            col = floor_at(x2 + 1.0, yc, bg)
                        else:
                            col = bg
                        done[group] = col
                    R += col[0]
                    G += col[1]
                    B += col[2]
                R *= 0.25
                G *= 0.25
                B *= 0.25
            if see_through:
                front = [(n, x2 + ex, y2 + ey, z) for n, z, zo, ex, ey in (
                    (g0[x2], gz0[x2], ztop[x2], 0.5, 0.5), (g0[x2 + 1], gz0[x2 + 1], ztop[x2 + 1], 1.5, 0.5),
                    (g1[x2], gz1[x2], zbottom[x2], 0.5, 1.5), (g1[x2 + 1], gz1[x2 + 1], zbottom[x2 + 1], 1.5, 1.5))
                    if n and z < zo]
                if front:
                    # the part's own colour covers what is behind it by its opacity; what it mirrors is added
                    number, sx, sy, z = front[0]
                    total, shine = glass.shade(number, sx, sy, z, split=True)  # type: ignore[union-attr]
                    opacity = glass.records[number][1].opacity  # type: ignore[union-attr]
                    cover = len(front) * 0.25
                    keep = 1.0 - opacity * cover
                    R = R * keep + cover * exposure * (opacity * (total[0] - shine[0]) + min(shine[0], 2.0))
                    G = G * keep + cover * exposure * (opacity * (total[1] - shine[1]) + min(shine[1], 2.0))
                    B = B * keep + cover * exposure * (opacity * (total[2] - shine[2]) + min(shine[2], 2.0))
            out[j] = int(tone(R) * 255.0 + 0.5)
            out[j + 1] = int(tone(G) * 255.0 + 0.5)
            out[j + 2] = int(tone(B) * 255.0 + 0.5)
            j += 3
        rows.append(bytes(out))
    if stats is not None:
        stats.update({"triangles": sum(o.triangles for o in objs), "shadows": shadow is not None,
                      "floor": floor is not None, "reflections": mirror is not None, "mm_per_pixel": pixel})
    return b"".join(rows)


def render_png(scene: Scene, camera: Camera, width: int, height: int, env: Environment = PLAIN,
               background: str = "gradient", time_limit: Optional[float] = None) -> bytes:
    return encode_png(width, height, render(scene, camera, width, height, env, background, time_limit))
