"""Model prices, for estimating what a conversation costs.

Prices are US dollars per million tokens, for the provider's standard (not batch) tier:

- ``input``: uncached input tokens;
- ``cached``: input tokens read from the provider's prompt cache;
- ``cache_write``: input tokens written to the cache (Anthropic charges 1.25x input for 5-minute
  entries, OpenAI 1.25x for 30-minute entries from GPT-5.6 on; older OpenAI models and Gemini's implicit
  caching charge nothing extra, so it equals ``input``);
- ``output``: output tokens, reasoning included.

Some models charge more for a request with a long prompt: :data:`LONG_PROMPTS` has their thresholds, and
:meth:`Price.for_prompt` gives the price of one request.

The built-in table holds the published prices of the models the presets use and their close
relatives, as checked on :data:`PRICES_CHECKED`. Prices change: a profile can override them with the
same options the benchmark uses (``price_in_per_mtok``, ``price_out_per_mtok`` and, optionally,
``price_cached_per_mtok`` and ``price_cache_write_per_mtok``). Models that are not in the table and
have no prices in their profile are "price unknown": their tokens are counted, but not priced. Models
on the user's own computer (a ``localhost`` base URL: Ollama, LM Studio) cost nothing.

Sources (checked 2026-12-20; claude-opus-5-6 and claude-sonnet-5-6 on 2027-01-02): the pricing pages of
Anthropic, OpenAI and Google (Gemini API). Not on those pages any more, so kept as they were on
2026-12-11: gpt-5, gpt-5-mini, gpt-5-nano, gemini-2.5-pro and gemini-2.5-flash. From 2027-01-12 Google charges 1.25x
input for cache writes on Gemini 4 models.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

PRICES_CHECKED = "2026-12-20"

# Option names in a profile's ``options`` (shared with the benchmark report).
PRICE_KEYS = {
    "input": "price_in_per_mtok",
    "cached": "price_cached_per_mtok",
    "cache_write": "price_cache_write_per_mtok",
    "output": "price_out_per_mtok",
}

_WRITE = 1.25  # cache writes cost 1.25x the input price (Anthropic: 5 minutes; OpenAI: 30 minutes)


def _w(inp: float, out: float, cached: float) -> Tuple[float, float, Optional[float], Optional[float]]:
    """A model that charges for cache writes."""
    return (inp, out, cached, round(inp * _WRITE, 6))


def _o(inp: float, out: float, cached: Optional[float]) -> Tuple[float, float, Optional[float], Optional[float]]:
    """A model whose cache writes cost the same as other input."""
    return (inp, out, cached, inp)


# model id -> (input, output, cached, cache_write) in $/MTok. ``None`` for cached means "not published
# here": cache reads are then priced like input (an upper bound).
PRICE_TABLE: Dict[str, Tuple[float, float, Optional[float], Optional[float]]] = {
    # Anthropic
    "claude-fable-5-2": _w(8.0, 40.0, 0.20),
    "claude-mythos-5-2": _w(8.0, 40.0, 0.20),
    "claude-fable-5-1": _w(10.0, 50.0, 0.25),
    "claude-mythos-5-1": _w(10.0, 50.0, 0.25),
    "claude-fable-5": _w(10.0, 50.0, 1.00),
    "claude-opus-5-6": _w(4.0, 20.0, 0.20),
    "claude-opus-5-5": _w(4.0, 20.0, 0.20),
    "claude-opus-5": _w(5.0, 25.0, 0.50),
    "claude-opus-4-8": _w(5.0, 25.0, 0.50),
    "claude-opus-4-7": _w(5.0, 25.0, 0.50),
    "claude-opus-4-6": _w(5.0, 25.0, 0.50),
    "claude-sonnet-5-6": _w(2.0, 10.0, 0.10),
    "claude-sonnet-5-5": _w(2.0, 10.0, 0.10),
    "claude-sonnet-5": _w(2.0, 10.0, 0.20),
    "claude-sonnet-4-6": _w(3.0, 15.0, 0.30),
    "claude-haiku-5-5": _w(0.10, 0.50, 0.01),
    "claude-haiku-4-5": _w(1.0, 5.0, 0.10),
    # OpenAI
    "gpt-6.3-astra": _w(8.0, 40.0, 0.40),
    "gpt-6.2-astra": _w(8.0, 40.0, 0.40),
    "gpt-6-astra": _w(10.0, 50.0, 1.00),
    "gpt-6.2-sol": _w(2.0, 10.0, 0.10),
    "gpt-6.1-sol": _w(2.0, 10.0, 0.10),
    "gpt-6-sol": _w(2.0, 10.0, 0.20),
    "gpt-6.1-terra": _w(1.0, 5.0, 0.05),
    "gpt-6-luna": _w(0.10, 0.50, 0.01),
    "gpt-5.6-sol": _w(5.0, 30.0, 0.50),
    "gpt-5.6-terra": _w(2.0, 12.0, 0.20),
    "gpt-5.6-luna": _w(0.20, 1.20, 0.02),
    "gpt-5.5": _o(5.0, 30.0, 0.50),
    "gpt-5.4": _o(2.50, 15.0, 0.25),
    "gpt-5.4-mini": _o(0.75, 4.50, 0.075),
    "gpt-5.4-nano": _o(0.20, 1.25, 0.02),
    "gpt-5.1": _o(1.25, 10.0, 0.125),
    "gpt-5": _o(1.25, 10.0, 0.125),
    "gpt-5-mini": _o(0.25, 2.0, 0.025),
    "gpt-5-nano": _o(0.05, 0.40, 0.005),
    "gpt-5.2": _o(1.75, 14.0, 0.175),
    "gpt-4.1": _o(2.0, 8.0, 0.50),
    # Google
    "gemini-4-carbon": _o(4.0, 20.0, 0.20),
    "gemini-4-neon": _o(3.0, 15.0, 0.15),
    "gemini-4-hydrogen": _o(1.50, 7.50, 0.075),
    "gemini-2.5-pro": _o(1.25, 10.0, 0.125),
    "gemini-2.5-flash": _o(0.30, 2.50, 0.03),
    "gemini-3.1-pro-preview": _o(2.0, 12.0, 0.20),
}

# model id -> (prompt tokens, input factor, output factor): a request whose prompt (cached tokens
# included) is longer than this pays the factors on all its tokens; the input factor covers the cache.
_OPENAI_LONG = (272000, 2.0, 1.5)
LONG_PROMPTS: Dict[str, Tuple[int, float, float]] = {
    "claude-haiku-5-5": (100000, 5.0, 5.0),
    "gemini-2.5-pro": (200000, 2.0, 1.5),
    "gemini-3.1-pro-preview": (200000, 2.0, 1.5),
}
LONG_PROMPTS.update({name: _OPENAI_LONG for name in PRICE_TABLE
                     if name.startswith(("gpt-6", "gpt-5.6")) or name in ("gpt-5.5", "gpt-5.4")})

# A model id may carry a snapshot date: claude-haiku-4-5-20251001, gpt-5-2025-08-07, ...@20251001
_SNAPSHOT = re.compile(r"^(?:[-@]\d{8}|-\d{4}-\d{2}-\d{2}|-latest)$")
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "0.0.0.0")


@dataclass(frozen=True)
class Price:
    """Dollars per million tokens. ``source``: "built-in", "profile" or "local"."""

    input: float
    output: float
    cached: float
    cache_write: float
    source: str = "built-in"
    long_prompt: Optional[Tuple[int, float, float]] = None  # see LONG_PROMPTS

    def for_prompt(self, tokens: int) -> "Price":
        """The price of one request whose whole prompt has ``tokens`` tokens."""
        if self.long_prompt is None or tokens <= self.long_prompt[0]:
            return self
        _, inp, out = self.long_prompt
        return replace(self, input=self.input * inp, cached=self.cached * inp, cache_write=self.cache_write * inp,
                       output=self.output * out, long_prompt=None)

    def cost(self, input_tokens: int = 0, cached: int = 0, cache_write: int = 0, output: int = 0) -> float:
        total = (input_tokens * self.input + cached * self.cached + cache_write * self.cache_write
                 + output * self.output)
        return total / 1e6

    def to_dict(self) -> Dict[str, Any]:
        return {"input": self.input, "output": self.output, "cached": self.cached,
                "cache_write": self.cache_write, "source": self.source}


def normalize_model(model: str) -> str:
    """The bare model id: without a provider prefix (``anthropic/``, ``models/``, ``us.anthropic.``)."""
    name = (model or "").strip().lower()
    if "claude-" in name:
        name = name[name.index("claude-"):]
    name = name.rsplit("/", 1)[-1]
    if name.endswith(":0") or name.endswith("-v1:0"):  # Bedrock style suffixes
        name = re.sub(r"(-v\d+)?:\d+$", "", name)
    return name


def table_model(model: str) -> Optional[str]:
    """The table's id for ``model`` (the exact id, or the id without its snapshot date), or None."""
    name = normalize_model(model)
    if name in PRICE_TABLE:
        return name
    best = ""
    for key in PRICE_TABLE:
        if name.startswith(key) and _SNAPSHOT.match(name[len(key):]) and len(key) > len(best):
            best = key
    return best or None


def _float(value: Any) -> Optional[float]:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def is_local(base_url: str) -> bool:
    try:
        host = (urlparse(base_url or "").hostname or "").lower()
    except ValueError:
        return False
    return host in _LOCAL_HOSTS


def price_for(model: str, options: Optional[Dict[str, Any]] = None, base_url: str = "") -> Optional[Price]:
    """What ``model`` costs: the profile's own prices if it sets them, else the built-in table, else
    free for a model on this computer. None when the price is unknown."""
    opts = options or {}
    name = table_model(model)
    known = PRICE_TABLE[name] if name else None
    p_in, p_out = _float(opts.get(PRICE_KEYS["input"])), _float(opts.get(PRICE_KEYS["output"]))
    if p_in is not None and p_out is not None:
        cached = _float(opts.get(PRICE_KEYS["cached"]))
        write = _float(opts.get(PRICE_KEYS["cache_write"]))
        if cached is None:
            cached = known[2] if known is not None and known[2] is not None and known[0] == p_in else p_in
        if write is None:
            write = known[3] if known is not None and known[3] is not None and known[0] == p_in else p_in
        return Price(p_in, p_out, cached, write, "profile")
    if known is not None:
        inp, out, cached, write = known
        return Price(inp, out, inp if cached is None else cached, inp if write is None else write,
                     long_prompt=LONG_PROMPTS.get(name or ""))
    if is_local(base_url):
        return Price(0.0, 0.0, 0.0, 0.0, "local")
    return None


def profile_price(profile: Any) -> Optional[Price]:
    """:func:`price_for` for a :class:`~openfillet.config.Profile` (or anything with model, options, base_url)."""
    return price_for(getattr(profile, "model", ""), getattr(profile, "options", None) or {},
                     getattr(profile, "base_url", ""))


def format_usd(value: Optional[float]) -> str:
    """$0.0042, $0.042, $1.23: enough digits to tell small turns apart."""
    if value is None:
        return "price unknown"
    if value == 0:
        return "$0"
    if value < 0.01:
        return "$%.4f" % value
    if value < 1:
        return "$%.3f" % value
    return "$%.2f" % value
