"""Heat transfer (analyze_heat) without FreeCAD or the solver: the solver input, the heat balance and the
transient history, on a single tetrahedron."""

import math

import pytest
from pytest import approx

from openfillet.tools import fem, fem_heat as H, materials
from openfillet.tools.registry import ToolError

from test_fem import tet_msh

STEEL = H.ThermalMaterial("steel", 50.0, 7850.0, 490.0)


def tet_mesh():
    return fem.read_msh(tet_msh())


def linear(mesh, a=20.0, b=(1.0, 2.0, -3.0)):
    return {n: a + sum(b[k] * p[k] for k in range(3)) for n, p in mesh.nodes.items()}


def test_each_boundary_triangle_knows_its_element_and_face():
    mesh = tet_mesh()
    assert len(mesh.tri_elem) == len(mesh.tris) == 4 and mesh.tet_solid == [1]
    for tri, (elem, side) in zip(mesh.tris, mesh.tri_elem):
        assert elem == 1
        corners = {mesh.tets[0][k] for k in fem._TET_FACES[side - 1]}  # CalculiX's faces S1 to S4
        assert corners == set(tri[:3])
    assert sorted(side for _e, side in mesh.tri_elem) == [1, 2, 3, 4]
    assert mesh.face_tris([2, 3]) == [i for i, f in enumerate(mesh.tri_face) if f in (2, 3)]


def test_steady_deck_spreads_heat_films_and_radiation_over_element_faces():
    mesh = tet_mesh()
    case = H.HeatCase([H.HeatSource([1], 2.0)], [H.Convection([2], 500.0, 25.0)], [H.Radiation([3], 0.8, 30.0)],
                      [H.HeldTemperature([4], 60.0)], body_power=0.5, initial=22.0)
    deck = H.heat_deck(mesh, STEEL, case).splitlines()
    side = {f: mesh.tri_elem[mesh.face_tris([f])[0]][1] for f in (1, 2, 3)}
    assert "*HEAT TRANSFER, STEADY STATE" in deck and "*CONDUCTIVITY" in deck and "*DENSITY" not in deck
    assert deck[deck.index("*CONDUCTIVITY") + 1] == "50"
    flux = deck[deck.index("*DFLUX") + 1].split(",")
    assert flux[:2] == ["1", "S%d" % side[1]]
    assert float(flux[2]) == approx(2.0 * 1000.0 / fem.face_area(mesh, [1]))  # mW/mm^2
    body = deck[deck.index("*DFLUX") + 2].split(",")
    assert body[:2] == ["Eall", "BF"] and float(body[2]) == approx(0.5 * 1000.0 / H.volume(mesh))
    assert deck[deck.index("*FILM") + 1] == "1,F%d,25,0.5" % side[2]  # 500 W/(m^2 K) = 0.5 mW/(mm^2 K)
    assert deck[deck.index("*RADIATE") + 1] == "1,R%d,30,0.8" % side[3]
    assert "*PHYSICAL CONSTANTS, ABSOLUTE ZERO=-273.15, STEFAN BOLTZMANN=5.67037442e-11" in deck
    assert deck[deck.index("*INITIAL CONDITIONS, TYPE=TEMPERATURE") + 1] == "Nall,22"
    assert "NT1,11,11,60" in deck and "*NODE PRINT, NSET=NT1, TOTALS=ONLY" in deck
    assert deck[deck.index("*NODE FILE") + 1] == "NT" and "*EL FILE" not in deck


def test_transient_deck_runs_four_stages_of_doubling_steps():
    mesh = tet_mesh()
    case = H.HeatCase([], [H.Convection([1, 2, 3, 4], 50.0, 20.0)], [], [], initial=100.0, duration=150.0)
    assert H.stage_times(150.0) == approx([10.0, 20.0, 40.0, 80.0])
    deck = H.heat_deck(mesh, STEEL, case).splitlines()
    assert deck.count("*HEAT TRANSFER, DIRECT") == 4 and deck.count("*FILM") == 1  # the loads stay on
    steps = [deck[i + 1] for i, ln in enumerate(deck) if ln == "*HEAT TRANSFER, DIRECT"]
    assert [float(s.split(",")[1]) for s in steps] == approx([10.0, 20.0, 40.0, 80.0])
    assert all(float(s.split(",")[0]) == approx(float(s.split(",")[1]) / 12) for s in steps)
    assert deck[deck.index("*DENSITY") + 1] == "7.85e-09" and deck[deck.index("*SPECIFIC HEAT") + 1] == "490000000"
    with pytest.raises(ToolError, match="density and specific heat"):
        H.heat_deck(mesh, H.ThermalMaterial("x", 50.0), case)
    # large meshes write fewer of the 48 time steps, evenly
    assert H.output_frequency(1000) == 1 and H.output_frequency(100000) == 2 and H.output_frequency(250000) == 4
    assert H.output_frequency(10 ** 7) == 12


def test_thermal_stress_is_solved_in_the_same_step():
    mesh = tet_mesh()
    elastic = fem.ElasticMaterial("steel", 210000.0, 0.3, 7850.0, 235.0, 12e-6)
    case = H.HeatCase([], [], [], [H.HeldTemperature([2], 120.0)], initial=25.0)
    deck = H.heat_deck(mesh, STEEL, case, elastic, [fem.Support([1], {1: 0.0, 2: 0.0, 3: 0.0})]).splitlines()
    assert "*COUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE" in deck
    assert deck[deck.index("*EXPANSION, ZERO=25") + 1] == "1.2e-05" and "*ELASTIC" in deck
    assert deck[deck.index("*NODE FILE") + 1] == "NT,U" and deck[deck.index("*EL FILE") + 1] == "S"
    assert "NS1_1,1,1,0." in deck and "NT1,11,11,120" in deck
    with pytest.raises(ToolError, match="thermal expansion"):
        H.heat_deck(mesh, STEEL, case, fem.ElasticMaterial("x", 1000.0, 0.3), [fem.Support([1], {1: 0.0})])
    case.duration = 10.0
    with pytest.raises(ToolError, match="steady state"):
        H.heat_deck(mesh, STEEL, case, elastic, [fem.Support([1], {1: 0.0})])


def test_cases_without_an_answer_are_refused():
    source, film = H.HeatSource([1], 2.0), H.Convection([2], 10.0, 20.0)
    with pytest.raises(ToolError, match="nothing heats or cools"):
        H.HeatCase([], [], [], []).check()
    with pytest.raises(ToolError, match="nowhere to go"):
        H.HeatCase([source], [], [], []).check()
    H.HeatCase([source], [], [], [], duration=60.0).check()  # warming up without cooling has an answer
    with pytest.raises(ToolError, match="one temperature"):
        H.HeatCase([], [film], [], [H.HeldTemperature([1], 20.0)]).check()
    H.HeatCase([], [film], [], [H.HeldTemperature([1], 20.0)]).check(stress=True)
    H.HeatCase([], [film], [], [H.HeldTemperature([1], 80.0)]).check()
    H.HeatCase([], [film], [], [], initial=90.0, duration=5.0).check()
    with pytest.raises(ToolError, match="positive"):
        H.HeatCase([source], [film], [], [], duration=0.0).check()
    assert H.HeatCase([source], [film], [], [], body_power=1.5).describe() == [
        "2 W into Face1", "1.5 W generated inside the part", "convection 10 W/(m^2 K) to 20 °C on Face2"]


def test_means_are_exact_for_a_linear_temperature_field():
    mesh = tet_mesh()
    temps = linear(mesh)
    centre = [sum(mesh.nodes[n][k] for n in mesh.tets[0][:4]) / 4.0 for k in range(3)]
    assert H.volume_mean(mesh, temps) == approx(20.0 + centre[0] + 2 * centre[1] - 3 * centre[2])
    assert sum(H.volume_weights(mesh).values()) == approx(1.0)
    for face in (1, 2, 3, 4):
        tri = mesh.tris[mesh.face_tris([face])[0]]
        mid = [sum(mesh.nodes[n][k] for n in tri[:3]) / 3.0 for k in range(3)]
        integral, area = H.face_integral(mesh, [face], temps)
        assert area == approx(fem.face_area(mesh, [face]))
        assert integral / area == approx(20.0 + mid[0] + 2 * mid[1] - 3 * mid[2])
    rows = H.face_rows(mesh, temps, [1])
    assert rows[0]["face"] == "Face1" and rows[0]["min_c"] <= rows[0]["mean_c"] <= rows[0]["max_c"]


def test_heat_flows_add_up_sources_films_radiation_and_held_faces():
    mesh = tet_mesh()
    temps = {n: 70.0 for n in mesh.nodes}
    area = fem.face_area(mesh, [2]) / 1e6  # m^2
    case = H.HeatCase([H.HeatSource([1], 3.0)], [H.Convection([2], 100.0, 20.0)], [H.Radiation([3], 0.5, 20.0)],
                      [H.HeldTemperature([4], 70.0)])
    flow = H.flows(mesh, case, temps, [-250.0])  # the held face feeds 0.25 W out of the part
    film = 100.0 * 50.0 * area
    radiated = 0.5 * 5.670374419e-8 * (343.15 ** 4 - 293.15 ** 4) * fem.face_area(mesh, [3]) / 1e6
    by = {row["through"].split(" ")[0]: row["out_w"] for row in flow["by_boundary"]}
    assert by["convection"] == approx(film, rel=1e-3) and by["radiation"] == approx(radiated, rel=1e-3)
    assert by["Face4"] == approx(0.25)
    assert flow["in_w"] == 3.0 and flow["out_w"] == approx(film + radiated + 0.25, rel=1e-3)
    assert H.balanced({"in_w": 2.0, "out_w": 2.03}) and not H.balanced({"in_w": 2.0, "out_w": 2.1})
    # a held face that heats the part counts as heat coming in
    warm = H.flows(mesh, H.HeatCase([], [H.Convection([2], 100.0, 20.0)], [], [H.HeldTemperature([4], 70.0)]),
                   temps, [film * 1000.0])
    assert warm["in_w"] == approx(film, rel=1e-3) and warm["out_w"] == approx(film, rel=1e-3)


def test_heat_totals_are_read_by_node_set():
    dat = """
 total heat generation for set NT1 and time  0.5000000E+00

       -1.000000E+03

 total heat generation for set NT2 and time  0.5000000E+00

        4.000000E+02

 total force (fx,fy,fz) for set NFIXED and time  0.1000000E+01

       -3.386409E-11  4.845463E-09  4.826475E-09

 total heat generation for set NT1 and time  0.1000000E+01

       -2.000000E+03
"""
    totals = H.read_heat_totals(dat)
    assert totals == {"NT1": [(0.5, -1000.0), (1.0, -2000.0)], "NT2": [(0.5, 400.0)]}
    assert H.held_names(H.HeatCase([], [], [], [H.HeldTemperature([1], 1.0), H.HeldTemperature([2], 2.0)])) == [
        "NT1", "NT2"]


def cooling_blocks(mesh, tau=80.0, times=tuple(range(10, 250, 10))):
    return [("NDTEMP", float(t), {n: [20.0 + 80.0 * math.exp(-t / tau)] for n in mesh.nodes}) for t in times]


def test_history_follows_the_part_over_time_and_says_where_it_is_heading():
    mesh = tet_mesh()
    case = H.HeatCase([], [H.Convection([1, 2, 3, 4], 50.0, 20.0)], [], [], initial=100.0, duration=240.0)
    rows = H.history(mesh, case, cooling_blocks(mesh) + [("DISP", 240.0, {})], [2])
    assert len(rows) == 25 and rows[0] == {"time_s": 0.0, "min_c": 100.0, "max_c": 100.0, "mean_c": 100.0,
                                           "Face2_mean_c": 100.0}
    assert rows[8]["mean_c"] == approx(20 + 80 * math.exp(-1), abs=0.01)
    assert rows[8]["Face2_mean_c"] == rows[8]["mean_c"]
    few = H.thin(rows)
    assert len(few) == H.HISTORY_ROWS and few[0] is rows[0] and few[-1] is rows[-1]
    state = H.settling(rows)
    assert not state["steady"] and state["rate_c_per_s"] < 0
    assert state["heading_for_mean_c"] == approx(20.0, abs=0.3)  # 4 °C above it at the end
    late = H.history(mesh, case, cooling_blocks(mesh, times=tuple(range(50, 1001, 50))))
    assert H.settling(late)["steady"]
    # warming without cooling: a constant rate, no end in sight
    ramp = [{"time_s": float(t), "min_c": 20.0 + t, "max_c": 20.0 + t, "mean_c": 20.0 + t} for t in range(6)]
    assert H.settling(ramp) == {"rate_c_per_s": 1.0, "steady": False}
    assert H.settling(ramp[:3]) == {}


def test_target_time_is_interpolated():
    mesh = tet_mesh()
    case = H.HeatCase([], [H.Convection([1, 2, 3, 4], 50.0, 20.0)], [], [], initial=100.0, duration=240.0)
    rows = H.history(mesh, case, cooling_blocks(mesh))
    assert H.time_to_reach(rows, 60.0) == approx(80.0 * math.log(2), rel=0.01)
    assert H.time_to_reach(rows, 100.0) == 0.0 and H.time_to_reach(rows, 10.0) is None
    hit = H.target_report(rows, 60.0)
    assert hit["hottest_point_s"] == approx(55.5, abs=0.5) and "the whole part has cooled to 60 °C after" in hit["verdict"]
    miss = H.target_report(rows, 10.0)
    assert "is not reached within 240 s" in miss["verdict"] and "hottest_point_s" not in miss
    uneven = [{"time_s": 0.0, "min_c": 20.0, "max_c": 20.0, "mean_c": 20.0},
              {"time_s": 10.0, "min_c": 22.0, "max_c": 60.0, "mean_c": 40.0}]
    part = H.target_report(uneven, 40.0)
    assert part["hottest_point_s"] == 5.0 and "the hottest point passes 40 °C after 5 s; the rest has not" in part["verdict"]


def test_summary_line():
    where = {"faces": ["Face1"], "location_mm": [0, 0, 0]}
    steady = {"temperature": {"min_c": 60.0, "max_c": 100.0, "mean_c": 80.0, "max_at": where},
              "heat_flow": {"in_w": 2.0, "out_w": 2.0}}
    assert H.summary_line("Bar", steady) == ("Bar in steady state: 60 to 100 °C (mean 80 °C), hottest at Face1; "
                                             "2 W in, 2 W out.")
    stressed = dict(steady, stress={"max_von_mises_mpa": 120.0}, safety={"safety_factor": 1.96})
    assert H.summary_line("Bar", stressed).endswith("Thermal stress up to 120 MPa (safety factor 1.96).")
    moving = {"temperature": steady["temperature"], "duration_s": 300.0,
              "settling": {"steady": False, "heading_for_mean_c": 95.0},
              "target": {"verdict": "the hottest point passes 90 °C after 120 s; the rest has not within 300 s"}}
    line = H.summary_line("Bar", moving)
    assert line.startswith("Bar after 300 s: 60 to 100 °C") and "mean heading for about 95 °C" in line
    assert line.endswith("within 300 s.")
    assert "reached its steady state" in H.summary_line("Bar", dict(moving, settling={"steady": True}, target=None))


def test_material_library_has_the_thermal_values_the_heat_analysis_reads():
    # analyze_heat takes conductivity and specific heat from the library's rows, in these units
    alu = materials.BY_KEY["al-6061-t6"]
    assert alu.thermal_conductivity_w_m_k == 167 and alu.specific_heat_j_kg_k == 896 and alu.density == 2700
    props = alu.properties()
    assert props["thermal_conductivity_w_m_k"] == 167 and props["specific_heat_j_kg_k"] == 896
    for key in ("steel-s235", "ss-304", "copper-c11000", "pla", "abs"):
        m = materials.BY_KEY[key]
        assert 0.1 <= m.thermal_conductivity_w_m_k <= 400 and 350 <= m.specific_heat_j_kg_k <= 2300, key
    assert materials.BY_KEY["mdf"].thermal_conductivity_w_m_k is None  # the tool then asks for one


def test_registry_entry():
    from openfillet.agent.toolsets import GROUPS
    from openfillet.mcp.server import RUNS_PROGRAMS
    from openfillet.tools import build_registry

    tool = build_registry().get("analyze_heat")
    props = tool.parameters["properties"]
    assert tool.parameters["required"] == ["object"] and tool.mutates
    assert {"heat", "heat_generation_w", "convection", "radiation", "temperatures", "insulated_faces", "ambient_c",
            "initial_c", "duration_s", "target_c", "fixed_faces", "supports", "symmetry_faces"} <= set(props)
    assert props["plot"]["enum"] == ["temperature", "stress", "none"]
    assert props["convection"]["items"]["required"] == ["coefficient"]
    assert props["heat"]["items"]["required"] == ["faces", "power_w"]
    assert "analyze_heat" in GROUPS["simulation"][1] and "analyze_heat" in RUNS_PROGRAMS
