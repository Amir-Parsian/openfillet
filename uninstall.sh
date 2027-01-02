#!/bin/sh
# Remove OpenFillet from this computer (Linux and macOS), whichever way it was installed: the
# installer (install.sh), pipx, uv, pip, the macOS app or the AppImage. It also removes its menu
# entry, the PATH line the installer added and its entries in AI apps (Claude Desktop, Claude Code,
# Cursor, ...), and, if you choose, your OpenFillet projects, settings and API keys, and FreeCAD.
#
#   curl -LsSf https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/uninstall.sh | sh
#   sh uninstall.sh [--all] [--remove-data] [--remove-freecad] [--yes] [--dry-run]
#
# It shows what it found and asks before it changes anything. Options:
#   --dry-run          only show what would be removed
#   --yes, -y          don't ask (keeps your data and FreeCAD unless the options below say otherwise)
#   --remove-data      also delete OpenFillet's projects, settings, API keys and cache
#   --remove-freecad   also remove FreeCAD (the app, with its settings and macros)
#   --all              both of the above
# A source folder you cloned with git is never deleted: it is named at the end.

# shellcheck disable=SC2317,SC2329  # the helper functions below are called through run "$@"

set -u

MARKER="# added by the OpenFillet installer"
YES=0
DRY=0
DATA=""
FREECAD=""

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
have() { command -v "$1" >/dev/null 2>&1; }

while [ $# -gt 0 ]; do
    case "$1" in
        -y | --yes) YES=1 ;;
        --dry-run) DRY=1 ;;
        --remove-data) DATA=yes ;;
        --keep-data) DATA=no ;;
        --remove-freecad) FREECAD=yes ;;
        --keep-freecad) FREECAD=no ;;
        --all) DATA=yes; FREECAD=yes ;;
        -h | --help) sed -n '2,16p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) say "unknown option: $1 (see --help)"; exit 2 ;;
    esac
    shift
done

[ -n "${HOME:-}" ] || { say "HOME is not set"; exit 1; }
cd "$HOME" || exit 1   # a source checkout in the current folder must not stand in for an install
OS=$(uname -s)

CONFIG_HOME=${XDG_CONFIG_HOME:-$HOME/.config}
DATA_HOME=${XDG_DATA_HOME:-$HOME/.local/share}
CACHE_HOME=${XDG_CACHE_HOME:-$HOME/.cache}
APP_HOME=${OPENFILLET_HOME:-$DATA_HOME/openfillet/app}
BIN_DIR=${OPENFILLET_BIN_DIR:-$HOME/.local/bin}
SYSTEM=${OPENFILLET_TEST_ROOT:-}   # only for the tests: a folder in place of / for the apps and Pythons below

# a terminal to ask at, also when the script comes through a pipe (curl ... | sh)
TTY=""
if [ -t 0 ]; then
    TTY=/dev/stdin
elif (: </dev/tty) 2>/dev/null; then
    TTY=/dev/tty
fi

ask() {  # $1: question; yes -> 0
    printf '%s [y/N] ' "$1"
    read -r reply <"$TTY" || reply=""
    case "$reply" in [yY] | [yY][eE][sS]) return 0 ;; esac
    return 1
}

# A Python for editing the AI apps' JSON files. Not macOS's /usr/bin/python3 without the command
# line tools: that one only offers to install them.
PY=""
for p in "$SYSTEM/opt/homebrew/bin/python3" "$SYSTEM/usr/local/bin/python3" python3; do
    have "$p" || continue
    p=$(command -v "$p")
    if [ "$OS" = Darwin ] && [ "$p" = /usr/bin/python3 ] && ! xcode-select -p >/dev/null 2>&1; then
        continue
    fi
    if "$p" -c "import json" >/dev/null 2>&1; then PY=$p; break; fi
done

# ---------------------------------------------------------------------------------------------------
# what is here
# ---------------------------------------------------------------------------------------------------

# a launcher in BIN_DIR is ours when it links into the installer's folder or carries its marker
ours() {
    if [ -L "$1" ]; then
        case "$(readlink "$1")" in "$APP_HOME"/* | */pipx/venvs/openfillet/* | */uv/tools/openfillet/*) return 0 ;; esac
        [ -e "$1" ] || return 0   # a dangling link: nothing else can use it
    fi
    [ -f "$1" ] && grep -q "$MARKER" "$1" 2>/dev/null
}

UV_HAS=0
PIPX_HAS=0
PIP_PYTHONS=""
have uv && uv tool list 2>/dev/null | grep -q '^openfillet ' && UV_HAS=1
have pipx && pipx list --short 2>/dev/null | grep -q '^openfillet ' && PIPX_HAS=1
for p in python3 python "$SYSTEM/opt/homebrew/bin/python3" "$SYSTEM/usr/local/bin/python3"; do
    have "$p" || continue
    p=$(command -v "$p")
    [ "$OS" = Darwin ] && [ "$p" = /usr/bin/python3 ] && ! xcode-select -p >/dev/null 2>&1 && continue
    case " $PIP_PYTHONS " in *" $p "*) continue ;; esac
    "$p" -m pip show openfillet >/dev/null 2>&1 && PIP_PYTHONS="$PIP_PYTHONS $p"
done

APPS=""      # OpenFillet.app and AppImages
for f in "$SYSTEM/Applications/OpenFillet.app" "$HOME/Applications/OpenFillet.app" \
    "$HOME"/Applications/OpenFillet*.AppImage "$HOME"/Downloads/OpenFillet*.AppImage \
    "$HOME"/Desktop/OpenFillet*.AppImage "$HOME"/.local/bin/OpenFillet*.AppImage "$HOME"/bin/OpenFillet*.AppImage; do
    [ -e "$f" ] && APPS="$APPS
$f"
done

LAUNCHERS=""
for name in openfillet openfillet-app; do
    for dir in "$BIN_DIR" "$HOME/.local/bin"; do
        f="$dir/$name"
        case "$LAUNCHERS" in *"$f"*) continue ;; esac
        { [ -e "$f" ] || [ -L "$f" ]; } && ours "$f" && LAUNCHERS="$LAUNCHERS
$f"
    done
done

MENU=""
f="$DATA_HOME/applications/openfillet.desktop"
[ -f "$f" ] && grep -q "X-OpenFillet" "$f" 2>/dev/null && MENU=$f

RCS=""
for rc in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.zshrc" "$HOME/.bash_profile" "$HOME/.zprofile"; do
    [ -f "$rc" ] && grep -qF "$MARKER" "$rc" && RCS="$RCS $rc"
done

# the AI apps' configuration files
if [ "$OS" = Darwin ]; then
    CLAUDE_DESKTOP="$HOME/Library/Application Support/Claude/claude_desktop_config.json"
    VSCODE="$HOME/Library/Application Support/Code/User/mcp.json"
else
    CLAUDE_DESKTOP="$CONFIG_HOME/Claude/claude_desktop_config.json"
    VSCODE="$CONFIG_HOME/Code/User/mcp.json"
fi
MCP_FILES=""
for f in "$CLAUDE_DESKTOP" "$HOME/.cursor/mcp.json" "$HOME/.codeium/windsurf/mcp_config.json" "$VSCODE" \
    "$HOME/.gemini/settings.json" "$HOME/.lmstudio/mcp.json"; do
    [ -f "$f" ] && grep -qi "openfillet" "$f" 2>/dev/null && MCP_FILES="$MCP_FILES
$f"
done
CODEX="$HOME/.codex/config.toml"
[ -f "$CODEX" ] && grep -q '^\[mcp_servers\.openfillet\]' "$CODEX" || CODEX=""
f="$HOME/.claude.json"   # Claude Code: user and per-project entries
[ -f "$f" ] && grep -qi "openfillet" "$f" 2>/dev/null && MCP_FILES="$MCP_FILES
$f"

# OpenFillet's data
DATA_DIRS=""
for d in "$CONFIG_HOME/openfillet" "$DATA_HOME/openfillet" "$CACHE_HOME/openfillet" \
    "$CONFIG_HOME/cad-copilot" "$DATA_HOME/cad-copilot" "$CACHE_HOME/cad-copilot" \
    ${OPENFILLET_DATA:+"$OPENFILLET_DATA"} ${OPENFILLET_CACHE:+"$OPENFILLET_CACHE"} \
    ${OPENFILLET_CONFIG:+"$(dirname "$OPENFILLET_CONFIG")"} "$HOME"/snap/*/common/openfillet-*; do
    [ -e "$d" ] && DATA_DIRS="$DATA_DIRS
$d"
done
# FreeCAD's user folders: the add-on, and its settings and projects when it ran inside FreeCAD
if [ "$OS" = Darwin ]; then
    FC_USER="$HOME/Library/Application Support/FreeCAD
$HOME/Library/Preferences/FreeCAD
$HOME/Library/Caches/FreeCAD"
else
    FC_USER="$DATA_HOME/FreeCAD
$CONFIG_HOME/FreeCAD
$CACHE_HOME/FreeCAD
$HOME/.FreeCAD"
fi
ADDON_DIRS=""
OLDIFS=$IFS
IFS='
'
for base in $FC_USER; do
    [ -d "$base" ] || continue
    # shellcheck disable=SC2044  # IFS is a newline here, so spaces in paths are fine
    for d in $(find "$base" -maxdepth 3 -type d \( -name openfillet -o -name cad_copilot -o -name OpenFillet \) 2>/dev/null); do
        case "$d" in
            */Mod/*) ADDON_DIRS="$ADDON_DIRS
$d" ;;
            *) DATA_DIRS="$DATA_DIRS
$d" ;;
        esac
    done
done
IFS=$OLDIFS
KEYS=0
if [ "$OS" = Darwin ]; then
    security find-generic-password -s openfillet >/dev/null 2>&1 && KEYS=1
    security find-generic-password -s cad-copilot >/dev/null 2>&1 && KEYS=1
elif have secret-tool; then
    [ -n "$(secret-tool search service openfillet 2>/dev/null)" ] && KEYS=1
    [ -n "$(secret-tool search service cad-copilot 2>/dev/null)" ] && KEYS=1
fi

# FreeCAD
FC_BREW=0
FC_APPS=""
FC_NOTES=""
if have brew && brew list --cask 2>/dev/null | grep -qx freecad; then FC_BREW=1; fi
if [ "$OS" = Darwin ]; then
    for f in "$SYSTEM"/Applications/FreeCAD*.app "$HOME"/Applications/FreeCAD*.app; do
        [ -e "$f" ] || continue
        [ "$FC_BREW" = 1 ] && [ "$f" = "$SYSTEM/Applications/FreeCAD.app" ] && continue   # brew removes that one
        FC_APPS="$FC_APPS
$f"
    done
else
    for f in "$DATA_HOME/openfillet/freecad" "$HOME"/Applications/FreeCAD*.AppImage "$HOME"/Downloads/FreeCAD*.AppImage \
        "$HOME"/Desktop/FreeCAD*.AppImage "$HOME"/.local/bin/FreeCAD*.AppImage; do
        [ -e "$f" ] && FC_APPS="$FC_APPS
$f"
    done
    have flatpak && flatpak list --app 2>/dev/null | grep -q org.freecad.FreeCAD && FC_NOTES="$FC_NOTES
flatpak uninstall org.freecad.FreeCAD"
    have snap && snap list freecad >/dev/null 2>&1 && FC_NOTES="$FC_NOTES
sudo snap remove freecad"
    if have dpkg && dpkg -s freecad >/dev/null 2>&1; then
        FC_NOTES="$FC_NOTES
sudo apt remove freecad"
    elif have rpm && rpm -q freecad >/dev/null 2>&1; then
        FC_NOTES="$FC_NOTES
sudo dnf remove freecad"
    fi
fi
FC_FOUND=0
{ [ "$FC_BREW" = 1 ] || [ -n "$FC_APPS" ] || [ -n "$FC_NOTES" ]; } && FC_FOUND=1

SOURCE=""
for d in "$OLDPWD" "$HOME/Documents/GitHub/openfillet" "$HOME/openfillet" "$HOME/src/openfillet" "$HOME/code/openfillet"; do
    if [ -z "$d" ] || [ ! -f "$d/pyproject.toml" ] || [ ! -f "$d/openfillet/cli.py" ]; then continue; fi
    case "$SOURCE" in *"$d"*) continue ;; esac
    SOURCE="$SOURCE
$d"
done

# ---------------------------------------------------------------------------------------------------
# what to remove
# ---------------------------------------------------------------------------------------------------

lines() { printf '%s\n' "$1" | sed '/^$/d' | sed 's/^/      /'; }

PROGRAM=0
{ [ "$UV_HAS" = 1 ] || [ "$PIPX_HAS" = 1 ] || [ -n "$PIP_PYTHONS" ] || [ -d "$APP_HOME" ] || [ -n "$APPS" ] \
    || [ -n "$LAUNCHERS" ] || [ -n "$ADDON_DIRS" ]; } && PROGRAM=1

say "OpenFillet uninstaller"
say ""
say "Found:"
[ "$UV_HAS" = 1 ] && say "  - OpenFillet installed with uv"
[ "$PIPX_HAS" = 1 ] && say "  - OpenFillet installed with pipx"
for p in $PIP_PYTHONS; do say "  - OpenFillet installed with pip for $p"; done
[ -d "$APP_HOME" ] && say "  - OpenFillet installed by the installer in $APP_HOME"
[ -n "$APPS" ] && { say "  - the OpenFillet app:"; lines "$APPS"; }
[ -n "$LAUNCHERS" ] && { say "  - the openfillet commands:"; lines "$LAUNCHERS"; }
[ -n "$MENU" ] && say "  - the applications menu entry"
[ -n "$RCS" ] && say "  - the PATH line the installer added, in:$RCS"
[ -n "$MCP_FILES$CODEX" ] && say "  - OpenFillet's entries in AI apps"
[ -n "$DATA_DIRS" ] && { say "  - your OpenFillet projects, settings and cache:"; lines "$DATA_DIRS"; }
[ -n "$ADDON_DIRS" ] && { say "  - the OpenFillet add-on for FreeCAD:"; lines "$ADDON_DIRS"; }
[ "$KEYS" = 1 ] && say "  - OpenFillet's API keys in your system's secure storage"
if [ "$FC_FOUND" = 1 ]; then
    say "  - FreeCAD:"
    [ "$FC_BREW" = 1 ] && say "      installed with Homebrew (brew uninstall --cask freecad)"
    [ -n "$FC_APPS" ] && lines "$FC_APPS"
    [ -n "$FC_NOTES" ] && lines "$FC_NOTES"
fi
if [ "$PROGRAM" = 0 ] && [ -z "$MENU$RCS$MCP_FILES$CODEX$DATA_DIRS$ADDON_DIRS" ] && [ "$KEYS" = 0 ] \
    && [ "$FC_FOUND" = 0 ]; then
    say "  nothing: OpenFillet is not installed for this user."
    [ -n "$SOURCE" ] && { say ""; say "A source folder of OpenFillet is here; delete it yourself if you no longer need it:"; lines "$SOURCE"; }
    exit 0
fi
say ""

if [ "$DRY" = 0 ] && [ "$YES" = 0 ] && [ -z "$TTY" ]; then
    say "No terminal to ask at: run it again with --yes (and --remove-data, --remove-freecad or --all if wanted)."
    exit 2
fi

# in a dry run, an open choice shows what the option would add
ASKING=0
[ "$YES" = 0 ] && [ "$DRY" = 0 ] && ASKING=1
if [ -z "$DATA" ]; then
    DATA=no
    [ "$DRY" = 1 ] && DATA=maybe
    if [ "$ASKING" = 1 ] && { [ -n "$DATA_DIRS" ] || [ "$KEYS" = 1 ]; }; then
        ask "Also delete your OpenFillet projects, settings and API keys? (This cannot be undone.)" && DATA=yes
    fi
fi
if [ -z "$FREECAD" ]; then
    FREECAD=no
    [ "$DRY" = 1 ] && FREECAD=maybe
    if [ "$ASKING" = 1 ] && [ "$FC_FOUND" = 1 ]; then
        ask "Also remove FreeCAD, with its settings and macros? (Say no if you use FreeCAD for anything else.)" && FREECAD=yes
    fi
fi

# ---------------------------------------------------------------------------------------------------
# removing
# ---------------------------------------------------------------------------------------------------

# the steps that take more than one command
drop_codex_entry() {  # the [mcp_servers.openfillet] table of Codex's config.toml
    awk '/^\[/ { skip = ($0 ~ /^\[mcp_servers\.openfillet(\.|\])/) } !skip' "$1" >"$1.tmp" && mv "$1.tmp" "$1"
}
pip_uninstall() {  # $1: the Python
    "$1" -m pip uninstall -y openfillet || "$1" -m pip uninstall -y --break-system-packages openfillet
}
drop_path_line() {  # $1: the shell file; written in place, so a linked file stays a link
    grep -vF "$MARKER" "$1" >"$1.tmp"
    cat "$1.tmp" >"$1" && rm -f "$1.tmp"
}
drop_keys() {
    if [ "$OS" = Darwin ]; then
        for s in openfillet cad-copilot; do
            n=0
            while security delete-generic-password -s "$s" >/dev/null 2>&1 && [ "$n" -lt 100 ]; do n=$((n + 1)); done
        done
    else
        secret-tool clear service openfillet
        secret-tool clear service cad-copilot
    fi
    return 0
}

FAILED=0
TAG=""   # in a dry run: which option a step needs
run() {  # $1: what; the rest: the command
    what=$1
    shift
    if [ "$DRY" = 1 ]; then
        say "  would remove: $what$TAG"
        return 0
    fi
    if "$@" >/dev/null 2>&1; then
        say "  removed: $what"
    else
        warn "could not: $what ($*)"
        FAILED=1
    fi
}

# a file or folder; with sudo when it is not ours to delete (an app in /Applications put there by an admin)
remove() {
    if [ "$DRY" = 1 ]; then
        run "$1" true
    elif rm -rf "$1" 2>/dev/null && [ ! -e "$1" ] && [ ! -L "$1" ]; then
        run "$1" true
    elif [ "$OS" = Darwin ] && [ -n "$TTY" ]; then
        say "  $1 needs your password to delete:"
        run "$1" sudo rm -rf "$1"
    else
        run "$1" rm -rf "$1"
    fi
}

if [ "$DRY" = 0 ] && [ "$YES" = 0 ]; then
    summary="OpenFillet"
    [ "$DATA" = yes ] && summary="$summary with your projects and settings"
    [ "$FREECAD" = yes ] && summary="$summary, and FreeCAD"
    ask "Remove $summary now?" || { say "Nothing was changed."; exit 1; }
    say ""
fi

# 1. stop OpenFillet if it runs: its own Python processes (the app, the command, an AI app's server) and
# its FreeCAD engine, judged by the program that runs, so never a shell whose command line mentions openfillet
pids=""
for pid in $(ps ax -o pid= -o comm= 2>/dev/null | awk '{n = $2; sub(".*/", "", n)} n ~ /^([Pp]ython|[Ff]ree[Cc][Aa][Dd])/ {print $1}'); do
    [ "$pid" = "$$" ] && continue
    case "$(ps -o args= -p "$pid" 2>/dev/null)" in
        *"-m openfillet"* | */bin/openfillet* | *openfillet/desktop/engine_boot*) pids="$pids $pid" ;;
    esac
done
if [ -n "$pids" ]; then
    # shellcheck disable=SC2086
    run "the running OpenFillet" kill $pids
    [ "$DRY" = 0 ] && sleep 2
fi

# 2. the entries in AI apps (while the files still say what they point at)
if [ -n "$MCP_FILES" ]; then
    IFS='
'
    for f in $MCP_FILES; do
        [ -n "$f" ] || continue
        if [ -z "$PY" ]; then
            warn "no Python to edit $f: remove its \"openfillet\" entry yourself"
            continue
        fi
        run "OpenFillet's entry in $f" "$PY" -c '
import json, os, sys
path = sys.argv[1]
with open(path, encoding="utf-8") as fh:
    data = json.load(fh)
changed = False
tables = [data.get("mcpServers"), data.get("servers")]
projects = data.get("projects") if os.path.basename(path) == ".claude.json" else None
if isinstance(projects, dict):  # Claude Code keeps per-folder entries under projects
    tables += [p.get("mcpServers") for p in projects.values() if isinstance(p, dict)]
for servers in tables:
    if not isinstance(servers, dict):
        continue
    for name in list(servers):
        entry = servers[name]
        if name == "openfillet" or (name == "freecad" and "openfillet" in json.dumps(entry).lower()):
            del servers[name]
            changed = True
if changed:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
' "$f"
    done
    IFS=$OLDIFS
fi
if [ -n "$CODEX" ]; then
    run "OpenFillet's entry in $CODEX" drop_codex_entry "$CODEX"
fi

# 3. the program
[ "$UV_HAS" = 1 ] && run "OpenFillet (uv tool uninstall openfillet)" uv tool uninstall openfillet
[ "$PIPX_HAS" = 1 ] && run "OpenFillet (pipx uninstall openfillet)" pipx uninstall openfillet
for p in $PIP_PYTHONS; do
    run "OpenFillet (pip uninstall, for $p)" pip_uninstall "$p"
done
[ -d "$APP_HOME" ] && remove "$APP_HOME"
IFS='
'
for f in $APPS $LAUNCHERS $ADDON_DIRS; do
    [ -n "$f" ] && remove "$f"
done
IFS=$OLDIFS
rm -f "$DATA_HOME/openfillet/install.json" 2>/dev/null
[ "$DRY" = 0 ] && rmdir "$DATA_HOME/openfillet" 2>/dev/null

# 4. the menu entry
if [ -n "$MENU" ]; then
    remove "$MENU"
    f="$DATA_HOME/icons/hicolor/scalable/apps/openfillet.svg"
    [ -f "$f" ] && remove "$f"
    [ "$DRY" = 0 ] && have update-desktop-database && update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1
fi

# 5. the PATH line, unless the folder it adds still holds other programs
for rc in $RCS; do
    dirs=$(grep -F "$MARKER" "$rc" | sed -n 's/^export PATH="\([^:"]*\):.*/\1/p')
    busy=""
    for d in $dirs; do
        [ -d "$d" ] && [ -n "$(ls -A "$d" 2>/dev/null)" ] && busy="$d"
    done
    if [ -n "$busy" ] && [ "$DRY" = 1 ]; then
        say "  would remove: the PATH line in $rc (kept if $busy still holds other programs)"
        continue
    elif [ -n "$busy" ]; then
        say "  kept: the PATH line in $rc ($busy holds other programs)"
        continue
    fi
    run "the PATH line in $rc" drop_path_line "$rc"
done

# 6. the data
[ "$DATA" = maybe ] && TAG="  (with --remove-data)"
if [ "$DATA" != no ]; then
    IFS='
'
    for d in $DATA_DIRS; do
        [ -n "$d" ] && [ -e "$d" ] && remove "$d"
    done
    IFS=$OLDIFS
    if [ "$KEYS" = 1 ]; then
        run "OpenFillet's API keys (in your system's secure storage)" drop_keys
    fi
fi

# 7. FreeCAD
TAG=""
[ "$FREECAD" = maybe ] && TAG="  (with --remove-freecad)"
if [ "$FREECAD" != no ]; then
    [ "$FC_BREW" = 1 ] && run "FreeCAD (brew uninstall --cask freecad)" brew uninstall --cask freecad
    IFS='
'
    for f in $FC_APPS; do
        [ -n "$f" ] && remove "$f"
    done
    for d in $FC_USER; do
        [ -e "$d" ] && remove "$d"
    done
    IFS=$OLDIFS
    if [ -n "$FC_NOTES" ]; then
        say "  FreeCAD from your system's package manager is not removed by this script; to remove it, run:"
        lines "$FC_NOTES"
    fi
fi

say ""
if [ "$DRY" = 1 ]; then
    say "Nothing was changed (--dry-run)."
elif [ "$FAILED" = 1 ]; then
    say "Done, with warnings above: remove what is named there by hand."
else
    say "OpenFillet is removed."
fi
if [ "$DRY" = 0 ] && [ "$DATA" = no ]; then
    left=""
    IFS='
'
    for d in $DATA_DIRS; do
        [ -n "$d" ] && [ -e "$d" ] && left="$left
$d"
    done
    IFS=$OLDIFS
    [ -n "$left" ] && { say "Your projects and settings were kept (run again with --remove-data to delete them):"; lines "$left"; }
fi
if [ -n "$SOURCE" ]; then
    say ""
    say "A source folder of OpenFillet (a git clone) is left as it is; delete it yourself if you no longer need it:"
    lines "$SOURCE"
fi
[ -n "$RCS" ] && [ "$DRY" = 0 ] && say "Open a new terminal for the PATH change to take effect."
exit "$FAILED"
