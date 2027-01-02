"""A scripted stand-in for a model: an OpenAI-compatible Chat Completions server on localhost.

It answers a few benchmark tasks with fixed sequences of real tool calls (some steps read the
previous tool results, as a model would), streamed in the OpenAI SSE format. With it the whole
benchmark path - provider adapter, HTTP client, agent loop, FreeCAD tools, measuring, checks,
reports and cassettes - runs without an API key. It is not a model: it only knows these tasks.

Used by ``tests/freecad/test_bench_freecad.py`` and to (re)record ``bench/cassettes``::

    FREECAD_LIB=/path/to/freecad/lib python tests/scripted_model.py --record bench/cassettes
"""

import json
import os
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL = "scripted-model"


def created(results, i=0):
    """Name of the object created by the i-th tool result of the previous step."""
    return json.loads(results[i])["created"]["name"]


def call(name, **args):
    return (name, args)


def _edges(results):
    return [e["name"] for e in json.loads(results[0])["elements"]]


# task id -> (prompt start, steps). A step is (text, [calls]) or a function of the previous step's
# tool results (list of result texts) returning that.
SCRIPTS = {
    "box-basic": ("Create a box 40 mm long", [
        ("I'll create the box.", [call("create_primitive", kind="box", length=40, width=30, height=20, label="Box")]),
        ("Created a 40 x 30 x 20 mm box with one corner at the origin.", []),
    ]),
    "plate-4-holes": ("Make a 80 x 50 x 6 mm plate", [
        ("", [call("create_primitive", kind="box", length=80, width=50, height=6, label="Plate")]
         + [call("create_primitive", kind="cylinder", radius=2.5, height=6, position=[x, y, 0], label="Hole")
            for x, y in ((8, 8), (72, 8), (8, 42), (72, 42))]),
        lambda r: ("", [call("boolean", operation="cut", base=created(r, 0),
                             tools=[created(r, i) for i in range(1, 5)], label="Plate with holes")]),
        lambda r: ("", [call("check_geometry", object=created(r))]),
        ("The 80 x 50 x 6 mm plate has four 5 mm through holes, 8 mm from each corner.", []),
    ]),
    "edit-step-fillet": ("Round the four vertical edges", [
        ("", [call("get_topology", object="block", kind="edges", aligned="z")]),
        lambda r: ("", [call("fillet", object="block", edges=_edges(r), radius=6)]),
        ("Rounded the four vertical edges with a 6 mm radius.", []),
    ]),
    "param-plate": ("Make a 100 x 60 mm plate", [
        ("", [call("set_parameters", parameters=[{"name": "thickness", "value": "8 mm"}])]),
        ("", [call("create_primitive", kind="box", length=100, width=60, height=8, label="Plate")]),
        lambda r: ("", [call("set_expression", object=created(r), property="Height", expression="Params.thickness")]),
        ("The plate's thickness now follows Params.thickness (8 mm).", []),
    ]),
    "export-step": ("Make a 30 mm cube", [
        ("", [call("create_primitive", kind="box", length=30, width=30, height=30, label="Cube")]),
        lambda r: ("", [call("export_file", path="cube.step", objects=[created(r)])]),
        ("Exported the 30 mm cube to cube.step.", []),
    ]),
    "measure-volume": ("What is the volume", [
        ("", [call("measure", a="measure-part")]),
        lambda r: ("The part's volume is %.2f mm³." % json.loads(r[0])["volume"], []),
    ]),
    "followup-taller": ("Make a 40 x 40 x 10 mm block", [
        ("", [call("create_primitive", kind="box", length=40, width=40, height=10, label="Block"),
              call("create_primitive", kind="cylinder", radius=5, height=10, position=[20, 20, 0], label="Bore")]),
        lambda r: ("", [call("boolean", operation="cut", base=created(r, 0), tools=[created(r, 1)], label="Block")]),
        ("Made the block with a 10 mm through hole.", []),
        # second turn
        ("", [call("set_property", object="Box", property="Height", value="20"),
              call("set_property", object="Cylinder", property="Height", value="20")]),
        ("The block is now 20 mm tall and the hole still goes through.", []),
    ]),
    # The plate test (docs/plate-test.md): one sketch holds the outline and the holes, each hole dimensioned
    # from its two nearest edges, and the outline's width follows the spreadsheet parameter.
    "plate-widen": ("Make a flat plate 80 mm wide", [
        ("", [call("set_parameters", parameters=[{"name": "width", "value": "80 mm"}]),
              call("create_body", label="Plate")]),
        ("", [call("create_sketch", plane="XY", label="PlateSketch", geometry=[
            {"type": "rectangle", "corner": [0, 0], "width": 80, "height": 50}]
            + [{"type": "circle", "center": [x, y], "radius": 2.5} for x, y in ((10, 10), (70, 10), (10, 40), (70, 40))],
            constraints=[
                {"type": "Coincident", "args": [0, 1, -1, 1]},
                {"type": "DistanceX", "args": [0, 80], "name": "width"},
                {"type": "DistanceY", "args": [1, 50], "name": "height"},
                {"type": "Diameter", "args": [4, 5], "name": "hole_diameter"},
                {"type": "Equal", "args": [4, 5]}, {"type": "Equal", "args": [4, 6]}, {"type": "Equal", "args": [4, 7]},
                # geometry 0-3 are the bottom, right, top and left edges; 4-7 the holes (point 3 = centre)
                {"type": "DistanceX", "args": [-1, 1, 4, 3, 10]}, {"type": "DistanceY", "args": [-1, 1, 4, 3, 10]},
                {"type": "DistanceX", "args": [5, 3, 0, 2, 10]}, {"type": "DistanceY", "args": [-1, 1, 5, 3, 10]},
                {"type": "DistanceX", "args": [-1, 1, 6, 3, 10]}, {"type": "DistanceY", "args": [6, 3, 2, 1, 10]},
                {"type": "DistanceX", "args": [7, 3, 0, 2, 10]}, {"type": "DistanceY", "args": [7, 3, 2, 1, 10]},
            ])]),
        lambda r: ("", [call("set_expression", object=json.loads(r[0])["created"], property="Constraints.width",
                             expression="Params.width"),
                        call("extrude", profile=json.loads(r[0])["created"], length=6, label="Plate")]),
        ("", [call("check_geometry", object="Body")]),
        ("Made the 80 x 50 x 6 mm plate as a Part Design body. Its width follows Params.width, and each hole "
         "is dimensioned 10 mm from its two nearest edges.", []),
        # second turn
        ("", [call("set_parameters", parameters=[{"name": "width", "value": "100 mm"}])]),
        ("", [call("measure", a="Body")]),
        lambda r: ("The plate is now %g mm wide. The hole centres are 80 mm apart along X (it was 60 mm), "
                   "still 10 mm from the edges." % json.loads(r[0])["size"][0], []),
    ]),
}


# Runaway tool loops for the loop guard's tests (tests/test_cost.py). They call the tools of a small
# test registry (get_value, set_value, undo, fail_tool), not FreeCAD's, and are never recorded.
LOOP_SCRIPTS = {
    "loop-repeat": ("Loop test: repeat", [("", [call("get_value", key="a")])] * 12),
    "loop-fail": ("Loop test: fail", [("", [call("fail_tool", attempt=i)]) for i in range(12)]),
    "loop-idle": ("Loop test: idle", [("", [call("get_value", key="k%d" % i)]) for i in range(30)]),
    "loop-oscillate": ("Loop test: oscillate", [("", [call("set_value", value=i % 2)]) for i in range(12)]),
    "loop-undo": ("Loop test: undo", [("", [call("set_value", value=5)])]
                  + [("", [call("undo", redo=bool(i % 2))]) for i in range(12)]),
    "loop-recover": ("Loop test: recover", [("", [call("get_value", key="a")])] * 3
                     + [("The value of a is 1.", [])]),
    "loop-progress": ("Loop test: progress", [("", [call("set_value", value=i)]) for i in range(30)]
                      + [("Set the value 30 times.", [])]),
}


def _text(content):
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content or [] if isinstance(p, dict))


def respond(body):
    """(text, tool calls) for a Chat Completions request body."""
    messages = body.get("messages") or []
    first_user = next((_text(m.get("content")) for m in messages if m.get("role") == "user"), "")
    scripts = dict(SCRIPTS, **LOOP_SCRIPTS)
    task = next((tid for tid, (start, _steps) in scripts.items() if start in first_user), None)
    if task is None:
        return "I don't know this task.", []
    steps = scripts[task][1]
    index = sum(1 for m in messages if m.get("role") == "assistant")
    if index >= len(steps):
        return "Done.", []
    results = []
    for m in reversed(messages):
        content = m.get("content")
        if not results and m.get("role") == "user" and isinstance(content, list) and any(
                p.get("type") == "image_url" for p in content if isinstance(p, dict)):
            continue  # the adapter sends a tool's picture (a stress plot) in a message after the results
        if m.get("role") != "tool":
            break
        results.insert(0, _text(m.get("content")))
    step = steps[index]
    return step(results) if callable(step) else step


def sse_chunks(text, calls, prompt_tokens):
    chunks = [{"model": MODEL, "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}]
    for piece in re.findall(r".{1,24}", text, re.S):
        chunks.append({"model": MODEL, "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]})
    for i, (name, args) in enumerate(calls):
        chunks.append({"model": MODEL, "choices": [{"index": 0, "finish_reason": None, "delta": {"tool_calls": [
            {"index": i, "id": "call_%d_%s" % (prompt_tokens, i), "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}]}}]})
    chunks.append({"model": MODEL, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if calls else "stop"}]})
    out_tokens = max(1, (len(text) + len(json.dumps(calls))) // 4)
    chunks.append({"model": MODEL, "choices": [], "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": out_tokens}})
    return chunks


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        text, calls = respond(body)
        prompt_tokens = length // 4
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for chunk in sse_chunks(text, calls, prompt_tokens):
                self.wfile.write(("data: %s\n\n" % json.dumps(chunk)).encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        message = {"role": "assistant", "content": text or None}
        if calls:
            message["tool_calls"] = [{"id": "call_%d_%d" % (prompt_tokens, i), "type": "function",
                                      "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(calls)]
        data = json.dumps({"model": MODEL, "choices": [{"index": 0, "message": message,
                                                         "finish_reason": "tool_calls" if calls else "stop"}],
                           "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": 10}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class ScriptedModelServer:
    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self):
        return "http://127.0.0.1:%d/v1" % self.httpd.server_address[1]

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    def write_config(self, path, name="scripted"):
        """A settings file whose only profile talks to this server."""
        profile = {"id": "scripted", "name": name, "kind": "openai", "model": MODEL, "base_url": self.base_url,
                   "preset": "custom", "max_tokens": 4000, "options": {"max_tokens_param": "max_tokens"}}
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"profiles": [profile], "active_profile": "scripted"}, fh)
        return path


def main(argv=None):
    import argparse

    sys.path.insert(0, ROOT)
    from openfillet.cli import main as cli_main

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--record", metavar="DIR", required=True, help="cassette folder to write")
    ap.add_argument("--out", default=os.path.join(tempfile.gettempdir(), "openfillet-scripted"))
    args = ap.parse_args(argv)
    with ScriptedModelServer() as server, tempfile.TemporaryDirectory() as tmp:
        config = server.write_config(os.path.join(tmp, "config.json"))
        tasks = []
        for tid in SCRIPTS:
            tasks += ["--task", tid]
        return cli_main(["--config", config, "bench", "--profile", "scripted", "--record", args.record,
                         "--out", args.out, "--min-pass-rate", "1"] + tasks)


if __name__ == "__main__":
    # Run as the imported module, not as the main program: when FreeCAD is imported, its start-up
    # scripts run in __main__, and FreeCAD 26 then deletes the modules imported there (json, re, ...).
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import scripted_model

    sys.exit(scripted_model.main())
