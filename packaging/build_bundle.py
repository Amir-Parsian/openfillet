"""Build OpenFillet's double-click installers: a Windows setup program, a macOS app in a disk image,
a Linux AppImage.

    python packaging/build_bundle.py --target linux-x86_64          # -> dist-bundle/OpenFillet-<v>-x86_64.AppImage
    python packaging/build_bundle.py --target macos-arm64           # -> dist-bundle/OpenFillet-<v>-macos-arm64.dmg
    python packaging/build_bundle.py --target windows-x86_64        # -> dist-bundle/OpenFillet-<v>-windows-x64-setup.exe

Each holds its own Python, so the user needs nothing else (FreeCAD is offered on the first start, see
openfillet/desktop/first_run.py). The Python comes from python-build-standalone (the relocatable
builds uv uses), pinned below and checked against the release's SHA-256 sums. The package goes in as
plain files, not frozen into an executable: FreeCAD, which runs as the engine, imports the same
``openfillet`` package from the same folder (desktop/engine.py's PACKAGE_ROOT), and the MCP server and
the command line run from it too. A ``.pth`` file puts the package's folder on the bundled Python's path,
and ``openfillet-bundle.json`` next to the package says which kind of install this is (see
openfillet/installation.py, which uninstalls it).

Build each target on its own system (the release workflow does): the disk image needs macOS's hdiutil,
the setup program Inno Setup's compiler (iscc) on Windows, the AppImage appimagetool (downloaded here).
``--stage-only`` stops after laying out the files, on any system.

The layout, with ROOT the AppDir, ``OpenFillet.app/Contents/Resources`` or the install folder:

    ROOT/python/                  the bundled Python
    ROOT/app/openfillet/          the package
    ROOT/app/openfillet-bundle.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PBS_REPO = "https://github.com/astral-sh/python-build-standalone"
PBS_RELEASE = "20261215"  # bump together: a release that has PYTHON_MINOR for every target
PYTHON_MINOR = "3.12"
APPIMAGETOOL = "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-%s.AppImage"
BUNDLE_ID = "io.github.amir-parsian.openfillet"

TARGETS = {
    "windows-x86_64": {"triple": "x86_64-pc-windows-msvc", "kind": "windows", "label": "windows-x64"},
    "macos-arm64": {"triple": "aarch64-apple-darwin", "kind": "macos", "label": "macos-arm64"},
    "macos-x86_64": {"triple": "x86_64-apple-darwin", "kind": "macos", "label": "macos-x86_64"},
    "linux-x86_64": {"triple": "x86_64-unknown-linux-gnu", "kind": "appimage", "label": "x86_64", "arch": "x86_64"},
    "linux-aarch64": {"triple": "aarch64-unknown-linux-gnu", "kind": "appimage", "label": "aarch64", "arch": "aarch64"},
}

# not needed by OpenFillet, left out to keep the download small
PRUNE_STDLIB = ("test", "idlelib", "turtledemo", "tkinter", "ensurepip", "lib2to3", "pydoc_data", "unittest/test")
PRUNE_SITE = ("pip", "setuptools", "wheel")


def say(text: str) -> None:
    print(text, flush=True)


def version() -> str:
    text = open(os.path.join(ROOT, "openfillet", "__init__.py"), encoding="utf-8").read()
    return re.search(r'^__version__ = "([^"]+)"', text, re.M).group(1)


def fetch(url: str, dest: str) -> str:
    if os.path.isfile(dest):
        return dest
    say("Downloading %s" % url)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "openfillet-build"})
    with urllib.request.urlopen(req, timeout=600) as resp, open(dest + ".part", "wb") as out:
        shutil.copyfileobj(resp, out, 1 << 20)
    os.replace(dest + ".part", dest)
    return dest


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def python_archive(triple: str, cache: str, release: str = PBS_RELEASE, minor: str = PYTHON_MINOR) -> str:
    """The python-build-standalone archive for ``triple``, downloaded and checked."""
    sums = fetch("%s/releases/download/%s/SHA256SUMS" % (PBS_REPO, release), os.path.join(cache, release, "SHA256SUMS"))
    pattern = re.compile(r"^([0-9a-f]{64})\s+(cpython-%s\.\d+\+%s-%s-install_only_stripped\.tar\.gz)$"
                         % (re.escape(minor), release, re.escape(triple)))
    for line in open(sums, encoding="utf-8").read().splitlines():
        m = pattern.match(line.strip())
        if m:
            digest, name = m.groups()
            path = fetch("%s/releases/download/%s/%s" % (PBS_REPO, release, name), os.path.join(cache, release, name))
            if sha256(path) != digest:
                os.remove(path)
                raise SystemExit("%s does not match its SHA-256 sum; run again" % name)
            return path
    raise SystemExit("python-build-standalone %s has no Python %s for %s" % (release, minor, triple))


def _safe_members(tf: tarfile.TarFile, dest: str):
    dest = os.path.realpath(dest)
    for m in tf.getmembers():
        target = os.path.realpath(os.path.join(dest, m.name))
        if not (target == dest or target.startswith(dest + os.sep)):
            raise SystemExit("unsafe path in the archive: %s" % m.name)
        yield m


def unpack_python(archive: str, root: str) -> str:
    """Unpack to ``root/python`` and prune it; returns its site-packages folder."""
    with tarfile.open(archive, "r:gz") as tf:
        tf.extractall(root, members=_safe_members(tf, root))  # the archive's top folder is python/
    python = os.path.join(root, "python")
    # by python.exe, not by a "Lib" folder: where upper and lower case are the same (macOS, Windows), "lib" is one too
    if os.path.isfile(os.path.join(python, "python.exe")):  # Windows
        stdlib = os.path.join(python, "Lib")
        site = os.path.join(stdlib, "site-packages")
        for name in ("tcl", os.path.join("DLLs", "_tkinter.pyd"), os.path.join("DLLs", "tcl86t.dll"),
                     os.path.join("DLLs", "tk86t.dll")):
            _remove(os.path.join(python, name))
    else:
        stdlib = [os.path.join(python, "lib", n) for n in os.listdir(os.path.join(python, "lib"))
                  if re.match(r"python3\.\d+$", n)][0]
        site = os.path.join(stdlib, "site-packages")
        for name in os.listdir(os.path.join(python, "lib")):
            if re.match(r"(tcl|tk|itcl|thread)\d", name):
                _remove(os.path.join(python, "lib", name))
        _remove(os.path.join(stdlib, "lib-dynload"), only=lambda n: n.startswith("_tkinter"))
    for name in PRUNE_STDLIB:
        _remove(os.path.join(stdlib, name))
    if os.path.isdir(site):
        for name in os.listdir(site):
            if name.split("-")[0].split(".")[0] in PRUNE_SITE:
                _remove(os.path.join(site, name))
    os.makedirs(site, exist_ok=True)
    return site


def _remove(path: str, only=None) -> None:
    if only is not None:
        if os.path.isdir(path):
            for n in os.listdir(path):
                if only(n):
                    _remove(os.path.join(path, n))
        return
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


def copy_package(root: str, kind: str, site: str, source: str = ROOT) -> str:
    app = os.path.join(root, "app")
    _remove(app)
    shutil.copytree(os.path.join(source, "openfillet"), os.path.join(app, "openfillet"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    with open(os.path.join(app, "openfillet-bundle.json"), "w", encoding="utf-8") as fh:
        json.dump({"kind": kind, "version": version(), "python": PYTHON_MINOR, "python_build": PBS_RELEASE}, fh,
                  indent=2)
        fh.write("\n")
    # site.py joins each line of a .pth file to the site-packages folder, so a relative path keeps
    # working wherever the bundle is put
    with open(os.path.join(site, "openfillet-app.pth"), "w", encoding="utf-8") as fh:
        fh.write(os.path.relpath(app, site).replace(os.sep, "/") + "\n")
    return app


def write_script(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def python_exe(root: str) -> str:
    if os.path.isfile(os.path.join(root, "python", "python.exe")):
        return os.path.join(root, "python", "python.exe")
    return os.path.join(root, "python", "bin", "python3")


def compile_package(root: str) -> None:
    """Byte-compile the package and the standard library with the bundled Python, when it runs here (built on
    its own system).

    All of it, and "unchecked": Python then never writes or renews a .pyc in the installed app, whatever
    copying did to the files' dates. A changed file would break the macOS app's signature."""
    exe = python_exe(root)
    try:
        subprocess.run([exe, "-I", "-m", "compileall", "-q", "-f", "--invalidation-mode", "unchecked-hash",
                        os.path.join(root, "app"), os.path.join(root, "python")], check=True, stdout=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        say("(not byte-compiled: the bundled Python does not run on this system)")


# ----------------------------------------------------------------------
# the three kinds
# ----------------------------------------------------------------------

# Everything starts the bundled Python with -I (isolated): neither the user's own Python settings and packages
# nor the files of the folder it is started in (a json.py, an OpenFillet checkout) can take the place of its own.
APPRUN = """#!/bin/sh
# OpenFillet AppImage: without arguments the desktop app, with arguments the openfillet command
# (./OpenFillet.AppImage mcp, ... uninstall, ... --help).
HERE=$(dirname "$(readlink -f "$0")")
unset PYTHONHOME PYTHONPATH
exec "$HERE/python/bin/python3" -I -m openfillet "$@"
"""

MAC_MAIN = """#!/bin/sh
# OpenFillet.app: the desktop app. Finder may pass -psn_... arguments, so none are passed on.
HERE=$(cd "$(dirname "$0")/.." && pwd)
unset PYTHONHOME PYTHONPATH
exec "$HERE/Resources/python/bin/python3" -I -m openfillet.desktop.launcher
"""

MAC_CLI = """#!/bin/sh
# The openfillet command inside OpenFillet.app (for a terminal, scripts and AI apps).
HERE=$(cd "$(dirname "$0")/.." && pwd)
unset PYTHONHOME PYTHONPATH
exec "$HERE/python/bin/python3" -I -m openfillet "$@"
"""

WIN_CLI = '@"%~dp0..\\python\\python.exe" -I -m openfillet %*\r\n'


def build_appimage(target: dict, work: str, out: str, archive: str, stage_only: bool) -> str:
    appdir = os.path.join(work, "OpenFillet.AppDir")
    _remove(appdir)
    os.makedirs(appdir)
    site = unpack_python(archive, appdir)
    copy_package(appdir, "appimage", site)
    compile_package(appdir)
    write_script(os.path.join(appdir, "AppRun"), APPRUN)
    shutil.copyfile(os.path.join(HERE, "icons", "openfillet.png"), os.path.join(appdir, "openfillet.png"))
    os.symlink("openfillet.png", os.path.join(appdir, ".DirIcon"))
    sys.path.insert(0, ROOT)
    from openfillet.installation import desktop_entry_text

    entry = desktop_entry_text(["AppRun"], "openfillet").replace("Exec=AppRun", "Exec=OpenFillet")
    with open(os.path.join(appdir, "openfillet.desktop"), "w", encoding="utf-8") as fh:
        fh.write(entry)
    if stage_only:
        return appdir
    tool = fetch(APPIMAGETOOL % target["arch"], os.path.join(work, "..", "cache", "appimagetool-%s.AppImage" % target["arch"]))
    os.chmod(tool, 0o755)
    image = os.path.join(out, "OpenFillet-%s-%s.AppImage" % (version(), target["label"]))
    env = dict(os.environ, ARCH=target["arch"], APPIMAGE_EXTRACT_AND_RUN="1")
    subprocess.run([tool, "--no-appstream", appdir, image], check=True, env=env)
    return image


def build_macos(target: dict, work: str, out: str, archive: str, stage_only: bool) -> str:
    app = os.path.join(work, "OpenFillet.app")
    _remove(app)
    contents = os.path.join(app, "Contents")
    resources = os.path.join(contents, "Resources")
    os.makedirs(resources)
    site = unpack_python(archive, resources)
    copy_package(resources, "macos", site)
    compile_package(resources)
    write_script(os.path.join(contents, "MacOS", "OpenFillet"), MAC_MAIN)
    write_script(os.path.join(resources, "bin", "openfillet"), MAC_CLI)
    shutil.copyfile(os.path.join(HERE, "icons", "openfillet.icns"), os.path.join(resources, "OpenFillet.icns"))
    info = {
        "CFBundleName": "OpenFillet", "CFBundleDisplayName": "OpenFillet", "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": "OpenFillet", "CFBundleIconFile": "OpenFillet", "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version(), "CFBundleVersion": version(),
        "LSMinimumSystemVersion": "11.0", "NSHighResolutionCapable": True,
        # the window is a browser app window; this process only runs the engine, so it keeps out of the Dock
        "LSUIElement": True,
        "LSApplicationCategoryType": "public.app-category.graphics-design",
        "NSHumanReadableCopyright": "MIT License",
    }
    with open(os.path.join(contents, "Info.plist"), "wb") as fh:
        plistlib.dump(info, fh)
    if stage_only or sys.platform != "darwin":
        return app
    identity = os.environ.get("MACOS_SIGN_IDENTITY") or "-"  # "-": ad hoc, which Apple silicon needs at least
    if identity == "-":
        command = ["codesign", "--force", "--deep", "--timestamp=none", "-s", "-", app]
    else:  # Developer ID, for notarization: the hardened runtime, with what Python needs under it
        command = ["codesign", "--force", "--deep", "--options", "runtime", "--timestamp", "--entitlements",
                   os.path.join(HERE, "macos", "entitlements.plist"), "-s", identity, app]
    subprocess.run(command, check=True)
    folder = os.path.join(work, "dmg")
    _remove(folder)
    os.makedirs(folder)
    subprocess.run(["ditto", app, os.path.join(folder, "OpenFillet.app")], check=True)
    os.symlink("/Applications", os.path.join(folder, "Applications"))
    dmg = os.path.join(out, "OpenFillet-%s-%s.dmg" % (version(), target["label"]))
    _remove(dmg)
    subprocess.run(["hdiutil", "create", "-volname", "OpenFillet", "-srcfolder", folder, "-ov", "-format", "UDZO",
                    dmg], check=True)
    return dmg


def build_windows(target: dict, work: str, out: str, archive: str, stage_only: bool) -> str:
    stage = os.path.join(work, "OpenFillet")
    _remove(stage)
    os.makedirs(stage)
    site = unpack_python(archive, stage)
    copy_package(stage, "windows", site)
    compile_package(stage)
    os.makedirs(os.path.join(stage, "bin"))
    with open(os.path.join(stage, "bin", "openfillet.cmd"), "w", encoding="ascii", newline="") as fh:
        fh.write(WIN_CLI)
    shutil.copyfile(os.path.join(HERE, "icons", "openfillet.ico"), os.path.join(stage, "openfillet.ico"))
    if stage_only:
        return stage
    iscc = shutil.which("iscc") or next((p for p in (r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
                                                     r"C:\Program Files\Inno Setup 6\ISCC.exe") if os.path.isfile(p)), None)
    if not iscc:
        raise SystemExit("Inno Setup's compiler (iscc) was not found: install Inno Setup 6")
    name = "OpenFillet-%s-%s-setup" % (version(), target["label"])
    subprocess.run([iscc, "/Q", "/DVersion=%s" % version(), "/DStage=%s" % stage, "/DOutputDir=%s" % out,
                    "/DOutputName=%s" % name, "/DIcon=%s" % os.path.join(HERE, "icons", "openfillet.ico"),
                    os.path.join(HERE, "windows", "openfillet.iss")], check=True)
    return os.path.join(out, name + ".exe")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", required=True, choices=sorted(TARGETS))
    ap.add_argument("--out", default=os.path.join(ROOT, "dist-bundle"), help="where the installer goes")
    ap.add_argument("--work", default=os.path.join(ROOT, "build", "bundle"), help="scratch folder")
    ap.add_argument("--python-archive", help="a python-build-standalone install_only archive to use instead of "
                                             "downloading the pinned one")
    ap.add_argument("--stage-only", action="store_true", help="lay out the files, build no installer")
    args = ap.parse_args(argv)
    target = TARGETS[args.target]
    work = os.path.join(os.path.abspath(args.work), args.target)
    out = os.path.abspath(args.out)
    os.makedirs(work, exist_ok=True)
    os.makedirs(out, exist_ok=True)
    archive = args.python_archive or python_archive(target["triple"], os.path.join(os.path.abspath(args.work), "cache"))
    build = {"appimage": build_appimage, "macos": build_macos, "windows": build_windows}[target["kind"]]
    result = build(target, work, out, archive, args.stage_only)
    say(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
