"""Provider-neutral message model.

Every provider adapter converts between these types and its own wire format.
Assistant messages additionally keep the provider's *raw* content (``Message.raw``)
so that a conversation can be replayed to the same provider byte-for-byte. That
matters for providers that attach opaque state to a turn - Anthropic thinking
blocks with signatures, Gemini thought signatures - which must be sent back
unchanged. When the conversation is replayed to a *different* provider the
neutral blocks are used instead and provider-specific state is dropped.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union


# --------------------------------------------------------------------------
# Content blocks
# --------------------------------------------------------------------------


@dataclass
class TextBlock:
    text: str
    type: str = field(default="text", init=False)


@dataclass
class ImageBlock:
    """Base64 encoded image (no data: prefix)."""

    data: str
    media_type: str = "image/png"
    type: str = field(default="image", init=False)


@dataclass
class DocumentBlock:
    """Base64 encoded document the user attached, such as a PDF drawing (no data: prefix).

    Only some providers read documents (``Provider.supports_documents``); ``pages`` is the page count
    when it is known (0 otherwise), for size estimates.
    """

    data: str
    media_type: str = "application/pdf"
    name: str = ""
    pages: int = 0
    type: str = field(default="document", init=False)


@dataclass
class ThinkingBlock:
    """Model reasoning that the provider chose to expose (may be empty)."""

    text: str = ""
    type: str = field(default="thinking", init=False)


@dataclass
class ToolCall:
    """A request from the model to run a tool.

    ``arguments`` is the parsed JSON object. If the provider produced input that
    is not a JSON object, ``parse_error`` explains why and ``raw_arguments``
    holds the text so it can be shown back to the model.
    """

    id: str
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    raw_arguments: Optional[str] = None
    parse_error: Optional[str] = None
    type: str = field(default="tool_call", init=False)


@dataclass
class ToolResult:
    """The result of a tool call, sent back to the model."""

    tool_call_id: str
    name: str
    content: List[Union[TextBlock, ImageBlock]] = field(default_factory=list)
    is_error: bool = False
    type: str = field(default="tool_result", init=False)

    @property
    def text(self) -> str:
        return "\n".join(b.text for b in self.content if isinstance(b, TextBlock))

    @property
    def images(self) -> List[ImageBlock]:
        return [b for b in self.content if isinstance(b, ImageBlock)]


Block = Union[TextBlock, ImageBlock, DocumentBlock, ThinkingBlock, ToolCall, ToolResult]


@dataclass
class Message:
    role: str  # "user" | "assistant"
    content: List[Block] = field(default_factory=list)
    # Exact provider payload for assistant turns: {"provider": str, "model": str, "content": ...}
    # (Anthropic adds "after", a digest of the history its thinking is bound to)
    raw: Optional[Dict[str, Any]] = None

    # -- convenience -------------------------------------------------------
    @property
    def text(self) -> str:
        return "".join(b.text for b in self.content if isinstance(b, TextBlock))

    @property
    def tool_calls(self) -> List[ToolCall]:
        return [b for b in self.content if isinstance(b, ToolCall)]

    @property
    def tool_results(self) -> List[ToolResult]:
        return [b for b in self.content if isinstance(b, ToolResult)]

    @property
    def attachments(self) -> List[Union[ImageBlock, DocumentBlock]]:
        """Images and documents the user attached (not those inside tool results)."""
        return [b for b in self.content if isinstance(b, (ImageBlock, DocumentBlock))]

    @classmethod
    def user(cls, *blocks: Union[str, Block]) -> "Message":
        return cls("user", [TextBlock(b) if isinstance(b, str) else b for b in blocks])

    @classmethod
    def assistant(cls, *blocks: Union[str, Block]) -> "Message":
        return cls("assistant", [TextBlock(b) if isinstance(b, str) else b for b in blocks])

    def raw_for(self, provider: str) -> Optional[Any]:
        """Raw content if this message was produced by ``provider``."""
        if self.raw and self.raw.get("provider") == provider:
            return self.raw.get("content")
        return None

    @property
    def is_blank(self) -> bool:
        """An assistant turn with nothing to replay: no visible text and no tool calls.

        Providers reject (or are confused by) such turns, e.g. after a refusal or an empty reply, so they
        are never stored as they are nor sent with their raw payload.
        """
        return self.role == "assistant" and not self.tool_calls and not self.text.strip()


# --------------------------------------------------------------------------
# Requests / responses
# --------------------------------------------------------------------------


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: Dict[str, Any]  # JSON schema of type "object"


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens

    @property
    def total_input(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens


@dataclass
class ChatRequest:
    system: str
    messages: List[Message]
    tools: List[ToolSpec] = field(default_factory=list)
    max_tokens: Optional[int] = None


# Normalised stop reasons
STOP_END = "end_turn"
STOP_TOOL_USE = "tool_use"
STOP_MAX_TOKENS = "max_tokens"
STOP_REFUSAL = "refusal"
STOP_OTHER = "other"


@dataclass
class ChatResponse:
    message: Message
    stop_reason: str
    raw_stop_reason: Optional[str] = None
    usage: Usage = field(default_factory=Usage)
    model: Optional[str] = None
    refusal_details: Optional[str] = None


@dataclass
class StreamEvent:
    """Incremental output while a response streams.

    kind: "text" | "thinking" | "tool_call_start" | "tool_call_delta"
    """

    kind: str
    text: str = ""
    tool_name: Optional[str] = None
    tool_call_id: Optional[str] = None


def parse_tool_arguments(raw: Optional[str]) -> "tuple[Dict[str, Any], Optional[str]]":
    """Strictly parse accumulated tool-call JSON. Returns (arguments, error)."""
    if raw is None or raw.strip() == "":
        return {}, None
    try:
        value = json.loads(raw)
    except ValueError as exc:
        return {}, "tool input is not valid JSON: %s" % exc
    if not isinstance(value, dict):
        return {}, "tool input must be a JSON object, got %s" % type(value).__name__
    return value, None
