"""Run benchmark tasks and collect the results.

Every run (one task, one profile, one repeat) gets a fresh FreeCAD document and a fresh ``Agent``
built with :func:`openfillet.copilot.create_agent`. By default each run executes in its own
worker process (``sys.executable -c ...``, so it works under ``freecadcmd`` and under a Python with
``FREECAD_LIB``): a crash, a hung tool call or a run over its time limit is recorded for that run
and the benchmark moves on.

Output layout (``--out``)::

    results.json  report.md  report.html
    runs/<profile>/<task>-<n>/  result.json  transcript.json  transcript.md  model.FCStd
                                measured.json  files/  worker.log
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence

from .. import __version__
from . import spending
from .cassette import Cassette, CassetteError, RecordingHttp, ReplayHttp, cassette_path, find_cassettes, sanitize_profile
from .checks import evaluate
from .tasks import Suite, Task

PYTHON_MODES = ("allow", "deny", "off")
MODES = ("live", "record", "replay", "solutions")
DEFAULT_TIMEOUT = 600.0
DEFAULT_MAX_STEPS = 40
REFERENCE_LABEL = "reference"
SPEC_ENV = "OPENFILLET_BENCH_SPEC"
TOKENS_FILE = "tokens.json"

# A run whose model service failed (no credit, a wrong key, rate limits, an outage) says nothing about the
# model. It is listed as unfinished, not counted as a failure, and a service that refuses or keeps failing
# gets no more runs.
SERVICE_ERROR = "service_error"
REFUSED_STATUSES = (401, 402, 403, 404)
MAX_SERVICE_ERRORS = 3  # in a row, per profile

# Added to the system prompt for benchmark runs (like the web app's note): one document per run,
# files stay in the run's folder, and nobody answers follow-up questions.
BENCH_ENVIRONMENT = """\
# Headless run
You are running headless, without a 3D view. The active document is the model to work on (it may \
already contain an imported part); do not create, open, save or switch documents. import_file and \
export_file take paths relative to the working folder (for example "part.step"). Nobody will answer \
questions during this run: make reasonable assumptions, complete the request, and end with a short \
summary.
"""


def slugify(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", text.strip()).strip("-.")
    return s[:60] or "profile"


@dataclass
class ProfileRef:
    """A profile to benchmark: ``ref`` names it in the settings; ``model`` overrides its model."""

    label: str
    ref: str = ""
    model: Optional[str] = None
    data: Optional[Dict[str, Any]] = None  # resolved profile without secrets (kind, model, options, ...)

    @property
    def slug(self) -> str:
        return slugify(self.label)

    @classmethod
    def parse(cls, text: str) -> "ProfileRef":
        """``NAME`` or ``NAME=MODEL``."""
        name, sep, model = text.partition("=")
        name, model = name.strip(), model.strip()
        return cls(label=text.strip() if sep and model else name, ref=name, model=model or None)


@dataclass
class BenchOptions:
    out_dir: str = "bench-results"
    repeat: int = 1
    timeout: Optional[float] = None  # seconds per run; default: the task's, else DEFAULT_TIMEOUT
    max_steps: Optional[int] = None  # model calls per turn; default: the task's, else DEFAULT_MAX_STEPS
    python: str = "allow"  # run_python: allow (auto-approve) | deny | off (tool not offered)
    mode: str = "live"
    cassette_dir: Optional[str] = None  # record: written here; replay: read from here
    isolate: bool = True  # one worker process per run
    jobs: int = 1  # parallel workers (isolated runs only)
    config: Optional[str] = None  # settings file with the profiles
    grace: float = 180.0  # extra seconds before an isolated run is killed
    budget: Optional[float] = None  # US dollars for all runs together; no limit by default


@dataclass
class RunSpec:
    """Everything one run needs. JSON-serialisable and free of secrets (keys come from the settings)."""

    task: Dict[str, Any]
    suite_root: str
    tasks_dir: str
    profile: Dict[str, Any]  # ProfileRef as a dict
    repeat: int
    run_dir: str
    out_dir: str
    mode: str = "live"
    python: str = "allow"
    max_steps: int = DEFAULT_MAX_STEPS
    timeout: float = DEFAULT_TIMEOUT
    config: Optional[str] = None
    cassette: Optional[str] = None
    budget: Optional[float] = None  # dollars all runs together may spend
    spending: Optional[str] = None  # this run's file in the folder that adds them up (spending.py)

    def task_obj(self) -> Task:
        data = dict(self.task)
        path = data.pop("path", "")
        return Task(path=path, **data)

    def suite(self) -> Suite:
        return Suite(root=self.suite_root, tasks_dir=self.tasks_dir)

    def profile_ref(self) -> ProfileRef:
        return ProfileRef(**self.profile)


# ----------------------------------------------------------------------
# FreeCAD backend (one per process)
# ----------------------------------------------------------------------

class FreeCADBackend:
    """Fresh document per run, fixture import, reference solutions, saving and measuring."""

    def __init__(self) -> None:
        from ..cli import find_freecad

        if not find_freecad():
            raise RuntimeError("FreeCAD could not be imported. Run this with freecadcmd or set FREECAD_LIB.")
        import FreeCAD  # type: ignore

        self.App = FreeCAD
        self._before: set = set()

    def version(self) -> str:
        from ..agent.context import freecad_version

        return freecad_version(self.App)

    def setup(self, fixture: Optional[str], files_dir: str) -> Any:
        from ..tools.fc import FreeCADContext
        from ..tools.io_tools import import_path

        App = self.App
        self._before = set(App.listDocuments())
        doc = App.newDocument("Bench")
        doc.UndoMode = 1
        App.setActiveDocument(doc.Name)
        ctx = FreeCADContext(gui=False)
        ctx.file_root = files_dir
        if fixture:
            import_path(ctx, fixture)
            doc.recompute()
        return ctx

    def open(self, path: str) -> Any:
        """Open a saved document as the one to measure (``bench --check``). It is closed by
        :meth:`teardown` without being saved."""
        from ..tools.fc import FreeCADContext

        App = self.App
        self._before = set(App.listDocuments())
        doc = App.openDocument(path)
        App.setActiveDocument(doc.Name)
        return FreeCADContext(gui=False)

    def run_solution(self, path: str, ctx: Any, files_dir: str, fixture: Optional[str]) -> str:
        App = self.App
        ns: Dict[str, Any] = {"__name__": "__bench_solution__", "__file__": path, "App": App, "FreeCAD": App,
                              "doc": App.ActiveDocument, "workdir": files_dir, "fixture": fixture, "math": math}
        for mod in ("Part", "Sketcher"):
            try:
                ns[mod] = __import__(mod)
            except ImportError:  # pragma: no cover
                pass
        with open(path, "r", encoding="utf-8") as fh:
            code = compile(fh.read(), path, "exec")
        exec(code, ns)
        if App.ActiveDocument is not None:
            App.ActiveDocument.recompute()
        return str(ns.get("answer") or "")

    def export_result(self, ctx: Any, path: str) -> int:
        """Write the result (the visible top-level solids that the checks measure, in their global
        placement) to ``path``. CAD formats are written from the shapes themselves, because
        ``Import.export`` can drop the placement of a moved object."""
        from ..tools.io_tools import export_objects
        from .measure import combine, global_shape, result_objects

        objs = result_objects(ctx)
        if not objs:
            raise ValueError("nothing to export: the model has no visible solids")
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".step", ".stp", ".iges", ".igs", ".brep", ".brp"):
            return export_objects(ctx, objs, path)
        shape = combine([global_shape(o) for o in objs])
        if ext in (".step", ".stp"):
            shape.exportStep(path)
        elif ext in (".iges", ".igs"):
            shape.exportIges(path)
        else:
            shape.exportBrep(path)
        return os.path.getsize(path)

    def save(self, path: str) -> None:
        doc = self.App.ActiveDocument
        if doc is not None:
            doc.saveAs(path)

    def measure(self, ctx: Any, checks: Sequence[Dict[str, Any]], files_dir: str, text: str,
                checks_file: Optional[str]) -> Dict[str, Any]:
        from .measure import measure

        return measure(ctx, checks, files_dir, text, checks_file)

    def teardown(self) -> None:
        for name in list(self.App.listDocuments()):
            if name not in self._before:
                try:
                    self.App.closeDocument(name)
                except Exception:  # pragma: no cover
                    pass


# ----------------------------------------------------------------------
# one run
# ----------------------------------------------------------------------

class Recorder:
    """Counts tool calls from agent events and keeps the transcript on disk while the run goes on."""

    def __init__(self, transcript_path: Optional[str] = None) -> None:
        self.transcript_path = transcript_path
        self.agent: Any = None
        self.tool_calls = 0
        self.tool_errors = 0
        self.python_calls = 0
        self.python_declined = 0
        self.model: Optional[str] = None

    def __call__(self, event: Any) -> None:
        kind, data = event.kind, event.data
        if kind == "tool_end":
            self.tool_calls += 1
            call, res = data["call"], data["result"]
            if res.is_error:
                self.tool_errors += 1
            if call.name == "run_python":
                self.python_calls += 1
                if data.get("declined"):
                    self.python_declined += 1
        elif kind == "usage":
            self.model = data.get("model") or self.model
            self.save_tokens()
        elif kind in ("assistant_message", "turn_end"):
            self.save()

    def save_tokens(self) -> None:
        """Keep the tokens used so far on disk, so a run that is killed or crashes is still paid for."""
        if self.transcript_path and self.agent is not None:
            _write_json(os.path.join(os.path.dirname(self.transcript_path), TOKENS_FILE),
                        dict(usage_tokens(self.agent.usage), spent=metered_cost(self.agent)))

    def save(self) -> None:
        if self.transcript_path and self.agent is not None:
            from ..agent.session import agent_to_json

            _write_text(self.transcript_path, agent_to_json(self.agent))


def usage_tokens(usage: Any) -> Dict[str, int]:
    return {"input": usage.input_tokens, "cached": usage.cache_read_tokens, "cache_write": usage.cache_write_tokens,
            "output": usage.output_tokens}


def metered_cost(agent: Any) -> Optional[float]:
    """What the run's calls cost, each at its own price (a long prompt can cost more); None if unknown."""
    own = agent.meter.ledger.conversation
    return round(own.cost, 6) if agent.meter.price is not None and own.priced else None


def _write_text(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _write_json(path: str, data: Any) -> None:
    _write_text(path, json.dumps(data, ensure_ascii=False, indent=1, default=str) + "\n")


def _rel(path: str, start: str) -> str:
    return os.path.relpath(path, start).replace(os.sep, "/")


def base_result(spec: RunSpec) -> Dict[str, Any]:
    return {
        "profile": spec.profile["label"],
        "task": spec.task["id"],
        "category": spec.task.get("category", ""),
        "tier": spec.task.get("tier") or "basic",
        "repeat": spec.repeat,
        "passed": False,
        "status": "error",
        "error": None,
        "checks": [],
        "turns": 0,
        "steps": 0,
        "tool_calls": 0,
        "tool_errors": 0,
        "run_python": 0,
        "run_python_declined": 0,
        "tokens": {"input": 0, "cached": 0, "cache_write": 0, "output": 0},
        "seconds": 0.0,
        "model": None,
        "final_text": "",
        "dir": _rel(spec.run_dir, spec.out_dir),
        "freecad": None,
    }


def resolve_profile(spec: RunSpec, cassette: Optional[Cassette] = None) -> Any:
    """The :class:`~openfillet.config.Profile` for a run (from the cassette when replaying)."""
    from ..config import Profile, load_settings

    ref = spec.profile_ref()
    if cassette is not None:
        data = dict(cassette.meta.get("profile") or {})
        if not data.get("kind"):
            raise CassetteError("the cassette does not name the profile's provider")
        data.setdefault("id", "replay")
        data.setdefault("name", ref.label)
        data.setdefault("model", "")
        profile = Profile(**{k: v for k, v in data.items() if k in Profile.__dataclass_fields__})
        profile.api_key = "replay"  # providers refuse to start without a key; nothing is sent anywhere
        return profile
    settings = load_settings(spec.config)
    profile = settings.get_profile(ref.ref)
    if profile is None:
        raise ValueError("unknown profile %r; see 'openfillet profiles'" % ref.ref)
    if ref.model:
        profile.model = ref.model
    if profile.kind == "anthropic":  # a request another model answered is not this model's result
        profile.options = dict(profile.options, fallbacks="")
    return profile


def bench_settings(profile: Any, python: str, max_steps: int) -> Any:
    from ..config import Settings

    disabled = ["manage_document"] + (["run_python"] if python == "off" else [])
    return Settings(profiles=[profile], active_profile=profile.id, auto_approve_python=python == "allow",
                    include_context=True, max_steps=max_steps, custom_instructions="", disabled_tools=disabled)


def load_images(paths: Sequence[str]) -> List[Any]:
    """Image files as content blocks for a user turn (a drawing, a photo)."""
    import base64

    from ..llm.types import ImageBlock
    from .tasks import IMAGE_TYPES

    out = []
    for path in paths:
        with open(path, "rb") as fh:
            data = base64.b64encode(fh.read()).decode("ascii")
        out.append(ImageBlock(data=data, media_type=IMAGE_TYPES.get(os.path.splitext(path)[1].lower(), "image/png")))
    return out


def _run_agent(spec: RunSpec, task: Task, ctx: Any, result: Dict[str, Any], agent_factory: Optional[Callable] = None) -> str:
    from ..agent.session import transcript_markdown
    from ..copilot import create_agent
    from ..llm.http import CancelToken

    cassette: Optional[Cassette] = None
    if spec.mode == "replay":
        if not spec.cassette:
            raise CassetteError("no cassette for this run")
        cassette = Cassette.load(spec.cassette)
    if cassette is None:  # a live run asks the model: the user must have allowed its service
        from ..llm import consent

        consent.configure(spec.config)
        consent.allow_from_environment()
    profile = resolve_profile(spec, cassette)
    result["model"] = profile.model
    settings = bench_settings(profile, spec.python, spec.max_steps)
    extra: Dict[str, Any] = {}
    if spec.budget is not None and spec.spending:  # not the day limit: that starts again at midnight
        settings.budget_project_usd = spec.budget
        extra["ledger"] = spending.SharedSpend(spec.spending)
    approver = (lambda name, args: spec.python == "allow")
    factory = agent_factory or create_agent
    agent = factory(settings, profile, gui=False, approver=approver, tool_context=ctx, environment=BENCH_ENVIRONMENT,
                    **extra)
    if spec.mode == "record":
        meta = {"task": task.id, "repeat": spec.repeat, "label": spec.profile["label"],
                "profile": sanitize_profile(asdict(profile)),
                "settings": {"python": spec.python, "max_steps": spec.max_steps, "timeout": spec.timeout},
                "openfillet": __version__, "freecad": result.get("freecad")}
        cassette = Cassette(meta)
        agent.provider.http = RecordingHttp(agent.provider.http, cassette)
    elif cassette is not None:
        replay = ReplayHttp(cassette)
        agent.provider.http = replay

    transcript = os.path.join(spec.run_dir, "transcript.json")
    recorder = Recorder(transcript)
    recorder.agent = agent
    cancel = CancelToken()
    timed_out = threading.Event()

    def on_timeout() -> None:
        timed_out.set()
        cancel.cancel()

    timer = threading.Timer(spec.timeout, on_timeout)
    timer.daemon = True
    started = time.time()
    timer.start()
    text, status, error, steps = "", "done", None, 0
    images = load_images([spec.suite().image_path(n) for n in task.images]) if task.images else []
    if images and not agent.provider.supports_images:
        result["warning"] = "the model does not accept images: the task's %d image(s) were not sent" % len(images)
    try:
        for i, turn in enumerate(task.turns):
            res = agent.run(turn, images=images if i == 0 else (), on_event=recorder, cancel=cancel)
            result["turns"] = i + 1
            steps += res.steps
            status, error = res.status, res.error
            if res.service_error and spec.mode in ("live", "record"):
                status = SERVICE_ERROR
                result["service_status"] = res.service_status
            if res.text:
                text = res.text
            if res.status != "done":
                break
    finally:
        timer.cancel()
        result["seconds"] = round(time.time() - started, 2)
        if status == "cancelled" and timed_out.is_set():
            status, error = "timeout", "stopped after the %g s time limit" % spec.timeout
        result.update({
            "status": status,
            "error": error,
            "steps": steps,
            "tool_calls": recorder.tool_calls,
            "tool_errors": recorder.tool_errors,
            "run_python": recorder.python_calls,
            "run_python_declined": recorder.python_declined,
            "tokens": usage_tokens(agent.usage),
            "final_text": text[:4000],
        })
        if spec.mode in ("live", "record"):
            result["spent"] = metered_cost(agent)
        if recorder.model:
            result["model"] = recorder.model
        recorder.save()
        _write_text(os.path.join(spec.run_dir, "transcript.md"), transcript_markdown(agent.messages))
        result["transcript"] = _rel(os.path.join(spec.run_dir, "transcript.md"), spec.out_dir)
        if spec.mode == "record" and cassette is not None and spec.cassette:
            cassette.meta["result"] = {"status": status, "steps": steps}
            cassette.save(spec.cassette)
        if spec.mode == "replay" and cassette is not None and replay.remaining:
            result["warning"] = "%d recorded response(s) were not used" % replay.remaining
    return text


def execute(spec: RunSpec, backend: Any, agent_factory: Optional[Callable] = None, clean: bool = True) -> Dict[str, Any]:
    """Run one task in this process and return (and save) its result. ``clean`` empties the run folder first."""
    task, suite = spec.task_obj(), spec.suite()
    if clean and os.path.isdir(spec.run_dir):
        shutil.rmtree(spec.run_dir, ignore_errors=True)
    files_dir = os.path.join(spec.run_dir, "files")
    os.makedirs(files_dir, exist_ok=True)
    result = base_result(spec)
    started = time.time()
    try:
        result["freecad"] = backend.version()
        ctx = backend.setup(suite.fixture_path(task), files_dir)
        if spec.mode == "solutions":
            text = backend.run_solution(suite.solution_path(task), ctx, files_dir, suite.fixture_path(task))
            result.update({"status": "done", "turns": len(task.turns), "final_text": text[:4000]})
            result["seconds"] = round(time.time() - started, 2)
        else:
            text = _run_agent(spec, task, ctx, result, agent_factory)
        if task.export:
            try:
                backend.export_result(ctx, os.path.join(files_dir, task.export))
                result["export"] = _rel(os.path.join(files_dir, task.export), spec.out_dir)
            except Exception as exc:  # no geometry: the export is missing, the checks say why
                result["export_error"] = "%s: %s" % (type(exc).__name__, exc)
        try:
            model_path = os.path.join(spec.run_dir, "model.FCStd")
            backend.save(model_path)
            if os.path.exists(model_path):
                result["model_file"] = _rel(model_path, spec.out_dir)
        except Exception as exc:  # keep measuring even if the document cannot be saved
            result["warning"] = "could not save the document: %s" % exc
        desc = backend.measure(ctx, task.checks, files_dir, text, suite.checks_file)
        _write_json(os.path.join(spec.run_dir, "measured.json"), desc)
        result["checks"] = evaluate(task.checks, desc, text)
    except Exception as exc:
        result["status"] = "error"
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        _write_text(os.path.join(spec.run_dir, "error.txt"), traceback.format_exc())
    finally:
        try:
            backend.teardown()
        except Exception:  # pragma: no cover
            pass
    result["passed"] = bool(result["status"] == "done" and result["checks"] and all(c["ok"] for c in result["checks"]))
    _write_json(os.path.join(spec.run_dir, "result.json"), result)
    return result


# Check types that read the conversation or the run's folder, not the document; ``check_file`` skips
# those it has no data for.
ANSWER_TYPES = ("answer_number",)
RUN_FOLDER_TYPES = ("file_exported",)


def check_file(suite: Suite, task: Task, path: str, answer: Optional[str] = None,
               backend: Any = None) -> Dict[str, Any]:
    """Check a saved FreeCAD document against a task's checks (``bench --check FILE``).

    The document is opened, measured and closed again; it is never saved, and a parameter that a check
    changes is put back. Checks on the copilot's answer are skipped unless ``answer`` is given; checks on
    exported files are always skipped. Returns ``{"task", "file", "passed", "checks", "error", "freecad"}``;
    a skipped check has ``"skipped"`` set and does not count."""
    result: Dict[str, Any] = {"task": task.id, "file": path, "passed": False, "checks": [], "error": None,
                              "freecad": None}
    try:
        backend = backend or FreeCADBackend()
        result["freecad"] = backend.version()
        ctx = backend.open(path)
    except Exception as exc:
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        return result
    try:
        text = answer or ""
        desc = backend.measure(ctx, task.checks, "", text, suite.checks_file)
        for check, outcome in zip(task.checks, evaluate(task.checks, desc, text)):
            if check.get("type") in ANSWER_TYPES and answer is None:
                outcome.update(ok=False, skipped=True, detail="not checked: give the copilot's answer with --answer")
            elif check.get("type") in RUN_FOLDER_TYPES:
                outcome.update(ok=False, skipped=True, detail="not checked: needs the files of a benchmark run")
            result["checks"].append(outcome)
    except Exception as exc:
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        try:
            backend.teardown()
        except Exception:  # pragma: no cover
            pass
    counted = [c for c in result["checks"] if not c.get("skipped")]
    result["passed"] = bool(not result["error"] and counted and all(c["ok"] for c in counted))
    return result


def check_file_report(result: Dict[str, Any]) -> str:
    """The lines ``bench --check`` prints: one per check, then a verdict to paste into a report."""
    lines = ["%s: %s" % (result["task"], os.path.basename(result["file"]))]
    for c in result["checks"]:
        mark = "skip" if c.get("skipped") else "pass" if c["ok"] else "FAIL"
        name = c.get("label") or c.get("type")
        lines.append("  %s  %s: %s" % (mark, name, c["detail"]) if name != c["detail"] else "  %s  %s" % (mark, name))
    counted = [c for c in result["checks"] if not c.get("skipped")]
    skipped = len(result["checks"]) - len(counted)
    if result["error"]:
        lines.append("ERROR: %s" % result["error"])
    else:
        lines.append("%s: %d of %d checks passed%s (OpenFillet %s, FreeCAD %s)" % (
            "PASS" if result["passed"] else "FAIL", sum(1 for c in counted if c["ok"]), len(counted),
            ", %d skipped" % skipped if skipped else "", __version__, result.get("freecad") or "?"))
    return "\n".join(lines)


def worker_main() -> None:
    """Entry point of an isolated run: ``OPENFILLET_BENCH_SPEC`` names the spec file."""
    try:  # Ctrl+C reaches this process too; the benchmark itself decides what happens to its workers
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    except ValueError:  # pragma: no cover - not the main thread
        pass
    path = os.environ.get(SPEC_ENV)
    if not path:
        raise SystemExit("%s is not set" % SPEC_ENV)
    with open(path, "r", encoding="utf-8") as fh:
        spec = RunSpec(**json.load(fh))
    try:
        backend = FreeCADBackend()
    except RuntimeError as exc:
        result = base_result(spec)
        result["error"] = str(exc)
        os.makedirs(spec.run_dir, exist_ok=True)
        _write_json(os.path.join(spec.run_dir, "result.json"), result)
        return
    execute(spec, backend, clean=False)


# ----------------------------------------------------------------------
# many runs
# ----------------------------------------------------------------------

def freecad_lib_dir() -> Optional[str]:
    """The folder FreeCAD was imported from in this process, to hand to worker processes."""
    mod = sys.modules.get("FreeCAD")
    path = getattr(mod, "__file__", None) if mod is not None else None
    return os.path.dirname(os.path.abspath(path)) if path else None


def worker_command() -> List[str]:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    code = ("import sys; sys.path.insert(0, %r); from openfillet.bench.runner import worker_main; worker_main()"
            % root)
    return [sys.executable, "-c", code]


def _tail(path: str, lines: int = 15) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-lines:]).strip()
    except OSError:
        return ""


def spawn(spec: RunSpec, grace: float, on_start: Optional[Callable[[Any], None]] = None) -> Dict[str, Any]:
    """Run ``spec`` in a worker process, killing it after its time limit plus ``grace`` seconds.
    ``on_start`` gets the process, so that the caller can end it too."""
    if os.path.isdir(spec.run_dir):
        shutil.rmtree(spec.run_dir, ignore_errors=True)
    os.makedirs(spec.run_dir, exist_ok=True)
    spec_path = os.path.join(spec.run_dir, "spec.json")
    _write_json(spec_path, asdict(spec))
    env = dict(os.environ)
    env[SPEC_ENV] = spec_path
    env.pop("OPENFILLET_ARGS", None)
    lib = freecad_lib_dir()
    if lib and not env.get("FREECAD_LIB"):
        env["FREECAD_LIB"] = lib
    log_path = os.path.join(spec.run_dir, "worker.log")
    killed = False
    started = time.time()
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(worker_command(), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=env, cwd=spec.run_dir)
        try:
            if on_start is not None:
                on_start(proc)
            code = proc.wait(timeout=spec.timeout + grace)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = proc.wait()
            killed = True
        except BaseException:  # Ctrl+C: a worker left behind would go on calling (and paying for) the model
            proc.kill()
            proc.wait()
            raise
    result_path = os.path.join(spec.run_dir, "result.json")
    if os.path.exists(result_path):
        with open(result_path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    result = base_result(spec)
    result["seconds"] = round(time.time() - started, 2)
    try:
        with open(os.path.join(spec.run_dir, TOKENS_FILE), "r", encoding="utf-8") as fh:
            used = json.load(fh)
        result["spent"] = used.pop("spent", None)
        result["tokens"].update(used)
    except (OSError, ValueError):  # it made no model call
        pass
    if os.path.exists(os.path.join(spec.run_dir, "transcript.md")):
        result["transcript"] = _rel(os.path.join(spec.run_dir, "transcript.md"), spec.out_dir)
    if killed:
        result["status"] = "timeout"
        result["error"] = "killed after %d s: a tool call or the measuring did not return" % (spec.timeout + grace)
    else:
        result["status"] = "crashed"
        result["error"] = "the worker exited with code %s before writing a result: %s" % (code, _tail(log_path) or "no output")
    _write_json(result_path, result)
    return result


def plan_runs(suite: Suite, tasks: Sequence[Task], profiles: Sequence[ProfileRef], options: BenchOptions) -> List[RunSpec]:
    """The runs to execute, in order (replay: one per matching cassette)."""
    out_dir = os.path.abspath(options.out_dir)

    def spec_for(task: Task, ref: ProfileRef, n: int, cassette: Optional[str] = None,
                 settings: Optional[Dict[str, Any]] = None) -> RunSpec:
        settings = settings or {}
        max_steps = options.max_steps or settings.get("max_steps") or task.max_steps or DEFAULT_MAX_STEPS
        timeout = options.timeout or task.timeout or settings.get("timeout") or DEFAULT_TIMEOUT
        return RunSpec(
            task=dict(task.to_dict(), path=task.path),
            suite_root=suite.root, tasks_dir=suite.tasks_dir, profile=asdict(ref), repeat=n,
            run_dir=os.path.join(out_dir, "runs", ref.slug, "%s-%d" % (task.id, n)), out_dir=out_dir,
            mode=options.mode, python=settings.get("python") or options.python, max_steps=int(max_steps),
            timeout=float(timeout), config=options.config, cassette=cassette)

    specs: List[RunSpec] = []
    if options.mode == "replay":
        wanted = {t.id: t for t in tasks}
        labels = {p.label for p in profiles} | {p.ref for p in profiles}
        for path in find_cassettes(options.cassette_dir or ""):
            c = Cassette.load(path)
            task = wanted.get(c.meta.get("task", ""))
            label = c.meta.get("label") or (c.meta.get("profile") or {}).get("name") or "replay"
            if task is None or (labels and label not in labels):
                continue
            ref = ProfileRef(label=label, ref=label, data=c.meta.get("profile"))
            specs.append(spec_for(task, ref, int(c.meta.get("repeat") or 1), os.path.abspath(path), c.meta.get("settings")))
        specs.sort(key=lambda s: (s.profile["label"], [t.id for t in tasks].index(s.task["id"]), s.repeat))
        return specs
    if options.mode == "solutions":
        profiles = [ProfileRef(label=REFERENCE_LABEL)]
    for ref in profiles:
        for task in tasks:
            for n in range(1, max(1, options.repeat) + 1):
                cassette = None
                if options.mode == "record":
                    cassette = os.path.abspath(cassette_path(options.cassette_dir or "cassettes", ref.slug, task.id, n))
                specs.append(spec_for(task, ref, n, cassette))
    return specs


def report_prices(model: Optional[str], profile: Dict[str, Any], mode: str) -> Dict[str, Any]:
    """The profile's ``price_*`` options; for real runs without them, the built-in prices of ``model``
    (empty when it is not in the table)."""
    from ..llm.pricing import PRICE_KEYS, price_for

    options = profile.get("options") or {}
    own = {k: v for k, v in options.items() if k.startswith("price_")}
    if own or mode not in ("live", "record"):
        return own
    price = price_for(model or "", options, profile.get("base_url") or "")
    return {name: getattr(price, part) for part, name in PRICE_KEYS.items()} if price is not None else {}


def describe_profiles(specs: Sequence[RunSpec], options: BenchOptions) -> List[Dict[str, Any]]:
    """Report data for each profile label: provider, model and prices (``price_*`` options)."""
    from ..config import load_settings

    out: Dict[str, Dict[str, Any]] = {}
    settings = None
    for spec in specs:
        ref = spec.profile_ref()
        if ref.label in out:
            continue
        info: Dict[str, Any] = {"label": ref.label, "name": ref.ref or ref.label, "kind": None, "model": ref.model}
        data = ref.data
        if data is None and options.mode in ("live", "record"):
            if settings is None:
                settings = load_settings(options.config)
            profile = settings.get_profile(ref.ref)
            data = sanitize_profile(asdict(profile)) if profile is not None else None
        if data:
            info.update({"name": data.get("name", info["name"]), "kind": data.get("kind"),
                         "model": ref.model or data.get("model")})
            info["prices"] = report_prices(info["model"], data, options.mode)
        out[ref.label] = info
    return list(out.values())


def run_bench(suite: Suite, tasks: Sequence[Task], profiles: Sequence[ProfileRef], options: BenchOptions,
              log: Callable[[str], None] = print, backend: Any = None,
              agent_factory: Optional[Callable] = None) -> Dict[str, Any]:
    """Execute every planned run, write ``results.json`` as runs finish, and return the results."""
    from .report import finish_results, run_cost, unfinished_text, write_reports

    if options.mode not in MODES:
        raise ValueError("unknown mode %r" % options.mode)
    if options.python not in PYTHON_MODES:
        raise ValueError("--python must be one of %s" % ", ".join(PYTHON_MODES))
    specs = plan_runs(suite, tasks, profiles, options)
    profile_info = describe_profiles(specs, options)
    prices = {p["label"]: p.get("prices") or {} for p in profile_info}
    budget = options.budget if options.mode in ("live", "record") else None
    if budget is not None:
        unpriced = [label for label, p in prices.items() if run_cost({}, p) is None]
        if unpriced:
            raise ValueError("a budget needs prices: set price_in_per_mtok and price_out_per_mtok in the options of %s"
                             % ", ".join(unpriced))
    out_dir = os.path.abspath(options.out_dir)
    os.makedirs(out_dir, exist_ok=True)
    results: Dict[str, Any] = {
        "format": 1,
        "openfillet": __version__,
        "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "finished": None,
        "mode": options.mode,
        "python_version": "%d.%d.%d" % sys.version_info[:3],
        "freecad": None,
        "options": {"repeat": options.repeat, "timeout": options.timeout, "max_steps": options.max_steps,
                    "python": options.python, "isolate": options.isolate, "jobs": options.jobs,
                    "budget": budget},
        "tasks_dir": suite.tasks_dir,
        "profiles": profile_info,
        "tasks": [{"id": t.id, "category": t.category, "tier": t.tier, "difficulty": t.difficulty,
                   "turns": len(t.turns), "description": t.description}
                  for t in tasks if any(s.task["id"] == t.id for s in specs)],
        "runs": [None] * len(specs),
    }
    lock = threading.Lock()
    done = [0]
    unfinished: Dict[int, Dict[str, Any]] = {}  # runs that say nothing about the model, with the reason
    service_errors: Dict[str, int] = {}  # in a row, per profile
    given_up: Dict[str, str] = {}  # profiles whose service gets no more runs, and why
    width = len(str(len(specs)))
    stop = threading.Event()
    workers: Dict[int, Any] = {}
    spend_dir = spending.start(os.path.join(out_dir, spending.FOLDER)) if budget is not None else ""
    n_tasks = len({s.task["id"] for s in specs})
    n_profiles = len({s.profile["label"] for s in specs})
    log("%d run(s): %d task(s) x %d profile(s), mode %s. Results in %s" % (
        len(specs), n_tasks, n_profiles, options.mode, out_dir))

    def leave_out(index: int, reason: str, error: Optional[str] = None, cost: Optional[float] = 0.0) -> None:
        spec = specs[index]
        unfinished[index] = {"profile": spec.profile["label"], "task": spec.task["id"], "repeat": spec.repeat,
                             "cost": cost, "reason": reason}
        if error:
            unfinished[index]["error"] = error

    def started(index: int, proc: Any) -> None:
        with lock:
            workers[index] = proc
        if stop.is_set():  # interrupted while it was starting
            proc.kill()

    def one(index: int) -> None:
        if stop.is_set():
            return
        spec = specs[index]
        label = spec.profile["label"]
        with lock:
            if label in given_up:
                leave_out(index, "service", given_up[label])
                return
            if budget is not None:
                if spending.total_spent(spend_dir) >= budget:
                    leave_out(index, "budget")
                    return
                spec.budget, spec.spending = budget, os.path.join(spend_dir, "%d.json" % index)
        try:
            if options.isolate:
                res = spawn(spec, options.grace, lambda proc: started(index, proc))
            else:
                res = execute(spec, backend if backend is not None else FreeCADBackend(), agent_factory)
        except Exception as exc:  # never let one run stop the benchmark
            res = base_result(spec)
            res["error"] = "%s: %s" % (type(exc).__name__, exc)
        finally:
            with lock:
                workers.pop(index, None)
        with lock:
            if stop.is_set():  # its worker was killed
                return
            name = "%s · %s #%s" % (label, spec.task["id"], spec.repeat)
            cost = res.get("spent")
            if cost is None:
                cost = run_cost(res.get("tokens") or {}, prices.get(label, {}))
            if budget is not None and res.get("status") == "budget":
                leave_out(index, "budget", cost=cost)
                log("%s: cut short by the budget" % name)
                return
            if res.get("status") == SERVICE_ERROR:
                error = str(res.get("error") or "the model's service failed")
                leave_out(index, "service", error, cost)
                log("%s: not counted, the model's service failed: %s" % (name, error[:300]))
                service_errors[label] = service_errors.get(label, 0) + 1
                if res.get("service_status") in REFUSED_STATUSES or service_errors[label] >= MAX_SERVICE_ERRORS:
                    if label not in given_up:
                        given_up[label] = error
                        log("%s: no more runs, its service refused or failed %d time(s) in a row"
                            % (label, service_errors[label]))
                return
            service_errors[label] = 0
            results["runs"][index] = res
            if res.get("freecad") and not results["freecad"]:
                results["freecad"] = res["freecad"]
            done[0] += 1
            log("[%*d/%d] %s%s" % (width, done[0], len(specs), run_line(res),
                                   " [$%.2f of $%.2f]" % (spending.total_spent(spend_dir), budget)
                                   if budget is not None else ""))
            _write_json(os.path.join(out_dir, "results.json"), dict(
                results, runs=[r for r in results["runs"] if r],
                unfinished=[unfinished[i] for i in sorted(unfinished)]))

    jobs = max(1, options.jobs) if options.isolate else 1
    try:
        if jobs == 1:
            for i in range(len(specs)):
                one(i)
        else:
            with ThreadPoolExecutor(max_workers=jobs) as pool:
                try:
                    waiting = {pool.submit(one, i) for i in range(len(specs))}
                    while waiting:  # in short waits: Windows delivers Ctrl+C only between them
                        finished, waiting = wait(waiting, timeout=1.0)
                        for f in finished:
                            f.result()
                except BaseException:  # leaving the pool waits for every run: start no more, end these
                    stop.set()
                    with lock:
                        running = list(workers.values())
                    for proc in running:
                        proc.kill()
                    raise
    except KeyboardInterrupt:  # keep (and report) the runs that finished
        stop.set()
        results["interrupted"] = True
        log("Interrupted: reporting the %d finished run(s)." % done[0])
    for i, res in enumerate(results["runs"]):
        if res is None and i not in unfinished:
            file = os.path.join(spend_dir, "%d.json" % i) if spend_dir else ""
            leave_out(i, "interrupted", cost=spending.spent_in(file) if file and os.path.exists(file) else None)
    results["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    results["runs"] = [r for r in results["runs"] if r]
    if budget is not None:
        results["spent"] = round(spending.total_spent(spend_dir), 6)
    if unfinished:
        results["unfinished"] = [unfinished[i] for i in sorted(unfinished)]
        log("%s%s" % (unfinished_text(results), " $%.2f of $%.2f spent." % (results["spent"], budget)
                      if budget is not None else ""))
    finish_results(results)
    write_reports(out_dir, results)
    return results


def run_line(res: Dict[str, Any]) -> str:
    head = "%s · %s #%s" % (res.get("profile"), res.get("task"), res.get("repeat"))
    stats = "%d steps, %d tool calls, %.1f s" % (res.get("steps", 0), res.get("tool_calls", 0), res.get("seconds", 0.0))
    if res.get("passed"):
        return "%s: PASS (%s)" % (head, stats)
    reason = res.get("error") or ""
    failed = [c for c in res.get("checks") or [] if not c.get("ok")]
    if failed:
        first = failed[0]
        reason = (reason + "; " if reason else "") + "%s: %s" % (first.get("label") or first.get("type"), first.get("detail"))
        if len(failed) > 1:
            reason += " (+%d more)" % (len(failed) - 1)
    status = res.get("status")
    return "%s: FAIL%s (%s)%s" % (head, "" if status == "done" else " [%s]" % status, stats,
                                  " - " + reason[:300] if reason else "")


__all__ = ["BenchOptions", "ProfileRef", "RunSpec", "FreeCADBackend", "execute", "plan_runs", "run_bench",
           "worker_main", "BENCH_ENVIRONMENT"]
