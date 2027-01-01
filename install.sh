#!/bin/sh
# OpenFillet installer for Linux and macOS. Installs for the current user only; never needs root.
#
#   curl -LsSf https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.sh | sh
#
# It installs OpenFillet with pipx or uv if you have one, otherwise into a private virtual environment
# (or, without venv/pip, as plain files run by your Python), puts an `openfillet` launcher on your PATH,
# then looks for FreeCAD and offers to install it if it is missing. Running it again upgrades in place.
# On Linux it also adds OpenFillet to the application menu. `openfillet uninstall` removes it all again.
#
# Settings, all optional (environment variables):
#   OPENFILLET_SPEC             what to install: a PyPI requirement (default: openfillet), a wheel file,
#                                a folder with the source, or a URL
#   OPENFILLET_METHOD           pipx, uv, venv or files (default: the first of pipx, uv, venv, files that works)
#   OPENFILLET_PYTHON           the Python to use (default: python3 or python 3.8+, else FreeCAD's own Python)
#   OPENFILLET_HOME             folder for the private environment (default: ~/.local/share/openfillet/app)
#   OPENFILLET_BIN_DIR          folder for the launcher (default: ~/.local/bin)
#   OPENFILLET_INSTALL_FREECAD  yes, no or ask (default: ask if there is a terminal, otherwise no)
#   OPENFILLET_NO_MODIFY_PATH   set to 1 to leave your shell's startup files alone
#
# The whole script is read before anything runs (see `main` at the end), so a cut-off download does nothing.

set -eu

REPO_URL="https://github.com/Amir-Parsian/openfillet"
MARKER="# added by the OpenFillet installer"

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# A Python 3.8 or newer: the one asked for, the usual names, or the Python inside a FreeCAD install.
python_ok() { [ -n "$1" ] && "$1" -c 'import sys; sys.exit(sys.version_info < (3, 8))' >/dev/null 2>&1; }

find_python() {
    if [ -n "${OPENFILLET_PYTHON:-}" ]; then
        python_ok "$OPENFILLET_PYTHON" || die "OPENFILLET_PYTHON=$OPENFILLET_PYTHON is not a Python 3.8 or newer"
        PYTHON=$OPENFILLET_PYTHON
        return 0
    fi
    for candidate in python3 python; do
        if have "$candidate" && python_ok "$(command -v "$candidate")"; then
            PYTHON=$(command -v "$candidate")
            return 0
        fi
    done
    # FreeCAD bundles a Python; the app is standard library only, so that one is enough.
    for candidate in /Applications/FreeCAD*.app/Contents/Resources/bin/python "$HOME"/Applications/FreeCAD*.app/Contents/Resources/bin/python \
        /usr/lib/freecad/bin/python3 /opt/freecad*/bin/python3 "$HOME"/squashfs-root/usr/bin/python3; do
        if python_ok "$candidate"; then
            PYTHON=$candidate
            say "Using FreeCAD's own Python: $PYTHON"
            return 0
        fi
    done
    PYTHON=""
    return 1
}

# ---------------------------------------------------------------------------------------------------
# the ways to install
# ---------------------------------------------------------------------------------------------------

pipx_install() {
    if [ -n "$PYTHON" ]; then pipx install --force --python "$PYTHON" "$1"; else pipx install --force "$1"; fi
}

with_pipx() {
    pipx_install "$1" && return 0
    # An installed copy that pipx can no longer use is replaced: its Python is gone, or pipx (1.21) does not
    # reuse it because others may write to its folder, as with python.org's Python on macOS. A copy that
    # still works stays, whatever else went wrong.
    pipx list --short 2>/dev/null | grep -q '^openfillet ' || return 1
    pipx runpip openfillet --version >/dev/null 2>&1 && return 1
    say "pipx cannot update the installed copy; replacing it ..."
    pipx uninstall openfillet && pipx_install "$1"
}

with_uv() {
    if [ -n "$PYTHON" ]; then uv tool install --force --python "$PYTHON" "$1"; else uv tool install --force "$1"; fi
}

with_venv() {
    venv="$APP_HOME/venv"
    if ! python_ok "$venv/bin/python" || ! "$venv/bin/python" -m pip --version >/dev/null 2>&1; then
        rm -rf "$venv"
        "$PYTHON" -m venv "$venv" >/dev/null 2>&1 || { rm -rf "$venv"; return 3; }  # no venv/ensurepip
    fi
    "$venv/bin/python" -m pip install --upgrade --disable-pip-version-check --quiet "$1"
}

# Without venv and pip (Debian and Ubuntu leave them out of the default Python): the package is pure
# Python and needs nothing but the standard library, so its files are unpacked and run by the Python itself.
with_files() {
    "$PYTHON" - "$1" "$APP_HOME/lib" <<'PYEOF'
import hashlib, io, json, os, shutil, sys, urllib.request, zipfile

spec, lib = sys.argv[1], sys.argv[2]
if " @ " in spec:
    spec = spec.split(" @ ", 1)[1].strip()


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "openfillet-installer"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return resp.read()


def from_pypi(name):
    try:
        meta = json.loads(get("https://pypi.org/pypi/%s/json" % name).decode("utf-8"))
    except Exception as exc:
        raise SystemExit("%s could not be found on PyPI: %s" % (name, exc))
    wheels = [u for u in meta["urls"] if u["packagetype"] == "bdist_wheel" and u["filename"].endswith("-none-any.whl")]
    if not wheels:
        raise SystemExit("no wheel of %s on PyPI" % name)
    data = get(wheels[0]["url"])
    if hashlib.sha256(data).hexdigest() != wheels[0]["digests"]["sha256"]:
        raise SystemExit("the download from PyPI is damaged; run the installer again")
    return data


new = lib + ".new"
shutil.rmtree(new, ignore_errors=True)
if os.path.isdir(spec):
    shutil.copytree(os.path.join(spec, "openfillet"), os.path.join(new, "openfillet"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
else:
    if os.path.isfile(spec):
        with open(spec, "rb") as fh:
            data = fh.read()
    elif "://" in spec:
        data = get(spec)
    elif spec.startswith("git+"):
        raise SystemExit("git sources need pip; install python3-venv or pipx, or give a wheel or .zip URL")
    else:
        data = from_pypi(spec.split("==")[0].strip())
    found = 0
    with zipfile.ZipFile(io.BytesIO(data)) as zf:  # a wheel, or a source archive with one top folder
        for name in zf.namelist():
            parts = name.split("/")
            if name.endswith("/") or ".." in parts or "openfillet" not in parts[:2] or "__pycache__" in parts:
                continue
            target = os.path.join(new, *parts[parts.index("openfillet"):])
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as out:
                out.write(zf.read(name))
            found += 1
    if not found:
        raise SystemExit("%s holds no openfillet package" % spec)
shutil.rmtree(lib, ignore_errors=True)
os.rename(new, lib)
PYEOF
}

# ---------------------------------------------------------------------------------------------------
# the launcher and PATH
# ---------------------------------------------------------------------------------------------------

# Ours to replace: missing, a link into our folder, or a script we wrote.
ours() {
    [ ! -e "$1" ] && [ ! -L "$1" ] && return 0
    if [ -L "$1" ]; then
        case "$(readlink "$1")" in "$APP_HOME"/*) return 0 ;; esac
    fi
    [ -f "$1" ] && grep -q "$MARKER" "$1" 2>/dev/null
}

link_launcher() {  # $1: venv or files
    mkdir -p "$BIN_DIR"
    for name in openfillet openfillet-app; do
        dest="$BIN_DIR/$name"
        if ! ours "$dest"; then
            warn "$dest exists and was not made by this installer; leaving it alone"
            continue
        fi
        rm -f "$dest"
        if [ "$1" = venv ]; then
            ln -s "$APP_HOME/venv/bin/$name" "$dest"
        else
            module="openfillet"
            [ "$name" = openfillet-app ] && module="openfillet.desktop.launcher"
            cat >"$dest" <<EOF
#!/bin/sh
$MARKER
PYTHONPATH="$APP_HOME/lib\${PYTHONPATH:+:\$PYTHONPATH}" exec "$PYTHON" -m $module "\$@"
EOF
            chmod 755 "$dest"
        fi
    done
    APP="$BIN_DIR/openfillet"
}

on_path() {
    case ":$PATH:" in *":$1:"*) return 0 ;; esac
    return 1
}

add_to_path() {
    dir=$1
    on_path "$dir" && return 0
    if [ "${OPENFILLET_NO_MODIFY_PATH:-0}" = 1 ]; then
        say "Add $dir to your PATH to start OpenFillet by name."
        return 0
    fi
    line="export PATH=\"$dir:\$PATH\"  $MARKER"
    changed=""
    for rc in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.zshrc"; do
        case "$rc" in
            */.profile) ;;  # always: login shells of every kind read it
            *) [ -f "$rc" ] || continue ;;
        esac
        if ! grep -qxF "$line" "$rc" 2>/dev/null; then
            printf '\n%s\n' "$line" >>"$rc"
            changed="$changed $rc"
        fi
    done
    if [ "$(uname -s)" = Darwin ] && [ ! -f "$HOME/.zshrc" ]; then  # zsh, the macOS default, skips .profile
        printf '\n%s\n' "$line" >>"$HOME/.zshrc"
        changed="$changed $HOME/.zshrc"
    fi
    [ -n "$changed" ] && say "Added $dir to PATH in:$changed"
    PATH_CHANGED=1
}

# ---------------------------------------------------------------------------------------------------
# FreeCAD
# ---------------------------------------------------------------------------------------------------

can_ask() { [ -r /dev/tty ] && [ -w /dev/tty ] && (exec </dev/tty) 2>/dev/null; }

install_freecad() {
    if found=$("$APP" install-freecad --status 2>/dev/null); then
        say "$found"
        return 0
    fi
    choice=${OPENFILLET_INSTALL_FREECAD:-ask}
    if [ "$choice" = ask ]; then
        if can_ask; then
            say "OpenFillet uses FreeCAD (free, open source) as its CAD engine, and none was found."
            if [ "$(uname -s)" = Darwin ] && have brew; then
                say "It can be installed with Homebrew: brew install --cask freecad"
            elif ! "$APP" install-freecad --dry-run; then
                say "Install FreeCAD later with: openfillet install-freecad"
                return 0
            fi
            printf 'Install FreeCAD now? [Y/n] ' >/dev/tty
            read -r answer </dev/tty || answer=n
            case "$answer" in ""|y|Y|yes|Yes|YES) choice=yes ;; *) choice=no ;; esac
        else
            choice=no
        fi
    fi
    if [ "$choice" != yes ]; then
        say "FreeCAD was not found. Install it later with one command:"
        say "    openfillet install-freecad"
        say "or from https://www.freecad.org/downloads.php"
        return 0
    fi
    if [ "$(uname -s)" = Darwin ] && have brew; then
        if brew install --cask freecad; then
            "$APP" record-install --method "$METHOD" --installer install.sh --freecad brew >/dev/null 2>&1 || true
        else
            "$APP" install-freecad || warn "FreeCAD was not installed; run: openfillet install-freecad"
        fi
    else
        "$APP" install-freecad || warn "FreeCAD was not installed; run: openfillet install-freecad"
    fi
}

# ---------------------------------------------------------------------------------------------------
# the install record: what `openfillet uninstall` takes away again
# ---------------------------------------------------------------------------------------------------

record_install() {
    set -- --method "$METHOD" --installer install.sh --menu --app-command "$(dirname "$APP")/openfillet-app"
    case "$METHOD" in
        venv|files)
            set -- "$@" --app-home "$APP_HOME" --bin-dir "$BIN_DIR"
            for name in openfillet openfillet-app; do
                if [ -e "$BIN_DIR/$name" ] && ours "$BIN_DIR/$name"; then set -- "$@" --launcher "$BIN_DIR/$name"; fi
            done ;;
    esac
    "$APP" record-install "$@" || warn "the install could not be recorded; 'openfillet uninstall' may leave things behind"
}

# ---------------------------------------------------------------------------------------------------

main() {
    case "$(uname -s)" in
        Linux|Darwin) ;;
        MINGW*|MSYS*|CYGWIN*) die "on Windows, run in PowerShell: irm https://raw.githubusercontent.com/Amir-Parsian/openfillet/main/install.ps1 | iex" ;;
        *) die "this installer supports Linux and macOS; see $REPO_URL#install-and-start" ;;
    esac
    [ -n "${HOME:-}" ] || die "HOME is not set"
    [ "$(id -u)" -eq 0 ] && warn "running as root: OpenFillet is installed for root only (no root rights are needed)"

    SPEC=${OPENFILLET_SPEC:-openfillet}
    # Until a release is on PyPI, the default falls back to the source on GitHub.
    FALLBACK=""
    [ -z "${OPENFILLET_SPEC:-}" ] && FALLBACK=${OPENFILLET_FALLBACK_SPEC:-"openfillet @ $REPO_URL/archive/refs/heads/main.zip"}
    DATA_HOME=${XDG_DATA_HOME:-"$HOME/.local/share"}
    APP_HOME=${OPENFILLET_HOME:-"$DATA_HOME/openfillet/app"}
    BIN_DIR=${OPENFILLET_BIN_DIR:-"$HOME/.local/bin"}
    PATH_CHANGED=""
    METHOD=""

    find_python || true
    methods=${OPENFILLET_METHOD:-}
    if [ -z "$methods" ]; then
        have pipx && methods="$methods pipx"
        have uv && methods="$methods uv"
        [ -n "$PYTHON" ] && methods="$methods venv files"
    fi
    [ -n "$methods" ] || die "no Python 3.8 or newer was found. Install Python (https://www.python.org/downloads/) or uv (https://docs.astral.sh/uv/), or FreeCAD, then run this again."

    step "Installing OpenFillet ($SPEC)"
    APP=""
    for method in $methods; do
        case "$method" in
            pipx|uv|venv|files) ;;
            *) die "OPENFILLET_METHOD must be pipx, uv, venv or files" ;;
        esac
        if [ "$method" != pipx ] && [ "$method" != uv ] && [ -z "$PYTHON" ]; then
            warn "$method needs a Python 3.8 or newer"; continue
        fi
        say "with $method ..."
        status=0
        "with_$method" "$SPEC" || status=$?
        if [ "$status" -ne 0 ] && [ "$status" -ne 3 ] && [ -n "$FALLBACK" ]; then
            say "$SPEC is not available from PyPI here; installing from $REPO_URL instead"
            spec2=$FALLBACK
            [ "$method" = pipx ] && spec2=${FALLBACK#*" @ "}
            status=0
            "with_$method" "$spec2" || status=$?
        fi
        if [ "$status" -eq 0 ]; then
            METHOD=$method
            case "$method" in
                pipx) APP="${PIPX_BIN_DIR:-$HOME/.local/bin}/openfillet"
                      [ -x "$APP" ] || APP=$(command -v openfillet || true)
                      add_to_path "$(dirname "$APP")" ;;
                uv) APP="$(uv tool dir --bin)/openfillet"; add_to_path "$(dirname "$APP")" ;;
                *) link_launcher "$method"; add_to_path "$BIN_DIR" ;;
            esac
            break
        fi
        warn "installing with $method did not work; trying the next way"
    done
    [ -n "$APP" ] && [ -x "$APP" ] || die "OpenFillet could not be installed (tried:$methods)"
    "$APP" --version
    record_install

    step "Looking for FreeCAD"
    install_freecad

    step "Done"
    say "Start OpenFillet with:  openfillet"
    [ -n "$PATH_CHANGED" ] && say "(open a new terminal first, or run: export PATH=\"$(dirname "$APP"):\$PATH\")"
    say "On first start, add a model and its API key under Settings."
    say "To remove OpenFillet again:  openfillet uninstall"
}

main "$@"
