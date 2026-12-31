"""A dynamics run for the web app's 3D view (openfillet/tools/simulation_view.py): the motion the page
plays and the series it charts, built from real runs of the simulation (no FreeCAD)."""

import json
import math

import pytest

from openfillet.dynamics.scenario import Scenario
from openfillet.dynamics.vec import m_vec, q_matrix
from openfillet.tools import ToolContext, simulation_view as sv

from test_dynamics import part, swing_arm


def falling_arm(steps=50, duration=1.0):
    scenario = Scenario(swing_arm(limits={"max_angle": 60.0}), {"duration": duration, "steps": steps})
    rec = scenario.run()
    return scenario, rec, scenario.report(rec)


def slerp(a, b, t):
    dot = sum(x * y for x, y in zip(a, b))
    if dot < 0:
        b, dot = [-x for x in b], -dot
    if dot > 0.9995:
        q = [x + (y - x) * t for x, y in zip(a, b)]
    else:
        angle = math.acos(dot)
        q = [(math.sin((1 - t) * angle) * x + math.sin(t * angle) * y) / math.sin(angle) for x, y in zip(a, b)]
    n = math.sqrt(sum(x * x for x in q))
    return [x / n for x in q]


def placed(entry, i, point, t=0.0):
    """Where the page puts ``point`` of a part between its samples i and i + 1 (t from 0 to 1)."""
    q = entry["rotations"][4 * i:4 * i + 4]
    x = entry["positions"][3 * i:3 * i + 3]
    if t:
        q = slerp(q, entry["rotations"][4 * i + 4:4 * i + 8], t)
        x = [a + (b - a) * t for a, b in zip(x, entry["positions"][3 * i + 3:3 * i + 6])]
    turned = m_vec(q_matrix(tuple(q)), [point[k] - entry["origin"][k] for k in range(3)])
    return [turned[k] + x[k] for k in range(3)]


def test_sample_indices_are_spread_and_keep_both_ends():
    assert sv.sample_indices(0, 10) == [] and sv.sample_indices(1, 10) == [0]
    assert sv.sample_indices(5, 10) == [0, 1, 2, 3, 4]
    assert sv.sample_indices(11, 3) == [0, 5, 10] and sv.sample_indices(100, 1) == [0, 99]
    picked = sv.sample_indices(2001, 300)
    assert len(picked) == 300 and picked[0] == 0 and picked[-1] == 2000 and picked == sorted(set(picked))
    assert max(b - a for a, b in zip(picked, picked[1:])) <= 7


def test_columns_for_people_and_what_follows_from_them():
    assert sv.describe_column("Hinge_deg") == {"label": "Hinge", "unit": "deg", "quantity": "angle", "group": "Positions"}
    assert sv.describe_column("Hinge_deg_s") == {"label": "Hinge speed", "unit": "deg/s", "quantity": "speed", "group": "Speeds"}
    assert sv.describe_column("Arm_speed_mm_s")["label"] == "Arm speed"
    assert sv.describe_column("Hinge_drive_Nm") == {"label": "Hinge drive", "unit": "N·m", "quantity": "torque",
                                                    "group": "Forces and torques"}
    assert sv.describe_column("Lift slide_mm")["label"] == "Lift slide" and sv.describe_column("Arm_on_floor_N")["unit"] == "N"
    assert sv.describe_column("kinetic_J") == {"label": "kinetic energy", "unit": "J", "quantity": "energy", "group": "Energy"}
    assert sv.describe_column("Hinge_drive_W")["label"] == "Hinge drive power"
    assert sv.describe_column("count") == {"label": "count", "unit": "", "quantity": "", "group": "Other"}
    cols = [("t_s", [0.0, 1.0]), ("Hinge_deg_s", [90.0, 180.0]), ("Hinge_drive_Nm", [2.0, -1.0]),
            ("Lift_mm_s", [100.0, 50.0]), ("Lift_drive_N", [10.0, 20.0]), ("kinetic_J", [1.0, 3.0]), ("potential_J", [5.0, 2.0])]
    more = dict(sv.with_derived(cols))
    assert more["Hinge_drive_W"] == pytest.approx([2.0 * math.pi / 2, -1.0 * math.pi])  # N m x rad/s
    assert more["Lift_drive_W"] == pytest.approx([1.0, 1.0])  # N x m/s
    assert more["total_J"] == [6.0, 5.0] and list(more)[:7] == [c[0] for c in cols]


def test_the_chart_is_bounded_and_keeps_extremes_and_events():
    n = 2001
    times = [i * 0.001 for i in range(n)]
    spike = [0.0] * n
    spike[777] = 50.0  # one sample of contact force that even thinning would drop
    dip = [math.sin(i / 300.0) for i in range(n)]
    out = sv.chart([("t_s", times), ("Arm_on_floor_N", spike), ("Hinge_deg", dip)], defaults=["Hinge_deg"],
                   event_times=[0.4321])
    assert sv.MAX_CHART_POINTS <= len(out["times"]) <= sv.MAX_CHART_POINTS + 5 and out["left_out"] == 0
    assert out["times"] == sorted(out["times"]) and out["times"][0] == 0 and out["times"][-1] == 2.0
    force, angle = out["series"]
    assert max(force["values"]) == 50.0 and force["max"] == 50.0 and out["times"][force["values"].index(50.0)] == 0.777
    assert max(angle["values"]) == angle["max"] == pytest.approx(1.0, abs=1e-5) and angle["min"] == pytest.approx(min(dip), abs=1e-6)
    assert 0.433 in out["times"]  # the first sample at or after the event
    assert angle["default"] is True and "default" not in force
    assert (force["name"], force["label"], force["unit"]) == ("Arm_on_floor_N", "Arm on floor", "N")
    # every value is a recorded one, at its own time
    for t, v in zip(out["times"], angle["values"]):
        assert v == pytest.approx(math.sin(round(t * 1000) / 300.0), abs=1e-5)
    # more series than the page lists: the first ones and the energies are kept, and it says how many are not
    many = [("t_s", times[:5])] + [("P%d_x_mm" % i, [float(i)] * 5) for i in range(200)] + [
        ("kinetic_J", [1.0] * 5), ("potential_J", [2.0] * 5)]
    out = sv.chart(many)
    names = [s["name"] for s in out["series"]]
    assert len(names) == sv.MAX_SERIES and out["left_out"] == 122 and names[-2:] == ["kinetic_J", "potential_J"]
    assert names[0] == "P0_x_mm" and sv.chart([]) == {"times": [], "series": [], "left_out": 0}


def test_motion_is_where_the_simulation_had_the_part():
    scenario, rec, report = falling_arm()
    out = sv.motion(scenario, rec, [{"name": "Arm", "label": "The arm", "objects": ["Arm", "Arm_cover"]}])
    entry, = out["parts"]
    assert out["left_out"] == 0 and len(out["times"]) == 51 and out["times"][-1] == 1.0
    assert (entry["name"], entry["label"], entry["objects"]) == ("Arm", "The arm", ["Arm", "Arm_cover"])
    assert entry["origin"] == [100.0, 0.0, 0.0]  # its centre of gravity at the start
    assert entry["positions"][:3] == [100.0, 0.0, 0.0] and entry["rotations"][:4] == [0.0, 0.0, 0.0, 1.0]
    for i in (0, 7, 25, 50):  # any point of the part: the tip, a corner
        rotation, shift = scenario.placement(rec, "Arm", i)
        for point in ([200.0, 0.0, 0.0], [0.0, 10.0, -10.0]):
            expected = [a + b for a, b in zip(m_vec(q_matrix(rotation), point), shift)]
            assert placed(entry, i, point) == pytest.approx(expected, abs=2e-4)
    assert placed(entry, 50, [200.0, 0.0, 0.0]) == pytest.approx([100.0, 0.0, -173.205], abs=1e-2)  # on its stop at 60°
    # neighbours are on the same side of the sphere, so interpolating never goes the long way round
    q = [entry["rotations"][4 * i:4 * i + 4] for i in range(51)]
    assert all(sum(a * b for a, b in zip(q[i], q[i + 1])) > 0 for i in range(50))


def test_interpolating_between_the_kept_samples_stays_close_to_the_run():
    scenario, rec, report = falling_arm(steps=2000, duration=1.0)
    out = sv.motion(scenario, rec, [{"name": "Arm"}])
    entry, = out["parts"]
    assert len(out["times"]) == sv.MAX_MOTION_SAMPLES and len(entry["rotations"]) == 4 * sv.MAX_MOTION_SAMPLES
    worst = 0.0
    for i in range(0, 2000, 37):  # recorded samples, most of them between two kept ones
        t = rec.times[i]
        k = max(j for j, x in enumerate(out["times"]) if x <= t + 1e-12)
        k = min(k, len(out["times"]) - 2)
        f = (t - out["times"][k]) / (out["times"][k + 1] - out["times"][k])
        rotation, shift = scenario.placement(rec, "Arm", i)
        exact = [a + b for a, b in zip(m_vec(q_matrix(rotation), [200.0, 0.0, 0.0]), shift)]
        worst = max(worst, max(abs(a - b) for a, b in zip(placed(entry, k, [200.0, 0.0, 0.0], f), exact)))
    assert worst < 0.05, worst  # mm at the tip of a 200 mm arm that falls 60° in 0.17 s


def test_many_parts_share_the_motion_budget():
    model = {"parts": [part("P%d" % i, (10, 10, 10), (20.0 * i, 0, 50), mass=0.1) for i in range(60)], "joints": []}
    scenario = Scenario(model, {"duration": 0.05, "steps": 400})
    rec = scenario.run()
    out = sv.motion(scenario, rec, [{"name": n} for n in scenario.moving_parts()])
    samples = len(out["times"])
    assert len(out["parts"]) == 60 and sv.MIN_MOTION_SAMPLES <= samples < sv.MAX_MOTION_SAMPLES
    assert 7 * 60 * samples <= sv.MOTION_BUDGET and out["parts"][3]["objects"] == ["P3"]
    assert out["parts"][0]["positions"][-1] == pytest.approx(50 - 0.5 * 9806.65 * 0.05 ** 2, abs=0.05)  # free fall
    few = sv.motion(scenario, rec, [{"name": n} for n in scenario.moving_parts()] * 10)
    assert len(few["parts"]) == sv.MAX_PARTS and few["left_out"] == 200 and len(few["times"]) >= sv.MIN_MOTION_SAMPLES


def test_the_payload_of_a_run():
    scenario, rec, report = falling_arm()
    out = sv.build_payload(scenario, rec, report)
    assert (out["duration_s"], out["start_s"], out["samples"]) == (1.0, 0.0, 50)
    assert [p["name"] for p in out["motion"]["parts"]] == ["Arm"] and out["motion"]["parts"][0]["objects"] == ["Arm"]
    series = {s["name"]: s for s in out["chart"]["series"]}
    assert list(series)[:3] == ["Hinge_deg", "Hinge_deg_s", "Hinge_stop_Nm"] and "total_J" in series
    assert [s["name"] for s in out["chart"]["series"] if s.get("default")] == ["Hinge_deg"]
    assert series["Hinge_deg"]["values"][-1] == pytest.approx(60.0, abs=1e-4) and len(out["chart"]["times"]) == 51
    assert series["total_J"]["values"][0] == pytest.approx(series["kinetic_J"]["values"][0] + series["potential_J"]["values"][0])
    event = out["events"][0]
    assert event["t_s"] == report["events"][0]["t_s"] and "Hinge reached its upper limit (60 deg)" in event["text"]
    assert json.loads(json.dumps(out)) == out  # plain data
    # a motor: its power is charted, from its torque and the joint's speed
    scenario = Scenario(swing_arm(), {"duration": 1.0, "steps": 20, "joints": [{"joint": "Hinge", "speed": -90}]})
    rec = scenario.run()
    series = {s["name"]: s for s in sv.build_payload(scenario, rec, scenario.report(rec))["chart"]["series"]}
    power = series["Hinge_drive_W"]
    assert (power["label"], power["unit"], power["group"]) == ("Hinge drive power", "W", "Power")
    assert power["values"][5] == pytest.approx(series["Hinge_drive_Nm"]["values"][5] * math.radians(-90), rel=1e-4)
    assert [s["name"] for s in series.values() if s.get("default")] == ["Hinge_deg", "Hinge_drive_Nm"]
    # a run that ended at a joint position says when
    stop = sv.events_of({"events": [{"t_s": 0.5, "event": "contact"}, "x"], "reached": {"joint": "Hinge", "value": 45.0, "at_s": 0.25}})
    assert stop == [{"t_s": 0.25, "text": "Hinge reached 45.0"}, {"t_s": 0.5, "text": "contact"}]


def test_the_payload_stays_small_for_the_longest_run():
    model = {"parts": [part("P%d" % i, (10, 10, 10), (20.0 * i, 0, 50), mass=0.1) for i in range(20)], "joints": []}
    scenario = Scenario(model, {"duration": 0.2, "steps": 2000})
    rec = scenario.run()
    out = sv.build_payload(scenario, rec, scenario.report(rec))
    size = len(json.dumps(out, separators=(",", ":")))
    full = len(scenario.csv(rec))
    assert out["samples"] == 2000 and size < 1200000 and size < full / 2, (size, full)
    assert len(out["chart"]["series"]) == sv.MAX_SERIES and out["chart"]["left_out"] > 0
    assert len(out["chart"]["times"]) <= sv.MAX_CHART_POINTS + 2 * sv.MAX_SERIES + sv.MAX_EVENTS
    assert len(out["motion"]["times"]) <= sv.MAX_MOTION_SAMPLES and len(out["events"]) <= sv.MAX_EVENTS


def test_nothing_is_kept_when_the_run_cannot_be_read():
    ctx = ToolContext()
    ctx.state[sv.VIEW_STATE] = {"object": "Old", "payload": {"id": 3}}
    sv.keep_for_view(ctx, object(), object(), object(), {})  # not an assembly: the run still succeeds
    assert sv.VIEW_STATE not in ctx.state
