"""CADGenBench adapter: run its public samples through the copilot and package a submission.

CADGenBench (Hugging Face and Mecado; https://github.com/huggingface/cadgenbench) scores AI-made
mechanical parts against private ground truth on a leaderboard Space. Its public inputs
(``HuggingAI4Engineering/cadgenbench-data``) are one folder per sample::

    <sample>/description.yaml   description, task_type (generation | editing), input_files, input_type
    <sample>/input.png          generation: the engineering drawing (input2.png, ... for more sheets)
    <sample>/input.step         editing: the part to change (plus input.mesh.npz and renders/)

A submission is a zip with a ``meta.json`` (submitter_name, submission_name, agent_url, notes,
agree_to_publish) and one folder per sample holding ``output.step``; a folder without it scores 0.

Here every sample becomes an ordinary benchmark task in a generated suite (``<out>/suite``): the
drawing goes with the first turn as an image, an editing sample's ``input.step`` is imported first,
and after the run the harness exports the visible solids as ``output.step`` (task key ``export``).
The local checks are only the validity gate (one or more valid solids, a readable STEP); the score
itself comes from the leaderboard. Nothing is uploaded: the zip is left for the owner to submit.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import sys
import zipfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .tasks import IMAGE_TYPES, Suite, load_suite

DATA_REPO = "HuggingAI4Engineering/cadgenbench-data"
LEADERBOARD = "https://huggingface.co/spaces/HuggingAI4Engineering/CADGenBench"
AGENT_URL = "https://github.com/Amir-Parsian/openfillet"
CANDIDATE = "output.step"
TIER = "cadgenbench"
STEP_TYPES = (".step", ".stp")
SAMPLES = 81  # in the public inputs, read January 2027; the leaderboard wants a folder for each
DEFAULT_TIMEOUT = 900.0
DEFAULT_MAX_STEPS = 60

GENERATION_NOTE = """\
The attached image is the engineering drawing of the part (CADGenBench sample {name}). Build the \
part as one solid, as accurately as the drawing allows, in millimetres (convert if the drawing uses \
inches). Unless the drawing fixes a position, centre the part's bounding box on the origin with its \
longest extent along X, the next along Y and the shortest along Z. Check your work against the \
drawing (dimensions, holes, features) before you finish. When you finish, every visible solid in \
the document is exported as output.step, so hide or delete construction geometry."""

EDITING_NOTE = """\
The part to edit (CADGenBench sample {name}, its input.step) is already imported into the active \
document. Apply the requested change and keep the part where it is, as one solid. When you finish, \
every visible solid in the document is exported as output.step: make sure only the edited part is \
visible."""


class CADGenBenchError(ValueError):
    """The data folder is missing or a sample cannot be read."""


@dataclass
class Sample:
    name: str
    task_type: str
    description: str
    dir: str
    input_files: List[str] = field(default_factory=list)
    input_type: str = ""

    @property
    def images(self) -> List[str]:
        return [f for f in self.input_files if os.path.splitext(f)[1].lower() in IMAGE_TYPES]

    @property
    def step(self) -> Optional[str]:
        return next((f for f in self.input_files if os.path.splitext(f)[1].lower() in STEP_TYPES), None)


# ----------------------------------------------------------------------
# description.yaml (the small YAML subset the samples use; no PyYAML)
# ----------------------------------------------------------------------

_KEY = re.compile(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$")


def _scalar(text: str) -> Any:
    s = text.strip()
    if " #" in s and not s.startswith(("'", '"')):
        s = s.split(" #", 1)[0].rstrip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        inner = s[1:-1]
        return inner.replace("''", "'") if s[0] == "'" else inner.replace('\\"', '"').replace("\\\\", "\\")
    if s.startswith("[") and s.endswith("]"):
        return [_scalar(x) for x in s[1:-1].split(",") if x.strip()]
    low = s.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "~", ""):
        return None
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        return s


def _block(lines: List[str], style: str) -> str:
    indents = [len(x) - len(x.lstrip()) for x in lines if x.strip()]
    cut = min(indents) if indents else 0
    body = [x[cut:] if x.strip() else "" for x in lines]
    while body and not body[-1]:
        body.pop()
    if style.startswith("|"):
        return "\n".join(body) + "\n"
    out, para = [], []  # folded: lines join with spaces, blank lines are paragraph breaks
    for line in body:
        if line:
            para.append(line.strip())
        else:
            out.append(" ".join(para))
            para = []
    out.append(" ".join(para))
    return "\n".join(out).strip() + "\n"


def parse_simple_yaml(text: str) -> Dict[str, Any]:
    """Top-level ``key: value`` pairs, ``>``/``|`` blocks and ``- item`` lists (what description.yaml uses)."""
    lines = text.replace("\r\n", "\n").split("\n")
    out: Dict[str, Any] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#") or line[:1] in (" ", "\t"):
            i += 1
            continue
        m = _KEY.match(line)
        if not m:
            raise CADGenBenchError("cannot read line %d: %r" % (i + 1, line))
        key, rest = m.group(1), m.group(2).strip()
        i += 1
        nested = []
        while i < len(lines) and (not lines[i].strip() or lines[i][:1] in (" ", "\t", "-")):
            nested.append(lines[i])
            i += 1
        if rest[:1] in (">", "|"):
            out[key] = _block(nested, rest)
        elif rest:
            out[key] = _scalar(rest)
        elif any(x.strip().startswith("- ") or x.strip() == "-" for x in nested):
            out[key] = [_scalar(x.strip()[1:]) for x in nested if x.strip().startswith("-")]
        else:
            out[key] = None
    return out


# ----------------------------------------------------------------------
# samples -> a benchmark suite
# ----------------------------------------------------------------------

def load_samples(data_dir: str) -> List[Sample]:
    """Every ``<sample>/description.yaml`` under ``data_dir``, sorted by name."""
    if not os.path.isdir(data_dir):
        raise CADGenBenchError("no CADGenBench data at %s (download %s first; see docs/cadgenbench.md)"
                               % (data_dir, DATA_REPO))
    samples, errors = [], []
    for name in sorted(os.listdir(data_dir)):
        path = os.path.join(data_dir, name, "description.yaml")
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = parse_simple_yaml(fh.read())
        except (OSError, UnicodeDecodeError, CADGenBenchError) as exc:
            errors.append("%s: %s" % (name, exc))
            continue
        description = str(data.get("description") or "").strip()
        edit = os.path.join(data_dir, name, "edit_description.txt")
        if not description and os.path.isfile(edit):
            with open(edit, "r", encoding="utf-8") as fh:
                description = fh.read().strip()
        files = data.get("input_files") or []
        files = [files] if isinstance(files, str) else [str(f) for f in files]
        missing = [f for f in files if not os.path.isfile(os.path.join(data_dir, name, f))]
        if not description:
            errors.append("%s: no description" % name)
        elif missing:
            errors.append("%s: missing input file(s) %s (download the LFS files too)" % (name, ", ".join(missing)))
        else:
            samples.append(Sample(name=name, task_type=str(data.get("task_type") or "generation"),
                                  description=description, dir=os.path.join(data_dir, name), input_files=files,
                                  input_type=str(data.get("input_type") or "")))
    if errors:
        raise CADGenBenchError("\n".join(errors))
    if not samples:
        raise CADGenBenchError("no samples (<id>/description.yaml) in %s" % data_dir)
    return samples


def task_id(name: str) -> str:
    tid = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")
    return tid if tid and tid[0].isalnum() else "s" + tid


def sample_prompt(sample: Sample) -> str:
    note = EDITING_NOTE if sample.task_type == "editing" else GENERATION_NOTE
    return "%s\n\n%s" % (sample.description.strip(), note.format(name=sample.name))


def sample_task(sample: Sample) -> Dict[str, Any]:
    """The benchmark task for one sample (its fixtures are named ``<id>-<file>``)."""
    tid = task_id(sample.name)
    return {
        "id": tid,
        "category": sample.task_type,
        "tier": TIER,
        "description": "CADGenBench sample %s (%s)" % (sample.name, sample.input_type or sample.task_type),
        "start": "%s-%s" % (tid, sample.step) if sample.step else None,
        "images": ["%s-%s" % (tid, f) for f in sample.images],
        "turns": [sample_prompt(sample)],
        "export": CANDIDATE,
        "timeout": DEFAULT_TIMEOUT,
        "max_steps": DEFAULT_MAX_STEPS,
        "checks": [
            {"type": "solids", "min": 1, "label": "at least one solid"},
            {"type": "valid", "label": "valid closed solid (CADGenBench validity gate, approximated)"},
            {"type": "file_exported", "path": CANDIDATE, "label": "output.step written and readable",
             "checks": [{"type": "solids", "min": 1}, {"type": "valid"}]},
        ],
    }


def prepare_suite(samples: Sequence[Sample], root: str) -> Suite:
    """Write a benchmark suite for ``samples`` to ``root`` (tasks/ and fixtures/) and load it."""
    tasks_dir, fixtures = os.path.join(root, "tasks"), os.path.join(root, "fixtures")
    for d in (tasks_dir, fixtures):
        if os.path.isdir(d):
            shutil.rmtree(d)
        os.makedirs(d)
    names = {}
    for s in samples:
        task = sample_task(s)
        if task["id"] in names:
            raise CADGenBenchError("samples %s and %s map to the same task id" % (names[task["id"]], s.name))
        names[task["id"]] = s.name
        for f in s.images + ([s.step] if s.step else []):
            shutil.copyfile(os.path.join(s.dir, f), os.path.join(fixtures, "%s-%s" % (task["id"], f)))
        with open(os.path.join(tasks_dir, task["id"] + ".json"), "w", encoding="utf-8") as fh:
            json.dump(task, fh, indent=1)
    with open(os.path.join(root, "samples.json"), "w", encoding="utf-8") as fh:
        json.dump(names, fh, indent=1)
    return load_suite(tasks_dir)


# ----------------------------------------------------------------------
# results -> submission
# ----------------------------------------------------------------------

def submission_meta(submitter: Optional[str] = None, name: Optional[str] = None, agent_url: Optional[str] = None,
                    notes: Optional[str] = None, agree: bool = False) -> Dict[str, Any]:
    """``meta.json`` as the leaderboard expects it (``agree_to_publish`` stays false unless asked)."""
    try:
        user = submitter or getpass.getuser()
    except Exception:  # pragma: no cover - no user name on this system
        user = submitter or ""
    return {"submitter_name": user, "submission_name": name or "OpenFillet", "agent_url": agent_url or AGENT_URL,
            "notes": " ".join((notes or "").split())[:500] or None, "agree_to_publish": bool(agree)}


def package(results: Dict[str, Any], out_dir: str, samples: Sequence[Sample], meta: Dict[str, Any],
            profile: Optional[str] = None) -> Dict[str, Any]:
    """Collect one ``output.step`` per sample (repeat 1) for ``profile`` into ``<out>/cadgenbench/<profile>/``
    plus ``meta.json``, ``runs.json`` (local metadata per sample) and a zip next to it. Returns a summary."""
    from .runner import slugify

    labels = [p["label"] for p in results.get("profiles") or []] or sorted({r["profile"] for r in results["runs"]})
    label = profile or labels[0]
    runs = {r["task"]: r for r in results.get("runs") or [] if r and r.get("profile") == label and r.get("repeat", 1) == 1}
    folder = os.path.join(out_dir, "cadgenbench", slugify(label))
    if os.path.isdir(folder):
        shutil.rmtree(folder)
    os.makedirs(folder)
    model = next((p.get("model") for p in results.get("profiles") or [] if p.get("label") == label), None)
    meta = dict(meta)
    if meta.get("submission_name") in (None, "", "OpenFillet"):
        meta["submission_name"] = "OpenFillet (%s)" % (model or label)
    per_sample: Dict[str, Any] = {}
    with_candidate = 0
    for s in samples:
        run = runs.get(task_id(s.name))
        target = os.path.join(folder, s.name)
        os.makedirs(target)
        info: Dict[str, Any] = {"task_type": s.task_type, "status": "missing"}
        if run is not None:
            src = os.path.join(out_dir, run.get("dir") or "", "files", CANDIDATE)
            info.update({"run_status": run.get("status"), "locally_valid": bool(run.get("passed")),
                         "steps": run.get("steps"), "tool_calls": run.get("tool_calls"), "tokens": run.get("tokens"),
                         "cost": run.get("cost"), "seconds": run.get("seconds"), "model": run.get("model"),
                         "run_dir": run.get("dir")})
            if os.path.isfile(src) and os.path.getsize(src) > 0:
                shutil.copyfile(src, os.path.join(target, CANDIDATE))
                info["status"] = "candidate"
                with_candidate += 1
            elif run.get("export_error"):
                info["export_error"] = run["export_error"]
        per_sample[s.name] = info
    with open(os.path.join(folder, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)
        fh.write("\n")
    summary = {
        "profile": label, "model": model, "samples": len(samples), "with_candidate": with_candidate,
        "locally_valid": sum(1 for v in per_sample.values() if v.get("locally_valid")),
        "by_task_type": {}, "openfillet": results.get("openfillet"), "freecad": results.get("freecad"),
        "started": results.get("started"), "leaderboard": LEADERBOARD, "per_sample": per_sample,
    }
    for v in per_sample.values():
        b = summary["by_task_type"].setdefault(v["task_type"], {"samples": 0, "with_candidate": 0, "locally_valid": 0})
        b["samples"] += 1
        b["with_candidate"] += v["status"] == "candidate"
        b["locally_valid"] += bool(v.get("locally_valid"))
    with open(os.path.join(out_dir, "cadgenbench", "%s.runs.json" % slugify(label)), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    zip_path = folder + ".zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(os.path.join(folder, "meta.json"), "meta.json")
        for s in samples:
            zf.writestr("%s/" % s.name, "")
            cand = os.path.join(folder, s.name, CANDIDATE)
            if os.path.isfile(cand):
                zf.write(cand, "%s/%s" % (s.name, CANDIDATE))
    summary["folder"], summary["zip"] = folder, zip_path
    return summary


def submission_problems(path: str, names: Sequence[str]) -> List[str]:
    """What the leaderboard would reject in the zip at ``path``: its checks as read in January 2027 (the
    Space's ``submit.py``), without the geometry. ``names`` are all the samples of the dataset."""
    try:
        with zipfile.ZipFile(path) as zf:
            entries = zf.namelist()
            meta = json.loads(zf.read("meta.json").decode("utf-8")) if "meta.json" in entries else None
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        return ["the zip cannot be read: %s" % exc]
    if not isinstance(meta, dict):
        return ["there is no meta.json at the top of the zip"]
    out = []
    for key in ("submitter_name", "submission_name"):
        if not isinstance(meta.get(key), str) or not meta[key].strip():
            out.append("%s is empty" % key)
    for key in ("agent_url", "notes"):
        if key not in meta or not (meta[key] is None or isinstance(meta[key], str)):
            out.append("%s must be a text or null" % key)
    if meta.get("agree_to_publish") is not True:
        out.append("agree_to_publish is not true (--agree-to-publish)")
    folders = {e.split("/", 1)[0] for e in entries if "/" in e}
    missing, extra = sorted(set(names) - folders), sorted(folders - set(names))
    if missing:
        out.append("%d sample(s) of the dataset have no folder (%s%s): only a run of all samples can be submitted"
                   % (len(missing), ", ".join(missing[:5]), ", ..." if len(missing) > 5 else ""))
    if extra:
        out.append("folders that are not samples: %s" % ", ".join(extra[:5]))
    if len(set(names)) < SAMPLES:
        out.append("the data folder has %d of the dataset's %d samples" % (len(set(names)), SAMPLES))
    return out


def package_all(args: Any, results: Dict[str, Any], out_dir: str, samples: Sequence[Sample],
                names: Sequence[str]) -> None:
    """A submission per profile in ``results``, and what still keeps the leaderboard from taking each."""
    meta = submission_meta(args.submitter, args.submission_name, args.agent_url, None, args.agree_to_publish)
    for label in [p["label"] for p in results.get("profiles") or []]:
        s = package(results, out_dir, samples, meta, label)
        print("%s: %d of %d samples have an output.step (%d locally valid). Submission: %s" % (
            label, s["with_candidate"], s["samples"], s["locally_valid"], s["zip"]))
        unfinished = [u for u in results.get("unfinished") or [] if u.get("profile") == label]
        if unfinished:
            print("%s: %d run(s) were not finished; their samples would score 0." % (label, len(unfinished)),
                  file=sys.stderr)
        problems = submission_problems(s["zip"], names)
        if problems:
            print("%s: the leaderboard would reject this zip:\n%s" % (label, "\n".join("  - " + p for p in problems)),
                  file=sys.stderr)
    print("Nothing was uploaded. To submit, upload the zip yourself on the Submit tab of %s; change its names or "
          "consent with --package-only, which runs no model." % LEADERBOARD, file=sys.stderr)


def cmd_cadgenbench(args: Any) -> int:
    """``openfillet bench --cadgenbench DATA_DIR ...``"""
    import fnmatch

    from ..cli import without_freecad
    from .launch import prepare
    from .report import load_results
    from .runner import BenchOptions, run_bench
    from .tasks import TaskError

    try:
        samples = load_samples(args.cadgenbench)
    except CADGenBenchError as exc:
        print("CADGenBench: %s" % exc, file=sys.stderr)
        return 2
    names = [s.name for s in samples]
    if args.task:
        samples = [s for s in samples if any(fnmatch.fnmatchcase(s.name, p) for p in args.task)]
    if args.category:
        samples = [s for s in samples if s.task_type in args.category]
    if not samples:
        print("No CADGenBench samples match the filters.", file=sys.stderr)
        return 2
    if args.list:
        for s in samples:
            print("%-8s %-10s %-18s %s" % (s.name, s.task_type, ", ".join(s.input_files), s.description[:60]))
        print("%d sample(s) in %s" % (len(samples), args.cadgenbench))
        return 0
    if args.solutions:
        print("CADGenBench has no reference solutions (its ground truth is private).", file=sys.stderr)
        return 2
    if args.estimate:
        from .estimate import cmd_estimate
        from .tasks import Task

        known = Task.__dataclass_fields__
        return cmd_estimate(args, [Task(**{k: v for k, v in sample_task(s).items() if k in known}) for s in samples])
    out_dir = os.path.abspath(args.out)
    if args.package_only:
        try:
            results = load_results(out_dir)
        except (OSError, ValueError) as exc:
            print("--package-only: no finished runs in %s: %s" % (out_dir, exc), file=sys.stderr)
            return 2
        package_all(args, results, out_dir, samples, names)
        return 0
    mode = "replay" if args.replay else "record" if args.record else "live"
    profiles = prepare(args, mode)
    if isinstance(profiles, int):
        return profiles
    try:
        suite = prepare_suite(samples, os.path.join(out_dir, "suite"))
    except (OSError, CADGenBenchError, TaskError) as exc:
        print("CADGenBench: %s" % exc, file=sys.stderr)
        return 2
    elsewhere = without_freecad(args)  # the checks above passed: run inside FreeCAD from here on
    if elsewhere is not None:
        return elsewhere
    options = BenchOptions(out_dir=out_dir, repeat=max(1, args.repeat), timeout=args.timeout, max_steps=args.max_steps,
                           python=args.python, mode=mode, cassette_dir=args.replay or args.record,
                           isolate=not args.in_process, jobs=max(1, args.jobs), config=args.config,
                           budget=args.budget)
    try:
        results = run_bench(suite, suite.tasks, profiles, options)
    except ValueError as exc:
        print("Cannot start: %s" % exc, file=sys.stderr)
        return 2
    package_all(args, results, out_dir, samples, names)
    if results.get("interrupted"):
        return 130
    return 1 if results.get("unfinished") and not results["runs"] else 0
