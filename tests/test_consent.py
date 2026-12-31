"""Consent before any request to a remote model service, and no environment keys before it
(the FreeCAD Addon Index's AI rules; see docs/addon-index.md). No FreeCAD needed."""

import json
import os
import re
import stat
import sys
import threading
from types import SimpleNamespace

import pytest

from openfillet import cli_consent
from openfillet.bench.cassette import ReplayHttp
from openfillet.config import Profile, Settings, load_settings, save_settings
from openfillet.copilot import summary_provider
from openfillet.llm import ChatRequest, Message, ProviderConfig, consent, create_provider
from openfillet.llm.base import ConsentRequired

from conftest import FakeHttp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLAUDE_OK = {"id": "m", "type": "message", "role": "assistant", "model": "claude-x",
             "content": [{"type": "text", "text": "OK"}], "stop_reason": "end_turn",
             "usage": {"input_tokens": 1, "output_tokens": 1}}


@pytest.fixture
def store(tmp_path):
    """A real consent store (the other tests allow everything)."""
    s = consent.ConsentStore(str(tmp_path / "consent.json"))
    previous = consent.set_store(s)
    yield s
    consent.set_store(previous)


# ----------------------------------------------------------------------
# what is remote
# ----------------------------------------------------------------------

@pytest.mark.parametrize("url", ["http://localhost:11434/v1", "http://127.0.0.1:1234/v1", "http://127.8.0.1/x",
                                 "http://[::1]:8000/v1", "http://ollama.localhost/v1", "HTTP://LocalHost:80"])
def test_local_endpoints_need_no_consent(url, store):
    assert consent.is_local(url) and store.allowed(url)


@pytest.mark.parametrize("url", ["https://api.anthropic.com", "https://openrouter.ai/api/v1",
                                 "http://192.168.1.20:11434/v1", "http://10.0.0.5/v1", "https://localhost.evil.com",
                                 "not a url", ""])
def test_everything_else_is_remote(url, store):
    assert consent.is_remote(url) and not store.allowed(url)


def test_service_is_the_origin_and_defaults_fill_empty_urls():
    assert consent.origin("https://API.Anthropic.com:443/v1/messages") == "https://api.anthropic.com"
    assert consent.origin("http://example.com:8080/v1") == "http://example.com:8080"
    assert consent.service_url("anthropic", "") == "https://api.anthropic.com"
    assert consent.service_url("gemini", "").startswith("https://generativelanguage.googleapis.com")
    assert Profile.from_preset("openai").service_url == "https://api.openai.com/v1"


# ----------------------------------------------------------------------
# the store
# ----------------------------------------------------------------------

def test_consent_is_per_service_kept_owner_only_and_revocable(tmp_path, store):
    assert not store.allowed("https://api.anthropic.com/v1/messages")
    store.grant("https://api.anthropic.com", "Anthropic (Claude)")
    assert store.allowed("https://api.anthropic.com/v1/messages")
    assert not store.allowed("https://api.openai.com/v1")  # another service: ask again
    assert not store.allowed("https://evil.example/v1")
    path = tmp_path / "consent.json"
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(str(path)).st_mode) == 0o600
    data = json.loads(path.read_text())
    assert data["services"]["https://api.anthropic.com"]["data"] == consent.DATA_VERSION
    # another process (or a new start) sees it
    assert consent.ConsentStore(str(path)).allowed("https://api.anthropic.com")
    [entry] = store.entries()
    assert entry["host"] == "api.anthropic.com" and entry["label"] == "Anthropic (Claude)" and entry["current"]
    assert store.revoke("https://api.anthropic.com")
    assert not store.allowed("https://api.anthropic.com/v1/messages") and store.entries() == []


def test_a_changed_endpoint_or_changed_data_asks_again(tmp_path, store):
    store.grant("https://api.anthropic.com")
    assert not store.allowed("https://anthropic-proxy.example.com")  # the endpoint changed
    path = tmp_path / "consent.json"
    data = json.loads(path.read_text())
    data["services"]["https://api.anthropic.com"]["data"] = "older-list"  # consent given for other data kinds
    path.write_text(json.dumps(data))
    assert not store.allowed("https://api.anthropic.com")
    assert store.entries()[0]["current"] is False


def test_the_question_names_the_service_and_every_kind_of_data():
    info = consent.describe("https://openrouter.ai/api/v1", "OpenRouter")
    text = consent.question_text(info)
    assert info["host"] == "openrouter.ai" and "OpenRouter (openrouter.ai)" in text
    for word in ("messages", "object names", "dimensions", "file names and paths", "error messages",
                 "screenshots", "summaries", "API key", "Fetch models"):
        assert word in text, word


# ----------------------------------------------------------------------
# no request leaves without consent
# ----------------------------------------------------------------------

def anthropic(http, **kw):
    cfg = ProviderConfig(kind="anthropic", model="claude-x", api_key="sk-test", stream=False, **kw)
    return create_provider(cfg, http)


def test_provider_sends_nothing_before_consent(store):
    http = FakeHttp(json_response=CLAUDE_OK)
    provider = anthropic(http)
    with pytest.raises(ConsentRequired) as err:
        provider.generate(ChatRequest("", [Message.user("hi")]))
    assert err.value.info["host"] == "api.anthropic.com" and not err.value.retryable
    with pytest.raises(ConsentRequired):
        provider.list_models()
    assert http.requests == []
    store.grant("https://api.anthropic.com")
    assert provider.generate(ChatRequest("", [Message.user("hi")])).message.text == "OK"
    assert len(http.requests) == 1


def test_every_transport_assigned_later_is_gated_too(store):
    provider = anthropic(None)
    fake = FakeHttp(json_response=CLAUDE_OK)
    provider.http = fake  # e.g. the benchmark's recorder
    with pytest.raises(ConsentRequired):
        provider.generate(ChatRequest("", [Message.user("hi")]))
    assert fake.requests == [] and provider.http.requests is fake.requests
    import copy

    clone = copy.deepcopy(provider)  # copies keep the gate
    with pytest.raises(ConsentRequired):
        clone.generate(ChatRequest("", [Message.user("hi")]))


def test_benchmark_replay_sends_nothing_so_needs_no_consent(store):
    provider = anthropic(None)
    provider.http = ReplayHttp(SimpleNamespace(interactions=[]))
    assert provider.http.inner.offline


def test_local_servers_need_no_consent(store):
    http = FakeHttp(json_response={"choices": [{"message": {"role": "assistant", "content": "OK"},
                                                "finish_reason": "stop"}]})
    cfg = ProviderConfig(kind="openai", model="qwen", base_url="http://localhost:11434/v1", stream=False)
    assert create_provider(cfg, http).generate(ChatRequest("", [Message.user("hi")])).message.text == "OK"


def test_unconsented_summary_model_is_not_used(store):
    settings = Settings.default()
    claude = settings.profiles[0]
    claude.api_key = "sk"
    settings.summary_profile = claude.id
    assert summary_provider(settings, lambda p: "provider") == (None, 0)
    store.grant(claude.service_url)
    assert summary_provider(settings, lambda p: "provider")[0] == "provider"


def test_no_remote_service_is_selected_by_default():
    active = Settings.default().active()
    assert active.preset == "ollama" and not active.is_remote


# ----------------------------------------------------------------------
# no environment keys before consent
# ----------------------------------------------------------------------

class SpyEnviron(dict):
    """os.environ that records the names read."""

    def __init__(self, data):
        super().__init__(data)
        self.read = []

    def get(self, key, default=None):
        self.read.append(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.read.append(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self.read.append(key)
        return super().__contains__(key)


def test_environment_keys_are_not_read_before_consent(store, monkeypatch):
    spy = SpyEnviron(dict(os.environ, ANTHROPIC_API_KEY="sk-from-env"))
    monkeypatch.setattr(os, "environ", spy)
    profile = Profile.from_preset("anthropic")
    assert not profile.has_key and profile.env_key_pending
    cfg = profile.to_provider_config()
    with pytest.raises(ConsentRequired):
        cfg.resolved_api_key()
    with pytest.raises(ConsentRequired):
        create_provider(cfg, FakeHttp(json_response=CLAUDE_OK)).generate(ChatRequest("", [Message.user("x")]))
    assert "ANTHROPIC_API_KEY" not in spy.read
    store.grant(profile.service_url)
    assert profile.has_key and not profile.env_key_pending
    assert cfg.resolved_api_key() == "sk-from-env" and "ANTHROPIC_API_KEY" in spy.read


def test_only_the_consent_aware_code_reads_key_variables():
    """Regression guard: environment variables named by a profile are read in two places only, both
    after checking consent."""
    hits = []
    for folder, _, files in os.walk(os.path.join(ROOT, "openfillet")):
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as fh:
                    for line in fh:
                        if re.search(r"\benviron(\.get\(|\[|\))[^\n]*(api_key_env|_API_KEY)", line):
                            hits.append(os.path.relpath(path, ROOT).replace(os.sep, "/"))
    assert sorted(set(hits)) == ["openfillet/config.py", "openfillet/llm/base.py"], hits


# ----------------------------------------------------------------------
# headless: the CLI and benchmark
# ----------------------------------------------------------------------

def test_cli_needs_consent_flag_or_stored_consent(store, capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    profile = Profile.from_preset("openai")
    assert cli_consent.require([profile], allow_remote=False) == 2
    assert "openfillet consent --grant" in capsys.readouterr().err
    assert cli_consent.require([profile], allow_remote=True) is None
    err = capsys.readouterr().err
    assert "api.openai.com" in err and "screenshots" in err
    assert store.allowed(profile.service_url) and store.entries() == []  # this run only, not saved
    env = cli_consent.worker_environment({})
    assert env[consent.ALLOW_ENV] == "https://api.openai.com"
    assert cli_consent.require([Profile.from_preset("ollama")], allow_remote=False) is None


def test_benchmark_workers_inherit_the_flag(tmp_path, monkeypatch):
    previous = consent.set_store(None)
    try:
        monkeypatch.setenv(consent.ALLOW_ENV, "https://api.openai.com")
        consent.configure(str(tmp_path / "config.json"))
        assert not consent.allowed("https://api.openai.com/v1")
        consent.allow_from_environment()
        assert consent.allowed("https://api.openai.com/v1") and not consent.allowed("https://api.anthropic.com")
    finally:
        consent.set_store(previous)


def test_the_demo_recorder_allows_only_its_scripted_service_and_only_while_it_records(store):
    """tests/demo_scripts.py plays its scripts through the web service, which wants consent for the
    profile's service. The scripted one is never contacted (the recorder answers in its own process), so the
    recorder allows it for itself. That must not allow any other service, outlast the recording or touch
    the user's consent file."""
    import demo_scripts

    scripted = demo_scripts.profile()
    store.grant("https://api.anthropic.com", "Anthropic (Claude)")
    assert scripted.is_remote and consent.profile_needs_consent(scripted)
    with demo_scripts.scripted_service_allowed():
        assert not consent.profile_needs_consent(scripted)
        assert consent.store() is not store and consent.store().path is None
        assert not consent.allowed("https://api.anthropic.com/v1/messages")  # nor what the user allowed
        assert not consent.allowed("https://api.openai.com/v1")
    assert consent.store() is store and consent.profile_needs_consent(scripted)
    assert [e["service"] for e in store.entries()] == ["https://api.anthropic.com"]
    with pytest.raises(RuntimeError):  # a recording that fails gives the store back too
        with demo_scripts.scripted_service_allowed():
            raise RuntimeError("a tool failed")
    assert consent.store() is store


def test_consent_command(tmp_path, capsys):
    config = str(tmp_path / "config.json")
    save_settings(Settings.default(), config)
    previous = consent.set_store(None)
    try:
        from openfillet.cli import main

        assert main(["--config", config, "consent", "--grant", "OpenAI", "--yes"]) == 0
        out = capsys.readouterr().out
        assert "Allowed https://api.openai.com" in out and "screenshots" in out
        assert consent.ConsentStore(consent.path_for_config(config)).allowed("https://api.openai.com/v1")
        assert main(["--config", config, "consent"]) == 0
        out = capsys.readouterr().out
        assert re.search(r"OpenAI\s+https://api.openai.com\s+allowed", out)
        assert re.search(r"Ollama \(local\)\s+http://localhost:11434\s+local", out)
        assert main(["--config", config, "consent", "--revoke", "OpenAI"]) == 0
        assert not consent.ConsentStore(consent.path_for_config(config)).allowed("https://api.openai.com/v1")
    finally:
        consent.set_store(previous)


# ----------------------------------------------------------------------
# the app and web server: enforced on the server
# ----------------------------------------------------------------------

@pytest.fixture
def web(tmp_path, monkeypatch, store):
    import test_web_settings

    w = test_web_settings.start(tmp_path, monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")  # start() clears it
    yield w
    w.httpd.shutdown()
    w.httpd.server_close()
    w.worker.stop()


def _claude(c):
    status, s = c.json("GET", "/api/settings")
    return s, next(p for p in s["profiles"] if p["preset"] == "anthropic")


def test_server_asks_before_fetch_test_and_chat(web, store):
    from test_web import new_project

    c = web.client
    s, claude = _claude(c)
    assert claude["remote"] and not claude["allowed"] and claude["service"] == "https://api.anthropic.com"
    for url in ("/api/settings/models", "/api/settings/test"):
        status, data = c.json("POST", url, {"profile": {k: claude[k] for k in ("id", "name", "kind", "model")}})
        assert status == 428 and data["consent"]["host"] == "api.anthropic.com", data
        assert data["consent"]["data"] == list(consent.DATA_KINDS) and "Nothing was sent" in data["error"]
    assert web.probe.profiles == []  # nothing reached the provider
    # a project on the Claude profile: the chat is refused before the turn starts
    pid = new_project(c)
    assert c.json("PATCH", "/api/projects/%s" % pid, {"profile": claude["id"]})[0] == 200
    status, data = c.json("POST", "/api/projects/%s/chat" % pid, {"message": "make a box"})
    assert status == 428 and data["consent"]["service"] == "https://api.anthropic.com"
    status, data = c.json("POST", "/api/projects/%s/compact" % pid)
    assert status == 428
    # allowing it needs the current list of data kinds
    status, data = c.json("POST", "/api/consent", {"url": data["consent"]["url"], "data_version": "old"})
    assert status == 409
    status, data = c.json("POST", "/api/consent", {"url": "https://api.anthropic.com", "label": "Anthropic",
                                                   "data_version": consent.DATA_VERSION})
    assert status == 200 and [e["service"] for e in data["services"]] == ["https://api.anthropic.com"]
    status, models = c.json("POST", "/api/settings/models", {"profile": {k: claude[k] for k in ("id", "name", "kind", "model")}})
    assert status == 200 and models["models"]
    status, turn = c.json("POST", "/api/projects/%s/chat" % pid, {"message": "make a box"})
    assert status == 202, turn
    c.stream(pid, turn["turn"])
    # a changed endpoint is a new service
    moved = dict({k: claude[k] for k in ("id", "name", "kind", "model")}, base_url="https://proxy.example.com/anthropic")
    assert c.json("POST", "/api/settings/models", {"profile": moved})[0] == 428
    # withdrawn in Settings
    status, data = c.json("POST", "/api/consent/revoke", {"service": "https://api.anthropic.com"})
    assert status == 200 and data["services"] == []
    assert c.json("POST", "/api/projects/%s/chat" % pid, {"message": "again"})[0] == 428


def test_environment_key_is_pending_until_consent(web, store, tmp_path):
    c = web.client
    # drop the saved key so that the environment's would be used
    settings = load_settings(web.path)
    settings.profiles[1].api_key = ""
    save_settings(settings, web.path)
    s, claude = _claude(c)
    assert claude["env_pending"] and not claude["env_key"] and claude["ready"]
    assert s["consent"]["data_version"] == consent.DATA_VERSION and s["consent"]["services"] == []
    assert s["key_storage"]["backend"] == "file" and not s["key_storage"]["secure"]
    store.grant("https://api.anthropic.com")
    s, claude = _claude(c)
    assert claude["env_key"] and not claude["env_pending"] and claude["allowed"]
    assert "sk-env" not in json.dumps(s)


def test_local_profiles_work_without_question(web, store):
    from test_web import new_project

    c = web.client
    s, _ = _claude(c)
    ollama = next(p for p in s["profiles"] if p["preset"] == "ollama")
    assert not ollama["remote"] and ollama["allowed"]
    status, _ = c.json("POST", "/api/settings/models", {"profile": {k: ollama[k] for k in ("id", "name", "kind", "model")}})
    assert status == 200
    pid = new_project(c)
    status, turn = c.json("POST", "/api/projects/%s/chat" % pid, {"message": "make a box"})
    assert status == 202
    c.stream(pid, turn["turn"])


def test_threads_share_the_store(store):
    errors = []

    def grant(i):
        try:
            store.grant("https://host%d.example.com" % i)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=grant, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(store.entries()) == 8
