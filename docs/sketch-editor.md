# Drawing a sketch by hand

The app has a sketch editor: draw lines, circles, arcs and slots, give them dimensions and constraints, drag
what is still free, and extrude or pocket the result. FreeCAD's own sketch solver works out every step, and
what you get is an ordinary FreeCAD sketch: the copilot, the Properties panel and FreeCAD itself can go on
with it.

![The sketch editor](images/sketch-editor.png)

## Start, finish, cancel

- **New sketch**: with nothing selected, **New sketch** in the ribbon, then XY, XZ or YZ.
- **On a face**: click a flat face and choose **Sketch on face**. The model's edges show in grey behind your
  drawing.
- **An existing sketch**: double-click it in the design tree, or select it and choose **Edit sketch**.
- **Finish** puts the sketch in the model. **Finish, extrude…** and **Finish, pocket…** also open that
  command with the sketch selected. Pocket needs a sketch in a Body.
- **Cancel** leaves the model as it was.

A finished edit is one version in the [history](history.md), however many steps it took, and **Undo** in the
chat takes it back as a whole. If features built on the sketch cannot be rebuilt with what you drew, nothing
is changed, FreeCAD's message is shown and your drawing stays open. Until you finish, the drawing is kept
apart from the model: reloading the page brings it back, closing OpenFillet loses it. If the sketch was
changed in the model meanwhile, for example by the copilot, Finish asks before it replaces that.

## Tools and keys

| Tool | Key | |
|---|---|---|
| Select | Esc | click, Shift+click for more, drag a box around several |
| Line, Lines | L, P | one line; connected lines until you click the first point, press Enter or right-click. **A** makes the next piece an arc tangent to the last |
| Rectangle, Centre rectangle | R, Shift+R | |
| Circle | C | centre, then size |
| Arc, Centre arc | A, Shift+A | start, end and a point between; or centre, start and end |
| Slot | S | the centres of the two ends, then the width |
| Point | O | |
| Trim | T | cuts off the piece you click, up to the nearest crossings |
| Dimension | D | click one or two things, then type the value |
| Use edge | E | takes an edge of the face into the sketch to measure from and snap to |
| Construction | X | switches the selection, or what you draw next, to construction geometry |
| Horizontal, Vertical | H, V | the selected lines |
| Delete | Delete | |
| Undo, Redo | Ctrl+Z, Ctrl+Y | steps inside the editor |
| Fit, zoom | F, + and − | scroll also zooms; drag with the right or middle button to pan |

**Type a size while drawing**: after the first click of a rectangle, type `40 x 20` and press Enter. Values are
in mm unless you add a unit (`2 in`). The size becomes a dimension.

**Without a mouse**: the arrow keys move the crosshair by one grid step (with Shift a tenth) and Space clicks.

## Snapping and automatic constraints

The pointer snaps to points, midpoints, curves, the axes, the origin and the grid. Hold **Shift** to place
something freely. What you snap to is kept: a line that ends on a point is joined to it, one drawn nearly level
becomes horizontal, and lines and arcs become perpendicular, parallel or tangent where you draw them so. A small
symbol at the pointer shows the constraint before you click. One that would conflict with the rest or repeat it
is left out.

## Constraints

Select one or more things and the panel offers the constraints that suit them: coincident, horizontal, vertical,
parallel, perpendicular, tangent, equal, symmetric and fix, and the dimensions length or distance, horizontal and
vertical distance, angle, radius and diameter.

- **Change a value** in the panel's list, or double-click it in the drawing.
- **ref** turns a dimension into a reference: it then shows the measured value and no longer sets it.
- **×** removes a constraint. Pointing at one lights up what it holds.

Blue geometry can still move, black geometry is fully constrained. The panel says the same in words: "The end of
Line 3 can move left and right". When constraints **conflict** or one is **redundant**, the panel names them, so
you can pick which one to remove. It also marks open ends, because Extrude and Pocket need closed outlines.

## Large sketches

Dragging stays smooth in large sketches, but each other step takes longer. Measured with chains of joined lines in
Chromium and FreeCAD 1.0 on a Linux server:

| Lines | One move while dragging | Adding a line |
|---|---|---|
| 20 | 3 ms | 10 ms |
| 100 | 4 ms | 0.2 s |
| 300 | 8 ms | 0.4 s |
| 600 | 17 ms | 1.4 s |

From about 100 lines the editor may not have time to check all that is free; the panel then says so. Several
smaller sketches are quicker to work with than one large one.

FreeCAD does one thing at a time. While the copilot runs a long step in the same app (a stress analysis, a large
boolean), drawing and dragging wait for it, and Finish waits until the copilot's turn is over.

## Limits

- No splines or ellipses as drawing tools. Ones already in a sketch are kept and shown.
- No fillet, extend, offset, mirror or pattern inside the editor; the copilot has `trim_sketch` and `offset_sketch`.
- One point or curve is dragged at a time, and a dimension's label cannot be moved.
- **Use edge** takes edges of the face the sketch is on, not of other parts of the model.
- The editor says what is free, not how many degrees of freedom are left.
- Expressions on dimensions are kept, but set in the [Properties panel](editing.md#properties-panel).
- It is made for mouse and keyboard; there are no touch gestures for zooming and panning.
- It works in the web and desktop app, on FreeCAD 1.0 and later. In the FreeCAD add-on, use FreeCAD's Sketcher.
