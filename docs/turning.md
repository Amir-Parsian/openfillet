# Lathe programs (turning)

`generate_lathe_program` turns a round solid into the G-code of a CNC lathe: a shaft, pin, bushing, ring or flange, from
bar or tube. It reads the profile from the part, chooses the cuts and tools, writes the program for your control, reads it
back and turns the stock with it on a grid to check the result against the part. It runs offline, like the other analyses.

For milled parts see [cam.md](cam.md); for what a turned part costs, [part-cost.md](part-cost.md).

## Using it

- *"Write the program to turn this shaft from D50 bar in C45 on a Fanuc lathe."*
- *"Turn this bushing from tube 40 x 20, and part it off. Show me the toolpaths."*
- *"The step file has no thread: cut M24x2 on the D24 end."*

It needs the part, its material (or the one assigned with `set_material`) and the controller: `post` is `fanuc`, `haas` or
`linuxcnc`, or comes from a lathe you saved (below). Everything else has a default.

The result has the program of each setup, its operations with tool, speed and time, how to hold the part, the nose radius
and tip direction to enter in the tool offsets, and warnings. `preview` adds an SVG of the section with the
toolpaths, `setup_sheet` a Markdown sheet for the machine.

## What it makes

| Operation | How |
| --- | --- |
| Face | In passes to just past the centre, or to the bore. |
| Outside | Roughed in passes along the axis, then one finishing pass with nose radius compensation (G42), so slopes and radii come out to size. Fanuc: `G71` and `G70`. |
| Grooves | With a grooving tool, for what a tool feeding towards the chuck cannot reach: plunges, then both walls and the floor. |
| Hole | Drilled, with pecks, about 1 mm under size, then bored (G41), or drilled to size when it is too small to bore. |
| Internal grooves | From D12 on, to 2 mm deep; from D20 on, to 4 mm. |
| Threads | Outside and in the bore, also multi-start: `G76` on Fanuc, `G92` on Haas, `G33` on LinuxCNC, with flank infeed, shrinking passes and a finishing pass. |
| Part off | With a chamfer on the back edge, and your M codes for a parts catcher. |

**The axis and the profile.** The part can lie along any axis. The profile is the section through the axis that shows the
most material, so keyways, flats and cross holes do not show in it: they are left for the mill, with a warning that says
how much. Parts with less than 40 % turned surface are refused.

**Which end first.** The tool starts from the end that leaves least for a second setup; `other_end` turns that round. The
result says which end of the model is the front.

**The chuck end**, with `back`:

| `back` | |
| --- | --- |
| `auto` | `part_off` when nothing but a small chamfer faces the chuck, else `second_setup`. |
| `part_off` | Cut off the bar. The back face is the parting tool's. |
| `second_setup` | A second program: the part is turned end for end, its back faced to length and the rest cut. |
| `as_supplied` | The stock is a blank of the part's length, and its back and the surface the chuck holds stay as they are. |

A surface with the stock's own diameter is not cut: give `stock_diameter` the bar's size and that length keeps the bar's
skin, which also leaves something to hold.

**Threads** come from what the `thread` and `hole` tools recorded on the part. For an imported part give `threads`, such as
`[{"size": "M24x2"}]`; it finds the cylinder with that diameter. Any metric diameter and pitch works, and the inch and
trapezoidal sizes the `thread` tool has. A thread needs a groove to run out in. Without one it fades out over the last
pitch, and the warning says where the full thread ends. A thread modelled as a helix is refused: use a cosmetic one.

## Speeds and tools

Cutting speeds, feeds and depths are starting values for coated carbide on a rigid lathe, by material: aluminium, steel,
stainless, cast iron, titanium, brass, copper and plastic. Facing and turning use constant surface speed, capped at
`max_rpm` (default 3000): set it for your chuck and part. `surface_roughness` sets the finishing feed from the nose radius
(feed = the square root of 32 x nose radius x Ra). `depth_of_cut` sets the roughing depth on the radius.

Without a tool list it uses a usual set and says what to load where: T1 roughing (nose R0.8), T2 finishing (R0.4), T3
grooving and parting, T4 threading, T5 drill, T6 boring, and so on. A lathe with its own list keeps its numbers and sizes,
and a tool that it lacks is a warning.

**X is a diameter. Each tool is set to its programmed corner**: a grooving or parting tool to its chuck-side corner. Nose radius
compensation works only when the radius and the tip direction are in the control's offset table: the result's
`tool_offsets` lists them.

## Your lathe

`cnc_machine` saves a lathe with `type: "lathe"`, next to the project's mills in `cnc-machines.json`. The first one is the
default lathe.

- *"Save my lathe: Fanuc, 2500 rpm, T1 rough R0.8, T3 finish R0.4, T5 a 3 mm parting blade that reaches 20 mm."*

| Setting | |
| --- | --- |
| `controller` | `fanuc`, `haas` or `linuxcnc`. |
| `max_rpm`, `min_rpm`, `max_feed`, `rapid_rate` | The speed cap, the feed limit and the time estimate. |
| `max_diameter`, `max_length` | A warning when the work is larger. |
| `tools` | `number`, `kind` (`rough turning`, `finish turning`, `grooving`, `parting`, `threading`, `drill`, `boring`, `internal grooving`, `internal threading`) and the sizes: `nose_radius`, `width`, `reach`, `diameter`, `pitch`, `min_bore`, `bar`. |
| `tool_change_at` | [X diameter, Z] where the turret turns, in mm from the work zero (default: home, `G28`). |
| `catcher_out`, `catcher_in` | M codes around the parting cut. |
| `canned_cycles` | Fanuc: `false` writes every pass out instead of G71, G70 and G76. |
| `work_offset`, `program_number`, `units`, `coolant`, `extension`, `start_lines`, `end_lines` | As for a [mill](cam.md#your-machine). |

Ask for a sample (`sample: true`) and hold it against a program that runs on your machine.

## The check

The program is read back, not the plan, and every move cuts the stock on a grid, with each tool's nose, width or point. A
warning that starts with "check of the program" names what it found:

- a cut into the part, more than 0.015 mm,
- material left where the program should have finished the surface, beyond what a round nose leaves in a corner,
- a rapid move into the stock, or a tool in a hole too small for it,
- a part that is not cut off.

It does not know the chuck, its jaws, the tool holders, the turret or the tailstock.

## Limits

- Two axes, one spindle and one turret: no driven tools, no C axis, no sub-spindle, no tailstock or steady rest. A
  long thin part gets no warning.
- Not cut, each with a warning: face grooves, left-hand threads, taper threads, tapped holes on the axis too small for
  a threading bar.
- Grooves are cut with flat tools. A round-bottomed groove or a slope behind a shoulder keeps steps where the tool is
  too wide for it: a warning says how much.
- The nose leaves its own radius in inside corners that are sharper.
- Fanuc programs are for G code system A (`G50`, `G92` and U and W as increments), the usual one on lathes, and the G71 and
  G76 cycles in two lines.
- Programs in the Fanuc form were run on a simulator of a Fanuc-style lathe: about 25 shafts, bushings, flanges, grooved
  parts and threads came out to size. Those for Haas and LinuxCNC have only been read back, and **no program has been run on a
  real machine**. Run it in the control's graphics, then without a part, then one block at a time with the
  rapid override low.
