# 2D engineering drawings

The copilot makes dimensioned drawings of your parts with FreeCAD's TechDraw workbench and exports
them as PDF, SVG or DXF. This works in the FreeCAD panel and, without a GUI, in the web app and the
CLI.

For a bare 1:1 outline to cut on a laser, waterjet or CNC router, or to import a DXF or SVG as a
sketch, see [2D drawings: DXF and SVG](dxf-svg.md) instead. This page is about drawing sheets with a
title block, views and dimensions.

Ask for what you need, for example:

- *"Make an A3 drawing of the bracket with front, top, right and iso views, overall dimensions and
  hole callouts, and export it as PDF and DXF."*
- *"Add a section through the holes, seen from the right."*
- *"Add an offset section through all three holes"*, *"an aligned section through the bore and the
  hole at 60°."*
- *"Third angle, please, and put 'S235' in the material field."*
- *"Give the bore an H7 fit, the overall length ±0.1, and add a detail of the groove at 5:1."*
- *"Drawing of the gearbox assembly with a parts list and balloons."*
- *"Datum A on the bottom face, B on the left face, position Ø0.1 Ⓜ A B on the four holes, flatness 0.05
  on the top, and Ra 1.6 on the top face."*

## What you get

- **A standard sheet**: ISO A4 to A0 or ANSI A to E (ASME Y14.1: 8.5 × 11 in to 34 × 44 in), landscape
  or portrait, with a frame and grid reference zones
  (ISO 5457: numbers 1, 2, 3 … along the top and bottom, letters A, B, C … down the sides, so a
  view or detail can be found as "C4"; `zones: false` turns them off) and a title block (ISO 7200
  layout): title, drawing number, material, drawn by, approved by, date, revision, scale, sheet
  size, units, the projection symbol, the **general tolerance** (ISO 2768-m unless you give another,
  such as ISO 2768-f) and the **surface finish** (e.g. `Ra 3.2`, drawn after the ISO 21920-1
  surface texture symbol). The copilot fills it in: the title defaults to the part's label, the
  date to today, "drawn by" to FreeCAD's author preference (Preferences → General → Document), and
  the material to the one assigned to the part with `set_material` ([materials](materials.md)), if
  any.
- **Views** of the parts you name, or of every visible solid (an [assembly](assemblies.md) is drawn
  with all its parts in place): front, top, right, left, back and bottom views in a projection group,
  plus an optional isometric view. Hidden edges are dashed. First angle (ISO) or third angle (ASME)
  projection; the default follows FreeCAD's TechDraw preference, which is first angle unless you
  changed it.
  With `exploded: true` the isometric view of an assembly is exploded, with the balloons and
  chain-line trails along the explode directions ([exploded views on drawings](assemblies.md#exploded-views-on-drawings)).
- **Centre lines** (on by default, `centerlines: false` turns them off): a centre mark on every
  hole, boss and round edge seen end-on, an axis through cylinders seen from the side, and for
  three or more equal holes evenly spaced on a circle, the pitch circle with a radial centre line
  through each hole (a bolt circle). They are thin chain lines that stop a short distance beyond
  the feature (ISO 128-2).
- **A scale that fits**: with scale `auto`, the largest ISO 5455 scale (… 2:1, 1:1, 1:2, 1:5 …,
  never above 10:1) at which every view, with room for its dimensions, fits beside the title block
  (and the parts list and notes) without overlapping. You can also ask for a fixed scale such as 1:2.
- **Dimensions** (`add_dimensions`, mode `auto`):
  - the overall length, width and height, each once, in the clearest view;
  - a callout for every group of equal holes, in a view that looks along the hole axis, for example
    `4× Ø6.6 THRU ⌴ Ø11 ↧4` (counterbore), `3× Ø3.4 THRU ⌵ Ø6.3 × 90°` (countersink) or `2× M5 ↧8`
    (tapped);
  - the hole positions, measured from the lower-left corner of that view (baseline dimensioning).

  Calling it again adds only what is missing. The copilot can add any other dimension (distance,
  horizontal, vertical, radius, diameter, angle) between view edges and vertices, optionally with
  its own text, such as `2× Ø6 H7`. When dimensions need more room, the views move apart, and with
  an `auto` scale the drawing may move down to the next smaller scale.

  The drawing follows the model. After a change (a thicker plate, a moved hole, a new value in the
  parameter spreadsheet), the next drawing tool that runs (`get_drawing_info`, `export_drawing`,
  `add_dimensions`, …) waits until the views show the changed part, and puts the dimensions that
  `add_dimensions` placed back on their landmarks: the overall sizes on the outline, each hole position
  on its hole, each callout on its group of holes, with the text the holes call for now (`THRU`
  becomes `↧6` when the plate gets thicker than the holes are deep).
- **Tolerances** (`set_tolerance`, on dimensions by name or by what they measure, e.g. `overall:X`):

  | Kind | Example input | Drawn as |
  |---|---|---|
  | symmetric | `{"kind": "symmetric", "value": 0.1}` | `80 ±0.1` |
  | deviation | `{"kind": "deviation", "upper": 0.2, "lower": -0.1}` | `40` with `+0.2` over `-0.1` |
  | limits | `{"kind": "limits", "upper": 0, "lower": -0.05}` | `50.00` over `49.95` |
  | fit | `{"kind": "fit", "fit": "H7"}` | `Ø10 H7 (+0.015/0)`; on a hole callout `4× Ø6.6 H7 THRU …` |
  | basic | `{"kind": "basic"}` | the size in a frame (theoretically exact) |

  Fit deviations come from the ISO 286 tables in `openfillet/tools/standards.py` (holes C to S and
  JS, shafts c to s and js, IT1 to IT16, sizes up to 500 mm) for the measured size, and follow the
  dimension if the model changes. Deviations are written as ISO 129-1 / ISO 14405-1 ask: same
  number of decimals, zero without a sign, lower deviation on the baseline. The tolerance is also
  put into TechDraw's own dimension properties, so FreeCAD's page shows it. Sizes without a
  tolerance follow the general tolerance in the title block.
- **Section views**: the part cut by a plane, seen from one side, with the cut face hatched and the
  cutting line, arrows and letters (A-A) on the base view.
- **Offset and aligned sections** (`add_section_view` with `points`, ISO 128-44 / ASME Y14.3): the
  cutting line's corners in model coordinates, in order.
  - *Offset (stepped)*: legs perpendicular to `normal`, joined by right-angled steps, so one view
    cuts holes that do not lie on one line, e.g. *"a section through all three holes"*. The section
    shows each leg's cut face; the steps are not drawn in it.
  - *Aligned*: three points, two legs meeting at a bend (usually a centre). The leg perpendicular to
    `normal` stays in place; the other is revolved about the bend into its plane, so a hole on a
    bolt circle at 60° shows at its true radius.
  - The base view shows the chain line with thick strokes at the ends and at each step or bend,
    arrows and letters. OpenFillet cuts the part itself and keeps the result in a hidden helper
    object (*Section A-A cut (drawing helper)*) that an ordinary TechDraw view projects; the cut is
    made again when the part changes, and the helper is removed with its view. The hatching and
    the cutting line are also kept as a TechDraw symbol, so FreeCAD's own page shows them.
- **Detail views** (`add_detail_view`): a small region of a view enlarged, e.g. *"a detail of the
  counterbore at 5:1"*. The region is a circle around a model point, a view edge or vertex (a
  circle edge centres it on the hole) or view coordinates. The base view shows the circle with its
  letter, the detail is captioned `DETAIL A (2:1)`, and its scale is a standard ratio (`auto`: at
  least twice the sheet scale) or the one you ask for.
- **Broken views** (`break_view`): a long part (shaft, extrusion, rail) drawn shortened, e.g.
  *"show the shaft shortened"*. A stretch of constant cross-section along the part's longest axis
  (or `axis`) is taken out, by default the middle of the longest such stretch, or the `ranges` you
  give in model coordinates. Every view that shows the axis lengthwise gets a break line at both ends
  of each gap: the conventional S-break where the stretch is a round bar or tube, else a zigzag
  (`style` `zigzag` or `s` forces one), and length dimensions that span a gap show the true length, in the PDF,
  SVG and DXF writer and in FreeCAD's page (where their text is set to the true value). A stretch
  that is not an extrusion (a cross hole, a groove, a taper) is refused, so no feature is hidden.
  `create_drawing` with `break: true` draws the part broken from the start, so a 400 mm shaft fits
  an A3 sheet at 1:1 in one call. Make any later break before the dimensions: `break_view`
  renumbers the view edges and clears the page's dimensions and GD&T. `remove: true` shows the whole part again. Like offset sections, the
  shortened part is kept in a hidden helper object (*… shortened (drawing helper)*) that the views
  project, and it is made again when the part changes.
- **Notes**: numbered general notes ("Break all sharp edges 0.3 × 45°.") above the title block.
- **Parts list and balloons** for assemblies: the bill of materials of the assembly (the same rows
  as `bill_of_materials`: item, part, quantity, material and mass in kg) as an ISO 7573 parts list
  on top of the title block, header at the bottom and item 1 above it, and a balloon with the item
  number for each part, its leader ending in a dot on the part (ISO 6433), on the isometric view
  (else the front view, or the view you name). Both are on by default when the drawing shows an
  assembly.

- **GD&T and surface finish** (`add_gdt`), see [below](#gdt-and-surface-finish).

`update_drawing` changes any of this afterwards: title block fields, notes, centre lines, zones,
parts list and balloons, and lays the views out again.

## Revisions, hole tables and other sheet tables

`update_drawing` also puts these on the sheet. Like the parts list and notes, they keep the views clear
of them, and FreeCAD's own page shows them as symbols:

- **Revision table** (`revisions`): `[{"description": "Holes moved", "by": "JD"}]` adds a row at the
  top right of the frame, with the next revision letter (A, B, ... skipping I, O, Q, S, X and Z, as
  ASME Y14.35 asks) and today's date unless you give `rev` and `date`. A known letter replaces its row.
  The title block's revision becomes the last one.
- **Status stamp** (`status`): a framed word such as `PRELIMINARY`, `FOR APPROVAL` or `APPROVED` left of the
  title block (above it on an A4 portrait sheet); `""` removes it.
- **View labels** (`view_labels`): `FRONT VIEW`, `TOP VIEW`, `ISOMETRIC VIEW` ... under each view, with
  the view's scale when it differs from the sheet's. Section and detail views keep their own captions.
- **Hole table** (`hole_table`): every hole in the view that looks along the most holes (or
  `hole_table_view`) gets a tag, A1, A2 ... for the first group of equal holes, B1 ... for the next,
  numbered from the bottom left. The table lists each tag's X and Y from the lower left corner of the
  view's outline and its size as the callout writes it (`Ø6.6 THRU ⌴ Ø11 ↧4`). Holes along other axes are
  listed in the result (`hole_table_left_out`). It is an alternative to dimensioning each position, for
  parts with many holes (up to 40 in the table).
- **General tolerance table** (`tolerance_table`): the ISO 2768-1 ranges and deviations of the title
  block's class (`ISO 2768-m` ...) up to the largest size of the part, so the shop needn't look them up.
- **Edge notes** (`edge_notes`): feature recognition finds the part's fillets and chamfers, and the notes
  get `Fillets R2 unless otherwise specified.` for the most common radius, the same for chamfers, or
  `Break sharp edges 0.2 to 0.5 mm.` when the part has none. Asking again replaces these notes and keeps
  the others.

## Checking a drawing

`get_drawing_info` with `check: true` reviews the drawing as a checker would before release:
title block fields left empty (drawing number, material, drawn by, approved by, general tolerance),
no dimensions, dimensions whose edge is gone, views that overlap each other, the title block or a table,
holes and threads without a callout (unless a hole table lists them), an assembly without a parts list,
a title block revision that is not the last in the revision table, and a status that is not approved or
released. `check.ok` is true when nothing is left.

### Where hole callouts come from

1. `PartDesign::Hole` features: the thread (`M5`, or `M8×1` for fine threads) and the thread depth.
2. The `CopilotHoles` design intent that the [hole tool](holes.md) stores on its feature, for example
   `{"kind": "tapped", "size": "M5", "depth": 10, "positions": [[20, 20, 20]], ...}`. This is how
   tapped holes made in the Part workflow get their thread.
3. The geometry itself: every full cylindrical hole, with its diameter, depth or THRU, and a
   counterbore or countersink at its entry. Holes are grouped when direction, size, depth and head
   are the same.

A tapped hole modelled without one of the first two shows its drill diameter, because nothing in the
geometry says it is threaded.

External threads made with the [thread tool](holes.md#threads-on-shafts-and-in-bores) come from its
`CopilotThreads` record: `add_dimensions` puts their callout (`M8-6g × 20`, `M8-6g-LH × 20`) on a dimension across
the shaft in a view that sees it from the side, and the built-in writer draws them the ISO 6410-1 way (thin
lines at the minor diameter, a thick line where the thread ends, a three-quarter thin circle seen end-on).

## GD&T and surface finish

`add_gdt` puts three kinds of symbols on a drawing, any number of each in one call:

| Symbol | Standard | Example input | Drawn as |
|---|---|---|---|
| datum feature | ISO 5459, ASME Y14.5 | `{"letter": "A", "face": "bottom"}` | the letter in a square, a line and a filled triangle on the surface |
| feature control frame | ISO 1101, ASME Y14.5 | `{"characteristic": "position", "tolerance": 0.1, "modifier": "M", "datums": ["A", "B"], "dimension": "holes"}` | `⌖ │ Ø0.1 Ⓜ │ A │ B` in a frame under the hole callout |
| surface texture | ISO 21920-1 (ISO 1302) | `{"value": "Ra 1.6", "face": "top", "lay": "="}` | the √ symbol with the bar (material removal required), Ra 1.6 under its line, = beside it |

**Characteristics**, by name or symbol (common names such as *true position*, *roundness* or
*coaxiality* work too): straightness ⏤, flatness ⏥, circularity ○, cylindricity ⌭, profile of a line ⌒,
profile of a surface ⌓, parallelism ∥, perpendicularity ⊥, angularity ∠, position ⌖, concentricity ◎,
symmetry ⌯, circular runout ↗ and total runout ⌰. A frame holds the symbol, the tolerance (with Ø for a
cylindrical zone and a modifier: Ⓜ maximum material, Ⓛ least material, also Ⓕ Ⓟ Ⓣ) and up to three datum
references, each with its own modifier (`B(M)`) or as a common datum (`A-B`). The rules of the standards
are checked, and the error says what to change: form tolerances (flatness, circularity …) take no datums,
orientation, runout, concentricity and symmetry need one, Ⓜ and Ⓛ apply to features of size only, and
Ø only to characteristics whose zone can be a cylinder. Ø is set by default when the frame controls an
axis (a frame under a diameter or hole callout, for position, perpendicularity, parallelism …).

**More frame options** (ISO 1101 / ASME Y14.5):

| Option | Example input | Drawn as |
|---|---|---|
| projected zone | `{"characteristic": "position", "tolerance": 0.2, "projected_height": 12, ...}` | `⌖ │ Ø0.2 Ⓟ 12 │ A` |
| composite frame | `"composite": {"tolerance": 0.1, "datums": ["A"]}` | two rows sharing the ⌖ compartment: the pattern located to A B C, the holes to each other within 0.1 |
| all around | `{"characteristic": "profile_surface", "all_around": true, "face": "top"}` | a circle where the leader bends |
| between | `"between": ["J", "K"]` (profile tolerances) | `J ↔ K` beside the frame |
| unequally disposed | `"unequal": 0.1` (profile tolerances) | `0.3 Ⓤ 0.1`: 0.1 of the zone outside the true profile |
| common zone | `"common_zone": true` | `0.05 CZ`: one zone for all the features |

The lower row of a composite frame must have the smaller tolerance and repeat the upper row's datums in
order (or the first of them); a projected zone is for location and orientation tolerances.

**Datum targets** (`targets`, ISO 5459): `{"label": "A1", "face": "bottom", "at": 0.2}` puts an X on the
surface where the view sees it edge-on, 0.2 of the way along its outline, with a leader to a circle divided
by a line: the label below and, for `kind: area`, its size above (`size: 6` for a Ø6 area or `"10x20"`).
Targets establish their datum, so no datum symbol is needed for the letter.

**Surface texture**: `process` is `removal_required` (default, the symbol with the bar),
`removal_prohibited` (the circle: as cast, forged …) or `any` (the basic symbol); `value` is a parameter
and a number in µm (`Ra 3.2`, `Rz 6.3`, or just `3.2` for Ra); `lay` is one of `= ⊥ X M C R P`;
`method` (e.g. *ground*) is written above the symbol; `second` is a second requirement under the first
(`Rz 12.5`), `allowance` the machining allowance in mm left of the symbol, and `all_around` adds the circle
for the same texture on every surface around the outline. The general finish of the part stays in the title
block (`update_drawing`).

**Where a symbol goes.** Each symbol names what it is attached to:

- `face`: a surface. `top`, `bottom`, `left`, `right`, `front` and `back` mean the outermost planar face
  facing that way; any face can be named as `Face6` or `Bracket.Face6` (as `get_topology` lists them).
  Planar faces and the outside of cylinders (their silhouette) work. The symbol is attached to the line
  that shows the surface edge-on in a view, the first of front, top, right … in which it is a visible
  line (or the `view` you name). A datum's triangle and a frame's arrow touch that line; a surface symbol
  stands on it when it is then read from the bottom or the right (top and left surfaces), else it stands
  on a leader with an arrow.
- `dimension`: for a feature of size (the axis of a hole pattern, a shaft's diameter), the size dimension
  or hole callout, by name, role (`holes`, `overall:X`) or text (`Ø6.6`). Frames hang under it, touching
  each other, and a datum symbol hangs under them (ASME Y14.5 style).
- `view` and `element`: any edge of a view, e.g. `Edge7` from `get_drawing_info`.

Symbols on a surface go beside the view, in a band next to its outline, at a point along the surface
where they do not cover extension lines, callout leaders or each other. The view's dimensions are stacked
beyond them and the views move apart to keep room, as for dimensions. A frame under a hole callout gets
room in the callout's row. Adding datum A again moves it; `remove` takes ids (`datum:A`, `frame:2`,
`surface:1`) or `all`. A position tolerance needs basic location dimensions: the result reminds you to
frame the hole positions with `set_tolerance` kind `basic`, and warns about datum letters that are
referenced but not placed.

The symbols are drawn as lines, proportioned after ISO 7083 and ISO 1302 relative to the lettering height
h, the capital height of the dimension text (2.5 mm): frames 2h high with a 2h square for the
characteristic, datum frames 2h square with an equilateral triangle of side 1.2h, surface symbols with
legs of 1.4h and 3h at 60°, lines h/10 wide. `get_drawing_info` lists them (id, text such as
`|⌖|Ø0.1 Ⓜ|A|B|`, what they are on, and a problem if their surface or dimension is gone). Each one is
also a TechDraw symbol on the page, so FreeCAD's page shows it.

## Export

| Format | Writer | Notes |
|---|---|---|
| PDF | built-in | One A-size page, vector, standard Helvetica font (no font files needed) |
| SVG | built-in | Sheet millimetres, opens in any browser or Inkscape |
| DXF | built-in | R12 (AC1009), millimetres, opens in AutoCAD, LibreCAD, QCAD, FreeCAD, ezdxf |
| CSV | built-in | The sheet's tables: parts list, hole table, revisions, general tolerances |

With `all_pages: true`, every drawing page of the document goes into one PDF, a page each, and the
title blocks' sheet fields are numbered `1 / 3`, `2 / 3` ...

The built-in writer draws the whole sheet in all three formats from the same picture: frame, zones,
title block, the views' projected edges (visible thick, hidden dashed), centre lines, sections,
details, dimensions with their tolerances, balloons, the parts list and notes. Symbols such as ⌴,
↧ and the surface texture symbol are drawn as lines, so they print with any font.

The DXF has one layer per kind of content, so a CAD program can switch them on and off or plot them
with different pens:

| Layer | Content | Line type |
|---|---|---|
| `BORDER` | frame, centring marks, zones | CONTINUOUS |
| `TITLE` | title block lines and texts | CONTINUOUS |
| `VISIBLE` | visible edges | CONTINUOUS |
| `HIDDEN` | hidden edges | HIDDEN |
| `CENTER` | centre marks, centre lines, bolt circles | CENTER |
| `DIMENSIONS` | dimensions (DXF `DIMENSION` entities, each with its own block) | CONTINUOUS |
| `HATCH` | section hatching | CONTINUOUS |
| `ANNOTATION` | section lines, detail circles and captions, balloons | CONTINUOUS |
| `GDT` | datum feature symbols, feature control frames and their leaders | CONTINUOUS |
| `SURFACE` | surface texture symbols and their leaders | CONTINUOUS |
| `PARTS_LIST`, `NOTES` | parts list, notes | CONTINUOUS |
| `SHEET_TABLES` | revision, hole and tolerance tables, status stamp | CONTINUOUS |

Circles and arcs are true `CIRCLE` and `ARC` entities; text heights are capital heights, so the text
is as large as in the PDF. Ø, ± and ° are written as `%%c`, `%%p` and `%%d`.

`export_drawing` with `renderer: "freecad"` uses FreeCAD's own export instead: TechDraw's DXF writer
headless (views and dimensions only, no frame or title block), and for PDF and SVG TechDraw's page
export, which needs the FreeCAD GUI. TechDraw's export is also used automatically for PDF and SVG
in the FreeCAD panel when the page holds TechDraw objects that the built-in writer does not draw
(annotations or symbols you added by hand); the result's `not_drawn` lists them otherwise.

In FreeCAD itself, the page shows the views, dimensions with tolerances (limit sizes as their
deviations), details, balloons, the parts list and notes; centre lines and the bolt circle are drawn by the exports only.

In the web app, exported drawings appear in the project's file list. SVG files have a preview
button; PDF and DXF files download.

## Limits

- GD&T symbols are attached to planar faces and the outside of cylinders seen edge-on, to view edges,
  or under size dimensions. Frames with more than three datums, ISO 1101's newer zone modifiers (UZ,
  OZ, VA, filters, associated features) and statistical tolerances are not drawn; write them as a
  note. A composite frame has two rows (no stacked third row). Symbols keep their place in view
  coordinates, like balloons: after a large model change, place them again.
- Datum targets sit on a surface seen edge-on, drawn as an X there; area and line targets are not
  outlined in a view that sees the surface face-on, and the targets' locations need basic dimensions
  you add yourself. `at` places a target along the outline in the view, not at a model point.
- A surface symbol shows up to two requirements (positions a and b), the method, the lay and the
  machining allowance; sampling lengths and filter specifications are not written.
- Section planes must be seen edge-on in the base view: the normal runs along the view's horizontal
  or vertical direction. An aligned section has one bend; revolved and removed sections and half
  sections are not drawn. Detail boundaries are circles.
- An offset or aligned section is OpenFillet's own, not a TechDraw complex section: in FreeCAD's
  page its hatching and cutting line are a symbol, which does not move with the view if you drag it
  by hand.
- Broken views are for single parts, one axis at a time, made before section and detail views;
  an S-break needs a stretch that is round about one axis (a bar or tube), and FreeCAD's own page shows the gap
  with straight piece ends. Dimensions you give explicitly across a break show the true length
  too, unless you set their text yourself.
- The hole table, the tolerance table and the edge notes are made when you ask for them: after the model
  changes, ask again. Hole tags and view labels are drawn by the exports only, not on FreeCAD's page.
  Units are millimetres on ANSI sheets too.
- The release check looks at what the drawing has, not whether every feature is dimensioned: a pocket or
  slot with no dimension is not reported.
- Hole callouts need a view along the hole axis. If no view looks that way, the result of
  `add_dimensions` says which holes were left out, so the copilot can add a view.
- Balloons go in a column left or right of their view; with many parts in a small view, leaders may
  cross other parts.
- Dimensions reference the views' projected edges and vertices by number. The dimensions that
  `add_dimensions` placed in `auto` mode are pointed at their landmarks again after the model changes
  (see above). A hole is known by its face in the model, or by its axis and radius: a change that both
  renumbers the model's faces and moves the holes can leave a dimension on another hole, or without
  its hole. Dimensions given explicitly, by edge and vertex names, are left to TechDraw, which finds
  an edge again only where it was. A dimension whose edge or vertex is gone is listed by
  `get_drawing_info` with a `problem` instead of a value: `add_dimensions` places the `auto` ones anew;
  delete the others and add them again. New holes get their dimensions when `add_dimensions` runs
  again.
- In the FreeCAD window, the page itself catches up with a change of the model when a drawing tool
  next runs. Until then FreeCAD 1.0 shows 0 for the position of a hole that the change hid behind
  material: it gives only visible edges their vertices, so the hole's centre point is gone. The tool
  puts a cosmetic vertex there. Later FreeCAD versions keep the vertex.

## How it works

The tools are in `openfillet/tools/drawing_tools.py`, with the page logic and renderer in
`drawing_pages.py`, the geometry in `drawing_geometry.py`, centre lines, balloons and tolerances
found with FreeCAD in `drawing_features.py`, and in pure Python: the sheet, layout and SVG/PDF
writer in `drawing_sheet.py`, tolerances, centre lines, details, balloons, parts list and notes in
`drawing_annotations.py`, GD&T and surface symbols in `drawing_gdt.py` (the `add_gdt` tool is in
`drawing_gdt_tools.py`), offset and aligned sections in `drawing_sections.py`, broken views in
`drawing_breaks.py` (the `break_view` tool is in `drawing_break_tools.py`), the DXF writer in
`drawing_dxf.py`, and the ISO 286 / ISO 2768 tables in `standards.py`. See
[architecture.md](architecture.md#drawings-techdraw) for the design: why the copilot ships its own
title-block template, how views are laid out, and how it waits for TechDraw's asynchronous
projections.
