"""Anthropic Messages API adapter (raw HTTP, API version 2026-10-21).

Options (``ProviderConfig.options``):

``effort``            "low" | "medium" | "high" | "xhigh" | "max" - sent as
                      ``output_config.effort``. Empty to use the model default.
``thinking``          "" (model default) or "adaptive".
``thinking_display``  "summarized" to stream a readable summary of the model's
                      reasoning into the chat, "omitted" (API default) to hide it.
``prompt_caching``    True (default) - prompt caching: an explicit breakpoint after
                      the tools and system prompt (shared by every request), plus
                      automatic caching of the growing conversation via top-level
                      ``cache_control``.
``fallbacks``         "default" (default) - on models that support it, let the
                      API re-run a request declined by a safety classifier on a
                      fallback model (beta ``server-side-fallback-2026-07-01``).
                      Empty string disables it.
``eager_input_streaming`` True (default) - stream large tool inputs (e.g.
                      Python code) as they are generated.
``anthropic_version`` API version header, default "2026-10-21".
``betas``             extra ``anthropic-beta`` values.

Assistant turns are stored with their raw content blocks and replayed
unchanged, which keeps thinking blocks (and their signatures) valid. A
thinking block is only valid after the exact history that produced it, so
when context compaction rewrites older parts of the request, the assistant
turns before the rewrite are sent rebuilt from their text and tool calls,
without thinking (``Provider.detach``); between compactions the request only
grows at the end.

The system prompt and the tools are part of that history, and they do change
within a conversation: ``load_tools`` adds a group, settings and OpenFillet
versions differ. Each reply is therefore stored with a digest of what it was
written after (``raw["after"]``), and thinking whose digest no longer matches
is left out, together with all thinking before it (``_drop_stale_thinking``):
newer Claude models reject the whole request otherwise.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional

from .attachments import omitted_note
from .base import Provider, ProviderError, StreamCallback
from .http import CancelToken, HTTPStatusError
from .types import (
    STOP_END,
    STOP_MAX_TOKENS,
    STOP_OTHER,
    STOP_REFUSAL,
    STOP_TOOL_USE,
    ChatRequest,
    ChatResponse,
    DocumentBlock,
    ImageBlock,
    Message,
    StreamEvent,
    TextBlock,
    ThinkingBlock,
    ToolCall,
    ToolResult,
    Usage,
    parse_tool_arguments,
)

DEFAULT_BASE_URL = "https://api.anthropic.com"
DEFAULT_VERSION = "2026-10-21"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept the server-side ``fallbacks`` parameter.
_FALLBACK_MODEL_PREFIXES = ("claude-fable-5", "claude-mythos-5", "claude-opus-5", "claude-sonnet-5-5")

_STOP_MAP = {
    "end_turn": STOP_END,
    "stop_sequence": STOP_END,
    "tool_use": STOP_TOOL_USE,
    "max_tokens": STOP_MAX_TOKENS,
    "model_context_window_exceeded": STOP_MAX_TOKENS,
    "refusal": STOP_REFUSAL,
}

_THINKING = ("thinking", "redacted_thinking")

_ID_RE = re.compile(r"[^a-zA-Z0-9_-]")


def _tool_id(value: str) -> str:
    return _ID_RE.sub("_", value or "toolu_unknown")[:64]


def _is_thinking(block: Any) -> bool:
    return isinstance(block, dict) and block.get("type") in _THINKING


def _digests(body: Dict[str, Any]) -> List[str]:
    """For each message of a request, and for the reply to it (last): a digest of everything before it that
    thinking is bound to, which is the system prompt, the tools in any order, and the messages without their
    thinking."""
    def data(value: Any) -> bytes:
        return json.dumps(value, sort_keys=True).encode("utf-8") + b"\n"

    tools = sorted((t["name"], t["description"], json.dumps(t["input_schema"], sort_keys=True))
                   for t in body.get("tools") or [])
    running = hashlib.sha256(data([[b["text"] for b in body.get("system") or []], tools]))
    out = [running.hexdigest()]
    for m in body["messages"]:
        running.update(data([m["role"], [b for b in m["content"] if not _is_thinking(b)]]))
        out.append(running.hexdigest())
    return out


def _drop_stale_thinking(body: Dict[str, Any], messages: List[Message]) -> None:
    """Leave out thinking that was written after another history than the one it would be sent with, and all
    thinking before it: thinking may only be taken away from the front. Replies saved before the digest was
    stored count as stale."""
    sent = body["messages"]  # one for each of ``messages``
    digests = _digests(body)
    stale = [i for i, m in enumerate(sent) if m["role"] == "assistant" and any(map(_is_thinking, m["content"]))
             and (messages[i].raw or {}).get("after") != digests[i]]
    for m in sent[:stale[-1] + 1] if stale else []:
        if m["role"] == "assistant":
            m["content"] = [b for b in m["content"] if not _is_thinking(b)]


class AnthropicProvider(Provider):
    kind = "anthropic"

    # ------------------------------------------------------------------
    # request building
    # ------------------------------------------------------------------
    def _headers(self) -> Dict[str, str]:
        opts = self.config.options
        headers = {
            "x-api-key": self.config.resolved_api_key(),
            "anthropic-version": opts.get("anthropic_version") or DEFAULT_VERSION,
        }
        betas = list(opts.get("betas") or [])
        if self._use_fallbacks():
            betas.append(FALLBACK_BETA)
        if betas:
            headers["anthropic-beta"] = ",".join(dict.fromkeys(betas))
        headers.update(self.config.extra_headers)
        return headers

    def _use_fallbacks(self) -> bool:
        mode = self.config.options.get("fallbacks", "default")
        return bool(mode) and self.config.model.startswith(_FALLBACK_MODEL_PREFIXES)

    def build_body(self, request: ChatRequest, stream: bool) -> Dict[str, Any]:
        opts = self.config.options
        body: Dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": request.max_tokens or self.config.max_tokens,
            "messages": self.convert_messages(request.messages),
        }
        caching = opts.get("prompt_caching", True)
        if request.system:
            body["system"] = [{"type": "text", "text": request.system}]
            if caching:
                # A breakpoint after the tools and the system prompt, the part every request shares:
                # it stays readable whatever happens later in the conversation (compaction, a new chat).
                body["system"][0]["cache_control"] = {"type": "ephemeral"}
        if request.tools:
            eager = stream and opts.get("eager_input_streaming", True)
            tools = []
            for spec in request.tools:
                tool = {"name": spec.name, "description": spec.description, "input_schema": spec.parameters}
                if eager:
                    tool["eager_input_streaming"] = True
                tools.append(tool)
            body["tools"] = tools
        if caching:  # automatic breakpoint at the end: caches the growing conversation
            body["cache_control"] = {"type": "ephemeral"}
        thinking = opts.get("thinking") or ""
        display = opts.get("thinking_display") or ""
        if thinking or display:
            cfg: Dict[str, Any] = {"type": thinking or "adaptive"}
            if display:
                cfg["display"] = display
            body["thinking"] = cfg
        if opts.get("effort"):
            body["output_config"] = {"effort": opts["effort"]}
        if self._use_fallbacks():
            body["fallbacks"] = self.config.options.get("fallbacks", "default")
        if stream:
            body["stream"] = True
        _drop_stale_thinking(body, request.messages)
        return body

    def convert_messages(self, messages: List[Message]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for msg in messages:
            if msg.role == "assistant":
                raw = msg.raw_for(self.kind)
                if isinstance(raw, list):  # the API rejects empty text blocks
                    raw = [b for b in raw if not (isinstance(b, dict) and b.get("type") == "text"
                                                  and not str(b.get("text") or "").strip())]
                # a blank turn (refusal, empty reply) is never replayed as it is: empty content is rejected
                content = raw if raw is not None and not msg.is_blank else self._assistant_blocks(msg)
                out.append({"role": "assistant", "content": content})
            else:
                out.append({"role": "user", "content": self._user_blocks(msg)})
        return out

    def _assistant_blocks(self, msg: Message) -> List[Dict[str, Any]]:
        blocks: List[Dict[str, Any]] = []
        for b in msg.content:
            if isinstance(b, TextBlock) and b.text.strip():
                blocks.append({"type": "text", "text": b.text})
            elif isinstance(b, ToolCall):
                blocks.append({"type": "tool_use", "id": _tool_id(b.id), "name": b.name, "input": b.arguments or {}})
        if not blocks:
            blocks.append({"type": "text", "text": "(no output)"})
        return blocks

    def _media_block(self, b: Any) -> Optional[Dict[str, Any]]:
        if isinstance(b, TextBlock):
            return {"type": "text", "text": b.text} if b.text else None
        if isinstance(b, ImageBlock):
            if not self.supports_images:
                return {"type": "text", "text": omitted_note(b)}
            return {"type": "image", "source": {"type": "base64", "media_type": b.media_type, "data": b.data}}
        if isinstance(b, DocumentBlock):
            if not self.supports_documents:
                return {"type": "text", "text": omitted_note(b)}
            block: Dict[str, Any] = {"type": "document",
                                     "source": {"type": "base64", "media_type": b.media_type, "data": b.data}}
            if b.name:
                block["title"] = b.name
            return block
        return None

    def _user_blocks(self, msg: Message) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        others: List[Dict[str, Any]] = []
        for b in msg.content:
            if isinstance(b, ToolResult):
                content = [c for c in (self._media_block(x) for x in b.content) if c]
                block: Dict[str, Any] = {"type": "tool_result", "tool_use_id": _tool_id(b.tool_call_id)}
                block["content"] = content or [{"type": "text", "text": "(no output)"}]
                if b.is_error:
                    block["is_error"] = True
                results.append(block)
            else:
                mb = self._media_block(b)
                if mb:
                    others.append(mb)
        # tool_result blocks must lead the user turn
        blocks = results + others
        return blocks or [{"type": "text", "text": "(empty)"}]

    # ------------------------------------------------------------------
    # calls
    # ------------------------------------------------------------------
    def generate(
        self,
        request: ChatRequest,
        on_event: Optional[StreamCallback] = None,
        cancel: Optional[CancelToken] = None,
    ) -> ChatResponse:
        if not self.config.resolved_api_key():
            raise ProviderError("no API key configured for Anthropic (set it in the profile or ANTHROPIC_API_KEY)")
        url = self._join_url(self.config.base_url or DEFAULT_BASE_URL, "/v1/messages")
        stream = self.config.stream
        body = self.build_body(request, stream)
        try:
            if stream:
                resp = self._stream(url, body, on_event, cancel)
            else:
                resp = self.parse_response(self.http.post_json(url, self._headers(), body, cancel))
        except HTTPStatusError as exc:
            raise self._wrap_http_error(exc)
        if resp.message.raw is not None:
            resp.message.raw["after"] = _digests(body)[-1]
        return resp

    def parse_response(self, data: Dict[str, Any]) -> ChatResponse:
        raw_content = data.get("content") or []
        blocks: List[Any] = []
        for item in raw_content:
            t = item.get("type")
            if t == "text":
                blocks.append(TextBlock(item.get("text", "")))
            elif t == "thinking":
                blocks.append(ThinkingBlock(item.get("thinking", "")))
            elif t == "tool_use":
                args = item.get("input")
                if isinstance(args, dict):
                    blocks.append(ToolCall(item.get("id", ""), item.get("name", ""), args))
                else:
                    blocks.append(
                        ToolCall(item.get("id", ""), item.get("name", ""), {}, json.dumps(args), "tool input must be an object")
                    )
        usage = self._usage(data.get("usage") or {})
        raw_stop = data.get("stop_reason")
        return ChatResponse(
            message=Message("assistant", blocks, raw={"provider": self.kind, "model": data.get("model"), "content": raw_content}),
            stop_reason=_STOP_MAP.get(raw_stop or "", STOP_OTHER),
            raw_stop_reason=raw_stop,
            usage=usage,
            model=data.get("model"),
            refusal_details=_refusal_text(data.get("stop_details")),
        )

    @staticmethod
    def _usage(u: Dict[str, Any]) -> Usage:
        return Usage(
            input_tokens=int(u.get("input_tokens") or 0),
            output_tokens=int(u.get("output_tokens") or 0),
            cache_read_tokens=int(u.get("cache_read_input_tokens") or 0),
            cache_write_tokens=int(u.get("cache_creation_input_tokens") or 0),
        )

    def _stream(
        self,
        url: str,
        body: Dict[str, Any],
        on_event: Optional[StreamCallback],
        cancel: Optional[CancelToken],
    ) -> ChatResponse:
        emit = on_event or (lambda e: None)
        raw_blocks: Dict[int, Dict[str, Any]] = {}
        json_buf: Dict[int, str] = {}
        usage = Usage()
        model: Optional[str] = None
        stop_reason: Optional[str] = None
        stop_details: Any = None
        complete = False

        for event, data in self._stream_events(url, self._headers(), body, cancel):
            if not data or data == "[DONE]":
                continue
            try:
                payload = json.loads(data)
            except ValueError:
                continue
            etype = payload.get("type") or event
            if etype == "message_start":
                msg = payload.get("message") or {}
                model = msg.get("model")
                usage = self._usage(msg.get("usage") or {})
            elif etype == "content_block_start":
                idx = payload.get("index", len(raw_blocks))
                block = dict(payload.get("content_block") or {})
                raw_blocks[idx] = block
                if block.get("type") == "tool_use":
                    json_buf[idx] = ""
                    emit(StreamEvent("tool_call_start", tool_name=block.get("name"), tool_call_id=block.get("id")))
                elif block.get("type") == "text" and block.get("text"):
                    emit(StreamEvent("text", block["text"]))
            elif etype == "content_block_delta":
                idx = payload.get("index", 0)
                delta = payload.get("delta") or {}
                block = raw_blocks.setdefault(idx, {"type": "text", "text": ""})
                dtype = delta.get("type")
                if dtype == "text_delta":
                    block["text"] = block.get("text", "") + delta.get("text", "")
                    emit(StreamEvent("text", delta.get("text", "")))
                elif dtype == "input_json_delta":
                    part = delta.get("partial_json", "")
                    json_buf[idx] = json_buf.get(idx, "") + part
                    emit(StreamEvent("tool_call_delta", part, tool_name=block.get("name"), tool_call_id=block.get("id")))
                elif dtype == "thinking_delta":
                    block["thinking"] = block.get("thinking", "") + delta.get("thinking", "")
                    emit(StreamEvent("thinking", delta.get("thinking", "")))
                elif dtype == "signature_delta":
                    block["signature"] = block.get("signature", "") + delta.get("signature", "")
                elif dtype == "citations_delta":
                    block.setdefault("citations", []).append(delta.get("citation"))
            elif etype == "message_delta":
                delta = payload.get("delta") or {}
                stop_reason = delta.get("stop_reason") or stop_reason
                stop_details = delta.get("stop_details") or stop_details
                u = payload.get("usage") or {}
                if "output_tokens" in u:
                    usage.output_tokens = int(u.get("output_tokens") or 0)
                for key, attr in (
                    ("input_tokens", "input_tokens"),
                    ("cache_read_input_tokens", "cache_read_tokens"),
                    ("cache_creation_input_tokens", "cache_write_tokens"),
                ):
                    if u.get(key) is not None:
                        setattr(usage, attr, int(u[key]))
            elif etype == "error":
                err = payload.get("error") or {}
                kind = err.get("type", "error")
                raise ProviderError(
                    "%s: %s" % (kind, err.get("message", "stream error")),
                    retryable=kind in ("overloaded_error", "api_error", "rate_limit_error"),
                )
            elif etype == "message_stop":
                complete = True
                break
        # The stop reason (message_delta) comes after the last content block, so the reply is whole with it.
        if not complete and stop_reason is None:
            raise self._incomplete("stop_reason or message_stop event")

        raw_content: List[Dict[str, Any]] = []
        blocks: List[Any] = []
        for idx in sorted(raw_blocks):
            block = raw_blocks[idx]
            btype = block.get("type")
            if btype == "tool_use":
                args, err = parse_tool_arguments(json_buf.get(idx))
                if err is None and not args and isinstance(block.get("input"), dict):
                    args = block["input"]
                block["input"] = args
                blocks.append(ToolCall(block.get("id", ""), block.get("name", ""), args, json_buf.get(idx), err))
            elif btype == "text":
                blocks.append(TextBlock(block.get("text", "")))
            elif btype == "thinking":
                blocks.append(ThinkingBlock(block.get("thinking", "")))
            raw_content.append(block)

        return ChatResponse(
            message=Message("assistant", blocks, raw={"provider": self.kind, "model": model, "content": raw_content}),
            stop_reason=_STOP_MAP.get(stop_reason or "", STOP_OTHER),
            raw_stop_reason=stop_reason,
            usage=usage,
            model=model,
            refusal_details=_refusal_text(stop_details),
        )

    def list_models(self) -> List[str]:
        url = self._join_url(self.config.base_url or DEFAULT_BASE_URL, "/v1/models?limit=100")
        try:
            data = self.http.get_json(url, self._headers())
        except HTTPStatusError as exc:
            raise self._wrap_http_error(exc)
        return [m.get("id") for m in data.get("data", []) if m.get("id")]


def _refusal_text(details: Any) -> Optional[str]:
    if not isinstance(details, dict):
        return None
    parts = [str(details.get(k)) for k in ("category", "explanation") if details.get(k)]
    return " - ".join(parts) or None
