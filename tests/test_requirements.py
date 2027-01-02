"""Design requirements (tools/requirements.py): the store, weakening, faces found again, proposed cases."""

import copy

import pytest

from openfillet.tools import requirements as rq
from openfillet.tools.registry import ToolError

BOX = [[0.0, 0.0, 0.0], [100.0, 20.0, 5.0]]


def block(length=100.0, width=20.0, height=5.0):
    """The faces of a plain bar, as FreeCAD's Part::Box numbers them."""
    size, out = (length, width, height), {}
    for i in range(6):
        axis, high = i // 2, i % 2
        normal, low_, high_ = [0.0] * 3, [0.0] * 3, list(size)
        normal[axis] = 1.0 if high else -1.0
        low_[axis] = high_[axis] = size[axis] if high else 0.0
        area = 1.0
        for k in range(3):
            area *= size[k] if k != axis else 1.0
        out["Face%d" % (i + 1)] = {"surface": "Plane", "normal": normal, "area": area, "low": low_, "high": high_,
                                   "center": [(a + b) / 2 for a, b in zip(low_, high_)]}
    return out, [[0.0, 0.0, 0.0], list(size)]


def store(**more):
    s = rq.empty()
    s.update({"object": "Bar", "limits": {"min_safety_factor": 2.0, "max_mass_g": 50.0}})
    s["cases"] = [{"id": "L1", "name": "Load", "status": rq.GIVEN, "kind": "stated", "of": "", "why": "", "limits": {},
                   "setup": {"fixed_faces": ["Face1"], "loads": [{"faces": ["Face2"], "force": 100.0, "direction": [0, 0, -1]}]}}]
    s.update(more)
    return s


# -- never weaker without the user ------------------------------------------

@pytest.mark.parametrize("change", [
    lambda s: s["limits"].update(min_safety_factor=1.5),
    lambda s: s["limits"].update(max_mass_g=60.0),
    lambda s: s["limits"].pop("max_mass_g"),
    lambda s: s["cases"].clear(),
    lambda s: s["cases"][0]["setup"]["loads"][0].update(force=50.0),
    lambda s: s["cases"][0]["setup"].update(fixed_faces=["Face1", "Face3"]),
    lambda s: s["cases"][0]["limits"].update(min_safety_factor=1.0),
    lambda s: s["cases"][0]["limits"].update(min_safety_factor=None),
    lambda s: s.update(object="Other"),
])
def test_asking_for_less_needs_the_user(change):
    old = store()
    new = copy.deepcopy(old)
    change(new)
    with pytest.raises(ToolError, match="Only the user can decide"):
        rq.apply_changes(old, new, False, "now")
    relaxed = rq.apply_changes(old, new, True, "now", "the client said so")
    assert relaxed and [h["change"] for h in new["history"]] == relaxed
    assert new["history"][0]["why"] == "the client said so"


@pytest.mark.parametrize("change", [
    lambda s: s["limits"].update(min_safety_factor=3.0),
    lambda s: s["limits"].update(max_mass_g=40.0),
    lambda s: s["limits"].update(max_deflection_mm=1.0),
    lambda s: s["cases"].append(dict(copy.deepcopy(s["cases"][0]), id="L2")),
    lambda s: s["cases"][0]["limits"].update(min_safety_factor=4.0),
    lambda s: s["cases"][0].update(name="Shelf"),
])
def test_asking_for_more_does_not(change):
    old = store()
    new = copy.deepcopy(old)
    change(new)
    assert rq.apply_changes(old, new, False, "now") == [] and new["history"] == []


def test_a_safety_factor_below_the_assumed_one_counts_as_weaker():
    old = store(limits={})
    assert rq.case_limit(old, old["cases"][0], "min_safety_factor") == 2.0
    new = copy.deepcopy(old)
    new["limits"]["min_safety_factor"] = 1.2
    with pytest.raises(ToolError):
        rq.apply_changes(old, new, False, "now")


def test_the_store_survives_its_text_and_rubbish():
    import json

    s = store()
    assert rq.parse(json.dumps(s)) == s
    assert rq.is_empty(rq.parse("{nonsense")) and rq.is_empty(rq.parse(None))
    assert rq.parse(json.dumps({"limits": {"min_safety_factor": "2", "bad": 3, "max_mass_g": 4}}))["limits"] == {"max_mass_g": 4.0}


# -- faces -------------------------------------------------------------------

def test_a_face_is_found_after_the_part_grew_and_the_numbers_moved():
    old, box = block()
    now, new_box = block(length=100.0, width=35.0, height=9.0)
    moved = {"Face%d" % ((int(n[4:]) + 2) % 6 + 1): f for n, f in now.items()}
    for name, face in old.items():
        found, _ = rq.find_face(name, face, box, moved, new_box)
        assert moved[found]["normal"] == face["normal"], name


def test_a_face_that_is_gone_or_could_be_either_is_not_guessed():
    old, box = block()
    rest = {n: f for n, f in old.items() if n != "Face2"}
    found, why = rq.find_face("Face2", old["Face2"], box, rest, box)
    assert found is None and "not on the part" in why
    half = dict(old["Face6"], area=old["Face6"]["area"] / 2)
    twins = dict(rest, Face8=dict(half, center=[49.0, 10.0, 5.0]), Face9=dict(half, center=[51.0, 10.0, 5.0]))
    twins.pop("Face6")
    found, why = rq.find_face("Face6", old["Face6"], box, twins, box)
    assert found is None and "set the load case again" in why


def test_holes_are_told_from_pins_and_by_place():
    hole = {"surface": "Cylinder", "axis": [0, 0, 1.0], "radius": 3.0, "hole": True, "area": 90.0, "center": [10, 10, 2.5]}
    faces = {"Face7": dict(hole, hole=False), "Face8": dict(hole, center=[90, 10, 2.5]), "Face9": dict(hole, radius=3.2)}
    assert rq.find_face("Face7", hole, BOX, faces, BOX)[0] == "Face9"


# -- proposed cases ------------------------------------------------------------

def proposals(use, process="", load=None, **facts):
    faces, box = block()
    base = store()["cases"][0]
    if load:
        base["setup"]["loads"] = [load]
    return rq.propose(use, process, [base], dict({"faces": faces, "box": box, "parameters": True}, **facts))


def test_proposals_cover_the_directions_nobody_mentioned():
    cases, remarks = proposals("a shelf bracket")
    assert [c["kind"] for c in cases] == ["side", "side", "off-centre", "reversed", "overload", "spread"]
    assert not remarks and all("Assumed:" in c["why"] and c["of"] == "L1" for c in cases)
    by = {c["kind"]: c for c in cases}
    assert by["reversed"]["setup"]["loads"][0]["direction"] == [0, 0, 1]
    assert by["overload"]["setup"]["loads"][0]["force"] == 200.0 and by["overload"]["limits"]["min_safety_factor"] == 1.0
    assert by["off-centre"]["setup"]["loads"][0]["point"] == [100.0, 15.0, 2.5]
    assert by["spread"]["spread"]["tolerance"] is True
    # the user's own case is never touched, and nothing proposed calls itself theirs
    assert all("status" not in c for c in cases)


def test_the_use_decides_how_hard():
    def worst(use):
        return max(c["setup"]["loads"][0]["force"] for c in proposals(use)[0] if c["kind"] == "overload")

    assert worst("a bike rack") == 300.0 > worst("a shelf") == 200.0 > worst("a label") == 150.0
    assert any("general ones" in r for r in proposals("a label")[1])


def test_a_hand_tool_gets_dropped_and_a_print_is_weaker():
    cases, _ = proposals("a handheld tool", "FDM", drop_faces={"on its X end": "Face2"})
    drop = [c for c in cases if c["kind"] == "drop"][0]
    assert drop["drop"] == {"impact_faces": ["Face2"], "height_mm": 1000.0}
    assert [c for c in cases if c["kind"] == "spread"][0]["spread"]["strength"] == 0.6


def test_a_pressure_is_only_made_larger_and_turned_round():
    cases, remarks = proposals("a tank wall", load={"faces": ["Face6"], "pressure": 0.2})
    assert {c["kind"] for c in cases} == {"reversed", "overload", "spread"} and any("no force to turn" in r for r in remarks)


def test_reach_is_the_lever_of_the_load():
    faces, _ = block()
    assert rq.reach(store()["cases"][0]["setup"], faces) == [pytest.approx(100.0)]


def test_tolerances_follow_iso_2768_m():
    assert [rq.tolerance_of(x) for x in (4, 20, 80, 300, 900)] == [0.1, 0.2, 0.3, 0.5, 0.8]
    assert rq.tolerance_of(4, "FDM") == 0.2


# -- the table -------------------------------------------------------------------

def test_rows_verdicts_and_margins():
    own = rq.limit_row("a", "Safety factor", "min", 2.0, 2.5, "", "yours", "requirements")
    assert own["status"] == rq.PASS and own["margin_percent"] == 25.0
    over = rq.limit_row("b", "Mass", "max", 50.0, 60.0, "g", "yours", "requirements")
    assert over["status"] == rq.FAIL and over["margin_percent"] == -20.0
    missing = rq.limit_row("c", "Cost", "max", 5.0, None, "EUR", "yours", "requirements", missing="no process")
    assert missing["status"] == rq.UNCHECKED and missing["note"] == "no process"
    assert rq.verdict([own], "requirements") == "pass" and rq.verdict([own, over, missing], "requirements") == "fail"
    assert rq.verdict([own, missing], "requirements") == "incomplete" and rq.verdict([own], "assumptions") == "none"
    text = rq.summary("Bar", [own, missing])
    assert "was not checked against all" in text and "Not checked: Cost (no process)" in text
    table = rq.markdown({"rows": [own, over]})
    assert "| Mass | at most 50 g | 60 g | -20 % | fail | yours |" in table


def test_an_assumed_case_that_fails_is_not_called_the_users_requirement():
    own = rq.limit_row("a", "Safety factor", "min", 2.0, 2.5, "", "yours", "requirements")
    side = rq.limit_row("b", "Safety factor, sideways", "min", 2.0, 1.0, "", "assumption, not confirmed", "assumptions")
    text = rq.summary("Bar", [own, side])
    assert text.startswith("Bar meets your requirements (1 of 1 met).")
    assert "Under the load cases I assumed: 0 of 1 met. Would fail: Safety factor, sideways" in text
