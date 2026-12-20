"""The slicers' bundled system profiles, read without the slicer.

PrusaSlicer keeps a vendor's printers, print settings and filaments in one INI file per vendor
(``profiles/PrusaResearch.ini``): sections ``[printer:Original Prusa MK4 0.4 nozzle]``,
``[print:0.20mm SPEED @MK4IS 0.4]`` and ``[filament:Prusament PLA @PG]`` that inherit from others
(``inherits = *commonMK4*; *PG*``; names in asterisks are templates). OrcaSlicer and its forks (Bambu
Studio, ElegooSlicer) keep one JSON file per preset under ``profiles/<Vendor>/{machine,process,filament}``
with a vendor index ``profiles/<Vendor>.json``, and each preset may name one parent in ``inherits``.

Here those are flattened into one complete configuration per preset, the way the slicer's GUI does it,
so the command line gets a self-contained file: the slicer's own command line cannot pick a system
preset by name in every version. Presets are chosen from a printer name, a layer height and a material
(:func:`choose`), and the keys that would run a program (``post_process``) are always removed, also from
configurations the user gives (:func:`sanitize`).
"""

from __future__ import annotations

import glob
import json
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import printers

# Keys that make a slicer run programs after slicing: never taken from any configuration.
UNSAFE_KEYS = ("post_process",)
# Keys that describe a preset, not a setting: not written to a flattened configuration.
_META_KEYS = ("inherits", "renamed_from", "instantiation", "setting_id", "base_id", "is_custom_defined",
              "alias", "description")
MAX_DEPTH = 32


class ProfileError(Exception):
    """A profile that cannot be found or read; the message says what to do."""


def _unquote(value: str) -> str:
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        try:
            return json.loads(v)  # PrusaSlicer writes C-style escapes, a subset of JSON's
        except ValueError:
            return v[1:-1]
    return v


def _split_names(value: str) -> List[str]:
    return [_unquote(p) for p in value.split(";") if p.strip()]


# ----------------------------------------------------------------------
# PrusaSlicer: vendor INI bundles
# ----------------------------------------------------------------------

def parse_ini(text: str) -> Dict[str, Dict[str, str]]:
    """Sections of a PrusaSlicer INI file: ``{"printer:Name": {key: value}}``; keys before any section
    (a plain exported config) go under ``""``."""
    out: Dict[str, Dict[str, str]] = {"": {}}
    current = out[""]
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and line.endswith("]"):
            current = out.setdefault(line[1:-1].strip(), {})
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            current[key.strip()] = value.strip()
    return out


class IniBundle:
    """One vendor's PrusaSlicer system presets (one vendor INI file). Presets inherit only within it."""

    def __init__(self, sections: Dict[str, Dict[str, str]], vendor: str = "", path: str = "") -> None:
        self.sections = sections
        self.vendor = vendor
        self.path = path
        self._flat: Dict[str, Dict[str, str]] = {}

    @classmethod
    def read(cls, path: str) -> "IniBundle":
        with open(path, encoding="utf-8", errors="replace") as fh:
            parsed = parse_ini(fh.read())
        parsed.pop("", None)
        return cls(parsed, os.path.splitext(os.path.basename(path))[0], path)

    def names(self, kind: str) -> List[str]:
        """Names of the presets of ``kind`` (printer, print, filament) a user can choose (no templates);
        printers only for filament printing (FFF)."""
        prefix = kind + ":"
        out = []
        for sec in self.sections:
            if not sec.startswith(prefix):
                continue
            name = sec[len(prefix):]
            if name.startswith("*") and name.endswith("*"):
                continue
            if kind == "printer" and self.flatten("printer", name).get("printer_technology", "FFF") != "FFF":
                continue
            out.append(name)
        return out

    def has(self, kind: str, name: str) -> bool:
        return "%s:%s" % (kind, name) in self.sections

    def flatten(self, kind: str, name: str, _depth: int = 0) -> Dict[str, str]:
        key = "%s:%s" % (kind, name)
        if key in self._flat:
            return self._flat[key]
        sec = self.sections.get(key)
        if sec is None:
            raise ProfileError("no %s profile called %r" % (kind, name))
        if _depth > MAX_DEPTH:
            raise ProfileError("the %s profile %r inherits in a loop" % (kind, name))
        out: Dict[str, str] = {}
        for parent in _split_names(sec.get("inherits", "")):
            out.update(self.flatten(kind, parent, _depth + 1))
        out.update(sec)
        self._flat[key] = out
        return out


def load_ini_bundles(folders: Sequence[str]) -> List[IniBundle]:
    """The vendor bundles of PrusaSlicer's profiles folders; a vendor file in a later folder (the user's
    updated profiles) replaces the same file of an earlier one."""
    files: Dict[str, str] = {}
    for folder in folders:
        for path in sorted(glob.glob(os.path.join(folder, "*.ini"))):
            if os.path.basename(path).lower() != "templates.ini":  # filament templates for any printer
                files[os.path.basename(path)] = path
    out = []
    for name in sorted(files, key=lambda n: (n != "PrusaResearch.ini", n.lower())):
        try:
            out.append(IniBundle.read(files[name]))
        except OSError:
            continue
    return out


def prusa_config(bundle: IniBundle, printer: str, print_: str, filament: str) -> Dict[str, str]:
    """One complete PrusaSlicer configuration from a printer, print and filament preset."""
    out: Dict[str, str] = {}
    for kind, name in (("printer", printer), ("print", print_), ("filament", filament)):
        out.update(bundle.flatten(kind, name))
    for key in _META_KEYS:
        out.pop(key, None)
    for key in ("compatible_printers", "compatible_printers_condition", "compatible_prints",
                "compatible_prints_condition"):
        out[key] = '""' if key.endswith("printers") or key.endswith("prints") else ""
    out["printer_settings_id"] = printer
    out["print_settings_id"] = print_
    out["filament_settings_id"] = '"%s"' % filament.replace('"', "'")
    return sanitize(out)


def write_ini(config: Dict[str, str], path: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# written by OpenFillet from the slicer's system profiles\n")
        for key in sorted(config):
            fh.write("%s = %s\n" % (key, config[key]))


# ----------------------------------------------------------------------
# OrcaSlicer, Bambu Studio, ElegooSlicer: JSON presets
# ----------------------------------------------------------------------

_JSON_KINDS = {"printer": "machine", "print": "process", "filament": "filament"}


class JsonProfiles:
    """OrcaSlicer-family system presets: ``profiles/<Vendor>.json`` indexes and the preset files."""

    def __init__(self, root: str) -> None:
        self.root = root
        # kind -> name -> (vendor, path): the first vendor's; own: (kind, vendor, name) -> path
        self.index: Dict[str, Dict[str, Tuple[str, str]]] = {"machine": {}, "process": {}, "filament": {}}
        self.own: Dict[Tuple[str, str, str], str] = {}
        self._cache: Dict[str, Dict[str, Any]] = {}
        for vendor_file in sorted(glob.glob(os.path.join(root, "*.json"))):
            vendor = os.path.splitext(os.path.basename(vendor_file))[0]
            data = _read_json(vendor_file)
            if not isinstance(data, dict):
                continue
            for kind in ("machine", "process", "filament"):
                for item in data.get(kind + "_list") or []:
                    if isinstance(item, dict) and item.get("name") and item.get("sub_path"):
                        path = os.path.join(root, vendor, *str(item["sub_path"]).split("/"))
                        self.index[kind].setdefault(str(item["name"]), (vendor, path))
                        self.own[(kind, vendor, str(item["name"]))] = path
        if not any(self.index.values()):  # no vendor indexes: name the presets by their files
            for kind in ("machine", "process", "filament"):
                for path in sorted(glob.glob(os.path.join(root, "*", kind, "**", "*.json"), recursive=True)):
                    vendor = os.path.relpath(path, root).split(os.sep)[0]
                    name = os.path.splitext(os.path.basename(path))[0]
                    self.index[kind].setdefault(name, (vendor, path))
                    self.own[(kind, vendor, name)] = path

    def _path(self, kind: str, name: str, vendor: str = "") -> Tuple[str, str]:
        k = _JSON_KINDS.get(kind, kind)
        if vendor and (k, vendor, name) in self.own:  # a parent of the same vendor first
            return vendor, self.own[(k, vendor, name)]
        hit = self.index[k].get(name)
        if hit is None:
            raise ProfileError("no %s profile called %r" % (kind, name))
        return hit

    def raw(self, kind: str, name: str, vendor: str = "") -> Dict[str, Any]:
        path = self._path(kind, name, vendor)[1]
        if path not in self._cache:
            data = _read_json(path)
            if not isinstance(data, dict):
                raise ProfileError("could not read the %s profile %r (%s)" % (kind, name, path))
            self._cache[path] = data
        return self._cache[path]

    def names(self, kind: str, instantiable: bool = True) -> List[str]:
        k = _JSON_KINDS.get(kind, kind)
        if not instantiable:
            return list(self.index[k])
        out = []
        for name in self.index[k]:
            try:
                data = self.raw(kind, name)
            except ProfileError:
                continue
            if str(data.get("instantiation", "true")).lower() != "false":
                out.append(name)
        return out

    def vendor(self, kind: str, name: str) -> str:
        hit = self.index[_JSON_KINDS.get(kind, kind)].get(name)
        return hit[0] if hit else ""

    def has(self, kind: str, name: str) -> bool:
        return name in self.index[_JSON_KINDS.get(kind, kind)]

    def flatten(self, kind: str, name: str, _depth: int = 0, _vendor: str = "") -> Dict[str, Any]:
        if _depth > MAX_DEPTH:
            raise ProfileError("the %s profile %r inherits in a loop" % (kind, name))
        vendor = self._path(kind, name, _vendor)[0]
        data = self.raw(kind, name, _vendor)
        out: Dict[str, Any] = {}
        parent = data.get("inherits")
        if parent:
            out.update(self.flatten(kind, str(parent), _depth + 1, vendor))
        out.update(data)
        return out


def orca_preset(profiles: JsonProfiles, kind: str, name: str) -> Dict[str, Any]:
    """A flattened preset as a user preset file the command line loads without looking anything up."""
    data = profiles.flatten(kind, name)
    for key in _META_KEYS:
        data.pop(key, None)
    data["name"] = name
    data["type"] = _JSON_KINDS[kind]
    data["from"] = "User"
    data["inherits"] = ""
    data[{"printer": "printer_settings_id", "print": "print_settings_id",
          "filament": "filament_settings_id"}[kind]] = [name] if kind == "filament" else name
    return sanitize(data)


def write_json(data: Dict[str, Any], path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, sort_keys=True)


def _read_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


# ----------------------------------------------------------------------
# user configurations
# ----------------------------------------------------------------------

def sanitize(config: Dict[str, Any]) -> Dict[str, Any]:
    """``config`` without anything that would run a program after slicing."""
    for key in UNSAFE_KEYS:
        if key in config:
            config[key] = [] if isinstance(config[key], list) else ""
    return config


def read_user_ini(path: str) -> Dict[str, str]:
    """A PrusaSlicer configuration the user exported (``File > Export > Export Config``) or the
    configuration stored in a PrusaSlicer 3MF project or G-code."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".3mf":
        import zipfile

        try:
            with zipfile.ZipFile(path) as zf:
                names = {n.lower(): n for n in zf.namelist()}
                member = names.get("metadata/slic3r_pe.config")
                if member is None:
                    raise ProfileError("%s holds no PrusaSlicer configuration (Metadata/Slic3r_PE.config); "
                                       "export the configuration from PrusaSlicer as an .ini instead"
                                       % os.path.basename(path))
                text = zf.read(member).decode("utf-8", "replace")
        except (OSError, zipfile.BadZipFile) as e:
            raise ProfileError("could not read %s: %s" % (os.path.basename(path), e))
    else:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError as e:
            raise ProfileError("could not read %s: %s" % (os.path.basename(path), e))
    values = {}
    for line in text.splitlines():  # G-code and 3MF configs are '; key = value' comment lines
        m = re.match(r"^\s*;?\s*([a-z][a-z0-9_]*)\s*=\s?(.*)$", line)
        if m:
            values[m.group(1)] = m.group(2).rstrip()
    if "layer_height" not in values and "printer_technology" not in values:
        raise ProfileError("%s does not look like a PrusaSlicer configuration" % os.path.basename(path))
    return sanitize(values)


def read_user_json(path: str) -> Dict[str, Any]:
    data = _read_json(path)
    if not isinstance(data, dict):
        raise ProfileError("could not read %s as an OrcaSlicer preset (JSON)" % os.path.basename(path))
    return sanitize(data)


# ----------------------------------------------------------------------
# choosing presets
# ----------------------------------------------------------------------

def _num(value: Any) -> Optional[float]:
    if isinstance(value, list):
        value = value[0] if value else None
    try:
        return float(str(value).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None


def _first(value: Any) -> str:
    if isinstance(value, list):
        return str(value[0]) if value else ""
    return _unquote(str(value or "")).split(";")[0].strip()


def _suffix(name: str) -> str:
    return name[name.index("@"):].strip() if "@" in name else ""


def match_printer(names: Iterable[str], text: str, nozzle: Optional[float] = None) -> Optional[str]:
    """The printer preset ``text`` means: the exact name, or the one holding every word of ``text`` (or of
    the table entry it names) with the fewest other words, with the 0.4 mm nozzle unless asked."""
    names = list(names)
    if text in names:
        return text
    lower = {n.lower(): n for n in names}
    if text.lower() in lower:
        return lower[text.lower()]
    queries = [printers.tokens(text)]
    entry = printers.find_printer(text)
    if entry is not None:
        queries += [printers.tokens(a) for a in (entry.name,) + entry.aliases]
    want_nozzle = "%g" % (nozzle or 0.4)
    best: Optional[Tuple[Tuple[float, ...], str]] = None
    for name in names:
        toks = printers.tokens(name)
        for qi, q in enumerate(queries):
            extra = printers._score([t for t in q if t not in ("nozzle",)], toks)
            if extra is None:
                continue
            nozzles = re.findall(r"(\d+(?:\.\d+)?)\s*(?:mm)?\s*nozzle", name.lower())
            wrong_nozzle = bool(nozzles) and nozzles[0] != want_nozzle
            key = (float(wrong_nozzle), float(qi > 0), extra, float(len(name)))
            if best is None or key < best[0]:
                best = (key, name)
    if best is None or (best[0][0] and nozzle is not None):
        return None
    return best[1]


def _quality_word(name: str) -> str:
    m = re.search(r"\d+(?:\.\d+)?mm\s+(\w+)", name)
    return m.group(1).lower() if m else ""


def choose_print(candidates: Dict[str, float], default: str, layer_height: Optional[float]) -> str:
    """The print preset: the printer's default, or for another layer height the preset of the same family
    (the same '@...' suffix and quality word, such as 'SPEED' or 'Standard') with the nearest layer height."""
    if layer_height is None or not candidates:
        return default
    if default in candidates and abs(candidates[default] - layer_height) < 1e-6:
        return default
    suffix, word = _suffix(default), _quality_word(default)

    def key(item: Tuple[str, float]) -> Tuple[float, float, float, str]:
        name, lh = item
        return (abs(lh - layer_height), float(_suffix(name) != suffix), float(_quality_word(name) != word), name)

    return min(candidates.items(), key=key)[0]


def choose_filament(candidates: Dict[str, str], default: str, material: Optional[str]) -> str:
    """The filament preset for a material ('PETG'): a preset of that type for this printer, the generic
    one first, and the one written like the printer's default ('Prusament PLA @MK4IS' ->
    'Prusament PETG @MK4IS'). ``candidates`` maps preset names to their filament type."""
    if not material:
        return default
    if material in candidates:
        return material
    fil = printers.find_filament(material)
    if fil is None:
        lowered = {n.lower(): n for n in candidates}
        if material.lower() in lowered:
            return lowered[material.lower()]
        raise ProfileError("unknown material %r; use one of %s, or a filament profile name"
                           % (material, ", ".join(printers.filament_names())))
    want = {"TPU": ("TPU", "FLEX"), "PA": ("PA", "NYLON", "PA6", "PA12", "PA-CF", "PA11")}.get(fil.key, (fil.key,))
    typed = [n for n, t in candidates.items() if (t or "").upper() in want]
    if not typed:
        raise ProfileError("this printer has no %s filament profile; give the filament profile's name as "
                           "material, or a config file" % fil.key)
    default_type = candidates.get(default, "")
    if default and (default_type or "").upper() in want:
        return default
    swapped = default
    if default_type:
        swapped = re.sub(re.escape(default_type), fil.key, default, flags=re.I)
    if swapped in typed:
        return swapped
    suffix = _suffix(default)
    fibre_asked = bool(re.search(r"\b(cf|gf|carbon|glass|fiber|fibre)\b", material.lower()))

    def key(name: str) -> Tuple[float, float, float, float, float, str]:
        low = name.lower()
        brand = 0.0 if low.startswith("generic") else 1.0 if default and low.split()[0] == default.lower().split()[0] else 2.0
        plain = 0.0 if re.search(r"\b%s\b" % re.escape(fil.key.lower()), low) else 1.0
        filled = float(bool(re.search(r"\b(cf|gf|carbon|glass|fiber|fibre)\b", low)) != fibre_asked)
        return (filled, brand, float(_suffix(name) != suffix), plain, float(len(name)), name)

    return min(typed, key=key)


def bundle_choices(bundle: IniBundle, printer: str) -> Tuple[Dict[str, float], Dict[str, str]]:
    """PrusaSlicer print presets (with their layer heights) and filament presets (with their types) that
    suit ``printer``: their ``compatible_printers_condition`` is checked for the printer model and nozzle
    the way PrusaSlicer's own profiles write it (see :func:`compatible`)."""
    pcfg = bundle.flatten("printer", printer)
    prints = {}
    for name in bundle.names("print"):
        cfg = bundle.flatten("print", name)
        if compatible(cfg, pcfg, printer):
            lh = _num(cfg.get("layer_height"))
            if lh:
                prints[name] = lh
    fils = {}
    for name in bundle.names("filament"):
        cfg = bundle.flatten("filament", name)
        if compatible(cfg, pcfg, printer):
            fils[name] = _first(cfg.get("filament_type", ""))
    return prints, fils


def compatible(cfg: Dict[str, str], printer_cfg: Dict[str, str], printer_name: str) -> bool:
    """Whether a print or filament preset suits a printer. ``compatible_printers`` (a list of names) wins;
    otherwise the condition is evaluated for the forms PrusaSlicer's profiles use: ``printer_notes=~/.*X.*/``,
    ``printer_model=="X"``, ``nozzle_diameter[0]==0.4`` (and !=, <, >), joined by and/or/not and brackets.
    Anything else counts as compatible."""
    names = _split_names(cfg.get("compatible_printers", "")) if cfg.get("compatible_printers", "").strip('" ') else []
    if names:
        return printer_name in names
    cond = _unquote(cfg.get("compatible_printers_condition", "") or "")
    if not cond.strip():
        return True
    try:
        return bool(_Condition(cond, printer_cfg).value())
    except Exception:
        return True


class _Condition:
    """A tiny evaluator for PrusaSlicer's compatibility conditions (see :func:`compatible`)."""

    _TOKEN = re.compile(r'\s*(?:(?P<re>=~|!~)\s*/(?P<pat>(?:\\/|[^/])*)/|(?P<op>==|!=|<=|>=|<|>|\(|\))|'
                        r'(?P<str>"(?:\\"|[^"])*")|(?P<num>-?\d+(?:\.\d+)?)|(?P<word>[A-Za-z_][A-Za-z0-9_]*)'
                        r'(?:\[(?P<idx>\d+)\])?)')

    def __init__(self, text: str, cfg: Dict[str, str]) -> None:
        self.cfg = cfg
        self.toks: List[Tuple[str, Any]] = []
        pos = 0
        text = text.strip()
        while pos < len(text):
            m = self._TOKEN.match(text, pos)
            if not m or m.end() == pos:
                raise ValueError("cannot read %r" % text[pos:])
            pos = m.end()
            if m.group("re"):
                self.toks.append((m.group("re"), m.group("pat").replace("\\/", "/")))
            elif m.group("op"):
                self.toks.append(("op", m.group("op")))
            elif m.group("str"):
                self.toks.append(("val", json.loads(m.group("str"))))
            elif m.group("num"):
                self.toks.append(("val", float(m.group("num"))))
            else:
                word = m.group("word")
                if word in ("and", "or", "not"):
                    self.toks.append(("op", word))
                elif word in ("true", "false"):
                    self.toks.append(("val", word == "true"))
                else:
                    self.toks.append(("var", (word, int(m.group("idx") or 0))))
        self.i = 0

    def _peek(self) -> Optional[Tuple[str, Any]]:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def _take(self) -> Tuple[str, Any]:
        tok = self.toks[self.i]
        self.i += 1
        return tok

    def value(self) -> Any:
        v = self._or()
        if self.i != len(self.toks):
            raise ValueError("trailing tokens")
        return v

    def _or(self) -> Any:
        v = self._and()
        while self._peek() == ("op", "or"):
            self._take()
            r = self._and()
            v = bool(v) or bool(r)
        return v

    def _and(self) -> Any:
        v = self._not()
        while self._peek() == ("op", "and"):
            self._take()
            r = self._not()
            v = bool(v) and bool(r)
        return v

    def _not(self) -> Any:
        if self._peek() == ("op", "not"):
            self._take()
            return not self._not()
        return self._cmp()

    def _cmp(self) -> Any:
        left = self._atom()
        tok = self._peek()
        if tok and tok[0] in ("=~", "!~"):
            self._take()
            hit = re.match(tok[1] + r"\Z", str(left), re.S) is not None
            return hit if tok[0] == "=~" else not hit
        if tok and tok[0] == "op" and tok[1] in ("==", "!=", "<", ">", "<=", ">="):
            self._take()
            right = self._atom()
            if isinstance(left, float) or isinstance(right, float):
                left, right = _num(left), _num(right)
                if left is None or right is None:
                    return False
            else:
                left, right = str(left), str(right)
            op = tok[1]
            return {"==": left == right, "!=": left != right, "<": left < right, ">": left > right,
                    "<=": left <= right, ">=": left >= right}[op]
        return left

    def _atom(self) -> Any:
        tok = self._take()
        if tok == ("op", "("):
            v = self._or()
            if self._take() != ("op", ")"):
                raise ValueError("missing )")
            return v
        if tok[0] == "val":
            return tok[1]
        if tok[0] == "var":
            name, idx = tok[1]
            raw = self.cfg.get(name)
            if raw is None:
                return ""
            parts = raw.split(",") if not raw.startswith('"') else [raw]
            value = _unquote(parts[min(idx, len(parts) - 1)]) if parts else ""
            value = value.replace("\\n", "\n")
            num = _num(value)
            return num if num is not None and re.match(r"^-?[\d.]+$", value.strip()) else value
        raise ValueError("unexpected %r" % (tok,))


def json_choices(profiles: JsonProfiles, printer: str) -> Tuple[Dict[str, float], Dict[str, str]]:
    """OrcaSlicer process presets (with layer heights) and filament presets (with types) for ``printer``:
    those that list it in ``compatible_printers``, and filaments that list no printer at all."""
    prints, fils = {}, {}
    for name in profiles.names("print"):
        cfg = profiles.flatten("print", name)
        if printer in (cfg.get("compatible_printers") or []):
            lh = _num(cfg.get("layer_height"))
            if lh:
                prints[name] = lh
    for name in profiles.names("filament"):
        cfg = profiles.flatten("filament", name)
        listed = cfg.get("compatible_printers") or []
        if printer in listed or (not listed and not cfg.get("compatible_printers_condition")):
            fils[name] = _first(cfg.get("filament_type", ""))
    return prints, fils
