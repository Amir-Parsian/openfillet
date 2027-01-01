# Slicing for 3D printing

`slice_for_print` turns parts into a file your printer can run. It uses the slicer already installed on
your computer, with that slicer's own profile for your printer. It saves the G-code next to the project's
files and reports the print time, the filament length and weight, and the cost. When no slicer is
installed, it still writes a print-ready 3MF and gives a rough estimate, marked as rough.

Run `check_printability` first and fix what it finds. It checks overhangs, thin walls and the build
volume, and it suggests a print orientation that slicing can reuse. See [docs/dfm.md](dfm.md).

To print a part efficiently, plan it first with `plan_print`: it picks the orientation and the settings
below for a fast, strong or fine print, and lists the design changes that save support, filament and
time. Its `slice_arguments` are this tool's arguments. See [docs/print-design.md](print-design.md).

## Using it

In chat, ask in your own words:

- *"Slice the bracket for my Prusa MK4 in PETG, 30 % infill."*
- *"How long would this take to print on a Bambu P1S, and how much filament?"*
- *"Make G-code for 4 of these knobs on the Neptune 4 Plus, supports on the build plate only."*

Name your printer. The copilot asks for it when it doesn't know it.

In the web app, select the parts and click **Slice** in the ribbon's Inspect group (or search for
"slice" or "print" with Ctrl+K). Type the printer, pick the filament, layer height, infill, supports,
which side is up and the number of copies, and click **Slice**. The files show in the project's file list,
where you download them like any other export.

### Settings

| Parameter | What it does |
| --- | --- |
| `printer` | `Prusa MK4`, `Bambu Lab X1 Carbon`, `Elegoo Neptune 4 Plus`, `Creality K1`, `Voron 2.4 300`, or the exact name of a printer profile in your slicer. |
| `material` | `PLA`, `PETG`, `ABS`, `ASA`, `TPU`, `PA` (nylon), `PC`, or the name of a filament profile. Without it: the material assigned to the parts (`set_material`) if it is a filament, else the printer's default filament. |
| `layer_height` | mm. The print profile with the closest layer height is used, and the layer height is set exactly. |
| `infill` | percent. |
| `walls` | number of perimeters. Two is the usual; three or four make a part stronger than more infill does. Without it: the profile's choice. |
| `brim` | width in mm of a brim around the first layer, for parts with little bed contact or materials that warp; `0` turns the profile's brim off. Without it: the profile's choice. |
| `supports` | `auto` (where needed), `build_plate` (only standing on the bed) or `none`. Without it: the profile's choice. |
| `orientation` | `as_modelled`; `auto`, the orientation `check_printability` suggests; or the direction of the part that points up (`+X`, `-Z`, ...). |
| `copies` | copies of each part on the plate, laid out in a grid. |
| `slicer` | `auto` (the first installed slicer that has a profile for the printer), a slicer by name, or `none` for the rough estimate only. |
| `config` | a configuration you exported from your slicer, in the project folder: a PrusaSlicer `.ini` (**File > Export > Export Config**) or project `.3mf`, or an OrcaSlicer preset `.json`. Use it for a printer the slicer has no system profile for, or for your own tuned settings. |
| `nozzle` | mm, for printers with profiles for several nozzles (default 0.4). |
| `filament_price` | per kg, for the cost. Without it: the profile's price, else a typical price for the material. |
| `path`, `overwrite` | the output name, in the project folder; existing files are only replaced with `overwrite`. |
| `timeout` | seconds the slicer may run (default 600). **Stop** in the web app stops the slicer too. |
| `pause_at` | heights in mm above the bed to pause at, e.g. to drop in nuts or magnets (see below). |
| `color_change_at` | heights in mm to change the filament at, for a second colour. |
| `pause_command` | the pause G-code, when the printer profile's is not the one you want. |

### What you get

- `<name>.gcode`, or `<name>.bgcode` (binary G-code) for Prusa printers whose profiles use it (MK4, MK3.9,
  MINI, XL, Core One). Bambu Studio also writes `<name>.gcode.3mf`, the file Bambu printers take.
- `<name>.3mf`, the plate as it was sliced: parts in print orientation with their copies. Open it in your
  slicer to check or change anything.
- The estimate: print time, filament in m, cm³ and g, and cost, read from the slicer's output. Values the
  slicer did not report (PrusaSlicer leaves weight and cost out when the filament profile has no density
  or price) are worked out from the filament's density and price and listed under `derived`.
- The profiles that were used, the slicer and its version, and the bed check: each part's size and the
  printer's build volume. A part that does not fit stops with an error before the slicer runs.

### Without a slicer

The tool still writes the 3MF and estimates the filament from the part's volume and surface: the
perimeters (two unless `walls` says otherwise) and top and bottom layers, plus the infill share of the
inside, plus support under overhangs (from `check_printability`'s overhang area). Time comes from typical
flow rates for walls, infill and support, which grow with the layer height and the nozzle, so thicker
layers print faster. For a 20 mm cube this lands within about 15 % of PrusaSlicer, but it doesn't know your printer's
speeds, so the result is marked `"rough": true`. It also says where to get a slicer.

### Pauses and filament changes

With `pause_at` or `color_change_at`, the G-code stops after the last layer below each height, before the
first layer that prints above it: everything up to the height is printed, then the printer waits. A nut
trap or magnet pocket whose top is at 6 mm gets `pause_at: [6]`; `hardware_pocket` says how deep a buried
nut sits (`pause_print_at_depth`).

The commands are the printer profile's own (PrusaSlicer's `pause_print_gcode` and `color_change_gcode`,
OrcaSlicer's `machine_pause_gcode`), else the usual ones for the firmware: `M601` and `M600` on Prusa
printers, `M0` and `M600` on Marlin, `PAUSE` and `M600` on Klipper (which needs those macros in its
configuration), `M400 U1` on Bambu printers. A comment line before each says what it is for. The result
lists each stop with the layer it comes after (`stops`), or why it was skipped (below the first layer, above
the last).

Prusa printers whose profiles write binary G-code get plain `.gcode` instead when there are stops, because
the stops are put into the text. In a Bambu `.gcode.3mf` the plate's G-code and its checksum are updated.

### Reading a G-code file

`inspect_gcode` reads a `.gcode` (or the G-code in a `.gcode.3mf`) from any slicer: the slicer and its
print time, the filament, the layers and layer height, the size and position of what is printed on the
bed (from the first layer on, so the start G-code's purge line is left out), the nozzle and bed
temperatures, the tools used, the fan, and the pauses and filament changes with their heights. With
`printer` or `build_volume` it says whether the print fits the bed (either with the origin at the corner
or in the middle). Of a binary `.bgcode` it reads only the slicer's summary.

## Supported slicers

| Slicer | Found as | Profiles |
| --- | --- | --- |
| PrusaSlicer | `prusa-slicer` on PATH, the AppImage in `~/Applications`, `~/Downloads`, `~/Desktop`, `~/bin` or `~/.local/bin`, `/Applications/PrusaSlicer.app`, `C:\Program Files\Prusa3D\PrusaSlicer` | the vendor bundles it ships (`PrusaResearch.ini`, `Creality.ini`, `Elegoo.ini`, `Voron.ini`, ...), plus those it updated in your user folder |
| OrcaSlicer | `orca-slicer`, the AppImage, `OrcaSlicer.app`, `C:\Program Files\OrcaSlicer` | `resources/profiles/<Vendor>.json` |
| Bambu Studio | `bambu-studio`, the AppImage, `BambuStudio.app`, `C:\Program Files\Bambu Studio` | the same format as OrcaSlicer |
| ElegooSlicer | `elegoo-slicer`, the AppImage, `ElegooSlicer.app`, `C:\Program Files\ElegooSlicer` | the same format as OrcaSlicer |
| CuraEngine (experimental) | `CuraEngine` on PATH, or inside an UltiMaker Cura installation | Cura's machine definitions |

To use one somewhere else, set `OPENFILLET_SLICER` to its program, AppImage, app bundle or installation
folder. Then only that slicer is used.

An AppImage is unpacked once into OpenFillet's cache folder (`~/.cache/openfillet/slicers` on Linux), so it runs
without FUSE and starts quickly the next time.

To install one:

- PrusaSlicer: <https://www.prusa3d.com/page/prusaslicer_424/>, or `sudo apt install prusa-slicer`,
  `flatpak install flathub com.prusa3d.PrusaSlicer`, `brew install --cask prusaslicer`,
  `winget install Prusa3D.PrusaSlicer`.
- OrcaSlicer: <https://github.com/SoftFever/OrcaSlicer/releases>, or `brew install --cask orcaslicer`.
- Bambu Studio: <https://github.com/bambulab/BambuStudio/releases>.
- ElegooSlicer: <https://github.com/ELEGOO-3D/ElegooSlicer/releases>.

Flatpak installs are not found: their programs live in a sandbox. Use the AppImage, or set
`OPENFILLET_SLICER`.

## Printers known by name

These names also work without a slicer, for the bed check and in `check_printability`'s `printer`
parameter (which then checks that printer's build volume):

| Printer | Build volume (mm) |
| --- | --- |
| Prusa MK4 / MK4S | 250 x 210 x 220 |
| Prusa MK3S | 250 x 210 x 210 |
| Prusa Core One | 250 x 220 x 270 |
| Prusa MINI | 180 x 180 x 180 |
| Prusa XL | 360 x 360 x 360 |
| Bambu Lab X1 / X1C / X1E, P1S / P1P, A1 | 256 x 256 x 256 |
| Bambu Lab A1 mini | 180 x 180 x 180 |
| Elegoo Neptune 4 / 4 Pro | 225 x 225 x 265 |
| Elegoo Neptune 4 Plus | 320 x 320 x 385 |
| Elegoo Neptune 4 Max | 420 x 420 x 480 |
| Creality Ender-3 V3, V3 SE, Ender-3 / V2 / S1 | 220 x 220 x 250 |
| Creality Ender-3 V3 KE | 220 x 220 x 240 |
| Creality K1 / K1C | 220 x 220 x 250 |
| Creality K1 Max | 300 x 300 x 300 |
| Voron 0 | 120 x 120 x 120 |
| Voron 2.4 / Trident 250, 300, 350 | 250, 300, 350 square; 230, 280, 330 high |

When a slicer slices, its profile's bed shape and maximum height are used instead.

## 3MF export

`export_file` to a `.3mf` (and the 3MF that slicing saves) keeps what slicers need to set a plate up:

- units in millimetres;
- each object's name;
- its colour and material (from `set_material`), as 3MF base materials;
- an assembly (an `App::Part` or a group) as **one object with several parts**: PrusaSlicer, OrcaSlicer
  and Bambu Studio show it as a multi-part object, each part with its own name, and you can give each
  part its own filament or settings there.

## Safety

Slicing runs a program on your computer, so the tool is careful about which program and what it gets:

- Only slicers found in the places above (or named by `OPENFILLET_SLICER`) are run, by absolute path.
  A program in the projects folder or the document's folder is never run, even if it is on PATH.
- No shell is involved. The arguments are a fixed list. Your text (printer, material) only picks a
  profile from the slicer's own profiles and is never passed on the command line.
- Profiles are written to a temporary folder. Their `post_process` setting (scripts the slicer runs after
  slicing) is always emptied, also in a configuration you give with `config`. In the web app, a `config`
  file must be in the project folder, like every other file a tool reads.
- The slicer runs with a time limit, without a console window on Windows, and is killed (with its child
  processes) on timeout or when you press **Stop**.

Unlike `run_python`, slicing doesn't ask for approval: the program is a slicer you installed, and it can
only read the model and write G-code. MCP clients see the tool as reaching outside the model
(`openWorldHint`).

## Limits

- **Tested here** with PrusaSlicer 2.7 on Linux, with its own profiles (Prusa MK4, MK3S, MINI). OrcaSlicer,
  Bambu Studio, ElegooSlicer and CuraEngine are driven the way their command-line documentation describes
  and are tested against captured output and profile samples, not against the real programs yet. Please
  [say how it went](https://github.com/Amir-Parsian/openfillet/issues/new/choose) if you use them.
- CuraEngine is experimental: it gets the machine definition and a few settings, but not the formulas
  Cura's front end works out for the rest, so expect the G-code to differ from Cura's.
- Copies are laid out in a simple grid. The 3MF and the slicer's own arranging (OrcaSlicer family) do the
  rest; PrusaSlicer slices the plate as laid out.
- Multi-material printing (one filament per part on an AMS, MMU or tool changer) is not set up: the 3MF
  carries each part's material, and you assign filaments in the slicer.
- The rough estimate assumes typical speeds for the layer height and nozzle (at most 12 mm³/s through the
  hot end). It doesn't model travel, cooling pauses, or acceleration.
- Pauses and filament changes are tested with PrusaSlicer 2.7 (MK4). For the other slicers they go in at the
  layer comments those slicers write, checked against samples. The pause leaves the nozzle where the layer
  ended unless the printer's pause command parks it (Prusa's `M601` and most Klipper `PAUSE` macros do; a
  plain Marlin `M0` doesn't). The print time the slicer reported doesn't include the wait.
- `inspect_gcode` reads the moves' end points: arcs (`G2`/`G3`) count by where they start and end, so the size
  can be a little small for a round part. It does not compute a print time of its own.
