"""Find an installed slicer: PrusaSlicer, OrcaSlicer and its forks, or CuraEngine.

A :class:`Slicer` is a program to run and the folder of its system profiles. :func:`candidates` looks
where ``desktop/freecad.py`` looks for FreeCAD: ``$OPENFILLET_SLICER`` (one program or installation
folder, nothing else), programs on ``PATH``, then the usual installation places of each platform
(``/Applications`` and ``~/Applications`` on macOS, Program Files on Windows, ``/usr/bin``, ``/opt`` and
AppImages in ``~/Applications``, ``~/Downloads``, ``~/.local/bin`` on Linux). Like FreeCAD, a slicer
is only run from an absolute path to an existing program, never from the projects folder.

AppImages cannot be read without running them, and many containers have no FUSE to mount them.
:func:`unpack_appimage` extracts one once into the cache folder (``<cache>/slicers``) with the AppImage's
own ``--appimage-extract``; the unpacked copy gives the profiles and runs without FUSE.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from ..desktop.freecad import _as_on_disk, _inside, _is_program, _newest_first, _which

ENV_VAR = "OPENFILLET_SLICER"

# id -> (display name, kind, program names on PATH, AppImage/app/folder name stems, profile folder names)
FAMILIES: Dict[str, Tuple[str, str, Tuple[str, ...], Tuple[str, ...], Tuple[str, ...]]] = {
    "prusaslicer": ("PrusaSlicer", "prusa", ("prusa-slicer-console", "prusa-slicer", "PrusaSlicer", "prusaslicer"),
                    ("PrusaSlicer", "Prusa3D/PrusaSlicer"), ("PrusaSlicer",)),
    "orcaslicer": ("OrcaSlicer", "orca", ("orca-slicer", "OrcaSlicer", "orcaslicer"), ("OrcaSlicer",),
                   ("OrcaSlicer",)),
    "bambustudio": ("Bambu Studio", "orca", ("bambu-studio", "BambuStudio", "bambustudio"),
                    ("BambuStudio", "Bambu Studio", "Bambu_Studio"), ("BambuStudio",)),
    "elegooslicer": ("ElegooSlicer", "orca", ("elegoo-slicer", "ElegooSlicer", "elegooslicer"), ("ElegooSlicer",),
                     ("ElegooSlicer",)),
    "cura": ("CuraEngine", "cura", ("CuraEngine", "curaengine"), ("UltiMaker Cura", "Ultimaker Cura", "Cura"),
             ("cura",)),
}
IDS = tuple(FAMILIES)

DOWNLOADS = {
    "prusaslicer": "https://www.prusa3d.com/page/prusaslicer_424/ (or github.com/prusa3d/PrusaSlicer/releases)",
    "orcaslicer": "https://github.com/SoftFever/OrcaSlicer/releases",
    "bambustudio": "https://bambulab.com/en/download/studio",
    "elegooslicer": "https://www.elegoo.com/pages/elegooslicer",
    "cura": "https://ultimaker.com/software/ultimaker-cura/",
}

# Linux distributions package PrusaSlicer (and, in some, CuraEngine)
PACKAGES = "Debian/Ubuntu: sudo apt install prusa-slicer; Fedora: sudo dnf install prusa-slicer; " \
           "Arch: sudo pacman -S prusa-slicer; macOS: brew install --cask prusaslicer (or orcaslicer); " \
           "Windows: winget install Prusa3D.PrusaSlicer (or SoftFever.OrcaSlicer)"


@dataclass
class Slicer:
    id: str  # a key of FAMILIES
    command: List[str]  # the program (and any fixed first arguments)
    label: str  # the program or folder, for messages
    source: str  # how it was found
    profiles: str = ""  # the folder of its system profiles ("" when not found)
    env: Dict[str, str] = field(default_factory=dict)
    appimage: str = ""  # the AppImage this came from, when it has to be unpacked first

    @property
    def name(self) -> str:
        return FAMILIES[self.id][0]

    @property
    def kind(self) -> str:
        """prusa, orca or cura: how it is driven."""
        return FAMILIES[self.id][1]

    def describe(self) -> Dict[str, str]:
        out = {"slicer": self.name, "program": self.label, "found": self.source}
        if self.profiles:
            out["profiles"] = self.profiles
        return out


def family_of(path: str) -> Optional[str]:
    """Which slicer a program, app bundle, AppImage or installation folder is, from its name."""
    low = path.replace("\\", "/").lower()
    base = os.path.basename(low.rstrip("/"))
    stem = base[:-4] if base.endswith(".exe") else base
    for fid, (_, _, names, stems, _) in FAMILIES.items():
        keys = [n.lower() for n in names] + [s.lower().replace(" ", "") for s in stems]
        if stem in [n.lower() for n in names] or any(k in stem.replace(" ", "").replace("_", "") for k in keys):
            return fid
    for fid, (_, _, names, stems, _) in FAMILIES.items():  # a folder further up: /Applications/OrcaSlicer.app/...
        if any(s.lower().replace(" ", "") in low.replace(" ", "").replace("_", "") for s in stems):
            return fid
    return None


# ----------------------------------------------------------------------
# profiles
# ----------------------------------------------------------------------

def _has_profiles(folder: str, kind: str) -> bool:
    if not os.path.isdir(folder):
        return False
    if kind == "prusa":
        return bool(glob.glob(os.path.join(folder, "*.ini")))
    if kind == "orca":
        return bool(glob.glob(os.path.join(folder, "*.json")))
    return bool(glob.glob(os.path.join(folder, "*.def.json")))


def _named_as_on_disk(folder: str, name: str) -> bool:
    """``name`` is spelt in ``folder`` exactly so: on the case-insensitive disks of macOS and Windows,
    ``resources`` also opens ``Resources``, and the path reported should be the real one."""
    try:
        return name in os.listdir(folder)
    except OSError:
        return False


def profiles_dir(program: str, fid: str) -> str:
    """The system profiles folder of an installation, found from its program: ``resources/profiles`` (Windows,
    AppImages, OrcaSlicer), ``Contents/Resources/profiles`` (macOS) or ``share/<App>/profiles`` (Linux
    packages); for CuraEngine the definitions folder of the Cura installation it belongs to."""
    kind = FAMILIES[fid][1]
    apps = FAMILIES[fid][4]
    rel: List[str] = []
    if kind == "cura":
        rel = ["share/cura/resources/definitions", "resources/definitions", "Resources/share/cura/resources/definitions",
               "Resources/resources/definitions"]
    else:
        rel = ["resources/profiles", "Resources/profiles"]
        for app in apps:
            rel += ["share/%s/profiles" % app, "usr/share/%s/profiles" % app, "share/%s/resources/profiles" % app]
    folder = os.path.dirname(os.path.realpath(program))
    for _ in range(4):
        for r in rel:
            cand = os.path.join(folder, *r.split("/"))
            if _has_profiles(cand, kind) and _named_as_on_disk(folder, r.split("/")[0]):
                return cand
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    if kind == "cura":
        for cand in ("/usr/share/cura/resources/definitions", "/usr/local/share/cura/resources/definitions"):
            if _has_profiles(cand, kind):
                return cand
    return ""


def user_profiles_dirs(fid: str, platform: Optional[str] = None, environ: Optional[Mapping[str, str]] = None) -> List[str]:
    """PrusaSlicer keeps updated vendor profiles in the user's settings (``vendor``); they win over the bundled
    ones, as in the GUI."""
    if fid != "prusaslicer":
        return []
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    home = os.path.expanduser("~")
    if platform.startswith("win"):
        base = os.path.join(environ.get("APPDATA") or home, "PrusaSlicer")
    elif platform == "darwin":
        base = os.path.join(home, "Library", "Application Support", "PrusaSlicer")
    else:
        base = os.path.join(environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "PrusaSlicer")
    folder = os.path.join(base, "vendor")
    return [folder] if os.path.isdir(folder) else []


# ----------------------------------------------------------------------
# finding programs
# ----------------------------------------------------------------------

_IN_FOLDER = {
    # relative program paths inside an installation folder, an app bundle or an unpacked AppImage
    "prusaslicer": ("prusa-slicer-console.exe", "prusa-slicer.exe", "Contents/MacOS/PrusaSlicer", "AppRun",
                    "prusa-slicer", "bin/prusa-slicer", "usr/bin/prusa-slicer"),
    "orcaslicer": ("orca-slicer.exe", "Contents/MacOS/OrcaSlicer", "AppRun", "orca-slicer", "bin/orca-slicer",
                   "usr/bin/orca-slicer"),
    "bambustudio": ("bambu-studio.exe", "Contents/MacOS/BambuStudio", "AppRun", "bambu-studio", "bin/bambu-studio",
                    "usr/bin/bambu-studio"),
    "elegooslicer": ("elegoo-slicer.exe", "Contents/MacOS/ElegooSlicer", "AppRun", "elegoo-slicer",
                     "bin/elegoo-slicer", "usr/bin/elegoo-slicer"),
    "cura": ("CuraEngine.exe", "Contents/MacOS/CuraEngine", "CuraEngine", "bin/CuraEngine", "usr/bin/CuraEngine"),
}


def _make(fid: str, program: str, source: str) -> Slicer:
    program = _as_on_disk(program)
    profiles = profiles_dir(program, fid)
    if os.path.basename(program) == "AppRun":
        label = os.path.dirname(program)
    else:
        label = program
    return Slicer(fid, [program], label, source, profiles)


def from_path(path: str, source: str, fid: Optional[str] = None) -> List[Slicer]:
    """Slicers for a path: a program, an AppImage, a macOS app bundle or an installation folder."""
    path = _as_on_disk(os.path.abspath(os.path.expanduser(path)))
    fid = fid or family_of(path)
    if fid is None:
        return []
    if os.path.isdir(path):
        out = []
        for rel in _IN_FOLDER[fid]:
            p = os.path.join(path, *rel.split("/"))
            if _is_program(p):
                out.append(_make(fid, p, source))
                break
        return out
    if not _is_program(path):
        return []
    if path.lower().endswith(".appimage"):
        return [Slicer(fid, [path], path, source, "", appimage=path)]
    return [_make(fid, path, source)]


def _standard_places(platform: str, environ: Mapping[str, str]) -> List[Tuple[str, str]]:
    """(family, program or folder) where slicers are usually installed."""
    home = os.path.expanduser("~")
    out: List[Tuple[str, str]] = []
    if platform == "darwin":
        for base in ("/Applications", os.path.join(home, "Applications")):
            for fid, (_, _, _, stems, _) in FAMILIES.items():
                for stem in stems:
                    out += [(fid, p) for p in _newest_first(glob.glob(os.path.join(base, stem.split("/")[-1] + "*.app")))]
    elif platform.startswith("win"):
        bases = [environ.get("ProgramFiles"), environ.get("ProgramW6432"), environ.get("ProgramFiles(x86)"),
                 os.path.join(environ.get("LOCALAPPDATA") or "", "Programs")]
        for base in bases:
            if not base or not os.path.isdir(base):
                continue
            for fid, (_, _, _, stems, _) in FAMILIES.items():
                for stem in stems:
                    out += [(fid, p) for p in _newest_first(glob.glob(os.path.join(base, *stem.split("/"))) +
                                                            glob.glob(os.path.join(base, stem + " *")))]
    else:
        for folder in ("/usr/bin", "/usr/local/bin", "/snap/bin"):
            for fid, (_, _, names, _, _) in FAMILIES.items():
                out += [(fid, os.path.join(folder, n)) for n in names]
        for fid, (_, _, _, stems, _) in FAMILIES.items():
            for stem in stems:
                out += [(fid, p) for p in _newest_first(glob.glob("/opt/%s*" % stem.split("/")[-1].replace(" ", "?")))]
        images: List[str] = []
        for folder in ("Applications", os.path.join(".local", "bin"), "bin", "Downloads", "Desktop"):
            images += glob.glob(os.path.join(home, folder, "*.[Aa]pp[Ii]mage"))
        for p in _newest_first(images):
            fid = family_of(p)
            if fid:
                out.append((fid, p))
        for p in _newest_first(glob.glob(os.path.join(slicer_cache(environ), "*"))):  # unpacked by us
            fid = family_of(p)
            if fid and os.path.isdir(p):
                out.append((fid, p))
    return out


def candidates(environ: Optional[Mapping[str, str]] = None, platform: Optional[str] = None,
               exclude: Sequence[str] = (), only: Optional[str] = None) -> List[Slicer]:
    """Every slicer found, in the order to use them: ``$OPENFILLET_SLICER`` alone when it is set, else
    programs on PATH, then standard places. ``only`` keeps one family (an id of :data:`FAMILIES`)."""
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    found: List[Slicer] = []
    if environ.get(ENV_VAR):
        found = from_path(environ[ENV_VAR], "$" + ENV_VAR)
    else:
        path = environ.get("PATH")
        for fid, (_, _, names, _, _) in FAMILIES.items():
            for name in names:
                program = _which(name, path, environ, exclude)
                if program:
                    found += from_path(program, "on PATH", fid)
        for fid, place in _standard_places(platform, environ):
            found += from_path(place, "standard location", fid)
    found = [s for s in found if _runnable(s, exclude) and (only is None or s.id == only)]
    return _unique(found)


def _runnable(s: Slicer, exclude: Sequence[str]) -> bool:
    program = s.command[0]
    if not os.path.isabs(program) or not _is_program(program):
        return False
    return not any(_inside(program, folder) for folder in exclude if folder)


def _unique(slicers: Sequence[Slicer]) -> List[Slicer]:
    seen, out = set(), []
    for s in slicers:
        try:
            key = os.path.normcase(os.path.realpath(s.command[0]))
        except OSError:
            key = s.command[0]
        if key not in seen:
            seen.add(key)
            out.append(s)
    # a slicer with its profiles found first, within the order of the families
    order = {fid: i for i, fid in enumerate(FAMILIES)}
    return sorted(out, key=lambda s: (order[s.id], not (s.profiles or s.appimage)))


# ----------------------------------------------------------------------
# AppImages
# ----------------------------------------------------------------------

def slicer_cache(environ: Optional[Mapping[str, str]] = None) -> str:
    """Where unpacked AppImages are kept: the app's cache folder (see ``desktop/launcher.py``)."""
    environ = os.environ if environ is None else environ
    if environ.get("OPENFILLET_CACHE"):
        base = environ["OPENFILLET_CACHE"]
    elif sys.platform.startswith("win"):
        base = os.path.join(environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "openfillet", "cache")
    else:
        base = os.path.join(environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"),
                            "openfillet")
    return os.path.join(base, "slicers")


def unpack_appimage(s: Slicer, timeout: float = 300.0, environ: Optional[Mapping[str, str]] = None) -> Slicer:
    """The slicer of an AppImage, unpacked into the cache folder (once per AppImage file and version)."""
    if not s.appimage:
        return s
    st = os.stat(s.appimage)
    stem = os.path.splitext(os.path.basename(s.appimage))[0]
    target = os.path.join(slicer_cache(environ), "%s-%d-%d" % (stem, st.st_size, int(st.st_mtime)))
    app_run = os.path.join(target, "AppRun")
    if not _is_program(app_run):
        work = target + ".part"
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work, exist_ok=True)
        try:
            subprocess.run([s.appimage, "--appimage-extract"], cwd=work, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, check=True,
                           env=clean_env())
        except (OSError, subprocess.SubprocessError) as e:
            shutil.rmtree(work, ignore_errors=True)
            raise OSError("could not unpack %s: %s" % (s.appimage, e))
        unpacked = os.path.join(work, "squashfs-root")
        if not _is_program(os.path.join(unpacked, "AppRun")):
            shutil.rmtree(work, ignore_errors=True)
            raise OSError("%s did not unpack into an AppRun" % s.appimage)
        shutil.rmtree(target, ignore_errors=True)
        os.replace(unpacked, target)
        shutil.rmtree(work, ignore_errors=True)
    program = app_run
    if s.kind == "cura":  # the engine, not the Cura GUI that AppRun starts
        program = next((p for p in (os.path.join(target, "CuraEngine"), os.path.join(target, "usr", "bin", "CuraEngine"))
                        if _is_program(p)), "")
        if not program:
            raise OSError("%s holds no CuraEngine" % s.appimage)
    out = _make(s.id, program, s.source + " (AppImage, unpacked in the cache)")
    out.label = s.appimage
    return out


# ----------------------------------------------------------------------
# running
# ----------------------------------------------------------------------

# Variables FreeCAD (an AppImage, a conda environment, the macOS bundle) sets for itself that would make
# another program load FreeCAD's libraries or Python instead of its own.
_FOREIGN_ENV = ("LD_LIBRARY_PATH", "LD_PRELOAD", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH",
                "DYLD_INSERT_LIBRARIES", "PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH",
                "QML2_IMPORT_PATH", "APPDIR", "APPIMAGE", "OWD", "ARGV0", "GDK_PIXBUF_MODULE_FILE", "GIO_MODULE_DIR",
                "GSETTINGS_SCHEMA_DIR", "FONTCONFIG_FILE", "FONTCONFIG_PATH", "SSL_CERT_FILE")


def clean_env(extra: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _FOREIGN_ENV}
    if sys.platform.startswith("linux") and not os.path.exists("/dev/fuse"):
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    env.update(extra or {})
    return env


def not_found_message(wanted: Optional[str] = None) -> str:
    which = "%s was not found" % FAMILIES[wanted][0] if wanted else "No slicer was found"
    return ("%s on this computer. Install one: PrusaSlicer %s, OrcaSlicer %s, Bambu Studio %s, ElegooSlicer %s. "
            "Packages: %s. Then run this again; for a slicer in an unusual place set the environment variable "
            "%s to its program." % (which, DOWNLOADS["prusaslicer"], DOWNLOADS["orcaslicer"], DOWNLOADS["bambustudio"],
                                    DOWNLOADS["elegooslicer"], PACKAGES, ENV_VAR))
