"""Scripted demo conversations for the app's welcome screen, and the recorder that makes the demo files.

Each script stands in for a model: a fixed sequence of real tool calls and replies (some steps read the
previous tool results, as a model would). It is not a model and knows nothing beyond these requests. The
recorder plays each script through the web app's own service with a real FreeCAD (the same agent,
tools and engine the app uses), records the model's side with ``RecordingHttp`` and writes it to
``openfillet/resources/demos/<id>.json`` with ``"label": "scripted"``. The app replays those files
(``openfillet/web/demos.py``) so people can watch the copilot work without an API key; the page says
that the replies are scripted.

Re-record after changing a tool the scripts call (``tests/freecad/test_demos_freecad.py`` fails when a
demo no longer replays cleanly)::

    /path/to/freecad/python tests/demo_scripts.py --record openfillet/resources/demos
    FREECAD_LIB=/path/to/freecad/lib python tests/demo_scripts.py --record openfillet/resources/demos

The app asks for consent before a turn goes to a model service that is not on this computer
(``openfillet/llm/consent.py``), and the scripted "service" has such an address. It is never contacted, so
the recorder allows it, and only it, while a script is recorded (``scripted_service_allowed``).

A real model's conversation can be recorded the same way and shipped as a demo with
``"label": "recorded"``: see ``record()``.
"""

import contextlib
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

MODEL = "scripted-demo"
BASE_URL = "https://scripted-demo.invalid/v1"  # never contacted: the recorder answers in-process


def call(name, **args):
    return (name, args)


def results_json(results, i=0):
    return json.loads(results[i])


def created(results, i=0):
    return results_json(results, i)["created"]["name"]


def element_names(results, i=0):
    return [e["name"] for e in results_json(results, i)["elements"]]


def first_element(results, i=0):
    return element_names(results, i)[0]


def _mass_g(results, i):
    data = results_json(results, i)
    mass = (data.get("total") or data)["mass_g"]  # several objects have a total
    return float(mass)


# demo id -> {title, summary, project, prompts, samples, steps}. A step is (text, [calls]) or a function of
# (previous step's tool results, request messages) returning that. Steps run in order across all turns.
DEMOS = {
    "enclosure": {
        "order": 1,
        "title": "Electronics enclosure",
        "summary": "An 80 × 60 × 30 mm PETG enclosure with 2 mm walls, rounded corners and countersunk "
                   "mounting holes, its mass, and an A4 drawing as PDF and SVG.",
        "project": "Demo: electronics enclosure",
        "prompts": [
            "Make an 80 × 60 × 30 mm electronics enclosure with 2 mm walls, open at the top, 3 mm fillets on "
            "the outside vertical edges and four M3 countersunk mounting holes in the floor, 6 mm from the "
            "corners. Make it PETG and tell me what it weighs.",
            "Make an A4 drawing of it with front, top, right and iso views, the overall dimensions and hole "
            "callouts, and export it as PDF and SVG.",
        ],
        "samples": [],
        "steps": [
            ("I'll start from an 80 × 60 × 30 mm block, round its vertical edges, hollow it out from the top "
             "and then drill the floor.",
             [call("create_primitive", kind="box", length=80, width=60, height=30, label="Enclosure")]),
            lambda r, m: ("", [call("get_topology", object=created(r), kind="edges", aligned="z")]),
            lambda r, m: ("", [call("fillet", object="Enclosure", edges=element_names(r), radius=3,
                                    label="Enclosure fillets")]),
            lambda r, m: ("", [call("get_topology", object=created(r), kind="faces", at="max_z")]),
            lambda r, m: ("", [call("shell", object="Enclosure fillets", faces=[first_element(r)], thickness=2,
                                    label="Enclosure shell")]),
            lambda r, m: ("", [call("get_topology", object=created(r), kind="faces", at="min_z", aligned="-z")]),
            lambda r, m: ("The shell is done. Now the four M3 holes, countersunk from below.",
                          [call("hole", object="Enclosure shell", face=first_element(r),
                                positions=[[6, 6, 0], [74, 6, 0], [6, 54, 0], [74, 54, 0]], size="M3",
                                kind="clearance", through_all=True, head="countersink", label="Mounting holes")]),
            lambda r, m: ("", [call("check_geometry", object=created(r)),
                               call("set_material", objects=[created(r)], material="PETG"),
                               call("mass_properties", objects=[created(r)])]),
            lambda r, m: ("The enclosure is ready: 80 × 60 × 30 mm outside, 2 mm walls and floor, open at the top, "
                          "3 mm fillets on the outside vertical edges (1 mm inside), and four M3 clearance holes "
                          "(3.4 mm, ISO 273 normal fit) countersunk from below, 6 mm from the corners. The solid is "
                          "valid. In PETG it weighs about **%.0f g**." % _mass_g(r, 2), []),
            # second turn: the drawing
            lambda r, m: ("", [call("create_drawing", objects=["Mounting holes"], sheet="A4",
                                    views=["front", "top", "right", "iso"],
                                    title_block={"title": "Electronics enclosure", "drawing_number": "DEMO-001"},
                                    label="Enclosure drawing")]),
            lambda r, m: ("", [call("add_dimensions", mode="auto")]),
            lambda r, m: ("", [call("export_drawing", path="drawings/enclosure.pdf"),
                               call("export_drawing", path="drawings/enclosure.svg")]),
            ("The A4 drawing has the front, top, right and iso views with the overall dimensions and the hole "
             "callout. It is in the file list as `drawings/enclosure.pdf` and `drawings/enclosure.svg` (the SVG "
             "has a preview button).", []),
        ],
    },
    "flange": {
        "order": 2,
        "title": "Flange with bolt circle",
        "summary": "A 120 mm steel flange with a 40 mm bore, six M10 clearance holes on a 90 mm bolt circle "
                   "and a chamfered rim.",
        "project": "Demo: flange",
        "prompts": [
            "Make a flange 120 mm in diameter and 12 mm thick with a 40 mm centre bore and six M10 clearance "
            "holes on a 90 mm bolt circle. Chamfer the outer top edge 1 mm and make it S235 steel.",
        ],
        "samples": [],
        "steps": [
            ("I'll make the disc and the bore first, then drill the bolt circle from the top face.",
             [call("create_primitive", kind="cylinder", radius=60, height=12, label="Flange disc"),
              call("create_primitive", kind="cylinder", radius=20, height=12, label="Bore")]),
            lambda r, m: ("", [call("boolean", operation="cut", base=created(r, 0), tools=[created(r, 1)],
                                    label="Flange")]),
            lambda r, m: ("", [call("get_topology", object=created(r), kind="faces", at="max_z")]),
            lambda r, m: ("", [call("hole", object="Flange", face=first_element(r), size="M10", kind="clearance",
                                    through_all=True, label="Bolt holes",
                                    positions=[[round(45 * c, 4), round(45 * s, 4), 12] for c, s in
                                               ((1, 0), (0.5, 0.866025), (-0.5, 0.866025), (-1, 0),
                                                (-0.5, -0.866025), (0.5, -0.866025))])]),
            lambda r, m: ("", [call("get_topology", object=created(r), kind="edges", at="max_z",
                                    type_filter="Circle", near=[60, 0, 12], limit=1)]),
            lambda r, m: ("", [call("chamfer", object="Bolt holes", edges=element_names(r), size=1,
                                    label="Flange chamfer")]),
            lambda r, m: ("", [call("set_material", objects=[created(r)], material="S235"),
                               call("mass_properties", objects=[created(r)])]),
            lambda r, m: ("The flange is 120 mm across and 12 mm thick, with a 40 mm bore and six M10 clearance "
                          "holes (11 mm) on the 90 mm bolt circle, 60° apart, and a 1 mm chamfer on the outer top "
                          "edge. In S235 steel it weighs about **%.2f kg**." % (_mass_g(r, 1) / 1000.0), []),
        ],
    },
    "edit-step": {
        "order": 3,
        "title": "Change an uploaded STEP file",
        "summary": "A sample L-bracket (l-bracket.step) gets a fillet in its inside corner and M5 holes in both "
                   "legs; Download returns it as l-bracket.step.",
        "project": "Demo: change a STEP file",
        "prompts": [
            "Round the inside corner of the bracket with a 5 mm fillet and add two M5 clearance holes in each "
            "leg, 10 mm from the sides.",
        ],
        "samples": ["l-bracket.step"],
        "steps": [
            ("Let me find the inside corner edge of the bracket first.",
             [call("get_object_details", object="l-bracket"),
              call("get_topology", object="l-bracket", kind="edges", aligned="y", near=[6, 20, 6], limit=1)]),
            lambda r, m: ("", [call("fillet", object="l-bracket", edges=element_names(r, 1),
                                    radius=5, label="Bracket fillet")]),
            lambda r, m: ("", [call("get_topology", object=created(r), kind="faces", aligned="+z",
                                    near=[35, 20, 6], limit=1)]),
            lambda r, m: ("Now the holes: two in the base from the top, two in the upright from the back.",
                          [call("hole", object="Bracket fillet", face=first_element(r, 0), size="M5",
                                kind="clearance", through_all=True, positions=[[38, 10, 6], [38, 30, 6]],
                                label="Base holes")]),
            lambda r, m: ("", [call("get_topology", object=created(r), kind="faces", aligned="-x", limit=1)]),
            lambda r, m: ("", [call("hole", object="Base holes", face=first_element(r), size="M5",
                                    kind="clearance", through_all=True, positions=[[0, 10, 26], [0, 30, 26]],
                                    label="Bracket")]),
            lambda r, m: ("", [call("check_geometry", object=created(r))]),
            ("Done: the inside corner has a 5 mm fillet, and each leg has two M5 clearance holes (5.5 mm), "
             "10 mm from the sides: in the base 38 mm from the back, in the upright 26 mm above the bottom. "
             "Download gives you the changed part as `l-bracket.step`.", []),
        ],
    },
}


def _text(content):
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content or [] if isinstance(p, dict))


def respond(steps, body):
    """(text, tool calls) for a Chat Completions request body."""
    messages = body.get("messages") or []
    index = sum(1 for m in messages if m.get("role") == "assistant")
    if index >= len(steps):
        return "Done.", []
    results = []
    for m in reversed(messages):
        if m.get("role") != "tool":
            break
        results.insert(0, _text(m.get("content")))
    step = steps[index]
    return step(results, messages) if callable(step) else step


class ScriptedHttp:
    """An HttpClient stand-in that answers from a script, in the OpenAI streaming format."""

    def __init__(self, steps):
        self.steps = steps
        self.requests = 0

    def stream_sse(self, url, headers, body, cancel=None):
        from scripted_model import sse_chunks

        self.requests += 1
        text, calls = respond(self.steps, body)
        # the tool call ids ("call_<n>_<i>") must be unique in the conversation: n grows with its length
        for chunk in sse_chunks(text, calls, 100 * len(body.get("messages") or [])):
            if "usage" in chunk:
                continue  # a script uses no tokens; the demo should not show made-up counts
            chunk["model"] = MODEL
            yield None, json.dumps(chunk)
        yield None, "[DONE]"

    def post_json(self, url, headers, body, cancel=None):  # pragma: no cover - the profile streams
        raise NotImplementedError

    def get_json(self, url, headers, cancel=None):  # pragma: no cover
        raise NotImplementedError


def profile():
    from openfillet.config import Profile

    return Profile(id="scripted-demo", name="Scripted demo", kind="openai", model=MODEL, base_url=BASE_URL,
                   api_key="none", max_tokens=4000, options={"max_tokens_param": "max_tokens"})


@contextlib.contextmanager
def scripted_service_allowed():
    """Consent for the recorder's own "service", in this process and only inside the ``with`` block.

    The web service refuses a turn until the user has allowed the profile's model service, and ``BASE_URL``
    is not on this computer by its address. No data goes there: ``ScriptedHttp`` answers in this process.
    So the block gets a consent store of its own that allows that one origin and nothing else, kept in
    memory (the user's ``consent.json`` is neither read nor written), and the store the process had comes
    back afterwards."""
    from openfillet.llm import consent

    previous = consent.set_store(consent.ConsentStore(None, session=[BASE_URL]))
    try:
        yield
    finally:
        consent.set_store(previous)


def record(demo_id, out_dir, data_dir, steps=None, prof=None, label="scripted", source=None):
    """Play one demo through the web service with FreeCAD and write its demo file. Returns (path, events).

    With ``prof`` (a real model's Profile) and ``steps=None``, the real model answers and is recorded
    instead; then pass ``label="recorded"``. That model's service receives the conversation, so it needs the
    user's consent like any other use of it: the recorder allows nothing but its own scripted service."""
    from dataclasses import asdict

    from openfillet import __version__
    from openfillet.bench.cassette import Cassette, RecordingHttp, sanitize_profile
    from openfillet.config import Settings
    from openfillet.copilot import make_provider
    from openfillet.web.service import FreeCADBackend, FreeCADWorker, ProjectService
    from openfillet.web.store import ProjectStore

    spec = DEMOS[demo_id]
    scripted = label == "scripted"  # the script answers in this process; otherwise prof's service does
    prof = prof or profile()
    settings = Settings(profiles=[prof], active_profile=prof.id)
    meta = {"demo": demo_id, "order": spec["order"], "title": spec["title"], "summary": spec["summary"],
            "project": spec["project"], "prompts": spec["prompts"], "samples": spec["samples"], "label": label,
            "source": source or ("Scripted in tests/demo_scripts.py (not a model's output) and recorded with "
                                 "OpenFillet %s on FreeCAD %%s." % __version__),
            "profile": sanitize_profile(asdict(prof))}
    cassette = Cassette(meta)

    def provider_factory(p):
        provider = make_provider(p)
        inner = ScriptedHttp(steps if steps is not None else spec["steps"]) if scripted else provider.http
        provider.http = RecordingHttp(inner, cassette)
        return provider

    worker = FreeCADWorker()
    worker.bind()
    store = ProjectStore(data_dir)
    svc = ProjectService(store, FreeCADBackend(), worker, settings_loader=lambda: settings,
                         provider_factory=provider_factory)
    cassette.meta["source"] = meta["source"].replace("%s", svc.freecad_version() or "?")
    pid = svc.create_project(spec["project"])["id"]
    for name in spec["samples"]:
        res = svc._add_sample(pid, name)
        if res.get("import_error"):
            raise RuntimeError("cannot import %s: %s" % (name, res["import_error"]))
    events = []
    with scripted_service_allowed() if scripted else contextlib.nullcontext():
        for prompt in spec["prompts"]:
            turn = svc.turn(pid, svc.start_turn(pid, prompt))
            worker.run(until=lambda: turn.done)
            events += turn.events
    path = os.path.join(out_dir, "%s.json" % demo_id)
    cassette.save(path)
    return path, events


def main(argv=None):
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--record", metavar="DIR", required=True, help="folder for the demo files")
    ap.add_argument("--demo", action="append", help="only this demo (repeatable)")
    args = ap.parse_args(argv)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from openfillet.cli import find_freecad

    if not find_freecad():
        print("FreeCAD is not importable; run this with FreeCAD's Python or set FREECAD_LIB.", file=sys.stderr)
        return 2
    failed = 0
    for demo_id in args.demo or list(DEMOS):
        with tempfile.TemporaryDirectory() as tmp:
            path, events = record(demo_id, args.record, tmp)
        errors = [e for e in events if e["kind"] == "tool_end" and e["state"] != "ok"]
        errors += [e for e in events if e["kind"] == "error"]
        status = [e.get("status") for e in events if e["kind"] == "turn_end"]
        print("%s: %d tool calls, turns %s -> %s" % (demo_id, sum(e["kind"] == "tool_end" for e in events),
                                                    status, path))
        for e in events:
            if e["kind"] == "tool_end":
                print("   %-16s %-5s %s" % (e["name"], e["state"], e["result"][:300].replace("\n", " ")))
        for e in errors:
            print("   ERROR: %s" % (e.get("result") or e.get("message")), file=sys.stderr)
        failed += bool(errors) or any(s != "done" for s in status)
    return 1 if failed else 0


if __name__ == "__main__":
    # run as the imported module: FreeCAD's start-up scripts run in __main__ and delete names there
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import demo_scripts

    sys.exit(demo_scripts.main())
