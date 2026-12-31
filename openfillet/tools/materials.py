"""Engineering materials: name lookup, unit helpers and storage on FreeCAD objects.

The materials themselves, with their properties and sources, are the rows of ``material_library.py``
(re-exported here as ``MATERIALS``, ``BY_KEY``, ``BY_NAME``); this module finds one by a name a person
would type, and stores it on objects.

FreeCAD 1.0+ ships a material library (``import Materials``). Where it holds the same material with
the same density, that library material is the one stored on objects (``ShapeMaterial``), so FreeCAD's
own tools see it. Names that are not in the table are looked up in FreeCAD's library. Everything else
(FreeCAD 0.21, custom densities, materials FreeCAD does not have) is stored in two custom properties,
``CopilotMaterial`` and ``CopilotDensity``, which are saved in the FCStd file.

Nothing here imports FreeCAD at module import time.
"""

from __future__ import annotations

import difflib
import re
import warnings
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .material_library import (BY_FREECAD_UUID, BY_KEY, BY_NAME, CATEGORIES, MATERIALS, SORT_KEYS, Material,
                               in_category, record, sort_materials)
from .registry import ToolError

# ----------------------------------------------------------------------
# units
# ----------------------------------------------------------------------

KG_M3_TO_KG_MM3 = 1e-9  # 1 kg/m^3 = 1e-9 kg/mm^3
MM3_PER_CM3 = 1000.0


def mass_kg(volume_mm3: float, density_kg_m3: float) -> float:
    """Mass in kg of a volume in mm^3 at a density in kg/m^3."""
    return volume_mm3 * density_kg_m3 * KG_M3_TO_KG_MM3


def mass_g(volume_mm3: float, density_kg_m3: float) -> float:
    return mass_kg(volume_mm3, density_kg_m3) * 1000.0


def volume_cm3(volume_mm3: float) -> float:
    return volume_mm3 / MM3_PER_CM3


def inertia_kg_mm2(unit_density_inertia_mm5: float, density_kg_m3: float) -> float:
    """Scale a unit-density moment of inertia (mm^5, as FreeCAD's MatrixOfInertia) to kg*mm^2."""
    return unit_density_inertia_mm5 * density_kg_m3 * KG_M3_TO_KG_MM3


def g_cm3_to_kg_m3(density_g_cm3: float) -> float:
    return density_g_cm3 * 1000.0


def density_note_for(name: str) -> Optional[str]:
    """The caveat on a built-in material's density (e.g. infill for printed plastics), if any."""
    m = BY_NAME.get(name)
    return m.density_note if m is not None else None

# Generic names: the material assumed for them and why.
_GENERIC: Dict[str, Tuple[str, str]] = {}


def _generic(keys: Sequence[str], material: str, why: str) -> None:
    for k in keys:
        _GENERIC[k] = (material, why)


_generic(("aluminium", "al", "alu"), "al-6061-t6", "6061-T6, the most common general-purpose alloy")
_generic(("steel", "mildsteel", "structuralsteel", "plainsteel"), "steel-s235", "structural (mild) steel S235")
_generic(("carbonsteel", "lowcarbonsteel"), "steel-1018", "low-carbon steel 1018 / C15")
_generic(("stainless", "stainlesssteel", "inox", "ss"), "ss-304", "stainless steel 304, the most common grade")
_generic(("titanium", "ti"), "ti-6al-4v",
         "Ti-6Al-4V (Grade 5), the most common titanium alloy; commercially pure titanium is 4510 kg/m^3")
_generic(("brass",), "brass-c36000", "free-cutting brass C36000, the usual machining brass")
_generic(("copper", "cu"), "copper-c11000", "pure (ETP) copper C11000")
_generic(("castiron", "greyiron", "greycastiron"), "cast-iron-gjl-250", "grey cast iron EN-GJL-250")
_generic(("nylon", "polyamide", "pa"), "pa12",
         "PA12, the usual nylon for 3D printing; machined nylon stock is PA6 or PA66, which are heavier")
_generic(("acetal",), "pom-c", "acetal copolymer POM-C")
_generic(("oak",), "oak-white", "white oak at 12 % moisture; red and European oak are about 700 kg/m^3")
_generic(("pine",), "pine-scots", "Scots pine at 12 % moisture; white pine is lighter, about 420 kg/m^3")
_generic(("castaluminium",), "al-a356-t6", "the casting alloy A356-T6 (AlSi7Mg0.3); die castings are A380")
_generic(("alloysteel",), "steel-4140", "42CrMo4 / 4140, quenched and tempered, the most common alloy steel")
_generic(("springsteel",), "steel-51crv4", "51CrV4 at spring hardness")
_generic(("freemachiningstainless", "freecuttingstainless", "freemachiningstainlesssteel",
          "freecuttingstainlesssteel"), "ss-303", "stainless steel 303, the usual free-machining grade")
_generic(("ductileiron", "ductilecastiron", "nodulariron", "nodularcastiron", "sgiron", "spheroidalgraphiteiron"),
         "cast-iron-gjs-400-15", "ductile cast iron EN-GJS-400-15, the weakest common grade")
_generic(("bronze",), "bronze-c93200", "bearing bronze C93200 (SAE 660), the usual bronze bar; phosphor bronze "
                                         "and aluminium bronze are stronger")
_generic(("inconel", "nickelalloy", "nickelsuperalloy", "superalloy"), "ni-718", "Inconel 718, aged, the most used nickel superalloy")
_generic(("magnesium", "mg"), "mg-az31b", "AZ31B, the usual wrought magnesium alloy; die castings are AZ91D")
_generic(("zinc", "zn", "zamak", "mazak"), "zn-zamak-3",
         "Zamak 3, the usual zinc die-casting alloy; pure zinc is 7140 kg/m^3")
_generic(("tungsten", "tungstenalloy"), "tungsten-heavy-alloy",
         "tungsten heavy alloy with 90 % tungsten, the machinable form; pure tungsten is 19300 kg/m^3")
_generic(("polyethylene", "pe"), "hdpe", "high-density polyethylene (HDPE)")
_generic(("rubber", "elastomer"), "nbr-70", "nitrile rubber (NBR) of 70 Shore A, the standard seal compound")
_generic(("glass",), "glass-soda-lime", "soda-lime (window) glass; borosilicate glass is lighter, 2230 kg/m^3")
_generic(("ceramic",), "alumina-995", "99.5 % alumina, the most common technical ceramic")
_generic(("concrete",), "concrete-c30", "plain concrete of strength class C30/37")
_generic(("plywood",), "plywood-birch", "birch plywood; softwood plywood is lighter")
_generic(("beech",), "beech-european", "European beech at 12 % moisture")
_generic(("maple",), "maple-hard", "hard (sugar) maple at 12 % moisture; soft maples are lighter")
_generic(("ash",), "ash-white", "white ash at 12 % moisture")
_generic(("walnut",), "walnut-black", "black walnut at 12 % moisture")
_generic(("spruce",), "spruce-norway", "Norway spruce at 12 % moisture")

_FILLER = {"alloy", "alloys", "material", "generic", "aa", "en", "aw", "aisi", "sae", "astm", "uns", "type",
           "grade", "din", "werkstoff", "nr", "no"}


def _tokens(text: str) -> List[str]:
    s = str(text).lower().replace("aluminum", "aluminium").replace("fiberboard", "fibreboard").replace("gray", "grey")
    return re.findall(r"[a-z]+|\d+", s)


def normalize(text: str) -> str:
    """Lower-case letters and digits only, without filler words ('Al 6061-T6 alloy' -> 'al6061t6')."""
    return "".join(t for t in _tokens(text) if t not in _FILLER)


def _core(tokens: Sequence[str], family: Sequence[str]) -> Tuple[str, ...]:
    return tuple(t for t in tokens if t not in _FILLER and t not in family)


# ----------------------------------------------------------------------
# FreeCAD's material library (FreeCAD 1.0+)
# ----------------------------------------------------------------------

DEFAULT_FREECAD_UUIDS = {"7f9fd73b-50c9-41d8-b7b2-575a030c1eeb"}  # "Default": a unit-density placeholder


@dataclass(frozen=True)
class LibraryMaterial:
    uuid: str
    name: str
    density: float  # kg/m^3
    path: str = ""


def material_density(material: Any) -> Optional[float]:
    """Density in kg/m^3 of a FreeCAD ``Materials.Material`` (None if it has none)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            if not material.hasPhysicalProperty("Density"):
                return None
            q = material.getPhysicalValue("Density")
        except Exception:
            return None
        if q is None:
            return None
        try:
            value = float(q.getValueAs("kg/m^3")) if hasattr(q, "getValueAs") else float(q)
        except Exception:
            return None
    return value if value > 0 else None


def is_default_material(material: Any) -> bool:
    try:
        return material.UUID in DEFAULT_FREECAD_UUIDS or material.Name in ("", "Default", "None")
    except Exception:
        return True


def material_manager() -> Any:
    """FreeCAD's MaterialManager, or None (FreeCAD 0.21, or no FreeCAD)."""
    try:
        import Materials  # type: ignore

        return Materials.MaterialManager()
    except Exception:
        return None


_LIBRARY: Dict[str, Optional[List[LibraryMaterial]]] = {}


def load_library(manager: Any = None) -> Optional[List[LibraryMaterial]]:
    """The materials with a density in FreeCAD's library, or None when there is no library.

    Without ``manager`` the result is cached for the session (the library rarely changes)."""
    cache = manager is None
    if cache and "default" in _LIBRARY:
        return _LIBRARY["default"]
    manager = manager if manager is not None else material_manager()
    out: Optional[List[LibraryMaterial]] = None
    if manager is not None:
        try:
            items = list(manager.Materials.items())
        except Exception:
            items = None
        if items is not None:
            out = []
            for uuid, m in items:
                if is_default_material(m):
                    continue
                density = material_density(m)
                if density is None:
                    continue
                try:
                    path = "%s/%s" % (m.LibraryName, m.Directory)
                except Exception:
                    path = ""
                out.append(LibraryMaterial(str(uuid), str(m.Name), density, path))
            out.sort(key=lambda lm: (not lm.path.startswith("System/Standard"), lm.name.lower(), lm.uuid))
    if cache:
        _LIBRARY["default"] = out
    return out


def _library_keys(lm: LibraryMaterial) -> List[str]:
    """Ways to name a library material: 'Steel-1C45' -> 'steel1c45', '1c45'; 'PP-Generic' -> 'pp'."""
    tokens = _tokens(lm.name)
    keys = ["".join(t for t in tokens if t not in _FILLER)]
    if len(tokens) > 1:
        keys.append("".join(t for t in tokens[1:] if t not in _FILLER))
    return [k for k in keys if k]


# ----------------------------------------------------------------------
# lookup
# ----------------------------------------------------------------------

@dataclass
class Resolved:
    """A material ready to assign or to compute with."""

    name: str
    density: float  # kg/m^3
    source: str  # "built-in", "FreeCAD library" or "custom"
    material: Optional[Material] = None
    freecad_uuid: Optional[str] = None  # library material to store in ShapeMaterial
    freecad_name: Optional[str] = None
    assumption: Optional[str] = None

    def describe(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"material": self.name, "density_kg_m3": round(self.density, 3), "source": self.source}
        if self.freecad_name and self.freecad_name != self.name:
            out["freecad_material"] = self.freecad_name
        if self.assumption:
            out["assumption"] = self.assumption
        if self.material is not None:
            out.update(self.material.properties())
            notes = [n for n in (self.material.density_note, self.material.note) if n]
            if notes:
                out["note"] = "; ".join(notes)
        return out


USE_FREECAD: Any = object()  # sentinel: look in FreeCAD's library when it is available

# A FreeCAD library material stands in for a table entry only if their densities agree this closely.
_SAME_DENSITY = 1e-3


def _builtin(m: Material, library: Optional[List[LibraryMaterial]], assumption: Optional[str] = None) -> Resolved:
    res = Resolved(m.name, float(m.density), "built-in", m, assumption=assumption)
    if m.freecad_uuid and library:
        for lm in library:
            if lm.uuid == m.freecad_uuid and abs(lm.density - m.density) <= _SAME_DENSITY * m.density:
                res.freecad_uuid, res.freecad_name = lm.uuid, lm.name
                break
    return res


def _from_library(lm: LibraryMaterial, library: List[LibraryMaterial]) -> Resolved:
    m = BY_FREECAD_UUID.get(lm.uuid)
    if m is not None and abs(lm.density - m.density) <= _SAME_DENSITY * m.density:
        return _builtin(m, library)
    return Resolved(lm.name, lm.density, "FreeCAD library", freecad_uuid=lm.uuid, freecad_name=lm.name)


def _unique(matches: List[LibraryMaterial]) -> List[LibraryMaterial]:
    """Collapse duplicate names (FreeCAD ships some materials twice) with the same density."""
    out: List[LibraryMaterial] = []
    for lm in matches:
        if not any(o.name == lm.name and abs(o.density - lm.density) < 1e-6 * lm.density for o in out):
            out.append(lm)
    return out


def find_material(name: str, library: Any = USE_FREECAD) -> Resolved:
    """Resolve a material name, ignoring case, punctuation and common aliases.

    Order: an exact FreeCAD library name, a generic name (an assumption is recorded), a table entry
    or alias, then a FreeCAD library name without its category or "Generic" ("1C45" -> Steel-1C45).
    Raises ToolError listing the closest matches when nothing fits."""
    if library is USE_FREECAD:
        library = load_library()
    text = (name or "").strip()
    key = normalize(text)
    if not key:
        raise ToolError("material name is empty. Pass a material name, or density in kg/m^3.")
    tokens = _tokens(text)

    if library:
        exact = _unique([lm for lm in library if normalize(lm.name) == key and _tokens(lm.name) == tokens])
        if len(exact) == 1:
            return _from_library(exact[0], library)

    for generic in ("".join(tokens), key):  # with its filler words first: "alloy steel" is not "steel"
        if generic in _GENERIC:
            m = BY_KEY[_GENERIC[generic][0]]
            return _builtin(m, library, "'%s' is not a specific grade; assumed %s" % (text, _GENERIC[generic][1]))

    hits: List[Material] = []
    for m in MATERIALS:
        query = _core(tokens, m.family)
        if not query:
            continue
        for alias in (m.name,) + m.aliases:
            if _core(_tokens(alias), m.family) == query:
                hits.append(m)
                break
    if len(hits) == 1:
        return _builtin(hits[0], library)
    if len(hits) > 1:
        raise ToolError("material %r is ambiguous: it could be %s. Use the full name."
                        % (text, ", ".join(_label(m.name, m.density) for m in hits)))

    if library:
        loose = _unique([lm for lm in library if key in _library_keys(lm)])
        if len(loose) == 1:
            res = _from_library(loose[0], library)
            if res.material is None and "generic" in _tokens(loose[0].name) and "generic" not in tokens:
                res.assumption = "'%s' is not a specific material; used FreeCAD's %s" % (text, loose[0].name)
            return res
        if len(loose) > 1:
            raise ToolError("material %r matches several FreeCAD materials: %s. Use the full name."
                            % (text, ", ".join(_label(lm.name, lm.density) for lm in loose[:10])))

    raise ToolError(_unknown_message(text, library))


def custom_material(density: float, name: Optional[str] = None) -> Resolved:
    if not density or density <= 0:
        raise ToolError("density must be a positive number in kg/m^3 (e.g. 2700 for aluminium)")
    label = (name or "").strip() or "Custom (%g kg/m^3)" % density
    return Resolved(label, float(density), "custom")


def resolve(material: Optional[str], density: Optional[float], library: Any = USE_FREECAD) -> Optional[Resolved]:
    """A tool's material/density arguments: density makes a custom material (named by material)."""
    if density is not None:
        return custom_material(density, material)
    if material:
        return find_material(material, library)
    return None


def _label(name: str, density: float) -> str:
    return "%s (%g kg/m^3)" % (name, density)


def suggestions(text: str, library: Optional[List[LibraryMaterial]] = None, limit: int = 6) -> List[str]:
    """Names closest to ``text``: similar spelling, or the same family ('wood' -> oak, pine, MDF)."""
    key = normalize(text)
    words = set(_tokens(text))
    scored: List[Tuple[float, str]] = []
    for m in MATERIALS:
        keys = [normalize(a) for a in (m.name,) + m.aliases]
        score = max(difflib.SequenceMatcher(None, key, k).ratio() for k in keys if k)
        if words & (set(m.family) | set(_tokens(m.category))):
            score = max(score, 0.75)
        scored.append((score, _label(m.name, m.density)))
    for lm in library or []:
        keys = _library_keys(lm)
        score = max(difflib.SequenceMatcher(None, key, k).ratio() for k in keys) if keys else 0.0
        scored.append((score - 0.05, _label(lm.name, lm.density)))  # the curated table first on ties
    scored.sort(key=lambda s: -s[0])
    out: List[str] = []
    for score, label in scored:
        if score < 0.55 or len(out) >= limit:
            break
        if label not in out:
            out.append(label)
    return out


def _unknown_message(text: str, library: Optional[List[LibraryMaterial]]) -> str:
    close = suggestions(text, library)
    if close:
        return ("unknown material %r. Closest matches: %s. Use one of these names, or pass density in kg/m^3 "
                "for a custom material." % (text, "; ".join(close)))
    return ("unknown material %r. Built-in materials: %s. list_materials lists them with their properties; or "
            "pass density in kg/m^3 for a custom material." % (text, library_summary()))


def library_summary() -> str:
    """What the library holds, in a line: 'aluminium (14: 6061-T6, ...), steel (14: ...)'."""
    parts: List[str] = []
    for category, _what in CATEGORIES:
        rows = [m for m in MATERIALS if m.category == category]
        if rows:
            shown = ", ".join(m.name for m in rows[:3])
            parts.append("%s (%d: %s%s)" % (category, len(rows), shown, ", ..." if len(rows) > 3 else ""))
    return "; ".join(parts)


# ----------------------------------------------------------------------
# reading the library (the list_materials tool)
# ----------------------------------------------------------------------

RANKING_LIMIT = 15  # rows of a ranking across the whole library, unless asked for more


def _row(m: Material) -> Dict[str, Any]:
    """A material as one row of a list: its name and numbers, without the notes."""
    out = record(m)
    out.pop("note", None)
    out.pop("category", None)
    return out


def library_report(material: Optional[str] = None, category: Optional[str] = None, sort_by: Optional[str] = None,
                   limit: Optional[int] = None, library: Any = USE_FREECAD) -> Dict[str, Any]:
    """What list_materials returns: one material's sheet, a category's rows, a ranking, or the overview."""
    if sort_by and sort_by not in SORT_KEYS:
        raise ToolError("sort_by is one of %s" % ", ".join(SORT_KEYS))
    if limit is not None and limit < 1:
        raise ToolError("limit must be at least 1")
    if material:
        res = find_material(material, library)
        if res.material is None:
            return {"material": res.name, "density_kg_m3": round(res.density, 3), "source": res.source,
                    "note": "this material is from FreeCAD's library, not OpenFillet's: only its density is known "
                            "here (FreeCAD's material editor shows the rest)"}
        out = record(res.material, full=True)
        if res.assumption:
            out["assumption"] = res.assumption
        return out
    if category:
        wanted = " ".join(_tokens(category))
        names = [c for c, _what in CATEGORIES if " ".join(_tokens(c)) == wanted]
        if not names:
            raise ToolError("unknown category %r; categories: %s" % (category, ", ".join(c for c, _w in CATEGORIES)))
        rows = in_category(names[0])
        if sort_by:
            rows = sort_materials(rows, sort_by)
        out = {"category": names[0], "holds": dict(CATEGORIES)[names[0]], "count": len(rows)}
        if sort_by:
            out["sorted_by"] = sort_by
        out["materials"] = [_row(m) for m in rows[:limit]]
        return out
    if sort_by:
        ranked = sort_materials(MATERIALS, sort_by)
        shown = ranked[:limit or RANKING_LIMIT]
        out = {"sorted_by": sort_by, "count": len(ranked),
               "materials": [dict(_row(m), category=m.category) for m in shown]}
        if len(shown) < len(ranked):
            out["note"] = "the first %d of %d; pass limit for more, or category to rank one family" % (
                len(shown), len(ranked))
        return out
    return {
        "count": len(MATERIALS),
        "categories": [{"category": c, "holds": what, "materials": [m.name for m in in_category(c)]}
                       for c, what in CATEGORIES if in_category(c)],
        "note": "pass material for one material's properties and sources, category for a family's, or sort_by "
                "to rank. Values are typical or the standard's minimum at room temperature, for first-pass "
                "analysis, not certified design values",
    }


# ----------------------------------------------------------------------
# materials on FreeCAD objects
# ----------------------------------------------------------------------

PROP_MATERIAL = "CopilotMaterial"
PROP_DENSITY = "CopilotDensity"
PROP_GROUP = "Copilot"


@dataclass
class Assigned:
    """The material an object has, and where it is stored."""

    name: str
    density: float  # kg/m^3
    stored_in: str  # "ShapeMaterial" or "CopilotMaterial"
    owner: str  # internal name of the object holding it
    freecad_name: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    def same_as(self, other: "Assigned") -> bool:
        return self.name == other.name and abs(self.density - other.density) <= 1e-9 * max(1.0, self.density)


def is_partdesign_feature(obj: Any) -> bool:
    t = getattr(obj, "TypeId", "")
    return t.startswith("PartDesign::") and t != "PartDesign::Body"


def body_of(obj: Any) -> Any:
    try:
        parent = obj.getParentGeoFeatureGroup()
    except Exception:
        parent = None
    if parent is not None and parent.TypeId == "PartDesign::Body":
        return parent
    for o in getattr(obj, "InList", []) or []:
        if o.TypeId == "PartDesign::Body":
            return o
    return None


def is_link(obj: Any) -> bool:
    """An App::Link (or link element) pointing at one object; link groups are containers."""
    try:
        if not obj.hasExtension("App::LinkBaseExtension"):
            return False
    except Exception:
        return False
    return "LinkedObject" in getattr(obj, "PropertiesList", ()) or obj.TypeId == "App::LinkElement"


def linked_object(obj: Any, recursive: bool = False, _depth: int = 0) -> Any:
    """What a link points at (``recursive``: through chains of links). None if nothing.

    Uses the LinkedObject property: getLinkedObject() returns a link array itself."""
    target = getattr(obj, "LinkedObject", None) if "LinkedObject" in getattr(obj, "PropertiesList", ()) else None
    if isinstance(target, tuple):
        target = target[0] if target else None
    if target is None:
        try:
            target = obj.getLinkedObject(False)
        except Exception:
            target = None
        if isinstance(target, tuple):
            target = target[0] if target else None
    if target is None or target is obj:
        return None
    if recursive and _depth < 20 and is_link(target):
        return linked_object(target, True, _depth + 1) or target
    return target


def _shape_material(obj: Any) -> Optional[Tuple[str, str, float]]:
    """(name, uuid, density) of a real material in the object's ShapeMaterial (FreeCAD 1.0+)."""
    if "ShapeMaterial" not in getattr(obj, "PropertiesList", ()):
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            m = obj.ShapeMaterial
            if m is None or is_default_material(m):
                return None
            density = material_density(m)
            return (str(m.Name), str(m.UUID), density) if density else None
    except Exception:
        return None


def own_material(obj: Any) -> Optional[Assigned]:
    """The material stored on the object itself (not inherited).

    CopilotMaterial/CopilotDensity win over ShapeMaterial: FreeCAD copies a boolean's Base material
    into a result whose ShapeMaterial is "Default" when it recomputes, so a custom material on the
    result must not be shadowed by that copy. set_material removes the custom properties whenever it
    stores a FreeCAD library material, so the two never disagree on objects it wrote."""
    props = getattr(obj, "PropertiesList", ()) or ()
    if PROP_DENSITY in props:
        try:
            density = float(getattr(obj, PROP_DENSITY))
        except Exception:
            density = 0.0
        if density > 0:
            name = str(getattr(obj, PROP_MATERIAL, "") or "") if PROP_MATERIAL in props else ""
            return Assigned(name or _label("Custom", density), density, "CopilotMaterial", obj.Name)
    sm = _shape_material(obj)
    if sm is not None:
        name, uuid, density = sm
        m = BY_FREECAD_UUID.get(uuid)
        if m is not None and abs(density - m.density) <= _SAME_DENSITY * m.density:
            return Assigned(m.name, float(m.density), "ShapeMaterial", obj.Name, freecad_name=name)
        return Assigned(name, density, "ShapeMaterial", obj.Name, freecad_name=name)
    return None


# Properties whose objects a derived feature is made from; it inherits their material if they agree.
_INPUT_PROPS = ("Base", "Source", "Tool", "Shapes", "Objects", "Links", "BaseFeature")


def _material_inputs(obj: Any) -> List[Any]:
    props = getattr(obj, "PropertiesList", ()) or ()
    out: List[Any] = []
    for p in _INPUT_PROPS:
        if p not in props or (p == "Tool" and obj.TypeId == "Part::Cut"):
            continue
        try:
            value = getattr(obj, p)
        except Exception:
            continue
        values = value if isinstance(value, (list, tuple)) else [value]
        if isinstance(value, tuple) and len(value) == 2 and isinstance(value[1], (list, tuple, str)):
            values = [value[0]]  # (object, sub-elements)
        for v in values:
            if isinstance(v, tuple) and v:
                v = v[0]
            if v is not None and hasattr(v, "TypeId") and hasattr(v, "Shape") and v not in out:
                out.append(v)
    return out


def object_material(obj: Any, _depth: int = 0) -> Optional[Assigned]:
    """The material that applies to ``obj``.

    PartDesign features use their Body's material, links their linked object's (unless the link
    has its own), and derived features (fillet, cut, mirror, ...) the material of their inputs when
    those agree."""
    if obj is None or _depth > 25:
        return None
    if is_partdesign_feature(obj):
        body = body_of(obj)
        if body is not None:
            return object_material(body, _depth + 1)
    own = own_material(obj)
    if own is not None:
        return own
    if is_link(obj):
        return object_material(linked_object(obj), _depth + 1)
    inputs = _material_inputs(obj)
    if inputs:
        found = [object_material(o, _depth + 1) for o in inputs]
        first = found[0]
        if first is not None and all(f is not None and f.same_as(first) for f in found[1:]):
            return first
    return None


def write_target(obj: Any) -> Tuple[Any, Optional[str]]:
    """The object that should hold ``obj``'s material, and a note when it is not ``obj`` itself."""
    if is_partdesign_feature(obj):
        body = body_of(obj)
        if body is not None:
            return body, "PartDesign features share their Body's material; set on %s" % body.Name
    if is_link(obj):
        target = linked_object(obj, recursive=True)
        if target is not None and getattr(target, "Document", None) is getattr(obj, "Document", None) \
                and hasattr(target, "Shape"):
            inner, _ = write_target(target)
            return inner, "%s is a link; set on the linked object %s, shared by all its links" % (obj.Name, inner.Name)
    return obj, None


def _default_material(manager: Any) -> Any:
    for uuid in DEFAULT_FREECAD_UUIDS:
        try:
            return manager.getMaterial(uuid)
        except Exception:
            continue
    return None


def _remove_props(obj: Any) -> None:
    for p in (PROP_MATERIAL, PROP_DENSITY):
        if p in obj.PropertiesList:
            obj.removeProperty(p)


def assign_material(obj: Any, res: Resolved) -> str:
    """Store ``res`` on ``obj``. Returns where it went ("ShapeMaterial" or "CopilotMaterial")."""
    props = obj.PropertiesList
    manager = material_manager() if "ShapeMaterial" in props else None
    if res.freecad_uuid and manager is not None:
        try:
            fc_material = manager.getMaterial(res.freecad_uuid)
        except Exception:
            fc_material = None
        if fc_material is not None:
            obj.ShapeMaterial = fc_material
            _remove_props(obj)
            return "ShapeMaterial"
    if PROP_MATERIAL not in props:
        obj.addProperty("App::PropertyString", PROP_MATERIAL, PROP_GROUP, "Material name (set by OpenFillet)")
    if PROP_DENSITY not in obj.PropertiesList:
        obj.addProperty("App::PropertyFloat", PROP_DENSITY, PROP_GROUP, "Density in kg/m^3 (set by OpenFillet)")
    setattr(obj, PROP_MATERIAL, res.name)
    setattr(obj, PROP_DENSITY, float(res.density))
    if manager is not None and _shape_material(obj) is not None:
        default = _default_material(manager)
        if default is not None:
            obj.ShapeMaterial = default  # so FreeCAD's material does not contradict ours
    return "CopilotMaterial"


def clear_material(obj: Any) -> bool:
    """Remove the object's own material. Returns True if it had one."""
    had = own_material(obj) is not None
    _remove_props(obj)
    if _shape_material(obj) is not None:
        manager = material_manager()
        default = _default_material(manager) if manager is not None else None
        if default is not None:
            obj.ShapeMaterial = default
    return had
