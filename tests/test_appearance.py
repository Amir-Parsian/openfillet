"""Appearances, environments, shading and rendered pictures (no FreeCAD needed)."""

import json
import statistics

import pytest

from openfillet.scene import appearance_library as library
from openfillet.scene import environment as environments
from openfillet.scene import shading
from openfillet.scene.model import Scene, SceneObject
from openfillet.scene.raster import Camera, RenderTimeout
from openfillet.scene.render import MAX_PIXELS, render, render_png
from openfillet.scene.png import decode_png
from openfillet.tools import build_registry
from openfillet.tools.registry import ToolError


# ----------------------------------------------------------------------
# the library
# ----------------------------------------------------------------------

def test_the_library_covers_what_things_are_made_of():
    assert len(library.APPEARANCES) >= 60 and len({a.name for a in library.APPEARANCES}) == len(library.APPEARANCES)
    assert library.CATEGORIES == ("Basic", "Wood", "Metal", "Plastic", "Glass", "Paint", "Stone", "Other", "Ground")
    assert all(len(library.names(c)) >= 3 for c in library.CATEGORIES[1:])
    for a in library.APPEARANCES:
        assert a.pattern in library.PATTERNS and (not a.pattern or a.pattern in shading.PATTERN_DETAIL), a.name
        assert 0 <= a.metallic <= 1 and 0 <= a.roughness <= 1 and 0 < a.opacity <= 1 and a.scale > 0, a.name
        assert all(0 <= c <= 1 for c in a.color) and library.find_appearance(a.name) is a
        assert all(library.find_appearance(alias) is a for alias in a.aliases), a.name
    # the catalogue for a menu: what takes any colour, and what is see-through
    glass = library.catalogue("Glass")[0]["appearances"]
    assert glass[0] == {"name": "Glass", "color": [0.86, 0.94, 0.95], "any_color": True, "transparency": 78}
    assert [c["category"] for c in library.catalogue()] == list(library.CATEGORIES)


def test_names_as_people_write_them():
    found = lambda text: library.find_appearance(text).name  # noqa: E731
    assert found("Oak") == found("oak wood") == found("  OAK ") == "Oak"
    assert found("brushed aluminum") == "Brushed aluminium"  # the other spelling
    assert found("carbon fiber") == "Carbon fibre" and found("Walnutt") == "Walnut"  # and a typo
    assert found("shiny red plastic") == found("a red button") == "Glossy plastic"  # the colour is given apart
    assert found("car paint") == "Metallic paint" and found("neon") == "Glowing"
    with pytest.raises(ToolError) as err:
        library.find_appearance("unobtainium")
    assert "list_appearances" in str(err.value) and "Categories: Basic, Wood" in str(err.value)
    with pytest.raises(ToolError) as err:
        library.find_appearance("matte black")
    assert "Closest: Matte plastic, Matte paint" in str(err.value)
    with pytest.raises(ToolError):
        library.find_appearance("")
    # an engineering material has a look
    look = lambda material: getattr(library.appearance_for_material(material), "name", None)  # noqa: E731
    assert [look(m) for m in ("Aluminium 6061-T6", "Stainless steel 304", "PLA", "Oak", "Unobtainium")] == [
        "Aluminium", "Brushed steel", "3D-printed plastic", "Oak", None]


def test_what_an_object_stores_and_what_it_is_drawn_with():
    oak = library.find_appearance("oak")
    spec = library.make_spec(oak, None, grain="y", pattern_scale=2, roughness=None)
    assert spec == {"name": "Oak", "pattern_scale": 2.0, "grain": "y"}
    assert library.describe(spec) == "Oak (pattern scale 2.0, grain y)" and library.describe(None) == "Default"
    # changes are kept while the appearance stays, and dropped with another one
    assert library.make_spec(oak, spec, roughness=0.3) == dict(spec, roughness=0.3)
    assert library.make_spec(library.find_appearance("chrome"), spec) == {"name": "Chrome"}
    for bad in ({"roughness": 2}, {"metallic": "very"}, {"pattern_scale": 0}, {"grain": "w"}, {"shine": 1}):
        with pytest.raises(ToolError):
            library.make_spec(oak, None, **bad)
    # what is stored is read back; anything else is no appearance
    assert library.parse_spec(json.dumps(spec)) == spec
    assert library.parse_spec('{"name": "Oak", "roughness": 7}') == {"name": "Oak"}
    for junk in ("", None, "oak", "[1]", '{"name": "Nope"}', "{" * 3000):
        assert library.parse_spec(junk) is None

    surface = library.resolve(spec)
    assert (surface.name, surface.pattern, surface.color, surface.scale) == ("Oak", "wood", oak.color, oak.scale * 2)
    assert surface.axis((10, 80, 5)) == 1 and library.resolve({"name": "Oak"}).axis((10, 20, 90)) == 2  # along the part
    assert library.resolve({"name": "3D-printed plastic"}).axis((90, 20, 10)) == 2  # layers stack along z
    sent = surface.payload((10, 80, 5))
    assert sent["pattern"] == library.PATTERNS["wood"] and sent["axis"] == 1 and sent["color2"] == list(oak.color2)
    assert surface.key() != library.resolve(dict(spec, roughness=0.3)).key()
    # a plastic takes the part's colour; its pattern's second colour follows
    red = library.resolve({"name": "3D-printed plastic", "glow": 0.5}, (0.8, 0.1, 0.1))
    assert red.color == (0.8, 0.1, 0.1) and red.emission == 0.5
    assert red.color2[0] < 0.8 and red.color2[1] < 0.1 and red.color2[0] > 4 * red.color2[1]
    plain = library.resolve(None, (0.2, 0.4, 0.6))
    assert (plain.name, plain.color, plain.payload()["pattern"]) == ("Default", (0.2, 0.4, 0.6), 0)


# ----------------------------------------------------------------------
# environments
# ----------------------------------------------------------------------

def test_ten_ready_made_environments():
    assert environments.PRESET_IDS == ("studio", "product", "showroom", "daylight", "sunset", "night", "workshop",
                                       "gallery", "neon", "blueprint")
    assert environments.CHOICES == ("plain",) + environments.PRESET_IDS
    public = environments.presets_public()
    assert [p["id"] for p in public] == list(environments.CHOICES) and all(p["name"] and p["summary"] for p in public)
    assert all(len(p["colors"]) == 3 for p in public[1:])
    for env in environments.PRESETS.values():
        assert not env.plain and env.background is not None and 1 <= len(env.lights) <= environments.MAX_LIGHTS
        assert env.ground is None or not env.ground.appearance or library.find_appearance(env.ground.appearance)
        assert environments.from_dict(json.loads(json.dumps(env.to_dict()))) is env  # stored by its id
        assert env.name in env.describe() and "light" in env.describe()
        sent = env.payload(120.0)
        assert sent["plain"] is False and len(sent["camera_light_from"]) == 3
        if env.ground is not None:
            assert len(sent["ground"]["color"]) == 3 and "pattern" in sent["ground"]["surface"]
        json.dumps(sent)
    assert environments.PLAIN.plain and environments.PLAIN.payload(10.0)["plain"] is True
    assert environments.find_preset("Dark showroom").id == "showroom" and environments.find_preset("PRODUCT white").id == "product"
    with pytest.raises(ToolError) as err:
        environments.find_preset("a sunny day")
    assert "studio, product, showroom" in str(err.value)
    # a blueprint's grid has round cells, about an eighth of the model or a little more
    grid = environments.ground_surface(environments.PRESETS["blueprint"].ground, 100.0)
    assert (grid.pattern, grid.scale) == ("grid", 20.0)
    assert environments.ground_surface(environments.PRESETS["blueprint"].ground, 1700.0).scale == 500.0
    # a wooden floor's boards grow under a large model
    boards = environments.ground_surface(environments.PRESETS["workshop"].ground, 3000.0)
    assert boards.scale == pytest.approx(20 * library.find_appearance("oak").scale)


def test_an_environment_from_a_description():
    studio = environments.PRESETS["studio"]
    assert environments.build({"preset": "studio"}) is studio and environments.build({"preset": "plain"}).plain
    # what the copilot makes of "a garden at dusk, warm low light from the left, on grass"
    env = environments.build({
        "name": "Garden at dusk", "background_top": "#334477", "background_bottom": [240, 150, 100],
        "lights": [{"from": [-1, -0.5, 0.3], "color": "#ffb060", "intensity": 1.1}],
        "ground": {"appearance": "grass"}, "shadows": 0.6, "shadow_softness": 0.2}, studio)
    assert (env.id, env.name, env.based_on) == ("custom", "Garden at dusk", "studio")
    assert env.background[0] == pytest.approx((0.2, 0.2667, 0.4667), abs=1e-3)
    assert env.background[1] == pytest.approx((240 / 255, 150 / 255, 100 / 255))
    assert env.sky[1] == env.background[1]  # the light from around follows the backdrop
    assert len(env.lights) == 1 and env.lights[0].intensity == 1.1 and env.lights[0].direction[0] < -0.8
    assert sum(c * c for c in env.lights[0].direction) == pytest.approx(1.0)
    assert (env.ground.appearance, env.shadow, env.shadow_softness) == ("Grass", 0.6, 0.2)
    assert env.ambient == studio.ambient and env.exposure == studio.exposure  # what was not said stays
    assert env.describe() == "Garden at dusk (custom, from Studio): Grass floor, 1 light, sharp shadows"
    # it is stored and read back
    again = environments.from_dict(json.loads(json.dumps(env.to_dict())))
    assert again.to_dict() == env.to_dict() and again.key() == env.key()
    # one change to it keeps the rest
    darker = environments.build({"exposure": 0.6, "ground": {"show": False}}, env)
    assert (darker.name, darker.exposure, darker.ground, darker.lights) == ("Garden at dusk", 0.6, None, env.lights)
    for bad, why in (({"fog": 1}, "unknown environment setting"), ({"lights": [{"from": [0, 0, 0]}]}, "direction"),
                     ({"lights": [{"from": [1, 0, 0]}] * 4}, "up to 3"), ({"exposure": 99}, "0.2 to 4"),
                     ({"ground": {"appearance": "lava"}}, "no appearance"), ({"background_top": "#12"}, "background_top"),
                     ({"preset": "moon"}, "no ready-made environment")):
        with pytest.raises(ToolError) as err:
            environments.build(bad, studio)
        assert why in str(err.value), bad
    assert environments.from_dict("junk").plain and environments.from_dict({"id": "custom", "lights": "x"}).plain


class _Doc:
    """A document as environments are stored in it: FreeCAD's Meta is a dict of strings that is replaced whole."""

    def __init__(self):
        self.Meta = {"Other": "kept"}


def test_the_environment_is_stored_with_the_document():
    doc, state = _Doc(), {}
    assert environments.stored(doc, state).plain
    environments.store(doc, environments.PRESETS["neon"], state)
    assert json.loads(doc.Meta[environments.META_KEY])["id"] == "neon" and doc.Meta["Other"] == "kept"
    assert environments.stored(doc, {}) is environments.PRESETS["neon"]
    environments.store(doc, environments.PLAIN, state)
    assert environments.META_KEY not in doc.Meta and doc.Meta == {"Other": "kept"}
    # a document that cannot hold it: the session remembers
    environments.store(object(), environments.PRESETS["night"], state)
    assert environments.stored(object(), state) is environments.PRESETS["night"]
    assert environments.stored(None, None).plain


# ----------------------------------------------------------------------
# shading
# ----------------------------------------------------------------------

def test_noise_is_the_same_as_in_the_browser():
    table = shading.noise_table()
    # tests/js/viewmath.test.js pins the 3D view's table to the same bytes
    assert len(table) == 65536 and table[:8].hex() == "62410c640fcc9562" and table[-8:].hex() == "63634760c29e2ffe"
    assert shading.vnoise(3.0, 5.0, 0.0) == table[5 * 256 + 3] / 255.0 == shading.cell_noise(3, 5, 0)
    assert shading.vnoise(3.0, 5.0, 2.0) == table[((5 + 34) & 255) * 256 + ((3 + 74) & 255)] / 255.0  # a layer along z
    assert shading.vnoise(-1.0, -1.0, 0.0) == table[255 * 256 + 255] / 255.0  # it repeats
    values = [shading.vnoise(0.173 * i, 0.091 * i, 0.057 * i) for i in range(2000)]
    assert 0 <= min(values) < 0.2 and 0.8 < max(values) <= 1 and 0.4 < statistics.mean(values) < 0.6
    assert max(abs(a - b) for a, b in zip(values, values[1:])) < 0.25  # smooth


def test_patterns():
    assert set(shading.PATTERN_DETAIL) == set(library.PATTERNS) - {""}
    for kind, (_detail, mean) in shading.PATTERN_DETAIL.items():
        values = [shading.pattern(kind, 0.37 * i, 0.91 * i % 13.0, 0.11 * i, 0.0, 0.0, 1.0, 1.0, 0, 0.01) for i in range(3000)]
        assert min(values) >= 0 and max(values) <= 1 and max(values) - min(values) > 0.8, kind
        assert statistics.mean(values) == pytest.approx(mean, abs=0.05), kind
        # detail smaller than a pixel is its average, not flicker
        assert shading.pattern(kind, 1.3, 2.1, 0.4, 0.0, 0.0, 1.0, 1.0, 0, 50.0) == pytest.approx(mean, abs=0.051), kind
        # and its size is in millimetres
        assert shading.pattern(kind, 2.6, 4.2, 0.8, 0.0, 0.0, 1.0, 2.0, 0, 0.01) == pytest.approx(
            shading.pattern(kind, 1.3, 2.1, 0.4, 0.0, 0.0, 1.0, 1.0, 0, 0.005))
    # wood grain runs along the axis: little change along it, rings across it
    along = [shading.pattern("wood", 0.05 * i, 3.0, 4.0, 0, 0, 1, 1.0, 0, 0.001) for i in range(200)]
    across = [shading.pattern("wood", 3.0, 0.05 * i, 4.0, 0, 0, 1, 1.0, 0, 0.001) for i in range(200)]
    change = lambda values: statistics.mean(abs(a - b) for a, b in zip(values, values[1:]))  # noqa: E731
    assert change(along) < 0.2 * change(across)
    # printed layers stack along the axis and nowhere else
    assert shading.pattern("layers", 0.3, 7.0, 0.25, 0, 0, 1, 1.0, 2, 0.001) == shading.pattern("layers", 9.1, 2.0, 0.25, 0, 0, 1, 1.0, 2, 0.001)
    # a grid's lines are on the side of the part that is looked at
    assert shading.pattern("grid", 10.0, 3.3, 7.7, 0, 0, 1, 10.0, 2, 0.01) == 1.0
    assert shading.pattern("grid", 5.0, 5.0, 7.7, 0, 0, 1, 10.0, 2, 0.01) == 0.0
    assert shading.pattern("grid", 5.0, 5.0, 10.0, 1, 0, 0, 10.0, 2, 0.01) == 1.0


def test_tone_curve():
    assert shading.tone(0.0) == 0.0 and shading.tone(-1.0) == 0.0 and shading.tone(1.2) == 1.0 == shading.tone(9.0)
    assert shading.tone(0.5) == pytest.approx(0.5 ** (1 / 2.2))  # plain gamma below the shoulder
    values = [shading.tone(i / 100.0) for i in range(0, 131)]
    assert values == sorted(values) and values[100] < 1.0  # bright light rolls off into white
    for y in (0.0, 0.1, 0.5, 0.9, 0.95, 1.0):
        assert shading.tone(shading.untone(y)) == pytest.approx(y, abs=1e-9)
    assert (shading.to_byte(0.0), shading.to_byte(5.0)) == (0, 255)
    assert shading.to_linear((0.5, 1.0, -1.0)) == (pytest.approx(0.5 ** 2.2), 1.0, 0.0)


def _lit(lobes, albedo, shade=1.0):
    return [lobes[i] + albedo * lobes[3 + i] + shade * (lobes[6 + i] + albedo * lobes[9 + i]) for i in range(3)]


def test_light_on_a_surface():
    right, up, forward = Camera.standard("iso").basis()
    view = tuple(-c for c in forward)
    plain = shading.Lighting(environments.PLAIN, right, up, forward)
    studio = shading.Lighting(environments.PRESETS["studio"], right, up, forward)
    # the plain environment has one light at the camera, which casts no shadow
    lobes = plain.lobes(view, 0.0, 0.5, 0.0)
    assert lobes[6:] == (0.0,) * 6 and len(plain.lights) == 1 and not plain.key
    assert _lit(lobes, 0.8)[0] > 2 * _lit(plain.lobes(right, 0.0, 0.5, 0.0), 0.8)[0]  # facing it or edge on
    # a studio's first light casts the shadows: its share is apart
    key = environments.PRESETS["studio"].lights[0].direction
    facing, away = studio.lobes(key, 0.0, 0.5, 0.0), studio.lobes(tuple(-c for c in key), 0.0, 0.5, 0.0)
    assert min(facing[9:]) > 0.3 and away[6:] == (0.0,) * 6
    assert _lit(facing, 0.8, 0.0)[1] < 0.6 * _lit(facing, 0.8, 1.0)[1]
    # the light is linear in the colour: twice the albedo, twice the coloured part
    assert _lit(facing, 0.8)[0] - _lit(facing, 0.4)[0] == pytest.approx(_lit(facing, 0.4)[0] - _lit(facing, 0.0)[0])
    # a metal has no colour of its own in soft light, only what it mirrors; a rough one mirrors a blur
    top = (0.0, 0.0, 1.0)
    metal, plastic = studio.lobes(top, 1.0, 0.1, 0.0), studio.lobes(top, 0.0, 0.1, 0.0)
    assert _lit(metal, 0.0) == pytest.approx([0.0, 0.0, 0.0], abs=0.03) and _lit(plastic, 0.0)[0] > 0.02
    assert _lit(metal, 0.9)[0] > 0.3
    # a clearcoat adds a mirror on top
    assert studio.lobes(top, 0.0, 0.6, 1.0)[0] > studio.lobes(top, 0.0, 0.6, 0.0)[0]
    # what a mirror shows: the sky above, the floor below, a bright patch at a light
    up_there, level, down = studio.sky(top), studio.sky((1.0, 0.0, 0.0)), studio.sky((0.0, 0.0, -1.0))
    assert down == pytest.approx(studio.floor) and up_there != level
    assert studio.sky(key)[0] > studio.sky((-key[0], -key[1], key[2]))[0]
    night = shading.Lighting(environments.PRESETS["night"], right, up, forward)
    assert sum(night.zenith) < 0.1 * sum(studio.zenith)


# ----------------------------------------------------------------------
# rendered pictures
# ----------------------------------------------------------------------

def box(name, size, origin=(0.0, 0.0, 0.0)):
    """A closed box with six faces of two triangles, wound outwards."""
    (sx, sy, sz), (ox, oy, oz) = size, origin
    o = SceneObject(name, name, "Part::Feature", key=name, closed=True)
    quads = [((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)),
             ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)), ((1, 1, 0), (0, 1, 0), (0, 1, 1), (1, 1, 1)),
             ((0, 1, 0), (0, 0, 0), (0, 0, 1), (0, 1, 1)), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))]
    o.face_tris.append(0)
    o.face_verts.append(0)
    o.edge_verts.append(0)
    for quad in quads:
        base = len(o.positions) // 3
        for i, j, k in quad:
            o.positions.extend([ox + i * sx, oy + j * sy, oz + k * sz])
        o.indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])
        o.face_tris.append(len(o.indices) // 3)
        o.face_verts.append(len(o.positions) // 3)
    return o


def look(obj, name, color=None, **changes):
    entry = library.find_appearance(name)
    obj.surface = library.resolve(library.make_spec(entry, None, **changes), color or entry.color)
    obj.color, obj.opacity = obj.surface.color, entry.opacity
    return obj


def slab_and_post(slab="Oak", post="Matte plastic"):
    """A 60 x 40 x 6 slab with a 10 x 10 x 30 post standing in its middle."""
    scene = Scene()
    scene.objects.append(look(box("slab", (60.0, 40.0, 6.0)), slab))
    scene.objects.append(look(box("post", (10.0, 10.0, 30.0), (25.0, 15.0, 6.0)), post, (0.2, 0.4, 0.8)))
    return scene


W, H = 240, 180


def from_top(scene, env, **kw):
    """Render from the top; returns a function giving the colour at a point (x, y) of the model, and the stats."""
    stats = {}
    rgb = render(scene, Camera.standard("top"), W, H, env, stats=stats, **kw)
    assert len(rgb) == W * H * 3
    box_ = scene.bounds()
    cx, cy, mm = (box_[0] + box_[3]) / 2, (box_[1] + box_[4]) / 2, stats["mm_per_pixel"]

    def at(x, y):
        i = (int(round(H / 2 - (y - cy) / mm)) * W + int(round(W / 2 + (x - cx) / mm))) * 3
        return tuple(rgb[i:i + 3])

    return at, stats, rgb


def test_a_picture_has_the_floor_the_shadows_and_the_backdrop():
    scene = slab_and_post("Matte plastic")
    daylight = environments.PRESETS["daylight"]
    at, stats, rgb = from_top(scene, daylight)
    assert stats == {"triangles": 24, "shadows": True, "floor": True, "reflections": False,
                     "mm_per_pixel": stats["mm_per_pixel"]}
    # the sun is at the front left: the post's shadow lies on the slab behind it to the right, and on the floor
    sun = daylight.lights[0].direction
    assert sun[0] < 0 and sun[1] < 0 and sun[2] > 0.5
    lit, shadowed = at(15, 8), at(41, 31)
    assert min(lit) > 130 and sum(shadowed) < 0.75 * sum(lit)
    floor, slab_shadow, post_shadow = at(-4, -4), at(20, 43), at(46, 43)  # concrete, in the sun and behind the model
    assert max(floor) - min(floor) < 25 and sum(post_shadow) < sum(slab_shadow) < sum(floor) - 30
    assert at(64, 43) == pytest.approx(floor, abs=8)  # the shadow ends
    assert at(30, 20)[2] > 150 and at(30, 20)[2] > 2 * at(30, 20)[0]  # the blue post's top
    # without shadows the two sides of the post look alike
    flat, _stats, _ = from_top(scene, environments.build({"shadows": 0}, daylight))
    assert flat(15, 8) == flat(41, 31) == lit and flat(46, 43) == pytest.approx(floor, abs=8)
    assert rgb == render(scene, Camera.standard("top"), W, H, daylight)  # the same picture every time

    # seen from the side there is the backdrop above the floor's horizon; from below no floor at all
    stats = {}
    side = render(scene, Camera.standard("front"), W, H, daylight, stats=stats)
    assert not stats["floor"] and tuple(side[:3]) == tuple(int(c * 255 + 0.5) for c in daylight.background[0])
    assert tuple(side[-3:]) == tuple(int(c * 255 + 0.5) for c in daylight.background[1])
    # the plain environment: the view's own backdrop, no floor, no shadows
    stats = {}
    plain = render(scene, Camera.standard("iso"), W, H, stats=stats)
    assert not stats["floor"] and not stats["shadows"] and tuple(plain[:3]) == (222, 229, 239)
    assert tuple(render(scene, Camera.standard("iso"), W, H, background="white")[:3]) == (255, 255, 255)
    width, height, pixels = decode_png(render_png(scene, Camera.standard("iso"), 64, 48))
    assert (width, height, len(pixels)) == (64, 48, 64 * 48 * 3)


def test_appearances_in_a_picture():
    gallery = environments.build({"shadows": 0}, environments.PRESETS["gallery"])
    row = lambda at: [at(8, y) for y in range(2, 39)]  # noqa: E731  across the slab (and its grain), beside the post
    spread = lambda colours: statistics.pstdev(sum(c) for c in colours)  # noqa: E731
    oak, _stats, _ = from_top(slab_and_post("Oak"), gallery)
    plastic, _stats, _ = from_top(slab_and_post("Matte plastic"), gallery)
    assert spread(row(oak)) > 15 and spread(row(plastic)) < 1  # wood has grain, plastic is even
    assert all(c[0] > c[1] > c[2] for c in row(oak))  # and its colours
    # the grain's direction and size are the object's own
    scene = slab_and_post()
    look(scene.objects[0], "Oak", grain="y", pattern_scale=3)
    turned, _stats, _ = from_top(scene, gallery)
    assert row(turned) != row(oak)
    # a glowing part is bright in the dark, and lights nothing else
    night = environments.PRESETS["night"]
    dark, _stats, _ = from_top(slab_and_post(post="Matte plastic"), night)
    scene = slab_and_post()
    look(scene.objects[1], "Glowing", (0.2, 0.4, 0.8))
    glow, _stats, _ = from_top(scene, night)
    assert sum(glow(30, 20)) > sum(dark(30, 20)) + 100 and glow(8, 8) == dark(8, 8)
    # glass shows what is under it, tinted; chrome mirrors the sky instead of having a colour
    scene = slab_and_post()
    look(scene.objects[1], "Glass")
    through, _stats, _ = from_top(scene, gallery)
    under, clear = through(30, 20), oak(8, 30)
    assert under[0] > under[2] and under != clear and sum(under) > 200
    scene = slab_and_post(slab="Chrome")
    chrome, _stats, _ = from_top(scene, gallery)
    assert max(chrome(8, 30)) - min(chrome(8, 30)) < 30
    # a floor that mirrors
    showroom = environments.PRESETS["showroom"]
    stats = {}
    mirrored = render(slab_and_post(), Camera.standard("iso"), W, H, showroom, stats=stats)
    dull = render(slab_and_post(), Camera.standard("iso"), W, H, environments.build({"ground": {"reflection": 0}}, showroom))
    assert stats["reflections"] and mirrored != dull
    assert mirrored[:W * 3 * 20] == dull[:W * 3 * 20]  # the difference is under the model, not in the backdrop


def test_a_picture_has_limits():
    scene = slab_and_post()
    with pytest.raises(ValueError):
        render(scene, Camera.standard("iso"), 4000, MAX_PIXELS // 4000 + 1)
    with pytest.raises(RenderTimeout):
        render(scene, Camera.standard("iso"), 640, 480, environments.PRESETS["studio"], time_limit=1e-6)
    # nothing to show: the backdrop alone
    empty = render(Scene(), Camera.standard("iso"), 8, 4, environments.PRESETS["night"])
    assert len(empty) == 96 and empty[:3] == bytes(int(c * 255 + 0.5) for c in environments.PRESETS["night"].background[0])


def test_the_scene_carries_appearances_and_the_environment():
    scene = slab_and_post()
    sent = scene.payload()
    assert sent["environment"] is None and [o["surface"]["name"] for o in sent["objects"]] == ["Oak", "Matte plastic"]
    slab = sent["objects"][0]["surface"]
    assert slab["origin"] == [30.0, 20.0, 3.0] and slab["axis"] == 0 and slab["pattern"] == 1  # along its length
    scene.environment = environments.PRESETS["workshop"]
    sent = scene.payload()
    assert sent["environment"]["id"] == "workshop" and sent["environment"]["ground"]["surface"]["pattern"] == 1
    json.dumps(sent)
    bare = box("bare", (1.0, 1.0, 1.0))  # an engine that knows no appearances
    assert "surface" not in bare.payload()


def test_the_tools_are_there():
    reg = build_registry()
    tools = {t.name: t for t in reg}
    look_params = tools["set_appearance"].parameters["properties"]
    assert {"appearance", "color", "transparency", "roughness", "metallic", "pattern_scale", "grain", "glow"} <= set(look_params)
    env = tools["set_environment"].parameters["properties"]
    assert env["preset"]["enum"] == list(environments.CHOICES) and env["lights"]["maxItems"] == 3
    assert {"from", "color", "intensity"} == set(env["lights"]["items"]["properties"])
    assert {"show", "appearance", "color", "roughness", "reflection"} == set(env["ground"]["properties"])
    picture = tools["render_image"].parameters["properties"]
    assert picture["environment"]["enum"] == list(environments.CHOICES) and "overwrite" in picture
    assert not any(tools[n].mutates for n in ("list_appearances", "set_environment", "render_image"))
