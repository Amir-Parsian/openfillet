# Text, engraving and logos

The `add_text` tool cuts text into a face (engraving) or raises it from the face (embossing): part
numbers, labels, version marks, a brand name on a lid. It also puts logos from SVG and DXF files on a
face, and wraps text around the outside of a cylinder, such as a knob or a pipe.

## Asking for text

- *"Engrave the part number PN-1042 on the side, 0.5 mm deep."*
- *"Emboss OPENFILLET 1 mm high on the top face, 6 mm tall letters."*
- *"Put my logo (logo.svg) on the lid, 30 mm wide, raised 0.8 mm."*
- *"Engrave MAX around the knob."*
- *"Engrave the serial number with a single-stroke font for the V-bit, 0.3 mm grooves."*
- *"Write 'WATER IN' along the pipe."*

Text is centred on the face unless you say where it goes ("in the top-left corner", "5 mm from the
left edge"). Its size is the **cap height**, the height of a capital letter: `height: 5` makes an
`H` 5 mm tall. Lower-case descenders (g, p, y) go below that.

## What gets built

| Text | In a PartDesign Body | On a Part solid |
|---|---|---|
| Font file (default) | `ShapeString` + `Pocket` (engrave) or `Pad` (emboss) | `ShapeString` + `Part::Extrusion` + `Part::Cut` / `Part::Fuse` |
| Single-stroke font | static `TextTool` + PartDesign `Boolean` | static `TextTool` + `Part::Cut` / `Part::Fuse` |
| On a cylinder | static `TextTool` + PartDesign `Boolean` | static `TextTool` + `Part::Cut` / `Part::Fuse` |
| Logo | `LogoSketch` + `Pocket` or `Pad` | `LogoSketch` + `Part::Extrusion` + `Part::Cut` / `Part::Fuse` |

The new feature is named `Engraving` or `Embossing` and gets a `CopilotText` property (group
*Copilot*) with what was asked for as JSON, for example
`{"kind":"text","text":"PN-1042","mode":"engrave","font":"osifont","height":4,"depth":0.5,...}`.

### Changing it later

Text in a font file is a Draft ShapeString, so it stays editable. The tool's result names the
properties, for example:

```json
"edit_with_set_property": {"text": "ShapeString.String", "height": "ShapeString.Size",
                           "position": "ShapeString.Placement", "depth": "Engraving.Length"}
```

*"Change the part number to PN-1043"* becomes `set_property` on `ShapeString.String`; the engraving
follows, and the text stays centred (or left-aligned, ...) on the same point, because the
ShapeString is justified at its anchor. You can also edit it in FreeCAD like any ShapeString.

Single-stroke text and text wrapped around a cylinder are a static tool solid: to change them, undo
or delete the feature and add the text again. A logo is a sketch you can edit in FreeCAD.

## Fonts

- **Default: osifont**, the ISO 3098 lettering font FreeCAD ships for TechDraw
  (`Mod/TechDraw/Resources/fonts/osifont-lgpl3fe.ttf`). Every FreeCAD install has it.
- **A family name** such as `DejaVu Sans Bold`, `Arial` or `Times New Roman`. The tool looks in the
  usual font folders of Linux (`/usr/share/fonts`, `~/.local/share/fonts`, ...), macOS
  (`/System/Library/Fonts`, `/Library/Fonts`, `~/Library/Fonts`) and Windows (`C:\Windows\Fonts`, the
  user's fonts folder), and in the web app's project files. It matches the names inside the font files
  (so `Times New Roman` finds `times.ttf`) and the file names. An unknown name gets the closest matches
  in the error.
- **A file**: a `.ttf` or `.otf` path (in the web app, a file uploaded to the project).
- **`single-stroke`**: the built-in Hershey Simplex font (public domain, in `tools/hershey.py`). Each
  letter is a set of centre lines, not outlines; each stroke becomes a groove (or a raised rib)
  `stroke_width` wide, 0.12 × the height by default. Use it for engraving with a V-bit or a small end
  mill, where the tool follows each stroke once. It needs no font file, and the tool falls back to it,
  with a note, if FreeCAD's osifont is missing. It covers printable ASCII; other characters are drawn
  as `?` and listed in the result.

A character the chosen font has no glyph for (`中` in osifont, for example) is refused with the list of
missing characters, instead of being engraved as a box.

## Where it goes

- **Face**: give `object` and `face` (from `get_topology`), or select a face in the app or in FreeCAD
  and leave both out.
- **Direction**: text reads left to right with its top towards +Z, or towards +Y on faces that look up
  or down (the way the front, side and top views show them). `rotation` turns it on the face,
  counter-clockwise as seen from outside.
- **`align`**: `center` (default), or `left`, `right`, `top`, `bottom`, `top-left`, ... which put the
  text against that edge of the face, `margin` in from it (half the text height by default). The face's
  extent is measured in the text's own directions.
- **`position`**: a point on the face (document coordinates, as `get_topology` and `measure` report
  them). `align` then says which point of the text is there: `left` starts the text at the point,
  `top-right` puts its top-right corner there.
- **`offset`**: `[dx, dy]` in mm along the text and its up direction, after the rest. For a second line
  call the tool again with `offset: [0, -1.6 × height]`.

### On a cylinder

On the outside of a cylindrical face, `wrap: around` (default) runs the text around the axis, its top
towards the end of the axis that points up; `wrap: along` runs it along the axis, like a label on a
pipe. By default it goes on the side facing the front view (−Y), or the top for cylinders along Y,
half-way along the face; `position` and `align` (top / bottom along the axis) move it.

Each letter is laid on the plane that touches the cylinder at that letter's angle and pushed in
along that plane's normal; the result is cut between the surface and `depth` below it (or above it,
for embossing), so the grooves have a uniform depth under the curved surface and the letters keep
their shape. Text longer than the circumference, or wider than the face, is refused.

## Logos

Give `logo` instead of `text`: an SVG or DXF file whose outlines are closed (inner outlines become
holes, as in a sketch). `width` and/or `height` scale it, keeping its proportions; with both it fits
inside them. Without either it keeps the drawing's own size. The file is read with the same
importer as `import_file` (units, SVG transforms, DXF blocks), and every visible layer is used.
Open contours are refused with the place of the gaps.

## Checks

- **Fit.** Text or a logo that runs off the face, or over a hole in it, is refused (nothing in the
  document changes). The message gives the text's size, the face's size in the text's directions and,
  for text, the largest height that would fit.
- **Thin strokes.** `min_feature` is the narrowest stroke your process makes reliably: 0.4 mm by
  default, for a 0.4 mm FDM nozzle; use the bit diameter for CNC, 0 to turn the check off. The tool
  estimates the stroke width of each letter (area and outline length of its faces, the width of a
  rectangle with the same area and perimeter) and warns when the thinnest is narrower, with the height
  that would work. For single-stroke text the groove width is `stroke_width` itself.
- **Result.** The result gives the removed or added volume. Engraving that cuts loose pieces out of
  the part (a depth deeper than the wall: the middle of an `O` falls out) or embossing that does not
  touch the part is refused. Less material than expected (text over an edge or a pocket) is a warning.
- **Printability.** `check_printability` and `check_manufacturability` work on the engraved part as
  on any other; fine lettering may show up there as thin walls or small features.

## Tool parameters

| Parameter | Meaning |
|---|---|
| `text` | One line of text |
| `logo` | Instead of text: an SVG or DXF file |
| `object`, `face` | Body, PartDesign feature or Part solid, and its face (default: the selected face) |
| `mode` | `engrave` (default) or `emboss` |
| `height` | Cap height of the text (default 5 mm), or the logo's height |
| `width` | The logo's width |
| `depth` | Engraving depth or embossing height (default 0.5 mm) |
| `font` | Font family, `.ttf`/`.otf` file, or `single-stroke` (default FreeCAD's osifont) |
| `stroke_width` | Single-stroke groove width (default 0.12 × height) |
| `align`, `margin` | Where on the face: `center` (default), an edge or a corner, `margin` in from the edges |
| `position`, `offset` | Anchor point on the face; shift along the text and its up direction |
| `rotation` | Degrees on a flat face, counter-clockwise seen from outside |
| `wrap` | Cylinders: `around` (default) or `along` the axis |
| `min_feature` | Narrowest stroke the process makes (default 0.4 mm; 0 turns the check off) |
| `label` | Label of the new feature |

Lengths may carry a unit (`"0.02 in"`), like every length argument.

## Limits

- One line per call. Multi-line text is several calls with an `offset`.
- Flat faces and the **outside** of cylinders only. Not the inside of a bore, cones, spheres or
  freeform surfaces. Logos go on flat faces only.
- `rotation` applies to flat faces; on cylinders text runs around or along the axis.
- The ShapeString and its feature do not follow the face if an earlier feature moves it: the text
  keeps its position in space. Move it with `set_property` on its `Placement`.
- The fit check runs when the text is added. A longer text set later with `set_property` is not
  checked: look at the result, or run `add_text` again.
- On a cylinder each letter is projected flat onto the surface, so very wide letters on a small radius
  are slightly stretched at their sides; a letter wider than the radius is refused.
- The stroke-width estimate is a heuristic: it averages each letter's strokes, so a font with a thin
  serif next to thick stems is judged by its average. Check fine lettering with a test print.
- Single-stroke grooves have a flat bottom and straight walls `stroke_width` wide, not the V shape a
  V-bit cuts. The single-stroke font covers printable ASCII only.
- A font file's path is stored in the ShapeString. A document moved to a computer without that font
  keeps its shape, but recomputing the ShapeString fails there until `FontFile` points at a font that
  exists (osifont is in every FreeCAD).
- Logos use every visible layer of the file, and at most 5000 curves.
