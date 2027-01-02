# Cost: where the tokens go, and how the copilot keeps them in check

A review found that one simple enclosure used 162k input tokens, and that nothing showed the cost,
capped it, or stopped a tool loop before the 40-step limit. This page measures where the input tokens
of such a turn go, says what changed and what it saves, and describes the cost display, the budgets
and the loop guard.

All token numbers here are **estimates** made without calling any API: about 4 characters per token
for text (the agent's own estimate; JSON-heavy text such as tool schemas usually needs somewhat more
tokens than that), and the providers' documented formulas for images. Costs are list prices times
those estimates. Output tokens are not included: the turns were scripted, so there is no real model
output to count.

## How it was measured

`bench/cost_breakdown.py` runs conversations through the real agent loop and the real FreeCAD
tools, records every request the agent sends, and rebuilds each request body with the Anthropic,
OpenAI and Gemini adapters (`openfillet/bench/costs.py`):

```bash
FREECAD_LIB=/path/to/freecad/lib python bench/cost_breakdown.py --json costs.json
```

- **Enclosure:** a scripted conversation in place of a model's tool calls, using the README example
  ("a 60 x 40 x 20 mm enclosure with 2 mm walls, open at the top, and 3 mm fillets on the outside
  vertical edges"): create the block, list its vertical edges, fillet them, find the top face,
  shell, check the geometry and measure, take a screenshot, answer; then a follow-up turn (a cable
  hole: cylinder, cut, check, answer). 12 requests in all, no tool errors, both turns done.
- **Benchmark cassettes:** the seven recordings in `bench/cassettes`, replayed so the requests are
  exactly the ones that were recorded.

Each request body is split into components (tool definitions, system prompt, the
`<freecad_context>` document summary, the user's text, the assistant's text and tool calls, tool
results, images, and the JSON structure around them). A cache simulation then works out how much of
each request the provider's prompt cache can serve, given the requests before it (Anthropic: cache
entries at the breakpoints, a request reads the longest entry it starts with; OpenAI and Gemini: the
longest prefix shared with an earlier request, if past the provider's minimum, assuming the request
reaches the machine that holds the cache).

## Where the tokens go

Every step of a tool loop is a new request that sends **everything again**: the tool definitions,
the system prompt and the whole conversation so far. The enclosure conversation, as the Anthropic
adapter sends it (estimated tokens, after the changes below):

| Step | Msgs | Tools | System | User+context | Assistant | Tool results | Images | JSON | Total | Cached |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 13,714 | 1,434 | 61 | 0 | 0 | 0 | 81 | 15,290 | 0 |
| 2 | 3 | 13,714 | 1,434 | 61 | 45 | 82 | 0 | 146 | 15,482 | 15,291 |
| 3 | 5 | 13,714 | 1,434 | 61 | 60 | 236 | 0 | 216 | 15,721 | 15,482 |
| 4 | 7 | 13,714 | 1,434 | 61 | 86 | 324 | 0 | 274 | 15,893 | 15,720 |
| 5 | 9 | 13,714 | 1,434 | 61 | 102 | 365 | 0 | 330 | 16,006 | 15,894 |
| 6 | 11 | 13,714 | 1,434 | 61 | 127 | 452 | 0 | 388 | 16,176 | 16,006 |
| 7 | 13 | 13,714 | 1,434 | 61 | 143 | 576 | 0 | 488 | 16,416 | 16,179 |
| 8 | 15 | 13,714 | 1,434 | 61 | 150 | 592 | 1,049 | 560 | 17,560 | 16,414 |
| 9 | 17 | 13,714 | 1,434 | 160 | 184 | 592 | 1,049 | 599 | 17,732 | 17,562 |
| 10 | 19 | 13,714 | 1,434 | 160 | 225 | 678 | 1,049 | 655 | 17,915 | 17,733 |
| 11 | 21 | 13,714 | 1,434 | 160 | 248 | 762 | 1,049 | 714 | 18,081 | 17,914 |
| 12 | 23 | 13,714 | 1,434 | 160 | 256 | 827 | 1,049 | 773 | 18,213 | 18,082 |

Over the 12 requests that is about **200k input tokens**: the same order as the 162k the review saw
for one enclosure. The shares:

| Component | Tokens | Share |
|---|---:|---:|
| Tool definitions (50 tools) | 164,568 | 82% |
| System prompt | 17,208 | 9% |
| Tool results | 5,486 | 3% |
| Screenshot (one, 1024 x 768) | 5,245 | 3% |
| JSON structure | 5,224 | 3% |
| Assistant text and tool calls | 1,626 | 1% |
| Document summary + user text | 1,128 | 1% |

So the input of a turn is roughly *P x N + g x N(N-1)/2* for *N* steps, with a fixed prefix *P*
(tools and system prompt, about 15.1k tokens) and a growth *g* per step (here 150 to 250 tokens,
plus about 1k once a screenshot is in the history). Resending the history makes the total grow
**quadratically** with the number of steps, but for CAD tool loops the linear term dominates:
about 182k of the 200k is the fixed prefix, sent 12 times. The quadratic term grows with long turns and
especially with screenshots, which stay in every later request until compaction removes them
(screenshots older than the last 6 turns; see the README's "Long conversations").

The document summary is sent once per user message (not per step), and the tool results are compact
JSON, so neither is a significant cost. A screenshot is the largest single result: the default
1024 x 768 capture is about 1,049 tokens for Anthropic, 765 for OpenAI and 516 for Gemini
(`capture_view` accepts at most 1920 px a side; Anthropic scales images down to 1568 px anyway).

## What changed, and what it saves

Totals over the enclosure conversation (input side only; costs at the built-in list prices for
claude-opus-5-5, gpt-5 and gemini-2.5-pro):

| Variant | Provider | Tool tokens | Input tokens | Cached | Cache writes | Uncached | Cost, no cache | Cost, cached |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| before | Anthropic | 167,556 | 203,473 | 185,016 | 18,457 | 0 | $0.814 | $0.129 |
| before | OpenAI | 167,556 | 201,780 | 182,946 | 0 | 18,834 | $0.252 | $0.046 |
| before | Gemini | 160,200 | 192,254 | 175,114 | 0 | 17,140 | $0.240 | $0.043 |
| after | Anthropic | 164,568 | 200,485 | 182,277 | 18,208 | 0 | $0.802 | $0.128 |
| after | OpenAI | 164,568 | 198,792 | 180,119 | 0 | 18,673 | $0.248 | $0.046 |
| after | Gemini | 157,224 | 189,278 | 172,386 | 0 | 16,892 | $0.237 | $0.043 |
| lean | Anthropic | 120,816 | 156,733 | 142,168 | 14,565 | 0 | $0.627 | $0.101 |
| lean | OpenAI | 120,816 | 155,040 | 140,329 | 0 | 14,711 | $0.194 | $0.036 |
| lean | Gemini | 115,440 | 147,494 | 134,084 | 0 | 13,410 | $0.184 | $0.034 |

"Before" is the code before this work (tool descriptions with their docstring indentation, no cache
breakpoint after the system prompt); "after" is the default now; "lean" is the opt-in lean tool set.

What this shows, plainly:

- **Prompt caching is what makes the 200k affordable, and it was already on for Anthropic.** The
  Anthropic adapter already asked for automatic caching (a breakpoint at the end of each request),
  so within one conversation each request reads everything the previous one wrote: about 90% of the
  input tokens are cache reads, billed at a twentieth of the input price on Claude Opus 5.5. That is
  the difference between $0.80 and $0.13 for this conversation. OpenAI and Gemini cache prefixes
  automatically, so their "cached" numbers are the best case (their caching is best-effort).
- **A stable prefix.** Each step's request only appends to the one before (same tools, same system
  prompt, same earlier messages, byte for byte); `tests/test_cost.py` checks this for all three
  adapters. Nothing volatile (time, step counters) is in the prefix.
- **Cache breakpoint after the system prompt (Anthropic).** The tools and the system prompt now get a
  cache entry of their own. Within a conversation this changes nothing measurable (the
  end-of-request entry already covers them), which is why "before" and "after" cost about the same.
  It helps where the conversation part changes: after a compaction, after an undo of a turn, and in
  new conversations within the cache's lifetime, which then read the 15k-token prefix instead of
  writing it again. The option `prompt_caching: false` in a profile turns both breakpoints off.
- **`prompt_cache_key` (OpenAI).** Requests to api.openai.com carry a key derived from the system
  prompt and the tool names, which helps requests that share the prefix reach the same cache. It does
  not change token counts. Other OpenAI-compatible servers do not get it (they may reject unknown
  fields); a profile can set `prompt_cache_key` to its own string, or to `false`.
- **Trimmed tool descriptions.** Tool descriptions are sent without the indentation of the docstrings
  they are written in: 1.8% fewer tool tokens, with the same text. The rest of the schemas is
  descriptions the model needs (the descriptions of tools and parameters are over half of the
  schema text); cutting them would trade capability for tokens, so they were left alone.
- **Lean tool set (opt-in).** With **Settings, Behaviour, Lean tool set** (`tool_set: "lean"`), the
  drawing, assembly and cutting-file tools (11 tools when measured; the manufacturing checks and the
  later drawing tools have been added to these groups since) are left out of the requests, and a small
  `load_tools` tool lists them; when the model asks for a group, its tools are in every request from
  the next step on. A conversation that has already used a group keeps it. This cuts the tool
  definitions by 27% and the turn's input by 22%. Loading a group changes the prefix once, so the
  cache is rebuilt once. It is off by default because a model has to know to ask; the system prompt
  is unchanged. A profile whose declared context window is small (a local model: 32k tokens by
  default) gets it whatever the setting says, when every tool definition would take more than half of
  that window. The lean set also defers a few groups that the full set keeps: imported meshes, text and
  logos, the cutting files and manufacturing checks, materials and mass properties, loft and sweep with
  the other shaping tools, and reworking sketches and features (re-attach, offset, trim, reorder,
  suppress, set the tip). What stays in every request of a small window is the system prompt and the
  tools for looking at a model, sketching, the basic features, holes, import and export.
- **Specialised groups on request.** Some groups wait for `load_tools` with the full tool set too
  (`ON_REQUEST` in `openfillet/agent/toolsets.py`: drawings, assemblies, standard parts, external threads,
  sheet metal, 3D printing (design rules, print plans and slicing), stress analysis and the other analyses
  (several parts, vibration, heat, topology optimisation, flow, dynamics), design variants, CNC toolpaths,
  part cost estimates, hand calculations, feature recognition and rendered pictures): work that most conversations never need, so their definitions do
  not cost every request. The `load_tools` description lists them with their tools, and the model loads
  one when the request calls for it.
- **Budgets are checked before compaction too**, so a summary request is not sent once a budget is
  used up.

The benchmark cassettes (replayed; short tasks, so mostly the fixed prefix):

| Task | Requests | Anthropic in | OpenAI in | Gemini in | Anthropic cached |
|---|---:|---:|---:|---:|---:|
| box-basic | 2 | 30,764 | 30,728 | 29,467 | 15,295 |
| edit-step-fillet | 3 | 46,545 | 46,499 | 44,582 | 30,838 |
| export-step | 3 | 46,253 | 46,206 | 44,295 | 30,719 |
| followup-taller | 5 | 78,800 | 78,704 | 75,425 | 62,585 |
| measure-volume | 2 | 30,713 | 30,679 | 29,416 | 15,296 |
| param-plate | 4 | 61,971 | 61,905 | 59,337 | 46,256 |
| plate-4-holes | 4 | 63,957 | 63,938 | 61,210 | 47,586 |

The biggest lever left is the number of steps: every step costs at least the 15k-token prefix (cheap
when cached, but not free), which is why the loop guard below matters.

## Seeing the cost

Every model call is priced as it happens, from the usage the provider reports: uncached input, cache
reads, cache writes and output tokens.

- **Web app:** under the chat, *Request: 84.3k in (78.0k cached) / 200 out · $0.045 · Conversation:
  $0.045 · Project: $0.045*, plus any budget at 80% or more of its limit. *Details* (or the project
  menu, **Usage and cost…**) opens a table for the last request, this conversation, today and all
  time, the model's prices and where they come from, the budgets and the last requests.
  `GET /api/projects/<id>/usage` returns the same data.
- **FreeCAD panel:** each turn's usage line shows the cost; **Usage and cost...** in the panel's menu
  shows the report.
- **CLI:** after each request, `[this request: 21.5k in (20.0k cached) / 800 out, $0.026 · conversation
  $0.026]`; `/usage` prints the report.

Usage is kept on disk: per project in the web app (`usage.json` in the project's folder), and next
to the settings file for the FreeCAD add-on (`usage-freecad.json`) and the CLI (`usage-cli.json`).
"New conversation" starts a new conversation total; the project total stays.

### Prices

The built-in table (`openfillet/llm/pricing.py`) holds list prices in US dollars per million tokens,
checked on **2026-12-20** (claude-opus-5-6 and claude-sonnet-5-6 on 2027-01-02):

| Model | Input | Cache read | Cache write | Output |
|---|---:|---:|---:|---:|
| claude-fable-5-2, claude-mythos-5-2 | 8.00 | 0.20 | 10.00 | 40.00 |
| claude-fable-5-1, claude-mythos-5-1 | 10.00 | 0.25 | 12.50 | 50.00 |
| claude-fable-5 | 10.00 | 1.00 | 12.50 | 50.00 |
| claude-opus-5-6, claude-opus-5-5 | 4.00 | 0.20 | 5.00 | 20.00 |
| claude-opus-5, claude-opus-4-8, claude-opus-4-7, claude-opus-4-6 | 5.00 | 0.50 | 6.25 | 25.00 |
| claude-sonnet-5-6, claude-sonnet-5-5 | 2.00 | 0.10 | 2.50 | 10.00 |
| claude-sonnet-5 | 2.00 | 0.20 | 2.50 | 10.00 |
| claude-sonnet-4-6 | 3.00 | 0.30 | 3.75 | 15.00 |
| claude-haiku-5-5 | 0.10 | 0.01 | 0.125 | 0.50 |
| claude-haiku-4-5 | 1.00 | 0.10 | 1.25 | 5.00 |
| gpt-6.3-astra, gpt-6.2-astra | 8.00 | 0.40 | 10.00 | 40.00 |
| gpt-6-astra | 10.00 | 1.00 | 12.50 | 50.00 |
| gpt-6.2-sol, gpt-6.1-sol | 2.00 | 0.10 | 2.50 | 10.00 |
| gpt-6-sol | 2.00 | 0.20 | 2.50 | 10.00 |
| gpt-6.1-terra | 1.00 | 0.05 | 1.25 | 5.00 |
| gpt-6-luna | 0.10 | 0.01 | 0.125 | 0.50 |
| gpt-5.6-sol | 5.00 | 0.50 | 6.25 | 30.00 |
| gpt-5.6-terra | 2.00 | 0.20 | 2.50 | 12.00 |
| gpt-5.6-luna | 0.20 | 0.02 | 0.25 | 1.20 |
| gpt-5.5 | 5.00 | 0.50 | 5.00 | 30.00 |
| gpt-5.4 | 2.50 | 0.25 | 2.50 | 15.00 |
| gpt-5.4-mini | 0.75 | 0.075 | 0.75 | 4.50 |
| gpt-5.4-nano | 0.20 | 0.02 | 0.20 | 1.25 |
| gpt-5, gpt-5.1 | 1.25 | 0.125 | 1.25 | 10.00 |
| gpt-5-mini | 0.25 | 0.025 | 0.25 | 2.00 |
| gpt-5-nano | 0.05 | 0.005 | 0.05 | 0.40 |
| gpt-5.2 | 1.75 | 0.175 | 1.75 | 14.00 |
| gpt-4.1 | 2.00 | 0.50 | 2.00 | 8.00 |
| gemini-4-carbon | 4.00 | 0.20 | 4.00 | 20.00 |
| gemini-4-neon | 3.00 | 0.15 | 3.00 | 15.00 |
| gemini-4-hydrogen | 1.50 | 0.075 | 1.50 | 7.50 |
| gemini-2.5-pro | 1.25 | 0.125 | 1.25 | 10.00 |
| gemini-2.5-flash | 0.30 | 0.03 | 0.30 | 2.50 |
| gemini-3.1-pro-preview | 2.00 | 0.20 | 2.00 | 12.00 |

Some models charge more for a request with a long prompt (cached tokens included), and then for all of
its tokens. Each request is priced by its own length:

| Model | Prompt over | Input and cache | Output |
|---|---:|---:|---:|
| claude-haiku-5-5 | 100,000 tokens | × 5 | × 5 |
| gemini-2.5-pro, gemini-3.1-pro-preview | 200,000 tokens | × 2 | × 1.5 |
| gpt-6 and gpt-5.6 models, gpt-5.5, gpt-5.4 | 272,000 tokens | × 2 | × 1.5 |

Sources: the pricing pages of [Anthropic](https://platform.claude.com/docs/en/about-claude/pricing),
[OpenAI](https://developers.openai.com/api/docs/pricing) and
[Google](https://ai.google.dev/gemini-api/docs/pricing). Cache writes are 1.25 times the input price for
Anthropic's 5-minute entries and, from GPT-5.6 on, OpenAI's 30-minute entries. Google will charge the same
on Gemini 4 models from 2027-01-12; the table does not have that yet. gpt-5, gpt-5-mini, gpt-5-nano,
gemini-2.5-pro and gemini-2.5-flash are no longer on those pages and keep their earlier prices. Model ids with a snapshot suffix (`-20251001`,
`-2025-08-07`, `-latest`) or a provider prefix (`anthropic/`, `models/`, Bedrock's `us.anthropic.`)
use the same row.

A profile can set its own prices in its options, with the keys the benchmark already uses:
`price_in_per_mtok` and `price_out_per_mtok`, and optionally `price_cached_per_mtok` and
`price_cache_write_per_mtok` (without them, cache reads and writes cost the input price, unless the
input price matches the built-in row). A profile's own prices apply at any prompt
length. A model with neither is shown as **price unknown**: its tokens
are counted, and token budgets apply, but dollar budgets cannot. Models on `localhost` (Ollama, LM
Studio) cost $0.

## Budgets

**Settings, Behaviour, Cost and limits** (in `config.json`: `budget_turn_usd`, `budget_turn_tokens`,
`budget_day_usd`, `budget_day_tokens`, `budget_project_usd`, `budget_project_tokens`; 0 means no
limit; `budget_warn_at`, default 0.8):

- per request (one message and all the model calls it leads to), per day and per project, in US
  dollars or in tokens (all tokens: input including cache reads and writes, and output). In the web
  app "per day" is per project; the FreeCAD add-on and the CLI each keep one total;
- at 80% of a limit the conversation shows a warning (once per request and limit);
- at the limit the copilot stops **before** the next model call, so the conversation stays
  consistent, and says which budget was reached. For the per-request budget, any new message
  continues with a fresh budget (**Continue** in the web app). For the day and project budgets,
  **Continue anyway** in the web app (or answering yes in the FreeCAD panel or the CLI) runs one more
  request past them; otherwise raise the limit in Settings.

The FreeCAD settings dialog has the per-request and per-day dollar budgets; the CLI takes
`--budget USD` (per request) and `--max-steps N`.

## Loop guard

The step limit (`max_steps`, default 40, in Settings) is the last line of defence. Before it, the
loop guard (`openfillet/agent/guard.py`) watches each step's tool calls, their results and the
document's state (a fingerprint of the objects, their sizes and topology):

| Pattern | Nudge at | Stop at |
|---|---:|---:|
| the same call with the same arguments while the model does not change | 3 | 5 |
| the same tool failing in a row (any arguments) | 3 | 5 |
| steps in a row without a change to the model (or an exported file) | 10 | 20 |
| returns to an earlier state of the model (undo and redo, edits that cancel out) | 2 | 4 |

A nudge is a short note after the step's tool results, asking the model to use what it has, change
the approach, finish, or ask the user; the interfaces show it. At a stop the turn ends with status
"loop" and a message; sending a message continues. Without a fingerprint (contexts other than
FreeCAD's), a successful modifying call counts as a change, and oscillation is the same two steps
alternating. Turn it off with **Stop the copilot when it goes round in circles** (`loop_guard`).
`tests/test_loop_guard.py` drives each pattern with the scripted model.
