# Appearances, environments and rendered pictures

For showing a design, not for engineering it. An **appearance** is what a part looks like: oak, brushed
aluminium, glossy red plastic, glass. An **environment** is where the model stands: the backdrop, the
lights, the floor, the shadows and the reflections. A **rendered picture** shows both.

An appearance is separate from the part's [material](materials.md). The material gives mass and
strength; the appearance changes neither. A steel bracket can look like gold.

Ask in plain language:

- *"Make the base oak and the button glossy red plastic."*
- *"The cover is tinted glass, the screws are chrome."*
- *"Make the lamp shade glow."*
- *"Show it in the dark showroom."*
- *"Put it on a marble table at sunset, with warm low light from the left."*
- *"Render a picture from the front and save it as renders/lamp.png."*

![Eighteen spheres with appearances from the library: woods, metals, plastics, glass, paint, stone, carbon
fibre, rubber, leather, 3D-printed plastic, concrete and a glowing one](images/appearances.webp)

## Where they show

| | Appearances | Environment |
|---|---|---|
| The web and desktop app's 3D view | yes, live | yes, live |
| Rendered pictures (`render_image`) | yes | yes |
| FreeCAD's own 3D view (the add-on) | colour and transparency only | no |
| MCP clients | in `render_image` pictures | in `render_image` pictures |

Both are saved in the FCStd file: the appearance on each object, the environment with the document.

## The appearance library

64 appearances in nine groups. Those marked * take the part's colour: give a colour with them (*"glossy
red plastic"*), or keep the one the part has.

| Group | Appearances |
|---|---|
| Wood | Oak, Walnut, Maple, Cherry, Pine, Mahogany, Ebony, Bamboo, MDF, Cork |
| Metal | Steel, Brushed steel, Aluminium, Brushed aluminium, Polished aluminium, Anodised aluminium*, Chrome, Mirror, Silver, Gold, Brass, Copper, Bronze, Titanium, Cast iron, Galvanised steel, Blackened steel, Rusty steel |
| Plastic | Glossy plastic*, Satin plastic*, Matte plastic*, Textured plastic*, Clear plastic*, Frosted plastic*, 3D-printed plastic*, Rubber*, Silicone* |
| Glass | Glass*, Frosted glass*, Tinted glass* |
| Paint | Glossy paint*, Matte paint*, Metallic paint*, Powder coat* |
| Stone | White marble, Black marble, Granite, Concrete, Ceramic*, Terracotta, Tiles |
| Other | Carbon fibre, Leather*, Fabric*, Cardboard, Paper*, Glowing* |
| Ground | Grass, Sand, Asphalt, Snow, Water, Blueprint grid (made for floors, usable on parts) |
| Basic | Default* (the part's plain colour; removes an appearance) |

Names are understood as people write them: "brushed aluminum", "oak wood", "carbon fiber", "shiny
plastic", "car paint", "a red button". A name that matches nothing is an error that lists the closest
ones.

Patterns (wood grain, brushing, marble veins, weave, printed layers, tiles) are solid: they run through
the part, so a cut or a hole shows the same wood. They have a real size in millimetres, and fade to an
even tone when the part is too small in the picture to show them.

### `set_appearance`

| Setting | Meaning |
|---|---|
| `objects` | the objects, by name or label |
| `appearance` | a name from the library; `Default` removes it |
| `color` | the colour, for appearances that take one |
| `transparency` | 0 to 100; glass and clear plastic bring their own |
| `roughness` | the gloss: 0 like a mirror, 1 matte |
| `metallic` | 0 or 1 |
| `pattern_scale` | the pattern's size: 2 is twice as coarse |
| `grain` | the direction of grain, brushing or layers: `x`, `y`, `z`, or `auto` (the part's longest side; printed layers stack along z) |
| `glow` | how strongly the surface glows in its colour: 1 to 2 is a lit lamp or button |
| `visible` | show or hide, as before |

The settings after `transparency` change the chosen appearance for these objects only and stay until
another appearance is chosen. `list_appearances` lists the library (by `category`, or the closest to a
`search`) and which objects have an appearance.

In the app, select a part and choose **Appearance** in the ribbon's Part group, next to Colour; the
field suggests the library's names. The Properties panel shows a part's appearance, and the copilot
sees it in the document summary (`... looks like 'Oak'`).

## Environments

Ten are ready-made:

![The same model in the ten ready-made environments](images/environments.webp)

<sub>Top row: Studio, Product white, Dark showroom, Daylight, Sunset. Bottom row: Night, Workshop, Gallery,
Neon, Blueprint.</sub>

| Environment | What it is |
|---|---|
| `studio` Studio | A photo studio: light grey backdrop, soft light from the front left, soft shadows |
| `product` Product white | A catalogue picture: pure white all round, even light, a faint shadow |
| `showroom` Dark showroom | Dramatic: black backdrop, a glossy black floor that mirrors the model, a strong light and a cool rim light |
| `daylight` Daylight | Outdoors at noon: blue sky, bright sun, crisp shadows on concrete |
| `sunset` Sunset | Golden hour: an orange horizon under a violet sky, a low warm sun, long shadows |
| `night` Night | Moonlight: deep blue all round, cool light from above and a warm lamp from the side |
| `workshop` Workshop | On an oak workbench under a warm lamp, a dim room behind |
| `gallery` Gallery | A museum: warm white walls, a polished marble floor, a spotlight from above |
| `neon` Neon | A dark stage lit from two sides in magenta and cyan, with a mirroring floor |
| `blueprint` Blueprint | Technical: a blue backdrop and a drawing grid as the floor, flat light, no shadows |

`plain` is the ordinary 3D view: no floor, no shadows, with edges and the grid.

In the app, the 3D view's **Environment** menu lists them; **Describe your own…** puts *"Set up the
environment: "* in the chat for you to finish.

### Describing your own

Say what you want: *"a garden at dusk, warm low light from the left, on grass"*, *"like the dark
showroom, but with a white marble floor"*, *"make the shadows softer"*. The copilot turns the
description into the settings below, gives the environment a name and stores it with the document. A
later description changes the current environment and keeps the rest of it.

### `set_environment`

| Setting | Meaning |
|---|---|
| `preset` | a ready-made environment, or `plain`. Other settings given with it change that preset; without it they change the current environment |
| `name` | a name for an environment of your own |
| `background_top`, `background_bottom` | the backdrop's colours: `[r, g, b]` from 0 to 1, `[r, g, b]` from 0 to 255, or `"#rrggbb"` |
| `lights` | up to three, each with `from` (where the light is, seen from the model: `[x, y, z]`, z up, the front is −y), `color` and `intensity` (1 is a main light). The first casts the shadows |
| `ambient` | soft light from all round: 0.1 dark and dramatic, 0.5 flat and even |
| `camera_light` | a light that follows the camera, so that nothing facing it is dark |
| `ground` | the floor: `appearance` (any from the library: Oak, Concrete, White marble, Grass, Water, …, or `plain`), `color`, `roughness`, `reflection` (0.2 polished, 0.6 a mirror); `show: false` removes it |
| `shadows` | how dark: 0 none to 1 black |
| `shadow_softness` | 0 sharp like the sun to 1 very soft |
| `exposure` | overall brightness: 1 normal |

The floor lies under the lowest point of the model and fades into the backdrop at a distance. In
FreeCAD, changing the environment is not an undo step: set another one, or `plain`. The app's version
history records it like any other change, so Undo there brings the previous one back.

## Rendered pictures

`render_image` renders a picture of the model with its appearances in the document's environment (or
in the ready-made `environment` you name, which leaves the document's as it is).

| Setting | Meaning |
|---|---|
| `view` | `iso` (default), `front`, `back`, `left`, `right`, `top`, `bottom`, or `current` |
| `width`, `height` | in pixels: 1024 × 768 by default, up to 1920 × 1200 |
| `environment` | render in this ready-made environment |
| `path` | also save the picture as a `.png` file; `overwrite` replaces an existing one |

The picture appears in the chat. It takes seconds, more for large pictures and models; `capture_view`
stays the quick tool the copilot uses to check geometry. `set_environment` and `render_image` are in
the `rendering` tool group, which the copilot loads when it needs them.

## What to expect

- This is a look for presentations, not a physically exact renderer. Light comes from up to three
  lights and the surroundings; the first light casts shadows; a floor can mirror the model. Parts do not
  mirror each other, glass does not bend light, and a glowing part does not light its neighbours.
- A see-through part shows what is behind it, but not a second see-through part behind the first.
- In an environment other than `plain`, the app's 3D view does not draw edges or the grid.
- [Hands-on mode](hands-on.md) works in an environment: the environment's floor is the floor the parts
  lie on, a part keeps its pattern while you move it, and it casts the environment's shadow from where it
  is. An environment without a floor, or without shadows, gets hands-on mode's own grid or shadows.
- The app's 3D view and `render_image` use the same shading, so a picture looks like the view.
