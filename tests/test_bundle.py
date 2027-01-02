"""The double-click installers' layout (packaging/build_bundle.py --stage-only), with a small stand-in for
python-build-standalone's archive: the package as plain files, the .pth file that finds it, the marker
that tells `openfillet uninstall` what kind of install it is, and the launchers."""

import io
import json
import os
import plistlib
import sys
import tarfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "packaging"))

import build_bundle  # noqa: E402


def fake_archive(path, windows):
    files = (["python/python.exe", "python/pythonw.exe", "python/Lib/os.py", "python/Lib/test/x.py",
              "python/Lib/site-packages/pip/__init__.py", "python/tcl/tk.tcl"] if windows else
             ["python/bin/python3", "python/lib/python3.12/os.py", "python/lib/python3.12/tkinter/__init__.py",
              "python/lib/python3.12/site-packages/pip/__init__.py", "python/lib/tcl8.6/init.tcl",
              "python/lib/python3.12/lib-dynload/_tkinter.so", "python/lib/python3.12/lib-dynload/_ssl.so"])
    with tarfile.open(path, "w:gz") as tf:
        for name in files:
            data = b"x"
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


@pytest.mark.parametrize("target", ["linux-x86_64", "macos-arm64", "windows-x86_64"])
def test_stage(tmp_path, target):
    windows = target.startswith("windows")
    archive = fake_archive(str(tmp_path / "python.tar.gz"), windows)
    work = tmp_path / "work"
    assert build_bundle.main(["--target", target, "--stage-only", "--python-archive", archive, "--work", str(work),
                              "--out", str(tmp_path / "out")]) == 0
    stage = work / target / {"linux-x86_64": "OpenFillet.AppDir", "macos-arm64": "OpenFillet.app/Contents/Resources",
                             "windows-x86_64": "OpenFillet"}[target]
    app = stage / "app"
    assert (app / "openfillet" / "cli.py").is_file()
    assert not list(app.rglob("__pycache__"))
    marker = json.loads((app / "openfillet-bundle.json").read_text())
    assert marker["kind"] == {"linux-x86_64": "appimage", "macos-arm64": "macos", "windows-x86_64": "windows"}[target]
    site = stage / "python" / ("Lib/site-packages" if windows else "lib/python3.12/site-packages")
    pth = (site / "openfillet-app.pth").read_text().strip()
    assert os.path.normpath(os.path.join(str(site), pth)) == str(app)
    assert not (site / "pip").exists()  # pruned
    if windows:
        assert not (stage / "python" / "Lib" / "test").exists() and not (stage / "python" / "tcl").exists()
        assert (stage / "bin" / "openfillet.cmd").read_text().startswith('@"%~dp0..\\python\\python.exe" -I -m openfillet')
        assert (stage / "openfillet.ico").is_file()
    else:
        lib = stage / "python" / "lib"
        assert not (lib / "tcl8.6").exists() and not (lib / "python3.12" / "tkinter").exists()
        assert sorted(os.listdir(str(lib / "python3.12" / "lib-dynload"))) == ["_ssl.so"]
    if target == "linux-x86_64":
        assert " -I -m openfillet " in (stage / "AppRun").read_text() and os.access(str(stage / "AppRun"), os.X_OK)
        assert "Exec=OpenFillet" in (stage / "openfillet.desktop").read_text()
        assert (stage / "openfillet.png").is_file()
    if target == "macos-arm64":
        contents = stage.parent
        info = plistlib.loads((contents / "Info.plist").read_bytes())
        assert info["CFBundleExecutable"] == "OpenFillet" and info["CFBundleShortVersionString"] == build_bundle.version()
        assert " -I -m openfillet.desktop.launcher" in (contents / "MacOS" / "OpenFillet").read_text()
        assert " -I -m openfillet " in (stage / "bin" / "openfillet").read_text()


def test_the_python_is_told_apart_where_case_does_not_matter(tmp_path, monkeypatch):
    """macOS finds the folder "lib" as "Lib" too, which is where Python for Windows keeps its library."""
    real = os.path.isdir

    def isdir(path):
        folder, name = os.path.split(str(path))
        return real(path) or real(folder) and any(
            n.lower() == name.lower() and real(os.path.join(folder, n)) for n in os.listdir(folder))

    monkeypatch.setattr(os.path, "isdir", isdir)
    site = build_bundle.unpack_python(fake_archive(str(tmp_path / "python.tar.gz"), False), str(tmp_path / "root"))
    assert site == str(tmp_path / "root" / "python" / "lib" / "python3.12" / "site-packages")
    assert not (tmp_path / "root" / "python" / "lib" / "tcl8.6").exists()  # and it is made smaller


def test_the_installation_is_recognised(tmp_path):
    """What uninstall and mcp-setup make of the staged AppImage."""
    from openfillet import installation
    from openfillet.mcp import clients

    archive = fake_archive(str(tmp_path / "python.tar.gz"), False)
    build_bundle.main(["--target", "linux-x86_64", "--stage-only", "--python-archive", archive,
                       "--work", str(tmp_path / "w"), "--out", str(tmp_path / "o")])
    app = str(tmp_path / "w" / "linux-x86_64" / "OpenFillet.AppDir" / "app")
    found = installation.detect({}, app, {"APPIMAGE": "/home/me/OpenFillet.AppImage"})
    assert found.method == "appimage" and found.where == "/home/me/OpenFillet.AppImage"
    assert clients.server_command({"APPIMAGE": "/home/me/OpenFillet.AppImage"}, "/x/python3", app)[0] == \
        "/home/me/OpenFillet.AppImage"


def test_the_pinned_python_is_named_in_the_sums(tmp_path, monkeypatch):
    sums = tmp_path / "cache" / build_bundle.PBS_RELEASE / "SHA256SUMS"
    sums.parent.mkdir(parents=True)
    name = "cpython-3.12.16+%s-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz" % build_bundle.PBS_RELEASE
    data = b"archive"
    import hashlib

    sums.write_text("%s  %s\n%s  cpython-3.12.16+%s-x86_64-unknown-linux-gnu-install_only.tar.gz\n"
                    % (hashlib.sha256(data).hexdigest(), name, "0" * 64, build_bundle.PBS_RELEASE))
    (sums.parent / name).write_bytes(data)
    got = build_bundle.python_archive("x86_64-unknown-linux-gnu", str(tmp_path / "cache"))
    assert os.path.basename(got) == name
    (sums.parent / name).write_bytes(b"tampered")
    with pytest.raises(SystemExit, match="SHA-256"):
        build_bundle.python_archive("x86_64-unknown-linux-gnu", str(tmp_path / "cache"))
