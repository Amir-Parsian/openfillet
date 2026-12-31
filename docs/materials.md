# Materials, mass and inertia

Objects can have a material, which is saved in the FCStd file. The copilot uses it to report mass,
centre of mass and inertia with explicit units, so it never has to remember a density or convert
mm³ to m³ itself. The material also shows in the document summary the model sees with every message,
for example `- Box "Bracket" [Part::Box] size 100 x 50 x 10 mm [Aluminium 6061-T6]`.

Ask in plain language:

- *"Make the bracket 6082 aluminium."*
- *"What is the volume and mass of this part in aluminium?"*
- *"What does the whole assembly weigh, and where is its centre of mass?"*
- *"Give me the inertia tensor of the rotor about its centre of mass."*

## Tools

### `set_material`

Assigns a material to `objects`, by `material` name or by `density` in kg/m³ (a custom material,
optionally named by `material`). `material="none"` removes the assignment. It is one undo step.

- App::Part containers, assemblies and groups assign every visible part inside them.
- PartDesign features assign their Body: the Body is the part.
- A link assigns the object it links to, which all its links share. If that object is in another
  document, the material goes on the link itself.

The result names the material, its density, where it was stored, the mass of each object, the known
mechanical and thermal properties, and any assumption made (for example `'aluminium' is not a specific grade;
assumed 6061-T6, the most common general-purpose alloy`).

### `mass_properties`

Read-only. For one object or several, and in total:

| Key | Meaning |
|---|---|
| `volume_mm3`, `volume_cm3` | volume of the solids |
| `mass_g`, `mass_kg` | mass |
| `material`, `density_kg_m3`, `density_source` | the density used: `assigned` (the object's material), `override` (the call's `material` or `density`), or `assumed` (an override with a generic name resolved to a typical grade) |
| `center_of_mass_mm` | centre of mass in global coordinates |
| `inertia_tensor_kg_mm2` | inertia tensor about the centre of mass, along the global axes. Off-diagonal terms are negative products of inertia (Ixy = −∫xy dm) |
| `principal_moments_kg_mm2`, `principal_axes` | principal moments (ascending) and their unit axes |
| `radii_of_gyration_mm` | √(I/m) about each principal axis |

Global placements are applied, including the placements of enclosing App::Parts. A container or
assembly counts its visible children (hidden ones are listed under `hidden_not_counted`), and every
link counts once per instance, each element of a link array included. `components` breaks an
assembly down by part and material with instance counts. An object asked for twice, or inside
another requested object, is counted once (with a note).

`material` or `density` overrides every object's material for one call ("what would it weigh in
steel?"). Without them, an object with no material is an error that tells the model to call
`set_material` or pass a material.

### `measure`

With one whole object that has a material, `measure` adds `material` and `mass_g`.

## Material names

Lookup ignores case, punctuation and filler words (`alloy`, `grade`, `AISI`, `EN AW`, …), and accepts
common aliases and standard numbers: `aluminum 6061`, `Al 6061-T6`, `EN AW-6082`, `1.4301`,
`S355J2+N`, `Ti6Al4V`, `GG25`.

Generic names pick a typical grade and say so in the result: `aluminium` → 6061-T6, `steel` / `mild
steel` → S235, `carbon steel` → 1018, `stainless steel` → 304, `titanium` → Ti-6Al-4V, `brass` →
C36000, `copper` → C11000, `cast iron` → EN-GJL-250, `nylon` → PA12, `acetal` / `Delrin` → POM-C,
`oak` → white oak, `pine` → Scots pine.

An unknown name is an error that lists the closest matches (`'wood'` → Oak, Pine, MDF), so the
model can retry or ask.

On FreeCAD 1.0 and newer, every material in FreeCAD's own library can be named too, either exactly
(`Steel-1C45`, `PA6-Generic`) or without its category or "Generic" (`1C45`, `PA6`).

### Built-in materials

Typical room-temperature values for solid material: good for mass estimates and first-pass analysis,
not certified minimums.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Elongation % | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| Aluminium 6061-T6 | 2700 | 68.9 | 0.33 | 276 | 310 | 12 | 23.6 | 167 | 896 | 6061, 6061-T6, 6061-T651, AA6061, EN AW-6061 |
| Aluminium 6082-T6 | 2700 | 70 | 0.33 | 260 | 310 | 10 | 24 | 180 | 900 | 6082, 6082-T6, AA6082, EN AW-6082, AlSi1MgMn |
| Aluminium 7075-T6 | 2810 | 71.7 | 0.33 | 503 | 572 | 11 | 23.6 | 130 | 960 | 7075, 7075-T6, 7075-T651, AA7075, EN AW-7075 |
| Structural steel S235 | 7850 | 210 | 0.3 | 235 | 360 | 26 | 12 | 53.3 | 440 | S235, S235JR, S235J0, S235J2, St37 |
| Structural steel S355 | 7850 | 210 | 0.3 | 355 | 470 | 22 | 12 | 53.3 | 440 | S355, S355JR, S355J0, S355J2, St52 |
| Carbon steel 1018 / C15 | 7870 | 205 | 0.29 | 370 ¹ | 440 | 15 | 11.5 | 51.9 | 486 | 1018, AISI 1018, C15, C15E, 1.0401 |
| Stainless steel 304 | 8000 | 193 | 0.29 | 215 ² | 505 | 40 | 17.2 | 16.2 | 500 | 304, 304L, 1.4301, 1.4307, A2, 18/8 |
| Stainless steel 316 | 8000 | 193 | 0.3 | 205 ² | 515 | 40 | 15.9 | 16.3 | 500 | 316, 316L, 1.4401, 1.4404, A4 |
| Brass C36000 (free-cutting) | 8500 | 97 | 0.31 | 310 ³ | 385 | 10 ⁶ | 20.5 | 115 | 377 | C36000, CuZn36Pb3, CW603N, CuZn39Pb3, CW614N |
| Copper C11000 (Cu-ETP) | 8890 | 115 | 0.31 | 69 ² | 220 | 45 | 17 | 391 | 385 | C11000, Cu-ETP, CW004A, C101 |
| Titanium Ti-6Al-4V (Grade 5) | 4430 | 113.8 | 0.342 | 880 | 950 | 14 | 8.6 | 6.7 | 526 | Ti-6Al-4V, Ti6Al4V, Ti64, Grade 5 |
| Grey cast iron EN-GJL-250 | 7200 | 110 | 0.26 | — ⁴ | 250 | | 11 | 48.5 | 460 | EN-GJL-250, GJL-250, GG25, FC250 |
| Neodymium magnet NdFeB (sintered) | 7500 | 160 | 0.24 | | | | | 6.5 | 460 | NdFeB, neodymium, N35, N42, N45, N52, rare earth magnet |
| ABS | 1040 | 2.3 | 0.35 | 40 | | | 90 | 0.17 | 1300 | ABS |
| PLA | 1240 | 3.6 | 0.36 | 60 | | 6 | 68 | 0.13 | 1200 | PLA, polylactic acid |
| PETG | 1270 | 2 | | 50 | | 100 | | 0.21 | 1300 | PETG, PET-G |
| ASA | 1070 | 2.3 | | | | | | 0.17 | 1300 | ASA |
| Nylon PA12 | 1010 | 1.5 | 0.4 | 45 | | | | 0.23 | 1200 | PA12, nylon 12, polyamide 12 |
| Polycarbonate (PC) | 1200 | 2.4 | 0.37 | 65 | | 50 ⁷ | 65 | 0.2 | 1170 | PC, polycarbonate, Makrolon, Lexan |
| Acetal POM-C (copolymer) | 1410 | 2.8 | 0.35 | 65 | | 30 | 110 | 0.31 | 1470 | POM, POM-C, Hostaform, Ultraform |
| PEEK | 1300 | 3.7 | 0.4 | 100 | | 25 | 45 | 0.29 | 2200 | PEEK |
| Oak (white) | 755 | 12.3 ⁵ | 0.369 ⁵ | | | | | 0.18 ⁸ | 1600 | white oak |
| Pine (Scots) | 550 | 10.1 ⁵ | | | | | | 0.14 ⁸ | 1600 | Scots pine, European redwood |
| MDF | 750 | | | | | | | 0.13 | 1700 | MDF, medium-density fibreboard |

¹ cold-drawn bar (hot-rolled about 220 MPa) · ² annealed · ³ half-hard rod · ⁴ brittle, no yield
point; compressive strength 840 MPa · ⁵ along the grain, at 12 % moisture · ⁶ the standard's minimum
for half-hard rod; typical values are higher · ⁷ the data sheet says "more than 50 %" · ⁸ across the
grain, at 12 % moisture (about 1.8 times higher along the grain)

Plastics are solid material: 3D-printed parts with infill weigh less, and SLS-printed PA12 is about
930 kg/m³. Wood varies by about 10 %. The tools repeat these caveats when they apply.

The stress analysis ([fem.md](fem.md)) takes E, ν and the yield strength from this table (or from FreeCAD's
library for its materials). Where ν is missing it assumes a typical value and says so. The tensile
strength is used for the fatigue check, and for the safety factor of a brittle material: grey cast iron
has no yield point and is checked against fracture instead. Materials with neither strength get no
safety factor, and MDF, which has no E here, needs `youngs_modulus_gpa`.

The elongation at break (`elongation_percent`: how far a tensile test bar stretches before it breaks) is
used by the plastic analysis (`analyze_stress` with `plasticity`, see
[fem.md](fem.md#beyond-yield-plasticity)): the material hardens from the yield strength to the tensile
strength over this strain, and tears beyond it. Metals have typical or standard minimum values. For
plastics it is the strain at break of a moulded test bar from the data sheet; a printed part breaks much
earlier across its layers. ABS, ASA and PA12 have none here (their grades differ too much), nor have
brittle materials and wood: pass `elongation_percent` to `analyze_stress` for them.

The heat analysis ([thermal.md](thermal.md)) takes the thermal conductivity k and, for an analysis over
time, the specific heat c and the density from this table (or from FreeCAD's library where the
material's card has them). They are room-temperature values of the solid material; plastics vary by
grade and filler, and a printed part with infill conducts less: pass `conductivity_w_m_k` where it
matters.

Sources (also cited in `openfillet/tools/materials.py`): ASM Aerospace Specification Metals / MatWeb
data sheets; Aalco and EN 755-2 (6082); EN 1993-1-1 and EN 10025-2 (structural steel); AZoM and ASTM
A240 (stainless steel); Copper Development Association (brass, copper); EN 1561 (grey cast iron);
ASTM B16 (elongation of half-hard brass rod);
manufacturers' data sheets (NatureWorks Ingeo 4043D, Eastman Eastar 6763, Prusament ASA, Evonik
Vestamid L, EOS PA 2200, Covestro Makrolon 2405, Celanese Hostaform C 9021, Victrex PEEK 450G); USDA
Wood Handbook FPL-GTR-190 and The Wood Database (wood). Thermal conductivity and specific heat come
from the same sheets where they give them, and otherwise from EN 1993-1-2 (structural steel at 20 °C),
EN 1999-1-2 (6082), the annex of EN 1561 (grey cast iron), magnet makers' data sheets (NdFeB), NatureWorks'
processing guides (PLA), INEOS Terluran and Luran S sheets (ABS, ASA), NETZSCH's polymer data (PA12), the
Wood Handbook's chapter 4 (wood) and EN 13986 (MDF).

## How materials are stored

| FreeCAD | Where |
|---|---|
| 1.0 and newer, material in FreeCAD's library | the object's `ShapeMaterial` property, so FreeCAD's material editor and FEM see it |
| 0.21, custom densities, materials FreeCAD's library lacks | two custom properties in the *Copilot* group: `CopilotMaterial` (name) and `CopilotDensity` (kg/m³) |

A built-in material is stored as FreeCAD's library material only when FreeCAD has the same material
with the same density (6061-T6, 6082-T6 as AlMgSi1F31, 7075-T6, Ti-6Al-4V, EN-GJL-250, PLA, PC,
POM-C, depending on the FreeCAD version). FreeCAD's library uses 7800 kg/m³ for its structural and stainless
steels, so steels keep their EN and ASTM values in the custom properties instead. Results are therefore the same on every
FreeCAD version. FreeCAD's "Default" material (a unit-density placeholder) counts as no material.

When an object has both, `CopilotMaterial` wins: FreeCAD copies a boolean's Base material into the
result while the result still has the default, and that copy must not hide a material the copilot
set. `set_material` removes the custom properties whenever it stores a FreeCAD material, so the two
only disagree if you change `ShapeMaterial` in FreeCAD's material editor afterwards; then delete the
*Copilot* properties or ask the copilot to set the material again.

Objects without their own material use one they are made from: PartDesign features their Body,
links their linked object (unless the link has its own), and derived features (fillet, chamfer, cut,
mirror, fuse, …) their inputs' material when all inputs agree. A cut uses its Base only.

## Limits

- Meshes have no mass: convert them to solids first.
- Mass assumes uniform, solid material: no infill, coatings, threads that are not modelled, or
  hardware that is not in the model.
