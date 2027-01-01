import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Never touch the real keyring, also in the processes the tests start (the app, the engine, workers).
os.environ["OPENFILLET_KEYRING"] = "off"


@pytest.fixture(autouse=True)
def _never_start_freecad(monkeypatch):
    """No unit test starts a real FreeCAD. Where FreeCAD is installed but this Python cannot import it,
    chat, serve, bench and mcp run themselves again inside FreeCAD, which on POSIX replaces the test
    process. Tests of that step patch ``cli.run_in_freecad`` themselves (tests/test_headless.py)."""
    from openfillet import cli

    def refuse(args, argv):
        pytest.fail("a unit test tried to run %r inside FreeCAD; patch cli.run_in_freecad" % (argv,), pytrace=False)

    monkeypatch.setattr(cli, "run_in_freecad", refuse)


@pytest.fixture(autouse=True)
def _never_open_a_browser(monkeypatch):
    """No unit test opens a page in the real browser: on a developer's computer a tab appears with every
    run, and on a test machine the browser that starts (Safari on macOS) takes the processor from the
    tests that follow, which then fail on time. Tests of a step that opens a page patch
    ``webbrowser.open`` themselves. The app opens pages from threads of its own, so the test fails
    when it ends, not where the page was asked for."""
    import webbrowser

    asked = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *args, **kwargs: asked.append(url) or False)
    yield
    if asked:
        pytest.fail("a unit test tried to open %s in the real browser; patch webbrowser.open" % ", ".join(asked),
                    pytrace=False)


@pytest.fixture(autouse=True)
def _own_cache_folder(tmp_path_factory, monkeypatch):
    """The app remembers the FreeCAD it used last in the user's cache folder (launcher.engine_memory), and
    the headless commands start that FreeCAD: tests neither read nor write the real one."""
    monkeypatch.setenv("OPENFILLET_CACHE", str(tmp_path_factory.mktemp("cache")))


@pytest.fixture(autouse=True)
def _own_install_record(tmp_path_factory, monkeypatch):
    """``install-freecad``, ``mcp-setup`` and the installers note what they set up in the install record
    (openfillet/installation.py): tests neither read nor write the real one."""
    monkeypatch.setenv("OPENFILLET_INSTALL_RECORD", str(tmp_path_factory.mktemp("record") / "install.json"))


@pytest.fixture(autouse=True)
def _consent_and_keys():
    """Tests talk to fake or scripted model servers: every service counts as allowed, and keys stay in
    the settings file. tests/test_consent.py and tests/test_keystore.py set up their own."""
    from openfillet import keystore
    from openfillet.llm import consent

    previous = consent.set_store(consent.ConsentStore(None, assume_all=True))
    previous_backend = keystore.set_backend(None)
    yield
    consent.set_store(previous)
    keystore.set_backend(previous_backend)


class FakeHttp:
    """Stands in for HttpClient: records requests and replays canned responses."""

    def __init__(self, events=None, json_response=None, error=None):
        self.events = events or []
        self.json_response = json_response
        self.error = error
        self.requests = []

    def stream_sse(self, url, headers, body, cancel=None):
        self.requests.append({"url": url, "headers": headers, "body": json.loads(json.dumps(body))})
        if self.error is not None:
            raise self.error
        for ev in self.events:
            if isinstance(ev, tuple):
                yield ev
            else:
                yield None, json.dumps(ev) if not isinstance(ev, str) else ev

    def post_json(self, url, headers, body, cancel=None):
        self.requests.append({"url": url, "headers": headers, "body": json.loads(json.dumps(body))})
        if self.error is not None:
            raise self.error
        return self.json_response

    def get_json(self, url, headers, cancel=None):
        self.requests.append({"url": url, "headers": headers})
        return self.json_response


@pytest.fixture
def fake_http():
    return FakeHttp


IMAGE_DATA = "IMGDATA"  # base64 of the fake screenshots; wire_tokens counts each like a real image
IMAGE_WIRE_TOKENS = 1100


def wire_tokens(body):
    """A stand-in tokenizer for request bodies: ~3.5 characters per token (not the agent's estimate)."""
    text = json.dumps(body)
    images = text.count(IMAGE_DATA)
    return int((len(text) - images * len(IMAGE_DATA)) / 3.5) + images * IMAGE_WIRE_TOKENS


class ScriptedHttp:
    """Stands in for HttpClient: ``respond(body)`` returns the SSE events for each request.

    With ``window`` set, requests larger than it (by :func:`wire_tokens`) fail like a real provider:
    HTTP 400 "prompt is too long".
    """

    def __init__(self, respond, window=None):
        self.respond = respond
        self.window = window
        self.requests = []

    def stream_sse(self, url, headers, body, cancel=None):
        from openfillet.llm.http import HTTPStatusError

        body = json.loads(json.dumps(body))
        tokens = wire_tokens(body)
        self.requests.append({"url": url, "headers": headers, "body": body, "tokens": tokens})
        if self.window is not None and tokens > self.window:
            error = {"type": "error", "error": {"type": "invalid_request_error",
                                                "message": "prompt is too long: %d tokens > %d maximum" % (tokens, self.window)}}
            raise HTTPStatusError(400, json.dumps(error))
        for ev in self.respond(body, tokens):
            yield ev if isinstance(ev, tuple) else (None, ev if isinstance(ev, str) else json.dumps(ev))


@pytest.fixture
def scripted_http():
    return ScriptedHttp


def run_long_conversation(provider, turns, window, keep=3, compact_every=None):
    """Drive an agent through many turns whose tool returns a long result and a screenshot.

    The window is small, so the conversation is compacted many times. ``compact_every`` adds a manual
    compaction every that many turns. Returns the agent.
    """
    from openfillet.agent import Agent, AgentSettings
    from openfillet.llm.types import ImageBlock
    from openfillet.tools import ToolContext, ToolOutput, ToolRegistry
    from openfillet.tools.registry import integer

    reg = ToolRegistry()

    @reg.tool("inspect", "Inspect the model.", {"n": integer("Turn number.")}, required=["n"])
    def inspect(ctx, a):
        return ToolOutput("details of turn %d: " % a["n"] + "x" * 5000, [ImageBlock(IMAGE_DATA)])

    agent = Agent(provider, reg, ToolContext(), "You model things.",
                  AgentSettings(context_window=window, keep_recent_turns=keep),
                  context_builder=lambda: "<freecad_context>\n" + "object list " * 60 + "\n</freecad_context>")
    for i in range(turns):
        res = agent.run("turn %d: inspect the model" % i)
        assert res.status == "done", (i, res)
        if compact_every and i % compact_every == compact_every - 1:
            agent.compact()
    return agent


@pytest.fixture
def long_conversation():
    return run_long_conversation
