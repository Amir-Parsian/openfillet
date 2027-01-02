# Editing a model in place

Besides asking the copilot, you can change the model directly: type a new value into the Properties
panel, suppress or move a feature, re-attach a sketch. The copilot has the same edits as tools, so
"make the pad 5 mm thicker", "suppress the fillet" or "move the pocket after the chamfer" change the
existing features instead of rebuilding them.

Every edit, yours or the copilot's, runs like any other change: one undo step, the model is recomputed,
and if FreeCAD cannot build the result (a fillet radius too large for its edge, a sketch attached to a
face that no longer exists) the change is rolled back and FreeCAD's message is shown. **Undo turn**
reverts your last edit, and the copilot is told what you changed with your next message.

## Build by hand

The ribbon over the 3D view has the basic steps as commands, and Ctrl+K finds them by name ("add a sphere", "mate"). They run
the same tools as the copilot, so the result is the same ordinary FreeCAD model. While you fill in a form, the 3D view
shows what you would get, in blue; the model changes only when you apply. Each command is one version: **Undo**
takes it back. If FreeCAD cannot do it, the form says why and the model stays as it was.
**Enter** applies, **Esc** cancels. Sizes take units: `20`, `2 cm`, `1.5 in`.

- **Box, Cylinder, Cone, Sphere, Tube.** With nothing selected the shape goes at a position, the origin
  to begin with. Pick a flat face, before or while the form is open, and the shape stands on it where you clicked;
  **Face centre** moves it to the middle and **Into the part** turns it over. On a face of a PartDesign Body the
  shape can also become part of the Body or a cut in it (not the tube).
- **Join, Cut, Common.** Select two or more solids (Shift-click). For a cut, choose the one to keep. The solids stay
  inside the result, so you can still change their sizes.
- **Pattern** repeats the part in a row, a grid or around an axis; the count includes the original. **Mirror**
  makes its mirror image across a main plane, or across its own flat face if you picked one, joined with the
  original if you like.
- **Move** puts handles on the part: drag an arrow to move it along an axis, a small square to move it in a plane, a ring to
  turn it about its middle. Dragging goes in round steps that suit the zoom; hold **Shift** for none. Or
  type how far to move and turn, or where the middle should be. Turns are about X, then Y, then Z. It is one version,
  however often you drag before **Apply**.

  Some parts are placed by something else, and then the panel says what and what to do: an attached object (change its
  Attachment Offset, or detach it), a formula, a joint (edit or suppress it, or try its motion with **Hands-on**), or an
  exploded view (click **Assemble** first). For a feature of a Body, the Body moves.

Mating parts is described in [Assemblies](assemblies.md#mating-parts-by-hand). Meshes can be moved, but not combined,
patterned or mirrored here. Chamfered boxes, wedges, threads and the like: ask the copilot, or use the
other commands on the result.

## Properties panel

Click an object in the design tree or the 3D view. Its properties show under the tree; the ones you can
change look like values you can click.

| Property | How to change it |
|---|---|
| Lengths (Length, Width, Radius, Offset ...) | type `12`, `12 mm`, `1.5 cm`, `0.5 in`, `2"` or `1 ft`; a number alone is mm |
| Angles (Angle, Taper Angle ...) | type `30`, `30 deg`, `30°` or `0.5 rad`; a number alone is degrees |
| Other quantities (areas, masses ...) | a number in the shown unit, or a value with a unit FreeCAD knows |
| Numbers, whole numbers, percentages | `0.25`, `4`, `50 %` |
| Yes/no (Reversed, Midplane, Refine ...) | a checkbox, applied when you tick it |
| Choices (Type, Side Type, Map Mode ...) | a menu, applied when you pick |
| Vectors and directions | `(1, 2, 3) mm`, `+Z`, `(0, 0.7071, 0.7071)` |
| Placement, Attachment Offset | `(10, 0, 5) mm, 30° about +Z` (the text the panel shows) |
| Sketch dimensions (under *Dimensions*) | like lengths and angles; named ones keep their name |
| Description, other text | any text |
| The object's name | click the name at the top of the panel |

- **Expressions.** Type `=` and an expression, for example `=Params.thickness * 2` or `=Sketch.Constraints.width / 2`,
  to bind the property. The expression shows under the value. Typing a plain value replaces the
  expression; the ✕ next to the expression removes it and keeps the current value.
- **Enter** applies, **Esc** cancels; leaving the field applies too. A value that does not fit (an angle
  for a length, a negative length, a choice that does not exist) is refused with the reason under the
  field, and the field stays open so you can fix it.
- **Read-only properties stay read-only**, as FreeCAD shows them greyed out: a feature's placement inside a
  Body (move the Body, or re-attach the sketch), the placement of an attached sketch (change its
  Attachment Offset), a Pad's second length while it has one side, reference dimensions of a sketch.
  Links (a Pad's profile, a sketch's support) change with their own commands below.

## Feature commands

Select a feature of a PartDesign Body (in the tree or the 3D view) and the ribbon's **Feature** group offers:

- **Suppress / Unsuppress**: leave the feature out of the model without deleting it (FreeCAD 1.0 and later;
  Part workbench objects cannot be suppressed: hide them, or delete them). Suppressed features are struck
  through in the design tree.
- **Move**: put the feature before or after another feature of its Body. The sketch the feature alone uses
  moves with it. A move that would put something before what it is built on is refused (a sketch before
  the face it is attached to); a fillet or chamfer of the previous feature follows the new previous feature,
  and if its edges no longer exist there the move is rolled back.
- **Set tip**: end the Body's model at this feature; later features are kept but not applied until the tip
  moves on.

The selected feature's row in the design tree has the same buttons: ↑ and ↓ move it past its neighbour,
⊘ suppresses or unsuppresses it.

Select a sketch, or a sketch and a face of another object, and **Re-attach** puts the sketch on that face
or on a base plane (XY, XZ, YZ), with an offset along the new plane's x, y and normal and a rotation; its
geometry keeps its sketch coordinates and moves with it. To change what the sketch contains, double-click it in the
design tree: see [Drawing a sketch by hand](sketch-editor.md). A face that does not exist, a face that is not
flat, a support that comes later in the Body or is built from the sketch itself are refused with the reason.

## Copilot tools

| Tool | What it does |
|---|---|
| `set_property` | sets a property from text, as the panel does: units, `=expression`, paths such as `Placement.Base.z`, `AttachmentOffset.Rotation.Angle`, `Constraints.width` or `Constraints[5]` (index from 0), `Label` |
| `suppress_feature` | suppresses or unsuppresses features |
| `reorder_feature` | moves a feature before or after another one of its Body (`with_inputs`, `make_tip`) |
| `set_tip` | sets the Body's tip |
| `reattach_sketch` | attaches a sketch (or another attachable object) to a face, a base plane or a datum, with map mode, offset, rotation and flip; `map_mode="Deactivated"` detaches it in place |
| `trim_sketch` | trims a sketch curve between the intersections around a point, or splits it at the point; constraints on what stays are kept |
| `offset_sketch` | offsets chains of sketch curves outward or inward (open paths: left or right) with round or sharp corners; the new curves are joined by coincident or tangent constraints |

## FreeCAD versions

- Suppression needs FreeCAD 1.0 or later (the `Suppressed` property). On 0.21 `suppress_feature` says so
  and suggests moving the tip instead.
- Sketch supports are `AttachmentSupport` from 1.0 and `Support` before; both work.
- Splitting sketch curves needs FreeCAD 0.20 or later; trimming works on all supported versions.
- Enumerations keep obsolete choices for old files (FreeCAD 26 lists `?TwoLengths` for a Pad's Type); the
  panel does not offer them, but they are accepted when typed.

The FreeCAD integration tests (`tests/freecad/test_edit_freecad.py`) run every tool against FreeCAD 26.3,
and `tests/freecad/test_web_edit_browser.py` edits properties in the page with Chromium (Playwright for
Node; skipped when it is not installed).
