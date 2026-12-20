OpenFillet now goes past modelling a part: it fastens and moves assemblies, makes drawings with GD&T, unfolds sheet
metal, slices for your printer, writes CNC G-code, checks stresses and estimates what a part will cost. The copilot
has 87 tools, up from 64. The new ones load only when a request needs them, so ordinary requests do not get longer.

## Assemblies and standard parts

- **Standard parts and fasteners.** `add_standard_part` adds ISO and inch screws, nuts, washers, dowel pins, ball
  bearings, spur gears, racks and T-slot profiles, sized from the standards' tables. `fasten` puts matching screws
  into the holes the copilot drilled, choosing the shortest standard length that holds, and joins them to the part.
- **3D printing hardware.** `hardware_pocket` makes holes for heat-set inserts, nut traps and magnet pockets with
  print clearance, and `fasten` fills them.
- **Motion.** `motion_study` turns a joint through a range and checks each step for collisions and clearance, with
  an animated GIF if you want one. It follows gears, belts, and simple and compound planetary trains. Gear and
  belt joints need FreeCAD 1.1 or later.
- **Joints.** Joint limits; screw, belt, gear and rack-and-pinion joints; and `edit_joint` to change a joint in place.
- **Exploded views.** `explode_assembly` makes an exploded copy of an assembly for screenshots and drawings.
- **Imported assemblies.** `import_assembly` turns a multi-body STEP file into an assembly. Identical parts become
  one part, so the bill of materials counts them.

## Drawings

- GD&T: datum symbols, feature control frames and surface texture symbols, in the PDF, SVG and DXF exports.
- Offset and aligned section views, broken views of long parts, and exploded views of assemblies with balloons.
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
  reports the machining time and warns about corners the cutter cannot reach.
- **Cost estimates.** `estimate_cost` gives a rough price per part and per batch for FDM and SLA printing, CNC
  milling and sheet metal, and can compare processes. `estimate_assembly_cost` prices a whole assembly from its
  bill of materials.

## Checking the design

- **Stress and vibration.** `analyze_stress` runs a static or modal analysis with Gmsh and CalculiX, the programs
  FreeCAD's FEM workbench uses. It reports the peak stress, deflection, safety factor and natural frequencies. The
  web app colours the part by the result.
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
- **Stop** in the web app also stops a running slicer and CNC toolpath generation.

## Upgrade

Run the installer again, or:

```bash
pipx upgrade openfillet
```

With uv: `uv tool upgrade openfillet`. If you installed the FreeCAD add-on, update it in the Addon Manager.

Stress analysis needs Gmsh and CalculiX; slicing needs a slicer on your computer. Without them, the tools say
how to install them. Cost estimates are rough, from rates you can change, and are not quotes.

The [changelog](https://github.com/Amir-Parsian/openfillet/blob/v0.2.0/CHANGELOG.md) has every change. New to
OpenFillet? Start with the [README](https://github.com/Amir-Parsian/openfillet#install-and-start).
