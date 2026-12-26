OpenFillet now goes past modelling a part: it fastens and moves assemblies, makes drawings with GD&T, unfolds sheet
metal, slices for your printer, writes CNC G-code, checks stresses and estimates what a part will cost. The copilot
has 88 tools, up from 64 in 0.1.1. The new ones load only when a request needs them, so ordinary requests do not get
longer. (0.2.0 was prepared but never published; everything it had is in this release.)

## Assemblies and standard parts

- **Standard parts and fasteners.** `add_standard_part` adds ISO and inch screws, nuts, washers, dowel pins, ball
  bearings, spur gears, racks and T-slot profiles, sized from the standards' tables. `fasten` puts matching screws
  into the holes the copilot drilled, choosing the shortest standard length that holds, and joins them to the part.
- **3D printing hardware.** `hardware_pocket` makes holes for heat-set inserts, nut traps and magnet pockets with
  print clearance, and `fasten` fills them.
- **Motion.** `motion_study` turns a joint through a range and checks each step for collisions and clearance, with
  an animated GIF if you want one. It follows spur, helical, bevel, crossed helical and worm gears, rack and pinion
  (including a pinion carried along a fixed rack, as on a gantry), belts, and simple and compound planetary trains.
  Gear and belt joints need FreeCAD 1.1 or later.
- **Joints.** Joint limits; screw, belt, gear and rack-and-pinion joints; the thread hand of worm and crossed helical
  gears; and `edit_joint` to change a joint in place.
- **Exploded views.** `explode_assembly` makes an exploded copy of an assembly for screenshots and drawings.
- **Imported assemblies.** `import_assembly` turns a multi-body STEP file into an assembly. Identical parts become
  one part, so the bill of materials counts them.

## Drawings

- GD&T: datum symbols, datum targets, feature control frames and surface texture symbols, in the PDF, SVG and DXF
  exports. Frames take a projected tolerance zone, composite rows, all around and between, unequally disposed zones
  (Ⓤ) and common zones (CZ); surface symbols take a second requirement, the machining allowance and all around.
- Offset and aligned section views, broken views of long parts (with the S-break for round bars and tubes), and
  exploded views of assemblies with balloons.
- Threads drawn and called out the ISO way.

## Threads and holes

Fine metric, inch sizes up to 2 in and pipe threads (BSP, NPT); left-hand and multi-start threads; a `thread` tool
for shafts and bores; and radial holes into shafts and tubes. Threads can be modelled, with a clearance for 3D
printing.

## Making the part

- **Sheet metal.** `sheet_metal` builds a bent part from flanges, hems, jogs and cutouts, with its flat pattern.
  `unfold_sheet_metal` flattens a bent part from a STEP file. `export_flat_pattern` writes the DXF with bend lines.
- **3D printing.** `slice_for_print` slices with the slicer on your computer (PrusaSlicer, OrcaSlicer, Bambu Studio,
  ElegooSlicer) using its own profile for your printer, and reports time, filament and cost. In the web app it is
  **Slice** in the ribbon. 3MF export keeps names, colours and materials.
- **CNC machining.** `generate_toolpaths` writes G-code for 2.5D milling and routing with FreeCAD's CAM workbench
  (FreeCAD 1.0 or later): facing, pockets, drilling, the outline with tabs, and a second setup for the bottom. It
  also cuts 45 degree chamfers with a V-bit and thread mills tapped holes; writes inch or metric G-code with
  coolant, Z probing on a touch plate and an optional air cut; gives times that count acceleration and corners;
  and draws an SVG preview and a setup sheet. `simulate` removes material on a height map to catch gouges and
  rapid moves through the stock. It warns about corners the cutter cannot reach.
- **Cost estimates.** `estimate_cost` gives a rough price per part and per batch for FDM and SLA printing, metal
  printing, CNC milling and turning, laser-cut plate, sheet metal and injection moulding (with the mould), and can
  compare processes. It counts drilling and finishes (anodising, powder coat, plating and others), and uses your
  last slice or toolpaths when it has them. `estimate_assembly_cost` prices a whole assembly from its bill of
  materials, with price breaks for bought parts and sheet metal nested on stock sheets. Put your own rates,
  material prices, currency and markup in `shop-rates.json` with `shop_rates`, and write a quote sheet with `path`.

## Checking the design

- **Stress, vibration and buckling.** `analyze_stress` runs a static, modal or buckling analysis with Gmsh and
  CalculiX, the programs FreeCAD's FEM workbench uses. It reports the peak stress, deflection, safety factor,
  natural frequencies and buckling factors, and the highest stress per face if you ask. Parts can be fixed, held
  in some directions and free to slide in others, cut in half or quarters at symmetry faces, or moved by a given
  amount (with the force each support takes). Loads include forces, pressure, torque on a shaft, a pin pressing a
  hole, spinning (rpm) and a temperature change. The mesh can be refined on chosen faces. The web app colours the
  part by the result.
- **Imported parts.** `recognize_features` finds the holes (matched to standard sizes), fillets, chamfers, pockets
  and thin walls of a part without history, such as a STEP import. `record_recognized_holes` lets `fasten` and the
  drawings use those holes.
- **Design variants.** `run_variants` builds, checks and exports a table of variants or a sweep of one parameter.
- **Text and logos.** `add_text` engraves or embosses text and logos on flat or cylindrical faces, including a
  single-stroke font for CNC engraving.

## Changed

- Specialised tools (drawings, assemblies, standard parts, sheet metal, printing, simulation, threads, variants,
  CNC, costing and feature recognition) are loaded when a request needs them.
- Modelled threads in a Body are now a helix cut after the hole instead of FreeCAD's `ModelThread`.
- Placements are reported the short way round: at most 180 degrees, with the axis flipped if need be.
- **Stop** in the web app also stops a running slicer and CNC toolpath generation.

## Upgrade

Run the installer again, or:

```bash
pipx upgrade openfillet
```

With uv: `uv tool upgrade openfillet`. If you installed the FreeCAD add-on, update it in the Addon Manager.

Stress analysis needs Gmsh and CalculiX; slicing needs a slicer on your computer. Without them, the tools say
how to install them. Cost estimates are rough, from rates you can change, and are not quotes.

CNC toolpaths: FreeCAD 1.0's own Profile operation can crash on a part chamfered both on its outline and on a hole's
rim; either chamfer alone works, as does FreeCAD 1.1 or later. See the
[CAM limits](https://github.com/Amir-Parsian/openfillet/blob/v0.3.0/docs/cam.md#limits).

The [changelog](https://github.com/Amir-Parsian/openfillet/blob/v0.3.0/CHANGELOG.md) has every change. New to
OpenFillet? Start with the [README](https://github.com/Amir-Parsian/openfillet#install-and-start).
