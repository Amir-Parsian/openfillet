"""The first start without FreeCAD, from a double-click (no terminal to ask in).

OpenFillet needs FreeCAD as its engine. Started from a terminal, the launcher asks there
(:func:`.launcher.offer_freecad_install`). Started from the Start menu, the Dock or a file manager,
nobody would see that question, so this opens a page instead: it says what FreeCAD is, offers to
download and install it for this user (no administrator rights; the same as ``openfillet
install-freecad``), shows the download's progress, and has "I installed it myself: try again" for
someone who would rather use freecad.org's installer. The launcher waits; once a FreeCAD is found it
goes on to start the app as usual.

The page is served on 127.0.0.1 under a random path, which is also the only key it needs: a page of
another site cannot guess it.
"""

from __future__ import annotations

import html
import json
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..httpd import QuickHTTPServer
from . import freecad

IDLE_TIMEOUT = 30 * 60.0  # seconds without the page asking, after which the launcher gives up


class FirstRun:
    """The page's state; ``install`` and ``find`` are injectable for the tests."""

    def __init__(self, install: Optional[Callable[[Callable[[str], None]], Optional[str]]] = None,
                 find: Optional[Callable[[], List[Any]]] = None, describe: Optional[Callable[[], str]] = None) -> None:
        self.install_fn = install or _install
        self.find = find or (lambda: freecad.candidates())
        self.describe_fn = describe or _describe
        self.state = "ready"  # ready, working, done, failed, cancelled
        self.lines: List[str] = []
        self.offer = ""
        self.offer_error = ""
        self.last_seen = time.monotonic()
        self.finished = threading.Event()
        self._lock = threading.Lock()
        threading.Thread(target=self._look_up, name="openfillet-freecad-offer", daemon=True).start()

    def _look_up(self) -> None:
        try:
            self.offer = self.describe_fn()
        except Exception as exc:  # no network, no release for this computer: the page says so
            self.offer_error = str(exc)

    def status(self) -> Dict[str, Any]:
        self.last_seen = time.monotonic()
        return {"state": self.state, "lines": self.lines[-6:], "offer": self.offer, "offer_error": self.offer_error}

    def _say(self, line: str) -> None:
        for part in str(line).splitlines():
            if part.strip():
                self.lines.append(part.strip())

    def install(self) -> Dict[str, Any]:
        with self._lock:
            if self.state == "working":
                return self.status()
            self.state, self.lines = "working", []
        threading.Thread(target=self._install, name="openfillet-freecad-install", daemon=True).start()
        return self.status()

    def _install(self) -> None:
        try:
            where = self.install_fn(self._say)
            if where:
                from .install_freecad import remember

                remember(where)
            self.state = "done" if self.find() else "failed"
            if self.state == "failed":
                self._say("FreeCAD was installed in %s, but OpenFillet does not find it there." % where)
        except Exception as exc:
            self._say(str(exc))
            self.state = "failed"
        if self.state == "done":
            self.finished.set()

    def retry(self) -> Dict[str, Any]:
        if self.find():
            self.state = "done"
            self.finished.set()
        else:
            self._say("No FreeCAD was found yet. Install it, then try again.")
        return self.status()

    def cancel(self) -> Dict[str, Any]:
        self.state = "cancelled"
        self.finished.set()
        return self.status()

    def wait(self, timeout: float = IDLE_TIMEOUT, tick: float = 0.5) -> bool:
        """Until FreeCAD is found (True), or the page is cancelled or left alone (False)."""
        while not self.finished.wait(tick):
            if self.state != "working" and time.monotonic() - self.last_seen > timeout:
                return False
        return self.state == "done"


def _describe() -> str:
    from . import install_freecad

    target = install_freecad.this_computer()
    release = install_freecad.fetch_release()
    return install_freecad.describe(release, install_freecad.choose(release, target))


def _install(say: Callable[[str], None]) -> Optional[str]:
    from . import install_freecad

    try:
        return install_freecad.install(progress=say)
    except install_freecad.InstallError as exc:
        raise RuntimeError(str(exc))


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>OpenFillet: one more step</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { font: 16px/1.5 system-ui, sans-serif; max-width: 40em; margin: 3em auto; padding: 0 1em; color: #1d2330; }
  h1 { font-size: 1.6em; margin-bottom: .2em; }
  .buttons { display: flex; gap: .6em; flex-wrap: wrap; margin: 1.4em 0; }
  button { font: inherit; padding: .55em 1.1em; border-radius: 8px; border: 1px solid #9aa3b5; background: #fff; cursor: pointer; }
  button.primary { background: #2f63b3; border-color: #2f63b3; color: #fff; font-weight: 600; }
  button:disabled { opacity: .5; cursor: default; }
  #log { font: 13px ui-monospace, monospace; background: #f3f5f9; border-radius: 8px; padding: .8em 1em; white-space: pre-wrap; }
  .muted { color: #5c6577; font-size: .92em; }
  @media (prefers-color-scheme: dark) { body { background: #14171c; color: #e3e7ee; } button { background: #1f242c; color: inherit; }
    #log { background: #1f242c; } .muted { color: #9aa3b5; } }
</style></head>
<body>
<h1>One more step: FreeCAD</h1>
<p>OpenFillet uses <strong>FreeCAD</strong>, a free, open-source CAD program, as its engine. It runs in the
background; you will not see its window. No FreeCAD was found on this computer.</p>
<p id="offer" class="muted">Looking up the latest FreeCAD release&hellip;</p>
<div class="buttons">
  <button id="install" class="primary">Install FreeCAD for me</button>
  <button id="retry">I installed it myself: try again</button>
  <button id="cancel">Not now</button>
</div>
<p class="muted">&ldquo;Install FreeCAD for me&rdquo; downloads the official release from FreeCAD's GitHub page and
installs it for you only (no administrator rights needed). To install it yourself instead, use
<a href="https://www.freecad.org/downloads.php" target="_blank" rel="noopener">freecad.org</a>, then choose
&ldquo;try again&rdquo;.</p>
<div id="log" hidden></div>
<script>
const base = location.pathname.replace(/\\/$/, "");
const $ = (id) => document.getElementById(id);
async function call(action) {
  const res = await fetch(base + "/" + action, { method: action === "status" ? "GET" : "POST", cache: "no-store" });
  return res.json();
}
function show(s) {
  if (s.offer) $("offer").textContent = "It downloads " + s.offer + ".";
  else if (s.offer_error) $("offer").textContent = "The download could not be looked up (" + s.offer_error + "). You can still install FreeCAD from freecad.org.";
  const working = s.state === "working";
  $("install").disabled = working || s.state === "done" || (!s.offer && !!s.offer_error);
  $("retry").disabled = working || s.state === "done";
  $("cancel").disabled = working || s.state === "done";
  if (s.lines.length) { $("log").hidden = false; $("log").textContent = s.lines.join("\\n"); }
  if (s.state === "done") {
    document.querySelector("h1").textContent = "FreeCAD is ready";
    $("log").hidden = false;
    $("log").textContent = (s.lines.length ? s.lines.join("\\n") + "\\n\\n" : "") + "Starting OpenFillet in its own window. You can close this page.";
  }
  if (s.state === "cancelled") {
    document.querySelector("h1").textContent = "OpenFillet needs FreeCAD";
    $("log").hidden = false;
    $("log").textContent = "Install FreeCAD, then start OpenFillet again. You can close this page.";
  }
}
async function tick() {
  try { const s = await call("status"); show(s); if (s.state === "done" || s.state === "cancelled") return; }
  catch (err) { return; }  // the app has moved on
  setTimeout(tick, 1000);
}
$("install").onclick = async () => show(await call("install"));
$("retry").onclick = async () => show(await call("retry"));
$("cancel").onclick = async () => show(await call("cancel"));
tick();
</script>
</body></html>
"""


def serve(state: FirstRun) -> QuickHTTPServer:
    secret = "/" + secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _route(self) -> str:
            path = self.path.split("?", 1)[0]
            if path != secret and not path.startswith(secret + "/"):
                return "?"
            return path[len(secret):].strip("/")

        def do_GET(self) -> None:
            route = self._route()
            if route == "":
                return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            if route == "status":
                return self._send(200, json.dumps(state.status()).encode(), "application/json")
            self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:
            action = {"install": state.install, "retry": state.retry, "cancel": state.cancel}.get(self._route())
            if action is None:
                return self._send(404, b"not found", "text/plain")
            self._send(200, json.dumps(action()).encode(), "application/json")

    httpd = QuickHTTPServer(("127.0.0.1", 0), Handler)
    httpd.url = "http://127.0.0.1:%d%s/" % (httpd.server_address[1], secret)  # type: ignore[attr-defined]
    threading.Thread(target=httpd.serve_forever, name="openfillet-first-run", daemon=True).start()
    return httpd


def offer(page_file: str, open_page: Callable[[str], Any] = webbrowser.open, state: Optional[FirstRun] = None,
          timeout: float = IDLE_TIMEOUT) -> bool:
    """Show the page and wait. True once a FreeCAD is found. ``page_file`` is a private file in the app's
    folder that leads the browser to the page (the address is not put on a command line)."""
    state = state or FirstRun()
    httpd = serve(state)
    try:
        url = httpd.url  # type: ignore[attr-defined]
        with open(page_file, "w", encoding="utf-8") as fh:
            fh.write('<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=%s">'
                     '<a href="%s">Continue</a>' % (html.escape(url, True), html.escape(url, True)))
        if open_page(Path(page_file).as_uri()) is False:  # no browser to show it in: the launcher says why instead
            return False
        found = state.wait(timeout)
        time.sleep(1.5)  # the page's last question gets its answer before the server goes
        return found
    finally:
        httpd.shutdown()
        httpd.server_close()
