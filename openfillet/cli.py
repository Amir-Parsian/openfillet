"""Command line interface.

Without a command (or with ``app``) it starts the desktop app: OpenFillet in its own window, with a
FreeCAD it finds on the computer as the engine in the background. That works in any Python 3.8+:

    openfillet                      # or: python -m openfillet
    openfillet --freecad /path/to/FreeCAD

The headless commands use FreeCAD too, and also work from any Python 3.8+:

    openfillet chat --prompt "a 20 mm cube with 2 mm fillets" --save cube.FCStd
    openfillet serve --open                     # the web app: projects, CAD uploads and downloads
    openfillet bench --profile anthropic --profile openai
    openfillet mcp --root ~/cad                 # the MCP server that MCP clients start themselves
    openfillet explode gearbox.FCStd --board --image parts.png   # an assembly exploded or on a board

When this Python cannot import FreeCAD, the command runs again inside the FreeCAD the desktop app
would use (``--freecad PATH`` or ``$OPENFILLET_FREECAD`` choose it), with the same standard
input, output and error, so the MCP server's stdio protocol passes straight through. Started from
outside FreeCAD, every command uses the desktop app's settings and projects (unless ``--config``,
``$OPENFILLET_CONFIG`` or ``$OPENFILLET_DATA`` say otherwise).

Inside FreeCAD's own Python the commands run in that process and, like the FreeCAD add-on, keep
their settings in ``<FreeCAD user data>/openfillet/``:

    OPENFILLET_ARGS='mcp --root ~/cad' freecadcmd -c "import openfillet.cli as c; c.main()"

``OPENFILLET_ARGS`` is split like a command line of the system it runs on (see
:func:`split_command_line`): shell quoting on Linux and macOS, Windows rules on Windows,
where backslashes in paths stay as they are (``mcp --root "C:\\Users\\me\\My CAD"``).
"""

from __future__ import annotations

import argparse
import glob
import importlib
import json
import os
import shlex
import sys
import time
from typing import Any, Dict, List, Optional

from . import __version__

_COMMON_LIB_DIRS = [
    "/usr/lib/freecad/lib",
    "/usr/lib/freecad-python3/lib",
    "/usr/local/lib/freecad/lib",
    "/opt/freecad/lib",
    "/Applications/FreeCAD.app/Contents/Resources/lib",
    r"C:\Program Files\FreeCAD 1.0\bin",
    r"C:\Program Files\FreeCAD 1.1\bin",
]


def find_freecad() -> bool:
    """Make ``import FreeCAD`` work if possible. Returns True on success."""
    try:
        importlib.import_module("FreeCAD")
        return True
    except ImportError:
        pass
    candidates = [os.environ.get("FREECAD_LIB", ""), os.environ.get("FREECAD_PATH", "")] + _COMMON_LIB_DIRS
    # conda / conda-forge installs keep FreeCAD.so next to the interpreter's own libraries
    for prefix in (os.environ.get("CONDA_PREFIX", ""), sys.prefix):
        if prefix:
            candidates += [os.path.join(prefix, "lib"), os.path.join(prefix, "Library", "bin")]
    candidates += glob.glob("/usr/lib/freecad*/lib") + glob.glob(os.path.expanduser("~/squashfs-root/usr/lib"))
    for d in candidates:
        if d and os.path.isdir(d) and d not in sys.path:
            sys.path.append(d)
            try:
                importlib.import_module("FreeCAD")
                return True
            except ImportError:
                sys.path.remove(d)
    return False


# ----------------------------------------------------------------------
# running a command inside FreeCAD
# ----------------------------------------------------------------------

def apply_standalone_defaults(args: argparse.Namespace) -> None:
    """Outside FreeCAD the commands share the desktop app's settings file and projects folder, not
    the ones in FreeCAD's user data folder. ``--config``, ``--data`` and the environment win."""
    from .config import config_path, data_dir

    if not args.config:
        args.config = config_path(standalone=True)
    if getattr(args, "command", None) in ("serve", "project") and not args.data:
        args.data = data_dir(standalone=True)


def _freecad_importable(quiet_stdout: bool) -> bool:
    """:func:`find_freecad`, with descriptor 1 pointed at stderr meanwhile when ``quiet_stdout``:
    FreeCAD may print while it is imported, and the MCP server's stdout carries only protocol."""
    if not quiet_stdout:
        return find_freecad()
    try:
        sys.stdout.flush()
        saved = os.dup(1)
        os.dup2(2, 1)
    except (OSError, ValueError, AttributeError):
        return find_freecad()
    try:
        return find_freecad()
    finally:
        try:
            sys.stdout.flush()
        except (OSError, ValueError, AttributeError):
            pass
        os.dup2(saved, 1)
        os.close(saved)


def engine_environment(args: argparse.Namespace, argv: List[str], extra: Optional[Dict[str, str]] = None,
                       environ: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The environment for running ``argv`` in FreeCAD through ``desktop/engine_boot.py``. The settings
    file and projects folder chosen here (:func:`apply_standalone_defaults`) go along, since FreeCAD's
    Python would otherwise pick the ones in FreeCAD's user data folder."""
    from .config import data_dir
    from .desktop.engine import PACKAGE_ROOT

    env = dict(os.environ if environ is None else environ)
    env.update(extra or {})
    env["OPENFILLET_ROOT"] = PACKAGE_ROOT
    env["OPENFILLET_ENGINE_ARGS"] = json.dumps(list(argv))
    if args.config:
        env["OPENFILLET_CONFIG"] = os.path.abspath(os.path.expanduser(args.config))
    data = getattr(args, "data", None)
    env["OPENFILLET_DATA"] = os.path.abspath(os.path.expanduser(data)) if data else data_dir(standalone=True)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


def _projects_folder(args: argparse.Namespace) -> str:
    from .config import data_dir

    data = getattr(args, "data", None) or data_dir(standalone=True)
    return os.path.abspath(os.path.expanduser(data))


def _remembered_engine(args: argparse.Namespace) -> Any:
    """The FreeCAD the desktop app used last time. It is remembered in the user's own cache folder
    (``desktop.launcher.engine_memory``), never in the projects folder: a projects folder can be shared
    or downloaded, and must not be able to choose the program that runs."""
    from .desktop.freecad import Engine, _inside
    from .desktop.launcher import engine_memory

    memory = engine_memory()
    if _inside(memory, _projects_folder(args)):
        return None
    try:
        with open(memory, "r", encoding="utf-8") as fh:
            return Engine.from_json(json.load(fh))
    except (OSError, ValueError):
        return None


def _no_freecad() -> int:
    print("FreeCAD could not be imported in %s." % sys.executable, file=sys.stderr)
    return 2


def without_freecad(args: argparse.Namespace, quiet_stdout: bool = False) -> Optional[int]:
    """Called by the commands that need FreeCAD once their own checks of the command line and the
    settings have passed, so mistakes are reported without starting FreeCAD. None when FreeCAD can
    be imported here, and the command goes on in this process; otherwise the exit status of the
    command run again inside FreeCAD (:func:`run_in_freecad`)."""
    if _freecad_importable(quiet_stdout):
        return None
    return _run_elsewhere(args)


def _run_elsewhere(args: argparse.Namespace) -> int:
    argv = getattr(args, "argv", None)
    if argv is None or os.environ.get("OPENFILLET_ENGINE_ARGS"):  # not from main(), or already that FreeCAD
        return _no_freecad()
    return run_in_freecad(args, argv)


def add_freecad_argument(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--freecad", metavar="PATH",
                    help="the FreeCAD to run in when this Python cannot import it: its program, installation folder "
                         "or macOS app bundle (default: the one the desktop app uses; or $OPENFILLET_FREECAD)")


def run_in_freecad(args: argparse.Namespace, argv: List[str]) -> int:
    """Run the command line ``argv`` again in the FreeCAD the desktop app would use, with this
    process's standard input, output and error. On POSIX the process becomes FreeCAD (``exec``), so
    MCP clients and terminals talk to it directly; on Windows it waits for FreeCAD and passes on its
    exit status."""
    from .desktop import freecad
    from .desktop.engine import BOOT_SCRIPT

    if os.environ.get("OPENFILLET_ENGINE_ARGS"):  # this already is the FreeCAD we started: no loop
        return _no_freecad()
    explicit = getattr(args, "freecad", None)
    engines = freecad.candidates(explicit, _remembered_engine(args), exclude=[_projects_folder(args)])
    if not engines:
        print(freecad.not_found_message(explicit), file=sys.stderr)
        return 2
    failures = []
    for engine in engines:
        command = engine.command + [BOOT_SCRIPT]
        env = engine_environment(args, argv, engine.env)
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except (OSError, ValueError, AttributeError):
                pass
        try:
            if os.name != "nt":
                os.execvpe(command[0], command, env)  # does not return
            return _wait_for(command, env)
        except OSError as exc:
            failures.append("  %s: %s" % (engine.label, exc))
    print("FreeCAD could not be started:\n%s" % "\n".join(failures), file=sys.stderr)
    return 2


def _wait_for(command: List[str], env: Dict[str, str]) -> int:  # pragma: no cover - Windows
    import subprocess

    proc = subprocess.Popen(command, env=env)
    while True:
        try:
            return proc.wait()
        except KeyboardInterrupt:  # Ctrl+C reaches FreeCAD too; wait for it to stop
            continue


def utf8_output() -> None:
    """Keep printing from failing on characters the console's encoding lacks. FreeCAD's Python does
    not apply Python's UTF-8 default for the C locale, so under ``freecadcmd`` without ``LANG`` the
    standard streams are ASCII and a single '±' in a tool description raised UnicodeEncodeError.
    ASCII streams become UTF-8; others keep their encoding and replace what they cannot encode."""
    import codecs

    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            encoding = codecs.lookup(getattr(stream, "encoding", None) or "ascii").name
        except LookupError:
            encoding = "ascii"
        if encoding == "utf-8":
            continue
        try:
            if encoding == "ascii":
                reconfigure(encoding="utf-8", errors="replace")
            else:
                reconfigure(errors="replace")
        except (OSError, ValueError, AttributeError):
            pass


# ----------------------------------------------------------------------
# output helpers
# ----------------------------------------------------------------------

class Printer:
    def __init__(self, verbose: bool = False, color: Optional[bool] = None) -> None:
        self.verbose = verbose
        self.color = sys.stdout.isatty() if color is None else color
        self._in_text = False
        self.cost: Optional[Dict[str, Any]] = None  # the last usage event's cost snapshot
        self.stopped_by: Optional[Dict[str, Any]] = None  # the budget that stopped the last turn

    def c(self, code: str, text: str) -> str:
        return "\033[%sm%s\033[0m" % (code, text) if self.color else text

    def _end_text(self) -> None:
        if self._in_text:
            sys.stdout.write("\n")
            self._in_text = False

    def __call__(self, event: Any) -> None:
        k, d = event.kind, event.data
        if k == "text":
            sys.stdout.write(d["text"])
            sys.stdout.flush()
            self._in_text = True
        elif k == "thinking" and self.verbose:
            sys.stdout.write(self.c("2", d["text"]))
            sys.stdout.flush()
            self._in_text = True
        elif k == "tool_start":
            self._end_text()
            call = d["call"]
            args = json.dumps(call.arguments, ensure_ascii=False)
            if len(args) > 160 and not self.verbose:
                args = args[:157] + "..."
            print(self.c("36", "  > %s %s" % (call.name, args)))
        elif k == "tool_end":
            res = d["result"]
            text = res.text.replace("\n", " ")
            limit = 2000 if self.verbose else 160
            if len(text) > limit:
                text = text[: limit - 3] + "..."
            mark = self.c("31", "x") if res.is_error else self.c("32", "ok")
            print("    %s %s %s" % (mark, self.c("2", "(%.1fs)" % d.get("duration", 0)), text))
        elif k == "status" and d.get("state") == "compacting":
            self._end_text()
            print(self.c("2", "  (compacting the conversation...)"))
        elif k == "compacted":
            from .agent.compaction import describe

            self._end_text()
            print(self.c("2", "  " + describe(d)))
        elif k == "retry":
            self._end_text()
            print(self.c("33", "  (retrying: %s)" % d["message"]))
        elif k == "error":
            self._end_text()
            print(self.c("31", "Error: %s" % d["message"]))
        elif k == "usage" and d.get("cost"):
            self.cost = d["cost"]
        elif k == "budget":
            self._end_text()
            if d.get("level") == "stop":
                self.stopped_by = d
            print(self.c("33" if d.get("level") == "warn" else "31", "  (budget) %s" % d.get("message", "")))
        elif k == "loop_guard" and d.get("action") == "nudge":
            self._end_text()
            print(self.c("33", "  (loop guard) %s" % d.get("message", "")))
        elif k == "turn_end":
            self._end_text()
            if self.cost and self.cost.get("turn", {}).get("calls"):
                print(self.c("2", "  [%s]" % cost_line(self.cost)))


def cost_line(snapshot: Dict[str, Any]) -> str:
    """'this request: 12.3k in (10.1k cached) / 1.2k out, $0.021 · conversation $0.14'."""
    from .agent.usage import Tally

    turn = Tally.from_dict(snapshot.get("turn"))
    conv = Tally.from_dict(snapshot.get("conversation"))
    return "this request: %s · conversation %s" % (turn.summary(), conv.cost_text())


def cli_approver(auto: bool):
    def approve(name: str, args: Dict[str, Any]) -> bool:
        if auto:
            return True
        print("\nThe copilot wants to run %s:" % name)
        if args.get("description"):
            print("  " + args["description"])
        if "code" in args:
            print("-" * 60 + "\n" + args["code"] + "\n" + "-" * 60)
        try:
            return input("Allow? [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            return False

    return approve


# ----------------------------------------------------------------------
# commands
# ----------------------------------------------------------------------

def _settings(args):
    from .config import load_settings
    from .llm import consent

    consent.configure(args.config)  # the model services allowed for this settings file
    return load_settings(args.config)


def _profile(settings, args):
    profile = settings.get_profile(args.profile) if args.profile else settings.active()
    if profile is None:
        raise SystemExit("unknown profile %r; see 'profiles'" % args.profile)
    if getattr(args, "model", None):
        profile.model = args.model
    return profile


def cmd_profiles(args) -> int:
    settings = _settings(args)
    active = settings.active()
    for p in settings.profiles:
        mark = "*" if active is not None and p.id == active.id else " "
        key = "key ok" if p.has_key else ("no key" if p.needs_key else "no key needed")
        if p.env_key_pending:
            key = "%s read after you allow %s (openfillet consent)" % (p.api_key_env, p.service_url)
        print("%s %-24s %-10s %-34s %s" % (mark, p.name, p.kind, p.model, key))
    return 0


def cmd_tools(args) -> int:
    from .tools import build_registry

    for t in build_registry():
        flags = ",".join(f for f, on in (("modifies", t.mutates), ("approval", t.risky), ("gui", t.requires_gui)) if on)
        first = t.description.strip().splitlines()[0]
        print("%-20s %-22s %s" % (t.name, flags, first))
    return 0


def cmd_models(args) -> int:
    from .cli_consent import require
    from .copilot import make_provider
    from .llm.base import ProviderError

    profile = _profile(_settings(args), args)
    refused = require([profile], args.allow_remote)
    if refused is not None:
        return refused
    try:
        models = make_provider(profile).list_models()
    except (ProviderError, OSError) as exc:
        print("Could not list the models: %s" % exc, file=sys.stderr)
        return 1
    for m in models:
        print(m)
    return 0


def cmd_config_path(args) -> int:
    from .config import config_path

    print(args.config or config_path())
    return 0


def _project_store(args):
    from .config import data_dir
    from .web.store import ProjectStore

    return ProjectStore(args.data or data_dir())


def _find_project(store, ref: str):
    """A project by its id, the start of its id, or its name (case ignored)."""
    projects = store.list()
    ref = (ref or "").strip()
    for match in (lambda p: p.id == ref, lambda p: p.name.casefold() == ref.casefold(),
                  lambda p: len(ref) >= 4 and p.id.startswith(ref.lower())):
        found = [p for p in projects if match(p)]
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise SystemExit("openfillet: %r names %d projects: %s. Give its id."
                             % (ref, len(found), ", ".join("%s (%s)" % (p.name, p.id) for p in found)))
    raise SystemExit("openfillet: no project %r in %s ('openfillet project list' lists them)" % (ref, store.root))


def _size(n: float) -> str:
    return "%.1f MB" % (n / 1048576.0) if n >= 1048576 else "%.0f KB" % (n / 1024.0)


def cmd_project(args) -> int:
    """List, export and import the desktop app's projects (no FreeCAD needed)."""
    from .web import archive, project_lock
    from .web.store import StoreError

    store = _project_store(args)
    if args.action == "list":
        projects = store.list()
        if not projects:
            print("No projects in %s" % store.root)
        for p in projects:
            print("%s  %s  %s" % (p.id, time.strftime("%Y-%m-%d %H:%M", time.localtime(p.updated)), p.name))
        return 0
    if args.action == "export":
        project = _find_project(store, args.project)
        out = args.output or archive.archive_name(project)
        if os.path.isdir(out):
            out = os.path.join(out, archive.archive_name(project))
        if not out.lower().endswith(archive.EXTENSION):
            out += archive.EXTENSION
        holder = project_lock.holder(store.project_dir(project.id))
        if holder is not None:
            print("Note: the project is open in %s; the archive holds what it last saved."
                  % project_lock.describe(holder), file=sys.stderr)
        result = archive.export_project(store, project.id, out, include_history=not args.no_history)
        print("Exported %s to %s (%d files, %s%s)" % (project.name, result["path"], result["files"],
                                                      _size(os.path.getsize(result["path"])),
                                                      "" if result["history"] else ", without version history"))
        return 0
    # import
    try:
        project, notes = archive.import_project(store, os.path.abspath(os.path.expanduser(args.file)), args.name or "")
    except StoreError as exc:
        print("openfillet: %s" % exc, file=sys.stderr)
        return 1
    print("Imported %s as project %s in %s" % (project.name, project.id, store.root))
    if project.profile:
        settings = _settings(args)
        if settings.get_profile(project.profile) is None:
            store.update(project.id, lambda p: setattr(p, "profile", ""))
            notes.append("The model profile the project used is not set up here, so it uses your default model.")
    for note in notes:
        print("Note: %s" % note)
    return 0


def cmd_chat(args) -> int:
    settings = _settings(args)
    profile = _profile(settings, args)
    from .cli_consent import require

    refused = require([profile], args.allow_remote)
    if refused is not None:
        return refused
    elsewhere = without_freecad(args)
    if elsewhere is not None:
        return elsewhere
    import FreeCAD  # type: ignore

    from .agent.session import agent_to_json, load_agent, transcript_markdown
    from .copilot import create_agent
    from .llm.http import CancelToken
    if args.yes:
        settings.auto_approve_python = True
    if args.open:
        doc = FreeCAD.openDocument(os.path.abspath(args.open))
    elif FreeCAD.ActiveDocument is None:
        doc = FreeCAD.newDocument("Copilot")
    else:
        doc = FreeCAD.ActiveDocument
    try:
        doc.UndoMode = 1
    except Exception:
        pass

    if args.max_steps:
        settings.max_steps = args.max_steps
    if args.budget is not None:
        settings.budget_turn_usd = args.budget
    from .agent.usage import UsageLedger
    from .config import usage_path

    ledger = UsageLedger(os.path.join(os.path.dirname(os.path.abspath(args.config)), "usage-cli.json")
                         if args.config else usage_path("cli"))
    agent = create_agent(settings, profile, gui=False, approver=cli_approver(args.yes), ledger=ledger)
    from .llm.attachments import AttachmentError, describe, load_file, provider_reason

    pending: List[Any] = []  # images and PDFs for the next request (--image, /image)

    def attach(path: str) -> bool:
        try:
            block = load_file(os.path.expanduser(path))
        except AttachmentError as exc:
            print("error: %s" % exc, file=sys.stderr)
            return False
        problem = provider_reason(agent.provider, [block])
        if problem:
            print("error: %s" % problem, file=sys.stderr)
            return False
        pending.append(block)
        print("(attached %s)" % describe(block))
        return True

    for path in args.image or []:
        if not attach(path):
            return 2
    if args.resume:
        with open(args.resume, "r", encoding="utf-8") as fh:
            load_agent(agent, fh.read())
    printer = Printer(args.verbose)

    def run(text: str) -> Any:
        cancel = CancelToken()
        printer.stopped_by = None
        images = list(pending)
        del pending[:]
        try:
            res = agent.run(text, images=images, on_event=printer, cancel=cancel)
        except KeyboardInterrupt:
            cancel.cancel()
            print("\n(interrupted)")
            return None
        stop = printer.stopped_by
        if res.status == "budget" and stop and stop.get("scope") != "turn" and not args.prompt:
            try:
                again = input("Continue anyway (one more request past this budget)? [y/N] ").strip().lower()
            except EOFError:
                again = ""
            if again in ("y", "yes"):
                agent.meter.allow_over_budget_once()
                return run("continue")
        return res

    def save_doc() -> None:
        if args.save and FreeCAD.ActiveDocument is not None:
            FreeCAD.ActiveDocument.saveAs(os.path.abspath(args.save))
            print("Saved %s" % FreeCAD.ActiveDocument.FileName)

    status = 0
    if args.prompt:
        res = run(args.prompt)
        save_doc()
        status = 0 if res is not None and res.status == "done" else 1
    else:
        print("OpenFillet %s - %s (%s). Type /help for commands, Ctrl+D to quit." % (__version__, profile.name, profile.model))
        while True:
            try:
                line = input(printer.c("1", "you> "))
            except EOFError:
                print()
                break
            line = line.strip()
            if not line:
                continue
            if line.startswith("/"):
                cmd, _, rest = line.partition(" ")
                if cmd in ("/quit", "/exit"):
                    break
                elif cmd == "/help":
                    print("/new  /undo  /redo  /compact  /usage  /image FILE (attach to the next message)  /save FILE.FCStd  "
                          "/export FILE.md|.json  /quit")
                    print("/explode  /board  /assemble [ASSEMBLY]  (show an assembly exploded, its parts on a board, "
                          "or assembled again)")
                    print("(when a budget pauses a turn, any message continues it with a fresh request budget)")
                elif cmd == "/new":
                    agent.reset()
                    print("(new conversation)")
                elif cmd == "/undo":
                    n = agent.ctx.undo_turn()
                    print("(undid %d step(s) of the last turn)" % n)
                elif cmd == "/redo":
                    n = agent.ctx.redo_turn()
                    print("(redid %d step(s))" % n if n else "(nothing to redo)")
                elif cmd == "/compact":
                    cancel = CancelToken()
                    try:
                        agent.compact(on_event=printer, cancel=cancel)
                    except KeyboardInterrupt:
                        cancel.cancel()
                        print("\n(interrupted)")
                elif cmd == "/usage":
                    u = agent.usage
                    print("input %d (+%d cached, %d cache writes), output %d" % (
                        u.input_tokens, u.cache_read_tokens, u.cache_write_tokens, u.output_tokens))
                    from .agent.usage import usage_report

                    print(usage_report(agent.meter))
                    size, window = agent.context_estimate()
                    print("context: about %d of %d tokens%s" % (
                        size, window, " (compacted)" if not agent.checkpoint.empty else ""))
                elif cmd in LAYOUT_COMMANDS:
                    from .tools.registry import ToolError

                    try:
                        shown = show_assembly(agent.ctx, agent.registry, LAYOUT_COMMANDS[cmd], rest.strip() or None)
                        print("\n".join(assembly_lines(shown)))
                    except ToolError as exc:
                        print("error: %s" % exc)
                elif cmd == "/image" and rest:
                    attach(rest.strip())
                elif cmd == "/save" and rest:
                    FreeCAD.ActiveDocument.saveAs(os.path.abspath(rest.strip()))
                    print("Saved %s" % FreeCAD.ActiveDocument.FileName)
                elif cmd == "/export" and rest:
                    path = rest.strip()
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(agent_to_json(agent) if path.endswith(".json") else transcript_markdown(agent.messages))
                    print("Wrote %s" % path)
                else:
                    print("unknown command; /help")
                continue
            run(line)
        save_doc()
    return status


# ----------------------------------------------------------------------
# an assembly exploded, on a board, assembled again
# ----------------------------------------------------------------------

LAYOUT_COMMANDS = {"/explode": "exploded", "/board": "board", "/assemble": "assembled"}


def show_assembly(ctx: Any, registry: Any, layout: str, assembly: Optional[str] = None,
                  spacing: Optional[float] = None, plate: Optional[bool] = None) -> Dict[str, Any]:
    """Show an assembly "exploded", with its parts on a "board", or "assembled" again, in the tool
    context's document: the explode_assembly tool as one undo step, the way the ribbon's Explode, Board
    and Assemble buttons run it. Without ``spacing`` and ``plate`` a view that exists keeps its own.
    Returns the tool's result; raises ToolError."""
    from .scene.ribbon import execute_command, prepare_command

    args: Dict[str, Any] = {"assembly": assembly} if assembly else {}
    if layout == "assembled":
        args["collapse"] = True
    else:
        args["layout"] = layout
        if spacing is not None:
            args["spacing"] = spacing
        if layout == "board" and plate is not None:
            args["board"] = plate
    tool, checked = prepare_command(registry, "explode_assembly", args)
    return execute_command(ctx, tool, checked)[1]


def assembly_lines(result: Dict[str, Any], limit: int = 12) -> List[str]:
    """What show_assembly did, as lines for the terminal."""
    def mm(values: Any) -> str:
        return " x ".join("%g" % round(float(v), 1) for v in values or [])

    if "collapsed" in result:
        if result.get("removed") or result.get("kept_hidden"):
            lines = ["%s is shown assembled again." % result["collapsed"]]
            if result.get("removed"):
                lines.append("  removed: %s" % ", ".join(result["removed"]))
            if result.get("kept_hidden"):
                lines.append("  kept, hidden: %s" % ", ".join(result["kept_hidden"]))
            return lines
        return ["%s is shown assembled (it was not exploded or on a board)." % result["collapsed"]]
    if "board" in result:
        lines = ["%s: the %d parts of %s on a board of %s mm, in %d row%s." % (
            result["board"], result.get("count", 0), result.get("assembly"), mm((result.get("size") or [])[:2]),
            result.get("rows", 0), "" if result.get("rows") == 1 else "s")]
        for p in (result.get("parts") or [])[:limit]:
            lines.append("  %-28s %s mm, %s" % (p.get("part"), mm(p.get("size")), p.get("lies")))
        more = max(0, len(result.get("parts") or []) - limit) + int(result.get("more_parts") or 0)
        if more > 0:
            lines.append("  ... and %d more" % more)
        return lines
    moves = result.get("moves") or []
    moved = [m for m in moves if m.get("distance")]
    lines = ["%s: %s exploded, %d of %d parts moved%s." % (
        result.get("exploded"), result.get("assembly"), len(moved), len(moves),
        "; it is now %s mm" % mm(result["size"]) if result.get("size") else "")]
    for m in moved[:limit]:
        lines.append("  %-28s %g mm along (%s)%s" % (
            m.get("label") or m.get("part"), round(float(m["distance"]), 1),
            ", ".join("%g" % x for x in m.get("direction") or []), "  [%s]" % m["by"] if m.get("by") else ""))
    if len(moved) > limit:
        lines.append("  ... and %d more" % (len(moved) - limit))
    for pair in result.get("still_overlapping") or []:
        lines.append("  still overlapping: %s" % " and ".join(str(x) for x in pair.get("parts") or []))
    if result.get("hint"):
        lines.append("  (%s)" % result["hint"])
    return lines


def cmd_explode(args) -> int:
    """Open a FreeCAD document and show its assembly exploded, on a board or assembled again; save the
    document and/or a picture of it."""
    path = os.path.abspath(os.path.expanduser(args.file))
    if not os.path.isfile(path):
        print("error: no such file: %s" % args.file, file=sys.stderr)
        return 2
    if args.image and not args.image.lower().endswith(".png"):
        print("error: --image writes a PNG picture; name it like parts.png", file=sys.stderr)
        return 2
    elsewhere = without_freecad(args, quiet_stdout=args.json)
    if elsewhere is not None:
        return elsewhere
    import FreeCAD  # type: ignore

    from .llm.types import ToolCall
    from .tools import build_registry
    from .tools.fc import FreeCADContext
    from .tools.registry import ToolError

    notes = sys.stderr if args.json else sys.stdout  # with --json, standard output is the result alone
    try:
        doc = FreeCAD.openDocument(path)
    except Exception as exc:
        print("error: %s could not be opened: %s" % (args.file, exc), file=sys.stderr)
        return 1
    FreeCAD.setActiveDocument(doc.Name)
    try:
        doc.UndoMode = 1
    except Exception:
        pass
    ctx, registry = FreeCADContext(gui=False), build_registry()
    layout = "board" if args.board else "assembled" if args.assemble else "exploded"
    try:
        result = show_assembly(ctx, registry, layout, args.assembly, args.spacing, False if args.no_plate else None)
    except ToolError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print("\n".join(assembly_lines(result)))
    if args.image:
        import base64

        shot = registry.execute(ToolCall("picture", "capture_view", {
            "view": args.view, "width": 1600, "height": 1200, "white_background": True}), ctx)
        if shot.is_error or not shot.images:
            print("error: no picture: %s" % shot.text, file=sys.stderr)
            return 1
        target = os.path.abspath(os.path.expanduser(args.image))
        with open(target, "wb") as fh:
            fh.write(base64.b64decode(shot.images[0].data))
        print("Wrote %s" % target, file=notes)
    if args.save:
        doc.saveAs(os.path.abspath(os.path.expanduser(args.save)))
        print("Saved %s" % doc.FileName, file=notes)
    elif not args.image:
        print("(nothing was kept: add --save FILE.FCStd for the document, or --image FILE.png for a picture)",
              file=notes)
    return 0


def cmd_app(args) -> int:
    from .desktop.launcher import run

    return run(args)


def cmd_install_freecad(args) -> int:
    from .desktop.install_freecad import main as install_main

    return install_main(args)


def cmd_uninstall(args) -> int:
    from .installation import main as uninstall_main

    return uninstall_main(args)


def cmd_mcp_setup(args) -> int:
    from .mcp.clients import main as setup_main

    return setup_main(args)


def cmd_record_install(args) -> int:
    from .installation import record_install, windows_uninstall_command

    launchers = args.launcher or []
    cli = ([args.cli] if args.cli else []) + launchers
    record_install(args.method, args.installer, args.app_home or "", args.bin_dir or "", launchers,
                   args.shortcut or [], args.user_path or "", menu=args.menu, windows_apps=args.windows_apps,
                   freecad_how=args.freecad or "", app_command=[args.app_command] if args.app_command else None,
                   uninstall_command=windows_uninstall_command(cli) if args.windows_apps else "")
    return 0


def cmd_serve(args) -> int:
    elsewhere = without_freecad(args)
    if elsewhere is not None:
        return elsewhere
    from .web.server import serve

    return serve(host=args.host, port=args.port, data_dir=args.data, open_browser=args.open,
                 settings_path=args.config, allow_hosts=args.allow_host or (), max_upload_mb=args.max_upload_mb,
                 managed=args.managed)


def cmd_bench_table(args) -> int:
    """``bench --table DIR...``: a publishable pass-rate table from result folders (no FreeCAD needed)."""
    from .bench.report import TABLE_END, TABLE_START, load_results, render_table, update_marked
    from .bench.tasks import TaskError, load_suite

    result_sets = []
    for path in args.table:
        try:
            result_sets.append(load_results(path))
        except (OSError, ValueError) as exc:
            print("Cannot read results from %s: %s" % (path, exc), file=sys.stderr)
            return 2
    task_info = {}
    try:  # tiers and difficulties of results written before tasks carried them
        task_info = {t.id: {"tier": t.tier, "difficulty": t.difficulty, "category": t.category}
                     for t in load_suite(args.tasks).tasks}
    except TaskError:
        pass
    table = render_table(result_sets, by=args.by, task_info=task_info)
    if args.update:
        if not update_marked(args.update, table):
            print("%s has no %s ... %s markers" % (args.update, TABLE_START, TABLE_END), file=sys.stderr)
            return 2
        print("Updated the table in %s" % args.update, file=sys.stderr)
    if args.table_out:
        with open(args.table_out, "w", encoding="utf-8") as fh:
            fh.write(table)
        print("Wrote %s" % args.table_out, file=sys.stderr)
    if not args.update and not args.table_out:
        sys.stdout.write(table)
    return 0


def cmd_bench_check(args, suite, tasks) -> int:
    """``bench --task ID --check FILE``: check a FreeCAD document you made against one task's checks."""
    from .bench import runner

    if len(tasks) != 1:
        print("--check needs one task: add --task ID (%d tasks match; see 'openfillet bench --list')." % len(tasks),
              file=sys.stderr)
        return 2
    path = os.path.abspath(os.path.expanduser(args.check))
    if not os.path.isfile(path):
        print("--check: no file at %s" % path, file=sys.stderr)
        return 2
    if not path.lower().endswith(".fcstd"):
        print("--check takes a FreeCAD document (.FCStd): the checks read its feature tree and parameters.",
              file=sys.stderr)
        return 2
    elsewhere = without_freecad(args)
    if elsewhere is not None:
        return elsewhere
    result = runner.check_file(suite, tasks[0], path, args.answer)
    print(runner.check_file_report(result))
    return 0 if result["passed"] else 1


def cmd_bench(args) -> int:
    from .bench.runner import BenchOptions, ProfileRef, run_bench
    from .bench.tasks import TaskError, load_suite

    if args.table:
        return cmd_bench_table(args)
    if getattr(args, "cadgenbench", None):
        from .bench.cadgenbench import cmd_cadgenbench

        return cmd_cadgenbench(args)
    try:
        suite = load_suite(args.tasks)
    except TaskError as exc:
        print("Invalid tasks:\n%s" % exc, file=sys.stderr)
        return 2
    tasks = suite.select(args.task or (), args.category or (), args.tier or ())
    if not tasks:
        print("No tasks match the filters.", file=sys.stderr)
        return 2
    if args.list:
        for t in tasks:
            first = t.turns[0].replace("\n", " ")
            print("%-28s %-9s %-14s %s" % (t.id, t.tier, t.category, first if len(first) < 80 else first[:77] + "..."))
        print("%d task(s) in %s" % (len(tasks), suite.tasks_dir))
        return 0

    if args.check:
        return cmd_bench_check(args, suite, tasks)
    if args.answer is not None:
        print("--answer goes with --check.", file=sys.stderr)
        return 2
    if args.budget is not None and not 0 < args.budget < float("inf"):
        print("--budget must be more than 0.", file=sys.stderr)
        return 2
    mode = "replay" if args.replay else "record" if args.record else "solutions" if args.solutions else "live"
    profiles = [ProfileRef.parse(p) for p in args.profile or ()]
    if mode in ("live", "record"):
        settings = _settings(args)
        if not profiles:
            active = settings.active()
            if active is None:
                print("No model profile is configured; see 'openfillet profiles'.", file=sys.stderr)
                return 2
            profiles = [ProfileRef(label=active.name, ref=active.name)]
        for ref in profiles:
            profile = settings.get_profile(ref.ref)
            if profile is None:
                print("unknown profile %r; see 'openfillet profiles'" % ref.ref, file=sys.stderr)
                return 2
            from .cli_consent import require, worker_environment

            refused = require([profile], args.allow_remote)
            if refused is not None:
                return refused
            worker_environment(os.environ)  # isolated runs inherit --allow-remote
            if profile.needs_key and not profile.has_key:
                print("The profile %r has no API key%s." % (profile.name, " (set %s)" % profile.api_key_env
                                                             if profile.api_key_env else ""), file=sys.stderr)
                return 2
    if len({p.slug for p in profiles}) < len(profiles):
        print("Two profiles would share a results folder; give them different names.", file=sys.stderr)
        return 2
    if args.replay and not os.path.isdir(args.replay):
        print("No cassette folder at %s" % args.replay, file=sys.stderr)
        return 2
    elsewhere = without_freecad(args)
    if elsewhere is not None:
        return elsewhere

    options = BenchOptions(
        out_dir=args.out, repeat=max(1, args.repeat), timeout=args.timeout, max_steps=args.max_steps,
        python=args.python, mode=mode, cassette_dir=args.replay or args.record, isolate=not args.in_process,
        jobs=max(1, args.jobs), config=args.config, budget=args.budget,
    )
    try:
        results = run_bench(suite, tasks, profiles, options)
    except ValueError as exc:
        print("Cannot start: %s" % exc, file=sys.stderr)
        return 2
    if results.get("interrupted"):
        return 130
    overall = results["summary"]["overall"]
    rate = overall["pass_rate"]
    print("Pass rate %s (%d of %d runs). Report: %s" % (
        "-" if rate is None else "%d%%" % round(rate * 100), overall["passed"], overall["runs"],
        os.path.join(os.path.abspath(args.out), "report.md")))
    if args.min_pass_rate is not None and (rate is None or rate < args.min_pass_rate):
        print("Pass rate is below %g." % args.min_pass_rate, file=sys.stderr)
        return 1
    return 0


def cmd_mcp(args) -> int:
    """MCP server over stdio. stdout carries only protocol messages: everything else goes to stderr."""
    from .mcp.server import claim_stdout

    instream = sys.stdin.buffer
    if args.connect is not None:
        out = claim_stdout()
        local = [flag for flag, value in (("--open", args.open), ("--save", args.save), ("--root", args.root),
                                          ("--allow-python", args.allow_python), ("--disable", args.disable),
                                          ("--groups", args.groups is not None))
                 if value]
        if local:
            print("%s cannot be combined with --connect: the running FreeCAD decides those (OpenFillet > MCP "
                  "server)." % ", ".join(local), file=sys.stderr)
            return 2
        from .mcp.connect import relay

        return relay(instream, out, args.connect or None)

    root = None
    if args.root:
        root = os.path.abspath(os.path.expanduser(args.root))
        if not os.path.isdir(root):
            print("--root: %s is not a folder" % root, file=sys.stderr)
            return 2
    here = _freecad_importable(quiet_stdout=True)  # FreeCAD prints while it is imported
    if here:
        out = claim_stdout()  # before FreeCAD prints anything more: stdout carries only protocol
    from .tools import build_registry

    disabled = args.disable or []
    unknown = sorted(set(disabled) - set(build_registry().names()))
    if unknown:
        print("--disable: unknown tool(s) %s; see 'openfillet tools'" % ", ".join(unknown), file=sys.stderr)
        return 2
    if args.groups is not None:
        from .agent.toolsets import GROUPS, left_out

        groups = [g.strip().lower() for g in args.groups.split(",") if g.strip()]
        unknown = sorted(set(groups) - set(GROUPS) - {"core"})
        if unknown:
            print("--groups: unknown group(s) %s; the groups are core, %s" % (", ".join(unknown), ", ".join(GROUPS)),
                  file=sys.stderr)
            return 2
        disabled = disabled + left_out(g for g in groups if g != "core")
    if not here:  # run again inside FreeCAD, with this process's stdin and stdout
        return _run_elsewhere(args)
    from .mcp.server import run_headless
    return run_headless(
        instream,
        out,
        open_path=os.path.abspath(args.open) if args.open else None,
        save_path=os.path.abspath(args.save) if args.save else None,
        root=root,
        allow_python=args.allow_python,
        disabled=disabled,
        custom_instructions=_settings(args).custom_instructions,
    )


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="openfillet",
        description="OpenFillet: an AI copilot for CAD with FreeCAD as its engine. Without a command it starts "
                    "the desktop app (the same as 'openfillet app').")
    ap.add_argument("--version", action="version", version="%(prog)s " + __version__)
    ap.add_argument("--config", help="settings file (default: %s)" % "per-user config.json")
    sub = ap.add_subparsers(dest="command")

    from .desktop.launcher import add_arguments as add_app_arguments

    app = sub.add_parser("app", help="the desktop app: its own window, FreeCAD as the engine in the background",
                         description="Start OpenFillet as a desktop app. It finds FreeCAD on this computer, runs it "
                                     "in the background as the CAD engine and shows the app in its own window.")
    add_app_arguments(app)
    app.set_defaults(func=cmd_app)

    from .desktop.install_freecad import add_arguments as add_install_arguments

    install = sub.add_parser("install-freecad", help="download FreeCAD's official release and install it for "
                                                     "this user (no administrator rights needed)",
                             description="Download FreeCAD's latest official release for this computer from "
                                         "FreeCAD's GitHub releases, check it, and install it for this user where "
                                         "the desktop app finds it: the AppImage on Linux, FreeCAD.app in "
                                         "~/Applications on macOS, a per-user install on Windows.")
    add_install_arguments(install)
    install.set_defaults(func=cmd_install_freecad)

    chat = sub.add_parser("chat", help="chat with the copilot (needs FreeCAD)")
    chat.add_argument("--profile", help="profile name or id")
    chat.add_argument("--model", help="override the profile's model")
    chat.add_argument("--prompt", help="run a single request and exit")
    chat.add_argument("--open", help="FreeCAD document to open first")
    chat.add_argument("--save", help="save the document here at the end")
    chat.add_argument("--resume", help="continue a conversation saved with /export x.json")
    chat.add_argument("--image", action="append", metavar="FILE",
                      help="attach an image (PNG, JPEG, WebP, GIF) or PDF drawing to the first request (repeatable)")
    chat.add_argument("--yes", action="store_true", help="auto-approve run_python")
    chat.add_argument("--max-steps", type=int, metavar="N", help="model calls allowed per request (default: settings)")
    chat.add_argument("--budget", type=float, metavar="USD",
                      help="estimated cost allowed per request in US dollars (default: settings; 0 = no limit)")
    chat.add_argument("-v", "--verbose", action="store_true")
    add_freecad_argument(chat)
    chat.set_defaults(func=cmd_chat)
    from .cli_consent import add_allow_flag
    from .cli_consent import add_parser as add_consent_parser

    add_allow_flag(chat)

    serve = sub.add_parser("serve", help="run the web app: projects, CAD uploads and downloads (needs FreeCAD)")
    serve.add_argument("--host", default="127.0.0.1", help="address to listen on (default: 127.0.0.1)")
    serve.add_argument("--port", type=int, default=8765, help="port (default: 8765)")
    serve.add_argument("--data", help="folder for projects (default: per-user data folder, or $OPENFILLET_DATA)")
    serve.add_argument("--open", action="store_true", help="open the app in a web browser")
    serve.add_argument("--allow-host", action="append", metavar="NAME",
                       help="extra host name the app may be reached by (repeatable)")
    serve.add_argument("--max-upload-mb", type=int, default=512, help="largest accepted upload (default: 512)")
    serve.add_argument("--managed", action="store_true",
                       help="run as the desktop app's engine: stop when standard input closes, when the page "
                            "chooses Quit or when its last window is closed (set by 'openfillet app')")
    add_freecad_argument(serve)
    serve.set_defaults(func=cmd_serve)

    bench = sub.add_parser("bench", help="benchmark model profiles on CAD tasks with geometric checks (needs FreeCAD)")
    bench.add_argument("--profile", action="append", metavar="NAME[=MODEL]",
                       help="profile to benchmark, optionally with another model (repeatable; default: the active one)")
    bench.add_argument("--tasks", help="tasks folder or task file (default: the built-in suite)")
    bench.add_argument("--task", action="append", metavar="ID", help="only these tasks; wildcards allowed (repeatable)")
    bench.add_argument("--category", action="append", help="only tasks in this category (repeatable)")
    bench.add_argument("--tier", action="append", metavar="TIER",
                       help="only tasks in this tier: basic or advanced (repeatable)")
    bench.add_argument("--repeat", type=int, default=1, help="runs per task and profile (default: 1)")
    bench.add_argument("--out", default="bench-results", help="results folder (default: bench-results)")
    bench.add_argument("--timeout", type=float, help="seconds per run (default: the task's, else 600)")
    bench.add_argument("--max-steps", type=int, help="model calls per turn (default: the task's, else 40)")
    bench.add_argument("--budget", type=float, metavar="USD",
                       help="stop when the runs have cost this much in total, estimated from the model's prices; only "
                            "the model call under way can go past it, one per parallel run (default: no limit)")
    bench.add_argument("--python", choices=("allow", "deny", "off"), default="allow",
                       help="run_python: auto-approve (default), decline every call, or don't offer the tool")
    mode = bench.add_mutually_exclusive_group()
    mode.add_argument("--record", metavar="DIR", help="also store every provider exchange as a cassette in DIR")
    mode.add_argument("--replay", metavar="DIR", help="replay the cassettes in DIR instead of calling a model (no keys)")
    mode.add_argument("--solutions", action="store_true", help="run the reference solutions instead of a model")
    mode.add_argument("--check", metavar="FILE",
                      help="check a FreeCAD document you made (.FCStd) against the checks of the one task named "
                           "with --task, instead of running a model; the file is not changed")
    bench.add_argument("--answer", metavar="TEXT",
                       help="with --check: the copilot's final answer, for tasks that check a number in it")
    bench.add_argument("--jobs", type=int, default=1, help="runs in parallel (default: 1)")
    bench.add_argument("--in-process", action="store_true",
                       help="run everything in this process (no crash isolation, time limit between steps only)")
    bench.add_argument("--min-pass-rate", type=float, metavar="RATE",
                       help="exit with status 1 if the overall pass rate (0 to 1) is lower")
    bench.add_argument("--list", action="store_true", help="validate and list the tasks, then exit")
    add_allow_flag(bench)
    table = bench.add_argument_group("publishing results (no FreeCAD needed)")
    table.add_argument("--table", nargs="+", metavar="RESULTS",
                       help="print a Markdown pass-rate table by model from these results folders, then exit")
    table.add_argument("--by", choices=("tier", "category", "difficulty"), default="tier",
                       help="split the table's rows by tier (default), category or difficulty")
    table.add_argument("--table-out", metavar="FILE", help="write the table to FILE instead of printing it")
    table.add_argument("--update", metavar="FILE",
                       help="replace the table between the bench-results markers in FILE (e.g. docs/results.md)")
    cgb = bench.add_argument_group("CADGenBench (see docs/cadgenbench.md)")
    cgb.add_argument("--cadgenbench", metavar="DATA_DIR",
                     help="run the CADGenBench samples in DATA_DIR (a download of HuggingAI4Engineering/"
                          "cadgenbench-data) and package one output.step per sample for submission; --task "
                          "selects samples, --category generation/editing")
    cgb.add_argument("--submitter", help="submitter_name in the submission's meta.json")
    cgb.add_argument("--submission-name", help="submission_name in meta.json (default: the profile's model)")
    cgb.add_argument("--agent-url", help="agent_url in meta.json (default: this project's repository)")
    cgb.add_argument("--agree-to-publish", action="store_true",
                     help="set agree_to_publish in meta.json (the leaderboard rejects the zip without it; "
                          "nothing is uploaded either way)")
    add_freecad_argument(bench)
    bench.set_defaults(func=cmd_bench)

    mcp = sub.add_parser("mcp", help="MCP server over stdio for Claude Desktop, Claude Code, Cursor, ... (needs FreeCAD)",
                         description="Serve the CAD tools to an MCP client over stdio. FreeCAD runs headless in "
                                     "this process, unless --connect relays to a running FreeCAD GUI.")
    mcp.add_argument("--open", metavar="FILE", help="FreeCAD document to open first")
    mcp.add_argument("--save", metavar="FILE", help="save the document here when the client disconnects")
    mcp.add_argument("--root", metavar="DIR",
                     help="keep the file tools (imports, exports, drawings) and manage_document inside this folder")
    mcp.add_argument("--allow-python", action="store_true",
                     help="offer run_python (it runs code in FreeCAD; the client's approval is the only check)")
    mcp.add_argument("--disable", action="append", metavar="TOOL", help="do not offer this tool (repeatable)")
    mcp.add_argument("--groups", metavar="GROUP,...",
                     help="offer only the modelling tools and these groups, such as cam,recognition (core: the modelling "
                          "tools alone); a wrong name lists the groups")
    mcp.add_argument("--connect", nargs="?", const="", metavar="FILE",
                     help="relay to the MCP server of a running FreeCAD (start it there: OpenFillet > MCP server). "
                          "FILE is the connection file; by default the newest one in FreeCAD's user data folders")
    add_freecad_argument(mcp)
    mcp.set_defaults(func=cmd_mcp)

    explode = sub.add_parser(
        "explode", help="show an assembly exploded, or its parts on a board (needs FreeCAD)",
        description="Open a FreeCAD document and show its assembly exploded (the default), with its parts "
                    "separated on a board (--board), or assembled again (--assemble). The assembly and its "
                    "joints do not change: a copy is shown instead of it. Keep the result with --save "
                    "and/or --image.")
    explode.add_argument("file", metavar="FILE.FCStd", help="the FreeCAD document with the assembly")
    how = explode.add_mutually_exclusive_group()
    how.add_argument("--board", action="store_true", help="lay the parts out on a board, each on its own")
    how.add_argument("--assemble", action="store_true",
                     help="remove the exploded view and the board, and show the assembly again")
    explode.add_argument("--assembly", metavar="NAME", help="which assembly (default: the document's only one)")
    explode.add_argument("--spacing", type=float, metavar="X",
                         help="scale of the gaps between the parts (default: 1, or what the view in the file has)")
    explode.add_argument("--no-plate", action="store_true", help="with --board: no plate under the parts")
    explode.add_argument("--save", metavar="FILE.FCStd", help="save the document here (may be the same file)")
    explode.add_argument("--image", metavar="FILE.png", help="write a picture of the result")
    explode.add_argument("--view", default="iso", choices=("iso", "top", "front", "right", "back", "left", "bottom"),
                         help="the picture's camera direction (default: iso)")
    explode.add_argument("--json", action="store_true", help="print the result as JSON")
    add_freecad_argument(explode)
    explode.set_defaults(func=cmd_explode)

    project = sub.add_parser("project", help="list, export and import the app's projects (.ofproj files)",
                             description="List the desktop app's projects, export one as an .ofproj file (its "
                                         "model, files, conversations and version history), or import an .ofproj "
                                         "file as a new project. Needs no FreeCAD.")
    project_sub = project.add_subparsers(dest="action", metavar="ACTION")
    project_sub.required = True
    p_list = project_sub.add_parser("list", help="list the projects, the most recently changed first")
    p_export = project_sub.add_parser("export", help="write a project to an .ofproj file")
    p_export.add_argument("project", help="the project's name or id (or the start of its id)")
    p_export.add_argument("output", nargs="?",
                          help="the file or folder to write (default: the project's name.ofproj, here)")
    p_export.add_argument("--no-history", action="store_true",
                          help="leave out the earlier versions of the model (a smaller file)")
    p_import = project_sub.add_parser("import", help="add an .ofproj file as a new project")
    p_import.add_argument("file", help="the .ofproj file")
    p_import.add_argument("--name", help="a name for the new project (default: the archived project's)")
    data_help = "the projects folder (default: the desktop app's, or $OPENFILLET_DATA)"
    project.add_argument("--data", help=data_help)
    for p in (p_list, p_export, p_import):  # also after the action; SUPPRESS keeps the value given before it
        p.add_argument("--data", default=argparse.SUPPRESS, help=data_help)
    project.set_defaults(func=cmd_project)

    for name, func, help_text in (
        ("profiles", cmd_profiles, "list provider profiles"),
        ("tools", cmd_tools, "list the CAD tools"),
        ("config-path", cmd_config_path, "print the settings file location"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(func=func)
    models = sub.add_parser("models", help="list models available to a profile")
    models.add_argument("--profile")
    add_allow_flag(models)
    models.set_defaults(func=cmd_models, model=None)
    add_consent_parser(sub)

    from .installation import add_arguments as add_uninstall_arguments

    uninstall = sub.add_parser("uninstall", help="remove OpenFillet from this computer (asks before deleting projects)",
                               description="Remove OpenFillet, however it was installed: the program, its launchers, "
                                           "menu entries and PATH entry, and its entries in AI apps. Your projects, "
                                           "settings and API keys, and a FreeCAD that OpenFillet installed, are kept "
                                           "unless you say otherwise.")
    add_uninstall_arguments(uninstall)
    uninstall.set_defaults(func=cmd_uninstall)

    from .mcp.clients import add_arguments as add_setup_arguments

    setup = sub.add_parser("mcp-setup", help="add OpenFillet's tools to AI apps: Claude Desktop, Claude Code, "
                                             "Cursor, VS Code, ...",
                           description="Add OpenFillet's MCP server to the AI apps on this computer, or take it out "
                                       "again. Without options it lists the apps it knows and whether they have it.")
    add_setup_arguments(setup)
    setup.set_defaults(func=cmd_mcp_setup)

    record = sub.add_parser("record-install", help="(used by the installers) note what they set up, for 'openfillet "
                                                   "uninstall'")
    record.add_argument("--method", required=True, choices=["pipx", "uv", "venv", "files"])
    record.add_argument("--installer", required=True)
    record.add_argument("--app-home")
    record.add_argument("--bin-dir")
    record.add_argument("--launcher", action="append", help="a launcher the installer wrote (repeatable)")
    record.add_argument("--shortcut", action="append", help="a shortcut the installer made (repeatable)")
    record.add_argument("--user-path", help="Windows: the folder the installer added to the user's PATH")
    record.add_argument("--menu", action="store_true", help="Linux: add OpenFillet to the application menu")
    record.add_argument("--windows-apps", action="store_true", help="Windows: list OpenFillet under Settings > Apps")
    record.add_argument("--app-command", help="the program that starts the desktop app")
    record.add_argument("--cli", help="Windows: the openfillet command that Settings > Apps runs to uninstall")
    record.add_argument("--freecad", choices=["brew", "winget"], help="FreeCAD was installed this way")
    record.set_defaults(func=cmd_record_install)
    # Global options also work after the command ("openfillet bench --config x.json"). SUPPRESS keeps a
    # command that doesn't repeat them from overwriting the value given before it.
    for p in sub.choices.values():
        p.add_argument("--config", default=argparse.SUPPRESS, help="settings file (default: per-user config.json)")
    return ap


def split_command_line(text: str, windows: Optional[bool] = None) -> List[str]:
    """Split ``text`` (e.g. ``$OPENFILLET_ARGS``) into arguments the way this system's programs do.

    On Linux and macOS that is shell quoting (:func:`shlex.split`). On Windows it is the rule of
    the C runtime and ``CommandLineToArgvW``, the inverse of :func:`subprocess.list2cmdline`:
    backslashes are literal unless they come before a double quote, so ``C:\\Users\\me\\cad``
    stays intact; arguments with spaces go in double quotes; single quotes are ordinary characters.
    """
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return shlex.split(text)
    args: List[str] = []
    buf: List[str] = []
    in_arg = in_quotes = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            j = i
            while j < n and text[j] == "\\":
                j += 1
            count = j - i
            if j < n and text[j] == '"':
                # 2n backslashes and a quote: n backslashes, and the quote opens or closes;
                # 2n+1 backslashes and a quote: n backslashes and a literal quote
                buf.append("\\" * (count // 2))
                if count % 2:
                    buf.append('"')
                    j += 1
            else:
                buf.append("\\" * count)
            in_arg = True
            i = j
        elif c == '"':
            in_arg = True
            if in_quotes and text[i + 1:i + 2] == '"':  # "" inside quotes: a literal quote
                buf.append('"')
                i += 2
                continue
            in_quotes = not in_quotes
            i += 1
        elif c in " \t\r\n" and not in_quotes:
            if in_arg:
                args.append("".join(buf))
                buf, in_arg = [], False
            i += 1
        else:
            buf.append(c)
            in_arg = True
            i += 1
    if in_arg:
        args.append("".join(buf))
    return args


def join_command_line(args: List[str], windows: Optional[bool] = None) -> str:
    """The inverse of :func:`split_command_line`: one string that splits back into ``args``.
    :func:`shlex.quote` on Linux and macOS, :func:`subprocess.list2cmdline` on Windows."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        import subprocess

        return subprocess.list2cmdline([str(a) for a in args])
    return " ".join(shlex.quote(str(a)) for a in args)


def main(argv: Optional[List[str]] = None) -> int:
    if argv is None:
        env = os.environ.get("OPENFILLET_ARGS")
        argv = split_command_line(env) if env else sys.argv[1:]
    utf8_output()
    parser = build_parser()
    argv = _default_to_app(list(argv))
    args = parser.parse_args(argv)
    args.argv = argv  # for running the command again inside FreeCAD (without_freecad)
    if "FreeCAD" not in sys.modules:  # not inside FreeCAD (as the add-on or freecadcmd -c are)
        apply_standalone_defaults(args)
    return int(args.func(args) or 0)


_COMMANDS = ("app", "chat", "serve", "bench", "mcp", "profiles", "tools", "config-path", "models", "consent",
             "install-freecad", "explode", "project", "uninstall", "mcp-setup", "record-install")


def _default_to_app(argv: List[str]) -> List[str]:
    """Without a command, the command line starts the desktop app: put ``app`` where a command would be."""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help", "--version") or arg in _COMMANDS:
            return argv
        if arg == "--config":
            i += 2
        elif arg.startswith("--config="):
            i += 1
        else:
            break
    return argv[:i] + ["app"] + argv[i:]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
