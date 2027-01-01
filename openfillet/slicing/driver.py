"""Slice a model file with an installed slicer: choose presets, write a self-contained configuration,
run the slicer's command line, and read what it made.

:func:`plan` does everything up to the command line (no program runs; unit-tested without a slicer),
:func:`execute` runs it with a timeout and a cancel check, and :func:`collect` finds the output files and
reads the slicer's estimates. The configuration files are always written by us, from the slicer's own
system profiles or from a configuration the user gave, without ``post_process`` (see
``profiles.sanitize``): slicing never runs any program other than the slicer itself, whatever the
configuration says. Arguments are passed as a list, never through a shell.
"""

from __future__ import annotations

import difflib
import glob
import json
import os
import signal
import subprocess
import sys
import threading
import time
import zipfile
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import gcode, printers, profiles, results
from .finder import Slicer, clean_env, user_profiles_dirs

SUPPORTS = ("auto", "none", "build_plate")
DEFAULT_TIMEOUT = 600.0
MAX_OUTPUT_CHARS = 20000


class SliceError(Exception):
    """Slicing could not be done; the message says why and what to change."""


@dataclass
class Job:
    model: str  # the 3MF (STL for CuraEngine) to slice, already oriented and placed
    work: str  # an empty folder for configuration and output files
    printer: Optional[str] = None
    config: Optional[str] = None  # a configuration file the user gave
    layer_height: Optional[float] = None
    infill: Optional[float] = None  # percent
    supports: Optional[str] = None  # auto | none | build_plate; None keeps the profile's
    walls: Optional[int] = None  # perimeter lines of every wall; None keeps the profile's
    brim: Optional[float] = None  # width in mm, 0 for none; None keeps the profile's
    material: Optional[str] = None
    nozzle: Optional[float] = None
    filament_price: Optional[float] = None  # per kg
    copies: int = 1
    text_gcode: bool = False  # plain text G-code even where the profile writes binary (to insert pauses)


@dataclass
class Plan:
    slicer: Slicer
    argv: List[str]
    work: str
    output_ext: str  # .gcode or .bgcode
    presets: Dict[str, str] = field(default_factory=dict)  # printer, print, filament: names used
    settings: Dict[str, Any] = field(default_factory=dict)  # layer height, infill, supports, walls, brim as sliced
    build_volume: Optional[List[float]] = None  # x, y, z of the printer, from its profile
    density: float = 1.24  # g/cm³ of the filament
    price: Optional[float] = None  # per kg
    diameter: float = printers.FILAMENT_DIAMETER
    filament_type: str = ""
    env: Dict[str, str] = field(default_factory=dict)
    gcode_3mf: bool = False  # also a .gcode.3mf (Bambu printers print those)
    notes: List[str] = field(default_factory=list)
    commands: Dict[str, str] = field(default_factory=dict)  # pause and color_change G-code of the printer


# ----------------------------------------------------------------------
# planning
# ----------------------------------------------------------------------

def plan(slicer: Slicer, job: Job) -> Plan:
    if slicer.kind == "prusa":
        return _plan_prusa(slicer, job)
    if slicer.kind == "orca":
        return _plan_orca(slicer, job)
    return _plan_cura(slicer, job)


def _check_layer_height(job: Job, lo: Optional[float], hi: Optional[float], printer: str) -> None:
    lh = job.layer_height
    if lh is None:
        return
    if hi and lh > hi + 1e-9:
        raise SliceError("a %g mm layer is thicker than %s allows (%g mm); use %g mm or less"
                         % (lh, printer, hi, hi))
    if lo and lh < lo - 1e-9:
        raise SliceError("a %g mm layer is thinner than %s allows (%g mm)" % (lh, printer, lo))


def _no_printer(names: List[str], wanted: Optional[str], slicer: Slicer) -> SliceError:
    if not wanted:
        return SliceError("say which printer to slice for ('printer', e.g. %s), or give a config file"
                          % ", ".join("'%s'" % n for n in printers.printer_names()[:6]))
    close = similar_names(wanted, names)
    hint = ("; profiles with similar names: %s" % "; ".join(close[:8])) if close else ""
    return SliceError("%s has no profile for the printer %r%s. Give the profile's exact name as printer, "
                      "or a config file exported from the slicer (or slicer 'none' for a rough estimate)"
                      % (slicer.name, wanted, hint))


def similar_names(wanted: str, names: Sequence[str], limit: int = 6) -> List[str]:
    """Profile names that share the most words with ``wanted`` (and with its printer's other names in the
    table), closest spelling first; numbers and pieces of model numbers don't count as shared words."""
    words = set(printers.tokens(wanted))
    entry = printers.find_printer(wanted)
    if entry is not None:
        for alias in (entry.name,) + tuple(entry.aliases):
            words.update(printers.tokens(alias))
    numbers = set(words)
    words = {w for w in words if len(w) > 2 and not w[0].isdigit()}  # not "3", "p" or "1s"
    scored = []
    for n in names:
        toks = set(printers.tokens(n))
        shared = len(words & toks)
        if shared:
            ratio = difflib.SequenceMatcher(None, wanted.lower(), n.lower()).ratio()
            scored.append((-shared, -len(numbers & toks), -ratio, n))
    if not scored:
        return difflib.get_close_matches(wanted, list(names), n=limit, cutoff=0.7)
    return [row[-1] for row in sorted(scored)[:limit]]


def _density_price(job: Job, fil_type: str, profile_density: Optional[float],
                   profile_cost: Optional[float]) -> Tuple[float, Optional[float]]:
    table = printers.find_filament(job.material or "") or printers.find_filament(fil_type)
    density = profile_density if profile_density else (table.density if table else 1.24)
    if job.filament_price is not None:
        price: Optional[float] = job.filament_price
    elif profile_cost:
        price = profile_cost
    else:
        price = table.price if table else None
    return density, price


def _percent(v: float) -> str:
    return "%g%%" % max(0.0, min(100.0, v))


def _int(value: Any) -> Optional[int]:
    num = profiles._num(value)
    return int(num) if num is not None else None


def _plan_prusa(slicer: Slicer, job: Job) -> Plan:
    if not slicer.profiles and not job.config:
        raise SliceError("%s's system profiles were not found next to %s; give a config file exported from "
                         "PrusaSlicer (File > Export > Export Config)" % (slicer.name, slicer.label))
    presets: Dict[str, str] = {}
    if job.config:
        cfg = profiles.read_user_ini(job.config)
        presets["config"] = os.path.basename(job.config)
        printer_name = profiles._unquote(cfg.get("printer_settings_id", "")) or "the configured printer"
    else:
        bundles = profiles.load_ini_bundles([slicer.profiles] + user_profiles_dirs(slicer.id))
        found = None
        all_names: List[str] = []
        for b in bundles:
            names = b.names("printer")
            all_names += names
            hit = profiles.match_printer(names, job.printer or "", job.nozzle) if job.printer else None
            if hit:
                found = (b, hit)
                break
        if found is None:
            raise _no_printer(all_names, job.printer, slicer)
        bundle, printer_name = found
        pcfg = bundle.flatten("printer", printer_name)
        prints, fils = profiles.bundle_choices(bundle, printer_name)
        print_name = profiles.choose_print(prints, profiles._first(pcfg.get("default_print_profile", "")),
                                           job.layer_height)
        if print_name not in prints and not bundle.has("print", print_name):
            raise SliceError("%s has no print profile for %s" % (slicer.name, printer_name))
        try:
            fil_name = profiles.choose_filament(fils, profiles._first(pcfg.get("default_filament_profile", "")),
                                                job.material)
        except profiles.ProfileError as e:
            raise SliceError(str(e))
        cfg = profiles.prusa_config(bundle, printer_name, print_name, fil_name)
        presets.update(printer=printer_name, print=print_name, filament=fil_name)
    if cfg.get("printer_technology", "FFF") != "FFF":
        raise SliceError("%s is a resin (SLA) printer; slice_for_print makes G-code for filament printers"
                         % printer_name)
    _check_layer_height(job, profiles._num(cfg.get("min_layer_height")), profiles._num(cfg.get("max_layer_height")),
                        printer_name)
    if job.layer_height is not None:
        cfg["layer_height"] = "%g" % job.layer_height
        first = profiles._num(cfg.get("first_layer_height"))
        if first is not None and not str(cfg.get("first_layer_height", "")).strip().endswith("%") \
                and first < job.layer_height:
            cfg["first_layer_height"] = "%g" % job.layer_height
    if job.infill is not None:
        cfg["fill_density"] = _percent(job.infill)
    if job.supports is not None:
        cfg["support_material"] = "0" if job.supports == "none" else "1"
        cfg["support_material_auto"] = "1"
        cfg["support_material_buildplate_only"] = "1" if job.supports == "build_plate" else "0"
    if job.walls is not None:
        cfg["perimeters"] = "%d" % job.walls
    if job.brim is not None:
        cfg["brim_width"] = "%g" % job.brim
        if job.brim > 0 and str(cfg.get("brim_type", "")).strip() == "no_brim":
            cfg["brim_type"] = "outer_only"
    fil_type = profiles._first(cfg.get("filament_type", ""))
    density, price = _density_price(job, fil_type, profiles._num(cfg.get("filament_density")),
                                    profiles._num(cfg.get("filament_cost")))
    cfg["filament_density"] = "%g" % density
    if price is not None:
        cfg["filament_cost"] = "%g" % price
    binary = str(cfg.get("binary_gcode", "0")).strip() == "1" and not job.text_gcode
    if job.text_gcode:
        cfg["binary_gcode"] = "0"
    ext = ".bgcode" if binary else ".gcode"
    ini = os.path.join(job.work, "config.ini")
    profiles.write_ini(profiles.sanitize(cfg), ini)
    out = os.path.join(job.work, "output" + ext)
    argv = slicer.command + ["--load", ini, "--export-gcode", "--output", out, job.model]
    bed = printers.bed_from_shape(cfg.get("bed_shape", ""))
    height = profiles._num(cfg.get("max_print_height"))
    p = Plan(slicer, argv, job.work, ext, presets, _settings_prusa(cfg),
             [bed[0], bed[1], height] if bed and height else None, density, price,
             profiles._num(cfg.get("filament_diameter")) or printers.FILAMENT_DIAMETER, fil_type)
    # PrusaSlicer's own defaults where the profile leaves them out: M601 and M600
    p.commands = gcode.commands_for(str(cfg.get("gcode_flavor", "")), str(cfg.get("pause_print_gcode", "M601")),
                                    str(cfg.get("color_change_gcode", "M600")))
    return p


def _settings_prusa(cfg: Dict[str, str]) -> Dict[str, Any]:
    support = "none"
    if str(cfg.get("support_material", "0")) == "1":
        support = "build_plate" if str(cfg.get("support_material_buildplate_only", "0")) == "1" else "auto"
    brim = profiles._num(cfg.get("brim_width")) or 0.0
    if str(cfg.get("brim_type", "")).strip() == "no_brim":
        brim = 0.0
    return {"layer_height": profiles._num(cfg.get("layer_height")), "infill": cfg.get("fill_density", ""),
            "supports": support, "nozzle": profiles._num(cfg.get("nozzle_diameter")),
            "walls": _int(cfg.get("perimeters")), "brim": brim}


def _plan_orca(slicer: Slicer, job: Job) -> Plan:
    if not slicer.profiles:
        raise SliceError("%s's system profiles were not found next to %s" % (slicer.name, slicer.label))
    store = profiles.JsonProfiles(slicer.profiles)
    user: Dict[str, Dict[str, Any]] = {}
    if job.config:
        data = profiles.read_user_json(job.config)
        kind = {"machine": "printer", "process": "print", "filament": "filament"}.get(str(data.get("type")))
        if kind is None:
            raise SliceError("%s is not an OrcaSlicer machine, process or filament preset (its \"type\" is %r)"
                             % (os.path.basename(job.config), data.get("type")))
        parent = data.get("inherits")
        if parent and store.has(kind, str(parent)):
            merged = store.flatten(kind, str(parent))
            merged.update(data)
            data = merged
        user[kind] = data
    if "printer" in user:
        mcfg = dict(user["printer"])
        printer_name = str(mcfg.get("name") or "the configured printer")
    else:
        names = store.names("printer")
        printer_name = profiles.match_printer(names, job.printer or "", job.nozzle) if job.printer else None
        if not printer_name:
            raise _no_printer(names, job.printer, slicer)
        mcfg = profiles.orca_preset(store, "printer", printer_name)
    prints, fils = profiles.json_choices(store, printer_name)
    if "print" in user:
        pcfg = user["print"]
        print_name = str(pcfg.get("name") or "the configured process")
    else:
        default = str(mcfg.get("default_print_profile") or "")
        print_name = profiles.choose_print(prints, default, job.layer_height) if (prints or default) else ""
        if not print_name or not store.has("print", print_name):
            raise SliceError("%s has no process profile for %s" % (slicer.name, printer_name))
        pcfg = profiles.orca_preset(store, "print", print_name)
    if "filament" in user:
        fcfg = user["filament"]
        fil_name = str(fcfg.get("name") or "the configured filament")
    else:
        default_fil = profiles._first(mcfg.get("default_filament_profile") or "")
        try:
            fil_name = profiles.choose_filament(fils, default_fil, job.material)
        except profiles.ProfileError as e:
            raise SliceError(str(e))
        if not store.has("filament", fil_name):
            raise SliceError("%s has no filament profile %r" % (slicer.name, fil_name))
        fcfg = profiles.orca_preset(store, "filament", fil_name)
    for cfg in (mcfg, pcfg, fcfg):
        profiles.sanitize(cfg)
        cfg["from"] = "User"
        cfg["inherits"] = ""
    _check_layer_height(job, profiles._num(mcfg.get("min_layer_height")), profiles._num(mcfg.get("max_layer_height")),
                        printer_name)
    if job.layer_height is not None:
        pcfg["layer_height"] = "%g" % job.layer_height
        first = profiles._num(pcfg.get("initial_layer_print_height"))
        if first is not None and first < job.layer_height:
            pcfg["initial_layer_print_height"] = "%g" % job.layer_height
    if job.infill is not None:
        pcfg["sparse_infill_density"] = _percent(job.infill)
    if job.supports is not None:
        pcfg["enable_support"] = "0" if job.supports == "none" else "1"
        pcfg["support_on_build_plate_only"] = "1" if job.supports == "build_plate" else "0"
        style = str(pcfg.get("support_type") or "normal(auto)")
        if job.supports != "none" and "manual" in style:
            pcfg["support_type"] = style.replace("manual", "auto")
    if job.walls is not None:
        pcfg["wall_loops"] = "%d" % job.walls
    if job.brim is not None:
        pcfg["brim_type"] = "outer_only" if job.brim > 0 else "no_brim"
        pcfg["brim_width"] = "%g" % job.brim
    fil_type = profiles._first(fcfg.get("filament_type") or "")
    density, price = _density_price(job, fil_type, profiles._num(fcfg.get("filament_density")),
                                    profiles._num(fcfg.get("filament_cost")))
    fcfg["filament_density"] = ["%g" % density]
    if price is not None:
        fcfg["filament_cost"] = ["%g" % price]
    paths = []
    for name, cfg in (("machine", mcfg), ("process", pcfg), ("filament", fcfg)):
        path = os.path.join(job.work, name + ".json")
        profiles.write_json(cfg, path)
        paths.append(path)
    out_dir = os.path.join(job.work, "out")
    os.makedirs(out_dir, exist_ok=True)
    argv = slicer.command + ["--slice", "0", "--arrange", "1" if job.copies > 1 else "0", "--outputdir", out_dir,
                             "--load-settings", "%s;%s" % (paths[0], paths[1]), "--load-filaments", paths[2]]
    bambu = printer_name.lower().startswith("bambu") or str(mcfg.get("printer_model", "")).lower().startswith("bambu")
    if bambu:
        argv += ["--export-3mf", "plate.gcode.3mf"]
    argv.append(job.model)
    bed = printers.bed_from_shape(mcfg.get("printable_area") or "")
    height = profiles._num(mcfg.get("printable_height"))
    support = "none"
    if str(pcfg.get("enable_support", "0")) == "1":
        support = "build_plate" if str(pcfg.get("support_on_build_plate_only", "0")) == "1" else "auto"
    brim_type = str(pcfg.get("brim_type") or "auto_brim")
    settings = {"layer_height": profiles._num(pcfg.get("layer_height")), "infill": pcfg.get("sparse_infill_density", ""),
                "supports": support, "nozzle": profiles._num(mcfg.get("nozzle_diameter")),
                "walls": _int(pcfg.get("wall_loops")),
                "brim": 0.0 if brim_type == "no_brim" else
                "auto" if brim_type == "auto_brim" else profiles._num(pcfg.get("brim_width")) or 0.0}
    flavor = "bambu" if bambu else str(profiles._first(mcfg.get("gcode_flavor") or ""))
    return Plan(slicer, argv, job.work, ".gcode", {"printer": printer_name, "print": print_name, "filament": fil_name},
                settings, [bed[0], bed[1], height] if bed and height else None, density, price,
                profiles._num(fcfg.get("filament_diameter")) or printers.FILAMENT_DIAMETER, fil_type, gcode_3mf=bambu,
                commands=gcode.commands_for(flavor, str(profiles._first(mcfg.get("machine_pause_gcode") or "")),
                                            str(profiles._first(mcfg.get("color_change_gcode") or ""))))


def _cura_definitions(folder: str) -> Dict[str, str]:
    out = {}
    for path in glob.glob(os.path.join(folder, "*.def.json")):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        meta = data.get("metadata") or {}
        if meta.get("visible", True) is False or not data.get("name"):
            continue
        out[str(data["name"])] = path
    return out


def _plan_cura(slicer: Slicer, job: Job) -> Plan:
    if job.config:
        raise SliceError("CuraEngine takes no config file here; give the printer's name instead")
    if not slicer.profiles:
        raise SliceError("the printer definitions of the Cura installation %s belongs to were not found"
                         % slicer.label)
    defs = _cura_definitions(slicer.profiles)
    printer_name = profiles.match_printer(list(defs), job.printer or "") if job.printer else None
    if not printer_name:
        raise _no_printer(list(defs), job.printer, slicer)
    with open(defs[printer_name], encoding="utf-8") as fh:
        pdef = json.load(fh)
    extruders_dir = os.path.join(os.path.dirname(slicer.profiles), "extruders")
    settings = {"layer_height": job.layer_height or printers.DEFAULTS["layer_height"],
                "infill": _percent(job.infill if job.infill is not None else printers.DEFAULTS["infill"]),
                "supports": job.supports or "none", "nozzle": job.nozzle or 0.4,
                "walls": job.walls if job.walls is not None else 2, "brim": job.brim or 0.0}
    fil = printers.find_filament(job.material or "PLA") or printers.FILAMENTS[0]
    density, price = fil.density, job.filament_price if job.filament_price is not None else fil.price
    argv = slicer.command + ["slice", "-v", "-j", defs[printer_name]]
    values = {"layer_height": "%g" % settings["layer_height"], "layer_height_0": "%g" % max(settings["layer_height"], 0.2),
              "infill_sparse_density": "%g" % (job.infill if job.infill is not None else printers.DEFAULTS["infill"]),
              "support_enable": "false" if settings["supports"] == "none" else "true",
              "support_type": "buildplate" if settings["supports"] == "build_plate" else "everywhere",
              "material_diameter": "%g" % printers.FILAMENT_DIAMETER, "center_object": "true"}
    if job.walls is not None:
        values["wall_line_count"] = "%d" % job.walls
    if job.brim is not None:
        values["adhesion_type"] = "brim" if job.brim > 0 else "skirt"
        if job.brim > 0:
            values["brim_width"] = "%g" % job.brim
    for key, value in values.items():
        argv += ["-s", "%s=%s" % (key, value)]
    trains = ((pdef.get("metadata") or {}).get("machine_extruder_trains") or {})
    extruder = trains.get("0") if isinstance(trains, dict) else None
    argv += ["-e0"]
    if extruder and os.path.isfile(os.path.join(extruders_dir, extruder + ".def.json")):
        argv += ["-j", os.path.join(extruders_dir, extruder + ".def.json")]
    argv += ["-l", job.model, "-o", os.path.join(job.work, "output.gcode")]
    env = {"CURA_ENGINE_SEARCH_PATH": os.pathsep.join([slicer.profiles, extruders_dir])}
    width = profiles._num(((pdef.get("overrides") or {}).get("machine_width") or {}).get("default_value"))
    depth = profiles._num(((pdef.get("overrides") or {}).get("machine_depth") or {}).get("default_value"))
    height = profiles._num(((pdef.get("overrides") or {}).get("machine_height") or {}).get("default_value"))
    return Plan(slicer, argv, job.work, ".gcode", {"printer": printer_name, "filament": fil.key}, settings,
                [width, depth, height] if width and depth and height else None, density, price,
                printers.FILAMENT_DIAMETER, fil.key, env=env,
                notes=["CuraEngine on its own uses each setting's default value: settings that Cura's interface "
                       "computes from others are not computed, so time and material can differ from Cura's."])


# ----------------------------------------------------------------------
# running
# ----------------------------------------------------------------------

def execute(p: Plan, timeout: float = DEFAULT_TIMEOUT, cancelled: Optional[Callable[[], bool]] = None,
            poll: float = 0.2) -> Tuple[int, str]:
    """Run the slicer; returns (exit code, the end of its output). Stops it on timeout or cancel."""
    kwargs: Dict[str, Any] = {}
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(p.argv, cwd=p.work, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, env=clean_env(dict(p.slicer.env, **p.env)), **kwargs)
    except OSError as e:
        raise SliceError("could not start %s (%s): %s" % (p.slicer.name, p.slicer.label, e))
    chunks: List[bytes] = []

    def read() -> None:
        assert proc.stdout is not None
        for line in iter(proc.stdout.readline, b""):
            chunks.append(line)
            if len(chunks) > 4000:
                del chunks[:2000]

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    start = time.monotonic()
    why = ""
    while proc.poll() is None:
        if cancelled is not None and cancelled():
            why = "cancelled"
        elif time.monotonic() - start > timeout:
            why = "timeout"
        if why:
            _stop(proc)
            break
        time.sleep(poll)
    proc.wait()
    reader.join(5)
    text = b"".join(chunks).decode("utf-8", "replace")[-MAX_OUTPUT_CHARS:]
    if why == "cancelled":
        raise SliceError("slicing was stopped")
    if why == "timeout":
        raise SliceError("%s did not finish in %d s and was stopped; slice fewer copies or a coarser layer "
                         "height, or raise timeout" % (p.slicer.name, timeout))
    return proc.returncode, text


def _stop(proc: "subprocess.Popen[bytes]") -> None:
    try:
        if sys.platform.startswith("win"):
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10)
        else:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


def collect(p: Plan, code: int, output: str) -> Tuple[List[str], Dict[str, Any]]:
    """The files the slicer made (G-code first) and its raw estimates; SliceError when it failed."""
    files: List[str] = []
    raw: Dict[str, Any] = {}
    if p.slicer.kind == "orca":
        out_dir = os.path.join(p.work, "out")
        result_json = os.path.join(out_dir, "result.json")
        if os.path.isfile(result_json):
            with open(result_json, encoding="utf-8", errors="replace") as fh:
                raw = results.parse_orca_result(fh.read())
        files = sorted(glob.glob(os.path.join(out_dir, "*.gcode")))
        packed = sorted(glob.glob(os.path.join(out_dir, "*.3mf")) + glob.glob(os.path.join(p.work, "*.gcode.3mf")))
        if not files and packed:
            files = _gcode_from_3mf(packed[0], out_dir)
        files += packed
        if raw.get("error") and not files:
            raise SliceError("%s could not slice: %s" % (p.slicer.name, raw["error"]))
    else:
        files = sorted(f for f in glob.glob(os.path.join(p.work, "output.*")) if not f.endswith(".part"))
    gcode = [f for f in files if f.lower().endswith((".gcode", ".bgcode"))]
    if code != 0 or not gcode:
        raise SliceError("%s could not slice the model (exit code %d): %s" % (p.slicer.name, code, _reason(output)))
    stats = results.read_gcode_summary(gcode[0])
    for key, value in raw.items():
        if key != "error":
            stats.setdefault(key, value)
    if p.slicer.kind == "cura":
        for key, value in results.parse_cura_log(output).items():
            stats.setdefault(key, value)
    return gcode + [f for f in files if f not in gcode], stats


def _gcode_from_3mf(path: str, out_dir: str) -> List[str]:
    out = []
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if name.lower().startswith("metadata/plate_") and name.lower().endswith(".gcode"):
                    target = os.path.join(out_dir, os.path.basename(name))
                    with zf.open(name) as src, open(target, "wb") as dst:
                        dst.write(src.read())
                    out.append(target)
    except (OSError, zipfile.BadZipFile):
        return []
    return sorted(out)


def _reason(output: str) -> str:
    """The lines of a slicer's output that say what went wrong."""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    bad = [ln for ln in lines if any(w in ln.lower() for w in ("error", "fail", "cannot", "can't", "could not",
                                                               "outside", "invalid", "empty", "exception"))]
    picked = (bad or lines)[-6:]
    text = " | ".join(picked) or "no output"
    return text[:1200]
