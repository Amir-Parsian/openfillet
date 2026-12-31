"""The appearance library: what a surface looks like in the 3D view and in rendered pictures.

An appearance is a look, not an engineering material: "Oak" here is a colour, a gloss and a grain
pattern, and says nothing about density or strength (``tools/materials.py`` has those). Each entry
gives the numbers the two renderers shade with (``scene/render.py`` on the server, ``viewer.js`` in the
browser):

* ``color``: the base colour (sRGB, 0-1); for metals the colour of their reflection.
* ``metallic``: 0 for plastics, wood, stone and paint, 1 for bare metal.
* ``roughness``: 0 is a mirror, 1 is completely matte.
* ``pattern``: a procedural texture computed from the position on the part, so nothing has to be
  unwrapped or mapped: ``wood`` (growth rings and fibres), ``brushed`` (fine streaks), ``marble``
  (veins), ``speckle`` (blotches: granite, concrete), ``flakes`` (sparse glitter), ``weave`` (twill, as
  in carbon fibre), ``layers`` (3D-printed layer lines), ``grid`` (tile joints) and ``leather``
  (creases). ``color2`` is the pattern's second colour, ``scale`` its size in millimetres (ring
  spacing, tow width, layer height, tile size) and ``strength`` how much of it shows.
* ``opacity`` below 1 for glass and clear plastics, ``clearcoat`` for a glossy varnish on top (car
  paint, carbon fibre), ``emission`` for surfaces that glow (an LED, a lit button).
* ``tintable``: the entry takes any colour (plastics, paints, rubber, glass); its own colour is only a
  default. A part that already has a colour keeps it when such an appearance is assigned.

An object stores the name of its appearance and what was changed (:data:`OVERRIDES`) as JSON in a
``CopilotAppearance`` property; its colour and transparency stay where they always were
(``scene/appearance.py``), so everything that knows only colours (FreeCAD's own view, 3MF export)
shows the base colour. :func:`resolve` turns that into a :class:`Surface`.

Nothing here imports FreeCAD.
"""

from __future__ import annotations

import difflib
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..tools.registry import ToolError

RGB = Tuple[float, float, float]

APPEARANCE_PROPERTY = "CopilotAppearance"

# pattern name -> the number the shaders know it by
PATTERNS: Dict[str, int] = {"": 0, "wood": 1, "brushed": 2, "marble": 3, "speckle": 4, "flakes": 5, "weave": 6,
                            "layers": 7, "grid": 8, "leather": 9}
# the pattern's direction: along the part's longest side, or a fixed axis
DIRECTIONS = ("auto", "x", "y", "z")
# what set_appearance may change on top of a library entry
OVERRIDES = ("roughness", "metallic", "pattern_scale", "glow", "grain")
DEFAULT_NAME = "Default"
MAX_STORED_CHARS = 2000


@dataclass(frozen=True)
class Appearance:
    name: str
    category: str
    color: RGB
    metallic: float = 0.0
    roughness: float = 0.5
    pattern: str = ""
    color2: Optional[RGB] = None
    scale: float = 1.0  # mm
    strength: float = 1.0
    opacity: float = 1.0
    clearcoat: float = 0.0
    emission: float = 0.0
    tintable: bool = False
    aliases: Tuple[str, ...] = ()
    note: str = ""

    @property
    def transparency(self) -> int:
        """As FreeCAD counts it: 0 (opaque) to 100."""
        return int(round((1.0 - self.opacity) * 100))


@dataclass(frozen=True)
class Surface:
    """What a renderer needs to shade one object: a library entry with the object's own colour and
    changes applied."""

    name: str = DEFAULT_NAME
    color: RGB = (0.8, 0.8, 0.8)
    color2: RGB = (0.8, 0.8, 0.8)
    metallic: float = 0.0
    roughness: float = 0.5
    pattern: str = ""
    scale: float = 1.0
    strength: float = 0.0
    clearcoat: float = 0.0
    emission: float = 0.0
    grain: str = "auto"

    def axis(self, size: Sequence[float]) -> int:
        """The axis (0, 1, 2) the pattern runs along on a part of this size: the one asked for, else the
        part's longest side (wood grain and brushing follow the length of a part); printed layers stack
        along z."""
        if self.grain in ("x", "y", "z"):
            return "xyz".index(self.grain)
        if self.pattern == "layers":
            return 2
        best = 0
        for i in (1, 2):
            if size[i] > size[best] * 1.0001:
                best = i
        return best

    def payload(self, size: Sequence[float] = (1.0, 0.0, 0.0)) -> Dict[str, Any]:
        """For the browser's viewer (``pattern`` as the shader's number), on a part of this size."""
        return {"name": self.name, "color2": [round(c, 4) for c in self.color2], "metallic": round(self.metallic, 3),
                "roughness": round(self.roughness, 3), "pattern": PATTERNS.get(self.pattern, 0) if self.strength > 0 else 0,
                "scale": round(self.scale, 4), "strength": round(self.strength, 3),
                "clearcoat": round(self.clearcoat, 3), "emission": round(self.emission, 3), "axis": self.axis(size)}

    def key(self) -> str:
        return json.dumps([self.name, self.color, self.grain, self.payload()], sort_keys=True)


def _a(name: str, category: str, color: RGB, **kw: Any) -> Appearance:
    aliases = tuple(a.strip() for a in kw.pop("aliases", "").split(",") if a.strip())
    return Appearance(name, category, color, aliases=aliases, **kw)


_WOOD = dict(pattern="wood", roughness=0.55)
_METAL = dict(metallic=1.0)

APPEARANCES: Tuple[Appearance, ...] = (
    _a(DEFAULT_NAME, "Basic", (0.72, 0.76, 0.82), roughness=0.5, tintable=True, aliases="plain, none, standard",
       note="the plain look of a part without an appearance"),
    # -- wood: colour is the light early wood, color2 the dark growth rings ----------------------------
    _a("Oak", "Wood", (0.74, 0.58, 0.38), color2=(0.52, 0.37, 0.21), scale=5.0, aliases="oak wood, wood, timber",
       **_WOOD),
    _a("Walnut", "Wood", (0.42, 0.29, 0.19), color2=(0.23, 0.14, 0.09), scale=6.0, roughness=0.5, pattern="wood",
       aliases="walnut wood, dark wood"),
    _a("Maple", "Wood", (0.87, 0.75, 0.57), color2=(0.74, 0.60, 0.42), scale=7.0, strength=0.7,
       aliases="maple wood, light wood, birch, beech, ash", **_WOOD),
    _a("Cherry", "Wood", (0.67, 0.39, 0.25), color2=(0.48, 0.25, 0.14), scale=6.0, roughness=0.45, pattern="wood",
       aliases="cherry wood, red wood"),
    _a("Pine", "Wood", (0.89, 0.75, 0.51), color2=(0.71, 0.51, 0.27), scale=8.0, roughness=0.6, pattern="wood",
       aliases="pine wood, spruce, fir, softwood, plywood"),
    _a("Mahogany", "Wood", (0.50, 0.23, 0.14), color2=(0.34, 0.13, 0.08), scale=5.0, roughness=0.4, pattern="wood",
       aliases="mahogany wood, teak, rosewood"),
    _a("Ebony", "Wood", (0.14, 0.12, 0.11), color2=(0.06, 0.05, 0.05), scale=4.0, roughness=0.35, pattern="wood",
       aliases="ebony wood, black wood, wenge"),
    _a("Bamboo", "Wood", (0.85, 0.73, 0.47), color2=(0.69, 0.55, 0.31), scale=3.0, strength=0.8,
       aliases="bamboo wood", **_WOOD),
    _a("MDF", "Wood", (0.71, 0.59, 0.43), color2=(0.62, 0.50, 0.35), pattern="speckle", scale=0.8, strength=0.5,
       roughness=0.8, aliases="fibreboard, chipboard, particle board, hardboard"),
    _a("Cork", "Wood", (0.74, 0.57, 0.39), color2=(0.48, 0.34, 0.21), pattern="speckle", scale=1.6, roughness=0.9),
    # -- metal: colour is the colour of the reflection -------------------------------------------------
    _a("Steel", "Metal", (0.77, 0.78, 0.78), roughness=0.22, aliases="polished steel, machined steel, mild steel",
       **_METAL),
    _a("Brushed steel", "Metal", (0.78, 0.79, 0.79), color2=(0.60, 0.61, 0.62), pattern="brushed", scale=1.0,
       roughness=0.38, aliases="stainless steel, stainless, inox, brushed stainless steel, brushed metal", **_METAL),
    _a("Aluminium", "Metal", (0.88, 0.89, 0.90), roughness=0.35,
       aliases="machined aluminium, satin aluminium, bare aluminium, metal", **_METAL),
    _a("Brushed aluminium", "Metal", (0.88, 0.89, 0.90), color2=(0.71, 0.72, 0.74), pattern="brushed", scale=1.0,
       roughness=0.42, **_METAL),
    _a("Polished aluminium", "Metal", (0.91, 0.92, 0.92), roughness=0.1, **_METAL),
    _a("Anodised aluminium", "Metal", (0.23, 0.24, 0.27), metallic=0.85, roughness=0.45, tintable=True,
       aliases="anodized, anodised, anodised metal, coloured aluminium", note="give it a colour: black, blue, red"),
    _a("Chrome", "Metal", (0.90, 0.91, 0.92), roughness=0.04, aliases="chromed, chrome plated, polished metal",
       **_METAL),
    _a("Mirror", "Metal", (0.96, 0.96, 0.96), roughness=0.0, aliases="mirrored", **_METAL),
    _a("Silver", "Metal", (0.97, 0.96, 0.92), roughness=0.12, **_METAL),
    _a("Gold", "Metal", (1.00, 0.78, 0.34), roughness=0.15, aliases="golden, gold plated", **_METAL),
    _a("Brass", "Metal", (0.89, 0.76, 0.42), roughness=0.25, **_METAL),
    _a("Copper", "Metal", (0.95, 0.64, 0.54), roughness=0.2, **_METAL),
    _a("Bronze", "Metal", (0.71, 0.49, 0.30), roughness=0.35, **_METAL),
    _a("Titanium", "Metal", (0.62, 0.58, 0.54), roughness=0.35, **_METAL),
    _a("Cast iron", "Metal", (0.33, 0.33, 0.34), color2=(0.25, 0.25, 0.26), pattern="speckle", scale=0.7,
       strength=0.6, metallic=0.8, roughness=0.75, aliases="iron, cast metal, cast steel"),
    _a("Galvanised steel", "Metal", (0.74, 0.76, 0.78), color2=(0.58, 0.60, 0.63), pattern="speckle", scale=7.0,
       strength=0.7, roughness=0.4, aliases="galvanized, zinc, zinc plated, sheet metal", **_METAL),
    _a("Blackened steel", "Metal", (0.12, 0.12, 0.13), metallic=0.9, roughness=0.5,
       aliases="black oxide, black steel, gunmetal, black metal"),
    _a("Rusty steel", "Metal", (0.47, 0.23, 0.11), color2=(0.26, 0.15, 0.10), pattern="speckle", scale=2.5,
       metallic=0.2, roughness=0.9, aliases="rust, rusted, corroded, weathered steel, corten"),
    # -- plastic and rubber ----------------------------------------------------------------------------
    _a("Glossy plastic", "Plastic", (0.86, 0.86, 0.87), roughness=0.15, tintable=True,
       aliases="shiny plastic, polished plastic, plastic, abs, polycarbonate, button", note="give it a colour"),
    _a("Satin plastic", "Plastic", (0.78, 0.79, 0.80), roughness=0.4, tintable=True,
       aliases="semi-gloss plastic, nylon, pom, delrin"),
    _a("Matte plastic", "Plastic", (0.55, 0.56, 0.58), roughness=0.7, tintable=True, aliases="flat plastic, matt plastic"),
    _a("Textured plastic", "Plastic", (0.20, 0.20, 0.22), color2=(0.13, 0.13, 0.15), pattern="speckle", scale=0.35,
       strength=0.5, roughness=0.6, tintable=True, aliases="grained plastic, moulded plastic, molded plastic"),
    _a("Clear plastic", "Plastic", (0.92, 0.95, 0.97), roughness=0.05, opacity=0.3, tintable=True,
       aliases="acrylic, plexiglass, perspex, transparent plastic, pmma, clear resin"),
    _a("Frosted plastic", "Plastic", (0.92, 0.94, 0.95), roughness=0.55, opacity=0.65, tintable=True,
       aliases="translucent plastic, milky plastic, diffuser"),
    _a("3D-printed plastic", "Plastic", (0.90, 0.45, 0.12), color2=(0.70, 0.33, 0.07), pattern="layers", scale=0.3,
       strength=0.7, roughness=0.5, tintable=True, aliases="3d printed, 3d print, printed, pla, petg, fdm, filament"),
    _a("Rubber", "Plastic", (0.08, 0.08, 0.09), roughness=0.85, tintable=True, aliases="black rubber, tyre, tire, tpu, grip"),
    _a("Silicone", "Plastic", (0.86, 0.87, 0.89), roughness=0.5, tintable=True, aliases="soft plastic, gasket, seal"),
    # -- glass -----------------------------------------------------------------------------------------
    _a("Glass", "Glass", (0.86, 0.94, 0.95), roughness=0.02, opacity=0.22, tintable=True,
       aliases="clear glass, window, transparent, lens"),
    _a("Frosted glass", "Glass", (0.90, 0.94, 0.95), roughness=0.5, opacity=0.6, tintable=True,
       aliases="etched glass, sandblasted glass, translucent"),
    _a("Tinted glass", "Glass", (0.20, 0.22, 0.24), roughness=0.03, opacity=0.5, tintable=True,
       aliases="smoked glass, dark glass, sunglasses"),
    # -- paint and coatings ----------------------------------------------------------------------------
    _a("Glossy paint", "Paint", (0.92, 0.92, 0.90), roughness=0.12, clearcoat=0.5, tintable=True,
       aliases="gloss paint, lacquer, lacquered, enamel, painted, paint", note="give it a colour"),
    _a("Matte paint", "Paint", (0.92, 0.92, 0.90), roughness=0.85, tintable=True,
       aliases="flat paint, matt paint, chalk paint, primer"),
    _a("Metallic paint", "Paint", (0.10, 0.25, 0.55), color2=(0.75, 0.82, 0.95), pattern="flakes", scale=0.25,
       strength=0.6, metallic=0.6, roughness=0.35, clearcoat=1.0, tintable=True,
       aliases="car paint, automotive paint, pearl paint, metallic"),
    _a("Powder coat", "Paint", (0.15, 0.15, 0.16), color2=(0.11, 0.11, 0.12), pattern="speckle", scale=0.3,
       strength=0.4, roughness=0.55, tintable=True, aliases="powder coated, powder coating, coated"),
    # -- stone and ceramic -----------------------------------------------------------------------------
    _a("White marble", "Stone", (0.93, 0.92, 0.90), color2=(0.52, 0.52, 0.56), pattern="marble", scale=30.0,
       roughness=0.2, aliases="marble, carrara"),
    _a("Black marble", "Stone", (0.07, 0.07, 0.08), color2=(0.78, 0.74, 0.66), pattern="marble", scale=30.0,
       roughness=0.15, aliases="dark marble, nero marquina"),
    _a("Granite", "Stone", (0.64, 0.60, 0.58), color2=(0.20, 0.19, 0.20), pattern="speckle", scale=1.8,
       roughness=0.45, aliases="stone, rock, terrazzo"),
    _a("Concrete", "Stone", (0.63, 0.63, 0.61), color2=(0.52, 0.52, 0.51), pattern="speckle", scale=6.0,
       strength=0.45, roughness=0.9, aliases="cement, plaster"),
    _a("Ceramic", "Stone", (0.95, 0.95, 0.93), roughness=0.08, clearcoat=0.4, tintable=True,
       aliases="porcelain, glazed ceramic, china"),
    _a("Terracotta", "Stone", (0.72, 0.38, 0.24), color2=(0.60, 0.30, 0.19), pattern="speckle", scale=1.2,
       strength=0.6, roughness=0.9, aliases="clay, brick, earthenware"),
    _a("Tiles", "Stone", (0.90, 0.90, 0.88), color2=(0.52, 0.52, 0.52), pattern="grid", scale=100.0, roughness=0.25,
       aliases="tiled floor, floor tiles", note="scale is the tile size"),
    # -- other -----------------------------------------------------------------------------------------
    _a("Carbon fibre", "Other", (0.17, 0.17, 0.18), color2=(0.04, 0.04, 0.05), pattern="weave", scale=2.0,
       roughness=0.3, clearcoat=1.0, aliases="carbon fiber, carbon, cfrp, composite"),
    _a("Leather", "Other", (0.36, 0.20, 0.12), color2=(0.20, 0.10, 0.06), pattern="leather", scale=1.6,
       roughness=0.6, tintable=True, aliases="leatherette, hide"),
    _a("Fabric", "Other", (0.30, 0.35, 0.50), color2=(0.22, 0.26, 0.38), pattern="weave", scale=0.7, strength=0.7,
       roughness=0.95, tintable=True, aliases="cloth, textile, canvas, felt"),
    _a("Cardboard", "Other", (0.72, 0.58, 0.40), color2=(0.64, 0.50, 0.33), pattern="speckle", scale=0.6,
       strength=0.4, roughness=0.9, aliases="kraft paper, carton"),
    _a("Paper", "Other", (0.96, 0.96, 0.94), roughness=0.9, tintable=True, aliases="white paper, card"),
    _a("Glowing", "Other", (1.00, 0.95, 0.85), roughness=0.4, emission=1.6, tintable=True,
       aliases="glow, led, light, lamp, lit, illuminated, neon, emissive, indicator", note="give it the light's colour"),
    # -- ground: mostly for the floor of an environment ------------------------------------------------
    _a("Grass", "Ground", (0.32, 0.50, 0.19), color2=(0.17, 0.32, 0.10), pattern="speckle", scale=3.0,
       roughness=0.95, aliases="lawn, turf"),
    _a("Sand", "Ground", (0.86, 0.76, 0.56), color2=(0.74, 0.63, 0.44), pattern="speckle", scale=1.5, strength=0.6,
       roughness=0.95, aliases="beach, desert"),
    _a("Asphalt", "Ground", (0.20, 0.20, 0.21), color2=(0.31, 0.31, 0.32), pattern="speckle", scale=3.0,
       strength=0.7, roughness=0.9, aliases="tarmac, road, street"),
    _a("Snow", "Ground", (0.95, 0.96, 0.98), color2=(0.86, 0.89, 0.94), pattern="speckle", scale=12.0, strength=0.5,
       roughness=0.7, aliases="ice"),
    _a("Water", "Ground", (0.08, 0.26, 0.38), roughness=0.03, clearcoat=1.0, aliases="sea, lake, pool"),
    _a("Blueprint grid", "Ground", (0.10, 0.30, 0.58), color2=(0.72, 0.84, 1.0), pattern="grid", scale=10.0,
       strength=0.8, roughness=0.9, aliases="blueprint, drawing grid, grid, graph paper, cutting mat",
       note="a drawing grid; give it a colour"),
)

CATEGORIES: Tuple[str, ...] = tuple(dict.fromkeys(a.category for a in APPEARANCES))
_BY_NAME: Dict[str, Appearance] = {a.name: a for a in APPEARANCES}
DEFAULT = _BY_NAME[DEFAULT_NAME]

_SPELLING = {"aluminum": "aluminium", "gray": "grey", "fiber": "fibre", "colored": "coloured",
             "anodized": "anodised", "galvanized": "galvanised", "matt": "matte", "mat": "matte", "wooden": "wood",
             "molded": "moulded", "tire": "tyre"}


def normalize(text: Any) -> str:
    """A name as it is compared: lower case, no accents or punctuation, British spelling."""
    s = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii").lower()
    return " ".join(_SPELLING.get(w, w) for w in re.sub(r"[^a-z0-9]+", " ", s).split())


def _index() -> Dict[str, Appearance]:
    out: Dict[str, Appearance] = {}
    for a in APPEARANCES:
        for key in (a.name,) + a.aliases:
            out.setdefault(normalize(key), a)
    return out


_INDEX = _index()


def names(category: str = "") -> List[str]:
    return [a.name for a in APPEARANCES if not category or a.category == category]


def catalogue(category: str = "") -> List[Dict[str, Any]]:
    """The library by category, for list_appearances and the ribbon: [{category, appearances: [...]}]."""
    wanted = normalize(category)
    out = []
    for cat in CATEGORIES:
        if wanted and wanted not in normalize(cat):
            continue
        rows = []
        for a in APPEARANCES:
            if a.category != cat:
                continue
            row: Dict[str, Any] = {"name": a.name, "color": list(a.color)}
            if a.tintable:
                row["any_color"] = True
            if a.opacity < 1:
                row["transparency"] = a.transparency
            if a.note:
                row["note"] = a.note
            rows.append(row)
        out.append({"category": cat, "appearances": rows})
    return out


def suggestions(text: str, limit: int = 6) -> List[str]:
    """Library names closest to ``text``: a shared word first, then similar spelling."""
    key = normalize(text)
    words = set(key.split())
    scored = []
    for k, a in _INDEX.items():
        shared = len(words & set(k.split()))
        scored.append((shared, difflib.SequenceMatcher(None, key, k).ratio(), a.name))
    out: List[str] = []
    for shared, ratio, name in sorted(scored, key=lambda s: (-s[0], -s[1])):
        if (shared or ratio >= 0.55) and name not in out:
            out.append(name)
    return out[:limit]


def find_appearance(name: Any) -> Appearance:
    """The library entry for a name as people write it ("brushed aluminum", "oak wood", "shiny red plastic").

    The whole name or an alias, else the entry most of whose words are in it, else a spelling that is
    nearly right. Raises ToolError with the closest names when nothing fits."""
    key = normalize(name)
    if not key:
        raise ToolError("give the name of an appearance, for example Oak, Brushed aluminium or Glossy plastic")
    hit = _INDEX.get(key)
    if hit is not None:
        return hit
    words = set(key.split())
    best: Optional[Appearance] = None
    best_score = (0, 0.0)
    for k, a in _INDEX.items():
        kw = k.split()
        if set(kw) <= words:  # every word of the entry is in the request
            score = (len(kw), len(k) / 100.0)
            if score > best_score:
                best, best_score = a, score
    if best is not None:
        return best
    close = difflib.get_close_matches(key, list(_INDEX), n=1, cutoff=0.82)
    if close:
        return _INDEX[close[0]]
    near = suggestions(str(name))
    raise ToolError("there is no appearance called %r in the library.%s Categories: %s (list_appearances shows them all)"
                    % (str(name)[:60], " Closest: %s." % ", ".join(near) if near else "", ", ".join(CATEGORIES)))


# engineering material (tools/materials.py) -> the appearance that looks like it; first match wins
_MATERIAL_LOOKS: Tuple[Tuple[str, str], ...] = (
    ("stainless", "Brushed steel"), ("cast iron", "Cast iron"), ("gjl", "Cast iron"), ("titanium", "Titanium"),
    ("ti-6al", "Titanium"), ("brass", "Brass"), ("bronze", "Bronze"), ("copper", "Copper"), ("gold", "Gold"),
    ("silver", "Silver"), ("alumin", "Aluminium"), ("6061", "Aluminium"), ("6082", "Aluminium"),
    ("7075", "Aluminium"), ("steel", "Steel"), ("iron", "Cast iron"), ("zinc", "Galvanised steel"),
    ("oak", "Oak"), ("walnut", "Walnut"), ("maple", "Maple"), ("beech", "Maple"), ("birch", "Maple"),
    ("pine", "Pine"), ("spruce", "Pine"), ("plywood", "Pine"), ("mdf", "MDF"), ("wood", "Oak"),
    ("pla", "3D-printed plastic"), ("petg", "3D-printed plastic"), ("asa", "3D-printed plastic"),
    ("tpu", "Rubber"), ("rubber", "Rubber"), ("silicone", "Silicone"), ("pc", "Clear plastic"),
    ("polycarbonate", "Clear plastic"), ("pmma", "Clear plastic"), ("acrylic", "Clear plastic"),
    ("glass", "Glass"), ("carbon", "Carbon fibre"), ("abs", "Satin plastic"), ("pa12", "Satin plastic"),
    ("nylon", "Satin plastic"), ("pom", "Satin plastic"), ("peek", "Satin plastic"), ("concrete", "Concrete"),
    ("granite", "Granite"), ("marble", "White marble"), ("ceramic", "Ceramic"),
)


def appearance_for_material(material: Any) -> Optional[Appearance]:
    """The appearance that looks like an engineering material ("Aluminium 6061-T6" -> Aluminium), or None."""
    key = " %s " % normalize(material)
    if not key.strip():
        return None
    for word, name in _MATERIAL_LOOKS:
        if re.search(r"(?<![a-z])%s" % re.escape(word), key):
            return _BY_NAME[name]
    return None


# ----------------------------------------------------------------------
# what an object stores, and what it is drawn with
# ----------------------------------------------------------------------

def _unit(value: Any, what: str) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ToolError("%s must be a number from 0 to 1" % what)
    if not 0.0 <= v <= 1.0:
        raise ToolError("%s must be from 0 to 1, got %g" % (what, v))
    return round(v, 4)


def make_spec(appearance: Appearance, previous: Optional[Dict[str, Any]] = None, **changes: Any) -> Dict[str, Any]:
    """What an object stores: {"name": ...} plus the :data:`OVERRIDES` that were asked for. ``previous`` is
    the object's stored spec; its changes are kept while the appearance stays the same."""
    spec: Dict[str, Any] = {"name": appearance.name}
    if previous and previous.get("name") == appearance.name:
        spec.update({k: previous[k] for k in OVERRIDES if k in previous})
    for k, v in changes.items():
        if v is None:
            continue
        if k in ("roughness", "metallic"):
            spec[k] = _unit(v, k)
        elif k == "glow":
            spec[k] = round(max(0.0, min(4.0, float(v))), 3)
        elif k == "pattern_scale":
            if not 0.05 <= float(v) <= 50:
                raise ToolError("pattern_scale must be from 0.05 to 50 (1 is the library's size)")
            spec[k] = round(float(v), 4)
        elif k == "grain":
            if v not in DIRECTIONS:
                raise ToolError("grain must be one of %s" % ", ".join(DIRECTIONS))
            spec[k] = v
        else:
            raise ToolError("unknown appearance setting %r" % k)
    return spec


def parse_spec(text: Any) -> Optional[Dict[str, Any]]:
    """The stored JSON as a spec with a known appearance, or None (nothing stored, or not readable)."""
    if isinstance(text, dict):
        data: Any = text
    else:
        if not text or not isinstance(text, str) or len(text) > MAX_STORED_CHARS:
            return None
        try:
            data = json.loads(text)
        except ValueError:
            return None
    if not isinstance(data, dict) or data.get("name") not in _BY_NAME:
        return None
    spec: Dict[str, Any] = {"name": data["name"]}
    try:
        return make_spec(_BY_NAME[data["name"]], None, **{k: data[k] for k in OVERRIDES if k in data})
    except (ToolError, TypeError, ValueError):
        return spec


def _clamp01(v: float) -> float:
    return max(0.0, min(1.0, float(v)))


def second_color(appearance: Appearance, color: Sequence[float]) -> RGB:
    """The pattern's second colour for a part coloured ``color``: as much darker (or lighter) than it as
    the library's second colour is than the library's first."""
    if appearance.color2 is None:
        return (color[0], color[1], color[2])
    if all(abs(a - b) < 0.004 for a, b in zip(color, appearance.color)):
        return appearance.color2
    lum = lambda c: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]  # noqa: E731
    k = lum(appearance.color2) / max(lum(appearance.color), 0.02)
    if k <= 1.0:
        return (_clamp01(color[0] * k), _clamp01(color[1] * k), _clamp01(color[2] * k))
    t = min(1.0, (k - 1.0) / 8.0 + 0.25)  # a lighter second colour: towards the library's
    return tuple(_clamp01(c + (c2 - c) * t) for c, c2 in zip(color, appearance.color2))  # type: ignore[return-value]


def resolve(spec: Optional[Dict[str, Any]], color: Optional[Sequence[float]] = None) -> Surface:
    """The surface to draw: the stored spec (None: the default look) with the object's own colour."""
    spec = spec or {}
    a = _BY_NAME.get(spec.get("name") or DEFAULT_NAME, DEFAULT)
    base: RGB = tuple(_clamp01(c) for c in list(color)[:3]) if color is not None else a.color  # type: ignore[assignment]
    emission = a.emission if spec.get("glow") is None else float(spec["glow"])
    return Surface(
        name=a.name, color=base, color2=second_color(a, base),
        metallic=float(spec.get("metallic", a.metallic)), roughness=float(spec.get("roughness", a.roughness)),
        pattern=a.pattern, scale=a.scale * float(spec.get("pattern_scale", 1.0)),
        strength=a.strength if a.pattern else 0.0, clearcoat=a.clearcoat, emission=emission,
        grain=spec.get("grain") or "auto")


def describe(spec: Optional[Dict[str, Any]]) -> str:
    """One line for tool results and the Properties panel: "Oak", "Glossy plastic (roughness 0.3)"."""
    if not spec:
        return DEFAULT_NAME
    extra = ["%s %s" % (k.replace("_", " "), spec[k]) for k in OVERRIDES if k in spec]
    return spec["name"] + (" (%s)" % ", ".join(extra) if extra else "")


def all_names() -> Iterable[str]:
    return _BY_NAME.keys()
