"""The agent loop: model <-> tools until the model is done.

The loop is UI-agnostic. It reports progress through ``on_event`` callbacks
and runs every FreeCAD interaction through an *executor*, so the GUI can run
the model in a worker thread while tool calls execute on FreeCAD's main
thread (FreeCAD is not thread-safe).

History is append-only: earlier messages are never edited. What the provider
receives is a *request view* of that history (``compaction.py``), computed
once at the start of each user turn and only appended to during the turn's
tool loop. When the conversation outgrows the model's context window, a
compaction event drops old screenshots and document snapshots, shortens old
tool results or summarizes old turns - in the view only. Between events the
view grows append-only too, which keeps provider-side prompt caches valid and
is required by providers that bind reasoning state to the exact conversation.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from ..llm.attachments import ATTACHMENT_NOTE_PREFIX, split_supported
from ..llm.base import ContextLengthError, Provider, ProviderError
from ..llm.http import CancelledError, CancelToken
from ..llm.types import (
    STOP_MAX_TOKENS,
    STOP_REFUSAL,
    ChatRequest,
    ChatResponse,
    ImageBlock,
    Message,
    StreamEvent,
    TextBlock,
    ToolCall,
    ToolResult,
    ToolSpec,
    Usage,
)
from ..tools.registry import ToolContext, ToolError, ToolRegistry
from ..untrusted import clean
from . import compaction
from .compaction import Checkpoint, build_view, estimate_message, estimate_messages, estimate_text, estimate_tools
from .guard import GuardSettings, LoopGuard, nudge_text, stop_text
from .toolsets import LOAD_TOOL, GROUPS, ON_REQUEST, lean_specs, requested_groups, used_groups
from .usage import CostMeter

# After a compaction the request should be at most this share of the threshold, so that the
# conversation can grow for a while before the next compaction (each one restarts prompt caches).
COMPACT_TARGET_SHARE = 0.75
SUMMARY_MAX_TOKENS = 16000
# Stored (and replayed) in place of a reply that had no text and no tool calls.
REFUSED_REPLY = "[No reply: the model declined this request.]"
EMPTY_REPLY = "[No reply: the model returned nothing.]"
TRUNCATED_REPLY = "[No reply: the output token limit was reached before any text.]"


class DirectExecutor:
    """Runs callables in the calling thread (headless use)."""

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return fn(*args, **kwargs)


@dataclass
class AgentSettings:
    max_steps: int = 40  # model calls per user turn
    max_tokens: Optional[int] = None  # override the profile's output limit
    include_context: bool = True  # prepend <freecad_context> to user turns
    auto_approve_risky: bool = False  # run risky tools (run_python) without asking
    provider_retries: int = 2  # extra attempts on retryable provider errors
    disabled_tools: Sequence[str] = ()
    # context management
    context_management: bool = True  # compact automatically when the conversation gets too long
    context_window: int = 0  # model context window in tokens; 0 = unknown (a conservative default)
    compact_threshold: float = 0.7  # compact when a request would pass this share of the window
    keep_recent_turns: int = 6  # turns that automatic compaction keeps verbatim
    # cost control
    # "lean": specialised tool groups only on request (toolsets.py). A profile with a small declared
    # context window gets that whatever this says (Agent._small_window).
    tool_set: str = "full"
    guard: GuardSettings = field(default_factory=GuardSettings)  # loop guard (guard.py)


@dataclass
class AgentEvent:
    """kind: text | thinking | tool_call_start | tool_start | tool_end | assistant_message |
    usage | retry | status | compacted | budget | loop_guard | error | turn_end

    ``status`` carries ``state``: "thinking" (with ``step``) or "compacting". ``compacted`` reports a
    compaction: ``changed``, ``before`` and ``after`` (estimated request tokens), ``summarized_turns``,
    ``mode`` (auto | reactive | manual) and ``error`` (why summarizing failed, if it did).

    ``usage`` carries ``cost``, the :class:`~.usage.CostMeter` snapshot (turn, conversation, project,
    today, price, budgets). ``budget`` reports a budget: ``level`` "warn" or "stop", ``scope``, ``unit``,
    ``limit``, ``used`` and ``message``. ``loop_guard`` reports ``kind``, ``action`` (nudge | stop) and
    ``message``."""

    kind: str
    data: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TurnResult:
    status: str  # done | cancelled | max_steps | refusal | truncated | budget | loop | error
    text: str = ""
    error: Optional[str] = None
    steps: int = 0
    tool_calls: int = 0
    service_error: bool = False  # the model's service failed or refused, rather than the model
    service_status: Optional[int] = None  # its HTTP status, when it gave one


EventCallback = Callable[[AgentEvent], None]
Approver = Callable[[str, Dict[str, Any]], bool]


class _Anchor(NamedTuple):
    """The size the provider reported for the last request, and what that request covered."""

    key: Tuple[Any, ...]  # checkpoint and model the request was built with
    count: int  # len(messages) when it was sent
    tokens: int  # input tokens the provider counted (cache reads and writes included)
    output: int  # output tokens of its response
    fixed: int  # estimate of the system prompt and tools at the time


class Agent:
    def __init__(
        self,
        provider: Provider,
        registry: ToolRegistry,
        tool_context: ToolContext,
        system_prompt: str,
        settings: Optional[AgentSettings] = None,
        executor: Any = None,
        approver: Optional[Approver] = None,
        context_builder: Optional[Callable[[], str]] = None,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.ctx = tool_context
        self.system_prompt = system_prompt
        self.settings = settings or AgentSettings()
        self.executor = executor or DirectExecutor()
        self.approver = approver
        self.context_builder = context_builder
        self.messages: List[Message] = []
        self.checkpoint = Checkpoint()  # compaction state; saved with the conversation
        # Optional cheaper model for summaries (None: the current provider) and its window (0: same).
        self.summary_provider: Optional[Provider] = None
        self.summary_window = 0
        self.usage = Usage()
        self.last_usage = Usage()
        self._view: Optional[List[Message]] = None  # request view of messages[:_view_base] for this turn
        self._view_base = 0
        self._anchor: Optional[_Anchor] = None
        self._ratio = 1.0  # provider tokens per estimated token, from the last request
        self._learned: Optional[Tuple[Tuple[str, str], int]] = None  # (model, limit) from a "too long" error
        # cost control: what calls cost and the budgets (usage.py), the loop guard (guard.py), and the
        # tool groups loaded on request with the lean tool set (toolsets.py)
        self.meter = CostMeter(model=provider.config.model)
        self.summary_price: Any = "default"  # price of summary_provider's model (None: unknown)
        self.guard = LoopGuard(self.settings.guard)
        self.loaded_groups: set = set()
        self._tools_changed = False
        self._lean = self.settings.tool_set == "lean"  # set by tool_specs(): also for small context windows

    # ------------------------------------------------------------------
    def reset(self) -> None:
        self.messages = []
        self.checkpoint = Checkpoint()
        self.usage = Usage()
        self.last_usage = Usage()
        self._view, self._anchor = None, None
        self.loaded_groups = set()
        self.meter.reset_conversation()
        if hasattr(self.ctx, "python_namespace"):
            self.ctx.python_namespace = None

    def restore(self, messages: List[Message], checkpoint: Optional[Checkpoint] = None) -> None:
        """Continue a saved conversation (see ``session.read_session``)."""
        self.messages = list(messages)
        self.checkpoint = checkpoint or Checkpoint()
        self._view, self._anchor = None, None

    def tool_specs(self):
        specs = self.registry.specs(gui_available=getattr(self.ctx, "view_available", self.ctx.gui_available))
        disabled = set(self.settings.disabled_tools)
        if not self.provider.supports_images:
            disabled.add("capture_view")
        specs = [s for s in specs if s.name not in disabled]
        loaded = self.loaded_groups | used_groups(self.messages)
        full = lean_specs(specs, loaded, ON_REQUEST)
        self._lean = self.settings.tool_set == "lean" or self._small_window(full)
        return lean_specs(specs, loaded) if self._lean else full

    def _small_window(self, specs: Sequence[ToolSpec]) -> bool:
        """True when the system prompt and every tool definition would fill more than half of the
        profile's declared context window (a local model: 32k tokens by default), leaving too little
        for the conversation. The specialised tool groups are then loaded on request, as with the
        lean tool set (toolsets.py)."""
        window = int(self.settings.context_window or 0)
        return window > 0 and 2 * self._fixed_tokens(specs) > window

    # ------------------------------------------------------------------
    def run(
        self,
        user_text: str,
        images: Sequence[Any] = (),
        on_event: Optional[EventCallback] = None,
        cancel: Optional[CancelToken] = None,
    ) -> TurnResult:
        """One user turn. ``images`` are the user's attachments: ``ImageBlock`` and ``DocumentBlock``
        (PDF). Front-ends check them first (``llm.attachments.provider_reason``) and tell the user when
        the model cannot take them; any that still reach a model that cannot are replaced by a note."""
        emit = on_event or (lambda e: None)
        cancel = cancel or CancelToken()
        if hasattr(self.ctx, "begin_turn"):
            self.executor.call(self.ctx.begin_turn)

        blocks: List[Any] = []
        if self.settings.include_context and self.context_builder is not None:
            try:
                blocks.append(TextBlock(self.executor.call(self.context_builder)))
            except Exception as exc:  # context is helpful, not essential
                blocks.append(TextBlock("<freecad_context>unavailable: %s</freecad_context>" % clean(exc, 300)))
        # attachments go before the request: models read an image best with the question after it
        kept, notes = split_supported(images, self.provider.supports_images, self.provider.supports_documents)
        blocks.extend(kept)
        if user_text or not kept:
            blocks.append(TextBlock(user_text))
        if notes:
            blocks.append(TextBlock(ATTACHMENT_NOTE_PREFIX + "%s, but the current model cannot take %s. Tell the user "
                                    "so if it matters for the request.]" % (", ".join(notes), "them" if len(notes) > 1 else "it")))
        self._append_user(blocks)

        tools = self.tool_specs()
        result = TurnResult("done")
        self.meter.begin_turn()
        self.guard.settings = self.settings.guard
        self.guard.begin_turn(self._fingerprint() if self.settings.guard.enabled else None)
        try:
            self._run_steps(tools, result, emit, cancel)
        finally:
            self._view = None
            self.meter.end_turn(result.status)
        emit(AgentEvent("turn_end", {"result": result}))
        return result

    def _run_steps(self, tools: List[ToolSpec], result: TurnResult, emit: "EventCallback", cancel: CancelToken) -> None:
        if self._over_budget(result, emit):  # before a compaction too: its summary is a model call
            return
        try:
            self._begin_view(tools, emit, cancel)
        except CancelledError:
            result.status = "cancelled"
            return
        warned = False
        for step in range(self.settings.max_steps):
            if cancel.cancelled:
                result.status = "cancelled"
                return
            if self._over_budget(result, emit):
                return
            problem, fatal = self._window_problem(tools)
            if problem and fatal:
                result.status, result.error = "error", problem
                emit(AgentEvent("error", {"message": problem}))
                return
            if problem and not warned:
                warned = True
                emit(AgentEvent("error", {"message": problem, "warning": True}))
            result.steps = step + 1
            emit(AgentEvent("status", {"state": "thinking", "step": step + 1}))
            streamed: List[str] = []
            try:
                resp = self._generate_fitting(tools, emit, cancel, streamed)
            except CancelledError:
                self._append_interrupted("".join(streamed))
                result.status = "cancelled"
                return
            except ContextLengthError as exc:
                result.status, result.error = "error", "The conversation is too long for this model (%s). Start a new chat." % exc
                emit(AgentEvent("error", {"message": result.error}))
                return
            except ProviderError as exc:
                result.status, result.error = "error", str(exc)
                result.service_error, result.service_status = True, exc.status
                emit(AgentEvent("error", {"message": str(exc)}))
                return

            # A blank reply (refusal, empty or cut-off output) is stored as a short note instead: an empty
            # assistant turn is rejected by providers on every later request, and the turns must alternate.
            blank = resp.message.is_blank
            self.messages.append(_blank_reply(resp.stop_reason) if blank else resp.message)
            self.last_usage = resp.usage
            self.usage.add(resp.usage)
            self._count(resp, emit)
            emit(AgentEvent("assistant_message", {"message": resp.message, "stop_reason": resp.stop_reason}))
            if resp.message.text:
                result.text = resp.message.text

            if resp.stop_reason == STOP_REFUSAL:
                result.status = "refusal"
                result.error = "The model declined this request" + (" (%s)" % resp.refusal_details if resp.refusal_details else "") + "."
                emit(AgentEvent("error", {"message": result.error}))
                return

            calls = resp.message.tool_calls
            if not calls:
                if resp.stop_reason == STOP_MAX_TOKENS:
                    result.status = "truncated"
                    result.error = ("The reply was cut off at the output token limit" +
                                    (" before any text." if blank else "; it is incomplete."))
                    emit(AgentEvent("error", {"message": result.error}))
                elif blank:
                    result.status = "error"
                    result.error = "The model returned an empty reply (stop reason: %s)." % (
                        resp.raw_stop_reason or resp.stop_reason)
                    emit(AgentEvent("error", {"message": result.error}))
                return

            results: List[ToolResult] = []
            for call in calls:
                if cancel.cancelled:
                    results.append(_error_result(call, "Cancelled by the user before this tool ran."))
                    continue
                if resp.stop_reason == STOP_MAX_TOKENS:
                    results.append(_error_result(
                        call, "Not executed: your output hit the token limit and this call may be truncated. "
                              "Split the work into smaller tool calls."))
                    continue
                results.append(self._run_tool(call, emit))
                result.tool_calls += 1
            message = Message("user", list(results))
            self.messages.append(message)
            if cancel.cancelled:
                result.status = "cancelled"
                return
            if self._check_loop(calls, results, message, result, emit):
                return
            if self._tools_changed:  # load_tools: the new tools are in the next request
                self._tools_changed = False
                tools[:] = self.tool_specs()
        result.status = "max_steps"
        result.error = "Stopped after %d model calls (step limit)." % self.settings.max_steps
        emit(AgentEvent("error", {"message": result.error}))

    # ------------------------------------------------------------------
    # context management
    # ------------------------------------------------------------------
    def compact(self, on_event: Optional[EventCallback] = None, cancel: Optional[CancelToken] = None) -> Optional[Dict[str, Any]]:
        """Compact the conversation now (the user asked for it): summarize everything so far.

        The full history stays in ``messages``; only what is sent to the model changes. Returns the
        ``compacted`` event data, or None if there was nothing to compact or it was cancelled.
        """
        emit = on_event or (lambda e: None)
        try:
            return self._compact(self.tool_specs(), emit, cancel or CancelToken(), compaction.MODE_MANUAL)
        except CancelledError:
            return None

    def context_estimate(self) -> Tuple[int, int]:
        """(estimated tokens of the next request without a new message, context window)."""
        tools = self.tool_specs()
        view = build_view(self.messages, self.checkpoint, self.provider.detach)
        return self._estimate_current(view, tools), self.context_window()

    def _window_problem(self, tools: Sequence[ToolSpec]) -> Tuple[Optional[str], bool]:
        """(message, fatal) when the next request does not fit the profile's declared context window.

        Local servers (Ollama, LM Studio, llama.cpp) often cut an over-long prompt silently instead of
        reporting an error, so the model would work without its instructions or tools. If even the
        system prompt and tool definitions do not fit, the turn is refused; a request that is too long
        only because of the conversation gets a warning (compaction could not shrink it enough)."""
        if int(self.settings.context_window or 0) <= 0:  # unknown window: the provider reports the limit
            return None, False
        window = self.context_window()
        fixed = int(self._fixed_tokens(tools) * self._ratio)
        hint = ("Raise the profile's context window (Settings, provider profile: Context window; for Ollama "
                "this sets num_ctx, for other local servers also raise the server's context length) or "
                "disable tools you do not need.")
        if fixed > window:
            return ("The system prompt and tool definitions alone need about %d tokens, more than this "
                    "profile's context window of %d tokens, so the model would not see all of its "
                    "instructions. %s" % (fixed, window, hint)), True
        size = self._estimate_current(self._request_messages(), tools)
        if size > window:
            return ("This request (about %d tokens) is larger than the profile's context window of "
                    "%d tokens; a local server may silently drop its beginning. Start a new chat, compact "
                    "the conversation, or %s" % (size, window, hint[0].lower() + hint[1:])), False
        return None, False

    def context_window(self) -> int:
        window = int(self.settings.context_window or 0) or compaction.DEFAULT_CONTEXT_WINDOW
        if self._learned is not None and self._learned[0] == self._model_key():
            window = min(window, self._learned[1])
        return window

    def _budget(self) -> int:
        """Tokens a request may use: the window minus room for the reply."""
        window = self.context_window()
        reply = int(self.settings.max_tokens or self.provider.config.max_tokens or 0)
        return window - min(max(reply, 0), window // 4)

    def _trigger(self) -> int:
        threshold = min(max(float(self.settings.compact_threshold or 0.7), 0.2), 0.95)
        return int(self._budget() * threshold)

    def _target(self) -> int:
        return int(self._trigger() * COMPACT_TARGET_SHARE)

    def _model_key(self) -> Tuple[str, str]:
        return (self.provider.kind, self.provider.config.model)

    def _anchor_key(self) -> Tuple[Any, ...]:
        return self.checkpoint.key() + self._model_key()

    def _fixed_tokens(self, tools: Sequence[ToolSpec]) -> int:
        return estimate_text(self.system_prompt) + estimate_tools(tools)

    def _estimate_view(self, view: Sequence[Message], tools: Sequence[ToolSpec]) -> int:
        """Estimated provider tokens of a request with these messages."""
        return int((estimate_messages(view) + self._fixed_tokens(tools)) * self._ratio)

    def _estimate_current(self, view: Sequence[Message], tools: Sequence[ToolSpec]) -> int:
        """Like :meth:`_estimate_view` for the view the last request was built with plus what came since:
        the provider's own count for that request is exact, only the new messages are estimated."""
        a = self._anchor
        if a is None or a.key != self._anchor_key() or a.count > len(self.messages):
            return self._estimate_view(view, tools)
        tokens = a.tokens + self._fixed_tokens(tools) - a.fixed
        for i, m in enumerate(self.messages[a.count:]):
            size = estimate_message(m)
            if i == 0 and m.role == "assistant":  # the reply to that request (its reasoning may be replayed)
                size = max(size, a.output)
            tokens += size
        return tokens

    def _observe(self, request: ChatRequest, resp: ChatResponse) -> None:
        tokens = resp.usage.total_input
        if tokens <= 0:  # the provider does not report usage
            self._anchor = None
            return
        fixed = self._fixed_tokens(request.tools)
        estimate = estimate_messages(request.messages) + fixed
        if estimate > 0:
            self._ratio = min(max(tokens / float(estimate), 0.75), 3.0)
        self._anchor = _Anchor(self._anchor_key(), len(self.messages), tokens, resp.usage.output_tokens, fixed)

    def _learn(self, exc: ContextLengthError, request: Sequence[Message], tools: Sequence[ToolSpec]) -> None:
        """Learn from a "too long" error: the real limit, and how far off the estimate was."""
        requested, limit = compaction.parse_context_error(str(exc))
        estimate = estimate_messages(request) + self._fixed_tokens(tools)
        if requested and estimate:
            self._ratio = min(max(requested / float(estimate), 0.75), 3.0)
        if not limit:  # the request did not fit, so the window is smaller than it
            limit = int(estimate * self._ratio * 0.9)
        if self._learned is not None and self._learned[0] == self._model_key():
            limit = min(limit, self._learned[1])
        if limit >= 1000:
            self._learned = (self._model_key(), limit)

    def _request_messages(self) -> List[Message]:
        if self._view is None:
            return build_view(self.messages, self.checkpoint, self.provider.detach)
        return self._view + self.messages[self._view_base:]

    def _begin_view(self, tools: List[ToolSpec], emit: EventCallback, cancel: CancelToken) -> None:
        """Compute this turn's request view, compacting first if the request would be too large."""
        view = build_view(self.messages, self.checkpoint, self.provider.detach)
        if self.settings.context_management:
            size = self._estimate_current(view, tools)
            if size > self._trigger():
                try:
                    if self._compact(tools, emit, cancel, compaction.MODE_AUTO, before=size):
                        view = build_view(self.messages, self.checkpoint, self.provider.detach)
                except CancelledError:
                    raise
                except Exception as exc:  # never lose a turn to compaction; the request may still fit
                    emit(AgentEvent("compacted", {"changed": False, "mode": compaction.MODE_AUTO,
                                                  "error": "%s: %s" % (type(exc).__name__, exc)}))
        self._view, self._view_base = view, len(self.messages)

    def _generate_fitting(self, tools: List[ToolSpec], emit: EventCallback, cancel: CancelToken,
                          streamed: List[str]) -> ChatResponse:
        """One model call; if the provider says the request is too long, compact and retry once."""
        try:
            return self._generate(tools, emit, cancel, streamed)
        except ContextLengthError as exc:
            if not self.settings.context_management:
                raise
            self._learn(exc, self._request_messages(), tools)
            try:
                changed = self._compact(tools, emit, cancel, compaction.MODE_REACTIVE)
            except CancelledError:
                raise
            except Exception:  # report the provider's error, not ours
                changed = None
            if not changed:
                raise exc
            self._view, self._view_base = build_view(self.messages, self.checkpoint, self.provider.detach), len(self.messages)
            del streamed[:]
            return self._generate(tools, emit, cancel, streamed)

    def _compact(self, tools: Sequence[ToolSpec], emit: EventCallback, cancel: CancelToken, mode: str,
                 before: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Advance the checkpoint (a compaction event). Returns the ``compacted`` data if it changed."""
        current = self.checkpoint
        detach = self.provider.detach

        def estimate(ck: Checkpoint) -> int:
            return self._estimate_view(build_view(self.messages, ck, detach), tools)

        new = compaction.plan(self.messages, current, estimate, self._target(), self.settings.keep_recent_turns, mode)
        info: Dict[str, Any] = {"changed": False, "mode": mode, "summarized_turns": 0, "error": None}
        if new is None:
            if mode == compaction.MODE_MANUAL:
                emit(AgentEvent("compacted", info))
            return None
        emit(AgentEvent("status", {"state": "compacting"}))
        info["before"] = estimate(current) if before is None else before
        if new.upto > current.upto:
            part = self.messages[current.upto:new.upto]
            try:
                new.summary = self._summarize(part, current.summary if current.upto else "", emit, cancel)
                info["summarized_turns"] = len(compaction.turn_starts(part))
            except CancelledError:
                raise
            except Exception as exc:  # keep the cheaper strategies
                info["error"] = str(exc) or type(exc).__name__
                new = replace(new, upto=current.upto, summary=current.summary)
                if compaction.same_view(new, current):
                    emit(AgentEvent("compacted", info))
                    return None
        self.checkpoint = new
        info.update(changed=True, after=estimate(new))
        emit(AgentEvent("compacted", info))
        return info

    def _summarize(self, messages: Sequence[Message], previous: str, emit: EventCallback, cancel: CancelToken) -> str:
        provider = self.summary_provider or self.provider
        window = int(self.summary_window or 0) or self.context_window()
        pieces = compaction.summary_chunks(messages, max(2000, min(int(window * 0.4), 120000)))
        summary = previous
        max_tokens = min(int(provider.config.max_tokens or SUMMARY_MAX_TOKENS), SUMMARY_MAX_TOKENS)
        for piece in pieces:
            prompt = compaction.summary_prompt(piece, summary)
            request = ChatRequest(compaction.SUMMARY_SYSTEM, [Message.user(prompt)], [], max_tokens)
            resp = self._call(provider, request, None, emit, cancel)
            self.usage.add(resp.usage)
            self._count(resp, emit, price="default" if provider is self.provider else self.summary_price)
            text = resp.message.text.strip()
            if resp.stop_reason == STOP_REFUSAL or not text:
                raise ProviderError("the model did not write a summary (stop reason: %s)" % (resp.raw_stop_reason or resp.stop_reason))
            summary = text
        return summary.strip() or "(The earlier messages held nothing to keep.)"

    # ------------------------------------------------------------------
    def _generate(self, tools, emit: EventCallback, cancel: CancelToken, streamed: List[str]) -> ChatResponse:
        request = ChatRequest(self.system_prompt, self._request_messages(), tools, self.settings.max_tokens)

        def on_stream(ev: StreamEvent) -> None:
            if ev.kind == "text":
                streamed.append(ev.text)
                emit(AgentEvent("text", {"text": ev.text}))
            elif ev.kind == "thinking":
                emit(AgentEvent("thinking", {"text": ev.text}))
            elif ev.kind == "tool_call_start":
                emit(AgentEvent("tool_call_start", {"name": ev.tool_name, "id": ev.tool_call_id}))

        resp = self._call(self.provider, request, on_stream, emit, cancel, streamed)
        self._observe(request, resp)
        return resp

    def _call(self, provider: Provider, request: ChatRequest, on_stream: Optional[Callable[[StreamEvent], None]],
              emit: EventCallback, cancel: CancelToken, streamed: Optional[List[str]] = None) -> ChatResponse:
        """``provider.generate`` with retries on retryable errors."""
        attempt = 0
        while True:
            try:
                return provider.generate(request, on_stream, cancel)
            except ProviderError as exc:
                if not exc.retryable or attempt >= self.settings.provider_retries or cancel.cancelled:
                    raise
                attempt += 1
                if streamed is not None:
                    del streamed[:]
                emit(AgentEvent("retry", {"message": str(exc), "attempt": attempt}))
                if cancel.wait(min(2 ** attempt, 20)):
                    raise CancelledError("cancelled")

    def _run_tool(self, call: ToolCall, emit: EventCallback) -> ToolResult:
        started = time.time()
        tool = self.registry.get(call.name)
        emit(AgentEvent("tool_start", {"call": call, "risky": bool(tool and tool.risky)}))
        if tool is None and call.name == LOAD_TOOL:
            res = self._load_tools(call)
            emit(AgentEvent("tool_end", {"call": call, "result": res, "duration": time.time() - started}))
            return res
        try:
            args = self.registry.prepare(call)
        except ToolError as exc:
            res = _error_result(call, "Error: %s" % exc)
            emit(AgentEvent("tool_end", {"call": call, "result": res, "duration": time.time() - started}))
            return res

        if tool is not None and tool.risky and not self.settings.auto_approve_risky:
            approved = False
            if self.approver is not None:
                try:
                    approved = bool(self.executor.call(self.approver, call.name, args))
                except Exception:
                    approved = False
            if not approved:
                res = _error_result(
                    call,
                    "The user did not approve running %s. Do not retry it unchanged; continue another way "
                    "or ask the user." % call.name,
                )
                emit(AgentEvent("tool_end", {"call": call, "result": res, "declined": True, "duration": time.time() - started}))
                return res

        res = self.executor.call(self.registry.execute, call, self.ctx, args)
        if res.images and not self.provider.supports_images:
            res.content = [b for b in res.content if not isinstance(b, ImageBlock)]
            res.content.append(TextBlock("(image omitted: the current model does not accept images)"))
        emit(AgentEvent("tool_end", {"call": call, "result": res, "duration": time.time() - started}))
        return res

    # ------------------------------------------------------------------
    # cost control
    # ------------------------------------------------------------------
    def _count(self, resp: ChatResponse, emit: EventCallback, price: Any = "default") -> None:
        """Price a model call, report it (``usage``) and warn about budgets nearly used up."""
        try:
            self.meter.add(resp.usage, price)
            cost = self.meter.snapshot()
        except Exception:  # accounting must never break a turn
            cost = None
        emit(AgentEvent("usage", {"turn": resp.usage, "total": self.usage, "model": resp.model, "cost": cost}))
        try:
            warnings, _ = self.meter.check()
        except Exception:
            warnings = []
        for item in warnings:
            emit(AgentEvent("budget", dict(item, level="warn", message=self.meter.warning_message(item))))

    def _over_budget(self, result: TurnResult, emit: EventCallback) -> bool:
        """Before a model call: stop the turn if a budget is used up."""
        try:
            warnings, stop = self.meter.check()
        except Exception:
            return False
        for item in warnings:
            emit(AgentEvent("budget", dict(item, level="warn", message=self.meter.warning_message(item))))
        if stop is None:
            return False
        result.status, result.error = "budget", self.meter.stop_message(stop)
        emit(AgentEvent("budget", dict(stop, level="stop", message=result.error)))
        return True

    def _fingerprint(self) -> Any:
        fn = getattr(self.ctx, "document_fingerprint", None)
        if fn is None:
            return None
        try:
            return self.executor.call(fn)
        except Exception:
            return None

    def _check_loop(self, calls: List[ToolCall], results: List[ToolResult], message: Message,
                    result: TurnResult, emit: EventCallback) -> bool:
        """Run the loop guard after a step: nudge the model (a note after the tool results) or stop."""
        if not self.settings.guard.enabled:
            return False
        mutating = {c.name for c in calls if getattr(self.registry.get(c.name), "mutates", False)}
        ok = {r.tool_call_id for r in results if not r.is_error}
        changed = any(c.name in mutating and c.id in ok for c in calls)
        fp = self._fingerprint() if changed else self.guard.fingerprint
        verdict = self.guard.observe(calls, results, mutating, fp)
        if verdict is None:
            return False
        emit(AgentEvent("loop_guard", {"kind": verdict.kind, "action": verdict.action, "message": verdict.message}))
        if verdict.action == "nudge":
            message.content.append(TextBlock(nudge_text(verdict)))
            return False
        result.status, result.error = "loop", stop_text(verdict)
        emit(AgentEvent("error", {"message": result.error}))
        return True

    def _load_tools(self, call: ToolCall) -> ToolResult:
        wanted = requested_groups(call)
        unknown = [g for g in wanted if g not in GROUPS]
        if unknown or not wanted:
            return _error_result(call, "Unknown group(s) %s; choose from %s." % (
                ", ".join(unknown) or "(none given)", ", ".join(GROUPS)))
        self.loaded_groups.update(wanted)
        self._tools_changed = True
        names = [t for g in wanted for t in GROUPS[g][1]]
        return ToolResult(call.id, call.name, [TextBlock("Loaded %s. These tools are available from your next "
                                                          "step on." % ", ".join(names))])

    def _append_user(self, blocks: List[Any]) -> None:
        # Consecutive user turns are merged (e.g. after a failed or cancelled step).
        if self.messages and self.messages[-1].role == "user":
            self.messages[-1].content.extend(blocks)
        else:
            self.messages.append(Message("user", blocks))

    def _append_interrupted(self, partial: str) -> None:
        if self.messages and self.messages[-1].role == "user":
            text = (partial.strip() + "\n\n" if partial.strip() else "") + "[interrupted by the user]"
            self.messages.append(Message("assistant", [TextBlock(text)]))


def _blank_reply(stop_reason: str) -> Message:
    """What is stored for a reply without text or tool calls (see ``Message.is_blank``)."""
    if stop_reason == STOP_REFUSAL:
        return Message.assistant(REFUSED_REPLY)
    if stop_reason == STOP_MAX_TOKENS:
        return Message.assistant(TRUNCATED_REPLY)
    return Message.assistant(EMPTY_REPLY)


def _error_result(call: ToolCall, text: str) -> ToolResult:
    return ToolResult(call.id, call.name, [TextBlock(text)], is_error=True)
