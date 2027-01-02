"""HTTP server for the web app (standard library only).

JSON API (all paths under ``/api``)::

    GET    /info                              version, FreeCAD version, upload and download formats; as the
                                           desktop app's engine also ``control``, the app's own address
                                           for when the engine hangs (desktop/engine.py EngineControl)
    GET    /profiles                          model profiles (never API keys)
    GET    /settings                          model profiles and behaviour for the Settings dialog (never API keys)
    PUT    /settings                          save them; a profile without api_key keeps its saved key
    POST   /settings/models                   {profile} -> {models}: what the profile's endpoint offers
    POST   /settings/test                     {profile} -> {ok, reply | error}: one short request to the model
    POST   /quit                              stop the app (only as the desktop app's engine)
    GET    /presence                          an event stream each open page holds (desktop app's engine)
    POST   /bye                               a page is being closed; without pages left the app stops
    GET    /projects                          list projects
    POST   /projects                          {name, description?, profile?} -> project
    GET    /projects/<id>                     project with files and transcript
    PATCH  /projects/<id>                     {name?, description?, profile?}
    DELETE /projects/<id>
    POST   /projects/<id>/files?name=F[&import=0]   upload (raw request body); adds it to the model
    GET    /projects/<id>/files/<path>        download a project file
    DELETE /projects/<id>/files/<path>
    POST   /projects/<id>/import?name=F       add a project file to the model
    GET    /projects/<id>/model?format=step   download the current model (step, stl, fcstd, ...);
                                           X-Omitted-Meshes lists meshes a CAD format cannot hold
    GET    /projects/<id>/mesh                the model as triangles for the 3D viewer (JSON, see
                                           openfillet/scene/model.py); ETag / If-None-Match, gzip
    GET    /projects/<id>/tree                the design tree: objects nested as in FreeCAD's model tree
                                           (openfillet/scene/tree.py); ETag / If-None-Match
    GET    /projects/<id>/properties?object=Pad[&element=Face3]
                                           what the Properties panel shows for an object or one of its
                                           faces and edges (openfillet/scene/properties.py)
    GET    /projects/<id>/results             the last stress or modal analysis (analyze_stress) coloured
                                           on its part for the 3D view: {result: null | {object, title,
                                           unit, lo, hi, peak, positions, indices, values, ...}}; ETag
    GET    /projects/<id>/simulation          the last dynamics run (simulate_dynamics) to play in the 3D
                                           view and chart: {simulation: null | {assembly, duration_s,
                                           motion, chart, events, ...}} (openfillet/tools/
                                           simulation_view.py); ETag / If-None-Match, gzip
    GET    /projects/<id>/simulation.csv      every sample of that run as a CSV file
    GET    /projects/<id>/studies             the saved simulation studies: {studies: [{id, name, tool,
                                           summary, numbers, age, stale, view?}]} (tools/studies.py)
    GET    /projects/<id>/physics             the model as rigid bodies for the 3D view's hands-on mode:
                                           {floor, gravity, bodies, joints, notes}
                                           (openfillet/dynamics/handson.py)
    POST   /projects/<id>/attachments?name=F  an image (PNG, JPEG, WebP, GIF) or PDF for the next chat
                                           message (raw request body) -> {id, media_type, name, size, ...}
    GET    /projects/<id>/attachments/<aid>   an attachment of the conversation (thumbnails)
    POST   /projects/<id>/chat                {message, selection?, camera?, attachments?: [aid]} -> {turn}
    POST   /projects/<id>/command             {tool, args} -> {tool, changed, result}: a toolbar command
                                           (fillet, measure, ...; service.COMMAND_TOOLS) run directly
    POST   /projects/<id>/sketch              {action, session, rev, ...}: the sketch editor (sketches.py)
    POST   /projects/<id>/preview             {tool, args} -> {tool, result, scene, moved, hidden}: what such a
                                           command would do; the model is not changed (scene/direct.py)
    GET    /projects/<id>/placement?object=Box
                                           whether the object can be dragged, or what else places it
    GET    /projects/<id>/joints              the assemblies' parts and joints, for the 3D view
    GET    /projects/<id>/events?turn=T       Server-Sent Events of a turn (replayable)
    POST   /projects/<id>/stop | undo | redo | reset
                                           undo / redo step the model back / forward one version;
                                           reset archives the conversation and opens an empty one
    GET    /projects/<id>/history             the model's versions, newest first (web/history.py)
    POST   /projects/<id>/history/<v>/restore make version v the model again (as a new version)
    GET    /projects/<id>/history/<v>/model   download version v (FreeCAD file)
    GET    /projects/<id>/history/<v>/thumbnail   a PNG of version v
    GET    /projects/<id>/conversations       the open and the archived conversations (web/conversations.py)
    POST   /projects/<id>/conversations/<c>/open   continue conversation c (the model does not change)
    PATCH  /projects/<id>/conversations/<c>   {title}
    DELETE /projects/<id>/conversations/<c>
    POST   /projects/<id>/compact             compact the conversation for the model -> {turn}
    POST   /projects/<id>/approve             {id, decision: run | always | deny}
    POST   /projects/<id>/retry               {force?} run the last request again -> {turn} or {confirm}
    POST   /projects/<id>/edit                {turn, message, force?} run request <turn> again with a new
                                           message, dropping what came after it -> {turn} or {confirm}
    GET    /projects/<id>/images/<name>       a screenshot or other image of the conversation
    GET    /welcome                           template cards and recorded demos for the welcome screen
    POST   /welcome/template                  {template, sample?} -> {project, prompt, upload}: a project
                                           for a template card (sample: start with its sample file)
    POST   /welcome/demo                      {demo} -> {project, turn}: play a recorded demo in a new
                                           project (real tools and FreeCAD, recorded replies, no API key)

Requests that change something must carry the ``X-OpenFillet`` header. Browsers
only send custom headers from pages on the same origin, so other web sites
cannot drive the copilot through the user's browser. A request whose ``Origin``
is not this server's own is refused, and so are API requests a browser marks as
coming from another site (``Sec-Fetch-Site``). The ``Host`` header is checked
too (against DNS rebinding) when the server listens on a loopback address.

With a session token (``serve`` always makes one, the desktop app too), every
request must carry the token in a cookie. ``GET /login?token=...`` sets the
cookie; the app opens that address through a private file, so the token never
shows in a process list. Browsers that cannot read that file (the snap and
Flatpak browsers of Linux distributions cannot read hidden folders) are given
``GET /login?ticket=...`` instead: a code made from the token that works once
and only for a few minutes (:func:`login_ticket`).
"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import html
import json
import mimetypes
import os
import pathlib
import re
import secrets
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from .. import ICON_PATH, __version__
from ..httpd import QuickHTTPServer, let_the_client_finish
from .conversation import IMAGE_TYPES
from .attachments import MAX_UPLOAD as ATTACHMENT_MAX_UPLOAD
from .store import StoreError

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CSRF_HEADER = "X-OpenFillet"
MAX_JSON_BYTES = 1024 * 1024
DEFAULT_MAX_UPLOAD = 512 * 1024 * 1024
LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}

_PID = r"(?P<pid>[0-9a-f]{12})"
ROUTES: List[Tuple[str, "re.Pattern[str]", str]] = [
    (method, re.compile("^%s$" % pattern), name)
    for method, pattern, name in (
        ("GET", r"/", "index"),
        ("GET", r"/favicon\.svg", "favicon"),
        ("GET", r"/static/(?P<path>[\w.\-]+)", "static"),
        ("GET", r"/api/info", "info"),
        ("GET", r"/login", "login"),
        ("GET", r"/api/profiles", "profiles"),
        ("GET", r"/api/features", "features"),
        ("GET", r"/api/settings", "get_settings"),
        ("PUT", r"/api/settings", "put_settings"),
        ("POST", r"/api/settings/models", "settings_models"),
        ("POST", r"/api/settings/test", "settings_test"),
        ("GET", r"/api/consent", "consent"),
        ("POST", r"/api/consent", "consent_grant"),
        ("POST", r"/api/consent/revoke", "consent_revoke"),
        ("POST", r"/api/quit", "quit"),
        ("GET", r"/api/presence", "presence"),
        ("POST", r"/api/bye", "bye"),
        ("GET", r"/api/projects", "list_projects"),
        ("POST", r"/api/projects", "create_project"),
        ("GET", r"/api/projects/%s" % _PID, "get_project"),
        ("PATCH", r"/api/projects/%s" % _PID, "update_project"),
        ("DELETE", r"/api/projects/%s" % _PID, "delete_project"),
        ("POST", r"/api/projects/import", "import_project"),
        ("GET", r"/api/projects/%s/archive" % _PID, "export_project"),
        ("POST", r"/api/projects/%s/files" % _PID, "upload"),
        ("GET", r"/api/projects/%s/files/(?P<path>.+)" % _PID, "download_file"),
        ("DELETE", r"/api/projects/%s/files/(?P<path>.+)" % _PID, "delete_file"),
        ("POST", r"/api/projects/%s/import" % _PID, "import_file"),
        ("GET", r"/api/projects/%s/model" % _PID, "download_model"),
        ("GET", r"/api/projects/%s/mesh" % _PID, "mesh"),
        ("GET", r"/api/projects/%s/tree" % _PID, "tree"),
        ("GET", r"/api/projects/%s/properties" % _PID, "properties"),
        ("GET", r"/api/projects/%s/results" % _PID, "results"),
        ("GET", r"/api/projects/%s/simulation" % _PID, "simulation"),
        ("GET", r"/api/projects/%s/simulation\.csv" % _PID, "simulation_csv"),
        ("GET", r"/api/projects/%s/studies" % _PID, "studies"),
        ("GET", r"/api/projects/%s/physics" % _PID, "physics"),
        ("POST", r"/api/projects/%s/attachments" % _PID, "attach"),
        ("GET", r"/api/projects/%s/attachments/(?P<aid>[0-9a-f]{24})" % _PID, "attachment"),
        ("POST", r"/api/projects/%s/chat" % _PID, "chat"),
        ("POST", r"/api/projects/%s/command" % _PID, "command"),
        ("POST", r"/api/projects/%s/sketch" % _PID, "sketch"),
        ("POST", r"/api/projects/%s/preview" % _PID, "preview"),
        ("GET", r"/api/projects/%s/placement" % _PID, "placement"),
        ("GET", r"/api/projects/%s/joints" % _PID, "joints"),
        ("GET", r"/api/projects/%s/events" % _PID, "events"),
        ("POST", r"/api/projects/%s/stop" % _PID, "stop"),
        ("GET", r"/api/projects/%s/progress" % _PID, "progress"),
        ("POST", r"/api/projects/%s/undo" % _PID, "undo"),
        ("POST", r"/api/projects/%s/redo" % _PID, "redo"),
        ("GET", r"/api/projects/%s/history" % _PID, "history"),
        ("POST", r"/api/projects/%s/history/(?P<vid>[0-9]{1,9})/restore" % _PID, "restore_version"),
        ("GET", r"/api/projects/%s/history/(?P<vid>[0-9]{1,9})/model" % _PID, "version_model"),
        ("GET", r"/api/projects/%s/history/(?P<vid>[0-9]{1,9})/thumbnail" % _PID, "version_thumbnail"),
        ("GET", r"/api/projects/%s/conversations" % _PID, "conversations"),
        ("POST", r"/api/projects/%s/conversations/(?P<cid>[0-9a-f]{10})/open" % _PID, "open_conversation"),
        ("PATCH", r"/api/projects/%s/conversations/(?P<cid>[0-9a-f]{10})" % _PID, "rename_conversation"),
        ("DELETE", r"/api/projects/%s/conversations/(?P<cid>[0-9a-f]{10})" % _PID, "delete_conversation"),
        ("POST", r"/api/projects/%s/reset" % _PID, "reset"),
        ("POST", r"/api/projects/%s/compact" % _PID, "compact"),
        ("POST", r"/api/projects/%s/approve" % _PID, "approve"),
        ("POST", r"/api/projects/%s/retry" % _PID, "retry"),
        ("POST", r"/api/projects/%s/edit" % _PID, "edit"),
        ("GET", r"/api/projects/%s/images/(?P<name>[0-9a-f]{32}\.\w+)" % _PID, "image"),
        ("GET", r"/api/projects/%s/usage" % _PID, "usage"),
        ("GET", r"/api/welcome", "welcome"),
        ("POST", r"/api/welcome/template", "start_template"),
        ("POST", r"/api/welcome/demo", "start_demo"),
    )
]

_CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                  ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
_CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")


TICKET_SECONDS = 180


def _ticket_mac(token: str, body: str) -> str:
    return hmac.new(token.encode(), ("openfillet login ticket " + body).encode(), hashlib.sha256).hexdigest()[:32]


def login_ticket(token: str, now: Optional[float] = None) -> str:
    """A sign-in code for ``/login?ticket=``: it works once, for TICKET_SECONDS, and only for the
    engine with this session token. Unlike the token it can go on a command line (a browser's), where
    other users of the computer may see it: by then it has been used, or soon expires."""
    body = "%d.%s" % (int((time.time() if now is None else now) + TICKET_SECONDS), secrets.token_urlsafe(12))
    return body + "." + _ticket_mac(token, body)


class HttpError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class WebApp:
    """Routes requests to a :class:`~openfillet.web.service.ProjectService`."""

    def __init__(self, service: Any, allowed_hosts: Optional[Iterable[str]] = None,
                 max_upload: int = DEFAULT_MAX_UPLOAD, keepalive: float = 15.0, token: Optional[str] = None,
                 on_quit: Optional[Callable[[], None]] = None,
                 control: Optional[Dict[str, str]] = None) -> None:
        self.service = service
        self.allowed_hosts = None if allowed_hosts is None else {h.lower() for h in allowed_hosts}
        self.max_upload = max_upload
        self.keepalive = keepalive
        self.token = token or None
        self.cookie_name = "openfillet"  # make_server adds the port: cookies are shared between ports
        self.on_quit = on_quit
        # the desktop app's own address ({url, key}): the page may connect to it, beside its own origin
        self.control = control
        self.csp = _CSP if not control else _CSP.replace("connect-src 'self'", "connect-src 'self' " + control["url"])
        # open pages (desktop app): each holds a /api/presence stream and says /api/bye when it closes
        self.presence_interval = 2.0
        self._pages = 0
        self._bye_at: Optional[float] = None
        self._last_closed = 0.0
        self._pages_lock = threading.Lock()
        self._used_tickets: Dict[str, int] = {}  # login tickets already used -> when they expire

    def page_opened(self) -> None:
        with self._pages_lock:
            self._pages += 1
            self._bye_at = None  # a reload says bye and comes back

    def page_closed(self) -> None:
        with self._pages_lock:
            self._pages -= 1
            self._last_closed = time.monotonic()

    def page_bye(self) -> None:
        with self._pages_lock:
            self._bye_at = time.monotonic()

    def last_page_closed(self, grace: float = 5.0) -> bool:
        """True when a page said it was closing and no page has been open for ``grace`` seconds.
        A lost connection alone (sleep, a restart of the browser's network) is not a close."""
        with self._pages_lock:
            if self._pages > 0 or self._bye_at is None:
                return False
            return time.monotonic() - max(self._bye_at, self._last_closed) >= grace

    def signed_in(self, cookie_header: Optional[str]) -> bool:
        """True without a session token, or when the request's cookie carries it."""
        if self.token is None:
            return True
        for part in (cookie_header or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == self.cookie_name and hmac.compare_digest(value.encode(), self.token.encode()):
                return True
        return False

    def redeem_ticket(self, ticket: str, now: Optional[float] = None) -> bool:
        """True, once, for a fresh :func:`login_ticket` made with this app's token."""
        if self.token is None:
            return False
        parts = (ticket or "").split(".")
        if len(parts) != 3 or not parts[0].isdigit():
            return False
        body = parts[0] + "." + parts[1]
        if not hmac.compare_digest(parts[2].encode(), _ticket_mac(self.token, body).encode()):
            return False
        now = time.time() if now is None else now
        expires = int(parts[0])
        if not now <= expires <= now + TICKET_SECONDS + 1:
            return False
        with self._pages_lock:
            used = self._used_tickets
            for old in [k for k, v in used.items() if v < now]:
                del used[old]
            if parts[1] in used:
                return False
            used[parts[1]] = expires
        return True

    def host_allowed(self, host_header: Optional[str]) -> bool:
        if self.allowed_hosts is None:
            return True
        host = (host_header or "").strip().lower()
        if host.startswith("["):  # [::1]:8765
            host = host[1:].split("]", 1)[0]
        elif host.count(":") == 1:
            host = host.split(":", 1)[0]
        return host in self.allowed_hosts

    @staticmethod
    def origin_allowed(origin: Optional[str], host_header: Optional[str]) -> bool:
        """True without an ``Origin`` header, or when it is this server's own address (the ``Host``
        the browser sent). Requests from other pages, and from opaque origins ("null"), are refused."""
        if origin is None:
            return True
        parts = urllib.parse.urlsplit(origin.strip().lower())
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return False
        default = ":443" if parts.scheme == "https" else ":80"

        def bare(netloc: str) -> str:
            return netloc[:-len(default)] if netloc.endswith(default) else netloc

        return bare(parts.netloc) == bare((host_header or "").strip().lower())


class Handler(BaseHTTPRequestHandler):
    server_version = "OpenFillet/" + __version__
    app: WebApp  # set on the subclass made by make_server

    # -- dispatch ---------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - http.server API
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def _dispatch(self, method: str) -> None:
        url = urllib.parse.urlsplit(self.path)
        self.query = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
        try:
            if not self.app.host_allowed(self.headers.get("Host")):
                raise HttpError(403, "this host name is not allowed; open the app via localhost")
            if not self.app.origin_allowed(self.headers.get("Origin"), self.headers.get("Host")):
                raise HttpError(403, "requests from other web pages are not allowed")
            site = (self.headers.get("Sec-Fetch-Site") or "").lower()
            if url.path.startswith("/api/") and site not in ("", "same-origin", "none"):
                raise HttpError(403, "requests from other web pages are not allowed")
            if method != "GET" and self.headers.get(CSRF_HEADER) is None:
                raise HttpError(403, "missing %s header" % CSRF_HEADER)
            if url.path != "/login" and not self.app.signed_in(self.headers.get("Cookie")):
                if method == "GET" and url.path == "/":
                    return self._page(401, "Not signed in", "This address belongs to a running OpenFillet app, "
                                      "and this browser is not signed in to it. Start OpenFillet again to open it.")
                raise HttpError(401, "not signed in to this OpenFillet session; start the app again to open it")
            handler, params = self._route(method, url.path)
            handler(**params)
        except HttpError as exc:
            self._error(exc.status, str(exc))
        except StoreError as exc:
            if getattr(exc, "payload", None):  # e.g. the consent question (HTTP 428)
                self._json(dict(exc.payload, error=str(exc)), exc.status)
                let_the_client_finish(self)
            else:
                self._error(exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            pass  # the browser went away
        except Exception as exc:  # pragma: no cover - unexpected
            self.log_error("internal error: %r", exc)
            self._error(500, "%s: %s" % (type(exc).__name__, exc))

    def _route(self, method: str, path: str) -> Tuple[Callable[..., None], Dict[str, str]]:
        allowed = []
        for m, pattern, name in ROUTES:
            match = pattern.match(path)
            if match:
                if m == method:
                    params = {k: urllib.parse.unquote(v) for k, v in match.groupdict().items()}
                    return getattr(self, "h_" + name), params
                allowed.append(m)
        if allowed:
            raise HttpError(405, "method not allowed")
        raise HttpError(404, "not found")

    # -- helpers ------------------------------------------------------------
    def _headers(self, status: int, ctype: str, length: Optional[int] = None, extra: Optional[Dict[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(body), {"Cache-Control": "no-store"})
        self.wfile.write(body)

    def _error(self, status: int, message: str) -> None:
        try:
            self._json({"error": message}, status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        let_the_client_finish(self)

    def _page(self, status: int, title: str, text: str, headers: Optional[Dict[str, str]] = None,
              head: str = "") -> None:
        """A minimal HTML page (messages outside the app itself)."""
        body = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>%s - OpenFillet</title>%s"
                "</head><body><h1>%s</h1><p>%s</p></body></html>"
                % (html.escape(title), head, html.escape(title), text)).encode("utf-8")
        extra = {"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'"}
        extra.update(headers or {})
        self._headers(status, _CONTENT_TYPES[".html"], len(body), extra)
        self.wfile.write(body)

    def _body_json(self) -> Dict[str, Any]:
        length = self._length()
        if length > MAX_JSON_BYTES:
            raise HttpError(413, "request too large")
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise HttpError(400, "invalid JSON")
        if not isinstance(data, dict):
            raise HttpError(400, "expected a JSON object")
        return data

    def _length(self) -> int:
        try:
            return max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            raise HttpError(400, "bad Content-Length")

    def _send_file(self, path: str, download_name: Optional[str] = None, ctype: Optional[str] = None,
                   cache: str = "no-store", headers: Optional[Dict[str, str]] = None) -> None:
        size = os.path.getsize(path)
        extra = {"Cache-Control": cache}
        extra.update(headers or {})
        if download_name is not None:
            extra["Content-Disposition"] = content_disposition(download_name)
            # files are data: never let one run scripts, even an SVG opened directly
            extra["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        else:
            extra.setdefault("Content-Security-Policy", self.app.csp)
        ctype = ctype or mimetypes.guess_type(path)[0] or "application/octet-stream"
        self._headers(200, ctype, size, extra)
        with open(path, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile, 1024 * 1024)

    @property
    def svc(self) -> Any:
        return self.app.service

    def log_message(self, fmt: str, *args: Any) -> None:  # quieter than the default
        if os.environ.get("OPENFILLET_HTTP_LOG"):
            super().log_message(fmt, *args)

    # -- static ---------------------------------------------------------------
    def h_index(self) -> None:
        self._send_file(os.path.join(STATIC_DIR, "index.html"), ctype=_CONTENT_TYPES[".html"], cache="no-cache")

    def h_favicon(self) -> None:
        self._send_file(ICON_PATH, ctype=_CONTENT_TYPES[".svg"], cache="max-age=86400")

    def h_static(self, path: str) -> None:
        full = os.path.join(STATIC_DIR, path)
        ext = os.path.splitext(path)[1].lower()
        if path.startswith(".") or ext not in _CONTENT_TYPES or not os.path.isfile(full):
            raise HttpError(404, "not found")
        self._send_file(full, ctype=_CONTENT_TYPES[ext], cache="no-cache")

    def h_login(self) -> None:
        """Exchange the session token for the cookie, then go to the app."""
        app = self.app
        if app.token is None:
            self._headers(303, _CONTENT_TYPES[".html"], 0, {"Location": "/", "Cache-Control": "no-store"})
            return
        if "ticket" in self.query:
            valid = app.redeem_ticket(self.query["ticket"])
        else:
            valid = hmac.compare_digest((self.query.get("token") or "").encode(), app.token.encode())
        if not valid and app.signed_in(self.headers.get("Cookie")):
            # e.g. the sign-in page reloaded after its ticket was used: this browser is signed in already
            self._headers(303, _CONTENT_TYPES[".html"], 0, {"Location": "/", "Cache-Control": "no-store"})
            return
        if not valid:
            return self._page(403, "This link has expired", "It belongs to an earlier OpenFillet session. "
                              "Start OpenFillet again to open the app.")
        # SameSite=Strict: the cookie is not sent on the navigation that brought the browser here (from a
        # local file), so the page itself moves on to the app.
        cookie = "%s=%s; Path=/; HttpOnly; SameSite=Strict" % (app.cookie_name, app.token)
        self._page(200, "Opening OpenFillet", "<a href=\"/\">Continue to OpenFillet</a>",
                   {"Set-Cookie": cookie, "Referrer-Policy": "no-referrer"},
                   head="<meta http-equiv=\"refresh\" content=\"0;url=/\">")

    # -- api ------------------------------------------------------------------
    def h_quit(self) -> None:
        if self.app.on_quit is None:
            raise HttpError(404, "not found")
        self._json({"quitting": True})
        self.app.on_quit()

    def h_presence(self) -> None:
        app = self.app
        if app.on_quit is None:
            raise HttpError(404, "not found")
        self._headers(200, "text/event-stream; charset=utf-8", None,
                      {"Cache-Control": "no-store", "X-Accel-Buffering": "no", "Connection": "close"})
        self.close_connection = True
        app.page_opened()
        try:
            self.wfile.write(b"retry: 1000\n\n")
            while True:  # ends when the page is gone and a write fails
                self.wfile.write(b": here\n\n")
                self.wfile.flush()
                time.sleep(app.presence_interval)
        except OSError:
            pass
        finally:
            app.page_closed()

    def h_bye(self) -> None:
        if self.app.on_quit is None:
            raise HttpError(404, "not found")
        self.app.page_bye()
        self._json({"ok": True})

    def h_get_settings(self) -> None:
        self._json(self.svc.settings())

    def h_put_settings(self) -> None:
        self._json(self.svc.update_settings(self._body_json()))

    def h_settings_models(self) -> None:
        self._json(self.svc.list_models(self._body_json()))

    def h_settings_test(self) -> None:
        self._json(self.svc.test_profile(self._body_json()))

    def h_consent(self) -> None:
        self._json(self.svc.consent())

    def h_consent_grant(self) -> None:
        self._json(self.svc.grant_consent(self._body_json()))

    def h_consent_revoke(self) -> None:
        self._json(self.svc.revoke_consent(self._body_json()))

    def h_info(self) -> None:
        info = self.svc.info()
        info["max_upload_bytes"] = self.app.max_upload
        if self.app.control:
            info["control"] = self.app.control
        self._json(info)

    def h_profiles(self) -> None:
        self._json(self.svc.profiles())

    def h_features(self) -> None:
        self._json(self.svc.features())

    def h_list_projects(self) -> None:
        self._json({"projects": self.svc.list_projects()})

    def h_create_project(self) -> None:
        data = self._body_json()
        self._json(self.svc.create_project(data.get("name"), data.get("description", ""), data.get("profile", "")), 201)

    def h_get_project(self, pid: str) -> None:
        self._json(self.svc.project(pid))

    def h_update_project(self, pid: str) -> None:
        self._json(self.svc.update_project(pid, self._body_json()))

    def h_delete_project(self, pid: str) -> None:
        self.svc.delete_project(pid)
        self._json({"deleted": pid})

    def h_export_project(self, pid: str) -> None:
        history = self.query.get("history", "1").lower() not in ("0", "false", "no")
        path, name = self.svc.export_project(pid, include_history=history)
        try:
            self._send_file(path, name, ctype="application/zip")
        finally:
            shutil.rmtree(os.path.dirname(path), ignore_errors=True)

    def h_import_project(self) -> None:
        if self.headers.get("Content-Length") is None:
            raise HttpError(411, "Content-Length is required")
        length = self._length()
        if length > self.app.max_upload:
            raise HttpError(413, "the project file is larger than the %d MB upload limit. Export it without its "
                                 "version history, or import it with 'openfillet project import FILE'"
                            % (self.app.max_upload // (1024 * 1024)))
        self._json(self.svc.import_project(self.rfile, length, self.query.get("name") or ""), 201)

    def h_upload(self, pid: str) -> None:
        if self.headers.get("Content-Length") is None:
            raise HttpError(411, "Content-Length is required")
        length = self._length()
        if length > self.app.max_upload:
            raise HttpError(413, "the file is larger than the %d MB upload limit" % (self.app.max_upload // (1024 * 1024)))
        name = self.query.get("name") or ""
        add = self.query.get("import", "1").lower() not in ("0", "false", "no")
        self._json(self.svc.upload(pid, name, self.rfile, length, add_to_model=add), 201)

    def h_download_file(self, pid: str, path: str) -> None:
        full = self.svc.file_path(pid, path)
        self._send_file(full, os.path.basename(full))

    def h_delete_file(self, pid: str, path: str) -> None:
        self._json({"files": self.svc.delete_file(pid, path)})

    def h_import_file(self, pid: str) -> None:
        result = self.svc.import_file(pid, self.query.get("name") or "")
        result["files"] = self.svc.store.list_files(pid)
        self._json(result)

    def h_download_model(self, pid: str) -> None:
        path, name, omitted = self.svc.export_model(pid, self.query.get("format") or "step")
        # meshes the format cannot hold, as a percent-encoded JSON list
        headers = {"X-Omitted-Meshes": urllib.parse.quote(json.dumps(omitted))} if omitted else {}
        try:
            self._send_file(path, name, headers=headers)
        finally:
            shutil.rmtree(os.path.dirname(path), ignore_errors=True)

    def h_mesh(self, pid: str) -> None:
        mesh = self.svc.mesh(pid, self.query.get("base") or "")
        headers = {"Cache-Control": "no-cache", "ETag": mesh.etag, "Vary": "Accept-Encoding"}
        if mesh.etag in [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]:
            self._headers(304, "application/json; charset=utf-8", None, headers)
            return
        body = mesh.body
        if "gzip" in (self.headers.get("Accept-Encoding") or "").lower():
            body = mesh.gzipped()
            headers["Content-Encoding"] = "gzip"
        self._headers(200, "application/json; charset=utf-8", len(body), headers)
        self.wfile.write(body)

    def h_tree(self, pid: str) -> None:
        tree = self.svc.tree(pid)
        etag = '"%s"' % tree["key"]
        headers = {"Cache-Control": "no-cache", "ETag": etag}
        if etag in [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]:
            self._headers(304, "application/json; charset=utf-8", None, headers)
            return
        body = json.dumps(tree, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._headers(200, "application/json; charset=utf-8", len(body), headers)
        self.wfile.write(body)

    def h_properties(self, pid: str) -> None:
        self._json(self.svc.properties(pid, self.query.get("object") or "", self.query.get("element") or ""))

    def h_results(self, pid: str) -> None:
        result = self.svc.results(pid)
        etag = '"r%s-%s"' % (result["id"], result["object"]) if result else '"none"'
        headers = {"Cache-Control": "no-cache", "ETag": etag}
        if etag in [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]:
            self._headers(304, "application/json; charset=utf-8", None, headers)
            return
        body = json.dumps({"result": result}, separators=(",", ":")).encode("utf-8")
        self._headers(200, "application/json; charset=utf-8", len(body), headers)
        self.wfile.write(body)

    def h_simulation(self, pid: str) -> None:
        run = self.svc.simulation(pid)
        etag = '"s%s-%s"' % (run["id"], run.get("study") or "") if run else '"none"'
        headers = {"Cache-Control": "no-cache", "ETag": etag, "Vary": "Accept-Encoding"}
        if etag in [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]:
            self._headers(304, "application/json; charset=utf-8", None, headers)
            return
        body = json.dumps({"simulation": run}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if run and "gzip" in (self.headers.get("Accept-Encoding") or "").lower():
            body = gzip.compress(body, 5)
            headers["Content-Encoding"] = "gzip"
        self._headers(200, "application/json; charset=utf-8", len(body), headers)
        self.wfile.write(body)

    def h_simulation_csv(self, pid: str) -> None:
        name, text = self.svc.simulation_csv(pid)
        body = text.encode("utf-8")
        self._headers(200, "text/csv; charset=utf-8", len(body), {
            "Cache-Control": "no-store", "Content-Disposition": content_disposition(name),
            "Content-Security-Policy": "default-src 'none'; sandbox"})
        self.wfile.write(body)

    def h_studies(self, pid: str) -> None:
        self._json({"studies": self.svc.studies(pid)})

    def h_physics(self, pid: str) -> None:
        self._json(self.svc.physics(pid))

    def h_attach(self, pid: str) -> None:
        if self.headers.get("Content-Length") is None:
            raise HttpError(411, "Content-Length is required")
        length = self._length()
        limit = min(self.app.max_upload, ATTACHMENT_MAX_UPLOAD)
        if length > limit:
            raise HttpError(413, "the attachment is larger than the %.1f MB limit" % (limit / 1048576.0))
        self._json(self.svc.upload_attachment(pid, self.query.get("name") or "", self.rfile, length), 201)

    def h_attachment(self, pid: str, aid: str) -> None:
        path, ctype = self.svc.attachment_file(pid, aid)
        # content-addressed: the bytes of an id never change. PDFs download; images show inline.
        name = "attachment-%s%s" % (aid[:8], os.path.splitext(path)[1]) if ctype == "application/pdf" else None
        self._send_file(path, name, ctype=ctype, cache="private, max-age=31536000, immutable",
                        headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})

    def h_chat(self, pid: str) -> None:
        data = self._body_json()
        self._json({"turn": self.svc.start_turn(pid, data.get("message"), data.get("selection"), data.get("camera"),
                                                data.get("attachments"), over_budget=data.get("over_budget") is True)}, 202)

    def h_usage(self, pid: str) -> None:
        self._json(self.svc.usage(pid))

    def h_command(self, pid: str) -> None:
        data = self._body_json()
        self._json(self.svc.run_command(pid, data.get("tool"), data.get("args")))

    def h_sketch(self, pid: str) -> None:
        self._json(self.svc.sketches.handle(pid, self._body_json()))

    def h_preview(self, pid: str) -> None:
        data = self._body_json()
        self._json(self.svc.preview_command(pid, data.get("tool"), data.get("args")))

    def h_placement(self, pid: str) -> None:
        self._json(self.svc.placement(pid, self.query.get("object") or ""))

    def h_joints(self, pid: str) -> None:
        self._json(self.svc.joints(pid))

    def h_events(self, pid: str) -> None:
        turn = self.svc.turn(pid, self.query.get("turn") or "")
        since = 0
        last = self.headers.get("Last-Event-ID")  # set by EventSource when it reconnects
        try:
            since = int(last) + 1 if last is not None else int(self.query.get("since") or 0)
        except ValueError:
            since = 0
        self._headers(200, "text/event-stream; charset=utf-8", None,
                      {"Cache-Control": "no-store", "X-Accel-Buffering": "no", "Connection": "close"})
        self.close_connection = True
        while True:
            events, done = turn.wait(since, self.app.keepalive)
            out = []
            for ev in events:
                out.append("id: %d\ndata: %s\n\n" % (ev["seq"], json.dumps(ev, ensure_ascii=False)))
                since = ev["seq"] + 1
            if not out and not done:
                out.append(": keep-alive\n\n")
            if out:
                self.wfile.write("".join(out).encode("utf-8"))
                self.wfile.flush()
            if done and since >= len(turn.events):
                return

    def h_stop(self, pid: str) -> None:
        self._json({"stopping": self.svc.stop(pid)})

    def h_progress(self, pid: str) -> None:
        self._json(self.svc.progress(pid))

    def h_undo(self, pid: str) -> None:
        self._json(self.svc.undo(pid))

    def h_redo(self, pid: str) -> None:
        self._json(self.svc.redo(pid))

    def h_history(self, pid: str) -> None:
        self._json(self.svc.history(pid))

    def h_restore_version(self, pid: str, vid: str) -> None:
        self._json(self.svc.restore_version(pid, int(vid)))

    def h_version_model(self, pid: str, vid: str) -> None:
        path, name = self.svc.version_file(pid, int(vid))
        self._send_file(path, name)

    def h_version_thumbnail(self, pid: str, vid: str) -> None:
        # a version's content never changes
        self._send_file(self.svc.version_thumbnail(pid, int(vid)), ctype="image/png", cache="private, max-age=86400")

    def h_conversations(self, pid: str) -> None:
        self._json(self.svc.conversations(pid))

    def h_open_conversation(self, pid: str, cid: str) -> None:
        self._json(self.svc.open_conversation(pid, cid))

    def h_rename_conversation(self, pid: str, cid: str) -> None:
        self._json(self.svc.rename_conversation(pid, cid, self._body_json().get("title")))

    def h_delete_conversation(self, pid: str, cid: str) -> None:
        self._json(self.svc.delete_conversation(pid, cid))

    def h_reset(self, pid: str) -> None:
        self.svc.reset_chat(pid)
        self._json({"reset": True})

    def h_compact(self, pid: str) -> None:
        self._json({"turn": self.svc.start_compact(pid)}, 202)

    def h_approve(self, pid: str) -> None:
        data = self._body_json()
        self.svc.answer_approval(pid, str(data.get("id") or ""), str(data.get("decision") or ""))
        self._json({"ok": True})

    def h_retry(self, pid: str) -> None:
        data = self._body_json()
        result = self.svc.rerun_turn(pid, force=bool(data.get("force")))
        self._json(result, 200 if "confirm" in result else 202)

    def h_edit(self, pid: str) -> None:
        data = self._body_json()
        if data.get("message") is None:
            raise HttpError(400, "the edited message is missing")
        result = self.svc.rerun_turn(pid, data.get("turn"), data.get("message"), force=bool(data.get("force")))
        self._json(result, 200 if "confirm" in result else 202)

    def h_image(self, pid: str, name: str) -> None:
        path = self.svc.image_path(pid, name)
        # named by content, so they never change
        self._send_file(path, ctype=IMAGE_TYPES.get(os.path.splitext(name)[1], "application/octet-stream"),
                        cache="private, max-age=31536000, immutable")
    def h_welcome(self) -> None:
        self._json(self.svc.welcome())

    def h_start_template(self) -> None:
        data = self._body_json()
        self._json(self.svc.start_template(data.get("template"), bool(data.get("sample"))), 201)

    def h_start_demo(self) -> None:
        self._json(self.svc.start_demo(self._body_json().get("demo")), 202)


def content_disposition(name: str) -> str:
    """attachment header with an ASCII fallback and the exact (UTF-8) name for modern browsers."""
    ascii_name = name.encode("ascii", "replace").decode("ascii").replace("?", "_").replace('"', "_").replace("\\", "_")
    return "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, urllib.parse.quote(name, safe=""))


def is_loopback(host: str) -> bool:
    if host.lower() in LOOPBACK_NAMES:
        return True
    try:
        return any(info[4][0].startswith("127.") or info[4][0] == "::1"
                   for info in socket.getaddrinfo(host, None))
    except OSError:
        return False


class _WebServer(QuickHTTPServer):
    allow_reuse_address = True


def make_server(service: Any, host: str = "127.0.0.1", port: int = 8765, allow_hosts: Iterable[str] = (),
                max_upload: int = DEFAULT_MAX_UPLOAD, token: Optional[str] = None,
                on_quit: Optional[Callable[[], None]] = None,
                control: Optional[Dict[str, str]] = None) -> ThreadingHTTPServer:
    """An HTTP server for ``service``. Host checking is on when listening on a loopback address.
    With ``token``, requests need the session cookie (see ``/login``); ``on_quit`` enables ``POST /api/quit``.
    ``control`` (``{url, key}``) is the desktop app's own address, for the page (see ``/info``)."""
    allowed: Optional[set] = None
    if is_loopback(host):
        allowed = set(LOOPBACK_NAMES) | {host.lower()} | {h.lower() for h in allow_hosts}
    elif allow_hosts:
        allowed = {h.lower() for h in allow_hosts}
    app = WebApp(service, allowed, max_upload, token=token, on_quit=on_quit, control=control)
    handler = type("CopilotHandler", (Handler,), {"app": app})
    httpd = _WebServer((host, port), handler)
    app.cookie_name = "openfillet_%d" % httpd.server_address[1]
    httpd.daemon_threads = True
    httpd.app = app  # type: ignore[attr-defined]
    return httpd


def _ignore_sigpipe() -> None:
    """A browser that closes a connection mid-answer must not end the server. Python itself ignores
    SIGPIPE (a write then raises BrokenPipeError), but FreeCAD's own programs start their Python
    without that, and the signal would kill the process."""
    if hasattr(signal, "SIGPIPE"):
        try:
            signal.signal(signal.SIGPIPE, signal.SIG_IGN)
        except (ValueError, OSError):  # not the main thread
            pass


def _stop_when_stdin_closes(stop: threading.Event) -> None:
    """The desktop app holds the engine's standard input open; when the app goes away, for whatever
    reason, the pipe closes and the engine stops instead of running on unseen."""

    def watch() -> None:
        try:
            while os.read(0, 4096):
                pass
        except OSError:
            pass
        stop.set()

    threading.Thread(target=watch, name="openfillet-lifeline", daemon=True).start()


def _stop_when_pages_closed(app: WebApp, stop: threading.Event) -> None:
    """Closing the app's last window stops the app, also where the window's process cannot be watched."""

    def watch() -> None:
        while not stop.wait(0.5):
            if app.last_page_closed():
                stop.set()

    threading.Thread(target=watch, name="openfillet-pages", daemon=True).start()


def serve(host: str = "127.0.0.1", port: int = 8765, data_dir: Optional[str] = None, open_browser: bool = False,
          settings_path: Optional[str] = None, allow_hosts: Iterable[str] = (), max_upload_mb: int = 512,
          managed: bool = False, token: Optional[str] = None) -> int:
    """Run the web app. FreeCAD must be importable; it runs on the calling (main) thread.

    ``managed`` is how the desktop app (``openfillet app``) runs it as its engine: the server stops
    when its standard input closes or the page asks it to quit. Every request needs the session
    cookie for ``token`` (default: ``$OPENFILLET_TOKEN``, else a new random one for this start),
    which ``/login?token=...`` (the address printed and opened) sets.
    """
    from ..config import config_path, import_addon_settings, save_settings
    from ..config import data_dir as default_data_dir
    from ..config import load_settings
    from .service import FreeCADBackend, FreeCADWorker, ProjectService
    from .store import ProjectStore

    # Never without a token: other users of the computer (or web pages, via DNS rebinding) could
    # otherwise reach the port and use the copilot, its settings and its Python.
    token = token or os.environ.get("OPENFILLET_TOKEN") or secrets.token_urlsafe(32)
    config_file = settings_path or config_path()
    from ..llm import consent

    consent.configure(config_file)  # consent.json next to the settings: which model services the user allowed
    _ignore_sigpipe()
    if managed:
        imported = import_addon_settings(config_file)
        if imported:
            print("Imported the model profiles from the FreeCAD add-on (%s)." % imported)
    stop = threading.Event()
    worker = FreeCADWorker()
    worker.bind()
    store = ProjectStore(data_dir or default_data_dir())
    service = ProjectService(store, FreeCADBackend(), worker, settings_loader=lambda: load_settings(config_file),
                             settings_saver=lambda new: save_settings(new, config_file), settings_path=config_file,
                             desktop=managed)
    # answer the page before stopping
    on_quit = (lambda: threading.Timer(0.3, stop.set).start()) if managed else None
    control = None
    if managed and os.environ.get("OPENFILLET_CONTROL", "").startswith("http://127.0.0.1:"):
        control = {"url": os.environ["OPENFILLET_CONTROL"], "key": os.environ.get("OPENFILLET_CONTROL_KEY", "")}
    httpd = make_server(service, host, port, allow_hosts, max_upload_mb * 1024 * 1024, token=token, on_quit=on_quit,
                        control=control)
    shown = "localhost" if is_loopback(host) else host
    url = "http://%s:%d/" % (shown if ":" not in shown else "[%s]" % shown, httpd.server_address[1])
    print("OpenFillet %s (FreeCAD %s)" % (__version__, service.freecad_version() or "?"))
    print("Settings: %s" % config_file)
    from .. import keystore

    print("API keys: %s" % keystore.status()["label"])
    print("Projects: %s" % store.root)
    if not managed:
        url += "login?token=" + urllib.parse.quote(token, safe="")
        print("Open %s  (Ctrl+C to stop)" % url)
    if not is_loopback(host):
        print("WARNING: listening on %s over plain HTTP: the session token and everything else can be read on "
              "the network. Put it behind an HTTPS reverse proxy." % host, file=sys.stderr)
    sys.stdout.flush()
    thread = threading.Thread(target=httpd.serve_forever, name="openfillet-http", daemon=True)
    thread.start()
    if managed:
        _stop_when_stdin_closes(stop)
        _stop_when_pages_closed(httpd.app, stop)  # type: ignore[attr-defined]
    page_dir = None
    if open_browser:
        import webbrowser

        from ..desktop.launcher import open_page

        # the browser is started with a private file that leads to the address, so the token never
        # shows on a command line other users of the computer can read
        page_dir = tempfile.mkdtemp(prefix="openfillet-")
        page = os.path.join(page_dir, "open.html")
        with open(page, "w", encoding="utf-8") as fh:
            fh.write(open_page(url))
        page_url = pathlib.Path(page).as_uri()
        threading.Timer(0.5, lambda: webbrowser.open(page_url)).start()
    try:
        worker.run(until=stop.is_set)  # FreeCAD jobs run here, on the main thread
    except KeyboardInterrupt:
        print("\nStopping.")
    try:
        # Stop running turns and let them save their project: that needs this thread for FreeCAD.
        service.shutdown()
        deadline = time.monotonic() + 15
        worker.run(until=lambda: not service.any_busy() or time.monotonic() > deadline)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.shutdown()
        httpd.server_close()
        if page_dir is not None:
            shutil.rmtree(page_dir, ignore_errors=True)
    sys.stdout.flush()
    return 0
