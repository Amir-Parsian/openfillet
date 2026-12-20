"""OpenAI Responses API adapter (``POST /responses``).

Newer OpenAI models (GPT-6.1 and later) only call tools through the Responses
API; Chat Completions serves them without tools. Azure OpenAI's v1 API offers
the same endpoint.

The adapter is stateless: it sends ``store: false`` and the whole conversation
each turn. Reasoning items come back encrypted (``reasoning.encrypted_content``)
and are replayed unchanged on the next request, so the model keeps its
reasoning across tool calls without OpenAI storing anything.

Options (``ProviderConfig.options``):

``reasoning_effort``   sent as ``reasoning.effort`` ("low", "medium", "high", ...).
``reasoning_summary``  sent as ``reasoning.summary`` ("auto", "concise",
                       "detailed"); shown as thinking. Empty to not ask.
``store``              let OpenAI store responses (default False).
``auth``               "bearer" (default), "api-key" (Azure) or "none".
``vision``             whether the model accepts images (default True).
``tool_images``        how to return images produced by tools: "inline"
                       (default, inside the function output), "user_message"
                       (in a follow-up user message) or "drop".
``extra_body``         dict merged into the request body.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .base import _TOO_LONG, ContextLengthError, ProviderError, StreamCallback
from .http import CancelToken, HTTPStatusError
from .attachments import omitted_note
from .openai_compat import OpenAICompatProvider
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

# Fields of output items that only make sense to OpenAI's store; replayed with store off they are
# looked up and rejected ("Item with id ... not found").
_STORE_ONLY = ("id", "status")


class OpenAIResponsesProvider(OpenAICompatProvider):
    kind = "openai_responses"

    # ------------------------------------------------------------------
    def _reasoning(self) -> Dict[str, Any]:
        opts = self.config.options
        reasoning: Dict[str, Any] = {}
        if opts.get("reasoning_effort"):
            reasoning["effort"] = opts["reasoning_effort"]
        if opts.get("reasoning_summary"):
            reasoning["summary"] = opts["reasoning_summary"]
        return reasoning

    def build_body(self, request: ChatRequest, stream: bool) -> Dict[str, Any]:
        opts = self.config.options
        store = bool(opts.get("store", False))
        body: Dict[str, Any] = {"model": self.config.model, "input": self.convert_messages(request.messages),
                                "store": store}
        if request.system:
            body["instructions"] = request.system
        limit = request.max_tokens or self.config.max_tokens
        if limit:
            body["max_output_tokens"] = limit
        if request.tools:
            # Responses tools are strict by default, which needs every property required and no
            # additional properties; the CAD tools' schemas have optional fields.
            body["tools"] = [
                {"type": "function", "name": t.name, "description": t.description, "parameters": t.parameters,
                 "strict": False}
                for t in request.tools
            ]
        reasoning = self._reasoning()
        if reasoning:
            body["reasoning"] = reasoning
            if not store:
                body["include"] = ["reasoning.encrypted_content"]
        if stream:
            body["stream"] = True
        extra = opts.get("extra_body")
        if isinstance(extra, dict):
            body.update(extra)
        return body

    def convert_messages(self, messages: List[Message]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        vision = self.supports_images
        documents = self.supports_documents
        tool_images = self.config.options.get("tool_images", "inline")
        store = bool(self.config.options.get("store", False))
        for msg in messages:
            if msg.role == "assistant":
                raw = msg.raw_for(self.kind)
                if isinstance(raw, list):
                    out.extend(_replay_item(item, store) for item in raw if isinstance(item, dict))
                    continue
                if msg.text:
                    out.append({"role": "assistant", "content": msg.text})
                for c in msg.tool_calls:
                    out.append({"type": "function_call", "call_id": c.id, "name": c.name,
                                "arguments": c.raw_arguments if c.parse_error and c.raw_arguments
                                else json.dumps(c.arguments or {})})
                if not msg.text and not msg.tool_calls:
                    out.append({"role": "assistant", "content": "(no output)"})
                continue

            pending_images: List[ImageBlock] = []
            parts: List[Dict[str, Any]] = []
            for b in msg.content:
                if isinstance(b, ToolResult):
                    out.append(self._tool_output(b, vision and tool_images == "inline"))
                    if tool_images == "user_message":
                        pending_images.extend(b.images)
                elif isinstance(b, TextBlock):
                    if b.text:
                        parts.append({"type": "input_text", "text": b.text})
                elif isinstance(b, ImageBlock):  # attached by the user
                    parts.append(_image_part(b) if vision else {"type": "input_text", "text": omitted_note(b)})
                elif isinstance(b, DocumentBlock):
                    parts.append(_file_part(b) if documents else {"type": "input_text", "text": omitted_note(b)})
            if pending_images and vision:
                img_parts: List[Dict[str, Any]] = [{"type": "input_text", "text": "Images returned by the tool calls above:"}]
                img_parts.extend(_image_part(i) for i in pending_images)
                parts = img_parts + parts
            if parts:
                if all(p["type"] == "input_text" for p in parts):
                    out.append({"role": "user", "content": "\n\n".join(p["text"] for p in parts)})
                else:
                    out.append({"role": "user", "content": parts})
        return out

    @staticmethod
    def _tool_output(b: ToolResult, inline_images: bool) -> Dict[str, Any]:
        text = b.text or ("(no output)" if not b.images else "")
        if b.is_error:
            text = "ERROR: " + text
        if inline_images and b.images:
            output: Any = ([{"type": "input_text", "text": text}] if text else []) + [_image_part(i) for i in b.images]
        else:
            output = text or "(image omitted)"
        return {"type": "function_call_output", "call_id": b.tool_call_id, "output": output}

    # ------------------------------------------------------------------
    def generate(
        self,
        request: ChatRequest,
        on_event: Optional[StreamCallback] = None,
        cancel: Optional[CancelToken] = None,
    ) -> ChatResponse:
        if not self.config.base_url:
            raise ProviderError("no base URL configured for this OpenAI Responses profile")
        url = self._join_url(self.config.base_url, "responses")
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
        if not isinstance(data, dict):
            raise ProviderError("unexpected response from the Responses API: %r" % (data,))
        if data.get("error"):
            raise _error(data["error"])
        if data.get("status") == "failed":
            raise _error(data.get("error") or "the response failed")
        items = [i for i in data.get("output") or [] if isinstance(i, dict)]
        blocks: List[Any] = []
        refusal: List[str] = []
        calls = 0
        for item in items:
            kind = item.get("type")
            if kind == "reasoning":
                text = "\n\n".join(s.get("text", "") for s in item.get("summary") or [] if isinstance(s, dict))
                if not text:
                    text = "".join(c.get("text", "") for c in item.get("content") or [] if isinstance(c, dict))
                if text:
                    blocks.append(ThinkingBlock(text))
            elif kind == "message":
                for part in item.get("content") or []:
                    if not isinstance(part, dict):
                        continue
                    if part.get("type") == "output_text" and part.get("text"):
                        _append_text(blocks, part["text"])
                    elif part.get("type") == "refusal":
                        refusal.append(part.get("refusal") or "")
            elif kind == "function_call":
                calls += 1
                raw_args = item.get("arguments")
                if isinstance(raw_args, dict):
                    args, err, raw_args = raw_args, None, json.dumps(raw_args)
                else:
                    args, err = parse_tool_arguments(raw_args)
                call_id = item.get("call_id") or item.get("id") or "call_%d" % calls
                blocks.append(ToolCall(call_id, item.get("name", ""), args, raw_args, err))

        status = data.get("status")
        reason = (data.get("incomplete_details") or {}).get("reason")
        if refusal:
            stop = STOP_REFUSAL
        elif status == "incomplete":
            stop = {"max_output_tokens": STOP_MAX_TOKENS, "content_filter": STOP_REFUSAL}.get(reason or "", STOP_OTHER)
        elif calls:
            stop = STOP_TOOL_USE
        elif status in (None, "completed"):
            stop = STOP_END
        else:
            stop = STOP_OTHER
        model = data.get("model")
        return ChatResponse(
            message=Message("assistant", blocks, raw={"provider": self.kind, "model": model, "content": items}),
            stop_reason=stop,
            raw_stop_reason=reason or status,
            usage=self._usage(data.get("usage") or {}),
            model=model,
            refusal_details="\n".join(r for r in refusal if r) or None,
        )

    @staticmethod
    def _usage(u: Dict[str, Any]) -> Usage:
        details = u.get("input_tokens_details") or {}
        cached = int(details.get("cached_tokens") or 0)
        written = int(details.get("cache_write_tokens") or 0)  # GPT-5.6 and later; part of input_tokens
        total = int(u.get("input_tokens") or 0)
        return Usage(input_tokens=max(total - cached - written, 0), output_tokens=int(u.get("output_tokens") or 0),
                     cache_read_tokens=cached, cache_write_tokens=written)

    def _stream(
        self,
        url: str,
        body: Dict[str, Any],
        on_event: Optional[StreamCallback],
        cancel: Optional[CancelToken],
    ) -> ChatResponse:
        emit = on_event or (lambda e: None)
        done: Dict[int, Dict[str, Any]] = {}  # output_index -> finished item
        final: Optional[Dict[str, Any]] = None
        model: Optional[str] = None
        names: Dict[int, Any] = {}  # output_index -> (name, call_id) of function calls

        for event, data in self.http.stream_sse(url, self._headers(), body, cancel):
            if not data or data.strip() == "[DONE]":
                continue
            try:
                ev = json.loads(data)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            kind = ev.get("type") or event or ""
            if kind == "error":
                raise _error(ev.get("error") or ev)
            if kind in ("response.created", "response.in_progress"):
                model = (ev.get("response") or {}).get("model") or model
            elif kind == "response.output_text.delta":
                if ev.get("delta"):
                    emit(StreamEvent("text", ev["delta"]))
            elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                if ev.get("delta"):
                    emit(StreamEvent("thinking", ev["delta"]))
            elif kind == "response.reasoning_summary_part.added" and ev.get("summary_index"):
                emit(StreamEvent("thinking", "\n\n"))
            elif kind == "response.output_item.added":
                item = ev.get("item") or {}
                if item.get("type") == "function_call":
                    names[ev.get("output_index", len(names))] = (item.get("name", ""), item.get("call_id"))
                    emit(StreamEvent("tool_call_start", tool_name=item.get("name", ""), tool_call_id=item.get("call_id")))
            elif kind == "response.function_call_arguments.delta":
                name, call_id = names.get(ev.get("output_index"), ("", None))
                if ev.get("delta"):
                    emit(StreamEvent("tool_call_delta", ev["delta"], tool_name=name, tool_call_id=call_id))
            elif kind == "response.output_item.done":
                if isinstance(ev.get("item"), dict):
                    done[ev.get("output_index", len(done))] = ev["item"]
            elif kind in ("response.completed", "response.incomplete", "response.failed"):
                final = ev.get("response") or {}
                break

        if final is None:
            final = {"status": "incomplete", "incomplete_details": {"reason": "stream ended early"}}
        if not final.get("output") and done:
            final = dict(final, output=[done[i] for i in sorted(done)])
        final.setdefault("model", model)
        return self.parse_response(final)


def _replay_item(item: Dict[str, Any], store: bool) -> Dict[str, Any]:
    if store:
        return item
    return {k: v for k, v in item.items() if k not in _STORE_ONLY}


def _append_text(blocks: List[Any], text: str) -> None:
    if blocks and isinstance(blocks[-1], TextBlock):
        blocks[-1].text += text
    else:
        blocks.append(TextBlock(text))


def _error(err: Any) -> ProviderError:
    if isinstance(err, dict):
        message = str(err.get("message") or err.get("code") or err)
        code = str(err.get("code") or "")
    else:
        message, code = str(err), ""
    lowered = (message + " " + code).lower()
    if any(s in lowered for s in _TOO_LONG):
        return ContextLengthError(message, 400)
    retryable = code in ("server_error", "rate_limit_exceeded", "server_is_overloaded")
    return ProviderError(message, None, retryable)


def _image_part(b: ImageBlock) -> Dict[str, Any]:
    return {"type": "input_image", "image_url": "data:%s;base64,%s" % (b.media_type, b.data)}


def _file_part(b: DocumentBlock) -> Dict[str, Any]:
    return {"type": "input_file", "filename": b.name or "document.pdf",
            "file_data": "data:%s;base64,%s" % (b.media_type, b.data)}
