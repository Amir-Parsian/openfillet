"""Simulation in the web app with a real FreeCAD: runs of analyze_stress and simulate_dynamics through
the service are kept as studies in the document, turn stale when the model changes and run again with
old and new numbers side by side; a dynamics run is kept for the 3D view's playback and chart, and
agrees with what the tool reported."""

import csv
import io
import json
import math

import pytest

from openfillet.llm.types import ToolCall
from openfillet.tools import studies
from openfillet.web.store import StoreError

from test_assembly_freecad import feature, has_solver
from test_fem_freecad import needs_solver
from test_web_freecad import chat, web  # noqa: F401 - the fixture

G = 9.80665
STEEL = 7850.0


def tools(svc, worker, provider, pid, *calls):
    """Run tool calls as one copilot turn; returns each call's result (parsed JSON)."""
    svc.reset_chat(pid)  # a new conversation: long results of earlier turns would be compacted first
    provider.script = [[ToolCall("c%d" % i, name, args)] for i, (name, args) in enumerate(calls)] + ["Done."]
    events = chat(svc, worker, pid, "go")
    ends = [e for e in events if e["kind"] == "tool_end"]
    assert [e["state"] for e in ends] == ["ok"] * len(calls), [e["result"] for e in ends]
    return [json.loads(e["result"]) for e in ends]


def document(App, svc, pid):
    svc.tree(pid)  # opens the project's document
    return App.getDocument(svc._runtimes[pid].doc_name)


def rotate(q, v):
    """v turned by the quaternion q = (x, y, z, w)."""
    x, y, z, w = q
    tx, ty, tz = 2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0])
    return (v[0] + w * tx + y * tz - z * ty, v[1] + w * ty + z * tx - x * tz, v[2] + w * tz + x * ty - y * tx)


@needs_solver
def test_stress_runs_are_kept_as_studies_and_rerun_after_a_change(web, App):  # noqa: F811
    svc, worker, provider, new_service = web
    pid = svc.create_project("Beam")["id"]
    assert svc.studies(pid) == [] and svc.simulation(pid) is None

    setup = {"object": "Beam", "fixed_faces": ["Face1"], "mesh": "coarse",
             "loads": [{"faces": ["Face2"], "force": 1000, "direction": [0, 0, -1]}]}
    made, _, first = tools(svc, worker, provider, pid,
                           ("create_primitive", {"kind": "box", "length": 100, "width": 10, "height": 10, "label": "Beam"}),
                           ("set_material", {"objects": ["Beam"], "material": "S235"}),
                           ("analyze_stress", dict(setup, view="top")))
    name = made["created"]["name"]
    inertia = 10 * 10 ** 3 / 12.0
    deflection = 1000 * 100 ** 3 / (3 * 210000 * inertia)  # F L^3 / (3 E I) = 1.905 mm
    study, = svc.studies(pid)
    assert (study["id"], study["tool"], study["name"]) == ("s1", "analyze_stress", "Stress: Beam")
    assert study["target"] == name and study["summary"] == first["summary"] and study["runs"] == 1
    numbers = {n["name"]: n for n in study["numbers"]}
    assert numbers["max von Mises stress"] == {"name": "max von Mises stress", "unit": "MPa",
                                               "value": first["stress"]["max_von_mises_mpa"]}
    assert numbers["max displacement"]["value"] == pytest.approx(deflection, rel=0.08)
    assert numbers["safety factor"]["value"] == first["safety"]["safety_factor"]
    assert study["stale"] is False and study["age"] == "just now" and study["view"] == "results"
    assert svc.results(pid)["object"] == name  # the colours the 3D view shows are this study's

    # the studies are in the document: a hidden property, saved in the file
    doc = document(App, svc, pid)
    assert studies.PROPERTY in doc.PropertiesList and "Hidden" in doc.getPropertyStatus(studies.PROPERTY)
    stored = json.loads(doc.CopilotStudies)["studies"][0]
    assert stored["arguments"]["object"] == name and "view" not in stored["arguments"]  # no camera in a setup
    assert stored["arguments"]["loads"] == [{"faces": ["Face2"], "force": 1000, "direction": [0, 0, -1]}]

    # the same setup run again is the same study; another setup is a second one
    tools(svc, worker, provider, pid, ("analyze_stress", dict(setup)),
          ("analyze_stress", dict(setup, analysis="modal", modes=2)))
    modal, static = svc.studies(pid)
    assert (static["id"], static["runs"]) == ("s1", 2)
    assert (modal["id"], modal["name"]) == ("s2", "Vibration modes: Beam")
    assert modal["numbers"][0]["name"] == "first natural frequency" and modal["numbers"][0]["unit"] == "Hz"
    assert modal["view"] == "results" and "view" not in static  # the view holds the last analysis only

    # a longer beam: both studies are stale, and the stress colours are gone with the old shape
    res = svc.run_command(pid, "set_property", {"object": name, "property": "Length", "value": "150"})
    assert res["changed"] is True
    assert [s["stale"] for s in svc.studies(pid)] == [True, True]
    assert "rerun" in svc.studies(pid)[0]["note"] and svc.results(pid) is None

    # rerun the stale ones: old and new numbers side by side
    res = svc.run_command(pid, "simulation_studies", {"action": "rerun", "study": "stale"})
    assert res["changed"] is True
    out = res["result"]
    assert [r["id"] for r in out["reran"]] == ["s1", "s2"] and "failed" not in out
    stress = {n["name"]: n for n in out["reran"][0]["numbers"]}
    old, new = stress["max displacement"]["old"], stress["max displacement"]["new"]
    assert old == pytest.approx(deflection, rel=0.08) and new / old == pytest.approx(1.5 ** 3, rel=0.05)
    assert stress["max von Mises stress"]["new"] / stress["max von Mises stress"]["old"] == pytest.approx(1.5, rel=0.1)
    assert "max displacement %s → %s mm" % (studies.show_number(old), studies.show_number(new)) in out["reran"][0]["changes"]
    assert out["summary"].startswith("Reran 2 studies. Stress: Beam: max von Mises stress ")
    frequency = out["reran"][1]["numbers"][0]
    assert frequency["new"] / frequency["old"] == pytest.approx(1 / 1.5 ** 2, rel=0.05)  # f ~ 1 / L^2
    listed = {s["id"]: s for s in svc.studies(pid)}
    assert not listed["s1"]["stale"] and not listed["s2"]["stale"] and listed["s1"]["runs"] == 3
    assert listed["s2"]["view"] == "results" and svc.results(pid) is not None  # the last one rerun is shown
    # the rerun is a version of the model: Undo takes it back, and the studies with it
    assert svc.undo_turn(pid) == 1
    assert [s["stale"] for s in svc.studies(pid)] == [True, True]
    assert svc.redo(pid)["redone"] == 1
    assert [s["stale"] for s in svc.studies(pid)] == [False, False]

    # rename and delete; an unknown study says which there are
    res = svc.run_command(pid, "simulation_studies", {"action": "rename", "study": "s1", "name": "Tip load 1 kN"})
    assert res["result"]["renamed"] == {"id": "s1", "name": "Tip load 1 kN"}
    with pytest.raises(StoreError) as exc:
        svc.run_command(pid, "simulation_studies", {"action": "rerun", "study": "nope"})
    assert exc.value.status == 422 and "s1 (Tip load 1 kN)" in str(exc.value)
    res = svc.run_command(pid, "simulation_studies", {"action": "delete", "study": "vibration"})
    assert res["result"]["deleted"]["id"] == "s2" and [s["name"] for s in svc.studies(pid)] == ["Tip load 1 kN"]
    # the stored result of the part itself is untouched by all this
    assert tools(svc, worker, provider, pid, ("stress_results", {"object": name}))[0]["stale"] is False

    # a restarted app reads the studies from the saved file; it has nothing to show until one is rerun
    svc.worker.call(svc.backend.close_document, svc._runtimes[pid].doc_name)
    fresh = new_service()
    kept, = fresh.studies(pid)
    assert (kept["id"], kept["name"], kept["stale"]) == ("s1", "Tip load 1 kN", False) and "view" not in kept
    assert fresh.results(pid) is None


@needs_solver
def test_a_heat_run_is_a_study_with_its_own_numbers(web, App):  # noqa: F811
    svc, worker, provider, new_service = web
    pid = svc.create_project("Wall")["id"]
    # 50 W into one side of a steel wall, the other side cooled by a liquid: one-dimensional conduction
    setup = {"object": "Wall", "mesh": "coarse", "max_temperature": 90,
             "heat": [{"faces": ["Face1"], "power": 50}],
             "convection": [{"faces": ["Face2"], "coefficient": 500, "ambient": 20}]}
    made, _, first = tools(svc, worker, provider, pid,
                           ("create_primitive", {"kind": "box", "length": 20, "width": 50, "height": 50, "label": "Wall"}),
                           ("set_material", {"objects": ["Wall"], "material": "S235"}),
                           ("analyze_heat", dict(setup, view="top")))
    name = made["created"]["name"]
    k, area, film = 53.0, 2.5e-3, 1 / (500 * 2.5e-3)  # W/(m K), m^2, K/W

    def hottest(length_m):
        return 20 + 50 * (film + length_m / (k * area))

    study, = svc.studies(pid)
    assert (study["tool"], study["name"], study["target"]) == ("analyze_heat", "Heat: Wall", name)
    assert study["summary"] == first["summary"] and study["stale"] is False and study["view"] == "results"
    numbers = {n["name"]: (n["value"], n["unit"]) for n in study["numbers"]}
    assert numbers["max temperature"] == (first["temperature"]["max_c"], "°C")
    assert numbers["max temperature"][0] == pytest.approx(hottest(0.02), abs=0.02)  # 67.55 °C
    assert numbers["min temperature"][0] == pytest.approx(20 + 50 * film, abs=0.02)  # 60 °C at the cooled side
    assert numbers["thermal resistance"] == (first["thermal_resistance"]["k_per_w"], "K/W")
    assert numbers["margin to the temperature limit"] == (first["limit"]["margin_k"], "K")
    assert svc.results(pid)["object"] == name  # the temperatures colour the part in the 3D view
    stored = json.loads(document(App, svc, pid).CopilotStudies)["studies"][0]["arguments"]
    assert stored["heat"] == setup["heat"] and "view" not in stored

    # a wall twice as thick: the study is stale, and a rerun puts the new temperature beside the old one
    assert svc.run_command(pid, "set_property", {"object": name, "property": "Length", "value": "40"})["changed"]
    assert svc.studies(pid)[0]["stale"] is True and svc.results(pid) is None
    res = svc.run_command(pid, "simulation_studies", {"action": "rerun", "study": "stale"})
    reran, = res["result"]["reran"]
    top = {n["name"]: n for n in reran["numbers"]}["max temperature"]
    assert top["old"] == pytest.approx(hottest(0.02), abs=0.02) and top["new"] == pytest.approx(hottest(0.04), abs=0.02)
    assert "max temperature %s → %s °C" % (studies.show_number(top["old"]), studies.show_number(top["new"])) \
        in reran["changes"]
    assert svc.studies(pid)[0]["stale"] is False and svc.results(pid)["object"] == name
    # the part's own stored result is the rerun's, for stress_results and for the thermal stress
    kept = tools(svc, worker, provider, pid, ("stress_results", {"object": name}))[0]
    assert kept["stale"] is False and kept["temperature"]["max_c"] == top["new"]


def test_a_dynamics_run_is_kept_for_playback_and_as_a_study(web, App):  # noqa: F811
    import Part

    svc, worker, provider, _ = web
    pid = svc.create_project("Swing")["id"]
    doc = document(App, svc, pid)
    if not has_solver(App):
        pytest.skip("this FreeCAD has no Assembly workbench")
    # a steel arm (x 6..50, y -3..3, 5 thick) on a revolute joint about Z through the origin, on a post
    feature(doc, "Post", Part.makeCylinder(5, 20))
    feature(doc, "Arm", Part.makeBox(44, 6, 5, App.Vector(6, -3, 5)))
    doc.recompute()
    _, post, arm, _, _ = tools(svc, worker, provider, pid, ("create_assembly", {"label": "Swing"}),
                               ("add_part", {"source": "Post"}), ("add_part", {"source": "Arm"}),
                               ("add_joint", {"type": "revolute", "a": "Post", "b": "Arm", "label": "Hinge"}),
                               ("edit_joint", {"joint": "Hinge", "min_angle": -60}))
    arm = arm["added"]["name"]
    start = App.Placement(doc.getObject(arm).Placement)
    setup = {"gravity": [0, -G, 0], "density": STEEL, "duration": 0.4, "steps": 80}
    versions = svc.history(pid)["count"]
    out, = tools(svc, worker, provider, pid, ("simulate_dynamics", dict(setup, csv="swing.csv", frames=2)))
    assert out["restored"] is True and doc.getObject(arm).Placement.isSame(start, 1e-12)

    run = svc.simulation(pid)
    assert run["assembly"] == out["assembly"] and run["duration_s"] == 0.4 and run["samples"] == 80
    # the motion: the arm, by its name in the 3D view, at every sample (80 fit, so none is left out)
    part, = run["motion"]["parts"]
    times = run["motion"]["times"]
    assert part["name"] == arm and part["objects"] == [arm] and run["motion"]["left_out"] == 0
    assert arm in {o["name"] for o in json.loads(svc.mesh(pid).body)["objects"]}  # which the 3D view has
    assert len(times) == 81 and times[0] == 0 and times[-1] == 0.4
    assert len(part["positions"]) == 3 * 81 and len(part["rotations"]) == 4 * 81
    assert part["rotations"][:4] == [0, 0, 0, 1] and part["positions"][:3] == pytest.approx(part["origin"], abs=1e-4)
    assert part["origin"] == pytest.approx([28, 0, 7.5], abs=1e-3)  # its centre of gravity
    # where the page puts the part at the end is where the tool says it ended
    end, = out["end_placements"]
    q = part["rotations"][-4:]
    assert 2 * math.degrees(math.acos(abs(q[3]))) == pytest.approx(end["rotation_angle_deg"], abs=1e-3)
    assert [c / math.sin(math.acos(q[3])) for c in q[:3]] == pytest.approx(end["rotation_axis"], abs=1e-4)
    base = rotate(q, [start.Base[i] - part["origin"][i] for i in range(3)])
    assert [base[i] + part["positions"][-3 + i] for i in range(3)] == pytest.approx(end["position"], abs=1e-3)
    tip = rotate(q, [50 - part["origin"][0], 0 - part["origin"][1], 7.5 - part["origin"][2]])
    angle = math.radians(out["joints"][0]["angle"]["end"])
    assert [tip[i] + part["positions"][-3 + i] for i in range(3)] == pytest.approx(
        [50 * math.cos(angle), 50 * math.sin(angle), 7.5], abs=2e-3)
    # the chart: the tool's CSV columns (and the total energy), every series at the same times
    chart = run["chart"]
    series = {s["name"]: s for s in chart["series"]}
    assert {"Hinge_deg", "Hinge_deg_s", "Hinge_force_N", "kinetic_J", "potential_J", "total_J"} <= set(series)
    assert all(len(s["values"]) == len(chart["times"]) for s in chart["series"]) and chart["left_out"] == 0
    hinge = series["Hinge_deg"]
    assert (hinge["label"], hinge["unit"], hinge["group"], hinge.get("default")) == ("Hinge", "deg", "Positions", True)
    assert hinge["values"][0] == 0 and hinge["values"][-1] == pytest.approx(out["joints"][0]["angle"]["end"], abs=1e-4)
    assert hinge["min"] == pytest.approx(out["joints"][0]["angle"]["min"], abs=1e-4)
    assert series["Hinge_deg_s"]["label"] == "Hinge speed" and series["Hinge_deg_s"]["unit"] == "deg/s"
    assert max(abs(v) for v in series["Hinge_deg_s"]["values"]) == pytest.approx(out["joints"][0]["angle"]["max_speed"], rel=1e-4)
    assert series["Hinge_force_N"]["values"][-1] == pytest.approx(out["joints"][0]["force_N"]["end"], abs=1e-4)
    # the events of the run, for the ticks on the timeline
    event = run["events"][0]
    assert event["t_s"] == out["events"][0]["t_s"] and event["text"] == out["events"][0]["event"]
    assert event["text"].startswith("Hinge reached its lower limit (-60 deg)")
    # the full table for the download button: every sample, as the tool's own CSV
    name, text = svc.simulation_csv(pid)
    rows = list(csv.reader(io.StringIO(text)))
    assert name == "Swing-dynamics.csv" and len(rows) == 82 and rows[0][:2] == ["t_s", "Hinge_deg"]
    assert float(rows[-1][1]) == pytest.approx(out["joints"][0]["angle"]["end"], abs=1e-4)
    with open(out["csv"]) as fh:
        assert fh.read() == text

    # the run is a study, without what only said which files to write
    study, = svc.studies(pid)
    assert (study["tool"], study["name"], study["target"]) == ("simulate_dynamics", "Dynamics: Swing", out["assembly"])
    assert study["view"] == "playback" and run["study"] == study["id"] and study["stale"] is False
    numbers = {n["name"]: (n["value"], n["unit"]) for n in study["numbers"]}
    assert numbers["simulated"] == (0.4, "s") and numbers["Hinge end"] == (-60.0, "deg")
    assert numbers["Hinge max speed"][0] == out["joints"][0]["angle"]["max_speed"]
    assert study["summary"].startswith("Simulated 0.4 s, Hinge end -60 deg")
    stored = json.loads(doc.CopilotStudies)["studies"][0]["arguments"]
    assert stored["duration"] == 0.4 and not {"csv", "frames", "overwrite", "view", "path"} & set(stored)
    # the run moved nothing, but its study is in the saved model: the turn is a version of its own
    assert svc.history(pid)["count"] == versions + 1

    # a stop further in: the study is stale and the run is not shown any more (it is not this model's)
    tools(svc, worker, provider, pid, ("edit_joint", {"joint": "Hinge", "min_angle": -30}))
    study, = svc.studies(pid)
    assert study["stale"] is True and "view" not in study and svc.simulation(pid) is None
    with pytest.raises(StoreError) as exc:
        svc.simulation_csv(pid)
    assert exc.value.status == 404
    # run again from the panel: the new end position beside the old one, and a run to play again (the
    # CSV file of the first run is not written again)
    res = svc.run_command(pid, "simulation_studies", {"action": "rerun", "study": study["id"]})
    reran, = res["result"]["reran"]
    end = {n["name"]: n for n in reran["numbers"]}["Hinge end"]
    assert (end["old"], end["new"], end["unit"]) == (-60.0, -30.0, "deg") and "Hinge end -60 → -30 deg" in reran["changes"]
    run = svc.simulation(pid)
    assert run["chart"]["series"][0]["values"][-1] == pytest.approx(-30.0, abs=1e-4) and run["study"] == study["id"]
    study, = svc.studies(pid)
    assert study["stale"] is False and study["view"] == "playback" and study["runs"] == 2
    assert doc.getObject(arm).Placement.isSame(start, 1e-12)
    # Undo takes the rerun back: the study is as it was before it, stale, with nothing to play
    assert svc.undo(pid)["undone"] == 1
    study, = svc.studies(pid)
    assert study["stale"] is True and study["runs"] == 1 and "view" not in study and svc.simulation(pid) is None
    assert {n["name"]: n["value"] for n in study["numbers"]}["Hinge end"] == -60.0
