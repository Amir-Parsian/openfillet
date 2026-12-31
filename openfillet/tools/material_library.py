"""The material library: engineering materials with the physical properties the analyses use.

Each row gives, for solid material at room temperature:

==============================  =========  ====================================================================
property                        unit       used by
==============================  =========  ====================================================================
``density``                     kg/m^3     mass, centre of mass and inertia; modal analysis; dynamics; cost
``youngs_modulus_gpa``          GPa        stress and deflection, buckling, press fits, beams, springback
``poisson_ratio``               -          stress analysis, press fits
``yield_strength_mpa``          MPa        the safety factor of ductile materials; springback; fatigue (Langer)
``tensile_strength_mpa``        MPa        fracture of brittle materials, fatigue, thread engagement, bend force
``compressive_strength_mpa``    MPa        brittle materials (Coulomb-Mohr)
``elongation_percent``          %          at break: how ductile the material is (a low value is flagged);
                                           the end of the hardening curve of a plastic analysis
``fatigue_strength_mpa``        MPa        measured, fully reversed, at ``fatigue_cycles`` (instead of an estimate)
``thermal_expansion_um_m_k``    um/(m K)   thermal stress, shrink fits
``thermal_conductivity_w_m_k``  W/(m K)    heat transfer analysis (analyze_heat) and its thermal stress
``specific_heat_j_kg_k``        J/(kg K)   heat transfer analysis: warming up and cooling down over time
``flexural_strength_mpa``       MPa        wood and boards: the modulus of rupture along the grain (reference)
==============================  =========  ====================================================================

The shear modulus is not stored: for isotropic materials it is G = E / (2 (1 + nu)).

Values are typical or, where a standard specifies the material, its minimum (``note`` says which, and the
condition the strengths belong to); they are good for mass estimates and first-pass analysis, not
certified design values. ``source`` names where each row is from (see ``SOURCES``). The rows were compared
with those published sheets and standards when the library was written, and a property they do not give
is left empty rather than guessed. A few numbers are the alloy family's usual value, not the grade's own:
Poisson's ratio of several metals, and the conductivity and specific heat of the plain carbon steels.
Conductivity and specific heat are the published values nearest room temperature (some sheets give them
at 100 C).

``python -m openfillet.tools.material_library`` prints the tables of docs/materials.md.
Nothing here imports FreeCAD.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

# ----------------------------------------------------------------------
# sources
# ----------------------------------------------------------------------

SOURCES: Dict[str, str] = {
    "ASM": "ASM Aerospace Specification Metals / MatWeb data sheets (asm.matweb.com, matweb.com); ASM Handbook "
           "volumes 1 and 2",
    "ALU": "Aalco aluminium alloy data sheets (aalco.co.uk)",
    "EN485": "EN 485-2 (aluminium sheet and plate, minimum properties)",
    "EN755": "EN 755-2 (aluminium extrusions, minimum properties)",
    "EN1706": "EN 1706 (aluminium castings, minimum properties of separately cast test bars; editions up to "
              "2010)",
    "NADCA": "NADCA Product Specification Standards for Die Castings (typical properties of die-cast alloys), "
             "also as die casters publish them (Dynacast, Chicago White Metal)",
    "EOS": "EOS material data sheets (EOS Aluminium AlSi10Mg, the edition with the stress relief of 2 h at "
           "300 C; PA 2200)",
    "PLATE": "Alcoa MIC-6 cast aluminium plate data, as distributors' data sheets give it",
    "EN3": "EN 1993-1-1 section 3.2.6 (steel: E = 210 GPa, nu = 0.3, alpha = 12e-6/K, 7850 kg/m^3), "
           "EN 1993-1-2 section 3.4 (conductivity and specific heat at 20 C) and EN 10025-2 (yield and tensile "
           "strength, t <= 16 mm)",
    "EN10025-6": "EN 10025-6 (quenched and tempered structural steel plate)",
    "ASTM": "ASTM product standards (minimum properties): A36, A572 (structural steel), A240 (stainless plate), "
            "A564 (17-4PH), B265 (titanium), B446 (alloy 625), B777 (tungsten heavy alloy)",
    "AISC": "ANSI/AISC 360 (steel: E = 200 GPa, G = 77.2 GPa, alpha = 11.7e-6/K)",
    "EN10083": "EN 10083-2 and -3 / EN ISO 683-1 and -2 (steels for quenching and tempering)",
    "EN10277": "EN 10277 (bright steel products: free-cutting steels, cold drawn)",
    "EN10130": "EN 10130 (cold-rolled low-carbon steel flat products for cold forming)",
    "EN10089": "EN 10089 (hot-rolled steels for quenched and tempered springs)",
    "SS": "AZoM stainless steel data sheets (azom.com), ASTM A240 (annealed plate)",
    "EN10088": "EN 10088-1 (physical properties of stainless steels) and EN 10088-3 (bars)",
    "AK": "AK Steel / Cleveland-Cliffs 17-4 PH product data bulletin",
    "OUT": "Outokumpu duplex stainless steel data sheets (Forta DX 2205)",
    "CI": "EN 1561 (grey cast iron) with its informative annex: modulus, compressive strength, expansion and "
          "specific heat for 20 to 200 C, conductivity at 100 C",
    "DI": "EN 1563 (spheroidal graphite cast iron) with its informative annexes: fatigue limit in rotating "
          "bending, expansion for 20 to 400 C, conductivity at 300 C, specific heat for 20 to 500 C",
    "CDA": "Copper Development Association alloy data (alloys.copper.org)",
    "MATERION": "Materion Alloy 25 (C17200) strip data; ASTM B194",
    "AZOM": "AZoM alloy data sheets (azom.com)",
    "SM": "Special Metals data sheets (INCONEL alloy 718, INCONEL alloy 625); AMS 5663",
    "CAR": "Carpenter Technology data sheet (Invar 36); Poisson's ratio from Matmatch",
    "WHA": "Tungsten heavy alloy makers' data for 90W-7Ni-3Fe (Torrey Hills Technologies, Mi-Tech Tungsten "
           "Metals)",
    "PB": "ASM Handbook volume 2 (pure lead)",
    "MAG": "Sintered NdFeB magnet data (Eclipse Magnetics, K&J Magnetics, Arnold Magnetic Technologies)",
    "POLY": "Manufacturers' data sheets: NatureWorks Ingeo 4043D (PLA), Eastman Eastar 6763 (PETG), INEOS "
            "Styrolution Terluran GP-22 (ABS) and Luran S 757G and 778T (ASA), Prusament ASA, Evonik Vestamid L "
            "(PA12), BASF Ultramid B3S (PA6), A3K (PA66) and A3WG6 (PA66-GF30), Covestro Makrolon 2405 (PC), "
            "Celanese Hostaform C 9021 (POM-C), DuPont Delrin 500P (POM-H), Victrex PEEK 450G, SABIC Ultem 1000 "
            "(PEI), Roehm Plexiglas GS (PMMA); conductivity and specific heat, where the maker gives none, "
            "from stock-shape makers' sheets (Ensinger, Mitsubishi Chemical Advanced Materials) and "
            "MakeItFrom.com",
    "STOCK": "Stock-shape data sheets: Roechling (Polystone P and G, Trovidur, Fibracon PTFE), Simona, "
             "Mitsubishi Chemical Advanced Materials (TIVAR 1000, Ertalyte), Ensinger (TECAFLON PTFE); the "
             "DuPont Teflon PTFE properties handbook",
    "RUB": "Parker O-Ring Handbook (ORD 5700) and compound data sheets; Young's modulus from the Shore A "
           "hardness (Gent, 1958)",
    "TPU": "Ultimaker TPU 95A technical data sheet (version 3, ASTM D638)",
    "COMP": "NEMA LI 1 (grade G-10 / FR-4 glass-epoxy laminate) and laminate makers' and stockists' data "
            "(Accurate Plastics Acculam, Boedeker Plastics, Isola)",
    "CFRP": "ACP Composites, Mechanical Properties of Carbon Fiber Composite Materials (standard-modulus "
            "fabric, 50 % fibre volume); Rock West Composites (density of quasi-isotropic plate)",
    "GLASS": "EN 572-1 (soda-lime silicate glass); SCHOTT BOROFLOAT 33 and ISO 3585 (borosilicate glass 3.3)",
    "CER": "CoorsTek AD-995 (99.5 % alumina) data sheet",
    "EC2": "EN 1992-1-1 table 3.1 (concrete strength classes); EN ISO 10456 (thermal design values)",
    "WOOD": "USDA FPL Wood Handbook (FPL-GTR-190), 12 % moisture content: tables 5-3 and 5-5 (modulus of "
            "elasticity, modulus of rupture, compression parallel to the grain), table 5-2 (Poisson's ratio "
            "nu_LR), chapter 4 (conductivity across the grain, specific heat); The Wood Database "
            "(wood-database.com) average dried weight, and its data for European species",
    "PLY": "Handbook of Finnish Plywood and the makers' handbooks (Koskisen, UPM WISA, Metsa Wood): birch "
           "plywood",
    "MDF": "EN 622-5 / typical manufacturer data",
}

# ----------------------------------------------------------------------
# the record
# ----------------------------------------------------------------------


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
    elongation_percent: Optional[float] = None  # at break
    fatigue_strength_mpa: Optional[float] = None  # measured, fully reversed, polished specimen
    fatigue_cycles: Optional[float] = None  # the cycles that strength is for; None for a fatigue limit
    fatigue_basis: Optional[str] = None  # where the fatigue strength is from
    thermal_conductivity_w_m_k: Optional[float] = None
    specific_heat_j_kg_k: Optional[float] = None
    flexural_strength_mpa: Optional[float] = None  # wood and boards: modulus of rupture along the grain
    source: str = ""  # SOURCES keys, comma-separated

    @property
    def isotropic(self) -> bool:
        """False for wood and laminates, whose shear modulus does not follow from E and nu."""
        return self.category not in ANISOTROPIC

    @property
    def shear_modulus_gpa(self) -> Optional[float]:
        """G = E / (2 (1 + nu)) of an isotropic material; None without E and nu, and for wood and laminates."""
        if not self.isotropic or not self.youngs_modulus_gpa or self.poisson_ratio is None:
            return None
        return self.youngs_modulus_gpa / (2.0 * (1.0 + self.poisson_ratio))

    def properties(self) -> Dict[str, Any]:
        """The known mechanical and thermal properties (for results), in the order of ``PROPERTIES``."""
        out: Dict[str, Any] = {}
        for key, _unit, _label in PROPERTIES:
            if key == "density_kg_m3":
                continue
            if key == "shear_modulus_gpa":
                g = self.shear_modulus_gpa
                value: Any = float("%.3g" % g) if g else None
            else:
                value = getattr(self, key)
            if value is not None:
                out[key] = value
        return out

    def sources(self) -> List[str]:
        return [SOURCES[tag.strip()] for tag in self.source.split(",") if tag.strip() in SOURCES]


# (result key, unit, words): every property a material can have, in the order results list them
PROPERTIES: Tuple[Tuple[str, str, str], ...] = (
    ("density_kg_m3", "kg/m^3", "density"),
    ("youngs_modulus_gpa", "GPa", "Young's modulus"),
    ("poisson_ratio", "", "Poisson's ratio"),
    ("shear_modulus_gpa", "GPa", "shear modulus, E / (2 (1 + nu))"),
    ("yield_strength_mpa", "MPa", "yield strength (0.2 % proof stress)"),
    ("tensile_strength_mpa", "MPa", "ultimate tensile strength"),
    ("compressive_strength_mpa", "MPa", "compressive strength"),
    ("flexural_strength_mpa", "MPa", "bending strength (modulus of rupture)"),
    ("elongation_percent", "%", "elongation at break"),
    ("fatigue_strength_mpa", "MPa", "measured fatigue strength, fully reversed"),
    ("thermal_expansion_um_m_k", "um/(m K)", "linear thermal expansion"),
    ("thermal_conductivity_w_m_k", "W/(m K)", "thermal conductivity"),
    ("specific_heat_j_kg_k", "J/(kg K)", "specific heat"),
)

# categories in the order the library lists them, with what they hold
CATEGORIES: Tuple[Tuple[str, str], ...] = (
    ("aluminium", "wrought and cast aluminium alloys"),
    ("steel", "structural, carbon, alloy and spring steels"),
    ("stainless steel", "austenitic, ferritic, martensitic, precipitation-hardening and duplex stainless steels"),
    ("cast iron", "grey and ductile cast irons"),
    ("copper alloy", "copper, brasses and bronzes"),
    ("titanium", "titanium and its alloys"),
    ("nickel alloy", "nickel superalloys and Invar"),
    ("magnesium", "magnesium alloys"),
    ("zinc", "zinc die-casting alloys"),
    ("metal", "other metals: lead, tungsten heavy alloy"),
    ("magnet", "permanent magnets"),
    ("plastic", "thermoplastics: printing filaments, engineering plastics and stock shapes"),
    ("elastomer", "rubbers and flexible polyurethane"),
    ("composite", "fibre-reinforced laminates"),
    ("ceramic", "glass and technical ceramics"),
    ("concrete", "concrete"),
    ("wood", "solid wood and wood-based boards"),
)
ANISOTROPIC = ("wood", "composite")

_AL = ("aluminium", "al", "alu", "wrought")
_CAST_AL = ("aluminium", "al", "alu", "alloy")
_STEEL = ("steel", "structural", "carbon", "mild", "low", "plain")
_ALLOY_STEEL = ("steel", "alloy", "low")
_STAINLESS = ("stainless", "steel", "ss", "inox", "austenitic")
_IRON = ("cast", "iron", "grey", "class")
_DUCTILE = ("cast", "iron", "ductile", "nodular", "spheroidal", "graphite", "sg")
_PLASTIC = ("plastic", "polymer", "filament", "printed", "print", "printing", "3", "d", "injection",
            "molded", "moulded", "solid")
_RUBBER = ("rubber", "elastomer", "seal", "o", "ring", "shore", "a")
_WOOD = ("wood", "timber", "lumber", "hardwood", "softwood")
_PRINTED = "solid material; 3D-printed parts with infill weigh less"
_WOOD_DENSITY = "natural material at 12 % moisture, density varies about 10 %"
_GRAIN = "E, Poisson's ratio and strengths along the grain; wood is far weaker and softer across it"
_NYLON = ("conditioned at 23 C and 50 %% relative humidity, as a part is in service; dry as moulded it is "
          "stiffer and stronger (%s)")
_RUBBER_NOTE = ("Young's modulus is the small-strain value for this hardness; rubber is strongly nonlinear and "
                "nearly incompressible, and its properties depend on the compound")

Fatigue = Tuple[float, Optional[float], str]  # (strength MPa, cycles or None for a fatigue limit, source)


def _m(key: str, name: str, category: str, density: float, e: Optional[float] = None,
       nu: Optional[float] = None, yield_: Optional[float] = None, tensile: Optional[float] = None,
       elongation: Optional[float] = None, alpha: Optional[float] = None, k: Optional[float] = None,
       cp: Optional[float] = None, aliases: Sequence[str] = (), family: Sequence[str] = (), source: str = "",
       uuid: Optional[str] = None, note: Optional[str] = None, density_note: Optional[str] = None,
       compressive: Optional[float] = None, flexural: Optional[float] = None,
       fatigue: Optional[Fatigue] = None) -> Material:
    """One row: the numbers in the order density, E (GPa), nu, yield, tensile (MPa), elongation (%),
    expansion (um/m/K), conductivity (W/m/K), specific heat (J/kg/K)."""
    return Material(key, name, category, density, e, nu, yield_, alpha, tuple(aliases), tuple(family), uuid,
                    note, density_note, tensile, compressive, elongation,
                    fatigue[0] if fatigue else None, fatigue[1] if fatigue else None,
                    fatigue[2] if fatigue else None, k, cp, flexural, source)


# ----------------------------------------------------------------------
# the library
# ----------------------------------------------------------------------
#          key, name, category,                 rho,    E,    nu, yield, tensile, A %, alpha,   k,   cp

MATERIALS: Tuple[Material, ...] = (
    # --- aluminium: wrought ----------------------------------------------------------------------
    _m("al-6061-t6", "Aluminium 6061-T6", "aluminium", 2700, 68.9, 0.33, 276, 310, 12, 23.6, 167, 896,
       ("6061", "6061-T6", "6061-T651", "6061 T6", "AA6061", "EN AW-6061", "AlMg1SiCu", "3.3211"), _AL, "ASM",
       "68b152b2-fd5e-4f10-8db0-1a2df3fe0fda", fatigue=(96.5, 5e8, "rotating-beam tests of 6061-T6 (ASM)")),
    _m("al-6082-t6", "Aluminium 6082-T6", "aluminium", 2700, 70, 0.33, 260, 310, 10, 24, 180, 900,
       ("6082", "6082-T6", "6082-T651", "AA6082", "EN AW-6082", "AlSi1MgMn", "AlMgSi1", "3.2315", "HE30"),
       _AL, "ALU,EN755", "460e02a3-b6cd-4662-b2f6-8c9d44146c66",
       note="minimum strengths of extruded bar of 20 to 150 mm; larger bar is weaker",
       fatigue=(96.5, 5e8, "taken as 6061-T6's (a similar alloy and temper)")),
    _m("al-7075-t6", "Aluminium 7075-T6", "aluminium", 2810, 71.7, 0.33, 503, 572, 11, 23.6, 130, 960,
       ("7075", "7075-T6", "7075-T651", "AA7075", "EN AW-7075", "AlZn5.5MgCu", "3.4365", "Ergal"), _AL, "ASM",
       "9e53ebad-3e8a-464e-8c6d-1540a08ce5a6", fatigue=(159.0, 5e8, "rotating-beam tests of 7075-T6 (ASM)")),
    _m("al-2024-t3", "Aluminium 2024-T3", "aluminium", 2780, 73.1, 0.33, 345, 483, 18, 23.2, 121, 875,
       ("2024", "2024-T3", "2024 T3", "AA2024", "EN AW-2024", "AlCu4Mg1", "3.1355", "duralumin", "dural"),
       _AL, "ASM", note="T3 sheet; T351 plate is about 5 % weaker",
       fatigue=(138.0, 5e8, "rotating-beam tests of 2024-T3 (ASM)")),
    _m("al-5052-h32", "Aluminium 5052-H32", "aluminium", 2680, 70.3, 0.33, 193, 228, 12, 23.8, 138, 880,
       ("5052", "5052-H32", "5052 H32", "AA5052", "EN AW-5052", "AlMg2.5", "3.3523"), _AL, "ASM",
       fatigue=(117.0, 5e8, "rotating-beam tests of 5052-H32 (ASM)")),
    _m("al-5083-h111", "Aluminium 5083-H111", "aluminium", 2660, 71, 0.33, 145, 290, 22, 23.8, 117, 900,
       ("5083", "5083-H111", "5083-O", "5083 H111", "AA5083", "EN AW-5083", "AlMg4.5Mn0.7", "AlMg4.5Mn",
        "3.3547"), _AL, "ASM",
       note="annealed plate (O / H111); strain-hardened H116 and H321 reach about 228 MPa yield"),
    _m("al-5754-h22", "Aluminium 5754-H22", "aluminium", 2660, 68, 0.33, 130, 220, 8, 24, 147, 900,
       ("5754", "5754-H22", "5754 H22", "AA5754", "EN AW-5754", "AlMg3", "3.3535"), _AL, "ALU,EN485",
       note="minimum strengths of H22 sheet; annealed H111 has a yield strength of 80 MPa"),
    _m("al-6060-t6", "Aluminium 6060-T6", "aluminium", 2700, 69.5, 0.33, 150, 190, 8, 23.4, 200, 900,
       ("6060", "6060-T6", "6060 T6", "AA6060", "EN AW-6060", "AlMgSi", "AlMgSi0.5", "3.3206"), _AL,
       "ALU,EN755", note="minimum strengths of thin-walled T6 extrusions (up to 3 mm; 140 / 170 MPa up to "
       "25 mm); the T66 temper is 160 / 215 MPa"),
    _m("al-6063-t6", "Aluminium 6063-T6", "aluminium", 2700, 68.9, 0.33, 214, 241, 12, 23.4, 200, 900,
       ("6063", "6063-T6", "6063 T6", "AA6063", "EN AW-6063", "AlMg0.7Si", "3.3206.71"), _AL, "ASM",
       note="T6; the softer T5 temper is 145 / 186 MPa",
       fatigue=(68.9, 5e8, "rotating-beam tests of 6063-T6 (ASM)")),
    _m("al-1050a-h14", "Aluminium 1050A-H14", "aluminium", 2710, 71, 0.33, 85, 105, 4, 24, 229, 900,
       ("1050", "1050A", "1050A-H14", "1050-H14", "AA1050", "EN AW-1050A", "Al99.5", "3.0255",
        "pure aluminium"), _AL, "ALU,EN485",
       note="minimum strengths of half-hard (H14) sheet; its minimum elongation is 2 to 6 % by thickness"),
    _m("al-mic6", "Aluminium cast tooling plate (MIC-6)", "aluminium", 2800, 71, 0.33, 105, 165, 3, 23.6, 142,
       None, ("MIC-6", "MIC6", "MIC 6", "ATP-5", "ATP5", "cast tooling plate", "tooling plate", "cast plate",
             "jig plate"), _CAST_AL, "PLATE"),
    # --- aluminium: cast and printed ---------------------------------------------------------------
    _m("al-a356-t6", "Cast aluminium A356-T6 (AlSi7Mg0.3)", "aluminium", 2680, 72.4, 0.33, 190, 230, 2, 21.5,
       151, 963, ("A356", "A356-T6", "A356.0", "A356.0-T6", "AlSi7Mg0.3", "AlSi7Mg", "EN AC-42100",
                  "AC-42100", "LM25"), _CAST_AL, "EN1706,ASM",
       note="minimum strengths of sand castings; chill (permanent mould) castings reach 210 / 290 MPa"),
    _m("al-a380", "Die-cast aluminium A380 (AlSi9Cu3)", "aluminium", 2710, 71, 0.33, 159, 324, 3.5, 21.8,
       96.2, 963, ("A380", "A380.0", "380.0", "AlSi9Cu3", "AlSi9Cu3(Fe)", "EN AC-46000", "AC-46000", "LM24",
                   "die cast aluminium", "diecast aluminium", "pressure die cast aluminium"), _CAST_AL, "NADCA",
       fatigue=(138.0, 5e8, "rotating-beam tests of die-cast A380 (NADCA)")),
    _m("al-alsi10mg", "Aluminium AlSi10Mg (laser powder bed)", "aluminium", 2670, 70, 0.33, 230, 345, 12,
       None, None, None, ("AlSi10Mg", "AlSi10Mg(Fe)", "EN AC-43000", "3D printed aluminium",
                          "printed aluminium", "SLM aluminium", "DMLS aluminium"), _CAST_AL, "EOS",
       note="stress-relieved (2 h at 300 C), in the plane of the layers; along the build direction the "
            "modulus is about 60 GPa. As built it is stronger and less ductile. Values depend on the machine "
            "and its settings"),
    # --- steel: structural -------------------------------------------------------------------------
    _m("steel-s235", "Structural steel S235", "steel", 7850, 210, 0.30, 235, 360, 26, 12, 53, 440,
       ("S235", "S235JR", "S235J0", "S235J2", "St37", "St 37-2", "1.0038"), _STEEL, "EN3"),
    _m("steel-s275", "Structural steel S275", "steel", 7850, 210, 0.30, 275, 410, 23, 12, 53, 440,
       ("S275", "S275JR", "S275J0", "S275J2", "St44", "St 44-2", "1.0044"), _STEEL, "EN3"),
    _m("steel-s355", "Structural steel S355", "steel", 7850, 210, 0.30, 355, 470, 22, 12, 53, 440,
       ("S355", "S355JR", "S355J0", "S355J2", "S355J2+N", "St52", "St 52-3", "1.0577"), _STEEL, "EN3"),
    _m("steel-s690ql", "High-strength steel S690QL", "steel", 7850, 210, 0.30, 690, 770, 14, 12, 53, 440,
       ("S690", "S690Q", "S690QL", "S690QL1", "1.8928", "1.8931", "Weldox 700", "Strenx 700"), _STEEL,
       "EN10025-6,EN3", note="minimum strengths of quenched and tempered plate up to 50 mm"),
    _m("steel-a36", "Structural steel ASTM A36", "steel", 7850, 200, 0.30, 250, 400, 20, 11.7, 51.9, 486,
       ("A36", "ASTM A36", "A 36", "SS400"), _STEEL, "ASTM,AISC"),
    _m("steel-a572-50", "Structural steel ASTM A572 Grade 50", "steel", 7850, 200, 0.30, 345, 450, 18, 11.7,
       51.9, 486, ("A572", "A572-50", "A572 Gr 50", "A572 Grade 50", "A992"), _STEEL + ("gr",), "ASTM,AISC"),
    _m("steel-dc01", "Cold-rolled steel DC01", "steel", 7850, 210, 0.30, 140, 270, 28, 12, 53, 440,
       ("DC01", "1.0330", "St12", "St 12", "CR4", "SPCC", "cold rolled steel", "cold rolled sheet",
        "cold-rolled mild steel"), _STEEL + ("sheet",), "EN10130,EN3",
       note="a forming grade: the standard gives a highest yield strength (280 MPa) and allows 140 MPa to be "
            "taken as the lowest for design"),
    # --- steel: carbon and alloy -------------------------------------------------------------------
    _m("steel-1018", "Carbon steel 1018 / C15", "steel", 7870, 205, 0.29, 370, 440, 15, 11.5, 51.9, 486,
       ("1018", "AISI 1018", "SAE 1018", "C15", "C15E", "1.0401", "1.1141", "EN32"), _STEEL, "ASM",
       note="yield strength for cold-drawn bar; hot-rolled is about 220 MPa"),
    _m("steel-c45", "Carbon steel C45 / 1045 (normalised)", "steel", 7850, 205, 0.29, 340, 620, 14, 11.5,
       51.9, 486, ("C45", "C45E", "C45R", "Ck45", "1045", "AISI 1045", "SAE 1045", "1.0503", "1.1191", "EN8",
                   "S45C", "medium carbon steel"), _STEEL, "EN10083,ASM,AZOM",
       note="normalised, up to 16 mm; quenched and tempered it reaches 490 MPa yield and 700 MPa tensile "
            "strength"),
    _m("steel-11smn30", "Free-cutting steel 11SMn30 / 1215 (cold drawn)", "steel", 7850, 210, 0.30, 375, 460,
       8, 12, 51.9, 472, ("11SMn30", "11SMnPb30", "9SMn28", "1.0715", "1.0718", "1215", "12L14", "AISI 1215",
                          "AISI 12L14", "free cutting steel", "free machining steel", "automatic steel"),
       _STEEL, "EN10277,ASM", note="cold-drawn bar of 16 to 40 mm; thinner bar is stronger"),
    _m("steel-4130", "Alloy steel 4130 / 25CrMo4 (normalised)", "steel", 7850, 205, 0.29, 435, 670, 25.5,
       11.2, 42.7, 477, ("4130", "AISI 4130", "SAE 4130", "25CrMo4", "1.7218", "chromoly", "chrome moly",
                         "chromium molybdenum steel", "CrMo"), _ALLOY_STEEL, "ASM",
       note="normalised at 870 C, as in welded tube frames"),
    _m("steel-4140", "Alloy steel 42CrMo4 / 4140 (quenched and tempered)", "steel", 7850, 210, 0.30, 750, 1000,
       11, 12.2, 42.6, 473, ("4140", "AISI 4140", "SAE 4140", "42CrMo4", "42CrMoS4", "1.7225", "1.7227", "EN19",
                             "SCM440", "4140 QT", "42CrMo4+QT", "4140 prehard"), _ALLOY_STEEL, "EN10083,ASM",
       note="quenched and tempered, 16 to 40 mm; 900 / 1100 MPa up to 16 mm, 650 / 900 MPa at 40 to 100 mm"),
    _m("steel-4340", "Alloy steel 34CrNiMo6 / 4340 (quenched and tempered)", "steel", 7850, 205, 0.29, 900,
       1100, 10, 12.3, 44.5, 475, ("4340", "AISI 4340", "SAE 4340", "34CrNiMo6", "1.6582", "EN24", "SNCM439",
                                   "4340 QT", "34CrNiMo6+QT"), _ALLOY_STEEL, "EN10083,ASM",
       note="quenched and tempered, 16 to 40 mm; 1000 / 1200 MPa up to 16 mm, 800 / 1000 MPa at 40 to 100 mm"),
    _m("steel-51crv4", "Spring steel 51CrV4 (quenched and tempered)", "steel", 7850, 206, 0.30, 1200, 1350, 6,
       12, 46, 460, ("51CrV4", "50CrV4", "1.8159", "6150", "AISI 6150", "SAE 6150", "SUP10", "EN47",
                     "51CrV4+QT"), _ALLOY_STEEL + ("spring",), "EN10089",
       note="quenched and tempered to spring hardness"),
    # --- stainless steel ---------------------------------------------------------------------------
    _m("ss-304", "Stainless steel 304", "stainless steel", 8000, 193, 0.29, 215, 505, 40, 17.2, 16.2, 500,
       ("304", "304L", "AISI 304", "1.4301", "1.4307", "X5CrNi18-10", "X2CrNi18-9", "A2", "18/8", "18-8"),
       _STAINLESS, "SS,ASM", note="yield strength for annealed plate; the elongation is the plate standard's "
       "minimum, typical annealed material reaches 55 %"),
    _m("ss-316", "Stainless steel 316", "stainless steel", 8000, 193, 0.30, 205, 515, 40, 15.9, 16.3, 500,
       ("316", "316L", "AISI 316", "1.4401", "1.4404", "X5CrNiMo17-12-2", "X2CrNiMo17-12-2", "A4",
        "marine grade stainless"), _STAINLESS, "SS", note="yield strength for annealed plate"),
    _m("ss-303", "Stainless steel 303", "stainless steel", 8000, 193, 0.29, 240, 620, 50, 17.3, 16.2, 500,
       ("303", "AISI 303", "1.4305", "X8CrNiS18-9", "X10CrNiS18-9"), _STAINLESS, "SS,ASM", note="annealed bar"),
    _m("ss-430", "Stainless steel 430", "stainless steel", 7750, 200, 0.29, 205, 450, 22, 10.4, 23.9, 460,
       ("430", "AISI 430", "1.4016", "X6Cr17", "ferritic stainless"), ("stainless", "steel", "ss", "inox"),
       "SS", note="annealed plate, ASTM A240 minimum strengths"),
    _m("ss-420", "Stainless steel 420 (quenched and tempered)", "stainless steel", 7700, 215, 0.30, 600, 800,
       12, 10.5, 30, 460, ("420", "AISI 420", "1.4021", "X20Cr13", "420 QT800", "martensitic stainless"),
       ("stainless", "steel", "ss", "inox"), "EN10088",
       note="quenched and tempered to QT800 (800 to 950 MPa); annealed it is much softer"),
    _m("ss-17-4ph", "Stainless steel 17-4PH (H1025)", "stainless steel", 7800, 197, 0.27, 1000, 1070, 12,
       11.3, 17.9, 460, ("17-4PH", "17-4 PH", "17-4", "174PH", "AISI 630", "630", "1.4542", "X5CrNiCuNb16-4",
                         "17-4PH H1025"), ("stainless", "steel", "ss", "inox", "type"), "ASTM,AK",
       note="aged at 550 C (H1025), minimum strengths; H900 is 1170 / 1310 MPa, H1150 725 / 930 MPa"),
    _m("ss-2205", "Duplex stainless steel 2205", "stainless steel", 7800, 200, 0.30, 450, 655, 25, 13.0, 15,
       500, ("2205", "duplex", "duplex 2205", "duplex stainless", "1.4462", "X2CrNiMoN22-5-3", "S31803",
             "S32205", "UNS S32205", "UNS S31803"), ("stainless", "steel", "ss", "inox"), "ASTM,OUT",
       note="annealed plate, ASTM A240 minimum strengths"),
    # --- cast iron ---------------------------------------------------------------------------------
    _m("cast-iron-gjl-250", "Grey cast iron EN-GJL-250", "cast iron", 7200, 110, 0.26, None, 250, 0.5, 11.7,
       48.5, 460, ("EN-GJL-250", "GJL-250", "GG25", "GG-25", "FC250", "ASTM A48 class 35"), _IRON, "CI",
       "71f32e31-656e-4f94-a5f0-5b656b9367c6", note="brittle, no yield point", compressive=840),
    _m("cast-iron-gjl-200", "Grey cast iron EN-GJL-200", "cast iron", 7150, 100, 0.26, None, 200, 0.5, 11.7,
       50, 460, ("EN-GJL-200", "GJL-200", "GG20", "GG-20", "FC200", "ASTM A48 class 30"), _IRON, "CI",
       note="brittle, no yield point", compressive=720),
    _m("cast-iron-gjl-300", "Grey cast iron EN-GJL-300", "cast iron", 7250, 123, 0.26, None, 300, 0.5, 11.7,
       47.5, 460, ("EN-GJL-300", "GJL-300", "GG30", "GG-30", "FC300", "ASTM A48 class 45"), _IRON, "CI",
       note="brittle, no yield point", compressive=960),
    _m("cast-iron-gjs-400-15", "Ductile cast iron EN-GJS-400-15", "cast iron", 7100, 169, 0.275, 250, 400, 15,
       12.5, 36.2, 515, ("EN-GJS-400-15", "GJS-400-15", "GJS-400", "GGG40", "GGG-40", "FCD400", "60-40-18"),
       _DUCTILE, "DI", fatigue=(195.0, None, "the fatigue limit of unnotched bars in rotating bending (EN 1563)")),
    _m("cast-iron-gjs-500-7", "Ductile cast iron EN-GJS-500-7", "cast iron", 7100, 169, 0.275, 320, 500, 7,
       12.5, 35.2, 515, ("EN-GJS-500-7", "GJS-500-7", "GJS-500", "GGG50", "GGG-50", "FCD500"), _DUCTILE, "DI",
       fatigue=(224.0, None, "the fatigue limit of unnotched bars in rotating bending (EN 1563)")),
    _m("cast-iron-gjs-600-3", "Ductile cast iron EN-GJS-600-3", "cast iron", 7200, 174, 0.275, 370, 600, 3,
       12.5, 32.5, 515, ("EN-GJS-600-3", "GJS-600-3", "GJS-600", "GGG60", "GGG-60", "FCD600"), _DUCTILE, "DI",
       fatigue=(248.0, None, "the fatigue limit of unnotched bars in rotating bending (EN 1563)")),
    # --- copper alloys -----------------------------------------------------------------------------
    _m("brass-c36000", "Brass C36000 (free-cutting)", "copper alloy", 8500, 97, 0.31, 310, 385, 25, 20.5, 115,
       380, ("C36000", "CuZn36Pb3", "CW603N", "CuZn39Pb3", "CW614N", "CZ121", "CZ124", "360 brass",
             "free cutting brass", "free machining brass"), ("brass", "cu", "uns"), "CDA",
       note="yield strength for half-hard rod"),
    _m("copper-c11000", "Copper C11000 (Cu-ETP)", "copper alloy", 8890, 115, 0.33, 69, 220, 50, 17.0, 388,
       385, ("C11000", "Cu-ETP", "CW004A", "ETP copper", "C101", "electrolytic copper", "pure copper"),
       ("copper", "cu", "uns"), "CDA,ASM", note="yield strength for annealed copper"),
    _m("brass-c26000", "Brass CuZn30 / C26000 (half-hard)", "copper alloy", 8530, 110, 0.375, 360, 425, 25,
       19.9, 120, 375, ("C26000", "CuZn30", "CW505L", "CZ106", "cartridge brass", "70/30 brass", "260 brass",
                        "sheet brass"), ("brass", "cu", "uns"), "CDA,AZOM",
       note="half-hard (H02) sheet; annealed it yields at about 110 MPa"),
    _m("bronze-c51000", "Phosphor bronze CuSn5 / C51000 (half-hard)", "copper alloy", 8860, 110, 0.34, 372,
       455, 24, 17.8, 69.2, 377, ("C51000", "CuSn5", "CW451K", "PB102", "phosphor bronze", "tin bronze",
                                  "510 bronze"), ("bronze", "cu", "uns"), "CDA",
       "73db96ae-d4e4-4618-8b9e-1a089c1a356a", note="half-hard (H02) strip; spring tempers are much stronger"),
    _m("bronze-c93200", "Bearing bronze C93200 (SAE 660)", "copper alloy", 8930, 100, 0.35, 138, 241, 10,
       18.0, 58.2, 376, ("C93200", "SAE 660", "660 bronze", "CuSn7Zn4Pb7", "CC493K", "RG7", "bearing bronze",
                         "leaded tin bronze", "bushing bronze"), ("bronze", "cu", "uns"), "CDA",
       note="continuously cast bar, ASTM B505 minimum strengths; sand castings yield at about 125 MPa",
       fatigue=(110.0, 1e8, "tests of sand-cast C93200 (CDA)")),
    _m("bronze-c95400", "Aluminium bronze C95400", "copper alloy", 7450, 107, 0.316, 241, 586, 18, 16.2, 58.7,
       419, ("C95400", "CuAl10Fe3", "954 bronze", "aluminium bronze", "aluminum bronze", "AB1"),
       ("bronze", "cu", "uns"), "CDA", note="as cast"),
    _m("copper-c17200", "Beryllium copper C17200 (age-hardened)", "copper alloy", 8250, 131, 0.30, 965, 1140,
       3, 17.5, 107, 420, ("C17200", "CuBe2", "CW101C", "beryllium copper", "copper beryllium", "BeCu",
                           "alloy 25"), ("copper", "cu", "uns"), "MATERION,CDA",
       note="solution-treated and aged strip (temper AT / TF00), the lowest strengths of the temper's range; "
            "typical strip is about 1070 MPa yield and 1200 MPa tensile strength"),
    # --- titanium ----------------------------------------------------------------------------------
    _m("ti-6al-4v", "Titanium Ti-6Al-4V (Grade 5)", "titanium", 4430, 113.8, 0.342, 880, 950, 14, 8.6, 6.7,
       526, ("Ti-6Al-4V", "Ti6Al4V", "Ti64", "Grade 5", "Gr5", "3.7165", "TC4"), ("titanium", "ti", "annealed"),
       "ASM", "f8013463-8008-4063-818c-ab6884cfa015",
       fatigue=(510.0, 1e7, "tests of annealed Ti-6Al-4V (ASM)")),
    _m("ti-grade-2", "Titanium Grade 2 (commercially pure)", "titanium", 4510, 105, 0.37, 275, 345, 20, 8.6,
       16.4, 523, ("Grade 2", "Gr2", "Ti Grade 2", "CP titanium", "commercially pure titanium", "3.7035",
                   "Ti-CP2", "CP2"), ("titanium", "ti", "annealed"), "ASM,ASTM",
       note="annealed, ASTM B265 minimum strengths"),
    # --- nickel alloys -----------------------------------------------------------------------------
    _m("ni-718", "Inconel 718 (aged)", "nickel alloy", 8190, 200, 0.29, 1034, 1276, 12, 13.0, 11.4, 435,
       ("Inconel 718", "IN718", "Alloy 718", "718", "2.4668", "NiCr19NbMo", "N07718", "UNS N07718"),
       ("nickel", "ni", "superalloy"), "SM",
       note="solution-treated and aged bar, AMS 5663 minimum strengths"),
    _m("ni-625", "Inconel 625 (annealed)", "nickel alloy", 8440, 207.5, 0.278, 414, 827, 30, 12.8, 9.8, 410,
       ("Inconel 625", "IN625", "Alloy 625", "625", "2.4856", "NiCr22Mo9Nb", "N06625", "UNS N06625"),
       ("nickel", "ni", "superalloy"), "SM,ASTM", note="annealed bar, ASTM B446 minimum strengths"),
    _m("ni-invar-36", "Invar 36", "nickel alloy", 8050, 141, 0.29, 276, 448, 35, 1.3, 10.5, 515,
       ("Invar", "Invar 36", "FeNi36", "1.3912", "Alloy 36", "Nilo 36", "K93600", "K93603"),
       ("nickel", "ni", "iron"), "CAR", note="annealed; the low expansion holds up to about 100 C"),
    # --- magnesium, zinc, other metals -------------------------------------------------------------
    _m("mg-az31b", "Magnesium AZ31B-H24", "magnesium", 1770, 45, 0.35, 220, 290, 15, 26, 96, 1000,
       ("AZ31B", "AZ31", "AZ31B-H24", "MgAl3Zn1", "3.5312", "magnesium sheet"),
       ("magnesium", "mg", "alloy", "wrought"), "ASM", note="half-hard (H24) sheet and plate"),
    _m("mg-az91d", "Magnesium AZ91D (die cast)", "magnesium", 1810, 45, 0.35, 160, 230, 3, 25, 72, 1050,
       ("AZ91D", "AZ91", "MgAl9Zn1", "EN MC21120", "3.5912", "die cast magnesium", "diecast magnesium"),
       ("magnesium", "mg", "alloy"), "NADCA",
       fatigue=(70.0, 5e8, "rotating-bending tests of die-cast AZ91D (NADCA)")),
    _m("zn-zamak-3", "Zinc die-casting alloy Zamak 3", "zinc", 6600, 85.5, 0.30, 221, 283, 10, 27.4, 113, 419,
       ("Zamak 3", "Zamak3", "ZP3", "ZnAl4", "ZL0400", "ZP0400", "AG40A", "Mazak 3",
        "die cast zinc", "diecast zinc"), ("zinc", "zn", "alloy", "die", "casting"), "NADCA",
       fatigue=(47.6, 5e8, "rotating-beam tests of die-cast Zamak 3 (NADCA)")),
    _m("zn-zamak-5", "Zinc die-casting alloy Zamak 5", "zinc", 6700, 85.5, 0.30, 228, 328, 7, 27.4, 109, 419,
       ("Zamak 5", "Zamak5", "ZP5", "ZnAl4Cu1", "ZL0410", "ZP0410", "AC41A", "Mazak 5"),
       ("zinc", "zn", "alloy", "die", "casting"), "NADCA",
       fatigue=(56.5, 5e8, "rotating-beam tests of die-cast Zamak 5 (NADCA)")),
    _m("lead", "Lead", "metal", 11340, 16, 0.44, None, None, None, 29, 35, 129,
       ("lead", "Pb", "pure lead", "chemical lead", "sheet lead", "ballast lead"), ("metal",), "PB",
       note="creeps under a steady load at room temperature, so it has no strength to design with"),
    _m("tungsten-heavy-alloy", "Tungsten heavy alloy (90 % W)", "metal", 17000, 310, None, 517, 758, 5, 4.8,
       75, None, ("tungsten heavy alloy", "heavy metal", "WNiFe", "W-Ni-Fe",
                 "Densimet", "Densimet 170", "ASTM B777 class 1", "HD17"), ("metal", "sintered"), "ASTM,WHA",
       note="ASTM B777 class 1 minimum strengths, and the stiffness and thermal values of the nickel-iron "
            "grade; pure tungsten is 19300 kg/m^3 and brittle"),
    _m("ndfeb", "Neodymium magnet NdFeB (sintered)", "magnet", 7500, 160, 0.24, None, 80, None, None, 9, 500,
       ("NdFeB", "neodymium", "neodymium magnet", "Nd2Fe14B", "N35", "N42", "N45", "N52", "rare earth magnet"),
       ("magnet", "sintered", "grade"), "MAG", compressive=780,
       note="brittle, no yield point, and it chips: makers advise against loading a magnet as a structural "
            "part; thermal expansion differs along and across the magnetisation"),
    # --- plastics (solid material) -----------------------------------------------------------------
    _m("abs", "ABS", "plastic", 1040, 2.3, 0.35, 40, 40, 10, 90, 0.17, 1400,
       ("ABS", "acrylonitrile butadiene styrene"), _PLASTIC, "POLY", density_note=_PRINTED,
       note="a typical general-purpose grade; injection-moulding grades reach 45 MPa"),
    _m("pla", "PLA", "plastic", 1240, 3.6, 0.36, 60, 60, 6, 68, 0.13, 1800,
       ("PLA", "polylactic acid", "polylactide"), _PLASTIC, "POLY", "93861244-fbbe-41a9-a7e0-aeed53abd782",
       density_note=_PRINTED),
    _m("petg", "PETG", "plastic", 1270, 2.0, None, 50, 50, 100, 51, 0.21, 1300,
       ("PETG", "PET-G", "polyethylene terephthalate glycol"), _PLASTIC, "POLY", density_note=_PRINTED),
    _m("asa", "ASA", "plastic", 1070, 2.3, None, 51, 51, 8, 95, 0.17, 1300,
       ("ASA", "acrylonitrile styrene acrylate"), _PLASTIC, "POLY", density_note=_PRINTED),
    _m("pa12", "Nylon PA12", "plastic", 1010, 1.5, 0.40, 45, 48, 50, 150, 0.23, 1800,
       ("PA12", "PA 12", "nylon 12", "polyamide 12"), _PLASTIC + ("nylon", "polyamide"), "POLY",
       density_note="moulded PA12; SLS-printed PA12 is about 930 kg/m^3 (EOS PA 2200), and printed "
                    "parts with infill weigh less"),
    _m("pc", "Polycarbonate (PC)", "plastic", 1200, 2.4, 0.37, 65, 65, 110, 65, 0.20, 1170,
       ("PC", "polycarbonate", "Makrolon", "Lexan"), _PLASTIC, "POLY", "2fe8c459-4ff4-4555-80a9-61d118b245c3",
       density_note=_PRINTED),
    _m("pom-c", "Acetal POM-C (copolymer)", "plastic", 1410, 2.8, 0.35, 65, 65, 30, 110, 0.31, 1470,
       ("POM", "POM-C", "acetal copolymer", "polyoxymethylene", "Hostaform", "Ultraform"), _PLASTIC, "POLY",
       "6d31c041-f189-4715-9911-f52e6de00bef", density_note=_PRINTED),
    _m("peek", "PEEK", "plastic", 1300, 3.7, 0.40, 100, 100, 45, 45, 0.29, 2160,
       ("PEEK", "polyether ether ketone", "polyetheretherketone", "Victrex 450G"), _PLASTIC, "POLY",
       density_note=_PRINTED),
    _m("pa12-sls", "Nylon PA12 (laser-sintered)", "plastic", 930, 1.65, None, None, 48, 18, None, None, 2350,
       ("PA12 SLS", "SLS PA12", "SLS nylon", "PA 2200", "PA2200", "sintered nylon", "sintered PA12", "MJF PA12",
        "MJF nylon", "laser sintered nylon"), _PLASTIC + ("nylon", "polyamide"), "EOS",
       note="in the plane of the layers; across them the strength is 42 MPa and the elongation 4 %"),
    _m("pa6", "Nylon PA6", "plastic", 1130, 1.2, None, 45, 45, 50, 102, 0.33, 1700,
       ("PA6", "PA 6", "nylon 6", "polyamide 6", "Ertalon 6", "polycaprolactam"),
       _PLASTIC + ("nylon", "polyamide"), "POLY", note=_NYLON % "E 3.5 GPa, yield 90 MPa",
       density_note=_PRINTED),
    _m("pa66", "Nylon PA66", "plastic", 1130, 1.1, 0.39, 50, 50, 50, 98, 0.33, 1700,
       ("PA66", "PA 66", "PA6.6", "nylon 66", "nylon 6/6", "nylon 6.6", "polyamide 66", "Ertalon 66", "Zytel"),
       _PLASTIC + ("nylon", "polyamide"), "POLY", note=_NYLON % "E 3.0 GPa, yield 85 MPa"),
    _m("pa66-gf30", "Nylon PA66-GF30 (30 % glass fibre)", "plastic", 1360, 7.2, None, None, 130, 5, 30, 0.35,
       1500, ("PA66-GF30", "PA66 GF30", "PA 66 GF 30", "nylon 66 GF30", "glass filled nylon",
              "glass fibre nylon", "30% glass filled nylon", "PA-GF30"),
       _PLASTIC + ("nylon", "polyamide"), "POLY",
       note=(_NYLON % "E 10 GPa, strength 190 MPa") + "; breaks without yielding, and is stiffer and "
            "stronger along the fibres (the flow of the melt) than across them"),
    _m("pom-h", "Acetal POM-H (Delrin)", "plastic", 1420, 3.1, 0.37, 70, 70, 40, 110, 0.31, 1470,
       ("POM-H", "acetal homopolymer", "Delrin", "Delrin 500", "Delrin 150"), _PLASTIC, "POLY",
       "c7495091-4ad6-41c9-a820-454fd2d33f84"),
    _m("pei", "PEI (Ultem 1000)", "plastic", 1270, 3.2, 0.36, 105, 105, 60, 55, 0.22, 1200,
       ("PEI", "polyetherimide", "Ultem", "Ultem 1000", "Ultem 1010"), _PLASTIC, "POLY",
       density_note=_PRINTED),
    _m("pp", "Polypropylene (PP-H)", "plastic", 910, 1.5, None, 32, 32, 50, 160, 0.20, 1700,
       ("PP", "PP-H", "polypropylene", "polypropene"), _PLASTIC, "STOCK"),
    _m("hdpe", "Polyethylene HDPE (PE-HD)", "plastic", 950, 1.0, None, 25, 25, 50, 180, 0.40, 1900,
       ("HDPE", "PE-HD", "PE300", "PE 300", "high density polyethylene"), _PLASTIC, "STOCK"),
    _m("uhmw-pe", "Polyethylene UHMW-PE (PE1000)", "plastic", 930, 0.75, None, 19, 19, 50, 200, 0.40, 1900,
       ("UHMW", "UHMW-PE", "UHMWPE", "PE-UHMW", "PE1000", "PE 1000", "ultra high molecular weight polyethylene"),
       _PLASTIC, "STOCK"),
    _m("pvc-u", "PVC-U (rigid PVC)", "plastic", 1440, 3.0, 0.38, 55, 55, 20, 75, 0.16, 880,
       ("PVC", "PVC-U", "uPVC", "rigid PVC", "polyvinyl chloride"), _PLASTIC, "STOCK"),
    _m("pmma", "Acrylic PMMA (cast)", "plastic", 1190, 3.3, 0.37, None, 80, 5.5, 70, 0.19, 1470,
       ("PMMA", "acrylic", "acrylic glass", "Plexiglas", "Plexiglass", "Perspex", "polymethyl methacrylate"),
       _PLASTIC, "POLY", note="brittle: breaks without yielding; extruded sheet is about 10 % weaker",
       compressive=110),
    _m("ptfe", "PTFE", "plastic", 2160, 0.55, 0.46, 10, 25, 250, 130, 0.25, 1000,
       ("PTFE", "Teflon", "polytetrafluoroethylene"), _PLASTIC, "STOCK",
       note="creeps (cold flow) under a steady load, and has no sharp yield point: the yield strength is "
            "approximate, and published moduli run from 0.45 to 0.7 GPa"),
    _m("pet", "PET (PET-P)", "plastic", 1390, 3.5, None, 90, 90, 15, 60, 0.29, 1200,
       ("PET", "PET-P", "PETP", "Ertalyte", "polyethylene terephthalate"), _PLASTIC, "STOCK"),
    # --- elastomers --------------------------------------------------------------------------------
    _m("nbr-70", "Nitrile rubber NBR (70 Shore A)", "elastomer", 1230, 0.0055, 0.49, None, 14, 250, 112,
       0.25, None, ("NBR", "NBR 70", "nitrile", "nitrile rubber", "Buna-N", "Perbunan"), _RUBBER, "RUB",
       note=_RUBBER_NOTE),
    _m("epdm-70", "EPDM rubber (70 Shore A)", "elastomer", 1130, 0.0055, 0.49, None, 10, 250, 160, 0.25,
       None, ("EPDM", "EPDM 70", "EPDM rubber", "ethylene propylene rubber"), _RUBBER, "RUB",
       note=_RUBBER_NOTE),
    _m("silicone-60", "Silicone rubber VMQ (60 Shore A)", "elastomer", 1150, 0.0036, 0.49, None, 7, 300, 180,
       0.2, None, ("silicone", "silicone rubber", "VMQ", "VMQ 60", "silicone 60"), _RUBBER, "RUB",
       note=_RUBBER_NOTE),
    _m("fkm-75", "Fluoroelastomer FKM (75 Shore A)", "elastomer", 1850, 0.007, 0.49, None, 10, 150, 162,
       0.2, None, ("FKM", "FPM", "FKM 75", "Viton", "fluoroelastomer", "fluorocarbon rubber"), _RUBBER, "RUB",
       note=_RUBBER_NOTE),
    _m("nr-60", "Natural rubber NR (60 Shore A)", "elastomer", 1100, 0.0036, 0.49, None, 20, 500, 220, 0.15,
       None, ("natural rubber", "latex rubber", "gum rubber", "caoutchouc"), _RUBBER, "RUB",
       note=_RUBBER_NOTE),
    _m("tpu-95a", "TPU (95 Shore A)", "elastomer", 1220, 0.026, None, None, 39, 580, None, None, None,
       ("TPU", "TPU 95A", "TPU95A", "thermoplastic polyurethane", "flexible filament", "NinjaFlex"),
       _RUBBER + _PLASTIC, "TPU", note="a flexible printing filament: the modulus is the maker's value by "
       "ASTM D638 (its newer data sheet gives 67 MPa by another test), and the material is strongly nonlinear",
       density_note=_PRINTED),
    # --- composites --------------------------------------------------------------------------------
    _m("gfrp-g10", "Glass-epoxy laminate G-10 / FR-4", "composite", 1850, 24, 0.14, None, 310, None, 13, 0.3,
       None, ("G10", "G-10", "FR4", "FR-4", "G10/FR4", "glass epoxy", "glass-epoxy laminate", "GFRP",
              "fibreglass", "fiberglass", "glass fibre laminate", "Garolite", "EP GC 202"),
       ("composite", "laminate", "sheet", "plate"), "COMP",
       note="in the plane of the sheet, along the warp (across it the modulus is 21 GPa); across the "
            "thickness it is far weaker and softer and expands five times as much. The conductivity is the "
            "one through the thickness; in the plane it is about 0.9 W/(m K)"),
    _m("cfrp-quasi-isotropic", "Carbon fibre laminate (quasi-isotropic)", "composite", 1550, 50, 0.30, None,
       None, None, 2.5, None, None, ("CFRP", "carbon fibre", "carbon fiber", "carbon fibre laminate",
                                "carbon fibre composite", "carbon fiber composite", "carbon epoxy",
                                "carbon fibre reinforced plastic", "carbon fibre reinforced polymer"),
       ("composite", "laminate", "sheet", "plate"), "CFRP",
       note="in the plane of a balanced 0/+-45/90 standard-modulus carbon-epoxy laminate: the stiffness is an "
            "estimate by laminate theory from woven 0/90 fabric data (70 GPa along the fibres, 5 GPa in "
            "shear). No strength is given: it depends on the fibre, the layup, the fibre content and every "
            "hole and notch, and a laminate is far weaker across the thickness and between the plies"),
    # --- glass, ceramic, concrete ------------------------------------------------------------------
    _m("glass-soda-lime", "Glass (soda-lime, float)", "ceramic", 2500, 70, 0.20, None, 45, None, 9, 1.0, 720,
       ("soda-lime glass", "soda lime glass", "float glass", "window glass", "annealed glass"),
       ("glass", "silicate"), "GLASS",
       note="brittle: the strength is the characteristic bending strength of annealed float glass, and it "
            "falls with the load's duration and with edge and surface damage"),
    _m("glass-borosilicate", "Glass (borosilicate 3.3)", "ceramic", 2230, 64, 0.20, None, 25, None, 3.3, 1.2,
       830, ("borosilicate", "borosilicate glass", "Borofloat", "Borofloat 33", "Duran", "Pyrex"),
       ("glass", "silicate"), "GLASS",
       note="brittle: the strength is the maker's bending strength for design, and it falls with the load's "
            "duration and with surface damage"),
    _m("alumina-995", "Alumina ceramic (99.5 % Al2O3)", "ceramic", 3900, 370, 0.22, None, 262, None, 8.2, 30,
       880, ("alumina", "Al2O3", "aluminium oxide", "aluminum oxide", "alumina 99.5", "AD-995", "corundum"),
       ("ceramic", "technical", "sintered"), "CER", compressive=2600, flexural=379,
       note="brittle: strengths scatter widely and fall with the stressed volume"),
    _m("concrete-c30", "Concrete C30/37", "concrete", 2400, 33, 0.20, None, 2.9, None, 10, 2.0, 1000,
       ("C30/37", "C30", "plain concrete", "normal concrete"), ("concrete", "class", "strength"),
       "EC2", compressive=30,
       note="unreinforced: the characteristic cylinder strength in compression and the mean strength in "
            "tension; concrete cracks in tension, which is why it is reinforced",
       density_note="plain concrete; reinforced concrete is taken as 2500 kg/m^3"),
    # --- wood (12 % moisture content) --------------------------------------------------------------
    _m("oak-white", "Oak (white)", "wood", 755, 12.3, 0.369, None, None, None, None, 0.19, 1700,
       ("white oak", "Quercus alba"), _WOOD + ("oak",), "WOOD", note="E and Poisson's ratio along the grain",
       density_note="natural material at 12 % moisture, density varies about 10 %; red and European "
                    "oak are lighter, about 700 kg/m^3", compressive=51.3, flexural=105),
    _m("pine-scots", "Pine (Scots)", "wood", 550, 10.1, None, None, None, None, None, None, 1700,
       ("Scots pine", "Scotch pine", "European redwood", "Pinus sylvestris"), _WOOD + ("pine",), "WOOD",
       note="E along the grain", density_note=_WOOD_DENSITY, compressive=41.5, flexural=83.3),
    Material("mdf", "MDF", "wood", 750, None, None, None, None,  # [MDF]
             ("MDF", "medium density fibreboard", "medium-density fibreboard"), _WOOD + ("board",),
             density_note="density varies by product, typically 700-800 kg/m^3", source="MDF"),
    _m("beech-european", "Beech (European)", "wood", 710, 14.3, None, None, None, None, None, None, 1700,
       ("European beech", "Fagus sylvatica"), _WOOD + ("beech",), "WOOD", note=_GRAIN,
       density_note=_WOOD_DENSITY, compressive=57.0, flexural=110),
    _m("maple-hard", "Maple (hard)", "wood", 705, 12.6, 0.424, None, None, None, None, 0.18, 1700,
       ("hard maple", "sugar maple", "rock maple", "Acer saccharum"), _WOOD + ("maple",), "WOOD",
       note=_GRAIN, density_note=_WOOD_DENSITY, compressive=54.0, flexural=109),
    _m("ash-white", "Ash (white)", "wood", 675, 12.0, 0.371, None, None, None, None, 0.17, 1700,
       ("white ash", "American ash", "Fraxinus americana"), _WOOD + ("ash",), "WOOD", note=_GRAIN,
       density_note=_WOOD_DENSITY, compressive=51.1, flexural=103),
    _m("walnut-black", "Walnut (black)", "wood", 610, 11.6, 0.495, None, None, None, None, 0.15, 1700,
       ("black walnut", "American walnut", "Juglans nigra"), _WOOD + ("walnut",), "WOOD",
       note=_GRAIN, density_note=_WOOD_DENSITY, compressive=52.3, flexural=101),
    _m("spruce-norway", "Spruce (Norway)", "wood", 405, 9.7, None, None, None, None, None, None, 1700,
       ("Norway spruce", "European spruce", "whitewood", "Picea abies"), _WOOD + ("spruce",),
       "WOOD", note=_GRAIN, density_note=_WOOD_DENSITY, compressive=35.5, flexural=63.0),
    _m("douglas-fir", "Douglas fir", "wood", 510, 13.4, 0.292, None, None, None, None, 0.14, 1700,
       ("Douglas fir", "Douglas-fir", "Oregon pine", "Pseudotsuga menziesii"), _WOOD + ("fir",), "WOOD",
       note=_GRAIN, density_note=_WOOD_DENSITY, compressive=49.9, flexural=85),
    _m("balsa", "Balsa", "wood", 160, 3.4, 0.229, None, None, None, None, None, 1700,
       ("balsa", "balsa wood", "Ochroma pyramidale"), _WOOD, "WOOD", note=_GRAIN,
       density_note="balsa is sold by density, from about 100 to 250 kg/m^3, and its stiffness and strength "
                    "follow it", compressive=14.9, flexural=21.6),
    _m("plywood-birch", "Birch plywood", "wood", 680, 10.0, None, None, None, None, None, None, None,
       ("birch plywood", "Baltic birch", "Baltic birch plywood", "Finnish birch plywood",
        "birch ply"), _WOOD + ("board", "sheet", "panel"), "PLY", flexural=40,
       note="mean bending stiffness and characteristic bending strength along the face grain of 18 mm board; "
            "across it the strength is about 15 % and the stiffness about 25 % lower, and thin boards differ more",
       density_note="mean density at 12 % moisture; softwood plywood is about 450 to 550 kg/m^3"),
)

BY_KEY: Dict[str, Material] = {m.key: m for m in MATERIALS}
BY_NAME: Dict[str, Material] = {m.name: m for m in MATERIALS}
BY_FREECAD_UUID: Dict[str, Material] = {m.freecad_uuid: m for m in MATERIALS if m.freecad_uuid}


def in_category(category: str) -> List[Material]:
    return [m for m in MATERIALS if m.category == category]


# ----------------------------------------------------------------------
# tables for people and for the model
# ----------------------------------------------------------------------

def _num(value: Optional[float]) -> str:
    return "" if value is None else "%g" % value


def record(m: Material, full: bool = False) -> Dict[str, Any]:
    """A material as a result row: its name, category, density and known properties; with ``full`` also
    the notes, the aliases and where the numbers are from."""
    out: Dict[str, Any] = {"material": m.name, "category": m.category, "density_kg_m3": m.density}
    out.update(m.properties())
    if m.fatigue_strength_mpa and m.fatigue_cycles:
        out["fatigue_cycles"] = m.fatigue_cycles
    notes = [n for n in (m.note, m.density_note) if n]
    if notes:
        out["note"] = "; ".join(notes)
    if full:
        if m.fatigue_basis:
            out["fatigue_strength_from"] = m.fatigue_basis
        if m.youngs_modulus_gpa:
            out["specific_stiffness_mnm_kg"] = float("%.3g" % (m.youngs_modulus_gpa * 1e3 / m.density))
        strength = m.yield_strength_mpa or m.tensile_strength_mpa
        if strength:
            out["specific_strength_knm_kg"] = float("%.3g" % (strength * 1e3 / m.density))
        out["also_called"] = list(m.aliases)
        out["sources"] = m.sources()
    return out


# how a library can be sorted: name -> (value of a material or None, largest first)
SORT_KEYS: Dict[str, Tuple[Any, bool]] = {
    "density": (lambda m: m.density, False),
    "youngs_modulus": (lambda m: m.youngs_modulus_gpa, True),
    "yield_strength": (lambda m: m.yield_strength_mpa, True),
    "tensile_strength": (lambda m: m.tensile_strength_mpa, True),
    "elongation": (lambda m: m.elongation_percent, True),
    "thermal_expansion": (lambda m: m.thermal_expansion_um_m_k, False),
    "thermal_conductivity": (lambda m: m.thermal_conductivity_w_m_k, True),
    "specific_stiffness": (lambda m: m.youngs_modulus_gpa / m.density if m.youngs_modulus_gpa else None, True),
    "specific_strength": (lambda m: (m.yield_strength_mpa or m.tensile_strength_mpa or 0) / m.density or None,
                          True),
}


def sort_materials(materials: Sequence[Material], by: str) -> List[Material]:
    """``materials`` ordered by a SORT_KEYS property, best first; those without the property are left out."""
    value, largest_first = SORT_KEYS[by]
    rated = [(value(m), m) for m in materials]
    return [m for v, m in sorted(((v, m) for v, m in rated if v is not None), key=lambda p: p[0],
                                 reverse=largest_first)]


def _cycles(n: Optional[float]) -> str:
    """5e8 as '5e8'; a fatigue limit has no cycle count."""
    if not n:
        return "limit"
    mantissa, exponent = ("%e" % n).split("e")
    return "%ge%d" % (float(mantissa), int(exponent))


def markdown_tables() -> str:
    """The library as Markdown tables, one per category, and the sources (docs/materials.md holds this
    text between its ``library`` markers)."""
    head = ("| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % "
            "| Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |\n"
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|\n")
    wood_head = ("| Material | Density kg/m³ | E GPa | ν | Bending MPa | Compr. MPa | k W/(m·K) | c J/(kg·K) "
                 "| Source | Also matches |\n|---|---:|---:|---:|---:|---:|---:|---:|---|---|\n")
    parts: List[str] = []
    for category, what in CATEGORIES:
        rows = in_category(category)
        if not rows:
            continue
        parts.append("#### %s\n\n%s.\n\n" % (category.capitalize(), what.capitalize()))
        body = wood_head if category == "wood" else head
        for m in rows:
            also = ", ".join(m.aliases[:5])
            tags = ", ".join(t.strip() for t in m.source.split(","))
            if category == "wood":
                cells = [m.name, _num(m.density), _num(m.youngs_modulus_gpa), _num(m.poisson_ratio),
                         _num(m.flexural_strength_mpa), _num(m.compressive_strength_mpa),
                         _num(m.thermal_conductivity_w_m_k), _num(m.specific_heat_j_kg_k), tags, also]
            else:
                fatigue = "%g (%s)" % (m.fatigue_strength_mpa, _cycles(m.fatigue_cycles)) \
                    if m.fatigue_strength_mpa else ""
                cells = [m.name, _num(m.density), _num(m.youngs_modulus_gpa), _num(m.poisson_ratio),
                         _num(m.yield_strength_mpa), _num(m.tensile_strength_mpa),
                         _num(m.compressive_strength_mpa), _num(m.elongation_percent), fatigue,
                         _num(m.thermal_expansion_um_m_k), _num(m.thermal_conductivity_w_m_k),
                         _num(m.specific_heat_j_kg_k), tags, also]
            body += "| " + " | ".join(cells) + " |\n"
        parts.append(body)
        notes = ["- **%s**: %s." % (m.name, "; ".join(n for n in (m.note, m.density_note) if n))
                 for m in rows if m.note or m.density_note]
        if notes:
            parts.append("\n" + "\n".join(notes) + "\n")
        parts.append("\n")
    used = [tag for tag in SOURCES if any(tag in [t.strip() for t in m.source.split(",")] for m in MATERIALS)]
    parts.append("#### Sources\n\n| Source | What |\n|---|---|\n")
    parts.append("".join("| %s | %s |\n" % (tag, SOURCES[tag]) for tag in used))
    return "".join(parts).rstrip("\n") + "\n"


if __name__ == "__main__":  # pragma: no cover - a helper for the docs
    import sys

    sys.stdout.write(markdown_tables())
