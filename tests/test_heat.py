"""Heat transfer (analyze_heat): boundary conditions, solver input, heat accounting, results (no FreeCAD needed).

The end-to-end tests at the bottom run the real Gmsh and CalculiX when they are on PATH (a fake object
stands in for FreeCAD) and compare with textbook solutions; they are skipped otherwise.
tests/freecad/test_heat_freecad.py runs the tool on real FreeCAD parts."""

import json
import math

import pytest
from pytest import approx

from openfillet.agent.toolsets import GROUPS
from openfillet.tools import ToolError, build_registry
from openfillet.tools import fem, fem_tools, heat, heat_tools
from openfillet.tools import materials as mat
from openfillet.tools.fem_more import FaceTemperature
from test_fem import HAVE_SOLVER, FakeContext, FakeObj, FakeShape, tet_msh

needs_solver = pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
ALU = heat.ThermalMaterial("Aluminium", 167.0, 2700.0, 896.0)


def tet():
    """One 10-node tetrahedron with corners at the origin and 10 mm along x, y and z; faces 1 to 4."""
    return fem.read_msh(tet_msh())


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A box as a fake FreeCAD object (its BREP comes from Gmsh), 100 x 10 x 10 mm unless told."""
    def make(lx=100.0, ly=10.0, lz=10.0, solids=1):
        shape = FakeShape(str(tmp_path), lx, ly, lz, solids)
        obj = FakeObj("Beam")
        obj.Shape = shape
        monkeypatch.setattr(fem_tools, "document_shape", lambda o: shape)
        return FakeContext(obj), obj
    return make


# ----------------------------------------------------------------------
# integration over the (curved) boundary
# ----------------------------------------------------------------------

def test_flat_triangle_weights_give_its_area_and_the_consistent_shares():
    mesh = tet()
    b = heat.Boundary(mesh)
    assert b.area([1]) == approx(50.0) and b.area([1, 2, 4]) == approx(150.0)
    assert b.area([3]) == approx(math.sqrt(3) / 4 * 200)  # the inclined face: equilateral, side 10 sqrt(2)
    shares = b.nodal_area([1])
    tri = mesh.tris[0]
    assert [shares[n] for n in tri[:3]] == approx([0, 0, 0], abs=1e-12)  # corners carry nothing
    assert [shares[n] for n in tri[3:]] == approx([50 / 3.0] * 3)  # mid-side nodes a third each


def test_curved_triangle_is_integrated_as_the_solver_does():
    # a right triangle whose long side bulges out by 0.1 sqrt(2) at its middle: the area under a
    # parabola is 2/3 x chord x sagitta more than the straight triangle's
    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0),
             4: (0.5, 0.0, 0.0), 5: (0.6, 0.6, 0.0), 6: (0.0, 0.5, 0.0)}
    w = heat.tri_weights(nodes, (1, 2, 3, 4, 5, 6))
    assert sum(w) == approx(0.5 + 2 / 3.0 * math.sqrt(2) * 0.1 * math.sqrt(2))
    assert len(w) == 3 and all(x > 0 for x in w)


def test_every_boundary_triangle_knows_its_element_face():
    mesh = tet()
    b = heat.Boundary(mesh)
    for ti, tri in enumerate(mesh.tris):
        elem, face = b.element_face(ti)
        assert elem == 1 and 1 <= face <= 4
        corners = {mesh.tets[0][k] for k in fem._TET_FACES[face - 1]}
        assert corners == set(tri[:3])
    assert sorted(b.element_face(ti)[1] for ti in range(4)) == [1, 2, 3, 4]


def test_nodal_volume_and_internal_heat_add_up():
    mesh = tet()
    shares = heat.nodal_volume(mesh)
    assert sum(shares.values()) == approx(1000 / 6.0)
    q = heat.internal_heat(mesh, 3.0)
    assert sum(q.values()) == approx(3000.0)  # mW
    assert q[1] < 0 < q[5]  # corners carry a negative share, mid-side nodes a positive one


def test_a_power_is_spread_as_a_flux_over_the_integrated_area():
    b = heat.Boundary(tet())
    assert heat.load_flux(b, heat.HeatLoad([1], power_w=2.0)) == approx(2000.0 / 50.0)  # mW/mm^2
    assert heat.load_flux(b, heat.HeatLoad([1, 2], power_w=-1.0)) == approx(-10.0)
    assert heat.load_flux(b, heat.HeatLoad([1], flux_w_m2=1000.0)) == approx(1.0)
    total = sum(b.nodal_heat([1], None, lambda _t: 40.0).values())
    assert total == approx(2000.0)


# ----------------------------------------------------------------------
# solver input
# ----------------------------------------------------------------------

def full_case():
    return heat.HeatCase([FaceTemperature([1], 80.0)], [heat.HeatLoad([2], power_w=1.5)],
                         [heat.Convection([3, 4], 12.0, 25.0)], [heat.Radiation([3], 0.85, 22.0)], 0.4)


def test_steady_deck_has_every_condition_in_solver_units():
    mesh = tet()
    b = heat.Boundary(mesh)
    deck = heat.heat_deck(mesh, b, ALU, full_case(), start_c=30.0)
    lines = deck.splitlines()
    assert "*HEAT TRANSFER, STEADY STATE, SOLVER=ITERATIVE CHOLESKY" in lines
    assert "*PHYSICAL CONSTANTS, ABSOLUTE ZERO=-273.15, STEFAN BOLTZMANN=5.67037442e-11" in lines
    assert lines[lines.index("*CONDUCTIVITY") + 1] == "167"
    assert "*DENSITY" not in lines and "*SPECIFIC HEAT" not in lines  # a steady state does not need them
    assert lines[lines.index("*INITIAL CONDITIONS, TYPE=TEMPERATURE") + 1] == "Nall,30"
    assert lines[lines.index("*BOUNDARY") + 1] == "NT1,11,11,80"
    e2, f2 = b.element_face(mesh.tri_face.index(2))
    assert lines[lines.index("*DFLUX") + 1] == "%d,S%d,30" % (e2, f2)  # 1500 mW over 50 mm^2
    film = lines[lines.index("*FILM") + 1:lines.index("*RADIATE")]
    assert len(film) == 2 and all(row.endswith(",25,0.012") and ",F" in row for row in film)  # W/(m^2 K) x 1e-3
    e3, f3 = b.element_face(mesh.tri_face.index(3))
    assert lines[lines.index("*RADIATE") + 1] == "%d,R%d,22,0.85" % (e3, f3)
    cflux = lines[lines.index("*CFLUX") + 1:lines.index("*FILM")]
    assert len(cflux) == 10 and sum(float(row.split(",")[2]) for row in cflux) == approx(400.0, rel=1e-6)
    assert all(row.split(",")[1] == "11" for row in cflux)
    assert lines[-5:] == ["*EL FILE", "HFL", "*NODE PRINT, NSET=NT1, TOTALS=ONLY", "RFL", "*END STEP"]
    # CalculiX reads at most 20 characters of a number
    assert all(len(field) <= 20 for row in lines if not row.startswith("*") for field in row.split(","))


def test_direct_solver_and_a_case_without_radiation():
    mesh = tet()
    case = heat.HeatCase([FaceTemperature([1], 80.0)], [], [heat.Convection([3], 10.0, 20.0)])
    deck = heat.heat_deck(mesh, heat.Boundary(mesh), ALU, case, direct=True)
    assert "*HEAT TRANSFER, STEADY STATE\n" in deck and "SOLVER" not in deck
    assert "PHYSICAL CONSTANTS" not in deck and "*RADIATE" not in deck and "*DFLUX" not in deck


def test_transient_deck_steps_through_time_and_keeps_evenly_spaced_results():
    mesh = tet()
    case = heat.HeatCase([], [], [heat.Convection([1, 2, 3, 4], 20.0, 20.0)])
    tr = heat.Transient(600.0, 150.0)
    assert tr.times()[0] == approx(30.0) and tr.times()[-1] == approx(600.0) and len(tr.times()) == heat.TIME_POINTS
    lines = heat.heat_deck(mesh, heat.Boundary(mesh), ALU, case, tr).splitlines()
    assert lines[lines.index("*DENSITY") + 1] == "2.7e-09"  # t/mm^3
    assert lines[lines.index("*SPECIFIC HEAT") + 1] == "896000000"  # mJ/(t K)
    assert lines[lines.index("*INITIAL CONDITIONS, TYPE=TEMPERATURE") + 1] == "Nall,150"
    points = lines.index("*TIME POINTS, NAME=TP")
    assert lines[points + 1].startswith("30,60,90") and lines[points + 3].endswith("570,600")
    step = lines.index("*HEAT TRANSFER, SOLVER=ITERATIVE CHOLESKY")
    assert lines[step - 3:step] == ["*CONTROLS, PARAMETERS=TIME INCREMENTATION", ",,,,,,,,,", ",,,,,,1.1,"]
    assert lines[step + 1] == "0.3,600,0.0003,15"  # first, duration, smallest and largest increment
    assert "*NODE FILE, TIME POINTS=TP" in lines and "HFL" not in lines
    with pytest.raises(ToolError, match="density and specific heat"):
        heat.heat_deck(mesh, heat.Boundary(mesh), heat.ThermalMaterial("x", 1.0), case, tr)


def test_coupled_stress_deck_carries_the_heat_case():
    mesh = tet()
    steel = fem.ElasticMaterial("Steel", 210000.0, 0.3, 7850.0, 235.0, 12e-6)
    thermal = heat.Coupled(heat.Boundary(mesh), full_case(), 50.0)
    deck = fem.ccx_input(mesh, steel, mesh.face_nodes([4]), {}, supports=[fem.Support([4], {1: 0.0, 2: 0.0, 3: 0.0})],
                         thermal=thermal)
    lines = deck.splitlines()
    assert "*COUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE" in lines
    assert lines[lines.index("*CONDUCTIVITY") + 1] == "50"  # the real conductivity, not the placeholder
    assert lines[lines.index("*EXPANSION, ZERO=20") + 1] == "1.2e-05"
    for card in ("*PHYSICAL CONSTANTS, ABSOLUTE ZERO=-273.15, STEFAN BOLTZMANN=5.67037442e-11", "*DFLUX", "*CFLUX",
                 "*FILM", "*RADIATE", "NT1,11,11,80"):
        assert card in lines, card
    assert lines.index("*PHYSICAL CONSTANTS, ABSOLUTE ZERO=-273.15, STEFAN BOLTZMANN=5.67037442e-11") \
        < lines.index("*MATERIAL, NAME=MAT") < lines.index("*STEP") < lines.index("*DFLUX")
    assert lines[lines.index("*NODE FILE") + 1] == "U,NT"
    # without a heat case nothing changes
    plain = fem.ccx_input(mesh, steel, mesh.face_nodes([4]), {1: [0.0, 0.0, 1.0]})
    assert "*FILM" not in plain and "COUPLED" not in plain


# ----------------------------------------------------------------------
# what can be solved
# ----------------------------------------------------------------------

def test_cases_that_cannot_be_solved_say_what_to_give():
    load = heat.HeatLoad([2], power_w=5.0)
    with pytest.raises(ToolError, match="somewhere for the heat to go.*analysis='transient'"):
        heat.check_case(heat.HeatCase([], [load]), False)
    heat.check_case(heat.HeatCase([], [load]), True, 20.0)  # a transient may heat up for ever
    with pytest.raises(ToolError, match="nothing heats or cools the part: everything is at 20"):
        heat.check_case(heat.HeatCase([FaceTemperature([1], 20.0)], [], [heat.Convection([3], 10.0, 20.0)]), False)
    heat.check_case(heat.HeatCase([FaceTemperature([1], 20.0)], [], [heat.Convection([3], 10.0, 30.0)]), False)
    with pytest.raises(ToolError, match="it starts at 25 °C and so are its surroundings"):
        heat.check_case(heat.HeatCase([], [], [heat.Convection([3], 10.0, 25.0)]), True, 25.0)
    heat.check_case(heat.HeatCase([], [], [heat.Convection([3], 10.0, 25.0)]), True, 90.0)
    with pytest.raises(ToolError, match="Face1 is held at a temperature and also has convection"):
        heat.check_case(heat.HeatCase([FaceTemperature([1], 50.0)], [], [heat.Convection([1, 3], 10.0, 20.0)]), False)
    with pytest.raises(ToolError, match="Face2 has a heat load twice"):
        heat.check_case(heat.HeatCase([FaceTemperature([1], 50.0)], [load, heat.HeatLoad([2], flux_w_m2=10.0)]), False)


def test_solver_messages_become_advice():
    with pytest.raises(fem.ProgramError, match="nowhere to go"):
        heat.check_output("*ERROR in spooles: singular matrix")
    with pytest.raises(fem.ProgramError, match="did not converge"):
        heat.check_output(" *ERROR: increment size smaller than minimum\n best solution and residuals are in the frd file")
    with pytest.raises(fem.ProgramError, match=r"CalculiX reported: \*ERROR reading \*FILM"):
        heat.check_output("*ERROR reading *FILM")
    with pytest.raises(fem.ProgramError, match="did not finish"):
        heat.check_output("something else")
    heat.check_output(" Job finished\n")


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------

DAT = """
 total heat generation for set NT1 and time  0.5000000E+00

        1.000000E+03

 total heat generation for set NT1 and time  0.1000000E+01

        2.666667E+03

 total heat generation for set NT2 and time  0.1000000E+01

       -2.500000E+03
"""


def test_heat_totals_are_the_last_of_each_set():
    assert heat.read_heat_totals(DAT) == {"NT1": approx(2666.667), "NT2": approx(-2500.0)}
    assert heat.read_heat_totals("") == {}


def test_frd_temperatures_and_flux():
    blocks = [("NDTEMP", 10.0, {1: [30.0], 2: [40.0]}), ("FLUX", 10.0, {1: [3.0, 4.0, 0.0]}),
              ("NDTEMP", 20.0, {1: [35.0], 2: [45.0]}), ("DISP", 20.0, {1: [0.0, 0.0, 0.0]})]
    assert heat.temperature_blocks(blocks) == [(10.0, {1: 30.0, 2: 40.0}), (20.0, {1: 35.0, 2: 45.0})]
    assert heat.flux_magnitudes(blocks) == {1: approx(5000.0)}  # 5 mW/mm^2 = 5000 W/m^2
    assert heat.flux_magnitudes(blocks[:1]) == {}


def test_heat_flows_integrate_convection_and_radiation_from_the_temperatures():
    mesh = tet()
    b = heat.Boundary(mesh)
    temps = {n: 60.0 for n in mesh.nodes}
    case = heat.HeatCase([], [heat.HeatLoad([1], power_w=0.25)], [heat.Convection([2], 100.0, 20.0)],
                         [heat.Radiation([4], 0.5, 20.0)], internal_heat_w=0.1)
    rows, balance = heat.heat_flows(b, case, temps, {})
    by = {r["boundary"].split(" ")[0]: r for r in rows}
    assert by["0.25"]["heat_w"] == approx(0.25) and by["generated"]["heat_w"] == approx(0.1)
    assert by["convection"]["heat_w"] == approx(-100.0 * 50e-6 * 40.0)  # h A (T - Tamb), leaving
    sigma = 5.670374419e-8
    assert by["radiation"]["heat_w"] == approx(-0.5 * sigma * 50e-6 * (333.15 ** 4 - 293.15 ** 4), rel=1e-4)
    assert by["convection"]["mean_c"] == 60.0 and by["convection"]["max_c"] == 60.0
    assert balance["heat_in_w"] == approx(0.35) and balance["ok"] is False  # these temperatures are not a solution


def test_heat_through_a_held_face_includes_what_lands_on_its_own_nodes():
    """The solver's reaction leaves out the load other conditions put on the held nodes (the edge a held
    face shares with a heated one): it is added, and the balance uses the reaction as it is."""
    mesh = tet()
    b = heat.Boundary(mesh)
    case = heat.HeatCase([FaceTemperature([1], 20.0)], [heat.HeatLoad([2], power_w=1.0)])
    nodal = b.nodal_heat([2], None, lambda _t: 1000.0 / 50.0)
    held = set(mesh.face_nodes([1]))
    on_held = sum(q for n, q in nodal.items() if n in held)
    assert on_held == approx(1000.0 / 3.0)  # the mid-side node of the shared edge
    temps = {n: 20.0 for n in mesh.nodes}
    rows, balance = heat.heat_flows(b, case, temps, {"NT1": -(1000.0 - on_held)})
    assert rows[0] == {"boundary": "held: Face1 at 20 °C", "heat_w": approx(-1.0)}
    assert rows[1]["heat_w"] == approx(1.0)
    assert balance == {"heat_in_w": approx(1.0), "heat_out_w": approx(1.0), "ok": True}
    # a reaction that does not match the loads: not balanced
    assert heat.heat_flows(b, case, temps, {"NT1": -400.0})[1]["ok"] is False
    # no reaction known (the solver wrote none): the held row has no heat and there is no balance
    rows, balance = heat.heat_flows(b, case, temps, None)
    assert "heat_w" not in rows[0] and balance is None


def test_field_summary_resistance_and_history():
    mesh = tet()
    shares = heat.nodal_volume(mesh)
    temps = {n: 20.0 + mesh.nodes[n][0] for n in mesh.nodes}  # 20 at x = 0, 30 at x = 10
    out = heat.field_summary(mesh, temps, shares, 5.0)
    assert out["max_c"] == 30.0 and out["max_at"]["location_mm"] == [10.0, 0.0, 0.0]
    assert out["min_c"] == 20.0 and "Face2" in out["min_at"]["faces"]
    assert out["mean_c"] == approx(22.5)  # the centroid of the tetrahedron is at x = 2.5
    case = heat.HeatCase([], [heat.HeatLoad([1], power_w=2.0)], [heat.Convection([2], 10.0, 20.0)])
    rows = [{"boundary": "in", "heat_w": 2.0}, {"boundary": "out", "heat_w": -2.0}]
    assert heat.resistance(case, rows, 30.0) == {"k_per_w": 5.0, "rise_k": 10.0, "power_w": 2.0, "to_c": 20.0}
    two = heat.HeatCase([FaceTemperature([3], 50.0)], case.loads, case.convection)
    assert heat.resistance(two, rows, 60.0) is None  # two different places for the heat to go: no single number
    steps = [(10.0, {n: 30.0 for n in mesh.nodes}), (20.0, {n: 50.0 for n in mesh.nodes})]
    table = heat.history(steps, shares, 20.0, heat.Boundary(mesh).nodal_area([1]))
    assert [r["time_s"] for r in table] == [0.0, 10.0, 20.0] and [r["mean_c"] for r in table] == [20.0, 30.0, 50.0]
    assert table[2]["faces_mean_c"] == 50.0
    hit = heat.crossings(table, 40.0)
    assert hit["hottest_point_s"] == approx(15.0) and hit["mean_s"] == approx(15.0) and hit["faces_mean_s"] == approx(15.0)
    assert heat.crossings(table, 80.0)["hottest_point_s"] is None
    assert heat.crossings(table, 20.0)["mean_s"] == 0.0
    # 2700 kg/m^3 x (1000/6 mm^3) x 896 J/(kg K) x 30 K
    assert heat.stored_energy_j(ALU, 1000 / 6.0, 50.0, 20.0) == approx(2700 * 1000 / 6.0 * 1e-9 * 896 * 30)


def test_case_survives_storing():
    case = full_case()
    case.loads.append(heat.HeatLoad([4], flux_w_m2=-250.0, others=True))
    back = heat.case_from_json(json.loads(json.dumps(case.to_json())))
    assert back == case and back.describe() == case.describe()
    assert case.describe() == ["temperature: Face1 at 80 °C", "1.5 W into Face2", "250 W/m² out of the other face (Face4)",
                               "0.4 W generated inside the part", "convection 12 W/(m²·K) to 25 °C on Face3, Face4",
                               "radiation (emissivity 0.85) to 22 °C on Face3"]
    with pytest.raises(ToolError, match="cannot be read"):
        heat.case_from_json({"convection": [{"faces": [1]}]})
    assert heat.faces_text(list(range(1, 13))) == "12 faces (Face1, Face2, Face3, Face4, Face5, Face6 and 6 more)"
    assert heat.faces_text([3, 4, 5], others=True) == "the other 3 faces"


# ----------------------------------------------------------------------
# the tool's inputs
# ----------------------------------------------------------------------

def test_inputs_become_a_heat_case():
    case = heat_tools.parse_case({
        "temperatures": [{"faces": ["Face1"], "temperature": 40}],
        "heat": [{"faces": ["Face2"], "power": 15}],
        "convection": [{"faces": ["others"], "coefficient": 10, "ambient": 25}, {"faces": ["Face3"], "coefficient": 50, "ambient": 30}],
        "radiation": [{"faces": ["Others"], "emissivity": 0.9, "ambient": 25}],
        "insulated_faces": ["Face6"], "internal_heat": 2}, 6)
    assert case.temperatures[0].faces == [1] and case.loads[0].power_w == 15 and case.internal_heat_w == 2
    # 'others': not held, not heated, not insulated, and not the face another convection item names
    assert case.convection[0].faces == [4, 5] and case.convection[0].others
    assert case.convection[1].faces == [3] and not case.convection[1].others
    assert case.radiation[0].faces == [3, 4, 5] and case.radiation[0].describe().endswith("the other 3 faces")
    everywhere = heat_tools.parse_case({"convection": [{"faces": ["others"], "coefficient": 10, "ambient": 25}]}, 6)
    assert everywhere.convection[0].faces == [1, 2, 3, 4, 5, 6] and not everywhere.convection[0].others


@pytest.mark.parametrize("args, message", [
    ({"heat": [{"faces": ["Face1"], "power": 1, "flux": 2}]}, r"heat\[1\]: give either power \(W in total\) or flux"),
    ({"heat": [{"faces": ["Face1"]}]}, r"heat\[1\]: give either power"),
    ({"heat": [{"faces": ["Face9"], "power": 1}]}, r"heat\[1\]: Face9 does not exist; the part has Face1 to Face6"),
    ({"convection": [{"faces": ["Face1"], "ambient": 20}]}, r"convection\[1\]: give coefficient in W/\(m²·K\): about 5 to 10"),
    ({"convection": [{"faces": ["Face1"], "coefficient": 10}]}, r"convection\[1\]: give ambient"),
    ({"convection": [{"faces": ["Face1"], "coefficient": -1, "ambient": 20}]}, "coefficient must be positive"),
    ({"convection": [{"faces": ["others"], "coefficient": 5, "ambient": 20},
                     {"faces": ["others"], "coefficient": 5, "ambient": 20}]}, "only one item can take the other faces"),
    ({"radiation": [{"faces": ["Face1"], "emissivity": 1.5, "ambient": 20}]}, "emissivity must be above 0 and at most 1"),
    ({"radiation": [{"faces": ["Face1"], "emissivity": 0.5, "ambient": -300}]}, "below absolute zero"),
    ({"temperatures": [{"faces": ["Face%d" % f for f in range(1, 7)], "temperature": 5}],
      "convection": [{"faces": ["others"], "coefficient": 5, "ambient": 20}]}, "no faces are left for 'others'"),
    ({"internal_heat": "a lot"}, "internal_heat: give the power"),
])
def test_bad_inputs_are_refused_with_what_to_give(args, message):
    with pytest.raises(ToolError, match=message):
        heat_tools.parse_case(args, 6)


def test_a_transient_starts_at_the_ambient_unless_told():
    conv = heat.Convection([1], 10.0, 35.0)
    assert heat_tools.initial_temperature({}, heat.HeatCase([], [], [conv])) == 35.0
    assert heat_tools.initial_temperature({"initial_temperature": 200}, heat.HeatCase([], [], [conv])) == 200.0
    two = heat.HeatCase([], [], [conv], [heat.Radiation([1], 0.9, 20.0)])
    assert heat_tools.initial_temperature({}, two) == 20.0  # two ambients: the reference temperature
    assert heat_tools.initial_temperature({}, heat.HeatCase()) == 20.0


def test_thermal_material_from_the_table_and_overrides():
    obj = FakeObj(material=("Aluminium 6061-T6", 2700.0))
    m, info = heat_tools.thermal_material(None, obj, {}, False)
    assert (m.conductivity_w_m_k, m.density_kg_m3, m.specific_heat_j_kg_k) == (167, 2700.0, 896)
    assert info == {"name": "Aluminium 6061-T6", "source": "assigned", "conductivity_w_m_k": 167.0}
    m, info = heat_tools.thermal_material(None, obj, {"material": "copper"}, True)
    assert m.conductivity_w_m_k == 388 and info["source"] == "given" and info["specific_heat_j_kg_k"] == 385.0
    assert info["density_kg_m3"] == 8890.0
    m, info = heat_tools.thermal_material(None, FakeObj(), {"material": "PLA"}, False)
    assert m.conductivity_w_m_k == 0.13 and "printed parts with infill conduct less" in info["notes"][-1]
    m, _ = heat_tools.thermal_material(None, FakeObj(), {"conductivity_w_m_k": 1.4, "specific_heat_j_kg_k": 840,
                                                         "density_kg_m3": 2500}, True)
    assert (m.name, m.conductivity_w_m_k, m.density_kg_m3, m.specific_heat_j_kg_k) == ("Custom", 1.4, 2500.0, 840.0)
    assert m.diffusivity_mm2_s() == approx(1.4 / (2500 * 840) * 1e6)
    with pytest.raises(ToolError, match="has no material. Assign one with set_material"):
        heat_tools.thermal_material(None, FakeObj(), {}, False)
    with pytest.raises(ToolError, match=r"MDF has no thermal conductivity.*Pass conductivity_w_m_k"):
        heat_tools.thermal_material(None, FakeObj(), {"material": "MDF"}, False)
    heat_tools.thermal_material(None, FakeObj(), {"material": "FR-4"}, False)  # steady: conductivity is enough
    with pytest.raises(ToolError, match="needs the specific heat of Glass-epoxy laminate.*Pass specific_heat_j_kg_k"):
        heat_tools.thermal_material(None, FakeObj(), {"material": "FR-4"}, True)
    # wood and laminates conduct differently along and across: one value is used, and the result says so
    m, info = heat_tools.thermal_material(None, FakeObj(), {"material": "white oak"}, True)
    assert m.conductivity_w_m_k == mat.BY_KEY["oak-white"].thermal_conductivity_w_m_k
    assert "one conductivity in every direction, the library's (across the grain)" in info["notes"][-1]
    with pytest.raises(ToolError, match="needs the material's density"):
        heat_tools.thermal_material(None, FakeObj(), {"conductivity_w_m_k": 1.0, "specific_heat_j_kg_k": 800}, True)


def test_the_material_library_has_what_the_heat_analysis_reads():
    # the common materials of heat sinks, housings and printed parts have a conductivity, a specific heat
    # and a density, so a steady and a transient analysis need nothing more
    for key in ("al-6061-t6", "al-6082-t6", "copper-c11000", "brass-c36000", "steel-s235", "ss-304", "ss-316",
                "ti-6al-4v", "cast-iron-gjl-250", "pla", "petg", "abs", "asa", "pc"):
        m = mat.BY_KEY[key]
        assert m.thermal_conductivity_w_m_k and m.specific_heat_j_kg_k and m.density, key
    # aluminium conducts about ten times better than stainless steel; copper best
    assert mat.BY_KEY["copper-c11000"].thermal_conductivity_w_m_k > mat.BY_KEY["al-6061-t6"].thermal_conductivity_w_m_k \
        > 10 * mat.BY_KEY["ss-304"].thermal_conductivity_w_m_k / 1.1
    assert mat.find_material("6061").describe()["specific_heat_j_kg_k"] == 896


def test_tool_is_registered_in_the_simulation_group():
    reg = build_registry()
    tool = reg.get("analyze_heat")
    assert tool.mutates and "analyze_heat" in GROUPS["simulation"][1]
    props = tool.parameters["properties"]
    assert tool.parameters["required"] == ["object"]
    assert props["analysis"]["enum"] == ["steady", "transient"] and props["plot"]["enum"] == heat_tools.PLOTS
    assert "W/(m²·K)" in props["convection"]["items"]["properties"]["coefficient"]["description"]
    assert "heat_analysis" in reg.get("analyze_stress").parameters["properties"]
    assert '"heat"' in reg.get("stress_results").description


def test_stored_heat_result_is_read_back_without_its_inputs():
    obj = FakeObj("Sink")

    class Shape:
        Volume, Area, Faces = 1000.0, 600.0, [1, 2, 3, 4, 5, 6]

        class BoundBox:
            XLength = YLength = ZLength = 10.0

    case = heat.HeatCase([], [heat.HeatLoad([1], power_w=5.0)], [heat.Convection([2], 10.0, 25.0)])
    result = {"object": "Box", "analysis": "steady", "summary": "s", "temperature": {"max_c": 70.0},
              "time_s": {"total": 1.0}, "plot": "in the image"}
    heat_tools.store_result(obj, Shape, result, case, ALU)
    assert obj.status["CopilotHeat"] == ["Hidden"]
    stored = json.loads(obj.CopilotHeat)
    assert stored["inputs"]["conductivity_w_m_k"] == 167.0 and "time_s" not in stored and "plot" not in stored
    got_case, k, data = fem_tools.stored_heat_case(obj, Shape)
    assert got_case == case and k == 167.0 and data["temperature"] == {"max_c": 70.0}
    Shape.Volume = 1200.0
    with pytest.raises(ToolError, match="has changed since its heat analysis"):
        fem_tools.stored_heat_case(obj, Shape)
    with pytest.raises(ToolError, match="has no heat analysis yet: run analyze_heat"):
        fem_tools.stored_heat_case(FakeObj(), Shape)


# ----------------------------------------------------------------------
# end to end with the real Gmsh and CalculiX (skipped when they are missing)
# ----------------------------------------------------------------------

def run(ctx, **args):
    args.setdefault("object", "Beam")
    args.setdefault("plot", "none")
    return heat_tools.analyze(ctx, args)


@needs_solver
def test_bar_conducts_to_a_convecting_end(box):
    # steel bar 100 x 10 x 10, k = 50: one end at 100 °C, the other cooled with h = 1000 W/(m² K) to 20 °C.
    # 1D: q = (100 - 20) / (L/k + 1/h) = 80 / (0.002 + 0.001) W/m² = 26667, tip at 20 + q/h = 46.67 °C
    ctx, obj = box()
    out = run(ctx, temperatures=[{"faces": ["Face1"], "temperature": 100}], conductivity_w_m_k=50,
              convection=[{"faces": ["Face2"], "coefficient": 1000, "ambient": 20}], plot="temperature")
    r = out.data
    assert r["analysis"] == "steady" and r["temperature"]["max_c"] == 100.0
    assert r["temperature"]["min_c"] == approx(46.667, abs=0.01) and "Face2" in r["temperature"]["min_at"]["faces"]
    assert r["temperature"]["mean_c"] == approx(73.33, abs=0.02)
    held, conv = r["heat_flow"]
    assert held == {"boundary": "held: Face1 at 100 °C", "heat_w": approx(2.6667, rel=1e-3)}
    assert conv["heat_w"] == approx(-2.6667, rel=1e-3) and conv["mean_c"] == approx(46.67, abs=0.01)
    assert r["balance"] == {"heat_in_w": approx(2.667, rel=1e-3), "heat_out_w": approx(2.667, rel=1e-3), "ok": True}
    assert r["heat_flux"]["max_w_m2"] == approx(26667, rel=0.01)
    assert "thermal_resistance" not in r  # two temperatures the heat can go to
    assert r["insulated_faces"] == ["Face3", "Face4", "Face5", "Face6"]
    assert r["material"] == {"name": "Custom", "source": "given", "conductivity_w_m_k": 50.0}
    assert r["mesh"]["fineness"] == "medium" and r["mesh"]["nodes"] > 500
    assert r["summary"].startswith("Beam: steady temperature 46.67 to 100 °C") and "2.667 W flows" in r["summary"]
    assert len(out.images) == 1 and r["plot"].startswith("temperature plot")
    # stored on the object, and read back by stress_results
    assert obj.status["CopilotHeat"] == ["Hidden"]
    back = fem_tools.stored_result(ctx, obj)
    assert back["stale"] is False and back["temperature"] == r["temperature"] and "inputs" not in back
    obj.Shape.Volume += 1  # the part changed
    assert "run analyze_heat again" in fem_tools.stored_result(ctx, obj)["note"]


@needs_solver
def test_power_into_a_face_and_the_thermal_resistance(box):
    # 2 W into one end, the other end convects (h = 1000) to 20 °C: tip 20 + 2 / (1000 x 1e-4) = 40 °C,
    # heated end 40 + 2 x 0.1 / (50 x 1e-4) = 80 °C, so 30 K/W from the hottest point to the air
    ctx, _obj = box()
    ctx.state["browser_view"] = True
    r = run(ctx, heat=[{"faces": ["Face1"], "power": 2}], conductivity_w_m_k=50, max_temperature=70,
            convection=[{"faces": ["Face2"], "coefficient": 1000, "ambient": 20}], report_faces=["Face1"],
            plot="heat_flux").data
    assert r["temperature"]["max_c"] == approx(80.0, abs=0.02) and r["temperature"]["min_c"] == approx(40.0, abs=0.02)
    assert r["thermal_resistance"] == {"k_per_w": approx(30.0, rel=1e-3), "rise_k": approx(60.0, abs=0.02),
                                       "power_w": approx(2.0), "to_c": 20.0}
    assert r["heat_flow"][0]["boundary"] == "2 W into Face1" and r["heat_flow"][0]["mean_c"] == approx(80.0, abs=0.02)
    assert r["faces"] == {"faces": ["Face1"], "mean_c": approx(80.0, abs=0.02), "max_c": approx(80.0, abs=0.02),
                          "min_c": approx(80.0, abs=0.02)}
    assert r["limit"]["ok"] is False and r["limit"]["margin_k"] == approx(-10.0, abs=0.02)
    assert "Limit 70 °C: the part is 10" in r["summary"] and "thermal resistance 30 K/W" in r["summary"]
    assert r["plot"].startswith("heat flux plot")
    view = ctx.state[fem_tools.VIEW_STATE]["payload"]
    assert view["title"] == "Heat flux" and view["lo"] == 0.0 and view["hi"] == approx(20000, rel=0.02)
    # the temperature in the 3D view is coloured from the coldest point, not from zero
    run(ctx, heat=[{"faces": ["Face1"], "power": 2}], conductivity_w_m_k=50,
        convection=[{"faces": ["Face2"], "coefficient": 1000, "ambient": 20}])
    view = ctx.state[fem_tools.VIEW_STATE]["payload"]
    assert view["title"] == "Temperature" and view["unit"] == "°C"
    assert view["lo"] == approx(40.0, abs=0.02) and view["hi"] == approx(80.0, abs=0.02)


@needs_solver
def test_radiation_internal_heat_and_everything_together(box):
    ctx, _obj = box()
    # the end radiates (emissivity 0.9) to 20 °C: conduction to it equals what it radiates
    r = run(ctx, temperatures=[{"faces": ["Face1"], "temperature": 100}], conductivity_w_m_k=50, mesh="coarse",
            radiation=[{"faces": ["Face2"], "emissivity": 0.9, "ambient": 20}]).data
    tip = r["temperature"]["min_c"]
    radiated = 0.9 * 5.670374419e-8 * ((tip + 273.15) ** 4 - 293.15 ** 4) * 1e-4
    assert radiated == approx(50 * 1e-4 * (100 - tip) / 0.1, rel=0.01)  # = k A (100 - tip) / L
    assert r["heat_flow"][1]["heat_w"] == approx(-radiated, rel=0.01) and r["balance"]["ok"]
    assert "every face is taken to see only the surroundings" in r["notes"][0]
    # 5 W generated inside, both ends at 20 °C: a parabola with 20 + q L² / (8 k) = 32.5 °C in the middle
    r = run(ctx, temperatures=[{"faces": ["Face1", "Face2"], "temperature": 20}], internal_heat=5,
            conductivity_w_m_k=50, mesh="coarse").data
    assert r["temperature"]["max_c"] == approx(32.5, abs=0.05)
    assert r["temperature"]["max_at"]["location_mm"][0] == approx(50.0, abs=6.0)
    assert r["heat_flow"] == [{"boundary": "held: Face1, Face2 at 20 °C", "heat_w": approx(-5.0, rel=1e-3)},
                              {"boundary": "generated inside the part", "heat_w": approx(5.0)}]
    # a held end, a flux on a side that shares an edge with it, convection and radiation on the rest,
    # internal heat: what goes in comes out
    r = run(ctx, temperatures=[{"faces": ["Face1"], "temperature": 60}], heat=[{"faces": ["Face3"], "flux": 2000}],
            convection=[{"faces": ["others"], "coefficient": 15, "ambient": 25}], internal_heat=0.5,
            radiation=[{"faces": ["Face4", "Face5", "Face6"], "emissivity": 0.8, "ambient": 25}],
            material="S235", mesh="coarse").data
    flows = [row["heat_w"] for row in r["heat_flow"]]
    assert sum(flows) == approx(0.0, abs=0.005) and r["balance"]["ok"]
    assert r["heat_flow"][1] == dict(r["heat_flow"][1], boundary="2000 W/m² into Face3", heat_w=approx(2.0, rel=1e-3))
    assert r["conditions"][3] == "convection 15 W/(m²·K) to 25 °C on the other 4 faces"
    assert r["material"]["name"] == "Structural steel S235"
    assert r["material"]["conductivity_w_m_k"] == mat.BY_KEY["steel-s235"].thermal_conductivity_w_m_k


@needs_solver
def test_cube_cools_like_a_lumped_body(box):
    # a 20 mm aluminium cube at 100 °C in 20 °C air, h = 20: Biot number 0.0004, so it cools as one lump
    # with time constant rho c V / (h A) = 403 s
    ctx, _obj = box(20.0, 20.0, 20.0)
    r = run(ctx, analysis="transient", duration=1200, initial_temperature=100, material="6061",
            convection=[{"faces": ["others"], "coefficient": 20, "ambient": 20}], target_temperature=50,
            report_faces=["Face1"]).data
    tau = 2700 * 896 * 0.02 ** 3 / (20 * 6 * 0.02 ** 2)
    assert tau == approx(403.2)
    assert r["analysis"] == "transient" and r["duration_s"] == 1200 and r["initial_temperature_c"] == 100
    assert r["mesh"]["fineness"] == "coarse"  # the default for a transient
    table = r["history"]
    assert len(table) == heat.TIME_POINTS + 1 and table[0] == {"time_s": 0.0, "max_c": 100.0, "min_c": 100.0,
                                                               "mean_c": 100.0, "faces_mean_c": 100.0}
    for row in table:
        assert row["mean_c"] == approx(20 + 80 * math.exp(-row["time_s"] / tau), abs=1.0)  # 80 K in all
        assert row["max_c"] - row["min_c"] < 0.6 and row["faces_mean_c"] == approx(row["mean_c"], abs=0.3)
    assert r["reaches"]["temperature_c"] == 50
    assert r["reaches"]["mean_s"] == approx(-tau * math.log(30 / 80.0), rel=0.04)
    assert r["reaches"]["hottest_point_s"] >= r["reaches"]["coldest_point_s"]
    mass = 2700 * 0.02 ** 3
    assert r["heat_stored_j"] < 0  # it gave heat off
    assert r["heat_stored_j"] == approx(mass * 896 * (r["temperature"]["mean_c"] - 100), rel=1e-3)
    assert r["heat_flow"][0]["heat_w"] == approx(-20 * 6 * 0.02 ** 2 * (r["temperature"]["mean_c"] - 20), rel=0.01)
    assert "balance" not in r and "heat_flux" not in r
    assert "after 1200 s the temperature is" in r["summary"] and "reaches 50 °C after" in r["summary"]
    assert r["material"]["specific_heat_j_kg_k"] == 896.0


@needs_solver
def test_heat_soaks_into_a_rod_like_a_semi_infinite_solid(box):
    # a steel rod at 0 °C whose end is suddenly held at 100 °C: T = 100 erfc(x / (2 sqrt(alpha t))) until the
    # heat reaches the far end; the heat entering is k A 100 / sqrt(pi alpha t)
    ctx, _obj = box(100.0, 6.0, 6.0)
    r = run(ctx, analysis="transient", duration=20, initial_temperature=0, conductivity_w_m_k=50,
            specific_heat_j_kg_k=480, density_kg_m3=7850, temperatures=[{"faces": ["Face1"], "temperature": 100}],
            report_faces=["Face2"], target_temperature=1).data
    alpha = 50.0 / (7850 * 480)  # m²/s
    assert r["temperature"]["max_c"] == 100.0 and r["temperature"]["min_c"] == approx(0.0, abs=0.05)
    assert r["history"][-1]["faces_mean_c"] == approx(100 * math.erfc(0.1 / (2 * math.sqrt(alpha * 20))), abs=0.05)
    stored = 2 * 50 * 100 * math.sqrt(20 / (math.pi * alpha)) * 36e-6  # J: the integral of the heat entering
    assert r["heat_stored_j"] == approx(stored, rel=0.02)
    assert r["heat_flow"][0]["heat_w"] == approx(50 * 36e-6 * 100 / math.sqrt(math.pi * alpha * 20), rel=0.03)
    # the held end is hot at once (within the first kept time); the far end does not reach 1 °C
    assert r["reaches"]["hottest_point_s"] < 0.05 and r["reaches"]["coldest_point_s"] is None
    assert "the part starts at" not in " ".join(r.get("notes", []))  # the initial temperature was given


@needs_solver
def test_thermal_stress_of_a_heat_analysis(box):
    ctx, obj = box()
    with pytest.raises(ToolError, match="has no heat analysis yet: run analyze_heat"):
        fem_tools.analyze(ctx, {"object": "Beam", "fixed_faces": ["Face1"], "material": "S235", "heat_analysis": True})
    temps = [{"faces": ["Face1"], "temperature": 20}, {"faces": ["Face2"], "temperature": 120}]
    run(ctx, temperatures=temps, material="S235", mesh="coarse")
    stress = {"object": "Beam", "fixed_faces": ["Face1"], "material": "S235", "mesh": "coarse", "plot": "none"}
    a = fem_tools.analyze(ctx, dict(stress, heat_analysis=True, plot="temperature"))
    b = fem_tools.analyze(ctx, dict(stress, temperatures=temps)).data
    # the free end grows by alpha x the mean rise x the length = 12e-6 x 50 x 100
    assert a.data["displacement"]["max_displacement_mm"] == approx(0.06, rel=0.02)
    assert a.data["displacement"]["max_displacement_mm"] == approx(b["displacement"]["max_displacement_mm"], rel=1e-4)
    assert a.data["stress"]["max_von_mises_mpa"] == approx(b["stress"]["max_von_mises_mpa"], rel=1e-3)
    assert a.data["temperature"] == {"min_c": 20.0, "max_c": 120.0} and len(a.images) == 1
    assert a.data["loads"] == ["heat analysis: temperature: Face1 at 20 °C", "heat analysis: temperature: Face2 at 120 °C"]
    assert "stress-free at 20 °C" in a.data["notes"][-1]
    # a heat load with convection and radiation: the stress step finds the same temperatures again
    h = run(ctx, heat=[{"faces": ["Face2"], "power": 2}], material="S235", mesh="coarse",
            convection=[{"faces": ["others"], "coefficient": 30, "ambient": 20}],
            radiation=[{"faces": ["others"], "emissivity": 0.8, "ambient": 20}]).data
    s = fem_tools.analyze(ctx, dict(stress, heat_analysis=True)).data
    assert s["temperature"]["max_c"] == approx(h["temperature"]["max_c"], abs=0.01)
    assert s["temperature"]["min_c"] == approx(h["temperature"]["min_c"], abs=0.01)
    assert s["displacement"]["max_displacement_mm"] > 0 and len(s["loads"]) == 3
    both = fem_tools.stored_result(ctx, obj)
    assert both["heat"]["temperature"] == h["temperature"] and "stress" in both and "inputs" not in both["heat"]
    # what does not go with it
    for extra, message in (({"temperature_change": 50}, "heat_analysis already gives the temperatures"),
                           ({"analysis": "modal"}, "heat_analysis belongs to a static analysis"),
                           ({"large_deflection": True}, "large_deflection does not go with")):
        with pytest.raises(ToolError, match=message):
            fem_tools.analyze(ctx, dict(stress, heat_analysis=True, **extra))
    run(ctx, analysis="transient", duration=10, initial_temperature=90, material="S235",
        convection=[{"faces": ["others"], "coefficient": 30, "ambient": 20}])
    with pytest.raises(ToolError, match="needs a steady heat analysis"):
        fem_tools.analyze(ctx, dict(stress, heat_analysis=True))


@needs_solver
def test_what_the_tool_refuses(box):
    ctx, _obj = box()
    conv = [{"faces": ["others"], "coefficient": 10, "ambient": 20}]
    for args, message in (
            ({"heat": [{"faces": ["Face1"], "power": 2}], "material": "S235"}, "needs somewhere for the heat to go"),
            ({"convection": conv, "material": "S235"}, "nothing heats or cools the part"),
            ({"convection": conv, "heat": [{"faces": ["Face1"], "power": 2}]}, "Beam has no material"),
            ({"convection": conv, "heat": [{"faces": ["Face1"], "power": 2}], "material": "S235", "duration": 5},
             "duration belongs to analysis='transient'"),
            ({"convection": conv, "analysis": "transient", "material": "S235", "initial_temperature": 80},
             "a transient analysis needs duration"),
            ({"convection": conv, "analysis": "transient", "material": "S235", "initial_temperature": 80,
              "duration": 10, "plot": "heat_flux"}, "plot='heat_flux' is for a steady analysis"),
            ({"convection": conv, "analysis": "transient", "material": "FR-4", "initial_temperature": 80,
              "duration": 10}, "needs the specific heat of Glass-epoxy laminate")):
        with pytest.raises(ToolError, match=message):
            run(ctx, **args)
    ctx, obj = box(solids=2)
    with pytest.raises(ToolError, match="2 separate solids"):
        run(ctx, convection=conv, heat=[{"faces": ["Face1"], "power": 2}], material="S235")
    obj.TypeId = "Mesh::Feature"
    with pytest.raises(ToolError, match="is a mesh; heat analysis needs a solid"):
        run(ctx, convection=conv, heat=[{"faces": ["Face1"], "power": 2}], material="S235")
