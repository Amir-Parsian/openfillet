"""Appearances, environments and rendered pictures with a real FreeCAD (headless)."""

import base64
import json
import os

import pytest

from openfillet.agent.context import document_context
from openfillet.llm.types import ToolCall
from openfillet.scene import environment as environments
from openfillet.scene.appearance import APPEARANCE_PROPERTY, stored_appearance, stored_look
from openfillet.scene.png import decode_png
from openfillet.scene.properties import shape_measures, shape_rows
from openfillet.scene.tessellate import get_scene


def _parts(doc, App):
    box = doc.addObject("Part::Box", "Plank")
    box.Length, box.Width, box.Height = 120, 60, 8
    cyl = doc.addObject("Part::Cylinder", "Knob")
    cyl.Radius, cyl.Height = 12, 20
    cyl.Placement.Base = App.Vector(40, 30, 8)
    body = doc.addObject("PartDesign::Body", "Body")
    pad = doc.addObject("PartDesign::AdditiveBox", "Button")
    body.addObject(pad)
    body.Placement.Base = App.Vector(80, 20, 8)
    doc.recompute()
    return box, cyl, body


def test_appearances_are_kept_on_the_objects(doc, ctx, run, App):
    box, cyl, body = _parts(doc, App)
    res = run("set_appearance", objects=["Plank"], appearance="oak wood")
    assert res == {"updated": ["Plank"], "appearance": {"Plank": "Oak"}}
    assert json.loads(getattr(box, APPEARANCE_PROPERTY)) == {"name": "Oak"}
    assert [round(c, 2) for c in stored_appearance(box)[0]] == [0.74, 0.58, 0.38]  # the appearance's own colour

    # a plastic takes the colour that is given, or keeps the one the part has; a feature's look goes to its Body
    assert run("set_appearance", objects=["Button"], appearance="shiny plastic", color=[0.8, 0.1, 0.1], glow=0.5) == {
        "updated": ["Body"], "appearance": {"Body": "Glossy plastic (glow 0.5)"}}
    assert stored_look(body) == {"name": "Glossy plastic", "glow": 0.5}
    run("set_appearance", objects=["Body"], appearance="Matte plastic")
    assert [round(c, 2) for c in stored_appearance(body)[0]] == [0.8, 0.1, 0.1]
    # ... but not the colour of a wood or a metal it had before
    run("set_appearance", objects=["Plank"], appearance="Glossy paint")
    assert [round(c, 2) for c in stored_appearance(box)[0]] == [0.92, 0.92, 0.9]
    run("set_appearance", objects=["Plank"], appearance="Oak", grain="y", pattern_scale=2)

    # glass makes the part see-through; another appearance makes it solid again
    run("set_appearance", objects=["Knob"], appearance="glass")
    assert stored_appearance(cyl)[1] == 78
    run("set_appearance", objects=["Knob"], appearance="Chrome")
    assert stored_appearance(cyl)[1] == 0

    scene = get_scene(ctx)
    plank, knob, button = scene.object("Plank"), scene.object("Knob"), scene.object("Body")
    assert (plank.surface.name, plank.surface.pattern, plank.surface.grain) == ("Oak", "wood", "y")
    assert plank.surface.scale == 10.0 and knob.surface.metallic == 1.0 and knob.opacity == 1.0
    assert (button.surface.name, button.surface.roughness) == ("Matte plastic", 0.7)
    payload = scene.payload()
    sent = {o["name"]: o["surface"] for o in payload["objects"]}
    assert sent["Plank"]["pattern"] == 1 and sent["Plank"]["axis"] == 1 and sent["Plank"]["origin"] == [60.0, 30.0, 4.0]
    assert payload["environment"]["plain"] is True
    json.dumps(payload)

    # the scene follows a change of appearance without tessellating again
    key = scene.key
    run("set_appearance", objects=["Knob"], roughness=0.6)
    again = get_scene(ctx)
    assert again.key != key and again.object("Knob").positions is knob.positions
    assert again.object("Knob").surface.roughness == 0.6

    # the copilot and the Properties panel see it
    context = document_context(ctx)
    assert "looks like 'Oak (pattern scale 2.0, grain y)'" in context or 'looks like "Oak (pattern scale 2.0, grain y)"' in context
    rows = {r["name"]: r["value"] for r in shape_rows(box, shape_measures(box.Shape))}
    assert rows["Appearance"] == "Oak (pattern scale 2.0, grain y)"
    assert "Appearance" not in {r["name"] for r in shape_rows(doc.addObject("Part::Box", "Bare"), shape_measures(box.Shape))}
    doc.removeObject("Bare")

    listed = run("list_appearances", category="wood")
    assert "Oak" in listed["appearances"]["Wood"] and listed["in_use"]["Plank"].startswith("Oak")
    res = run.raw("set_appearance", objects=["Knob"], appearance="unobtainium")
    assert res.is_error and "Closest" in res.text or "Categories" in res.text
    # Default takes the appearance off again
    run("set_appearance", objects=["Plank"], appearance="default")
    assert stored_look(box) is None


def test_the_environment_is_kept_with_the_document(doc, ctx, run, App, tmp_path):
    _parts(doc, App)
    assert environments.stored(doc).plain
    res = run("set_environment", preset="showroom")
    assert res["environment"].startswith("Dark showroom") and environments.stored(doc).id == "showroom"
    scene = get_scene(ctx)
    assert scene.environment.id == "showroom" and scene.payload()["environment"]["ground"]["reflection"] == 0.55

    # one of the user's own, from a description: the settings change the current environment
    described = {"name": "Garden at dusk", "background_top": [0.2, 0.2, 0.45], "background_bottom": [0.95, 0.6, 0.4],
                 "lights": [{"from": [-1, -0.5, 0.3], "color": [1.0, 0.7, 0.4], "intensity": 1.1}],
                 "ground": {"appearance": "grass"}, "shadows": 0.6, "shadow_softness": 0.2}
    out = run.reg.execute(ToolCall("env", "set_environment", described), ctx)  # (the runner has a 'name' of its own)
    assert not out.is_error, out.text
    res = json.loads(out.text)
    env = environments.stored(doc)
    assert (env.id, env.name, env.based_on, env.ground.appearance) == ("custom", "Garden at dusk", "showroom", "Grass")
    assert len(env.lights) == 1 and env.shadow == 0.6 and "Grass floor" in res["environment"]
    assert "Environment (set_environment): " in document_context(ctx) and "Garden at dusk (custom, from Dark showroom)" in \
        document_context(ctx)
    assert get_scene(ctx).key != scene.key

    # it is saved in the file
    path = str(tmp_path / "scene.FCStd")
    doc.saveCopy(path)
    other = App.openDocument(path)
    try:
        assert environments.stored(other).name == "Garden at dusk"
    finally:
        App.closeDocument(other.Name)
        App.setActiveDocument(doc.Name)

    res = run.raw("set_environment", lights=[{"from": [0, 0, 0]}])
    assert res.is_error and "direction" in res.text
    res = run.raw("set_environment", ground={"appearance": "lava"})
    assert res.is_error and "no appearance" in res.text
    run("set_environment", preset="plain")
    assert environments.stored(doc).plain and environments.META_KEY not in dict(doc.Meta)


def test_render_image(doc, ctx, run, App, tmp_path, monkeypatch):
    _parts(doc, App)
    run("set_appearance", objects=["Plank"], appearance="Oak")
    run("set_appearance", objects=["Knob"], appearance="Chrome")
    run("set_appearance", objects=["Button"], appearance="Glossy plastic", color=[0.85, 0.05, 0.05])
    run("set_environment", preset="studio")
    monkeypatch.setattr(ctx, "file_root", str(tmp_path), raising=False)
    res = run.raw("render_image", view="iso", width=320, height=256, path="renders/lamp.png")
    assert not res.is_error, res.text
    data = json.loads(res.text)
    assert data["environment"].startswith("Studio") and data["appearances"] == ["Chrome", "Glossy plastic", "Oak"]
    assert data["saved"].endswith(os.path.join("renders", "lamp.png"))
    width, height, rgb = decode_png(base64.b64decode(res.images[0].data))
    assert (width, height) == (320, 256)
    with open(data["saved"], "rb") as fh:
        assert decode_png(fh.read())[2] == rgb
    # the studio's light backdrop in a corner, the red button and the oak plank somewhere in the picture
    assert min(rgb[:3]) > 190
    pixels = [tuple(rgb[i:i + 3]) for i in range(0, len(rgb), 3)]
    assert sum(1 for r, g, b in pixels if r > 150 and g < 70 and b < 70) > 100
    assert sum(1 for r, g, b in pixels if r > g + 25 > b + 50) > 2000

    res = run.raw("render_image", width=320, height=256, path="renders/lamp.png")
    assert res.is_error and "already exists" in res.text
    # another environment for one picture leaves the document's alone
    res = run.raw("render_image", view="front", width=256, height=256, environment="night")
    assert json.loads(res.text)["environment"].startswith("Night") and environments.stored(doc).id == "studio"
    assert max(decode_png(base64.b64decode(res.images[0].data))[2][:3]) < 60


@pytest.mark.parametrize("preset", environments.PRESET_IDS)
def test_every_ready_made_environment_renders(doc, ctx, run, App, preset):
    _parts(doc, App)
    res = run.raw("render_image", width=256, height=256, environment=preset)
    assert not res.is_error, res.text
    assert len(set(decode_png(base64.b64decode(res.images[0].data))[2])) > 20
