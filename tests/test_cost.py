"""Cost control: prices, usage accounting across providers (incl. prompt-cache reads and writes),
budgets, the lean tool set, prompt caching in the request bodies, and the measurement helpers."""

import base64
import json
import struct

import pytest

from openfillet.agent import Agent, AgentSettings
from openfillet.agent.toolsets import GROUPS, LOAD_TOOL, ON_REQUEST
from openfillet.agent.usage import Budget, CostMeter, Tally, UsageLedger, usage_report
from openfillet.bench import costs
from openfillet.cli import cost_line
from openfillet.config import Settings
from openfillet.copilot import budget_from
from openfillet.llm import ChatRequest, ChatResponse, Message, ProviderConfig, ToolSpec, create_provider
from openfillet.llm.base import Provider
from openfillet.llm.pricing import PRICE_KEYS, Price, format_usd, normalize_model, price_for
from openfillet.llm.types import STOP_END, STOP_TOOL_USE, ImageBlock, TextBlock, ToolCall, ToolResult, Usage
from openfillet.tools import ToolContext, ToolRegistry
from openfillet.tools.registry import compact_description, num


# ----------------------------------------------------------------------
# prices
# ----------------------------------------------------------------------

def test_price_table_lookup():
    p = price_for("claude-opus-5-5")
    assert (p.input, p.output, p.cached, p.cache_write, p.source) == (4.0, 20.0, 0.2, 5.0, "built-in")
    # snapshots, provider prefixes and Bedrock-style ids resolve to the same model
    for alias in ("claude-opus-5-5-20260101", "anthropic/claude-opus-5-5", "us.anthropic.claude-opus-5-5"):
        assert normalize_model(alias) in ("claude-opus-5-5", "claude-opus-5-5-20260101")
        assert price_for(alias).input == 4.0
    assert price_for("models/gemini-2.5-pro").output == 10.0
    g = price_for("gpt-5-mini")
    assert (g.input, g.cached, g.cache_write) == (0.25, 0.025, 0.25)  # OpenAI: no write surcharge
    # a different model that only shares a prefix is not priced
    assert price_for("gpt-5-mini-turbo-x") is None
    assert price_for("some-new-model") is None


def test_the_claude_5_6_models_are_priced_so_a_budget_can_be_set():
    from openfillet.bench.report import run_cost
    from openfillet.bench.runner import report_prices

    opus, sonnet = price_for("claude-opus-5-6"), price_for("claude-sonnet-5-6")
    assert (opus.input, opus.output, opus.cached, opus.cache_write) == (4.0, 20.0, 0.2, 5.0)
    assert (sonnet.input, sonnet.output, sonnet.cached, sonnet.cache_write) == (2.0, 10.0, 0.1, 2.5)
    for model in ("claude-opus-5-6", "claude-sonnet-5-6"):
        assert price_for(model).for_prompt(900000) == price_for(model)  # no surcharge for long prompts
        # the benchmark refuses --budget for a model without a price
        assert run_cost({}, report_prices(model, {"base_url": "https://api.anthropic.com"}, "live")) is not None


def test_every_hosted_default_model_of_the_big_providers_has_a_price():
    from openfillet.llm.presets import PRESETS_BY_ID

    for preset in ("anthropic", "openai", "gemini", "openrouter"):
        assert price_for(PRESETS_BY_ID[preset].model) is not None, preset


def test_long_prompts_cost_more():
    p = price_for("gpt-6.2-astra")
    assert (p.input, p.output, p.cached, p.cache_write) == (8.0, 40.0, 0.4, 10.0)
    assert p.for_prompt(272000) == p
    long = p.for_prompt(272001)
    assert (long.input, long.output, long.cached, long.cache_write) == (16.0, 60.0, 0.8, 20.0)
    haiku = price_for("claude-haiku-5-5-20260901").for_prompt(100001)
    assert (haiku.input, haiku.output, haiku.cached, haiku.cache_write) == pytest.approx((0.5, 2.5, 0.05, 0.625))
    assert price_for("claude-opus-5-5").for_prompt(900000) == price_for("claude-opus-5-5")
    # the meter prices each call by its own prompt, cached tokens included
    meter = CostMeter(p, model="gpt-6.2-astra")
    meter.begin_turn()
    meter.add(Usage(input_tokens=1000, cache_read_tokens=200000, output_tokens=100))
    short = p.cost(1000, 200000, 0, 100)
    assert meter.turn.cost == pytest.approx(short)
    meter.add(Usage(input_tokens=1000, cache_read_tokens=300000, output_tokens=100))
    assert meter.turn.cost == pytest.approx(short + (1000 * 16 + 300000 * 0.8 + 100 * 60) / 1e6)
    # a profile's own prices apply at any length
    own = price_for("gpt-6.2-astra", {PRICE_KEYS["input"]: 1, PRICE_KEYS["output"]: 2})
    assert own.for_prompt(500000) == own


def test_openai_cache_writes_are_counted():
    from openfillet.llm.openai_compat import OpenAICompatProvider
    from openfillet.llm.openai_responses import OpenAIResponsesProvider

    details = {"cached_tokens": 4000, "cache_write_tokens": 7000}
    for u in (OpenAIResponsesProvider._usage({"input_tokens": 12000, "input_tokens_details": details,
                                              "output_tokens": 50}),
              OpenAICompatProvider._usage({"prompt_tokens": 12000, "prompt_tokens_details": details,
                                           "completion_tokens": 50})):
        assert (u.input_tokens, u.cache_read_tokens, u.cache_write_tokens, u.output_tokens) == (1000, 4000, 7000, 50)
        assert u.total_input == 12000


def test_profile_prices_and_local_models():
    p = price_for("some-new-model", {PRICE_KEYS["input"]: 2, PRICE_KEYS["output"]: 8})
    assert (p.input, p.output, p.cached, p.cache_write, p.source) == (2.0, 8.0, 2.0, 2.0, "profile")
    # the same input price as the table keeps the table's cache prices
    q = price_for("claude-opus-5-5", {PRICE_KEYS["input"]: 4, PRICE_KEYS["output"]: 20})
    assert (q.cached, q.cache_write, q.source) == (0.2, 5.0, "profile")
    r = price_for("x", {PRICE_KEYS["input"]: "1.5", PRICE_KEYS["output"]: 3, PRICE_KEYS["cached"]: 0.1})
    assert (r.input, r.cached) == (1.5, 0.1)
    # an input price alone is not enough
    assert price_for("x", {PRICE_KEYS["input"]: 1}) is None
    local = price_for("qwen3:32b", base_url="http://localhost:11434/v1")
    assert local.source == "local" and local.cost(1000, 0, 0, 1000) == 0
    assert price_for("qwen3:32b", base_url="https://example.com/v1") is None


def test_cost_and_format():
    p = Price(4.0, 20.0, 0.2, 5.0)
    assert p.cost(1_000_000) == pytest.approx(4.0)
    assert p.cost(120, 900, 30, 55) == pytest.approx((120 * 4 + 900 * 0.2 + 30 * 5 + 55 * 20) / 1e6)
    assert format_usd(None) == "price unknown"
    assert format_usd(0) == "$0"
    assert format_usd(0.0042) == "$0.0042"
    assert format_usd(0.042) == "$0.042"
    assert format_usd(1.234) == "$1.23"


# ----------------------------------------------------------------------
# usage accounting across providers
# ----------------------------------------------------------------------

def anthropic_stream():
    def ev(e):
        return (e["type"], json.dumps(e))
    return [
        ev({"type": "message_start", "message": {"id": "m", "model": "claude-opus-5-5", "usage": {
            "input_tokens": 120, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 30, "output_tokens": 1}}}),
        ev({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
        ev({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}}),
        ev({"type": "content_block_stop", "index": 0}),
        ev({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 55}}),
        ev({"type": "message_stop"}),
    ]


def openai_stream():
    return [
        {"model": "gpt-5", "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": None}]},
        {"model": "gpt-5", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {"model": "gpt-5", "choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 55,
                                                    "prompt_tokens_details": {"cached_tokens": 896}}},
        "[DONE]",
    ]


def gemini_stream():
    return [{"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}, "finishReason": "STOP"}],
             "modelVersion": "gemini-2.5-pro",
             "usageMetadata": {"promptTokenCount": 3000, "cachedContentTokenCount": 2048,
                               "candidatesTokenCount": 40, "thoughtsTokenCount": 15}}]


@pytest.mark.parametrize("kind,model,events,expected", [
    # (uncached input, cache reads, cache writes, output)
    ("anthropic", "claude-opus-5-5", anthropic_stream, (120, 900, 30, 55)),
    ("openai", "gpt-5", openai_stream, (104, 896, 0, 55)),
    ("gemini", "gemini-2.5-pro", gemini_stream, (952, 2048, 0, 55)),
])
def test_usage_and_cost_per_provider(fake_http, kind, model, events, expected):
    http = fake_http(events=events())
    url = "https://api.openai.com/v1" if kind == "openai" else ""
    p = create_provider(ProviderConfig(kind=kind, model=model, api_key="k", base_url=url, max_tokens=100), http)
    resp = p.generate(ChatRequest("sys", [Message.user("hi")], []))
    u = resp.usage
    assert (u.input_tokens, u.cache_read_tokens, u.cache_write_tokens, u.output_tokens) == expected
    meter = CostMeter(price_for(model), model=model)
    meter.begin_turn()
    meter.add(u)
    price = price_for(model)
    want = (expected[0] * price.input + expected[1] * price.cached + expected[2] * price.cache_write
            + expected[3] * price.output) / 1e6
    assert meter.turn.cost == pytest.approx(want)
    assert meter.turn.input_total == sum(expected[:3]) and meter.turn.output == expected[3]
    # cache reads are what make long tool loops affordable: far cheaper than the same tokens uncached
    assert meter.turn.cost < price.cost(sum(expected[:3]), 0, 0, expected[3])


def test_tally_and_unknown_prices():
    t = Tally.from_usage(Usage(100, 50, 10, 5), None)
    assert t.unpriced == 165 and t.cost == 0 and t.cost_text() == "price unknown"
    t.add(Tally.from_usage(Usage(1_000_000, 0, 0, 0), Price(1, 1, 1, 1)))
    assert t.cost_text() == "$1.00 + unpriced tokens" and t.calls == 2
    assert Tally.from_dict(t.to_dict()) == t
    assert Tally.from_dict({"input": "x", "cost": True}) == Tally()
    assert t.summary().startswith("1.00M in (10 cached) / 50 out, $1.00")


def test_ledger_persists_and_survives_bad_files(tmp_path):
    path = str(tmp_path / "p" / "usage.json")
    led = UsageLedger(path)
    led.record(Tally(input=10, output=5, cost=0.5, calls=1))
    led.end_turn(Tally(input=10, output=5, cost=0.5, calls=1), "done", "m")
    again = UsageLedger(path)
    assert again.total.cost == 0.5 and again.conversation.input == 10 and again.today().output == 5
    assert again.turns[-1]["status"] == "done" and again.turns[-1]["model"] == "m"
    again.reset_conversation()
    third = UsageLedger(path)
    assert third.conversation == Tally() and third.total.cost == 0.5
    with open(path, "w") as fh:
        fh.write("{not json")
    assert UsageLedger(path).total == Tally()
    # an unwritable place never raises
    blocked = tmp_path / "file"
    blocked.write_text("x")
    UsageLedger(str(blocked / "usage.json")).record(Tally(input=1))
    UsageLedger(str(blocked / "usage.json")).save()


def test_meter_warns_once_and_stops():
    meter = CostMeter(Price(1, 1, 1, 1), Budget(turn_tokens=1000, day_usd=10, warn_at=0.8))
    meter.begin_turn()
    meter.add(Usage(500, 0, 0, 0))
    assert meter.check() == ([], None)
    meter.add(Usage(350, 0, 0, 0))
    warnings, stop = meter.check()
    assert [w["scope"] for w in warnings] == ["turn"] and stop is None
    assert "85% of the budget used: 1.0k tokens for this request (used 850)" in meter.warning_message(warnings[0])
    assert meter.check() == ([], None)  # once per turn
    meter.add(Usage(200, 0, 0, 0))
    _, stop = meter.check()
    assert stop["scope"] == "turn" and "continue" in meter.stop_message(stop)
    meter.begin_turn()  # a new turn has a fresh turn budget
    assert meter.check() == ([], None)


def test_day_and_project_budgets_and_override():
    led = UsageLedger(None)
    meter = CostMeter(Price(1_000_000, 0, 0, 0), Budget(day_usd=1.0, project_tokens=10), led)  # $1 a token
    meter.begin_turn()
    meter.add(Usage(1, 0, 0, 0))
    _, stop = meter.check()
    assert stop["scope"] == "day" and "Continue once anyway" in meter.stop_message(stop)
    meter.allow_over_budget_once()
    meter.begin_turn()
    assert meter.check()[1] is None
    assert all(s["skipped"] for s in meter.status())
    meter.begin_turn()  # only once
    assert meter.check()[1]["scope"] == "day"
    meter.budget = Budget(project_tokens=1)
    assert meter.check()[1]["scope"] == "project"


def test_budget_from_settings():
    s = Settings(budget_turn_usd=0.5, budget_day_tokens=2000000, budget_warn_at=90)
    b = budget_from(s)
    assert (b.turn_usd, b.day_tokens, b.warn_at) == (0.5, 2000000, 0.9)
    assert budget_from(Settings()).active is False
    assert budget_from(Settings(budget_turn_usd="nonsense")).turn_usd == 0


def test_usage_report_and_cost_line():
    meter = CostMeter(price_for("claude-opus-5-5"), Budget(turn_usd=1), model="claude-opus-5-5")
    meter.begin_turn()
    meter.add(Usage(1000, 800, 20000, 500))  # input, output, cache reads, cache writes
    report = usage_report(meter)
    assert "last request" in report and "$4 in / $0.2 cached" in report and "$1.00 for this request" in report
    line = cost_line(meter.snapshot())
    assert line.startswith("this request: 21.5k in (20.0k cached) / 800 out, $0.0") and "conversation $0.0" in line
    unknown = CostMeter(None, model="mystery")
    unknown.begin_turn()
    unknown.add(Usage(10, 0, 0, 1))
    assert "unknown for mystery" in usage_report(unknown) and "price unknown" in cost_line(unknown.snapshot())


# ----------------------------------------------------------------------
# budgets in the agent loop
# ----------------------------------------------------------------------

class Billed(Provider):
    """Scripted responses, each billed with the given usage."""

    kind = "fake"

    def __init__(self, script, usage):
        super().__init__(ProviderConfig(kind="fake", model="fake"))
        self.script = list(script)
        self.usage = usage
        self.tools = []

    def generate(self, request, on_event=None, cancel=None):
        self.tools.append([t.name for t in request.tools])
        item = self.script.pop(0)
        if isinstance(item, str):
            return ChatResponse(Message("assistant", [TextBlock(item)]), STOP_END, usage=self.usage)
        return ChatResponse(Message("assistant", list(item)), STOP_TOOL_USE, usage=self.usage)


def registry():
    reg = ToolRegistry()

    @reg.tool("add", "add numbers", {"a": num("a"), "b": num("b")}, required=["a", "b"])
    def add(ctx, a):
        return {"sum": a["a"] + a["b"]}

    for group in GROUPS.values():
        for name in group[1]:
            reg.tool(name, "specialised tool " + name, {})(lambda ctx, a: "ok")
    return reg


def add_call(i):
    return [ToolCall("c%d" % i, "add", {"a": i, "b": 1})]


def billed_agent(script, usage, budget, **settings):
    provider = Billed(script, usage)
    agent = Agent(provider, registry(), ToolContext(), "system", AgentSettings(**settings))
    agent.meter.price = Price(4, 20, 0.2, 5)  # $/MTok
    agent.meter.budget = budget
    return agent, provider


def test_turn_budget_stops_cleanly_and_continue_gets_a_fresh_budget():
    usage = Usage(100_000, 10_000)  # $0.60 a call
    agent, provider = billed_agent([add_call(1), add_call(2), add_call(3), "done"], usage, Budget(turn_usd=1.0))
    events = []
    res = agent.run("go", on_event=events.append)
    assert res.status == "budget" and res.steps == 2 and "Paused: the budget of $1.00 for this request" in res.error
    stops = [e.data for e in events if e.kind == "budget" and e.data["level"] == "stop"]
    assert len(stops) == 1 and stops[0]["scope"] == "turn" and stops[0]["used"] == pytest.approx(1.2)
    usage_events = [e.data["cost"] for e in events if e.kind == "usage"]
    assert usage_events[-1]["turn"]["cost"] == pytest.approx(1.2) and usage_events[-1]["price"]["input"] == 4
    # the conversation is consistent: the last tool results are answered by the next turn
    assert agent.messages[-1].role == "user"
    res = agent.run("continue")
    assert res.status == "done" and res.text == "done"
    assert agent.meter.ledger.conversation.calls == 4
    assert [t["status"] for t in agent.meter.ledger.turns] == ["budget", "done"]


def test_warning_event_before_the_limit():
    agent, _ = billed_agent([add_call(1), add_call(2), "done"], Usage(450, 0, 0, 0), Budget(turn_tokens=1000))
    events = []
    res = agent.run("go", on_event=events.append)
    assert res.status == "done"
    warns = [e.data for e in events if e.kind == "budget"]
    assert len(warns) == 1 and warns[0]["level"] == "warn" and warns[0]["unit"] == "tokens"
    assert warns[0]["message"].startswith("90% of the budget used")


def test_day_budget_blocks_new_turns_until_overridden():
    usage = Usage(100_000, 10_000)
    agent, _ = billed_agent(["one", "two", "three"], usage, Budget(day_usd=0.5))
    assert agent.run("a").status == "done"  # the check runs before each call
    res = agent.run("b")
    assert res.status == "budget" and res.steps == 0 and "today" in res.error
    agent.meter.allow_over_budget_once()
    assert agent.run("b").status == "done"
    assert agent.run("c").status == "budget"


def test_unknown_price_counts_tokens_but_never_stops_a_usd_budget():
    agent, _ = billed_agent([add_call(1), "done"], Usage(1000, 10), Budget(turn_usd=0.000001))
    agent.meter.price = None
    events = []
    assert agent.run("go", on_event=events.append).status == "done"
    snap = [e.data["cost"] for e in events if e.kind == "usage"][-1]
    assert snap["price"] is None and snap["turn"]["unpriced"] == 2020 and snap["turn"]["cost"] == 0


# ----------------------------------------------------------------------
# the lean tool set
# ----------------------------------------------------------------------

def test_lean_tool_set_loads_groups_on_request():
    script = [[ToolCall("l1", LOAD_TOOL, {"groups": ["drawings"]})],
              [ToolCall("d1", "create_drawing", {})], "done"]
    agent, provider = billed_agent(script, Usage(1, 1), Budget(), tool_set="lean")
    res = agent.run("make a drawing")
    assert res.status == "done"
    first, second, third = provider.tools
    assert "create_drawing" not in first and LOAD_TOOL in first and "add" in first
    assert "create_drawing" in second and "create_assembly" not in second
    load_spec = [t for t in agent.tool_specs() if t.name == LOAD_TOOL][0]
    assert "drawings" not in load_spec.parameters["properties"]["groups"]["items"]["enum"]
    result = agent.messages[2].content[0]
    assert isinstance(result, ToolResult) and not result.is_error and "create_drawing" in result.text
    # unknown groups are an error the model can read
    agent.provider.script = [[ToolCall("l2", LOAD_TOOL, {"groups": ["nope"]})], "ok"]
    agent.run("x")
    assert agent.messages[-2].content[0].is_error
    # a conversation that already used a group keeps it after a reload; the full set offers only the
    # groups that always wait for load_tools
    fresh, _ = billed_agent([], Usage(), Budget(), tool_set="lean")
    fresh.messages = list(agent.messages)
    assert "create_drawing" in [t.name for t in fresh.tool_specs()]
    full, _ = billed_agent([], Usage(), Budget())
    specs = full.tool_specs()
    assert "export_2d" in [t.name for t in specs] and "create_assembly" not in [t.name for t in specs]
    for t in specs:
        if t.name == LOAD_TOOL:
            assert set(t.parameters["properties"]["groups"]["items"]["enum"]) <= set(ON_REQUEST)


def test_reset_starts_a_new_conversation_tally():
    agent, _ = billed_agent(["a"], Usage(10, 1), Budget(), tool_set="lean")
    agent.loaded_groups.add("drawings")
    agent.run("hi")
    assert agent.meter.ledger.conversation.calls == 1
    agent.reset()
    assert agent.meter.ledger.conversation.calls == 0 and agent.meter.ledger.total.calls == 1
    assert agent.loaded_groups == set()


# ----------------------------------------------------------------------
# prompt caching in the request bodies
# ----------------------------------------------------------------------

TOOLS = [ToolSpec("make_box", "Make a box", {"type": "object", "properties": {"length": {"type": "number"}}})]


def conversation(steps):
    msgs = [Message("user", [TextBlock("<freecad_context>doc</freecad_context>"), TextBlock("make a box")])]
    for i in range(steps):
        msgs.append(Message("assistant", [TextBlock("step %d" % i), ToolCall("c%d" % i, "make_box", {"length": i})]))
        msgs.append(Message("user", [ToolResult("c%d" % i, "make_box", [TextBlock('{"created": "Box%d"}' % i)])]))
    return msgs


@pytest.mark.parametrize("kind,url", [("anthropic", None), ("openai", "https://api.openai.com/v1"), ("gemini", None)])
def test_request_prefix_is_stable_across_steps(kind, url):
    """Each step only appends to the previous request, so the provider's prompt cache can serve it."""
    p = create_provider(ProviderConfig(kind=kind, model="m", api_key="k", base_url=url or ""))
    bodies = [costs.build_body(p, ChatRequest("system", conversation(n), TOOLS)) for n in (1, 2, 3)]
    key = "contents" if kind == "gemini" else "messages"
    for a, b in zip(bodies, bodies[1:]):
        assert {k: v for k, v in a.items() if k != key} == {k: v for k, v in b.items() if k != key}
        assert b[key][:len(a[key])] == a[key]


def test_anthropic_cache_breakpoints():
    p = create_provider(ProviderConfig(kind="anthropic", model="claude-opus-5-5", api_key="k"))
    body = p.build_body(ChatRequest("system", conversation(1), TOOLS), True)
    assert body["system"][-1]["cache_control"] == {"type": "ephemeral"}  # tools + system
    assert body["cache_control"] == {"type": "ephemeral"}  # the whole conversation so far
    off = create_provider(ProviderConfig(kind="anthropic", model="claude-opus-5-5", api_key="k",
                                         options={"prompt_caching": False}))
    body = off.build_body(ChatRequest("system", conversation(1), TOOLS), True)
    assert "cache_control" not in body and "cache_control" not in json.dumps(body["system"])


def test_openai_prompt_cache_key():
    def body(url, **options):
        p = create_provider(ProviderConfig(kind="openai", model="gpt-5", api_key="k", base_url=url, options=options))
        return p.build_body(ChatRequest("system", conversation(1), TOOLS), True)

    key = body("https://api.openai.com/v1")["prompt_cache_key"]
    assert key.startswith("openfillet-") and len(key) <= 64
    assert body("https://api.openai.com/v1")["prompt_cache_key"] == key  # stable
    other = create_provider(ProviderConfig(kind="openai", model="gpt-5", api_key="k", base_url="https://api.openai.com/v1"))
    assert other.build_body(ChatRequest("other system", conversation(1), TOOLS), True)["prompt_cache_key"] != key
    assert "prompt_cache_key" not in body("http://localhost:11434/v1")  # other servers may reject it
    assert body("https://api.openai.com/v1", prompt_cache_key="mine")["prompt_cache_key"] == "mine"
    assert "prompt_cache_key" not in body("https://api.openai.com/v1", prompt_cache_key=False)


def test_compact_descriptions():
    text = """First line.
        Indented second line,
          more.
    """
    assert compact_description(text) == "First line.\nIndented second line,\nmore."
    assert compact_description("") == ""


# ----------------------------------------------------------------------
# the measurement helpers (bench/costs.py)
# ----------------------------------------------------------------------

def png(width, height):
    raw = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"
    return base64.b64encode(raw + b"\x00" * 3000).decode()


def test_image_tokens_and_png_size():
    assert costs.png_size(png(1024, 768)) == (1024, 768)
    assert costs.png_size("not an image") == (1024, 768)
    assert costs.image_tokens("anthropic", 1024, 768) == 1049
    assert costs.image_tokens("anthropic", 3136, 3136) == costs.image_tokens("anthropic", 1568, 1568)
    assert costs.image_tokens("openai", 1024, 768) == 85 + 170 * 4
    assert costs.image_tokens("openai", 512, 512) == 85 + 170
    assert costs.image_tokens("gemini", 300, 300) == 258
    assert costs.image_tokens("gemini", 1024, 768) == 516


def test_components_and_cache_simulation():
    msgs = conversation(3)
    msgs[-1].content.append(TextBlock("note"))
    msgs[-1].content[0].content.append(ImageBlock(png(1024, 768)))
    requests = [ChatRequest("s" * 400, msgs[:n], TOOLS) for n in (1, 3, 5, 7)]
    for name in ("anthropic", "openai", "gemini"):
        p = costs.make_provider(name)
        comp = costs.components(p, requests[-1])
        assert comp["system"] == 400 and comp["context"] == len("<freecad_context>doc</freecad_context>")
        assert comp["user"] == len("make a box") + len("note") and comp["tool_results"] > 0 and comp["tools"] > 0
        assert comp["images"] == costs.image_tokens(name, 1024, 768) * 4
    p = costs.make_provider("anthropic")
    sim = costs.simulate_cache(p, requests)
    assert sim[0]["cached"] == 0 and sim[0]["cache_write"] == sim[0]["total"]
    # every later request reads what the one before it wrote (if past the minimum cacheable size)
    for prev, cur in zip(sim, sim[1:]):
        assert cur["cached"] in (0, prev["total"])
    big = [ChatRequest("s" * 8000, r.messages, TOOLS) for r in requests]
    sim = costs.simulate_cache(p, big)
    assert all(cur["cached"] == prev["total"] for prev, cur in zip(sim, sim[1:]))
    oa = costs.simulate_cache(costs.make_provider("openai"), big)
    assert oa[0]["cached"] == 0 and all(s["cached"] % 128 == 0 and s["cache_write"] == 0 for s in oa)
    assert oa[-1]["cached"] > 0
    report = costs.breakdown("anthropic", big)
    t = report["totals"]
    assert t["input_tokens"] == t["cached"] + t["cache_write"] + t["uncached"]
    assert t["cost"] < t["cost_without_cache"]
    assert len(report["steps"]) == 4 and report["model"] == "claude-opus-5-5"
