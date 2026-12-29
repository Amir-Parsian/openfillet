"""3D view tools.

With the FreeCAD GUI they use its 3D view. Without it (the web app, the headless
CLI) ``capture_view`` renders the model on the server with the software renderer
in :mod:`openfillet.scene.raster`, and in the web app ``set_view`` turns the
camera of the viewer in the user's browser.

The last camera requested for the user's view is kept in ``ctx.state["camera"]``
as ``{"direction", "up", "center", "height"}`` (``height`` 0 means "fit"). The web
app also stores the browser's camera there when the user sends a message, so the
"current" view of ``capture_view`` is what the user is looking at.
"""

from __future__ import annotations

import base64
import os
import tempfile
from typing import Any, Dict, Optional

from ..llm.types import ImageBlock
from .fc import FreeCADContext
from .registry import ToolError, ToolOutput, ToolRegistry, boolean, enum, integer

_VIEWS = {
    "iso": "viewIsometric",
    "front": "viewFront",
    "back": "viewRear",
    "top": "viewTop",
    "bottom": "viewBottom",
    "left": "viewLeft",
    "right": "viewRight",
}

CAMERA_STATE = "camera"
RENDER_TIME_LIMIT = 120.0  # seconds


def _view(ctx: FreeCADContext):
    gdoc = ctx.Gui.ActiveDocument if ctx.Gui is not None else None
    if gdoc is None:
        raise ToolError("no 3D view is open")
    view = gdoc.ActiveView
    if not hasattr(view, "saveImage"):
        raise ToolError("the active view is not a 3D view")
    return view


def capture(ctx: FreeCADContext, view_name: str = "current", fit: bool = False, width: int = 1024, height: int = 768,
            restore: bool = True, background: str = "Current") -> ImageBlock:
    """Render the active 3D view of the FreeCAD GUI to a PNG image block."""
    view = _view(ctx)
    camera = None
    if restore and (view_name != "current" or fit):
        try:
            camera = view.getCamera()
        except Exception:
            camera = None
    try:
        if view_name != "current":
            getattr(view, _VIEWS[view_name])()
        if fit:
            view.fitAll()
        fd, path = tempfile.mkstemp(suffix=".png", prefix="copilot_view_")
        os.close(fd)
        try:
            view.saveImage(path, int(width), int(height), background)
            with open(path, "rb") as fh:
                data = base64.b64encode(fh.read()).decode("ascii")
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
    finally:
        if camera is not None:
            try:
                view.setCamera(camera)
            except Exception:
                pass
    return ImageBlock(data, "image/png")


def standard_camera(view_name: str) -> Dict[str, Any]:
    from ..scene.raster import VIEWS

    direction, up = VIEWS[view_name]
    return {"direction": list(direction), "up": list(up), "center": None, "height": 0.0}


def _camera(ctx: Any, view_name: str, fit: bool):
    """The renderer's camera for a capture: a standard view, or the user's current view."""
    from ..scene.raster import Camera

    if view_name != "current":
        return Camera.standard(view_name)
    state: Optional[Dict[str, Any]] = ctx.state.get(CAMERA_STATE)
    if not state:
        return Camera.standard("iso")
    try:
        cam = Camera(tuple(state["direction"]), tuple(state["up"]))  # type: ignore[arg-type]
        cam.basis()  # rejects a zero direction
    except (KeyError, TypeError, ValueError):
        return Camera.standard("iso")
    if not fit and state.get("center") and state.get("height"):
        cam.center = tuple(float(c) for c in state["center"])  # type: ignore[assignment]
        cam.height = float(state["height"])
    return cam


def render_capture(ctx: Any, view_name: str = "iso", fit: bool = True, width: int = 1024, height: int = 768,
                   white_background: bool = False):
    """Render the model on the server (no GUI needed). Returns (ImageBlock, notes)."""
    from ..scene.raster import RenderTimeout, render_png
    from ..scene.tessellate import quality_note, require_scene

    scene = require_scene(ctx)
    try:
        png = render_png(scene, _camera(ctx, view_name, fit), int(width), int(height),
                         "white" if white_background else "gradient", time_limit=RENDER_TIME_LIMIT)
    except RenderTimeout as exc:
        raise ToolError("%s; try a smaller image" % exc)
    notes = []
    note = quality_note(scene)
    if note:
        notes.append(note)
    if scene.skipped:
        notes.append("Not shown: " + "; ".join("%s (%s)" % (s["label"], s["reason"]) for s in scene.skipped[:10]))
    return ImageBlock(base64.b64encode(png).decode("ascii"), "image/png"), notes


def register(reg: ToolRegistry) -> None:
    @reg.tool(
        "capture_view",
        """
        Take a picture of the model so you can check it visually (requires a vision-capable model).
        Choose a standard view and whether to fit everything; the user's own camera is restored
        afterwards unless keep_view is true. Without the FreeCAD GUI (for example in the web app) the
        picture is rendered on the server: shaded faces with their edges, orthographic, like FreeCAD.
        """,
        {
            "view": enum("Camera direction.", ["current"] + list(_VIEWS), default="iso"),
            "fit": boolean("Fit all objects in the view (default true).", default=True),
            "width": integer("Image width in pixels (default 1024).", default=1024, minimum=256, maximum=1920),
            "height": integer("Image height in pixels (default 768).", default=768, minimum=256, maximum=1920),
            "keep_view": boolean("Leave the camera at the captured view.", default=False),
            "white_background": boolean("Render on a white background.", default=False),
        },
        category="view",
    )
    def capture_view(ctx: FreeCADContext, a: Dict[str, Any]):
        if ctx.Gui is not None:
            img = capture(ctx, a["view"], a["fit"], a["width"], a["height"], restore=not a["keep_view"],
                          background="White" if a["white_background"] else "Current")
            return ToolOutput({"captured": a["view"], "size": [a["width"], a["height"]]}, [img])
        img, notes = render_capture(ctx, a["view"], a["fit"], a["width"], a["height"], a["white_background"])
        if a["keep_view"] and a["view"] != "current":
            ctx.state[CAMERA_STATE] = standard_camera(a["view"])
        data: Dict[str, Any] = {"captured": a["view"], "size": [a["width"], a["height"]], "rendered": "on the server"}
        if notes:
            data["notes"] = notes
        return ToolOutput(data, [img])

    @reg.tool(
        "set_view",
        "Point the user's 3D view of the model in a standard direction (front, top, isometric, ...) and/or zoom to "
        "fit all objects. capture_view takes a picture.",
        {
            "view": enum("Camera direction.", list(_VIEWS)),
            "fit": boolean("Fit all objects (default true).", default=True),
        },
        requires_gui=True,
        category="view",
    )
    def set_view(ctx: FreeCADContext, a: Dict[str, Any]):
        if ctx.Gui is None:
            # The web app's browser viewer follows this tool's result.
            camera = dict(ctx.state.get(CAMERA_STATE) or standard_camera("iso"))
            if a.get("view"):
                camera.update({k: v for k, v in standard_camera(a["view"]).items() if k in ("direction", "up")})
            if a["fit"]:
                camera.update({"center": None, "height": 0.0})
            ctx.state[CAMERA_STATE] = camera
            return {"view": a.get("view") or "unchanged", "fit": a["fit"], "shown_in": "the user's browser"}
        view = _view(ctx)
        if a.get("view"):
            getattr(view, _VIEWS[a["view"]])()
        if a["fit"]:
            view.fitAll()
        return {"view": a.get("view") or "unchanged", "fit": a["fit"]}
