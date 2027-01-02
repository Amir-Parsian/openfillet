# CNC toolpaths (CAM)

`generate_toolpaths` turns a solid part into a G-code program for a CNC mill or router. It mills the
part from the top out of a block of stock around it, and optionally from the bottom in a second setup and
from the part's sides in more, using FreeCAD's CAM workbench and, for [3D surfaces](#3d-surfaces), its own. It
writes the program for your controller into the project folder and reports the machining time per
operation, the tools with their feeds and speeds, and warnings.

Run `check_manufacturability` with the same tool diameter first and fix what it finds: sharp inside
corners an end mill can't cut, pockets narrower than the tool, faces no setup reaches (see
[docs/dfm.md](dfm.md)). The toolpath tool repeats those warnings.

## Using it

In chat, ask in your own words:

- *"Make G-code for this plate in aluminium with a 6 mm 2-flute carbide end mill, for my Grbl router."*
- *"Toolpaths for the MDF panel with a 1/8" bit, LinuxCNC, and leave 4 tabs."*
- *"Mill this cover with a 6 mm end mill and finish its domed top with a 6 mm ball nose, ridges under 0.01 mm."*
- *"The slot in the front and the holes on the right need their own setups: make programs for those too."*
- *"How long would this take to mill in brass?"*

Searching for "cnc", "gcode" or "toolpath" with Ctrl+K writes a starter request. The program shows in
the project's file list for download, like other exports.

The copilot loads the tool when a request needs it (`load_tools`, group `cam`), so its description
doesn't lengthen every request.

## What it machines

The stock is the part's footprint plus `margin` on every side (default: tool diameter + 2 mm, at least
5 mm), as thick as the part plus `stock_top`. The part sits on the stock's bottom: on a router's
spoilboard, or on parallels in a vise.

| Operation | What it does |
| --- | --- |
| `face` | Mills the stock above the part's top flat (only when `stock_top` is more than 0), with the end mill or a [face mill](#several-mills). The tool's centre goes to the stock's edge, so its corners are cleared too: keep clamps clear of the stock's sides by the tool's radius. |
| `drill` | Drills the holes made by the `hole` tool from the top, one drill per diameter (the recorded drill size: tap drills for tapped holes). Through holes go through by `breakthrough` plus the drill's point; holes deeper than 3 x their diameter are pecked in metals. |
| `pocket` | Clears every flat floor below the top (pockets, steps, counterbores, blind holes wide enough for the tool) down to its depth, one operation per depth. `strategy`: `offset` (default) or `adaptive` (constant tool load, kinder to small machines, slower to compute; where it finds no room, `offset` is used and a warning says so). |
| `surface` | Slopes, fillets on floors and freeform faces that are open from above, roughed and then finished with a ball or bull nose mill: only with `finish_tool_diameter`. See [3D surfaces](#3d-surfaces). |
| `profile` | Cuts out the inner openings that go through the part (cut-outs and round holes the hole tool didn't make; not drilled holes, nor the mouth of a pocket from below), then the outline, `breakthrough` (default 0.2 mm) below the part, with `tabs` holding tabs (default 4, `tab_height` 2 mm) so the part stays in the sheet. |

**Holding tabs.** The outline gets exactly `tabs` tabs, `tab_width` wide (default 2 x the tool's
diameter, at least 6 mm). The tool places them itself, because FreeCAD's own generator makes one more
or one fewer on some releases: evenly round the outline from the middle of its longest edge, each on a
side or curve that has room for it, clear of the corners. A part in separate pieces gets `tabs` round
each piece. The operation's name gives the number of tabs that are in the program. When the outline has
no room for all of them, or FreeCAD leaves out tabs that are too near each other across a sharp corner,
a warning says how many there are: ask for fewer or narrower ones.

**Thread milling.** With `thread_mill_diameter` (a single-form thread mill, smaller than the tap
drill: about 0.7 x it; `thread_mill_flutes`, default 3), the tapped holes the `hole` tool made are
thread milled after drilling, one operation for all of them. For each hole the tool goes down the
drilled hole's centre to the thread's bottom (its `thread_depth`, or the hole's depth; through holes:
the part's bottom), moves out to the thread's major diameter and climbs one lead per turn on a helix
(G3 for right-hand threads, G2 for left-hand: climb milling) until it is above the top. Multi-start
threads get one pass per start. The feed is half the end mill's side-milling feed, slowed further for
the tool's centre on the inside arc. Taper threads (NPT, BSPT), lead screw nuts (Tr and ACME: their 30 and
29 degree flanks need a tap or a single-point tool) and holes the thread mill does not fit are reported,
not milled. Without it or `tap`, tapped holes are drilled to the tap drill size and the tool says
to tap them.

**Rigid tapping.** With `tap: true`, the tapped holes the `hole` tool made are tapped with machine taps, one
tap per thread size, pitch and hand, in an operation each. The spindle and Z turn and move in step, so the
machine must be able to do that:

| `post` | What is written | What the machine needs |
| --- | --- | --- |
| `fanuc` | `M29 S..`, then `G84` (left-hand threads: `G74`) | The rigid tapping option. The machine's builder chooses the M code: set `rigid_tap_m` on [your machine](#your-machine) if it is not M29. |
| `haas` | `S..`, then `G84` or `G74` | The rigid tapping option. |
| `linuxcnc` | `G33.1`, the spindle turning with M3 (left-hand: M4) | An encoder on the spindle. LinuxCNC's own `G84` is not synchronized and needs a floating tap holder, so it is not used. |
| `grbl`, `marlin`, `mach3`, `mach4` | Refused | Grbl and Marlin have no tapping cycle; on Mach it depends on the motion controller. Use `thread_mill_diameter`. |

**Without rigid tapping on the machine the taps break**, so the tool warns until the machine is saved with
`rigid_tapping: true`, and refuses when it is saved with `false`.

- *Depth.* A tap's first threads are tapered and cut no full thread: `tap_lead` of them, default 3. The tap goes
  that much deeper than the thread. In a blind hole it stops one pitch above the end of the drilled cylinder,
  because the spindle overruns a little as it turns round. Where the hole is too shallow for that, the warning
  says how deep the full threads go and how much deeper to drill.
- *Through holes.* The tap comes out below the part, and the hole is drilled a pitch deeper than the tap goes. The
  warning says how far: **leave that room under the stock**, clear of parallels, the vise and the table.
- *Speed.* For HSS taps, m/min: aluminium 15, steel 8, stainless 4, cast iron 8, titanium 3, brass 15, copper 8,
  plastic 10, and 1000 rpm at most. They are cautious starting values for rigid tapping, not a tap maker's:
  check them against your taps. The feed is always exactly speed x pitch, so `max_plunge` slows the spindle.
  Wood is refused, and so is a spindle that cannot turn slowly enough.
- *Start.* Every hole starts above the stock, at least three pitches up, so the spindle is in step when the tap
  touches.

Use a rigid (collet) holder and leave the speed and feed overrides at 100 %. Taper threads, lead screw nuts
and multi-start threads are reported, not tapped.

**Spot drilling.** With `spot_drill_diameter` (a 90 degree spot drill) every hole is spotted before it is
drilled, so the drill starts where it should. Threaded holes that start at the top also get a chamfer, 1.05 x
the thread's diameter wide, when the spot drill is large enough. The model does not show that chamfer. Other
holes only get a mark narrower than the hole. It works without `tap` too.

**Chamfers.** With `chamfer_tool_diameter` (a 90 degree V-bit), the part's 45 degree chamfers that
face the cutter (made with the `chamfer` tool, on straight edges or round a hole or boss) are cut with
the V-bit's side: its tip follows each chamfer's lower edge, at the chamfer's depth. Chamfers up to
0.45 x the V-bit's diameter are cut; larger ones and other angles are reported. They are cut before the
profiles, while the stock still holds the part (on an outer edge the V-bit's other side cuts a groove in
the waste around it). With `flip`, the bottom's chamfers are cut in the bottom setup.

The operations run in this order: facing, spot drilling, drilling, thread milling, pockets, rest milling with
the smaller end mills, chamfers, tapping, 3D surfaces, profiles. Give `operations` to choose some of them.

**Floors that are open at the side** (a step along an edge, a slot that runs out of the part, the floor round a
boss) are milled from outside the part, so a step may be narrower than the tool. The tool's centre goes past
the open side by a tenth of its diameter, or by up to its radius where the step is narrower and `margin` has the
room. With `margin: 0` the tool overhangs the stock there: leave that side free of jaws. A slot no wider than
the tool gets no toolpath, and a floor the tool reaches only partly is reported; both need a
[smaller tool](#several-mills).

**Clearance height.** Moves across the stock run `clearance` above it (default 5 mm). Raise it to
more than your clamps, screws or vise jaws stand up, or save it with [your machine](#your-machine). It does not
steer round clamps: the tool still comes down to cut.

Depths come from the model, and the tool sets them on every operation. FreeCAD's defaults differ between
releases: FreeCAD 1.0 stops a pocket a step above its floor.

## Two setups: the bottom

Features that only the bottom reaches (a pocket from below, a hole the `hole` tool drilled upwards from
the bottom face) need the stock turned over. Without `flip` the tool says which there are. With `flip`
it writes two programs, `<name>-top` and `<name>-bottom`:

1. **Top setup**: the stock on its bottom; facing, drilling, pockets and cut-outs, as in one setup. The
   outline is not cut yet, so the part stays in one piece with the stock.
2. **Bottom setup**: turn the stock over and zero it again; then drilling and pockets from below, and
   the outline with its tabs last.

`flip` says how the stock turns over: `y` left to right (about the Y axis: the right edge comes to the
left), `x` front to back (about the X axis). The bottom program's header and the result's `setups` say
where to zero:

- `zero: corner` (default): X0 Y0 on the front left corner again, which was the front right corner (`y`)
  or the back left corner (`x`) in the top setup. The two sides line up only if the stock is exactly as
  wide (`y`) or deep (`x`) as the program says: cut it to size, or use
- `zero: center`: X0 Y0 on the stock's centre in both setups. Probe both edges in X and in Y and take the
  middle; an error in the stock's size then cancels out. This is the better choice with `flip`.
- Z0 is on the new top, the stock's old bottom (the part's bottom). The stock rests on its faced top, so
  with `stock_top` the top setup must include `face`.

The part rests on its flat top in the bottom setup. When that is less than a quarter of its footprint
(a boss on a thin plate, a deeply pocketed top), or there is none, the tool warns: put packing or a
fixture under it so the bottom cuts don't push it down. With `flip` the result has `files` and `setups`
(each with its file, time, operations, zero and cut box) instead of `file`; `time` and `time_s` are the
total of both programs. Drills keep the same tool number in both programs.

## Setups on the part's sides

What only a side reaches, such as a pocket in the front face or a hole drilled in from the right, needs the part clamped with that
side up. `sides` takes any of `front` (-Y), `back` (+Y), `left` (-X) and `right` (+X), and writes a program for each:
`<name>-front`, `<name>-right` and so on, after the top's and the bottom's. Without it the warnings say which faces
and holes are left, and for a hole which side to add.

These are ordinary three-axis programs. No rotary axis is needed: you turn the part.

1. Run the top setup, and the bottom one with `flip`. They cut the part free of its stock.
2. Take the part out, cut its tabs, file them flush and clean it. **A side setup holds the finished part, not the stock.**
3. Stand it as the program's header says, for example *"on its back side, so that its front side is up and its top points to
   the back of the machine"*, and measure its width, depth and height against the numbers given there: that shows a part put
   in the wrong way round.
4. Zero on the part as it stands: its front left corner, or with `zero: center` its centre. Z0 is its highest point.

Each side setup mills only what the setups before it could not: pockets, holes, openings, chamfers, and 3D surfaces
with `finish_tool_diameter`. Nothing is profiled round the outside, since there is no stock.

**Clamping.** The result's `clamping`, also in the program's header and on the setup sheet, names the flat parallel sides vise
jaws can hold and how high they may reach, and how far the mill goes past the part or a tool comes out below it. A
warning says when there are no such sides, when the part has little to rest on, and when it stands tall and narrow. That is worked
out from the part's outside only: whether the jaws crush a thin wall, whether the clamping is stiff enough and whether the
tool's holder clears the part and the vise is for you to judge.

**Checks.** Every side program is [simulated](#simulation), asked for or not, and one that would cut into the part is not written: the
call is refused. The accuracy between setups is that of your clamping and zeroing: nothing here measures it.

**Tilted planes (3+2) are not offered.** A machine with rotary axes could mill all sides, and slopes, in one clamping. But a right
program needs to know how that machine turns (its axes, their order and signs, and where their centres are), and each controller
has a format of its own for it (`G68.2` with `G53.1` on Fanuc, `G254` on Haas, `CYCLE800` on Siemens, `PLANE SPATIAL` on
Heidenhain). None of them could be checked here, and a mistake swings the table or the head into something. FreeCAD 26.3 has
work planes on its operations and a machine editor: it turns them into plain `A`, `B` or `C` moves for the machine described there,
without those formats. Use it directly if you have such a machine, and check its output carefully.

## 3D surfaces

Slopes, fillets where a wall meets a floor, domes and freeform faces are milled with `finish_tool_diameter`. Without it, such
faces that are open from above are named in a warning and left.

| Parameter | |
| --- | --- |
| `finish_tool_diameter` | The finishing mill's diameter, mm. |
| `finish_corner_radius` | Its corner radius (default: half the diameter, a ball nose mill). A smaller one makes it a bull nose mill. |
| `finish_flutes` | Default 2. |
| `scallop_height` | How high the ridges between passes may be (default 0.02 mm). The passes' distance follows from it: 0.69 mm for a 6 mm ball. |
| `finish_stepover` | The distance itself, along the surface, instead of `scallop_height`. |
| `finish_stock` | What roughing leaves for the finishing mill (default 0.3 mm, or a twentieth of a small mill's diameter). |

1. **Surface roughing**, with the end mill of `tool_diameter`: level by level, `depth_per_pass` at a time, and then
   along the surface to take the steps off. It only clears where the finishing mill goes and where the pockets before it have not,
   and it ramps down where it cannot start from outside the part.
2. **Surface finishing**: parallel passes where the surface is flatter than 50 degrees, and loops at constant height where
   it is steeper. Walls that stand on a sloped or filleted floor are finished with it. Level floors and outside walls are not: the
   pocket and profile operations make them.

Choose a finishing mill no larger than twice the smallest inside radius. Where it does not fit, or a corner keeps its
radius, a warning says on which faces material is left and how high. Another warning comes when it has to cut more stock than
it should, because the end mill did not fit there: give a smaller `tool_diameter`.

Finishing takes time, for the machine and for your computer. Half the stepover is twice the passes, and a quarter of the ridge.
A 50 x 40 mm freeform face with a 6 mm ball takes about 20 seconds to work out, one of 150 x 100 mm up to two minutes.

### How a 3D program is checked

A 3D path that is wrong by a tenth of a millimetre spoils the part, and one that is wrong by more can break the tool. So these
programs get a check of their own, always. The G-code is read back as it was written, and then:

- every 3D move is held against the part's surface at least every 0.5 mm, for both mills;
- about 500 positions, the nearest ones and others spread over the program, are measured against the part's exact faces
  with OpenCascade;
- the whole program is [simulated](#simulation), with the mills' round shape.

**A program that cuts more than 0.03 mm into the part is not written.** If the check itself fails, the first warning
says that the program could not be checked, and not to run it before another simulator has. The result's `surfaces.check` has the
numbers: `deepest_mm` is how far the worst position is into the part. On the test parts it was 0.01 mm at most.

What it does not judge: the tool's shank and holder, clamps, deflection, and whether the feeds suit your machine.

### Why not FreeCAD's own 3D operations

FreeCAD's `Surface` and `Waterline` operations need the `opencamlib` package, and the FreeCAD a user has may lack it: conda-forge's
packages of 1.0, 1.1 and 26.3 do not bring it (`conda install -c conda-forge opencamlib` adds it). On the parts tried
here, `Surface` at its default settings cut up to 0.04 mm into the part with both 1.0 and 26.3, and `Waterline` made no path with the settings
tried. So OpenFillet works these paths out itself, in Python, the same on every FreeCAD and without another
package. Where its mills come to rest was compared with opencamlib's at 25,000 positions, with no difference.

## Several mills

One program can use several mills, with a tool change between them, when one size is not right for everything.

**Smaller end mills.** `smaller_tools` takes their diameters, such as `tool_diameter: 10, smaller_tools: [4, 2]`.
The end mill of `tool_diameter` does the bulk of the work. Each smaller one then mills only what the larger ones
could not reach, largest first:

- the inside corners of pockets and steps, which keep the larger tool's radius otherwise;
- pockets and slots the larger tool does not fit in;
- cut-outs, round openings and notches in the outline that are too narrow for it.

These operations are named "Rest milling", with the tool's size. Each goes a little over the edge of what is left,
so no ridge stands between the two tools' work. The first end mill cuts the outline last, as before. A tool
that finds nothing to do stays out of the program, and a warning says so. What no tool reaches is still
reported: an end mill always leaves its own radius in an inside corner.

Each mill gets its own feeds and speeds. `rpm`, `feed`, `plunge_feed` and `depth_per_pass` are for the end
mill of `tool_diameter`. `smaller_flutes` is for smaller mills with another number of flutes. A
warning says when a mill has to cut deeper than 4 x its diameter: small end mills are often too short for that.

**A face mill.** With `stock_top`, `face_tool_diameter` faces the stock with a face mill or a router's surfacing
bit (carbide edges, `face_tool_flutes` of them, default 4). It goes back and forth in passes 0.6 x its
diameter wide and at most 2 mm deep, and comes down outside the stock. It runs past the stock on every side by 2 mm
more than its diameter, as deep as the part's top: clamps and jaws must be lower than that.

Measure the length of every tool: with `probe_plate` the program stops to probe Z after each change, and
with `length_offset` the lengths come from the control's table. A wrong length shows as a step in the floor.

## Tools, feeds and speeds

Give the end mill's `tool_diameter` (default 6 mm), `flutes` (default 2) and `tool_material` (`carbide`
or `hss`), and the stock's `material`. Without `material` the part's assigned material is used
(`set_material`); with neither, the tool asks.

| `material` | Cutting speed carbide / HSS (m/min) | Chip load at 6 mm (mm/tooth) | Depth per pass | Stepover |
| --- | --- | --- | --- | --- |
| aluminium | 200 / 60 | 0.04 | 0.25 x D | 0.4 x D |
| steel (mild, carbon) | 100 / 25 | 0.03 | 0.15 x D | 0.4 x D |
| stainless | 60 / 15 | 0.025 | 0.1 x D | 0.35 x D |
| cast_iron | 90 / 20 | 0.03 | 0.15 x D | 0.4 x D |
| titanium | 40 / 10 | 0.02 | 0.08 x D | 0.3 x D |
| brass (and bronze) | 150 / 60 | 0.04 | 0.3 x D | 0.45 x D |
| copper | 120 / 40 | 0.03 | 0.2 x D | 0.4 x D |
| plastic (acrylic, POM, HDPE, PVC, nylon, PC) | 250 / 150 | 0.08 | 0.5 x D | 0.45 x D |
| hardwood | 450 / 250 | 0.10 | 0.75 x D | 0.45 x D |
| softwood | 550 / 300 | 0.12 | 1 x D | 0.45 x D |
| sheet_wood (MDF, plywood) | 500 / 300 | 0.12 | 1 x D | 0.45 x D |

- spindle speed = cutting speed x 1000 / (pi x D), capped at `max_rpm` (default 24000). When the cap
  applies, the feed drops with it so the chip load stays the same. Below `min_rpm` the tool warns.
- feed = rpm x flutes x chip load. The chip load scales with the diameter (between 1 and 16 mm) and is
  20 % lower for HSS. Plunge feed = a third of the feed.
- Drills are HSS, with a feed per revolution that scales with the diameter.

Sources: the speeds and feeds tables in *Machinery's Handbook* (Industrial Press) for end milling and
drilling, and the chip-load charts of end mill and router bit makers (Harvey Tool, Onsrud, Amana Tool).
The values are the low end of those ranges, for light machines: hobby routers and benchtop mills. A
rigid machine can go faster. Override any of them with `rpm`, `feed`, `plunge_feed` and
`depth_per_pass`.

A part's assigned material picks its group by category: every aluminium alloy the aluminium group, steels
the steel group, bronzes the brass group, plastics the plastic group, and so on. Materials of the
[library](materials.md) without cutting data here (nickel alloys, magnesium, zinc, lead, tungsten alloy,
rubber, laminates, glass, ceramics, concrete, magnets) are not guessed: the tool asks for `material`, to
name the nearest group, with your own `rpm` and `feed`. Magnesium is deliberately not cut with aluminium's
values: its chips burn.

## The program

| `post` | Controller | File | Notes |
| --- | --- | --- | --- |
| `grbl` (default) | Grbl 1.1 (most hobby routers) | `.nc` | Drilling cycles written out as moves; a tool change stops with M0 and a comment. |
| `linuxcnc` | LinuxCNC | `.ngc` | G81/G83 drilling cycles, `T.. M6` tool changes. |
| `mach3`, `mach4` | Mach3 / Mach4 | `.tap` | As LinuxCNC, ends with M30. |
| `marlin` | Marlin-firmware routers (MPCNC, LowRider) | `.gcode` | `;` comments, rapids with an explicit feed, M0 for tool changes. |
| `fanuc` | Fanuc and compatible machining centres | `.nc` | `%` and `O1001`, capitals only, a decimal point on every coordinate, G54, tool lengths with `G43 H..`, Z home with `G91 G28 Z0.` before tool changes and at the end, `G4 X` dwells, M30. |
| `haas` | Haas mills | `.nc` | As Fanuc, with `O01001`, `G53 G0 Z0.` to send Z home and `G4 P2.` dwells. |

A post is for a controller in general. To write programs for the machine you have, save it: see
[Your machine](#your-machine).

- Units are millimetres (or inches with `units: inch`), absolute coordinates.
- X0 Y0 is the stock's front left corner and Z0 its top. Set your work zero there.
- The program starts with comments naming the stock size, the material and every tool.
- The machining time counts each move at its feed and rapids at `rapid_rate` (default 3000 mm/min),
  with the machine speeding up and slowing down at `acceleration` (default 300 mm/s^2; set your
  machine's, or 0 to leave it out). It plans like a controller does: corners slow the tool by Grbl's
  junction deviation model (0.01 mm), straight joins keep full speed, a reversal or a dwell stops it.
  `time_at_full_feed_s` is the time without acceleration, for comparison. Each axis's own limits and
  the arcs' centripetal limit are not modelled, so the real time can still be longer.
- After writing the program, the tool reads it back. It warns if the tool would leave the stock or
  go deeper than the stock's bottom plus `breakthrough`.

### Your machine

Two machines with the same controller still need different programs: one has a tool changer and the other
stops for you, tool 7 is the drill on one and a face mill on the other, one runs out of travel. Describe
yours once and every program is posted for it:

- *"Save my machine: a Haas with 762 x 406 x 508 mm travel, 8100 rpm, flood coolant. T1 is a 12 mm end
  mill, T2 a 6 mm one, T7 a 5 mm drill."*
- *"My router is Grbl, 24000 rpm, 3000 mm/min at most, 1000 in Z. Keep that for this project."*
- *"Show me a sample program for it."*

`cnc_machine` keeps the machines in `cnc-machines.json` in the project folder, to share or put under
version control. The first one saved is the default, which `generate_toolpaths` uses without being asked;
name another with `machine`, or `none` for none. Arguments of a call win over the machine's settings. A
call with another controller's `post` leaves the default machine out, and says so.

| Setting | What it does |
| --- | --- |
| `controller` | One of the posts above. Everything else is optional and starts from its conventions. |
| `travel` | [X, Y, Z] in mm. A warning when a program moves further than that. Where the work sits on the table, and how long the tools are, is not known, so a program can still run into a limit. |
| `max_rpm`, `min_rpm` | The spindle's range, for the speeds worked out. |
| `max_feed`, `max_plunge` | The fastest cutting feed in X Y and in Z, mm/min. When `max_feed` applies, the spindle slows down with the feed so the chip load stays the same, but not below `min_rpm`; a warning says when the chip gets thinner. Drills, and the helix of a thread mill, keep to `max_plunge`. |
| `rapid_rate`, `acceleration` | For the time estimate. |
| `tools` | What is in the magazine: number, kind (`end mill`, `face mill`, `ball mill`, `bull nose mill`, `drill`, `spot drill`, `thread mill`, `tap`, `v-bit`) and diameter; a bull nose mill also its `corner_radius`; a tap also its `pitch` in mm (25.4 / threads per inch) and, for left-hand threads, `left_hand`. Programs use those T and H numbers. A tool that is not in the list gets a free number, and a warning to load it. |
| `tool_change` | `auto` (`T.. M6`) or `pause` (M0 and a comment). `auto` suits Grbl only with a sender or firmware that handles M6. |
| `length_offset` | `G43 H..` after each tool change, from the control's tool length table. Not together with `probe_plate`, which zeroes Z for each tool instead. |
| `work_offset` | `G54` to `G59`, or `none`. |
| `retract` | Where Z goes before a tool change and at the end: `safe_height` (`clearance` above the stock), `G28` (`G91 G28 Z0`) or `G53` (`G53 G0 Z0`): the machine's top, so **home it first**. On LinuxCNC and Grbl, G28 goes to the position you stored with G28.1. After either, the tool comes down over the operation's first point. |
| `clearance` | The height above the stock for moves across it, in mm: more than its clamps stand up (default 5). |
| `spindle_wait` | Seconds for the spindle to reach its speed (default 2). |
| `canned_cycles` | `false` writes drilling out as moves (not tapping, which cannot be). |
| `rigid_tapping` | `true`: the machine can tap rigidly (Fanuc, Haas, LinuxCNC). `false`: `tap` is refused. |
| `rigid_tap_m` | Fanuc: the M code before the tapping cycle (default 29; 0 for none). |
| `program_number` | Fanuc and Haas: 1 to 7999 (default 1001). With `flip` or `sides`, each further program gets the next number. |
| `line_numbers` | N10, N20 ..., starting again after N9990. |
| `units`, `coolant`, `extension` | As the options of `generate_toolpaths`; `.nc`, `.ngc`, `.tap`, `.gcode` or `.cnc`. |
| `start_lines`, `end_lines` | Your machine's own lines, such as `M10` for a clamp or `G91 G28 Y0` to bring the table forward: before the first tool, and after the spindle has stopped and Z is up. |

Your own lines can hold M codes, G0 in X and Y, `G53 G0`, `G91 G28` or `G30`, G4 and G65. Lines that would
change what the rest of the program means are refused (units, incremental mode, offsets, tool changes, the
program's end), as are Z moves in the work's coordinates, and coordinates without a decimal point on Fanuc
and Haas, which can read `X100` as 0.1 mm. So are settings the controller has no code for: tool length offsets on Grbl
or Marlin, or G28 on Marlin, where it can drive the tool into the work.

The result's `at_the_machine`, also on the setup sheet, lists what to set at the control: the work offset,
the tool lengths and homing.

**Check it once.** Ask for a sample (`sample: true`): a slot and two holes in your machine's format, one of them
tapped if it has `rigid_tapping`. Hold its
first lines, tool change and end against a program that is known to run on your machine, then run an air cut.

### Simulation

`simulate: true` runs each program over the stock before you do. The stock is a height map seen from
above (a grid of up to about 160,000 columns, at least 0.1 mm and at most half the smallest tool's radius
apart); every move lowers the columns under the tool to its tip, raised by the tool's shape: flat for
end mills, a 118 degree cone for drills, 90 degrees for V-bits, round for ball and bull nose mills. The part is a height map of its highest
surface, from its triangles. Then:

- **gouges**, where the program cut into the part, become a warning with how deep, how large and where;
- **rapid moves through material** (a G0 that would plunge into or cross uncut stock) become a warning;
- **material left on the part** (`left_on_part`: area, volume, the highest spot) is reported, not
  warned: inside corners always keep the tool's radius, so some is expected; a lot means an operation
  is missing or stops short. Material left on the part's top after facing is a warning, since nothing is in
  the way there.

A column counts as gouged or left only beyond the part under it and its neighbours (by 0.05 mm), so the
grid's steps at the walls don't count, and anything narrower than a column or two can hide. Thread
milling, tapping and spot drilling are left out (they cut past the modelled hole, on purpose). With `flip` or `sides` each setup is checked for
gouges and rapids on its own, from a full block, and material left is not reported. It takes a few
seconds; the result's `simulation` (per setup when there are several) has the numbers. A program so long that it would take
much longer is simulated on a coarser grid, and `coarser` says so. Programs with 3D surfaces and those for the part's sides are
always simulated.

### Preview and setup sheet

- `preview: true` writes an SVG next to each program (`Plate.svg`, or `-top.svg` and `-bottom.svg`
  with `flip`): the toolpaths from above, over the stock's outline, read back from the G-code itself.
  Cuts are shaded by depth (light near the top, dark at the bottom), rapids are dashed, and a circle
  marks X0 Y0. It opens in a browser or the project's file list.
- `setup_sheet: true` writes `<name>-setup.md` for whoever runs the machine: controller, material, stock
  size, where to zero, each setup's program with its operations, times and deepest Z, the tools with
  speeds and feeds, and the warnings to check before running.

Both replace existing files only with `overwrite`, like the program.

### Units, coolant, probing and air cuts

- `units: inch` writes G20 and every length and feed in inches (4 decimals). The tool's results stay in
  mm.
- `coolant: mist` (M7) or `flood` (M8) turns coolant on once the spindle is up to speed, and off (M9)
  before each tool change and at the end.
- `probe_plate`: the thickness of your touch plate in mm. After each tool is loaded, the program pauses
  (M0) for you to put the plate on the stock's top under the tool and connect the probe, then moves down
  slowly until it touches (`G38.2 Z-25 F100`; `G31` on Mach3/4), sets that height to the plate's
  thickness (`G92`), lifts, and pauses again for you to take the plate away. Z0 stays on the stock's top,
  and every tool after a manual change is zeroed again. Marlin probes only when built with
  `G38_PROBE_TARGET`. A `G92` offset stays active until your controller resets it: clear it (for example
  `G92.1`) before running a program that does not probe.
- `air_cut`: a dry run. The whole program runs that many mm higher, above the stock, so you can watch the
  moves without cutting. Its header and the tool's warnings say so, and its reported depths are that much
  higher. Make the real program without it.

OpenFillet writes the G-code itself from FreeCAD's toolpaths instead of using FreeCAD's
post-processors, which changed between 1.0 and later releases. The program is the same on every FreeCAD.
For a controller that is not in the table (Siemens, Heidenhain, Mazatrol), use FreeCAD's CAM workbench and its
post-processors.

**Simulate every program before you run it** (`simulate`, then CAMotics, your controller's preview, or
an air cut above the stock), and check the feeds for your machine.

## Safety

The tool runs no program: FreeCAD computes the toolpaths in the same process, in a hidden scratch
document that is closed afterwards, so your model gets no CAM objects. The output file goes into the
project folder and replaces an existing file only with `overwrite`, like other exports.

## Limits

- Six directions at most: the top, the bottom and the four sides, each square to the others. What needs the part at another
  angle, such as a hole at 30 degrees or a slope no side sees, is reported or left. There is no 3+2 or
  five-axis machining ([why](#setups-on-the-parts-sides)). Chamfers are machined only with `chamfer_tool_diameter`,
  and only at 45 degrees (others, and rounded edges, as [3D surfaces](#3d-surfaces)), and countersinks are reported. There is no probing cycle in the programs: zero by hand or with your controller's probe
  routine.
- 3D surfaces are finished in parallel passes and level loops only: no pencil passes along inside corners, no
  second, smaller finishing mill, and no machining of undercuts. The passes are not kept to climb milling.
- The simulation takes each side setup's stock as a full block, so it finds rapids that would hit the part but not ones that hit
  tabs or burrs left standing. The part's own position in the vise is not checked.
- Floors under an overhang (a T-slot's sides, a window through the part's side) are not milled, since the tool would cut
  through what is above them: a warning names them. Where a flat overhang covers a floor only partly, the open piece is
  milled if the tool fits it.
- Holes are drilled only when the `hole` tool made them. Other round holes that go through are milled
  by the cut-out profile when they are larger than the tool, and reported when they are smaller.
- Countersinks and counterbores: the counterbore's floor is pocketed, but a countersink needs a
  countersink tool, so the tool warns. Threads are cut only with `tap` or `thread_mill_diameter`; thread milling is in one pass
  at full depth: a large or fine thread in a hard material may need several radial passes, which the
  tool does not make.
- Three axes: no rotary axes, no subprograms, no cutter compensation (G41/G42), and no
  peck tapping or floating tap holders.
- A smaller mill goes round what is left in pocket passes: it does not follow a corner's wall in one pass, and it
  plunges straight down, which needs a centre-cutting end mill.
- The simulation is from above, on a grid: undercuts, side walls cut by a tool's flank and features
  smaller than about two columns are not judged, and it does not simulate the machine (no axis limits,
  no holder or clamp collisions).
- FreeCAD 1.0's Profile operation crashed (taking FreeCAD with it) on a test part chamfered both on its
  outline and on a through hole's rim; either chamfer alone, and FreeCAD 1.1 and later, work.
- Tested with FreeCAD 1.0 and 26.3 on Linux, 3D surfaces and side setups too: nothing here needs a later version than 1.0. The programs were checked by reading them back. Those
  for Fanuc and Haas also ran on a simulator of a Fanuc-style machining center: a plate with a pocket and four
  drilled holes came out to size. That says little about a real Haas, and no program has been run on a real
  machine. **Tapping programs have only been read back**, not simulated or run: try the first one in the air
  (`air_cut`), then in scrap.
