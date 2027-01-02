"""The live demo's requests, and a scripted stand-in to rehearse its recording without a model.

``make_live.py`` types these requests into the app. In a live take a real model answers them: nothing below
the requests is used. In a rehearsal (``make_live.py --rehearse``) the scripted model of
``tests/scripted_model.py`` answers with the fixed tool calls of :data:`REHEARSAL`, to try the recorder, the
checks and the film for free; that film says on every caption that it is a scripted rehearsal.

The first request gives the size to start from. By hand, its 16 x 8 mm arm carries 60 kg at 150 mm: a bending
stress of 589 N x 150 mm / (8 x 16^2 / 6) = 259 MPa, a safety factor of 1.07 against 6061-T6's 276 MPa (CalculiX
finds about 0.8, with the sharp inside corner). So the first analysis should fail a target of 2, and what to
do about it is the model's to decide.
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import scripted_model  # noqa: E402  (tests/scripted_model.py)

PROJECT = ("Pulley bracket", "Carries 60 kg, milled from 8 mm plate")
TARGET = 2.0
PROMPTS = [
    "Design a flat bracket to mill from one 8 mm plate of 6061-T6 aluminium. A pad 50 mm wide and 100 mm high, with "
    "two 9 mm holes 70 mm apart for M8 bolts, and an arm 16 mm deep that reaches 150 mm out from the top of the pad. "
    "A 60 kg load hangs from the arm's end. Check it with FEA as it is: it needs a safety factor of 2. If it fails, "
    "change the design, keep it in the same plate, and check again until it passes.",
    "Now the shop drawing, as PDF and SVG, with the dimensions to make it. And what does it cost to mill 1, 10 "
    "and 100 of them?",
    "Write the G-code for my Grbl router, with a 6 mm two-flute carbide end mill.",
]

T, PAD_W, PAD_H, ARM_L, ARM_H = 8.0, 50.0, 100.0, 150.0, 16.0
LOAD = 60 * 9.81
_names = {}


def _json(results, i=0):
    return json.loads(results[i])


def _created(results, i=0):
    made = _json(results, i)["created"]
    return made if isinstance(made, str) else made["name"]


def _call(tool, /, **args):
    return (tool, args)


def _faces(results, i=0):
    return [e["name"] for e in _json(results, i)["elements"]]


def _bores(results, i=0):
    return [e["name"] for e in _json(results, i)["elements"] if abs(float(e.get("radius") or 0) - 4.5) < 0.01]


def _faces_of(part):
    return [_call("get_topology", object=part, kind="faces"),
            _call("get_topology", object=part, kind="faces", aligned="+x", at="max_x")]


def _analyse(results):
    return _call("analyze_stress", object=_names["part"], fixed_faces=_bores(results, 0), mesh="coarse",
                 loads=[{"faces": _faces(results, 1), "force": LOAD, "direction": [0, -1, 0]}])


def _holes(results):
    face = _faces(results)[0]
    return ("", [_call("hole", object=_names["blank"], face=face, size="M8", kind="clearance", through_all=True,
                       label="Bracket", positions=[[-PAD_W / 2, y, T] for y in (15, 85)])])


def _top(results):
    _names["blank"] = _created(results)
    return ("", [_call("get_topology", object=_names["blank"], kind="faces", aligned="+z", at="max_z")])


def _made(results):
    _names["part"] = _created(results)
    return ("", [_call("set_material", objects=[_names["part"]], material="aluminium 6061-T6")]
            + _faces_of(_names["part"]))


def _sf(results):
    return float(_json(results)["safety"]["safety_factor"])


REHEARSAL = [
    ("", [_call("load_tools", groups=["simulation"]),
          _call("create_primitive", kind="box", length=PAD_W, width=PAD_H, height=T, position=[-PAD_W, 0, 0],
                label="Pad"),
          _call("create_primitive", kind="box", length=ARM_L, width=ARM_H, height=T, position=[0, PAD_H - ARM_H, 0],
                label="Arm")]),
    lambda r: ("", [_call("boolean", operation="union", base=_created(r, 1), tools=[_created(r, 2)], label="Blank")]),
    _top, _holes, _made,
    lambda r: ("", [_analyse(r[1:])]),
    lambda r: ("The safety factor is %.2f: it fails." % _sf(r), [
        _call("create_sketch", plane="XY", body="none", label="Web", geometry=[
            {"type": "polygon", "points": [[-1, 84.5], [125, 84.5], [-1, 30]]}])]),
    lambda r: ("", [_call("extrude", profile=_created(r), length=T, label="Web solid")]),
    lambda r: ("", [_call("boolean", operation="union", base=_names["part"], tools=[_created(r)], label="Bracket")]),
    _made,
    lambda r: ("", [_analyse(r[1:])]),
    lambda r: ("With the web under the arm the safety factor is %.2f." % _sf(r), []),
    # 2
    ("", [_call("load_tools", groups=["drawings", "costing"])]),
    lambda r: ("", [_call("create_drawing", objects=[_names["part"]], sheet="A3", views=["front", "top", "iso"])]),
    ("", [_call("add_dimensions", mode="auto")]),
    lambda r: ("", [_call("export_drawing", path="bracket.pdf"), _call("export_drawing", path="bracket.svg"),
                    _call("estimate_cost", object=_names["part"], process="cnc", quantities=[1, 10, 100])]),
    ("The drawing and the prices are ready.", []),
    # 3
    ("", [_call("load_tools", groups=["cam"])]),
    lambda r: ("", [_call("generate_toolpaths", object=_names["part"], tool_diameter=6, flutes=2, post="grbl")]),
    ("The G-code is written.", []),
]


def install():
    scripted_model.SCRIPTS["live-rehearsal"] = (PROMPTS[0][:40], REHEARSAL)
