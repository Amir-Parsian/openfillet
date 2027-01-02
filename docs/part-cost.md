# Manufacturing cost estimates

`estimate_cost` gives a rough price for making a part, per part and per batch, with where the money
goes: material, machine time, setup. It is an estimate, not a quote. It shows whether a part costs
a few euros or a few hundred, how much of the first part's price is setup and programming, and which
process or material is cheaper. A real price depends on the shop, the tolerances, finishes,
inspection and the market. (This page is about making parts; [cost.md](cost.md) is about the cost
of the language model.)

## Asking for it

- *"What would this bracket cost to mill in aluminium, 1, 10 and 100 off?"*
- *"Is it cheaper to print it in PETG?"*
- *"Price the enclosure as laser-cut, bent 1.5 mm steel."*
- *"What does this shaft cost turned in stainless?"* (`cnc_turning`)
- *"Our machine rate is 85 €/h and a setup costs 60 €: estimate again."* (`rates`; to keep them, `shop_rates`)
- *"Which is cheapest for this part at 1, 10 and 100: printing or milling?"* (`process: compare`)
- *"What would 50 of this gearbox cost, and which parts cost the most?"* (`estimate_assembly_cost`)

The tools are in the on-request group `costing`; the assistant loads it when asked about cost.

## Processes

`process` is `fdm`, `sla`, `metal_printing`, `cnc`, `cnc_turning`, `sheet_metal` or `injection_molding`. With `auto` (the
default) it is `sheet_metal` for a part made with `sheet_metal` or unfolded with
`unfold_sheet_metal`; for a part whose material is a metal, `sheet_metal` when it is a flat plate,
`cnc_turning` when it is a turned part and `cnc` otherwise (all below); and `fdm` for the rest. The result says which process it chose and why.

**FDM printing.** Filament and time come from the rough model `slice_for_print` uses without a
slicer: shell, infill (`infill_percent`, default 15 %) and supports (`support_percent` of the part's
volume), at the part's height as modelled. When the part has been sliced, pass the slicer's numbers
(`print_time_h`, `filament_g`) and they are used instead. After `slice_for_print` sliced one part
with a slicer, its time and filament (per copy) are used without being passed, while the part's
shape is unchanged; the result says so. Per part: filament x price + print time x
`printer_rate` + `print_post`; per batch: `print_setup`.

**SLA printing.** Resin = volume x (1 + `support_percent`) x 1.15 g/cm³ x `resin_price`; time = layers
(height / `sla_layer_height`) x `sla_seconds_per_layer`, one part per build, at `sla_printer_rate`.

**Metal printing.** Laser powder bed fusion of a metal part, one part per build, as modelled
(height along Z). Powder = volume x (1 + `metal_support_percent`) x density x the powder price;
time = that volume / `metal_build_rate` plus layers (height / `metal_layer_height`) x
`metal_recoat_seconds`, at `metal_printer_rate`; per part `metal_post` (cutting off the plate,
supports, blasting); per batch `metal_build_setup` (build preparation, powder, stress relief).
Powder prices, EUR per kg (gas-atomised, indicative, late 2025): aluminium 70 (7075: 90), stainless
steel 50, steel 60, titanium 300, copper 90. The part comes as printed: faces that fit or seal need
machining, not counted.

**CNC milling.** From a block: the stock is the part's bounding box plus `stock_allowance` on each
side, bought at the material's price. Cutting time = the removed volume / the roughing rate plus the
surface area / the finishing rate of the material class; machine time adds `handling_minutes` per
setup and is charged at `machine_rate`. Setups are counted from the directions a cutter reaches: the
surface is sampled as in `check_manufacturability`, a ray from each point along each axis tells which
of the six directions reach it, faces of the raw block are left out, and the fewest directions that
reach every point are the setups. When more than 2 % of the surface is reached along no axis, one
angled setup (4/5-axis or a fixture) is added. Holes add drilling time: the holes
`recognize_features` finds, each `hole_seconds` (twice with a counterbore or countersink) plus its
depth at the drilling feed of the material class, and `tap_seconds` for each thread the hole or
thread tool recorded (`details.drilling`). Per batch: `programming` plus `setup_cost` per setup.
When the part has toolpaths, `generate_toolpaths`' time replaces the rough cutting time (handling per
setup is still added): it is used by itself after `generate_toolpaths` ran on the part in this
session, while the shape is unchanged, or pass it as `machining_time_min` (its `time_s` / 60). It covers only the setups that
have toolpaths (`generate_toolpaths` mills from the top) and leaves out acceleration, so the machine
takes somewhat longer.

**CNC turning.** For round parts (shafts, pins, bushes, spacers, flanges), turned from round bar on a
CNC lathe. The turning axis is found from the faces: cylinders, cones, tori and surfaces of
revolution on one axis, spheres centred on it, and flat faces square to it whose outer edge is
circles about it (faced ends and shoulders) are turned; the axis that turns the most surface is
taken. A part is a turned part when that is 60 % of its surface or more; `cnc_turning` refuses other
parts, saying how much is turned. The bar is the next stocked size up from the largest diameter
plus `bar_allowance` (3 to 200 mm in the usual steps, above that the next 10 mm), the part's length
plus `part_off_mm` long, bought at the material's price. Turning time = the removed volume / the
roughing rate plus the turned surface / the finishing rate of the material class, plus `bar_minutes`
per part, at `lathe_rate`; after `generate_lathe_program` ([turning.md](turning.md)), that program's time counts instead,
in the same session while the shape is unchanged. The faces that are not turned (flats, cross and off-axis holes, keyways)
are grouped into features by shared edges; when there are any, they are milled in a second setup:
their surface / the milling finishing rate plus `feature_minutes` per feature, plus
`handling_minutes`, at `machine_rate`, and one `setup_cost` per batch. Per batch:
`turning_programming` and `turning_setup`. `details` has the bar size and length, the largest
diameter, the length along the axis, the axis, the turned share and the features.

**Sheet metal.** From the flat pattern: laser time = cut length (every edge of the flat pattern,
outline and cutouts) / the cutting speed for the thickness and material, plus `pierce_seconds` per
contour, at `laser_rate`; bending = bends x `bend_cost`; sheet = the flat pattern's bounding rectangle
plus `nesting_scrap_percent`, x thickness x density x price. Per batch: `laser_setup`, plus
`bend_setup` for each different bend angle. A `sheet_metal` part with forms adds forms x `form_cost`
per part and `form_setup` per kind of form per batch; self-clinching hardware adds fasteners x
`hardware_cost` per part.

A flat plate needs no flat pattern: a part of constant thickness whose faces are all either flat
across the thickness or run straight through it (the outline and holes cut square, no chamfers or
countersinks), at most 25 mm thick and a quarter of its shorter side, is laser cut from plate the
same way with no bends (`details.cut_from: plate`).

**Injection moulding.** A mould made for the part, opening along `pull_direction` (default `+Z`), and
a press. Default quantities 100, 1000 and 10000.

- *Mould* = `mould_base` + the mould plate (the part's footprint across the pull plus 75 mm on each
  side) x `mould_plate_rate` + toolmaker hours (`cavity_hours` + `hours_per_face` x the part's faces,
  a measure of its complexity) x `toolmaker_rate` + `side_action_cost` for each slide or lifter.
  Side actions are counted from the undercuts as `check_manufacturability` finds them: faces the two
  mould halves don't reach, grouped by the fewest side directions that do. With `cavities` above 1
  the plate grows by 60 % and the toolmaker hours by 70 % per extra cavity, and each cavity has its
  own side actions.
- *Cycle* = `cycle_overhead_s` + `cooling_factor` x wall² (the nominal wall: the median of the wall
  thickness samples), for `cavities` parts a shot, at the press rate `press_rate` + `press_rate_per_t`
  x the clamp force (projected area x cavities x `clamp_t_per_cm2`).
- *Material* = volume x (1 + `runner_percent`) x density x the pellet price.
- Per batch: the mould and `molding_setup`. The mould is paid once: `repeat_batches` gives the
  batches without it, for repeat orders. `details` has the mould cost, toolmaker hours, side actions,
  wall, cooling and cycle time, projected area, clamp force and shot weight.

## Surface finishes

`finish` adds a finish over the whole surface of the part, with any process: per part the surface
area x the price per dm², per batch the finishing shop's set-up charge. `finish_price_per_dm2` and
`finish_setup` replace the table's prices with your shop's. `details.finish` has the area and prices.
Indicative prices of European finishing shops, late 2025, for small batches:

| Finish | Per dm² | Set-up per batch | For |
|---|---|---|---|
| `anodize` (Type II, clear or dyed) | 0.6 | 60 | aluminium |
| `hard_anodize` (Type III) | 1.5 | 100 | aluminium |
| `powder_coat` | 0.5 | 50 | metals |
| `paint` (wet spray, primer and top coat) | 0.6 | 40 | any material |
| `zinc_plate` (electroplated, passivated) | 0.3 | 40 | steel, cast iron |
| `nickel_plate` (electroless) | 0.8 | 60 | steel, copper alloys, aluminium |
| `passivate` | 0.2 | 40 | stainless steel |
| `bead_blast` | 0.3 | 30 | metals |

A finish that does not suit the material is refused (anodising steel, say).

## Material and price

The material is the one given, else the part's own, else PLA (FDM), aluminium 6061 (CNC), steel
S235 (sheet metal) or ABS (moulding); the result says which. The density comes from the
[material library](materials.md), the price per kg from a small table in `openfillet/tools/costing.py`, or
from `price_per_kg`:

| Material | Price |
|---|---|
| Aluminium 6061-T6 | 7 |
| Aluminium 6082-T6 | 6 |
| Aluminium 7075-T6 | 14 |
| Structural steel S235 | 1.6 |
| Structural steel S355 | 1.9 |
| Carbon steel 1018 / C15 | 2.2 |
| Stainless steel 304 | 6 |
| Stainless steel 316 | 8 |
| Brass C36000 (free-cutting) | 9.5 |
| Copper C11000 (Cu-ETP) | 12 |
| Titanium Ti-6Al-4V (Grade 5) | 45 |
| Grey cast iron EN-GJL-250 | 2.5 |
| PLA | 22 |
| PETG | 24 |
| ABS | 22 |
| ASA | 30 |
| Nylon PA12 | 60 |
| Polycarbonate (PC) | 35 |
| Acetal POM-C (copolymer) | 12 |
| PEEK | 160 |
| Oak (white) | 4 |
| Pine (Scots) | 1.2 |
| MDF | 0.8 |

EUR per kg: stock (bar and plate, cut to size) for metals, wood, POM and PEEK, 1 kg spools for the
printing plastics; SLA resin is `resin_price`. Other materials of the library use a typical price for
their category (aluminium 7, steel 1.8, stainless steel 7, copper alloys 10, titanium 45, cast iron 2.5,
plastics 25, wood 2), and the result says so and asks for `price_per_kg`: an alloy steel, a 2024
aluminium or a PEI costs more than its family's typical price. Nickel alloys, magnesium, zinc, lead,
tungsten, rubber, composites, ceramics and concrete have no typical price: the estimate needs
`price_per_kg`. These are indicative small-quantity prices, late 2025, from the public price lists of
European metal and plastics stockholders and filament makers; they move with the market.

Machining rates follow the nearest class: nickel alloys are cut like titanium, magnesium and zinc like
aluminium, lead and tungsten alloy like steel, laminates like plastics. Ceramics, glass, concrete and
rubber are not estimated as machined parts.

Injection moulding uses pellet prices (moulding grades in 25 kg bags, EUR per kg, indicative European
prices, late 2025): ABS 2.6, PLA 3, PETG 3, ASA 3.5, PA12 9, PC 4, POM 3, PEEK 95; other plastics
3.5, the price of a commodity plastic, with a note that asks for `price_per_kg` (PEI, PPS or a
glass-filled nylon cost several times that). Metals are not moulded (die casting is not modelled).

## Rates

Every rate is a parameter: pass the ones to change in `rates`, e.g. `{"machine_rate": 85}`. The result
lists the rates it used.

**Markup.** With `markup_percent` above 0 the estimate becomes a selling price: that share of every
per-part and per-batch cost is added as a `markup` item (on an assembly, to each batch's total; the
parts' own costs stay at cost). Keep it in `shop_rates` to apply it to every estimate.

**Your shop's rates.** `shop_rates` keeps your own rates, material prices per kg and currency in
`shop-rates.json` in the project folder, for every estimate there (`estimate_cost`,
`estimate_assembly_cost`, and so the cost columns of `bill_of_materials`): *"Our machine rate is 85
CHF an hour and aluminium costs 9 CHF a kilo: use that from now on."* A call's own `rates`,
`price_per_kg` and `currency` still win; results made with the file say `shop_rates`. With no
arguments it shows what is set; `reset_rates` sets rates back to the default, a price left out
removes that material's price, `clear` removes the file. The file is plain JSON
(`{"currency": "CHF", "rates": {"machine_rate": 85}, "prices_per_kg": {"Aluminium 6082": 9}}`), so it
can be shared or kept under version control; a file with unknown rates or bad values is refused
with what is wrong.

| Rate | Default | Meaning |
|---|---|---|
| `printer_rate` | 3 | FDM printer time, per hour (machine, power, wear) |
| `sla_printer_rate` | 5 | SLA printer time, per hour |
| `infill_percent` | 15 | FDM infill density, % |
| `layer_height` | 0.2 | FDM layer height, mm |
| `support_percent` | 10 | support allowance: FDM support volume / SLA extra resin, % of the part's volume |
| `sla_layer_height` | 0.05 | SLA layer height, mm |
| `sla_seconds_per_layer` | 10 | SLA time per layer, s |
| `resin_price` | 60 | SLA resin, per kg |
| `print_setup` | 10 | printing: preparing the job and taking parts off, per batch |
| `print_post` | 1 | printing: removing supports and cleaning, per part (SLA: washing and curing too) |
| `metal_printer_rate` | 80 | metal printer time, per hour (machine, gas, operator share) |
| `metal_build_rate` | 12 | metal printing: melting rate, cm^3 of part and supports per hour |
| `metal_layer_height` | 0.04 | metal printing layer height, mm |
| `metal_recoat_seconds` | 8 | metal printing: spreading one layer of powder, s |
| `metal_support_percent` | 30 | metal printing: supports, % of the part's volume |
| `metal_build_setup` | 150 | metal printing: preparing the build, powder handling and stress relief, per batch |
| `metal_post` | 25 | metal printing: cutting off the plate, removing supports, blasting, per part |
| `stock_allowance` | 3 | CNC: stock added to each side of the bounding box, mm |
| `machine_rate` | 60 | CNC machine time, per hour, with the operator |
| `setup_cost` | 40 | CNC: one setup (fixturing, zeroing, first-off check), per setup per batch |
| `programming` | 60 | CNC: CAM programming, per batch |
| `handling_minutes` | 2 | CNC: loading and unloading, per part per setup, minutes |
| `hole_seconds` | 15 | CNC: one hole's positioning, spot drilling and retracts, s (and again for a counterbore or countersink) |
| `tap_seconds` | 20 | CNC: tapping one threaded hole, s |
| `lathe_rate` | 55 | CNC lathe time, per hour, with the operator |
| `turning_setup` | 35 | turning: one lathe setup (jaws or collet, tools, first-off check), per batch |
| `turning_programming` | 30 | turning: programming, per batch |
| `bar_allowance` | 1 | turning: added to the largest diameter before rounding up to a bar size, mm |
| `part_off_mm` | 3 | turning: bar length per part for facing and parting off, mm |
| `bar_minutes` | 0.5 | turning: feeding the bar, parting off and unloading, per part, minutes |
| `feature_minutes` | 1 | turning: milling or drilling one feature that is not turned (a flat, cross or off-axis hole, keyway), per part, minutes, besides its surface |
| `laser_rate` | 90 | laser cutter time, per hour |
| `pierce_seconds` | 1 | laser: time to pierce each contour, s |
| `laser_setup` | 20 | laser: loading the program and the sheet, per batch |
| `bend_cost` | 0.5 | press brake: one bend on one part |
| `bend_setup` | 30 | press brake: tooling and the first bend of each angle, per batch |
| `form_cost` | 0.3 | forming: one form (emboss, rib, louvre, extruded hole) on one part |
| `form_setup` | 25 | forming: setting up the form tool for each kind of form, per batch |
| `hardware_cost` | 0.25 | hardware: buying and pressing in one self-clinching fastener |
| `nesting_scrap_percent` | 20 | sheet: material lost around the parts when nesting, % |
| `sheet_width` | 1250 | sheet: stock sheet width, mm (assemblies nest their sheet metal parts on it) |
| `sheet_length` | 2500 | sheet: stock sheet length, mm |
| `nest_gap` | 5 | sheet: gap between nested parts and to the sheet's edge, mm |
| `markup_percent` | 0 | your margin on top of every cost, % (0: the estimate is a cost, not a selling price) |
| `assembly_rate` | 40 | assembly: fitting labour, per hour |
| `fit_seconds` | 60 | assembly: time to fit one part, s (a screw, nut, washer, pin or insert: a third of it) |
| `mould_base` | 2000 | mould: base (plates, ejectors, sprue bushing), per mould |
| `mould_plate_rate` | 0.06 | mould: added per mm^2 of mould plate (the part's footprint + 75 mm each side) |
| `toolmaker_rate` | 70 | mould: toolmaker time, per hour |
| `cavity_hours` | 30 | mould: hours to machine, spark-erode and polish a simple cavity |
| `hours_per_face` | 0.8 | mould: hours added per face of the part (its complexity) |
| `side_action_cost` | 1500 | mould: one slide or lifter for an undercut, per cavity |
| `cavities` | 1 | mould: cavities, parts per shot (a whole number) |
| `molding_setup` | 150 | moulding: mounting the mould, purging and first-off check, per batch |
| `runner_percent` | 10 | moulding: sprue and runner material, % of the part (cold runner) |
| `cooling_factor` | 2 | moulding: cooling time, s per mm^2 of wall thickness squared |
| `cycle_overhead_s` | 6 | moulding: injecting, opening and ejecting, s per shot |
| `clamp_t_per_cm2` | 0.5 | moulding: clamp force per cm^2 of projected area, tonnes |
| `press_rate` | 30 | moulding: press rate with the operator share, per hour, before tonnage |
| `press_rate_per_t` | 0.12 | moulding: press rate added per tonne of clamp force, per hour |

Milling rates by material class, conservative values for a 3-axis machining centre with solid
carbide end mills (from tooling makers' cutting data, lowered for small parts):

| Class | Roughing, cm³/min | Finishing, cm²/min |
|---|---|---|
| aluminium | 25 | 30 |
| copper alloy | 15 | 25 |
| plastic | 30 | 40 |
| wood | 60 | 60 |
| steel | 8 | 15 |
| cast iron | 8 | 15 |
| stainless steel | 4 | 10 |
| titanium | 2 | 6 |

Drilling feed along the hole, mm/min: aluminium 400, copper alloy 300, plastic 400, wood 600, steel
150, cast iron 150, stainless steel 80, titanium 50.

Turning rates by material class, conservative values for a 2-axis CNC lathe with carbide inserts
(from insert makers' cutting data, lowered for small diameters, interrupted cuts and finishing):

| Class | Roughing, cm³/min | Finishing, cm²/min |
|---|---|---|
| aluminium | 60 | 60 |
| copper alloy | 40 | 50 |
| plastic | 50 | 60 |
| wood | 60 | 60 |
| steel | 20 | 30 |
| cast iron | 20 | 30 |
| stainless steel | 10 | 20 |
| titanium | 4 | 10 |

Laser cutting speeds for mild steel, mm/min by thickness (fibre laser, 3 to 6 kW, rounded down from
makers' published data): 0.5 mm 20000, 1 mm 12000, 2 mm 6000, 3 mm 4000, 4 mm 3000, 5 mm 2400, 6 mm 2000, 8 mm 1400, 10 mm 1000, 12 mm 800, 15 mm 600, 20 mm 400. Stainless steel x 0.8, aluminium x 0.9, copper alloys and
titanium x 0.5; above 20 mm the speed falls in proportion to the thickness.

## Comparing processes

With `process: compare`, `estimate_cost` estimates the part with every process that suits its
material and ranks them by the price per part at each quantity (`comparison`: the cheapest first;
`processes`: each one's breakdown; `skipped`: the processes left out and why):

- a metal part: metal printing, CNC milling and turning, and sheet metal when it has a flat pattern
  or is a flat plate;
- a plastic part: FDM, SLA (always in resin), CNC milling and turning, and injection moulding of that
  plastic;
- wood: CNC milling and turning;
- no material given or assigned: FDM in PLA, SLA in resin, milling and turning in aluminium 6061,
  moulding in ABS and, with a flat pattern, sheet metal in steel S235, so the comparison is of
  processes and materials together (the result says so). `price_per_kg` then needs a `material`.

Turning is in the list only for turned parts; for others it is in `skipped`, with how much of the
surface is turned.

When moulding is one of them, the default quantities are 1, 10, 100, 1000 and 10000, and
`molding_break_even` gives, for each other process, the batch size from which moulding costs less
per part (`null`: never).

## Assemblies

`estimate_assembly_cost` costs a whole assembly per unit and per batch of assemblies (default 1, 10,
100), from its bill of materials (`bill_of_materials`, sub-assemblies opened up):

- **Made parts** are estimated like `estimate_cost` with process `auto` (sheet metal; metal: turned when
  round, else milled; else printed), or the process given for them in `processes`, e.g.
  `[{"part": "Cover", "process": "sla"}]`. A part used 4 times per assembly is made in batches of 4,
  40 and 400, so its setup and programming are shared by all of them.
- **Standard parts** (made with `add_standard_part`, `fasten` or the print-pocket tools) are bought,
  at a unit price from these rules (EUR, small packs from European distributors, late 2025):

| Part | Unit price, EUR |
|---|---|
| screws (d, L in mm) | 0.04 + 0.0012 x d x L |
| hex nuts and thin nuts | 0.02 + 0.0015 x d^2 |
| nylon lock nuts | 0.03 + 0.0025 x d^2 |
| flange nuts | 0.03 + 0.002 x d^2 |
| set screws (d, L in mm) | 0.04 + 0.0012 x d x L |
| threaded rod (d, L in mm) | 0.3 + 0.00002 x d^2 x L |
| washers (inner diameter d) | 0.01 + 0.0006 x d^2 |
| spring lock washers (inner diameter d) | 0.01 + 0.0008 x d^2 |
| dowel pins | 0.05 + 0.0015 x d x L |
| heat-set inserts (outer diameter D) | 0.05 + 0.02 x D |
| disc magnets (NdFeB, d x h) | 0.05 + 0.0008 x d^2 x h |
| deep groove ball bearings (outer diameter D) | 1.0 + 0.0025 x D^2 |
| spur gears (steel, stock) | 4 + 0.04 x mass in g |
| gear racks (steel, stock) | 5 + 0.03 x mass in g |
| T-slot profiles | per metre (20x20: 8, 30x30: 14, 40x40: 20) + 1.5 per cut |
| stainless fasteners | x 2.5 |

The rule prices fall with the quantity bought for the batch (packs and reels; `unit_prices` per
batch): screws, nuts, washers, pins, inserts and magnets x 0.7 from 100, x 0.45 from 1000, x 0.3 from
10000; other parts x 0.9 from 10, x 0.8 from 100, x 0.7 from 1000. A price given in `prices` is taken
as it is, at any quantity.

- **Prices**: `prices`, e.g. `[{"part": "608", "unit_price": 4.5}]`, sets a part's unit price by its
  label, name or designation, and makes any part bought: a motor, a board, or a part you have a real
  quote for.
- **Labour**: fitting each part takes `fit_seconds` (a third of it for screws, nuts, washers, pins and
  inserts), at `assembly_rate`.
- **Nesting**: the sheet metal parts of the same material and thickness are nested together on stock
  sheets (`sheet_width` x `sheet_length`, default 1250 x 2500 mm, `nest_gap` between parts), for each
  batch of assemblies: their flat pattern rectangles in rows across the sheet, tallest first. The
  sheet is charged for the full sheets plus the length used of the last one, instead of each part's
  rectangle plus `nesting_scrap_percent`; the difference is shared by the parts by their flat area.
  `nesting` lists the sheets, the utilisation and both sheet costs per batch.

The result has, per batch, the price per assembly and the total split into made parts, bought parts
and labour; per part, its process or unit price and its cost per assembly at each batch size; the
five largest costs; and `not_estimated`, the parts it could not price (left out of the totals, with
the reason).

## Currency

`currency` (default EUR) is only a label: no exchange rates are looked up. The built-in prices and
rates are in euros, so with another currency give `price_per_kg` and the rates in that currency; the
result reminds you when you did not.

## The result

- `per_part_costs` and `per_batch_costs`: the breakdown;
- `batches`: for each quantity (default 1, 10, 100) the total, the price per part and the share of
  the batch costs in it;
- `details`: what was measured (filament, print time, stock, removed volume, cutting minutes, setups
  and their directions, cut length, bends, sheet weight);
- `material`, `rates`, `notes`, and `estimate_only`, which says that this is an estimate, not a quote.

## Quote sheets

To share an estimate, give `path` (a `.md` or `.csv` file in the project folder; `overwrite` to
replace one) to `estimate_cost` or `estimate_assembly_cost`. In the web app the file then appears in
the project's file list.

- **One process** (`.md`): the price per batch (and, for moulding, repeat batches without the mould),
  the breakdown per part and per batch, what was measured, the rates used and the notes. The `.csv`
  has a row per quantity: the price per part, the total and each cost item.
- **A comparison**: the price per part of each process at each quantity with the cheapest marked, the
  materials, moulding's break-even and the processes left out. The `.csv` has a row per quantity.
- **An assembly**: the price per batch of assemblies split into made parts, bought parts and labour;
  each part, made or bought, with its cost per assembly at each batch size; the parts not estimated
  and the assumed materials. The `.csv` has a row per part, then the labour and the total per
  assembly.

Every sheet says at the top that it is an estimate, not a quote.

`bill_of_materials` with `cost_batch` (a number of assemblies) adds each part's unit cost and line
cost per assembly to the bill of materials, from `estimate_assembly_cost` with its defaults, with the
labour and the total per assembly under the table.

## Limits

- An estimate, not a quote: no tolerances, surface roughness, heat treatment, inspection, packaging,
  shipping or tax, and no margin unless `markup_percent` adds one. Finishes are priced by area over the whole surface: no masking, no
  threads kept clean, no colour or thickness choice, no minimum charge beyond the set-up. Real prices can differ by a factor of two either way.
- Prices and rates are defaults for a small European shop; change them for yours.
- Printing assumes the part is printed as modelled (height along Z) and, for SLA, one part per build.
  FDM numbers without a slicer are rough.
- `slice_for_print` and `generate_toolpaths` results are kept for the session only, and per part:
  after a restart, or a slice of several parts at once, pass the print time and filament, or the
  machining time.
- Milling assumes a block of stock and 3-axis setups (round parts: `cnc_turning`); castings, plate
  and profile stock are not modelled. Small tools and deep pockets take longer than the average rates assume; holes
  are counted as recognised, and threads only where the hole or thread tool recorded them (a tapped
  hole modelled as a plain one is drilled, not tapped). Setups are counted from up to 1200 surface samples, so a tiny feature on another side can be
  missed. A mesh can't be estimated for milling, and an open mesh not at all.
- Turning assumes round bar on a 2-axis lathe, one part after another, and one more setup on a mill
  for anything not turned (a lathe with live tooling or a sub-spindle does it for less). Hex and
  square bar, tube, bar feeders' remnants, threading and grooving cycles, knurling and the second
  side of a part held in soft jaws are not counted apart from their surface. Faces imported as
  splines (from STEP or a mesh) are not recognised as round, so such a part may not count as turned.
  A shaft with a large square flange is turned from bar the size of the flange's corners.
- Sheet metal is laser cutting and press-brake bending only (no punching, welding, hardware insertion
  or finishing), with the flat pattern's bounding rectangle as the sheet used per part.
- Injection moulding: the mould is costed from its size, the part's face count and its side actions,
  not designed: no hot runners, gates, cooling layout, texture or mould steel choice (the defaults
  are for a simple mould good for tens of thousands of shots). Undercuts reachable from no side
  (internal) need collapsible cores or hand-loaded inserts, which are noted but not counted. The
  cycle is from the nominal wall; thick sections cool longer than counted (`check_manufacturability`
  with `injection_molding` reports uneven walls). A mesh has no faces to count.
- Assemblies: each part is estimated on its own (no shared setups between different parts); nesting
  packs rectangles in rows, not the parts' real outlines, and does not keep remnants; bought parts' price breaks are the typical
  steps above, not a distributor's; only the parts in the bill of materials count (no glue, cables, packaging,
  testing). Parts linked from another file are estimated from their shape, but are not recognised as
  sheet metal. The size rules for bought parts give typical prices, not those of a brand.
