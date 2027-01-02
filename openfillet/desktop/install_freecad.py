"""``openfillet install-freecad``: get FreeCAD with one command.

It downloads FreeCAD's official release for this computer from FreeCAD's GitHub releases and installs it
for the current user only, where the desktop app looks for FreeCAD. No administrator rights are needed:

* Linux: the AppImage, into ``~/.local/share/openfillet/freecad`` (``$XDG_DATA_HOME``). Where AppImages
  cannot run (no FUSE, as in many containers) it is unpacked there instead.
* macOS: the disk image's ``FreeCAD.app``, copied to ``~/Applications/FreeCAD <version>.app``.
* Windows: the installer, run silently for the current user (``/S /CurrentUser``); FreeCAD ends up in
  ``%LOCALAPPDATA%\\Programs``.

Downloads are checked against the size and SHA-256 digest GitHub publishes for each file. Running the
command again does nothing that is already done. Nothing here starts on import, and only the standard
library is used.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import platform as platform_module
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from .. import __version__
from ..llm.http import certificate_help, ssl_context
from . import freecad

RELEASES_API = "https://api.github.com/repos/FreeCAD/FreeCAD/releases"
RELEASES_PAGE = "https://github.com/FreeCAD/FreeCAD/releases"
_CHUNK = 1 << 20


class InstallError(Exception):
    """FreeCAD could not be downloaded or installed; the message says why and what to do instead."""


@dataclass
class Asset:
    name: str
    url: str
    size: int = 0
    sha256: Optional[str] = None  # GitHub's "digest" of the file, when it publishes one


@dataclass
class Release:
    tag: str
    page: str
    assets: List[Asset] = field(default_factory=list)


@dataclass
class Target:
    """The computer to install for: ``system`` is linux, darwin or windows."""
    system: str
    machine: str  # x86_64, aarch64 (Linux) or arm64 (macOS, Windows)
    macos: int = 0  # the macOS major version

    @property
    def label(self) -> str:
        names = {"linux": "Linux", "darwin": "macOS", "windows": "Windows"}
        return "%s %s" % (names.get(self.system, self.system), self.machine)


def this_computer() -> Target:
    system = "windows" if sys.platform.startswith("win") else "darwin" if sys.platform == "darwin" else "linux"
    machine = (platform_module.machine() or "").lower()
    machine = {"amd64": "x86_64", "x64": "x86_64", "arm64": "arm64", "aarch64": "aarch64"}.get(machine, machine)
    if system == "linux" and machine == "arm64":
        machine = "aarch64"
    if system != "linux" and machine == "aarch64":
        machine = "arm64"
    macos = 0
    if system == "darwin":
        try:
            macos = int((platform_module.mac_ver()[0] or "0").split(".")[0])
        except ValueError:
            pass
    return Target(system, machine, macos)


# ----------------------------------------------------------------------
# the release and the file for this computer
# ----------------------------------------------------------------------

Fetch = Callable[[str], Any]  # url -> parsed JSON


def _fetch_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "openfillet/%s" % __version__,
        "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(req, timeout=30, context=ssl_context()) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise InstallError("FreeCAD has no release %s on GitHub." % url.rsplit("/", 1)[-1])
        if exc.code in (403, 429):
            raise InstallError("GitHub refused the request (HTTP %d). If that is its limit for anonymous requests, "
                               "try again in an hour; or download FreeCAD from %s." % (exc.code, freecad.DOWNLOAD_URL))
        raise InstallError("GitHub answered HTTP %d for %s." % (exc.code, url))
    except (OSError, ValueError) as exc:
        raise InstallError("Could not reach GitHub to find FreeCAD's latest release (%s). %s, or download "
                           "FreeCAD from %s." % (exc, certificate_help(exc).rstrip(".") or "Check the internet connection",
                                                 freecad.DOWNLOAD_URL))


def fetch_release(tag: Optional[str] = None, fetch: Fetch = _fetch_json) -> Release:
    """FreeCAD's latest stable release (GitHub's "latest" skips weekly builds and release candidates),
    or the release with this tag."""
    api = os.environ.get("OPENFILLET_FREECAD_RELEASES_API") or RELEASES_API  # another server, for testing
    url = api.rstrip("/") + ("/tags/" + urllib.parse.quote(tag, safe="") if tag else "/latest")
    data = fetch(url)
    if not isinstance(data, dict) or not data.get("tag_name"):
        raise InstallError("GitHub's answer about FreeCAD's release could not be read.")
    assets = []
    for a in data.get("assets") or []:
        if not isinstance(a, dict) or not a.get("name") or not a.get("browser_download_url"):
            continue
        digest = a.get("digest") or ""
        assets.append(Asset(str(a["name"]), str(a["browser_download_url"]), int(a.get("size") or 0),
                            digest[7:].lower() if digest.startswith("sha256:") else None))
    return Release(str(data["tag_name"]), str(data.get("html_url") or RELEASES_PAGE), assets)


def _arch_ok(name: str, target: Target) -> bool:
    if target.machine == "x86_64":
        return "x86_64" in name or "x86-64" in name or "intel" in name
    if target.machine in ("aarch64", "arm64"):
        return "aarch64" in name or "arm64" in name
    return False


def pick_asset(assets: Sequence[Asset], target: Target) -> Optional[Asset]:
    """The file of a release for this computer. Release files are named like
    ``FreeCAD_26.3-Linux-x86_64.AppImage``, ``FreeCAD_26.3-macOS11-arm64.dmg`` and
    ``FreeCAD_26.3-Windows-x86_64-installer.exe`` (1.0 had ``-conda-`` and ``-py311`` in the names)."""
    found = []
    for asset in assets:
        name = asset.name.lower()
        if not name.startswith("freecad") or "debug" in name or "source" in name:
            continue
        if target.system == "linux":
            ok = "linux" in name and name.endswith(".appimage") and _arch_ok(name, target)
            rank = 0
        elif target.system == "darwin":
            m = re.search(r"macos(\d*)", name)
            ok = bool(m) and name.endswith(".dmg") and _arch_ok(name, target)
            built_for = int(m.group(1)) if m and m.group(1) else 0
            # the build for the newest macOS this computer runs (built for 11 runs on 15, not the reverse)
            ok = ok and (not target.macos or built_for <= target.macos)
            rank = -built_for
        else:
            ok = "windows" in name and name.endswith(".exe") and "installer" in name
            exact = _arch_ok(name, target)
            # Windows on Arm runs the x86_64 build when there is no arm64 one
            ok = ok and (exact or (target.machine == "arm64" and "x86_64" in name))
            rank = 0 if exact else 1
        if ok:
            found.append((rank, len(name), asset.name, asset))
    return min(found, key=lambda f: f[:3])[3] if found else None


def choose(release: Release, target: Target) -> Asset:
    asset = pick_asset(release.assets, target)
    if asset is None:
        raise InstallError("FreeCAD %s has no download for %s. Choose one yourself at %s"
                           % (release.tag, target.label, release.page))
    return asset


def describe(release: Release, asset: Asset) -> str:
    return "FreeCAD %s, %s (%s)" % (release.tag, asset.name, _mb(asset.size))


# ----------------------------------------------------------------------
# downloading
# ----------------------------------------------------------------------

def _say(text: str) -> None:
    try:
        print(text)
        sys.stdout.flush()
    except (OSError, ValueError, AttributeError):
        pass


def _mb(n: int) -> str:
    return "%.0f MB" % (n / 1e6) if n else "unknown size"


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_complete(path: str, asset: Asset) -> bool:
    if not os.path.isfile(path) or (asset.size and os.path.getsize(path) != asset.size):
        return False
    return asset.sha256 is None or _sha256(path) == asset.sha256


Opener = Callable[[str], Any]  # url -> a response with read(n) and an optional length


def _open_url(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "openfillet/%s" % __version__})
    return urllib.request.urlopen(req, timeout=60, context=ssl_context())


def download(asset: Asset, dest: str, opener: Opener = _open_url, progress: Callable[[str], None] = _say) -> str:
    """Download ``asset`` to ``dest`` (through ``dest.part``) and check it. A complete file already there
    is kept."""
    if _is_complete(dest, asset):
        progress("Already downloaded: %s" % dest)
        return dest
    part = dest + ".part"
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    progress("Downloading %s (%s)\n  from %s" % (asset.name, _mb(asset.size), asset.url))
    h = hashlib.sha256()
    done, shown, started = 0, -1, time.monotonic()
    tty = _is_tty()
    try:
        with opener(asset.url) as resp, open(part, "wb") as out:
            while True:
                chunk = resp.read(_CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if asset.size:
                    pct = int(done * 100 / asset.size)
                    if pct != shown and (tty or pct % 10 == 0):
                        shown = pct
                        rate = done / max(time.monotonic() - started, 1e-3) / 1e6
                        line = "  %3d%%  %s of %s  (%.1f MB/s)" % (pct, _mb(done), _mb(asset.size), rate)
                        if tty:
                            sys.stdout.write("\r" + line)
                            sys.stdout.flush()
                        else:
                            progress(line)
        if tty and asset.size:
            sys.stdout.write("\n")
    except (OSError, urllib.error.URLError) as exc:
        _remove(part)
        raise InstallError("The download of %s failed: %s" % (asset.name, exc))
    if asset.size and done != asset.size:
        _remove(part)
        raise InstallError("The download of %s stopped early (%d of %d bytes). Run the command again."
                           % (asset.name, done, asset.size))
    if asset.sha256 and h.hexdigest() != asset.sha256:
        _remove(part)
        raise InstallError("The download of %s is damaged: its SHA-256 digest does not match the one GitHub "
                           "publishes. Run the command again." % asset.name)
    os.replace(part, dest)
    progress("Downloaded and checked%s: %s" % (" (SHA-256)" if asset.sha256 else " (size)", dest))
    return dest


def _is_tty() -> bool:
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


# ----------------------------------------------------------------------
# installing
# ----------------------------------------------------------------------

Run = Callable[..., "subprocess.CompletedProcess[Any]"]


def can_mount_appimages() -> bool:
    """AppImages mount themselves with FUSE; containers and some minimal systems have none."""
    return os.path.exists("/dev/fuse") and bool(shutil.which("fusermount") or shutil.which("fusermount3"))


def _install_linux(image: str, extract: bool, run: Run) -> str:
    os.chmod(image, 0o755)
    if not extract:
        return image
    folder = os.path.splitext(image)[0]
    if os.path.isfile(os.path.join(folder, "AppRun")):
        return folder
    _say("Unpacking the AppImage (this computer cannot mount it) ...")
    work = tempfile.mkdtemp(prefix=".unpack-", dir=os.path.dirname(image))
    try:
        result = run([image, "--appimage-extract"], cwd=work, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        unpacked = os.path.join(work, "squashfs-root")
        if result.returncode != 0 or not os.path.isdir(unpacked):
            raise InstallError("Unpacking %s failed: %s" % (image, _text(result.stderr)))
        os.replace(unpacked, folder)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _remove(image)  # the unpacked folder replaces it
    return folder


def _install_macos(dmg: str, tag: str, home: str, run: Run) -> str:
    target = os.path.join(home, "Applications", "FreeCAD %s.app" % tag)
    if os.path.isdir(target):
        return target
    mount = tempfile.mkdtemp(prefix="openfillet-freecad-")
    result = run(["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", mount, dmg],
                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        shutil.rmtree(mount, ignore_errors=True)
        raise InstallError("Opening the disk image %s failed: %s" % (dmg, _text(result.stderr)))
    try:
        apps = sorted(n for n in os.listdir(mount) if n.lower().endswith(".app"))
        if not apps:
            raise InstallError("The disk image %s holds no application." % dmg)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        _say("Copying %s to %s ..." % (apps[0], target))
        partial = target + ".partial"
        shutil.rmtree(partial, ignore_errors=True)
        copied = run(["ditto", os.path.join(mount, apps[0]), partial], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if copied.returncode != 0:
            shutil.rmtree(partial, ignore_errors=True)
            raise InstallError("Copying FreeCAD to %s failed: %s" % (target, _text(copied.stderr)))
        os.replace(partial, target)
    finally:
        run(["hdiutil", "detach", "-quiet", mount], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        shutil.rmtree(mount, ignore_errors=True)
    _remove(dmg)
    return target


def _install_windows(installer: str, run: Run, environ: Dict[str, str]) -> str:
    _say("Running FreeCAD's installer for this user only (it shows no window; this takes a few minutes) ...")
    env = dict(environ)
    # The installer asks for the highest rights the user has; for a per-user install it needs none, and
    # without this an administrator's account would be asked to confirm a rights elevation.
    env["__COMPAT_LAYER"] = "RunAsInvoker"
    result = run([installer, "/S", "/CurrentUser"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise InstallError("FreeCAD's installer stopped with exit code %s. Run %s yourself, or install FreeCAD "
                           "from %s." % (result.returncode, installer, freecad.DOWNLOAD_URL))
    _remove(installer)
    return os.path.join(environ.get("LOCALAPPDATA") or "", "Programs")


def _text(data: Any) -> str:
    if isinstance(data, bytes):
        data = data.decode("utf-8", "replace")
    return (data or "").strip()[-2000:] or "no details"


def install(tag: Optional[str] = None, folder: Optional[str] = None, extract: Optional[bool] = None,
            dry_run: bool = False, target: Optional[Target] = None, fetch: Fetch = _fetch_json,
            opener: Opener = _open_url, run: Run = subprocess.run, home: Optional[str] = None,
            environ: Optional[Dict[str, str]] = None, release: Optional[Release] = None,
            progress: Optional[Callable[[str], None]] = None) -> Optional[str]:
    """Download and install FreeCAD. Returns where it was installed (None for a dry run). ``progress``
    gets the download's progress lines (the first-run page shows them)."""
    say = progress or _say
    target = target or this_computer()
    environ = dict(os.environ) if environ is None else environ
    home = home or os.path.expanduser("~")
    folder = folder or freecad.downloads_dir("win32" if target.system == "windows" else target.system, environ)
    release = release or fetch_release(tag, fetch)
    asset = choose(release, target)
    dest = os.path.join(folder, asset.name)
    if target.system == "linux" and extract is None:
        extract = not can_mount_appimages()
    if dry_run:
        _say("FreeCAD %s for %s: %s (%s)\n  from %s\n  to %s%s" % (
            release.tag, target.label, asset.name, _mb(asset.size), asset.url, dest,
            "\n  (unpacked there: this computer cannot mount AppImages)" if extract else ""))
        return None
    if target.system == "linux":
        unpacked = os.path.splitext(dest)[0]
        if extract and os.path.isfile(os.path.join(unpacked, "AppRun")):
            _say("FreeCAD %s is already installed: %s" % (release.tag, unpacked))
            return unpacked
        image = download(asset, dest, opener, say)
        say("Installing FreeCAD %s ..." % release.tag)
        return _install_linux(image, bool(extract), run)
    if target.system == "darwin":
        app = os.path.join(home, "Applications", "FreeCAD %s.app" % release.tag)
        if os.path.isdir(app):
            _say("FreeCAD %s is already installed: %s" % (release.tag, app))
            return app
        dmg = download(asset, dest, opener, say)
        say("Installing FreeCAD %s in %s ..." % (release.tag, os.path.dirname(app)))
        return _install_macos(dmg, release.tag, home, run)
    installer = download(asset, dest, opener, say)
    say("Installing FreeCAD %s (this takes a few minutes) ..." % release.tag)
    return _install_windows(installer, run, environ)


# ----------------------------------------------------------------------
# the command
# ----------------------------------------------------------------------

def add_arguments(ap: Any) -> None:
    ap.add_argument("--version", dest="freecad_version", metavar="TAG",
                    help="the FreeCAD release to install, as tagged on GitHub (default: the latest stable release)")
    ap.add_argument("--dir", metavar="DIR", help="folder for the download (default: %s)" % freecad.downloads_dir())
    ap.add_argument("--extract", action="store_true",
                    help="Linux: unpack the AppImage instead of keeping it as one file (automatic without FUSE)")
    ap.add_argument("--if-missing", action="store_true", help="do nothing if a FreeCAD is already found")
    ap.add_argument("--status", action="store_true",
                    help="only say whether a FreeCAD is found (exit status 0) or not (exit status 1)")
    ap.add_argument("--dry-run", action="store_true", help="say what would be downloaded and where, then stop")


def remember(where: str) -> None:
    """Note the FreeCAD just installed in the install record, so ``openfillet uninstall`` can offer to
    remove it too. On Windows FreeCAD's installer picks the folder: the newest ``FreeCAD*`` in it."""
    from ..installation import note_freecad

    how = "download"
    if os.path.basename(where.rstrip("\\/")).lower() == "programs":
        how = "installer"
        folders = sorted(glob.glob(os.path.join(where, "FreeCAD*")), key=os.path.getmtime, reverse=True)
        where = folders[0] if folders else where
    note_freecad(where, how)


def found_engines() -> List[freecad.Engine]:
    return freecad.candidates()


def main(args: Any) -> int:
    if args.status or args.if_missing:
        engines = found_engines()
        if engines:
            _say("FreeCAD found: %s (%s)" % (engines[0].label, engines[0].source))
            return 0
        if args.status:
            _say("FreeCAD was not found. Install it with: %s" % freecad.INSTALL_COMMAND)
            return 1
    try:
        where = install(args.freecad_version, args.dir, True if args.extract else None, args.dry_run)
    except InstallError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if where is None:
        return 0
    remember(where)
    engines = [e for e in found_engines() if os.path.realpath(e.command[0]).startswith(os.path.realpath(where))]
    _say("FreeCAD is installed: %s" % where)
    if engines or sys.platform.startswith("win"):
        _say("Start OpenFillet with: openfillet")
    else:  # an unusual --dir is not searched: name it
        _say("Start OpenFillet with: openfillet --freecad \"%s\"" % where)
    return 0
