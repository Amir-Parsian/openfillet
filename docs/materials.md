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
mechanical properties, and any assumption made (for example `'aluminium' is not a specific grade;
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

### `list_materials`

Read-only. Looks the material library up, so that a property is read and not recalled:

| Call | Result |
|---|---|
| no arguments | the categories and the names of the materials in each |
| `category` | that family's materials, one row each with their properties |
| `material` | one material's sheet: its properties, the condition they are for, the other names it answers to, and its sources. Any name `set_material` accepts |
| `sort_by` | the rows ranked, best first: `density` and `thermal_expansion` from the lowest; `youngs_modulus`, `yield_strength`, `tensile_strength`, `elongation`, `thermal_conductivity`, `specific_stiffness` (E/ρ) and `specific_strength` (yield or tensile strength/ρ) from the highest. Materials without the property are left out. Across the whole library it returns the first 15; `limit` changes that |

- *"What is the thermal expansion of Invar?"*
- *"Which aluminium alloy in the library has the highest yield strength?"*
- *"Compare PA12 and PETG for this bracket."*

### `measure`

With one whole object that has a material, `measure` adds `material` and `mass_g`.

## Material names

Lookup ignores case, punctuation and filler words (`alloy`, `grade`, `AISI`, `EN AW`, …), and accepts
common aliases, trade names and standard numbers: `aluminum 6061`, `Al 6061-T6`, `EN AW-6082`, `1.4301`,
`S355J2+N`, `42CrMo4`, `Ti6Al4V`, `GG25`, `Delrin`, `Teflon`, `Viton`, `FR4`.

Generic names pick a typical grade and say so in the result:

| Name | Assumed |
|---|---|
| `aluminium` | 6061-T6 |
| `cast aluminium` | A356-T6 |
| `steel`, `mild steel`, `structural steel` | S235 |
| `carbon steel` | 1018 |
| `alloy steel` | 42CrMo4 / 4140, quenched and tempered |
| `spring steel` | 51CrV4 |
| `stainless steel` | 304 |
| `free-machining stainless steel` | 303 |
| `cast iron`, `grey iron` | EN-GJL-250 |
| `ductile iron`, `nodular iron`, `SG iron` | EN-GJS-400-15 |
| `brass` | C36000 |
| `bronze` | bearing bronze C93200 |
| `copper` | C11000 |
| `titanium` | Ti-6Al-4V |
| `Inconel`, `nickel alloy`, `superalloy` | Inconel 718, aged |
| `magnesium` | AZ31B |
| `zinc`, `Zamak` | Zamak 3 |
| `tungsten` | tungsten heavy alloy (90 % W) |
| `nylon`, `polyamide` | PA12 |
| `acetal` | POM-C |
| `polyethylene` | HDPE |
| `rubber`, `elastomer` | NBR, 70 Shore A |
| `glass` | soda-lime float glass |
| `ceramic` | 99.5 % alumina |
| `concrete` | C30/37 |
| `plywood` | birch plywood |
| `oak`, `pine`, `beech`, `maple`, `ash`, `walnut`, `spruce` | white oak, Scots pine, European beech, hard maple, white ash, black walnut, Norway spruce |

An unknown name is an error that lists the closest matches (`'wood'` → Oak, Pine, MDF, …), or, when
nothing is close, what the library holds, so the model can retry or ask.

On FreeCAD 1.0 and newer, every material in FreeCAD's own library can be named too, either exactly
(`Steel-1C45`, `PA6-Generic`) or without its category or "Generic" (`1C45`). A short name that both
libraries have (`PA6`, `PP`, `PEEK`) means the material below; FreeCAD's exact name picks FreeCAD's.

## The material library

104 materials in 17 categories, in `openfillet/tools/material_library.py`. Every row carries the
properties the analyses read, for solid material at room temperature:

| Property | Read by |
|---|---|
| density | mass, centre of mass and inertia; self-weight and inertial loads, vibration and rigid-body dynamics; material cost |
| Young's modulus E, Poisson's ratio ν | stress and deflection, buckling and vibration ([fem.md](fem.md)); press fits, beams, sheet metal springback ([engineering.md](engineering.md)) |
| shear modulus | not stored: E / (2 (1 + ν)) for isotropic materials, in `list_materials` |
| yield strength | the safety factor of ductile materials; springback; the yield line of a fatigue check |
| tensile strength | fracture of brittle materials, fatigue estimates, thread engagement, press brake force |
| compressive strength (Compr.) | brittle materials, which are far stronger in compression |
| elongation at break A | how ductile the material is: the stress analysis adds a note below 5 %, and with `plasticity` its hardening curve ends there, unless you give a better one ([fem.md](fem.md#beyond-yield-plasticity)) |
| fatigue strength | a measured, fully reversed strength of the alloy, used in place of an estimate from the tensile strength. `(limit)` is a fatigue limit; a number of cycles is where it was measured, for metals without a limit |
| thermal expansion α | thermal stress, shrink fits |
| thermal conductivity k, specific heat c | the heat transfer analysis ([heat.md](heat.md)): k for the temperatures a part settles at, c with the density for warming up and cooling down over time |
| bending strength (wood) | for reference: the modulus of rupture along the grain |

**What the numbers are.** Typical values or, where a standard specifies the material, its minimum; the
notes under each table say which, and which temper, section size or conditioning the strengths belong
to. They are good for mass estimates and first-pass analysis, not certified design values: for a part
that matters, use the supplier's certificate or data sheet and pass the numbers to the tool. An empty
cell means the sources give no value, and the tools then ask for one or say what they assumed. Every
row names its sources (the last table). Thermal values are the published ones nearest room
temperature.

**What the analyses do with each kind of material** ([fem.md](fem.md) has the details):

- Ductile metals and plastics are checked against their yield strength.
- Grey cast iron, glass, ceramics, concrete and magnets have no yield point and are checked against
  fracture, with their tensile and compressive strengths.
- Rubber is analysed with its small-strain modulus and ν = 0.49, without a safety factor: it stretches
  far beyond what a linear analysis describes.
- Laminates (G-10, carbon fibre) and wood are analysed as isotropic with their in-plane or
  along-the-grain stiffness, without a safety factor: they are far weaker across the plies or the
  grain. Pass `tensile_strength_mpa` to check against one value.
- Where ν is missing a typical value is assumed and said. MDF has no E here and needs
  `youngs_modulus_gpa`.
- Fatigue estimates exist for steels, cast irons, titanium, aluminium and copper alloys. Other
  metals need a measured value (AZ91D has one); plastics have none.
- Material cost uses a typical price per kg for the common families; for nickel alloys, magnesium,
  zinc, lead, tungsten, rubber, composites, ceramics and concrete the estimate asks for
  `price_per_kg` ([part-cost.md](part-cost.md)). Feeds and speeds exist for the groups in
  [cam.md](cam.md); other materials need the nearest group named.

Plastics are solid material: 3D-printed parts with infill weigh less and are weaker between layers.
Nylons are listed conditioned (23 °C, 50 % humidity), as a part is in service. Wood is at 12 %
moisture and varies by about 10 %. The tools repeat these caveats when they apply.

The tables below are generated from the library (`python -m openfillet.tools.material_library`), and
a test keeps them equal to it. "Also matches" shows the first five names.

<!-- library:start -->
#### Aluminium

Wrought and cast aluminium alloys.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Aluminium 6061-T6 | 2700 | 68.9 | 0.33 | 276 | 310 |  | 12 | 96.5 (5e8) | 23.6 | 167 | 896 | ASM | 6061, 6061-T6, 6061-T651, 6061 T6, AA6061 |
| Aluminium 6082-T6 | 2700 | 70 | 0.33 | 260 | 310 |  | 10 | 96.5 (5e8) | 24 | 180 | 900 | ALU, EN755 | 6082, 6082-T6, 6082-T651, AA6082, EN AW-6082 |
| Aluminium 7075-T6 | 2810 | 71.7 | 0.33 | 503 | 572 |  | 11 | 159 (5e8) | 23.6 | 130 | 960 | ASM | 7075, 7075-T6, 7075-T651, AA7075, EN AW-7075 |
| Aluminium 2024-T3 | 2780 | 73.1 | 0.33 | 345 | 483 |  | 18 | 138 (5e8) | 23.2 | 121 | 875 | ASM | 2024, 2024-T3, 2024 T3, AA2024, EN AW-2024 |
| Aluminium 5052-H32 | 2680 | 70.3 | 0.33 | 193 | 228 |  | 12 | 117 (5e8) | 23.8 | 138 | 880 | ASM | 5052, 5052-H32, 5052 H32, AA5052, EN AW-5052 |
| Aluminium 5083-H111 | 2660 | 71 | 0.33 | 145 | 290 |  | 22 |  | 23.8 | 117 | 900 | ASM | 5083, 5083-H111, 5083-O, 5083 H111, AA5083 |
| Aluminium 5754-H22 | 2660 | 68 | 0.33 | 130 | 220 |  | 8 |  | 24 | 147 | 900 | ALU, EN485 | 5754, 5754-H22, 5754 H22, AA5754, EN AW-5754 |
| Aluminium 6060-T6 | 2700 | 69.5 | 0.33 | 150 | 190 |  | 8 |  | 23.4 | 200 | 900 | ALU, EN755 | 6060, 6060-T6, 6060 T6, AA6060, EN AW-6060 |
| Aluminium 6063-T6 | 2700 | 68.9 | 0.33 | 214 | 241 |  | 12 | 68.9 (5e8) | 23.4 | 200 | 900 | ASM | 6063, 6063-T6, 6063 T6, AA6063, EN AW-6063 |
| Aluminium 1050A-H14 | 2710 | 71 | 0.33 | 85 | 105 |  | 4 |  | 24 | 229 | 900 | ALU, EN485 | 1050, 1050A, 1050A-H14, 1050-H14, AA1050 |
| Aluminium cast tooling plate (MIC-6) | 2800 | 71 | 0.33 | 105 | 165 |  | 3 |  | 23.6 | 142 |  | PLATE | MIC-6, MIC6, MIC 6, ATP-5, ATP5 |
| Cast aluminium A356-T6 (AlSi7Mg0.3) | 2680 | 72.4 | 0.33 | 190 | 230 |  | 2 |  | 21.5 | 151 | 963 | EN1706, ASM | A356, A356-T6, A356.0, A356.0-T6, AlSi7Mg0.3 |
| Die-cast aluminium A380 (AlSi9Cu3) | 2710 | 71 | 0.33 | 159 | 324 |  | 3.5 | 138 (5e8) | 21.8 | 96.2 | 963 | NADCA | A380, A380.0, 380.0, AlSi9Cu3, AlSi9Cu3(Fe) |
| Aluminium AlSi10Mg (laser powder bed) | 2670 | 70 | 0.33 | 230 | 345 |  | 12 |  |  |  |  | EOS | AlSi10Mg, AlSi10Mg(Fe), EN AC-43000, 3D printed aluminium, printed aluminium |

- **Aluminium 6082-T6**: minimum strengths of extruded bar of 20 to 150 mm; larger bar is weaker.
- **Aluminium 2024-T3**: T3 sheet; T351 plate is about 5 % weaker.
- **Aluminium 5083-H111**: annealed plate (O / H111); strain-hardened H116 and H321 reach about 228 MPa yield.
- **Aluminium 5754-H22**: minimum strengths of H22 sheet; annealed H111 has a yield strength of 80 MPa.
- **Aluminium 6060-T6**: minimum strengths of thin-walled T6 extrusions (up to 3 mm; 140 / 170 MPa up to 25 mm); the T66 temper is 160 / 215 MPa.
- **Aluminium 6063-T6**: T6; the softer T5 temper is 145 / 186 MPa.
- **Aluminium 1050A-H14**: minimum strengths of half-hard (H14) sheet; its minimum elongation is 2 to 6 % by thickness.
- **Cast aluminium A356-T6 (AlSi7Mg0.3)**: minimum strengths of sand castings; chill (permanent mould) castings reach 210 / 290 MPa.
- **Aluminium AlSi10Mg (laser powder bed)**: stress-relieved (2 h at 300 C), in the plane of the layers; along the build direction the modulus is about 60 GPa. As built it is stronger and less ductile. Values depend on the machine and its settings.

#### Steel

Structural, carbon, alloy and spring steels.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Structural steel S235 | 7850 | 210 | 0.3 | 235 | 360 |  | 26 |  | 12 | 53 | 440 | EN3 | S235, S235JR, S235J0, S235J2, St37 |
| Structural steel S275 | 7850 | 210 | 0.3 | 275 | 410 |  | 23 |  | 12 | 53 | 440 | EN3 | S275, S275JR, S275J0, S275J2, St44 |
| Structural steel S355 | 7850 | 210 | 0.3 | 355 | 470 |  | 22 |  | 12 | 53 | 440 | EN3 | S355, S355JR, S355J0, S355J2, S355J2+N |
| High-strength steel S690QL | 7850 | 210 | 0.3 | 690 | 770 |  | 14 |  | 12 | 53 | 440 | EN10025-6, EN3 | S690, S690Q, S690QL, S690QL1, 1.8928 |
| Structural steel ASTM A36 | 7850 | 200 | 0.3 | 250 | 400 |  | 20 |  | 11.7 | 51.9 | 486 | ASTM, AISC | A36, ASTM A36, A 36, SS400 |
| Structural steel ASTM A572 Grade 50 | 7850 | 200 | 0.3 | 345 | 450 |  | 18 |  | 11.7 | 51.9 | 486 | ASTM, AISC | A572, A572-50, A572 Gr 50, A572 Grade 50, A992 |
| Cold-rolled steel DC01 | 7850 | 210 | 0.3 | 140 | 270 |  | 28 |  | 12 | 53 | 440 | EN10130, EN3 | DC01, 1.0330, St12, St 12, CR4 |
| Carbon steel 1018 / C15 | 7870 | 205 | 0.29 | 370 | 440 |  | 15 |  | 11.5 | 51.9 | 486 | ASM | 1018, AISI 1018, SAE 1018, C15, C15E |
| Carbon steel C45 / 1045 (normalised) | 7850 | 205 | 0.29 | 340 | 620 |  | 14 |  | 11.5 | 51.9 | 486 | EN10083, ASM, AZOM | C45, C45E, C45R, Ck45, 1045 |
| Free-cutting steel 11SMn30 / 1215 (cold drawn) | 7850 | 210 | 0.3 | 375 | 460 |  | 8 |  | 12 | 51.9 | 472 | EN10277, ASM | 11SMn30, 11SMnPb30, 9SMn28, 1.0715, 1.0718 |
| Alloy steel 4130 / 25CrMo4 (normalised) | 7850 | 205 | 0.29 | 435 | 670 |  | 25.5 |  | 11.2 | 42.7 | 477 | ASM | 4130, AISI 4130, SAE 4130, 25CrMo4, 1.7218 |
| Alloy steel 42CrMo4 / 4140 (quenched and tempered) | 7850 | 210 | 0.3 | 750 | 1000 |  | 11 |  | 12.2 | 42.6 | 473 | EN10083, ASM | 4140, AISI 4140, SAE 4140, 42CrMo4, 42CrMoS4 |
| Alloy steel 34CrNiMo6 / 4340 (quenched and tempered) | 7850 | 205 | 0.29 | 900 | 1100 |  | 10 |  | 12.3 | 44.5 | 475 | EN10083, ASM | 4340, AISI 4340, SAE 4340, 34CrNiMo6, 1.6582 |
| Spring steel 51CrV4 (quenched and tempered) | 7850 | 206 | 0.3 | 1200 | 1350 |  | 6 |  | 12 | 46 | 460 | EN10089 | 51CrV4, 50CrV4, 1.8159, 6150, AISI 6150 |

- **High-strength steel S690QL**: minimum strengths of quenched and tempered plate up to 50 mm.
- **Cold-rolled steel DC01**: a forming grade: the standard gives a highest yield strength (280 MPa) and allows 140 MPa to be taken as the lowest for design.
- **Carbon steel 1018 / C15**: yield strength for cold-drawn bar; hot-rolled is about 220 MPa.
- **Carbon steel C45 / 1045 (normalised)**: normalised, up to 16 mm; quenched and tempered it reaches 490 MPa yield and 700 MPa tensile strength.
- **Free-cutting steel 11SMn30 / 1215 (cold drawn)**: cold-drawn bar of 16 to 40 mm; thinner bar is stronger.
- **Alloy steel 4130 / 25CrMo4 (normalised)**: normalised at 870 C, as in welded tube frames.
- **Alloy steel 42CrMo4 / 4140 (quenched and tempered)**: quenched and tempered, 16 to 40 mm; 900 / 1100 MPa up to 16 mm, 650 / 900 MPa at 40 to 100 mm.
- **Alloy steel 34CrNiMo6 / 4340 (quenched and tempered)**: quenched and tempered, 16 to 40 mm; 1000 / 1200 MPa up to 16 mm, 800 / 1000 MPa at 40 to 100 mm.
- **Spring steel 51CrV4 (quenched and tempered)**: quenched and tempered to spring hardness.

#### Stainless steel

Austenitic, ferritic, martensitic, precipitation-hardening and duplex stainless steels.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Stainless steel 304 | 8000 | 193 | 0.29 | 215 | 505 |  | 40 |  | 17.2 | 16.2 | 500 | SS, ASM | 304, 304L, AISI 304, 1.4301, 1.4307 |
| Stainless steel 316 | 8000 | 193 | 0.3 | 205 | 515 |  | 40 |  | 15.9 | 16.3 | 500 | SS | 316, 316L, AISI 316, 1.4401, 1.4404 |
| Stainless steel 303 | 8000 | 193 | 0.29 | 240 | 620 |  | 50 |  | 17.3 | 16.2 | 500 | SS, ASM | 303, AISI 303, 1.4305, X8CrNiS18-9, X10CrNiS18-9 |
| Stainless steel 430 | 7750 | 200 | 0.29 | 205 | 450 |  | 22 |  | 10.4 | 23.9 | 460 | SS | 430, AISI 430, 1.4016, X6Cr17, ferritic stainless |
| Stainless steel 420 (quenched and tempered) | 7700 | 215 | 0.3 | 600 | 800 |  | 12 |  | 10.5 | 30 | 460 | EN10088 | 420, AISI 420, 1.4021, X20Cr13, 420 QT800 |
| Stainless steel 17-4PH (H1025) | 7800 | 197 | 0.27 | 1000 | 1070 |  | 12 |  | 11.3 | 17.9 | 460 | ASTM, AK | 17-4PH, 17-4 PH, 17-4, 174PH, AISI 630 |
| Duplex stainless steel 2205 | 7800 | 200 | 0.3 | 450 | 655 |  | 25 |  | 13 | 15 | 500 | ASTM, OUT | 2205, duplex, duplex 2205, duplex stainless, 1.4462 |

- **Stainless steel 304**: yield strength for annealed plate; the elongation is the plate standard's minimum, typical annealed material reaches 55 %.
- **Stainless steel 316**: yield strength for annealed plate.
- **Stainless steel 303**: annealed bar.
- **Stainless steel 430**: annealed plate, ASTM A240 minimum strengths.
- **Stainless steel 420 (quenched and tempered)**: quenched and tempered to QT800 (800 to 950 MPa); annealed it is much softer.
- **Stainless steel 17-4PH (H1025)**: aged at 550 C (H1025), minimum strengths; H900 is 1170 / 1310 MPa, H1150 725 / 930 MPa.
- **Duplex stainless steel 2205**: annealed plate, ASTM A240 minimum strengths.

#### Cast iron

Grey and ductile cast irons.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Grey cast iron EN-GJL-250 | 7200 | 110 | 0.26 |  | 250 | 840 | 0.5 |  | 11.7 | 48.5 | 460 | CI | EN-GJL-250, GJL-250, GG25, GG-25, FC250 |
| Grey cast iron EN-GJL-200 | 7150 | 100 | 0.26 |  | 200 | 720 | 0.5 |  | 11.7 | 50 | 460 | CI | EN-GJL-200, GJL-200, GG20, GG-20, FC200 |
| Grey cast iron EN-GJL-300 | 7250 | 123 | 0.26 |  | 300 | 960 | 0.5 |  | 11.7 | 47.5 | 460 | CI | EN-GJL-300, GJL-300, GG30, GG-30, FC300 |
| Ductile cast iron EN-GJS-400-15 | 7100 | 169 | 0.275 | 250 | 400 |  | 15 | 195 (limit) | 12.5 | 36.2 | 515 | DI | EN-GJS-400-15, GJS-400-15, GJS-400, GGG40, GGG-40 |
| Ductile cast iron EN-GJS-500-7 | 7100 | 169 | 0.275 | 320 | 500 |  | 7 | 224 (limit) | 12.5 | 35.2 | 515 | DI | EN-GJS-500-7, GJS-500-7, GJS-500, GGG50, GGG-50 |
| Ductile cast iron EN-GJS-600-3 | 7200 | 174 | 0.275 | 370 | 600 |  | 3 | 248 (limit) | 12.5 | 32.5 | 515 | DI | EN-GJS-600-3, GJS-600-3, GJS-600, GGG60, GGG-60 |

- **Grey cast iron EN-GJL-250**: brittle, no yield point.
- **Grey cast iron EN-GJL-200**: brittle, no yield point.
- **Grey cast iron EN-GJL-300**: brittle, no yield point.

#### Copper alloy

Copper, brasses and bronzes.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Brass C36000 (free-cutting) | 8500 | 97 | 0.31 | 310 | 385 |  | 25 |  | 20.5 | 115 | 380 | CDA | C36000, CuZn36Pb3, CW603N, CuZn39Pb3, CW614N |
| Copper C11000 (Cu-ETP) | 8890 | 115 | 0.33 | 69 | 220 |  | 50 |  | 17 | 388 | 385 | CDA, ASM | C11000, Cu-ETP, CW004A, ETP copper, C101 |
| Brass CuZn30 / C26000 (half-hard) | 8530 | 110 | 0.375 | 360 | 425 |  | 25 |  | 19.9 | 120 | 375 | CDA, AZOM | C26000, CuZn30, CW505L, CZ106, cartridge brass |
| Phosphor bronze CuSn5 / C51000 (half-hard) | 8860 | 110 | 0.34 | 372 | 455 |  | 24 |  | 17.8 | 69.2 | 377 | CDA | C51000, CuSn5, CW451K, PB102, phosphor bronze |
| Bearing bronze C93200 (SAE 660) | 8930 | 100 | 0.35 | 138 | 241 |  | 10 | 110 (1e8) | 18 | 58.2 | 376 | CDA | C93200, SAE 660, 660 bronze, CuSn7Zn4Pb7, CC493K |
| Aluminium bronze C95400 | 7450 | 107 | 0.316 | 241 | 586 |  | 18 |  | 16.2 | 58.7 | 419 | CDA | C95400, CuAl10Fe3, 954 bronze, aluminium bronze, aluminum bronze |
| Beryllium copper C17200 (age-hardened) | 8250 | 131 | 0.3 | 965 | 1140 |  | 3 |  | 17.5 | 107 | 420 | MATERION, CDA | C17200, CuBe2, CW101C, beryllium copper, copper beryllium |

- **Brass C36000 (free-cutting)**: yield strength for half-hard rod.
- **Copper C11000 (Cu-ETP)**: yield strength for annealed copper.
- **Brass CuZn30 / C26000 (half-hard)**: half-hard (H02) sheet; annealed it yields at about 110 MPa.
- **Phosphor bronze CuSn5 / C51000 (half-hard)**: half-hard (H02) strip; spring tempers are much stronger.
- **Bearing bronze C93200 (SAE 660)**: continuously cast bar, ASTM B505 minimum strengths; sand castings yield at about 125 MPa.
- **Aluminium bronze C95400**: as cast.
- **Beryllium copper C17200 (age-hardened)**: solution-treated and aged strip (temper AT / TF00), the lowest strengths of the temper's range; typical strip is about 1070 MPa yield and 1200 MPa tensile strength.

#### Titanium

Titanium and its alloys.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Titanium Ti-6Al-4V (Grade 5) | 4430 | 113.8 | 0.342 | 880 | 950 |  | 14 | 510 (1e7) | 8.6 | 6.7 | 526 | ASM | Ti-6Al-4V, Ti6Al4V, Ti64, Grade 5, Gr5 |
| Titanium Grade 2 (commercially pure) | 4510 | 105 | 0.37 | 275 | 345 |  | 20 |  | 8.6 | 16.4 | 523 | ASM, ASTM | Grade 2, Gr2, Ti Grade 2, CP titanium, commercially pure titanium |

- **Titanium Grade 2 (commercially pure)**: annealed, ASTM B265 minimum strengths.

#### Nickel alloy

Nickel superalloys and invar.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Inconel 718 (aged) | 8190 | 200 | 0.29 | 1034 | 1276 |  | 12 |  | 13 | 11.4 | 435 | SM | Inconel 718, IN718, Alloy 718, 718, 2.4668 |
| Inconel 625 (annealed) | 8440 | 207.5 | 0.278 | 414 | 827 |  | 30 |  | 12.8 | 9.8 | 410 | SM, ASTM | Inconel 625, IN625, Alloy 625, 625, 2.4856 |
| Invar 36 | 8050 | 141 | 0.29 | 276 | 448 |  | 35 |  | 1.3 | 10.5 | 515 | CAR | Invar, Invar 36, FeNi36, 1.3912, Alloy 36 |

- **Inconel 718 (aged)**: solution-treated and aged bar, AMS 5663 minimum strengths.
- **Inconel 625 (annealed)**: annealed bar, ASTM B446 minimum strengths.
- **Invar 36**: annealed; the low expansion holds up to about 100 C.

#### Magnesium

Magnesium alloys.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Magnesium AZ31B-H24 | 1770 | 45 | 0.35 | 220 | 290 |  | 15 |  | 26 | 96 | 1000 | ASM | AZ31B, AZ31, AZ31B-H24, MgAl3Zn1, 3.5312 |
| Magnesium AZ91D (die cast) | 1810 | 45 | 0.35 | 160 | 230 |  | 3 | 70 (5e8) | 25 | 72 | 1050 | NADCA | AZ91D, AZ91, MgAl9Zn1, EN MC21120, 3.5912 |

- **Magnesium AZ31B-H24**: half-hard (H24) sheet and plate.

#### Zinc

Zinc die-casting alloys.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Zinc die-casting alloy Zamak 3 | 6600 | 85.5 | 0.3 | 221 | 283 |  | 10 | 47.6 (5e8) | 27.4 | 113 | 419 | NADCA | Zamak 3, Zamak3, ZP3, ZnAl4, ZL0400 |
| Zinc die-casting alloy Zamak 5 | 6700 | 85.5 | 0.3 | 228 | 328 |  | 7 | 56.5 (5e8) | 27.4 | 109 | 419 | NADCA | Zamak 5, Zamak5, ZP5, ZnAl4Cu1, ZL0410 |

#### Metal

Other metals: lead, tungsten heavy alloy.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Lead | 11340 | 16 | 0.44 |  |  |  |  |  | 29 | 35 | 129 | PB | lead, Pb, pure lead, chemical lead, sheet lead |
| Tungsten heavy alloy (90 % W) | 17000 | 310 |  | 517 | 758 |  | 5 |  | 4.8 | 75 |  | ASTM, WHA | tungsten heavy alloy, heavy metal, WNiFe, W-Ni-Fe, Densimet |

- **Lead**: creeps under a steady load at room temperature, so it has no strength to design with.
- **Tungsten heavy alloy (90 % W)**: ASTM B777 class 1 minimum strengths, and the stiffness and thermal values of the nickel-iron grade; pure tungsten is 19300 kg/m^3 and brittle.

#### Magnet

Permanent magnets.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Neodymium magnet NdFeB (sintered) | 7500 | 160 | 0.24 |  | 80 | 780 |  |  |  | 9 | 500 | MAG | NdFeB, neodymium, neodymium magnet, Nd2Fe14B, N35 |

- **Neodymium magnet NdFeB (sintered)**: brittle, no yield point, and it chips: makers advise against loading a magnet as a structural part; thermal expansion differs along and across the magnetisation.

#### Plastic

Thermoplastics: printing filaments, engineering plastics and stock shapes.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| ABS | 1040 | 2.3 | 0.35 | 40 | 40 |  | 10 |  | 90 | 0.17 | 1400 | POLY | ABS, acrylonitrile butadiene styrene |
| PLA | 1240 | 3.6 | 0.36 | 60 | 60 |  | 6 |  | 68 | 0.13 | 1800 | POLY | PLA, polylactic acid, polylactide |
| PETG | 1270 | 2 |  | 50 | 50 |  | 100 |  | 51 | 0.21 | 1300 | POLY | PETG, PET-G, polyethylene terephthalate glycol |
| ASA | 1070 | 2.3 |  | 51 | 51 |  | 8 |  | 95 | 0.17 | 1300 | POLY | ASA, acrylonitrile styrene acrylate |
| Nylon PA12 | 1010 | 1.5 | 0.4 | 45 | 48 |  | 50 |  | 150 | 0.23 | 1800 | POLY | PA12, PA 12, nylon 12, polyamide 12 |
| Polycarbonate (PC) | 1200 | 2.4 | 0.37 | 65 | 65 |  | 110 |  | 65 | 0.2 | 1170 | POLY | PC, polycarbonate, Makrolon, Lexan |
| Acetal POM-C (copolymer) | 1410 | 2.8 | 0.35 | 65 | 65 |  | 30 |  | 110 | 0.31 | 1470 | POLY | POM, POM-C, acetal copolymer, polyoxymethylene, Hostaform |
| PEEK | 1300 | 3.7 | 0.4 | 100 | 100 |  | 45 |  | 45 | 0.29 | 2160 | POLY | PEEK, polyether ether ketone, polyetheretherketone, Victrex 450G |
| Nylon PA12 (laser-sintered) | 930 | 1.65 |  |  | 48 |  | 18 |  |  |  | 2350 | EOS | PA12 SLS, SLS PA12, SLS nylon, PA 2200, PA2200 |
| Nylon PA6 | 1130 | 1.2 |  | 45 | 45 |  | 50 |  | 102 | 0.33 | 1700 | POLY | PA6, PA 6, nylon 6, polyamide 6, Ertalon 6 |
| Nylon PA66 | 1130 | 1.1 | 0.39 | 50 | 50 |  | 50 |  | 98 | 0.33 | 1700 | POLY | PA66, PA 66, PA6.6, nylon 66, nylon 6/6 |
| Nylon PA66-GF30 (30 % glass fibre) | 1360 | 7.2 |  |  | 130 |  | 5 |  | 30 | 0.35 | 1500 | POLY | PA66-GF30, PA66 GF30, PA 66 GF 30, nylon 66 GF30, glass filled nylon |
| Acetal POM-H (Delrin) | 1420 | 3.1 | 0.37 | 70 | 70 |  | 40 |  | 110 | 0.31 | 1470 | POLY | POM-H, acetal homopolymer, Delrin, Delrin 500, Delrin 150 |
| PEI (Ultem 1000) | 1270 | 3.2 | 0.36 | 105 | 105 |  | 60 |  | 55 | 0.22 | 1200 | POLY | PEI, polyetherimide, Ultem, Ultem 1000, Ultem 1010 |
| Polypropylene (PP-H) | 910 | 1.5 |  | 32 | 32 |  | 50 |  | 160 | 0.2 | 1700 | STOCK | PP, PP-H, polypropylene, polypropene |
| Polyethylene HDPE (PE-HD) | 950 | 1 |  | 25 | 25 |  | 50 |  | 180 | 0.4 | 1900 | STOCK | HDPE, PE-HD, PE300, PE 300, high density polyethylene |
| Polyethylene UHMW-PE (PE1000) | 930 | 0.75 |  | 19 | 19 |  | 50 |  | 200 | 0.4 | 1900 | STOCK | UHMW, UHMW-PE, UHMWPE, PE-UHMW, PE1000 |
| PVC-U (rigid PVC) | 1440 | 3 | 0.38 | 55 | 55 |  | 20 |  | 75 | 0.16 | 880 | STOCK | PVC, PVC-U, uPVC, rigid PVC, polyvinyl chloride |
| Acrylic PMMA (cast) | 1190 | 3.3 | 0.37 |  | 80 | 110 | 5.5 |  | 70 | 0.19 | 1470 | POLY | PMMA, acrylic, acrylic glass, Plexiglas, Plexiglass |
| PTFE | 2160 | 0.55 | 0.46 | 10 | 25 |  | 250 |  | 130 | 0.25 | 1000 | STOCK | PTFE, Teflon, polytetrafluoroethylene |
| PET (PET-P) | 1390 | 3.5 |  | 90 | 90 |  | 15 |  | 60 | 0.29 | 1200 | STOCK | PET, PET-P, PETP, Ertalyte, polyethylene terephthalate |

- **ABS**: a typical general-purpose grade; injection-moulding grades reach 45 MPa; solid material; 3D-printed parts with infill weigh less.
- **PLA**: solid material; 3D-printed parts with infill weigh less.
- **PETG**: solid material; 3D-printed parts with infill weigh less.
- **ASA**: solid material; 3D-printed parts with infill weigh less.
- **Nylon PA12**: moulded PA12; SLS-printed PA12 is about 930 kg/m^3 (EOS PA 2200), and printed parts with infill weigh less.
- **Polycarbonate (PC)**: solid material; 3D-printed parts with infill weigh less.
- **Acetal POM-C (copolymer)**: solid material; 3D-printed parts with infill weigh less.
- **PEEK**: solid material; 3D-printed parts with infill weigh less.
- **Nylon PA12 (laser-sintered)**: in the plane of the layers; across them the strength is 42 MPa and the elongation 4 %.
- **Nylon PA6**: conditioned at 23 C and 50 % relative humidity, as a part is in service; dry as moulded it is stiffer and stronger (E 3.5 GPa, yield 90 MPa); solid material; 3D-printed parts with infill weigh less.
- **Nylon PA66**: conditioned at 23 C and 50 % relative humidity, as a part is in service; dry as moulded it is stiffer and stronger (E 3.0 GPa, yield 85 MPa).
- **Nylon PA66-GF30 (30 % glass fibre)**: conditioned at 23 C and 50 % relative humidity, as a part is in service; dry as moulded it is stiffer and stronger (E 10 GPa, strength 190 MPa); breaks without yielding, and is stiffer and stronger along the fibres (the flow of the melt) than across them.
- **PEI (Ultem 1000)**: solid material; 3D-printed parts with infill weigh less.
- **Acrylic PMMA (cast)**: brittle: breaks without yielding; extruded sheet is about 10 % weaker.
- **PTFE**: creeps (cold flow) under a steady load, and has no sharp yield point: the yield strength is approximate, and published moduli run from 0.45 to 0.7 GPa.

#### Elastomer

Rubbers and flexible polyurethane.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Nitrile rubber NBR (70 Shore A) | 1230 | 0.0055 | 0.49 |  | 14 |  | 250 |  | 112 | 0.25 |  | RUB | NBR, NBR 70, nitrile, nitrile rubber, Buna-N |
| EPDM rubber (70 Shore A) | 1130 | 0.0055 | 0.49 |  | 10 |  | 250 |  | 160 | 0.25 |  | RUB | EPDM, EPDM 70, EPDM rubber, ethylene propylene rubber |
| Silicone rubber VMQ (60 Shore A) | 1150 | 0.0036 | 0.49 |  | 7 |  | 300 |  | 180 | 0.2 |  | RUB | silicone, silicone rubber, VMQ, VMQ 60, silicone 60 |
| Fluoroelastomer FKM (75 Shore A) | 1850 | 0.007 | 0.49 |  | 10 |  | 150 |  | 162 | 0.2 |  | RUB | FKM, FPM, FKM 75, Viton, fluoroelastomer |
| Natural rubber NR (60 Shore A) | 1100 | 0.0036 | 0.49 |  | 20 |  | 500 |  | 220 | 0.15 |  | RUB | natural rubber, latex rubber, gum rubber, caoutchouc |
| TPU (95 Shore A) | 1220 | 0.026 |  |  | 39 |  | 580 |  |  |  |  | TPU | TPU, TPU 95A, TPU95A, thermoplastic polyurethane, flexible filament |

- **Nitrile rubber NBR (70 Shore A)**: Young's modulus is the small-strain value for this hardness; rubber is strongly nonlinear and nearly incompressible, and its properties depend on the compound.
- **EPDM rubber (70 Shore A)**: Young's modulus is the small-strain value for this hardness; rubber is strongly nonlinear and nearly incompressible, and its properties depend on the compound.
- **Silicone rubber VMQ (60 Shore A)**: Young's modulus is the small-strain value for this hardness; rubber is strongly nonlinear and nearly incompressible, and its properties depend on the compound.
- **Fluoroelastomer FKM (75 Shore A)**: Young's modulus is the small-strain value for this hardness; rubber is strongly nonlinear and nearly incompressible, and its properties depend on the compound.
- **Natural rubber NR (60 Shore A)**: Young's modulus is the small-strain value for this hardness; rubber is strongly nonlinear and nearly incompressible, and its properties depend on the compound.
- **TPU (95 Shore A)**: a flexible printing filament: the modulus is the maker's value by ASTM D638 (its newer data sheet gives 67 MPa by another test), and the material is strongly nonlinear; solid material; 3D-printed parts with infill weigh less.

#### Composite

Fibre-reinforced laminates.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Glass-epoxy laminate G-10 / FR-4 | 1850 | 24 | 0.14 |  | 310 |  |  |  | 13 | 0.3 |  | COMP | G10, G-10, FR4, FR-4, G10/FR4 |
| Carbon fibre laminate (quasi-isotropic) | 1550 | 50 | 0.3 |  |  |  |  |  | 2.5 |  |  | CFRP | CFRP, carbon fibre, carbon fiber, carbon fibre laminate, carbon fibre composite |

- **Glass-epoxy laminate G-10 / FR-4**: in the plane of the sheet, along the warp (across it the modulus is 21 GPa); across the thickness it is far weaker and softer and expands five times as much. The conductivity is the one through the thickness; in the plane it is about 0.9 W/(m K).
- **Carbon fibre laminate (quasi-isotropic)**: in the plane of a balanced 0/+-45/90 standard-modulus carbon-epoxy laminate: the stiffness is an estimate by laminate theory from woven 0/90 fabric data (70 GPa along the fibres, 5 GPa in shear). No strength is given: it depends on the fibre, the layup, the fibre content and every hole and notch, and a laminate is far weaker across the thickness and between the plies.

#### Ceramic

Glass and technical ceramics.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Glass (soda-lime, float) | 2500 | 70 | 0.2 |  | 45 |  |  |  | 9 | 1 | 720 | GLASS | soda-lime glass, soda lime glass, float glass, window glass, annealed glass |
| Glass (borosilicate 3.3) | 2230 | 64 | 0.2 |  | 25 |  |  |  | 3.3 | 1.2 | 830 | GLASS | borosilicate, borosilicate glass, Borofloat, Borofloat 33, Duran |
| Alumina ceramic (99.5 % Al2O3) | 3900 | 370 | 0.22 |  | 262 | 2600 |  |  | 8.2 | 30 | 880 | CER | alumina, Al2O3, aluminium oxide, aluminum oxide, alumina 99.5 |

- **Glass (soda-lime, float)**: brittle: the strength is the characteristic bending strength of annealed float glass, and it falls with the load's duration and with edge and surface damage.
- **Glass (borosilicate 3.3)**: brittle: the strength is the maker's bending strength for design, and it falls with the load's duration and with surface damage.
- **Alumina ceramic (99.5 % Al2O3)**: brittle: strengths scatter widely and fall with the stressed volume.

#### Concrete

Concrete.

| Material | Density kg/m³ | E GPa | ν | Yield MPa | Tensile MPa | Compr. MPa | A % | Fatigue MPa (cycles) | α µm/(m·K) | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Concrete C30/37 | 2400 | 33 | 0.2 |  | 2.9 | 30 |  |  | 10 | 2 | 1000 | EC2 | C30/37, C30, plain concrete, normal concrete |

- **Concrete C30/37**: unreinforced: the characteristic cylinder strength in compression and the mean strength in tension; concrete cracks in tension, which is why it is reinforced; plain concrete; reinforced concrete is taken as 2500 kg/m^3.

#### Wood

Solid wood and wood-based boards.

| Material | Density kg/m³ | E GPa | ν | Bending MPa | Compr. MPa | k W/(m·K) | c J/(kg·K) | Source | Also matches |
|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| Oak (white) | 755 | 12.3 | 0.369 | 105 | 51.3 | 0.19 | 1700 | WOOD | white oak, Quercus alba |
| Pine (Scots) | 550 | 10.1 |  | 83.3 | 41.5 |  | 1700 | WOOD | Scots pine, Scotch pine, European redwood, Pinus sylvestris |
| MDF | 750 |  |  |  |  |  |  | MDF | MDF, medium density fibreboard, medium-density fibreboard |
| Beech (European) | 710 | 14.3 |  | 110 | 57 |  | 1700 | WOOD | European beech, Fagus sylvatica |
| Maple (hard) | 705 | 12.6 | 0.424 | 109 | 54 | 0.18 | 1700 | WOOD | hard maple, sugar maple, rock maple, Acer saccharum |
| Ash (white) | 675 | 12 | 0.371 | 103 | 51.1 | 0.17 | 1700 | WOOD | white ash, American ash, Fraxinus americana |
| Walnut (black) | 610 | 11.6 | 0.495 | 101 | 52.3 | 0.15 | 1700 | WOOD | black walnut, American walnut, Juglans nigra |
| Spruce (Norway) | 405 | 9.7 |  | 63 | 35.5 |  | 1700 | WOOD | Norway spruce, European spruce, whitewood, Picea abies |
| Douglas fir | 510 | 13.4 | 0.292 | 85 | 49.9 | 0.14 | 1700 | WOOD | Douglas fir, Douglas-fir, Oregon pine, Pseudotsuga menziesii |
| Balsa | 160 | 3.4 | 0.229 | 21.6 | 14.9 |  | 1700 | WOOD | balsa, balsa wood, Ochroma pyramidale |
| Birch plywood | 680 | 10 |  | 40 |  |  |  | PLY | birch plywood, Baltic birch, Baltic birch plywood, Finnish birch plywood, birch ply |

- **Oak (white)**: E and Poisson's ratio along the grain; natural material at 12 % moisture, density varies about 10 %; red and European oak are lighter, about 700 kg/m^3.
- **Pine (Scots)**: E along the grain; natural material at 12 % moisture, density varies about 10 %.
- **MDF**: density varies by product, typically 700-800 kg/m^3.
- **Beech (European)**: E, Poisson's ratio and strengths along the grain; wood is far weaker and softer across it; natural material at 12 % moisture, density varies about 10 %.
- **Maple (hard)**: E, Poisson's ratio and strengths along the grain; wood is far weaker and softer across it; natural material at 12 % moisture, density varies about 10 %.
- **Ash (white)**: E, Poisson's ratio and strengths along the grain; wood is far weaker and softer across it; natural material at 12 % moisture, density varies about 10 %.
- **Walnut (black)**: E, Poisson's ratio and strengths along the grain; wood is far weaker and softer across it; natural material at 12 % moisture, density varies about 10 %.
- **Spruce (Norway)**: E, Poisson's ratio and strengths along the grain; wood is far weaker and softer across it; natural material at 12 % moisture, density varies about 10 %.
- **Douglas fir**: E, Poisson's ratio and strengths along the grain; wood is far weaker and softer across it; natural material at 12 % moisture, density varies about 10 %.
- **Balsa**: E, Poisson's ratio and strengths along the grain; wood is far weaker and softer across it; balsa is sold by density, from about 100 to 250 kg/m^3, and its stiffness and strength follow it.
- **Birch plywood**: mean bending stiffness and characteristic bending strength along the face grain of 18 mm board; across it the strength is about 15 % and the stiffness about 25 % lower, and thin boards differ more; mean density at 12 % moisture; softwood plywood is about 450 to 550 kg/m^3.

#### Sources

| Source | What |
|---|---|
| ASM | ASM Aerospace Specification Metals / MatWeb data sheets (asm.matweb.com, matweb.com); ASM Handbook volumes 1 and 2 |
| ALU | Aalco aluminium alloy data sheets (aalco.co.uk) |
| EN485 | EN 485-2 (aluminium sheet and plate, minimum properties) |
| EN755 | EN 755-2 (aluminium extrusions, minimum properties) |
| EN1706 | EN 1706 (aluminium castings, minimum properties of separately cast test bars; editions up to 2010) |
| NADCA | NADCA Product Specification Standards for Die Castings (typical properties of die-cast alloys), also as die casters publish them (Dynacast, Chicago White Metal) |
| EOS | EOS material data sheets (EOS Aluminium AlSi10Mg, the edition with the stress relief of 2 h at 300 C; PA 2200) |
| PLATE | Alcoa MIC-6 cast aluminium plate data, as distributors' data sheets give it |
| EN3 | EN 1993-1-1 section 3.2.6 (steel: E = 210 GPa, nu = 0.3, alpha = 12e-6/K, 7850 kg/m^3), EN 1993-1-2 section 3.4 (conductivity and specific heat at 20 C) and EN 10025-2 (yield and tensile strength, t <= 16 mm) |
| EN10025-6 | EN 10025-6 (quenched and tempered structural steel plate) |
| ASTM | ASTM product standards (minimum properties): A36, A572 (structural steel), A240 (stainless plate), A564 (17-4PH), B265 (titanium), B446 (alloy 625), B777 (tungsten heavy alloy) |
| AISC | ANSI/AISC 360 (steel: E = 200 GPa, G = 77.2 GPa, alpha = 11.7e-6/K) |
| EN10083 | EN 10083-2 and -3 / EN ISO 683-1 and -2 (steels for quenching and tempering) |
| EN10277 | EN 10277 (bright steel products: free-cutting steels, cold drawn) |
| EN10130 | EN 10130 (cold-rolled low-carbon steel flat products for cold forming) |
| EN10089 | EN 10089 (hot-rolled steels for quenched and tempered springs) |
| SS | AZoM stainless steel data sheets (azom.com), ASTM A240 (annealed plate) |
| EN10088 | EN 10088-1 (physical properties of stainless steels) and EN 10088-3 (bars) |
| AK | AK Steel / Cleveland-Cliffs 17-4 PH product data bulletin |
| OUT | Outokumpu duplex stainless steel data sheets (Forta DX 2205) |
| CI | EN 1561 (grey cast iron) with its informative annex: modulus, compressive strength, expansion and specific heat for 20 to 200 C, conductivity at 100 C |
| DI | EN 1563 (spheroidal graphite cast iron) with its informative annexes: fatigue limit in rotating bending, expansion for 20 to 400 C, conductivity at 300 C, specific heat for 20 to 500 C |
| CDA | Copper Development Association alloy data (alloys.copper.org) |
| MATERION | Materion Alloy 25 (C17200) strip data; ASTM B194 |
| AZOM | AZoM alloy data sheets (azom.com) |
| SM | Special Metals data sheets (INCONEL alloy 718, INCONEL alloy 625); AMS 5663 |
| CAR | Carpenter Technology data sheet (Invar 36); Poisson's ratio from Matmatch |
| WHA | Tungsten heavy alloy makers' data for 90W-7Ni-3Fe (Torrey Hills Technologies, Mi-Tech Tungsten Metals) |
| PB | ASM Handbook volume 2 (pure lead) |
| MAG | Sintered NdFeB magnet data (Eclipse Magnetics, K&J Magnetics, Arnold Magnetic Technologies) |
| POLY | Manufacturers' data sheets: NatureWorks Ingeo 4043D (PLA), Eastman Eastar 6763 (PETG), INEOS Styrolution Terluran GP-22 (ABS) and Luran S 757G and 778T (ASA), Prusament ASA, Evonik Vestamid L (PA12), BASF Ultramid B3S (PA6), A3K (PA66) and A3WG6 (PA66-GF30), Covestro Makrolon 2405 (PC), Celanese Hostaform C 9021 (POM-C), DuPont Delrin 500P (POM-H), Victrex PEEK 450G, SABIC Ultem 1000 (PEI), Roehm Plexiglas GS (PMMA); conductivity and specific heat, where the maker gives none, from stock-shape makers' sheets (Ensinger, Mitsubishi Chemical Advanced Materials) and MakeItFrom.com |
| STOCK | Stock-shape data sheets: Roechling (Polystone P and G, Trovidur, Fibracon PTFE), Simona, Mitsubishi Chemical Advanced Materials (TIVAR 1000, Ertalyte), Ensinger (TECAFLON PTFE); the DuPont Teflon PTFE properties handbook |
| RUB | Parker O-Ring Handbook (ORD 5700) and compound data sheets; Young's modulus from the Shore A hardness (Gent, 1958) |
| TPU | Ultimaker TPU 95A technical data sheet (version 3, ASTM D638) |
| COMP | NEMA LI 1 (grade G-10 / FR-4 glass-epoxy laminate) and laminate makers' and stockists' data (Accurate Plastics Acculam, Boedeker Plastics, Isola) |
| CFRP | ACP Composites, Mechanical Properties of Carbon Fiber Composite Materials (standard-modulus fabric, 50 % fibre volume); Rock West Composites (density of quasi-isotropic plate) |
| GLASS | EN 572-1 (soda-lime silicate glass); SCHOTT BOROFLOAT 33 and ISO 3585 (borosilicate glass 3.3) |
| CER | CoorsTek AD-995 (99.5 % alumina) data sheet |
| EC2 | EN 1992-1-1 table 3.1 (concrete strength classes); EN ISO 10456 (thermal design values) |
| WOOD | USDA FPL Wood Handbook (FPL-GTR-190), 12 % moisture content: tables 5-3 and 5-5 (modulus of elasticity, modulus of rupture, compression parallel to the grain), table 5-2 (Poisson's ratio nu_LR), chapter 4 (conductivity across the grain, specific heat); The Wood Database (wood-database.com) average dried weight, and its data for European species |
| PLY | Handbook of Finnish Plywood and the makers' handbooks (Koskisen, UPM WISA, Metsa Wood): birch plywood |
| MDF | EN 622-5 / typical manufacturer data |
<!-- library:end -->

## How materials are stored

| FreeCAD | Where |
|---|---|
| 1.0 and newer, material in FreeCAD's library | the object's `ShapeMaterial` property, so FreeCAD's material editor and FEM see it |
| 0.21, custom densities, materials FreeCAD's library lacks | two custom properties in the *Copilot* group: `CopilotMaterial` (name) and `CopilotDensity` (kg/m³) |

A built-in material is stored as FreeCAD's library material only when FreeCAD has the same material
with the same density (6061-T6, 6082-T6 as AlMgSi1F31, 7075-T6, Ti-6Al-4V, EN-GJL-250, phosphor bronze
C51000, PLA, PC, POM-C, POM-H, depending on the FreeCAD version). FreeCAD's library uses 7800 kg/m³ for its structural and stainless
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
