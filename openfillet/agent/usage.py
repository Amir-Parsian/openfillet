"""Usage and cost accounting, and budgets.

Every model call reports its tokens (:class:`~openfillet.llm.types.Usage`): uncached input, input
read from the provider's prompt cache, input written to it, and output. A :class:`CostMeter` prices
them (:mod:`openfillet.llm.pricing`) and adds them up per turn, per conversation, per project and
per day. The project's totals live in a :class:`UsageLedger`, a small JSON file (one per project in
the web app; one for the FreeCAD add-on and one for the CLI).

Budgets (:class:`Budget`) limit a turn, a day or a project, in dollars or tokens (0 = no limit). At
80% of a limit the agent warns once; when a limit is reached it stops the turn cleanly before the next
model call. A turn limit starts afresh with the next message; for the day and project limits the user
can continue once (:meth:`CostMeter.allow_over_budget_once`) or raise them in the settings. The check
runs between model calls, so a turn can overshoot by at most one call.

"Tokens" in a token budget are all tokens a call processed: input (cached or not) plus output.
"""

from __future__ import annotations

import datetime
import json
import os
import threading
import time
from dataclasses import asdict, dataclass, fields
from typing import Any, Dict, List, Optional, Tuple

from ..llm.pricing import Price, format_usd
from ..llm.types import Usage

LEDGER_VERSION = 1
MAX_TURNS_KEPT = 100
MAX_DAYS_KEPT = 400


@dataclass
class Tally:
    """Tokens and estimated cost. ``cost`` covers the priced calls; ``unpriced`` counts the tokens of
    calls whose price is unknown."""

    input: int = 0  # uncached input tokens
    cached: int = 0  # input tokens read from the prompt cache
    cache_write: int = 0  # input tokens written to the prompt cache
    output: int = 0
    cost: float = 0.0
    unpriced: int = 0
    calls: int = 0

    @property
    def tokens(self) -> int:
        return self.input + self.cached + self.cache_write + self.output

    @property
    def input_total(self) -> int:
        return self.input + self.cached + self.cache_write

    @property
    def priced(self) -> bool:
        """Whether every token has a price (so ``cost`` is the whole cost)."""
        return self.unpriced == 0

    def add(self, other: "Tally") -> None:
        for f in fields(self):
            setattr(self, f.name, getattr(self, f.name) + getattr(other, f.name))

    def copy(self) -> "Tally":
        return Tally(**asdict(self))

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["cost"] = round(self.cost, 8)
        return data

    @classmethod
    def from_dict(cls, data: Any) -> "Tally":
        t = cls()
        if isinstance(data, dict):
            for f in fields(cls):
                value = data.get(f.name)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    setattr(t, f.name, float(value) if f.name == "cost" else int(value))
        return t

    @classmethod
    def from_usage(cls, usage: Usage, price: Optional[Price]) -> "Tally":
        t = cls(int(usage.input_tokens or 0), int(usage.cache_read_tokens or 0), int(usage.cache_write_tokens or 0),
                int(usage.output_tokens or 0), calls=1)
        if price is None:
            t.unpriced = t.tokens
        else:
            t.cost = price.for_prompt(t.input_total).cost(t.input, t.cached, t.cache_write, t.output)
        return t

    def cost_text(self) -> str:
        """"$0.042", "$0.042 + unpriced tokens" or "price unknown"."""
        if self.unpriced and not self.cost:
            return "price unknown"
        text = format_usd(self.cost)
        return text + " + unpriced tokens" if self.unpriced else text

    def summary(self) -> str:
        """One line: tokens in (cached) / out and the cost."""
        return "%s in (%s cached) / %s out, %s" % (
            short_tokens(self.input_total), short_tokens(self.cached), short_tokens(self.output), self.cost_text())


def short_tokens(n: int) -> str:
    n = int(n or 0)
    if n < 1000:
        return str(n)
    if n < 100000:
        return "%.1fk" % (n / 1000.0)
    if n < 1000000:
        return "%dk" % round(n / 1000.0)
    return "%.2fM" % (n / 1e6)


def today() -> str:
    return datetime.date.today().isoformat()


class UsageLedger:
    """Usage totals kept on disk: the whole project, the current conversation, each day, recent turns.

    ``path`` None keeps them in memory only. Writes are atomic (a temporary file, then a rename)."""

    def __init__(self, path: Optional[str] = None) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.total = Tally()
        self.conversation = Tally()
        self.days: Dict[str, Tally] = {}
        self.turns: List[Dict[str, Any]] = []
        self.since = time.time()
        self.load()

    def load(self) -> None:
        if not self.path or not os.path.isfile(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        with self._lock:
            self.total = Tally.from_dict(data.get("total"))
            self.conversation = Tally.from_dict(data.get("conversation"))
            days = data.get("days") if isinstance(data.get("days"), dict) else {}
            self.days = {str(k): Tally.from_dict(v) for k, v in days.items()}
            turns = data.get("turns") if isinstance(data.get("turns"), list) else []
            self.turns = [t for t in turns if isinstance(t, dict)][-MAX_TURNS_KEPT:]
            since = data.get("since")
            self.since = float(since) if isinstance(since, (int, float)) else self.since

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return {"version": LEDGER_VERSION, "since": self.since, "total": self.total.to_dict(),
                    "conversation": self.conversation.to_dict(),
                    "days": {k: v.to_dict() for k, v in sorted(self.days.items())[-MAX_DAYS_KEPT:]},
                    "turns": list(self.turns[-MAX_TURNS_KEPT:])}

    def save(self) -> None:
        if not self.path:
            return
        data = self.to_dict()
        try:
            folder = os.path.dirname(self.path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            tmp = "%s.%d.tmp" % (self.path, threading.get_ident())
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            pass  # accounting must never break a turn

    def record(self, delta: Tally, day: Optional[str] = None) -> None:
        with self._lock:
            self.total.add(delta)
            self.conversation.add(delta)
            self.days.setdefault(day or today(), Tally()).add(delta)

    def today(self) -> Tally:
        with self._lock:
            return self.days.get(today(), Tally()).copy()

    def end_turn(self, tally: Tally, status: str, model: str = "", when: Optional[float] = None) -> None:
        with self._lock:
            entry = tally.to_dict()
            entry.update({"time": round(when or time.time(), 1), "status": status, "model": model})
            self.turns.append(entry)
            del self.turns[:-MAX_TURNS_KEPT]
        self.save()

    def reset_conversation(self) -> None:
        with self._lock:
            self.conversation = Tally()
        self.save()


@dataclass
class Budget:
    """Spending limits; 0 means no limit. ``warn_at`` is the share of a limit that triggers a warning."""

    turn_usd: float = 0.0
    turn_tokens: int = 0
    day_usd: float = 0.0
    day_tokens: int = 0
    project_usd: float = 0.0
    project_tokens: int = 0
    warn_at: float = 0.8

    @property
    def active(self) -> bool:
        return any(v > 0 for v in (self.turn_usd, self.turn_tokens, self.day_usd, self.day_tokens,
                                   self.project_usd, self.project_tokens))

    def limits(self) -> List[Tuple[str, str, float]]:
        """(scope, unit, limit) for every limit that is set."""
        out = []
        for scope in ("turn", "day", "project"):
            for unit in ("usd", "tokens"):
                value = float(getattr(self, "%s_%s" % (scope, unit)) or 0)
                if value > 0:
                    out.append((scope, unit, value))
        return out


SCOPE_NAMES = {"turn": "for this request", "day": "today", "project": "for this project"}


def describe_limit(item: Dict[str, Any]) -> str:
    """'$0.50 for this request (used $0.41)' / '200k tokens today (used 210k)'."""
    if item["unit"] == "usd":
        limit, used = format_usd(item["limit"]), format_usd(item["used"])
    else:
        limit, used = short_tokens(int(item["limit"])) + " tokens", short_tokens(int(item["used"]))
    return "%s %s (used %s)" % (limit, SCOPE_NAMES.get(item["scope"], "for " + item["scope"]), used)


class CostMeter:
    """Prices a conversation's model calls and checks them against a :class:`Budget`.

    The agent calls :meth:`begin_turn` when a turn starts, :meth:`add` after every model call and
    :meth:`check` before the next one."""

    def __init__(self, price: Optional[Price] = None, budget: Optional[Budget] = None,
                 ledger: Optional[UsageLedger] = None, model: str = "") -> None:
        self.price = price
        self.budget = budget or Budget()
        self.ledger = ledger or UsageLedger(None)
        self.model = model
        self.turn = Tally()
        self.last = Tally()  # the last call
        self._warned: set = set()
        self._override = False
        self._override_next = False

    # -- turn lifecycle ---------------------------------------------------
    def allow_over_budget_once(self) -> None:
        """Let the next turn run past the day and project limits (the turn limit still applies)."""
        self._override_next = True

    def begin_turn(self) -> None:
        self.turn = Tally()
        self.last = Tally()
        self._warned = set()
        self._override, self._override_next = self._override_next, False

    def end_turn(self, status: str) -> None:
        if self.turn.calls:
            self.ledger.end_turn(self.turn, status, self.model)

    def reset_conversation(self) -> None:
        self.ledger.reset_conversation()

    def add(self, usage: Usage, price: Any = "default") -> Tally:
        """Count one model call; ``price`` None means "unknown" (default: the meter's own price)."""
        delta = Tally.from_usage(usage, self.price if price == "default" else price)
        self.turn.add(delta)
        self.last = delta
        self.ledger.record(delta)
        self.ledger.save()
        return delta

    # -- budgets ------------------------------------------------------------
    def _used(self, scope: str, unit: str) -> float:
        tally = self.turn if scope == "turn" else (self.ledger.today() if scope == "day" else self.ledger.total)
        return tally.cost if unit == "usd" else float(tally.tokens)

    def status(self) -> List[Dict[str, Any]]:
        """Every limit that is set, with what is used of it."""
        out = []
        for scope, unit, limit in self.budget.limits():
            used = self._used(scope, unit)
            out.append({"scope": scope, "unit": unit, "limit": limit, "used": used,
                        "share": used / limit if limit else 0.0,
                        "skipped": self._override and scope != "turn"})
        return out

    def check(self) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """(new warnings, the limit that stops the turn or None)."""
        warn_at = min(max(float(self.budget.warn_at or 0.8), 0.1), 1.0)
        warnings: List[Dict[str, Any]] = []
        stop: Optional[Dict[str, Any]] = None
        for item in self.status():
            if item["skipped"]:
                continue
            if item["used"] >= item["limit"]:
                if stop is None:
                    stop = item
            elif item["share"] >= warn_at:
                key = (item["scope"], item["unit"])
                if key not in self._warned:
                    self._warned.add(key)
                    warnings.append(item)
        return warnings, stop

    def warning_message(self, item: Dict[str, Any]) -> str:
        return "%d%% of the budget used: %s." % (int(item["share"] * 100), describe_limit(item))

    def stop_message(self, item: Dict[str, Any]) -> str:
        text = "Paused: the budget of %s is reached." % describe_limit(item)
        if item["scope"] == "turn":
            return text + " Send a message (for example \"continue\") to go on with a fresh turn budget."
        return text + " Continue once anyway, or raise the limit in Settings."

    # -- reporting ------------------------------------------------------------
    def snapshot(self) -> Dict[str, Any]:
        """What the interfaces show: this turn, the conversation, the project, today, price and budgets."""
        return {
            "model": self.model,
            "price": self.price.to_dict() if self.price is not None else None,
            "turn": self.turn.to_dict(),
            "last": self.last.to_dict(),
            "conversation": self.ledger.conversation.to_dict(),
            "project": self.ledger.total.to_dict(),
            "today": self.ledger.today().to_dict(),
            "budgets": self.status(),
        }


def usage_report(meter: CostMeter) -> str:
    """Tokens and estimated cost of the last request, the conversation, today and all time; the prices
    and the budgets (the CLI's /usage and the FreeCAD panel's "Usage and cost")."""
    snap = meter.snapshot()
    lines = []
    for label, key in (("last request", "turn"), ("conversation", "conversation"), ("today", "today"),
                       ("all time", "project")):
        lines.append("%-13s %s" % (label, Tally.from_dict(snap.get(key)).summary()))
    price = snap.get("price")
    if price:
        lines.append("prices        $%g in / $%g cached / $%g cache writes / $%g out per million tokens (%s)" % (
            price["input"], price["cached"], price["cache_write"], price["output"], price["source"]))
    else:
        lines.append("prices        unknown for %s (set price_in_per_mtok and price_out_per_mtok in the profile's "
                     "options)" % (snap.get("model") or "this model"))
    for item in snap.get("budgets") or []:
        lines.append("budget        " + describe_limit(item))
    if not snap.get("budgets"):
        lines.append("budget        none set")
    return "\n".join(lines)
