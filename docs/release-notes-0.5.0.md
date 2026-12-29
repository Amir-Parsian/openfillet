OpenFillet 0.5.0 works on whole assemblies, explores design variants and reads more from a finished part. It is also
the first release that AI agents can find in the official MCP Registry. The copilot has 104 tools, up from 100 in
0.4.0.

## Assemblies

- **Mass properties.** New tool `assembly_properties`: the mass, centre of gravity and inertia tensor of an assembly
  (about its centre of gravity, a point or an axis), the principal moments and axes, and each part's degrees of
  freedom: grounded, held, floating or free.
- **Editing parts.** New tool `edit_part` removes a part with its joints, replaces it with another object or file
  while keeping its joints, grounds or ungrounds it, moves it and renames it.
- **Patterns of parts.** New tool `pattern_part` makes linear, grid and circular patterns of a part, held to the
  original.
- **Hole alignment.** `check_interference` takes `holes`: it finds holes in touching parts that are offset or of
  different sizes.

## Design variants

- `run_variants` sweeps a list of `values`, or a grid of two parameters (`parameter2`, `values2`). `table_file` adds
  variants from a CSV file and `remove` deletes stored ones.
- `limits` (such as `mass_g<=50`) and `best` judge the variants. Each variant is measured for surface area and
  centre of volume too and compared with the original (`change_percent`), and `report` writes the results to .csv or
  .md.
- New tool `goal_seek`: the value of one parameter that makes the mass, volume, area or a size hit a target.

## Feature recognition

`recognize_features` now says what kind of part it is (turned, sheet metal, plate, prismatic or freeform) and what
stock it comes from (round bar, plate, sheet or block). It gives the profile of a turned part (diameters along the
axis, grooves, chamfers and tapers), the thickness and bends of sheet metal, and the material around each hole, with
a note when a wall is thin. New options:

- `pull` and `min_draft` find faces without enough draft, and undercuts.
- `mate` checks which holes line up with a mating part's, which are misaligned, and whether the sizes make a fastening.
- `datum` gives hole positions from the bounding box corner or centre.
- `face` tells which feature a face belongs to, and `only` looks for some kinds of feature.
- `report` writes the feature list to .csv or .md.

## Easier for AI agents to find

- OpenFillet is listed in the [official MCP Registry](https://registry.modelcontextprotocol.io) as
  `io.github.Amir-Parsian/openfillet-freecad`, so a search there for "freecad" or "cad" finds it, as do the MCP
  catalogs that copy the registry.
- The MCP server's instructions now open with when to use it (designing parts, STEP and STL files, drawings, 3D
  printing, CNC, FEM). Clients that load tools on demand show this text to the model first.
- Eleven short tool descriptions now say more about what they act on (`fillet`, `chamfer`, `loft`, `sweep`,
  `create_body`, `get_selection` and others).

## Upgrade

Run the installer again, or:

```bash
pipx upgrade openfillet
```

With uv: `uv tool upgrade openfillet`. If you installed the FreeCAD add-on, update it in the Addon Manager.

The [changelog](https://github.com/Amir-Parsian/openfillet/blob/v0.5.0/CHANGELOG.md) has every change. New to
OpenFillet? Start with the [README](https://github.com/Amir-Parsian/openfillet#install-and-start).
