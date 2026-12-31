"""The fixed prompt (system prompt + tool definitions) and the model's context window.

Every request carries the system prompt and all tool definitions. Ollama's OpenAI-compatible endpoint
cannot set the context size and silently cuts what does not fit its default (often 4k tokens), so
Ollama profiles talk to the native API with ``options.num_ctx``; and the agent refuses or warns when a
request does not fit a declared context window.
"""

import json

import pytest

from openfillet.agent import Agent, AgentSettings
from openfillet.agent.compaction import estimate_text, estimate_tools
from openfillet.agent.prompts import build_system_prompt
from openfillet.agent.toolsets import GROUPS, ON_REQUEST, lean_specs
from openfillet.bench.cassette import Cassette, RecordingHttp, ReplayHttp
from openfillet.config import Profile
from openfillet.llm import ChatRequest, ContextLengthError, Message, ProviderConfig, ToolSpec, create_provider
from openfillet.llm.http import HTTPStatusError
from openfillet.llm.ollama import OllamaProvider, native_base
from openfillet.llm.openai_compat import OpenAICompatProvider
from openfillet.llm.types import STOP_END, STOP_TOOL_USE, ImageBlock, TextBlock, ToolCall, ToolResult
from openfillet.tools import ToolContext, build_registry

from conftest import FakeHttp
from test_agent import ScriptedProvider

# What the fixed part of every request may cost (estimated tokens, ~4 characters each): about 22k with
# every tool. A profile with a small context window (the Ollama preset asks for 32k) gets the specialised
# tool groups on request instead, and that set has to stay inside half of the window.
FIXED_PROMPT_BUDGET = 24000
OLLAMA_WINDOW = 32768


class FakeLinesHttp(FakeHttp):
    """FakeHttp that also serves newline-delimited JSON streams (Ollama's native API)."""

    def stream_lines(self, url, headers, body, cancel=None):
        self.requests.append({"url": url, "headers": headers, "body": json.loads(json.dumps(body))})
        if self.error is not None:
            raise self.error
        for ev in self.events:
            yield ev if isinstance(ev, str) else json.dumps(ev)


def fixed_prompt_tokens(gui=True):
    """What every request of the full tool set carries: the groups in ON_REQUEST wait for load_tools."""
    specs = lean_specs(build_registry(()).specs(gui_available=gui), set(), ON_REQUEST)
    return estimate_text(build_system_prompt("1.0")) + estimate_tools(specs), specs


# ----------------------------------------------------------------------------------------------
# the fixed prompt
# ----------------------------------------------------------------------------------------------


def test_fixed_prompt_stays_within_budget():
    tokens, specs = fixed_prompt_tokens()
    assert len(specs) >= 40
    assert tokens < FIXED_PROMPT_BUDGET, "system prompt + tool definitions grew to ~%d tokens" % tokens


def test_small_context_window_gets_the_specialised_tools_on_request():
    assert Profile.from_preset("ollama").effective_context_window == OLLAMA_WINDOW
    agent, _ = full_agent([], OLLAMA_WINDOW)
    specs = agent.tool_specs()
    names = {s.name for s in specs}
    assert "load_tools" in names and "create_primitive" in names
    assert not names & {"create_drawing", "add_joint", "export_2d", "check_printability"}
    # tools that few conversations need wait in a group too, with a small window only (see below)
    rare = {"mass_properties", "set_material", "list_materials", "loft", "sweep", "suppress_feature", "set_tip"}
    assert not names & rare and rare <= {t for g in GROUPS for t in GROUPS[g][1]}
    tokens = agent._fixed_tokens(specs)
    assert tokens < OLLAMA_WINDOW // 2, "the fixed prompt for a 32k window grew to ~%d tokens" % tokens
    # a window with room for every tool, or an unknown one, keeps them all but the groups on request
    on_request = {t for g in ON_REQUEST for t in GROUPS[g][1]}
    for window in (200000, 0):
        specs = full_agent([], window)[0].tool_specs()
        names = {s.name for s in specs}
        assert {"check_printability", "export_2d"} | rare <= names and not names & on_request
        load = [s for s in specs if s.name == "load_tools"][0]
        assert set(load.parameters["properties"]["groups"]["items"]["enum"]) == set(ON_REQUEST)


def test_full_tool_set_loads_a_group_on_request():
    """Specialised groups (ON_REQUEST) wait for load_tools with the full tool set too, and come with it."""
    load = ToolCall("c1", "load_tools", {"groups": ["standard_parts"]})
    agent, provider = full_agent([("", [load], STOP_TOOL_USE), ("ok", [], STOP_END)], 200000)
    seen = []
    generate = provider.generate

    def record(request, on_event=None, cancel=None):
        seen.append({t.name for t in request.tools})
        return generate(request, on_event, cancel)

    provider.generate = record
    assert agent.run("put M4 screws in the holes").status == "done"
    assert "fasten" not in seen[0] and "load_tools" in seen[0] and "export_2d" in seen[0]
    assert {"fasten", "add_standard_part"} <= seen[1]


def test_small_context_window_loads_a_tool_group_when_the_model_asks():
    load = ToolCall("c1", "load_tools", {"groups": ["drawings"]})
    agent, provider = full_agent([("", [load], STOP_TOOL_USE), ("ok", [], STOP_END)], OLLAMA_WINDOW)
    seen = []
    generate = provider.generate

    def record(request, on_event=None, cancel=None):
        seen.append({t.name for t in request.tools})
        return generate(request, on_event, cancel)

    provider.generate = record
    assert agent.run("draw the part on a sheet").status == "done"
    assert "create_drawing" not in seen[0] and "load_tools" in seen[0]
    assert "create_drawing" in seen[1] and "add_joint" not in seen[1]


def test_small_context_window_serves_a_waiting_tool_the_model_calls_by_name():
    """The system prompt names tools that wait in a group (mass_properties). A model that calls one
    without load_tools is served, and the conversation has the group's definitions from the next turn on."""
    call = ToolCall("c1", "mass_properties", {"objects": ["Box"]})
    script = [("", [call], STOP_TOOL_USE), ("ok", [], STOP_END), ("ok", [], STOP_END)]
    agent, provider = full_agent(script, OLLAMA_WINDOW)
    seen = []
    generate = provider.generate

    def record(request, on_event=None, cancel=None):
        seen.append({t.name for t in request.tools})
        return generate(request, on_event, cancel)

    provider.generate = record
    assert agent.run("what does it weigh?").status == "done"
    result = agent.messages[2].content[0]
    assert isinstance(result, ToolResult) and "unknown tool" not in result.text
    assert "mass_properties" not in seen[0] and "load_tools" in seen[0]
    assert agent.run("and in steel?").status == "done"
    assert {"mass_properties", "set_material", "list_materials"} <= seen[2] and "loft" not in seen[2]


def test_tool_descriptions_carry_no_source_indentation():
    for spec in build_registry(()).specs(gui_available=True):
        assert spec.description == spec.description.strip()
        assert "\n        " not in spec.description, spec.name  # the triple-quoted string's indentation


def test_edit_sketch_shares_create_sketch_item_schema_and_still_validates():
    reg = build_registry(())
    edit = reg.get("edit_sketch").parameters["properties"]
    create = reg.get("create_sketch").parameters["properties"]
    geo = edit["add_geometry"]["items"]
    assert set(geo["properties"]) == set(create["geometry"]["items"]["properties"])
    assert geo["properties"]["type"]["enum"] == create["geometry"]["items"]["properties"]["type"]["enum"]
    assert "description" not in geo["properties"]["radius"] and "create_sketch" in edit["add_geometry"]["description"]
    args = reg.prepare(_call("edit_sketch", {"sketch": "S", "add_geometry": [{"type": "circle", "center": ["1", 2],
                                                                                 "radius": "3"}],
                                             "add_constraints": [{"type": "Radius", "args": [0, "3"]}]}))
    assert args["add_geometry"][0]["center"] == [1.0, 2] and args["add_geometry"][0]["radius"] == 3.0
    with pytest.raises(Exception):
        reg.prepare(_call("edit_sketch", {"sketch": "S", "add_geometry": [{"type": "hexagon"}]}))


def _call(name, args):
    return ToolCall("c1", name, args)


# ----------------------------------------------------------------------------------------------
# Ollama: the context size goes to the native API
# ----------------------------------------------------------------------------------------------


def test_ollama_profile_sends_its_context_window_as_num_ctx():
    p = Profile.from_preset("ollama")
    cfg = p.to_provider_config()
    assert cfg.options["num_ctx"] == 32768 and isinstance(create_provider(cfg), OllamaProvider)
    p.context_window = 65536
    assert p.to_provider_config().options["num_ctx"] == 65536 and p.effective_context_window == 65536
    # a local server gets the preset's window, not the model's full one
    assert Profile.from_preset("ollama", model="gpt-oss:20b").effective_context_window == 32768
    assert Profile.from_preset("custom", model="gpt-oss:20b").effective_context_window == 131072
    # an explicit num_ctx option is used (and bounds the window); 0 keeps the OpenAI-compatible endpoint
    p.options["num_ctx"] = 16384
    assert p.to_provider_config().options["num_ctx"] == 16384 and p.effective_context_window == 16384
    p.options["num_ctx"] = 0
    assert type(create_provider(p.to_provider_config())) is OpenAICompatProvider
    # other OpenAI-compatible profiles are unchanged
    assert type(create_provider(Profile.from_preset("lmstudio").to_provider_config())) is OpenAICompatProvider
    assert "num_ctx" not in Profile.from_preset("openai").to_provider_config().options


def ollama(http, **options):
    opts = {"num_ctx": 32768}
    opts.update(options)
    return OllamaProvider(ProviderConfig(kind="openai", model="qwen3:14b", base_url="http://localhost:11434/v1",
                                         max_tokens=4000, options=opts), http)


def conversation():
    call = ToolCall("call_1", "measure", {"object": "Box"})
    return [
        Message.user("Measure the box"),
        Message("assistant", [TextBlock("Measuring."), call]),
        Message("user", [ToolResult("call_1", "measure", [TextBlock('{"volume": 1000}'), ImageBlock("QUJD")])]),
    ]


def test_ollama_request_uses_native_api_with_num_ctx():
    http = FakeLinesHttp(events=[
        {"model": "qwen3:14b", "message": {"role": "assistant", "content": "", "thinking": "Hmm."}, "done": False},
        {"model": "qwen3:14b", "message": {"role": "assistant", "content": "The box"}, "done": False},
        {"model": "qwen3:14b", "message": {"role": "assistant", "content": " is 1000 mm^3."}, "done": False},
        {"model": "qwen3:14b", "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
         "prompt_eval_count": 17000, "eval_count": 12},
    ])
    tools = [ToolSpec("measure", "Measure.", {"type": "object", "properties": {"object": {"type": "string"}}})]
    events = []
    resp = ollama(http, vision=True).generate(ChatRequest("SYSTEM", conversation(), tools), events.append)
    req = http.requests[0]
    body = req["body"]
    assert req["url"] == "http://localhost:11434/api/chat"
    assert body["options"] == {"num_ctx": 32768, "num_predict": 4000}
    assert body["stream"] is True and body["truncate"] is False
    assert body["tools"][0]["function"]["name"] == "measure"
    msgs = body["messages"]
    assert msgs[0] == {"role": "system", "content": "SYSTEM"}
    assert msgs[2]["tool_calls"] == [{"id": "call_1", "function": {"name": "measure", "arguments": {"object": "Box"}}}]
    assert msgs[3] == {"role": "tool", "content": '{"volume": 1000}', "tool_call_id": "call_1", "tool_name": "measure"}
    assert msgs[4]["role"] == "user" and msgs[4]["images"] == ["QUJD"]  # the tool's picture, as base64
    assert resp.message.text == "The box is 1000 mm^3." and resp.stop_reason == STOP_END
    assert resp.usage.total_input == 17000 and resp.usage.output_tokens == 12
    assert [e.kind for e in events][:2] == ["thinking", "text"]
    # a model that takes no pictures (by its name) is not sent any
    http.requests.clear()
    ollama(http).generate(ChatRequest("SYSTEM", conversation(), tools))
    assert not any("images" in m for m in http.requests[0]["body"]["messages"])


def test_ollama_tool_calls_and_non_streaming():
    http = FakeLinesHttp(events=[
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "measure", "arguments": {"object": "Box"}}}]}, "done": False},
        {"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop"},
    ])
    resp = ollama(http).generate(ChatRequest("S", [Message.user("hi")], []))
    (call,) = resp.message.tool_calls
    assert (call.name, call.arguments, resp.stop_reason) == ("measure", {"object": "Box"}, STOP_TOOL_USE)

    http = FakeLinesHttp(json_response={"model": "m", "message": {"role": "assistant", "content": "ok"},
                                        "done": True, "done_reason": "stop", "prompt_eval_count": 5, "eval_count": 1})
    provider = ollama(http)
    provider.config.stream = False
    resp = provider.generate(ChatRequest("S", [Message.user("hi")], []))
    assert resp.message.text == "ok" and http.requests[0]["body"]["stream"] is False
    assert http.requests[0]["body"]["options"]["num_ctx"] == 32768


def test_ollama_stream_cut_short_is_an_error():
    http = FakeLinesHttp(events=[{"message": {"role": "assistant", "content": "The"}, "done": False}])
    with pytest.raises(Exception) as info:
        ollama(http).generate(ChatRequest("S", [Message.user("hi")], []))
    assert "ended" in str(info.value)


def test_ollama_context_errors_are_recognised():
    http = FakeLinesHttp(events=[{"error": "the input length exceeds the context length"}])
    with pytest.raises(ContextLengthError):
        ollama(http).generate(ChatRequest("S", [Message.user("hi")], []))
    http = FakeLinesHttp(error=HTTPStatusError(500, '{"error": "input exceeds maximum context length"}'))
    with pytest.raises(ContextLengthError):
        ollama(http).generate(ChatRequest("S", [Message.user("hi")], []))


def test_ollama_native_base_and_extra_body():
    assert native_base("http://localhost:11434/v1/") == "http://localhost:11434"
    assert native_base("http://gpu-box:11434") == "http://gpu-box:11434"
    http = FakeLinesHttp(events=[{"message": {"content": "x"}, "done": True}])
    ollama(http, reasoning_effort="low", extra_body={"keep_alive": "30m", "options": {"temperature": 0.2}}).generate(
        ChatRequest("S", [Message.user("hi")], []))
    body = http.requests[0]["body"]
    assert body["think"] == "low" and body["keep_alive"] == "30m"
    assert body["options"] == {"num_ctx": 32768, "num_predict": 4000, "temperature": 0.2}


def test_cassettes_record_and_replay_line_streams(tmp_path):
    lines = [{"message": {"content": "hi"}, "done": False}, {"message": {"content": ""}, "done": True}]
    cassette = Cassette({"task": "t"})
    rec = ollama(RecordingHttp(FakeLinesHttp(events=lines), cassette))
    assert rec.generate(ChatRequest("S", [Message.user("hi")], [])).message.text == "hi"
    entry = cassette.interactions[0]
    assert entry["call"] == "stream_lines" and entry["messages"] == 2 and len(entry["lines"]) == 2
    replay = ollama(ReplayHttp(Cassette.load(cassette.save(str(tmp_path / "c.json")))))
    assert replay.generate(ChatRequest("S", [Message.user("hi")], [])).message.text == "hi"


# ----------------------------------------------------------------------------------------------
# the agent: refuse or warn when a request does not fit the declared window
# ----------------------------------------------------------------------------------------------


def full_agent(script, window):
    provider = ScriptedProvider(script)
    agent = Agent(provider, build_registry(()), ToolContext(), build_system_prompt("1.0"),
                  AgentSettings(context_window=window, context_management=False))
    return agent, provider


def test_turn_is_refused_when_the_fixed_prompt_exceeds_the_context_window():
    agent, provider = full_agent([("never sent", [], STOP_END)], 4096)
    events = []
    res = agent.run("make a box", on_event=events.append)
    assert res.status == "error" and "context window of 4096 tokens" in res.error and "num_ctx" in res.error
    assert provider.requests == []  # nothing was sent to be cut silently
    assert any(e.kind == "error" and "4096" in e.data["message"] for e in events)


def test_warning_when_the_conversation_exceeds_the_context_window():
    agent, provider = full_agent([("done", [], STOP_END)], OLLAMA_WINDOW)
    events = []
    res = agent.run("x" * 100000, on_event=events.append)  # ~25k tokens: more than the window has left
    warnings = [e for e in events if e.kind == "error" and e.data.get("warning")]
    assert res.status == "done" and len(provider.requests) == 1  # still sent: the provider may cope
    assert len(warnings) == 1 and "larger than the profile's context window" in warnings[0].data["message"]


def test_no_check_without_a_declared_window():
    agent, provider = full_agent([("ok", [], STOP_END)], 0)
    assert agent.run("make a box").status == "done" and len(provider.requests) == 1
