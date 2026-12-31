# Printability and manufacturability checks

Two tools look at a part the way a print shop or a machinist would and report what is likely to go wrong:

- `check_printability`: 3D printing, FDM (filament) or SLA (resin), with a suggested print orientation.
- `check_manufacturability`: 3-axis CNC milling, sheet metal, or injection moulding.

Both are **heuristics on the geometry**. They find common design mistakes early: a sharp pocket corner
no end mill can cut, a ceiling that needs support, a hole that is not a drill size. They don't replace a
slicer, a CAM simulation or a conversation with whoever makes the part. They don't know your printer's
cooling, your material, your fixturing or your tool holder. Every result carries a note that says so.

## Using them

In chat, ask in your own words:

- *"Check this bracket for FDM printing and fix what would fail."*
- *"Can this be milled on a 3-axis machine with a 6 mm end mill? Fix the corners."*
- *"Check the enclosure for injection moulding, pulled along +Z."*
- *"Is the bent plate OK as 2 mm sheet metal?"*

When you ask for a part designed for printing, milling, sheet metal or moulding, the copilot runs the
check, fixes the problems and then the warnings, and runs the check again. It tells you about any warnings
it leaves, and it doesn't promise that a part will print or machine.

In the web app, select a part and click **Printability** or **Machinability** in the ribbon's Inspect
group, choose the process (and the nozzle, tool or pull direction), and click **Check**. Searching for "3d print" or "cnc" with Ctrl+K writes a starter request for the copilot.
The results panel opens under the 3D view and shows:

- the verdict and a one-line summary;
- the parameters the check used;
- the suggested orientation (printing) or the setups needed (milling);
- the issues, worst first. Click an issue to show its faces and edges in orange in the 3D view. **Zoom to
  it** turns the view so the faces are visible, which matters for undersides. Each issue also shows the
  measured value, the limit and a suggested fix;
- every check that ran, and why any check was skipped;
- **Ask the copilot to fix these**, which sends the issues to the chat.

The panel marks itself out of date when the model changes. Run the check again to refresh it.

## The result

Both tools return the same structure:

```json
{
  "check": "printability", "object": "Body", "label": "Bracket", "process": "FDM",
  "verdict": "warn",
  "summary": "Can be made by FDM printing with care: 2 warnings in 8 checks.",
  "counts": {"error": 0, "warning": 2, "info": 0},
  "parameters": {"max_overhang_angle": 45, "min_wall": 0.8, "...": "..."},
  "issues": [
    {"id": 1, "check": "bridge", "severity": "warning",
     "message": "Face7 bridges 20 mm, longer than 10 mm",
     "value": 20, "limit": 10, "unit": "mm",
     "faces": ["Face7"], "edges": ["Edge21", "Edge22"], "location": [20, 10, 10],
     "fix": "Add a support under it, shorten the span, or add an arch or 45° chamfers."}
  ],
  "checks": [{"check": "bridge", "title": "Bridges (up to 10 mm)", "status": "warn", "detail": ""}],
  "note": "Heuristic checks on a tessellated model: ..."
}
```

- **verdict**: `fail` if there is any error, `warn` if there are only warnings, otherwise `pass`.
- **severity**: `error` (will not work as modelled), `warning` (works only with extra effort such as
  support, another setup or a special tool, or is risky) or `info` (worth knowing, not a problem).
- **faces / edges**: names as in `get_topology` and in the 3D view (`Face1` is the shape's first face).
  Meshes have no named faces, so they get none.
- **value / limit / unit**: what was measured and the limit it was compared with (`mm`, `deg`, `mm3`,
  `ratio`).
- **count**: present when alike findings were merged, for example "20 holes ⌀3 mm are 30 mm deep". A check
  lists at most 8 issues, followed by an info line that says how many more there are.

## How the geometry is read

The part is tessellated in document coordinates (the same placement the 3D view shows). The deflection is
about 0.05 % of the part's size, and the tessellation is coarser for parts that would need more than about
60,000 triangles. Each triangle remembers its B-rep face. The checks also read the exact geometry FreeCAD
knows:

- cylinder faces: radius, axis, angular span, and whether they are holes (concave) or pins/bosses (convex).
  Split halves of one hole are merged.
- edges: their adjacent faces, and whether they are concave (an inside corner) or convex. This is decided
  from the direction into each face at the edge's midpoint.
- inner shells of solids (enclosed voids), and whether the shape is valid and closed.

Distances are measured by casting rays through the triangles, using a bounding-volume hierarchy in plain
Python. A typical part takes 0.1 to 1 second. A 30,000-facet STL takes under 2 seconds.

**Wall thickness** (used by every process): from about 2,500 points spread evenly over the surface, a
ray goes inward along the reversed surface normal to the first surface it hits. The result counts as a
wall only if the opposite surface faces back within about 20° of the ray. Otherwise the ray crossed a
wedge, for example near a 45° chamfer or a knife edge. Wedges are reported as `info` ("Sharp 45° edge
between Face3 and Face8"), not as thin walls. Limits of this method:

- It samples points, so a thin spot smaller than the sample spacing can be missed.
- Thickness along the normal is not the largest inscribed sphere. Ribs and fillets can read differently
  from what a slicer sees.

## 3D printing: `check_printability`

Parameters and defaults:

| parameter | FDM | SLA |
|---|---|---|
| `build_direction` | `+Z` (as modelled); `auto` checks in the best orientation found | same |
| `nozzle_diameter` | 0.4 mm | not used |
| `min_wall` | 2 × nozzle (0.8 mm) | 0.6 mm |
| `max_overhang_angle` (from vertical) | 45° | 60° |
| `max_bridge` | 10 mm | not used |
| `min_feature` (hole/pin ⌀) | 2 mm | 0.5 mm |
| `build_volume` | 220 × 220 × 250 mm | 145 × 145 × 185 mm |

These are generic defaults. Set them to your printer's values, or give `printer` ("Prusa MK4", "Bambu Lab
P1S", "Elegoo Neptune 4 Plus", ...) to check that printer's build volume. The printers known by name are
listed in [docs/printing.md](printing.md#printers-known-by-name), which also covers slicing the part once it
passes.

The check says what is wrong with the part as it stands. `plan_print` goes on from there: it compares the
orientations by print time and filament as well as support, picks the slicer settings for a goal, and
turns each overhang into a design change with what it would save. See
[docs/print-design.md](print-design.md).

A face at the limit is within it: a 45° chamfer under a ledge is not an overhang.

| check | method | severity |
|---|---|---|
| Closed solid / closed, manifold mesh | Solids: number of solids, open shells, `isValid`. Meshes: holes (not a solid), non-manifold edges, self-intersections (only for meshes up to 200,000 facets), inward-pointing facets, separate pieces. | error; separate solids or pieces are info |
| Fits the build volume | The footprint seen from above is the convex hull of the vertices, turned in 5° steps to find the smallest bounding rectangle. The footprint and the height are compared with the build volume, and the part may be turned on the bed. | error |
| Overhangs | Every triangle that faces down more steeply than the limit (angle from vertical = asin(−n·up)). Triangles lying on the bed are not overhangs. One issue per face, with its area and worst angle. In FDM, short bridges and horizontal holes no wider than `max_bridge` are left out, because they print without support. | warning |
| Bridges (FDM) | A flat ceiling is a face that points straight down and is above the bed. It is held by the edges where a wall goes down from it. If it is held on opposite sides, its span is measured across from the point farthest from all holding edges. Spans longer than `max_bridge` are reported. | warning |
| Nothing starts in mid-air (islands) | Local lowest points or flat lowest areas of the vertex graph that face down and are not on the bed. A slicer would start printing them in mid-air. The bottom of a cup faces up, so it is not an island. | warning |
| Wall thickness | Ray method above. Errors are walls thinner than the nozzle (FDM) or half of `min_wall` (SLA). | error / warning; wedges are info |
| Small holes and pins | Full cylinders (holes and pins) with a diameter below `min_feature`. | warning (skipped for meshes) |
| Trapped volumes | Enclosed voids (inner shells). In SLA, uncured resin stays trapped inside them. In FDM they print as closed voids. | SLA error, FDM info (skipped for meshes) |

**Orientation.** The check compares the six axis directions with "largest flat face down" for the three
largest flat faces, when those point in other directions. For each orientation it estimates:

- the overhang area;
- the support volume: the projected overhang area times the distance straight down to the part or the bed;
- the bed contact area, the number of islands and the height;
- whether the part fits the build volume.

Candidates are ranked in this order: fits the build volume, needs less support, has less overhang area, has
fewer islands, has more bed contact, is lower. `suggested_orientation` gives the best candidate and the
reasons, for example "Print with -Z up: support about 0 mm³ instead of 4000 mm³". It also gives the
`rotation` (axis and angle) that turns the part into that orientation. If no orientation is clearly
better, it says so. `orientations` lists all the candidates. With `build_direction: "auto"`, the checks
run in the best orientation.

Limits:

- Support volume is a rough estimate. It is useful for comparing orientations, not for estimating cost.
- Bridge spans and islands are judged from the geometry alone. Real bridging depends on material, cooling
  and speed.
- Only fully enclosed voids count as trapped volumes. A cup that opens toward the build plate (suction
  during SLA peeling) is not detected.
- Orientations are limited to the candidates listed above. The check does not search arbitrary angles.
- Meshes are checked as they are. Mesh faces have no names, and there are no cylinders to measure holes
  with.

## CNC milling: `check_manufacturability` with `process: "cnc_milling"`

Parameters and defaults: `tool_diameter` 6 mm (the smallest end mill you want to use), `setups` all six
axis directions (the directions the tool may come from, one per setup), `max_depth_ratio` 4, `min_wall`
1.0 mm.

**Reachability.** About 1,200 points are spread over the surface. From each point a ray is cast along each
of the six axis directions. The point is reachable from a direction if the ray escapes the part and the
surface does not face away from the tool. A face counts as reachable from a direction when at least half
of its points are. Flat faces on the part's bounding box are the faces of the raw stock block, so they
need no setup of their own.

| check | method | severity |
|---|---|---|
| Every face reachable (undercuts) | Faces with points no direction reaches are undercuts. Faces reachable only from directions outside `setups` get a warning that names the direction. `setups_needed` lists a small set of directions that reach everything reachable (greedy, allowed directions first). | error (undercut) / warning |
| Internal corners fit the tool | Concave straight edges parallel to a tool direction, with both walls parallel to it and reachable from it, are sharp vertical inside corners. An end mill leaves its radius there. These are errors, or warnings if the corner could be cut from the side in another setup. Concave corner fillets (partial cylinders along a tool direction) with a radius below the tool radius are errors. The fix suggests a radius 10 % larger than the tool radius. | error / warning |
| Standard drill sizes | Every full concave cylinder is a hole. Its diameter is compared with ISO tap drills, ISO 273 clearance holes (close, normal, loose), counterbore diameters and stock jobber drills (0.1 mm steps from 0.5 to 13 mm, 0.5 mm steps to 20 mm). Holes larger than 20 mm are not checked. The fix names the nearest sizes. | warning |
| Pocket and hole depth | Holes deeper than `max_depth_ratio` × diameter. Pockets are flat floors facing a tool direction and walled in on at least half of their boundary. A pocket's depth is measured to the top of its walls. Its width is measured across the floor from the point farthest from the walls. Pockets narrower than the tool are errors. Pockets deeper than `max_depth_ratio` × width are warnings. | error / warning |
| Wall thickness | Ray method above. Walls under half of `min_wall` are errors. | error / warning |

Limits:

- Reachability is a line-of-sight test with an infinitely thin, infinitely long tool. It ignores tool
  diameter, flute length, holder and spindle clearance, so a deep narrow slot can look reachable.
- Only the six axis directions are considered. There is no 4th or 5th axis and no tilted setups.
- The stock is assumed to be the bounding box. A part cut from a casting or a profile is judged as if
  every non-stock face had to be machined.
- Pocket width is the width at the floor's widest point. It is not the narrowest gap a tool has to pass.
  Pockets with islands or several levels are judged level by level.
- "Standard" means the tables built into the copilot. Your shop may have other sizes, or ream or
  helically mill holes.

Once the part passes, `generate_toolpaths` with the same `tool_diameter` makes the G-code
([docs/cam.md](cam.md)).

## Sheet metal: `process: "sheet_metal"`

The sheet thickness is the most common wall thickness, unless you give `sheet_thickness`.
`min_bend_radius_ratio` defaults to 1 (inner radius at least 1 × the thickness).

| check | method | severity |
|---|---|---|
| Uniform sheet | At least 60 % of the measured wall samples should be within 5 % of the thickness. | warning |
| Bend radius | A bend is a concave partial cylinder with a coaxial convex partial cylinder one thickness larger. Its inner radius is compared with `min_bend_radius_ratio` × thickness. | warning |
| Hole size | Holes through the sheet (length about equal to the thickness) smaller than the thickness. | warning |
| Hole distances | The distance from each hole to the nearest face that does not touch the hole. It should be at least 2 × thickness from edges and other holes, and 2.5 × thickness + bend radius from bends. | warning |

Limits:

- These are common rules of thumb. Your fabricator's rules depend on material, tooling and process
  (laser, punch, brake).
- Flat patterns, bend reliefs, K-factors and grain direction are not checked from the geometry alone. For
  parts made with the `sheet_metal` tool, the check also reads their description: flange lengths, bend
  reliefs and cutouts near bends ([sheet-metal.md](sheet-metal.md#manufacturability)).

## Injection moulding: `process: "injection_molding"`

Parameters: `pull_direction` (default `+Z`), `min_draft` 1°, `min_wall` 0.8 mm.

| check | method | severity |
|---|---|---|
| Draft | Faces with more than 1 mm² or 2 % of their area within `min_draft` of parallel to the pull direction. Their smallest draft is reported. | warning |
| Undercuts | Reachability along the pull direction and against it, for a two-part mould. Faces neither half reaches need side actions or inserts. | warning |
| Wall thickness, even walls | Ray method above. The check also warns when the 95th-percentile wall is more than 2.5 × the median wall, because thick sections sink and warp. | error / warning |

Limits:

- The parting line is not computed. Faces are judged only by the pull direction.
- Gate position, flow length, ribs-to-wall ratios, bosses and shrinkage are not checked.

## Where the code is

- `openfillet/tools/dfm.py`: the checks, in plain Python. They work on triangles and face data and are
  tested without FreeCAD (`tests/test_dfm.py`).
- `openfillet/tools/dfm_tools.py`: reads FreeCAD shapes and meshes into that form, and registers the two
  tools.
- `openfillet/tools/standards.py`: drill and hole size tables (`standard_hole`, `nearest_drills`).
- `openfillet/web/static/dfm.js` and `dfm.css`: the results panel. The ribbon commands are in `ribbon.js`.
  Orange highlighting uses the viewer's `setMarks` and `fitMarks`.
- `tests/freecad/test_dfm_freecad.py`: one part that breaks each rule and one that doesn't, built in
  real FreeCAD.
