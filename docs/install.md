# Installing, updating and uninstalling OpenFillet

This page is about the desktop app and the `openfillet` command. The chat panel inside FreeCAD's own
window is a separate install: see [The FreeCAD add-on](addon-panel.md).

- [Install](#install): [download the installer](#download-the-installer) or [from a terminal](#from-a-terminal)
- [Update](#update)
- [Uninstall](#uninstall): [the easy way](#the-easy-way), [`openfillet uninstall`](#openfillet-uninstall),
  [the uninstall script](#the-uninstall-script) or [by hand](#by-hand)
- [Use OpenFillet in other AI apps (MCP)](#use-openfillet-in-other-ai-apps-mcp)
- [What the installer does](#what-the-installer-does), and its [options](#options)
- [FreeCAD: `openfillet install-freecad`](#freecad-openfillet-install-freecad)
- [If it says `CERTIFICATE_VERIFY_FAILED`](#if-it-says-certificate_verify_failed)
- [Programs for the analyses and for printing](#programs-for-the-analyses-and-for-printing) (optional)

## Install

### Download the installer

For most people. Nothing else is needed: the installer brings its own Python, and OpenFillet offers to
install FreeCAD, its CAD engine, the first time it starts.

1. Open the [latest release](https://github.com/Amir-Parsian/openfillet/releases/latest) and download
   the file for your computer:

   | Computer | File |
   |---|---|
   | Windows | `OpenFillet-<version>-windows-x64-setup.exe` |
   | Mac with Apple silicon (M1 and later) | `OpenFillet-<version>-macos-arm64.dmg` |
   | Mac with an Intel processor | `OpenFillet-<version>-macos-x86_64.dmg` |
   | Linux | `OpenFillet-<version>-x86_64.AppImage` (`-aarch64` for ARM) |

2. Install it:
   - **Windows:** double-click the setup program and follow it. It installs for you alone, without
     administrator rights, and puts OpenFillet in the Start menu. If Windows says *"Windows protected your
     PC"*, choose **More info → Run anyway** (the setup program is not signed with a paid certificate).
   - **macOS:** open the `.dmg` and drag **OpenFillet** onto **Applications**. The first time, open it
     with a right-click (or Control-click) → **Open**, then **Open** again. On macOS 15 and later, if that
     does not offer **Open**, go to **System Settings → Privacy & Security** and choose **Open Anyway**.
     This is needed once, while the app is not notarized by Apple.
   - **Linux:** make the AppImage executable (right-click → **Properties → Allow executing file as
     program**, or `chmod +x OpenFillet-*.AppImage`), put it where you keep programs (`~/Applications`,
     say) and double-click it. It adds itself to your applications menu.

3. **Start OpenFillet.** Without FreeCAD, it opens a page that offers to install it for you (about
   800 MB from FreeCAD's official releases, for you alone) or to look again once you have installed it
   yourself. Next: [set up a model](../README.md#set-up-a-model).

The installers are built by the project's [release workflow](releasing.md) from the same code as the
`openfillet` package on PyPI, with a Python from
[python-build-standalone](https://github.com/astral-sh/python-build-standalone) inside.

### From a terminal

For developers, AI agents and anyone who prefers a terminal. You need Python 3.8 or newer, or
[uv](https://docs.astral.sh/uv/) (OpenFillet uses nothing but the Python standard library; if you have
neither but FreeCAD is installed, the installer uses FreeCAD's own Python), and
[FreeCAD](https://www.freecad.org/downloads.php) 0.21 or newer (1.0 or newer recommended), which the
installer offers to download if you don't have it. Everything installs for the current user only.

Linux and macOS:

```bash
curl -LsSf https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.sh | sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.ps1 | iex"
```

Then open a new terminal (the installer may have added a folder to your PATH) and run `openfillet`. It is
also in the applications menu on Linux and the Start menu on Windows, and listed under **Settings → Apps**
on Windows, where it can be uninstalled. If it does not start, `openfillet --check` shows which FreeCAD
the app finds and whether it runs; without FreeCAD, get it with `openfillet install-freecad`
([below](#freecad-openfillet-install-freecad)).

For scripts and AI agents, the installer takes its answers from the environment instead of asking (see
[Options](#options)), for example `OPENFILLET_INSTALL_FREECAD=no`.

**With pipx, uv or pip** instead:

```bash
pipx install openfillet          # or: uv tool install openfillet
pipx install "openfillet[window]"   # with pywebview, for a native window instead of a browser app window
pip install openfillet           # into an environment of your choice
openfillet install-freecad       # only if you have no FreeCAD yet
```

## Update

- **An installer you downloaded:** download the new one and install it over the old one (on macOS,
  replace the app in Applications; on Linux, replace the AppImage). Your settings and projects stay.
- **`install.sh` or `install.ps1`:** run it again: it upgrades OpenFillet in place.
- **pipx, uv or pip yourself:**

  ```bash
  pipx upgrade openfillet          # or: uv tool upgrade openfillet
  pip install --upgrade openfillet
  ```

## Uninstall

Uninstalling removes the program, its menu entries, the PATH line the installer added and OpenFillet's
entries in other AI apps. It **keeps your projects, settings and API keys** unless you ask for them to be
deleted, so a later install finds them again. A FreeCAD that OpenFillet installed is kept too unless you
ask; a FreeCAD you installed yourself is never touched.

### The easy way

However OpenFillet was installed, open it and go to **Settings → This computer → Uninstall OpenFillet**.
Tick **Also delete my projects, settings and API keys** to remove those as well. OpenFillet closes,
removes itself and opens a page that lists what it removed.

Or the way your system removes programs:

- **Windows:** **Settings → Apps → Installed apps → OpenFillet → Uninstall**. It asks whether to delete
  your projects and settings too (No keeps them).
- **macOS:** drag **OpenFillet** from Applications to the Trash. This leaves its entries in other AI apps
  and your settings behind; **Settings → This computer** removes those too.
- **Linux AppImage:** delete the AppImage file. As on macOS, **Settings → This computer** also removes the
  menu entry, its entries in other AI apps and, if you choose, your data.

### `openfillet uninstall`

The same from a terminal, for every kind of install (with a downloaded installer the command is
`OpenFillet.AppImage uninstall` on Linux and `/Applications/OpenFillet.app/Contents/Resources/bin/openfillet
uninstall` on macOS; the Windows setup program puts `openfillet` on the PATH). It finds out how
OpenFillet was installed, shows what it will remove and keep, asks, and then removes it:

```bash
openfillet uninstall
```

| Option | Effect |
|---|---|
| `--dry-run` | Only show what would be removed and kept. |
| `--yes`, `-y` | Don't ask (needed without a terminal, say from a script or an AI agent). |
| `--remove-data` / `--keep-data` | Delete or keep the projects, settings, API keys and cache (default: keep). |
| `--remove-freecad` / `--keep-freecad` | Remove or keep a FreeCAD that OpenFillet installed (default: keep). |
| `--json` | Print the plan and the outcome as JSON. |
| `--force` | Go ahead even though OpenFillet is running. |
| `--data DIR` | The projects folder, when it is not the usual one. |

For an agent: `openfillet uninstall --dry-run --json` to look, then `openfillet uninstall --yes --json`
(add `--remove-data` only when the user asked for it). Without `--yes` and without a terminal it changes
nothing and exits with status 2.

What it does for each kind of install:

| Installed with | Removed by |
|---|---|
| the Windows setup program | its own uninstaller, run once OpenFillet has closed |
| OpenFillet.app or the AppImage | deleting the app or the file |
| `install.sh` / `install.ps1` with pipx or uv | `pipx uninstall openfillet` / `uv tool uninstall openfillet` |
| `install.sh` / `install.ps1` with their own environment | deleting it and the launchers it made |
| `pip install` | `pip uninstall openfillet` in that environment |
| a source checkout (`python -m openfillet`) | nothing: the folder is yours; the rest (AI apps, data) goes |

Projects or settings in a folder you chose yourself (`--data`, `--config`, `OPENFILLET_DATA`,
`OPENFILLET_CONFIG`) are never deleted: it names them for you to delete by hand. What the installers
added is noted in `install.json` (in `~/.local/share/openfillet`, or `%LOCALAPPDATA%\openfillet` on
Windows), so only that is taken away; a PATH line stays while the folder holds other programs.

### The uninstall script

If the `openfillet` command is gone or too old to have `uninstall` (before 0.7), this script does the same
on Linux and macOS, for every kind of install. It shows what it found and asks before it changes anything:

```bash
curl -LsSf https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/uninstall.sh | sh
```

Or download [`uninstall.sh`](../uninstall.sh) and run `sh uninstall.sh`. `--dry-run` only shows what it
would remove; `--yes` doesn't ask; `--remove-data`, `--remove-freecad` or `--all` also delete your
projects, settings and API keys, and FreeCAD with its settings. It never deletes a source folder you cloned
with git; it names it at the end. A FreeCAD from your Linux distribution's package manager is named with
the command that removes it, not removed.

### By hand

If `openfillet` itself no longer starts and you would rather not run a script. Step 1 removes the program; steps 2 to 4 remove what is left
around it, and each is optional.

#### 1. Remove OpenFillet

How depends on what installed it. If you no longer know, the middle column tells you:

| Installed with | How to tell | Remove it with |
|---|---|---|
| the Windows setup program | **Settings → Apps** lists OpenFillet | **Uninstall** there |
| OpenFillet.app | it is in Applications | move it to the Trash |
| the AppImage | | delete the file |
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

#### 2. Remove what the installer added

Skip this if you ran `pipx install`, `uv tool install` or `pip install` yourself.

**The menu entries.** Windows: the Start menu entry, and the entry in **Settings → Apps**:

```powershell
Remove-Item "$([Environment]::GetFolderPath('Programs'))\OpenFillet.lnk"
Remove-Item -Recurse "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\OpenFillet"
```

Linux:

```bash
rm -f ~/.local/share/applications/openfillet.desktop ~/.local/share/icons/hicolor/scalable/apps/openfillet.svg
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

#### 3. Remove FreeCAD

Only if OpenFillet installed FreeCAD for you and you don't use it otherwise.

| How FreeCAD was installed | Remove it with |
|---|---|
| `openfillet install-freecad` on Linux | `rm -rf ~/.local/share/openfillet/freecad` |
| `openfillet install-freecad` on macOS | move `~/Applications/FreeCAD <version>.app` to the Trash |
| `openfillet install-freecad` on Windows | **Settings → Apps → Installed apps → FreeCAD → Uninstall** |
| Homebrew (the installer uses it on macOS when you have it) | `brew uninstall --cask freecad` |
| winget (the installer uses it on Windows when you have it) | `winget uninstall FreeCAD.FreeCAD` |

#### 4. Delete your settings, projects and keys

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

**Other AI apps.** Remove the `openfillet` entry from the app's MCP settings, or from its configuration
file (`claude mcp remove --scope user openfillet` for Claude Code). An entry you added yourself under
another name, such as `freecad` from older instructions, is left alone by `openfillet uninstall` too.

### The FreeCAD add-on

The add-on is removed in FreeCAD, not by the steps above: see
[Update or remove the add-on](addon-panel.md#update-or-remove-the-add-on).

## Use OpenFillet in other AI apps (MCP)

Every kind of install includes OpenFillet's full MCP server, so Claude Desktop, Claude Code, Cursor and
other AI apps can model in FreeCAD with its tools. To add it:

- **In the app:** **Settings → This computer → Use OpenFillet in other AI apps**, then **Add** next to
  each app it found.
- **From a terminal:** `openfillet mcp-setup` lists the AI apps on this computer;
  `openfillet mcp-setup --add cursor` (or `--add all`) adds OpenFillet to them, `--remove` takes it out
  again, and `--print` shows the entry to paste into an app it does not know.

The entry is called `openfillet` and starts this copy of OpenFillet, whichever way it was installed.
`openfillet uninstall` removes the entries it added. Details and the server's options:
[Use from an MCP client](../README.md#use-from-an-mcp-client).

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
   to the Start menu and listed under **Settings → Apps**; on Linux it is added to the applications menu.
   What it added is noted in `~/.local/share/openfillet/install.json` (`%LOCALAPPDATA%\openfillet`), so
   that [`openfillet uninstall`](#openfillet-uninstall) removes exactly that.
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
| `OPENFILLET_SPEC` | what to install: a PyPI requirement (default `openfillet`, or for example `openfillet==0.6.0`), a wheel file, a source folder or a URL |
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

## If it says `CERTIFICATE_VERIFY_FAILED`

OpenFillet could not check that it reached the right server, so it sent nothing.

- **Python from python.org on a Mac, with OpenFillet 0.6.0 or older:** this Python has no certificates until
  you add them. Newer versions use the ones of macOS. For an older one, add `certifi` with the Python
  OpenFillet is installed in:

  ```bash
  python3 -m pip install certifi
  ```

- **A network with its own certificate** (many company proxies): ask for the certificate as a `.pem` file and
  set the environment variable `OPENFILLET_CA_BUNDLE` to its path before you start OpenFillet.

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
