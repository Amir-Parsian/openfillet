# Installing, updating and uninstalling OpenFillet

This page is about the desktop app and the `openfillet` command. The chat panel inside FreeCAD's own
window is a separate install: see [The FreeCAD add-on](addon-panel.md).

- [Install](#install)
- [Update](#update)
- [Uninstall](#uninstall)
- [What the installer does](#what-the-installer-does), and its [options](#options)
- [FreeCAD: `openfillet install-freecad`](#freecad-openfillet-install-freecad)
- [Programs for the analyses and for printing](#programs-for-the-analyses-and-for-printing) (optional)

## Install

You need:

- Linux, macOS or Windows.
- Python 3.8 or newer, or [uv](https://docs.astral.sh/uv/). OpenFillet uses nothing but the Python
  standard library. If you have neither but FreeCAD is installed, the installer uses FreeCAD's own Python.
- [FreeCAD](https://www.freecad.org/downloads.php) 0.21 or newer as the CAD engine (1.0 or newer
  recommended). If you don't have it, the installer offers to download it.

Everything installs for the current user only and never needs administrator rights.

**1. Run the installer.** Linux and macOS:

```bash
curl -LsSf https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.sh | sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.ps1 | iex"
```

If no FreeCAD is found, it shows what it would download and asks first.

**2. Start OpenFillet.** Open a new terminal (the installer may have added a folder to your PATH) and run:

```bash
openfillet
```

On Windows, "OpenFillet" is also in the Start menu.

**3. If it does not start**, this shows which FreeCAD the app finds and whether it runs:

```bash
openfillet --check
```

Without FreeCAD, get it with `openfillet install-freecad` ([below](#freecad-openfillet-install-freecad)).
Next: [set up a model](../README.md#set-up-a-model).

### With pipx, uv or pip instead

```bash
pipx install openfillet          # or: uv tool install openfillet
pipx install "openfillet[window]"   # with pywebview, for a native window instead of a browser app window
pip install openfillet           # into an environment of your choice
```

Then, if you have no FreeCAD yet:

```bash
openfillet install-freecad
```

## Update

Run the installer again: it upgrades OpenFillet in place and keeps your settings and projects. If you
installed with pipx, uv or pip yourself:

```bash
pipx upgrade openfillet          # or: uv tool upgrade openfillet
pip install --upgrade openfillet
```

## Uninstall

Step 1 removes the program. Steps 2 to 4 remove what is left around it; each is optional.

### 1. Remove OpenFillet

How depends on what installed it. The installer names the way it chose (`with pipx ...`, `with uv ...`,
`with venv ...` or `with files ...`). If you no longer know, the middle column tells you:

| Installed with | How to tell | Remove it with |
|---|---|---|
| pipx | `pipx list` names `openfillet` | `pipx uninstall openfillet` |
| uv | `uv tool list` names `openfillet` | `uv tool uninstall openfillet` |
| the installer's own environment (`venv` or `files`) | the folder `~/.local/share/openfillet/app` (`%LOCALAPPDATA%\openfillet\app` on Windows) exists | the commands below |
| pip | `pip show openfillet` in that environment | `pip uninstall openfillet` |

The installer's own environment, on Linux and macOS:

```bash
rm -rf ~/.local/share/openfillet/app
rm -f ~/.local/bin/openfillet ~/.local/bin/openfillet-app
```

On Windows (PowerShell):

```powershell
Remove-Item -Recurse -Force "$env:LOCALAPPDATA\openfillet\app"
Remove-Item "$env:USERPROFILE\.local\bin\openfillet.cmd", "$env:USERPROFILE\.local\bin\openfillet-app.cmd"
```

If you set `OPENFILLET_HOME`, `OPENFILLET_BIN_DIR` or `XDG_DATA_HOME` when you installed, the folders are
the ones you chose.

### 2. Remove what the installer added

Skip this if you ran `pipx install`, `uv tool install` or `pip install` yourself.

**The Start menu entry** (Windows, whichever way the installer chose):

```powershell
Remove-Item "$([Environment]::GetFolderPath('Programs'))\OpenFillet.lnk"
```

**The PATH entry.** You can leave it: it only puts `~/.local/bin` (or pipx's or uv's folder) on your
PATH, and other tools use that folder too. To remove it:

- Linux and macOS: the installer added one line to `~/.profile`, and to `~/.bashrc` and `~/.zshrc` where
  they exist. This names the files that have it:

  ```bash
  grep -l "added by the OpenFillet installer" ~/.profile ~/.bashrc ~/.zshrc 2>/dev/null
  ```

  Open each one and delete the line that ends with `# added by the OpenFillet installer`.
- Windows: open **Edit environment variables for your account** from the Start menu, edit **Path** and
  remove the entry that ends with `\.local\bin`.

### 3. Remove FreeCAD

Only if OpenFillet installed FreeCAD for you and you don't use it otherwise.

| How FreeCAD was installed | Remove it with |
|---|---|
| `openfillet install-freecad` on Linux | `rm -rf ~/.local/share/openfillet/freecad` |
| `openfillet install-freecad` on macOS | move `~/Applications/FreeCAD <version>.app` to the Trash |
| `openfillet install-freecad` on Windows | **Settings → Apps → Installed apps → FreeCAD → Uninstall** |
| Homebrew (the installer uses it on macOS when you have it) | `brew uninstall --cask freecad` |
| winget (the installer uses it on Windows when you have it) | `winget uninstall FreeCAD.FreeCAD` |

### 4. Delete your settings, projects and keys

Uninstalling keeps these, so a later install finds them again. **The projects folder holds your models,
uploads and conversations: copy what you want to keep before you delete it.**

| What | Linux and macOS | Windows |
|---|---|---|
| Settings | `~/.config/openfillet` | `%APPDATA%\openfillet` |
| Projects | `~/.local/share/openfillet/projects` | `%LOCALAPPDATA%\openfillet\projects` |
| Cache (the FreeCAD found last time, unpacked slicer AppImages) | `~/.cache/openfillet` | `%LOCALAPPDATA%\openfillet\cache` |

To remove all of it, and anything left of steps 1 and 3, on Linux and macOS:

```bash
rm -rf ~/.config/openfillet ~/.local/share/openfillet ~/.cache/openfillet
```

On Windows (PowerShell):

```powershell
Remove-Item -Recurse -Force "$env:APPDATA\openfillet", "$env:LOCALAPPDATA\openfillet"
```

If you used `--config`, `--data`, `OPENFILLET_CONFIG`, `OPENFILLET_DATA`, `OPENFILLET_CACHE` or the
`XDG_*_HOME` variables, the files are where you pointed them. An app window opened in a snap browser keeps
its profile in `~/snap/<browser>/common/openfillet-*`.

**API keys** are in your system's secure storage, not in these folders:

- Linux: `secret-tool clear service openfillet`
- macOS: open **Keychain Access**, search for `openfillet` and delete the items it finds.
- Windows: open **Credential Manager → Windows Credentials** and remove the entries that start with
  `openfillet:`.

Where there is no secure storage, the keys are in the settings file and go with it.

**MCP clients.** If you added OpenFillet to an MCP client, remove it there too: `claude mcp remove freecad`
for Claude Code, or delete the `freecad` entry from the client's configuration file.

### The FreeCAD add-on

The add-on is removed in FreeCAD, not by the steps above: see
[Update or remove the add-on](addon-panel.md#update-or-remove-the-add-on).

## What the installer does

In order:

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
| `OPENFILLET_SPEC` | what to install: a PyPI requirement (default `openfillet`, or for example `openfillet==0.5.0`), a wheel file, a source folder or a URL |
| `OPENFILLET_METHOD` | `pipx`, `uv`, `venv` or `files`; several, separated by spaces, are tried in order |
| `OPENFILLET_PYTHON` | the Python to use |
| `OPENFILLET_HOME` | folder for the private environment (default `~/.local/share/openfillet/app`) |
| `OPENFILLET_BIN_DIR` | folder for the launchers (default `~/.local/bin`) |
| `OPENFILLET_INSTALL_FREECAD` | `yes`, `no` or `ask` (default: ask at a terminal, otherwise no) |
| `OPENFILLET_NO_MODIFY_PATH` | `1` leaves your shell's startup files (or your Windows PATH) alone |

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
requests an hour, which is plenty for this. To remove it again, see
[Uninstall, step 3](#3-remove-freecad).

## Programs for the analyses and for printing

Modelling, drawings, CNC toolpaths, the dynamic simulation, hands-on mode, the hand calculations, cost
estimates and rendered pictures need nothing but FreeCAD. A few tools run another program that you install
yourself, only if you want what it does:

| Program | What for | How to install it |
|---|---|---|
| Gmsh and CalculiX | Stress of one part or several, vibration, heat transfer, topology optimisation | Included with the FreeCAD AppImage and the Windows and macOS downloads; otherwise see [Installing Gmsh and CalculiX](fem.md#installing-gmsh-and-calculix) |
| OpenFOAM (openfoam.com, v1912 or newer) | Flow analysis (CFD) | [Installing OpenFOAM](cfd.md#installing-openfoam) |
| PrusaSlicer, OrcaSlicer, Bambu Studio, ElegooSlicer or CuraEngine | G-code for 3D printing (`slice_for_print`); without one it gives a rough estimate | [Supported slicers](printing.md#supported-slicers) |

They run on your computer, without a network. A tool that needs a program it cannot find says so and how
to install it.

## The benchmark

The benchmark's tasks are part of the package, so `openfillet bench` works from an installed OpenFillet
(see [benchmark.md](benchmark.md)). Only the recorded cassettes in `bench/cassettes` need a clone of this
repository.
