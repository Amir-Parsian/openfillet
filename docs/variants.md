# Design variants

A part often comes in several sizes: a bracket for M4, M5 and M6 screws, a box in S, M and L, a spacer
from 5 to 30 mm long. The `run_variants` tool runs one parametric model through a table of such
variants. For each variant it sets the parameters, recomputes the model, checks it, measures it and, if
you ask, exports files named after the variant. Afterwards the model is back to its original values.

It builds on the parameter spreadsheet: put the dimensions that change in `set_parameters` and bind
features to them with `set_expression` first (the copilot does this when you ask for a parametric part).

## Asking for variants

- *"Make variants S, M and L with width 20, 30 and 40 mm and export a STEP file of each."*
- *"Try the wall thickness from 1.2 to 3 mm in 0.4 mm steps and tell me the mass of each."*
- *"Which of the stored variants fail?"*
- *"Add an XL variant with width 60 and run it."*
- *"Export STL files of all variants to ~/prints/brackets."*
- *"Switch the model to variant M."*

`run_variants` is in the tool group `variants`, which the model loads with `load_tools` when it needs it,
so its definition costs nothing in conversations that never use it.

## What each variant does

1. The variant's values go into the parameter cells (as if you typed them into the spreadsheet).
   Parameters the variant doesn't name keep their original values.
2. The document is recomputed.
3. **Check:** any feature that recomputes with an error, a shape that is invalid
   (`Shape.check`), a part without a solid, and a part that falls apart into several solids (a
   warning) are reported.
4. **Measure:** the overall size (bounding box), the volume and, when every part has a material
   (`set_material`), the mass.
5. **Export** (optional, only when the checks pass): one file per format, named after the variant.
6. When all variants have run, the original cell contents are put back and the model recomputed.

The result is a table: per variant its values, `size` [x, y, z] in mm, `volume_mm3`, `mass_g`, `files`,
`warnings`, `errors` and `ok`, and a `summary` such as "1 of 4 variants failed: XS". A failing variant
doesn't stop the others.

```json
{"variant": "M", "values": {"width": "30", "height": "8 mm"}, "size": [40, 30, 8],
 "volume_mm3": 9600, "mass_g": 25.9, "files": [".../variants/M.step"], "ok": true}
```

## The Variants spreadsheet

The table is stored in the document as a spreadsheet labelled **Variants**: variant names in column A,
parameter names along row 1, one variant per row. An empty cell means "keep the original value". You
can read and edit it in FreeCAD like any spreadsheet; values are stored as text, exactly as they will be
written into the parameter spreadsheet (`30`, `8 mm`, `width / 5`).

- Variants given in a request are added to the table; a name already in the table (case is ignored)
  updates the values it names and keeps its others.
- Only the variants of the request run. Without `variants` or `sweep`, the whole stored table runs
  again; `only` runs a few of them.
- `run: false` stores the variants without running them.
- `apply: "M"` leaves that variant in the model instead of restoring the original values (for example,
  to continue modelling the M size). A variant that makes the model invalid is not applied.

## Sweeps

`sweep` runs a range of one parameter: `{"parameter": "length", "start": 5, "stop": 30, "step": 5}` or
`"count": 6` instead of `step`. Each value becomes a variant named `length=5`, `length=10`, ... and is
stored in the table like any other. The value keeps the unit of the parameter's current value (a
parameter set as `20 mm` gets `15 mm`; one set as a plain number or an expression gets plain numbers).
With a step, the stop value always runs, even when the last step is shorter.

`values` lists the values instead of a range: `{"parameter": "ribs", "values": [2, 3, 5]}`. With
`parameter2` and `values2`, every combination of the two runs as a grid, each variant named
`wall=1.5, ribs=2` (at most 50 in one call).

## Tables from a file, and removing variants

`table_file` adds the variants of a CSV file (comma, semicolon or tab separated): the header names
the parameters after a first column of variant names, each row is a variant, and an empty cell
leaves that parameter as it is. A spreadsheet saved as CSV works. `remove` deletes variants from the
stored table by name (any case); on its own it runs nothing.

## Limits, the best variant and the comparison

Each variant is measured for `size`, `volume_mm3`, `area_mm2` (the surface area: paint, plating or
anodising), `center_of_volume` and, with materials, `mass_g`. The original model is measured first
(`original` in the result), and each variant has `change_percent`, its change from the original.

`limits` are what each variant must meet: `["mass_g<=50", "size_z>=10"]` (also `<`, `>`, `=`, and
`volume_mm3`, `area_mm2`, `size_x`, `size_y`). Each variant gets `within_limits` and, if not,
`limit_failures`; the result's `limits` line lists those outside. `best` picks the variant with the
lowest value of a quantity (`"mass_g"`) or the highest (`"-volume_mm3"`) among those that build and meet
the limits.

`report` writes the results to a `.csv` or `.md` file: the variants with their values, what was
measured and whether each built and met the limits.

## Goal seek

**`goal_seek`** finds the value of one parameter between `start` and `stop` that makes a quantity
(`mass_g`, `volume_mm3`, `area_mm2`, `size_x`, `size_y` or `size_z`) hit `target`, within
`tolerance` (default 0.1 % of the target): the wall thickness that makes a housing weigh 40 g, the
width that gives a plate a set area. It tries both ends, then halves the range (with a straight-line guess
every other try), up to 30 recomputes. The quantity has to pass the target between the ends: if it
doesn't, it says so and asks for a wider range. The original value is put back; keep the one found
with `set_parameters` or as a variant.

## Exports

`export` lists formats: `step` (or `stp`), `iges`, `brep`, `stl`, `obj`, `3mf`, `ply`, and `dxf` or `svg`
for a 1:1 top-view outline of the first part (for laser or waterjet cutting). The files go to `folder`,
by default `variants` next to the document (in the home folder for an unsaved document, in the project
folder in the web app), named after
the variant with characters that are not safe in file names replaced (`M6 x 20` → `M6_x_20.step`,
`width=12.5` → `width_12.5.stl`). **Files of the same name are replaced**, so re-running a variant
updates its files.

`objects` chooses which parts are checked, measured and exported; by default all visible solids, as
`export_file` does.

## Tool parameters

| Parameter | Meaning |
|---|---|
| `variants` | `[{"name": "M", "values": ["width=30", "height=8 mm"]}]`; values are `name=value` |
| `sweep` | `parameter`, `start`, `stop` and `count` or `step`, or `values`; `parameter2` and `values2` for a grid |
| `table_file` | CSV file of variants to add |
| `remove` | Variants to delete from the table |
| `limits` | What each variant must meet, e.g. `mass_g<=50` |
| `best` | Quantity to minimise (`-` in front: maximise) |
| `report` | `.csv` or `.md` file for the results |
| `only` | Run just these stored variants |
| `objects` | Parts to check, measure and export (default: visible solids) |
| `export` | Formats to write for each variant |
| `folder` | Export folder (default `variants` next to the document) |
| `apply` | Variant to leave applied |
| `run` | `false`: only store the table (default `true`) |
| `spreadsheet` | Parameter spreadsheet (default `Params`) |

## Limits

- Limits, `best` and goal seek use what `run_variants` measures (mass, volume, area, size); stress,
  stiffness, cost or printability are not part of them: run `analyze_stress`, `estimate_cost` or
  `check_printability` on the variants you shortlist.
- Goal seek varies one parameter and assumes the quantity passes the target once between `start` and
  `stop`. A quantity that jumps (a pattern count that changes with the size) may leave it at the
  closest value without reaching the tolerance; it says so.
- A grid varies two parameters; for more, write the table (`variants` or `table_file`).

- Variants change parameters of one spreadsheet, the one `set_parameters` made (or another named in
  `spreadsheet`), by alias. A property that is not driven by a parameter can't be varied: bind it to one
  with `set_expression` first.
- At most 50 variants run in one call (the stored table can be longer; use `only`). Large models take as
  long per variant as a manual recompute.
- Variants change values, not structure: a feature can't be switched on or off per variant (suppress
  it with `suppress_feature` or a separate model), and FreeCAD's own configuration tables
  (`App::PropertyEnumeration` with expression bindings) are not used.
- The check is the one `check_geometry` does, not the strict BOP check, and not the manufacturing
  checks: run `check_printability` or `check_manufacturability` on an applied variant for those.
- Faces chosen by number (`Face6`) in later features can refer to a different face when the geometry
  changes; such a variant may build the wrong shape without an error. Look at the sizes in the result,
  and at an applied variant.
- Mass is reported only when every measured part has a material.
- The run is one undo step. Exported files are not undone.
