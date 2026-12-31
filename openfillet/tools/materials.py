"""Engineering materials: a curated table, name lookup, unit helpers and storage on FreeCAD objects.

Values are typical room-temperature properties of solid material, good for mass estimates and
first-pass analysis, not certified minimums. Sources:

[ASM]   ASM Aerospace Specification Metals / MatWeb data sheets (asm.matweb.com, matweb.com)
[ALU]   Aalco aluminium alloy data sheets (aalco.co.uk); EN 755-2 for 6082
[EN3]   EN 1993-1-1:2005 section 3.2.6 (steel: E = 210 GPa, nu = 0.3, alpha = 12e-6/K,
        density 7850 kg/m^3) and EN 10025-2:2019 (yield strength, t <= 16 mm)
[SS]    AZoM stainless steel data sheets (azom.com), ASTM A240 (annealed plate)
[CDA]   Copper Development Association alloy data (copper.org)
[CI]    EN 1561:2011 (grey cast iron)
[POLY]  Manufacturers' data sheets: NatureWorks Ingeo 4043D (PLA), Eastman Eastar 6763 (PETG),
        Prusament ASA, Evonik Vestamid L (PA12), EOS PA 2200, Covestro Makrolon 2405 (PC),
        Celanese Hostaform C 9021 (POM-C), Victrex PEEK 450G; generic ABS molding/filament sheets
[WOOD]  USDA FPL Wood Handbook (FPL-GTR-190), 12 % moisture content (Poisson's ratio nu_LR from
        its table 5-2); The Wood Database (wood-database.com) average dried weight
[MDF]   EN 622-5 / typical manufacturer data
[MAG]   Sintered NdFeB magnet data sheets (Arnold Magnetic Technologies, Eclipse Magnetics): density
        7500 kg/m^3, E about 160 GPa, Poisson's ratio 0.24; brittle, no yield point

Tensile strengths (``tensile_strength_mpa``, for the fracture check of brittle materials and the fatigue
check of analyze_stress) are from the same sources: [ASM] typical values for 6061-T6, 7075-T6, 1018
and Ti-6Al-4V; EN 755-2 (6082-T6) and EN 10025-2 (S235, S355) minimums; ASTM A240 minimums (304, 316);
[CDA] half-hard C36000 rod and annealed C11000; [CI] for EN-GJL-250, with its compressive strength
from the standard's informative annex.

Elongations at break (``elongation_percent``, for the plastic analysis of analyze_stress: where the hardening
curve reaches the tensile strength, and the strain at which the material tears) are from the same sources:
[ASM] typical values for 6061-T6 (12 %), 7075-T6 (11 %), cold-drawn 1018 (15 %) and annealed Ti-6Al-4V
(14 %); minimums of EN 755-2 for 6082-T6 profiles 5 to 25 mm thick (10 %), of EN 10025-2 for S235 (26 %)
and S355 (22 %) up to 40 mm, of ASTM A240 for annealed 304 and 316 (40 %) and of ASTM B16 for half-hard
C36000 rod 12 to 25 mm (10 %; typical values are higher); [CDA] annealed C11000 (45 %). Plastics, from the
[POLY] data sheets (the strain at break of a moulded test bar, ISO 527 or ASTM D638; a printed part
breaks much earlier across its layers): Ingeo 4043D 6 %, Eastar 6763 100 %, Makrolon 2405 50 % (the sheet
says "more than 50 %"), Hostaform C 9021 30 %, Victrex 450G 25 % (sheets before 2024 say 45 %). Materials
without one (ABS, ASA, PA12: no single data-sheet value; brittle materials; wood) have none.

Thermal conductivity (``thermal_conductivity_w_m_k``) and specific heat (``specific_heat_j_kg_k``), for the
heat analysis (analyze_heat), are room-temperature values from the same kind of sources: [ASM] for 6061-T6,
7075-T6, 1018 and Ti-6Al-4V; [ALU] for 6082 (conductivity; its specific heat is that of the 6xxx alloys,
EN 1999-1-2: 903 + 0.41 T J/(kg K)); EN 1993-1-2:2005 section 3.4.1 at 20 degrees C for structural steel
(54 - 0.0333 T W/(m K), 425 + 0.773 T - ... J/(kg K)); [SS] for 304 and 316 (conductivity at 100 degrees C);
[CDA] for C36000 and C11000; the informative annex of [CI] for EN-GJL-250 (conductivity at 100 degrees C);
[MAG] for NdFeB (about 6 to 9 W/(m K) depending on grade and direction, 350 to 550 J/(kg K));
[POLY] where the sheet gives them (Makrolon 2405, Hostaform C 9021, Victrex PEEK 450G, Eastar 6763; PLA from
NatureWorks' Ingeo processing guides) and otherwise typical values of the polymer (ABS and ASA: INEOS
Terluran and Luran S sheets; PA12: NETZSCH polymer data); [WOOD] chapter 4 for wood at 12 % moisture
(conductivity across the grain from its equation 4-7; along the grain it is about 1.8 times higher) and
EN 13986:2004 table 11 for MDF. Plastics and wood vary by grade, filler, moisture and, for printed parts,
infill: pass the value of the actual product to analyze_heat where it matters.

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


# ----------------------------------------------------------------------
# the table
# ----------------------------------------------------------------------

_AL = ("aluminium", "al", "alu", "wrought")
_STEEL = ("steel", "structural", "carbon", "mild", "low", "plain")
_STAINLESS = ("stainless", "steel", "ss", "inox", "austenitic")
_PLASTIC = ("plastic", "polymer", "filament", "printed", "print", "printing", "3", "d", "injection",
            "molded", "moulded", "solid")
_WOOD = ("wood", "timber", "lumber", "hardwood", "softwood")
_PRINTED = "solid material; 3D-printed parts with infill weigh less"


@dataclass(frozen=True)
class Material:
    key: str
    name: str
    category: str
    density: float  # kg/m^3
    youngs_modulus_gpa: Optional[float] = None
    poisson_ratio: Optional[float] = None
    yield_strength_mpa: Optional[float] = None
    thermal_expansion_um_m_k: Optional[float] = None  # 1e-6 / K
    aliases: Tuple[str, ...] = ()
    family: Tuple[str, ...] = ()  # words that may accompany an alias ("aluminium 6061")
    freecad_uuid: Optional[str] = None  # the same material in FreeCAD's standard library
    note: Optional[str] = None  # about the mechanical properties
    density_note: Optional[str] = None  # about the density, so about any mass computed with it
    tensile_strength_mpa: Optional[float] = None  # ultimate tensile strength
    compressive_strength_mpa: Optional[float] = None  # brittle materials: much higher than the tensile strength
    thermal_conductivity_w_m_k: Optional[float] = None  # W/(m K), at room temperature
    specific_heat_j_kg_k: Optional[float] = None  # J/(kg K), at room temperature
    elongation_percent: Optional[float] = None  # elongation at break of a tensile test bar (ductile materials)

    def properties(self) -> Dict[str, Any]:
        """Known mechanical and thermal properties (for results and later FEM use)."""
        out: Dict[str, Any] = {}
        for key, value in (
            ("youngs_modulus_gpa", self.youngs_modulus_gpa),
            ("poisson_ratio", self.poisson_ratio),
            ("yield_strength_mpa", self.yield_strength_mpa),
            ("tensile_strength_mpa", self.tensile_strength_mpa),
            ("compressive_strength_mpa", self.compressive_strength_mpa),
            ("elongation_percent", self.elongation_percent),
            ("thermal_expansion_um_m_k", self.thermal_expansion_um_m_k),
            ("thermal_conductivity_w_m_k", self.thermal_conductivity_w_m_k),
            ("specific_heat_j_kg_k", self.specific_heat_j_kg_k),
        ):
            if value is not None:
                out[key] = value
        return out


MATERIALS: Tuple[Material, ...] = (
    # --- aluminium ------------------------------------------------------------------------------
    Material("al-6061-t6", "Aluminium 6061-T6", "aluminium", 2700, 68.9, 0.33, 276, 23.6,  # [ASM]
             ("6061", "6061-T6", "6061-T651", "6061 T6", "AA6061", "EN AW-6061", "AlMg1SiCu", "3.3211"),
             _AL, "68b152b2-fd5e-4f10-8db0-1a2df3fe0fda", tensile_strength_mpa=310,
             elongation_percent=12, thermal_conductivity_w_m_k=167, specific_heat_j_kg_k=896),
    Material("al-6082-t6", "Aluminium 6082-T6", "aluminium", 2700, 70, 0.33, 260, 24,  # [ALU], EN 755-2
             ("6082", "6082-T6", "6082-T651", "AA6082", "EN AW-6082", "AlSi1MgMn", "AlMgSi1", "3.2315", "HE30"),
             _AL, "460e02a3-b6cd-4662-b2f6-8c9d44146c66", tensile_strength_mpa=310,
             elongation_percent=10, thermal_conductivity_w_m_k=180, specific_heat_j_kg_k=900),
    Material("al-7075-t6", "Aluminium 7075-T6", "aluminium", 2810, 71.7, 0.33, 503, 23.6,  # [ASM]
             ("7075", "7075-T6", "7075-T651", "AA7075", "EN AW-7075", "AlZn5.5MgCu", "3.4365", "Ergal"),
             _AL, "9e53ebad-3e8a-464e-8c6d-1540a08ce5a6", tensile_strength_mpa=572,
             elongation_percent=11, thermal_conductivity_w_m_k=130, specific_heat_j_kg_k=960),
    # --- steel ----------------------------------------------------------------------------------
    Material("steel-s235", "Structural steel S235", "steel", 7850, 210, 0.30, 235, 12,  # [EN3]
             ("S235", "S235JR", "S235J0", "S235J2", "St37", "St 37-2", "1.0038"), _STEEL,
             tensile_strength_mpa=360, thermal_conductivity_w_m_k=53.3, specific_heat_j_kg_k=440,
             elongation_percent=26),
    Material("steel-s355", "Structural steel S355", "steel", 7850, 210, 0.30, 355, 12,  # [EN3]
             ("S355", "S355JR", "S355J0", "S355J2", "S355J2+N", "St52", "St 52-3", "1.0577"), _STEEL,
             tensile_strength_mpa=470, thermal_conductivity_w_m_k=53.3, specific_heat_j_kg_k=440,
             elongation_percent=22),
    Material("steel-1018", "Carbon steel 1018 / C15", "steel", 7870, 205, 0.29, 370, 11.5,  # [ASM]
             ("1018", "AISI 1018", "SAE 1018", "C15", "C15E", "1.0401", "1.1141", "EN32"), _STEEL,
             note="yield strength for cold-drawn bar; hot-rolled is about 220 MPa",
             tensile_strength_mpa=440, thermal_conductivity_w_m_k=51.9, specific_heat_j_kg_k=486,
             elongation_percent=15),
    Material("ss-304", "Stainless steel 304", "stainless steel", 8000, 193, 0.29, 215, 17.2,  # [SS]
             ("304", "304L", "AISI 304", "1.4301", "1.4307", "X5CrNi18-10", "X2CrNi18-9", "A2", "18/8", "18-8"),
             _STAINLESS, note="yield strength for annealed plate", tensile_strength_mpa=505,
             elongation_percent=40, thermal_conductivity_w_m_k=16.2, specific_heat_j_kg_k=500),
    Material("ss-316", "Stainless steel 316", "stainless steel", 8000, 193, 0.30, 205, 15.9,  # [SS]
             ("316", "316L", "AISI 316", "1.4401", "1.4404", "X5CrNiMo17-12-2", "X2CrNiMo17-12-2", "A4",
              "marine grade stainless"),
             _STAINLESS, note="yield strength for annealed plate", tensile_strength_mpa=515,
             elongation_percent=40, thermal_conductivity_w_m_k=16.3, specific_heat_j_kg_k=500),
    # --- copper alloys, titanium, iron -------------------------------------------------------------
    Material("brass-c36000", "Brass C36000 (free-cutting)", "copper alloy", 8500, 97, 0.31, 310, 20.5,  # [CDA]
             ("C36000", "CuZn36Pb3", "CW603N", "CuZn39Pb3", "CW614N", "CZ121", "CZ124", "360 brass",
              "free cutting brass", "free machining brass"),
             ("brass", "cu", "uns"), note="yield strength for half-hard rod", tensile_strength_mpa=385,
             elongation_percent=10, thermal_conductivity_w_m_k=115, specific_heat_j_kg_k=377),
    Material("copper-c11000", "Copper C11000 (Cu-ETP)", "copper alloy", 8890, 115, 0.31, 69, 17.0,  # [CDA]
             ("C11000", "Cu-ETP", "CW004A", "ETP copper", "C101", "electrolytic copper", "pure copper"),
             ("copper", "cu", "uns"), note="yield strength for annealed copper", tensile_strength_mpa=220,
             elongation_percent=45, thermal_conductivity_w_m_k=391, specific_heat_j_kg_k=385),
    Material("ti-6al-4v", "Titanium Ti-6Al-4V (Grade 5)", "titanium", 4430, 113.8, 0.342, 880, 8.6,  # [ASM]
             ("Ti-6Al-4V", "Ti6Al4V", "Ti64", "Grade 5", "Gr5", "3.7165", "TC4"),
             ("titanium", "ti", "annealed"), "f8013463-8008-4063-818c-ab6884cfa015", tensile_strength_mpa=950,
             elongation_percent=14, thermal_conductivity_w_m_k=6.7, specific_heat_j_kg_k=526),
    Material("cast-iron-gjl-250", "Grey cast iron EN-GJL-250", "cast iron", 7200, 110, 0.26, None, 11.0,  # [CI]
             ("EN-GJL-250", "GJL-250", "GG25", "GG-25", "FC250", "ASTM A48 class 35"),
             ("cast", "iron", "grey", "class"), "71f32e31-656e-4f94-a5f0-5b656b9367c6",
             note="brittle, no yield point", tensile_strength_mpa=250, compressive_strength_mpa=840,
             thermal_conductivity_w_m_k=48.5, specific_heat_j_kg_k=460),
    Material("ndfeb", "Neodymium magnet NdFeB (sintered)", "magnet", 7500, 160, 0.24, None, None,  # [MAG]
             ("NdFeB", "neodymium", "neodymium magnet", "Nd2Fe14B", "N35", "N42", "N45", "N52", "rare earth magnet"),
             ("magnet", "sintered", "grade"), note="brittle, no yield point; thermal expansion differs along and "
                                                   "across the magnetisation",
             thermal_conductivity_w_m_k=6.5, specific_heat_j_kg_k=460),
    # --- plastics (solid material) -----------------------------------------------------------------
    Material("abs", "ABS", "plastic", 1040, 2.3, 0.35, 40, 90,  # [POLY]
             ("ABS", "acrylonitrile butadiene styrene"), _PLASTIC,
             density_note=_PRINTED, thermal_conductivity_w_m_k=0.17, specific_heat_j_kg_k=1300),
    Material("pla", "PLA", "plastic", 1240, 3.6, 0.36, 60, 68,  # [POLY] Ingeo 4043D
             ("PLA", "polylactic acid", "polylactide"), _PLASTIC, "93861244-fbbe-41a9-a7e0-aeed53abd782",
             density_note=_PRINTED, elongation_percent=6, thermal_conductivity_w_m_k=0.13, specific_heat_j_kg_k=1200),
    Material("petg", "PETG", "plastic", 1270, 2.0, None, 50, None,  # [POLY] Eastar 6763
             ("PETG", "PET-G", "polyethylene terephthalate glycol"), _PLASTIC,
             density_note=_PRINTED, thermal_conductivity_w_m_k=0.21, specific_heat_j_kg_k=1300,
             elongation_percent=100),
    Material("asa", "ASA", "plastic", 1070, 2.3, None, None, None,  # [POLY] Prusament ASA
             ("ASA", "acrylonitrile styrene acrylate"), _PLASTIC,
             density_note=_PRINTED, thermal_conductivity_w_m_k=0.17, specific_heat_j_kg_k=1300),
    Material("pa12", "Nylon PA12", "plastic", 1010, 1.5, 0.40, 45, None,  # [POLY] Vestamid L (dry)
             ("PA12", "PA 12", "nylon 12", "polyamide 12"), _PLASTIC + ("nylon", "polyamide"),
             density_note="moulded PA12; SLS-printed PA12 is about 930 kg/m^3 (EOS PA 2200), and printed "
                          "parts with infill weigh less",
             thermal_conductivity_w_m_k=0.23, specific_heat_j_kg_k=1200),
    Material("pc", "Polycarbonate (PC)", "plastic", 1200, 2.4, 0.37, 65, 65,  # [POLY] Makrolon 2405
             ("PC", "polycarbonate", "Makrolon", "Lexan"), _PLASTIC, "2fe8c459-4ff4-4555-80a9-61d118b245c3",
             density_note=_PRINTED, elongation_percent=50, thermal_conductivity_w_m_k=0.20, specific_heat_j_kg_k=1170),
    Material("pom-c", "Acetal POM-C (copolymer)", "plastic", 1410, 2.8, 0.35, 65, 110,  # [POLY] Hostaform C 9021
             ("POM", "POM-C", "acetal copolymer", "polyoxymethylene", "Hostaform", "Ultraform"), _PLASTIC,
             "6d31c041-f189-4715-9911-f52e6de00bef", density_note=_PRINTED,
             elongation_percent=30, thermal_conductivity_w_m_k=0.31, specific_heat_j_kg_k=1470),
    Material("peek", "PEEK", "plastic", 1300, 3.7, 0.40, 100, 45,  # [POLY] Victrex 450G
             ("PEEK", "polyether ether ketone", "polyetheretherketone", "Victrex 450G"), _PLASTIC,
             density_note=_PRINTED, elongation_percent=25, thermal_conductivity_w_m_k=0.29, specific_heat_j_kg_k=2200),
    # --- wood (12 % moisture content) --------------------------------------------------------------
    Material("oak-white", "Oak (white)", "wood", 755, 12.3, 0.369, None, None,  # [WOOD]
             ("white oak", "Quercus alba"), _WOOD + ("oak",),
             note="E and Poisson's ratio along the grain",
             density_note="natural material at 12 % moisture, density varies about 10 %; red and European "
                          "oak are lighter, about 700 kg/m^3",
             thermal_conductivity_w_m_k=0.18, specific_heat_j_kg_k=1600),
    Material("pine-scots", "Pine (Scots)", "wood", 550, 10.1, None, None, None,  # [WOOD]
             ("Scots pine", "Scotch pine", "European redwood", "Pinus sylvestris"), _WOOD + ("pine",),
             note="E along the grain",
             density_note="natural material at 12 % moisture, density varies about 10 %",
             thermal_conductivity_w_m_k=0.14, specific_heat_j_kg_k=1600),
    Material("mdf", "MDF", "wood", 750, None, None, None, None,  # [MDF]
             ("MDF", "medium density fibreboard", "medium-density fibreboard"), _WOOD + ("board",),
             density_note="density varies by product, typically 700-800 kg/m^3",
             thermal_conductivity_w_m_k=0.13, specific_heat_j_kg_k=1700),
)

BY_KEY: Dict[str, Material] = {m.key: m for m in MATERIALS}
BY_FREECAD_UUID: Dict[str, Material] = {m.freecad_uuid: m for m in MATERIALS if m.freecad_uuid}
BY_NAME: Dict[str, Material] = {m.name: m for m in MATERIALS}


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
_generic(("nylon", "polyamide", "pa"), "pa12", "PA12, the usual nylon for 3D printing; PA6 is about 1140 kg/m^3")
_generic(("acetal",), "pom-c", "acetal copolymer POM-C")
_generic(("delrin",), "pom-c", "POM-C (1410 kg/m^3); Delrin is a POM homopolymer, about 1420 kg/m^3")
_generic(("oak",), "oak-white", "white oak at 12 % moisture; red and European oak are about 700 kg/m^3")
_generic(("pine",), "pine-scots", "Scots pine at 12 % moisture; white pine is lighter, about 420 kg/m^3")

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

    if key in _GENERIC:
        m = BY_KEY[_GENERIC[key][0]]
        return _builtin(m, library, "'%s' is not a specific grade; assumed %s" % (text, _GENERIC[key][1]))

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
        hint = "Closest matches: %s." % "; ".join(close)
    else:
        hint = "Built-in materials: %s." % ", ".join(m.name for m in MATERIALS)
    return ("unknown material %r. %s Use one of these names, or pass density in kg/m^3 for a custom material."
            % (text, hint))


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
