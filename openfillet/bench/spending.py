"""One spending limit for every run of a benchmark, also for runs in parallel worker processes.

Each run writes what its model calls cost to a small file of its own in a shared folder
(``<out>/spending/``) right after each call, and counts everybody's files before the next one. So two
parallel runs can't each spend what is left: only the calls already under way go past the limit. The
files also outlive a worker that is killed, whose calls are still paid for.

The limit fails closed: when the folder cannot be read or written, the limit counts as reached.
"""

from __future__ import annotations

import json
import os
import shutil
from typing import Optional

from ..agent.usage import Tally, UsageLedger

FOLDER = "spending"


def total_spent(folder: str) -> float:
    """Dollars in all the files of ``folder`` (infinity when they can't be read)."""
    total = 0.0
    try:
        for name in os.listdir(folder):
            if name.endswith(".json"):
                total += spent_in(os.path.join(folder, name))
    except (OSError, ValueError, KeyError, TypeError):
        return float("inf")
    return total


def spent_in(path: str) -> float:
    with open(path, "r", encoding="utf-8") as fh:
        return float(json.load(fh)["cost"])


def start(folder: str) -> str:
    """An empty folder for a new benchmark: an earlier one's spending doesn't count towards its limit."""
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    return folder


class SharedSpend(UsageLedger):
    """The ledger of one run. Its ``total`` (what the project budget checks) is every run's cost together;
    ``conversation`` is this run's own."""

    def __init__(self, path: str) -> None:
        self._own = Tally()
        self._failed = False
        self._file = path
        super().__init__(None)

    @property
    def total(self) -> Tally:
        out = self._own.copy()
        out.cost = float("inf") if self._failed else total_spent(os.path.dirname(self._file))
        return out

    @total.setter
    def total(self, value: Tally) -> None:
        self._own = value

    def record(self, delta: Tally, day: Optional[str] = None) -> None:
        with self._lock:
            self._own.add(delta)
            self._write()
        super().record(delta, day)  # the conversation and the day; its addition to ``total`` is to a copy

    def _write(self) -> None:
        tmp = self._file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"cost": self._own.cost}, fh)
            os.replace(tmp, self._file)
        except OSError:
            self._failed = True
