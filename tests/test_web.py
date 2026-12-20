"""Web app: project store, service and HTTP API, with a fake CAD backend (no FreeCAD needed)."""

import base64
import gzip
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from types import SimpleNamespace

import pytest

from openfillet.config import Profile, Settings
from openfillet.llm import ChatResponse, Message, ProviderConfig
from openfillet.llm.base import Provider
from openfillet.llm.http import CancelledError
from openfillet.llm.types import STOP_END, STOP_TOOL_USE, StreamEvent, TextBlock, ToolCall, ToolResult
from openfillet.scene.model import Scene, SceneObject
from openfillet.scene.tree import design_tree
from openfillet.tools import ToolContext, ToolError, ToolRegistry, build_registry
from openfillet.tools.io_tools import resolve_path
from openfillet.tools.registry import string
from openfillet.web.server import content_disposition, make_server
from openfillet.web.service import (
    COMMANDS_PREFIX,
    FreeCADWorker,
    ProjectService,
    clean_camera,
    clean_selection,
    download_name,
    transcript_entries,
)
from openfillet.web.store import Project, ProjectStore, StoreError, safe_filename


# ----------------------------------------------------------------------
# fakes
# ----------------------------------------------------------------------

class FakeCtx(ToolContext):
    def __init__(self, backend, root):
        super().__init__()
        self.backend, self.file_root = backend, root
        self.undo_calls = 0

    def begin_turn(self):
        self.backend.record()

    def undo_turn(self):
        self.backend.record()
        self.undo_calls += 1
        objs = self.backend.docs[self.backend.active]["objects"]
        if objs and objs[-1].startswith("tool:"):
            objs.pop()
            return 1
        return 0


class FakeBackend:
    """Stands in for FreeCAD: a document is a JSON list of object names."""

    def __init__(self):
        self.docs = {}
        self.active = None
        self.threads = set()

    def record(self):
        self.threads.add(threading.current_thread().name)

    def version(self):
        self.record()
        return "9.9.9"

    def open_document(self, path, label):
        self.record()
        objects = []
        if os.path.exists(path):
            with open(path) as fh:
                objects = json.load(fh)
        else:
            with open(path, "w") as fh:
                json.dump([], fh)
        name = "Doc%d" % len(self.docs)
        self.docs[name] = {"path": path, "objects": objects, "label": label}
        return name

    def is_open(self, name):
        return name in self.docs

    def activate(self, name):
        self.record()
        self.active = name

    def close_document(self, name):
        self.docs.pop(name, None)

    def save(self):
        self.record()
        doc = self.docs[self.active]
        with open(doc["path"], "w") as fh:
            json.dump(doc["objects"], fh)

    def tool_context(self, root):
        return FakeCtx(self, root)

    def describe(self, ctx):
        self.record()
        return "<freecad_context>\nobjects: %s\n</freecad_context>" % ", ".join(self.docs[self.active]["objects"])

    def import_file(self, ctx, path):
        self.record()
        with open(path, "rb") as fh:
            if fh.read().startswith(b"corrupt"):
                raise ToolError("cannot read %s" % os.path.basename(path))
        name = os.path.basename(path)
        self.docs[self.active]["objects"].append(name)
        return {"imported": path, "count": 1, "objects": [{"name": "Part__Feature", "label": name}]}

    def scene(self, ctx):
        """Every object is a triangle with 6 named faces and 12 edges (in name only)."""
        self.record()
        self.scene_builds = getattr(self, "scene_builds", 0) + 1
        objs = self.docs[self.active]["objects"]
        scene = Scene(key=hashlib.sha1(repr(objs).encode()).hexdigest()[:16], max_triangles=1000)
        for i, name in enumerate(objs):
            o = SceneObject(name, name.upper(), "Part::Feature", key=name)
            o.positions.extend([i, 0, 0, i + 1, 0, 0, i, 1, 0])
            o.indices.extend([0, 1, 2])
            o.face_tris.extend([0, 1, 1, 1, 1, 1, 1])
            o.face_verts.extend([0, 3, 3, 3, 3, 3, 3])
            o.edge_verts.extend([0] * 13)
            scene.objects.append(o)
        return scene

    def tree(self, ctx):
        """Every object at the top level; a tool's object holds the upload before it (a stand-in for a feature)."""
        self.record()
        doc = SimpleNamespace(Objects=[])
        for name in self.docs[self.active]["objects"]:
            base = doc.Objects[-1] if name.startswith("tool:") and doc.Objects else None
            doc.Objects.append(SimpleNamespace(Name=name, Label=name.upper(), TypeId="Part::Feature", Visibility=True,
                                               State=[], InList=[], Base=base, Shape="a shape"))
        return design_tree(doc)

    def properties(self, ctx, name, element):
        """Every object is a solid with 6 faces and 12 edges (in name only), as in its scene."""
        self.record()
        self.property_calls = getattr(self, "property_calls", 0) + 1
        if name not in self.docs[self.active]["objects"]:
            raise ToolError("%s is not in the model any more" % name)
        sections = [{"id": "group:Base", "title": "Base", "rows": [{"name": "Placement", "value": "(0, 0, 0) mm"}]}]
        if element:
            if int("".join(c for c in element if c.isdigit())) > (6 if element.startswith("Face") else 12):
                raise ToolError("there is no %s" % element)
            sections.insert(0, {"id": "element", "title": element, "rows": [{"name": "Surface", "value": "Plane"}]})
        return {"object": name, "label": name.upper(), "type": "Part::Feature", "icon": "solid",
                "element": element or None, "error": "", "sections": sections}

    def check_selection(self, ctx, items):
        self.record()
        out = []
        for item in items:
            if item["object"] not in self.docs[self.active]["objects"]:
                raise ToolError("%s is not in the model any more" % item["object"])
            for e in item["elements"]:
                if int("".join(c for c in e if c.isdigit())) > (6 if e.startswith("Face") else 12):
                    raise ToolError("%s has no %s" % (item["object"], e))
            out.append({"object": item["object"], "label": item["object"].upper(), "elements": item["elements"]})
        return out

    def export(self, ctx, path):
        self.record()
        objs = self.docs[self.active]["objects"]
        if not objs:
            raise ToolError("the model is empty. Upload a file or ask the copilot to build something first.")
        with open(path, "w") as fh:
            fh.write("%s|%s" % (os.path.splitext(path)[1], "|".join(objs)))
        mesh_format = os.path.splitext(path)[1] in (".stl", ".obj")
        return [] if mesh_format else [o for o in objs if o.endswith(".stl")]


class Scripted(Provider):
    kind = "fake"

    def __init__(self):
        super().__init__(ProviderConfig(kind="fake", model="fake"))
        self.script = []
        self.requests = []

    def generate(self, request, on_event=None, cancel=None):
        self.requests.append(list(request.messages))
        item = self.script.pop(0)
        if callable(item):
            return item(request, on_event, cancel)
        if isinstance(item, str):
            if on_event is not None:  # summary requests do not stream
                on_event(StreamEvent("text", item))
            return ChatResponse(Message("assistant", [TextBlock(item)]), STOP_END)
        return ChatResponse(Message("assistant", list(item)), STOP_TOOL_USE)


def make_registry(disabled=()):
    reg = ToolRegistry()

    @reg.tool("add_object", "add an object", {"name": string("n")}, required=["name"], mutates=True)
    def add_object(ctx, a):
        ctx.backend.record()
        ctx.backend.docs[ctx.backend.active]["objects"].append("tool:" + a["name"])
        return {"created": a["name"]}

    @reg.tool("danger", "needs approval", {"code": string("c"), "description": string("d")}, required=["code"],
              risky=True)
    def danger(ctx, a):
        ctx.backend.docs[ctx.backend.active]["objects"].append("python:" + a["code"])
        return "ran"

    @reg.tool("manage_document", "must be disabled on the web", {})
    def manage_document(ctx, a):
        return "nope"

    for name in disabled:
        reg.remove(name)
    return reg


class Client:
    def __init__(self, base):
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, method, path, body=None, data=None, headers=None, csrf=True):
        hdrs = dict(headers or {})
        if csrf and method != "GET":
            hdrs["X-OpenFillet"] = "1"
        if body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)
        try:
            with self.opener.open(req, timeout=15) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def gzip_json(self, path, headers=None):
        status, hdrs, raw = self.request("GET", path, headers=dict(headers or {}, **{"Accept-Encoding": "gzip"}))
        if hdrs.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return status, hdrs, (json.loads(raw) if raw else None)

    def json(self, method, path, body=None, **kw):
        status, _, raw = self.request(method, path, body, **kw)
        return status, (json.loads(raw) if raw else None)

    def upload(self, pid, name, content, add=True):
        from urllib.parse import quote

        return self.json("POST", "/api/projects/%s/files?name=%s&import=%d" % (pid, quote(name), int(add)),
                         data=content, headers={"Content-Type": "application/octet-stream"})

    def stream(self, pid, turn, on_event=None, since=0):
        """Read a turn's Server-Sent Events until 'done'."""
        req = urllib.request.Request("%s/api/projects/%s/events?turn=%s&since=%d" % (self.base, pid, turn, since))
        events = []
        with self.opener.open(req, timeout=15) as r:
            assert r.headers["Content-Type"].startswith("text/event-stream")
            for raw in r:
                line = raw.decode().rstrip("\n")
                if not line.startswith("data: "):
                    continue
                ev = json.loads(line[6:])
                events.append(ev)
                if on_event:
                    on_event(ev)
                if ev["kind"] == "done":
                    break
        return events

    def chat(self, pid, text, on_event=None, **extra):
        status, data = self.json("POST", "/api/projects/%s/chat" % pid, dict({"message": text}, **extra))
        assert status == 202, data
        return self.stream(pid, data["turn"], on_event)


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    backend = FakeBackend()
    worker = FreeCADWorker()
    worker.start()
    store = ProjectStore(str(tmp_path / "projects"))
    provider = Scripted()
    settings = Settings(profiles=[Profile.from_preset("ollama"), Profile.from_preset("anthropic")])
    settings.active_profile = settings.profiles[0].id

    def service_factory():
        return ProjectService(store, backend, worker, settings_loader=lambda: settings,
                              provider_factory=lambda profile: provider, registry_factory=make_registry)

    service = service_factory()
    httpd = make_server(service, "127.0.0.1", 0, max_upload=64 * 1024)
    httpd.app.keepalive = 0.2
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    client = Client("http://127.0.0.1:%d" % httpd.server_address[1])
    yield SimpleNamespace(client=client, backend=backend, store=store, provider=provider, settings=settings,
                          service=service, httpd=httpd, new_service=service_factory, worker=worker)
    service.shutdown()
    httpd.shutdown()
    httpd.server_close()
    worker.stop()


def new_project(c, name="Bracket"):
    status, p = c.json("POST", "/api/projects", {"name": name, "description": "a test"})
    assert status == 201, p
    return p["id"]


# ----------------------------------------------------------------------
# projects
# ----------------------------------------------------------------------

def test_project_crud(web):
    c = web.client
    assert c.json("POST", "/api/projects", {"name": "  "}) == (400, {"error": "the project needs a name"})
    status, p = c.json("POST", "/api/projects", {"name": "  Gear\n box ", "description": "spur gears"})
    assert status == 201 and p["name"] == "Gear box" and p["files"] == [] and p["transcript"] == []
    pid = p["id"]
    second = new_project(c, "Second")
    status, data = c.json("GET", "/api/projects")
    assert [x["id"] for x in data["projects"]] == [second, pid]  # most recently changed first
    status, p = c.json("PATCH", "/api/projects/" + pid, {"name": "Gearbox", "description": ""})
    assert status == 200 and p["name"] == "Gearbox" and p["description"] == ""
    assert c.json("PATCH", "/api/projects/" + pid, {"profile": "nope"})[0] == 400
    profile = web.settings.profiles[1].id
    assert c.json("PATCH", "/api/projects/" + pid, {"profile": profile})[1]["profile"] == profile
    assert c.json("DELETE", "/api/projects/" + pid) == (200, {"deleted": pid})
    assert c.json("GET", "/api/projects/" + pid)[0] == 404
    assert c.json("GET", "/api/projects/zzz")[0] == 404
    assert c.json("PUT", "/api/projects")[0] == 405


def test_profiles_hide_keys(web):
    web.settings.profiles[1].api_key = "secret-key"
    status, data = web.client.json("GET", "/api/profiles")
    assert status == 200 and data["default"] == web.settings.profiles[0].id
    assert "secret-key" not in json.dumps(data)
    assert [p["ready"] for p in data["profiles"]] == [True, True]


# ----------------------------------------------------------------------
# files
# ----------------------------------------------------------------------

def test_upload_import_and_file_downloads(web):
    c = web.client
    pid = new_project(c)
    status, res = c.upload(pid, "../../etc/bracket.step", b"STEP DATA")
    assert status == 201, res
    assert res["file"] == "bracket.step" and res["imported"]["count"] == 1 and res["import_error"] is None
    assert web.backend.docs["Doc0"]["objects"] == ["bracket.step"]
    # the model was saved after the import
    with open(web.store.model_path(pid)) as fh:
        assert json.load(fh) == ["bracket.step"]
    status, res = c.upload(pid, "bracket.step", b"v2", add=False)
    assert res["file"] == "bracket (2).step" and res["imported"] is None
    files = {f["name"]: f for f in res["files"]}
    assert files["bracket.step"]["imported"] and not files["bracket (2).step"]["imported"]
    assert files["bracket.step"]["source"] == "upload" and files["bracket.step"]["kind"] == "cad"

    status, headers, body = c.request("GET", "/api/projects/%s/files/bracket%%20(2).step" % pid)
    assert status == 200 and body == b"v2"
    assert "attachment" in headers["Content-Disposition"]
    for bad in ("..%2Fproject.json", "../project.json", ".hidden", "missing.step"):
        assert c.request("GET", "/api/projects/%s/files/%s" % (pid, bad))[0] == 404, bad

    status, res = c.json("POST", "/api/projects/%s/import?name=bracket%%20(2).step" % pid)
    assert status == 200 and res["imported"]["objects"] == ["bracket (2).step"]
    status, res = c.json("DELETE", "/api/projects/%s/files/bracket%%20(2).step" % pid)
    assert status == 200 and [f["name"] for f in res["files"]] == ["bracket.step"]


def test_drawings_in_the_file_list(web):
    c = web.client
    pid = new_project(c)
    folder = os.path.join(web.store.files_dir(pid), "drawings")
    os.makedirs(folder)
    for name, data in (("plate.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>'), ("plate.dxf", b"0\nEOF\n"),
                       ("plate.pdf", b"%PDF-1.4\n")):
        with open(os.path.join(folder, name), "wb") as fh:  # as export_drawing writes them
            fh.write(data)
    files = {f["name"]: f for f in c.json("GET", "/api/projects/" + pid)[1]["files"]}
    # DXF and SVG sheets are 2D files like uploaded ones (they can become sketches); a PDF is only a document
    assert {n: f["kind"] for n, f in files.items()} == {
        "drawings/plate.svg": "2d", "drawings/plate.dxf": "2d", "drawings/plate.pdf": "drawing"}
    assert all(f["source"] == "copilot" for f in files.values())
    status, headers, body = c.request("GET", "/api/projects/%s/files/drawings/plate.svg" % pid)
    assert status == 200 and headers["Content-Type"] == "image/svg+xml" and body.startswith(b"<svg")
    assert "sandbox" in headers["Content-Security-Policy"] and "attachment" in headers["Content-Disposition"]
    c.json("POST", "/api/projects/%s/import?name=drawings/plate.dxf" % pid)
    p = c.json("GET", "/api/projects/" + pid)[1]
    assert p["primary_file"] == "" and p["default_format"] == "step"  # a drawing never names the download


def test_upload_rejections(web):
    c = web.client
    pid = new_project(c)
    status, res = c.upload(pid, "notes.exe", b"x")
    assert status == 415 and ".step" in res["error"]
    assert c.upload(pid, "big.stl", b"x" * (64 * 1024 + 1))[0] == 413
    status, res = c.upload(pid, "broken.step", b"corrupt!")
    assert status == 201 and "cannot read broken.step" in res["import_error"]
    assert [f["name"] for f in res["files"]] == ["broken.step"]  # kept so the user can retry


def test_download_model(web):
    c = web.client
    pid = new_project(c, "My Bracket")
    status, res = c.json("GET", "/api/projects/%s/model?format=step" % pid)
    assert status == 409 and "empty" in res["error"]
    c.upload(pid, "flange.stp", b"STEP")
    assert c.json("GET", "/api/projects/" + pid)[1]["default_format"] == "step"
    status, headers, body = c.request("GET", "/api/projects/%s/model?format=step" % pid)
    assert status == 200 and body == b".step|flange.stp"
    assert headers["Content-Disposition"].startswith('attachment; filename="flange.stp"')  # keeps the uploaded name
    status, headers, body = c.request("GET", "/api/projects/%s/model?format=stl" % pid)
    assert body == b".stl|flange.stp" and 'filename="flange.stl"' in headers["Content-Disposition"]
    status, headers, body = c.request("GET", "/api/projects/%s/model?format=fcstd" % pid)
    assert 'filename="flange.FCStd"' in headers["Content-Disposition"]
    assert headers["X-Omitted-Meshes"] is None
    c.upload(pid, "scan ü.stl", b"solid")
    status, headers, body = c.request("GET", "/api/projects/%s/model?format=step" % pid)
    assert json.loads(urllib.parse.unquote(headers["X-Omitted-Meshes"])) == ["scan ü.stl"]
    assert c.json("GET", "/api/projects/%s/model?format=dwg" % pid)[0] == 400


def test_drawing_uploads_never_become_the_primary_file(web):
    c = web.client
    status, info = c.json("GET", "/api/info")
    assert {".dxf", ".svg"} <= set(info["upload_extensions"])
    pid = new_project(c, "Laser plate")
    status, res = c.upload(pid, "outline.dxf", b"0\nSECTION\n")
    assert status == 201 and res["import_error"] is None and res["imported"]["objects"] == ["outline.dxf"]
    status, res = c.upload(pid, "logo.SVG", b"<svg/>")
    files = {f["name"]: f for f in res["files"]}
    assert files["outline.dxf"]["kind"] == "2d" and files["logo.SVG"]["kind"] == "2d" and files["logo.SVG"]["imported"]
    p = c.json("GET", "/api/projects/" + pid)[1]
    assert p["primary_file"] == "" and p["default_format"] == "step"
    c.upload(pid, "plate.stp", b"STEP")
    p = c.json("GET", "/api/projects/" + pid)[1]
    assert p["primary_file"] == "plate.stp"  # the first 3D model is the download default
    status, headers, _ = c.request("GET", "/api/projects/%s/model?format=step" % pid)
    assert 'filename="plate.stp"' in headers["Content-Disposition"]


def test_download_names():
    p = Project("a" * 12, "Bracket v2 / final")
    assert download_name(p, "step") == "Bracket-v2-final.step"
    p.primary_file = "parts/Halter.IGS"
    assert download_name(p, "iges") == "Halter.IGS" and download_name(p, "3mf") == "Halter.3mf"
    assert content_disposition("Ø20 flange.step") == (
        "attachment; filename=\"_20 flange.step\"; filename*=UTF-8''%C3%9820%20flange.step")


def test_safe_filename():
    assert safe_filename("C:\\Users\\me\\part.step") == "part.step"
    assert safe_filename("../.././.bashrc.stl") == "bashrc.stl"
    assert safe_filename('a<b>:"c|?*.stl') == "a_b___c___.stl"
    assert safe_filename("Ø20 flange.step") == "Ø20 flange.step"
    assert len(safe_filename("x" * 300 + ".step")) == 120 and safe_filename("x" * 300 + ".step").endswith(".step")
    with pytest.raises(StoreError):
        safe_filename("...")


def test_tool_paths_stay_in_project_folder(tmp_path):
    root = tmp_path / "files"
    (root / "sub").mkdir(parents=True)
    ctx = SimpleNamespace(file_root=str(root))
    real = os.path.realpath(str(root))
    assert resolve_path(ctx, "out/part.stl") == os.path.join(real, "out", "part.stl")
    assert resolve_path(ctx, os.path.join(str(root), "a.step")) == os.path.join(real, "a.step")
    for bad in ("../x.step", "/etc/passwd", "~/x.step", "sub/../../x.step", ".", ""):
        with pytest.raises(ToolError):
            resolve_path(ctx, bad)
    try:
        os.symlink(str(tmp_path), str(root / "escape"))
    except (AttributeError, NotImplementedError, OSError):  # Windows without the right to make links
        return
    with pytest.raises(ToolError):
        resolve_path(ctx, "escape/x.step")


# ----------------------------------------------------------------------
# security
# ----------------------------------------------------------------------

def test_mutations_need_header_and_known_host(web):
    c = web.client
    assert c.json("POST", "/api/projects", {"name": "x"}, csrf=False) == (403, {"error": "missing X-OpenFillet header"})
    status, res = c.json("GET", "/api/projects", headers={"Host": "evil.example:8765"})
    assert status == 403 and "host" in res["error"]
    assert c.json("GET", "/api/projects", headers={"Host": "localhost:1234"})[0] == 200


def test_requests_from_other_web_pages_are_refused(web):
    c = web.client
    own = "http://127.0.0.1:%d" % web.httpd.server_address[1]
    for origin in ("http://evil.example", "http://127.0.0.1:1", "null", own.replace("http:", "ftp:"),
                   "http://127.0.0.1.evil.example:%d" % web.httpd.server_address[1]):
        status, res = c.json("POST", "/api/projects", {"name": "x"}, headers={"Origin": origin})
        assert status == 403 and "other web pages" in res["error"], origin
        status, res = c.json("PUT", "/api/settings", {"max_steps": 3}, headers={"Origin": origin})
        assert status == 403, origin
        assert c.json("GET", "/api/projects", headers={"Origin": origin})[0] == 403, origin
    # a DNS-rebound page whose Host and Origin agree is still refused by the host check
    status, res = c.json("POST", "/api/projects", {"name": "x"},
                         headers={"Host": "evil.example:80", "Origin": "http://evil.example"})
    assert status == 403 and "host" in res["error"]
    for site in ("cross-site", "same-site"):
        assert c.json("GET", "/api/projects", headers={"Sec-Fetch-Site": site})[0] == 403, site
        assert c.json("POST", "/api/projects", {"name": "x"}, headers={"Sec-Fetch-Site": site})[0] == 403, site

    # the app's own page
    assert c.json("POST", "/api/projects", {"name": "x"}, headers={"Origin": own, "Sec-Fetch-Site": "same-origin"})[0] == 201
    assert c.json("POST", "/api/projects", {"name": "y"}, headers={"Origin": own.upper()})[0] == 201
    assert c.json("GET", "/api/projects", headers={"Sec-Fetch-Site": "none"})[0] == 200  # typed into the address bar
    assert c.json("GET", "/api/projects", headers={"Host": "localhost", "Origin": "http://localhost:80"})[0] == 200
    # a link from elsewhere may still open the page itself (which then needs the session cookie)
    assert c.request("GET", "/", headers={"Sec-Fetch-Site": "cross-site"})[0] == 200


def test_a_refusal_reaches_a_client_that_is_still_sending(web):
    """A request is refused before its body is read. Closing the connection with the body unread resets
    it, and the client then reports a broken connection (on Windows above all) instead of the answer."""
    c = web.client
    body = b"x" * (4 * 1024 * 1024)
    for attempt in range(5):
        status, _, raw = c.request("POST", "/api/projects", data=body, headers={"Origin": "http://evil.example"})
        assert status == 403 and b"other web pages" in raw, attempt
        status, _, raw = c.request("PUT", "/api/settings", data=body, csrf=False)
        assert status == 403 and b"header" in raw, attempt


def test_static_files(web):
    c = web.client
    status, headers, body = c.request("GET", "/")
    assert status == 200 and b"OpenFillet" in body
    assert "script-src 'self'" in headers["Content-Security-Policy"]
    assert c.request("GET", "/static/app.js")[0] == 200
    assert c.request("GET", "/static/app.css")[2].startswith(b":root")
    assert c.request("GET", "/favicon.svg")[1]["Content-Type"] == "image/svg+xml"
    assert c.request("GET", "/static/..%2Fserver.py")[0] == 404
    assert c.request("GET", "/static/missing.js")[0] == 404


def test_desktop_engine_tells_the_page_the_apps_own_address(web):
    """As the desktop app's engine, the page learns where to reach the app when the engine hangs,
    and may connect there."""
    assert "control" not in web.client.json("GET", "/api/info")[1]
    assert "connect-src 'self';" in web.client.request("GET", "/")[1]["Content-Security-Policy"]
    control = {"url": "http://127.0.0.1:1234", "key": "k" * 40}
    httpd = make_server(web.service, "127.0.0.1", 0, control=control)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        c = Client("http://127.0.0.1:%d" % httpd.server_address[1])
        assert c.json("GET", "/api/info")[1]["control"] == control
        assert "connect-src 'self' http://127.0.0.1:1234;" in c.request("GET", "/")[1]["Content-Security-Policy"]
    finally:
        httpd.shutdown()
        httpd.server_close()


# ----------------------------------------------------------------------
# chat
# ----------------------------------------------------------------------

def test_chat_turn_runs_tools_on_freecad_thread_and_persists(web):
    c = web.client
    pid = new_project(c)
    c.upload(pid, "base.step", b"STEP")
    web.provider.script = [[ToolCall("t1", "add_object", {"name": "hole"})], "Added a **hole**."]
    events = c.chat(pid, "add a hole")
    kinds = [e["kind"] for e in events]
    assert kinds[0] == "user" and kinds[-1] == "done" and "turn_end" in kinds
    assert [e["seq"] for e in events] == list(range(len(events)))
    end = next(e for e in events if e["kind"] == "tool_end")
    assert end["state"] == "ok" and json.loads(end["result"]) == {"created": "hole"}
    assert "".join(e["text"] for e in events if e["kind"] == "text") == "Added a **hole**."
    assert events[-1]["status"] == "done" and [f["name"] for f in events[-1]["files"]] == ["base.step"]

    # FreeCAD work only ever ran on the worker thread
    assert web.backend.threads == {"openfillet-freecad"}
    # the model saw the document and the project files; manage_document is not offered on the web
    first = web.provider.requests[0][0].content[0].text
    assert "objects: base.step" in first and "Project files (relative paths" in first and "base.step" in first
    with open(web.store.model_path(pid)) as fh:
        assert json.load(fh) == ["base.step", "tool:hole"]

    p = c.json("GET", "/api/projects/" + pid)[1]
    assert [e["kind"] for e in p["transcript"]] == ["user", "tool", "assistant"]
    assert p["transcript"][1]["state"] == "ok" and p["turn"] is None

    # replay: a reconnecting browser gets the remaining events again
    turn = web.service._runtimes[pid].turn
    replay = c.stream(pid, turn.id, since=3)
    assert replay[0]["seq"] == 3 and replay[-1]["kind"] == "done"
    assert c.request("GET", "/api/projects/%s/events?turn=nope" % pid)[0] == 404


def test_manage_document_is_disabled(web):
    pid = new_project(web.client)
    web.provider.script = [[ToolCall("t1", "manage_document", {})], "ok"]
    events = web.client.chat(pid, "open another file")
    end = next(e for e in events if e["kind"] == "tool_end")
    assert end["state"] == "error" and "unknown tool" in end["result"]


def test_python_approval_flow(web):
    c = web.client
    pid = new_project(c)
    answers = iter(["deny", "run", "always"])

    def answer(ev):
        if ev["kind"] == "approval_request":
            assert ev["code"] == "print(1)" and ev["description"] == "prints"
            status, _ = c.json("POST", "/api/projects/%s/approve" % pid, {"id": ev["id"], "decision": next(answers)})
            assert status == 200

    call = ToolCall("p", "danger", {"code": "print(1)", "description": "prints"})
    web.provider.script = [[call], "skipped", [call], "ran", [call], "ran", [call], "ran again"]
    states = []
    for _ in range(4):
        events = c.chat(pid, "go", on_event=answer)
        states.append(next(e for e in events if e["kind"] == "tool_end")["state"])
        requests = [e for e in events if e["kind"] == "approval_request"]
        assert len(requests) == (1 if len(states) <= 3 else 0)  # "always" skips the question afterwards
    assert states == ["declined", "ok", "ok", "ok"]
    assert c.json("POST", "/api/projects/%s/approve" % pid, {"id": "x", "decision": "run"})[0] == 404
    assert c.json("POST", "/api/projects/%s/approve" % pid, {"id": "x", "decision": "maybe"})[0] == 400


def blocking(request, on_event, cancel):
    cancel.wait(10)
    raise CancelledError("cancelled")


def test_stop_busy_and_upload_during_turn(web):
    c = web.client
    pid = new_project(c)
    web.provider.script = [blocking]
    status, data = c.json("POST", "/api/projects/%s/chat" % pid, {"message": "long job"})
    assert status == 202
    deadline = time.time() + 5
    while not web.provider.requests and time.time() < deadline:
        time.sleep(0.01)
    assert c.json("GET", "/api/projects/" + pid)[1]["turn"] == {"id": data["turn"]}
    assert c.json("GET", "/api/projects")[1]["projects"][0]["busy"] is True
    assert c.json("POST", "/api/projects/%s/chat" % pid, {"message": "again"})[0] == 409
    assert c.json("POST", "/api/projects/%s/undo" % pid)[0] == 409
    assert c.json("DELETE", "/api/projects/" + pid)[0] == 409
    status, res = c.upload(pid, "late.stl", b"solid")
    assert status == 201 and "working on this project" in res["import_error"]
    assert c.json("POST", "/api/projects/%s/stop" % pid) == (200, {"stopping": True})
    events = c.stream(pid, data["turn"])
    assert next(e for e in events if e["kind"] == "turn_end")["status"] == "cancelled"
    assert events[-1]["status"] == "cancelled"
    assert c.json("POST", "/api/projects/%s/stop" % pid) == (200, {"stopping": False})
    # the stopped turn's flag is gone: a ribbon command afterwards (Slice) is not stopped by it
    ctx = web.httpd.app.service._rt(pid).ctx
    assert ctx is not None and "cancel" not in ctx.state


def test_a_turn_is_saved_before_its_tools_run(web):
    """If FreeCAD hangs in a tool (and the desktop app ends it) or crashes, the restarted engine shows
    the conversation up to that tool, answered as not finished, and the copilot can go on from there."""
    c = web.client
    pid = new_project(c)
    seen = {}

    def look(request, on_event, cancel):  # the next model call: the tool has run by now
        with open(web.store.conversation_path(pid)) as fh:
            seen["saved"] = fh.read()
        return ChatResponse(Message("assistant", [TextBlock("Added the rib.")]), STOP_END)

    web.provider.script = [[ToolCall("t1", "add_object", {"name": "rib"})], look]
    c.chat(pid, "add a rib")
    assert [(e["kind"], e.get("state")) for e in web.new_service().transcript(pid)] == [
        ("user", None), ("tool", "ok"), ("assistant", None)]

    # as saved while the tool ran: what a restarted engine finds
    web.store.save_conversation(pid, seen["saved"])
    service = web.new_service()
    entries = service.transcript(pid)
    assert [(e["kind"], e.get("state")) for e in entries] == [("user", None), ("tool", "error")]
    assert "the CAD engine stopped while this tool was running" in entries[1]["result"]
    web.httpd.app.service = service
    web.provider.script = ["Let me check the model first."]
    web.provider.requests.clear()
    c.chat(pid, "go on")
    history = web.provider.requests[0]
    assert history[1].tool_calls[0].id == "t1"
    result = history[2].tool_results[0]
    assert result.tool_call_id == "t1" and result.is_error and "do not retry" in result.text
    assert history[2].content[-1].text == "go on"


def test_undo_reset_and_restart(web):
    c = web.client
    pid = new_project(c)
    web.provider.script = [[ToolCall("t1", "add_object", {"name": "rib"})], "done"]
    c.chat(pid, "add a rib")
    status, res = c.json("POST", "/api/projects/%s/undo" % pid)
    assert status == 200 and res["undone"] == 1
    with open(web.store.model_path(pid)) as fh:
        assert json.load(fh) == []  # saved after the undo

    # a restarted server continues the saved conversation
    service = web.new_service()
    assert [e["kind"] for e in service.transcript(pid)] == ["user", "tool", "assistant"]
    web.httpd.app.service = service
    web.provider.script = ["hello again"]
    web.provider.requests.clear()
    c.chat(pid, "still there?")
    history = web.provider.requests[0]
    assert len(history) == 5 and history[1].tool_calls[0].name == "add_object"

    assert c.json("POST", "/api/projects/%s/reset" % pid) == (200, {"reset": True})
    assert c.json("GET", "/api/projects/" + pid)[1]["transcript"] == []
    assert not os.path.exists(web.store.conversation_path(pid))


def test_compact_conversation(web):
    c = web.client
    pid = new_project(c)
    web.provider.script = [[ToolCall("t1", "add_object", {"name": "rib"})], "done", "second answer"]
    c.chat(pid, "add a rib")
    c.chat(pid, "anything else?")
    web.provider.script = ["## Goal\nA bracket with a rib (tool:rib)."]
    status, data = c.json("POST", "/api/projects/%s/compact" % pid)
    assert status == 202
    events = c.stream(pid, data["turn"])
    assert events[0]["kind"] == "status" and events[0]["state"] == "compacting"
    compacted = next(e for e in events if e["kind"] == "compacted")
    assert compacted["changed"] and compacted["summarized_turns"] == 2 and compacted["error"] is None
    assert events[-1]["kind"] == "done" and events[-1]["status"] == "done"

    # saved in format 2 with the checkpoint; the transcript still shows the whole conversation
    with open(web.store.conversation_path(pid)) as fh:
        saved = json.load(fh)
    assert saved["format"] == 2 and saved["meta"]["checkpoint"]["upto"] == 6 and len(saved["messages"]) == 6
    transcript = c.json("GET", "/api/projects/" + pid)[1]["transcript"]
    assert [e["kind"] for e in transcript] == ["user", "tool", "assistant", "user", "assistant"]

    # the model now sees the summary instead of the earlier turns, also after a restart
    for service in (web.service, web.new_service()):
        web.httpd.app.service = service
        web.provider.script = ["ok"]
        web.provider.requests.clear()
        c.chat(pid, "next")
        first = web.provider.requests[0][0]
        assert first.content[0].text.startswith("<conversation_summary>") and "tool:rib" in first.content[0].text
        assert first.content[-1].text == "next"


def test_compact_with_nothing_to_compact(web):
    c = web.client
    pid = new_project(c)
    status, data = c.json("POST", "/api/projects/%s/compact" % pid)
    events = c.stream(pid, data["turn"])
    assert [e["kind"] for e in events] == ["compacted", "done"] and not events[0]["changed"]
    assert not os.path.exists(web.store.conversation_path(pid))


def test_missing_api_key_is_reported(web):
    c = web.client
    pid = new_project(c)
    c.json("PATCH", "/api/projects/" + pid, {"profile": web.settings.profiles[1].id})
    status, res = c.json("POST", "/api/projects/%s/chat" % pid, {"message": "hi"})
    assert status == 400 and "ANTHROPIC_API_KEY" in res["error"]
    assert c.json("POST", "/api/projects/%s/chat" % pid, {"message": "  "})[0] == 400


def test_transcript_entries():
    msgs = [
        Message("user", [TextBlock("<freecad_context>x</freecad_context>"), TextBlock("make it")]),
        Message("assistant", [TextBlock("Sure."), ToolCall("a", "add_object", {"name": "x"}),
                              ToolCall("b", "danger", {"code": "1"})]),
        Message("user", [ToolResult("a", "add_object", [TextBlock("{}")]),
                         ToolResult("b", "danger", [TextBlock("The user did not approve running danger.")], True)]),
        Message("assistant", [TextBlock("Done.")]),
    ]
    entries = transcript_entries(msgs)
    assert [(e["kind"], e.get("state")) for e in entries] == [
        ("user", None), ("assistant", None), ("tool", "ok"), ("tool", "declined"), ("assistant", None)]
    assert entries[0]["text"] == "make it"


def test_cli_serve_needs_freecad(monkeypatch, capsys):
    import openfillet.cli as cli

    monkeypatch.delitem(sys.modules, "FreeCAD", raising=False)  # as from the installed command
    monkeypatch.setattr(cli, "find_freecad", lambda: False)
    monkeypatch.setattr(cli, "run_in_freecad", lambda args, argv: 7)  # without FreeCAD: run again inside it
    assert cli.main(["serve", "--port", "0"]) == 7
    monkeypatch.setenv("OPENFILLET_ENGINE_ARGS", "[]")  # already inside the FreeCAD it started: no loop
    assert cli.main(["serve", "--port", "0"]) == 2
    assert "FreeCAD could not be imported" in capsys.readouterr().err


# ----------------------------------------------------------------------
# 3D view: mesh, selection, camera
# ----------------------------------------------------------------------

def test_results_endpoint_for_the_3d_view(web):
    """GET /results: the last analysis coloured on its part, or null; ETag / 304 while it is the same."""
    c = web.client
    pid = new_project(c)
    url = "/api/projects/%s/results" % pid
    status, headers, raw = c.request("GET", url)  # a backend without analysis results
    assert status == 200 and json.loads(raw) == {"result": None} and headers["ETag"] == '"none"'
    kept = {}
    web.backend.results = lambda ctx: kept.get("result")
    assert c.json("GET", url) == (200, {"result": None})
    kept["result"] = {"id": 5, "object": "Box", "title": "Von Mises stress", "lo": 0.0, "hi": 10.0}
    status, headers, raw = c.request("GET", url)
    assert status == 200 and json.loads(raw)["result"]["title"] == "Von Mises stress"
    etag = headers["ETag"]
    assert c.request("GET", url, headers={"If-None-Match": etag})[0] == 304
    kept["result"] = dict(kept["result"], id=6)  # a new analysis
    assert c.request("GET", url, headers={"If-None-Match": etag})[0] == 200
    assert c.json("GET", "/api/projects/nope/results")[0] == 404


def test_mesh_endpoint_etag_gzip_and_updates(web):
    c = web.client
    pid = new_project(c)
    status, headers, data = c.gzip_json("/api/projects/%s/mesh" % pid)
    assert status == 200 and data["objects"] == [] and data["bounds"] is None
    c.upload(pid, "bracket.step", b"STEP")
    status, headers, data = c.gzip_json("/api/projects/%s/mesh" % pid)
    assert status == 200 and headers["Content-Encoding"] == "gzip" and headers["Vary"] == "Accept-Encoding"
    etag = headers["ETag"]
    assert etag.startswith('"') and [o["name"] for o in data["objects"]] == ["bracket.step"]
    assert data["objects"][0]["label"] == "BRACKET.STEP" and data["objects"][0]["faces"] == 6
    # unchanged: 304 without a body; plain JSON without gzip
    status, headers, raw = c.request("GET", "/api/projects/%s/mesh" % pid, headers={"If-None-Match": etag})
    assert status == 304 and raw == b"" and headers["ETag"] == etag
    status, headers, raw = c.request("GET", "/api/projects/%s/mesh" % pid)
    assert headers.get("Content-Encoding") is None and json.loads(raw)["key"] == etag.strip('"')
    # a turn that changes the model changes the mesh
    web.provider.script = [[ToolCall("t1", "add_object", {"name": "rib"})], "done"]
    c.chat(pid, "add a rib")
    status, headers, data = c.gzip_json("/api/projects/%s/mesh" % pid, {"If-None-Match": etag})
    assert status == 200 and headers["ETag"] != etag
    assert [o["name"] for o in data["objects"]] == ["bracket.step", "tool:rib"]
    assert c.request("GET", "/api/projects/%s/mesh" % pid, headers={"If-None-Match": headers["ETag"]})[0] == 304
    # and undo changes it back
    c.json("POST", "/api/projects/%s/undo" % pid)
    assert c.request("GET", "/api/projects/%s/mesh" % pid, headers={"If-None-Match": etag})[0] == 304
    assert web.backend.threads == {"openfillet-freecad"}
    assert c.request("GET", "/api/projects/zzzzzzzzzzzz/mesh")[0] == 404


def test_damaged_model_restored_from_newest_good_backup(web):
    """A model that cannot be opened is set aside (never deleted) and the newest backup that opens takes
    its place; the user is told in the tree (fetched when the project opens) and in the project."""
    c = web.client
    pid = new_project(c)
    folder = web.store.project_dir(pid)
    model = web.store.model_path(pid)
    with open(model, "w") as fh:
        fh.write('["bracket.step", "tool:ri')  # cut short
    for name, content, age in [("model.20260101-000000.FCBak", '["old"]', 300),
                               ("model.20260102-000000.FCBak", '["bracket.step"]', 200),
                               ("model.20260103-000000.FCBak", "garbage", 100)]:  # newest, but unusable
        path = os.path.join(folder, name)
        with open(path, "w") as fh:
            fh.write(content)
        os.utime(path, (time.time() - age, time.time() - age))
    status, tree = c.json("GET", "/api/projects/%s/tree" % pid)
    assert status == 200 and [n["name"] for n in tree["objects"]] == ["bracket.step"]
    notice, = tree["notices"]
    assert "model.20260102-000000.FCBak" in notice and "could not be opened" in notice
    names = sorted(os.listdir(folder))
    damaged = [n for n in names if n.startswith("model.damaged-") and n.endswith(".FCStd")]
    assert len(damaged) == 1 and damaged[0] in notice
    with open(os.path.join(folder, damaged[0])) as fh:
        assert fh.read() == '["bracket.step", "tool:ri'
    assert "model.20260103-000000.FCBak.damaged" in names  # tried, set aside (FreeCAD would rotate it away)
    assert "model.20260101-000000.FCBak" in names and "model.20260102-000000.FCBak" in names
    with open(model) as fh:
        assert json.load(fh) == ["bracket.step"]
    assert c.json("GET", "/api/projects/%s" % pid)[1]["notices"] == [notice]


def test_damaged_model_without_backup_starts_empty_and_keeps_it(web):
    c = web.client
    pid = new_project(c)
    model = web.store.model_path(pid)
    with open(model, "w") as fh:
        fh.write("not a model")
    status, tree = c.json("GET", "/api/projects/%s/tree" % pid)
    assert status == 200 and tree["objects"] == []
    notice, = tree["notices"]
    assert "no backup" in notice and "empty model" in notice
    folder = web.store.project_dir(pid)
    damaged = [n for n in os.listdir(folder) if n.startswith("model.damaged-")]
    assert len(damaged) == 1 and damaged[0] in notice
    with open(os.path.join(folder, damaged[0])) as fh:
        assert fh.read() == "not a model"
    # the project works again: the copilot's changes are saved in a new model.FCStd
    web.provider.script = [[ToolCall("t1", "add_object", {"name": "rib"})], "done"]
    c.chat(pid, "add a rib")
    with open(model) as fh:
        assert json.load(fh) == ["tool:rib"]


def test_check_fcstd(tmp_path):
    import zipfile

    from openfillet.web.store import check_fcstd

    path = str(tmp_path / "m.FCStd")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Document.xml", '<Document><Objects Count="2" Dependencies="1"></Objects></Document>')
        zf.writestr("Box.Shape.brp", "x" * 5000)
    assert check_fcstd(path) == 2
    with open(path, "rb") as fh:
        data = fh.read()
    for bad in (data[: len(data) // 2], b"", b"hello"):
        with open(path, "wb") as fh:
            fh.write(bad)
        with pytest.raises(ValueError, match="damaged"):
            check_fcstd(path)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("other.txt", "x")
    with pytest.raises(ValueError, match="Document.xml"):
        check_fcstd(path)


def test_tree_endpoint_etag_and_updates(web):
    c = web.client
    pid = new_project(c)
    status, headers, raw = c.request("GET", "/api/projects/%s/tree" % pid)
    data = json.loads(raw)
    assert status == 200 and data["objects"] == [] and data["count"] == 0
    assert headers["ETag"] == '"%s"' % data["key"] and headers["Cache-Control"] == "no-cache"
    c.upload(pid, "bracket.step", b"STEP")
    status, data = c.json("GET", "/api/projects/%s/tree" % pid)
    assert status == 200 and [(n["name"], n["label"], n["icon"], n["visible"]) for n in data["objects"]] == \
        [("bracket.step", "BRACKET.STEP", "solid", True)]
    etag = '"%s"' % data["key"]
    status, headers, raw = c.request("GET", "/api/projects/%s/tree" % pid, headers={"If-None-Match": etag})
    assert status == 304 and raw == b"" and headers["ETag"] == etag
    # a turn that adds a feature: it holds the upload it was made from
    web.provider.script = [[ToolCall("t1", "add_object", {"name": "rib"})], "done"]
    c.chat(pid, "add a rib")
    status, data = c.json("GET", "/api/projects/%s/tree" % pid)
    assert '"%s"' % data["key"] != etag and data["count"] == 2
    assert [n["name"] for n in data["objects"]] == ["tool:rib"]
    assert [n["name"] for n in data["objects"][0]["children"]] == ["bracket.step"]
    # undo brings the first tree back
    c.json("POST", "/api/projects/%s/undo" % pid)
    assert c.request("GET", "/api/projects/%s/tree" % pid, headers={"If-None-Match": etag})[0] == 304
    assert web.backend.threads == {"openfillet-freecad"}
    assert c.request("GET", "/api/projects/zzzzzzzzzzzz/tree")[0] == 404


def test_properties_of_objects_faces_and_edges(web):
    c = web.client
    pid = new_project(c)
    c.upload(pid, "bracket.step", b"STEP")
    url = "/api/projects/%s/properties" % pid
    status, data = c.json("GET", url + "?object=bracket.step")
    assert status == 200 and (data["object"], data["label"], data["element"]) == ("bracket.step", "BRACKET.STEP", None)
    assert [s["id"] for s in data["sections"]] == ["group:Base"]
    status, data = c.json("GET", url + "?object=%s&element=Face6" % urllib.parse.quote("bracket.step"))
    assert status == 200 and data["element"] == "Face6" and data["sections"][0]["id"] == "element"
    # what is gone, or never was, is "not found"; malformed requests never reach FreeCAD
    status, data = c.json("GET", url + "?object=bracket.step&element=Face7")
    assert status == 404 and data["error"] == "there is no Face7"
    status, data = c.json("GET", url + "?object=gone")
    assert status == 404 and data["error"] == "gone is not in the model any more"
    calls = web.backend.property_calls
    assert c.json("GET", url)[0] == 400
    assert c.json("GET", url + "?object=" + "x" * 201)[0] == 400
    status, data = c.json("GET", url + "?object=bracket.step&element=Solid1")
    assert status == 400 and "not a face, edge or vertex name" in data["error"]
    assert web.backend.property_calls == calls == 4
    assert c.request("GET", "/api/projects/zzzzzzzzzzzz/properties?object=x")[0] == 404
    assert c.request("POST", url + "?object=bracket.step")[0] == 405
    assert web.backend.threads == {"openfillet-freecad"}


def test_chat_with_selection_and_camera(web):
    c = web.client
    pid = new_project(c)
    c.upload(pid, "bracket.step", b"STEP")
    web.provider.script = ["Filleted."]
    selection = [{"object": "bracket.step", "elements": ["Edge3", "Face1", "Edge3"]}]
    camera = {"direction": [0, 0, 1], "up": [0, 1, 0], "center": [1, 2, 3], "height": 50}
    events = c.chat(pid, "fillet these edges by 1 mm", selection=selection, camera=camera)
    # the model sees what was picked, in the FreeCAD panel's format (with the label)
    context = web.provider.requests[0][0].content[0].text
    assert 'User selection: bracket.step "BRACKET.STEP": Edge3, Face1' in context
    assert events[0]["selection"] == [{"object": "bracket.step", "label": "BRACKET.STEP", "elements": ["Edge3", "Face1"]}]
    ctx = web.service._runtimes[pid].ctx
    assert ctx.state["selection"][0]["elements"] == ["Edge3", "Face1"]
    assert ctx.state["camera"] == {"direction": [0.0, 0.0, 1.0], "up": [0.0, 1.0, 0.0], "center": [1.0, 2.0, 3.0],
                                   "height": 50.0}
    # the saved transcript shows the selection with the message
    entry = c.json("GET", "/api/projects/" + pid)[1]["transcript"][0]
    assert entry["selection"] == [{"object": "bracket.step", "label": "BRACKET.STEP", "elements": ["Edge3", "Face1"]}]

    # the next message without a selection clears it
    web.provider.script = ["ok"]
    c.chat(pid, "thanks")
    assert ctx.state["selection"] == [] and "User selection" not in web.provider.requests[1][-1].content[0].text

    # selections that do not match the model are refused before the turn starts
    for bad, status in (([{"object": "bracket.step", "elements": ["Edge99"]}], 409),
                        ([{"object": "gone", "elements": []}], 409),
                        ([{"object": "bracket.step", "elements": ["Wire1"]}], 400),
                        ({"object": "x"}, 400), ([{"elements": ["Face1"]}], 400)):
        res = c.json("POST", "/api/projects/%s/chat" % pid, {"message": "go", "selection": bad})
        assert res[0] == status, (bad, res)
    res = c.json("POST", "/api/projects/%s/chat" % pid, {"message": "go", "selection": [{"object": "gone"}]})
    assert "Pick the faces or edges again" in res[1]["error"]
    assert c.json("POST", "/api/projects/%s/chat" % pid, {"message": "go", "camera": {"direction": [0, 0, 0],
                                                                                      "up": [0, 0, 1]}})[0] == 400
    assert c.json("GET", "/api/projects/" + pid)[1]["turn"] is None


def command_registry(disabled=()):
    """make_registry plus stand-ins for three of the ribbon's commands."""
    reg = make_registry(disabled)

    @reg.tool("fillet", "round edges", {"object": string("o"), "edges": {"type": "array", "items": {"type": "string"}},
                                        "radius": {"type": "number"}}, required=["object", "radius"], mutates=True)
    def fillet(ctx, a):
        if a["radius"] > 5:
            raise ToolError("the radius is too large for these edges")
        ctx.backend.docs[ctx.backend.active]["objects"].append("tool:fillet")
        return {"created": {"name": "Fillet", "label": "Fillet"}, "edges": len(a.get("edges") or [])}

    @reg.tool("measure", "measure", {"a": string("a"), "b": string("b")}, required=["a"])
    def measure(ctx, a):
        ctx.backend.record()
        return {"reference": a["a"], "length": 12.5}

    @reg.tool("set_appearance", "colour", {"objects": {"type": "array", "items": {"type": "string"}},
                                           "color": {"type": "array", "items": {"type": "number"}}},
              required=["objects"])  # like the real one: no undo step
    def set_appearance(ctx, a):
        objs = ctx.backend.docs[ctx.backend.active]["objects"]
        objs[0] += " (red)"
        return {"updated": a["objects"]}

    return reg


def test_toolbar_commands(web):
    c = web.client
    pid = new_project(c)
    c.upload(pid, "block.step", b"STEP")
    web.service.registry_factory = command_registry
    url = "/api/projects/%s/command" % pid

    def model():
        with open(web.store.model_path(pid)) as fh:
            return json.load(fh)

    # an inspection answers without changing (or saving) anything
    assert c.json("POST", url, {"tool": "measure", "args": {"a": "block.step:Edge1"}}) == (
        200, {"tool": "measure", "changed": False, "result": {"reference": "block.step:Edge1", "length": 12.5}})

    # a change runs without a model set up, is saved, and is what "Undo turn" reverts
    status, res = c.json("POST", url, {"tool": "fillet", "args": {"object": "block.step", "edges": ["Edge1"],
                                                                  "radius": "2"}})  # coerced like a model's call
    assert status == 200 and res["changed"] is True and res["result"]["created"]["name"] == "Fillet"
    assert model() == ["block.step", "tool:fillet"]
    assert web.backend.threads == {"openfillet-freecad"}
    assert c.json("POST", "/api/projects/%s/undo" % pid)[1]["undone"] == 1
    assert model() == ["block.step"] and web.service._runtimes[pid].commands == []

    # a failing command reports the tool's message and leaves the model alone
    status, res = c.json("POST", url, {"tool": "fillet", "args": {"object": "block.step", "radius": 9}})
    assert status == 422 and res["error"] == "the radius is too large for these edges"
    assert model() == ["block.step"]

    # a colour has no FreeCAD undo step of its own, but it is a version like any change: Undo reverts it (the
    # copilot, which had not heard of it yet, never will) and Redo brings it back (and the copilot hears of it)
    c.json("POST", url, {"tool": "fillet", "args": {"object": "block.step", "radius": 1}})
    status, res = c.json("POST", url, {"tool": "set_appearance", "args": {"objects": ["block.step"], "color": [1, 0, 0]}})
    assert status == 200 and res["changed"] is True
    assert model() == ["block.step (red)", "tool:fillet"]
    assert c.json("POST", "/api/projects/%s/undo" % pid)[1]["undone"] == 1
    assert model() == ["block.step", "tool:fillet"]
    assert web.service._runtimes[pid].commands == ["fillet(object=block.step, radius=1) -> created Fillet"]
    assert c.json("POST", "/api/projects/%s/redo" % pid)[1]["redone"] == 1
    assert model() == ["block.step (red)", "tool:fillet"]

    # only the ribbon's commands, with valid arguments
    for body in ({"tool": "danger", "args": {"code": "1"}}, {"tool": "run_python", "args": {}}, {"tool": None},
                 {"tool": "fillet", "args": ["block.step"]}, {"tool": "fillet", "args": {"object": "block.step"}},
                 {"tool": "fillet", "args": {"object": "block.step", "radius": "big"}}):
        assert c.json("POST", url, body)[0] == 400, body
    assert c.json("POST", url, {"tool": "shell", "args": {}})[0] == 404  # not in this registry
    assert c.json("POST", url, {"tool": "measure", "args": {"a": "x"}}, csrf=False)[0] == 403

    # the copilot hears of the changes made since its last turn, once
    c.json("POST", url, {"tool": "fillet", "args": {"object": "block.step", "edges": ["Edge1", "Edge3"], "radius": 2}})
    web.provider.script = ["I see the fillet.", "ok"]
    c.chat(pid, "what changed?")
    context = web.provider.requests[0][0].content[0].text
    assert ('Changes the user made with the toolbar since your last turn: fillet(object=block.step, radius=1) -> '
            'created Fillet; set_appearance(objects=["block.step"], color=[1, 0, 0]); '
            'fillet(object=block.step, edges=["Edge1", "Edge3"], radius=2) -> created Fillet') in context
    assert "version history" not in context  # nothing it has not heard of was undone
    c.chat(pid, "and now?")
    assert COMMANDS_PREFIX not in web.provider.requests[1][-1].content[0].text

    # not while the copilot works on the project
    web.provider.script = [blocking]
    status, data = c.json("POST", "/api/projects/%s/chat" % pid, {"message": "long job"})
    deadline = time.time() + 5
    while len(web.provider.requests) < 3 and time.time() < deadline:
        time.sleep(0.01)
    assert c.json("POST", url, {"tool": "measure", "args": {"a": "block.step"}})[0] == 409
    c.json("POST", "/api/projects/%s/stop" % pid)
    c.stream(pid, data["turn"])


def test_describe_command():
    from openfillet.web.service import describe_command

    assert describe_command("hole", {"object": "Body", "face": "Face6", "positions": [[1, 2, 3]], "through_all": True,
                                     "depth": None, "model_thread": False}, {"created": {"name": "Hole"}}) == \
        'hole(object=Body, face=Face6, positions=[[1, 2, 3]], through_all=True) -> created Hole'
    assert describe_command("delete_objects", {"objects": ["Box", "Cut"]}, {"deleted": ["Box", "Cut"]}) == \
        'delete_objects(objects=["Box", "Cut"]) -> deleted Box, Cut'
    assert describe_command("extrude", {"profile": "Sketch"}, {"created": "Pad"}) == 'extrude(profile=Sketch) -> created Pad'
    assert len(describe_command("set_material", {"objects": ["x" * 50] * 20}, {})) <= 400
    assert describe_command("set_material", {"objects": ["A"], "material": "PLA\n\x1b[2Jnew"}, {}) == \
        'set_material(objects=["A"], material=PLA [2Jnew)'


def test_clean_selection_and_camera():
    assert clean_selection(None) == [] and clean_selection([]) == []
    assert clean_selection([{"object": "A", "elements": ["Face1"]}, {"object": "A", "elements": ["Edge2", "Face1"]},
                            {"object": " B "}]) == [{"object": "A", "elements": ["Face1", "Edge2"]},
                                                    {"object": "B", "elements": []}]
    for bad in ("Face1", [{"object": "A", "elements": "Face1"}], [{"object": "A", "elements": ["Face0"]}],
                [{"object": "A", "elements": ["Edge1; rm"]}], [{"object": "x" * 201}],
                [{"object": "A", "elements": ["Face%d" % i for i in range(1, 1100)]}]):
        with pytest.raises(StoreError):
            clean_selection(bad)
    assert clean_camera(None) is None
    assert clean_camera({"direction": [1, -1, 1], "up": [0, 0, 1]}) == {
        "direction": [1.0, -1.0, 1.0], "up": [0.0, 0.0, 1.0], "center": None, "height": 0.0}
    for bad in ("x", {"direction": [1, 0], "up": [0, 0, 1]}, {"direction": [1, 0, float("nan")], "up": [0, 0, 1]},
                {"direction": [1, 0, 0], "up": [0, 0, 1], "height": -1}, {"direction": [True, 0, 0], "up": [0, 0, 1]}):
        with pytest.raises(StoreError):
            clean_camera(bad)


def test_page_loads_the_viewer(web):
    status, headers, body = web.client.request("GET", "/")
    assert b'src="/static/viewer.js"' in body and b'id="viewer"' in body
    status, headers, body = web.client.request("GET", "/static/viewer.js")
    assert status == 200 and b"window.CopilotViewer" in body
    # the strict policy stays: no remote scripts, no inline code, no eval
    assert headers["Content-Security-Policy"].startswith("default-src 'self'")
    assert "script-src 'self';" in headers["Content-Security-Policy"] and "unsafe" not in headers["Content-Security-Policy"]
    assert set(re.findall(rb"https?://[^\"' ]+", body)) <= {b"http://www.w3.org/2000/svg"}  # nothing remote
    # the view's geometry (viewmath.js) loads before the viewer, the layout (layout.js) before the app
    status, headers, page = web.client.request("GET", "/")
    assert page.index(b"/static/viewmath.js") < page.index(b"/static/viewer.js")
    assert page.index(b"/static/layout.js") < page.index(b"/static/app.js")
    for name, exported in (("viewmath.js", b"CopilotViewMath"), ("layout.js", b"CopilotLayout")):
        status, headers, body = web.client.request("GET", "/static/" + name)
        assert status == 200 and exported in body
        assert not re.findall(rb"https?://", body)


def test_page_loads_the_ribbon(web):
    status, headers, body = web.client.request("GET", "/")
    assert b'src="/static/ribbon.js"' in body and b'id="ribbon"' in body
    # ribbon.js defines the ribbon before app.js starts it
    assert body.index(b"/static/ribbon.js") < body.index(b"/static/app.js")
    status, headers, body = web.client.request("GET", "/static/ribbon.js")
    assert status == 200 and b"window.CopilotRibbon" in body
    assert set(re.findall(rb"https?://[^\"' ]+", body)) == {b"http://www.w3.org/2000/svg"}  # nothing remote
    # every tool the ribbon runs is one the server lets it run
    from openfillet.web.service import COMMAND_TOOLS
    used = set(re.findall(rb'(?:tool: |exec\()"([a-z_]+)"', body))
    assert used and {u.decode() for u in used} <= set(COMMAND_TOOLS)


# ----------------------------------------------------------------------
# search (Ctrl+K): the catalog of what the copilot can do
# ----------------------------------------------------------------------

def test_feature_catalog_names_every_tool():
    from openfillet.web.features import BACKGROUND_TOOLS, FEATURES

    tools = {t.name for t in build_registry()}
    named = {t for f in FEATURES for t in f.tools}
    assert named <= tools, "features name tools that do not exist: %s" % sorted(named - tools)
    assert BACKGROUND_TOOLS <= tools, sorted(BACKGROUND_TOOLS - tools)
    # a new tool needs a search entry (or a place in BACKGROUND_TOOLS)
    assert tools - named - BACKGROUND_TOOLS == set(), sorted(tools - named - BACKGROUND_TOOLS)
    assert not named & BACKGROUND_TOOLS
    ids = [f.id for f in FEATURES]
    assert len(ids) == len(set(ids))
    for f in FEATURES:
        assert f.title and f.summary and f.keywords and f.tools and f.category
        assert f.prompt.strip() == f.prompt and f.prompt[-1] in ".?", f.id


def test_features_endpoint_follows_settings(web):
    c = web.client
    status, data = c.json("GET", "/api/features")
    assert status == 200 and data == {"features": []}  # the test registry has none of the CAD tools

    web.service.registry_factory = build_registry
    web.settings.disabled_tools = ["fillet", "export_drawing"]
    status, data = c.json("GET", "/api/features")
    assert status == 200
    by_id = {f["id"]: f for f in data["features"]}
    assert set(by_id) >= {"fillet", "holes", "drawing", "python"}
    assert by_id["holes"]["enabled"] and by_id["holes"]["off"] == []
    assert not by_id["fillet"]["enabled"] and by_id["fillet"]["off"] == ["fillet"]
    assert not by_id["drawing"]["enabled"] and by_id["drawing"]["off"] == ["export_drawing"]
    assert "hole" in by_id["holes"]["keywords"] and "countersunk" in by_id["holes"]["keywords"]
    assert by_id["fillet"]["prompt"] and by_id["fillet"]["category"] == "Modify"

    # a feature whose tool this app does not offer is not listed at all
    web.service.registry_factory = lambda disabled=(): build_registry(["hole"])
    status, data = c.json("GET", "/api/features")
    assert "holes" not in {f["id"] for f in data["features"]}


def test_page_loads_the_search(web):
    status, headers, body = web.client.request("GET", "/")
    assert b'src="/static/search.js"' in body and b'id="search-open"' in body and b'id="search-dialog"' in body
    status, headers, body = web.client.request("GET", "/static/search.js")
    assert status == 200 and b"window.CopilotSearch" in body
    assert b"http://" not in body and b"https://" not in body


# ----------------------------------------------------------------------
# view tools without a GUI
# ----------------------------------------------------------------------

class HeadlessCtx(ToolContext):
    Gui = None

    def __init__(self, browser=False):
        super().__init__()
        if browser:
            self.state["browser_view"] = True


def test_view_tools_without_gui(monkeypatch):
    from openfillet.llm.types import ImageBlock
    from openfillet.scene import tessellate
    from openfillet.scene.png import decode_png
    from openfillet.tools.document_tools import _selection
    from tests.test_scene import cube

    reg = build_registry()
    # set_view needs a view the user looks at: the browser viewer counts, a bare headless session does not
    assert "set_view" not in [t.name for t in reg.specs(gui_available=HeadlessCtx().view_available)]
    assert "set_view" in [t.name for t in reg.specs(gui_available=HeadlessCtx(browser=True).view_available)]
    res = reg.execute(ToolCall("v", "set_view", {"view": "top"}), HeadlessCtx())
    assert res.is_error and "3D view" in res.text
    ctx = HeadlessCtx(browser=True)
    res = reg.execute(ToolCall("v", "set_view", {"view": "top"}), ctx)
    assert not res.is_error and json.loads(res.text)["shown_in"] == "the user's browser"
    assert ctx.state["camera"]["direction"] == [0.0, 0.0, 1.0] and ctx.state["camera"]["height"] == 0.0

    # capture_view renders on the server
    monkeypatch.setattr(tessellate, "require_scene", lambda ctx, *a: Scene([cube()], coarseness=4.0,
                                                                           max_triangles=10))
    res = reg.execute(ToolCall("c", "capture_view", {"view": "current", "width": 300, "height": 256}), ctx)
    assert not res.is_error, res.text
    data = json.loads(res.text)
    assert data["rendered"] == "on the server" and "coarser" in data["notes"][0]
    (image,) = res.images
    assert isinstance(image, ImageBlock) and image.media_type == "image/png"
    assert decode_png(base64.b64decode(image.data))[:2] == (300, 256)
    res = reg.execute(ToolCall("c", "capture_view", {"view": "front", "keep_view": True}), ctx)
    assert ctx.state["camera"]["direction"] == [0.0, -1.0, 0.0]

    # get_selection returns what the browser sent
    ctx.state["selection"] = [{"object": "Pad", "label": "Bracket", "elements": ["Edge3"]}]
    assert _selection(ctx) == ctx.state["selection"] and _selection(HeadlessCtx()) == []
