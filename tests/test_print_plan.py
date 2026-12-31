"""Printing a part efficiently, without FreeCAD: the design rules (``openfillet/tools/print_guide.py``) and
the print plan (``openfillet/tools/print_plan.py``) on hand-built solids, and how the two tools are wired
in. The plan of real FreeCAD parts is in ``tests/freecad/test_print_plan_freecad.py``."""

import json
import math

import pytest

from openfillet.agent import prompts, toolsets
from openfillet.llm.types import ToolCall
from openfillet.slicing import printers
from openfillet.tools import ToolContext, build_registry, dfm, print_guide, print_plan
from openfillet.tools.registry import MAX_RESULT_CHARS

from test_dfm import box, model

SOLID = {"solids": 1, "shells": 1, "open_shells": 0, "valid": True, "voids": []}


# ----------------------------------------------------------------------
# solids to plan: a profile in the XZ plane, extruded along Y
# ----------------------------------------------------------------------

def prism(outline, caps, y0, y1, **kw):
    """A Model with its faces and edges, as FreeCAD would give them. ``outline``: the corners [(x, z)]
    of the profile in order; ``caps``: its triangles, as corner indices. Face i is the side from corner
    i to corner i + 1; the last two faces are the ends at y0 and y1. Edge i (i < len(outline)) runs
    along Y through corner i."""
    n = len(outline)
    points = [(x, y0, z) for x, z in outline] + [(x, y1, z) for x, z in outline]
    tris, face_of = [], []
    for i in range(n):
        j = (i + 1) % n
        tris += [(i, j + n, j), (i, i + n, j + n)]
        face_of += [i, i]
    for a, b, c in caps:
        tris.append((a, b, c))
        face_of.append(n)
    for a, b, c in caps:
        tris.append((c + n, b + n, a + n))
        face_of.append(n + 1)
    if sum(dfm.dot(points[a], dfm.cross(points[b], points[c])) for a, b, c in tris) < 0:
        tris = [t[::-1] for t in tris]  # the outline ran the other way round: every triangle faces out
    mesh = dfm.TriMesh(points, tris, face_of)
    faces = []
    for f in range(n + 2):
        ts = mesh.faces[f]
        faces.append({"index": f, "type": "Plane", "area": sum(mesh.area[t] for t in ts), "normal": mesh.normal[ts[0]]})
    edges = []

    def into(f, a, b):
        """From the edge a-b into face f: towards the third corner of the face's triangle on that edge."""
        for t in mesh.faces[f]:
            if a in tris[t] and b in tris[t]:
                c = [i for i in tris[t] if i not in (a, b)][0]
                d = dfm.unit(dfm.sub(points[b], points[a]))
                w = dfm.sub(points[c], points[a])
                return dfm.unit(dfm.sub(w, dfm.scale(d, dfm.dot(w, d))))
        raise AssertionError("no triangle of face %d on that edge" % f)

    def edge(a, b, fa, fb):
        wa, wb = into(fa, a, b), into(fb, a, b)
        na, nb = faces[fa]["normal"], faces[fb]["normal"]
        edges.append({"index": len(edges), "line": True, "direction": dfm.unit(dfm.sub(points[b], points[a])),
                      "length": dfm.norm(dfm.sub(points[b], points[a])),
                      "mid": dfm.scale(dfm.add(points[a], points[b]), 0.5), "points": [points[a], points[b]],
                      "faces": [fa, fb], "into": [wa, wb], "normals": [na, nb],
                      "concave": dfm.dot(wa, nb) > 1e-9})  # one face rises out of the other

    for i in range(n):
        edge(i, i + n, (i - 1) % n, i)
    for i in range(n):
        j = (i + 1) % n
        edge(i, j, i, n)
        edge(i + n, j + n, i, n + 1)
    return dfm.Model(mesh, faces, edges, kw.pop("cylinders", []), kw.pop("info", dict(SOLID)), **kw)


def plate(x, y, z):
    """A block x × y × z mm on the origin, with its edges."""
    return prism([(0, 0), (x, 0), (x, z), (0, z)], [(0, 1, 2), (0, 2, 3)], 0, y)


def t_beam():
    """A stem 10 wide and 20 high under a cap 40 wide and 5 thick, 40 long: the cap overhangs the bed by
    15 mm on each side (faces 2 and 6), 20 mm up."""
    outline = [(15, 0), (25, 0), (25, 20), (40, 20), (40, 25), (0, 25), (0, 20), (15, 20)]
    return prism(outline, [(0, 1, 2), (0, 2, 7), (5, 6, 7), (5, 7, 2), (5, 2, 4), (2, 3, 4)], 0, 40)


def table(span=30.0):
    """A top 5 thick on two legs 5 wide and 20 high: the ceiling between the legs (face 2) is a bridge."""
    w = span + 10
    outline = [(0, 0), (5, 0), (5, 20), (5 + span, 20), (5 + span, 0), (w, 0), (w, 25), (0, 25)]
    return prism(outline, [(0, 1, 2), (0, 2, 7), (7, 2, 3), (7, 3, 6), (3, 4, 5), (3, 5, 6)], 0, 20)


def leaning(angle=60.0):
    """A block 20 high whose right side (face 1) leans out ``angle`` degrees from vertical."""
    out = 20.0 * math.tan(math.radians(angle))
    return prism([(0, 0), (20, 0), (20 + out, 20), (0, 20)], [(0, 1, 2), (0, 2, 3)], 0, 30)


def plan(mdl, **opts):
    return print_plan.plan(mdl, opts)


def kinds(p):
    return [c["kind"] for c in p["design_changes"]]


def test_the_test_solids_are_sound():
    t = t_beam()
    assert print_plan.mesh_volume(t.mesh) == pytest.approx(16000)
    assert [dfm.axis_name(f["normal"]) for f in t.faces] == ["-Z", "+X", "-Z", "+X", "+Z", "-X", "-Z", "-X", "-Y", "+Y"]
    assert [e["concave"] for e in t.edges[:8]] == [False, False, True, False, False, False, False, True]
    st = dfm.orientation_stats(t, (0, 0, 1), dict(dfm.PRINT_DEFAULTS["FDM"], process="FDM"))
    assert st["bed_area"] == pytest.approx(400) and st["support_volume"] == pytest.approx(24000, rel=0.01)
    assert not st["islands"] and {b["kind"] for b in st["bridges"]} == {"cantilever"}
    bridge = dfm.bridges(table(), (0, 0, 1), dfm.PRINT_DEFAULTS["FDM"])
    assert [(b["face"], b["kind"], round(b["span"])) for b in bridge] == [(2, "bridge", 30)]


# ----------------------------------------------------------------------
# the design rules
# ----------------------------------------------------------------------

def test_design_numbers_follow_the_nozzle():
    n = print_guide.numbers("FDM", 0.4)
    assert n["line_width"] == 0.45 and n["min_wall"] == 0.9 and n["structural_wall"] == 1.35
    assert n["layer_height"] == {"min": 0.1, "fine": 0.12, "standard": 0.2, "draft": 0.28, "max": 0.3}
    assert n["clearance"] == {"press": 0.1, "snug": 0.2, "free": 0.3, "print_in_place": 0.4}
    assert n["hole_oversize"] == 0.2 and n["min_hole"] == 2.0 and n["bottom_chamfer"] == 0.4
    assert n["max_overhang_angle"] == dfm.PRINT_DEFAULTS["FDM"]["max_overhang_angle"]
    assert n["max_bridge"] == dfm.PRINT_DEFAULTS["FDM"]["max_bridge"]
    wide = print_guide.numbers("FDM", 0.6)
    assert wide["line_width"] == 0.68 and wide["min_wall"] == 1.36 and wide["min_hole"] == 3.0
    assert wide["layer_height"]["standard"] == 0.3 and wide["layer_height"]["max"] == 0.45
    assert wide["clearance"]["snug"] == 0.3 and wide["hole_oversize"] == 0.3  # a wider nozzle is less exact
    assert wide["bottom_chamfer"] == 0.6
    sla = print_guide.numbers("SLA")
    assert sla["min_wall"] == 0.6 and sla["drain_hole"] == 3.5 and sla["layer_height"]["standard"] == 0.05
    assert sla["max_overhang_angle"] == dfm.PRINT_DEFAULTS["SLA"]["max_overhang_angle"]


def test_slicer_settings_for_each_goal():
    s = {g: print_guide.settings("FDM", g) for g in print_guide.GOALS}
    assert [(s[g]["layer_height"], s[g]["walls"], s[g]["infill"], s[g]["top_bottom_layers"])
            for g in ("balanced", "fast", "strong", "fine")] == [
        (0.2, 2, 15, 4), (0.28, 2, 10, 3), (0.2, 4, 25, 5), (0.12, 2, 15, 7)]
    assert all(s[g]["why"] and s[g]["infill_pattern"] for g in s)
    assert print_guide.settings("FDM", "balanced", 0.6)["layer_height"] == 0.3
    tpu = print_guide.material("TPU")
    assert print_guide.settings("FDM", "fast", 0.4, tpu)["walls"] == 3  # thin flexible walls buckle
    assert print_guide.settings("SLA", "fine") == {"layer_height": 0.025}
    with pytest.raises(ValueError):
        print_guide.settings("FDM", "cheap")


def test_every_filament_of_the_slicer_has_its_traits():
    assert [t.key for t in print_guide.MATERIALS] == [f.key for f in printers.FILAMENTS]
    assert print_guide.material("petg").key == "PETG" and print_guide.material("Nylon PA12").key == "PA"
    assert print_guide.material("Prusament PLA").key == "PLA"
    assert print_guide.material("wood") is None and print_guide.material(None) is None
    abs_ = print_guide.material_info(print_guide.material("ABS"))
    assert abs_["enclosure"] is True and abs_["warping"] == "high" and abs_["bed_temperature_c"] == [95, 110]
    pla = print_guide.material_info(print_guide.material("PLA"))
    assert pla["enclosure"] is False and pla["warping"] == "low" and pla["nozzle_temperature_c"] == [190, 220]
    for t in print_guide.MATERIALS:
        assert t.nozzle_temp[0] < t.nozzle_temp[1] and t.bed_temp[0] <= t.bed_temp[1] and 0 <= t.warp <= 3
        assert (t.brim >= 8) == (t.warp >= 3) or t.key == "TPU"  # what shrinks gets the wide brim


def test_guidelines_give_numbers_settings_and_rules_by_topic():
    g = print_guide.guidelines()
    assert g["process"] == "FDM" and g["nozzle_diameter"] == 0.4 and "material" not in g
    assert list(g["rules"]) == list(print_guide.TOPICS) and all(g["rules"][t] for t in print_guide.TOPICS)
    assert list(g["settings"]) == list(print_guide.GOALS) and "why" not in g["settings"]["balanced"]
    assert g["numbers"]["min_wall"] == 0.9 and g["note"] == print_guide.NOTE
    assert len(g["rules"]["material"]) == len(print_guide.MATERIALS)
    text = json.dumps(g, ensure_ascii=False)
    assert len(text) < MAX_RESULT_CHARS // 2  # read once per conversation: it must stay small
    for phrase in ("45° chamfer, not a fillet", "0.9 mm", "teardrop", "heat-set", "elephant's foot", "brim",
                   "runs along the layers", "Walls carry the load", "0.2 mm larger"):
        assert phrase in text, phrase
    # one material, some topics, another nozzle
    g = print_guide.guidelines("FDM", "petg", 0.6, ["holes", "walls", "material"])
    assert list(g["rules"]) == ["walls", "holes", "material"] and len(g["rules"]["material"]) == 1
    assert g["material"]["material"] == "PETG" and g["rules"]["material"][0].startswith("PETG: nozzle 230 to 250 °C")
    assert "1.36 mm" in g["rules"]["walls"][0] and "0.3 mm larger" in g["rules"]["holes"][0]
    g = print_guide.guidelines("FDM", "unobtainium")
    assert "unobtainium" in g["material_note"] and "material" not in g
    with pytest.raises(ValueError, match="unknown topic 'speed'"):
        print_guide.guidelines(topics=["speed"])
    with pytest.raises(ValueError, match="unknown process"):
        print_guide.guidelines("SLS")


def test_resin_has_its_own_rules():
    g = print_guide.guidelines("SLA", "PLA", 0.6)
    assert "nozzle_diameter" not in g and "material" not in g and g["numbers"]["process"] == "SLA"
    assert list(g["rules"]) == list(print_guide.TOPICS)
    assert g["settings"]["balanced"] == {"layer_height": 0.05} and g["settings"]["fast"] == {"layer_height": 0.1}
    text = json.dumps(g, ensure_ascii=False)
    assert "drain holes of ⌀3.5 mm" in text and "Tilt flat faces" in text and "nozzle" not in text


# ----------------------------------------------------------------------
# the plan: orientation
# ----------------------------------------------------------------------

def test_a_part_that_needs_support_as_modelled_is_turned_over():
    p = plan(t_beam())
    o = p["orientation"]
    assert p["plan"] == "print" and p["process"] == "FDM" and p["goal"] == "balanced" and p["verdict"] == "pass"
    assert o["build_direction"] == "-Z" and o["changed"] is True and o["rotation"]["angle"] == 180.0
    assert o["support_volume"] == 0 and o["bed_contact_area"] == pytest.approx(1600) and o["height"] == 25.0
    assert o["why"][0] == "no support instead of about 24000 mm³" and "more of it lies on the bed" in o["why"]
    assert p["settings"] == {"layer_height": 0.2, "walls": 2, "top_bottom_layers": 4, "infill": 15,
                             "infill_pattern": "grid or gyroid", "supports": "none", "brim": 0.0,
                             "warping_risk": "low"}
    assert p["slice_arguments"] == {"material": "PLA", "layer_height": 0.2, "infill": 15, "walls": 2,
                                    "supports": "none", "brim": 0.0, "orientation": "-Z"}
    est = p["estimate"]
    assert est["rough"] is True and est["as_modelled"]["support_g"] > 4 and est["planned"]["support_g"] == 0
    assert est["planned"]["print_time_s"] < est["as_modelled"]["print_time_s"]
    assert est["saving"]["time_percent"] >= 15 and est["saving"]["filament_percent"] >= 30
    assert "after_design_changes" not in est and p["design_changes"] == [] and p["problems"] == []
    assert p["summary"].startswith("Print it with -Z up at 0.2 mm layers with 2 walls and 15 % infill, no supports: ")
    assert "as modelled with the standard settings" in p["summary"]
    assert p["material"] == {"material": "PLA", "nozzle_temperature_c": [190, 220], "bed_temperature_c": [50, 60],
                             "enclosure": False, "warping": "low", "part_cooling": "full", "assumed": True}
    # every orientation that was compared, the chosen one first
    rows = p["orientations"]
    assert rows[0]["build_direction"] == "-Z" and {r["build_direction"] for r in rows} >= set(dfm.AXIS_NAMES)
    assert all(r["print_time"] and r["filament_g"] > 0 for r in rows)
    assert rows[-1]["build_direction"] == "+Z" and rows[-1]["support_volume"] == pytest.approx(24000, rel=0.01)
    assert len(json.dumps(p)) < 6000 and p["note"] == print_plan.NOTE


def test_kept_as_modelled_the_plan_says_what_each_underside_costs():
    p = plan(t_beam(), build_direction="+Z", material="PETG")
    o = p["orientation"]
    assert o["build_direction"] == "+Z" and o["changed"] is False and o["why"] == ["kept as asked"]
    assert p["verdict"] == "warn" and "assumed" not in p["material"] and p["material"]["material"] == "PETG"
    # both undersides stand over the bed: supports from the bed only
    assert p["settings"]["supports"] == "build_plate" and p["slice_arguments"]["supports"] == "build_plate"
    assert p["slice_arguments"]["orientation"] == "as_modelled" and p["slice_arguments"]["material"] == "PETG"
    assert any(w.startswith("Supports standing on the bed only") for w in p["why"])
    changes = p["design_changes"]
    assert kinds(p) == ["ceiling", "ceiling"] and [c["id"] for c in changes] == [1, 2]
    assert sorted(c["faces"][0] for c in changes) == ["Face3", "Face7"]
    for c in changes:
        assert c["message"].endswith("hangs level over 600 mm² with nothing under it")
        assert "45° chamfer or gusset" in c["change"] and c["tool"] == "chamfer" and c["priority"] == "high"
        assert c["saves"]["filament_g"] == pytest.approx(2.3, abs=0.3) and c["saves"]["time_min"] >= 3
    est = p["estimate"]
    assert est["planned"] == {k: v for k, v in est["as_modelled"].items() if k != "settings"}
    assert est["saving"] == {"time_percent": 0, "filament_percent": 0}
    after = est["after_design_changes"]
    assert after["support_g"] == 0 and after["filament_g"] < est["planned"]["filament_g"] - 4
    assert est["planned"]["support_g"] == pytest.approx(sum(c["saves"]["filament_g"] for c in changes), abs=0.2)
    assert est["filament_goes_to"]["support_percent"] > 25
    assert sum(est["filament_goes_to"].values()) == 100
    assert "2 design changes would remove the supports" in p["summary"] and "as modelled (+Z up)" in p["summary"]


def test_the_goal_decides_between_orientations():
    bar = plate(10, 10, 100)  # as modelled it stands on end, 100 mm tall
    for goal in print_guide.GOALS:
        p = plan(bar, goal=goal)
        assert p["goal"] == goal and p["orientation"]["height"] == 10.0, goal  # every goal lays it down
    fast = plan(bar, goal="fast")
    assert fast["settings"]["layer_height"] == 0.28 and fast["settings"]["infill"] == 10
    assert fast["estimate"]["saving"]["time_percent"] > 40
    assert any(w.startswith("about ") for w in fast["orientation"]["why"])
    # strong: the load runs along the layers, never across them
    strong = plan(bar, goal="strong", load_direction="+X")
    assert strong["orientation"]["build_direction"] in ("+Y", "-Y", "+Z", "-Z")
    assert strong["settings"]["walls"] == 4 and strong["settings"]["infill"] == 25
    assert strong["estimate"]["saving"]["filament_percent"] < 0  # it costs more, and says so
    block = plate(30, 30, 30)
    for axis in ("+X", "+Y", "+Z"):
        p = plan(block, goal="strong", load_direction=axis)
        assert p["orientation"]["build_direction"][1] != axis[1], axis
        assert p["orientations"][-1].get("layer_weakness") == 1.0
    p = plan(block, goal="strong", load_direction=[1.0, 1.0, 0.0])
    assert p["orientation"]["build_direction"] in ("+Z", "-Z")
    # fine: thin layers, and the way up that shows the fewest steps and support marks
    fine = plan(t_beam(), goal="fine")
    assert fine["settings"]["layer_height"] == 0.12 and fine["orientation"]["support_volume"] == 0
    assert fine["estimate"]["saving"]["time_percent"] < 0


def test_standing_on_end_is_weak_and_the_plan_says_so():
    bar = plate(10, 10, 100)
    assert print_plan.layer_weakness(bar, (0, 0, 1)) == 1.0 and print_plan.layer_weakness(bar, (1, 0, 0)) == 0.0
    assert print_plan.layer_weakness(plate(30, 30, 40), (0, 0, 1)) == 0.0  # no long axis: nothing assumed
    assert print_plan.layer_weakness(bar, (0, 0, 1), load=(5, 0, 0)) == 0.0
    p = plan(bar, build_direction="+Z")
    assert any("weakest along its length" in t and "load_direction" in t for t in p["tips"])
    # a tall part on a small foot gets a brim
    assert p["settings"]["brim"] == 5.0 and p["slice_arguments"]["brim"] == 5.0
    assert "A brim of 5 mm: the part is 10 times as tall as its footprint is wide." in p["why"]
    assert "a brim of 5 mm" in p["summary"]
    lying = plan(bar)
    assert lying["settings"]["brim"] == 0.0 and not any("weakest" in t for t in lying["tips"])
    assert "the load runs along the layers" in lying["orientation"]["why"]


def test_a_forced_orientation_and_bad_options():
    p = plan(t_beam(), build_direction="+X")
    assert p["orientation"]["build_direction"] == "+X" and p["slice_arguments"]["orientation"] == "+X"
    assert p["orientation"]["changed"] is True and p["orientations"][0]["build_direction"] == "-Z"
    with pytest.raises(ValueError, match="build_direction"):
        plan(t_beam(), build_direction="up")
    with pytest.raises(ValueError, match="unknown goal 'cheap'"):
        plan(t_beam(), goal="cheap")
    with pytest.raises(ValueError, match="unknown process"):
        plan(t_beam(), process="SLS")


# ----------------------------------------------------------------------
# the plan: design changes
# ----------------------------------------------------------------------

def test_a_long_bridge_a_slope_and_an_island_are_named():
    p = plan(table(), build_direction="+Z")
    (c,) = p["design_changes"]
    assert c["kind"] == "bridge" and c["faces"] == ["Face3"] and len(c["edges"]) == 2
    assert c["message"] == "Face3 bridges 30 mm between its walls, more than 10 mm prints cleanly"
    assert "rib or post" in c["change"] and c["saves"]["filament_g"] > 1 and "tool" not in c
    assert p["settings"]["supports"] == "build_plate"
    short = plan(table(span=8.0), build_direction="+Z")  # a bridge the printer manages
    assert short["design_changes"] == [] and short["settings"]["supports"] == "none" and short["verdict"] == "pass"

    p = plan(leaning(60.0), build_direction="+Z")
    (c,) = p["design_changes"]
    assert c["kind"] == "slope" and c["faces"] == ["Face2"]
    assert c["message"] == "Face2 leans out 60° from vertical, more than 45° prints without support"
    assert c["change"] == "Steepen it to 45° from vertical or less."
    assert plan(leaning(40.0), build_direction="+Z")["design_changes"] == []
    # a face modelled at the limit is within it, whatever the last digit of its normal says
    for part in (leaning(45.0), prism([(1e-9, 0), (20, 0), (40, 20 - 1e-7), (0, 20)], [(0, 1, 2), (0, 2, 3)], 0, 30)):
        st = dfm.orientation_stats(part, (0, 0, 1), dict(dfm.PRINT_DEFAULTS["FDM"], process="FDM"))
        assert st["overhangs"] == {} and st["support_volume"] == 0
        assert plan(part, build_direction="+Z")["design_changes"] == []

    # a gallows with a steep spike hanging from its arm: the spike's sides need no support, but its
    # tip starts in mid-air. Between post and spike the arm is a 10 mm bridge, which prints as it is.
    outline = [(0, 0), (10, 0), (10, 30), (20, 30), (25, 10), (30, 30), (40, 30), (40, 40), (0, 40)]
    caps = [(0, 1, 2), (0, 2, 8), (8, 2, 3), (8, 3, 5), (8, 5, 7), (5, 6, 7), (3, 4, 5)]
    p = plan(prism(outline, caps, 0, 20), build_direction="+Z")
    assert kinds(p) == ["ceiling", "island"] and p["design_changes"][0]["faces"] == ["Face6"]
    island = p["design_changes"][-1]
    assert island["message"] == "1 place starts in mid-air, 10 mm above the bed" and island["priority"] == "medium"
    assert island["faces"][:2] == ["Face4", "Face5"] and "45° cone or chamfer" in island["change"]
    assert p["settings"]["supports"] == "auto"


def test_supports_that_would_stand_on_the_part():
    # a step: a ledge at mid height above a wider foot, so its support stands on the foot
    outline = [(0, 0), (40, 0), (40, 10), (20, 10), (20, 20), (40, 20), (40, 30), (0, 30)]
    caps = [(0, 1, 2), (0, 2, 3), (0, 3, 4), (0, 4, 7), (4, 5, 6), (4, 6, 7)]
    step = prism(outline, caps, 0, 20)
    assert print_plan.mesh_volume(step.mesh) == pytest.approx((40 * 30 - 20 * 10) * 20)
    p = plan(step, build_direction="+Z")
    (c,) = p["design_changes"]
    assert c["kind"] == "ceiling" and c["faces"] == ["Face5"]
    assert p["settings"]["supports"] == "auto"
    assert any(w.startswith("Supports wherever they are needed") for w in p["why"])
    sup = print_plan.support_by_face(step, (0, 0, 1), dict(dfm.PRINT_DEFAULTS["FDM"], process="FDM"),
                                     dfm.orientation_stats(step, (0, 0, 1), dict(dfm.PRINT_DEFAULTS["FDM"],
                                                                                 process="FDM")))
    (face, cost), = sup.items()
    assert face == 4 and cost["on_part"] is True and cost["height"] == pytest.approx(10, abs=0.01)
    assert cost["volume"] == pytest.approx(20 * 20 * 10, rel=0.01) and cost["area"] == pytest.approx(400)


def test_many_undersides_are_listed_worst_first_and_the_rest_counted():
    # a comb: nine teeth hang from a spine, each wider than a bridge may be
    outline, caps = [(0, 30), (0, 20)], []
    for k in range(9):
        x = 20.0 * k
        outline += [(x + 15 + k, 20), (x + 15 + k, 0), (x + 20, 0), (x + 20, 20)]
    outline += [(200, 20), (200, 30)]
    n = len(outline)
    pts2 = outline
    # fan the spine from corner 0 and add each tooth
    spine = [i for i, (x, z) in enumerate(pts2) if z >= 20]
    for a, b in zip(spine[1:], spine[2:]):
        if a != 0 and b != 0:
            caps.append((0, a, b))
    for k in range(9):
        i = 2 + 4 * k
        caps += [(i, i + 1, i + 2), (i, i + 2, i + 3)]
    comb = prism(outline, caps, 0, 10)
    assert n == 40 and print_plan.mesh_volume(comb.mesh) > 0
    p = plan(comb, build_direction="+Z")
    changes = p["design_changes"]
    undersides = [c for c in changes if c["kind"] in ("ceiling", "bridge")]
    assert len(undersides) == print_plan.MAX_SUPPORT_CHANGES
    saved = [c["saves"]["filament_g"] for c in undersides]
    assert saved == sorted(saved, reverse=True) and saved[0] > saved[-1]
    rest = [c for c in changes if c["kind"] == "support"]
    assert len(rest) == 1 and rest[0]["message"].endswith("more faces need support")
    assert int(rest[0]["message"].split()[0]) + len(undersides) == 10  # ten ceilings: nine gaps and the end
    assert "check_printability" in rest[0]["change"]


def test_a_part_too_big_for_the_printer_is_split():
    p = plan(plate(300, 300, 300), build_volume=[220, 220, 250])
    assert p["verdict"] == "fail" and p["orientation"]["fits"] is False
    assert p["summary"].startswith("Not printable yet: 1 problem to fix first.")
    first = p["design_changes"][0]
    assert first["kind"] == "split" and first["priority"] == "high" and first["tool"] == "split"
    assert "220 × 220 × 250 mm" in first["message"]
    # one that only fits lying down is laid down, not split
    p = plan(plate(20, 20, 240), build_volume=[250, 210, 210])
    assert p["orientation"]["fits"] is True and p["orientation"]["height"] == 20.0 and "split" not in kinds(p)
    assert "it fits the build volume" in p["orientation"]["why"]


def test_no_flat_face_on_the_bed():
    # a ridge: it stands on its edge
    ridge = prism([(0, 0), (20, 20), (-20, 20)], [(0, 1, 2)], 0, 30)
    p = plan(ridge, build_direction="+Z")
    assert kinds(p)[-1] == "no_flat_base" and p["design_changes"][-1]["priority"] == "high"
    assert p["settings"]["brim"] == 5.0 and "there is no flat face on the bed" in " ".join(p["why"])
    assert plan(ridge)["orientation"]["build_direction"] == "-Z"  # the plan itself puts the flat side down
    assert "no_flat_base" not in kinds(plan(ridge))


def test_warping_materials_get_a_brim_and_round_corners():
    big = plate(150, 100, 10)
    p = plan(big, material="ABS")
    assert p["settings"]["warping_risk"] == "high" and p["settings"]["brim"] == 8.0
    assert "A brim of 8 mm: ABS shrinks and a footprint 150 mm long lifts at the corners." in p["why"]
    (c,) = p["design_changes"]
    assert c["kind"] == "sharp_corner" and c["priority"] == "high" and c["tool"] == "fillet"
    assert c["message"].startswith("4 sharp corners of the footprint") and len(c["edges"]) == 4
    assert c["change"] == "Round them with a radius of 3 mm or more."
    assert any(t.startswith("ABS needs an enclosed printer") for t in p["tips"])
    assert p["material"]["enclosure"] is True and p["slice_arguments"]["material"] == "ABS"
    assert p["verdict"] == "warn"
    # the same plate in PLA, and a small ABS part: nothing to do
    pla = plan(big, material="PLA")
    assert pla["settings"]["warping_risk"] == "medium" and "sharp_corner" in kinds(pla)
    small = plan(plate(40, 30, 10), material="ABS")
    assert small["settings"] == dict(small["settings"], warping_risk="low", brim=0.0) and small["design_changes"] == []
    assert print_plan.warp_risk(print_guide.material("TPU"), 300) == "low"
    assert print_plan.warp_risk(print_guide.material("PA"), 80) == "medium"
    # nylon is always dried first
    assert any(t.startswith("Dry the PA before printing") for t in plan(plate(40, 30, 10), material="nylon")["tips"])


def test_thin_pins_printed_upright_and_holes():
    pin = {"face": 2, "radius": 1.5, "axis": (0, 0, 1), "center": (20, 20, 5), "span": 360.0, "concave": False,
           "range": [0, 12]}
    stout = dict(pin, radius=4.0, face=3)
    hole = {"face": 1, "radius": 2.0, "axis": (0, 0, 1), "center": (8, 8, 0), "span": 360.0, "concave": True,
            "range": [0, 5]}
    cross = {"face": 0, "radius": 2.0, "axis": (0, 1, 0), "center": (20, 0, 2.5), "span": 360.0, "concave": True,
             "range": [0, 40]}
    base = model(box(0, 0, 0, 40, 40, 5), cylinders=[pin, stout, hole, cross])
    assert [g["radius"] for g in print_plan.standing_pins(base, (0, 0, 1), 5.0)] == [1.5]
    assert print_plan.standing_pins(base, (1, 0, 0), 5.0) == []
    p = plan(base, build_direction="+Z")
    (c,) = [c for c in p["design_changes"] if c["kind"] == "standing_pin"]
    assert c["message"].startswith("1 pin prints upright (the thinnest ⌀3 × 12 mm)") and c["faces"] == ["Face3"]
    assert "⌀5 mm or more" in c["change"] and "metal pin" in c["change"] and c["tool"] == "fillet"
    assert any(t.startswith("1 vertical hole: they print 0.1 to 0.3 mm small") and "0.2 mm larger" in t
               for t in p["tips"])
    assert any(t.startswith("1 horizontal hole: they print slightly oval") for t in p["tips"])
    # asked for strength, the pin is laid along the layers
    strong = plan(base, goal="strong")
    assert strong["orientation"]["build_direction"][1] != "Z" and "standing_pin" not in kinds(strong)
    assert "thin pins lie along the layers" in strong["orientation"]["why"]


def test_a_fillet_on_the_bed_should_be_a_chamfer():
    # a block whose bottom edge is cut back at 60 degrees from vertical, which the kernel calls a
    # cylinder of radius 3: a fillet where the part meets the bed
    outline = [(3, 0), (40, 0), (40, 20), (0, 20), (0, 1.7)]
    part = prism(outline, [(0, 1, 2), (0, 2, 4), (4, 2, 3)], 0, 30)
    part.faces[4]["type"] = "Cylinder"
    part.cylinders.append({"face": 4, "radius": 3.0, "axis": (0, 1, 0), "center": (3, 0, 3), "span": 90.0,
                           "concave": False, "range": [0, 30]})
    p = plan(part, build_direction="+Z")
    (c,) = p["design_changes"]
    assert c["kind"] == "bed_fillet" and c["faces"] == ["Face5"] and c["tool"] == "chamfer" and c["priority"] == "low"
    assert c["message"].startswith("The bottom edge is a fillet of R3 mm where it meets the bed")
    assert "45° chamfer" in c["change"] and "saves" not in c
    assert p["settings"]["supports"] == "none" and "after_design_changes" not in p["estimate"]
    assert plan(part, build_direction="+Z", goal="fine")["design_changes"][0]["priority"] == "medium"
    # with the kernel calling it a plane it is a slope like any other
    part.faces[4]["type"] = "Plane"
    part.cylinders.pop()
    assert kinds(plan(part, build_direction="+Z")) == ["slope"]


def test_what_stops_the_print_is_a_problem_not_a_design_change():
    thin = plan(plate(60, 40, 0.5))
    walls = [x for x in thin["problems"] if x["check"] == "wall_thickness"]
    assert walls and walls[0]["severity"] == "warning" and "0.5 mm" in walls[0]["message"] and walls[0]["faces"]
    assert thin["verdict"] == "warn"
    assert all(x["check"] not in ("overhang", "bridge", "island", "build_volume") for x in thin["problems"])
    broken = plan(model(box(0, 0, 0, 20, 20, 20), info=dict(SOLID, valid=False)))
    assert broken["verdict"] == "fail" and broken["summary"].startswith("Not printable yet")
    assert any(x["severity"] == "error" for x in broken["problems"])


def test_a_wider_nozzle_changes_the_layers_and_the_slicer_arguments():
    p = plan(t_beam(), nozzle_diameter=0.6)
    assert p["settings"]["layer_height"] == 0.3 and p["slice_arguments"]["nozzle"] == 0.6
    assert p["slice_arguments"]["layer_height"] == 0.3
    narrow = plan(t_beam())
    assert "nozzle" not in narrow["slice_arguments"]
    assert p["estimate"]["planned"]["print_time_s"] < narrow["estimate"]["planned"]["print_time_s"]


def test_a_mesh_has_no_faces_to_name():
    mesh = model(box(15, 15, 0, 25, 25, 20), box(0, 0, 20, 40, 40, 25), is_mesh=True, info={"mesh": {"closed": True}})
    p = plan(mesh, build_direction="+Z")
    (c,) = p["design_changes"]
    assert c["kind"] == "support" and "faces" not in c and "mesh_to_solid" in c["change"]
    assert c["message"].startswith("About 1600 mm² of the mesh hangs over more than 45° from vertical")
    assert c["saves"]["filament_g"] > 3 and p["settings"]["supports"] != "none"
    assert all("faces" not in x and "edges" not in x for x in p["problems"])


# ----------------------------------------------------------------------
# resin
# ----------------------------------------------------------------------

def test_a_resin_plan_hollows_thick_parts():
    p = plan(plate(40, 40, 40), process="SLA", goal="fine", material="ABS")
    assert p["process"] == "SLA" and "material" not in p and "slice_arguments" not in p
    assert p["settings"] == {"layer_height": 0.025, "supports": "auto"}
    assert p["estimate"] == {"resin_ml": 64.0, "note": "the part alone, without supports"}
    (c,) = p["design_changes"]
    assert c["kind"] == "hollow" and c["tool"] == "shell" and c["priority"] == "high"
    assert "2 mm walls" in c["change"] and "⌀3.5 mm" in c["change"]
    assert c["saves"] == {"resin_ml": pytest.approx(64.0 - 9600 * 2 / 1000.0, abs=0.1)}
    assert p["summary"].startswith("Print it as modelled (+Z up) at 0.025 mm layers: about 64 ml of resin.")
    assert any(t.startswith("Tilt flat faces 30 to 45°") for t in p["tips"])
    thin = plan(plate(40, 40, 3), process="SLA")
    assert thin["design_changes"] == [] and thin["settings"]["layer_height"] == 0.05
    # resin has no time estimate: a fast plan lays a tall part down for its height
    tall = plan(plate(10, 10, 100), process="SLA", goal="fast")
    assert tall["orientation"]["height"] == 10.0 and tall["settings"]["layer_height"] == 0.1
    assert "10 mm high instead of 100 mm, so fewer layers" in tall["orientation"]["why"]
    kept = plan(t_beam(), process="SLA", build_direction="+Z")
    assert kinds(kept) == ["ceiling", "ceiling"] and all("saves" not in c for c in kept["design_changes"])
    assert kept["summary"].endswith("2 design changes would make it print better.")


# ----------------------------------------------------------------------
# estimates
# ----------------------------------------------------------------------

def test_the_estimate_is_the_slicing_modules_rough_one():
    from openfillet.slicing import results

    s = print_guide.settings("FDM", "balanced")
    fil = printers.find_filament("PLA")
    est = print_plan.estimate(16000.0, 6400.0, 25.0, 24000.0, s, 0.4, fil)
    ref = results.rough_estimate(16000.0, 6400.0, 25.0, layer_height=0.2, infill=15, perimeters=2, nozzle=0.4,
                                 top_bottom=0.8, support_volume=24000.0, density=fil.density, price_per_kg=fil.price)
    assert est["print_time_s"] == ref["print_time_s"] and est["filament_g"] == ref["filament_g"]
    assert est["cost"] == ref["cost"] and est["layers"] == 125
    assert est["support_g"] == pytest.approx(24000 * results.SUPPORT_DENSITY / 1000.0 * fil.density, abs=0.06)
    saving = print_plan._support_saving(24000.0, s, 0.4, fil)
    assert saving["filament_g"] == est["support_g"] and saving["time_min"] > 5
    assert print_plan._percent(200.0, 150.0) == 25 and print_plan._percent(0.0, 1.0) == 0
    shares = print_plan._shares(16000.0, 6400.0, 24000.0, s, 0.4)
    assert sum(shares) == 100 and shares[2] > 25


# ----------------------------------------------------------------------
# the tools
# ----------------------------------------------------------------------

def test_the_tools_are_registered_in_the_printing_group():
    reg = build_registry()
    for name in ("plan_print", "print_guidelines"):
        t = reg.get(name)
        assert t is not None and not t.mutates and not t.risky and not t.requires_gui and t.category == "inspect"
        assert toolsets.group_of(name) == "printing"
    assert "printing" in toolsets.ON_REQUEST and "slice_for_print" in toolsets.GROUPS["printing"][1]
    props = reg.get("plan_print").parameters["properties"]
    assert reg.get("plan_print").parameters["required"] == ["object"]
    assert props["goal"]["enum"] == list(print_guide.GOALS) and props["process"]["enum"] == list(print_guide.PROCESSES)
    assert props["build_direction"]["enum"] == ["+Z", "-Z", "+X", "-X", "+Y", "-Y", "auto"]
    assert set(props) == {"object", "goal", "process", "material", "printer", "nozzle_diameter", "load_direction",
                          "build_direction", "build_volume"}
    props = reg.get("print_guidelines").parameters["properties"]
    assert props["topics"]["items"]["enum"] == list(print_guide.TOPICS)
    assert "required" not in reg.get("print_guidelines").parameters or not reg.get("print_guidelines").parameters["required"]
    # the plan's slicer arguments are ones slice_for_print takes
    slice_props = reg.get("slice_for_print").parameters["properties"]
    args = plan(t_beam(), nozzle_diameter=0.6)["slice_arguments"]
    assert set(args) <= set(slice_props)
    assert args["supports"] in slice_props["supports"]["enum"] and args["orientation"] in slice_props["orientation"]["enum"]
    for supports in ("none", "build_plate", "auto"):
        assert supports in slice_props["supports"]["enum"]
    assert slice_props["walls"]["type"] == "integer" and slice_props["brim"]["type"] == "number"


def test_print_guidelines_needs_no_document():
    reg = build_registry()
    r = reg.execute(ToolCall("1", "print_guidelines", {"material": "PETG", "topics": ["fits", "holes"]}), ToolContext())
    assert not r.is_error, r.text
    out = json.loads(r.text)
    assert out["material"]["material"] == "PETG" and list(out["rules"]) == ["holes", "fits"]
    assert out["numbers"]["clearance"]["snug"] == 0.2
    r = reg.execute(ToolCall("2", "print_guidelines", {"process": "SLA"}), ToolContext())
    assert not r.is_error and json.loads(r.text)["numbers"]["min_wall"] == 0.6
    r = reg.execute(ToolCall("3", "print_guidelines", {"topics": ["speed"]}), ToolContext())
    assert r.is_error


def test_the_copilot_is_told_when_to_plan_a_print():
    text = prompts.build_system_prompt()
    assert "plan_print" in text and "print_guidelines" in text and "efficient to 3D print" in text
    from openfillet.web.features import FEATURES

    assert {"plan_print", "print_guidelines"} <= {t for f in FEATURES for t in f.tools}
