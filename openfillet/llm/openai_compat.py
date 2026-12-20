"""OpenAI-compatible Chat Completions adapter.

Works with OpenAI and the many servers that speak the same protocol: Azure
OpenAI (v1 API), OpenRouter, Ollama, LM Studio, vLLM, llama.cpp server, Groq,
DeepSeek, Mistral, xAI, Together, Fireworks, ...

Options (``ProviderConfig.options``):

``max_tokens_param``  "max_completion_tokens" (OpenAI) or "max_tokens" (most
                      other servers). Empty string to not send a limit.
``stream_usage``      send ``stream_options.include_usage`` (default True).
``reasoning_effort``  forwarded as ``reasoning_effort`` when set.
``auth``              "bearer" (default), "api-key" (Azure) or "none".
``vision``            whether the model accepts images (default: by model name,
                      see ``attachments.capabilities``).
``pdf``               whether the model reads PDF documents the user attaches,
                      sent as ``file`` content parts (default: True on OpenAI
                      and OpenRouter, False on other servers).
``tool_images``       how to return images produced by tools. Chat Completions
                      tool messages only carry text, so by default
                      ("user_message") images are sent in a follow-up user
                      message. "drop" omits them.
``extra_body``        dict merged into the request body.
``prompt_cache_key``  OpenAI's prompt caching is automatic for prompts over 1024
                      tokens; a ``prompt_cache_key`` helps requests that share a
                      prefix reach the same cache. "auto" (default) sends a key
                      derived from the system prompt and tool names to
                      api.openai.com only (other servers may reject unknown
                      fields); a string sends that key; False or "" sends none.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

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

_STOP_MAP = {
    "stop": STOP_END,
    "tool_calls": STOP_TOOL_USE,
    "function_call": STOP_TOOL_USE,
    "length": STOP_MAX_TOKENS,
    "content_filter": STOP_REFUSAL,
}


class OpenAICompatProvider(Provider):
    kind = "openai"

    # ------------------------------------------------------------------
    def _headers(self) -> Dict[str, str]:
        auth = self.config.options.get("auth", "bearer")
        key = self.config.resolved_api_key()
        headers: Dict[str, str] = {}
        if key and auth == "bearer":
            headers["Authorization"] = "Bearer " + key
        elif key and auth == "api-key":
            headers["api-key"] = key
        headers.update(self.config.extra_headers)
        return headers

    def build_body(self, request: ChatRequest, stream: bool) -> Dict[str, Any]:
        opts = self.config.options
        messages: List[Dict[str, Any]] = []
        if request.system:
            messages.append({"role": opts.get("system_role", "system"), "content": request.system})
        messages.extend(self.convert_messages(request.messages))
        body: Dict[str, Any] = {"model": self.config.model, "messages": messages}
        param = opts.get("max_tokens_param", "max_tokens")
        limit = request.max_tokens or self.config.max_tokens
        if param and limit:
            body[param] = limit
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in request.tools
            ]
        if opts.get("reasoning_effort"):
            body["reasoning_effort"] = opts["reasoning_effort"]
        key = self._cache_key(request)
        if key:
            body["prompt_cache_key"] = key
        if stream:
            body["stream"] = True
            if opts.get("stream_usage", True):
                body["stream_options"] = {"include_usage": True}
        extra = opts.get("extra_body")
        if isinstance(extra, dict):
            body.update(extra)
        return body

    def _cache_key(self, request: ChatRequest) -> str:
        """The ``prompt_cache_key`` to send ("" for none): stable for one system prompt and tool set."""
        opt = self.config.options.get("prompt_cache_key", "auto")
        if opt is False or opt is None or opt == "":
            return ""
        if opt != "auto":
            return str(opt)[:64]
        try:
            host = (urlparse(self.config.base_url or "").hostname or "").lower()
        except ValueError:
            host = ""
        if host != "api.openai.com":
            return ""
        seed = request.system + "\n" + ",".join(t.name for t in request.tools)
        return "openfillet-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]

    def convert_messages(self, messages: List[Message]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        vision = self.supports_images
        documents = self.supports_documents
        tool_images = self.config.options.get("tool_images", "user_message")
        for msg in messages:
            if msg.role == "assistant":
                raw = msg.raw_for(self.kind)
                if raw is not None and not msg.is_blank:  # a blank turn is sent as "(no output)" below
                    out.append(dict(raw))
                    continue
                text = msg.text
                entry: Dict[str, Any] = {"role": "assistant", "content": text or None}
                calls = msg.tool_calls
                if calls:
                    entry["tool_calls"] = [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.arguments or {})},
                        }
                        for c in calls
                    ]
                if entry["content"] is None and not calls:
                    entry["content"] = "(no output)"
                out.append(entry)
                continue

            # user message: tool results become "tool" messages
            pending_images: List[ImageBlock] = []
            parts: List[Dict[str, Any]] = []
            for b in msg.content:
                if isinstance(b, ToolResult):
                    text = b.text or ("(no output)" if not b.images else "(image attached below)")
                    if b.is_error:
                        text = "ERROR: " + text
                    out.append({"role": "tool", "tool_call_id": b.tool_call_id, "content": text})
                    pending_images.extend(b.images)
                elif isinstance(b, TextBlock):
                    if b.text:
                        parts.append({"type": "text", "text": b.text})
                elif isinstance(b, ImageBlock):
                    parts.append(_image_part(b) if vision else {"type": "text", "text": omitted_note(b)})
                elif isinstance(b, DocumentBlock):
                    parts.append(_file_part(b) if documents else {"type": "text", "text": omitted_note(b)})
            if pending_images and vision and tool_images == "user_message":
                img_parts: List[Dict[str, Any]] = [{"type": "text", "text": "Images returned by the tool calls above:"}]
                img_parts.extend(_image_part(i) for i in pending_images)
                parts = img_parts + parts
            if parts:
                if all(p["type"] == "text" for p in parts):
                    out.append({"role": "user", "content": "\n\n".join(p["text"] for p in parts)})
                else:
                    out.append({"role": "user", "content": parts})
        return out

    # ------------------------------------------------------------------
    def generate(
        self,
        request: ChatRequest,
        on_event: Optional[StreamCallback] = None,
        cancel: Optional[CancelToken] = None,
    ) -> ChatResponse:
        if not self.config.base_url:
            raise ProviderError("no base URL configured for this OpenAI-compatible profile")
        url = self._join_url(self.config.base_url, "chat/completions")
        stream = self.config.stream
        body = self.build_body(request, stream)
        try:
            if stream:
                return self._stream(url, body, on_event, cancel)
            data = self.http.post_json(url, self._headers(), body, cancel)
            return self.parse_response(data)
        except HTTPStatusError as exc:
            raise self._wrap_http_error(exc)

    def parse_response(self, data: Dict[str, Any]) -> ChatResponse:
        if data.get("error"):
            raise ProviderError(str(data["error"]))
        choices = data.get("choices") or [{}]
        choice = choices[0]
        msg = choice.get("message") or {}
        blocks: List[Any] = []
        reasoning = msg.get("reasoning_content") or msg.get("reasoning")
        if isinstance(reasoning, str) and reasoning:
            blocks.append(ThinkingBlock(reasoning))
        content = msg.get("content")
        if isinstance(content, list):  # some servers return content parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        if content:
            blocks.append(TextBlock(content))
        calls = msg.get("tool_calls") or []
        for i, call in enumerate(calls):
            fn = call.get("function") or {}
            raw_args = fn.get("arguments")
            if isinstance(raw_args, dict):  # tolerate servers returning objects
                args, err, raw_args = raw_args, None, json.dumps(raw_args)
            else:
                args, err = parse_tool_arguments(raw_args)
            blocks.append(ToolCall(call.get("id") or "call_%d" % i, fn.get("name", ""), args, raw_args, err))
        raw = self._raw_assistant(content, calls)
        finish = choice.get("finish_reason")
        stop = _STOP_MAP.get(finish or "", STOP_OTHER)
        if calls and stop in (STOP_END, STOP_OTHER):
            stop = STOP_TOOL_USE
        return ChatResponse(
            message=Message("assistant", blocks, raw={"provider": self.kind, "model": data.get("model"), "content": raw}),
            stop_reason=stop,
            raw_stop_reason=finish,
            usage=self._usage(data.get("usage") or {}),
            model=data.get("model"),
        )

    @staticmethod
    def _raw_assistant(content: Optional[str], calls: List[Dict[str, Any]]) -> Dict[str, Any]:
        raw: Dict[str, Any] = {"role": "assistant", "content": content or None}
        if calls:
            raw["tool_calls"] = [
                {
                    "id": c.get("id"),
                    "type": "function",
                    "function": {
                        "name": (c.get("function") or {}).get("name"),
                        "arguments": (c.get("function") or {}).get("arguments") or "{}",
                    },
                }
                for c in calls
            ]
        elif raw["content"] is None:
            raw["content"] = ""
        return raw

    @staticmethod
    def _usage(u: Dict[str, Any]) -> Usage:
        details = u.get("prompt_tokens_details") or {}
        cached = int(details.get("cached_tokens") or 0)
        written = int(details.get("cache_write_tokens") or 0)  # OpenAI from GPT-5.6 on; OpenRouter
        prompt = int(u.get("prompt_tokens") or 0)
        return Usage(
            input_tokens=max(prompt - cached - written, 0),
            output_tokens=int(u.get("completion_tokens") or 0),
            cache_read_tokens=cached,
            cache_write_tokens=written,
        )

    def _stream(
        self,
        url: str,
        body: Dict[str, Any],
        on_event: Optional[StreamCallback],
        cancel: Optional[CancelToken],
    ) -> ChatResponse:
        emit = on_event or (lambda e: None)
        text_parts: List[str] = []
        reasoning_parts: List[str] = []
        calls: Dict[int, Dict[str, Any]] = {}
        finish: Optional[str] = None
        usage = Usage()
        model: Optional[str] = None
        done = False

        for _event, data in self._stream_events(url, self._headers(), body, cancel):
            if not data or data.strip() == "[DONE]":
                if data and data.strip() == "[DONE]":
                    done = True
                    break
                continue
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if chunk.get("error"):
                err = chunk["error"]
                raise ProviderError(err.get("message", str(err)) if isinstance(err, dict) else str(err))
            model = chunk.get("model") or model
            if chunk.get("usage"):
                usage = self._usage(chunk["usage"])
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                r = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(r, str) and r:
                    reasoning_parts.append(r)
                    emit(StreamEvent("thinking", r))
                c = delta.get("content")
                if isinstance(c, str) and c:
                    text_parts.append(c)
                    emit(StreamEvent("text", c))
                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", len(calls))
                    entry = calls.setdefault(idx, {"id": None, "name": "", "arguments": ""})
                    if tc.get("id"):
                        entry["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        if not entry["name"]:
                            emit(StreamEvent("tool_call_start", tool_name=fn["name"], tool_call_id=entry["id"]))
                        entry["name"] += fn["name"] if not entry["name"] else ""
                    args = fn.get("arguments")
                    if isinstance(args, dict):
                        args = json.dumps(args)
                    if args:
                        entry["arguments"] += args
                        emit(StreamEvent("tool_call_delta", args, tool_name=entry["name"], tool_call_id=entry["id"]))
                if choice.get("finish_reason"):
                    finish = choice["finish_reason"]
        if not done and finish is None:
            raise self._incomplete("finish_reason or [DONE]")

        text = "".join(text_parts)
        blocks: List[Any] = []
        if reasoning_parts:
            blocks.append(ThinkingBlock("".join(reasoning_parts)))
        if text:
            blocks.append(TextBlock(text))
        raw_calls = []
        for i in sorted(calls):
            entry = calls[i]
            call_id = entry["id"] or "call_%d" % i
            args, err = parse_tool_arguments(entry["arguments"])
            blocks.append(ToolCall(call_id, entry["name"], args, entry["arguments"], err))
            raw_calls.append({"id": call_id, "function": {"name": entry["name"], "arguments": entry["arguments"] or "{}"}})
        stop = _STOP_MAP.get(finish or "", STOP_OTHER)
        if raw_calls and stop in (STOP_END, STOP_OTHER):
            stop = STOP_TOOL_USE
        return ChatResponse(
            message=Message(
                "assistant", blocks, raw={"provider": self.kind, "model": model, "content": self._raw_assistant(text, raw_calls)}
            ),
            stop_reason=stop,
            raw_stop_reason=finish,
            usage=usage,
            model=model,
        )

    def list_models(self) -> List[str]:
        url = self._join_url(self.config.base_url, "models")
        try:
            data = self.http.get_json(url, self._headers())
        except HTTPStatusError as exc:
            raise self._wrap_http_error(exc)
        items = data.get("data") if isinstance(data, dict) else data
        return sorted(m.get("id") for m in items or [] if isinstance(m, dict) and m.get("id"))


def _image_part(b: ImageBlock) -> Dict[str, Any]:
    return {"type": "image_url", "image_url": {"url": "data:%s;base64,%s" % (b.media_type, b.data)}}


def _file_part(b: DocumentBlock) -> Dict[str, Any]:
    return {"type": "file", "file": {"filename": b.name or "document.pdf",
                                     "file_data": "data:%s;base64,%s" % (b.media_type, b.data)}}
