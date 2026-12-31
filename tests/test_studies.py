"""Saved simulation studies (openfillet/tools/studies.py): what is recorded of a run, the store, and
the simulation_studies tool, with a stand-in document and stand-in analysis tools (no FreeCAD)."""

import json

import pytest

from openfillet.llm.types import ToolCall
from openfillet.tools import ToolContext, ToolError, ToolOutput, ToolRegistry, build_registry, studies
from openfillet.tools.registry import num, string


class Doc:
    """Stands in for a FreeCAD document: it keeps properties, and "objects" that are just sizes."""

    Name = "Doc"

    def __init__(self):
        self.PropertiesList = []
        self.status = {}
        self.sizes = {"Beam": 100.0, "Swing": 1.0}

    def addProperty(self, kind, name, group, doc):
        assert kind == "App::PropertyString"
        self.PropertiesList.append(name)
        setattr(self, name, "")

    def setPropertyStatus(self, name, status):
        self.status[name] = status


class Ctx(ToolContext):
    """A tool context that records studies as FreeCADContext.invoke does."""

    def __init__(self, doc=None):
        super().__init__()
        self.doc = doc

    def active_doc(self, create=False):
        if self.doc is None:
            raise ToolError("no document is open")
        return self.doc

    def invoke(self, tool, args):
        result = tool.func(self, args)
        studies.record_run(self, tool, args, result)
        return result


def registry():
    reg = ToolRegistry()
    studies.register(reg)

    @reg.tool("analyze_stress", "stand-in", {"object": string("o"), "force": num("N"), "view": string("camera"),
                                             "analysis": string("kind")}, required=["object"], mutates=True)
    def analyze_stress(ctx, a):
        length = ctx.doc.sizes.get(a["object"])
        if length is None:
            raise ToolError("there is no %s" % a["object"])
        stress = 6.0 * a.get("force", 1000.0) * length / 1000.0
        out = {"object": a["object"], "summary": "%s: max von Mises stress %g MPa." % (a["object"], stress),
               "stress": {"max_von_mises_mpa": stress}, "displacement": {"max_displacement_mm": length ** 3 / 5.25e5},
               "safety": {"safety_factor": round(235.0 / stress, 3)}, "time_s": {"total": 0.5}}
        ctx.state["fem_view"] = {"object": a["object"], "payload": {"id": 7}}
        return ToolOutput(out, ["an image"])

    @reg.tool("simulate_dynamics", "stand-in", {"assembly": string("a"), "duration": num("s", default=2.0),
                                                "csv": string("file"), "frames": num("n", default=0),
                                                "overwrite": {"type": "boolean", "default": False}})
    def simulate_dynamics(ctx, a):
        if a.get("csv") and not a["overwrite"]:
            raise ToolError("%s already exists; set overwrite=true to replace it" % a["csv"])
        end = -60.0 * ctx.doc.sizes["Swing"]
        return {"assembly": "Swing", "simulated_s": a["duration"], "samples": 100, "seconds": 0.2,
                "joints": [{"joint": "Hinge", "type": "revolute", "force_N": {"peak": 0.4, "end": 0.1},
                            "angle": {"unit": "deg", "start": 0.0, "end": end, "max_speed": 812.0,
                                      "drive_torque_Nm": {"peak": 0.03, "end": 0.01}}}],
                "at_rest_at_end": True}

    @reg.tool("measure", "not a study tool", {"a": string("a")})
    def measure(ctx, a):
        return {"length": 3.0}

    return reg


def run(reg, ctx, tool, **args):
    res = reg.execute(ToolCall("t", tool, args), ctx)
    assert not res.is_error, res.text
    return json.loads(res.text)


@pytest.fixture
def stale(monkeypatch):
    """Fingerprints from the stand-in document's sizes (a real one hashes shapes, places and joints)."""
    def fingerprint(ctx, target):
        if not target or ctx.doc is None:
            return None
        return str(ctx.doc.sizes[target]) if target in ctx.doc.sizes else studies.MISSING

    monkeypatch.setattr(studies, "fingerprint", fingerprint)


# ----------------------------------------------------------------------
# what is kept of a run
# ----------------------------------------------------------------------

def test_arguments_without_output_files_and_one_key_per_setup():
    args = {"assembly": "Swing", "duration": 0.4, "csv": "run.csv", "path": "run.gif", "overwrite": True,
            "frames": 4, "view": "top", "report": 20, "floor": None, "joints": [{"joint": "Hinge", "speed": 90}]}
    kept = studies.study_arguments("simulate_dynamics", args)
    assert kept == {"assembly": "Swing", "duration": 0.4, "joints": [{"joint": "Hinge", "speed": 90}]}
    assert studies.study_arguments("analyze_stress", {"object": "A", "view": "top", "plot": "stress"}) == {
        "object": "A", "plot": "stress"}
    # a tool nobody has described yet keeps everything but the files
    assert studies.study_arguments("some_new_tool", {"object": "A", "view": "top", "csv": "t.csv"}) == {
        "object": "A", "view": "top"}
    assert studies.study_arguments("analyze_heat", {"object": "A", "view": "top", "csv": "t.csv"}) == {"object": "A"}
    # a flow study is the same study wherever its picture is cut, and a rerun keeps no OpenFOAM case
    assert studies.study_arguments("analyze_flow", {"object": "Bore", "flow": "through", "plot": "pressure",
                                                    "section_point": [0, 0, 4], "section_normal": [0, 0, 1],
                                                    "view": "top", "keep_case": "case1"}) == {
        "object": "Bore", "flow": "through", "plot": "pressure"}
    key = studies.arguments_key("simulate_dynamics", kept)
    assert key == studies.arguments_key("simulate_dynamics", dict(reversed(list(kept.items()))))
    assert key != studies.arguments_key("simulate_dynamics", dict(kept, duration=0.5))
    assert key != studies.arguments_key("analyze_stress", kept)


def test_key_numbers_of_known_and_unknown_tools():
    static = {"stress": {"max_von_mises_mpa": 612.5}, "displacement": {"max_displacement_mm": 1.9},
              "safety": {"safety_factor": 0.38, "yield_strength_mpa": 235}, "time_s": {"total": 3}}
    assert studies.key_numbers("analyze_stress", static) == [
        {"name": "max von Mises stress", "unit": "MPa", "value": 612.5},
        {"name": "max displacement", "unit": "mm", "value": 1.9},
        {"name": "safety factor", "unit": "", "value": 0.38}]
    modal = {"analysis": "modal", "frequencies_hz": [834.0, 2100.0]}
    assert studies.key_numbers("analyze_stress", modal) == [{"name": "first natural frequency", "unit": "Hz", "value": 834.0}]
    assert studies.key_numbers("analyze_stress", {"lowest_buckling_factor": None, "safety": {"safety_factor": True}}) == []
    dyn = {"simulated_s": 0.4, "joints": [{"joint": "Slide", "travel": {"unit": "mm", "end": 12.5, "max_speed": 80.0,
                                                                       "drive_force_N": {"peak": 4.0}},
                                           "force_N": {"peak": 9.0}}]}
    assert [(n["name"], n["unit"], n["value"]) for n in studies.key_numbers("simulate_dynamics", dyn)] == [
        ("simulated", "s", 0.4), ("Slide end", "mm", 12.5), ("Slide max speed", "mm/s", 80.0),
        ("Slide drive peak", "N", 4.0), ("Slide force peak", "N", 9.0)]
    free = {"simulated_s": 1.0, "moving": [{"part": "Box", "moved_mm": 4903.3, "max_speed_mm_s": 9806.0}]}
    assert [n["name"] for n in studies.key_numbers("simulate_dynamics", free)] == ["simulated", "Box moved", "Box max speed"]
    # a tool without an entry: its first numbers by their keys, units from the key names
    heat = {"summary": "Fin: 81 °C at the tip.", "temperature": {"max_c": 81.0, "min_c": 20.0}, "heat_flow_w": 12.0,
            "time_s": {"solve": 2.0}, "seconds": 3.0, "converged": True, "mesh": {"nodes": 900}}
    assert studies.key_numbers("some_new_tool", heat) == [
        {"name": "temperature max", "unit": "°C", "value": 81.0}, {"name": "temperature min", "unit": "°C", "value": 20.0},
        {"name": "heat flow", "unit": "W", "value": 12.0}]
    many = {"k%d_mm" % i: float(i) for i in range(20)}
    assert len(studies.key_numbers("some_new_tool", many)) == studies.MAX_NUMBERS
    # a part that yields has no safety factor against yield: how far it yields is the number to compare
    bent = {"stress": {"max_von_mises_mpa": 240.0}, "safety": {"safety_factor": None},
            "plasticity": {"yielded": True, "max_plastic_strain_percent": 0.275}}
    assert [(n["name"], n["value"]) for n in studies.key_numbers("analyze_stress", bent)] == [
        ("max von Mises stress", 240.0), ("max plastic strain", 0.275)]
    # the other analyses name their own numbers
    sink = {"temperature": {"max_c": 81.0, "min_c": 20.0, "mean_c": 44.5, "max_at": {"point": [0, 0, 0]}},
            "thermal_resistance": {"k_per_w": 3.73, "rise_k": 56.0, "power_w": 15.0, "to_c": 25.0},
            "limit": {"max_temperature_c": 90.0, "margin_k": 9.0, "ok": True}, "mesh": {"nodes": 9}}
    assert [(n["name"], n["unit"], n["value"]) for n in studies.key_numbers("analyze_heat", sink)] == [
        ("max temperature", "°C", 81.0), ("min temperature", "°C", 20.0), ("mean temperature", "°C", 44.5),
        ("thermal resistance", "K/W", 3.73), ("margin to the temperature limit", "K", 9.0)]
    warmed = {"temperature": {"max_c": 60.0, "min_c": 31.0, "mean_c": 40.0}, "heat_stored_j": 512.0}
    assert [n["name"] for n in studies.key_numbers("analyze_heat", warmed)][-1] == "heat stored"
    shaken = {"stress": {"max_von_mises_mpa": 120.0}, "safety": {"safety_factor": 2.1}, "frequency_hz": 104.7}
    assert [n["name"] for n in studies.key_numbers("analyze_vibration", shaken)] == [
        "max von Mises stress", "safety factor", "worst frequency"]
    joined = {"stress": {"max_von_mises_mpa": 61.8}, "displacement": {"max_displacement_mm": 0.191}}
    assert [n["value"] for n in studies.key_numbers("analyze_assembly_stress", joined)] == [61.8, 0.191]
    ringing = {"frequencies_hz": [833.4, 4998.0], "analysis": "modal"}
    assert [(n["name"], n["value"]) for n in studies.key_numbers("analyze_assembly_stress", ringing)] == [
        ("first natural frequency", 833.4)]
    around = {"drag_n": 1.92, "lift_n": -0.04, "drag_coefficient": 0.47, "max_speed_m_s": 21.3, "iterations": 300}
    assert [(n["name"], n["unit"], n["value"]) for n in studies.key_numbers("analyze_flow", around)] == [
        ("drag", "N", 1.92), ("lift", "N", -0.04), ("drag coefficient", "", 0.47), ("max speed", "m/s", 21.3)]
    through = {"pressure_drop_pa": 184.0, "total_pressure_loss_pa": 131.0, "loss_coefficient": 1.3,
               "max_speed_m_s": 2.1, "inlets": [{"flow_l_min": 12.0}], "mesh": {"cells": 90000}}
    assert [n["name"] for n in studies.key_numbers("analyze_flow", through)] == [
        "pressure drop", "total pressure loss", "loss coefficient", "max speed"]
    assert studies.default_name("analyze_flow", {"object": "Bore"}, "Bore") == "Flow: Bore"


def test_summary_line_and_default_names():
    assert studies.summary_of("analyze_stress", {"summary": "  Beam: fine.\n"}, []) == "Beam: fine."
    numbers = [{"name": "simulated", "unit": "s", "value": 0.4}, {"name": "Hinge end", "unit": "deg", "value": -60.0}]
    assert studies.summary_of("simulate_dynamics", {"at_rest_at_end": True}, numbers) == (
        "Simulated 0.4 s, Hinge end -60 deg; at rest at the end.")
    assert studies.summary_of("simulate_dynamics", {"stopped": "everything came to rest"}, numbers).startswith(
        "Everything came to rest; simulated 0.4 s")
    assert len(studies.summary_of("analyze_stress", {"summary": "x" * 5000}, [])) == studies.MAX_SUMMARY
    assert studies.default_name("analyze_stress", {}, "Bracket") == "Stress: Bracket"
    assert studies.default_name("analyze_stress", {"analysis": "modal"}, "Bracket") == "Vibration modes: Bracket"
    assert studies.default_name("simulate_dynamics", {}, "Swing") == "Dynamics: Swing"
    assert studies.default_name("optimize_topology", {}, "") == "Optimize topology"


def test_old_and_new_numbers_side_by_side():
    old = [{"name": "safety factor", "unit": "", "value": 2.1}, {"name": "max displacement", "unit": "mm", "value": 0.12},
           {"name": "gone", "unit": "N", "value": 1.0}]
    new = [{"name": "safety factor", "unit": "", "value": 1.6}, {"name": "max displacement", "unit": "mm", "value": 0.12},
           {"name": "added", "unit": "Hz", "value": 50.0}]
    changes = studies.compare(old, new)
    assert changes == [{"name": "safety factor", "unit": "", "old": 2.1, "new": 1.6},
                       {"name": "max displacement", "unit": "mm", "old": 0.12, "new": 0.12},
                       {"name": "added", "unit": "Hz", "old": None, "new": 50.0},
                       {"name": "gone", "unit": "N", "old": 1.0, "new": None}]
    assert studies.changes_text(changes) == ("safety factor 2.1 → 1.6, max displacement 0.12 mm (unchanged), "
                                             "added 50 Hz (new), gone 1 → – N")
    assert studies.show_number(1234.5678) == "1235" and studies.show_number(-0.00001) == "-1e-05"
    assert studies.show_number(None) == "–" and studies.show_number(float("nan")) == "–"
    assert [studies.age_text(s) for s in (5, 600, 7200, 86400, 400000)] == [
        "just now", "10 min ago", "2 h ago", "1 day ago", "5 days ago"]


# ----------------------------------------------------------------------
# the store
# ----------------------------------------------------------------------

def test_store_updates_the_same_setup_and_keeps_the_newest():
    store = studies.empty_store()
    a, before = studies.upsert(store, "analyze_stress", {"object": "A"}, "A", "Arm", "first", [], "f1", 100.0)
    assert before is None and (a["id"], a["name"], a["runs"]) == ("s1", "Stress: Arm", 1)
    b, _ = studies.upsert(store, "analyze_stress", {"object": "A", "force": 2}, "A", "Arm", "other", [], "f1", 101.0)
    assert (b["id"], b["name"]) == ("s2", "Stress: Arm (2)")  # another setup of the same part
    again, before = studies.upsert(store, "analyze_stress", {"object": "A"}, "A", "Arm 2", "second", [], "f2", 102.0)
    assert again is a and before["summary"] == "first" and before["fingerprint"] == "f1"
    assert (a["summary"], a["runs"], a["fingerprint"], a["name"]) == ("second", 2, "f2", "Stress: Arm 2")
    a["name"], a["renamed"] = "Tip load", True
    studies.upsert(store, "analyze_stress", {"object": "A"}, "A", "Arm 3", "third", [], "f2", 103.0)
    assert a["name"] == "Tip load" and a["runs"] == 3  # a name the user gave stays
    for i in range(studies.MAX_STUDIES + 5):
        studies.upsert(store, "simulate_dynamics", {"duration": i}, "S", "Swing", "run", [], None, 200.0 + i)
    assert len(store["studies"]) == studies.MAX_STUDIES
    assert "s1" not in [s["id"] for s in store["studies"]] and store["studies"][-1]["id"] == "s%d" % (studies.MAX_STUDIES + 7)
    assert len({s["id"] for s in store["studies"]}) == len({s["name"] for s in store["studies"]}) == studies.MAX_STUDIES
    # the text in the document reads back as it was; a damaged one starts empty and never reuses an id
    assert studies.parse_store(json.dumps(store)) == store
    assert studies.parse_store("{broken") == studies.empty_store() == studies.parse_store("")
    assert studies.parse_store(json.dumps({"studies": [{"id": "s9", "tool": "analyze_stress"}, "x", {}]})) == {
        "format": 1, "next": 10, "runs": 0, "studies": [{"id": "s9", "tool": "analyze_stress"}]}


def test_finding_a_study_by_id_or_name():
    listed = [{"id": "s1", "name": "Stress: Arm"}, {"id": "s2", "name": "Stress: Arm (2)"}, {"id": "s3", "name": "Dynamics: Swing"}]
    assert studies.find(listed, "S2")["id"] == "s2" and studies.find(listed, " stress: arm ")["id"] == "s1"
    assert studies.find(listed, "swing")["id"] == "s3"
    with pytest.raises(ToolError, match="several studies match 'Arm' .s1: Stress: Arm, s2: Stress: Arm .2..; pass the id"):
        studies.find(listed, "Arm")
    with pytest.raises(ToolError, match="there is no study 's9'. Studies: s1 .Stress: Arm., s2"):
        studies.find(listed, "s9")
    with pytest.raises(ToolError, match="pass 'study'"):
        studies.find(listed, "")
    with pytest.raises(ToolError, match="Studies: none"):
        studies.find([], "s1")


# ----------------------------------------------------------------------
# recording and the tool
# ----------------------------------------------------------------------

def test_runs_of_study_tools_are_recorded_in_the_document(stale):
    reg, ctx = registry(), Ctx(Doc())
    assert run(reg, ctx, "simulation_studies") == {
        "summary": "No simulation studies yet: every run of a simulation tool (%s) is kept here."
                   % ", ".join(studies.STUDY_TOOLS),
        "count": 0, "stale": 0, "studies": []}
    assert studies.PROPERTY not in ctx.doc.PropertiesList  # looking makes no property

    run(reg, ctx, "measure", a="Beam")
    run(reg, ctx, "analyze_stress", object="Beam", force=1000, view="top")
    assert ctx.doc.status == {"CopilotStudies": ["Hidden"]}
    stored, = json.loads(ctx.doc.CopilotStudies)["studies"]
    assert stored["tool"] == "analyze_stress" and stored["arguments"] == {"object": "Beam", "force": 1000}
    assert stored["fingerprint"] == "100.0" and stored["target"] == "Beam"

    listed = run(reg, ctx, "simulation_studies")
    study, = listed["studies"]
    assert listed["summary"] == "1 simulation study." and (listed["count"], listed["stale"]) == (1, 0)
    assert study == {"id": "s1", "name": "Stress: Beam", "tool": "analyze_stress", "target": "Beam",
                     "target_label": "Beam", "summary": "Beam: max von Mises stress 600 MPa.",
                     "numbers": [{"name": "max von Mises stress", "unit": "MPa", "value": 600.0},
                                 {"name": "max displacement", "unit": "mm", "value": pytest.approx(1.905, abs=1e-3)},
                                 {"name": "safety factor", "unit": "", "value": 0.392}],
                     "ran_at": study["ran_at"], "age": "just now", "runs": 1, "stale": False}
    assert len(study["ran_at"]) == 19 and study["ran_at"][10] == "T"

    # a failed run is not a study; the same setup again is the same study; another camera too
    assert reg.execute(ToolCall("t", "analyze_stress", {"object": "Nope"}), ctx).is_error
    run(reg, ctx, "analyze_stress", object="Beam", force=1000, view="front")
    run(reg, ctx, "analyze_stress", object="Beam", force=2000)
    run(reg, ctx, "simulate_dynamics", duration=0.4, csv="swing.csv", overwrite=True, frames=3)
    listed = run(reg, ctx, "simulation_studies", action="list")["studies"]
    assert [(s["id"], s["name"], s["runs"]) for s in listed] == [
        ("s3", "Dynamics: Swing", 1), ("s2", "Stress: Beam (2)", 1), ("s1", "Stress: Beam", 2)]
    assert listed[0]["summary"] == "Simulated 0.4 s, Hinge end -60 deg, Hinge max speed 812 deg/s, Hinge drive peak 0.03 N·m; at rest at the end."
    assert listed[0]["target"] == "Swing"  # from the result: the call named no assembly
    assert json.loads(ctx.doc.CopilotStudies)["studies"][2]["arguments"] == {"duration": 0.4}


def test_stale_rerun_rename_and_delete(stale):
    reg, ctx = registry(), Ctx(Doc())
    run(reg, ctx, "analyze_stress", object="Beam", force=1000)
    run(reg, ctx, "simulate_dynamics", duration=0.4, csv="swing.csv", overwrite=True)
    assert run(reg, ctx, "simulation_studies", action="rerun", study="stale") == dict(
        run(reg, ctx, "simulation_studies"), summary="No study is stale: nothing to rerun.", reran=[])

    ctx.doc.sizes["Beam"] = 150.0  # the part was changed
    listed = run(reg, ctx, "simulation_studies")
    assert listed["summary"] == "2 simulation studies, 1 stale (the model changed since)."
    beam = listed["studies"][1]
    assert beam["stale"] is True and beam["note"] == "the model has changed since this run; rerun it for current results"
    assert listed["studies"][0]["stale"] is False

    out = run(reg, ctx, "simulation_studies", action="rerun", study="stale")
    reran, = out["reran"]
    assert (reran["id"], reran["name"], reran["tool"]) == ("s1", "Stress: Beam", "analyze_stress")
    assert reran["numbers"][0] == {"name": "max von Mises stress", "unit": "MPa", "old": 600.0, "new": 900.0}
    assert reran["changes"] == "max von Mises stress 600 → 900 MPa, max displacement 1.905 → 6.429 mm, safety factor 0.392 → 0.261"
    assert out["summary"] == "Reran 1 study. Stress: Beam: " + reran["changes"] + "."
    assert reran["summary"] == "Beam: max von Mises stress 900 MPa." and out["stale"] == 0
    assert [(s["id"], s["runs"], s["stale"]) for s in out["studies"]] == [("s1", 2, False), ("s2", 1, False)]

    # all of them, by id, by name; a rerun writes no file again, so nothing can be in its way
    ctx.doc.sizes["Swing"] = 0.5
    out = run(reg, ctx, "simulation_studies", action="rerun", study="all")
    assert [r["id"] for r in out["reran"]] == ["s2", "s1"]  # the one that ran longest ago first
    assert out["reran"][0]["changes"].startswith("simulated 0.4 s (unchanged), Hinge end -60 → -30 deg")
    assert "(unchanged)" in out["reran"][1]["changes"] and out["summary"].startswith("Reran 2 studies. Dynamics: Swing: ")
    assert run(reg, ctx, "simulation_studies", action="rerun", study="dynamics")["reran"][0]["id"] == "s2"

    # a study whose part is gone says so, and one that fails does not stop the others
    del ctx.doc.sizes["Beam"]
    gone = run(reg, ctx, "simulation_studies")["studies"][1]
    assert gone["stale"] and gone["missing"] is True and gone["note"] == "Beam is not in the model any more"
    out = run(reg, ctx, "simulation_studies", action="rerun", study="all")
    assert [r["id"] for r in out["reran"]] == ["s2"]
    assert out["failed"] == [{"id": "s1", "name": "Stress: Beam", "tool": "analyze_stress", "error": "there is no Beam"}]
    assert out["summary"].endswith("Not rerun: Stress: Beam (there is no Beam).")
    res = reg.execute(ToolCall("t", "simulation_studies", {"action": "rerun", "study": "s1"}), ctx)
    assert res.is_error and "Stress: Beam could not be run again: there is no Beam" in res.text
    for bad, message in (({"action": "rerun"}, "rerun needs 'study'"), ({"action": "rerun", "study": "s7"}, "there is no study"),
                         ({"action": "rename", "study": "s1"}, "pass 'name'"),
                         ({"action": "rename", "study": "s1", "name": "Dynamics: swing"}, "already called"),
                         ({"action": "rename", "study": "s1", "name": "x" * 81}, "at most 80"),
                         ({"action": "delete"}, "pass 'study'"), ({"action": "explode"}, "action")):
        res = reg.execute(ToolCall("t", "simulation_studies", bad), ctx)
        assert res.is_error and message in res.text, (bad, res.text)

    out = run(reg, ctx, "simulation_studies", action="rename", study="s1", name="  Tip   load ")
    assert out["summary"] == "Renamed Stress: Beam to Tip load." and out["renamed"] == {"id": "s1", "name": "Tip load"}
    ctx.doc.sizes["Beam"] = 100.0
    run(reg, ctx, "analyze_stress", object="Beam", force=1000)  # the same setup again keeps the user's name
    assert [s["name"] for s in run(reg, ctx, "simulation_studies")["studies"]] == ["Tip load", "Dynamics: Swing"]
    out = run(reg, ctx, "simulation_studies", action="delete", study="tip load")
    assert out["deleted"] == {"id": "s1", "name": "Tip load"} and [s["id"] for s in out["studies"]] == ["s2"]
    assert "untouched" in out["summary"]
    run(reg, ctx, "analyze_stress", object="Beam", force=1000)
    assert [s["id"] for s in run(reg, ctx, "simulation_studies")["studies"]] == ["s3", "s2"]  # ids are not reused


def test_rerun_needs_the_tool_and_stops_when_asked(stale):
    reg, ctx = registry(), Ctx(Doc())
    run(reg, ctx, "analyze_stress", object="Beam")
    run(reg, ctx, "simulate_dynamics")
    with pytest.raises(ToolError, match="no simulation studies to rerun"):
        studies.rerun(Ctx(Doc()), reg, "all")
    ctx.state["cancel"] = type("Token", (), {"cancelled": True})()
    out = run(reg, ctx, "simulation_studies", action="rerun", study="all")
    assert [r["id"] for r in out["reran"]] == ["s1"] and out["failed"][0]["error"] == "stopped before it ran"
    del ctx.state["cancel"]
    reg.remove("simulate_dynamics")  # turned off in Settings
    out = run(reg, ctx, "simulation_studies", action="rerun", study="all")
    assert out["failed"][0]["error"] == "the simulate_dynamics tool is not available (turned off in Settings?)"


def test_a_rerun_writes_no_file_that_the_model_file_names(stale):
    """The studies come from the model file, which may be someone else's: a stored setup that names an
    output file must not make a rerun write it (a rerun passes overwrite)."""
    reg, ctx = registry(), Ctx(Doc())
    run(reg, ctx, "simulate_dynamics", duration=0.4)
    store = studies.load(ctx)
    store["studies"][0]["arguments"].update({"csv": "run.csv", "frames": 9})
    studies.save(ctx, store)
    seen = []
    tool = reg.get("simulate_dynamics")
    inner = tool.func
    tool.func = lambda c, a: seen.append(dict(a)) or inner(c, a)
    out = run(reg, ctx, "simulation_studies", action="rerun", study="s1")
    assert [r["id"] for r in out["reran"]] == ["s1"] and not out.get("failed")
    assert seen[0].get("csv") is None and seen[0]["frames"] == 0
    assert seen[0]["duration"] == 0.4  # the setup itself is the stored one


def test_what_the_3d_view_holds_belongs_to_the_study_that_made_it(stale, monkeypatch):
    reg, ctx = registry(), Ctx(Doc())
    alive = {"results": True}
    monkeypatch.setattr("openfillet.tools.fem_tools.view_result", lambda c: {"id": 7} if alive["results"] else None)
    run(reg, ctx, "analyze_stress", object="Beam")
    assert ctx.state["fem_view"]["study"] == "s1"
    assert run(reg, ctx, "simulation_studies")["studies"][0]["view"] == "results"
    run(reg, ctx, "simulate_dynamics")  # leaves the stress colours alone: they stay the first study's
    listed = run(reg, ctx, "simulation_studies")["studies"]
    assert "view" not in listed[0] and listed[1]["view"] == "results"
    run(reg, ctx, "analyze_stress", object="Beam", force=5)  # a new result in the view: the other study's
    listed = {s["id"]: s for s in run(reg, ctx, "simulation_studies")["studies"]}
    assert listed["s3"]["view"] == "results" and "view" not in listed["s1"]
    alive["results"] = False  # the part changed: nothing to show
    assert all("view" not in s for s in run(reg, ctx, "simulation_studies")["studies"])
    alive["results"] = True
    run(reg, ctx, "simulation_studies", action="delete", study="s3")
    assert ctx.state["fem_view"]["study"] == ""


def test_a_study_of_several_objects_is_stale_when_any_of_them_changes(monkeypatch):
    class Obj:
        def __init__(self, name, label):
            self.Name, self.Label = name, label

    objects = {"Box": Obj("Box", "Bracket"), "Box001": Obj("Box001", "Plate")}
    by_label = {o.Label: o for o in objects.values()}
    sizes = {"Box": 1.0, "Box001": 2.0}

    class ManyDoc(Doc):
        def getObject(self, name):
            return objects.get(name)

        def getObjectsByLabel(self, label):
            return [by_label[label]] if label in by_label else []

    monkeypatch.setattr(studies, "_object", lambda ctx, ref: objects.get(ref) or by_label.get(ref))
    monkeypatch.setattr(studies, "_fingerprint_data", lambda obj: [obj.Name, sizes[obj.Name]])
    ctx = Ctx(ManyDoc())
    result = {"summary": "2 parts: max von Mises stress 61.8 MPa.", "stress": {"max_von_mises_mpa": 61.8}}
    entry = studies.record(ctx, "analyze_assembly_stress", {"objects": ["Bracket", "Box001"], "view": "top"}, result)
    # labels become names (which stay when a part is renamed); the target is all of them
    assert entry["arguments"] == {"objects": ["Box", "Box001"]}
    assert entry["target"] == "Box,Box001" and entry["target_label"] == "Bracket, Plate"
    assert entry["name"] == "Assembly stress: Bracket, Plate"
    first = studies.fingerprint(ctx, entry["target"])
    assert first not in (None, studies.MISSING) and first == entry["fingerprint"]
    # the whole result is kept for stress_results, which finds it from any of the parts
    whole = studies.last_results(ctx, "Box001")
    assert list(whole) == ["static"] and whole["static"]["stress"] == result["stress"]
    assert whole["static"]["objects"] == ["Box", "Box001"] and whole["static"]["stale"] is False
    assert studies.last_results(ctx, "Other") == {}
    again = studies.record(ctx, "analyze_assembly_stress", {"objects": ["Box", "Box001"], "gravity": True},
                           {"summary": "again", "stress": {"max_von_mises_mpa": 70.0}, "time_s": {"total": 1}})
    kept = [s for s in studies.load(ctx)["studies"] if "result" in s]  # only the newest run keeps it
    assert [s["id"] for s in kept] == [again["id"]] and "time_s" not in kept[0]["result"]
    assert "result" not in studies.public(kept[0], 0.0)
    studies.record(ctx, "analyze_assembly_stress", {"objects": ["Box", "Box001"], "analysis": "modal"},
                   {"summary": "rings", "frequencies_hz": [833.4]})
    assert set(studies.last_results(ctx, "Box")) == {"static", "modal"}
    sizes["Box001"] = 3.0  # one of the parts changed
    old = studies.last_results(ctx, "Box")["static"]
    assert old["stale"] is True and "has changed since" in old["note"]
    assert studies.fingerprint(ctx, entry["target"]) not in (first, studies.MISSING)
    del objects["Box001"]  # ... or is gone
    assert studies.fingerprint(ctx, entry["target"]) == studies.MISSING
    # nothing of it is kept for the 3D view, so the app offers no Show
    assert studies.public(entry, 0.0)["no_view"] is True
    assert "no_view" not in studies.public(dict(entry, tool="analyze_stress"), 0.0)


def test_a_context_without_a_document_keeps_studies_for_the_session():
    reg, ctx = registry(), Ctx(None)
    reg.get("analyze_stress").func = lambda c, a: {"summary": "ok", "stress": {"max_von_mises_mpa": 1.0}}
    run(reg, ctx, "analyze_stress", object="Beam")
    study, = run(reg, ctx, "simulation_studies")["studies"]
    assert study["name"] == "Stress: Beam" and study["stale"] is False  # nothing to compare a fingerprint with
    assert json.loads(ctx.state["studies"][""])["studies"][0]["id"] == "s1"


def test_recording_never_fails_the_run(monkeypatch):
    reg, ctx = registry(), Ctx(Doc())
    monkeypatch.setattr(studies, "record", lambda *a: 1 / 0)
    assert run(reg, ctx, "analyze_stress", object="Beam")["stress"]["max_von_mises_mpa"] == 600.0
    studies.record_run(ctx, reg.get("analyze_stress"), {}, "not a result")
    studies.record_run(ctx, object(), {}, {})


def test_the_real_tool_is_wired():
    reg = build_registry()
    tool = reg.get("simulation_studies")
    assert tool.mutates and set(studies.STUDY_TOOLS) <= set(reg.names())
    assert ", ".join(studies.STUDY_TOOLS) in tool.description
    assert reg.prepare(ToolCall("t", "simulation_studies", {})) == {"action": "list"}
    for name in studies.STUDY_TOOLS:  # what a study leaves out of a setup are real arguments of its tool
        known = set(reg.get(name).parameters["properties"])
        assert set(studies.TOOL_OUTPUT_ARGUMENTS.get(name, ())) <= known, name
    from openfillet.scene.ribbon import COMMAND_TOOLS

    assert "simulation_studies" in COMMAND_TOOLS and not set(studies.STUDY_TOOLS) & set(COMMAND_TOOLS)
