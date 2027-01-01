"""The scripted conversations of the capability films (``make_capabilities.py``), and what each film does.

A stand-in for a model, like ``showcase_model.py``: fixed sequences of real tool calls over the
OpenAI-compatible protocol of ``tests/scripted_model.py``, some of which read the previous tool results the
way a model would (face names, the safety factor, the mass). FreeCAD builds the parts and the analysis
programs compute every number the replies quote: CalculiX and Gmsh for stress, OpenFOAM for
flow, the ``dynamics`` solver for motion, PrusaSlicer for printing. Nothing here is a picture or a number
made up for the film; a reply only words what the tools returned.

Each film is a dict: ``id``, ``title``, ``tagline`` and ``outro`` (the cards), ``prompts`` (what is typed),
``steps`` (the model's side), ``actions`` (what ``capabilities.js`` does on the page) and ``expect``
(text the page must have shown, checked before a film is written).

Try a film's tool calls without the app, in FreeCAD's Python (prints every result):

    /path/to/freecad/python tools/demo/capabilities_model.py FILM
"""

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import scripted_model  # noqa: E402  (tests/scripted_model.py)

_names = {}


def _json(results, i=0):
    return json.loads(results[i])


def _created(results, i=0, key=None):
    created = _json(results, i)["created"]
    name = created if isinstance(created, str) else created["name"]
    if key:
        _names[key] = name
    return name


def _elements(results, i=0):
    return [e["name"] for e in _json(results, i)["elements"]]


def _call(tool, /, **args):
    return (tool, args)


def _load(*groups):
    return _call("load_tools", groups=list(groups))


def _mass_kg(results, i=0):
    data = _json(results, i)
    return float((data.get("total") or data)["mass_g"]) / 1000.0


# ====================================================================== 1. strength: FEA and a redesign

STRENGTH_PROMPT = ("A 120 kg motor hangs on the end of a wall bracket, 150 mm out from the wall. Design the "
                   "bracket in 6061-T6 aluminium: a 120 x 80 x 12 mm wall plate with four M8 holes and a 30 x 12 mm "
                   "arm. Check it with FEA for a safety factor of 2 and strengthen it until it passes.")
STRENGTH_LOAD = 120 * 9.81  # N
PLATE_W, PLATE_T, PLATE_H = 120.0, 12.0, 80.0
ARM_W, ARM_H, ARM_L = 30.0, 12.0, 150.0
ARM_Z = PLATE_H - 14.0 - ARM_H  # the arm's underside
RIB_H = 40.0  # the gusset under the arm: as tall as the plate allows, along the arm
RIB_L = 110.0
RIB_T = 12.0


def _stress(results, i=0):
    return _json(results, i)


def _sf(res):
    return float(res.get("safety_factor") or res.get("safety_factor_yield") or 0)


def _strength_first(results):
    res = _stress(results, 0)
    _names["sf1"] = _sf(res["safety"])
    _names["mass1"] = _mass_kg(results, 1)
    return ("CalculiX says **no**: the peak von Mises stress is **%.0f MPa** where the arm leaves the plate, a "
            "safety factor of only **%.2f** against the 276 MPa yield of 6061-T6. The arm bends at its root, so "
            "I'll put a %g mm gusset under it and check again." % (
                res["stress"]["max_von_mises_mpa"], _names["sf1"], RIB_T),
            [_call("create_sketch", plane="YZ", body="none", label="Gusset profile", geometry=[
                {"type": "polygon", "points": [[PLATE_T - 1, ARM_Z + 1], [PLATE_T + RIB_L, ARM_Z + 1],
                                               [PLATE_T - 1, ARM_Z - RIB_H]]}])])


def _strength_second(results):
    res = _stress(results, 0)
    sf = _sf(res["safety"])
    mass = _mass_kg(results, 1)
    return ("With the gusset it **passes**: peak von Mises stress **%.0f MPa**, safety factor **%.2f** (it was "
            "%.2f), and the arm's tip now deflects %.2f mm under the motor. The bracket weighs %.2f kg, %.0f g "
            "more than before. Both runs are kept under **Simulations**, so after any later change one click "
            "reruns them." % (res["stress"]["max_von_mises_mpa"], sf, _names["sf1"],
                               res["displacement"]["max_displacement_mm"], mass, 1000 * (mass - _names["mass1"])),
            [])


STRENGTH_STEPS = [
    ("I'll build the wall plate with its four M8 clearance holes and the arm, then load the arm's end with "
     "the motor's weight (120 kg × 9.81 = 1177 N) and hold the plate's back face where it is bolted.",
     [_load("simulation"),
      _call("create_primitive", kind="box", length=PLATE_W, width=PLATE_T, height=PLATE_H,
            position=[-PLATE_W / 2, 0, 0], label="Wall plate"),
      _call("create_primitive", kind="box", length=ARM_W, width=ARM_L, height=ARM_H,
            position=[-ARM_W / 2, PLATE_T, ARM_Z], label="Arm")]),
    lambda r: ("", [_call("boolean", operation="union", base=_created(r, 1), tools=[_created(r, 2)],
                          label="Bracket")]),
    lambda r: ("", [_call("get_topology", object=_created(r, key="bracket"), kind="faces", aligned="-y")]),
    lambda r: ("", [_call("hole", object=_names["bracket"], face=_elements(r)[0], size="M8", kind="clearance",
                          through_all=True, label="Bracket",
                          positions=[[x, 0, z] for x in (-45, 45) for z in (14, 66)])]),
    lambda r: ("", [_call("set_material", objects=[_created(r, key="part")], material="aluminium 6061-T6"),
                    _call("get_topology", object=_names["part"], kind="faces", aligned="-y", at="min_y"),
                    _call("get_topology", object=_names["part"], kind="faces", aligned="+y", at="max_y")]),
    lambda r: ("", [_call("analyze_stress", object=_names["part"], fixed_faces=_elements(r, 1),
                          loads=[{"faces": _elements(r, 2), "force": STRENGTH_LOAD, "direction": [0, 0, -1]}],
                          mesh="coarse"),
                    _call("mass_properties", objects=[_names["part"]])]),
    _strength_first,
    lambda r: ("", [_call("extrude", profile=_created(r), length=RIB_T, symmetric=True, label="Gusset")]),
    lambda r: ("", [_call("boolean", operation="union", base=_names["part"], tools=[_created(r)],
                          label="Bracket")]),
    lambda r: ("", [_call("get_topology", object=_created(r, key="part2"), kind="faces", aligned="-y", at="min_y"),
                    _call("get_topology", object=_names["part2"], kind="faces", aligned="+y", at="max_y"),
                    _call("set_material", objects=[_names["part2"]], material="aluminium 6061-T6")]),
    lambda r: ("", [_call("analyze_stress", object=_names["part2"], fixed_faces=_elements(r, 0),
                          loads=[{"faces": _elements(r, 1), "force": STRENGTH_LOAD, "direction": [0, 0, -1]}],
                          mesh="coarse"),
                    _call("mass_properties", objects=[_names["part2"]])]),
    _strength_second,
]


# ====================================================================== 2. motion: dynamics, then FEA

MOTION_PROMPT = ("Build a motorised arm: a 40 x 40 x 400 mm steel post, and on a pivot near its top a 300 mm long, "
                 "25 x 6 mm aluminium arm that carries an 80 x 50 x 60 mm steel tool block, hanging down. The motor "
                 "must swing the arm up to horizontal in 0.3 s. What torque and power does the motor need, and does "
                 "the arm hold at its worst moment?")
POST = 40.0
PIVOT_Z = 380.0
ARM_LEN, ARM_B, ARM_T = 300.0, 25.0, 6.0
PIVOT_R = 5.0
ARM_TOP = PIVOT_Z + 15
ARM_BOTTOM = ARM_TOP - ARM_LEN
TOOL = (80.0, 50.0, 60.0)


def _motion_sim(results):
    sim = _json(results, 0)
    joint = sim["joints"][0]
    drive = joint["angle"]["drive_torque_Nm"]
    power = joint["angle"].get("drive_power_W") or {}
    text = ("The dynamics solver swung it up in 0.3 s: the motor needs **%.1f N·m** at its peak (%.1f N·m RMS)"
            % (drive["peak"], drive["rms"]))
    if power.get("peak") is not None:
        text += " and up to **%.0f W**" % power["peak"]
    text += (", then %.1f N·m to hold the arm level. The largest force on the arm comes at t = %.2f s; I'll put "
             "exactly those loads on the arm and check its stress with CalculiX." % (
                 drive["end"], sim["part_loads"]["at_s"]))
    return (text, [_call("analyze_stress", mesh="coarse", **sim["analyze_stress_arguments"])])


def _motion_done(results):
    res = _json(results, 0)
    return ("At its worst moment the arm sees **%.0f MPa** peak von Mises stress, a safety factor of **%.1f** "
            "against the yield of 6061-T6, so it holds. The run is kept under **Simulations**: press play to "
            "watch it again; the chart shows the joint's angle and the motor's torque over time." % (
                res["stress"]["max_von_mises_mpa"], res["safety"]["safety_factor"]), [])


def _motion_parts(r):
    _names.update(post_edge=_elements(r, 2)[0], arm_edge=_elements(r, 3)[0], arm_end=_elements(r, 4)[0],
                  tool_top=_elements(r, 5)[0])
    return ("", [_call("add_part", source=_names["post"], label="Post"),
                 _call("add_part", source=_names["arm"], label="Arm"),
                 _call("add_part", source=_names["tool"], label="Tool")])


def _motion_joints(r):
    post, arm, tool = (_json(r, i)["added"]["name"] for i in range(3))
    _names["arm_part"] = arm
    return ("", [_call("add_joint", type="revolute", a="%s:%s" % (post, _names["post_edge"]),
                       b="%s:%s" % (arm, _names["arm_edge"]), orientation="aligned", label="Motor"),
                 _call("add_joint", type="fixed", a="%s:%s" % (arm, _names["arm_end"]),
                       b="%s:%s" % (tool, _names["tool_top"]), orientation="opposed", label="Tool mount")])


MOTION_STEPS = [
    ("I'll model the post and the arm with a %g mm pivot hole each and the tool block, put them in an assembly "
     "with a revolute joint at the pivot and the tool fixed to the arm, and let the motor move the joint 90° in "
     "0.3 s." % (2 * PIVOT_R),
     [_load("assemblies", "dynamics", "simulation"),
      _call("create_primitive", kind="box", length=POST, width=POST, height=PIVOT_Z + 20,
            position=[-POST / 2, -POST / 2, 0], label="Post"),
      _call("create_primitive", kind="box", length=ARM_B, width=ARM_T, height=ARM_LEN,
            position=[-ARM_B / 2, POST / 2, ARM_BOTTOM], label="Arm"),
      _call("create_primitive", kind="box", length=TOOL[0], width=TOOL[1], height=TOOL[2],
            position=[-TOOL[0] / 2, POST / 2 + ARM_T / 2 - TOOL[1] / 2, ARM_BOTTOM - TOOL[2]], label="Tool"),
      _call("create_primitive", kind="cylinder", radius=PIVOT_R, height=POST + ARM_T + 2,
            position=[0, -POST / 2 - 1, PIVOT_Z], rotation_axis=[1, 0, 0], rotation_angle=-90, label="Pivot")]),
    lambda r: ("", [_call("boolean", operation="cut", base=_created(r, 1), tools=[_created(r, 4)], label="Post"),
                    _call("create_primitive", kind="cylinder", radius=PIVOT_R, height=POST + ARM_T + 2,
                          position=[0, -POST / 2 - 1, PIVOT_Z], rotation_axis=[1, 0, 0], rotation_angle=-90,
                          label="Pivot")])
    if not _names.update(arm_box=_created(r, 2), tool=_created(r, 3)) else None,
    lambda r: ("", [_call("boolean", operation="cut", base=_names["arm_box"], tools=[_created(r, 1)], label="Arm")])
    if not _names.update(post=_created(r, 0)) else None,
    lambda r: ("", [_call("set_material", objects=[_names["post"], _names["tool"]], material="S355"),
                    _call("set_material", objects=[_created(r, 0, key="arm")], material="aluminium 6061-T6"),
                    _call("get_topology", object=_names["post"], kind="edges", type_filter="Circle",
                          near=[0, POST / 2, PIVOT_Z], limit=1),
                    _call("get_topology", object=_names["arm"], kind="edges", type_filter="Circle",
                          near=[0, POST / 2, PIVOT_Z], limit=1),
                    _call("get_topology", object=_names["arm"], kind="faces", aligned="-z", at="min_z"),
                    _call("get_topology", object=_names["tool"], kind="faces", aligned="+z", at="max_z"),
                    _call("create_assembly", label="Motorised arm")]),
    _motion_parts,
    _motion_joints,
    lambda r: ("", [_call("simulate_dynamics", duration=0.5, steps=100, csv="motion/arm.csv",
                          joints=[{"joint": "Motor", "move_to": 90, "move_time": 0.3}], loads_on=_names["arm_part"])]),
    _motion_sim,
    _motion_done,
]


# ====================================================================== 3. wind: CFD, then FEA

WIND_PROMPT = ("A 1000 x 600 x 20 mm aluminium sign sits on top of a 2 m steel pole, a 60 mm tube with a 4 mm "
               "wall, standing on the ground. What wind load does it take in a 30 m/s storm, and does the pole "
               "hold? Use OpenFOAM for the wind.")
POLE_R, POLE_WALL, POLE_H = 30.0, 4.0, 2000.0
SIGN = (1000.0, 20.0, 600.0)
WIND = 30.0


def _wind_flow(results):
    flow = _json(results, 0)
    return ("OpenFOAM's answer: the storm pushes on it with **%.0f N** of drag (a drag coefficient of %.2f on the "
            "%.2f m² it shows the wind), acting about the middle of the sign. For the pole that is a classic case, "
            "a cantilever tube with a point load 1.8 m up, so the beam calculation checks it." % (
                flow["drag_n"], flow["drag_coefficient"], flow["frontal_area_mm2"] / 1e6),
            [_call("beam_calc", section="tube", diameter=2 * POLE_R, inner_diameter=2 * (POLE_R - POLE_WALL),
                   case="cantilever_point", length=POLE_H, load=round(flow["drag_n"], 1),
                   position=POLE_H - SIGN[2] / 2 + 100, material="S235")])


def _wind_answer(results):
    res = _json(results, 0)
    sf = res["safety_factor"]
    verdict = ("it holds" if sf >= 2 else "it holds, but with too little margin for a storm" if sf >= 1
               else "it would bend")
    return ("The wind bends the pole with **%.0f N·m** at its foot, where the stress reaches **%.0f MPa**: a safety "
            "factor of **%.2f** against S235's yield, so %s. The top sways about %.0f mm (%s). The pressure on the "
            "sign and pole is in the 3D view: red where the wind hits, blue where it pulls." % (
                res["max_moment_nm"], res["max_stress_mpa"], sf, verdict, res["max_deflection"],
                res["deflection_ratio"]), [])


WIND_STEPS = [
    ("I'll model the sign and its pole as one part, put it in a 30 m/s stream of air with the ground under it, "
     "and let OpenFOAM work out the force.",
     [_load("flow", "engineering"),
      _call("create_primitive", kind="cylinder", radius=POLE_R, height=POLE_H, label="Pole"),
      _call("create_primitive", kind="cylinder", radius=POLE_R - POLE_WALL, height=POLE_H, label="Bore"),
      _call("create_primitive", kind="box", length=SIGN[0], width=SIGN[1], height=SIGN[2],
            position=[-SIGN[0] / 2, -POLE_R + 2 - SIGN[1], POLE_H - SIGN[2] + 100], label="Sign panel")]),
    lambda r: ("", [_call("boolean", operation="cut", base=_created(r, 1), tools=[_created(r, 2)], label="Pole")])
    if not _names.update(panel=_created(r, 3)) else None,
    lambda r: ("", [_call("boolean", operation="union", base=_created(r), tools=[_names["panel"]], label="Sign")]),
    lambda r: ("", [_call("analyze_flow", object=_created(r), speed=WIND, direction=[0, 1, 0], ground="fixed",
                          mesh="coarse", plot="surface_pressure", view="iso")]),
    _wind_flow,
    _wind_answer,
]


# ====================================================================== 4. sheet metal: part, flat pattern, quote

SHEET_PROMPT = ("Design a 1.5 mm stainless 304 enclosure for a 160 x 100 x 50 mm controller: four walls with 14 mm "
                "lips inside for the lid, four M4 self-clinching nuts in the lips, louvres in both side walls and a "
                "20 x 10 mm cut-out for USB in the front. Give me the flat pattern as DXF with bend notes, the press "
                "brake setup sheet, and a quote for 20 and 200 pieces.")
BOX = (160.0, 100.0, 50.0)
LIP = 14.0


def _sheet_done(results):
    part, cost = _json(results, 0), _json(results, 4)
    batches = {b["quantity"]: b for b in cost["batches"]}
    blank = part.get("blank") or {}
    size = blank.get("size_mm") or [0, 0]
    return ("The enclosure is made: %d bends, a %.0f × %.0f mm blank of %.2f kg. In the files:\n\n"
            "- `enclosure-flat.dxf`, the 1:1 flat pattern with bend lines and notes (and an SVG to preview)\n"
            "- `enclosure-setup.csv`, the press brake sheet: each bend in order, the angle to bend to with "
            "springback, the V die and the force\n"
            "- `enclosure-quote.md`, the estimate: **%.2f %s** a piece for 20, **%.2f %s** a piece for 200 (laser "
            "cutting, bending and the clinch nuts; an estimate, not a quote)." % (
                len(part.get("bends") or []), size[0], size[1], blank.get("mass_kg") or 0,
                batches[20]["per_part"], cost.get("currency", "EUR"), batches[200]["per_part"],
                cost.get("currency", "EUR")), [])


SHEET_STEPS = [
    ("A box of four walls on the base, a lip on each wall, then the nuts, louvres and the USB cut-out.",
     [_load("sheet_metal", "costing"),
      _call("sheet_metal", thickness=1.5, material="stainless 304", width=BOX[0], length=BOX[1], label="Enclosure",
            flanges=[{"id": "F1", "edge": "front", "height": BOX[2]}, {"id": "F2", "edge": "right", "height": BOX[2]},
                     {"id": "F3", "edge": "back", "height": BOX[2]}, {"id": "F4", "edge": "left", "height": BOX[2]},
                     {"id": "L1", "edge": "F1", "height": LIP, "offset_start": 16, "offset_end": 16},
                     {"id": "L2", "edge": "F2", "height": LIP, "offset_start": 16, "offset_end": 16},
                     {"id": "L3", "edge": "F3", "height": LIP, "offset_start": 16, "offset_end": 16},
                     {"id": "L4", "edge": "F4", "height": LIP, "offset_start": 16, "offset_end": 16}],
            cutouts=[{"id": "USB", "face": "F1", "shape": "rect", "center": [BOX[0] / 2, 25], "width": 20,
                      "height": 10, "radius": 1}],
            forms=[{"id": "V%d%d" % (f, i), "type": "louvre", "face": "F%d" % f, "center": [25 + 16 * i, 25],
                    "length": 28, "width": 7, "height": 2.5, "angle": 90} for f in (2, 4) for i in range(4)],
            hardware=[{"id": "N%s%d" % (lip, i), "type": "nut", "thread": "M4", "face": lip,
                       "center": [u, LIP / 2 + 1.5]}
                      for lip, u0, u1 in (("L1", 30, BOX[0] - 30), ("L3", 30, BOX[0] - 30))
                      for i, u in enumerate((u0, u1))])]),
    lambda r: ("", [_call("export_flat_pattern", object=_created(r, 1, key="box"), path="enclosure-flat.dxf",
                          bend_notes=True),
                    _call("export_flat_pattern", object=_names["box"], path="enclosure-flat.svg"),
                    _call("export_flat_pattern", object=_names["box"], path="enclosure-setup.csv"),
                    _call("estimate_cost", object=_names["box"], quantities=[20, 200],
                          path="enclosure-quote.md")])
    if not _names.update(box_result=r[1]) else None,
    lambda r: _sheet_done([_names["box_result"]] + r),
]


# ====================================================================== 5. printing: hardware, screws, slicing

PRINT_PROMPT = ("Make a 3D printed bracket that holds a 60 mm fan on a 2020 aluminium extrusion: an 8 mm fan plate "
                "with the 57 mm opening and M3 brass heat-set inserts on the 50 mm hole pattern, and a foot with two "
                "counterbored M5 holes for T-nuts. Put the screws in, then slice it for a Prusa MK4 in PETG and tell "
                "me the print time, filament and cost.")
PLATE_H, PLATE_T, FOOT_L, FOOT_T = 70.0, 8.0, 32.0, 8.0
FAN_Z = FOOT_T + 32.0  # the fan's centre


def _duration(seconds):
    minutes = int(round(seconds / 60.0))
    return "%d h %02d min" % divmod(minutes, 60) if minutes >= 60 else "%d min" % minutes


def _print_done(results):
    sl, cost = _json(results, 0), _json(results, 1)
    est = sl.get("estimate") or {}
    per = {b["quantity"]: b for b in cost["batches"]}
    cur = cost.get("currency", "EUR")
    return ("Sliced by **%s** with the %s profiles: **%s** and %.0f g of PETG. The inserts sit in 4.0 mm pockets "
            "with a lead-in chamfer, and the screws and inserts are placed and checked for clashes. "
            "Printing it costs about **%.2f %s** for one, **%.2f %s** each for 20 (an estimate). The print files are "
            "%s, ready for the printer." % (
                sl["slicer"]["slicer"], sl["presets"]["printer"], _duration(float(est.get("print_time_s") or 0)),
                float(est.get("filament_g") or 0), per[1]["per_part"], cur, per[20]["per_part"], cur,
                " and ".join("`%s`" % os.path.basename(f) for f in sl.get("files") or [])), [])


PRINT_STEPS = [
    ("The fan plate stands up from the foot, with the fan's opening cut through it; then the inserts, the "
     "counterbores and the screws.",
     [_load("standard_parts", "printing", "costing"),
      _call("create_primitive", kind="box", length=60, width=PLATE_T, height=PLATE_H, position=[-30, 0, 0],
            label="Fan plate"),
      _call("create_primitive", kind="box", length=60, width=FOOT_L, height=FOOT_T, position=[-30, 0, 0],
            label="Foot"),
      _call("create_primitive", kind="cylinder", radius=28.5, height=PLATE_T + 2, position=[0, -1, FAN_Z],
            rotation_axis=[1, 0, 0], rotation_angle=-90, label="Fan opening")]),
    lambda r: ("", [_call("boolean", operation="union", base=_created(r, 1), tools=[_created(r, 2)], label="Bracket")])
    if not _names.update(opening=_created(r, 3)) else None,
    lambda r: ("", [_call("boolean", operation="cut", base=_created(r), tools=[_names["opening"]], label="Fan bracket")]),
    lambda r: ("", [_call("get_topology", object=_created(r, key="fan"), kind="faces", aligned="-y", at="min_y")]),
    lambda r: ("", [_call("hardware_pocket", object=_names["fan"], face=_elements(r, 0)[0], kind="heat_set_insert",
                          size="M3", chamfer=0.5, label="Fan bracket",
                          positions=[[x, 0, FAN_Z + z] for x in (-25, 25) for z in (-25, 25)])]),
    lambda r: ("", [_call("get_topology", object=_created(r, key="fan2"), kind="faces", aligned="+z",
                          near=[0, 24, FOOT_T], limit=1)]),
    lambda r: ("", [_call("hole", object=_names["fan2"], face=_elements(r)[0], size="M5", head="counterbore",
                          through_all=True, positions=[[-18, 21, FOOT_T], [18, 21, FOOT_T]], label="Fan bracket")]),
    lambda r: ("", [_call("fasten", object=_created(r, key="fan3"), grip=3),
                    _call("set_material", objects=[_names["fan3"]], material="PETG")]),
    lambda r: ("", [_call("slice_for_print", objects=[_names["fan3"]], printer="Prusa MK4", material="PETG",
                          orientation="auto")]),
    lambda r: ("", [_call("estimate_cost", object=_names["fan3"], process="fdm", material="PETG", quantities=[1, 20])])
    if not _names.update(slice=r[0]) else None,
    lambda r: _print_done([_names["slice"]] + r),
]


# ====================================================================== 6. show: catalogue parts, explode, render

SHOW_PROMPT = ("Make a small gear stage: a 20-tooth and a 40-tooth module 1.5 spur gear on 8 and 12 mm steel shafts, "
               "in a 110 x 60 x 8 mm aluminium base plate with a 608 and a 6001 bearing pressed in. Then make it look "
               "real: anodised blue plate, brass gears, chrome shafts, on a walnut workbench in warm evening light. "
               "Show it exploded and render a picture.")
M, Z1, Z2 = 1.5, 20, 40
CENTRES = M * (Z1 + Z2) / 2  # 45 mm
BASE_T = 8.0
GEAR_Z = BASE_T + 3.0


def _show_parts(r):
    plate = _json(r, 0)["added"]["name"]
    _names["show_plate"] = plate
    return ("", [
        _call("add_standard_part", type="ball_bearing", size="608", position=[0, 0, 1], assembly="Gear stage"),
        _call("add_standard_part", type="ball_bearing", size="6001", position=[CENTRES, 0, 0], assembly="Gear stage"),
        _call("add_standard_part", type="spur_gear", module=M, teeth=Z1, face_width=12, bore=8, hub_diameter=16,
              hub_length=4, position=[0, 0, GEAR_Z], assembly="Gear stage", label="Pinion"),
        _call("add_standard_part", type="spur_gear", module=M, teeth=Z2, face_width=12, bore=12, hub_diameter=22,
              hub_length=4, mesh_with="Pinion", mesh_angle=0, assembly="Gear stage", label="Gear")])


def _show_shafts(r):
    _names["show_std"] = [_json(r, i)["created"]["name"] for i in range(4)]
    return ("", [_call("create_primitive", kind="cylinder", radius=4, height=36, position=[0, 0, 1], label="Shaft 8"),
                 _call("create_primitive", kind="cylinder", radius=6, height=36, position=[CENTRES, 0, 0],
                       label="Shaft 12")])


def _show_explode(r):
    bearings, gears = _names["show_std"][:2], _names["show_std"][2:]
    shafts = _names["show_shafts"]
    return ("", [_call("explode_assembly", assembly="Gear stage", steps=[
        {"parts": shafts, "direction": [0, 0, 1], "distance": 70},
        {"parts": gears, "direction": [0, 0, 1], "distance": 40},
        {"parts": bearings, "direction": [0, 0, 1], "distance": 18}])])


SHOW_STEPS = [
    ("The plate first, with the two bearing seats; then the bearings and gears from the catalogue, meshed at "
     "%g mm centres, and the shafts." % CENTRES,
     [_load("assemblies", "standard_parts", "rendering"),
      _call("create_primitive", kind="box", length=110, width=60, height=BASE_T, position=[-32, -30, 0],
            label="Base plate"),
      _call("create_primitive", kind="cylinder", radius=11, height=BASE_T, position=[0, 0, 1], label="Seat 608"),
      _call("create_primitive", kind="cylinder", radius=14, height=BASE_T, position=[CENTRES, 0, 0],
            label="Seat 6001")]),
    lambda r: ("", [_call("boolean", operation="cut", base=_created(r, 1), tools=[_created(r, 2), _created(r, 3)],
                          label="Base plate")]),
    lambda r: ("", [_call("create_assembly", label="Gear stage")]) if not _names.update(plate=_created(r)) else None,
    lambda r: ("", [_call("add_part", source=_names["plate"], assembly="Gear stage", label="Base plate")]),
    _show_parts,
    _show_shafts,
    lambda r: ("", [_call("add_part", source=_created(r, 0), assembly="Gear stage"),
                    _call("add_part", source=_created(r, 1), assembly="Gear stage")]),
    lambda r: ("Now the looks and the setting.",
               [_call("set_appearance", objects=[_names["show_plate"]], appearance="Anodised aluminium",
                      color=[0.12, 0.32, 0.72]),
                _call("set_appearance", objects=_names["show_std"][2:], appearance="Brass"),
                _call("set_appearance", objects=[_json(r, 0)["added"]["name"], _json(r, 1)["added"]["name"]],
                      appearance="Chrome"),
                _call("set_environment", name="Walnut workbench at dusk", background_top=[0.16, 0.12, 0.2],
                      background_bottom=[0.55, 0.36, 0.24], ambient=0.25, camera_light=0.4,
                      lights=[{"from": [-1.2, -0.6, 0.8], "color": [1.0, 0.72, 0.45], "intensity": 1.2},
                              {"from": [1, 0.5, 1.5], "color": [0.6, 0.7, 1.0], "intensity": 0.35}],
                      ground={"show": True, "appearance": "Walnut", "reflection": 0.15}, shadows=0.6,
                      shadow_softness=0.35)])
    if not _names.update(show_shafts=[_json(r, 0)["added"]["name"], _json(r, 1)["added"]["name"]]) else None,
    _show_explode,
    lambda r: ("", [_call("render_image", view="iso", width=1280, height=800, path="renders/gear-stage.png")]),
    ("The gear stage is built from catalogue parts: a 20- and a 40-tooth module 1.5 gear meshed at 45 mm centres "
     "(2:1), a 608 and a 6001 bearing in their seats, and the two shafts. It stands on a walnut workbench in warm "
     "evening light, exploded so each part shows, and the render is saved as `renders/gear-stage.png`. The "
     "assembly itself is unchanged: **Assemble** in the ribbon puts it back together.", []),
]


STRENGTH = {
    "id": "strength",
    "title": "Will it hold?",
    "tagline": "FEA with Gmsh and CalculiX on your computer, and a redesign until it passes.",
    "outro": "It checks a part the way an engineer would: the solver computes, the copilot decides.",
    "prompts": [STRENGTH_PROMPT],
    "steps": STRENGTH_STEPS,
    "poster_scene": "studies",
    "poster_after": 0.5,
    "expect": {"turn1": ["1.08", "passes"]},
    "actions": [
        {"do": "scene", "name": "project"},
        {"do": "caption", "text": "A new project. FreeCAD, Gmsh and CalculiX run unseen on this computer."},
        {"do": "project", "name": "Motor bracket", "description": "Wall bracket for a 120 kg motor"},
        {"do": "scene", "name": "ask"},
        {"do": "caption", "step": 1, "text": "One request: design the bracket, check it with FEA, fix it until it passes."},
        {"do": "prompt", "text": STRENGTH_PROMPT, "key": "turn1", "typeFactor": 4, "waitFactor": 2.5, "playIn": 24, "step": 1,
         "caption": "It builds the bracket, loads it with 1177 N and runs CalculiX.",
         "after": "Safety factor 1.08: it fails. The copilot adds a gusset, runs it again, and it passes."},
        {"do": "reveal", "text": "CalculiX says", "ms": 2600},
        {"do": "toend", "ms": 2400},
        {"do": "scene", "name": "result"},
        {"do": "caption", "step": 2, "text": "The stress is on the part in the 3D view: turn it to see where it peaks."},
        {"do": "orbit", "dx": 110, "dy": -12, "ms": 2200},
        {"do": "sleep", "ms": 1200},
        {"do": "scene", "name": "studies"},
        {"do": "caption", "step": 3, "text": "Every run is kept as a study: rerun it after a change and compare."},
        {"do": "studies", "ms": 3200},
    ],
}

MOTION = {
    "id": "motion",
    "title": "Mechanisms in motion",
    "tagline": "An assembly simulated over time, then its worst moment checked for stress.",
    "outro": "Rigid-body dynamics and FEA in one conversation, computed on your computer.",
    "prompts": [MOTION_PROMPT],
    "steps": MOTION_STEPS,
    "poster_scene": "play",
    "poster_after": 2.5,
    "expect": {"turn1": ["20.0 N·m", "131 W", "safety factor of **9.0**".replace("**", "")]},
    "actions": [
        {"do": "scene", "name": "project"},
        {"do": "caption", "text": "A new project: a motorised arm that carries a 2 kg tool."},
        {"do": "project", "name": "Motorised arm", "description": "Pick-and-place arm, 90 degrees in 0.3 s"},
        {"do": "scene", "name": "ask"},
        {"do": "caption", "step": 1, "text": "Ask for the mechanism, the motor it needs and whether it holds."},
        {"do": "prompt", "text": MOTION_PROMPT, "key": "turn1", "typeFactor": 4, "waitFactor": 2.5, "playIn": 24, "step": 1,
         "caption": "It models three parts, joins them in an assembly and runs the dynamics solver.",
         "after": "Motor: 20 N·m peak, 131 W. The loads of the worst moment go into CalculiX: it holds."},
        {"do": "reveal", "text": "The dynamics solver", "ms": 3000},
        {"do": "toend", "ms": 2000},
        {"do": "scene", "name": "play"},
        {"do": "caption", "step": 2, "text": "Play the run in the 3D view, with the angle and the motor torque charted."},
        {"do": "timeline", "chart": True, "speed": 0.25, "loop": True, "ms": 7000},
        {"do": "scene", "name": "studies"},
        {"do": "caption", "step": 3, "text": "The run and the stress check are saved as studies, to rerun after a change."},
        {"do": "studies", "ms": 3000},
    ],
}

WINDFILM = {
    "id": "wind",
    "title": "Wind and flow",
    "tagline": "OpenFOAM works out the wind load; the copilot checks what carries it.",
    "outro": "Flow analysis with OpenFOAM, offline on your computer: drag, lift, pressure drop.",
    "prompts": [WIND_PROMPT],
    "steps": WIND_STEPS,
    "poster_scene": "result",
    "poster_after": 1.0,
    "expect": {"turn1": ["450 N", "88 MPa", "2.68"]},
    "actions": [
        {"do": "scene", "name": "project"},
        {"do": "caption", "text": "A new project: a road sign in a storm."},
        {"do": "project", "name": "Road sign", "description": "Sign on a 2 m pole, 30 m/s wind"},
        {"do": "scene", "name": "ask"},
        {"do": "caption", "step": 1, "text": "Ask for the wind load and whether the pole holds."},
        {"do": "prompt", "text": WIND_PROMPT, "key": "turn1", "typeFactor": 4, "waitFactor": 8, "playIn": 16, "step": 1,
         "caption": "It models the sign and runs OpenFOAM: a turbulent 30 m/s stream, about 40 s here.",
         "after": "450 N of drag from OpenFOAM, then the pole as a cantilever: safety factor 2.68."},
        {"do": "reveal", "text": "OpenFOAM's answer", "ms": 2600},
        {"do": "toend", "ms": 1800},
        {"do": "scene", "name": "result"},
        {"do": "caption", "step": 2, "text": "The pressure of the wind on the sign, in the 3D view."},
        {"do": "orbit", "dx": 260, "dy": 0, "ms": 3200},
        {"do": "sleep", "ms": 1200},
        {"do": "view", "name": "iso"},
        {"do": "sleep", "ms": 1500},
    ],
}

SHEET = {
    "id": "sheet-metal",
    "title": "Sheet metal, ready for the shop",
    "tagline": "A bent enclosure with louvres and clinch nuts, its flat pattern, the press brake sheet and a price.",
    "outro": "From one request to the files a sheet metal shop needs: DXF, setup sheet, estimate.",
    "prompts": [SHEET_PROMPT],
    "steps": SHEET_STEPS,
    "poster_scene": "part",
    "poster_after": 1.5,
    "expect": {"turn1": ["8 bends", "enclosure-flat.dxf", "16.75", "13.38"],
               "files": ["enclosure-flat.dxf", "enclosure-flat.svg", "enclosure-setup.csv", "enclosure-quote.md"]},
    "actions": [
        {"do": "scene", "name": "project"},
        {"do": "caption", "text": "A new project: a stainless enclosure for a controller."},
        {"do": "project", "name": "Controller enclosure", "description": "1.5 mm stainless 304, 20 and 200 pieces"},
        {"do": "scene", "name": "ask"},
        {"do": "caption", "step": 1, "text": "Everything in one request: the part, the flat pattern, the setup sheet, a price."},
        {"do": "prompt", "text": SHEET_PROMPT, "key": "turn1", "typeFactor": 4, "waitFactor": 2, "playIn": 24, "step": 1,
         "caption": "Four walls, lips, louvres, clinch nuts and a cut-out: checked for bend zones and collisions.",
         "after": "8 bends, a 277 × 217 mm blank: €16.75 a piece for 20, €13.38 for 200."},
        {"do": "scene", "name": "part"},
        {"do": "caption", "step": 2, "text": "Real bent sheet metal in the 3D view: louvres, nuts and the USB cut-out."},
        {"do": "orbit", "dx": 150, "dy": -20, "ms": 2600},
        {"do": "sleep", "ms": 900},
        {"do": "scene", "name": "flat"},
        {"do": "caption", "step": 3, "text": "The flat pattern, 1:1 with bend lines, as DXF for the laser (SVG to preview)."},
        {"do": "preview", "file": "enclosure-flat.svg", "key": "files", "ms": 2600, "scroll": True},
    ],
}

PRINTFILM = {
    "id": "printing",
    "title": "Ready to print",
    "tagline": "Heat-set inserts, screws put in, and a real slice in PrusaSlicer: time, filament, cost.",
    "outro": "Designed for printing and sliced by the slicer you have installed.",
    "prompts": [PRINT_PROMPT],
    "steps": PRINT_STEPS,
    "poster_scene": "part",
    "poster_after": 2.0,
    "expect": {"turn1": ["PrusaSlicer", "1 h 13 min", "15.02", "5.52"]},
    "actions": [
        {"do": "scene", "name": "project"},
        {"do": "caption", "text": "A new project: a printed fan bracket for a 2020 extrusion."},
        {"do": "project", "name": "Fan bracket", "description": "60 mm fan on 2020 extrusion, PETG"},
        {"do": "scene", "name": "ask"},
        {"do": "caption", "step": 1, "text": "Ask for the part, its hardware and a slice for your printer."},
        {"do": "prompt", "text": PRINT_PROMPT, "key": "turn1", "typeFactor": 4, "waitFactor": 2, "playIn": 18, "step": 1,
         "caption": "Insert pockets sized for M3 brass inserts, counterbores, then fasten picks the screws.",
         "after": "PrusaSlicer: 1 h 13 min, 14 g of PETG. About €5.52 each for 20."},
        {"do": "reveal", "text": "Sliced by", "ms": 2400},
        {"do": "scene", "name": "part"},
        {"do": "caption", "step": 2, "text": "The inserts and screws are real parts in the model, checked for clashes."},
        {"do": "orbit", "dx": 70, "dy": -15, "ms": 2400},
        {"do": "zoom", "steps": 1, "x": 0.5, "y": 0.5},
        {"do": "sleep", "ms": 1200},
        {"do": "scene", "name": "files"},
        {"do": "caption", "step": 3, "text": "The G-code and the 3MF project are in the files, ready for the printer."},
        {"do": "files", "key": "files", "ms": 2600},
    ],
}

SHOW = {
    "id": "assembly-render",
    "title": "Catalogue parts, assembled and shown off",
    "tagline": "Gears and bearings from ISO tables, an exploded view, appearances and a render.",
    "outro": "Standard parts, assemblies and pictures for show, described in plain words.",
    "prompts": [SHOW_PROMPT],
    "steps": SHOW_STEPS,
    "poster_scene": "look",
    "poster_after": 1.5,
    "expect": {"turn1": ["45 mm centres", "gear-stage.png"]},
    "actions": [
        {"do": "scene", "name": "project"},
        {"do": "caption", "text": "A new project: a small gear stage."},
        {"do": "project", "name": "Gear stage", "description": "2:1 spur gear stage on ball bearings"},
        {"do": "scene", "name": "ask"},
        {"do": "caption", "step": 1, "text": "Ask for the assembly, its looks and a picture, in one go."},
        {"do": "prompt", "text": SHOW_PROMPT, "key": "turn1", "typeFactor": 4, "waitFactor": 2, "playIn": 18, "step": 1,
         "caption": "Gears and bearings come from ISO tables; the gears are meshed at 45 mm centres.",
         "after": "An environment of its own from the description, an exploded view and a render."},
        {"do": "scene", "name": "render"},
        {"do": "caption", "step": 2, "text": "The render: appearances, a walnut floor, warm light, shadows."},
        {"do": "click", "target": "#transcript button.shot >> nth=-1", "after": 2800},
        {"do": "press", "key": "Escape", "after": 600},
        {"do": "scene", "name": "look"},
        {"do": "caption", "step": 3, "text": "The 3D view shows the same scene live: turn it, then assemble it again."},
        {"do": "orbit", "dx": 120, "dy": -10, "ms": 2600},
        {"do": "click", "target": "#ribbon button:has-text('Assemble')", "after": 1800},
        {"do": "click", "target": "#ribbon button:has-text('Explode')", "after": 1800},
    ],
}

FILMS = [STRENGTH, MOTION, WINDFILM, SHEET, PRINTFILM, SHOW]


def _pictures_after_results(respond):
    """The app sends the pictures tools return (a stress plot, a render) in a user message after the tool
    results; the scripted steps read the tool results, so that message is left out before they do."""
    def wrapped(body):
        msgs = body.get("messages") or []
        if (len(msgs) >= 2 and msgs[-1].get("role") == "user" and msgs[-2].get("role") == "tool"
                and isinstance(msgs[-1].get("content"), list)):
            body = dict(body, messages=msgs[:-1])
        return respond(body)

    wrapped.films = True
    return wrapped


def install():
    """Add every film's conversation to the scripted model (each is matched by its first request)."""
    if not getattr(scripted_model.respond, "films", False):
        scripted_model.respond = _pictures_after_results(scripted_model.respond)
    for film in FILMS:
        scripted_model.SCRIPTS["film-" + film["id"]] = (film["prompts"][0][:48], film["steps"])


def paced_streaming(first_delay=0.35, chunk_delay=0.022, call_delay=0.22):
    """Stream the replies at a pace a viewer can follow."""
    chunks = scripted_model.sse_chunks

    def paced(text, calls, prompt_tokens):
        time.sleep(first_delay)
        for chunk in chunks(text, calls, prompt_tokens):
            delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
            time.sleep(call_delay if delta.get("tool_calls") else chunk_delay)
            yield chunk

    scripted_model.sse_chunks = paced


ScriptedModelServer = scripted_model.ScriptedModelServer


# ---------------------------------------------------------------------- trying a film without the app


def try_film(film_id, steps=None):
    """Run a film's steps against the tools in this FreeCAD, printing each result. For FreeCAD's Python."""
    sys.path.insert(0, ROOT)
    try:
        import FreeCAD
    except ImportError:
        from openfillet.cli import find_freecad
        find_freecad()
        import FreeCAD
    from openfillet.llm.types import ToolCall
    from openfillet.tools import build_registry
    from openfillet.tools.fc import FreeCADContext

    import tempfile

    film = next(f for f in FILMS if f["id"] == film_id) if steps is None else {"steps": steps}
    os.chdir(tempfile.mkdtemp(prefix="openfillet-try-"))  # the files the tools write go there
    doc = FreeCAD.newDocument("Film")
    doc.UndoMode = 1
    FreeCAD.setActiveDocument(doc.Name)
    reg, ctx = build_registry(), FreeCADContext(gui=False)
    results, n = [], 0
    for i, step in enumerate(film["steps"]):
        text, calls = step(results) if callable(step) else step
        print("\n--- step %d: %s" % (i, text))
        results = []
        for name, args in calls:
            n += 1
            t0 = time.time()
            if name == "load_tools":
                results.append("Loaded.")
                continue
            res = reg.execute(ToolCall("t%d" % n, name, args), ctx)
            print(">>> %s(%s) %.1fs%s\n%s" % (name, json.dumps(args)[:300], time.time() - t0,
                                             " ERROR" if res.is_error else "", res.text[:1500]))
            results.append(res.text)
    return results


if __name__ == "__main__":
    try_film(sys.argv[1])
