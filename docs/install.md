# Installing OpenFillet

OpenFillet is a Python package that needs nothing but the Python standard library, plus FreeCAD as its
CAD engine. Everything below installs for the current user only and never needs administrator rights.

## The one-line installers

Linux and macOS:

```bash
curl -LsSf https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.sh | sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.ps1 | iex"
```

What they do, in order:

1. **Find a Python 3.8 or newer**: `$OPENFILLET_PYTHON`, then `python3`/`python` (`py -3` on Windows),
   then the Python inside a FreeCAD installation. With uv, no Python is needed: uv brings its own.
2. **Install OpenFillet** the first way that works:
   - `pipx install openfillet` if pipx is installed;
   - `uv tool install openfillet` if uv is installed;
   - a private virtual environment in `~/.local/share/openfillet/app/venv`
     (`%LOCALAPPDATA%\openfillet\app\venv`);
   - without `venv`/`pip` (Debian and Ubuntu leave them out of the default Python): the package's files,
     downloaded from PyPI and checked against PyPI's SHA-256 digest, unpacked into
     `~/.local/share/openfillet/app/lib` and run by that Python. This also works with FreeCAD's Python.

   Until a release is on PyPI, a failed PyPI install falls back to the source on GitHub
   (`main.zip` of this repository).
3. **Put `openfillet` on your PATH**: pipx and uv use their own folder; otherwise the launchers
   `openfillet` and `openfillet-app` go to `~/.local/bin` (`%USERPROFILE%\.local\bin`). If that folder
   is not on your PATH, it is added to `~/.profile` (and `~/.bashrc`, `~/.zshrc` if you have them; on
   macOS `~/.zshrc` is created) or to your user PATH on Windows. On Windows, "OpenFillet" is also added
   to the Start menu.
4. **Look for FreeCAD** (`openfillet install-freecad --status`). If none is found and you are at a
   terminal, it shows what it would download and asks. Yes installs FreeCAD:
   - Linux: `openfillet install-freecad` (the official AppImage, see below);
   - macOS: `brew install --cask freecad` if you have Homebrew, else `openfillet install-freecad`;
   - Windows: `winget install FreeCAD.FreeCAD` if you have winget, else `openfillet install-freecad`.

   Without a terminal (for example in a script), nothing is asked and FreeCAD is not installed unless
   `OPENFILLET_INSTALL_FREECAD=yes`.

Running an installer again upgrades OpenFillet in place; it does not add PATH lines twice, and it never
replaces an `openfillet` launcher it did not write. The script is read completely before anything runs,
so a download cut short does nothing.

### Options

Set these environment variables before the command (for `curl ... | sh`, put them in front of `sh`:
`curl -LsSf .../install.sh | OPENFILLET_INSTALL_FREECAD=no sh`):

| Variable | Meaning |
|---|---|
| `OPENFILLET_SPEC` | what to install: a PyPI requirement (default `openfillet`, or for example `openfillet==0.3.0`), a wheel file, a source folder or a URL |
| `OPENFILLET_METHOD` | `pipx`, `uv`, `venv` or `files`; several, separated by spaces, are tried in order |
| `OPENFILLET_PYTHON` | the Python to use |
| `OPENFILLET_HOME` | folder for the private environment (default `~/.local/share/openfillet/app`) |
| `OPENFILLET_BIN_DIR` | folder for the launchers (default `~/.local/bin`) |
| `OPENFILLET_INSTALL_FREECAD` | `yes`, `no` or `ask` (default: ask at a terminal, otherwise no) |
| `OPENFILLET_NO_MODIFY_PATH` | `1` leaves your shell's startup files (or your Windows PATH) alone |

## pipx, uv or pip

```bash
pipx install openfillet          # or: uv tool install openfillet
pipx install "openfillet[window]"   # with pywebview, for a native window instead of a browser app window
pip install openfillet           # into an environment of your choice
```

Upgrade with `pipx upgrade openfillet` or `uv tool upgrade openfillet` (or run the installer again).

## FreeCAD: `openfillet install-freecad`

```bash
openfillet install-freecad             # the latest stable release
openfillet install-freecad --dry-run   # only say what would be downloaded, and where
openfillet install-freecad --status    # is a FreeCAD found? (exit status 0 or 1)
openfillet install-freecad --if-missing --version 1.0.2
```

It asks GitHub for FreeCAD's latest stable release (`api.github.com/repos/FreeCAD/FreeCAD/releases/latest`;
weekly builds and release candidates are skipped), picks the file for this computer and checks the
download against the size and SHA-256 digest GitHub lists for it. Then:

| System | File | Installed to |
|---|---|---|
| Linux (x86_64, aarch64) | `FreeCAD_<version>-Linux-<arch>.AppImage` | `~/.local/share/openfillet/freecad/` (`$XDG_DATA_HOME`); unpacked there into a folder when the computer cannot mount AppImages (no FUSE, as in most containers), or with `--extract` |
| macOS (Apple silicon, Intel) | `FreeCAD_<version>-macOS<N>-<arch>.dmg`, the build for the newest macOS yours runs | `~/Applications/FreeCAD <version>.app` |
| Windows | `FreeCAD_<version>-Windows-x86_64-installer.exe` | run silently for the current user only (`/S /CurrentUser`), normally into `%LOCALAPPDATA%\Programs` |

The desktop app looks in all of these places. If you start `openfillet` in a terminal and no FreeCAD
is found, it offers this download itself and then carries on; without a terminal (a desktop shortcut)
its message names the command. A FreeCAD release is several hundred MB; GitHub allows 60 anonymous API
requests an hour, which is plenty for this.

## Uninstalling

- pipx: `pipx uninstall openfillet`; uv: `uv tool uninstall openfillet`.
- The installer's own environment: delete `~/.local/share/openfillet/app` and the launchers
  `~/.local/bin/openfillet` and `openfillet-app` (on Windows `%LOCALAPPDATA%\openfillet\app`,
  `%USERPROFILE%\.local\bin\openfillet.cmd` and `openfillet-app.cmd`, and the Start menu entry), and
  the line marked `# added by the OpenFillet installer` in your shell's startup files.
- FreeCAD installed by `openfillet install-freecad`: `~/.local/share/openfillet/freecad` on Linux,
  `~/Applications/FreeCAD <version>.app` on macOS, Settings → Apps on Windows.
- Your settings (`~/.config/openfillet`) and projects (`~/.local/share/openfillet/projects`) are kept
  unless you delete them.

## The benchmark

`openfillet bench` needs the task files in `bench/`, which are not part of the package: run it from a
clone of this repository (see [benchmark.md](benchmark.md)).
