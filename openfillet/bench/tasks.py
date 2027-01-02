"""Benchmark tasks: one JSON file per task.

A suite is a folder laid out like the built-in one, ``openfillet/bench/suite/``::

    suite/
      tasks/<id>.json        the tasks
      fixtures/              start models for edit tasks (STEP, IGES, BREP, STL, FCStd)
      solutions/<id>.py      reference solution per task (plain FreeCAD Python)
      checks.py              functions for "python" checks

A task file::

    {
      "id": "plate-4-holes",
      "category": "holes",
      "start": null,
      "turns": ["Make a 80 x 50 x 6 mm plate with four 5 mm through holes 8 mm from each corner."],
      "checks": [{"type": "solids", "equals": 1}, {"type": "valid"}]
    }

Optional keys: ``description`` (a note for people), ``timeout`` (seconds per run), ``max_steps``
(model calls per turn), ``tier`` (``basic`` when absent, ``advanced`` for the realistic multi-feature
parts; reports split pass rates by tier), ``difficulty`` (1 easy, 2 medium, 3 hard), ``images`` (files in
the fixtures folder sent with the first turn, e.g. a drawing) and ``export`` (a file name: after the run
the harness writes the result there, in the run's ``files/`` folder, as a user's download would be).
"""

from __future__ import annotations

import ast
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .checks import validate_check

TASK_KEYS = ("id", "category", "description", "start", "turns", "checks", "timeout", "max_steps", "tier",
             "difficulty", "images", "export")
DEFAULT_TIER = "basic"
TIERS = ("basic", "advanced", "hidden-loads")  # the built-in suite's tiers; other suites may name their own
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp"}
EXPORT_TYPES = (".step", ".stp", ".brep", ".brp", ".iges", ".igs", ".stl")
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class TaskError(ValueError):
    """A task file is missing, unreadable or invalid. The message lists every problem."""


@dataclass
class Task:
    id: str
    category: str
    turns: List[str]
    checks: List[Dict[str, Any]]
    start: Optional[str] = None
    description: str = ""
    timeout: Optional[float] = None
    max_steps: Optional[int] = None
    tier: str = DEFAULT_TIER
    difficulty: Optional[int] = None
    images: List[str] = field(default_factory=list)
    export: Optional[str] = None
    path: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {k: getattr(self, k) for k in TASK_KEYS}


@dataclass
class Suite:
    """Where a set of tasks and their fixtures, solutions and custom checks live."""

    root: str
    tasks_dir: str
    tasks: List[Task] = field(default_factory=list)

    @property
    def fixtures_dir(self) -> str:
        return os.path.join(self.root, "fixtures")

    @property
    def solutions_dir(self) -> str:
        return os.path.join(self.root, "solutions")

    @property
    def checks_file(self) -> str:
        return os.path.join(self.root, "checks.py")

    def fixture_path(self, task: Task) -> Optional[str]:
        return os.path.join(self.fixtures_dir, task.start) if task.start else None

    def solution_path(self, task: Task) -> str:
        return os.path.join(self.solutions_dir, task.id + ".py")

    def get(self, task_id: str) -> Task:
        for t in self.tasks:
            if t.id == task_id:
                return t
        raise KeyError(task_id)

    def image_path(self, name: str) -> str:
        return os.path.join(self.fixtures_dir, name)

    def select(self, ids: Sequence[str] = (), categories: Sequence[str] = (), tiers: Sequence[str] = ()) -> List[Task]:
        """Tasks matching any of ``ids`` (shell-style patterns allowed), any of ``categories`` and any of ``tiers``."""
        import fnmatch

        out = []
        for t in self.tasks:
            if ids and not any(fnmatch.fnmatchcase(t.id, pattern) for pattern in ids):
                continue
            if categories and t.category not in categories:
                continue
            if tiers and t.tier not in tiers:
                continue
            out.append(t)
        return out


SUITE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "suite")


def default_tasks_dir() -> str:
    """The built-in tasks, shipped inside the package (``openfillet/bench/suite/tasks``)."""
    return os.path.join(SUITE_DIR, "tasks")


def python_check_names(path: str) -> Optional[List[str]]:
    """Top-level function names in a checks.py (parsed, not imported), or None if there is no file."""
    if not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), path)
    return [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")]


def validate_task(data: Any, where: str = "task", fixtures_dir: Optional[str] = None,
                  python_checks: Optional[Sequence[str]] = None) -> Task:
    """Turn a task's JSON data into a :class:`Task`, raising :class:`TaskError` with every problem."""
    if not isinstance(data, dict):
        raise TaskError("%s: a task must be a JSON object" % where)
    errors = []
    for key in data:
        if key not in TASK_KEYS:
            errors.append("%s: unknown key %r (allowed: %s)" % (where, key, ", ".join(TASK_KEYS)))
    tid = data.get("id")
    if not isinstance(tid, str) or not _ID.match(tid):
        errors.append("%s: 'id' must be lowercase letters, digits, '-' or '_'" % where)
    if not isinstance(data.get("category"), str) or not data.get("category", "").strip():
        errors.append("%s: 'category' is required" % where)
    turns = data.get("turns")
    if not isinstance(turns, list) or not turns or not all(isinstance(t, str) and t.strip() for t in turns):
        errors.append("%s: 'turns' must be a non-empty list of requests" % where)
    start = data.get("start")
    if start is not None:
        if not isinstance(start, str) or not start.strip() or os.path.basename(start) != start:
            errors.append("%s: 'start' must be a file name in the fixtures folder, or null" % where)
        elif fixtures_dir is not None and not os.path.isfile(os.path.join(fixtures_dir, start)):
            errors.append("%s: fixture %s not found in %s" % (where, start, fixtures_dir))
    for key, kind in (("timeout", (int, float)), ("max_steps", int)):
        value = data.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, kind) or value <= 0):
            errors.append("%s: %r must be a positive number" % (where, key))
    if not isinstance(data.get("description", ""), str):
        errors.append("%s: 'description' must be a string" % where)
    tier = data.get("tier", DEFAULT_TIER)
    if not isinstance(tier, str) or not _ID.match(tier):
        errors.append("%s: 'tier' must be lowercase letters, digits, '-' or '_' (e.g. basic, advanced)" % where)
    difficulty = data.get("difficulty")
    if difficulty is not None and (isinstance(difficulty, bool) or difficulty not in (1, 2, 3)):
        errors.append("%s: 'difficulty' must be 1 (easy), 2 (medium) or 3 (hard)" % where)
    images = data.get("images", [])
    if not isinstance(images, list) or not all(isinstance(i, str) and i and os.path.basename(i) == i for i in images):
        errors.append("%s: 'images' must be a list of file names in the fixtures folder" % where)
    else:
        for name in images:
            if os.path.splitext(name)[1].lower() not in IMAGE_TYPES:
                errors.append("%s: image %s must be one of %s" % (where, name, ", ".join(sorted(IMAGE_TYPES))))
            elif fixtures_dir is not None and not os.path.isfile(os.path.join(fixtures_dir, name)):
                errors.append("%s: image %s not found in %s" % (where, name, fixtures_dir))
    export = data.get("export")
    if export is not None and (not isinstance(export, str) or os.path.basename(export) != export
                               or os.path.splitext(export)[1].lower() not in EXPORT_TYPES):
        errors.append("%s: 'export' must be a file name ending in %s" % (where, ", ".join(EXPORT_TYPES)))
    checks = data.get("checks")
    if not isinstance(checks, list) or not checks:
        errors.append("%s: 'checks' must be a non-empty list" % where)
        checks = []
    for i, check in enumerate(checks):
        errors += validate_check(check, "%s: checks[%d]" % (where, i))
        if python_checks is None or not isinstance(check, dict):
            continue
        nested = check.get("checks") if check.get("type") == "expression_drives" else None
        for sub in [check] + [c for c in (nested if isinstance(nested, list) else []) if isinstance(c, dict)]:
            if sub.get("type") == "python" and sub.get("function") not in python_checks:
                errors.append("%s: checks[%d]: no function %r in checks.py" % (where, i, sub.get("function")))
    if errors:
        raise TaskError("\n".join(errors))
    return Task(
        id=tid,
        category=data["category"].strip(),
        turns=[t.strip() for t in turns],
        checks=checks,
        start=start,
        description=data.get("description", ""),
        timeout=float(data["timeout"]) if data.get("timeout") is not None else None,
        max_steps=data.get("max_steps"),
        tier=tier,
        difficulty=difficulty,
        images=list(images),
        export=export,
    )


def load_task(path: str, fixtures_dir: Optional[str] = None, python_checks: Optional[Sequence[str]] = None) -> Task:
    name = os.path.basename(path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise TaskError("%s: %s" % (name, exc))
    task = validate_task(data, name, fixtures_dir, python_checks)
    if os.path.splitext(name)[0] != task.id:
        raise TaskError("%s: the file name must be the task id (%s.json)" % (name, task.id))
    task.path = os.path.abspath(path)
    return task


def load_suite(path: Optional[str] = None) -> Suite:
    """Load every task in a tasks folder (or one task file). Raises TaskError listing all problems."""
    path = os.path.abspath(path or default_tasks_dir())
    if os.path.isfile(path):
        files, tasks_dir = [path], os.path.dirname(path)
    elif os.path.isdir(path):
        tasks_dir = path
        files = sorted(os.path.join(path, f) for f in os.listdir(path) if f.endswith(".json"))
    else:
        raise TaskError("no tasks found at %s" % path)
    suite = Suite(root=os.path.dirname(tasks_dir), tasks_dir=tasks_dir)
    try:
        python_checks = python_check_names(suite.checks_file)
    except SyntaxError as exc:
        raise TaskError("%s: %s" % (suite.checks_file, exc))
    errors = []
    seen = set()
    for f in files:
        try:
            task = load_task(f, suite.fixtures_dir, python_checks if python_checks is not None else [])
        except TaskError as exc:
            errors.append(str(exc))
            continue
        if task.id in seen:
            errors.append("%s: duplicate task id %s" % (os.path.basename(f), task.id))
            continue
        seen.add(task.id)
        suite.tasks.append(task)
    if errors:
        raise TaskError("\n".join(errors))
    if not suite.tasks:
        raise TaskError("no tasks found in %s" % path)
    return suite
