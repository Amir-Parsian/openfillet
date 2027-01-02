"""What the copilot can do, for the page's search (Ctrl+K).

The CAD tools are written for the model; these entries are written for people: a title in the words
a user would search for, a one-line summary, more words that should find it (synonyms, file
extensions, the tool names), and a starter request that the page puts in the message box. Each entry
names the tools it needs: an entry whose tools are not offered here is not listed, and one whose tools
are turned off in Settings is listed as off, so the search can say where to turn it on.

``tests/test_web.py`` checks that every tool is named by an entry or listed in :data:`BACKGROUND_TOOLS`,
so a new tool cannot be left out of the search by accident.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, NamedTuple, Tuple


class Feature(NamedTuple):
    id: str
    title: str
    category: str
    summary: str
    keywords: Tuple[str, ...]
    tools: Tuple[str, ...]  # all of them are needed
    prompt: str


#: tools the copilot uses on its own, in support of the features below (looking things up,
#: checking its work); there is nothing for a user to ask for by name
BACKGROUND_TOOLS = frozenset((
    "get_object_details", "get_selection", "recompute", "undo", "set_view", "get_drawing_info",
    "inspect_api", "manage_document",
))


def _f(id: str, title: str, category: str, summary: str, keywords: str, tools: str, prompt: str) -> Feature:
    return Feature(id, title, category, summary, tuple(keywords.split()), tuple(tools.split()), prompt)


FEATURES: Tuple[Feature, ...] = (
    # -- create ------------------------------------------------------------------------------------
    _f("primitive", "Box, cylinder, sphere and other solids", "Create",
       "Make a box, cylinder, sphere, cone, torus, prism or wedge with given dimensions.",
       "primitive cube block plate disc rod tube ellipsoid shape solid new", "create_primitive",
       "Make a 60 × 40 × 20 mm box."),
    _f("sketch", "Sketch", "Create",
       "Draw a 2D profile with lines, arcs and circles, with dimensions and constraints.",
       "2d profile outline contour constraint line arc circle rectangle polygon slot plane draw",
       "create_sketch",
       "Sketch a 50 × 30 mm rectangle with 5 mm rounded corners on the XY plane."),
    _f("edit-sketch", "Change a sketch", "Create",
       "Add geometry or constraints to a sketch, or change its dimensions.",
       "edit modify constraint dimension resize wider longer", "edit_sketch",
       "Make the selected sketch 5 mm wider."),
    _f("extrude", "Extrude (pad)", "Create",
       "Turn a closed sketch or face into a solid by pulling it straight out.",
       "pad extrusion pull push thicken prism height", "extrude",
       "Extrude the sketch 10 mm."),
    _f("revolve", "Revolve (lathe, groove)", "Create",
       "Spin a sketch around an axis: shafts, pulleys, knobs, grooves.",
       "revolution lathe turn turned spin axis shaft groove rotational", "revolve",
       "Revolve the sketch 360° around the Z axis to make a shaft."),
    _f("loft", "Loft", "Create",
       "Blend a solid through two or more profiles, such as a square into a circle.",
       "blend transition profiles transform taper", "loft",
       "Loft from a 40 mm square to a 20 mm circle 30 mm above it."),
    _f("sweep", "Sweep along a path", "Create",
       "Move a profile along a path to make pipes, rails and bent rods.",
       "path pipe tube rod rail wire bend bent trajectory", "sweep",
       "Sweep a 6 mm circle along an L-shaped path with 40 mm legs and a 10 mm bend radius."),
    _f("body", "PartDesign Body", "Create",
       "Start a PartDesign Body: a feature chain of pads, pockets and holes.",
       "partdesign feature chain container parametric", "create_body",
       "Start a PartDesign Body for this part."),
    # -- modify ------------------------------------------------------------------------------------
    _f("fillet", "Fillet (round edges)", "Modify",
       "Round edges with a radius.",
       "round rounded radius blend smooth edges corner", "fillet",
       "Fillet the selected edges with a 2 mm radius."),
    _f("variable-fillet", "Variable-radius fillet", "Modify",
       "Round an edge with a radius that changes along it, from start to end and at points between.",
       "variable radius fillet changing varying tapered round rounding blend edge start end", "variable_fillet",
       "Round the selected edge from 2 mm at one end to 6 mm at the other."),
    _f("chamfer", "Chamfer (bevel edges)", "Modify",
       "Cut edges at an angle by a distance.",
       "bevel bevelled edge break corner", "chamfer",
       "Chamfer the top edges by 1 mm."),
    _f("holes", "Holes for screws", "Modify",
       "Clearance, tapped, counterbored and countersunk holes for metric screws M1.6 to M24 (coarse and fine), "
       "inch screws #0 to 2\" (UNC, UNF, UNEF, 8-UN) and pipe threads (G, Rp, Rc, NPT); also cross holes in "
       "shafts and tubes.",
       "hole drill drilled thread threaded tap tapped metric bolt screw counterbore counterbored countersink "
       "countersunk cbore csk m3 m4 m5 m6 m8 iso inch imperial unc unf unef 1/4-20 #10-32 asme fine m8x1 pipe "
       "bsp bspp bspt npt port cross radial shaft spotface spot face bolt circle pcd pitch circle grid pattern "
       "array h7 reamed dowel tolerance iso 286 trapezoidal tr8 lead screw nut acme", "hole",
       "Add four M5 through holes, 8 mm from each corner of the top face."),
    _f("thread", "Thread a shaft or bore", "Modify",
       "Put a metric, inch or pipe thread on a shaft end or into an existing bore: cosmetic for drawings, or "
       "modeled for 3D printing.",
       "thread threaded external male bolt stud rod shaft pin pipe nipple tap tapped bore helix helical modeled "
       "printed print clearance m8 m10 1/4-20 g1/2 npt trapezoidal tr8x8 tr16x4 acme lead screw leadscrew "
       "chamfer undercut relief groove din 76 runout", "thread",
       "Thread the end of the selected shaft M8, 15 mm long."),
    _f("bolt-joint", "Bolt torque, preload and thread engagement", "Modify",
       "How hard to tighten a metric bolt (VDI 2230 preload and torque for 8.8, 10.9, 12.9, A2, A4) and how deep "
       "it must engage a tapped hole in aluminium, steel, cast iron or plastic.",
       "bolt torque tightening torque preload clamp force vdi 2230 8.8 10.9 12.9 a2-70 a4-80 friction torque "
       "wrench thread engagement stripping strip tapped hole depth aluminium cast iron how deep", "bolt_joint",
       "What torque for an M8 10.9 screw, and how deep must it go into 6061 aluminium?"),
    _f("text", "Engrave or emboss text", "Modify",
       "Cut text into a face or raise it: part numbers, labels, version marks, also around a knob or a pipe.",
       "text engrave engraving emboss embossed raised lettering letters label part number serial font marking "
       "deboss stamp cnc v-bit single-stroke hershey", "add_text",
       "Engrave the part number PN-1042 1 mm deep in the middle of the top face."),
    _f("logo", "Engrave or emboss a logo", "Modify",
       "Put a logo from an SVG or DXF file on a face, engraved or raised, scaled to a size.",
       "logo emblem brand badge svg dxf engrave emboss raised marking", "add_text",
       "Emboss the uploaded logo.svg 30 mm wide and 1 mm high on the lid."),
    _f("pocket", "Pocket (cut a sketch)", "Modify",
       "Cut a sketch into the part: recesses, slots, windows.",
       "cut recess slot cavity window depression subtract", "pocket",
       "Cut a 3 mm deep pocket with the selected sketch."),
    _f("draft", "Draft angle", "Modify",
       "Taper faces of a moulded or cast part so it releases from the mould.",
       "draft taper mould mold casting release angle parting line injection", "draft",
       "Add a 2° draft to the four side faces, with the base as the neutral face."),
    _f("split", "Split with a plane", "Modify",
       "Cut a solid in two halves with a plane, for printing in parts or looking inside.",
       "split cut halves half slice section bisect two parts divide", "split",
       "Split the part along the XY plane at z = 10 and keep both halves."),
    _f("offset-solid", "Offset a solid", "Modify",
       "Grow or shrink a whole solid by a distance on every face.",
       "offset grow shrink inflate envelope clearance thicken allowance", "offset_solid",
       "Grow the part by 0.5 mm on every face to make a clearance envelope."),
    _f("extension-spring", "Extension spring", "Create",
       "Design and model an extension spring with hooks: rate, initial tension, hook stress and largest load.",
       "tension extension spring pull hook loop coil initial tension rate stiffness wire", "extension_spring",
       "Design an extension spring: 1 mm music wire, 9 mm outside, 20 turns. Does it hold 30 N?"),
    _f("torsion-spring", "Torsion spring", "Create",
       "Design and model a torsion spring with two legs: rate per degree, bending stress, clearance on its pin.",
       "torsion spring leg legs hinge clothespin moment torque angle coil pin arbor mandrel wire", "torsion_spring",
       "Model a torsion spring for a 6 mm pin: 1 mm wire, 5 turns, 20 mm legs, and check it at 90 degrees."),
    _f("spring", "Compression spring", "Create",
       "Design and model a helical compression spring: rate, stresses and buckling.",
       "spring coil helical compression rate stiffness wire music wire", "spring",
       "Model a compression spring: 1 mm music wire, 10 mm outside, 30 mm free length, 8 active coils."),
    _f("fit-calc", "Fits and press fits", "Inspect",
       "ISO 286 fit limits and clearances, and the holding torque and shrink temperature of a press fit.",
       "fit iso 286 h7 g6 p6 clearance interference transition press fit shrink lame hub", "fit_calc",
       "What are the limits of a 20 H7/p6 fit, and what torque does it hold with a 40 mm steel hub 25 mm long?"),
    _f("tolerance-stack", "Tolerance stack-up", "Inspect",
       "Worst-case and statistical (RSS) stack-up of a chain of dimensions to a gap.",
       "tolerance stack stackup chain gap worst case rss statistical", "tolerance_stack",
       "Stack up a 50 ±0.1 housing against two 24.9 +0/-0.05 parts: what gap is left?"),
    _f("bearing-life", "Bearing life", "Inspect",
       "ISO 281 rating life of a ball or roller bearing in hours.",
       "bearing life l10 iso 281 rating hours load ball roller", "bearing_life",
       "How long does a bearing with C = 13.5 kN last at 1.2 kN radial and 1500 rpm?"),
    _f("shaft-check", "Shaft strength", "Inspect",
       "Stresses, safety factor and twist of a shaft under torque and bending, and the diameter it needs.",
       "shaft torque bending von mises twist diameter strength", "shaft_check",
       "Is a 20 mm steel shaft enough for 50 N·m of torque and 30 N·m of bending?"),
    _f("fatigue-check", "Fatigue life", "Inspect",
       "Will a shaft or part survive a load that repeats: endurance limit, notch factors, safety factor and life "
       "in cycles.",
       "fatigue endurance limit cycles life goodman notch stress concentration rotating shaft repeated load s-n "
       "miner damage", "fatigue_check",
       "Does a 30 mm S355 shaft with a keyway survive 200 N·m of bending and 150 N·m of torque while rotating?"),
    _f("key-check", "Keys and keyways", "Modify",
       "DIN 6885 parallel key for a shaft, its strength, and the keyway cut into a shaft or hub.",
       "key keyway din 6885 parallel key feather key hub torque groove", "key_check",
       "Size a key for 60 N·m on this 25 mm shaft and cut the keyway."),
    _f("beam-calc", "Beam bending", "Inspect",
       "Deflection and stress of a cantilever or supported beam.",
       "beam bending deflection cantilever simply supported stress sag", "beam_calc",
       "How far does a 500 mm aluminium 20x20x2 tube cantilever bend under 100 N at its end?"),
    _f("belt-drive", "Timing belt drive", "Inspect",
       "GT2, HTD and other timing belts: belt length, centre distance and teeth in mesh.",
       "belt timing gt2 htd pulley centre distance center teeth", "belt_drive",
       "Which GT2 belt fits a 20 and a 60 tooth pulley about 150 mm apart?"),
    _f("shell", "Shell (hollow out)", "Modify",
       "Hollow a solid to a wall thickness, leaving chosen faces open.",
       "hollow wall thickness enclosure open box cup case housing", "shell",
       "Hollow the part into a 2 mm shell, open at the top face."),
    _f("boolean", "Union, cut and intersection", "Modify",
       "Combine solids: join them, subtract one from another, or keep the overlap.",
       "boolean fuse union combine join merge add subtract difference minus common intersect", "boolean",
       "Subtract the cylinder from the box."),
    _f("pattern", "Pattern and mirror", "Modify",
       "Repeat a feature in a row, a grid or around an axis, or mirror it.",
       "array repeat linear polar circular radial grid mirror symmetric symmetry copies", "pattern",
       "Repeat the hole 6 times around the Z axis."),
    _f("transform", "Move or rotate", "Modify",
       "Move an object, rotate it, or place it at a position.",
       "translate position place placement align turn rotation offset", "transform_object",
       "Move the selected part 20 mm along X."),
    _f("copy", "Copy an object", "Modify",
       "Duplicate an object, as a plain copy or one that follows the original.",
       "duplicate clone", "copy_object",
       "Make a copy of the selected part, 50 mm to the right."),
    _f("delete", "Delete objects", "Modify",
       "Remove objects from the model.",
       "remove erase", "delete_objects",
       "Delete the selected object."),
    _f("property", "Change a dimension or property", "Modify",
       "Change an object's length, radius, angle or any other property.",
       "edit resize size dimension length width height radius diameter value bigger smaller longer taller",
       "set_property",
       "Make the part 10 mm longer."),
    _f("suppress", "Suppress or unsuppress a feature", "Modify",
       "Leave a feature out of the model without deleting it, and bring it back later.",
       "suppress unsuppress disable enable skip deactivate feature history partdesign", "suppress_feature",
       "Suppress the selected feature so I can see the part without it."),
    _f("reorder", "Reorder features, set the tip", "Modify",
       "Move a feature earlier or later in its Body's history, or roll the model back to a feature.",
       "reorder move order history before after up down tip rollback roll back timeline partdesign",
       "reorder_feature set_tip",
       "Move the selected fillet before the pocket."),
    _f("reattach", "Re-attach a sketch", "Modify",
       "Put a sketch on another face or base plane, with an offset; its shape comes along.",
       "reattach attach support map mode face plane move sketch offset placement", "reattach_sketch",
       "Attach the selected sketch to the top face instead, 2 mm in from the edge."),
    _f("trim-sketch", "Trim or split sketch lines", "Modify",
       "Cut away the piece of a sketch curve between intersections, or split a curve at a point.",
       "trim split cut break sketch line curve intersection remove segment", "trim_sketch",
       "Trim the part of the line inside the rectangle in the selected sketch."),
    _f("offset-sketch", "Offset a sketch outline", "Modify",
       "Copy a sketch's outline or path inward or outward at a distance, with round or sharp corners.",
       "offset inset outset wall parallel outline contour sketch distance", "offset_sketch",
       "Offset the outline of the selected sketch 2 mm inward to make a wall."),
    _f("parameters", "Parameters and expressions", "Modify",
       "Drive dimensions from named parameters in a spreadsheet, or from formulas.",
       "parametric spreadsheet variable formula expression driven design table", "set_parameters set_expression",
       "Put the length, width and thickness in a parameter spreadsheet so I can change them later."),
    _f("variants", "Design variants", "Modify",
       "Run a table of sizes or a sweep of one parameter: check, measure and export every variant.",
       "variant variants configuration configurations family sizes design table sweep range s m l "
       "batch export each size", "run_variants",
       "Make variants S, M and L with width 20, 30 and 40 mm, and export a STEP file of each."),
    _f("variant-features", "Features on or off per variant", "Modify",
       "Give each variant its own features: a version without the side holes, one with an extra boss.",
       "variant configuration suppress feature on off switch without holes option version", "run_variants",
       "Add a variant without the side holes and compare its mass with the standard one."),
    _f("variant-study", "Compare variants: grids, limits, the best one", "Modify",
       "Sweep two parameters as a grid or a list of values, check each variant against limits (mass, size, "
       "area), pick the lightest or largest, compare with the original and write a CSV or Markdown report.",
       "grid two parameters limits constraint lightest smallest best optimum optimise optimize compare trade-off "
       "report csv table import remove area percent change", "run_variants",
       "Sweep the wall from 1.5 to 3 mm and the rib count 2 to 6, keep those under 60 g and find the lightest."),
    _f("goal-seek", "Goal seek", "Modify",
       "Find the value of a parameter that gives a wanted mass, volume, area or size.",
       "goal seek target solve find value hit wanted mass weight volume size what thickness length",
       "goal_seek", "What wall thickness makes the housing weigh 40 g?"),
    # -- inspect -----------------------------------------------------------------------------------
    _f("overview", "Describe the model", "Inspect",
       "What the model is made of: its objects, their sizes and how they were built.",
       "overview summary objects list describe what tree contents", "get_document_info",
       "What is this part? Give me its overall size and volume."),
    _f("measure", "Measure", "Inspect",
       "Distances, lengths, radii, angles, areas, volumes and overall size.",
       "distance length size dimension volume area radius diameter angle bounding box gap", "measure",
       "Measure the distance between the two holes."),
    _f("topology", "Find faces and edges", "Inspect",
       "List a part's faces, edges or vertices, filtered by kind or position, such as \"top edges\".",
       "topology face faces edge edges vertex vertices find which circular planar", "get_topology",
       "List the circular edges on the top face."),
    _f("check", "Check the geometry", "Inspect",
       "Check that a part is one valid, closed solid.",
       "validate valid error errors broken solid closed watertight repair", "check_geometry",
       "Check that the part is one valid solid."),
    _f("recognize-features", "Recognise features of an imported part", "Inspect",
       "Find the holes (with their screw sizes and patterns), fillets, chamfers, pockets, slots and bosses of a "
       "STEP part without history.",
       "recognize recognise features step import holes hole sizes pattern pcd fillets chamfers pockets slots "
       "bosses thin walls dumb solid",
       "recognize_features",
       "What holes and pockets does the imported part have?"),
    _f("record-holes", "Make imported holes known to fasten and drawings", "Modify",
       "Record the recognised holes of an imported part like holes made with the hole tool, so screws can be "
       "put in and drawings call them out.",
       "record recognised holes imported step fasten screws hole callouts metadata",
       "record_recognized_holes",
       "Record the holes of the imported plate and put M6 screws into the counterbored ones."),
    _f("part-kind", "What kind of part is it, and its stock", "Inspect",
       "Tell a turned part (with its diameters, grooves and bar size), sheet metal (thickness and bends), a plate "
       "or a milled block, with the stock to make it from.",
       "part kind type turned lathe shaft diameters grooves bar stock plate sheet metal thickness bends block "
       "blank raw material classify",
       "recognize_features", "What stock do I need for the imported shaft, and where are its grooves?"),
    _f("draft-check", "Draft and undercuts", "Inspect",
       "Find faces without enough draft and undercuts for a mould or casting pull direction.",
       "draft angle undercut mould mold casting injection moulding pull direction release parting",
       "recognize_features", "Does the housing have at least 1° of draft when pulled up? Any undercuts?"),
    _f("mating-holes", "Do the holes line up?", "Inspect",
       "Check which holes of a part line up with a mating part's, which are off, and whether the sizes make a "
       "screw or bolt fastening; also the wall around each hole.",
       "mating holes line up align alignment misaligned offset clearance tapped fit lid base edge distance wall",
       "recognize_features", "Do the lid's holes line up with the tapped holes in the base?"),
    _f("material", "Assign a material", "Inspect",
       "Make parts from steel, aluminium, plastics or woods, from a built-in table or FreeCAD's library.",
       "steel aluminium aluminum stainless brass copper titanium plastic abs pla petg nylon wood density",
       "set_material",
       "Make the part from stainless steel 304."),
    _f("material_library", "Material library", "Inspect",
       "Look up and compare materials: density, stiffness, strength, fatigue and thermal properties, with "
       "their sources.",
       "material library properties data sheet density modulus stiffness yield tensile strength fatigue "
       "expansion conductivity compare lightest strongest stiffest choose select", "list_materials",
       "Which plastic in the library is stiffest, and what is its yield strength?"),
    _f("mass", "Mass, centre of mass and inertia", "Inspect",
       "Weigh parts from their materials, and find their centre of mass and inertia.",
       "weight weigh heavy density center centre gravity cog moment inertia", "mass_properties",
       "What does the part weigh in aluminium 6061, and where is its centre of mass?"),
    _f("printability", "Check for 3D printing", "Inspect",
       "Find overhangs, thin walls, small holes and parts too big for the printer, and a better print orientation.",
       "3d print printing printable printability fdm sla resin overhang support orientation wall thickness "
       "bridge slicer dfm", "check_printability",
       "Check the part for FDM printing and fix what would fail."),
    _f("print-plan", "Make a part efficient to 3D print", "Inspect",
       "The best way up, the slicer settings for a fast, strong or fine print, and the design changes that save "
       "support, filament and time, with what each saves.",
       "3d print printing efficient efficiency optimise optimize optimization faster cheaper stronger less "
       "filament material support orientation layer height walls infill brim warping plan ready prepare "
       "teardrop chamfer", "plan_print",
       "Make this part efficient to 3D print in PETG: best orientation, settings and design changes."),
    _f("print-guidelines", "Design rules for 3D printing", "Inspect",
       "Wall thickness, hole sizes, fits and clearances, overhangs, bridges, warping and strength for your "
       "process, material and nozzle.",
       "3d print printing design rules guidelines best practice practices dfam wall thickness clearance "
       "tolerance fit hole overhang bridge warping strength layer pla petg abs asa tpu nylon resin sla fdm",
       "print_guidelines",
       "What are the design rules for a part printed in PETG with a 0.4 mm nozzle?"),
    _f("machinability", "Check for CNC, sheet metal or moulding", "Inspect",
       "Find sharp internal corners, deep pockets, odd hole sizes, undercuts, missing draft and tight bends.",
       "cnc mill milling machining machinable machinability manufacturability dfm undercut corner radius drill "
       "draft injection molding moulding mould sheet metal bend", "check_manufacturability",
       "Check the part for 3-axis CNC milling with a 6 mm end mill and fix the problems."),
    _f("slice", "Slice for printing", "Inspect",
       "Slice with PrusaSlicer, OrcaSlicer, Bambu Studio or ElegooSlicer: G-code, print time, filament and cost.",
       "slice slicer slicing gcode g-code bgcode print printer 3d time filament weight cost estimate prusa "
       "prusaslicer orca orcaslicer bambu elegoo cura neptune ender voron 3mf plate", "slice_for_print",
       "Slice the part for my Prusa MK4 in PETG with 20% infill and tell me the print time and cost."),
    _f("print-pause", "Pause or change filament at a height", "Inspect",
       "Slice with a pause to drop in nuts or magnets, or a filament change for a second colour.",
       "pause print at height layer insert nut magnet embed filament change colour color change m600 m601 two "
       "colours", "slice_for_print",
       "Slice the box for my Prusa MK4 with a pause at 6 mm to drop the magnets in."),
    _f("prepare-print", "Prepare a part for printing", "Modify",
       "Make vertical holes print to size, give horizontal holes teardrop tops, chamfer the bottom edges "
       "against elephant's foot, add mouse ears against warping, or hollow a resin part with drain holes.",
       "hole compensation oversize holes print small teardrop horizontal hole elephant foot bottom chamfer mouse "
       "ears brim warping corners lifting hollow resin drain holes sla prepare print", "prepare_print",
       "Make the holes print to size and give the horizontal holes teardrop tops."),
    _f("split-print", "Split a part that is too big to print", "Modify",
       "Cut a part into pieces that fit the printer, with holes for alignment pins across each cut.",
       "split part too big too large build volume does not fit pieces cut join dowel pins alignment glue",
       "split_for_print", "Split the enclosure so it fits my Prusa MINI, with pin holes."),
    _f("print-test", "Calibration print", "Create",
       "A clearance gauge, a hole gauge, an overhang fan or a bridge test, with how to read it.",
       "calibration test print clearance gauge tolerance test fit test hole size overhang test bridge test "
       "calibrate printer", "print_test_part", "Make a clearance test with gaps from 0.1 to 0.4 mm."),
    _f("inspect-gcode", "Read a G-code file", "Inspect",
       "Print time, filament, layers, size on the bed, temperatures and pauses of a G-code file, and whether "
       "it fits the printer.",
       "gcode g-code file read inspect check analyse analyze layers temperature bed size fits printer pause "
       "filament time", "inspect_gcode", "Check bracket.gcode fits my Bambu Lab A1 mini."),
    _f("cam", "CNC toolpaths (G-code)", "Inspect",
       "Facing, pockets, drilling and profiles with tabs for a CNC mill or router: G-code and machining time.",
       "cam cnc gcode g-code toolpath toolpaths mill milling router routing machining machine time grbl linuxcnc "
       "mach3 mach4 marlin fanuc haas post-processor postprocessor end mill feeds speeds pocket profile tabs facing drilling spoilboard flip "
       "two-sided second setup bottom inch coolant probe touch plate air cut dry run acceleration preview svg "
       "setup sheet thread milling rigid tapping tap spot drill chamfer v-bit rest machining face mill simulation gouge leftover", "generate_toolpaths",
       "Make CNC toolpaths for the part in aluminium with a 6 mm 2-flute end mill, as grbl G-code."),
    _f("cnc-machine", "Your CNC machine (post-processor)", "Inspect",
       "Save your mill or router: controller, travel, spindle and feed limits, tool numbers, offsets, start and end "
       "lines. Toolpaths are then posted as G-code for that machine.",
       "cnc machine post-processor postprocessor post controller dialect fanuc haas grbl linuxcnc mach3 marlin vmc "
       "router mill travel envelope tool table magazine atc tool changer g43 g54 g28 g53 work offset tool length "
       "program number header footer start end gcode g-code", "cnc_machine",
       "Save my CNC machine so that toolpaths are posted for it; ask me for its controller, travel, spindle "
       "range and tool numbers."),
    _f("part-cost", "Manufacturing cost estimate", "Inspect",
       "A rough price per part and per batch (1, 10, 100) for 3D printing in plastic or metal, CNC milling or "
       "turning, laser-cut sheet metal or plate, or injection moulding, with finishes, "
       "with material, machine time and setup costs; every rate can be changed.",
       "cost price estimate quote how much budget cheap expensive manufacturing per part batch quantity "
       "machining cnc milling setup laser cutting sheet metal bend 3d print fdm sla resin material eur euro "
       "injection molding moulding mould mold tooling break-even quote sheet report export csv markdown share "
       "turning lathe turned shaft bar stock round metal printing slm dmls powder bed plate laser finish anodize "
       "anodise powder coat paint plating passivate bead blast drilling tapping markup margin selling price",
       "estimate_cost", "What would 10 of these brackets cost to mill in aluminium, and to print in PETG?"),
    _f("assembly-cost", "Assembly cost estimate", "Inspect",
       "A rough price of a whole assembly per unit and per batch: each made part by its process, screws, nuts, "
       "bearings and other standard parts bought, plus the labour to fit them, with the largest costs.",
       "assembly cost bom bill of materials price product unit how much budget bought parts fasteners screws "
       "bearings labour batch quantity estimate cheapest compare process nesting sheets price breaks markup",
       "estimate_assembly_cost", "What would 50 of this gearbox cost, and which parts cost the most?"),
    _f("shop-rates", "Shop rates and prices", "Inspect",
       "Your shop's machine rates, setup costs, material prices and currency, saved in the project for every "
       "cost estimate.",
       "shop rates prices my rate hourly machine rate setup cost material price per kg currency defaults costing "
       "settings quote",
       "shop_rates", "Our machine rate is 85 CHF an hour and aluminium costs 9 CHF a kilo: use that from now on."),
    _f("stress", "Stress analysis (FEA)", "Inspect",
       "Check whether a part holds under a load: stress, deflection and safety factor, coloured on the part; "
       "or its natural frequencies, to avoid resonance.",
       "fea fem finite element stress strain strength load force pressure deflection displacement safety factor "
       "yield break hold calculix simulation modal natural frequency vibration resonance eigenfrequency hz rpm "
       "buckling buckle column torque torsion bearing pin lug centrifugal spinning thermal expansion temperature "
       "symmetry sliding support snap fit deflection refine mesh moment remote bracket spring elastic foundation "
       "rubber mount inclined hot cold heat conduction gradient edge point fatigue cycles endurance life "
       "repeated cyclic cast iron brittle fracture crack convergence mesh independent singularity sharp corner "
       "large deflection nonlinear",
       "analyze_stress stress_results",
       "Fix the bottom face, put 500 N down on the top face and check the safety factor."),
    _f("vibration", "Vibration, shock and drop (FEA)", "Inspect",
       "How much a part moves and how high its stress gets when it is shaken over a range of frequencies, hit "
       "by a shock pulse or dropped: resonance peaks, safety factor, response curve.",
       "vibration response harmonic frequency sweep shaker sine shake shaking resonance amplification damping "
       "base excitation acceleration g shock pulse half sine impact drop fall dropped height transient modal "
       "superposition response curve transmissibility fea fem motor unbalance vehicle",
       "analyze_vibration",
       "Shake the bracket at 2 g along Z from 10 to 500 Hz: where does it resonate and does it hold?"),
    _f("heat", "Heat transfer (FEA)", "Inspect",
       "Find how hot a part gets and where: heat sources, cooling by air or liquid, radiation and held "
       "temperatures, in the steady state or over time, coloured on the part.",
       "heat transfer thermal analysis temperature hot cool cooling heating heatsink heat sink fin conduction "
       "convection radiation emissivity ambient air fan water flux power watt dissipate chip led motor heater "
       "thermal resistance k/w steady state transient warm up cool down time constant how long overheat soften "
       "melt insulation insulated internal heat generation joule calculix fea simulation",
       "analyze_heat stress_results",
       "The bottom face takes 15 W from a chip and the rest cools in 25 °C air: how hot does it get?"),
    _f("stress-assembly", "Stress analysis of several parts", "Inspect",
       "Check parts together under a load, each with its own material: bonded where they touch, or in contact "
       "(free to lift off and slide, with friction); the force every joint carries. Heated, spinning, and for "
       "bonded parts natural frequencies, buckling and vibration.",
       "fea fem finite element stress assembly several parts multiple bodies multi-body bonded glued welded "
       "tie contact friction sliding separate lift off gap bearing pressure joint force transmitted interface "
       "bracket on plate shaft hub pin hole bolted clamp stack two materials bimetal thermal expansion heated "
       "spinning rotation natural frequency modal resonance vibration harmonic buckling calculix simulation",
       "analyze_assembly_stress",
       "Fix the base plate, pull the bracket with 500 N and show the stress in both parts."),
    _f("studies", "Simulation studies: rerun after a change", "Inspect",
       "Every stress analysis and dynamics run is kept with its setup. After changing the part, run the stale "
       "ones again and compare old and new numbers.",
       "simulation simulations study studies saved rerun run again repeat stale outdated compare before after "
       "list history analysis analyses results rename delete",
       "simulation_studies", "Rerun the stale simulation studies and tell me what changed."),
    _f("topology-optimisation", "Topology optimisation", "Inspect",
       "Find where material can be removed from a part and keep it stiff: the lightest layout that carries the "
       "loads to the supports, as a shape to remodel from.",
       "topology optimisation optimization optimize lightweight lighten light weight reduce mass save material "
       "remove material generative design simp stiffness stiff compliance load path truss ribs pockets lattice "
       "design space bracket organic shape fea calculix",
       "optimize_topology",
       "Keep the bolt faces fixed, put 800 N down on the end face and show where I can remove half the material."),
    _f("flow", "Flow analysis (CFD)", "Inspect",
       "Air or water flowing around a part (drag, lift, wind load) or through one (pressure drop, how the flow "
       "divides), with a picture of the flow. Needs OpenFOAM installed.",
       "cfd flow fluid dynamics aerodynamics aero hydrodynamics drag lift downforce wind load wind tunnel air "
       "water oil gas stream speed velocity pressure drop loss pipe duct manifold nozzle valve elbow tee inlet "
       "outlet flow rate reynolds turbulent laminar openfoam simulation coefficient cd streamlines wake",
       "analyze_flow flow_results",
       "How much drag does this body have in air at 50 km/h?"),
    # -- meshes (STL, OBJ, 3MF) -----------------------------------------------------------------------
    _f("mesh-repair", "Repair a mesh (STL, OBJ, 3MF)", "Meshes",
       "Fix an imported mesh: holes, flipped or duplicate triangles, non-manifold parts, self-intersections.",
       "mesh stl obj 3mf ply repair fix holes watertight manifold normals flipped broken 3d print printing",
       "repair_mesh",
       "Check the uploaded STL for problems and repair it."),
    _f("mesh-to-solid", "Convert a mesh to a solid", "Meshes",
       "Turn a watertight STL, OBJ or 3MF into an editable solid with flat faces, to drill, fillet or export "
       "as STEP.",
       "mesh stl obj 3mf convert solid brep step editable faces refine shape from mesh", "mesh_to_solid",
       "Convert the uploaded STL into a solid so I can add holes to it."),
    _f("mesh-edit", "Scale or combine meshes", "Meshes",
       "Scale a mesh (inches to mm), join or subtract meshes, or reduce the triangle count.",
       "mesh stl scale inch inches resize union subtract boolean combine decimate reduce simplify triangles",
       "edit_mesh",
       "The STL was saved in inches: scale it by 25.4 to millimetres."),
    # -- view --------------------------------------------------------------------------------------
    _f("appearance", "Colour, transparency and visibility", "View",
       "Colour objects, make them see-through, or hide and show them.",
       "color colour paint transparent transparency see-through hide show visible appearance", "set_appearance",
       "Colour the part blue and make the cylinder 50% transparent."),
    _f("looks", "Appearances: wood, metal, plastic, glass…", "View",
       "Give parts a look from the appearance library for show: oak, brushed aluminium, chrome, glossy "
       "plastic in any colour, glass, carbon fibre, marble and more. It does not change the material.",
       "appearance look surface texture wood oak walnut metal steel aluminium aluminum chrome gold brass copper "
       "plastic glossy matte rubber glass paint marble concrete carbon fibre fiber leather glow led render "
       "realistic material finish", "set_appearance list_appearances",
       "Make the base oak, the knob brushed aluminium and the button glossy red plastic."),
    _f("environment", "Environment: backdrop, lights and floor", "View",
       "Put the model in a setting: ten ready-made environments (studio, product white, dark showroom, "
       "daylight, sunset, night, workshop, gallery, neon, blueprint), or describe your own.",
       "environment scene setting backdrop background lights lighting light sun floor ground shadow shadows "
       "reflection studio showroom daylight sunset night workshop gallery neon blueprint product", "set_environment",
       "Put the model on a marble table with warm light from the left, as at sunset."),
    _f("render", "Render a picture for show", "View",
       "A picture of the model with its appearances, the environment's light, shadows and reflections, to "
       "share or download as a PNG.",
       "render rendering picture image photo png realistic presentation show screenshot product shot beauty",
       "render_image",
       "Render a picture of the model in the studio environment and save it as renders/model.png."),
    _f("look", "Let the copilot look at the model", "View",
       "The copilot takes a picture of the 3D view to check its work (needs a model that reads images).",
       "screenshot picture image vision visual look see render check", "capture_view",
       "Take a look at the model and tell me if anything looks wrong."),
    # -- files -------------------------------------------------------------------------------------
    _f("export", "Export STEP, STL, IGES, OBJ, 3MF…", "Files",
       "Save the model or some of its parts as a file in the project.",
       "export save file step stp stl iges igs brep obj 3mf fcstd 3d print printing", "export_file",
       "Export the part as STEP and as STL."),
    _f("import", "Import a file into the model", "Files",
       "Add an uploaded STEP, IGES, STL, OBJ or FreeCAD file to the model.",
       "import open load add step stp stl iges obj fcstd mesh", "import_file",
       "Add the uploaded file to the model next to the existing part."),
    _f("import-2d", "DXF or SVG as a sketch", "Files",
       "Turn a DXF or SVG drawing into a sketch you can extrude or cut.",
       "dxf svg 2d import drawing outline sketch illustrator inkscape autocad", "import_file",
       "Turn the uploaded DXF into a sketch and extrude it 5 mm."),
    _f("export-2d", "DXF or SVG for laser cutting", "Files",
       "Export a face, section or projection as DXF or SVG for laser, waterjet, plasma or CNC router.",
       "dxf svg 2d laser cut cutting waterjet plasma cnc router flat profile outline section projection",
       "export_2d",
       "Export the top face as a DXF for laser cutting."),
    _f("sheet-metal", "Sheet metal part (bent bracket, enclosure)", "Create",
       "A bent sheet metal part from a base and flanges, hems and jogs, with holes on any face.",
       "sheet metal bend bent bracket enclosure cover chassis box flange hem jog brake k-factor u channel "
       "l bracket emboss rib bead louvre louver vent extruded hole self-clinching clinch nut stud standoff "
       "pem insert", "sheet_metal",
       "Make a U bracket 50 wide and 30 high from 2 mm aluminium, 40 deep, with an M5 hole in each side."),
    _f("sheet-metal-edit", "Change a sheet metal part", "Modify",
       "Change the thickness, bend radius, a flange's height or angle, and add flanges or holes.",
       "sheet metal thickness gauge bend radius flange height angle k-factor regenerate grain rolling direction "
       "springback press brake tonnage force v die bend order sequence stock sheet blank nesting mass",
       "sheet_metal",
       "Make the sheet metal part from 1.5 mm steel and the flanges 25 mm high."),
    _f("flat-pattern", "Flat pattern DXF with bend lines", "Files",
       "Unfold a sheet metal part into a DXF blank for laser cutting, with bend lines and bend notes.",
       "flat pattern unfold blank dxf laser bend lines bend allowance developed length sheet metal setup sheet csv "
       "press brake bend up down layers",
       "export_flat_pattern",
       "Export the flat pattern of the bracket as a DXF for the laser."),
    _f("unfold-sheet-metal", "Unfold an imported sheet metal part", "Modify",
       "Flatten a bent sheet metal part from a STEP file: thickness and bends are found, the flat pattern uses "
       "the K-factor.",
       "unfold flatten imported step sheet metal bent part flat pattern k-factor bend allowance",
       "unfold_sheet_metal",
       "Unfold the imported bracket into a flat pattern."),
    # -- drawings ----------------------------------------------------------------------------------
    _f("drawing", "Engineering drawing (PDF, SVG, DXF)", "Drawings",
       "A dimensioned drawing on an ISO sheet with a title block, in first- or third-angle projection.",
       "techdraw drawing sheet blueprint print 2d views orthographic projection title block a4 a3 pdf",
       "create_drawing export_drawing",
       "Make an A3 drawing with front, top, right and iso views, dimensions and hole callouts, as PDF and SVG."),
    _f("dimensions", "Dimensions and hole callouts", "Drawings",
       "Dimension a drawing: overall sizes, hole callouts and hole positions.",
       "dimension dimensions callout callouts annotate annotation hole position drawing", "add_dimensions",
       "Add the overall dimensions and hole callouts to the drawing."),
    _f("section", "Section view", "Drawings",
       "Add a view of the part cut by a plane to a drawing.",
       "section cross-section cut view a-a drawing", "add_section_view",
       "Add a section view through the middle of the part to the drawing."),
    _f("broken-view", "Broken view", "Drawings",
       "Show a long part shortened on its drawing, with break lines; lengths stay true.",
       "break broken view shorten long shaft rail extrusion drawing s-break round bar tube", "break_view",
       "Show the shaft shortened on the drawing with a break."),
    _f("detail-view", "Detail view", "Drawings",
       "Show a small region of a view enlarged, e.g. DETAIL A (2:1), circled and lettered on its view.",
       "detail view enlarged zoom magnified close-up region circle drawing", "add_detail_view",
       "Add a detail view of the counterbored hole at 2:1."),
    _f("tolerances", "Tolerances and fits", "Drawings",
       "Put ± tolerances, deviations, limits or ISO 286 fits (H7, g6) on drawing dimensions.",
       "tolerance tolerances fit fits iso 286 h7 g6 deviation limits plus minus basic gd&t precision",
       "set_tolerance",
       "Give the bore an H7 fit and the overall length ±0.1."),
    _f("gdt", "GD&T and surface finish symbols", "Drawings",
       "Datum symbols, feature control frames (position, flatness, perpendicularity ...) and surface "
       "texture symbols (Ra 3.2) on a drawing.",
       "gd&t gdt geometric tolerance tolerancing datum feature control frame position flatness "
       "datum target composite frame projected tolerance zone all around between unequal common zone "
       "perpendicularity parallelism runout profile mmc surface finish roughness ra texture symbol",
       "add_gdt",
       "Datum A on the bottom face, position Ø0.1 Ⓜ A on the holes, flatness 0.05 on the top, Ra 1.6 on top."),
    _f("drawing-sheet", "Title block, notes and parts list", "Drawings",
       "Fill in the title block (general tolerance, surface finish, approval), notes, centre lines, "
       "and the parts list with balloons for assemblies.",
       "title block notes general tolerance iso 2768 surface finish parts list bom balloons centre lines "
       "centerlines zones", "update_drawing",
       "Add the note 'Break all sharp edges' and set the general tolerance to ISO 2768-f."),
    _f("drawing-tables", "Revisions, hole table, status stamp", "Drawings",
       "Add a revision table, a hole table with tagged holes, the ISO 2768 tolerance table, view labels, a status "
       "stamp and notes for the fillets and chamfers; check the drawing is ready to release.",
       "revision table revisions rev history hole table hole chart tags coordinates status stamp preliminary "
       "approved view labels captions tolerance table iso 2768 fillet note chamfer note check review release "
       "checklist missing callouts", "update_drawing",
       "Add revision B 'holes moved', a hole table and a PRELIMINARY stamp to the drawing."),
    _f("drawing-set", "Drawing set in one PDF, ANSI sheets, tables to CSV", "Drawings",
       "Export every drawing page into one numbered PDF, draw on ANSI A to E sheets, write the tables as CSV.",
       "multi page pdf drawing set all pages sheets numbered ansi letter tabloid inch sheet csv tables",
       "export_drawing", "Export all the drawings into one PDF."),
    # -- assemblies --------------------------------------------------------------------------------
    _f("assembly", "Assembly", "Assemblies",
       "Put parts together in an assembly; repeated parts share their geometry.",
       "assemble assembly parts link links container product", "create_assembly add_part",
       "Make an assembly with the base plate and two copies of the bracket."),
    _f("joints", "Mate parts with joints", "Assemblies",
       "Fix parts, or mate them with fixed, revolute, slider and other joints (FreeCAD 1.0+).",
       "joint joints mate constrain constraint fixed revolute slider hinge align coincident", "add_joint",
       "Fix the plate and mate the bracket's bottom face to the plate's top face."),
    _f("interference", "Collisions and clearance", "Assemblies",
       "Find parts that overlap or touch, and how far apart the others are.",
       "interference collision collide clash overlap clearance gap touch touching", "check_interference",
       "Check the assembly for collisions."),
    _f("bom", "Bill of materials", "Assemblies",
       "List an assembly's parts with quantities, materials and masses.",
       "bom parts list quantity quantities count", "bill_of_materials",
       "Make a bill of materials for the assembly."),
    _f("joint-edit", "Edit joints and limits", "Assemblies",
       "Change a joint in place: references, offset, angle, type, or its angle and length limits.",
       "edit joint change joint limit limits range stop travel min max angle length suppress screw belt",
       "edit_joint", "Limit the lid's hinge to 0 to 110 degrees."),
    _f("motion", "Motion study", "Assemblies",
       "Turn a hinge or move a slider through its range and find where parts collide; optional animation.",
       "motion study simulate simulation animate animation kinematics range of motion open close sweep "
       "travel collision gif frames", "motion_study",
       "Does the lid open to 110 degrees without hitting the hinge?"),
    _f("dynamics", "Dynamic simulation", "Assemblies",
       "Simulate an assembly over time: gravity, motors, springs, forces, joint stops and contact; joint forces, "
       "motor torque and power, optional animation.",
       "dynamics dynamic physics simulation simulate rigid body gravity fall drop swing pendulum motor torque "
       "power spring damper friction contact collide bounce floor force reaction time animation gif",
       "simulate_dynamics", "Let the arm fall from horizontal: how fast does it hit the stop?"),
    _f("explode", "Exploded view", "Assemblies",
       "Move an assembly's parts apart for screenshots and exploded drawings with balloons, and back. "
       "The ribbon's Explode and Assemble buttons do the same.",
       "explode exploded view disassemble apart spread collapse assemble assembly drawing balloons",
       "explode_assembly", "Show the assembly exploded and make an exploded drawing with balloons."),
    _f("parts-board", "Parts on a board", "Assemblies",
       "Show an assembly's parts separated, lying flat side by side on a board: a parts overview for "
       "screenshots and drawings. The ribbon's Board button does the same.",
       "board parts board lay out layout laid out flat separate separated side by side parts overview knolling "
       "kit tray plate table spread assembly",
       "explode_assembly", "Lay the parts of the assembly out on a board."),
    _f("step-assembly", "Assembly from a STEP file", "Assemblies",
       "Turn a multi-body STEP (IGES, BREP) file into an assembly, one part per solid; identical solids are "
       "counted together.",
       "import step assembly multi body bodies solids another cad solidworks inventor fusion onshape product "
       "structure identical parts bom", "import_assembly",
       "Import gearbox.step as an assembly and list its parts."),
    _f("assembly-mass", "Assembly mass, centre of gravity and inertia", "Assemblies",
       "Total mass, centre of gravity and inertia (principal moments, about a point or an axis) of an assembly "
       "from its parts' materials, and which parts are grounded, held or free.",
       "mass weight centre center of gravity cog balance inertia moment of inertia principal axes rotor "
       "flywheel degrees of freedom dof free floating", "assembly_properties",
       "Where is the gearbox's centre of gravity, and what is its inertia about the output shaft?"),
    _f("part-edit", "Remove, replace, ground and move parts", "Assemblies",
       "Remove a part with its joints, swap it for another part or file keeping its joints, ground or unground, "
       "move or rename it.",
       "remove delete replace swap substitute exchange part ground unground fix free move rename",
       "edit_part", "Replace the M6 bolt with the M8 one."),
    _f("part-pattern", "Pattern parts", "Assemblies",
       "Copies of a part in a row, grid or circle, held to the original so they move with it.",
       "pattern array copies repeat circular linear grid bolt circle row instances", "pattern_part",
       "Put six of the bolt around the flange's axis."),
    _f("hole-alignment", "Holes that line up", "Assemblies",
       "Find holes in mating parts that are offset or of different sizes, where a bolt would not pass.",
       "hole alignment misaligned offset bolt pin dowel line up coaxial mating holes pattern mismatch",
       "check_interference", "Do the bolt holes in the bracket and the plate line up?"),
    # -- standard parts ----------------------------------------------------------------------------
    _f("standard-parts", "Screws, nuts, bearings, gears and other standard parts", "Standard parts",
       "Catalogue parts from ISO tables: socket head, hex, countersunk and button head screws, nuts, washers, "
       "dowel pins, ball bearings, involute spur gears and racks, T-slot aluminium profiles.",
       "standard part parts library catalogue catalog fastener screw bolt nut washer dowel pin bearing 608 6204 "
       "gear spur involute rack pinion module teeth extrusion profile t-slot tslot 2020 4040 iso 4762 4017 4032 "
       "7089 8734 din 912 933 m3 m4 m5 m6 m8 mcmaster inch shcs 1/4-20 #10-32 sae uss asme set screw grub screw "
       "threaded rod studding stud lock nut nyloc nylon insert jam nut thin nut flange nut spring washer split "
       "lock washer fine thread m8x1 hex cap screw button head 10511 985 127 4026 4029 976 6923 helical gear "
       "internal gear ring gear planetary timing pulley gt2 htd belt sprocket chain iso 606 shaft collar din 705 "
       "circlip retaining ring 471 472 spline shaft iso 14", "add_standard_part",
       "Add a 6204 ball bearing and a 20-tooth module 2 spur gear meshing with a 31-tooth one."),
    _f("fasten", "Put screws in the holes", "Standard parts",
       "Fill drilled holes with matching screws (and washers and nuts): size, seat and length from the holes.",
       "fasten fastener fasteners screws bolts bolt up mounting holes counterbore countersink nut washer length "
       "grip insert populate lock nut nyloc flange nut thin nut", "fasten",
       "Put M4 screws in all the mounting holes of the plate, with nuts underneath."),
    _f("print-hardware", "Heat-set inserts, nut traps and magnet pockets", "Standard parts",
       "Pockets for 3D printed parts: holes for brass heat-set inserts, captive nut traps (with a slot to slide "
       "the nut in) and magnet pockets, sized with print clearance; fasten then puts the hardware in.",
       "3d print printing printed heat set heat-set threaded insert inserts ruthex cnc kitchen nut trap captive "
       "nut hex pocket slot magnet magnets neodymium pocket press fit clearance maker", "hardware_pocket",
       "Add M3 heat-set inserts at the four corners of the lid and 6x3 magnet pockets in the base."),
    # -- advanced ----------------------------------------------------------------------------------
    _f("python", "Run Python in FreeCAD", "Advanced",
       "For anything the other tools cannot do; asks you before it runs.",
       "python script code macro api custom freecad", "run_python",
       "Use Python in FreeCAD to list every object's volume."),
)


def features_public(available: Iterable[str], disabled: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """The catalog as the page sees it.

    ``available``: the tools this app offers (before the user's Settings); ``disabled``: the ones
    turned off in Settings. An entry needing a tool that is not offered is left out; one needing a
    tool that is turned off is listed with ``enabled`` False and the tools that are ``off``.
    """
    have = set(available)
    off = set(disabled)
    out = []
    for f in FEATURES:
        if not set(f.tools) <= have:
            continue
        out.append({
            "id": f.id, "title": f.title, "category": f.category, "summary": f.summary,
            "keywords": list(f.keywords) + list(f.tools), "prompt": f.prompt,
            "enabled": not (set(f.tools) & off), "off": [t for t in f.tools if t in off],
        })
    return out
