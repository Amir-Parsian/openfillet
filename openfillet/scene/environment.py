"""Environments: where the model stands when it is shown or rendered.

An environment is the backdrop, the lights, the floor under the model and the shadows on it. Ten
are ready-made (:data:`PRESETS`); any other is put together from a description, by the copilot
through ``set_environment`` (see :func:`build`): a backdrop of two colours, up to three lights with a
direction, colour and strength, a floor with an appearance from the library, and so on. Without
one the model is shown plainly (:data:`PLAIN`), as it always was: no floor, one light that follows
the camera.

Directions are in model coordinates, as everywhere: z is up, and the standard views name the sides
(the front is -y, the right +x). A light's ``direction`` points from the model towards the light.
Colours are sRGB, 0 to 1.

The environment is kept with the document (``Document.Meta``, saved in the FCStd file), so the
3D view, ``render_image`` and a reopened project all show the same. Nothing here imports FreeCAD.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..tools.registry import ToolError
from . import appearance_library as library

RGB = Tuple[float, float, float]
Vec = Tuple[float, float, float]

META_KEY = "OpenFilletEnvironment"
STATE_KEY = "environment"  # ctx.state, for documents that cannot hold it
MAX_LIGHTS = 3
MAX_STORED_CHARS = 6000
# the light that follows the camera comes from its upper left, as in the plain view (view space: x right, y up, z to the eye)
CAMERA_LIGHT: Vec = (-0.28, 0.42, 1.0)


@dataclass(frozen=True)
class Light:
    direction: Vec  # from the model towards the light
    color: RGB = (1.0, 1.0, 1.0)
    intensity: float = 1.0

    def to_dict(self) -> Dict[str, Any]:
        return {"from": [round(c, 4) for c in self.direction], "color": [round(c, 4) for c in self.color],
                "intensity": round(self.intensity, 3)}


@dataclass(frozen=True)
class Ground:
    appearance: str = ""  # a name from the appearance library; "" is a plain floor in ``color``
    color: Optional[RGB] = None  # the floor's colour (None: the appearance's own)
    roughness: float = 0.6  # of a plain floor
    reflection: float = 0.0  # 0 none .. 1 a mirror

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"appearance": self.appearance, "reflection": round(self.reflection, 3)}
        if self.color is not None:
            out["color"] = [round(c, 4) for c in self.color]
        if not self.appearance:
            out["roughness"] = round(self.roughness, 3)
        return out


@dataclass(frozen=True)
class Environment:
    id: str = "plain"
    name: str = "Plain"
    summary: str = ""
    background: Optional[Tuple[RGB, RGB]] = None  # top, bottom; None: the view's own backdrop
    sky: Tuple[RGB, RGB] = ((0.9, 0.92, 0.96), (0.8, 0.8, 0.8))  # zenith, horizon: soft light and reflections
    ambient: float = 0.3
    lights: Tuple[Light, ...] = ()  # the first one casts the shadows
    camera_light: float = 0.0  # a light that follows the camera
    ground: Optional[Ground] = None
    shadow: float = 0.0  # 0 none .. 1 black
    shadow_softness: float = 0.5  # 0 sharp .. 1 very soft
    exposure: float = 1.0
    based_on: str = ""  # for a custom one: the preset it started from

    @property
    def plain(self) -> bool:
        return self.id == "plain"

    def to_dict(self) -> Dict[str, Any]:
        """Everything about it as JSON: what is stored, and what :func:`from_dict` reads."""
        out: Dict[str, Any] = {
            "id": self.id, "name": self.name,
            "sky": [[round(c, 4) for c in rgb] for rgb in self.sky],
            "ambient": round(self.ambient, 3), "lights": [light.to_dict() for light in self.lights],
            "camera_light": round(self.camera_light, 3), "shadow": round(self.shadow, 3),
            "shadow_softness": round(self.shadow_softness, 3), "exposure": round(self.exposure, 3),
        }
        if self.summary:
            out["summary"] = self.summary
        if self.based_on:
            out["based_on"] = self.based_on
        if self.background is not None:
            out["background"] = [[round(c, 4) for c in rgb] for rgb in self.background]
        if self.ground is not None:
            out["ground"] = self.ground.to_dict()
        return out

    def key(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)

    def payload(self, model_size: float) -> Dict[str, Any]:
        """For the browser's viewer: :func:`payload`."""
        return payload(self, model_size)

    def describe(self) -> str:
        """One line for tool results and <freecad_context>."""
        if self.plain:
            return "Plain (no floor, a light that follows the camera)"
        parts = []
        if self.ground is not None:
            floor = self.ground.appearance or "plain"
            parts.append("%s floor%s" % (floor, ", reflecting" if self.ground.reflection >= 0.2 else ""))
        else:
            parts.append("no floor")
        parts.append("%d light%s" % (len(self.lights), "" if len(self.lights) == 1 else "s"))
        if self.shadow > 0:
            parts.append("%s shadows" % ("soft" if self.shadow_softness >= 0.5 else "sharp"))
        name = self.name if self.id != "custom" else "%s (custom%s)" % (
            self.name, ", from %s" % PRESETS[self.based_on].name if self.based_on in PRESETS else "")
        return "%s: %s" % (name, ", ".join(parts))


def _l(direction: Vec, color: RGB = (1.0, 1.0, 1.0), intensity: float = 1.0) -> Light:
    return Light(unit(direction), color, intensity)


def unit(v: Sequence[float]) -> Vec:
    n = math.sqrt(sum(float(c) * float(c) for c in v[:3]))
    if n < 1e-9:
        raise ValueError("zero-length direction")
    return (v[0] / n, v[1] / n, v[2] / n)


PLAIN = Environment(ambient=0.3, camera_light=0.95, summary="No floor or shadows; one light that follows the camera.")

_PRESET_LIST: Tuple[Environment, ...] = (
    Environment(
        "studio", "Studio", "A photo studio: light grey backdrop, soft light from the front left, soft shadows.",
        background=((0.80, 0.82, 0.85), (0.94, 0.94, 0.95)), sky=((0.98, 0.98, 1.0), (0.80, 0.81, 0.84)), ambient=0.31,
        lights=(_l((-0.45, -0.75, 1.0), (1.0, 0.98, 0.95), 0.7), _l((0.9, -0.2, 0.45), (0.9, 0.94, 1.0), 0.2),
                _l((0.2, 1.0, 0.55), (1.0, 1.0, 1.0), 0.22)),
        camera_light=0.08, ground=Ground(color=(0.92, 0.92, 0.93), roughness=0.55, reflection=0.1), shadow=0.7,
        shadow_softness=0.6),
    Environment(
        "product", "Product white", "A catalogue picture: pure white all round, even light, a faint shadow.",
        background=((1.0, 1.0, 1.0), (1.0, 1.0, 1.0)), sky=((1.0, 1.0, 1.0), (0.93, 0.93, 0.93)), ambient=0.48,
        lights=(_l((-0.2, -0.45, 1.0), (1.0, 1.0, 1.0), 0.7), _l((0.8, -0.5, 0.5), (1.0, 1.0, 1.0), 0.12)),
        camera_light=0.08, ground=Ground(color=(1.0, 1.0, 1.0), roughness=0.5, reflection=0.12), shadow=0.45,
        shadow_softness=0.9),
    Environment(
        "showroom", "Dark showroom", "Dramatic: black backdrop, a glossy black floor that mirrors the model, a "
        "strong light and a cool rim light.",
        background=((0.02, 0.02, 0.03), (0.10, 0.10, 0.12)), sky=((0.60, 0.62, 0.68), (0.04, 0.04, 0.05)), ambient=0.14,
        lights=(_l((-0.6, -0.5, 1.0), (1.0, 0.98, 0.96), 1.1), _l((0.7, 0.8, 0.5), (0.6, 0.76, 1.0), 0.7)),
        camera_light=0.06, ground=Ground(color=(0.03, 0.03, 0.035), roughness=0.15, reflection=0.55), shadow=0.7,
        shadow_softness=0.35),
    Environment(
        "daylight", "Daylight", "Outdoors at noon: blue sky, bright sun, crisp shadows on concrete.",
        background=((0.30, 0.52, 0.85), (0.78, 0.87, 0.95)), sky=((0.42, 0.62, 0.95), (0.85, 0.90, 0.96)), ambient=0.42,
        lights=(_l((-0.4, -0.5, 0.85), (1.0, 0.97, 0.90), 1.1),),
        camera_light=0.05, ground=Ground("Concrete"), shadow=0.75, shadow_softness=0.15),
    Environment(
        "sunset", "Sunset", "Golden hour: an orange horizon under a violet sky, a low warm sun, long shadows.",
        background=((0.22, 0.24, 0.48), (0.98, 0.62, 0.36)), sky=((0.36, 0.36, 0.62), (1.0, 0.66, 0.40)), ambient=0.5,
        lights=(_l((-0.85, -0.35, 0.42), (1.0, 0.64, 0.34), 1.5), _l((0.6, 0.4, 0.6), (0.45, 0.5, 0.8), 0.3)),
        camera_light=0.1, ground=Ground(color=(0.86, 0.74, 0.62), roughness=0.8), shadow=0.7, shadow_softness=0.3),
    Environment(
        "night", "Night", "Moonlight: deep blue all round, cool light from above and a warm lamp from the side.",
        background=((0.01, 0.02, 0.06), (0.05, 0.08, 0.16)), sky=((0.10, 0.14, 0.30), (0.03, 0.05, 0.10)), ambient=0.12,
        lights=(_l((-0.3, 0.5, 0.8), (0.62, 0.72, 1.0), 0.7), _l((0.8, -0.5, 0.35), (1.0, 0.72, 0.42), 0.6)),
        camera_light=0.08, ground=Ground(color=(0.06, 0.07, 0.10), roughness=0.3, reflection=0.25), shadow=0.6,
        shadow_softness=0.4),
    Environment(
        "workshop", "Workshop", "On an oak workbench under a warm lamp, a dim room behind.",
        background=((0.20, 0.17, 0.14), (0.36, 0.31, 0.26)), sky=((0.75, 0.66, 0.54), (0.30, 0.26, 0.22)), ambient=0.3,
        lights=(_l((-0.15, -0.35, 1.0), (1.0, 0.86, 0.68), 1.0), _l((0.8, 0.3, 0.4), (0.8, 0.85, 1.0), 0.2)),
        camera_light=0.08, ground=Ground("Oak"), shadow=0.6, shadow_softness=0.45),
    Environment(
        "gallery", "Gallery", "A museum: warm white walls, a polished marble floor, a spotlight from above.",
        background=((0.80, 0.79, 0.76), (0.92, 0.91, 0.88)), sky=((0.98, 0.96, 0.92), (0.78, 0.77, 0.74)), ambient=0.36,
        lights=(_l((0.1, -0.3, 1.0), (1.0, 0.96, 0.90), 0.72), _l((-0.9, -0.3, 0.4), (1.0, 1.0, 1.0), 0.15)),
        camera_light=0.08, ground=Ground("White marble", reflection=0.3), shadow=0.45, shadow_softness=0.5),
    Environment(
        "neon", "Neon", "A dark stage lit from two sides in magenta and cyan, with a mirroring floor.",
        background=((0.03, 0.01, 0.07), (0.10, 0.03, 0.16)), sky=((0.28, 0.12, 0.42), (0.05, 0.02, 0.10)), ambient=0.12,
        lights=(_l((-0.9, -0.4, 0.5), (1.0, 0.15, 0.75), 1.2), _l((0.9, 0.3, 0.5), (0.1, 0.85, 1.0), 1.1)),
        camera_light=0.1, ground=Ground(color=(0.03, 0.02, 0.05), roughness=0.12, reflection=0.6), shadow=0.4,
        shadow_softness=0.5),
    Environment(
        "blueprint", "Blueprint", "Technical: a blue backdrop and a drawing grid as the floor, flat light, no shadows.",
        background=((0.07, 0.22, 0.47), (0.10, 0.30, 0.58)), sky=((0.85, 0.90, 1.0), (0.55, 0.65, 0.85)), ambient=0.55,
        lights=(_l((-0.3, -0.5, 1.0), (1.0, 1.0, 1.0), 0.5),),
        camera_light=0.3, ground=Ground("Blueprint grid"), shadow=0.0),
)

PRESETS: Dict[str, Environment] = {e.id: e for e in _PRESET_LIST}
PRESET_IDS: Tuple[str, ...] = tuple(PRESETS)
CHOICES: Tuple[str, ...] = ("plain",) + PRESET_IDS  # what set_environment's preset accepts


def presets_public() -> List[Dict[str, Any]]:
    """The ready-made environments for menus: [{id, name, summary, colors: [top, bottom, floor]}]."""
    out = [{"id": "plain", "name": PLAIN.name, "summary": PLAIN.summary, "colors": []}]
    for e in _PRESET_LIST:
        floor = ground_surface(e.ground, 100.0).color if e.ground is not None else e.background[1]  # type: ignore[index]
        out.append({"id": e.id, "name": e.name, "summary": e.summary,
                    "colors": [list(e.background[0]), list(e.background[1]), list(floor)]})  # type: ignore[index]
    return out


def find_preset(name: Any) -> Environment:
    """A preset by id or name ("Dark showroom", "showroom", "product white"); ToolError lists them otherwise."""
    key = library.normalize(name)
    if key in ("plain", "none", "default", "off", "reset"):
        return PLAIN
    for e in _PRESET_LIST:
        if key in (e.id, library.normalize(e.name)):
            return e
    words = set(key.split())
    for e in _PRESET_LIST:
        if words and words & (set(library.normalize(e.name).split()) | {e.id}):
            return e
    raise ToolError("there is no ready-made environment called %r. Choose one of: %s; or describe your own with "
                    "background, lights and ground" % (str(name)[:60], ", ".join(CHOICES)))


# ----------------------------------------------------------------------
# an environment from settings (what the copilot makes of a description)
# ----------------------------------------------------------------------

def parse_rgb(value: Any, what: str = "color") -> RGB:
    """[r, g, b] with components 0-1 (or 0-255, as some write them), or "#rrggbb"."""
    if isinstance(value, str):
        text = value.strip().lstrip("#")
        if len(text) == 6:
            try:
                return tuple(int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]
            except ValueError:
                pass
        raise ToolError("%s must be [r, g, b] with components from 0 to 1" % what)
    try:
        rgb = [float(c) for c in list(value)[:3]]
    except (TypeError, ValueError):
        raise ToolError("%s must be [r, g, b] with components from 0 to 1" % what)
    if len(rgb) != 3 or not all(math.isfinite(c) and c >= 0 for c in rgb):
        raise ToolError("%s must be [r, g, b] with components from 0 to 1" % what)
    if max(rgb) > 1.0:
        if max(rgb) > 255.0:
            raise ToolError("%s must be [r, g, b] with components from 0 to 1" % what)
        rgb = [c / 255.0 for c in rgb]  # written as 0-255
    return (rgb[0], rgb[1], rgb[2])


def _number(value: Any, what: str, lo: float, hi: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ToolError("%s must be a number from %g to %g" % (what, lo, hi))
    if not math.isfinite(v) or not lo <= v <= hi:
        raise ToolError("%s must be from %g to %g, got %r" % (what, lo, hi, value))
    return v


def _luminance(c: Sequence[float]) -> float:
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _mix(a: Sequence[float], b: Sequence[float], t: float) -> RGB:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def sky_for(background: Tuple[RGB, RGB]) -> Tuple[RGB, RGB]:
    """Soft light and reflections that go with a backdrop: its colours, but never so dark overhead that
    shiny parts reflect nothing."""
    top, bottom = background
    if _luminance(top) < 0.3:
        top = _mix(top, (0.6, 0.62, 0.68), 0.6)
    return top, bottom


def _light(raw: Any, index: int) -> Light:
    if not isinstance(raw, dict):
        raise ToolError("lights[%d] must be an object with from, color and intensity" % index)
    where = raw.get("from", raw.get("direction"))
    if where is None:
        raise ToolError("lights[%d] needs 'from': where the light is, seen from the model, as [x, y, z]" % index)
    try:
        direction = unit([float(c) for c in list(where)[:3]] + [0.0] * (3 - len(list(where)[:3])))
    except (TypeError, ValueError):
        raise ToolError("lights[%d].from must be a direction [x, y, z] that is not zero (z is up, -y the front)" % index)
    color = parse_rgb(raw["color"], "lights[%d].color" % index) if raw.get("color") is not None else (1.0, 1.0, 1.0)
    intensity = _number(raw.get("intensity", 1.0), "lights[%d].intensity" % index, 0.0, 4.0)
    return Light(direction, color, intensity)


def _ground(raw: Any, base: Optional[Ground]) -> Optional[Ground]:
    if not isinstance(raw, dict):
        raise ToolError("ground must be an object with show, appearance, color and reflection")
    if raw.get("show") is False:
        return None
    g = base or Ground(color=(0.85, 0.85, 0.86))
    if raw.get("appearance") is not None:
        name = str(raw["appearance"]).strip()
        if library.normalize(name) in ("", "none", "plain", "default"):
            g = replace(g, appearance="", color=g.color or (0.85, 0.85, 0.86))
        else:
            # another floor: its own colour, unless one is given
            g = replace(g, appearance=library.find_appearance(name).name, color=None)
    if raw.get("color") is not None:
        g = replace(g, color=parse_rgb(raw["color"], "ground.color"))
    if raw.get("roughness") is not None:
        g = replace(g, roughness=_number(raw["roughness"], "ground.roughness", 0.0, 1.0))
    if raw.get("reflection") is not None:
        g = replace(g, reflection=_number(raw["reflection"], "ground.reflection", 0.0, 1.0))
    return g


def build(settings: Dict[str, Any], current: Optional[Environment] = None) -> Environment:
    """The environment for set_environment's arguments.

    ``preset`` alone gives that ready-made environment. Other settings change the preset when one is
    named, else the ``current`` environment (a plain view becomes a studio first, so that a floor and
    lights have something to start from); the result is a custom environment with ``name``.
    """
    s = {k: v for k, v in settings.items() if v is not None}
    preset = find_preset(s.pop("preset")) if "preset" in s else None
    name = str(s.pop("name", "") or "").strip()[:60]
    if not s:
        if preset is None:
            raise ToolError("choose a preset (%s) or describe the environment with background, lights, ground, ..."
                            % ", ".join(CHOICES))
        return preset
    base = preset if preset is not None else (current or PLAIN)
    if base.plain:
        base = PRESETS["studio"]
    env = replace(base, id="custom", name=name or ("%s, changed" % base.name if base.id != "custom" else base.name),
                  summary="", based_on=base.id if base.id in PRESETS else base.based_on)

    top = parse_rgb(s.pop("background_top"), "background_top") if "background_top" in s else None
    bottom = parse_rgb(s.pop("background_bottom"), "background_bottom") if "background_bottom" in s else None
    if top is not None or bottom is not None:
        old = env.background or ((0.8, 0.82, 0.85), (0.94, 0.94, 0.95))
        background = (top if top is not None else (bottom if "background" not in settings else old[0]),
                      bottom if bottom is not None else top)
        env = replace(env, background=background, sky=sky_for(background))  # type: ignore[arg-type]
    if "lights" in s:
        raw = s.pop("lights")
        if not isinstance(raw, (list, tuple)) or len(raw) > MAX_LIGHTS:
            raise ToolError("lights must be a list of up to %d lights" % MAX_LIGHTS)
        env = replace(env, lights=tuple(_light(x, i) for i, x in enumerate(raw)))
    if "ambient" in s:
        env = replace(env, ambient=_number(s.pop("ambient"), "ambient", 0.0, 2.0))
    if "camera_light" in s:
        env = replace(env, camera_light=_number(s.pop("camera_light"), "camera_light", 0.0, 2.0))
    if "ground" in s:
        env = replace(env, ground=_ground(s.pop("ground"), env.ground))
    if "shadows" in s:
        env = replace(env, shadow=_number(s.pop("shadows"), "shadows", 0.0, 1.0))
    if "shadow_softness" in s:
        env = replace(env, shadow_softness=_number(s.pop("shadow_softness"), "shadow_softness", 0.0, 1.0))
    if "exposure" in s:
        env = replace(env, exposure=_number(s.pop("exposure"), "exposure", 0.2, 4.0))
    if s:
        raise ToolError("unknown environment setting(s): %s" % ", ".join(sorted(s)))
    if not env.lights and env.camera_light <= 0 and env.ambient <= 0:
        raise ToolError("the environment has no light at all: give lights, ambient or camera_light")
    return env


def from_dict(data: Any) -> Environment:
    """An environment from its stored JSON (:meth:`Environment.to_dict`); :data:`PLAIN` when it cannot be read."""
    if isinstance(data, str):
        if not data or len(data) > MAX_STORED_CHARS:
            return PLAIN
        try:
            data = json.loads(data)
        except ValueError:
            return PLAIN
    if not isinstance(data, dict) or data.get("id") in (None, "plain"):
        return PLAIN
    if data["id"] in PRESETS:
        return PRESETS[data["id"]]  # a ready-made one is stored by name, so it follows this list
    try:
        def pair(raw: Any, what: str) -> Tuple[RGB, RGB]:
            return (parse_rgb(raw[0], what), parse_rgb(raw[1], what))

        background = pair(data["background"], "background") if data.get("background") else None
        ground = None
        if isinstance(data.get("ground"), dict):
            g = data["ground"]
            appearance = library.find_appearance(g["appearance"]).name if g.get("appearance") else ""
            ground = Ground(appearance, parse_rgb(g["color"]) if g.get("color") is not None else None,
                            _number(g.get("roughness", 0.6), "roughness", 0.0, 1.0),
                            _number(g.get("reflection", 0.0), "reflection", 0.0, 1.0))
        return Environment(
            id=str(data["id"])[:40], name=str(data.get("name") or "Custom")[:60], summary=str(data.get("summary") or "")[:300],
            background=background,
            sky=pair(data["sky"], "sky") if data.get("sky") else sky_for(background or PRESETS["studio"].background),  # type: ignore[arg-type]
            ambient=_number(data.get("ambient", 0.3), "ambient", 0.0, 2.0),
            lights=tuple(_light(x, i) for i, x in enumerate(list(data.get("lights") or [])[:MAX_LIGHTS])),
            camera_light=_number(data.get("camera_light", 0.0), "camera_light", 0.0, 2.0),
            ground=ground, shadow=_number(data.get("shadow", 0.0), "shadow", 0.0, 1.0),
            shadow_softness=_number(data.get("shadow_softness", 0.5), "shadow_softness", 0.0, 1.0),
            exposure=_number(data.get("exposure", 1.0), "exposure", 0.2, 4.0),
            based_on=str(data.get("based_on") or "")[:40])
    except (ToolError, KeyError, IndexError, TypeError, ValueError):
        return PLAIN


# ----------------------------------------------------------------------
# kept with the document
# ----------------------------------------------------------------------

def stored(doc: Any, state: Optional[Dict[str, Any]] = None) -> Environment:
    """The document's environment (:data:`PLAIN` when none was set)."""
    try:
        text = dict(doc.Meta).get(META_KEY)
    except Exception:
        text = None
    if text is None and state is not None:
        text = state.get(STATE_KEY)
    return from_dict(text) if text else PLAIN


def store(doc: Any, env: Environment, state: Optional[Dict[str, Any]] = None) -> None:
    """Keep the environment with the document; a document that cannot hold it keeps it for the session."""
    text = "" if env.plain else json.dumps(env.to_dict(), separators=(",", ":"))
    if state is not None:
        state[STATE_KEY] = text
    try:
        meta = dict(doc.Meta)
        if text:
            meta[META_KEY] = text
        else:
            meta.pop(META_KEY, None)
        doc.Meta = meta
    except Exception:
        pass  # FreeCAD without Document.Meta: the session's state has it


# ----------------------------------------------------------------------
# what the renderers draw
# ----------------------------------------------------------------------

def nice_step(value: float) -> float:
    """``value`` rounded to 1, 2 or 5 times a power of ten (a grid spacing)."""
    if value <= 0 or not math.isfinite(value):
        return 1.0
    exp = math.floor(math.log10(value))
    for m in (1.0, 2.0, 5.0, 10.0):
        if value <= m * 10 ** exp * 1.0001:
            return m * 10 ** exp
    return 10.0 ** (exp + 1)


def ground_surface(ground: Ground, model_size: float) -> library.Surface:
    """The floor's surface under a model ``model_size`` mm across. The pattern is as large as in reality
    under small models and grows under large ones, so that a floor looks like a floor at any size; a grid's
    cells are about an eighth of the model, rounded."""
    if ground.appearance:
        a = library.find_appearance(ground.appearance)
        surface = library.resolve({"name": a.name}, ground.color if ground.color is not None else a.color)
    else:
        surface = library.Surface(name="Floor", color=ground.color or (0.85, 0.85, 0.86),
                                  color2=ground.color or (0.85, 0.85, 0.86), roughness=ground.roughness)
    if surface.pattern == "grid":
        return replace(surface, scale=nice_step(max(model_size, 1e-6) / 8.0), grain="z")
    grow = max(1.0, min(40.0, model_size / 150.0))
    grain = "x" if surface.grain == "auto" else surface.grain
    return replace(surface, scale=surface.scale * grow, grain=grain)


def payload(env: Environment, model_size: float) -> Dict[str, Any]:
    """The environment for the browser's viewer: the stored description plus the floor's resolved surface."""
    out = env.to_dict()
    out["plain"] = env.plain
    out["camera_light_from"] = list(CAMERA_LIGHT)
    if env.ground is not None:
        surface = ground_surface(env.ground, model_size)
        out["ground"] = dict(env.ground.to_dict(), color=[round(c, 4) for c in surface.color], surface=surface.payload())
    return out


__all__ = ["CHOICES", "Environment", "Ground", "Light", "PLAIN", "PRESETS", "PRESET_IDS", "build", "find_preset",
           "from_dict", "ground_surface", "payload", "presets_public", "store", "stored"]
