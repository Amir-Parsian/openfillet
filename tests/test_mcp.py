"""MCP server: protocol, stdio transport, Streamable HTTP endpoint and the --connect relay (no FreeCAD needed)."""

import base64
import io
import json
import os
import stat
import subprocess
import sys
import textwrap
import threading
import urllib.error
import urllib.request

import pytest

from openfillet.cli import build_parser
from openfillet.llm.types import ImageBlock
from openfillet.mcp import connect
from openfillet.mcp.http import decode_header_value, encode_header_value, endpoint_url, make_http_server
from openfillet.mcp.server import (
    CONTEXT_URI,
    LEGACY_VERSIONS,
    META_CLIENT_CAPABILITIES,
    META_SERVER_INFO,
    META_VERSION,
    MODERN_VERSIONS,
    McpServer,
    copilot_prompt,
    serve_stdio,
    server_instructions,
)
from openfillet.tools import ToolContext, ToolError, ToolOutput, ToolRegistry, build_registry
from openfillet.tools.registry import boolean, num, string

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODERN = MODERN_VERSIONS[0]


# ----------------------------------------------------------------------
# fakes
# ----------------------------------------------------------------------

class FakeCtx(ToolContext):
    def __init__(self, gui=False):
        super().__init__()
        self.gui_available = gui
        self.objects = []


def fake_registry():
    reg = ToolRegistry()

    @reg.tool("measure", "Measure an object.", {"object": string("Object name.")}, required=["object"])
    def measure(ctx, a):
        if a["object"] not in ctx.objects:
            raise ToolError("no object named %r. Objects: %s" % (a["object"], ", ".join(ctx.objects)))
        return {"object": a["object"], "volume": 1000.0}

    @reg.tool("create_primitive", "Create a box.", {"size": num("Edge length.", minimum=0)}, required=["size"],
              mutates=True)
    def create_primitive(ctx, a):
        ctx.objects.append("Box")
        return {"created": "Box", "size": a["size"]}

    @reg.tool("crash", "Has a bug.", {})
    def crash(ctx, a):
        raise RuntimeError("boom")

    @reg.tool("capture_view", "Screenshot.", {}, requires_gui=True)
    def capture_view(ctx, a):
        return ToolOutput({"captured": "iso"}, [ImageBlock("UE5H", "image/png")])

    @reg.tool("delete_objects", "Delete.", {"objects": string("Names.")}, mutates=True)
    def delete_objects(ctx, a):
        return "OK"

    @reg.tool("export_file", "Export.", {"path": string("Path."), "overwrite": boolean("Replace.", default=False)})
    def export_file(ctx, a):
        return {"exported": a.get("path")}

    @reg.tool("run_python", "Run code.", {"code": string("Code.")}, required=["code"], mutates=True, risky=True)
    def run_python(ctx, a):
        return {"result": repr(eval(a["code"]))}

    return reg


def make_server(gui=False, **kw):
    ctx = FakeCtx(gui)
    kw.setdefault("context_builder", lambda: "<freecad_context>\nobjects: %s\n</freecad_context>" % ", ".join(ctx.objects))
    kw.setdefault("prompt_builder", lambda: "You are OpenFillet.")
    kw.setdefault("instructions", "Use the tools.")
    kw.setdefault("log", lambda text: None)
    return McpServer(fake_registry(), ctx, **kw)


def run_stdio(server, *messages):
    """Feed messages (dicts or raw strings) through the stdio loop; return the parsed output lines."""
    lines = [m if isinstance(m, str) else json.dumps(m) for m in messages]
    out = io.BytesIO()
    serve_stdio(server, io.BytesIO(("\n".join(lines) + "\n").encode("utf-8")), out)
    raw = out.getvalue().decode("utf-8")
    assert raw == "" or raw.endswith("\n")
    return [json.loads(line) for line in raw.splitlines()]


def req(rid, method, params=None, modern=False):
    msg = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None or modern:
        msg["params"] = dict(params or {})
    if modern:
        msg["params"]["_meta"] = {META_VERSION: MODERN, META_CLIENT_CAPABILITIES: {},
                                  "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"}}
    return msg


def call(rid, name, arguments=None, modern=False):
    return req(rid, "tools/call", {"name": name, "arguments": arguments or {}}, modern)


INIT = req(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                             "clientInfo": {"name": "inspector", "version": "1"}})


# ----------------------------------------------------------------------
# protocol
# ----------------------------------------------------------------------

def test_handshake_and_version_negotiation():
    server = make_server()
    out = run_stdio(server, INIT, {"jsonrpc": "2.0", "method": "notifications/initialized"}, req(2, "ping"),
                    req(3, "initialize", {"protocolVersion": "1999-01-01"}))
    assert [m["id"] for m in out] == [1, 2, 3]  # the notification gets no reply
    init = out[0]["result"]
    assert init["protocolVersion"] == "2025-06-18"
    assert init["capabilities"] == {"tools": {}, "resources": {}, "prompts": {}}
    assert init["serverInfo"]["name"] == "openfillet" and init["serverInfo"]["version"]
    assert init["instructions"] == "Use the tools."
    assert out[1]["result"] == {}  # the official SDK requires exactly {} for a legacy ping
    assert out[2]["result"]["protocolVersion"] == LEGACY_VERSIONS[0]  # unsupported: the newest we implement


def test_tools_list_hides_gui_and_risky_tools_and_annotates():
    out = run_stdio(make_server(), INIT, req(2, "tools/list"))
    tools = {t["name"]: t for t in out[1]["result"]["tools"]}
    assert list(tools) == ["measure", "create_primitive", "crash", "delete_objects", "export_file"]
    assert tools["measure"]["inputSchema"] == fake_registry().get("measure").parameters
    assert tools["measure"]["annotations"] == {"title": "Measure", "readOnlyHint": True, "openWorldHint": False}
    assert tools["create_primitive"]["title"] == "Create primitive"
    assert tools["create_primitive"]["annotations"]["readOnlyHint"] is False
    assert tools["create_primitive"]["annotations"]["destructiveHint"] is False
    assert tools["delete_objects"]["annotations"]["destructiveHint"] is True
    # export_file has no undo transaction but writes (and may overwrite) files
    assert tools["export_file"]["annotations"]["readOnlyHint"] is False
    assert tools["export_file"]["annotations"]["destructiveHint"] is True

    allowed = run_stdio(make_server(gui=True, allow_risky=True), req(1, "tools/list"))[0]["result"]["tools"]
    names = [t["name"] for t in allowed]
    assert "capture_view" in names and "run_python" in names
    python = [t for t in allowed if t["name"] == "run_python"][0]["annotations"]
    assert python == {"title": "Run Python", "readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}


def test_builtin_tools_list_matches_the_agent():
    """Headless: every tool except set_view (it needs the user's 3D view) and, without --allow-python, run_python.
    capture_view is offered: without the GUI it renders the model in software."""
    reg = build_registry()
    server = McpServer(reg, FakeCtx(), log=lambda t: None)
    listed = run_stdio(server, req(1, "tools/list"))[0]["result"]["tools"]
    expected = [s for s in reg.specs(gui_available=False) if s.name != "run_python"]
    assert [t["name"] for t in listed] == [s.name for s in expected]
    assert {"set_view", "run_python"}.isdisjoint(t["name"] for t in listed)
    assert "capture_view" in [t["name"] for t in listed]
    hints = {t["name"]: t["annotations"] for t in listed}
    for name in ("export_file", "export_2d", "export_drawing", "bill_of_materials"):  # can overwrite files
        assert hints[name]["readOnlyHint"] is False and hints[name]["destructiveHint"] is True, name
    for name in ("get_document_info", "measure", "mass_properties", "check_interference", "capture_view"):
        assert hints[name]["readOnlyHint"] is True, name
    assert hints["hole"]["readOnlyHint"] is False and hints["hole"]["destructiveHint"] is False
    assert all(t["inputSchema"] == s.parameters and t["description"] == s.description for t, s in zip(listed, expected))
    with_python = McpServer(reg, FakeCtx(), allow_risky=True, log=lambda t: None)
    assert "run_python" in [t.name for t in with_python.tools()]


def test_exploded_and_board_views_are_offered():
    """An MCP client shows an assembly exploded, on a board or assembled again with the tool that the
    ribbon's Explode, Board and Assemble buttons run."""
    server = McpServer(build_registry(), FakeCtx(), log=lambda t: None)
    listed = {t["name"]: t for t in run_stdio(server, req(1, "tools/list"))[0]["result"]["tools"]}
    tool = listed["explode_assembly"]
    props = tool["inputSchema"]["properties"]
    assert props["layout"]["enum"] == ["exploded", "board"] and props["layout"]["default"] == "exploded"
    assert props["board"]["type"] == "boolean" and props["collapse"]["type"] == "boolean"
    assert "board" in tool["description"] and "collapse=true" in tool["description"]
    assert tool["annotations"]["readOnlyHint"] is False and tool["annotations"]["destructiveHint"] is False
    # a layout it does not have is refused with the choices, before FreeCAD is asked
    out = run_stdio(server, call(2, "explode_assembly", {"layout": "tray"}))[0]["result"]
    assert out["isError"] and "exploded" in out["content"][0]["text"] and "board" in out["content"][0]["text"]


def test_tool_calls():
    server = make_server(gui=True)
    out = run_stdio(
        server,
        call(1, "create_primitive", {"size": "20"}),  # coerced like for the agent
        call(2, "measure", {"object": "Box"}),
        call(3, "measure", {"object": "Nope"}),
        call(4, "measure", {}),
        call(5, "measure", {"object": "Box", "bogus": 1}),
        call(6, "crash"),
        call(7, "capture_view"),
        call(8, "no_such_tool"),
        call(9, "run_python", {"code": "1"}),
        req(10, "tools/call", {"name": "measure", "arguments": [1, 2]}),
        req(11, "tools/call", {"name": "measure"}),
    )
    by_id = {m["id"]: m for m in out}
    ok = by_id[1]["result"]
    assert ok["isError"] is False and json.loads(ok["content"][0]["text"]) == {"created": "Box", "size": 20.0}
    assert json.loads(by_id[2]["result"]["content"][0]["text"])["volume"] == 1000.0
    err = by_id[3]["result"]
    assert err["isError"] is True and err["content"] == [{"type": "text", "text": "Error: no object named 'Nope'. Objects: Box"}]
    assert by_id[4]["result"]["isError"] and "missing required parameter" in by_id[4]["result"]["content"][0]["text"]
    assert by_id[5]["result"]["isError"] and "unknown parameter" in by_id[5]["result"]["content"][0]["text"]
    crash = by_id[6]["result"]
    assert crash["isError"] and "RuntimeError: boom" in crash["content"][0]["text"]
    image = by_id[7]["result"]
    assert image["content"][1] == {"type": "image", "data": "UE5H", "mimeType": "image/png"}
    assert json.loads(image["content"][0]["text"]) == {"captured": "iso"}
    assert by_id[8]["error"]["code"] == -32602 and "Unknown tool: no_such_tool" in by_id[8]["error"]["message"]
    assert by_id[9]["error"]["code"] == -32602 and "--allow-python" in by_id[9]["error"]["message"]
    assert by_id[10]["error"]["code"] == -32602
    assert by_id[11]["result"]["isError"]  # no arguments at all: the tool reports what is missing


def test_gui_only_tool_in_headless_server_is_unknown_with_hint():
    out = run_stdio(make_server(gui=False), call(1, "capture_view"))
    assert out[0]["error"]["code"] == -32602 and "--connect" in out[0]["error"]["message"]


def test_resources_and_prompts():
    server = make_server()
    server.ctx.objects.append("Box")
    out = run_stdio(server, req(1, "resources/list"), req(2, "resources/read", {"uri": CONTEXT_URI}),
                    req(3, "resources/read", {"uri": "freecad://nope"}), req(4, "resources/templates/list"),
                    req(5, "prompts/list"), req(6, "prompts/get", {"name": "openfillet"}),
                    req(7, "prompts/get", {"name": "other"}))
    by_id = {m["id"]: m for m in out}
    assert [r["uri"] for r in by_id[1]["result"]["resources"]] == [CONTEXT_URI]
    contents = by_id[2]["result"]["contents"]
    assert contents == [{"uri": CONTEXT_URI, "mimeType": "text/plain",
                         "text": "<freecad_context>\nobjects: Box\n</freecad_context>"}]
    # legacy clients get only the fields of their protocol version (no resultType, ttlMs, cacheScope, _meta)
    assert all(set(m["result"]) & {"resultType", "ttlMs", "cacheScope", "_meta"} == set() for m in out if "result" in m)
    assert by_id[3]["error"]["code"] == -32002  # legacy client: the code before 2026-07-28
    assert by_id[4]["result"]["resourceTemplates"] == []
    assert [p["name"] for p in by_id[5]["result"]["prompts"]] == ["openfillet"]
    messages = by_id[6]["result"]["messages"]
    assert messages == [{"role": "user", "content": {"type": "text", "text": "You are OpenFillet."}}]
    assert by_id[7]["error"]["code"] == -32602


def test_errors_and_odd_messages():
    out = run_stdio(
        make_server(),
        "this is not json",
        "",
        req(1, "no/such/method"),
        {"jsonrpc": "2.0", "method": "no/such/notification"},
        {"jsonrpc": "1.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": None, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": [1]},
        {"jsonrpc": "2.0", "id": 4, "result": {}},  # a response: ignored
        [req(5, "ping"), {"jsonrpc": "2.0", "method": "notifications/initialized"}, req(6, "ping")],
        [],
    )
    assert out[0]["error"]["code"] == -32700 and out[0]["id"] is None
    assert out[1]["id"] == 1 and out[1]["error"]["code"] == -32601
    assert out[2]["error"]["code"] == -32600
    assert out[3]["error"]["code"] == -32600
    assert out[4]["id"] == 3 and out[4]["error"]["code"] == -32602
    assert [m["id"] for m in out[5]] == [5, 6]
    assert out[6]["error"]["code"] == -32600
    assert len(out) == 7


def test_modern_stateless_requests():
    server = make_server()
    out = run_stdio(
        server,
        req(1, "server/discover", modern=True),
        req(2, "tools/list", modern=True),
        call(3, "create_primitive", {"size": 5}, modern=True),
        req(4, "resources/read", {"uri": "freecad://nope"}, modern=True),
        {"jsonrpc": "2.0", "id": 5, "method": "tools/list", "params": {"_meta": {META_VERSION: "2030-01-01",
                                                                                 META_CLIENT_CAPABILITIES: {}}}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/list", "params": {"_meta": {META_VERSION: MODERN}}},
        req(7, "subscriptions/listen", modern=True),
        req(8, "resources/read", {"uri": CONTEXT_URI}, modern=True),
    )
    by_id = {m["id"]: m for m in out}
    discover = by_id[1]["result"]
    assert discover["supportedVersions"] == [MODERN]
    assert discover["capabilities"]["tools"] == {} and discover["instructions"] == "Use the tools."
    assert discover["resultType"] == "complete" and discover["cacheScope"] == "private" and discover["ttlMs"] > 0
    assert discover["_meta"][META_SERVER_INFO]["name"] == "openfillet"
    listed = by_id[2]["result"]
    assert listed["resultType"] == "complete" and listed["ttlMs"] > 0 and listed["_meta"][META_SERVER_INFO]
    assert by_id[3]["result"]["isError"] is False and by_id[3]["result"]["resultType"] == "complete"
    assert "ttlMs" not in by_id[3]["result"]  # tool results are not cacheable
    assert by_id[4]["error"]["code"] == -32602  # resource not found since 2026-07-28
    assert by_id[5]["error"]["code"] == -32022
    assert by_id[5]["error"]["data"] == {"supported": [MODERN] + list(LEGACY_VERSIONS), "requested": "2030-01-01"}
    assert by_id[6]["error"]["code"] == -32602 and META_CLIENT_CAPABILITIES in by_id[6]["error"]["message"]
    assert by_id[7]["error"]["code"] == -32601
    assert by_id[8]["result"]["ttlMs"] == 0 and by_id[8]["result"]["cacheScope"] == "private"


def test_executor_runs_tools_and_context():
    calls = []

    class Recorder:
        def call(self, fn, *args):
            calls.append(getattr(fn, "__name__", "?"))
            return fn(*args)

    server = make_server(executor=Recorder())
    run_stdio(server, call(1, "create_primitive", {"size": 1}), req(2, "resources/read", {"uri": CONTEXT_URI}),
              req(3, "prompts/get", {"name": "openfillet"}))
    assert calls == ["execute", "<lambda>", "<lambda>"]


def test_registry_listing_matches_the_package():
    """server.json (the official MCP Registry's entry) agrees with the README, the version and the CLI.

    The registry finds servers by name only, so the name carries "freecad"; it proves the PyPI package is
    ours by the ``mcp-name`` line in the README that PyPI publishes."""
    import re

    with open(os.path.join(ROOT, "server.json"), encoding="utf-8") as fh:
        entry = json.load(fh)
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
        readme = fh.read()
    with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as fh:
        version = re.search(r'^version = "([^"]+)"', fh.read(), re.M).group(1)
    name = entry["name"]
    assert re.match(r"^io\.github\.Amir-Parsian/[a-zA-Z0-9._-]+$", name) and "freecad" in name
    assert re.findall(r"mcp-name: (\S+)", readme) == [name]
    assert len(entry["description"]) <= 100 and len(entry["title"]) <= 100  # the schema's limits
    assert entry["version"] == version
    (package,) = entry["packages"]
    assert (package["registryType"], package["identifier"], package["version"]) == ("pypi", "openfillet", version)
    args = package["packageArguments"]
    assert args[0] == {"type": "positional", "value": "mcp"}
    for arg in args[1:]:  # every named argument is one that `openfillet mcp` takes
        parsed = build_parser().parse_args(["mcp", arg["name"], "value"])
        assert getattr(parsed, arg["name"].lstrip("-").replace("-", "_")) == "value"
    from openfillet.desktop.freecad import ENV_VAR
    assert [v["name"] for v in package["environmentVariables"]] == [ENV_VAR]
    registry = build_registry()
    offered = [s for s in registry.specs(gui_available=False) if not registry.get(s.name).risky]
    assert len(offered) >= 100, "the description says 100+ tools"


def test_guidance_texts():
    text = server_instructions("1.0.2", gui=False, root="/work/cad")
    assert "FreeCAD 1.0.2" in text and "freecad://context" in text and "/work/cad" in text
    # what tool search shows first: when to use the server, in the words a request would use
    assert text.startswith("OpenFillet: CAD tools for FreeCAD. Use them when the user wants to design")
    assert all(word in text for word in ("STEP", "STL", "3D printing", "drawings", "sheet metal", "assembly",
                                         "FEM", "CFD"))
    prompt = copilot_prompt("1.0.2", "Always use PartDesign.", gui=True)
    assert "You are OpenFillet" in prompt and "freecad://context" in prompt
    assert prompt.rstrip().endswith("Always use PartDesign.")  # the user's instructions come last


# ----------------------------------------------------------------------
# the CLI and stdout hygiene
# ----------------------------------------------------------------------

def test_cli_parser():
    args = build_parser().parse_args(["mcp", "--open", "a.FCStd", "--save", "b.FCStd", "--root", "dir",
                                      "--allow-python", "--disable", "fillet", "--disable", "shell"])
    assert (args.open, args.save, args.root, args.allow_python, args.disable, args.connect) == (
        "a.FCStd", "b.FCStd", "dir", True, ["fillet", "shell"], None)
    assert build_parser().parse_args(["mcp", "--connect"]).connect == ""
    assert build_parser().parse_args(["mcp", "--connect", "x.json"]).connect == "x.json"


@pytest.mark.parametrize("groups, there, gone", [
    ("cam,recognition", {"generate_lathe_program", "recognize_features", "extrude"}, {"analyze_stress", "create_drawing"}),
    ("core", {"extrude", "export_file"}, {"generate_toolpaths", "thread"}),
])
def test_only_the_groups_asked_for(groups, there, gone, monkeypatch):
    import openfillet.mcp.server as server
    from openfillet import cli

    seen = {}
    monkeypatch.setattr(cli, "_freecad_importable", lambda quiet_stdout=False: True)
    monkeypatch.setattr(server, "claim_stdout", lambda: None)
    monkeypatch.setattr(server, "run_headless", lambda *a, **k: seen.update(k) or 0)
    assert cli.main(["mcp", "--groups", groups, "--disable", "fillet"]) == 0
    names = set(build_registry(seen["disabled"]).names())
    assert there <= names and not gone & names and "fillet" not in names


FAKE_FREECAD = '''
import os, sys
print("FreeCAD banner on import")            # Python-level noise
os.write(1, b"C++ noise on import\\n")        # C-level noise straight to the stdout descriptor

GuiUp = False

class _Doc:
    Name = Label = "Copilot"
    FileName = ""
    UndoMode = 1
    Objects = []
    def recompute(self):
        os.write(1, b"OCCT: recompute statistics\\n")
    def saveAs(self, path):
        self.FileName = path
        with open(path, "w") as fh:
            fh.write("saved")

ActiveDocument = None

def newDocument(name):
    global ActiveDocument
    ActiveDocument = _Doc()
    return ActiveDocument

def listDocuments():
    return {"Copilot": ActiveDocument}

def Version():
    return ["1", "0", "2"]

def getUserAppDataDir():
    return os.environ["FAKE_USER_DATA"]

class Console:
    @staticmethod
    def PrintMessage(text):
        sys.__stdout__.write(text)
        sys.__stdout__.flush()
'''


def test_cli_stdout_carries_only_protocol_messages(tmp_path):
    """`python -m openfillet mcp` with a noisy fake FreeCAD: every stray print ends up on stderr."""
    fake = tmp_path / "fakefc"
    fake.mkdir()
    (fake / "FreeCAD.py").write_text(textwrap.dedent(FAKE_FREECAD))
    env = dict(os.environ, FREECAD_LIB=str(fake), FAKE_USER_DATA=str(tmp_path / "data"),
               OPENFILLET_CONFIG=str(tmp_path / "config.json"), PYTHONPATH=ROOT)
    saved = tmp_path / "out.FCStd"
    messages = [INIT, req(2, "tools/list"), call(3, "recompute"), call(4, "get_document_info"),
                req(5, "resources/read", {"uri": CONTEXT_URI})]
    proc = subprocess.run([sys.executable, "-m", "openfillet", "mcp", "--save", str(saved)],
                          input="".join(json.dumps(m) + "\n" for m in messages).encode(), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, cwd=str(tmp_path))
    stdout, stderr = proc.stdout.decode(), proc.stderr.decode()
    assert proc.returncode == 0, stderr
    replies = [json.loads(line) for line in stdout.splitlines()]  # fails on any non-JSON line
    assert [r["id"] for r in replies] == [1, 2, 3, 4, 5]
    assert "run_python" not in [t["name"] for t in replies[1]["result"]["tools"]]
    assert "FreeCAD banner on import" in stderr and "C++ noise on import" in stderr
    assert "OCCT: recompute statistics" in stderr
    assert saved.read_text() == "saved"


def test_cli_rejects_bad_options(tmp_path):
    env = dict(os.environ, PYTHONPATH=ROOT, OPENFILLET_CONFIG=str(tmp_path / "c.json"))
    for argv, message in ((["--connect", "--root", "x"], "cannot be combined with --connect"),
                          (["--root", str(tmp_path / "missing")], "is not a folder")):
        proc = subprocess.run([sys.executable, "-m", "openfillet", "mcp"] + argv, input=b"", env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        assert proc.returncode == 2 and proc.stdout == b"" and message in proc.stderr.decode()


# ----------------------------------------------------------------------
# Streamable HTTP
# ----------------------------------------------------------------------

TOKEN = "t" * 43


@pytest.fixture
def http_server():
    server = make_server(gui=True)
    httpd = make_http_server(server, TOKEN, "127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield server, endpoint_url(httpd)
    httpd.shutdown()
    httpd.server_close()


def post(url, message, token=TOKEN, headers=None, method="POST"):
    data = None if message is None else (message if isinstance(message, bytes) else json.dumps(message).encode())
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    request.add_header("Accept", "application/json, text/event-stream")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    for k, v in (headers or {}).items():
        request.add_header(k, v)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as resp:
            body = resp.read()
            return resp.status, (json.loads(body) if body else None), resp.headers
    except urllib.error.HTTPError as exc:
        body = exc.read()
        return exc.code, (json.loads(body) if body else None), exc.headers


def modern_headers(method, name=None):
    h = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if name is not None:
        h["Mcp-Name"] = encode_header_value(name)
    return h


def test_http_legacy_client(http_server):
    _, url = http_server
    status, body, _ = post(url, INIT)
    assert status == 200 and body["result"]["protocolVersion"] == "2025-06-18"
    status, body, _ = post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                           headers={"MCP-Protocol-Version": "2025-06-18"})
    assert status == 202 and body is None
    status, body, _ = post(url, call(2, "create_primitive", {"size": 3}), headers={"MCP-Protocol-Version": "2025-06-18"})
    assert status == 200 and body["result"]["isError"] is False
    status, body, _ = post(url, call(3, "capture_view"), headers={"MCP-Protocol-Version": "2025-06-18"})
    assert body["result"]["content"][1]["type"] == "image"
    status, body, _ = post(url, req(4, "ping"), headers={"MCP-Protocol-Version": "2001-01-01"})
    assert status == 400 and body["error"]["code"] == -32022


def test_http_modern_client(http_server):
    _, url = http_server
    status, body, _ = post(url, req(1, "server/discover", modern=True), headers=modern_headers("server/discover"))
    assert status == 200 and body["result"]["supportedVersions"][0] == MODERN
    msg = call(2, "create_primitive", {"size": 3}, modern=True)
    status, body, _ = post(url, msg, headers=modern_headers("tools/call", "create_primitive"))
    assert status == 200 and body["result"]["isError"] is False
    status, body, _ = post(url, msg, headers=modern_headers("tools/call", "measure"))
    assert status == 400 and body["error"]["code"] == -32020 and "Mcp-Name" in body["error"]["message"]
    status, body, _ = post(url, msg, headers={"MCP-Protocol-Version": MODERN, "Mcp-Method": "tools/call"})
    assert status == 400 and body["error"]["code"] == -32020 and "missing" in body["error"]["message"]
    status, body, _ = post(url, req(3, "tools/list", modern=True), headers=modern_headers("tools/list"))
    assert status == 200
    status, body, _ = post(url, req(4, "no/such", modern=True), headers=modern_headers("no/such"))
    assert status == 404 and body["error"]["code"] == -32601
    bad = req(5, "tools/list", modern=True)
    bad["params"]["_meta"][META_VERSION] = "2030-01-01"
    status, body, _ = post(url, bad, headers={"MCP-Protocol-Version": "2030-01-01", "Mcp-Method": "tools/list"})
    assert status == 400 and body["error"]["code"] == -32022
    status, body, _ = post(url, req(6, "tools/list"), headers=modern_headers("tools/list"))
    assert status == 400 and body["error"]["code"] == -32020  # modern header, legacy body


def test_http_security(http_server):
    _, url = http_server
    assert post(url, req(1, "ping"), token=None)[0] == 401
    status, _, headers = post(url, req(1, "ping"), token="wrong")
    assert status == 401 and headers["WWW-Authenticate"].startswith("Bearer")
    assert post(url, req(1, "ping"), headers={"Origin": "https://evil.example"})[0] == 403
    assert post(url, req(1, "ping"), headers={"Origin": "http://localhost:6274"})[0] == 200
    assert post(url, req(1, "ping"), headers={"Host": "evil.example"})[0] == 403
    assert post(url.replace("/mcp", "/other"), req(1, "ping"))[0] == 404
    status, _, headers = post(url, None, method="GET")
    assert status == 405 and headers["Allow"] == "POST"
    assert post(url, None, method="DELETE")[0] == 405
    status, body, _ = post(url, b"{nope")
    assert status == 400 and body["error"]["code"] == -32700
    with pytest.raises(ValueError):
        make_http_server(make_server(), TOKEN, "0.0.0.0", 0)


def test_http_refusal_reaches_a_client_that_is_still_sending(http_server):
    """The endpoint refuses before it reads the message; the client gets the reason, not a broken connection."""
    _, url = http_server
    big = b"x" * (4 * 1024 * 1024)
    for attempt in range(5):
        status, body, _ = post(url, big, token="wrong")
        assert status == 401 and "bearer token" in body["error"]["message"], attempt
        status, body, _ = post(url, big, headers={"Origin": "https://evil.example"})
        assert status == 403 and "web pages" in body["error"]["message"], attempt
    status, body, _ = post(url, b"x" * (17 * 1024 * 1024))  # more than the endpoint reads
    assert status == 413 and "too large" in body["error"]["message"]


def test_header_value_encoding():
    for value in ("create_primitive", "freecad://context", "Grüße", " padded ", "a\nb", "=?base64?x?="):
        encoded = encode_header_value(value)
        assert all(0x20 <= ord(c) <= 0x7E for c in encoded)
        assert decode_header_value(encoded) == value
    assert encode_header_value("measure") == "measure"
    assert decode_header_value("=?base64?###?=") is None
    assert decode_header_value("=?base64?" + base64.b64encode(b"x").decode() + "?=") == "x"


# ----------------------------------------------------------------------
# the connection file and the --connect relay
# ----------------------------------------------------------------------

def test_connection_file(tmp_path, monkeypatch):
    path = str(tmp_path / "FreeCAD" / "v1-1" / "openfillet" / "mcp.json")
    token = connect.new_token()
    connect.write_connection(path, "http://127.0.0.1:8766/mcp", token)
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert connect.stored_token(path) == token
    assert connect.read_connection(path)["url"] == "http://127.0.0.1:8766/mcp"
    assert connect.stored_token(str(tmp_path / "missing.json")) is None

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.delenv(connect.CONNECTION_ENV, raising=False)
    if sys.platform != "darwin":
        assert connect.find_connection_file() == path
    monkeypatch.setenv(connect.CONNECTION_ENV, str(tmp_path / "elsewhere.json"))
    assert connect.find_connection_file() == str(tmp_path / "elsewhere.json")
    assert connect.connection_path() == str(tmp_path / "elsewhere.json")

    text = connect.client_setup("http://127.0.0.1:8766/mcp", token, path)
    assert "claude mcp add --transport http" in text and "Bearer " + token in text
    stdio = json.loads(text[text.index("{"):])
    assert stdio["mcpServers"]["freecad"]["args"] == ["-m", "openfillet", "mcp", "--connect", path]
    assert stdio["mcpServers"]["freecad"]["env"]["PYTHONPATH"] == ROOT


def relay_lines(connection_file, *messages):
    lines = [m if isinstance(m, str) else json.dumps(m) for m in messages]
    out = io.BytesIO()
    connect.relay(io.BytesIO(("\n".join(lines) + "\n").encode()), out, connection_file)
    return [json.loads(line) for line in out.getvalue().decode().splitlines()]


def test_relay_to_the_gui_endpoint(http_server, tmp_path):
    server, url = http_server
    path = str(tmp_path / "mcp.json")
    connect.write_connection(path, url, TOKEN)
    out = relay_lines(
        path,
        INIT,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        req(2, "tools/list"),
        call(3, "create_primitive", {"size": 2}),
        call(4, "capture_view"),
        "not json",
        req(5, "server/discover", modern=True),
        call(6, "measure", {"object": "Box"}, modern=True),
        req(7, "no/such", modern=True),
    )
    by_id = {m["id"]: m for m in out}
    assert by_id[1]["result"]["protocolVersion"] == "2025-06-18"
    assert "capture_view" in [t["name"] for t in by_id[2]["result"]["tools"]]
    assert by_id[3]["result"]["isError"] is False and server.ctx.objects == ["Box"]
    assert by_id[4]["result"]["content"][1]["type"] == "image"
    assert by_id[None]["error"]["code"] == -32700
    assert by_id[5]["result"]["supportedVersions"][0] == MODERN
    assert by_id[6]["result"]["isError"] is False  # the relay set the Mcp-* headers the body needs
    assert by_id[7]["error"]["code"] == -32601
    assert len(out) == 8


def test_relay_explains_problems(tmp_path, http_server):
    _, url = http_server
    missing = relay_lines(str(tmp_path / "none.json"), req(1, "ping"), {"jsonrpc": "2.0", "method": "x"})
    assert len(missing) == 1 and missing[0]["id"] == 1 and "MCP server" in missing[0]["error"]["message"]

    path = str(tmp_path / "mcp.json")
    connect.write_connection(path, "http://127.0.0.1:9/mcp", TOKEN)  # nothing listens on port 9
    down = relay_lines(path, req(2, "tools/list"))
    assert down[0]["id"] == 2 and "not reachable" in down[0]["error"]["message"]

    connect.write_connection(path, url, "wrong-token-" + "x" * 30)
    rejected = relay_lines(path, req(3, "tools/list"))
    assert rejected[0]["id"] == 3 and "rejected the token" in rejected[0]["error"]["message"]

    connect.write_connection(path, "http://example.com/mcp", TOKEN)
    remote = relay_lines(path, req(4, "tools/list"))
    assert "refusing" in remote[0]["error"]["message"]


def test_parse_sse():
    body = 'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n: keep-alive\n\n' \
           'data: {"jsonrpc":"2.0","id":1,\ndata: "result":{}}\n\n'
    assert connect.parse_sse(body) == [{"jsonrpc": "2.0", "method": "notifications/progress"},
                                       {"jsonrpc": "2.0", "id": 1, "result": {}}]
