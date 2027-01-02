"""Projects, their FreeCAD documents and chat turns: the web app minus HTTP.

FreeCAD is not thread-safe, yet the HTTP server answers requests on many
threads and every chat turn runs in a thread of its own. So all FreeCAD work
goes through :class:`FreeCADWorker`: one thread (the process's main thread
when serving) runs every job, one at a time. Before a project's job runs, its
document is opened if needed and made the active document, so the copilot's
tools, which act on ``App.ActiveDocument``, always see the right model.

A chat turn records its events in a :class:`Turn`. Browsers read them as a
Server-Sent-Event stream and can reconnect (or reload the page) mid-turn
without losing anything.
"""

from __future__ import annotations

import base64
import gzip
import json
import math
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

from .. import __version__
from ..agent.agent import Agent, AgentEvent
from ..agent.compaction import Checkpoint
from ..agent.context import document_context, freecad_version
from ..agent.prompts import build_system_prompt
from ..agent.session import agent_to_json, load_agent, messages_from_json, read_session
from ..agent.guard import NUDGE_PREFIX as LOOP_GUARD_PREFIX
from ..llm.attachments import OLD_LOOP_GUARD_PREFIX
from ..agent.usage import CostMeter, UsageLedger
from ..config import Settings, config_warning, load_settings
from ..llm import attachments as llm_attachments
from ..llm.http import CancelToken
from . import consent_api
from . import project_lock
from ..llm.types import DocumentBlock, ImageBlock, Message, TextBlock, ToolResult
from ..scene.direct import PREVIEW_TOOLS
from ..scene.ribbon import COMMAND_TOOLS, NO_UNDO_COMMANDS, CommandError, describe_command, execute_command, prepare_command
from ..tools import standards
from ..tools.materials import MATERIALS
from ..scene.environment import presets_public
from ..scene.ribbon import APPEARANCE_NAMES
from ..tools.recompute import Activity, watch
from ..tools.registry import ToolError, truncate
from ..untrusted import clean, quote
from .attachments import AttachmentStore, block_meta
from .conversations import ConversationArchive, user_texts
from .conversation import (IMAGE_REF, changed_model, clean_notices, image_ref, make_notice, notices_before,
                           truncate as truncate_messages, user_turns)
from . import archive as project_archive
from . import demos as demo_files
from .features import features_public
from .history import HistoryError, ModelHistory, public
from .settings import apply_update, profile_from_json, public_settings
from .sketches import SketchEditor
from .store import (MODEL_FILE, MODEL_KINDS, UPLOAD_EXTENSIONS, NotFound, Project, ProjectStore, StoreError, check_fcstd,
                    clean_text, file_kind)
from .templates import find_template, templates_public

# One project is one document, which the server opens and saves itself.
WEB_DISABLED_TOOLS = ("manage_document",)

# The page's command ribbon runs COMMAND_TOOLS directly for the selection, without the copilot
# (run_command); they are shared with the FreeCAD add-on's ribbon in scene/ribbon.py.
_REEXPORTED = (NO_UNDO_COMMANDS, describe_command)  # importable from here too, as before
COMMANDS_PREFIX = "Changes the user made with the toolbar since your last turn: "
HISTORY_PREFIX = "Changes to the model's version history since your last turn: "
THUMBNAIL_SIZE = (192, 144)
THUMBNAIL_TIME_LIMIT = 1.5  # seconds; a version without a thumbnail is fine
KEPT_MESHES = 4  # states of a model whose parts are remembered, to send a page only what it lacks
MAX_COMMAND_LOG = 20

_INTRO_WEB = """\
# Web project
You are running in the OpenFillet web app. FreeCAD runs on a server without its GUI; the user \
sees the model in a 3D viewer on the web page, which updates after your changes. """

_INTRO_DESKTOP = """\
# Project
You are running in the OpenFillet desktop app. FreeCAD is its CAD engine: it runs in the \
background on the user's computer without a window of its own, so the user never sees FreeCAD's \
interface (do not point them to its menus, workbenches or panels). The user sees the model in the \
app's 3D viewer, which updates after your changes. "The web page" below is the app's window, and \
"the server" is the user's computer. """

_PROMPT_BODY = """\
The active \
document is the project's model. It is saved automatically after every turn, and the user \
downloads it from the web page in the format they choose (STEP, STL, FCStd, ...), so never save, \
open or switch documents yourself. Files the user uploads are imported into the model and kept in \
the project folder; they are listed under "Project files" in <freecad_context>. import_file, \
export_file, add_part and bill_of_materials take paths relative to that folder (for example \
"bracket.step" or "exports/bracket.stl"), and files you write there appear in the user's file list \
for download. Keep the user's imported geometry unless they ask you to replace it. \
Uploaded DXF and SVG drawings become sketches (check the import's size, unit and open \
contours); for laser, waterjet or CNC cutting files use export_2d (DXF or SVG), and tell \
the user the file name. Dimensioned engineering drawings work here too: export_drawing \
writes PDF, SVG or DXF into the project folder (for example "drawings/bracket.pdf"), and the \
user can preview SVG files in the file list, so export an SVG as well when they want to look \
at the drawing.
The user can pick faces and edges in the viewer. Picked elements arrive as "User selection" in \
<freecad_context> (get_selection returns them too); "these edges" or "this face" means them. \
capture_view renders the model on the server (view "current" is the user's camera when they sent \
the message), and set_view turns the user's viewer. set_appearance colours and appearances show in \
the viewer, and so does the environment of set_environment (the user can also pick one from the \
viewer's Environment menu). render_image pictures appear in the chat; with a path they are also \
saved in the project folder (for example "renders/lamp.png").
"""

ENVIRONMENT_PROMPT = _INTRO_WEB + _PROMPT_BODY
DESKTOP_PROMPT = _INTRO_DESKTOP + _PROMPT_BODY

# (id, label, extension) of the formats the model can be downloaded in
DOWNLOAD_FORMATS: List[Tuple[str, str, str]] = [
    ("step", "STEP", ".step"),
    ("iges", "IGES", ".iges"),
    ("brep", "BREP", ".brep"),
    ("stl", "STL", ".stl"),
    ("obj", "OBJ", ".obj"),
    ("3mf", "3MF", ".3mf"),
    ("ply", "PLY", ".ply"),
    ("fcstd", "FreeCAD", ".FCStd"),
]
_FORMAT_EXT = {f: ext for f, _, ext in DOWNLOAD_FORMATS}
_EXT_FORMAT = {".step": "step", ".stp": "step", ".iges": "iges", ".igs": "iges", ".brep": "brep",
               ".brp": "brep", ".stl": "stl", ".obj": "obj", ".3mf": "3mf", ".ply": "ply", ".fcstd": "fcstd"}
MAX_MESSAGE_CHARS = 20000
MAX_SELECTED_OBJECTS = 50
MAX_SELECTED_ELEMENTS = 1000
_ELEMENT = re.compile(r"^(Face|Edge|Vertex)([1-9][0-9]{0,8})$")


# ----------------------------------------------------------------------
# the FreeCAD thread
# ----------------------------------------------------------------------

class _Job:
    __slots__ = ("fn", "done", "result", "exc")

    def __init__(self, fn: Callable[[], Any]) -> None:
        self.fn = fn
        self.done = threading.Event()
        self.result: Any = None
        self.exc: Optional[BaseException] = None

    def run(self) -> None:
        try:
            self.result = self.fn()
        except BaseException as exc:  # re-raised in the calling thread
            self.exc = exc
        finally:
            self.done.set()


class FreeCADWorker:
    """Runs callables on one thread, one at a time, and blocks callers until theirs is done."""

    def __init__(self) -> None:
        self._jobs: "queue.Queue[_Job]" = queue.Queue()
        self._owner: Optional[threading.Thread] = None
        self._stopped = threading.Event()

    def bind(self) -> None:
        """Make the calling thread the FreeCAD thread (its own calls then run directly)."""
        self._owner = threading.current_thread()

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        if threading.current_thread() is self._owner:
            return fn(*args, **kwargs)
        job = _Job(lambda: fn(*args, **kwargs))
        self._jobs.put(job)
        job.done.wait()
        if job.exc is not None:
            raise job.exc
        return job.result

    def run(self, until: Optional[Callable[[], bool]] = None, poll: float = 0.2) -> None:
        """Process jobs on the calling thread until :meth:`stop` (or ``until()`` returns true)."""
        self.bind()
        while not self._stopped.is_set():
            if until is not None and until():
                return
            try:
                job = self._jobs.get(timeout=poll)
            except queue.Empty:
                continue
            job.run()

    def start(self) -> threading.Thread:
        """Run the worker in a background thread (tests, or hosts that own the main thread)."""
        thread = threading.Thread(target=self.run, name="openfillet-freecad", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stopped.set()


class FreeCADBackend:
    """The FreeCAD side of the web app. Every method runs on the FreeCAD worker thread."""

    def __init__(self) -> None:
        import FreeCAD  # type: ignore

        self.App = FreeCAD
        watch(FreeCAD)

    def version(self) -> str:
        return freecad_version(self.App)

    def open_document(self, path: str, label: str) -> str:
        from ..tools.fc import FreeCADContext

        if os.path.isfile(path):
            declared = check_fcstd(path)  # ValueError if damaged
            before = set(self.App.listDocuments())
            try:
                doc = self.App.openDocument(path)
                if declared and not doc.Objects:
                    raise ValueError("%s opened as an empty model although it holds %d objects"
                                     % (os.path.basename(path), declared))
            except Exception:
                for name in set(self.App.listDocuments()) - before:  # what a failed open left behind
                    try:
                        self.App.closeDocument(name)
                    except Exception:  # pragma: no cover
                        pass
                raise
        else:
            doc = self.App.newDocument("Project")
            doc.saveAs(path)
        FreeCADContext.ensure_undo(doc)
        try:
            doc.Label = label
        except Exception:  # pragma: no cover - cosmetic
            pass
        return doc.Name

    def is_open(self, name: str) -> bool:
        return name in self.App.listDocuments()

    def activate(self, name: str) -> None:
        doc = self.App.ActiveDocument
        if doc is None or doc.Name != name:
            self.App.setActiveDocument(name)

    def close_document(self, name: str) -> None:
        if self.is_open(name):
            self.App.closeDocument(name)

    def save(self) -> None:
        self.App.ActiveDocument.save()

    def save_copy(self, path: str) -> None:
        """Write the open document to ``path``; its own file stays as it is."""
        self.App.ActiveDocument.saveCopy(path)

    def tool_context(self, file_root: str):
        from ..tools.fc import FreeCADContext

        ctx = FreeCADContext(gui=False)
        ctx.file_root = file_root
        ctx.state["browser_view"] = True  # set_view turns the viewer in the user's browser
        return ctx

    def scene(self, ctx: Any):
        """The model as triangles for the browser's viewer (cached until something shown changes)."""
        from ..scene.tessellate import get_scene

        return get_scene(ctx)

    def tree(self, ctx: Any) -> Dict[str, Any]:
        """The design tree: the document's objects nested as FreeCAD's model tree shows them."""
        from ..scene.tree import design_tree

        return design_tree(self.App.ActiveDocument)

    def properties(self, ctx: Any, name: str, element: str) -> Dict[str, Any]:
        """What the Properties panel shows for an object or one of its faces and edges."""
        from ..scene.properties import object_properties

        obj = ctx.active_doc().getObject(name)
        if obj is None:
            raise ToolError("%s is not in the model any more" % name)
        return object_properties(obj, element, cache=ctx.state)

    def results(self, ctx: Any) -> Optional[Dict[str, Any]]:
        """The last stress or modal analysis coloured on its part for the 3D view, or None (none yet, or
        the part has changed since); see openfillet/tools/fem_tools.py."""
        from ..tools.fem_tools import view_result

        return view_result(ctx)

    def simulation(self, ctx: Any) -> Optional[Dict[str, Any]]:
        """The last dynamics run for the 3D view's playback and chart, or None (none yet, or the
        assembly has changed since); see openfillet/tools/simulation_view.py."""
        from ..tools.simulation_view import view_run

        return view_run(ctx)

    def simulation_csv(self, ctx: Any) -> Optional[Tuple[str, str]]:
        """(file name, CSV text) of every sample of that run, or None."""
        from ..tools.simulation_view import view_csv

        return view_csv(ctx)

    def studies(self, ctx: Any) -> List[Dict[str, Any]]:
        """The document's saved simulation studies (openfillet/tools/studies.py), newest first."""
        from ..tools.studies import list_studies

        return list_studies(ctx)

    def physics(self, ctx: Any) -> Dict[str, Any]:
        """The model as rigid bodies, joints and a floor for the 3D view's hands-on mode (see
        openfillet/dynamics/handson.py)."""
        from ..scene.handson import hands_on

        return hands_on(ctx)

    def sketch_session(self, ctx: Any, target: Dict[str, Any]) -> Any:
        """A sketch opened for editing by hand (openfillet/tools/sketch_session.py)."""
        from ..tools.sketch_session import SketchSession

        return SketchSession(ctx, target)

    def preview(self, ctx: Any, tool: Any, args: Dict[str, Any]) -> Dict[str, Any]:
        """What a ribbon command would do, rolled back (see openfillet/scene/direct.py, also for the next two)."""
        from ..scene.direct import preview

        return preview(ctx, tool, args)

    def placement(self, ctx: Any, name: str) -> Dict[str, Any]:
        from ..scene.direct import placement_info

        return placement_info(ctx, name)

    def joints(self, ctx: Any) -> Dict[str, Any]:
        from ..scene.direct import joint_list

        return joint_list(ctx)

    def check_selection(self, ctx: Any, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Selected objects and elements as {object, label, elements}; ToolError if one does not exist."""
        from ..scene.tessellate import element_counts

        doc = ctx.active_doc()
        out = []
        for item in items:
            obj = doc.getObject(item["object"])
            if obj is None:
                raise ToolError("%s is not in the model any more" % item["object"])
            counts = element_counts(obj)
            for name in item["elements"]:
                kind, number = _ELEMENT.match(name).groups()  # checked by the service
                if int(number) > counts[kind]:
                    raise ToolError("%s has no %s (it has %d %ss)" % (obj.Label, name, counts[kind], kind.lower()))
            out.append({"object": obj.Name, "label": obj.Label, "elements": list(item["elements"])})
        return out

    def describe(self, ctx: Any) -> str:
        return document_context(ctx)

    def geometry_signature(self, ctx: Any) -> bytes:
        """The shapes of the model as numbers that survive saving and opening it again (the version
        history's fingerprint uses them instead of the BREP files, which also hold triangulations)."""
        from ..scene.signature import geometry_signature

        return geometry_signature(ctx, self.App.ActiveDocument)

    def first_signature(self, ctx: Any) -> bytes:
        """The same as versions up to 0.6 wrote it."""
        from ..scene.signature import first_signature

        return first_signature(self.App.ActiveDocument)

    def thumbnail(self, ctx: Any) -> Optional[bytes]:
        """A small PNG of the model for the version history (None when there is nothing to show)."""
        from ..scene.raster import Camera, RenderTimeout, render_png
        from ..scene.tessellate import get_scene

        scene = get_scene(ctx)
        if not scene.objects:
            return None
        try:
            return render_png(scene, Camera.standard("iso"), THUMBNAIL_SIZE[0], THUMBNAIL_SIZE[1],
                              time_limit=THUMBNAIL_TIME_LIMIT)
        except RenderTimeout:
            return None

    def import_file(self, ctx: Any, path: str) -> Dict[str, Any]:
        from ..tools.io_tools import import_path

        return import_path(ctx, path)

    def export(self, ctx: Any, path: str) -> List[str]:
        """Write the model to ``path``. Returns the labels of meshes left out (CAD formats hold no meshes)."""
        from ..tools.io_tools import MESH_FORMATS, export_objects, exportable_objects

        ext = os.path.splitext(path)[1].lower()
        if ext == ".fcstd":
            self.App.ActiveDocument.saveCopy(path)
            return []
        objs = exportable_objects(ctx, mesh_format=ext in MESH_FORMATS)
        meshes = [] if ext in MESH_FORMATS else [o.Label for o in exportable_objects(ctx, mesh_format=True)
                                                   if o.TypeId.startswith("Mesh::")]
        if not objs:
            if meshes:
                raise ToolError("the model is a mesh, which can only be downloaded as STL, OBJ, 3MF or PLY. For "
                                "STEP, IGES or BREP, convert it to a solid first: select it and use Convert to "
                                "solid, or ask the copilot.")
            if any(_is_2d(o) for o in self.App.ActiveDocument.Objects):
                raise ToolError("the model has only 2D geometry (sketches or wires). Ask the copilot to extrude it "
                                "into a solid, or to export it as DXF or SVG with export_2d.")
            raise ToolError("the model is empty. Upload a file or ask the copilot to build something first.")
        export_objects(ctx, objs, path)
        return meshes


def _is_2d(obj: Any) -> bool:
    """Sketches and wire shapes (2D drawings imported without a sketch)."""
    if obj.TypeId.startswith("Sketcher::"):
        return True
    shape = getattr(obj, "Shape", None) if obj.TypeId.startswith("Part::") else None
    try:
        return shape is not None and not shape.isNull() and not shape.Faces and bool(shape.Edges)
    except Exception:  # pragma: no cover
        return False


# ----------------------------------------------------------------------
# turns
# ----------------------------------------------------------------------

class _Approval:
    def __init__(self, tool: str, args: Dict[str, Any]) -> None:
        self.id = uuid.uuid4().hex[:10]
        self.tool, self.args = tool, args
        self.event = threading.Event()
        self.approved = False
        self.always = False


class Turn:
    """One request to the copilot and everything it produced, as a replayable event log."""

    def __init__(self, text: str, selection: Optional[List[Dict[str, Any]]] = None) -> None:
        self.id = uuid.uuid4().hex[:10]
        self.text = text
        self.selection = selection or []
        self.attachments: List[Any] = []  # ImageBlock / DocumentBlock the user attached
        self.started = time.time()
        self.cancel = CancelToken()
        self.events: List[Dict[str, Any]] = []
        self.done = False
        self.approvals: Dict[str, _Approval] = {}
        # {conversation, turn, before}: where the turn sits in the conversation, and the model version
        # it started from (see ProjectService.restore_before_turn)
        self.mark: Optional[Dict[str, Any]] = None
        self._cond = threading.Condition()

    def emit(self, event: Dict[str, Any]) -> None:
        with self._cond:
            event["seq"] = len(self.events)
            self.events.append(event)
            self._cond.notify_all()

    def finish(self) -> None:
        with self._cond:
            self.done = True
            self._cond.notify_all()

    def wait(self, since: int, timeout: float) -> Tuple[List[Dict[str, Any]], bool]:
        """Events from index ``since`` on, waiting up to ``timeout`` seconds for new ones."""
        with self._cond:
            if len(self.events) <= since and not self.done:
                self._cond.wait(timeout)
            return self.events[since:], self.done


def event_json(ev: AgentEvent) -> Optional[Dict[str, Any]]:
    """An agent event as a JSON-able dict for the browser (None for events it does not need)."""
    k, d = ev.kind, ev.data
    if k in ("text", "thinking"):
        return {"kind": k, "text": d.get("text", "")}
    if k == "status":
        return {"kind": k, "state": d.get("state", "thinking"), "step": d.get("step", 1)}
    if k == "compacted":
        out = {"kind": k, "changed": bool(d.get("changed")), "mode": d.get("mode") or "",
               "summarized_turns": int(d.get("summarized_turns") or 0), "error": d.get("error")}
        if d.get("changed"):
            out.update(before=int(d.get("before") or 0), after=int(d.get("after") or 0))
        return out
    if k == "tool_call_start":
        return {"kind": k, "name": d.get("name") or "", "id": d.get("id") or ""}
    if k == "tool_start":
        call = d["call"]
        return {"kind": k, "id": call.id, "name": call.name, "args": call.arguments}
    if k == "tool_end":
        call, res = d["call"], d["result"]
        state = "declined" if d.get("declined") else ("error" if res.is_error else "ok")
        return {"kind": k, "id": call.id, "name": call.name, "state": state, "result": truncate(res.text, 8000),
                "duration": round(float(d.get("duration") or 0.0), 2)}
    if k == "assistant_message":
        return {"kind": k, "text": d["message"].text, "stop_reason": d.get("stop_reason")}
    if k == "usage":
        total = d["total"]
        out = {"kind": k, "input": total.input_tokens + total.cache_write_tokens, "cached": total.cache_read_tokens,
               "output": total.output_tokens, "model": d.get("model") or ""}
        if d.get("cost"):
            out["cost"] = d["cost"]
        return out
    if k == "budget":
        return {"kind": k, "level": d.get("level") or "warn", "scope": d.get("scope") or "", "unit": d.get("unit") or "",
                "limit": d.get("limit") or 0, "used": d.get("used") or 0, "message": d.get("message") or ""}
    if k == "loop_guard":
        return {"kind": k, "guard": d.get("kind") or "", "action": d.get("action") or "", "message": d.get("message") or ""}
    if k in ("retry", "error"):
        return {"kind": k, "message": d.get("message", "")}
    if k == "turn_end":
        res = d.get("result")
        return {"kind": k, "status": res.status if res is not None else "error",
                "error": res.error if res is not None else None}
    return None


def transcript_entries(messages: List[Message], notices: Optional[List[Dict[str, Any]]] = None,
                       image_data: Optional[Callable[[str], str]] = None) -> List[Dict[str, Any]]:
    """A saved conversation as the entries the web page shows (user, assistant and tool rows, and the
    errors and notices of ``notices``, see web/conversation.py). User rows carry their turn's number
    (``turn``), tool rows the file names of their images (``images``)."""
    out: List[Dict[str, Any]] = []
    tools: Dict[str, Dict[str, Any]] = {}
    pending = sorted(notices or [], key=lambda n: tuple(n["at"]))
    turn = 0

    def show_notices(upto: Tuple[int, int]) -> None:
        while pending and tuple(pending[0]["at"]) <= upto:
            n = pending.pop(0)
            out.append({"kind": n["kind"], "text": n["text"]})

    for mi, m in enumerate(messages):
        if m.role == "user":
            selection: List[Dict[str, Any]] = []
            attached: List[Dict[str, Any]] = []  # attachments come before the text they go with
            for bi, b in enumerate(m.content):
                show_notices((mi, bi))
                if isinstance(b, TextBlock) and b.text.startswith("<freecad_context>"):
                    selection = parse_selection_line(b.text)
                elif isinstance(b, TextBlock) and b.text.startswith((LOOP_GUARD_PREFIX, OLD_LOOP_GUARD_PREFIX)):
                    out.append({"kind": "notice", "text": "Loop guard: " + b.text.split("]", 1)[1].strip()})
                elif llm_attachments.is_attachment_note(b):
                    continue
                elif isinstance(b, TextBlock):
                    entry = {"kind": "user", "text": b.text, "turn": turn}
                    turn += 1
                    if selection:
                        entry["selection"] = selection
                        selection = []
                    if attached:
                        entry["attachments"], attached = attached, []
                    out.append(entry)
                elif isinstance(b, (ImageBlock, DocumentBlock)):
                    if isinstance(b, ImageBlock) and b.data.startswith(IMAGE_REF) and image_data is not None:
                        try:  # loaded as a reference to its file (see web/conversation.py): its id needs the data
                            b = ImageBlock(image_data(b.data[len(IMAGE_REF):]), b.media_type)
                        except (OSError, ValueError, NotFound):
                            continue
                    attached.append(block_meta(b))
                elif isinstance(b, ToolResult):
                    entry = tools.get(b.tool_call_id)
                    if entry is not None:
                        entry["result"] = truncate(b.text, 8000)
                        declined = b.is_error and b.text.startswith("The user did not approve")
                        entry["state"] = "declined" if declined else ("error" if b.is_error else "ok")
                        if b.images:
                            entry["images"] = [image_ref(img) for img in b.images]
            if attached:  # a message with attachments and no text
                entry = {"kind": "user", "text": "", "attachments": attached}
                if selection:
                    entry["selection"] = selection
                out.append(entry)
        else:
            if m.text:
                out.append({"kind": "assistant", "text": m.text})
            for c in m.tool_calls:
                entry = {"kind": "tool", "id": c.id, "name": c.name, "args": c.arguments, "state": "ok", "result": ""}
                tools[c.id] = entry
                out.append(entry)
        show_notices((mi, len(m.content)))
    show_notices((len(messages), 0))
    return out


# ----------------------------------------------------------------------
# the service
# ----------------------------------------------------------------------

class MeshData:
    """The viewer's JSON for one state of the model (all of it, or what a page with another state lacks),
    and its gzip form (made on first use)."""

    def __init__(self, key: str, body: bytes) -> None:
        self.etag = '"%s"' % key
        self.body = body
        self._gzip: Optional[bytes] = None
        self._lock = threading.Lock()

    def gzipped(self) -> bytes:
        with self._lock:
            if self._gzip is None:
                self._gzip = gzip.compress(self.body, 5)
            return self._gzip


class _Runtime:
    """In-memory state of a project: its open document, tool context, agent and current turn."""

    def __init__(self, pid: str) -> None:
        self.pid = pid
        self.lock = threading.RLock()
        self.doc_name: Optional[str] = None
        self.ctx: Any = None
        self.agent: Optional[Agent] = None
        self.turn: Optional[Turn] = None
        self.activity = Activity()  # what FreeCAD does for the project now (GET /progress)
        self.auto_approve = False  # "always allow" chosen in this chat
        self.meshes: Dict[str, MeshData] = {}  # of the model as it is: what a page that has state X needs
        self.mesh_geometries: Dict[str, FrozenSet[str]] = {}  # the last states' ETags -> their geometries
        self.mesh_lock = threading.Lock()
        # toolbar commands that changed the model since the copilot's last turn (it hears of them in the next)
        self.commands: List[str] = []
        self.history: Optional[ModelHistory] = None  # versions of the model (see history.py)
        # version id -> note of a toolbar command undone before the copilot heard of it (Redo tells it again)
        self.unheard: Dict[int, str] = {}
        self.conversations: Optional[ConversationArchive] = None
        # errors and notices shown in the conversation, saved with it (web/conversation.py)
        self.notices: List[Dict[str, Any]] = []
        self.ledger: Optional[UsageLedger] = None  # tokens and cost of the project (usage.json)
        # what the user must hear about opening the model (e.g. it was damaged and restored from a backup)
        self.model_notices: List[str] = []

    @property
    def busy(self) -> bool:
        return self.turn is not None and not self.turn.done


class _ProjectExecutor:
    """The agent's executor: FreeCAD work runs on the worker thread with the project's document active."""

    def __init__(self, service: "ProjectService", rt: _Runtime) -> None:
        self.service, self.rt = service, rt

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        if getattr(fn, "off_worker_thread", False):  # e.g. waiting for the user's approval
            return fn(*args, **kwargs)
        turn = self.rt.turn
        return self.service.in_project(self.rt, lambda: fn(*args, **kwargs), "Working on the model",
                                       turn.cancel if turn is not None else None)


def _probe_provider(profile: Any) -> Any:
    """The provider for "Fetch models" and "Test connection": one quick attempt, no retries."""
    from ..llm import create_provider

    cfg = profile.to_provider_config()
    cfg.timeout, cfg.max_retries = 30.0, 0
    return create_provider(cfg)


def _busy_error() -> StoreError:
    return StoreError("The copilot is still working on this project. Wait for it to finish or press Stop.", 409)


class ProjectService:
    # recorded demos (web/demos.py) and how fast they play (1: at a pace people can follow, 0: at once)
    demo_dir: str = demo_files.DEMOS_DIR
    demo_pace: float = 1.0
    # how an imported project's model is checked before it is accepted (ValueError: damaged)
    check_model: Optional[Callable[[str], Any]] = staticmethod(check_fcstd)

    def __init__(
        self,
        store: ProjectStore,
        backend: Any,
        worker: FreeCADWorker,
        settings_loader: Optional[Callable[[], Settings]] = None,
        provider_factory: Optional[Callable[[Any], Any]] = None,
        registry_factory: Optional[Callable[[List[str]], Any]] = None,
        settings_saver: Optional[Callable[[Settings], Any]] = None,
        settings_path: str = "",
        probe_factory: Optional[Callable[[Any], Any]] = None,
        desktop: bool = False,
    ) -> None:
        """``settings_saver`` makes the settings editable from the page (None: read-only).
        ``probe_factory`` builds the provider for "Fetch models" and "Test connection".
        ``desktop`` says the server is the desktop app's engine, on the user's own computer."""
        from ..copilot import make_provider
        from ..tools import build_registry

        self.store = store
        self.attachments = AttachmentStore(store)
        self.backend = backend
        self.worker = worker
        self.load_settings = settings_loader or load_settings
        self.save_settings = settings_saver
        self.settings_path = settings_path
        self.provider_factory = provider_factory or make_provider
        self.probe_factory = probe_factory or _probe_provider
        self.registry_factory = registry_factory or build_registry
        self.desktop = desktop
        self._settings_lock = threading.Lock()
        self._runtimes: Dict[str, _Runtime] = {}
        self._lock = threading.Lock()
        self._version: Optional[str] = None
        self._commands: Any = None  # the registry toolbar commands run from
        self.sketches = SketchEditor(self)  # sketches being edited by hand (sketches.py)

    # ------------------------------------------------------------------
    # plumbing
    # ------------------------------------------------------------------
    def _rt(self, pid: str) -> _Runtime:
        self.store.get(pid)  # NotFound for unknown projects
        with self._lock:
            rt = self._runtimes.get(pid)
            if rt is None:
                rt = self._runtimes[pid] = _Runtime(pid)
            return rt

    def in_project(self, rt: _Runtime, fn: Callable[[], Any], what: str = "", cancel: Any = None) -> Any:
        """Run ``fn`` on the FreeCAD thread with the project's document open and active. ``what`` tells the
        page what it is (see :meth:`progress`), ``cancel`` is the CancelToken if the user may stop it."""

        def job() -> Any:
            opened = fresh = False
            if rt.doc_name is None or not self.backend.is_open(rt.doc_name):
                project = self.store.get(rt.pid)
                try:  # not while FreeCAD (the add-on) has the project open: both would save the model
                    project_lock.acquire(self.store.project_dir(rt.pid), "desktop" if self.desktop else "web")
                except project_lock.ProjectLocked as exc:
                    raise StoreError(str(exc), 423)
                fresh = not os.path.exists(self.store.model_path(rt.pid))
                with rt.activity.doing("Opening the model"):
                    rt.doc_name = self._open_model(rt, project.name)
                opened = True
            self.backend.activate(rt.doc_name)
            if rt.ctx is None:
                self._new_context(rt)
            if opened:
                self._history_baseline(rt, fresh)
            if not what:
                return fn()
            with rt.activity.doing(what, cancel):
                return fn()

        return self.worker.call(job)

    def _new_context(self, rt: _Runtime) -> None:
        rt.ctx = self.backend.tool_context(self.store.files_dir(rt.pid))
        rt.ctx.activity = rt.activity

    def _open_model(self, rt: _Runtime, label: str) -> str:
        """Open the project's model (on the FreeCAD thread). A model that cannot be opened is set aside
        (renamed, never deleted) and replaced by its newest backup that opens; with none, the project
        starts with an empty model. Either way the user is told (``rt.model_notices``)."""
        path = self.store.model_path(rt.pid)
        try:
            return self.backend.open_document(path, label)
        except Exception as exc:
            if isinstance(exc, PermissionError) or not os.path.isfile(path):
                raise  # not a damaged file
            error = _one_line(exc) or type(exc).__name__
        kept = self.store.set_model_aside(rt.pid, path)
        name: Optional[str] = None
        unusable = []
        for backup in self.store.model_backups(rt.pid):
            try:
                self.store.restore_model(rt.pid, backup)
                name = self.backend.open_document(path, label)
            except Exception:
                if os.path.exists(path):
                    os.remove(path)  # the copy; the backup itself is set aside below
                try:
                    unusable.append(os.path.basename(self.store.set_model_aside(rt.pid, backup)))
                except OSError:
                    unusable.append(os.path.basename(backup))
                continue
            notice = ("The model could not be opened (%s), so it was restored from FreeCAD's backup %s, saved %s. "
                      "Changes made after that backup are missing. The damaged file is kept as %s."
                      % (error, os.path.basename(backup), time.strftime("%Y-%m-%d %H:%M", time.localtime(
                          os.path.getmtime(backup))), kept))
            break
        else:
            name = self.backend.open_document(path, label)  # a new, empty model
            notice = ("The model could not be opened (%s) and %s, so the project starts with an empty model. "
                      "The damaged file is kept as %s; nothing was deleted."
                      % (error, "no backup of it could be opened either (%s)" % ", ".join(unusable) if unusable
                         else "it has no backup", kept))
        rt.model_notices.append(notice)
        print("OpenFillet: project %s: %s" % (rt.pid, notice), file=sys.stderr)
        return name

    def freecad_version(self) -> str:
        if self._version is None:
            try:
                self._version = self.worker.call(self.backend.version) or ""
            except Exception:
                self._version = ""
        return self._version

    def shutdown(self) -> None:
        with self._lock:
            runtimes = list(self._runtimes.values())
        for rt in runtimes:
            if rt.busy:
                rt.turn.cancel.cancel()
            if rt.doc_name is not None:
                try:
                    project_lock.release(self.store.project_dir(rt.pid))
                except Exception:  # e.g. the project was deleted
                    pass

    def any_busy(self) -> bool:
        """True while a turn is running (or still saving) in any project."""
        with self._lock:
            return any(rt.busy for rt in self._runtimes.values())

    # ------------------------------------------------------------------
    # general
    # ------------------------------------------------------------------
    def info(self) -> Dict[str, Any]:
        return {
            "version": __version__,
            "freecad": self.freecad_version(),
            "desktop": self.desktop,
            "settings_writable": self.save_settings is not None,
            "data_dir": self.store.root,
            "upload_extensions": UPLOAD_EXTENSIONS,
            "attachments": llm_attachments.limits(),
            "formats": [{"id": f, "label": label, "ext": ext} for f, label, ext in DOWNLOAD_FORMATS],
            # for the command ribbon's forms
            "commands": {"tools": list(COMMAND_TOOLS), "hole_sizes": list(standards.SIZES),
                         "hole_sizes_inch": list(standards.INCH_SIZES),
                         "materials": [m.name for m in MATERIALS], "appearances": list(APPEARANCE_NAMES),
                         "environments": presets_public()},
        }

    def _settings_warning(self) -> str:
        """Why the settings file could not be read (it was set aside), if that happened."""
        return config_warning(self.settings_path) if self.settings_path else ""

    def profiles(self) -> Dict[str, Any]:
        settings = self.load_settings()
        active = settings.active()
        return {
            "settings_warning": self._settings_warning(),
            "default": active.id if active is not None else "",
            "profiles": [
                dict({"id": p.id, "name": p.name, "model": p.model, "kind": p.kind,
                      "ready": bool(p.has_key or not p.needs_key or p.env_key_pending), "key_env": p.api_key_env},
                     **llm_attachments.capabilities(p.kind, p.model, p.base_url, p.options))
                for p in settings.profiles
            ],
        }

    # ------------------------------------------------------------------
    # settings (model profiles, keys, behaviour), edited in the page
    # ------------------------------------------------------------------
    def _tools(self) -> List[Any]:
        return [t for t in self.registry_factory([]) if t.name not in WEB_DISABLED_TOOLS]

    def features(self) -> Dict[str, Any]:
        """What the copilot can do, for the page's search; features whose tools are off say so."""
        return {"features": features_public([t.name for t in self._tools()], self.load_settings().disabled_tools)}

    def settings(self) -> Dict[str, Any]:
        data = public_settings(self.load_settings(), self._tools(), self.settings_path,
                               self.save_settings is not None)
        data["warning"] = self._settings_warning()
        return data

    def update_settings(self, data: Any) -> Dict[str, Any]:
        if self.save_settings is None:
            raise StoreError("The settings are read-only here; edit the settings file instead.", 403)
        with self._settings_lock:
            new = apply_update(self.load_settings(), data, [t.name for t in self._tools()])
            self.save_settings(new)
        return self.settings()

    def _draft_profile(self, data: Any) -> Any:
        """A profile as edited in the page but not saved yet; the saved one supplies its API key."""
        draft = data.get("profile") if isinstance(data, dict) else None
        if not isinstance(draft, dict):
            raise StoreError("expected {profile: {...}}")
        saved = {p.id: p for p in self.load_settings().profiles}
        return profile_from_json(draft, saved.get(draft.get("id")))

    def consent(self) -> Dict[str, Any]:
        return consent_api.public()

    def grant_consent(self, data: Any) -> Dict[str, Any]:
        return consent_api.grant(data)

    def revoke_consent(self, data: Any) -> Dict[str, Any]:
        return consent_api.revoke(data)

    def list_models(self, data: Any) -> Dict[str, Any]:
        profile = self._draft_profile(data)
        consent_api.require(profile)  # even listing models sends the key to the service
        try:
            models = [str(m) for m in self.probe_factory(profile).list_models()]
        except Exception as exc:
            raise StoreError("Could not list the models: %s" % (exc or type(exc).__name__), 502)
        return {"models": models}

    def test_profile(self, data: Any) -> Dict[str, Any]:
        """One short request to the model. Failures are reported in the result, not raised."""
        from ..llm.types import ChatRequest

        profile = self._draft_profile(data)
        consent_api.require(profile)
        try:
            resp = self.probe_factory(profile).generate(
                ChatRequest("", [Message.user("Reply with the single word OK.")], [], 1024))
        except Exception as exc:
            return {"ok": False, "error": truncate(str(exc) or type(exc).__name__, 1000)}
        reply = resp.message.text.strip() or "(no text, stop reason %s)" % resp.raw_stop_reason
        return {"ok": True, "model": resp.model or profile.model, "reply": truncate(reply, 500)}

    # ------------------------------------------------------------------
    # projects
    # ------------------------------------------------------------------
    def _summary(self, p: Project) -> Dict[str, Any]:
        rt = self._runtimes.get(p.id)
        return {"id": p.id, "name": p.name, "description": p.description, "profile": p.profile,
                "created": p.created, "updated": p.updated, "busy": bool(rt is not None and rt.busy),
                "demo": p.demo}

    def list_projects(self) -> List[Dict[str, Any]]:
        return [self._summary(p) for p in self.store.list()]

    def create_project(self, name: Any, description: Any = "", profile: Any = "") -> Dict[str, Any]:
        profile = self._check_profile(profile)
        p = self.store.create(_one_line(name), clean_text(description, 2000), profile)
        return self.project(p.id)

    def project(self, pid: str) -> Dict[str, Any]:
        p = self.store.get(pid)
        rt = self._runtimes.get(pid)
        data = self._summary(p)
        data.update({
            "files": self.store.list_files(pid),
            "primary_file": p.primary_file,
            "transcript": self.transcript(pid),
            "turn": {"id": rt.turn.id} if rt is not None and rt.busy else None,
            "default_format": default_format(p),
            "notices": list(rt.model_notices) if rt is not None else [],
        })
        rt = self._rt(pid)
        data["history"] = self._hist(rt).summary()
        data["conversation"] = self._convs(rt).active()
        return data

    def update_project(self, pid: str, data: Dict[str, Any]) -> Dict[str, Any]:
        changes: Dict[str, Any] = {}
        if "name" in data:
            changes["name"] = _one_line(data["name"])
            if not changes["name"]:
                raise StoreError("the project needs a name")
        if "description" in data:
            changes["description"] = clean_text(data["description"], 2000)
        if "profile" in data:
            changes["profile"] = self._check_profile(data["profile"])

        def change(p: Project) -> None:
            for k, v in changes.items():
                setattr(p, k, v)

        self.store.update(pid, change)
        return self.project(pid)

    def delete_project(self, pid: str) -> None:
        rt = self._rt(pid)
        with rt.lock:
            if rt.busy:
                raise _busy_error()
            self.sketches.forget(pid)
            if rt.doc_name is not None:
                self.worker.call(self.backend.close_document, rt.doc_name)
            with self._lock:
                self._runtimes.pop(pid, None)
            self.store.delete(pid)

    def export_project(self, pid: str, include_history: bool = True) -> Tuple[str, str]:
        """Write the project as an ``.ofproj`` archive (see ``web/archive.py``) to a temporary folder;
        delete the path's folder after use. Returns (path, download name). Not while a turn runs: the
        archive holds what is saved, and a turn changes it."""
        rt = self._rt(pid)
        project = self.store.get(pid)
        with rt.lock:  # toolbar commands, undo and restores wait meanwhile
            if rt.busy:
                raise _busy_error()
            folder = tempfile.mkdtemp(prefix="openfillet-")
            name = project_archive.archive_name(project)
            path = os.path.join(folder, "project" + project_archive.EXTENSION)
            try:
                project_archive.export_project(self.store, pid, path, include_history=include_history)
            except BaseException:
                shutil.rmtree(folder, ignore_errors=True)
                raise
        return path, name

    def import_project(self, stream: Any, length: int, name: Any = "") -> Dict[str, Any]:
        """Make a new project from an uploaded ``.ofproj`` archive of ``length`` bytes.
        Returns {"project": its summary, "notes": [what the user should know]}."""
        tmp = os.path.join(self.store.root, ".upload-%s%s" % (uuid.uuid4().hex, project_archive.EXTENSION))
        try:
            remaining = length
            with open(tmp, "wb") as fh:
                while remaining > 0:
                    chunk = stream.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise StoreError("the upload was interrupted")
                    fh.write(chunk)
                    remaining -= len(chunk)
            project, notes = project_archive.import_project(self.store, tmp, _one_line(name),
                                                            check_model=self.check_model)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        if project.profile and self.load_settings().get_profile(project.profile) is None:
            self.store.update(project.id, lambda p: setattr(p, "profile", ""))
            notes.append("The model profile the project used is not set up here, so it uses your default model.")
            project = self.store.get(project.id)
        return {"project": self._summary(project), "notes": notes}

    def _check_profile(self, profile: Any) -> str:
        profile = str(profile or "")
        if profile and self.load_settings().get_profile(profile) is None:
            raise StoreError("unknown model profile %r" % profile)
        return profile

    # ------------------------------------------------------------------
    # files
    # ------------------------------------------------------------------
    def upload(self, pid: str, filename: str, stream: Any, length: int, add_to_model: bool = True) -> Dict[str, Any]:
        self._rt(pid)
        name = self.store.add_file(pid, filename, stream, length)
        result: Dict[str, Any] = {"file": name, "imported": None, "import_error": None}
        if add_to_model:
            try:
                result.update(self.import_file(pid, name))
            except StoreError as exc:
                result["import_error"] = str(exc)
        result["files"] = self.store.list_files(pid)
        return result

    def upload_attachment(self, pid: str, filename: str, stream: Any, length: int) -> Dict[str, Any]:
        """Store an image or PDF for the next chat message (see ``web/attachments.py``)."""
        return self.attachments.add(pid, filename, stream, length)

    def attachment_file(self, pid: str, aid: str) -> Tuple[str, str]:
        """(path, media type) of an attachment, written back from the conversation if its file is missing."""
        try:
            return self.attachments.find(pid, aid)
        except NotFound:
            text = self.store.load_conversation(pid)
            found = None
            if text:
                try:
                    blocks = [b for m in messages_from_json(text) for b in m.attachments]
                except (ValueError, KeyError, TypeError):
                    blocks = []
                found = self.attachments.restore(pid, aid, blocks)
            if found is None:
                raise
            return found

    def import_file(self, pid: str, name: str) -> Dict[str, Any]:
        """Add a project file to the model. Problems with the file itself are reported, not raised."""
        rt = self._rt(pid)
        path = self.store.file_path(pid, name)
        rel = os.path.relpath(path, os.path.realpath(self.store.files_dir(pid))).replace(os.sep, "/")
        with rt.lock:
            if rt.busy:
                raise StoreError("The copilot is working on this project, so the file was not added to the model yet. "
                                 "Add it when the copilot has finished.", 409)

            def job() -> Dict[str, Any]:
                info = self.backend.import_file(rt.ctx, path)
                self.backend.save()
                self._record_version(rt, "import", "Added %s to the model" % rel)
                return info

            try:
                info = self.in_project(rt, job)
            except ToolError as exc:
                return {"imported": None, "import_error": str(exc)}
            except Exception as exc:
                return {"imported": None, "import_error": "%s: %s" % (type(exc).__name__, exc)}

        def mark(p: Project) -> None:
            meta = p.files.setdefault(rel, {"source": "copilot", "added": time.time()})
            meta["imported"] = True
            if not p.primary_file and file_kind(rel) in MODEL_KINDS:
                p.primary_file = rel

        self.store.update(pid, mark)
        labels = [o.get("label") or o.get("name") for o in info.get("objects", [])]
        return {"imported": {"count": info.get("count", len(labels)), "objects": labels}, "import_error": None}

    def file_path(self, pid: str, name: str) -> str:
        return self.store.file_path(pid, name)

    def delete_file(self, pid: str, name: str) -> List[Dict[str, Any]]:
        self.store.delete_file(pid, name)
        return self.store.list_files(pid)

    def export_model(self, pid: str, fmt: str) -> Tuple[str, str, List[str]]:
        """Export the model to a temporary file; delete the path's folder after use.

        Returns (path, download name, labels of meshes that the format cannot hold).
        """
        fmt = (fmt or "").lower().lstrip(".")
        if fmt not in _FORMAT_EXT:
            raise StoreError("unknown format %r; use one of %s" % (fmt, ", ".join(_FORMAT_EXT)))
        rt = self._rt(pid)
        project = self.store.get(pid)
        folder = tempfile.mkdtemp(prefix="openfillet-")
        path = os.path.join(folder, "model" + _FORMAT_EXT[fmt])
        try:
            omitted = self.in_project(rt, lambda: self.backend.export(rt.ctx, path)) or []
        except ToolError as exc:
            shutil.rmtree(folder, ignore_errors=True)
            raise StoreError(str(exc), 409)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return path, download_name(project, fmt), list(omitted)

    def mesh(self, pid: str, base: str = "") -> MeshData:
        """The model as triangles for the browser's 3D viewer. ``base`` is the ETag of what the page shows
        now: the triangles of parts it has are left out (of none when that state is not remembered).

        The tessellation runs on the FreeCAD thread and is cached until an object's shape,
        placement or colour changes, so asking again is cheap; the JSON is cached too.
        """
        rt = self._rt(pid)
        try:
            scene = self.in_project(rt, lambda: self.backend.scene(rt.ctx), "Updating the 3D view")
        except ToolError as exc:
            raise StoreError(str(exc), 409)
        with rt.mesh_lock:
            etag = '"%s"' % scene.key
            if next(reversed(rt.mesh_geometries), None) != etag:
                rt.meshes = {}
                rt.mesh_geometries.pop(etag, None)
                rt.mesh_geometries[etag] = frozenset(o.mesh_key() for o in scene.objects)
                while len(rt.mesh_geometries) > KEPT_MESHES:
                    del rt.mesh_geometries[next(iter(rt.mesh_geometries))]
            if base == etag or base not in rt.mesh_geometries:
                base = ""
            mesh = rt.meshes.get(base)
            if mesh is None:
                payload = scene.payload(rt.mesh_geometries.get(base, ()))
                mesh = MeshData(scene.key, json.dumps(payload, separators=(",", ":")).encode("utf-8"))
                rt.meshes[base] = mesh
            return mesh

    def tree(self, pid: str) -> Dict[str, Any]:
        """The design tree for the sidebar: {key, count, objects: [{name, label, type, icon, visible, error,
        group?, children?}]} (see openfillet/scene/tree.py)."""
        rt = self._rt(pid)
        try:
            data = self.in_project(rt, lambda: self.backend.tree(rt.ctx))
        except ToolError as exc:
            raise StoreError(str(exc), 409)
        if rt.model_notices:  # e.g. the model was restored from a backup when it was opened for this tree
            data = dict(data, notices=list(rt.model_notices))
        return data

    def results(self, pid: str) -> Optional[Dict[str, Any]]:
        """The last analysis result to colour in the 3D view (analyze_stress), or None. It lives as long
        as the project is open in this server, and goes when its part changes."""
        rt = self._rt(pid)
        get = getattr(self.backend, "results", None)
        if get is None:
            return None
        try:
            return self.in_project(rt, lambda: get(rt.ctx))
        except ToolError as exc:
            raise StoreError(str(exc), 409)

    def _view(self, pid: str, what: str, default: Any = None) -> Any:
        """What the backend holds for the page under ``what`` (a backend without it: ``default``)."""
        rt = self._rt(pid)
        get = getattr(self.backend, what, None)
        if get is None:
            return default
        try:
            return self.in_project(rt, lambda: get(rt.ctx))
        except ToolError as exc:
            raise StoreError(str(exc), 409)

    def physics(self, pid: str) -> Dict[str, Any]:
        """What the 3D view simulates in hands-on mode: the model's bodies with their mass and outlines,
        the joints between them and the floor (see openfillet/dynamics/handson.py). Read from the model
        each time it is asked for; the model is not changed."""
        rt = self._rt(pid)
        get = getattr(self.backend, "physics", None)
        if get is None:
            raise StoreError("this engine cannot describe the model for hands-on mode", 501)
        try:
            return self.in_project(rt, lambda: get(rt.ctx))
        except ToolError as exc:
            raise StoreError(str(exc), 409)

    def simulation(self, pid: str) -> Optional[Dict[str, Any]]:
        """The last dynamics run (simulate_dynamics) to play in the 3D view and chart, or None. Like
        results(): it lives as long as the project is open here, and goes when its assembly changes."""
        return self._view(pid, "simulation")

    def simulation_csv(self, pid: str) -> Tuple[str, str]:
        """(file name, text): every sample of that run as CSV."""
        from .store import safe_filename

        found = self._view(pid, "simulation_csv")
        if not found:
            raise StoreError("there is no dynamics run to download; run the simulation again", 404)
        try:
            name = safe_filename(found[0])
        except StoreError:
            name = "dynamics.csv"
        return name, found[1]

    def studies(self, pid: str) -> List[Dict[str, Any]]:
        """The model's saved simulation studies for the Simulations panel, newest first."""
        return self._view(pid, "studies", []) or []

    def properties(self, pid: str, name: str, element: str = "") -> Dict[str, Any]:
        """What the Properties panel shows for an object, or for one of its faces or edges:
        {object, label, type, icon, element, error, sections: [{id, title, rows}]} (see
        openfillet/scene/properties.py). 404 when the object or the element is not in the model."""
        name, element = (name or "").strip(), (element or "").strip()
        if not name or len(name) > 200:
            raise StoreError("give the object's name")
        if element and not _ELEMENT.match(element):
            raise StoreError("%r is not a face, edge or vertex name (use names like Face3, Edge7, Vertex2)" % element)
        rt = self._rt(pid)
        try:
            return self.in_project(rt, lambda: self.backend.properties(rt.ctx, name, element))
        except ToolError as exc:
            raise StoreError(str(exc), 404)

    # ------------------------------------------------------------------
    # toolbar commands: the user's own changes, without the copilot
    # ------------------------------------------------------------------
    def _command_registry(self) -> Any:
        if self._commands is None:
            self._commands = self.registry_factory(list(WEB_DISABLED_TOOLS))
        return self._commands

    def run_command(self, pid: str, tool: Any, args: Any) -> Dict[str, Any]:
        """Run one of COMMAND_TOOLS for the page's command ribbon (fillet the selected edges, measure a
        face, ...). It runs like a copilot tool call (validated arguments, an undo transaction, rolled back
        if it fails), but needs no model. A change is saved as a version of the model (which Undo reverts),
        as after a turn, and the copilot hears of it at the start of its next turn.

        Returns {tool, changed, result}; a tool error is a 422 with the tool's message."""
        try:
            t, checked = prepare_command(self._command_registry(), tool, args)
        except CommandError as exc:
            raise StoreError(str(exc), exc.status)
        rt = self._rt(pid)
        with rt.lock:
            if rt.busy:
                raise _busy_error()

            def job() -> Any:
                changed, result, note = execute_command(rt.ctx, t, checked)
                if changed:
                    self.changed_by_user(rt, note, note)
                return changed, result

            try:
                changes, result = self.in_project(rt, job, "Changing the model", CancelToken() if t.mutates else None)
            except StoreError:
                raise
            except ToolError as exc:
                raise StoreError(str(exc), 422)
            except Exception as exc:  # FreeCAD's own errors (OCC failures): the transaction was rolled back
                raise StoreError("%s: %s" % (type(exc).__name__, exc), 422)
        if changes:
            self.store.update(pid, lambda p: None)  # bumps 'updated'
        return {"tool": t.name, "changed": changes, "result": result}

    def changed_by_user(self, rt: _Runtime, note: str, label: str) -> None:
        """Save the user's own change to the model as a version called ``label``; ``note`` tells the
        copilot of it in its next turn. On the FreeCAD thread."""
        rt.activity.stage("Saving the change", can_stop=False)
        self.backend.save()
        rt.commands.append(note)
        del rt.commands[:-MAX_COMMAND_LOG]
        self._record_version(rt, "command", label, note=note)

    def preview_command(self, pid: str, tool: Any, args: Any) -> Dict[str, Any]:
        """What one of PREVIEW_TOOLS would do with these arguments, for the page's forms and handles: the
        objects it would make or change as triangles, the parts it would move, and the tool's result. It runs
        and is rolled back: nothing is saved, no version is made, and the copilot is not told. A tool error
        is a 422 with the tool's message, as from run_command."""
        try:
            if str(tool or "") not in PREVIEW_TOOLS:
                raise CommandError("%r has no preview" % str(tool or "")[:80])
            t, checked = prepare_command(self._command_registry(), tool, args)
        except CommandError as exc:
            raise StoreError(str(exc), exc.status)
        rt = self._rt(pid)
        show = getattr(self.backend, "preview", None)
        if show is None:
            raise StoreError("this engine cannot show a preview", 501)
        with rt.lock:
            if rt.busy:
                raise _busy_error()
            try:
                out = self.in_project(rt, lambda: show(rt.ctx, t, checked))
            except StoreError:
                raise
            except ToolError as exc:
                raise StoreError(str(exc), 422)
            except Exception as exc:  # FreeCAD's own errors, as in run_command
                raise StoreError("%s: %s" % (type(exc).__name__, exc), 422)
        return dict(out, tool=t.name)

    def placement(self, pid: str, name: str) -> Dict[str, Any]:
        """Whether an object can be dragged in the 3D view and where its handles go, or what else decides
        where it is. 404 when it is not in the model."""
        if not name or len(name) > 200:
            raise StoreError("give the object's name")
        rt = self._rt(pid)
        get = getattr(self.backend, "placement", None)
        if get is None:
            raise StoreError("this engine cannot say what places an object", 501)
        try:
            return self.in_project(rt, lambda: get(rt.ctx, name))
        except ToolError as exc:
            raise StoreError(str(exc), 404)

    def joints(self, pid: str) -> Dict[str, Any]:
        """The assemblies with their parts and joints, for the 3D view's joint markers and the joint form."""
        if getattr(self.backend, "joints", None) is None:
            return {"assemblies": []}
        rt = self._rt(pid)
        try:
            return self.in_project(rt, lambda: self.backend.joints(rt.ctx))
        except ToolError:  # no document yet
            return {"assemblies": []}

    # ------------------------------------------------------------------
    # chat
    # ------------------------------------------------------------------
    def transcript(self, pid: str) -> List[Dict[str, Any]]:
        text = self.store.load_conversation(pid, image_refs=True)
        if not text:
            return []
        try:
            session = read_session(text)
            return transcript_entries(session.messages, clean_notices(session.meta.get("notices")),
                                      image_data=lambda name: self._image_data(pid, name))
        except (ValueError, KeyError, TypeError):
            return [{"kind": "error", "text": "The saved conversation could not be read."}]

    def _image_data(self, pid: str, name: str) -> str:
        with open(self.store.image_path(pid, name), "rb") as fh:
            return base64.b64encode(fh.read()).decode("ascii")

    def start_turn(self, pid: str, text: Any, selection: Any = None, camera: Any = None,
                   attachments: Any = None, blocks: Any = None, over_budget: bool = False) -> str:
        """Start a chat turn. ``selection`` is what the user picked in the viewer
        (``[{"object": "Pad", "elements": ["Edge3"]}]``), ``camera`` the viewer's camera
        (``{"direction", "up", "center", "height"}``) and ``attachments`` the ids of images and PDFs
        uploaded with :meth:`upload_attachment`; all are optional. ``blocks`` (for Retry and Edit) are
        attachment blocks of an earlier request, sent again. ``over_budget`` lets this turn run past the
        day and project budgets (the user chose to continue)."""
        text = str(text or "").strip()
        blocks = list(blocks or ()) + list(self.attachments.blocks(pid, attachments))
        if not text and not blocks:
            raise StoreError("the message is empty")
        if len(text) > MAX_MESSAGE_CHARS:
            raise StoreError("the message is too long (%d characters; the limit is %d)" % (len(text), MAX_MESSAGE_CHARS))
        items = clean_selection(selection)
        view = clean_camera(camera)
        rt = self._rt(pid)
        with rt.lock:
            if rt.busy:
                raise _busy_error()
            agent = self._prepare_agent(rt, self.store.get(pid))
            problem = llm_attachments.provider_reason(agent.provider, blocks)
            if problem:
                raise StoreError(problem, 422)
            if over_budget:
                agent.meter.allow_over_budget_once()

            def use_view() -> List[Dict[str, Any]]:
                checked = self.backend.check_selection(rt.ctx, items) if items else []
                rt.ctx.state["selection"] = checked
                if view is not None:
                    rt.ctx.state["camera"] = view
                return checked

            try:
                checked = self.in_project(rt, use_view)
            except ToolError as exc:
                raise StoreError("The selection does not match the model any more (%s). Pick the faces or "
                                 "edges again." % exc, 409)
            turn = rt.turn = Turn(text, checked)
            turn.attachments = blocks
            self._mark_turn(rt, agent, turn)
        threading.Thread(target=self._run_turn, args=(rt, agent, turn), name="openfillet-turn", daemon=True).start()
        return turn.id

    def start_compact(self, pid: str) -> str:
        """Compact the project's conversation for the model (in a turn of its own, like a chat turn)."""
        rt = self._rt(pid)
        with rt.lock:
            if rt.busy:
                raise _busy_error()
            agent = self._prepare_agent(rt, self.store.get(pid))
            turn = rt.turn = Turn("")
        threading.Thread(target=self._run_compact, args=(rt, agent, turn), name="openfillet-compact", daemon=True).start()
        return turn.id

    def _run_compact(self, rt: _Runtime, agent: Agent, turn: Turn) -> None:
        status = "done"

        def forward(ev: AgentEvent) -> None:
            data = event_json(ev)
            if data is not None:
                turn.emit(data)

        try:
            changed = agent.compact(on_event=forward, cancel=turn.cancel)
            if turn.cancel.cancelled:
                status = "cancelled"
            elif changed:
                self.store.save_conversation(rt.pid, self._conversation_json(rt, agent))
        except Exception as exc:
            status = "error"
            turn.emit({"kind": "error", "message": "%s: %s" % (type(exc).__name__, exc)})
        turn.emit({"kind": "done", "status": status})
        turn.finish()

    def _ledger(self, rt: _Runtime) -> UsageLedger:
        if rt.ledger is None:
            rt.ledger = UsageLedger(os.path.join(self.store.project_dir(rt.pid), "usage.json"))
        return rt.ledger

    def usage(self, pid: str) -> Dict[str, Any]:
        """The project's tokens and estimated cost (this conversation, all time, today, recent turns),
        the price of its model and its budgets."""
        from ..copilot import budget_from
        from ..llm.pricing import PRICES_CHECKED, profile_price

        rt = self._rt(pid)
        project = self.store.get(pid)
        settings = self.load_settings()
        profile = (settings.get_profile(project.profile) if project.profile else None) or settings.active()
        ledger = self._ledger(rt)
        if rt.agent is not None:
            meter = rt.agent.meter
        else:
            meter = CostMeter(profile_price(profile) if profile else None, budget_from(settings), ledger,
                              profile.model if profile else "")
        data = meter.snapshot()
        data.update({"turns": list(ledger.turns[-20:]), "since": ledger.since, "prices_checked": PRICES_CHECKED,
                     "profile": profile.name if profile else ""})
        return data

    def _prepare_agent(self, rt: _Runtime, project: Project) -> Agent:
        from ..copilot import agent_settings, configure_meter, summary_provider

        settings = self.load_settings()
        profile = (settings.get_profile(project.profile) if project.profile else None) or settings.active()
        if profile is None:
            raise StoreError("No model is set up yet. Add one in Settings.")
        consent_api.require(profile)  # before the key: an environment key is read only after consent
        if profile.needs_key and not profile.has_key:
            hint = (" (or set %s before starting OpenFillet)" % profile.api_key_env) if profile.api_key_env else ""
            raise StoreError("The model profile '%s' has no API key. Add the key in Settings%s."
                             % (profile.name, hint))
        registry = self.registry_factory(list(settings.disabled_tools) + list(WEB_DISABLED_TOOLS))
        system = build_system_prompt(self.freecad_version(), settings.custom_instructions,
                                     DESKTOP_PROMPT if self.desktop else ENVIRONMENT_PROMPT)
        provider = self.provider_factory(profile)
        if rt.agent is None:
            ctx = self.in_project(rt, lambda: rt.ctx)
            agent = Agent(provider, registry, ctx, system, agent_settings(settings, profile),
                          executor=_ProjectExecutor(self, rt), approver=self._approver(rt),
                          context_builder=lambda: self._context(rt))
            saved = self.store.load_conversation(rt.pid)
            rt.notices = []
            if saved:
                try:
                    rt.notices = clean_notices(load_agent(agent, saved).meta.get("notices"))
                except (ValueError, KeyError, TypeError):
                    pass  # unreadable history: start afresh rather than fail every turn
            rt.agent = agent
        else:
            agent = rt.agent
            agent.provider, agent.registry, agent.system_prompt = provider, registry, system
            agent.settings = agent_settings(settings, profile)
        agent.summary_provider, agent.summary_window = summary_provider(settings, self.provider_factory)
        configure_meter(agent, settings, profile, self._ledger(rt))
        return agent

    def _context(self, rt: _Runtime) -> str:
        """The <freecad_context> block plus the project's files and the user's selection.
        Runs on the FreeCAD thread."""
        text = self.backend.describe(rt.ctx)
        names = [f["name"] for f in self.store.list_files(rt.pid)]
        if names:
            line = ("Project files (relative paths for import_file/export_file): "
                    + ", ".join(quote(n, 160) for n in names[:80]))
            if len(names) > 80:
                line += ", ... (%d more)" % (len(names) - 80)
        else:
            line = "Project files: none yet"
        lines = [line]
        selection = rt.ctx.state.get("selection") if rt.ctx is not None else None
        if selection:
            lines.append(SELECTION_PREFIX + format_selection(selection))
        if rt.commands:  # told once, in the turn after the commands
            lines.append(COMMANDS_PREFIX + "; ".join(rt.commands))
            rt.commands = []
        notes = self._hist(rt).take_notes()  # undo, redo and restores: told once too
        if notes:
            lines.append(HISTORY_PREFIX + "; ".join(notes))
        extra = "\n".join(lines)
        if "</freecad_context>" in text:
            return text.replace("</freecad_context>", extra + "\n</freecad_context>")
        return text + "\n" + extra

    def _approver(self, rt: _Runtime) -> Callable[[str, Dict[str, Any]], bool]:
        def approve(tool: str, args: Dict[str, Any]) -> bool:
            if rt.auto_approve:
                return True
            turn = rt.turn
            if turn is None:
                return False
            a = _Approval(tool, args)
            turn.approvals[a.id] = a
            code = args.get("code") if isinstance(args.get("code"), str) else json.dumps(args, indent=1)
            turn.emit({"kind": "approval_request", "id": a.id, "tool": tool,
                       "description": args.get("description") or "", "code": code})
            while not a.event.wait(0.25):
                if turn.cancel.cancelled:
                    break
            turn.emit({"kind": "approval_result", "id": a.id, "approved": a.approved})
            if a.approved and a.always:
                rt.auto_approve = True
            return a.approved

        approve.off_worker_thread = True  # type: ignore[attr-defined]
        return approve

    def _run_turn(self, rt: _Runtime, agent: Agent, turn: Turn) -> None:
        status = "error"

        def forward(ev: AgentEvent) -> None:
            if ev.kind == "assistant_message" and ev.data["message"].tool_calls:
                # Saved before its tools run: if FreeCAD hangs in one (and is ended) or crashes, the
                # conversation still shows the calls, answered as not finished (session.read_session).
                try:
                    self.store.save_conversation(rt.pid, agent_to_json(agent, meta={"project": rt.pid}))
                except Exception:
                    pass
            data = event_json(ev)
            if data is not None:
                self._keep(rt, agent, ev, data)
                turn.emit(data)

        user: Dict[str, Any] = {"kind": "user", "text": turn.text}
        if turn.text:  # a message of attachments only is not a request that can be edited
            user["turn"] = len(user_turns(agent.messages))
        if turn.selection:
            user["selection"] = turn.selection
        if turn.attachments:
            user["attachments"] = [block_meta(b) for b in turn.attachments]
        turn.emit(user)
        if rt.ctx is not None:  # long tools (slice_for_print) stop when the user presses Stop
            rt.ctx.state["cancel"] = turn.cancel
        try:
            status = agent.run(turn.text, images=turn.attachments, on_event=forward, cancel=turn.cancel).status
        except Exception as exc:  # never let a turn die silently
            message = "%s: %s" % (type(exc).__name__, exc)
            rt.notices.append(make_notice(agent.messages, "error", message))
            turn.emit({"kind": "error", "message": message})
            turn.emit({"kind": "turn_end", "status": "error", "error": str(exc)})
        finally:
            if rt.ctx is not None and rt.ctx.state.get("cancel") is turn.cancel:
                del rt.ctx.state["cancel"]  # a later ribbon command must not see this turn's Stop
        try:
            self._persist(rt, turn)
        except Exception as exc:
            turn.emit({"kind": "error", "message": "Could not save the project: %s" % exc})
        try:
            files = self.store.list_files(rt.pid)
        except Exception:
            files = []
        turn.emit({"kind": "done", "status": status, "files": files})
        turn.finish()

    def _persist(self, rt: _Runtime, turn: Optional[Turn] = None) -> None:
        def save() -> None:
            self.backend.save()
            if turn is not None:
                mark = turn.mark or {}
                self._record_version(rt, "turn", turn.text, conversation=mark.get("conversation"),
                                     turn=mark.get("turn"))

        self.in_project(rt, save)
        if rt.agent is not None:
            self.store.save_conversation(rt.pid, self._conversation_json(rt, rt.agent))
        self.store.update(rt.pid, lambda p: None)  # bumps 'updated'

    def _conversation_json(self, rt: _Runtime, agent: Agent) -> str:
        return agent_to_json(agent, meta={"project": rt.pid, "notices": rt.notices})

    def _keep(self, rt: _Runtime, agent: Agent, ev: AgentEvent, data: Dict[str, Any]) -> None:
        """What the transcript keeps of an event besides the messages: a tool's images as files
        (``data["images"]``: their names, see image_path), errors and "Stopped." as notices."""
        if ev.kind == "tool_end":
            names = []
            for img in ev.data["result"].images:
                try:
                    names.append(self.store.save_image(rt.pid, img.data, img.media_type))
                except (ValueError, OSError):
                    continue
            if names:
                data["images"] = names
        elif ev.kind == "error":
            rt.notices.append(make_notice(agent.messages, "error", data.get("message") or "error"))
        elif ev.kind == "turn_end" and data.get("status") == "cancelled":
            rt.notices.append(make_notice(agent.messages, "notice", "Stopped."))

    def turn(self, pid: str, turn_id: str) -> Turn:
        rt = self._rt(pid)
        if rt.turn is None or rt.turn.id != turn_id:
            raise NotFound("no turn %r in this project" % turn_id)
        return rt.turn

    def stop(self, pid: str) -> bool:
        rt = self._rt(pid)
        if rt.busy:
            rt.turn.cancel.cancel()
            return True
        return rt.activity.stop()  # a toolbar command

    def progress(self, pid: str) -> Dict[str, Any]:
        """What FreeCAD is doing for the project: {running, what, feature, done, total, seconds, can_stop,
        stopping}. Answered without waiting for it."""
        return self._rt(pid).activity.snapshot()

    def answer_approval(self, pid: str, approval_id: str, decision: str) -> None:
        if decision not in ("run", "always", "deny"):
            raise StoreError("decision must be run, always or deny")
        rt = self._rt(pid)
        a = rt.turn.approvals.get(approval_id) if rt.turn is not None else None
        if a is None or a.event.is_set():
            raise NotFound("no pending approval %r" % approval_id)
        a.approved = decision in ("run", "always")
        a.always = decision == "always"
        a.event.set()

    # ------------------------------------------------------------------
    # version history: undo, redo, restore (see history.py)
    # ------------------------------------------------------------------
    def _hist(self, rt: _Runtime) -> ModelHistory:
        if rt.history is None:
            rt.history = ModelHistory(self.store.project_dir(rt.pid), MODEL_FILE)
        return rt.history

    def _history_limits(self) -> Dict[str, int]:
        try:
            s = self.load_settings()
        except Exception:
            return {}
        return {"max_versions": int(getattr(s, "history_max_versions", 0) or 0),
                "max_bytes": int(getattr(s, "history_max_mb", 0) or 0) * 1024 * 1024}

    def _record_version(self, rt: _Runtime, source: str, label: str, **extra: Any) -> Optional[Dict[str, Any]]:
        """Record the saved model as a version if it changed. Runs on the FreeCAD thread (the thumbnail
        is rendered from the open document); a failure here never fails the change itself."""
        render = getattr(self.backend, "thumbnail", None)
        thumbnail = (lambda: render(rt.ctx)) if render is not None else None
        try:
            return self._hist(rt).record(source, label, thumbnail, limits=self._history_limits(),
                                         geometry=self._signature(rt), **extra)
        except OSError:
            return None

    def _signature(self, rt: _Runtime) -> Optional[Callable[[], Optional[bytes]]]:
        """The shapes of the open document for the history's fingerprint (None: the backend has none)."""
        signature = getattr(self.backend, "geometry_signature", None)
        return (lambda: signature(rt.ctx)) if signature is not None else None

    def _history_baseline(self, rt: _Runtime, fresh: bool) -> None:
        """The first version of a project: its new, empty model, or (``fresh`` false: projects made
        before there was a history) the model as it was the first time it was opened since. On the
        FreeCAD thread, right after the document was opened. A model that was opened from its file is
        also looked at as FreeCAD will save it from now on (see _reloaded)."""
        if self._hist(rt).empty():
            self._record_version(rt, "initial", "New project" if fresh else "The model when its history began")
        if not fresh:
            self._reloaded(rt)

    def _reloaded(self, rt: _Runtime, vid: Optional[int] = None) -> None:
        """The document was just opened from the model file, which held version ``vid`` (None: the
        current version, if the file still is that; a file that was changed elsewhere is left for the
        next change, or Undo, to make a version of). FreeCAD does not write a model back as it read
        it, so the history looks at a copy as FreeCAD saves it now and takes that for the same
        version (see history.py): later saves are then no change. The model file is not written. On
        the FreeCAD thread. A failure only leaves the history without that knowledge."""
        hist = self._hist(rt)

        def save_copy(path: str) -> None:
            copy = getattr(self.backend, "save_copy", None)
            if copy is not None:
                copy(path)
            else:  # a backend that only saves the model itself
                self.backend.save()
                shutil.copyfile(self.store.model_path(rt.pid), path)

        try:
            signature = self._signature(rt)
            if signature is not None:  # the shapes are the same for the file and the copy: read them once
                shapes = signature()
                signature = lambda: shapes
            if vid is None:
                current = hist.current()
                if current is None:
                    return
                if not hist.holds_current(signature):
                    first = getattr(self.backend, "first_signature", None)  # a history made by 0.6.0 or before?
                    if signature is None or first is None or not hist.holds_current(lambda: first(rt.ctx)):
                        return
                vid = current["id"]
            hist.reloaded(vid, save_copy, signature)
        except Exception:
            pass

    def _mark_turn(self, rt: _Runtime, agent: Agent, turn: Turn) -> None:
        """Remember the turn's place in the conversation and the version it starts from."""
        try:
            hist = self._hist(rt)
            current = hist.current()
            mark = {"conversation": self._convs(rt).active_id(), "turn": len(user_texts(agent.messages)),
                    "before": current["id"] if current else 0}
            turn.mark = mark
            if current is not None:
                hist.mark_turn(mark["conversation"], mark["turn"], current["id"])
        except OSError:
            pass

    def _load_version(self, rt: _Runtime, vid: int) -> None:
        """Replace the open document with a version of the model (closed, file copied, opened again).
        The tool context starts afresh: nothing in it may point at objects of the old document."""
        hist = self._hist(rt)

        def job() -> None:
            if rt.doc_name is not None and self.backend.is_open(rt.doc_name):
                self.backend.close_document(rt.doc_name)
            rt.doc_name = None
            hist.write_model(vid)
            project = self.store.get(rt.pid)
            rt.doc_name = self.backend.open_document(self.store.model_path(rt.pid), project.name)
            self.backend.activate(rt.doc_name)
            camera = rt.ctx.state.get("camera") if rt.ctx is not None else None
            self._new_context(rt)
            if camera is not None:
                rt.ctx.state["camera"] = camera
            if rt.agent is not None:
                rt.agent.ctx = rt.ctx
            self._reloaded(rt, vid)

        def shown() -> None:
            with rt.activity.doing("Opening the version"):
                job()

        self.worker.call(shown)

    def _history_ready(self, rt: _Runtime) -> ModelHistory:
        """The history, with any change not recorded yet saved as a version first (FreeCAD thread)."""

        def job() -> None:
            self.backend.save()
            self._record_version(rt, "command", "Changes not yet in the history")

        self.in_project(rt, job)
        return self._hist(rt)

    def history(self, pid: str) -> Dict[str, Any]:
        """The model's versions for the history panel: {current, count, can_undo, can_redo, undo_label,
        redo_label, versions: [{id, time, source, label, parent, size, thumbnail, current, undone, on_line,
        conversation?, turn?, restored_from?}]} (newest first)."""
        rt = self._rt(pid)
        if self._hist(rt).empty():
            self.in_project(rt, lambda: None)  # opening the model records its first version
        return self._hist(rt).listing()

    def _after_move(self, pid: str, rt: _Runtime, result: Dict[str, Any]) -> Dict[str, Any]:
        self.store.update(pid, lambda p: None)  # bumps 'updated'
        result["history"] = self._hist(rt).summary()
        return result

    def undo(self, pid: str) -> Dict[str, Any]:
        """Step the model back one version: {undone: 1, version, from, history}, or {undone: 0} when
        there is nothing to undo."""
        rt = self._rt(pid)
        with rt.lock:
            if rt.busy:
                raise _busy_error()
            hist = self._history_ready(rt)
            if not hist.can_undo():
                return {"undone": 0, "history": hist.summary()}
            current = hist.current() or {}
            target = hist.undo_target()
            self._load_version(rt, target["id"])
            hist.moved(target["id"], "undo")
            note = current.get("note")
            if note and note in rt.commands:  # a toolbar command the copilot has not heard of yet
                del rt.commands[len(rt.commands) - 1 - rt.commands[::-1].index(note)]
                rt.unheard[current["id"]] = note
            else:
                hist.add_note('the user undid "%s" (version %d); the model is back at version %d ("%s")'
                              % (current.get("label", ""), current.get("id", 0), target["id"], target["label"]))
        return self._after_move(pid, rt, {"undone": 1, "version": public(target), "from": public(current)})

    def undo_turn(self, pid: str) -> int:
        """Undo the last change (kept for callers of the one-step "Undo turn"). Returns 1 or 0."""
        return self.undo(pid)["undone"]

    def redo(self, pid: str) -> Dict[str, Any]:
        """Step forward again to the version the last undo left: {redone: 1, version, history} or {redone: 0}."""
        rt = self._rt(pid)
        with rt.lock:
            if rt.busy:
                raise _busy_error()
            hist = self._history_ready(rt)
            if not hist.can_redo():
                return {"redone": 0, "history": hist.summary()}
            target = hist.redo_target()
            self._load_version(rt, target["id"])
            hist.moved(target["id"], "redo")
            if target["id"] in rt.unheard:
                rt.commands.append(rt.unheard.pop(target["id"]))
            else:
                hist.add_note('the user redid "%s"; the model is at version %d again' % (target["label"], target["id"]))
        return self._after_move(pid, rt, {"redone": 1, "version": public(target)})

    def restore_version(self, pid: str, vid: Any, label: str = "") -> Dict[str, Any]:
        """Make an earlier version the model again. The restore is a new version (whose parent is the
        version that was current), so Undo goes back and nothing is lost. Returns {restored: bool,
        version, history}; restored is false when the model already is that version."""
        rt = self._rt(pid)
        with rt.lock:
            if rt.busy:
                raise _busy_error()
            hist = self._history_ready(rt)
            old = hist.get(vid)
            current = hist.current() or {}
            if old["hash"] == current.get("hash"):
                return self._after_move(pid, rt, {"restored": False, "version": public(current)})
            self._load_version(rt, old["id"])
            label = label or 'Restored version %d: %s' % (old["id"], old["label"])
            # (force: a restore is a version of its own, also of a model the history takes for the current one)
            new = self.in_project(rt, lambda: self._record_version(rt, "restore", label, restored_from=old["id"],
                                                                   force=True))
            if new is None:  # cannot happen unless the disk failed
                raise StoreError("could not record the restored version", 500)
            hist.add_note('the user restored version %d ("%s"), so the model is as it was then; it is now version %d'
                          % (old["id"], old["label"], new["id"]))
        return self._after_move(pid, rt, {"restored": True, "version": public(new)})

    def version_before_turn(self, pid: str, turn: int, conversation: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """The model version that was current when request number ``turn`` (0-based, counting the
        user's messages as the transcript shows them) of a conversation (default: the open one) started.
        None when unknown (a turn from before the history began) or pruned."""
        rt = self._rt(pid)
        return self._hist(rt).version_before_turn(conversation or self._convs(rt).active_id(), int(turn))

    def restore_before_turn(self, pid: str, turn: int, conversation: Optional[str] = None) -> Dict[str, Any]:
        """Put the model back as it was before request number ``turn`` of the open conversation (e.g. to
        retry or edit that request). Like restore_version (a new version; {restored: false} when the model
        already is that version). 404 when that version is not in the history."""
        before = self.version_before_turn(pid, turn, conversation)
        if before is None:
            raise HistoryError("The model from before that request is not in the version history.", 404)
        return self.restore_version(pid, before["id"], "Restored the model from before request %d" % (int(turn) + 1))

    def version_file(self, pid: str, vid: Any) -> Tuple[str, str]:
        """(path, download name) of a version's FreeCAD file."""
        rt = self._rt(pid)
        v = self._hist(rt).get(vid)
        stem = os.path.splitext(download_name(self.store.get(pid), "fcstd"))[0]
        return self._hist(rt).blob_path(v["hash"]), "%s-v%d%s" % (stem, v["id"], _FORMAT_EXT["fcstd"])

    def version_thumbnail(self, pid: str, vid: Any) -> str:
        rt = self._rt(pid)
        path = self._hist(rt).thumb_path(self._hist(rt).get(vid)["hash"])
        if not os.path.isfile(path):
            raise NotFound("version %s has no thumbnail" % vid)
        return path

    # ------------------------------------------------------------------
    # conversations (see conversations.py): the model is the project's, shared by all of them
    # ------------------------------------------------------------------
    def _convs(self, rt: _Runtime) -> ConversationArchive:
        if rt.conversations is None:
            rt.conversations = ConversationArchive(self.store.project_dir(rt.pid))
        return rt.conversations

    def _forget_chat(self, rt: _Runtime) -> None:
        """The open conversation changed on disk: the next turn loads it afresh."""
        if rt.agent is not None:
            rt.agent.reset()
        rt.agent = None
        rt.auto_approve = False
        rt.turn = None
        rt.notices = []

    def conversations(self, pid: str) -> Dict[str, Any]:
        """{conversations: [{id, title, renamed, active, created, updated, turns}]}: the open one first."""
        rt = self._rt(pid)
        return {"conversations": self._convs(rt).listing()}

    def open_conversation(self, pid: str, cid: str) -> Dict[str, Any]:
        """Continue an archived conversation: its chat history and compaction come back, the open one is
        archived. The model stays as it is."""
        rt = self._rt(pid)
        with rt.lock:
            if rt.busy:
                raise _busy_error()
            conv = self._convs(rt).open(cid)
            self._forget_chat(rt)
        return {"conversation": conv, "transcript": self.transcript(pid),
                "conversations": self._convs(rt).listing()}

    def rename_conversation(self, pid: str, cid: str, title: Any) -> Dict[str, Any]:
        rt = self._rt(pid)
        return {"conversation": self._convs(rt).rename(cid, title), "conversations": self._convs(rt).listing()}

    def delete_conversation(self, pid: str, cid: str) -> Dict[str, Any]:
        rt = self._rt(pid)
        with rt.lock:
            convs = self._convs(rt)
            if rt.busy and convs.active_id() == cid:
                raise _busy_error()
            if convs.delete(cid):
                self._forget_chat(rt)
            self._hist(rt).forget_conversation(cid)
        return {"deleted": cid, "conversations": self._convs(rt).listing()}

    def reset_chat(self, pid: str) -> None:
        """New conversation: the open one is archived (when it has anything in it), not deleted."""
        rt = self._rt(pid)
        with rt.lock:
            if rt.busy:
                raise _busy_error()
            if rt.agent is None:  # agent.reset() starts the conversation's usage afresh otherwise
                self._ledger(rt).reset_conversation()
            self._convs(rt).start_new()
            self._forget_chat(rt)

    # ------------------------------------------------------------------
    # screenshots, retry and edit
    # ------------------------------------------------------------------
    def image_path(self, pid: str, name: str) -> str:
        """An image of the conversation (a tool's screenshot), by the name its transcript entry gives."""
        return self.store.image_path(pid, name)

    def rerun_turn(self, pid: str, index: Any = None, text: Any = None, force: bool = False) -> Dict[str, Any]:
        """Run a request again: request ``index`` (default: the last) with its own text (retry) or with
        ``text`` (an edited message). The model goes back to the version it was when that request started
        (see restore_before_turn: the restore is itself a version, so Undo brings the later model back),
        the conversation is cut there (the replaced one is kept in the project's branches/ folder), and
        the request runs as a new turn, with the selection it had.

        When the version from before the request is not in the history (a request from before the
        history began, or one whose version was pruned) and requests from there on changed the model,
        nothing happens and the answer is ``{"confirm": reason, "index": n}``; with ``force`` the request
        runs on the model as it is.

        Returns ``{"turn": id, "index": n, "discarded": later requests dropped, "reverted": 1 if the
        model was restored, else 0}``."""
        rt = self._rt(pid)
        with rt.lock:
            if rt.busy:
                raise _busy_error()
            agent = self._prepare_agent(rt, self.store.get(pid))
            turns = user_turns(agent.messages)
            if not turns:
                raise StoreError("there is no request to run again", 404)
            last = len(turns) - 1
            k = last if index is None else index
            if isinstance(k, bool) or not isinstance(k, int) or not 0 <= k <= last:
                raise StoreError("there is no request %r in this conversation" % (index,), 404)
            new_text = turns[k].text if text is None else clean_message(text)
            before, blocked = self._rewind_plan(rt, agent, turns, k)
            if blocked and not force:
                return {"confirm": blocked, "index": k}
            self.store.archive_conversation(pid, self._conversation_json(rt, agent))
            reverted = 0
            if before is not None:
                reverted = 1 if self.restore_version(
                    pid, before["id"], "Restored the model from before request %d" % (k + 1))["restored"] else 0
            pos = turns[k].pos
            messages = truncate_messages(agent.messages, pos)
            checkpoint = agent.checkpoint if agent.checkpoint.upto <= pos[0] else Checkpoint()
            agent.restore(messages, Checkpoint.from_dict(checkpoint.to_dict(), messages))
            rt.notices = notices_before(rt.notices, pos)
            # toolbar commands the dropped requests told the copilot about: those told with request k
            # came before it, so the restored model has them; those told later are undone by the restore
            # (when the model was not restored, all of them still shaped it)
            told_in = turns[k:k + 1] if before is not None else turns[k:]
            told = [note for t in told_in for line in t.context.splitlines() if line.startswith(COMMANDS_PREFIX)
                    for note in line[len(COMMANDS_PREFIX):].split("; ") if note]
            rt.commands = (told + rt.commands)[-MAX_COMMAND_LOG:]
            self.store.save_conversation(pid, self._conversation_json(rt, agent))
            items = [{"object": s["object"], "elements": s["elements"]} for s in parse_selection_line(turns[k].context)]
            again = list(turns[k].attachments)  # the request's images and PDFs go with it again
            try:
                turn_id = self.start_turn(pid, new_text, items, blocks=again)
            except StoreError as exc:  # the picked faces are gone: run it without them
                if exc.status != 409 or not items:
                    raise
                turn_id = self.start_turn(pid, new_text, blocks=again)
        return {"turn": turn_id, "index": k, "discarded": last - k, "reverted": reverted}

    def _rewind_plan(self, rt: _Runtime, agent: Agent, turns: List[Any], k: int) -> Tuple[Optional[Dict[str, Any]], str]:
        """The version to restore before running request ``k`` again (None: none), and why going back is
        not possible ("" if it is)."""
        before = self._hist(rt).version_before_turn(self._convs(rt).active_id(), k)
        if before is not None:
            return before, ""

        def mutates(name: str) -> bool:
            tool = agent.registry.get(name)
            return bool(tool is not None and tool.mutates)

        if not changed_model(agent.messages, turns[k].pos, None, mutates):
            return None, ""
        return None, ("The model from before this request is no longer in the version history, so its changes "
                      "cannot be undone. Run it again on the model as it is now?")

    # ------------------------------------------------------------------
    # first run: template cards and recorded demos (web/templates.py, web/demos.py)
    # ------------------------------------------------------------------
    def welcome(self) -> Dict[str, Any]:
        """The welcome screen: template cards, and the demos with the project each was last played in."""
        played: Dict[str, str] = {}
        for p in sorted(self.store.list(), key=lambda p: p.created):
            if p.demo:
                played[p.demo] = p.id
        demos = []
        for demo in demo_files.list_demos(self.demo_dir):
            item = demo.public()
            item["project"] = played.get(demo.id)
            demos.append(item)
        tools = [t.name for t in self._tools()]
        return {"templates": templates_public(tools, self.load_settings().disabled_tools), "demos": demos}

    def _add_sample(self, pid: str, name: str) -> Dict[str, Any]:
        """Add a sample file that ships with OpenFillet to the project and its model."""
        try:
            path = demo_files.sample_path(name)
        except ValueError as exc:
            raise StoreError(str(exc), 404)
        with open(path, "rb") as fh:
            return self.upload(pid, name, fh, os.path.getsize(path))

    def start_template(self, template_id: Any, sample: Any = False) -> Dict[str, Any]:
        """A new project for a template card: {project, prompt, upload}. The page puts ``prompt`` in the
        message box; ``upload`` is the kind of file the user should add first ("" when none, or when the
        template's sample file was added because ``sample`` is true)."""
        try:
            t = find_template(str(template_id or ""))
        except KeyError:
            raise NotFound("no template %r" % str(template_id)[:80])
        p = self.store.create(t.title, t.summary, "")
        upload = t.upload
        if sample and t.sample:
            self._add_sample(p.id, t.sample)
            upload = ""
        return {"project": self.project(p.id), "prompt": t.prompt, "upload": upload}

    def start_demo(self, demo_id: Any) -> Dict[str, Any]:
        """Play a recorded demo in a new project: {project, turn}. The turn streams like a chat turn; its
        tool calls run for real, only the model's replies come from the recording, so no API key is needed."""
        demo = demo_files.find_demo(str(demo_id or ""), self.demo_dir)
        if demo is None:
            raise NotFound("no demo %r" % str(demo_id)[:80])
        p = self.store.create(_one_line(demo.project), clean_text(demo.summary, 2000), "")

        def mark(project: Project) -> None:
            project.demo = demo.id

        self.store.update(p.id, mark)
        for name in demo.samples:
            self._add_sample(p.id, name)
        rt = self._rt(p.id)
        with rt.lock:
            if rt.busy:
                raise _busy_error()
            agent = self._demo_agent(rt, demo)
            turn = rt.turn = Turn(demo.prompts[0])
        threading.Thread(target=self._run_demo, args=(rt, agent, turn, demo), name="openfillet-demo",
                         daemon=True).start()
        return {"project": self.project(p.id), "turn": turn.id}

    def _demo_agent(self, rt: _Runtime, demo: Any) -> Agent:
        """The project's agent with the demo's replaying provider. Every tool is offered as when it was
        recorded; the user's next turn gets their own model, tools and settings (_prepare_agent)."""
        from ..copilot import agent_settings

        settings = self.load_settings()
        registry = self.registry_factory(list(WEB_DISABLED_TOOLS))
        system = build_system_prompt(self.freecad_version(), settings.custom_instructions,
                                     DESKTOP_PROMPT if self.desktop else ENVIRONMENT_PROMPT)
        options = agent_settings(settings)
        options.max_steps = max(options.max_steps, len(demo.cassette.interactions) + 1)
        options.context_management = False  # a summary request would not be in the recording
        options.disabled_tools = ()
        ctx = self.in_project(rt, lambda: rt.ctx)
        agent = Agent(demo_files.demo_provider(demo, self.demo_pace), registry, ctx, system, options,
                      executor=_ProjectExecutor(self, rt), approver=self._approver(rt),
                      context_builder=lambda: self._context(rt))
        rt.agent = agent
        return agent

    def _run_demo(self, rt: _Runtime, agent: Agent, turn: Turn, demo: Any) -> None:
        """Like _run_turn, for each of the demo's prompts in turn."""
        status = "error"

        def forward(ev: AgentEvent) -> None:
            data = event_json(ev)
            if data is None or (data["kind"] == "usage" and demo.label == "scripted"):
                return  # a script's replies used no tokens: show no counts
            self._keep(rt, agent, ev, data)
            turn.emit(data)

        for prompt in demo.prompts:
            turn.text = prompt
            self._mark_turn(rt, agent, turn)  # each prompt is a request with its own version
            turn.emit({"kind": "user", "text": prompt, "turn": len(user_turns(agent.messages))})
            try:
                status = agent.run(prompt, on_event=forward, cancel=turn.cancel).status
            except Exception as exc:  # never let a turn die silently
                status = "error"
                message = "%s: %s" % (type(exc).__name__, exc)
                rt.notices.append(make_notice(agent.messages, "error", message))
                turn.emit({"kind": "error", "message": message})
                turn.emit({"kind": "turn_end", "status": "error", "error": str(exc)})
            try:
                self._persist(rt, turn)
            except Exception as exc:
                turn.emit({"kind": "error", "message": "Could not save the project: %s" % exc})
            if status != "done":
                break
        try:
            files = self.store.list_files(rt.pid)
        except Exception:
            files = []
        turn.emit({"kind": "done", "status": status, "files": files})
        turn.finish()


# ----------------------------------------------------------------------
# download names
# ----------------------------------------------------------------------

def default_format(project: Project) -> str:
    ext = os.path.splitext(project.primary_file)[1].lower()
    return _EXT_FORMAT.get(ext, "step")


def download_name(project: Project, fmt: str) -> str:
    """The changed file keeps the uploaded file's name (and its extension spelling, e.g. .stp)."""
    if project.primary_file:
        stem, ext = os.path.splitext(os.path.basename(project.primary_file))
        if _EXT_FORMAT.get(ext.lower()) == fmt:
            return stem + ext
    else:
        stem = _slug(project.name)
    return stem + _FORMAT_EXT[fmt]


def _slug(name: str) -> str:
    s = re.sub(r"[^\w\- ]+", "", name, flags=re.UNICODE).strip()
    s = re.sub(r"\s+", "-", s)
    return s[:80] or "model"


def clean_message(text: Any) -> str:
    text = str(text or "").strip()
    if not text:
        raise StoreError("the message is empty")
    if len(text) > MAX_MESSAGE_CHARS:
        raise StoreError("the message is too long (%d characters; the limit is %d)" % (len(text), MAX_MESSAGE_CHARS))
    return text


def _one_line(text: Any) -> str:
    return " ".join(clean_text(text, 200).split())[:120]


# ----------------------------------------------------------------------
# selection and camera from the browser
# ----------------------------------------------------------------------

SELECTION_PREFIX = "User selection: "


def clean_selection(raw: Any) -> List[Dict[str, Any]]:
    """Check the shape of a selection sent by the browser; merges repeated objects and elements."""
    if raw is None or raw == []:
        return []
    if not isinstance(raw, list):
        raise StoreError("selection must be a list of {object, elements}")
    merged: Dict[str, List[str]] = {}
    total = 0
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("object"), str) or not item["object"].strip():
            raise StoreError("each selected item needs an object name")
        name = item["object"].strip()
        if len(name) > 200:
            raise StoreError("object name too long")
        elements = item.get("elements") or []
        if not isinstance(elements, list) or not all(isinstance(e, str) for e in elements):
            raise StoreError("elements must be a list of names like Face3 or Edge7")
        bucket = merged.setdefault(name, [])
        for e in elements:
            e = e.strip()
            if not _ELEMENT.match(e):
                raise StoreError("%r is not a face, edge or vertex name (use names like Face3, Edge7, Vertex2)" % e)
            if e not in bucket:
                bucket.append(e)
                total += 1
    if len(merged) > MAX_SELECTED_OBJECTS or total > MAX_SELECTED_ELEMENTS:
        raise StoreError("the selection is too large (at most %d objects and %d faces or edges)"
                         % (MAX_SELECTED_OBJECTS, MAX_SELECTED_ELEMENTS))
    return [{"object": k, "elements": v} for k, v in merged.items()]


def _vector(value: Any, what: str) -> List[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise StoreError("camera %s must be [x, y, z]" % what)
    out = []
    for v in value:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise StoreError("camera %s must hold finite numbers" % what)
        out.append(float(v))
    return out


def clean_camera(raw: Any) -> Optional[Dict[str, Any]]:
    """The viewer's camera as {direction, up, center, height} (see tools/view_tools.py)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise StoreError("camera must be an object")
    direction = _vector(raw.get("direction"), "direction")
    up = _vector(raw.get("up"), "up")
    if sum(c * c for c in direction) < 1e-12 or sum(c * c for c in up) < 1e-12:
        raise StoreError("camera direction and up must not be zero")
    cam: Dict[str, Any] = {"direction": direction, "up": up, "center": None, "height": 0.0}
    if raw.get("center") is not None:
        cam["center"] = _vector(raw.get("center"), "center")
    height = raw.get("height")
    if height is not None:
        if isinstance(height, bool) or not isinstance(height, (int, float)) or not math.isfinite(height) or height < 0:
            raise StoreError("camera height must be a positive number")
        cam["height"] = float(height)
    return cam


def format_selection(selection: List[Dict[str, Any]]) -> str:
    """The selection as text, like 'Pad "Bracket": Edge3, Edge5; Box' (name, label if it differs, elements)."""
    parts = []
    for item in selection:
        name = item["object"]
        label = item.get("label")
        if label and label != name:
            name += ' "%s"' % clean(label).replace('"', "'")
        elements = item.get("elements") or []
        parts.append(name + (": " + ", ".join(elements) if elements else ""))
    return "; ".join(parts)


_SELECTED = re.compile(r'^(?P<object>[^\s":;]+)(?: "(?P<label>[^"]*)")?(?:: (?P<elements>.*))?$')


def parse_selection_line(context: str) -> List[Dict[str, Any]]:
    """The selection in a saved <freecad_context> block (for showing it in the transcript)."""
    for line in context.splitlines():
        if line.startswith(SELECTION_PREFIX):
            out = []
            for part in line[len(SELECTION_PREFIX):].split("; "):
                m = _SELECTED.match(part.strip())
                if m:
                    elements = [e for e in (m.group("elements") or "").split(", ") if e]
                    out.append({"object": m.group("object"), "label": m.group("label") or m.group("object"),
                                "elements": elements})
            return out
    return []
