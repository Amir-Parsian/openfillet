"""The MCP protocol for the CAD tool registry, the stdio transport and ``openfillet mcp``.

:class:`McpServer` turns JSON-RPC 2.0 messages into registry calls. It knows nothing about
transports: :func:`serve_stdio` feeds it newline-delimited messages (the MCP stdio transport) and
:mod:`openfillet.mcp.http` serves it over Streamable HTTP. Tool calls go through
``ToolRegistry.execute``, so MCP clients get the same argument validation and coercion, undo
transactions, rollback of invalid features and error messages as the built-in agent.

The server is *dual-era*:

* modern clients (protocol ``2026-07-28``) send no handshake. Every request carries its protocol
  version and client capabilities in ``params._meta``; ``server/discover`` lists what the server
  supports;
* legacy clients (``2024-11-05`` to ``2025-11-25``) open with ``initialize``, which negotiates the
  version: the client's if supported, otherwise the newest legacy version.

Nothing is kept per connection, so one server object can serve both kinds of clients at once.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import traceback
from typing import Any, Callable, Dict, List, Optional

from .. import __version__
from ..llm.types import ImageBlock, TextBlock, ToolCall
from ..tools.registry import Tool, ToolContext, ToolRegistry

MODERN_VERSIONS = ("2026-07-28",)
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SUPPORTED_VERSIONS = MODERN_VERSIONS + LEGACY_VERSIONS

META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
LEGACY_RESOURCE_NOT_FOUND = -32002  # 2025-11-25 and earlier; -32602 since 2026-07-28
HEADER_MISMATCH = -32020
UNSUPPORTED_PROTOCOL_VERSION = -32022

CONTEXT_URI = "freecad://context"
PROMPT_NAME = "openfillet"
LIST_TTL_MS = 5 * 60 * 1000  # tool, resource and prompt lists never change while the server runs
# Results that carry ttlMs and cacheScope (CacheableResult) for modern requests, and their ttlMs
CACHEABLE = {"server/discover": LIST_TTL_MS, "tools/list": LIST_TTL_MS, "resources/list": LIST_TTL_MS,
             "resources/templates/list": LIST_TTL_MS, "prompts/list": LIST_TTL_MS, "resources/read": 0}
WEBSITE = "https://github.com/Amir-Parsian/openfillet"

# Tools without ``mutates`` (no undo transaction) that still change the document or the view. Tools with
# an ``overwrite`` parameter (export_file, export_2d, export_drawing, ...) write files: see writes_files().
# recompute rebuilds every touched feature, so shapes can change (outside an undo step). shop_rates writes the
# project's shop-rates.json, merging what it is given (it replaces nothing it is not asked to);
# cnc_machine does the same with cnc-machines.json.
# analyze_assembly_stress leaves the model alone, but its run is kept in the document as a simulation study
# (tools/studies.py), like the runs of the other analyses. set_environment keeps the environment with the
# document, design_requirements the requirements.
CHANGES_STATE = frozenset({"manage_document", "set_appearance", "set_view", "undo", "recompute", "shop_rates", "cnc_machine",
                           "analyze_assembly_stress", "set_environment", "design_requirements"})
# Tools that can destroy work: deleting objects, arbitrary code, and saving over files (manage_document
# save_as). File writers with an ``overwrite`` parameter count too: they replace files when it is true, and
# run_variants replaces the files of a variant when it runs again.
DESTRUCTIVE = frozenset({"delete_objects", "run_python", "manage_document", "run_variants",
                         "simulation_studies",  # its delete action drops a stored study
                         "design_requirements"})  # its remove action drops a requirement
# Tools that run a program outside FreeCAD (an installed slicer; Gmsh and CalculiX for the analyses and
# optimize_topology; OpenFOAM for analyze_flow), beyond the document and local files.
RUNS_PROGRAMS = frozenset({"slice_for_print", "analyze_stress", "analyze_vibration", "analyze_heat",
                           "analyze_assembly_stress", "optimize_topology", "analyze_flow",
                           "simulation_studies",  # reruns the analyses
                           "check_requirements", "improve_design"})
_TITLE_WORDS = {"api": "API", "python": "Python", "gdt": "GD&T"}


class RpcError(Exception):
    """A JSON-RPC error response."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class DirectExecutor:
    """Runs calls in the calling thread (the headless server is single-threaded)."""

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return fn(*args, **kwargs)


def error_response(rid: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": err}


def dumps(message: Any) -> str:
    """One protocol message as a single line (json.dumps escapes newlines and non-ASCII)."""
    return json.dumps(message, separators=(",", ":"), default=str)


def tool_title(name: str) -> str:
    words = [_TITLE_WORDS.get(w, w) for w in name.split("_")]
    return " ".join(words)[:1].upper() + " ".join(words)[1:]


def writes_files(tool: Tool) -> bool:
    """Export tools (and any future ones) take ``overwrite`` to replace an existing file."""
    return "overwrite" in (tool.parameters.get("properties") or {})


def view_available(ctx: ToolContext) -> bool:
    """Whether tools that need a 3D view can run (the registry's and the agent's rule)."""
    return bool(getattr(ctx, "view_available", ctx.gui_available))


def content_block(block: Any) -> Dict[str, Any]:
    if isinstance(block, ImageBlock):
        return {"type": "image", "data": block.data, "mimeType": block.media_type}
    if isinstance(block, TextBlock):
        return {"type": "text", "text": block.text}
    return {"type": "text", "text": str(block)}


class McpServer:
    """MCP over a :class:`ToolRegistry`: tools, the ``freecad://context`` resource and a prompt.

    ``executor.call(fn, *args)`` runs every FreeCAD interaction (tool calls and the context builder):
    directly in the headless server, on the Qt main thread when the FreeCAD GUI serves clients.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        ctx: ToolContext,
        executor: Any = None,
        allow_risky: bool = False,
        context_builder: Optional[Callable[[], str]] = None,
        prompt_builder: Optional[Callable[[], str]] = None,
        instructions: str = "",
        risky_hint: str = "start the server with --allow-python to offer it",
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.registry = registry
        self.ctx = ctx
        self.executor = executor or DirectExecutor()
        self.allow_risky = allow_risky
        self.context_builder = context_builder
        self.prompt_builder = prompt_builder
        self.instructions = instructions
        self.risky_hint = risky_hint
        self.log = log or _stderr_log
        self.server_info = {"name": "openfillet", "title": "OpenFillet", "version": __version__,
                            "websiteUrl": WEBSITE}
        self._methods: Dict[str, Callable[[Dict[str, Any], bool], Dict[str, Any]]] = {
            "initialize": self._initialize,
            "server/discover": self._discover,
            "ping": lambda params, modern: {},
            "tools/list": self._tools_list,
            "tools/call": self._tools_call,
            "resources/list": self._resources_list,
            "resources/templates/list": lambda params, modern: {"resourceTemplates": []},
            "resources/read": self._resources_read,
            "prompts/list": self._prompts_list,
            "prompts/get": self._prompts_get,
        }

    # ------------------------------------------------------------------
    # what the server offers
    # ------------------------------------------------------------------
    def tools(self) -> List[Tool]:
        """The tools clients see: the agent's set for this context, minus risky ones unless allowed."""
        out = []
        for spec in self.registry.specs(gui_available=view_available(self.ctx)):
            tool = self.registry.get(spec.name)
            if tool is not None and (self.allow_risky or not tool.risky):
                out.append(tool)
        return out

    def capabilities(self) -> Dict[str, Any]:
        caps: Dict[str, Any] = {"tools": {}}
        if self.context_builder is not None:
            caps["resources"] = {}
        if self.prompt_builder is not None:
            caps["prompts"] = {}
        return caps

    @staticmethod
    def tool_entry(tool: Tool) -> Dict[str, Any]:
        read_only = not tool.mutates and tool.name not in CHANGES_STATE and not writes_files(tool)
        annotations: Dict[str, Any] = {"title": tool_title(tool.name), "readOnlyHint": read_only}
        if not read_only:
            annotations["destructiveHint"] = tool.risky or tool.name in DESTRUCTIVE or writes_files(tool)
        annotations["openWorldHint"] = tool.risky or tool.name in RUNS_PROGRAMS  # others: document, local files
        return {
            "name": tool.name,
            "title": annotations["title"],
            "description": tool.spec().description,  # as the agent sends it (without docstring indentation)
            "inputSchema": tool.parameters,
            "annotations": annotations,
        }

    # ------------------------------------------------------------------
    # messages
    # ------------------------------------------------------------------
    def handle_line(self, raw: Any) -> Optional[str]:
        """One line of the stdio transport in, the reply line (without newline) or None out."""
        try:
            text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        except UnicodeDecodeError:
            return dumps(error_response(None, PARSE_ERROR, "Parse error: the message is not UTF-8"))
        if not text.strip():
            return None
        try:
            message = json.loads(text)
        except ValueError as exc:
            return dumps(error_response(None, PARSE_ERROR, "Parse error: %s" % exc))
        reply = self.handle(message)
        return None if reply is None else dumps(reply)

    def handle(self, message: Any) -> Any:
        """A parsed JSON-RPC message (or batch) in, the response (or None for notifications) out."""
        if isinstance(message, list):  # batches exist in protocol 2025-03-26 only
            if not message:
                return error_response(None, INVALID_REQUEST, "Invalid Request: empty batch")
            replies = [self._handle_one(m) for m in message]
            return [r for r in replies if r is not None] or None
        return self._handle_one(message)

    def _handle_one(self, msg: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return error_response(None, INVALID_REQUEST, "Invalid Request: expected a JSON-RPC 2.0 object")
        method = msg.get("method")
        if "id" not in msg:
            if isinstance(method, str):
                return None  # notification (initialized, cancelled, ...): nothing to do or answer
            return error_response(None, INVALID_REQUEST, "Invalid Request: no method")
        rid = msg["id"]
        if not isinstance(method, str):
            if "result" in msg or "error" in msg:
                return None  # a response, but this server never sends requests
            return error_response(_safe_id(rid), INVALID_REQUEST, "Invalid Request: no method")
        if rid is None or isinstance(rid, bool) or not isinstance(rid, (str, int, float)):
            return error_response(None, INVALID_REQUEST, "Invalid Request: the id must be a string or a number")
        params = msg.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return error_response(rid, INVALID_PARAMS, "Invalid params: params must be an object")
        try:
            modern = self.check_meta(method, params)
            handler = self._methods.get(method)
            if handler is None:
                raise RpcError(METHOD_NOT_FOUND, "Method not found: %s" % method)
            result = handler(params, modern)
        except RpcError as exc:
            return error_response(rid, exc.code, exc.message, exc.data)
        except Exception as exc:  # a bug, not a tool failure (those become isError results)
            self.log("error in %s: %s" % (method, traceback.format_exc()))
            return error_response(rid, INTERNAL_ERROR, "Internal error: %s: %s" % (type(exc).__name__, exc))
        if modern or method == "server/discover":
            # Fields of the 2026-07-28 result shapes. Legacy clients get the shapes they know: the official
            # SDK validates some results strictly (an empty ping result must be exactly {}).
            result["resultType"] = "complete"
            if method in CACHEABLE:
                result["ttlMs"] = CACHEABLE[method]
                result["cacheScope"] = "private"
            result["_meta"] = {META_SERVER_INFO: self.server_info}
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    def check_meta(self, method: str, params: Dict[str, Any]) -> bool:
        """Validate a request's per-request metadata. Returns True for a modern (stateless) request."""
        meta = params.get("_meta")
        version = meta.get(META_VERSION) if isinstance(meta, dict) else None
        if version is None:
            return False  # legacy: the version was settled by initialize
        if not isinstance(version, str):
            raise RpcError(INVALID_PARAMS, "Invalid params: %s must be a string" % META_VERSION)
        if version not in SUPPORTED_VERSIONS and method != "server/discover":
            raise RpcError(UNSUPPORTED_PROTOCOL_VERSION, "Unsupported protocol version",
                           {"supported": list(SUPPORTED_VERSIONS), "requested": version})
        if version in LEGACY_VERSIONS:
            return False
        if not isinstance(meta.get(META_CLIENT_CAPABILITIES), dict):
            raise RpcError(INVALID_PARAMS, "Invalid params: _meta needs %s" % META_CLIENT_CAPABILITIES)
        return True

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def _initialize(self, params: Dict[str, Any], modern: bool) -> Dict[str, Any]:
        requested = params.get("protocolVersion")
        version = requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0]
        client = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
        self.log("client %s %s (protocol %s)" % (client.get("name", "?"), client.get("version", ""), version))
        result: Dict[str, Any] = {
            "protocolVersion": version,
            "capabilities": self.capabilities(),
            "serverInfo": self.server_info,
        }
        if self.instructions:
            result["instructions"] = self.instructions
        return result

    def _discover(self, params: Dict[str, Any], modern: bool) -> Dict[str, Any]:
        # the versions a client can name in _meta; legacy versions need the initialize handshake instead
        result: Dict[str, Any] = {"supportedVersions": list(MODERN_VERSIONS), "capabilities": self.capabilities()}
        if self.instructions:
            result["instructions"] = self.instructions
        return result

    # ------------------------------------------------------------------
    # tools
    # ------------------------------------------------------------------
    def _tools_list(self, params: Dict[str, Any], modern: bool) -> Dict[str, Any]:
        return {"tools": [self.tool_entry(t) for t in self.tools()]}

    def _tools_call(self, params: Dict[str, Any], modern: bool) -> Dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise RpcError(INVALID_PARAMS, "Invalid params: tools/call needs the tool's name")
        if name not in {t.name for t in self.tools()}:
            raise RpcError(INVALID_PARAMS, "Unknown tool: %s%s" % (name, self._hidden_reason(name)))
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise RpcError(INVALID_PARAMS, "Invalid params: arguments must be an object")
        result = self.executor.call(self.registry.execute, ToolCall("mcp", name, arguments), self.ctx)
        return {"content": [content_block(b) for b in result.content], "isError": bool(result.is_error)}

    def _hidden_reason(self, name: str) -> str:
        tool = self.registry.get(name)
        if tool is None:
            return ""
        if tool.requires_gui and not view_available(self.ctx):
            return " (it needs the FreeCAD GUI's 3D view; use 'openfillet mcp --connect' to drive a running FreeCAD)"
        if tool.risky and not self.allow_risky:
            return " (it is turned off: %s)" % self.risky_hint
        return ""

    # ------------------------------------------------------------------
    # resources and prompts
    # ------------------------------------------------------------------
    def _resources_list(self, params: Dict[str, Any], modern: bool) -> Dict[str, Any]:
        resources = []
        if self.context_builder is not None:
            resources.append({
                "uri": CONTEXT_URI,
                "name": "freecad_context",
                "title": "FreeCAD document context",
                "description": "The active document's objects with types and sizes, other open documents, "
                               "the active body and the user's selection. Read it before changing the model.",
                "mimeType": "text/plain",
            })
        return {"resources": resources}

    def _resources_read(self, params: Dict[str, Any], modern: bool) -> Dict[str, Any]:
        uri = params.get("uri")
        if uri != CONTEXT_URI or self.context_builder is None:
            raise RpcError(INVALID_PARAMS if modern else LEGACY_RESOURCE_NOT_FOUND, "Resource not found", {"uri": uri})
        text = self.executor.call(self.context_builder)
        return {"contents": [{"uri": CONTEXT_URI, "mimeType": "text/plain", "text": text}]}

    def _prompts_list(self, params: Dict[str, Any], modern: bool) -> Dict[str, Any]:
        prompts = []
        if self.prompt_builder is not None:
            prompts.append({
                "name": PROMPT_NAME,
                "title": "OpenFillet",
                "description": "OpenFillet's guidance for modelling in FreeCAD: conventions, Part vs PartDesign, "
                               "and how to work in small verified steps.",
            })
        return {"prompts": prompts}

    def _prompts_get(self, params: Dict[str, Any], modern: bool) -> Dict[str, Any]:
        if params.get("name") != PROMPT_NAME or self.prompt_builder is None:
            raise RpcError(INVALID_PARAMS, "Unknown prompt: %s" % params.get("name"))
        text = self.executor.call(self.prompt_builder)
        return {
            "description": "OpenFillet's modelling guidance",
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        }


def _safe_id(rid: Any) -> Any:
    return rid if isinstance(rid, (str, int, float)) and not isinstance(rid, bool) else None


def _stderr_log(text: str) -> None:
    try:
        sys.stderr.write("openfillet mcp: %s\n" % text.rstrip())
        sys.stderr.flush()
    except Exception:  # pragma: no cover - stderr closed
        pass


# ----------------------------------------------------------------------
# guidance for clients
# ----------------------------------------------------------------------

def server_instructions(freecad_version: str = "", gui: bool = False, root: Optional[str] = None) -> str:
    """Short guidance sent to clients with ``initialize`` / ``server/discover``.

    Clients that defer tool definitions (tool search) show the model these instructions before any tool,
    so the first sentence says when to use the server, in the words a request would use."""
    where = "the user's open FreeCAD window" if gui else "a headless FreeCAD without a 3D view"
    text = (
        "OpenFillet: CAD tools for FreeCAD. Use them when the user wants to design, change, inspect, analyse or export "
        "a mechanical part, 3D model or assembly: parametric solids from sketches, holes and threads, standard "
        "parts (screws, bearings, gears), sheet metal and flat patterns, 2D engineering drawings (PDF, SVG, "
        "DXF), STEP, STL and 3MF files, mesh repair, 3D printing, CNC toolpaths, engineering analyses (stress, "
        "vibration and heat transfer by FEM, air or water flow by CFD, the motion of an assembly, topology "
        "optimisation), mass and cost estimates, rendered pictures. "
        "These tools model in FreeCAD%s, in %s. They act on the active document; units are millimetres and "
        "degrees. Read the freecad://context resource (or call get_document_info) to see the document and "
        "selection before you change it. Every modifying call is one undo step and is rolled back if it fails "
        "or leaves invalid features, so read errors and retry with other parameters. Face and edge names "
        "change after every change: look them up with get_topology right before you use them. Check results "
        "with measure and check_geometry. The openfillet prompt has the full modelling guidance."
        % (" " + freecad_version if freecad_version else "", where)
    )
    if root:
        text += " File tools take paths relative to %s and cannot leave that folder." % root
    return text


def copilot_prompt(freecad_version: str = "", custom_instructions: str = "", gui: bool = False,
                   root: Optional[str] = None) -> str:
    """The copilot's system prompt, adapted to MCP clients (served as the ``openfillet`` prompt)."""
    from ..agent.prompts import build_system_prompt

    env = ("# MCP\nYou reach FreeCAD through the OpenFillet MCP server, so no <freecad_context> block is "
           "attached to the user's messages: read the freecad://context resource or call get_document_info to "
           "see the document and the selection.")
    if not gui:
        env += " FreeCAD runs headless here, so there is no 3D view to capture."
    if root:
        env += " File tools take paths relative to %s and cannot leave that folder." % root
    return build_system_prompt(freecad_version, custom_instructions, environment=env)


# ----------------------------------------------------------------------
# stdio transport
# ----------------------------------------------------------------------

def claim_stdout() -> Any:
    """Reserve the process's stdout for protocol messages and return a binary stream for them.

    FreeCAD prints to stdout when it is imported and while it works (``freecadcmd`` sends its console
    there, C++ code writes to it directly), and a single stray line breaks the client. So the real
    stdout file descriptor is duplicated for protocol output, and descriptor 1 - and with it
    ``print``, ``sys.stdout`` and FreeCAD's console - is pointed at stderr. Call this before
    importing FreeCAD.
    """
    try:
        sys.stdout.flush()
    except Exception:
        pass
    try:
        fd = os.dup(1)
        os.dup2(2, 1)
    except (OSError, ValueError):  # no usable descriptors (e.g. pythonw): redirect at the Python level only
        out = sys.stdout.buffer
        sys.stdout = sys.stderr
        return out
    if os.name == "nt":  # pragma: no cover - Windows
        import msvcrt

        msvcrt.setmode(fd, os.O_BINARY)
    sys.stdout = sys.stderr
    return os.fdopen(fd, "wb")


def serve_stdio(server: McpServer, instream: Any, outstream: Any) -> None:
    """Answer newline-delimited JSON-RPC messages from ``instream`` (binary) until it closes."""
    while True:
        raw = instream.readline()
        if not raw:
            return
        reply = server.handle_line(raw)
        if reply is not None:
            outstream.write(reply.encode("utf-8") + b"\n")
            outstream.flush()


class Terminated(BaseException):
    """Raised by the SIGTERM handler. A BaseException, so tools do not report it as their own error."""


def _raise_terminated(signum: int, frame: Any) -> None:
    raise Terminated()


def run_headless(
    instream: Any,
    outstream: Any,
    open_path: Optional[str] = None,
    save_path: Optional[str] = None,
    root: Optional[str] = None,
    allow_python: bool = False,
    disabled: Any = (),
    custom_instructions: str = "",
) -> int:
    """``openfillet mcp``: serve the tools over stdio with FreeCAD running in this process (no GUI)."""
    import FreeCAD  # type: ignore

    from ..agent.context import document_context, freecad_version
    from ..tools import build_registry
    from ..tools.fc import FreeCADContext

    if open_path:
        doc = FreeCAD.openDocument(open_path)
    else:
        doc = FreeCAD.ActiveDocument or FreeCAD.newDocument("Copilot")
    FreeCADContext.ensure_undo(doc)
    ctx = FreeCADContext(gui=False)
    ctx.file_root = root
    version = freecad_version(FreeCAD)
    server = McpServer(
        build_registry(disabled),
        ctx,
        allow_risky=allow_python,
        context_builder=lambda: document_context(ctx),
        prompt_builder=lambda: copilot_prompt(version, custom_instructions, gui=False, root=root),
        instructions=server_instructions(version, gui=False, root=root),
    )
    server.log("OpenFillet %s, FreeCAD %s (headless): %d tools, document %s. Reading requests from stdin."
               % (__version__, version or "?", len(server.tools()), doc.FileName or doc.Name))
    try:
        signal.signal(signal.SIGTERM, _raise_terminated)  # clients escalate to SIGTERM; still save the model
    except (ValueError, OSError, AttributeError):  # pragma: no cover - not the main thread / platform
        pass
    status = 0
    try:
        serve_stdio(server, instream, outstream)
    except (KeyboardInterrupt, Terminated):
        server.log("stopped")
    finally:
        if save_path:
            status = _save(server, FreeCAD, save_path)
    return status


def _save(server: McpServer, App: Any, path: str) -> int:
    doc = App.ActiveDocument
    if doc is None:
        server.log("no open document to save")
        return 1
    try:
        doc.saveAs(path)
    except Exception as exc:
        server.log("could not save %s: %s" % (path, exc))
        return 1
    server.log("saved %s" % doc.FileName)
    return 0
