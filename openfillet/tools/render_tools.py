"""Pictures for show: the appearance library, the environment, and rendered pictures.

``set_appearance`` (``document_tools.py``) gives an object a look from the library
(:mod:`openfillet.scene.appearance_library`). The tools here list that library, set the
document's environment (:mod:`openfillet.scene.environment`: backdrop, lights, floor, shadows;
ten are ready-made, any other is described) and render a picture with both
(:mod:`openfillet.scene.render`). The web app's 3D view shows appearances and the environment
live; ``render_image`` is the picture to keep, and the only place they show for the copilot, the
FreeCAD add-on and MCP clients.
"""

from __future__ import annotations

import base64
import os
import time
from typing import Any, Dict, List

from ..llm.types import ImageBlock
from .fc import FreeCADContext
from .io_tools import resolve_path
from .registry import ToolError, ToolOutput, ToolRegistry, array, boolean, enum, integer, num, object_schema, string
from .view_tools import RENDER_TIME_LIMIT, _VIEWS, _camera

_RGB = "[r, g, b], each 0-1"


def _color(desc: str) -> Dict[str, Any]:
    return array({"type": "number"}, "%s: %s." % (desc, _RGB), minItems=3, maxItems=3)


def register(reg: ToolRegistry) -> None:
    from ..scene import appearance_library as library
    from ..scene import environment as environments

    @reg.tool(
        "list_appearances",
        """
        The appearance library: looks for show (wood, metals, plastics, glass, paints, stone, ...), by
        category, and which objects have one. Give a name to set_appearance(appearance=...); near names
        ("brushed aluminum", "shiny plastic") are understood there, so call this only to browse.
        """,
        {
            "category": string("Only this category, e.g. Wood or Metal."),
            "search": string("Words to look for, e.g. 'dark wood'."),
        },
        category="view",
    )
    def list_appearances(ctx: FreeCADContext, a: Dict[str, Any]):
        from ..scene.appearance import object_look

        out: Dict[str, Any] = {}
        if a.get("search"):
            out["closest"] = library.suggestions(a["search"], 8)
        groups = library.catalogue(a.get("category") or "")
        if a.get("category") and not groups:
            raise ToolError("there is no category %r; the categories are %s" % (a["category"], ", ".join(library.CATEGORIES)))
        out["appearances"] = {g["category"]: [row["name"] for row in g["appearances"]] for g in groups}
        rows = [row for g in groups for row in g["appearances"]]
        out["take_any_color"] = [row["name"] for row in rows if row.get("any_color")]
        out["see_through"] = [row["name"] for row in rows if row.get("transparency")]
        try:
            from ..scene.tessellate import scene_objects

            used = {o.Name: library.describe(object_look(o)) for o in scene_objects(ctx) if object_look(o)}
        except ToolError:  # no document
            used = {}
        if used:
            out["in_use"] = used
        return out

    @reg.tool(
        "set_environment",
        """
        Set where the model stands in the 3D view and in rendered pictures: backdrop, lights, floor and
        shadows. Either a ready-made one (preset), or one of your own from the user's description: give
        the settings that the description implies and a name. Settings given with a preset change that
        preset; without one they change the current environment. Directions are [x, y, z] in model
        coordinates: z is up, the front is -y, the right is +x. It is kept with the document.
        """,
        {
            "preset": enum("A ready-made environment: %s. plain is the ordinary view without one."
                           % "; ".join("%s (%s)" % (e.id, e.summary.split(":")[0].rstrip(".")) for e in
                                       environments.PRESETS.values()), list(environments.CHOICES)),
            "name": string("A short name for an environment of your own, e.g. 'Garden at dusk'."),
            "background_top": _color("Backdrop colour at the top of the picture"),
            "background_bottom": _color("Backdrop colour at the bottom (default: the same as the top)"),
            "lights": array(object_schema({
                "from": array({"type": "number"}, "Where the light is, seen from the model: [x, y, z], e.g. [-1, -1, 2] "
                              "from the front left above, [0, 0, 1] straight down, [1, 0, 0.2] low from the right.",
                              minItems=3, maxItems=3),
                "color": _color("The light's colour (default white)"),
                "intensity": num("Strength: 1 is a main light, 0.2-0.5 a fill or rim light.", minimum=0, maximum=4),
            }, required=["from"]), "Up to 3 lights; the first is the main light and casts the shadows.", maxItems=3),
            "ambient": num("Soft light from all round: 0.1 dark and dramatic, 0.3 a studio, 0.5 flat and even.",
                           minimum=0, maximum=2),
            "camera_light": num("A light that follows the camera, so that nothing facing it is dark (0 off, 1 strong).",
                                minimum=0, maximum=2),
            "ground": object_schema({
                "show": boolean("false removes the floor."),
                "appearance": string("The floor's look from the appearance library: Oak, Concrete, White marble, Grass, "
                                     "Sand, Asphalt, Snow, Water, Tiles, Blueprint grid, ...; 'plain' is one colour."),
                "color": _color("The floor's colour"),
                "roughness": num("Of a plain floor: 0 polished to 1 matte.", minimum=0, maximum=1),
                "reflection": num("How much the floor mirrors the model: 0 none, 0.2 polished, 0.6 a mirror.",
                                  minimum=0, maximum=1),
            }),
            "shadows": num("How dark shadows are: 0 none to 1 black.", minimum=0, maximum=1),
            "shadow_softness": num("0 sharp (sun) to 1 very soft (overcast, a light box).", minimum=0, maximum=1),
            "exposure": num("Overall brightness: 1 normal, below darker.", minimum=0.2, maximum=4),
        },
        category="view",
    )
    def set_environment(ctx: FreeCADContext, a: Dict[str, Any]):
        doc = ctx.active_doc()
        current = environments.stored(doc, ctx.state)
        env = environments.build(a, current)
        environments.store(doc, env, ctx.state)
        out: Dict[str, Any] = {"environment": env.describe()}
        if ctx.Gui is not None:
            out["shown_in"] = "render_image (FreeCAD's own 3D view does not show environments)"
        else:
            out["shown_in"] = "the 3D view and render_image"
        return out

    @reg.tool(
        "render_image",
        """
        Render a picture of the model for show: appearances, the environment's backdrop, lights, floor,
        shadows and reflections, smooth edges. Slower than capture_view (seconds), which stays the
        tool for checking geometry. The picture is shown to the user; path also saves it as a PNG file.
        """,
        {
            "view": enum("Camera direction.", ["current"] + list(_VIEWS), default="iso"),
            "fit": boolean("Fit all objects in the picture (default true).", default=True),
            "width": integer("Width in pixels (default 1024).", default=1024, minimum=256, maximum=1920),
            "height": integer("Height in pixels (default 768).", default=768, minimum=256, maximum=1200),
            "environment": enum("Render in this ready-made environment instead of the document's (which stays as it is).",
                                list(environments.CHOICES)),
            "path": string("Also write the picture to this .png file."),
            "overwrite": boolean("Replace an existing file.", default=False),
        },
        category="view",
    )
    def render_image(ctx: FreeCADContext, a: Dict[str, Any]):
        from ..scene.raster import RenderTimeout
        from ..scene.render import render_png
        from ..scene.tessellate import quality_note, require_scene

        path = None
        if a.get("path"):
            path = resolve_path(ctx, a["path"])
            if os.path.splitext(path)[1].lower() != ".png":
                raise ToolError("the picture is written as a .png file")
            if os.path.exists(path) and not a["overwrite"]:
                raise ToolError("%s already exists; set overwrite=true to replace it" % path)
        scene = require_scene(ctx)
        env = environments.find_preset(a["environment"]) if a.get("environment") else (scene.environment or
                                                                                         environments.PLAIN)
        started = time.time()
        try:
            png = render_png(scene, _camera(ctx, a["view"], a["fit"]), int(a["width"]), int(a["height"]), env,
                             time_limit=RENDER_TIME_LIMIT)
        except RenderTimeout as exc:
            raise ToolError("%s; try a smaller picture" % exc)
        data: Dict[str, Any] = {"rendered": a["view"], "size": [a["width"], a["height"]], "environment": env.describe(),
                                "seconds": round(time.time() - started, 1)}
        looks = sorted({o.surface.name for o in scene.objects if o.surface is not None and o.surface.name != library.DEFAULT_NAME})
        if looks:
            data["appearances"] = looks
        notes: List[str] = []
        note = quality_note(scene)
        if note:
            notes.append(note)
        if scene.skipped:
            notes.append("Not shown: " + "; ".join("%s (%s)" % (s["label"], s["reason"]) for s in scene.skipped[:10]))
        if notes:
            data["notes"] = notes
        if path:
            folder = os.path.dirname(path)
            if folder and not os.path.isdir(folder):
                os.makedirs(folder)
            with open(path, "wb") as fh:
                fh.write(png)
            data["saved"] = path
        return ToolOutput(data, [ImageBlock(base64.b64encode(png).decode("ascii"), "image/png")])
