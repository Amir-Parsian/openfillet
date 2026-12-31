"""How a surface is shaded: the light on it and the pattern in it.

This is the reference for both renderers. ``scene/render.py`` calls it for every pixel of a
rendered picture; ``web/static/viewer.js`` has the same formulas in its fragment shader, with the
same noise table, so the browser's 3D view and a rendered picture agree.

**Light.** Colours are worked out in linear light and turned into sRGB at the end
(:func:`tone`). A surface has an albedo ``c`` (its colour), ``metallic``, ``roughness``,
``clearcoat`` and ``emission``. What reaches the eye is

* from every light: a diffuse part ``c (1 - metallic) N.L`` and a GGX highlight whose colour is
  ``F0 = 0.04 (1 - metallic) + c metallic`` rising to white at grazing angles (Schlick);
* from the surroundings: the sky's soft light on the diffuse part (zenith colour from above,
  floor colour from below) and a reflection of the sky in the direction of the mirrored view,
  blurred by roughness;
* a second, sharp highlight and reflection for a clearcoat, and ``c emission`` for a glow.

Everything is linear in ``c``, so for one normal the result is ``A + c B``, split further into the
part that the first light gives (it is the one that casts shadows) and the rest. :meth:`Lighting.lobes`
returns those four colours; they depend only on the normal and on (metallic, roughness, clearcoat),
which is what lets the picture renderer cache them.

**Pattern.** A pattern is a number from 0 (the colour) to 1 (the second colour) computed from the
position on the part, in millimetres, so nothing has to be unwrapped: see :func:`pattern`. Detail
smaller than a pixel fades to the pattern's average instead of flickering.

Standard library only; nothing here imports FreeCAD.
"""

from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

from .appearance_library import PATTERNS
from .environment import CAMERA_LIGHT, Environment, ground_surface

Vec = Tuple[float, float, float]
RGB = Tuple[float, float, float]

GAMMA = 2.2
MIN_ALPHA = 0.02  # the smallest highlight: lights are not points
COAT_ALPHA = 0.02
SPEC_MAX = 8.0  # a highlight is clipped to white anyway; this keeps single pixels from sparkling
SHOULDER = 0.8  # tone curve: linear up to here, then rolling off
WHITE = 1.2  # ... and white from here
GLOW = 0.6  # how bright the patch of sky around a light is, and how wide (the exponent)
GLOW_POWER = 12
PANELS = 0.5  # how much darker the reflected surroundings are to the sides of the main light

NOISE_SIZE = 256
NOISE_SEED = 20240229

# pattern -> (size of its finest detail in units of the pattern's scale, its average value)
PATTERN_DETAIL = {"wood": (0.5, 0.42), "brushed": (0.3, 0.5), "marble": (0.12, 0.13), "speckle": (0.6, 0.48),
                  "flakes": (1.0, 0.07), "weave": (0.5, 0.45), "layers": (0.5, 0.33), "grid": (1.0, 0.05),
                  "leather": (0.3, 0.12)}

_noise: Optional[bytes] = None


def noise_table() -> bytes:
    """256 x 256 bytes of noise (row-major), from a linear congruential generator that viewer.js repeats."""
    global _noise
    if _noise is None:
        out = bytearray(NOISE_SIZE * NOISE_SIZE)
        x = NOISE_SEED
        for i in range(len(out)):
            x = (x * 1664525 + 1013904223) & 0xFFFFFFFF
            out[i] = x >> 24
        _noise = bytes(out)
    return _noise


def vnoise(x: float, y: float, z: float) -> float:
    """Smooth noise from 0 to 1 that changes once per unit. The z layers are the same table shifted by
    (37, 17), so the shader gets it from two texture lookups."""
    T = _noise or noise_table()
    ix = math.floor(x)
    iy = math.floor(y)
    iz = math.floor(z)
    fx = x - ix
    fy = y - iy
    fz = z - iz
    fx = fx * fx * (3.0 - 2.0 * fx)
    fy = fy * fy * (3.0 - 2.0 * fy)
    fz = fz * fz * (3.0 - 2.0 * fz)
    x0 = (ix + 37 * iz) & 255
    y0 = (iy + 17 * iz) & 255
    x1 = (x0 + 1) & 255
    y1 = (y0 + 1) & 255
    a = T[y0 * 256 + x0]
    b = T[y1 * 256 + x0]
    a += (T[y0 * 256 + x1] - a) * fx
    b += (T[y1 * 256 + x1] - b) * fx
    lower = a + (b - a) * fy
    x0 = (x0 + 37) & 255
    y0 = (y0 + 17) & 255
    x1 = (x0 + 1) & 255
    y1 = (y0 + 1) & 255
    a = T[y0 * 256 + x0]
    b = T[y1 * 256 + x0]
    a += (T[y0 * 256 + x1] - a) * fx
    b += (T[y1 * 256 + x1] - b) * fx
    upper = a + (b - a) * fy
    return (lower + (upper - lower) * fz) / 255.0


def cell_noise(ix: int, iy: int, iz: int) -> float:
    """One value from 0 to 1 per unit cell."""
    T = _noise or noise_table()
    return T[((iy + 17 * iz) & 255) * 256 + ((ix + 37 * iz) & 255)] / 255.0


def _smoothstep(e0: float, e1: float, x: float) -> float:
    t = (x - e0) / (e1 - e0)
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return t * t * (3.0 - 2.0 * t)


def pattern(kind: str, px: float, py: float, pz: float, nx: float, ny: float, nz: float, scale: float, axis: int,
            pixel: float) -> float:
    """The pattern's value (0: the colour, 1: the second colour) at a point.

    ``px, py, pz`` is the position relative to the pattern's origin (the middle of the part) in mm,
    ``nx, ny, nz`` the surface normal (flat patterns are laid on the side of the part that faces it),
    ``scale`` the pattern's size in mm, ``axis`` the direction it runs along (``Surface.axis``) and
    ``pixel`` the size of a pixel there in mm.
    """
    detail, mean = PATTERN_DETAIL[kind]
    fade = (detail * scale / pixel - 1.0) * 0.5 if pixel > 0 else 1.0
    if fade <= 0.0:
        return mean
    # u, v across the grain and w along it
    if axis == 0:
        u, v, w = py / scale, pz / scale, px / scale
    elif axis == 1:
        u, v, w = pz / scale, px / scale, py / scale
    else:
        u, v, w = px / scale, py / scale, pz / scale

    if kind == "wood":
        # growth rings around a centre well outside the part, so a board shows arcs, not circles
        u += 17.3
        v += 9.1
        r = math.sqrt(u * u + v * v) + 1.8 * (vnoise(u * 0.35, v * 0.35, w * 0.06) - 0.5) \
            + 0.25 * vnoise(u * 1.7, v * 1.7, w * 0.15)
        ring = r - math.floor(r)
        t = _smoothstep(0.0, 0.75, ring) * (1.0 - _smoothstep(0.82, 1.0, ring))
        t = t * 0.8 + 0.3 * (vnoise(u * 9.0, v * 9.0, w * 0.35) - 0.5)  # fibres
    elif kind == "brushed":
        t = vnoise(u * 2.2, v * 2.2, w * 0.03) * 0.65 + vnoise(u * 6.0, v * 6.0, w * 0.08) * 0.35
    elif kind == "marble":
        n = vnoise(u, v, w) * 0.5 + vnoise(u * 2.03, v * 2.03, w * 2.03) * 0.3 + vnoise(u * 4.1, v * 4.1, w * 4.1) * 0.2
        vein = abs(math.sin((u + v * 0.6 + w * 0.4) * 1.2 + n * 5.5))
        t = (1.0 - vein) ** 5 * 0.9 + 0.35 * (n - 0.45)
    elif kind == "speckle":
        t = _smoothstep(0.35, 0.65, vnoise(u, v, w) * 0.6 + vnoise(u * 2.7 + 11.3, v * 2.7 + 11.3, w * 2.7 + 11.3) * 0.4)
    elif kind == "flakes":
        h = cell_noise(math.floor(u), math.floor(v), math.floor(w))
        t = (h - 0.86) / 0.14 if h > 0.86 else 0.0
    elif kind == "layers":
        f = w - math.floor(w)
        t = (abs(f - 0.5) * 2.0) ** 2
    elif kind == "leather":
        t = 1.0 - _smoothstep(0.0, 0.22, abs(vnoise(u, v, w) - 0.5) * 1.2 + abs(vnoise(u * 2.3 + 5.1, v * 2.3 + 5.1,
                                                                                    w * 2.3 + 5.1) - 0.5) * 0.8)
    else:
        # flat patterns: on the side of the part that the surface faces
        ax, ay, az = abs(nx), abs(ny), abs(nz)
        if az >= ax and az >= ay:
            a, b = px / scale, py / scale
        elif ax >= ay:
            a, b = py / scale, pz / scale
        else:
            a, b = px / scale, pz / scale
        fa = a - math.floor(a)
        fb = b - math.floor(b)
        if kind == "weave":
            # 2/2 twill: each tow goes over two and under two, shifted by one from row to row
            if (math.floor(a) + math.floor(b)) % 4 < 2:
                t = 0.5 * (1.0 - math.sin(math.pi * fa))
            else:
                t = 1.0 - 0.5 * math.sin(math.pi * fb)
        else:  # grid: joints of a constant width, never thinner than a pixel
            d = min(0.5 - abs(fa - 0.5), 0.5 - abs(fb - 0.5)) * scale
            width = max(0.012 * scale, 0.75 * pixel)
            return (1.0 - _smoothstep(width - 0.5 * pixel, width + 0.5 * pixel, d)) * min(1.0, fade)
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return t if fade >= 1.0 else mean + (t - mean) * fade


# ----------------------------------------------------------------------
# light
# ----------------------------------------------------------------------

def to_linear(c: Sequence[float]) -> RGB:
    return (max(0.0, c[0]) ** GAMMA, max(0.0, c[1]) ** GAMMA, max(0.0, c[2]) ** GAMMA)


def tone(x: float) -> float:
    """Linear light to an sRGB value from 0 to 1: bright values roll off into white instead of clipping."""
    if x <= 0.0:
        return 0.0
    if x > SHOULDER:
        if x >= WHITE:
            return 1.0
        t = (x - SHOULDER) / (WHITE - SHOULDER)
        x = SHOULDER + (1.0 - SHOULDER) * t * (2.0 - t)
    return x ** (1.0 / GAMMA)


def untone(y: float) -> float:
    """The linear light that :func:`tone` turns into ``y`` (a backdrop colour, to blend with rendered light)."""
    x = max(0.0, min(1.0, y)) ** GAMMA
    if x > SHOULDER:
        t = 1.0 - math.sqrt(max(0.0, 1.0 - (x - SHOULDER) / (1.0 - SHOULDER)))
        x = SHOULDER + t * (WHITE - SHOULDER)
    return x


def to_byte(x: float) -> int:
    return int(tone(x) * 255.0 + 0.5)


def _norm(v: Sequence[float]) -> Vec:
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    return (v[0] / n, v[1] / n, v[2] / n) if n > 1e-12 else (0.0, 0.0, 1.0)


def _mix(a: Sequence[float], b: Sequence[float], t: float) -> RGB:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


Lobes = Tuple[float, float, float, float, float, float, float, float, float, float, float, float]


class Lighting:
    """An environment seen by one camera: what :meth:`lobes` needs, worked out once."""

    def __init__(self, env: Environment, right: Vec, up: Vec, forward: Vec, model_size: float = 100.0,
                 view: Optional[Vec] = None) -> None:
        self.env = env
        # towards the eye (an orthographic camera: the same everywhere)
        self.view: Vec = view if view is not None else (-forward[0], -forward[1], -forward[2])
        # (direction towards the light, linear colour times strength); the first casts the shadows
        self.lights: List[Tuple[Vec, RGB]] = []
        for light in env.lights:
            c = to_linear(light.color)
            self.lights.append((light.direction, (c[0] * light.intensity, c[1] * light.intensity, c[2] * light.intensity)))
        self.key = bool(env.lights)
        if env.camera_light > 0:
            cx, cy, cz = CAMERA_LIGHT
            d = _norm((cx * right[0] + cy * up[0] - cz * forward[0], cx * right[1] + cy * up[1] - cz * forward[1],
                       cx * right[2] + cy * up[2] - cz * forward[2]))
            self.lights.append((d, (env.camera_light,) * 3))
        # the level direction across the main light
        mx, my = self.lights[0][0][:2] if self.lights else (1.0, 0.0)
        n = math.hypot(mx, my)
        self.across = (-my / n, mx / n) if n > 1e-6 else (1.0, 0.0)
        self.zenith = to_linear(env.sky[0])
        self.horizon = to_linear(env.sky[1])
        self.floor = floor_color(env, model_size)
        self.ambient = env.ambient
        self.exposure = env.exposure

    def sky(self, d: Vec) -> RGB:
        """What a mirror shows in direction ``d``: zenith above, horizon level, the floor below."""
        z = d[2]
        if z >= 0.0:
            r, g, b = _mix(self.horizon, self.zenith, math.sqrt(z))
        else:
            r, g, b = _mix(self.horizon, self.floor, min(1.0, -4.0 * z))
        # darker to the sides of the main light, as between the lamps of a studio: without it a polished
        # cylinder would be one even colour
        across = d[0] * self.across[0] + d[1] * self.across[1]
        k = 1.0 - PANELS * across * across
        r *= k
        g *= k
        b *= k
        # every light is also a wide bright patch, which is what makes metal look like metal
        for (lx, ly, lz), e in self.lights:
            t = d[0] * lx + d[1] * ly + d[2] * lz
            if t > 0.0:
                t = GLOW * t ** GLOW_POWER
                r += e[0] * t
                g += e[1] * t
                b += e[2] * t
        return (r, g, b)

    def lobes(self, n: Vec, metallic: float, roughness: float, clearcoat: float) -> Lobes:
        """(A_rest, B_rest, A_key, B_key) as twelve numbers: a surface with normal ``n`` and albedo ``c``
        shows ``A_rest + c B_rest + shade (A_key + c B_key)``, where ``shade`` is 0 in the first light's
        shadow and 1 outside it."""
        vx, vy, vz = self.view
        nx, ny, nz = n
        nv = nx * vx + ny * vy + nz * vz
        if nv < 1e-3:
            nv = 1e-3
        alpha = max(roughness * roughness, MIN_ALPHA)
        a2 = alpha * alpha
        k = alpha * 0.5
        dielectric = 1.0 - metallic
        gv = nv * (1.0 - k) + k
        ar = [0.0, 0.0, 0.0]
        br = [0.0, 0.0, 0.0]
        ak = [0.0, 0.0, 0.0]
        bk = [0.0, 0.0, 0.0]
        for index, ((lx, ly, lz), e) in enumerate(self.lights):
            nl = nx * lx + ny * ly + nz * lz
            if nl <= 0.0:
                continue
            hx, hy, hz = lx + vx, ly + vy, lz + vz
            hn = math.sqrt(hx * hx + hy * hy + hz * hz) or 1.0
            nh = (nx * hx + ny * hy + nz * hz) / hn
            vh = (vx * hx + vy * hy + vz * hz) / hn
            fw = (1.0 - vh) ** 5 if vh < 1.0 else 0.0
            d = nh * nh * (a2 - 1.0) + 1.0
            spec = min(a2 / (d * d) * 0.25 / ((nl * (1.0 - k) + k) * gv), SPEC_MAX) * nl
            a = spec * (0.04 * dielectric * (1.0 - fw) + fw)
            b = dielectric * nl + spec * metallic * (1.0 - fw)
            if clearcoat > 0.0:
                c2 = COAT_ALPHA * COAT_ALPHA
                kc = COAT_ALPHA * 0.5
                d = nh * nh * (c2 - 1.0) + 1.0
                coat = min(c2 / (d * d) * 0.25 / ((nl * (1.0 - kc) + kc) * (nv * (1.0 - kc) + kc)), SPEC_MAX) * nl
                a += clearcoat * coat * (0.04 + 0.96 * fw)
            ta, tb = (ak, bk) if index == 0 and self.key else (ar, br)
            for i in (0, 1, 2):
                ta[i] += e[i] * a
                tb[i] += e[i] * b
        # the surroundings: soft light, and a reflection
        hemi = _mix(self.floor, self.zenith, 0.5 + 0.5 * nz)
        mirrored = (2.0 * nv * nx - vx, 2.0 * nv * ny - vy, 2.0 * nv * nz - vz)
        sharp = self.sky(mirrored)
        fw = (1.0 - nv) ** 5
        gloss = (1.0 - roughness) * (1.0 - roughness)
        fa = 0.04 * dielectric * (1.0 - fw * gloss) + fw * gloss
        fb = metallic * (1.0 - fw * gloss)
        coat = clearcoat * (0.04 + 0.96 * fw)
        for i in (0, 1, 2):
            blurred = sharp[i] + (hemi[i] - sharp[i]) * roughness
            ar[i] += blurred * fa + sharp[i] * coat
            br[i] += dielectric * hemi[i] * self.ambient + blurred * fb
        return (ar[0], ar[1], ar[2], br[0], br[1], br[2], ak[0], ak[1], ak[2], bk[0], bk[1], bk[2])


def floor_color(env: Environment, model_size: float = 100.0) -> RGB:
    """The colour that comes up from below (linear): the lit floor, or a dim horizon without one."""
    horizon = to_linear(env.sky[1])
    if env.ground is None:
        return (horizon[0] * 0.35, horizon[1] * 0.35, horizon[2] * 0.35)
    light = min(1.0, env.ambient + 0.6 * sum(l.intensity * max(l.direction[2], 0.0) for l in env.lights))
    c = to_linear(ground_surface(env.ground, model_size).color)
    return (c[0] * light, c[1] * light, c[2] * light)


__all__ = ["GAMMA", "Lighting", "NOISE_SEED", "NOISE_SIZE", "PATTERNS", "PATTERN_DETAIL", "cell_noise", "floor_color",
           "noise_table", "pattern", "to_byte", "to_linear", "tone", "untone", "vnoise"]
