import json

import pytest

from openfillet.llm import ChatRequest, Message, ProviderConfig, ProviderError, ToolSpec, create_provider
from openfillet.llm.types import ImageBlock, TextBlock, ToolCall, ToolResult

TOOLS = [ToolSpec("make_box", "Make a box", {"type": "object", "properties": {"length": {"type": "number"}}})]


def provider(http, model="claude-opus-5-5", **options):
    cfg = ProviderConfig(kind="anthropic", model=model, api_key="sk-test", max_tokens=64000, options=options)
    return create_provider(cfg, http)


def sse(*events):
    return [(e["type"], json.dumps(e)) for e in events]


STREAM = sse(
    {"type": "message_start", "message": {"id": "msg_1", "model": "claude-opus-5-5",
                                          "usage": {"input_tokens": 120, "cache_read_input_tokens": 900,
                                                    "cache_creation_input_tokens": 30, "output_tokens": 1}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Need a box."}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig-abc"}},
    {"type": "content_block_stop", "index": 0},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Creating "}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "it."}},
    {"type": "content_block_stop", "index": 1},
    {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "toolu_1", "name": "make_box", "input": {}}},
    {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '{"leng'}},
    {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": 'th": 20}'}},
    {"type": "content_block_stop", "index": 2},
    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 55}},
    {"type": "message_stop"},
)


def test_request_body_and_headers(fake_http):
    http = fake_http(events=STREAM)
    p = provider(http, effort="high", fallbacks="default")
    p.generate(ChatRequest("system prompt", [Message.user("hi")], TOOLS))
    req = http.requests[0]
    assert req["url"] == "https://api.anthropic.com/v1/messages"
    assert req["headers"]["x-api-key"] == "sk-test"
    assert req["headers"]["anthropic-version"] == "2026-10-21"
    assert "server-side-fallback-2026-07-01" in req["headers"]["anthropic-beta"]
    body = req["body"]
    assert body["model"] == "claude-opus-5-5"
    assert body["max_tokens"] == 64000
    assert body["stream"] is True
    assert body["system"] == [{"type": "text", "text": "system prompt", "cache_control": {"type": "ephemeral"}}]
    assert body["cache_control"] == {"type": "ephemeral"}
    assert body["output_config"] == {"effort": "high"}
    assert body["fallbacks"] == "default"
    assert body["tools"][0]["eager_input_streaming"] is True
    assert body["tools"][0]["input_schema"] == TOOLS[0].parameters
    # sampling parameters were removed in API version 2026-10-21
    for key in ("temperature", "top_p", "top_k"):
        assert key not in body
    assert "thinking" not in body


def test_fallbacks_only_for_supported_models(fake_http):
    http = fake_http(events=STREAM)
    provider(http, model="claude-haiku-4-5", fallbacks="default").generate(ChatRequest("", [Message.user("hi")]))
    req = http.requests[0]
    assert "fallbacks" not in req["body"]
    assert "anthropic-beta" not in req["headers"]


def test_thinking_display_option(fake_http):
    http = fake_http(events=STREAM)
    provider(http, thinking_display="summarized").generate(ChatRequest("", [Message.user("hi")]))
    assert http.requests[0]["body"]["thinking"] == {"type": "adaptive", "display": "summarized"}


def test_stream_parsing(fake_http):
    http = fake_http(events=STREAM)
    events = []
    resp = provider(http).generate(ChatRequest("", [Message.user("box")], TOOLS), on_event=events.append)
    assert resp.stop_reason == "tool_use"
    assert resp.message.text == "Creating it."
    calls = resp.message.tool_calls
    assert len(calls) == 1 and calls[0].id == "toolu_1" and calls[0].arguments == {"length": 20}
    assert calls[0].parse_error is None
    assert resp.usage.input_tokens == 120 and resp.usage.cache_read_tokens == 900
    assert resp.usage.cache_write_tokens == 30 and resp.usage.output_tokens == 55
    # raw blocks keep the thinking signature for exact replay
    raw = resp.message.raw["content"]
    assert raw[0] == {"type": "thinking", "thinking": "Need a box.", "signature": "sig-abc"}
    assert raw[2]["input"] == {"length": 20}
    kinds = [e.kind for e in events]
    assert "thinking" in kinds and "text" in kinds and "tool_call_start" in kinds


def test_raw_replay_and_tool_result_order(fake_http):
    http = fake_http(events=STREAM)
    p = provider(http)
    resp = p.generate(ChatRequest("", [Message.user("box")], TOOLS))
    result = ToolResult("toolu_1", "make_box", [TextBlock("done"), ImageBlock("AAAA")])
    history = [Message.user("box"), resp.message, Message("user", [TextBlock("also this"), result])]
    converted = p.convert_messages(history)
    assert converted[1]["content"] == resp.message.raw["content"]  # unchanged replay
    user = converted[2]["content"]
    assert user[0]["type"] == "tool_result"  # tool results must lead the turn
    assert user[0]["tool_use_id"] == "toolu_1"
    assert user[0]["content"][1]["type"] == "image"
    assert user[1] == {"type": "text", "text": "also this"}


def test_foreign_assistant_message_is_converted(fake_http):
    p = provider(fake_http())
    msg = Message("assistant", [TextBlock("ok"), ToolCall("call.1:x", "make_box", {"length": 1})],
                  raw={"provider": "openai", "content": {"role": "assistant"}})
    out = p.convert_messages([Message.user("a"), msg, Message("user", [ToolResult("call.1:x", "make_box", [TextBlock("r")])])])
    assert out[1]["content"][1] == {"type": "tool_use", "id": "call_1_x", "name": "make_box", "input": {"length": 1}}
    assert out[2]["content"][0]["tool_use_id"] == "call_1_x"


def test_invalid_tool_json_is_reported(fake_http):
    events = sse(
        {"type": "message_start", "message": {"model": "m", "usage": {"input_tokens": 1}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "t", "name": "make_box", "input": {}}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '{"length": 2'}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}, "usage": {"output_tokens": 5}},
    )
    resp = provider(fake_http(events=events)).generate(ChatRequest("", [Message.user("x")], TOOLS))
    assert resp.stop_reason == "max_tokens"
    call = resp.message.tool_calls[0]
    assert call.parse_error and call.raw_arguments == '{"length": 2'
    assert resp.message.raw["content"][0]["input"] == {}


def test_stream_error_event(fake_http):
    events = sse({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})
    with pytest.raises(ProviderError) as exc:
        provider(fake_http(events=events)).generate(ChatRequest("", [Message.user("x")]))
    assert exc.value.retryable


def test_refusal(fake_http):
    events = sse(
        {"type": "message_start", "message": {"model": "m", "usage": {}}},
        {"type": "message_delta", "delta": {"stop_reason": "refusal", "stop_details": {"type": "refusal", "category": "cyber"}},
         "usage": {"output_tokens": 0}},
    )
    resp = provider(fake_http(events=events)).generate(ChatRequest("", [Message.user("x")]))
    assert resp.stop_reason == "refusal"
    assert resp.refusal_details == "cyber"


def test_non_streaming_parse(fake_http):
    data = {
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": "hi"}, {"type": "tool_use", "id": "t1", "name": "make_box", "input": {"length": 3}}],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 10, "output_tokens": 4},
    }
    http = fake_http(json_response=data)
    cfg = ProviderConfig(kind="anthropic", model="claude-opus-5-5", api_key="k", stream=False)
    resp = create_provider(cfg, http).generate(ChatRequest("", [Message.user("x")], TOOLS))
    assert "stream" not in http.requests[0]["body"]
    assert "eager_input_streaming" not in http.requests[0]["body"]["tools"][0]
    assert resp.message.tool_calls[0].arguments == {"length": 3}


def test_missing_key():
    cfg = ProviderConfig(kind="anthropic", model="claude-opus-5-5", api_key_env="OPENFILLET_TEST_UNSET_KEY")
    with pytest.raises(ProviderError):
        create_provider(cfg).generate(ChatRequest("", [Message.user("x")]))


# ----------------------------------------------------------------------
# compacted conversations
# ----------------------------------------------------------------------

def _stream(blocks, stop, tokens, model="claude-opus-5-5"):
    """SSE events of a recorded response with these content blocks."""
    events = [{"type": "message_start", "message": {"model": model, "usage": {"input_tokens": tokens, "output_tokens": 1}}}]
    for i, b in enumerate(blocks):
        if b["type"] == "thinking":
            events += [{"type": "content_block_start", "index": i, "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
                       {"type": "content_block_delta", "index": i, "delta": {"type": "thinking_delta", "thinking": b["thinking"]}},
                       {"type": "content_block_delta", "index": i, "delta": {"type": "signature_delta", "signature": b["signature"]}}]
        elif b["type"] == "text":
            events += [{"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}},
                       {"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": b["text"]}}]
        else:
            events += [{"type": "content_block_start", "index": i,
                        "content_block": {"type": "tool_use", "id": b["id"], "name": b["name"], "input": {}}},
                       {"type": "content_block_delta", "index": i,
                        "delta": {"type": "input_json_delta", "partial_json": json.dumps(b["input"])}}]
        events.append({"type": "content_block_stop", "index": i})
    events += [{"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": 40}},
               {"type": "message_stop"}]
    return sse(*events)


def _without_thinking(messages):
    return [{"role": m["role"], "content": [b for b in m["content"] if b.get("type") not in ("thinking", "redacted_thinking")]}
            for m in messages]


class RecordedClaude:
    """Answers like Claude with thinking (a signed block per response) and checks every request the way
    the API does: tool_use / tool_result pairing, and each replayed thinking block unchanged and preceded
    by the exact history (and earlier thinking blocks) that produced it."""

    def __init__(self):
        self.produced = {}  # signature -> (block, history without thinking, previous signature, system, tools)
        self.count = 0
        self.replayed = 0
        self.summaries = 0
        self.next_call = None  # (tool, input) to call next instead of ``inspect``

    def respond(self, body, tokens):
        self.check(body)
        self.count += 1
        if not body.get("tools"):
            self.summaries += 1
            return _stream([{"type": "text", "text": "## Goal\nInspect the bracket each turn."}], "end_turn", tokens)
        sig = "sig-%d" % self.count
        thinking = {"type": "thinking", "thinking": "step %d" % self.count, "signature": sig}
        previous = [b["signature"] for m in body["messages"] for b in m["content"] if b.get("type") == "thinking"]
        self.produced[sig] = (thinking, _without_thinking(body["messages"]), previous[-1] if previous else None,
                              body.get("system"), body["tools"])
        if any(b.get("type") == "tool_result" for b in body["messages"][-1]["content"]):
            return _stream([thinking, {"type": "text", "text": "Checked (%d)." % self.count}], "end_turn", tokens)
        call = {"type": "tool_use", "id": "toolu_%d" % self.count, "name": "inspect", "input": {"n": self.count}}
        if self.next_call:
            (call["name"], call["input"]), self.next_call = self.next_call, None
        return _stream([thinking, {"type": "text", "text": "Inspecting."}, call], "tool_use", tokens)

    def check(self, body):
        messages = body["messages"]
        assert messages[0]["role"] == "user"
        for i, m in enumerate(messages):
            uses = [b["id"] for b in m["content"] if b.get("type") == "tool_use"] if m["role"] == "assistant" else []
            results = [b["tool_use_id"] for b in m["content"] if b.get("type") == "tool_result"] if m["role"] == "user" else []
            if uses:  # every tool_use is answered at the start of the next message
                nxt = messages[i + 1]["content"]
                assert [b.get("tool_use_id") for b in nxt[:len(uses)]] == uses
            if results:
                prev = messages[i - 1]
                assert prev["role"] == "assistant"
                assert results == [b["id"] for b in prev["content"] if b.get("type") == "tool_use"]
            if i:
                assert not (m["role"] == "assistant" == messages[i - 1]["role"])
        present = []
        for i, m in enumerate(messages):
            for b in m["content"]:
                if b.get("type") != "thinking":
                    continue
                block, history, previous, system, tools = self.produced[b["signature"]]
                assert b == block, "thinking block altered"
                assert _without_thinking(messages[:i]) == history, "history before %s changed" % b["signature"]
                assert (body.get("system"), body["tools"]) == (system, tools)
                # earlier blocks may only be removed from the front: the one before must still precede it
                assert not present or present[-1] == previous, "thinking removed from the middle"
                present.append(b["signature"])
                self.replayed += 1


def test_compacted_conversation_keeps_thinking_valid(scripted_http, long_conversation):
    claude = RecordedClaude()
    http = scripted_http(claude.respond, window=24000)
    agent = long_conversation(provider(http, thinking_display="summarized"), turns=30, window=24000, compact_every=11)
    assert claude.summaries >= 2 and claude.replayed > 30
    assert not agent.checkpoint.empty and max(r["tokens"] for r in http.requests) <= 24000
    # within a tool loop the thinking block of the call is replayed unchanged
    last = http.requests[-1]["body"]["messages"]
    assert last[-2]["role"] == "assistant" and last[-2]["content"][0]["type"] == "thinking"
    # assistant turns from before the last compaction were sent without their thinking
    first_kept = http.requests[-1]["body"]["messages"][1]
    assert first_kept["role"] == "assistant" and all(b["type"] != "thinking" for b in first_kept["content"])


def _with_groups(http):
    """An agent with a tool in the request from the start and one that waits for ``load_tools``."""
    from openfillet.agent import Agent, AgentSettings
    from openfillet.tools import ToolContext, ToolRegistry
    from openfillet.tools.registry import integer

    reg = ToolRegistry()
    for name in ("inspect", "generate_toolpaths"):
        reg.tool(name, "A tool.", {"n": integer("Turn number.")})(lambda ctx, a: "done")
    return Agent(provider(http), reg, ToolContext(), "You model things.", AgentSettings(provider_retries=0))


def _thinking(body):
    return [b["signature"] for m in body["messages"] for b in m["content"] if b.get("type") == "thinking"]


def test_loading_tools_drops_the_thinking_from_before_it(scripted_http):
    """Thinking is bound to the tools too: the API rejects it once load_tools has added a group."""
    claude = RecordedClaude()
    http = scripted_http(claude.respond, window=10 ** 6)
    agent = _with_groups(http)
    assert agent.run("inspect the part").status == "done"
    claude.next_call = ("load_tools", {"groups": ["cam"]})
    assert agent.run("make toolpaths").status == "done"
    assert agent.run("and again").status == "done"
    bodies = [r["body"] for r in http.requests]
    tools = [{t["name"] for t in b["tools"]} for b in bodies]
    assert "generate_toolpaths" not in tools[2] and "generate_toolpaths" in tools[3]
    # kept while nothing changes, gone with the new tools, and kept again from there on
    assert [_thinking(b) for b in bodies] == [[], ["sig-1"], ["sig-1", "sig-2"], [], ["sig-4"], ["sig-4", "sig-5"]]


def test_a_saved_conversation_with_other_tools_or_instructions_continues(scripted_http):
    """After an update of OpenFillet or a change of settings, and with a log from before the digest was stored."""
    from openfillet.agent.session import messages_to_json, read_session

    claude = RecordedClaude()
    http = scripted_http(claude.respond, window=10 ** 6)
    agent = _with_groups(http)
    assert agent.run("inspect the part").status == "done"
    saved = messages_to_json(agent.messages)

    def resumed(text, system=None):
        again = _with_groups(http)
        again.system_prompt = system or again.system_prompt
        again.restore(read_session(text).messages)
        assert again.run("once more").status == "done"
        return _thinking(http.requests[-2]["body"])

    assert resumed(saved) == ["sig-1", "sig-2"]
    assert resumed(saved, "You model other things.") == []
    assert resumed(saved.replace('"after"', '"unknown"')) == []


def test_reactive_compaction_mid_tool_loop_drops_stale_thinking(scripted_http, long_conversation):
    claude = RecordedClaude()
    http = scripted_http(claude.respond, window=24000)
    p = provider(http)
    # the agent assumes a large window, so the provider's "too long" errors drive every compaction
    agent = long_conversation(p, turns=4, window=10 ** 6)
    agent.settings.context_window = 10 ** 6
    mid_loop = 0
    for i in range(4, 20):
        events = []
        assert agent.run("turn %d" % i, on_event=events.append).status == "done"
        step = 0
        for e in events:
            if e.kind == "status" and e.data.get("step"):
                step = e.data["step"]
            elif e.kind == "compacted" and e.data["mode"] == "reactive" and step > 1:
                mid_loop += 1  # compacted between a tool call and the next step
    assert mid_loop >= 1
    errors = [r for r in http.requests if r["tokens"] > 24000]
    assert errors and agent.context_window() == 24000 and not agent.checkpoint.empty


# -- refusals, empty replies and interrupted streams ---------------------------------------------


def reply_events(text, stop="end_turn"):
    events = [{"type": "message_start", "message": {"model": "m", "usage": {"input_tokens": 5}}},
              {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}]
    if text:
        events.append({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}})
    events += [{"type": "content_block_stop", "index": 0},
               {"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": 3}},
               {"type": "message_stop"}]
    return sse(*events)


def plain_agent(p):
    from openfillet.agent import Agent, AgentSettings
    from openfillet.tools import ToolContext, ToolRegistry

    return Agent(p, ToolRegistry(), ToolContext(), "sys", AgentSettings(provider_retries=0))


def check_alternation(messages):
    assert [m["role"] for m in messages] == ["user", "assistant"] * (len(messages) // 2) + ["user"]
    for m in messages:
        assert m["content"], m
        for b in m["content"]:
            assert b["type"] != "text" or b["text"].strip(), m


@pytest.mark.parametrize("text, stop", [("", "refusal"), ("", "end_turn"), ("   ", "end_turn")])
def test_blank_reply_is_not_stored_and_the_next_request_is_valid(scripted_http, text, stop):
    replies = [reply_events(text, stop), reply_events("Sure.")]
    http = scripted_http(lambda body, tokens: replies.pop(0))
    agent = plain_agent(provider(http))
    events = []
    res = agent.run("first", on_event=events.append)
    assert res.status == ("refusal" if stop == "refusal" else "error")
    assert any(e.kind == "error" and ("declined" in e.data["message"] or "empty" in e.data["message"]) for e in events)
    stored = agent.messages[1]
    assert stored.role == "assistant" and stored.text.strip() and stored.raw is None
    assert agent.run("second").status == "done"
    check_alternation(http.requests[1]["body"]["messages"])


def test_blank_raw_turn_from_an_old_log_is_replaced_when_sent(fake_http):
    p = provider(fake_http())
    blank = Message("assistant", [TextBlock("")], raw={"provider": "anthropic", "content": [{"type": "text", "text": ""}]})
    out = p.convert_messages([Message.user("a"), blank, Message.user("b")])
    assert out[1]["content"] == [{"type": "text", "text": "(no output)"}]
    # empty text blocks are dropped from a raw turn that has other content
    call = Message("assistant", [ToolCall("t1", "make_box", {})], raw={"provider": "anthropic", "content": [
        {"type": "text", "text": ""}, {"type": "tool_use", "id": "t1", "name": "make_box", "input": {}}]})
    out = p.convert_messages([Message.user("a"), call])
    assert [b["type"] for b in out[1]["content"]] == ["tool_use"]


def test_truncated_stream_is_an_incomplete_reply(fake_http):
    from openfillet.llm.base import IncompleteReplyError

    events = reply_events("Half a sent")[:3]  # no message_delta / message_stop
    with pytest.raises(IncompleteReplyError) as exc:
        provider(fake_http(events=events)).generate(ChatRequest("", [Message.user("x")]))
    assert exc.value.retryable and "incomplete" in str(exc.value)


def test_connection_lost_mid_stream_is_an_incomplete_reply(fake_http):
    from openfillet.llm.base import IncompleteReplyError

    class DroppingHttp(fake_http):
        def stream_sse(self, url, headers, body, cancel=None):
            for ev in reply_events("Half")[:3]:
                yield ev
            raise ConnectionResetError("reset by peer")

    with pytest.raises(IncompleteReplyError, match="reset by peer"):
        provider(DroppingHttp()).generate(ChatRequest("", [Message.user("x")]))


def test_agent_reports_an_incomplete_reply_and_keeps_history_valid(scripted_http):
    replies = [reply_events("Half a sent")[:3], reply_events("Whole.")]
    http = scripted_http(lambda body, tokens: replies.pop(0))
    agent = plain_agent(provider(http))
    events = []
    res = agent.run("first", on_event=events.append)
    assert res.status == "error" and "incomplete" in res.error
    assert [m.role for m in agent.messages] == ["user"]  # the partial reply is not stored as finished
    assert agent.run("second").status == "done"
    check_alternation(http.requests[1]["body"]["messages"])


def test_max_tokens_is_reported_as_truncated(scripted_http):
    http = scripted_http(lambda body, tokens: reply_events("The answer is", stop="max_tokens"))
    events = []
    res = plain_agent(provider(http)).run("x", on_event=events.append)
    assert res.status == "truncated" and "cut off" in res.error
    assert any(e.kind == "error" and "cut off" in e.data["message"] for e in events)
